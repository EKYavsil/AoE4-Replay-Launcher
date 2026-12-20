"""Central logging for every AoE4 Replay Launcher process.

Each process keeps its own file, so a user who reports a problem can send the
one that matters:

* ``<data root>/logs/panel.log``: the desktop panel.
* ``<data root>/logs/cli.log``: command-line runs.
* ``<steam wrapper folder>/wrapper.log``: the dispatcher Steam starts for every
  AoE4 launch, including normal Play.

Modules log the usual way (``log = logging.getLogger(__name__)``). Nothing here
may ever break the program it is watching. Every function is safe to call at
any time, never raises, and a log file that can't be written only loses lines.

Files are privacy-filtered before they are written: the Windows user name in
paths, the Steam account name, URL query strings (signed blob links, searched
names) and ``-password``/``-username`` arguments are masked. Passwords, Steam
Guard codes, QR data and chat text are never passed to the logger at all.

Lines that used to be ``print`` calls carry ``extra=CONSOLE``. A command-line
run shows exactly those lines in the terminal, as before; everything else goes
only to the file.
"""

from __future__ import annotations

import atexit
import contextlib
import ctypes
import faulthandler
import logging
import logging.handlers
import os
import platform
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

PACKAGE = "aoe4replay"

#: ``extra=`` for a line that is also the command line's own output.
CONSOLE = {"console": True}

#: Size cap of a log file before it rolls to ``.1``, and how many old ones stay.
MAX_BYTES = 2_000_000
BACKUPS = 3

#: faulthandler appends to ``<process>-crash.log`` and can't rotate it while the
#: process runs, so it is rolled to ``.1`` at startup once past this size.
CRASH_MAX_BYTES = 2_000_000

#: Set to DEBUG to also record every HTTP request and other fine detail.
LEVEL_ENV = "AOE4REPLAY_LOG_LEVEL"

_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s [%(threadName)s] %(module)s: %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"

_package_log = logging.getLogger(PACKAGE)
# Without a handler a library logger's warnings would fall through to Python's
# last-resort stderr printer (tests, imports before setup). Nothing is lost:
# start() adds the real handlers.
_package_log.addHandler(logging.NullHandler())

log = logging.getLogger(__name__)

_lock = threading.RLock()
_handlers: list[logging.Handler] = []
_file_handler: _SafeRotatingFileHandler | None = None
_process: str | None = None
_started_at = time.monotonic()
_hooks_installed = False
_fault_file = None  # kept open for faulthandler, which writes to it on a crash
_exit_registered = False


# ---- privacy filter --------------------------------------------------------

_secrets: set[str] = set()
_secret_re: re.Pattern[str] | None = None

# C:\Users\<name>\..., in either slash style and doubled (repr) backslashes.
_USERS_RE = re.compile(
    r"(?i)(\b[a-z]:(?:\\\\|\\|/)+users(?:\\\\|\\|/)+)"
    r"(?!(?:public|default)(?:\\|/|'|\"|\s|$))([^\\/:*?\"<>|\r\n'\s]+)"
)
_URL_QUERY_RE = re.compile(r"(https?://[^\s?#'\"<>]+)\?[^\s#'\"<>]*")
_ARG_SECRET_RE = re.compile(
    r"(?i)(-(?:password|username)['\"]?(?:,\s*|\s+)['\"]?)([^\s'\",\]]+)"
)


def _home_variants() -> list[str]:
    home = os.path.expanduser("~")
    if not home or home == "~":
        return []
    variants = {home, home.replace("\\", "/"), home.replace("\\", "\\\\")}
    return sorted((v for v in variants if len(v) > 3), key=len, reverse=True)


_HOME_RE = (
    re.compile("|".join(re.escape(v) for v in _home_variants()), re.IGNORECASE)
    if _home_variants()
    else None
)


def add_secret(value: object) -> None:
    """Mask ``value`` (e.g. the Steam account name) in every later log line."""
    global _secret_re
    with contextlib.suppress(Exception):
        text = str(value or "").strip()
        if len(text) < 3:
            return  # too short to mask without hiding ordinary words
        with _lock:
            if text in _secrets:
                return
            _secrets.add(text)
            ordered = sorted(_secrets, key=len, reverse=True)
            _secret_re = re.compile("|".join(re.escape(s) for s in ordered), re.IGNORECASE)


def redact(text: str) -> str:
    """``text`` with the private parts masked. Never raises."""
    try:
        if _HOME_RE is not None:
            text = _HOME_RE.sub("%USERPROFILE%", text)
        text = _USERS_RE.sub(r"\1<user>", text)
        text = _URL_QUERY_RE.sub(r"\1?<query>", text)
        text = _ARG_SECRET_RE.sub(r"\1***", text)
        pattern = _secret_re
        if pattern is not None:
            text = pattern.sub("<steam-user>", text)
        return text
    except Exception:  # noqa: BLE001 - a filter bug must not drop the line
        return text


# ---- handlers --------------------------------------------------------------

class _FileFormatter(logging.Formatter):
    def __init__(self) -> None:
        super().__init__(_FORMAT, _DATEFMT)

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


class _SafeRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating file that drops a line rather than complain when the file
    can't be written (locked by another process, disk full, folder gone)."""

    def handleError(self, record: logging.LogRecord) -> None:  # noqa: N802 - stdlib name
        if isinstance(sys.exc_info()[1], OSError):
            return
        super().handleError(record)  # a real bug in a log call: report it as usual


class _ConsoleFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return record.getMessage()  # exactly what print() used to show


class _StdoutHandler(logging.StreamHandler):
    """Writes to whatever ``sys.stdout`` is at the time (it can be swapped or
    missing in a windowed process)."""

    def __init__(self) -> None:
        super().__init__(sys.stdout)

    def emit(self, record: logging.LogRecord) -> None:
        stream = sys.stdout
        if stream is None:
            return
        self.stream = stream
        super().emit(record)


def _console_only(record: logging.LogRecord) -> bool:
    return bool(getattr(record, "console", False))


def _level() -> int:
    name = os.environ.get(LEVEL_ENV, "").strip().upper()
    return logging.DEBUG if name == "DEBUG" else logging.INFO


def _fallback_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    if base:
        return Path(base) / "AoE4ReplayLauncher" / "logs"
    return Path(tempfile.gettempdir()) / "AoE4ReplayLauncher" / "logs"


def _usable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        return path.is_dir()
    except OSError:
        return False


def log_dir(root: Path | None = None) -> Path:
    """The folder that holds panel.log and cli.log for this data root."""
    if root is None:
        try:
            from . import config

            root = config.find_project_root()
        except Exception:  # noqa: BLE001 - logging must work even when config can't
            root = None
    # Velopack replaces its whole "current" folder on every update; logs there
    # would vanish with it. That only happens when the install folder above it
    # isn't writable (config then falls back to the exe's folder), so in that
    # case keep the logs in the per-user folder instead.
    if root is not None and not (Path(root) / "sq.version").is_file():
        candidate = Path(root) / "logs"
        if _usable_dir(candidate):
            return candidate
    fallback = _fallback_dir()
    _usable_dir(fallback)
    return fallback


def _open_file(path: Path, max_bytes: int, backups: int) -> _SafeRotatingFileHandler | None:
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
    try:
        handler = _SafeRotatingFileHandler(
            path, maxBytes=max_bytes, backupCount=backups,
            encoding="utf-8", errors="replace", delay=True,
        )
    except Exception:  # noqa: BLE001
        return None
    handler.setFormatter(_FileFormatter())
    return handler


def _replace_handlers(new: list[logging.Handler]) -> None:
    for old in _handlers:
        _package_log.removeHandler(old)
        with contextlib.suppress(Exception):
            old.close()
    _handlers[:] = new
    for handler in new:
        _package_log.addHandler(handler)


def use_file(path: Path, *, max_bytes: int = MAX_BYTES, backups: int = BACKUPS) -> None:
    """Send the file log to ``path`` (keeping any console output). A no-op when
    it already goes there with the same limits. Never raises."""
    global _file_handler
    with contextlib.suppress(Exception), _lock:
        current = _file_handler
        if (
            current is not None
            and current.baseFilename == os.path.abspath(path)
            and current.maxBytes == max_bytes
            and current.backupCount == backups
        ):
            return
        handler = _open_file(Path(path), max_bytes, backups)
        if handler is None:
            return
        keep = [h for h in _handlers if h is not current]
        _file_handler = handler
        _replace_handlers([handler, *keep])
        _package_log.setLevel(_level())
        _package_log.propagate = False


def setup(
    process: str,
    *,
    root: Path | None = None,
    log_file: Path | None = None,
    max_bytes: int = MAX_BYTES,
    backups: int = BACKUPS,
    console: bool = False,
) -> Path | None:
    """Point the package's logging at this process's file (and, for a
    command-line run, the terminal). Returns the log file, or None if none
    could be opened. Never raises."""
    global _file_handler, _process
    try:
        with _lock:
            path = Path(log_file) if log_file is not None else log_dir(root) / f"{process}.log"
            new: list[logging.Handler] = []
            handler = _open_file(path, max_bytes, backups)
            if handler is not None:
                new.append(handler)
            if console:
                out = _StdoutHandler()
                out.setFormatter(_ConsoleFormatter())
                out.addFilter(_console_only)
                out.setLevel(logging.INFO)
                new.append(out)
            _file_handler = handler
            _replace_handlers(new)
            _package_log.setLevel(_level())
            _package_log.propagate = False  # never doubled by someone else's root setup
            _process = process
            return path if handler is not None else None
    except Exception:  # noqa: BLE001
        return None


def start(
    process: str,
    *,
    root: Path | None = None,
    log_file: Path | None = None,
    max_bytes: int = MAX_BYTES,
    backups: int = BACKUPS,
    console: bool = False,
    crash_dir: Path | None = None,
) -> None:
    """Entry-point setup: :func:`setup`, the crash hooks and a header naming
    the version, system and data root. Never raises."""
    with contextlib.suppress(Exception):
        path = setup(
            process, root=root, log_file=log_file,
            max_bytes=max_bytes, backups=backups, console=console,
        )
        folder = crash_dir or (path.parent if path is not None else None)
        install_hooks(process, folder)
        _header(process, root, path)


# ---- crash hooks -------------------------------------------------------------

def install_hooks(process: str, crash_dir: Path | None = None) -> None:
    """Record what would otherwise vanish: uncaught exceptions (main thread
    and workers), errors Python can't raise (destructors), and hard crashes in
    native code. Each hook still runs the one it replaces. Never raises."""
    global _hooks_installed, _fault_file, _exit_registered
    with contextlib.suppress(Exception), _lock:
        if not _hooks_installed:
            _hooks_installed = True
            previous_except = sys.excepthook
            previous_thread = threading.excepthook
            previous_unraisable = sys.unraisablehook

            def excepthook(exc_type, exc, tb):
                if not issubclass(exc_type, KeyboardInterrupt):
                    with contextlib.suppress(Exception):
                        log.critical("Uncaught exception", exc_info=(exc_type, exc, tb))
                previous_except(exc_type, exc, tb)

            def thread_excepthook(args):
                if args.exc_type is not SystemExit:
                    with contextlib.suppress(Exception):
                        name = args.thread.name if args.thread is not None else "?"
                        log.error(
                            "Uncaught exception in thread %s", name,
                            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                        )
                previous_thread(args)

            def unraisablehook(args):
                with contextlib.suppress(Exception):
                    log.warning(
                        "Unraisable exception (%s): %s",
                        args.err_msg or "Exception ignored",
                        getattr(args.object, "__qualname__", type(args.object).__name__),
                        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                    )
                previous_unraisable(args)

            sys.excepthook = excepthook
            threading.excepthook = thread_excepthook
            sys.unraisablehook = unraisablehook
        if not _exit_registered:
            _exit_registered = True
            atexit.register(_footer)
        if crash_dir is not None and _fault_file is None:
            # A crash in native code (ctypes, Tk) kills the process before any
            # Python handler runs; faulthandler writes the Python stacks of all
            # threads straight to this file at that moment.
            with contextlib.suppress(Exception):
                Path(crash_dir).mkdir(parents=True, exist_ok=True)
                crash_path = Path(crash_dir) / f"{process}-crash.log"
                _roll_crash_file(crash_path)
                _note_earlier_crash(crash_path)
                _fault_file = open(  # noqa: SIM115 - must stay open for the process's life
                    crash_path, "a", encoding="utf-8"
                )
                faulthandler.enable(file=_fault_file, all_threads=True)
                _send_c_stderr_to(crash_path)


def _note_earlier_crash(path: Path) -> None:
    """Put the time of the newest crash record in the log: the records
    themselves carry none."""
    with contextlib.suppress(OSError):
        info = path.stat()
        if info.st_size:
            log.info("%s holds %d bytes from earlier runs, last written %s", path.name,
                     info.st_size, time.strftime(_DATEFMT, time.localtime(info.st_mtime)))


def _send_c_stderr_to(path: Path) -> None:
    """Keep the message of a fatal Python error. Python switches faulthandler
    off and prints those to the C ``stderr``, which a windowed process does not
    have, so they would be lost. With a usable ``stderr`` nothing changes."""
    if os.name != "nt" or sys.stderr is not None:
        return
    with contextlib.suppress(Exception):
        # The full path: the packaged app carries its own copy of this DLL, with
        # its own ``stderr``, while Python itself uses the one from Windows.
        system = Path(os.environ.get("SYSTEMROOT", r"C:\Windows")) / "System32"
        ucrt = ctypes.CDLL(str(system / "ucrtbase.dll"))
        ucrt.__acrt_iob_func.restype = ctypes.c_void_p
        ucrt._wfreopen.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_void_p]
        ucrt._wfreopen.restype = ctypes.c_void_p
        # "N": child processes do not inherit the handle.
        ucrt._wfreopen(str(path), "abN", ucrt.__acrt_iob_func(2))


def arm_hang_dump(seconds: float) -> None:
    """Write every thread's stack to the crash file unless this is called again
    (or :func:`disarm_hang_dump`) within ``seconds``. The wait happens in native
    code, so it works even when no Python thread can run. Never raises."""
    if _fault_file is not None:
        with contextlib.suppress(Exception):
            faulthandler.dump_traceback_later(seconds, file=_fault_file)


def disarm_hang_dump() -> None:
    with contextlib.suppress(Exception):
        faulthandler.cancel_dump_traceback_later()


def _roll_crash_file(path: Path) -> None:
    """Keep the crash file bounded: past :data:`CRASH_MAX_BYTES` it becomes
    ``.1`` (replacing the previous one), so at most two sizes' worth stay.
    Skipped quietly if another running process still holds it."""
    with contextlib.suppress(OSError):
        if path.stat().st_size >= CRASH_MAX_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))


def _header(process: str, root: Path | None, path: Path | None) -> None:
    from . import __version__

    packaged = bool(getattr(sys, "frozen", False))
    if os.environ.get("AOE4REPLAY_ROOT"):
        root_source = "set by AOE4REPLAY_ROOT"
    elif packaged:
        root_source = "packaged app"
    else:
        root_source = "source tree"
    log.info("===== %s started: AoE4 Replay Launcher %s (%s) =====",
             process, __version__, "packaged" if packaged else "from source")
    log.info("Python %s on %s, pid %d, local time is UTC%s", platform.python_version(),
             platform.platform(), os.getpid(), time.strftime("%z"))
    log.info("Log file: %s (data root: %s)", path, root if root is not None else root_source)
    log.info("Arguments: %s", sys.argv[1:])
    if _level() == logging.DEBUG:
        log.info("Detailed logging is on (%s=DEBUG)", LEVEL_ENV)


def _footer() -> None:
    with contextlib.suppress(Exception):
        log.info("===== %s exiting after %.0f s =====",
                 _process or "process", time.monotonic() - _started_at)
        logging.shutdown()


def reset() -> None:
    """Close this process's log files and hand records back to Python's
    defaults (used by tests). Crash hooks stay, as they chain to the old ones."""
    global _file_handler, _process
    with contextlib.suppress(Exception), _lock:
        _replace_handlers([])
        _file_handler = None
        _process = None
        _package_log.setLevel(logging.NOTSET)
        _package_log.propagate = True


def current_file() -> Path | None:
    """The file this process logs to, if any."""
    handler = _file_handler
    return Path(handler.baseFilename) if handler is not None else None
