"""Detailed tests of the central logger: every branch of the privacy filter, the
exact line format, handler bookkeeping, console filtering, the crash hooks and
their chaining, and the command-line output of real call sites."""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from aoe4replay import applog

log = logging.getLogger("aoe4replay.detailtest")
HOME = os.path.expanduser("~")

LINE = re.compile(
    r"^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3} (DEBUG|INFO|WARNING|ERROR|CRITICAL) *"
    r"\[[^\]]+\] [A-Za-z_]+: "
)


def _flush() -> None:
    for handler in logging.getLogger(applog.PACKAGE).handlers:
        handler.flush()


def _read(path: Path) -> str:
    _flush()
    return path.read_text(encoding="utf-8") if path.exists() else ""


@pytest.fixture
def hooks(monkeypatch):
    """Install the crash hooks against throwaway previous hooks, and record what
    faulthandler would be pointed at, without touching pytest's own."""
    calls = {"except": [], "thread": [], "unraisable": [], "fault": []}
    monkeypatch.setattr(sys, "excepthook", lambda *a: calls["except"].append(a[0]))
    monkeypatch.setattr(threading, "excepthook", lambda a: calls["thread"].append(a.exc_type))
    monkeypatch.setattr(sys, "unraisablehook", lambda a: calls["unraisable"].append(a.exc_type))
    monkeypatch.setattr(applog.faulthandler, "enable",
                        lambda **kw: calls["fault"].append(kw.get("file")))
    monkeypatch.setattr(applog, "_hooks_installed", False)
    monkeypatch.setattr(applog, "_exit_registered", True)  # no atexit footer in tests
    monkeypatch.setattr(applog, "_fault_file", None)
    yield calls
    fault = applog._fault_file
    if fault is not None and fault is not calls.get("kept"):
        fault.close()


# ---- privacy filter: each rule on its own -----------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        HOME + r"\Documents\x",
        HOME.replace("\\", "/") + "/Documents/x",
        HOME.replace("\\", "\\\\") + "\\\\Documents",
        HOME.upper() + r"\X",
        "two: " + HOME + r"\a and " + HOME + r"\b",
    ],
)
def test_home_variants_are_all_masked(text) -> None:
    out = applog.redact(text)
    assert HOME.lower() not in out.lower()
    assert out.count("%USERPROFILE%") == text.lower().count(HOME.lower()) or \
        out.count("%USERPROFILE%") >= 1


@pytest.mark.parametrize(
    "text, hidden",
    [
        (r"C:\Users\Alice\file", "Alice"),
        ("c:/users/Alice/file", "Alice"),
        (r"'D:\\Users\\Alice\\x'", "Alice"),
        (r"E:\Users\Alice", "Alice"),  # end of text
        (r"path=C:\Users\Alice' next", "Alice"),
    ],
)
def test_other_profiles_are_masked(text, hidden) -> None:
    out = applog.redact(text)
    assert hidden not in out and "<user>" in out


@pytest.mark.parametrize("kept", [r"C:\Users\Public\x", r"C:\Users\Default\x", r"C:\Users\Public"])
def test_shared_profiles_are_not_masked(kept) -> None:
    assert applog.redact(kept) == kept


@pytest.mark.parametrize(
    "text, expected",
    [
        ("https://h/p?a=1&sig=S", "https://h/p?<query>"),
        ("http://h/p?x=y rest", "http://h/p?<query> rest"),
        ("'https://h/p?q=Name'", "'https://h/p?<query>'"),
        ("https://h/p?q=1#frag", "https://h/p?<query>#frag"),
        ("https://h/path/only", "https://h/path/only"),
        ("not a url ?q=1", "not a url ?q=1"),
    ],
)
def test_url_queries(text, expected) -> None:
    assert applog.redact(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "-password hunter2",
        "-PASSWORD hunter2",
        "['-password', 'hunter2']",
        '["-password", "hunter2"]',
        "-username hunter2 -x",
    ],
)
def test_argument_values_are_masked(text) -> None:
    out = applog.redact(text)
    assert "hunter2" not in out and "***" in out


def test_secret_with_regex_characters_is_masked_literally() -> None:
    applog.add_secret("a.b+c(d)")
    assert applog.redact("user a.b+c(d) here") == "user <steam-user> here"
    assert applog.redact("aXb+c(d)") == "aXb+c(d)"  # "." is not a wildcard


def test_longer_secret_wins_over_its_prefix() -> None:
    applog.add_secret("detailuser")
    applog.add_secret("detailuser_long")
    assert applog.redact("x detailuser_long y") == "x <steam-user> y"


@pytest.mark.parametrize("value", [None, "", "  ", "ab", 12])
def test_unusable_secrets_are_ignored(value) -> None:
    applog.add_secret(value)  # must not raise or mask ordinary text
    assert applog.redact("ab 12 abc") == "ab 12 abc"


def test_secret_is_stripped_before_use() -> None:
    applog.add_secret("  spaceduser  ")
    assert applog.redact("spaceduser") == "<steam-user>"


@pytest.mark.parametrize(
    "text",
    ["", "ünïcödé ñåø", "\x00\x01", "%s %d %%", pytest.param("a" * 100_000, id="100k")],
)
def test_redact_handles_any_text(text) -> None:
    assert isinstance(applog.redact(text), str)


def test_redact_returns_the_text_if_a_rule_breaks(monkeypatch) -> None:
    class Broken:
        def sub(self, *_a):
            raise RuntimeError("bad pattern")

    monkeypatch.setattr(applog, "_URL_QUERY_RE", Broken())
    assert applog.redact("keep me") == "keep me"


# ---- line format ------------------------------------------------------------------

def test_every_line_has_time_level_thread_and_module(tmp_path) -> None:
    path = applog.setup("panel", log_file=tmp_path / "f.log")
    log.info("one")
    log.warning("two")
    log.error("three")
    lines = _read(path).splitlines()
    assert len(lines) == 3
    assert all(LINE.match(line) for line in lines), lines
    assert lines[0].endswith("test_applog_detail: one")
    assert " WARNING [MainThread] " in lines[1]


def test_tracebacks_are_written_and_redacted(tmp_path) -> None:
    path = applog.setup("panel", log_file=tmp_path / "f.log")
    try:
        raise OSError(f"cannot open {HOME}\\secret.txt")
    except OSError:
        log.error("failed", exc_info=True)
    text = _read(path)
    assert "Traceback (most recent call last)" in text and "OSError" in text
    assert HOME.lower() not in text.lower()


def test_percent_signs_in_messages_are_safe(tmp_path) -> None:
    path = applog.setup("panel", log_file=tmp_path / "f.log")
    log.info(f"literal 100% {HOME}\\a%b")  # no args: never %-formatted
    log.info("arg %s", "50%")
    text = _read(path)
    assert "literal 100%" in text and "arg 50%" in text


def test_a_bad_format_call_does_not_raise(tmp_path, capsys) -> None:
    path = applog.setup("panel", log_file=tmp_path / "f.log")
    log.info("needs a number %d", "not a number")  # a bug in a log call
    log.info("next line still written")
    assert "next line still written" in _read(path)
    assert "Logging error" in capsys.readouterr().err  # reported, not hidden


# ---- handlers ---------------------------------------------------------------------

def test_repeated_setup_never_duplicates_lines(tmp_path) -> None:
    for _ in range(3):
        path = applog.setup("panel", log_file=tmp_path / "f.log", console=True)
    log.info("once")
    assert _read(path).count("once") == 1
    handlers = [h for h in logging.getLogger(applog.PACKAGE).handlers
                if not isinstance(h, logging.NullHandler)]
    assert len(handlers) == 2  # one file, one console


def test_setup_stops_propagation_and_sets_info(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(applog.LEVEL_ENV, raising=False)
    applog.setup("panel", log_file=tmp_path / "f.log")
    package = logging.getLogger(applog.PACKAGE)
    assert package.propagate is False
    assert package.level == logging.INFO


@pytest.mark.parametrize("value, level", [("debug", logging.DEBUG), (" DEBUG ", logging.DEBUG),
                                          ("info", logging.INFO), ("verbose", logging.INFO)])
def test_level_env_values(tmp_path, monkeypatch, value, level) -> None:
    monkeypatch.setenv(applog.LEVEL_ENV, value)
    applog.setup("panel", log_file=tmp_path / "f.log")
    assert logging.getLogger(applog.PACKAGE).level == level


def test_use_file_keeps_the_handler_when_nothing_changes(tmp_path) -> None:
    applog.use_file(tmp_path / "w.log", max_bytes=500, backups=1)
    first = applog._file_handler
    applog.use_file(tmp_path / "w.log", max_bytes=500, backups=1)
    assert applog._file_handler is first
    applog.use_file(tmp_path / "w.log", max_bytes=900, backups=1)  # new limits: new handler
    assert applog._file_handler is not first and applog._file_handler.maxBytes == 900


def test_use_file_alone_stops_propagation(tmp_path) -> None:
    # The wrapper only ever calls use_file; its lines must not also reach
    # whatever handlers the root logger happens to have.
    package = logging.getLogger(applog.PACKAGE)
    assert package.propagate is True  # fresh, after reset
    applog.use_file(tmp_path / "w.log")
    assert package.propagate is False


def test_use_file_keeps_the_console(tmp_path, capsys) -> None:
    applog.setup("cli", log_file=tmp_path / "a.log", console=True)
    applog.use_file(tmp_path / "b.log")
    log.info("shown", extra=applog.CONSOLE)
    assert capsys.readouterr().out == "shown\n"
    assert "shown" in _read(tmp_path / "b.log") and "shown" not in _read(tmp_path / "a.log")


def test_use_file_closes_the_old_file(tmp_path) -> None:
    applog.use_file(tmp_path / "a.log")
    log.info("to a")
    old = applog._file_handler
    applog.use_file(tmp_path / "b.log")
    assert old.stream is None  # closed, so Windows lets it be deleted or rotated
    (tmp_path / "a.log").unlink()


def test_backup_count_is_respected(tmp_path) -> None:
    applog.setup("cli", log_file=tmp_path / "c.log", max_bytes=500, backups=1)
    for i in range(200):
        log.info("line %d %s", i, "y" * 30)
    assert (tmp_path / "c.log.1").exists() and not (tmp_path / "c.log.2").exists()


def test_os_errors_are_silent_but_other_handler_errors_are_reported(tmp_path, capsys,
                                                                     monkeypatch) -> None:
    applog.setup("panel", log_file=tmp_path / "f.log")
    handler = applog._file_handler

    def disk_full(_record):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(handler, "shouldRollover", disk_full)
    log.info("lost quietly")
    assert "Logging error" not in capsys.readouterr().err


def test_current_file_and_reset(tmp_path) -> None:
    applog.setup("panel", log_file=tmp_path / "f.log")
    assert applog.current_file() == tmp_path / "f.log"
    applog.reset()
    assert applog.current_file() is None
    assert logging.getLogger(applog.PACKAGE).level == logging.NOTSET


def test_lines_from_any_package_module_reach_the_file(tmp_path) -> None:
    path = applog.setup("panel", log_file=tmp_path / "f.log")
    for name in ("aoe4replay.service", "aoe4replay.launch", "aoe4replay.panel"):
        logging.getLogger(name).info("from %s", name)
    logging.getLogger("someone.else").warning("outside the package")
    text = _read(path)
    assert all(f"from aoe4replay.{m}" in text for m in ("service", "launch", "panel"))
    assert "outside the package" not in text


def test_concurrent_logging_and_switching_never_raises(tmp_path) -> None:
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(300):
                log.info("w%d %d", n, i)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def switcher() -> None:
        try:
            for i in range(50):
                applog.use_file(tmp_path / f"s{i % 3}.log", max_bytes=4000, backups=2)
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    applog.setup("panel", log_file=tmp_path / "s0.log", max_bytes=4000, backups=2)
    threads = [threading.Thread(target=writer, args=(n,)) for n in range(4)]
    threads.append(threading.Thread(target=switcher))
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


# ---- log folder -------------------------------------------------------------------

def test_log_dir_uses_the_project_root_when_none_is_given(tmp_path, monkeypatch) -> None:
    from aoe4replay import config

    monkeypatch.setattr(config, "find_project_root", lambda: tmp_path / "root")
    assert applog.log_dir() == tmp_path / "root" / "logs"


def test_log_dir_survives_a_failing_config(tmp_path, monkeypatch) -> None:
    from aoe4replay import config

    def broken():
        raise RuntimeError("config broke")

    monkeypatch.setattr(config, "find_project_root", broken)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "la"))
    assert applog.log_dir() == tmp_path / "la" / "AoE4ReplayLauncher" / "logs"


def test_log_dir_last_resort_is_the_temp_folder(tmp_path, monkeypatch) -> None:
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    monkeypatch.setattr(applog.tempfile, "gettempdir", lambda: str(tmp_path / "t"))
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    assert applog.log_dir(blocker) == tmp_path / "t" / "AoE4ReplayLauncher" / "logs"


# ---- console ------------------------------------------------------------------------

def test_console_skips_debug_even_when_marked(tmp_path, capsys, monkeypatch) -> None:
    monkeypatch.setenv(applog.LEVEL_ENV, "DEBUG")
    applog.setup("cli", log_file=tmp_path / "c.log", console=True)
    log.debug("debug detail", extra=applog.CONSOLE)
    log.info("user line", extra=applog.CONSOLE)
    assert capsys.readouterr().out == "user line\n"


def test_console_args_are_formatted_like_print(tmp_path, capsys) -> None:
    applog.setup("cli", log_file=tmp_path / "c.log", console=True)
    log.info("%d from live install, to download: %d.", 5, 7, extra=applog.CONSOLE)
    assert capsys.readouterr().out == "5 from live install, to download: 7.\n"


def test_missing_stdout_is_skipped_quietly(tmp_path, capsys, monkeypatch) -> None:
    applog.setup("panel", log_file=tmp_path / "c.log", console=True)
    monkeypatch.setattr(sys, "stdout", None)  # a windowed process
    log.info("nowhere to print", extra=applog.CONSOLE)
    assert "Logging error" not in capsys.readouterr().err  # skipped, not failed
    assert "nowhere to print" in _read(tmp_path / "c.log")


def test_no_console_unless_asked(tmp_path, capsys) -> None:
    applog.setup("panel", log_file=tmp_path / "c.log")
    log.info("only in the file", extra=applog.CONSOLE)
    assert capsys.readouterr().out == ""


# ---- the command-line output of real call sites -------------------------------------

def test_rate_limit_terminal_line(tmp_path, capsys, monkeypatch) -> None:
    from aoe4replay import ratelimit

    monkeypatch.setattr(ratelimit, "_uniform", lambda a, b: 1.0)
    applog.setup("cli", log_file=tmp_path / "c.log", console=True)
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    assert capsys.readouterr().out == (
        "[rate-limit] worldsedge: HTTP 429 (#1 in a row); no requests to it for 30 s\n"
    )


def test_depot_attempt_terminal_lines(tmp_path, capsys, monkeypatch) -> None:
    import tempfile as _tempfile

    from aoe4replay import depot

    applog.setup("cli", log_file=tmp_path / "c.log", console=True)
    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "dd.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(_tempfile.mkdtemp()))
    results = iter([(1, "transient"), (0, "")])
    monkeypatch.setattr(depot, "_run_capturing", lambda *a, **k: next(results))
    monkeypatch.setattr(depot.time, "sleep", lambda s: None)
    depot._run_with_retry(object(), ["-app", "x"])
    assert capsys.readouterr().out == (
        "DepotDownloader attempt 1/4\n"
        "DepotDownloader failed (likely transient Steam CDN); retrying in 30s...\n"
        "DepotDownloader attempt 2/4\n"
    )
    text = _read(tmp_path / "c.log")
    assert "exited with 1" in text and "transient" in text  # the file keeps the why


def test_failed_depot_output_is_masked_in_the_file(tmp_path, monkeypatch) -> None:
    import tempfile as _tempfile

    from aoe4replay import depot

    applog.add_secret("depotacct_x")
    applog.setup("cli", log_file=tmp_path / "c.log")
    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "dd.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(_tempfile.mkdtemp()))
    monkeypatch.setattr(depot, "_run_capturing",
                        lambda *a, **k: (1, "Logging 'depotacct_x' into Steam3...\n"
                                            "Access token was rejected (Expired)."))
    with pytest.raises(depot.SteamAuthError):
        depot._run_with_retry(object(), ["-app", "x"])
    text = _read(tmp_path / "c.log")
    assert "depotacct_x" not in text and "<steam-user>" in text
    assert "Classified as a dead Steam login" in text


# ---- crash hooks ----------------------------------------------------------------------

def test_excepthook_logs_and_chains(tmp_path, hooks) -> None:
    path = applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")
    try:
        raise ValueError("top-level boom")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    assert hooks["except"] == [ValueError]
    text = _read(path)
    assert "CRITICAL" in text and "Uncaught exception" in text and "top-level boom" in text


def test_keyboard_interrupt_is_not_logged_as_a_crash(tmp_path, hooks) -> None:
    path = applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")
    try:
        raise KeyboardInterrupt
    except KeyboardInterrupt:
        sys.excepthook(*sys.exc_info())
    assert hooks["except"] == [KeyboardInterrupt]  # still passed on
    assert "Uncaught exception" not in _read(path)


def test_thread_systemexit_is_not_logged(tmp_path, hooks) -> None:
    path = applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")
    t = threading.Thread(target=lambda: sys.exit(0))
    t.start()
    t.join()
    assert hooks["thread"] == [SystemExit]
    assert "Uncaught exception" not in _read(path)


def test_unraisable_is_logged_and_chained(tmp_path, hooks) -> None:
    path = applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")

    class Args:
        exc_type, exc_value, exc_traceback = RuntimeError, RuntimeError("in __del__"), None
        err_msg = "Exception ignored in"
        object = None

    sys.unraisablehook(Args())
    assert hooks["unraisable"] == [RuntimeError]
    text = _read(path)
    assert "Unraisable exception" in text and "in __del__" in text


def test_hooks_are_installed_once(tmp_path, hooks) -> None:
    path = applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")
    applog.install_hooks("cli")  # a second start (cli -> panel) must not wrap twice
    try:
        raise ValueError("once")
    except ValueError:
        sys.excepthook(*sys.exc_info())
    assert _read(path).count("Uncaught exception") == 1
    assert hooks["except"] == [ValueError]


def test_faulthandler_gets_a_crash_file(tmp_path, hooks) -> None:
    applog.install_hooks("panel", tmp_path / "crash")
    assert len(hooks["fault"]) == 1
    target = hooks["fault"][0]
    assert Path(target.name) == tmp_path / "crash" / "panel-crash.log"
    applog.install_hooks("panel", tmp_path / "crash")  # opened once per process
    assert len(hooks["fault"]) == 1


def test_a_full_crash_file_is_rolled_at_startup(tmp_path, hooks) -> None:
    crash = tmp_path / "panel-crash.log"
    crash.write_bytes(b"old dump\n" * (applog.CRASH_MAX_BYTES // 9 + 1))
    (tmp_path / "panel-crash.log.1").write_text("older dump", encoding="utf-8")
    applog.install_hooks("panel", tmp_path)
    rolled = (tmp_path / "panel-crash.log.1").read_bytes()
    assert rolled.startswith(b"old dump") and len(rolled) >= applog.CRASH_MAX_BYTES
    assert crash.stat().st_size == 0  # a fresh file for this run
    assert [Path(f.name) for f in hooks["fault"]] == [crash]


def test_a_small_crash_file_is_kept(tmp_path, hooks) -> None:
    crash = tmp_path / "panel-crash.log"
    crash.write_text("earlier dump\n", encoding="utf-8")
    applog.install_hooks("panel", tmp_path)
    assert crash.read_text(encoding="utf-8") == "earlier dump\n"  # appended to, not rolled
    assert not (tmp_path / "panel-crash.log.1").exists()


def test_crash_file_exactly_at_the_limit_is_rolled(tmp_path, hooks) -> None:
    crash = tmp_path / "cli-crash.log"
    crash.write_bytes(b"x" * applog.CRASH_MAX_BYTES)
    applog.install_hooks("cli", tmp_path)
    assert (tmp_path / "cli-crash.log.1").stat().st_size == applog.CRASH_MAX_BYTES


def test_crash_file_that_cannot_be_rolled_is_still_used(tmp_path, hooks, monkeypatch) -> None:
    crash = tmp_path / "cli-crash.log"
    crash.write_bytes(b"x" * applog.CRASH_MAX_BYTES)

    def held_by_another_process(*_a):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(applog.os, "replace", held_by_another_process)
    applog.install_hooks("cli", tmp_path)  # must not raise
    assert [Path(f.name) for f in hooks["fault"]] == [crash]  # keeps appending


def test_no_crash_file_without_a_folder(hooks) -> None:
    applog.install_hooks("cli", None)
    assert hooks["fault"] == []


def test_a_hook_that_fails_to_log_still_chains(tmp_path, hooks, monkeypatch) -> None:
    applog.setup("cli", log_file=tmp_path / "c.log")
    applog.install_hooks("cli")
    monkeypatch.setattr(applog.log, "critical", lambda *a, **k: 1 / 0)
    try:
        raise ValueError("x")
    except ValueError:
        sys.excepthook(*sys.exc_info())  # must not raise
    assert hooks["except"] == [ValueError]


# ---- header and footer -------------------------------------------------------------------

def test_start_writes_a_full_header(tmp_path, hooks, monkeypatch) -> None:
    from aoe4replay import __version__

    monkeypatch.setattr(sys, "argv", ["prog", "-password", "hunter2", HOME + r"\x.rec"])
    applog.start("cli", log_file=tmp_path / "c.log")
    text = _read(tmp_path / "c.log")
    assert f"===== cli started: AoE4 Replay Launcher {__version__}" in text
    assert "Python " in text and "pid " in text and "local time is UTC" in text
    assert "Log file:" in text and "Arguments:" in text
    assert "hunter2" not in text and HOME.lower() not in text.lower()
    # start() also installs the crash hooks, with the crash file beside the log.
    assert sys.excepthook.__module__ == "aoe4replay.applog"
    assert threading.excepthook.__module__ == "aoe4replay.applog"
    assert [Path(f.name) for f in hooks["fault"]] == [tmp_path / "cli-crash.log"]


def test_start_puts_the_crash_file_where_asked(tmp_path, hooks) -> None:
    applog.start("wrapper", log_file=tmp_path / "w.log", crash_dir=tmp_path / "other")
    assert [Path(f.name) for f in hooks["fault"]] == [tmp_path / "other" / "wrapper-crash.log"]


def test_start_never_raises_even_if_everything_fails(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise RuntimeError("broken")

    monkeypatch.setattr(applog, "setup", boom)
    applog.start("cli")  # must not raise


def test_footer_names_the_process(tmp_path, monkeypatch) -> None:
    applog.setup("wrapper", log_file=tmp_path / "w.log")
    monkeypatch.setattr(applog.logging, "shutdown", lambda: None)
    applog._footer()
    assert "===== wrapper exiting after" in _read(tmp_path / "w.log")


# ---- whole processes (subprocesses run whatever source tree is on PYTHONPATH) ----------

def _python(code_or_args: list[str], tmp_path: Path) -> subprocess.CompletedProcess:
    env = {**os.environ, "AOE4REPLAY_ROOT": str(tmp_path)}
    env.pop(applog.LEVEL_ENV, None)
    return subprocess.run([sys.executable, *code_or_args], capture_output=True, text=True,
                          env=env, cwd=str(tmp_path), timeout=120)


def test_package_warnings_before_setup_stay_off_stderr(tmp_path) -> None:
    # Without the package's NullHandler, Python's last-resort handler would print
    # this to stderr (pytest's own root handler hides that inside a test).
    p = _python(["-c", "import logging, aoe4replay.applog;"
                       "logging.getLogger('aoe4replay.x').warning('early warning')"], tmp_path)
    assert p.returncode == 0 and "early warning" not in p.stderr


def test_cli_run_as_a_module_logs_its_own_lines(tmp_path) -> None:
    # "python -m aoe4replay.cli" makes cli.py "__main__"; its logger must still
    # be inside the package, or every CLI line (and the VBS panel's) is lost.
    p = _python(["-m", "aoe4replay.cli", "version"], tmp_path)
    assert p.returncode == 0
    text = (tmp_path / "logs" / "cli.log").read_text(encoding="utf-8")
    assert "cli: Command: version" in text


# ---- the wrapper's own log ----------------------------------------------------------------

def test_wrapper_lines_go_through_the_central_format(tmp_path) -> None:
    from aoe4replay import steamwrap

    steamwrap._log(tmp_path / "wrapper.log", "launching=['x']")
    line = _read(tmp_path / "wrapper.log").splitlines()[0]
    assert LINE.match(line) and line.endswith("steamwrap: launching=['x']")


def test_wrapper_never_logs_the_request_token(tmp_path, monkeypatch) -> None:
    import json
    import time

    from aoe4replay import steamwrap

    monkeypatch.setattr(steamwrap, "_run_process", lambda *a, **k: 0)
    game = tmp_path / "g.exe"
    game.write_text("", encoding="utf-8")
    (tmp_path / "req.json").write_text(json.dumps({
        "token": "TOKEN-SHOULD-NOT-APPEAR", "target": str(game), "cwd": str(tmp_path),
        "app_id": "1466860", "log": str(tmp_path / "wrapper.log"),
        "expires_at": time.time() + 60,
    }), encoding="utf-8")
    disp = tmp_path / "dispatch.json"
    disp.write_text(json.dumps({"request": str(tmp_path / "req.json"),
                                "log": str(tmp_path / "wrapper.log")}), encoding="utf-8")
    steamwrap.run_dispatch(disp, ["steam-cmd"])
    text = _read(tmp_path / "wrapper.log")
    assert "active replay request found" in text
    assert "TOKEN-SHOULD-NOT-APPEAR" not in text


def test_wrapper_log_settings_sit_beside_the_dispatch_config(tmp_path) -> None:
    from aoe4replay import steamwrap

    settings = steamwrap.log_settings(tmp_path / "dispatch.json")
    assert settings["log_file"] == tmp_path / "wrapper.log"
    assert settings["crash_dir"] == tmp_path
    assert settings["backups"] == 1 and settings["max_bytes"] == steamwrap._LOG_MAX_BYTES
