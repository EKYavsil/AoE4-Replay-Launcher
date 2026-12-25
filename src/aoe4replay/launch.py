"""Launching Age of Empires IV replay builds.

Current replays use Steam's normal ``-applaunch`` path. Reconstructed old builds
use a persistent Steam LaunchOptions wrapper so Steam still creates the official
AoE4 app session (env/ticket) while the wrapper starts the cached historical
executable. Old builds are still launched through RunAsDate so date-limited
middleware licenses accept them.
"""

from __future__ import annotations

import contextlib
import csv
import ctypes
import filecmp
import functools
import json
import logging
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import gamelog, replaymods, steamwrap, tools
from .applog import CONSOLE
from .config import Config

log = logging.getLogger(__name__)

# The game executable only. EssenceEditor.exe (the content editor) is deliberately
# excluded — it is not the replay target.
_EXE_CANDIDATES = ("RelicCardinal.exe", "AoE4.exe")
_GAME_IMAGE = "RelicCardinal.exe"
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)  # no console pop-ups under pythonw
# How long to wait for the game to appear (Steam's registry Running flag going 1)
# after we ask Steam to launch it, before giving up. The subsequent wait for it to
# exit is unbounded — a replay can run a long time.
_GAME_APPEAR_TIMEOUT = 180
_UPDATE_REQUIRED = 2  # in the StateFlags of Steam's appmanifest
# While a replay plays, how often to check that Steam is still there to report its end.
_STEAM_GONE_CHECK_MS = 30_000
# Steam writes localconfig.vdf as it shuts down; on some machines the process leaves
# the task list a moment before that flush lands on disk. Wait this long after Steam
# is gone before writing our LaunchOptions, so Steam's trailing flush can't overwrite
# (clobber) it. The whole one-time-restart install relies on this write surviving.
_STEAM_SHUTDOWN_SETTLE = 5
# A one-shot active replay request is consumed within seconds of the steam
# -applaunch that triggers the wrapper. Expire it quickly so a launcher that died
# mid-launch can't make a later normal Play open the wrong (old) build.
_REQUEST_TTL_SECONDS = 180


class _FixedFileInfo(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint32) for n in (
        "dwSignature", "dwStrucVersion", "dwFileVersionMS", "dwFileVersionLS",
        "dwProductVersionMS", "dwProductVersionLS", "dwFileFlagsMask", "dwFileFlags",
        "dwFileOS", "dwFileType", "dwFileSubtype", "dwFileDateMS", "dwFileDateLS",
    )]


def _exe_build_number(path: Path) -> int | None:
    """Build component of a Windows exe's file version (e.g. 10604 for 16.2.10604.0)."""
    from ctypes import wintypes

    ver = ctypes.WinDLL("version")
    size = ver.GetFileVersionInfoSizeW(str(path), None)
    if not size:
        return None
    buf = ctypes.create_string_buffer(size)
    if not ver.GetFileVersionInfoW(str(path), 0, size, buf):
        return None
    ptr = ctypes.c_void_p()
    length = wintypes.UINT()
    if not ver.VerQueryValueW(buf, "\\", ctypes.byref(ptr), ctypes.byref(length)) or not ptr.value:
        return None
    info = ctypes.cast(ptr, ctypes.POINTER(_FixedFileInfo)).contents
    return (info.dwFileVersionLS >> 16) & 0xFFFF


def installed_game_version(cfg: Config) -> int | None:
    """Build number of the installed RelicCardinal.exe, or None if unavailable.

    Matches a replay's :func:`replay.read_version`, so an equal value means the
    replay was recorded on the build that is currently installed.
    """
    try:
        exe = find_executable(cfg.steam_install)
    except FileNotFoundError:
        return None
    try:
        return _exe_build_number(exe)
    except OSError:
        return None


def game_update_pending(cfg: Config) -> bool:
    """True if Steam knows of a game update it has not installed yet.

    Steam can put one off for many hours, but installs it before it opens the
    game. Anything unreadable counts as no update.
    """
    manifest = Path(cfg.steam_install).parent.parent / f"appmanifest_{cfg.app_id}.acf"
    try:
        text = manifest.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    flags = re.search(r'"StateFlags"\s+"(\d+)"', text)
    return flags is not None and bool(int(flags.group(1)) & _UPDATE_REQUIRED)


def find_executable(install_dir: Path) -> Path:
    """Locate the AoE4 executable inside a launch build."""
    install_dir = Path(install_dir)
    for name in _EXE_CANDIDATES:
        hit = next(install_dir.rglob(name), None)
        if hit:
            return hit
    # No loose "any Age/Relic .exe" fallback: it could pick the editor or a
    # telemetry tool. Fail clearly instead of launching the wrong executable.
    raise FileNotFoundError(
        f"Could not find the AoE4 executable (RelicCardinal.exe) under '{install_dir}'."
    )


def _process_running(image: str) -> bool:
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {image}", "/NH"],
        check=False, capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
    ).stdout
    return image.lower() in out.lower()


def is_game_running() -> bool:
    """True if the AoE4 executable is currently running."""
    return _process_running(_GAME_IMAGE)


def _game_pids() -> set[int]:
    """Process ids of every running game executable (normally zero or one)."""
    out = subprocess.run(
        ["tasklist", "/FI", f"IMAGENAME eq {_GAME_IMAGE}", "/FO", "CSV", "/NH"],
        check=False, capture_output=True, text=True,
        encoding="utf-8", errors="replace", creationflags=_NO_WINDOW,
    ).stdout
    pids: set[int] = set()
    for row in csv.reader(out.splitlines()):
        # "RelicCardinal.exe","3660","Console","1","3,224,528 K"; tasklist prints
        # an INFO line instead when nothing matches, which this skips.
        if len(row) >= 2 and row[0].lower() == _GAME_IMAGE.lower() and row[1].isdigit():
            pids.add(int(row[1]))
    return pids


_WM_CLOSE = 0x0010
_GW_OWNER = 4


def request_game_close() -> bool:
    """Ask the running game to close the way the user would: by closing its
    window. Returns True if the request reached at least one game window.

    ``WM_CLOSE`` is what the window's ✕ and the taskbar's "Close window" send;
    the game answers it with its own orderly ``quit()`` (logged as
    ``Requesting game quit with reason: Presentation``) and exits within seconds
    — observed in every session on disk. Only top-level visible windows owned by
    a ``RelicCardinal.exe`` process are addressed. Nothing is ever terminated:
    if the game ignores the request, it stays open.
    """
    if os.name != "nt":
        return False
    pids = _game_pids()
    if not pids:
        return False
    # A private handle on user32, not the shared ctypes.windll one: the
    # prototypes declared below must neither leak into the panel's own calls
    # nor be overwritten by them.
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    enum_proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [enum_proc, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.PostMessageW.restype = wintypes.BOOL

    targets: list[int] = []

    def collect(hwnd, _lparam):
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if (
            pid.value in pids
            and user32.IsWindowVisible(hwnd)
            and not user32.GetWindow(hwnd, _GW_OWNER)  # top-level, not a dialog
        ):
            targets.append(hwnd)
        return True

    user32.EnumWindows(enum_proc(collect), 0)
    sent = sum(1 for hwnd in targets if user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0))
    log.info("Asked the game to close (%d window(s) of process(es) %s).",
             sent, sorted(pids), extra=CONSOLE)
    return sent > 0


def _start_replay_end_watcher(
    cfg: Config,
    replay_name: str,
    on_replay_end: Callable[[], None] | None,
    on_close_failed: Callable[[], None] | None,
) -> gamelog.ReplayEndWatcher | None:
    """Start watching the game's log for the end of this replay — called just
    *before* the launch, so the log's previous contents are already behind it.

    Best-effort: if it cannot start, the replay plays exactly as it always has
    and the game is simply left open at the end.
    """
    try:
        return gamelog.ReplayEndWatcher(
            cfg.documents / gamelog.LOG_NAME,
            replay_name,
            close_game=request_game_close,
            on_end=on_replay_end,
            on_close_failed=on_close_failed,
        ).start()
    except Exception as exc:  # noqa: BLE001 - auto-close is a convenience, never required
        log.warning("Replay-end watcher not started (%s); the game will stay open at the end.",
                    exc, extra=CONSOLE)
        return None


def steam_app_running(app_id: str) -> bool:
    """True if Steam marks the given app as in-game, read from its registry value
    ``HKCU\\Software\\Valve\\Steam\\Apps\\<app_id>\\Running`` (DWORD 1 while running).

    A plain :mod:`winreg` read — the same mechanism already used to locate the Steam
    install and the active user."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Valve\Steam\Apps\{app_id}"
        ) as key:
            running, _ = winreg.QueryValueEx(key, "Running")
        return int(running) != 0
    except (OSError, ValueError):
        return False


class SteamRunWatcher:
    """Event-driven watch of the Steam "app running" registry value.

    Instead of polling, a daemon thread blocks in ``RegNotifyChangeKeyValue`` — it
    consumes no CPU while idle and wakes the instant Steam flips the value — then
    calls ``on_change(running: bool)`` from that thread. The caller marshals the
    result onto its UI thread. ``stop()`` signals a private event so the blocked
    thread returns and exits cleanly at shutdown.
    """

    _REG_NOTIFY_CHANGE_LAST_SET = 0x0000_0004
    _INFINITE = 0xFFFF_FFFF
    _WAIT_OBJECT_0 = 0

    def __init__(self, app_id: str, on_change) -> None:
        self._app_id = str(app_id)
        self._on_change = on_change
        self._thread: threading.Thread | None = None
        self._stop_event = None  # win32 auto/manual-reset event handle
        self._last_logged: bool | None = None

    def start(self) -> None:
        if self._thread is not None or os.name != "nt":
            return
        kernel32 = ctypes.windll.kernel32
        kernel32.CreateEventW.restype = wintypes.HANDLE
        kernel32.CreateEventW.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR
        ]
        self._stop_event = kernel32.CreateEventW(None, True, False, None)  # manual-reset
        if not self._stop_event:
            log.warning("Game-running watch not started: could not create its stop event")
            return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        if self._stop_event:
            with contextlib.suppress(Exception):
                ctypes.windll.kernel32.SetEvent(wintypes.HANDLE(self._stop_event))

    def _run(self) -> None:
        import winreg

        kernel32 = ctypes.windll.kernel32
        advapi32 = ctypes.windll.advapi32
        advapi32.RegNotifyChangeKeyValue.restype = wintypes.LONG
        advapi32.RegNotifyChangeKeyValue.argtypes = [
            wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL
        ]
        kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
        kernel32.WaitForMultipleObjects.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE), wintypes.BOOL, wintypes.DWORD
        ]
        change_event = kernel32.CreateEventW(None, False, False, None)  # auto-reset
        try:
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                rf"Software\Valve\Steam\Apps\{self._app_id}",
                0,
                winreg.KEY_READ | winreg.KEY_NOTIFY,
            )
        except OSError as exc:
            log.warning("Game-running watch not started: Steam's app key can't be opened (%s)",
                        exc)
            with contextlib.suppress(Exception):
                kernel32.CloseHandle(wintypes.HANDLE(change_event))
            return
        try:
            hkey = wintypes.HANDLE(int(key))
            waits = (wintypes.HANDLE * 2)(change_event, self._stop_event)
            while True:
                rc = advapi32.RegNotifyChangeKeyValue(
                    hkey, False, self._REG_NOTIFY_CHANGE_LAST_SET,
                    wintypes.HANDLE(change_event), True,
                )
                if rc != 0:  # couldn't arm the notification -> stop watching
                    log.warning("Game-running watch stopped: notification error %d", rc)
                    break
                result = kernel32.WaitForMultipleObjects(2, waits, False, self._INFINITE)
                if result != self._WAIT_OBJECT_0:
                    if result != self._WAIT_OBJECT_0 + 1:  # not the stop event: an error
                        log.warning("Game-running watch stopped: wait returned %#x", result)
                    break  # stop event signalled (or an error) -> exit the thread
                try:
                    running = steam_app_running(self._app_id)
                    # Any value under the key wakes this (Steam rewrites several),
                    # so only a real change of state is worth a line.
                    if running != self._last_logged:
                        self._last_logged = running
                        log.info("Steam reports the game %s",
                                 "running" if running else "not running")
                    self._on_change(running)
                except Exception:  # noqa: BLE001 - a UI callback must not end the watch
                    log.warning("Game-running watch callback failed", exc_info=True)
        finally:
            with contextlib.suppress(Exception):
                key.Close()
            with contextlib.suppress(Exception):
                kernel32.CloseHandle(wintypes.HANDLE(change_event))


_WAIT_INFINITE = 0xFFFF_FFFF


def _wait_for_steam_running_state(
    app_id: str, target: bool, timeout: float | None
) -> bool:
    """Block until the app's registry ``Running`` flag equals ``target``, event-driven
    via ``RegNotifyChangeKeyValue`` — the thread sleeps until Steam changes the value,
    so there is no busy polling and no fixed delay. ``timeout`` is seconds, or None to
    wait indefinitely (used while a replay plays). Returns True if the target state was
    reached, False on timeout."""
    if os.name != "nt":
        return False
    if steam_app_running(app_id) == target:
        return True
    import winreg

    kernel32 = ctypes.windll.kernel32
    advapi32 = ctypes.windll.advapi32
    kernel32.CreateEventW.restype = wintypes.HANDLE
    kernel32.CreateEventW.argtypes = [
        wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR
    ]
    kernel32.WaitForSingleObject.restype = wintypes.DWORD
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    advapi32.RegNotifyChangeKeyValue.restype = wintypes.LONG
    advapi32.RegNotifyChangeKeyValue.argtypes = [
        wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD, wintypes.HANDLE, wintypes.BOOL
    ]
    event = kernel32.CreateEventW(None, False, False, None)  # auto-reset
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            rf"Software\Valve\Steam\Apps\{app_id}",
            0,
            winreg.KEY_READ | winreg.KEY_NOTIFY,
        )
    except OSError:
        with contextlib.suppress(Exception):
            kernel32.CloseHandle(wintypes.HANDLE(event))
        return steam_app_running(app_id) == target
    try:
        hkey = wintypes.HANDLE(int(key))
        deadline = None if timeout is None else time.monotonic() + timeout
        while steam_app_running(app_id) != target:
            if deadline is None:
                wait_ms = _WAIT_INFINITE
            else:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                wait_ms = int(remaining * 1000)
            rc = advapi32.RegNotifyChangeKeyValue(
                hkey, False, SteamRunWatcher._REG_NOTIFY_CHANGE_LAST_SET,
                wintypes.HANDLE(event), True,
            )
            if rc != 0:
                break
            if deadline is not None or target:
                kernel32.WaitForSingleObject(wintypes.HANDLE(event), wait_ms)
                continue
            while kernel32.WaitForSingleObject(wintypes.HANDLE(event), _STEAM_GONE_CHECK_MS):
                if not steam_app_running(app_id):
                    break
                # Steam clears the flag; if it was killed, nobody ever will.
                if not _process_running("steam.exe") and not is_game_running():
                    log.warning("Steam and the game are gone; no longer waiting")
                    return True
    finally:
        with contextlib.suppress(Exception):
            key.Close()
        with contextlib.suppress(Exception):
            kernel32.CloseHandle(wintypes.HANDLE(event))
    return steam_app_running(app_id) == target


def _wait_for_steam_game_session(
    cfg: Config,
    appear_timeout: int = _GAME_APPEAR_TIMEOUT,
    on_started: Callable[[], None] | None = None,
) -> None:
    """Wait for AoE4 to start and then fully stop, entirely from Steam's registry
    ``Running`` flag — event-driven, so no ``tasklist`` polling and no fixed settle.
    The exit wait is unbounded (a replay can run a long time); Steam clears the flag
    a moment after the game closes, which is exactly when a new launch is safe.

    ``on_started`` fires the moment Steam reports the game running, between the
    two waits. Without it the caller cannot tell "still starting" from "playing"
    — both are this one blocking call — and a "Starting the game" line would sit
    on screen for the entire match."""
    began = time.monotonic()
    if not _wait_for_steam_running_state(cfg.app_id, True, appear_timeout):
        log.warning("AoE4 was not observed starting; not waiting.", extra=CONSOLE)
        log.warning("Steam did not report the game running within %d s", appear_timeout)
        return
    log.info("AOE4 is running. Waiting for it to exit...", extra=CONSOLE)
    log.info("Game reported running %.1f s after launch", time.monotonic() - began)
    started = time.monotonic()
    if on_started is not None:
        try:  # a UI hook must not end the session wait
            on_started()
        except Exception:  # noqa: BLE001
            log.warning("on_started hook failed", exc_info=True)
    _wait_for_steam_running_state(cfg.app_id, False, None)
    log.info("Game exited after %.0f s", time.monotonic() - started)


def _steam_logged_in() -> bool:
    """True if a user is signed in to the running Steam client (registry ActiveUser)."""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess"
        ) as key:
            active_user, _ = winreg.QueryValueEx(key, "ActiveUser")
        return int(active_user) != 0
    except (OSError, ValueError):
        return False


def ensure_steam_running(cfg: Config) -> None:
    """Require Steam to be open and signed in. Never auto-starts Steam — the game
    needs the user's own session, so we ask them to open it instead."""
    if _process_running("steam.exe") and _steam_logged_in():
        return
    raise RuntimeError("Please open Steam and log into your account, then try again.")


# --- Steam install / active user discovery (for the LaunchOptions wrapper) -----

def _steam_root(cfg: Config | None = None) -> Path:
    """Steam install root. Prefer the configured steam.exe's folder so every Steam
    operation (shutdown, localconfig, start) targets the *same* client; fall back to
    registry discovery when no override is set."""
    if cfg is not None:
        exe = getattr(cfg, "steam_exe", None)
        if exe is not None:
            root = Path(exe).parent
            if root.is_dir():
                return root
    try:
        import winreg

        for hive, sub, name in (
            (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
        ):
            try:
                with winreg.OpenKey(hive, sub) as handle:
                    value, _ = winreg.QueryValueEx(handle, name)
            except OSError:
                continue
            path = Path(value)
            if path.is_dir():
                return path
    except OSError:
        pass
    return Path(r"C:\Program Files (x86)\Steam")


def _active_user_id() -> str:
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam\ActiveProcess"
        ) as key:
            active_user, _ = winreg.QueryValueEx(key, "ActiveUser")
        user_id = str(int(active_user))
        if user_id != "0":
            return user_id
    except (OSError, ValueError):
        pass
    raise RuntimeError("Please open Steam and log into your account, then try again.")


def _localconfig_path(cfg: Config | None = None) -> Path:
    return _steam_root(cfg) / "userdata" / _active_user_id() / "config" / "localconfig.vdf"


# --- wrapper runtime paths ----------------------------------------------------

def _steam_wrapper_root(cfg: Config) -> Path:
    # A stable location OUTSIDE the (deletable) app folder, so the shim and its
    # config survive even if the user deletes the launcher — keeping normal Play
    # working. Independent of the portable app's RootAppDir.
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    return Path(base) / "AoE4ReplayLauncher" / "steam_wrapper"


def _steam_wrapper_dispatch_config(cfg: Config) -> Path:
    return _steam_wrapper_root(cfg) / "dispatch.json"


def _steam_wrapper_request(cfg: Config) -> Path:
    return _steam_wrapper_root(cfg) / "active_request.json"


# --- one-time Steam restart (LaunchOptions are only read on Steam start) -------

def _shutdown_steam(
    cfg: Config | None = None, timeout: int = 60, settle: float = _STEAM_SHUTDOWN_SETTLE
) -> None:
    steam = _steam_root(cfg) / "steam.exe"
    log.info("Asking Steam to shut down")
    if steam.is_file():
        subprocess.run([str(steam), "-shutdown"], check=False, creationflags=_NO_WINDOW)
    began = time.time()
    deadline = began + timeout
    while time.time() < deadline:
        if not _process_running("steam.exe"):
            log.info("Steam closed after %.0f s", time.time() - began)
            time.sleep(settle)  # let Steam's trailing localconfig flush land before we write
            return
        time.sleep(1)
    log.error("Steam did not close within %d s", timeout)
    raise RuntimeError("Steam did not close in time. Close Steam manually and try again.")


def _start_steam(cfg: Config) -> None:
    if not cfg.steam_exe.is_file():
        raise FileNotFoundError(f"steam.exe was not found: {cfg.steam_exe}")
    log.info("Starting Steam")
    subprocess.Popen([str(cfg.steam_exe)], creationflags=_NO_WINDOW)


def _wait_for_steam_ready(timeout: int = 180) -> None:
    began = time.time()
    deadline = began + timeout
    while time.time() < deadline:
        if _process_running("steam.exe") and _steam_logged_in():
            log.info("Steam is running and signed in after %.0f s", time.time() - began)
            return
        time.sleep(1)
    log.warning("Steam was not running and signed in within %d s", timeout)
    # The usual cause is simply that the user hasn't picked their account in Steam's
    # sign-in window yet — the connection is fine, Steam just isn't signed in. Say so
    # (not "connection failed") and tell them how to continue.
    raise RuntimeError(
        "Steam restarted but no account is signed in yet. Sign in to Steam "
        "(select your account if the picker appears), then click Play again."
    )


# --- minimal VDF parser/formatter for localconfig.vdf -------------------------

def _tokenise_vdf(text: str) -> list[str]:
    tokens: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch in "{}":
            tokens.append(ch)
            i += 1
            continue
        if ch == '"':
            i += 1
            buf: list[str] = []
            while i < n:
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    buf.append(text[i + 1])
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            tokens.append("".join(buf))
            continue
        start = i
        while i < n and not text[i].isspace() and text[i] not in "{}":
            i += 1
        tokens.append(text[start:i])
    return tokens


def _parse_vdf(text: str) -> tuple[str, dict]:
    tokens = _tokenise_vdf(text)
    pos = 0

    def take() -> str:
        nonlocal pos
        if pos >= len(tokens):
            raise ValueError("Unexpected end of VDF")
        value = tokens[pos]
        pos += 1
        return value

    def parse_obj() -> dict:
        node: dict[str, str | dict] = {}
        while pos < len(tokens):
            key = take()
            if key == "}":
                return node
            value = take()
            if value == "{":
                node[key] = parse_obj()
            elif value == "}":
                raise ValueError("Unexpected VDF block close")
            else:
                node[key] = value
        return node

    root = take()
    if take() != "{":
        raise ValueError("VDF root is not an object")
    return root, parse_obj()


def _quote_vdf(value: object) -> str:
    text = str(value)
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _format_vdf(root: str, node: dict) -> str:
    lines = [_quote_vdf(root), "{"]

    def emit(obj: dict, indent: int) -> None:
        pad = "\t" * indent
        for key, value in obj.items():
            if isinstance(value, dict):
                lines.append(f"{pad}{_quote_vdf(key)}")
                lines.append(f"{pad}{{")
                emit(value, indent + 1)
                lines.append(f"{pad}}}")
            else:
                lines.append(f"{pad}{_quote_vdf(key)}\t\t{_quote_vdf(value)}")

    emit(node, 1)
    lines.append("}")
    return "\n".join(lines) + "\n"


def _ci_get(node: dict, key: str) -> object | None:
    """Look up ``key`` case-insensitively (Steam's VDF keys are case-insensitive, so
    the file may hold "Apps" where we look for "apps")."""
    if key in node:
        return node[key]
    lowered = key.lower()
    for existing_key, value in node.items():
        if existing_key.lower() == lowered:
            return value
    return None


def _child(node: dict, key: str) -> dict:
    # Reuse an existing sub-dict of any case (e.g. "Apps" vs "apps") instead of
    # creating a parallel mis-cased section that Steam would write/read separately
    # from ours — that mismatch silently drops our LaunchOptions.
    value = _ci_get(node, key)
    if not isinstance(value, dict):
        value = {}
        node[key] = value
    return value


def _replace_with_retry(tmp: Path, path: Path, *, attempts: int = 40, delay: float = 0.02) -> None:
    """``os.replace``, retried on Windows' transient PermissionError when two
    launcher instances race to replace the same %LocalAppData% file at once."""
    for attempt in range(attempts):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def _write_text_atomic(path: Path, text: str, encoding: str = "utf-8") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique temp name: two launcher instances share %LocalAppData% and could write
    # the same file at once. A fixed .tmp would let them clobber each other mid-write;
    # per-writer temps keep os.replace atomic (last writer wins on the final file).
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        with tmp.open("w", encoding=encoding) as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        _replace_with_retry(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


def _write_json_atomic(path: Path, data: dict) -> None:
    _write_text_atomic(path, json.dumps(data, indent=2) + "\n")


def _set_launch_options(localconfig: Path, app_id: str, launch_options: str) -> None:
    root, data = _parse_vdf(localconfig.read_text(encoding="utf-8", errors="replace"))
    apps = _child(_child(_child(data, "Software"), "Valve"), "Steam")
    app = _child(_child(apps, "apps"), app_id)
    # Update the existing LaunchOptions key in whatever case Steam wrote it, so we don't
    # leave a duplicate (e.g. "launchoptions" + "LaunchOptions") that Steam may ignore.
    lo_key = next((k for k in app if k.lower() == "launchoptions"), "LaunchOptions")
    app[lo_key] = launch_options
    new_text = _format_vdf(root, data)
    # Safety net for the app's backbone: never hand Steam a file we can't reproduce.
    # Re-parse our own output and confirm it round-trips to exactly the data we meant
    # to write. This catches any formatter/parser defect *before* it could corrupt the
    # user's Steam config — a write that wouldn't round-trip is refused, not applied.
    try:
        root2, data2 = _parse_vdf(new_text)
    except ValueError as exc:
        raise RuntimeError(f"Refusing to write a malformed localconfig.vdf ({exc}).") from exc
    if root2 != root or data2 != data:
        raise RuntimeError(
            "Refusing to write localconfig.vdf: the rewrite did not round-trip cleanly."
        )
    _write_text_atomic(localconfig, new_text)


def _get_launch_options(localconfig: Path, app_id: str) -> str:
    try:
        _root, data = _parse_vdf(localconfig.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return ""  # unreadable/malformed -> treat as "no launch options", never crash
    node: object = data
    for key in ("Software", "Valve", "Steam", "apps", app_id):
        if not isinstance(node, dict):
            return ""
        node = _ci_get(node, key)  # case-insensitive, matching how Steam reads/writes
    if isinstance(node, dict):
        value = _ci_get(node, "LaunchOptions")
        return str(value) if value is not None else ""
    return ""


# --- LaunchOptions invocation + sanitising ------------------------------------

def _quote_arg(path: Path | str) -> str:
    text = str(path)
    return '"' + text.replace('"', '\\"') + '"'


def _dispatcher_prefix(config_path: Path) -> str:
    """The launcher's dispatch invocation, minus the trailing ``%command%``.

    This is what actually runs the dispatcher (the frozen exe, or the dev module).
    The shim prepends it to Steam's command when the launcher is present.
    """
    if getattr(sys, "frozen", False):
        exe = _quote_arg(Path(sys.executable))
        return f"{exe} --steam-wrapper-dispatch {_quote_arg(config_path)}"
    python = Path(sys.executable).with_name("pythonw.exe")
    if not python.is_file():
        python = Path(sys.executable)
    return f"{_quote_arg(python)} -m aoe4replay.steamwrap --dispatch {_quote_arg(config_path)}"


def _bundled_shim_path() -> Path | None:
    """The steamshim.exe shipped with the build (frozen bundle, or source tree)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "steamshim.exe"
        return candidate if candidate.is_file() else None
    candidate = Path(__file__).resolve().parents[2] / "packaging" / "steamshim.exe"
    return candidate if candidate.is_file() else None


def _shim_exe_path(cfg: Config) -> Path:
    return _steam_wrapper_root(cfg) / "steamshim.exe"


def _shim_check_path() -> str:
    """The file whose existence tells the shim this launcher is still there.

    Packaged builds check their own exe. A source install checks the wrapper
    module the dispatcher imports, so deleting the source folder turns Steam
    launches back into plain normal Play rather than a failing dispatcher.
    """
    if getattr(sys, "frozen", False):
        return str(Path(sys.executable))
    return str(Path(steamwrap.__file__).resolve())


def _deploy_shim(cfg: Config) -> Path | None:
    """Copy the shim into the stable %LocalAppData% dir; return its path, or None.

    Used whenever this launcher has a shim to offer: always in a packaged build,
    and in a source install once ``packaging/steamshim.exe`` has been built. The
    launch options then stay short (Steam cuts long ones) whatever folder the
    launcher lives in, and survive the launcher being deleted. Without a shim the
    direct dispatcher invocation is used instead.
    """
    src = _bundled_shim_path()
    if src is None:
        return None
    dst = _shim_exe_path(cfg)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if not dst.is_file() or dst.stat().st_size != src.stat().st_size:
            shutil.copyfile(src, dst)
            log.info("Steam shim copied to the wrapper folder")
    except OSError:
        log.warning("Could not copy the Steam shim; using the direct dispatcher", exc_info=True)
        return None
    return dst


def _write_shim_cfg(cfg: Config, check_path: str, prefix: str) -> None:
    """Write the shim config: line 1 = existence check, line 2 = dispatcher prefix.

    UTF-16LE so non-ASCII paths (e.g. localized user folders) round-trip; the shim
    reads it back as wide chars.
    """
    path = _steam_wrapper_root(cfg) / "shim.cfg"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_text(f"{check_path}\n{prefix}\n", encoding="utf-16-le")
        _replace_with_retry(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            tmp.unlink()
        raise


#: Steam keeps a game's launch options in a fixed buffer and cuts anything past
#: about 259 bytes (UTF-8), ``%command%`` first, which stops normal Play from
#: working. Ours must stay under that, with a few bytes to spare.
_LAUNCH_OPTIONS_MAX_BYTES = 255

# Shared with the dispatcher, which must recognise the same forms at launch time.
_WRAPPER_MARKERS = steamwrap.WRAPPER_MARKERS


def _is_dispatch_launch_options(value: str) -> bool:
    return (
        "--steam-wrapper-dispatch" in value
        or ("aoe4replay.steamwrap" in value and "--dispatch" in value)
        or "steamshim.exe" in value.lower()
    )


def _is_replay_wrapper_launch_options(value: str, desired: str = "") -> bool:
    """True if ``value`` is one of our wrapper invocations rather than the user's
    own launch options. Besides the current forms this catches older or foreign
    spellings, and one Steam cut short (a leading part of ``desired``), so none
    of them is ever kept and replayed as the user's options."""
    if _is_dispatch_launch_options(value):
        return True
    if steamwrap.looks_like_wrapper(value):
        return True
    text = value.strip()
    return bool(desired) and len(text) >= 8 and desired.startswith(text)


def _launch_options_size(value: str) -> int:
    return len(value.encode("utf-8"))


def _launch_options_too_long_message(size: int) -> str:
    return (
        "The launcher's folder path is too long for Steam's launch options "
        f"({size} of the {_LAUNCH_OPTIONS_MAX_BYTES} characters Steam keeps). Steam "
        "would cut it short, and the game would then not start at all. Move the "
        "launcher to a shorter folder, for example C:\\AoE4ReplayLauncher, and try again."
    )


def _sanitize_original_launch_options(value: str) -> str:
    text = str(value or "").strip()
    lowered = text.lower()
    if _is_replay_wrapper_launch_options(text):
        return ""
    if "-replay" in lowered and "playback:" in lowered:
        return ""
    return text


# --- dispatch config + active replay request ----------------------------------

def _read_dispatch_config(cfg: Config) -> dict:
    path = _steam_wrapper_dispatch_config(cfg)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_dispatch_config(cfg: Config, original_launch_options: str) -> Path:
    root = _steam_wrapper_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    path = _steam_wrapper_dispatch_config(cfg)
    _write_json_atomic(
        path,
        {
            "mode": "dispatch",
            "app_id": cfg.app_id,
            "request": str(_steam_wrapper_request(cfg)),
            "log": str(root / "wrapper.log"),
            "original_launch_options": original_launch_options,
        },
    )
    return path


def _write_active_replay_request(
    cfg: Config,
    launch_dir: Path,
    exe: Path,
    replay_name: str,
    dev: bool,
    runasdate_exe: Path | None = None,
    runasdate_when: datetime | None = None,
) -> Path:
    root = _steam_wrapper_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    game_args = ["-replay", f"playback:{replay_name}"]
    if dev:
        game_args = ["-dev", *game_args]
    path = _steam_wrapper_request(cfg)
    now = time.time()
    request: dict = {
        "token": uuid.uuid4().hex,
        "target": str(exe),
        "cwd": str(launch_dir),
        "app_id": cfg.app_id,
        "game_args": game_args,
        "log": str(root / "wrapper.log"),
        "created_at": now,
        "expires_at": now + _REQUEST_TTL_SECONDS,  # short TTL: no stale-request hijack
    }
    if runasdate_exe is not None and runasdate_when is not None:
        # Same date/time format the launcher has always passed to RunAsDate.
        request["runasdate"] = {
            "exe": str(runasdate_exe),
            "date": runasdate_when.strftime("%d/%m/%Y"),
            "time": runasdate_when.strftime("%H:%M:%S"),
        }
    _write_json_atomic(path, request)
    log.info("Replay request written for the wrapper (valid %d s, %s)",
             _REQUEST_TTL_SECONDS, "with RunAsDate" if "runasdate" in request else "no RunAsDate")
    return path


def _clear_active_replay_request(cfg: Config) -> None:
    with contextlib.suppress(OSError):
        _steam_wrapper_request(cfg).unlink()


def _ensure_steam_wrapper_integration(cfg: Config) -> bool:
    """Install/update the persistent Steam LaunchOptions wrapper.

    Returns True when Steam had to be restarted so the changed LaunchOptions are
    loaded. Once installed, replay launches only write ``active_request.json`` and
    call ``steam -applaunch``; no Steam restart is needed.
    """
    localconfig = _localconfig_path(cfg)
    if not localconfig.is_file():
        raise FileNotFoundError(f"Steam localconfig.vdf was not found: {localconfig}")

    dispatch_config = _steam_wrapper_dispatch_config(cfg)
    prefix = _dispatcher_prefix(dispatch_config)
    shim = _deploy_shim(cfg)
    if shim is not None:
        # LaunchOptions points at the stable shim: it forwards to the launcher when
        # present, or passes Steam's command straight through if the app was deleted
        # (so normal Play never breaks).
        _write_shim_cfg(cfg, _shim_check_path(), prefix)
        desired = f"{_quote_arg(shim)} %command%"
    else:
        desired = f"{prefix} %command%"
    current = _get_launch_options(localconfig, cfg.app_id)
    existing = _read_dispatch_config(cfg)
    ours = _is_replay_wrapper_launch_options(current, desired)
    if ours:
        original = _sanitize_original_launch_options(
            str(existing.get("original_launch_options") or "")
        )
    else:
        original = _sanitize_original_launch_options(current)

    _write_dispatch_config(cfg, original)
    # Whether options exist, not their text: they are the user's own settings.
    log.info(
        "Steam wrapper: launch options %s; the user's own options are %s; via %s",
        "already point at the wrapper" if current == desired else (
            "point at an older wrapper" if ours else "need the wrapper added"
        ),
        "set" if original else "empty", "the shim" if shim is not None else "the dispatcher",
    )
    if current == desired:
        return False

    size = _launch_options_size(desired)
    if size > _LAUNCH_OPTIONS_MAX_BYTES:
        # Refused before Steam is touched: no restart and no write, so whatever
        # the launch options are now (normal Play included) keeps working.
        log.warning("Steam wrapper launch options would be %d bytes (limit %d); not installing",
                    size, _LAUNCH_OPTIONS_MAX_BYTES)
        raise RuntimeError(_launch_options_too_long_message(size))

    log.info("Installing Steam replay wrapper integration (one-time Steam restart)...",
             extra=CONSOLE)
    # Escalate the post-shutdown settle on the retry: a slow (e.g. HDD) Steam disk can
    # flush localconfig later than the first wait, so give the second attempt a wider
    # window before deciding Steam keeps clobbering the write.
    for settle in (_STEAM_SHUTDOWN_SETTLE, _STEAM_SHUTDOWN_SETTLE + 7):
        _shutdown_steam(cfg, settle=settle)
        # Always bring Steam back, even if writing LaunchOptions fails — otherwise a
        # failed write would leave Steam closed and the user stuck reopening it.
        try:
            _set_launch_options(localconfig, cfg.app_id, desired)
        except PermissionError as exc:
            # finally still runs (Steam restarts); turn the raw "Access is denied" into
            # something the user can act on — this is almost always Steam running as
            # administrator, a read-only config, or antivirus locking the file.
            raise RuntimeError(
                "Couldn't write Steam's launch options — access denied. This usually "
                "means Steam is running as administrator (close it and start it "
                "normally), the config file is read-only, or antivirus is blocking it. "
                "You can also set it manually: Age of Empires IV → Properties → "
                "Launch Options."
            ) from exc
        finally:
            _start_steam(cfg)
        _wait_for_steam_ready()
        # The user may sign into a different account at Steam's picker; re-resolve so we
        # verify against whatever account Steam came back on (and, on a retry, write to
        # it). Then confirm the write actually stuck — on some machines Steam's shutdown
        # flush lands after ours and clobbers it, so retry once if it didn't.
        try:
            localconfig = _localconfig_path(cfg)
        except Exception:  # noqa: BLE001 - verify against the file we wrote instead
            log.warning("Could not re-resolve Steam's signed-in account after the restart",
                        exc_info=True)
        if _get_launch_options(localconfig, cfg.app_id) == desired:
            log.info("Steam wrapper launch options are in place after the restart")
            return True
        log.warning("Steam reset the launch options after restarting (settle %.0f s)", settle)
    raise RuntimeError(
        "Steam keeps resetting the replay launch option after restarting. This is "
        "usually Steam Cloud or a permission issue overriding it — make sure Steam is "
        "online and not running as administrator, then try again. You can also set it "
        "manually in Steam: Age of Empires IV → Properties → Launch Options."
    )


def ensure_steam_wrapper(cfg: Config) -> bool:
    """Install the persistent Steam wrapper (the one-time Steam restart) up front.

    Lets the UI do the restart right after the user confirms it — before the (often
    long) build download — instead of mid-launch at the very end. Idempotent: if the
    wrapper is already installed it returns False without restarting. The later
    per-launch call in launch_replay then becomes a no-op.
    """
    return _ensure_steam_wrapper_integration(cfg)


def wrapper_restart_pending(cfg: Config) -> bool:
    """True if installing the replay wrapper would require the one-time Steam
    restart (LaunchOptions don't yet point at our wrapper). Read-only, best-effort
    — used to warn the user before an old-build replay triggers the restart. Mirrors
    the ``current != desired`` decision in _ensure_steam_wrapper_integration.
    """
    try:
        localconfig = _localconfig_path(cfg)
        if not localconfig.is_file():
            return False
        current = _get_launch_options(localconfig, cfg.app_id)
    except Exception:  # noqa: BLE001 - prediction must never block a launch
        return False
    return current != _planned_launch_options(cfg)


def _planned_launch_options(cfg: Config) -> str:
    """The launch options the wrapper setup would write (read-only prediction)."""
    if _bundled_shim_path() is not None:
        return f"{_quote_arg(_shim_exe_path(cfg))} %command%"
    return f"{_dispatcher_prefix(_steam_wrapper_dispatch_config(cfg))} %command%"


# --- path lengths an older-build replay depends on ------------------------------

#: Windows' classic path limit for programs that are not long-path aware (the
#: game, RunAsDate, the shim): 260 UTF-16 units including the closing NUL.
#: A working directory gets one fewer (258), but the build folder never needs
#: its own check: the game exe inside it always reaches 259 first.
_MAX_FILE_PATH = 259
#: The deepest file in a game build, relative to the build folder: the same
#: menu movie (cardinal\movies\source\fe\900p\backgrounds\<name>.webm) in every
#: build from 2023 to 2026. The game's telemetry data, which it reads while
#: loading, is only 14 characters shorter.
_DEEPEST_GAME_FILE = 84
#: Longest build id when the build map can't be read ("YYYY-MM-DD-live" is 15).
_LONGEST_BUILD_ID = 22


def _win_len(path: Path | str) -> int:
    """Length as Windows counts it for MAX_PATH (UTF-16 code units)."""
    return len(str(path).encode("utf-16-le")) // 2


def _longest_build_id(cfg: Config) -> int:
    try:
        data = json.loads(
            (cfg.project_root / "data" / "aoe4-build-map.json").read_text(encoding="utf-8")
        )
        # A build's folder is named after its build id (e.g. 2026-11-12-live).
        ids = [str(b.get("buildId") or "") for b in data if isinstance(b, dict)]
        return max((len(i) for i in ids), default=_LONGEST_BUILD_ID) or _LONGEST_BUILD_ID
    except (OSError, ValueError, TypeError, AttributeError):
        return _LONGEST_BUILD_ID


_SHORTER_FOLDER = "Move the launcher to a shorter folder, for example C:\\AoE4ReplayLauncher."


def path_length_problem(cfg: Config) -> str | None:
    """Why older-build replays can't play from this folder, or None when they can.

    The game, RunAsDate and the shim are not long-path aware: a program past
    Windows' limit cannot even be started, and a game whose files are past it
    closes while loading. Uses the longest build id the launcher knows, since
    the replay's own build is only resolved later. Read-only; never raises.
    """
    try:
        root = Path(cfg.project_root)
        build = root / "launch_work" / "builds" / ("x" * _longest_build_id(cfg))
        programs = [
            ("The launcher program", Path(_shim_check_path())),
            ("The launcher's Python", Path(sys.executable)),
            ("RunAsDate", Path(cfg.runasdate)),
            ("The replay build's game program", build / _GAME_IMAGE),
        ]
        if getattr(sys, "frozen", False):
            programs.pop(1)  # the exe is the program checked above
        for label, path in programs:
            size = _win_len(path)
            if size > _MAX_FILE_PATH:
                log.warning("Path too long for an older-build replay: %s is %d (limit %d)",
                            label, size, _MAX_FILE_PATH)
                return (
                    f"{label} would sit at a path of {size} characters, longer than "
                    f"Windows can start ({_MAX_FILE_PATH}), so older replays can't play "
                    f"from this folder. {_SHORTER_FOLDER}"
                )
        deepest = _win_len(build) + 1 + _DEEPEST_GAME_FILE
        if deepest > _MAX_FILE_PATH:
            root_len = _win_len(root)
            allowed = root_len - (deepest - _MAX_FILE_PATH)
            log.warning("Deepest game file would be at %d characters (limit %d); data root %d",
                        deepest, _MAX_FILE_PATH, root_len)
            return (
                f"The launcher's folder path is {root_len} characters long; older "
                f"replays need it to be at most {allowed}. Past that, Windows can't "
                "open some of the game's files and the game closes while loading. "
                f"{_SHORTER_FOLDER}"
            )
    except Exception:  # noqa: BLE001 - a check must never stop a replay by itself
        log.warning("Could not check the replay path lengths", exc_info=True)
    return None


def wrapper_setup_problem(cfg: Config) -> str | None:
    """Why the replay wrapper can't be set up here, or None when it can.

    Read-only and never raises, so the panel can ask before the Steam restart
    notice rather than restarting Steam for a setup that would be refused. Today
    the one such reason is launch options too long for Steam to keep whole.
    """
    try:
        planned = _planned_launch_options(cfg)
        size = _launch_options_size(planned)
        if size <= _LAUNCH_OPTIONS_MAX_BYTES:
            return None
        localconfig = _localconfig_path(cfg)
        if localconfig.is_file() and _get_launch_options(localconfig, cfg.app_id) == planned:
            return None  # already in place, and working as it is
    except Exception:  # noqa: BLE001 - a prediction must never block a launch
        return None
    return _launch_options_too_long_message(size)


def heal_wrapper_paths(cfg: Config) -> None:
    """Refresh the shim's stored launcher path if the app was moved (or updated).

    The shim lives in %LocalAppData% and survives a move; only the launcher paths
    it stores (shim.cfg) go stale. When stale, normal Play still works (the shim
    falls back to passing Steam's command through), and an old-build replay would
    self-heal on launch — but refreshing here keeps the shim pointed at the live
    launcher immediately. No Steam restart: LaunchOptions still points at the
    (unmoved) shim. Best-effort, only for a launcher that uses the shim, and only
    when it is already set up.
    """
    if _bundled_shim_path() is None:
        return
    cfg_path = _steam_wrapper_root(cfg) / "shim.cfg"
    if not cfg_path.is_file():
        return
    try:
        text = cfg_path.read_text(encoding="utf-16-le")
    except OSError:
        log.warning("Could not read the Steam shim's settings", exc_info=True)
        return
    stored = [*text.lstrip("﻿").splitlines(), "", ""][:2]
    current = _shim_check_path()
    prefix = _dispatcher_prefix(_steam_wrapper_dispatch_config(cfg))
    # Both lines: a source install can keep its folder and still change the
    # interpreter in the prefix (a rebuilt virtual environment).
    if stored == [current, prefix]:
        return  # already pointing at the live launcher
    try:
        _write_shim_cfg(cfg, current, prefix)
        log.info("Refreshed Steam shim path after the launcher moved/updated.", extra=CONSOLE)
    except OSError:
        log.warning("Could not refresh the Steam shim's launcher path", exc_info=True)


# --- temporary user-mods handling (unchanged from the direct-launch design) ----

_DISABLED_MODS_DIR = ".aoe4-disabled-mods"
_BACKUP_PREFIX = "mods_"
# Suffix of the folder in which earlier versions kept a recreated mods tree they
# could not merge back. The startup sweep looks for these.
_CONFLICT_SUFFIX = ".replay-conflict-"


_mods_lock = threading.RLock()


def _moves_mods(function):
    """One move of the mods folder at a time: a recovery never overlaps a launch."""
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _mods_lock:
            return function(*args, **kwargs)

    return wrapper


class _PlaySession(contextlib.ContextDecorator):
    """Entered from before a launch moves the mods aside until they are back."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active = 0
        self._closing = False

    def __enter__(self) -> None:
        with self._lock:
            if self._closing:
                raise RuntimeError("The launcher is closing.")
            self._active += 1

    def __exit__(self, *_exc) -> None:
        with self._lock:
            self._active -= 1

    def must_finish(self) -> bool:
        """Ask before exiting. True while a launch is under way: the process has to
        stay until it ends. After False no launch can begin any more, so the mods
        cannot be moved during the exit."""
        with self._lock:
            if not self._active:
                self._closing = True
            return bool(self._active)


play_session = _PlaySession()


@dataclass
class ModsState:
    original: Path
    disabled: Path


def _disabled_mods_root(cfg: Config) -> Path:
    # A sibling of the mods folder so disabling is an atomic same-volume rename;
    # Documents may sit on a different drive than the project (a move there would
    # be a slow, interruptible copy+delete).
    return cfg.mods_dir.parent / _DISABLED_MODS_DIR


class ModsInUse(RuntimeError):
    """The mods could not be moved aside; they are all still in place."""


# A virus scanner or a sync program holds a file for a moment only.
_LOCK_PATIENCE = 3.0
_LOCK_RETRY = 0.2
# In a backup while its files are moved one by one, either way. If it is still there
# later, that was cut short, and all the backup holds belongs back.
_UNFINISHED = "move-unfinished"
_PARTIAL_SUFFIX = ".replay-part"  # a copy being written; never a whole mod


def _mark_unfinished(backup: Path, unfinished: bool) -> None:
    with contextlib.suppress(OSError):
        if unfinished:
            (backup / _UNFINISHED).touch()
        else:
            (backup / _UNFINISHED).unlink(missing_ok=True)


def _copy_whole(source: Path, target: Path) -> None:
    """Copy a file so that ``target`` is never a half-written one."""
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + _PARTIAL_SUFFIX)
    try:
        shutil.copy2(source, partial)
        os.replace(partial, target)
    except OSError:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        raise


def _drop_partial_copies(root: Path) -> None:
    for partial in root.rglob(f"*{_PARTIAL_SUFFIX}"):
        with contextlib.suppress(OSError):
            partial.unlink()


def _files_in(root: Path) -> list[Path]:
    """Every file below ``root``. Raises when a folder cannot be read: ``rglob`` skips
    it silently, and what it holds would pass for not being there."""
    found: list[Path] = []
    folders = [root]
    while folders:
        with os.scandir(folders.pop()) as entries:
            for entry in entries:
                if entry.is_dir():
                    folders.append(Path(entry.path))
                elif entry.name != _UNFINISHED:
                    found.append(Path(entry.path).relative_to(root))
    return sorted(found)


def _remove_empty_folders(root: Path) -> None:
    for folder in sorted((p for p in root.rglob("*") if p.is_dir()), reverse=True):
        with contextlib.suppress(OSError):
            folder.rmdir()
    with contextlib.suppress(OSError):
        root.rmdir()


def _move_files(source: Path, target: Path) -> None:
    """Move every file of ``source``. Stops at one in use; calling again goes on."""
    target.mkdir(parents=True, exist_ok=True)
    _mark_unfinished(target, True)
    for rel in _files_in(source):
        (target / rel).parent.mkdir(parents=True, exist_ok=True)
        os.rename(source / rel, target / rel)
    _mark_unfinished(target, False)
    _remove_empty_folders(source)


def _move_aside(source: Path, target: Path) -> None:
    """Move a folder whole or not at all. Never by copying: that ends half done when
    a file is in use."""
    give_up = time.monotonic() + _LOCK_PATIENCE
    while True:
        try:
            os.rename(source, target)
            return
        except OSError as exc:
            log.info("The folder %s could not be renamed (%s); moving its files",
                     source.name, exc)
        # A folder open in Explorer or a terminal blocks that, but not its files.
        try:
            _move_files(source, target)
            return
        except OSError:
            if time.monotonic() >= give_up:
                if target.exists():
                    _put_back(target, source, clear=False)
                raise
        time.sleep(_LOCK_RETRY)


def _put_back_file(source: Path, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        target.chmod(stat.S_IWRITE)  # a read-only file cannot be replaced
    try:
        os.replace(source, target)
    except OSError:
        if _same_contents(source, target):
            source.unlink(missing_ok=True)
            return
        _copy_whole(source, target)  # what is being read can still be copied


def _put_back(backup: Path, live: Path, clear: bool = True) -> None:
    """Move ``backup`` to ``live``. With ``clear`` whatever is there is dropped first.

    A file in use on either side is retried for a moment; one that stays in use is
    left in the backup, which :func:`recover_user_mods` settles later."""
    _drop_partial_copies(backup)
    _mark_unfinished(backup, True)  # from here on ``live`` may be half done
    if clear:
        shutil.rmtree(live, ignore_errors=True)
    live.parent.mkdir(parents=True, exist_ok=True)
    if not live.exists():
        with contextlib.suppress(OSError):
            os.rename(backup, live)
            _mark_unfinished(live, False)
            return
    give_up = time.monotonic() + _LOCK_PATIENCE
    done: set[Path] = set()
    while True:
        problem = None
        try:
            for rel in _files_in(backup):
                if rel in done:
                    continue  # copied; the original is still in use
                try:
                    _put_back_file(backup / rel, live / rel)
                    done.add(rel)
                except OSError as exc:
                    problem = exc
        except OSError as exc:
            problem = exc
        if problem is None:
            break
        if time.monotonic() >= give_up:
            log.warning("Mods in use stay in %s for now: %s", backup, problem)
            return
        time.sleep(_LOCK_RETRY)
    _mark_unfinished(backup, False)
    _remove_empty_folders(backup)


@_moves_mods
def disable_user_mods(cfg: Config) -> ModsState | None:
    if not cfg.mods_dir.exists():
        return None
    root = _disabled_mods_root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    # Unique suffix so two disables in the same second never nest one backup
    # inside the other. The timestamp prefix keeps recover()'s newest-first
    # ordering correct.
    disabled = root / f"{_BACKUP_PREFIX}{datetime.now():%Y%m%d%H%M%S}_{uuid.uuid4().hex[:8]}"
    log.info("Temporarily disabling AOE4 user mods for replay launch...", extra=CONSOLE)
    try:
        _move_aside(cfg.mods_dir, disabled)
    except OSError as exc:
        name = Path(exc.filename).name if exc.filename else "a file"
        log.warning("Mods could not be moved aside", exc_info=True)
        if isinstance(exc, PermissionError):
            problem = f"\"{name}\" is in use by another program"
            advice = "Close the program that uses it (or wait a moment) and press Play again."
        else:
            problem = f"\"{name}\" could not be moved"
            advice = f"Windows says: {exc.strerror or exc}"
        raise ModsInUse(
            f"Your mods have to be moved aside for this replay, but {problem}. "
            f"Your mods were left as they are.\n\n{advice}"
        ) from exc
    return ModsState(original=cfg.mods_dir, disabled=disabled)


def _sweep_conflict_dirs(cfg: Config) -> None:
    """Drop leftover ``mods.replay-conflict-*`` folders that hold nothing new.

    Earlier versions parked the game's recreated mods folder next to the live one
    whenever it held any file at all. Since the game re-downloads subscriptions
    when it finds the folder missing, that left a full duplicate of the user's
    mods behind on most launches, and nothing ever removed them. One is deleted
    only when every mod archive in it is byte-for-byte identical to a live one at
    the same relative path — a proven duplicate. A folder holding anything the
    user does not already have is left exactly where it is.
    """
    parent = cfg.mods_dir.parent
    if not parent.exists():
        return
    prefix = f"{cfg.mods_dir.name}{_CONFLICT_SUFFIX}"
    for leftover in sorted(parent.glob(f"{prefix}*")):
        if not leftover.is_dir():
            continue
        with contextlib.suppress(OSError):
            unique = [
                rel
                for rel in _archives_relative_to(leftover)
                if not _same_contents(leftover / rel, cfg.mods_dir / rel)
            ]
            if unique:
                log.info("Keeping %s: it holds %d mod(s) you don't have.",
                         leftover.name, len(unique), extra=CONSOLE)
                continue
            shutil.rmtree(leftover, ignore_errors=True)
            if leftover.exists():
                log.warning("Could not fully remove the duplicate mods folder %s", leftover.name)
            else:
                log.info("Removed leftover duplicate mods folder %s.", leftover.name,
                         extra=CONSOLE)


def _settle_backup(cfg: Config, backup: Path) -> None:
    """A backup beside mods that are in place: the game fetched its subscriptions
    again, but not the mods added by hand. Those go back; what is live is never
    replaced. After a move that was cut short, all that is missing goes back. The
    backup goes once the live folder holds all of it."""
    try:
        unfinished = (backup / _UNFINISHED).exists()
        for rel in sorted(_archives_relative_to(backup)):
            target = cfg.mods_dir / rel
            if target.exists() or ("subscriptions" in rel.parts and not unfinished):
                continue
            _copy_whole(backup / rel, target)
            log.info("Put back a mod that was missing: %s", rel.name)
        if all(_same_contents(backup / rel, cfg.mods_dir / rel)
               for rel in _archives_relative_to(backup)):
            shutil.rmtree(backup, ignore_errors=True)
            log.info("Removed mods backup %s: all of it is in place", backup.name)
        else:
            log.info("Keeping mods backup %s: it holds mods you don't have", backup.name)
    except OSError:
        log.warning("Could not settle the mods backup %s", backup.name, exc_info=True)


@_moves_mods
def recover_user_mods(cfg: Config) -> None:
    """Restore mods left disabled by a crash or a forced close mid-launch.

    Called at startup and when a game closes. Nothing is moved while a game runs:
    it may be the replay the mods were moved aside for. If the live mods folder is
    missing or only the game's empty skeleton, the newest backup is moved back.
    Real user files already in place are never overwritten; a backup beside them
    only gives back what the game cannot download (see :func:`_settle_backup`).
    """
    _sweep_conflict_dirs(cfg)
    root = _disabled_mods_root(cfg)
    if cfg.mods_dir.exists() and not is_game_running():
        _drop_partial_copies(cfg.mods_dir)
        _mark_unfinished(cfg.mods_dir, False)
        # Earlier versions could leave a backup inside the mods folder.
        with contextlib.suppress(OSError):
            for nested in cfg.mods_dir.glob(f"{_BACKUP_PREFIX}[0-9]*_*"):
                if nested.is_dir():
                    root.mkdir(exist_ok=True)
                    os.rename(nested, root / nested.name)
                    log.info("Took mods backup %s out of the mods folder", nested.name)
    if not root.exists():
        return
    try:
        backups = sorted(
            (p for p in root.iterdir() if p.is_dir() and p.name.startswith(_BACKUP_PREFIX)),
            reverse=True,
        )
    except OSError:
        log.warning("Could not read the mods backups; left for later", exc_info=True)
        return
    if not backups:
        return
    if is_game_running():
        log.info("Mods recovery postponed: the game is running")
        return
    # "Holds a file" used to stand in for "holds the user's mods", but the game
    # recreates the folder with bookkeeping files in it, so a single stray file was
    # enough to make this bail — leaving a crashed session's mods disabled forever.
    # Ask whether a real mod archive is there instead.
    if replaymods.mods_in(cfg.mods_dir):
        for backup in backups:
            _settle_backup(cfg, backup)
        return
    newest = backups[0]
    try:
        if cfg.mods_dir.exists():
            # An archive that is in use cannot be recognised as a mod, but is one.
            _merge_new_archives(cfg.mods_dir, newest)
        _put_back(newest, cfg.mods_dir)
        log.info("Recovered user mods left disabled by a previous session.", extra=CONSOLE)
    except OSError:
        log.warning("Could not recover the disabled mods backup %s", newest.name, exc_info=True)


def _archives_relative_to(root: Path) -> set[Path]:
    return {rel for rel in _files_in(root) if rel.suffix.lower() == ".sga"}


def _same_contents(left: Path, right: Path) -> bool:
    """True only if both files exist and hold the same bytes.

    Mod archives are named with a 64-hex id, but that id is *not* a hash of the
    file's contents (verified), so a matching name is not proof of matching
    bytes. Anything that leads to a delete compares the bytes themselves.
    """
    try:
        if not right.is_file() or left.stat().st_size != right.stat().st_size:
            return False
        return filecmp.cmp(left, right, shallow=False)
    except OSError:
        return False


def _merge_new_archives(recreated: Path, backup: Path) -> int:
    """Copy mod archives found only in ``recreated`` into ``backup``; count them.

    Only ``.sga`` files are carried over. Everything else the game leaves in a
    recreated mods folder is its own bookkeeping (``mods_meta_data.lua`` and the
    empty ``extension``/``replacement`` tree), which it rewrites on the next
    launch — treating those as "the user installed something" is the very mistake
    this replaces.

    An archive already at the same relative path in the backup counts as present:
    that is the same subscription and the same archive id, so the user's copy is
    kept rather than overwritten by the one the game just fetched. Only a path the
    backup has never seen is a mod that genuinely arrived while the replay ran.
    """
    known = _archives_relative_to(backup)
    kept = 0
    for rel in sorted(_archives_relative_to(recreated)):
        if rel in known:
            continue
        _copy_whole(recreated / rel, backup / rel)
        kept += 1
    return kept


@_moves_mods
def restore_user_mods(state: ModsState | None) -> None:
    if state is None or not state.disabled.exists():
        return
    clear = True
    if state.original.exists():
        # The game recreates the mods folder as it runs, and finding it gone it
        # re-downloads the subscriptions it knows about — so the recreated tree is
        # normally just a duplicate of what we moved aside. Those duplicates are
        # dropped. Anything genuinely new (a mod subscribed to while the replay
        # played) is folded into the backup before it goes back, so it ends up live
        # rather than orphaned in a folder beside it that nothing ever cleans up.
        try:
            kept = _merge_new_archives(state.original, state.disabled)
            if kept:
                log.info("Kept %d mod archive(s) that appeared while the replay ran.", kept,
                         extra=CONSOLE)
        except OSError as exc:
            # Nothing we couldn't save may be deleted: the backup goes back around it.
            log.warning("Couldn't merge the recreated mods folder (%s); leaving it", exc)
            clear = False
    _put_back(state.disabled, state.original, clear=clear)
    log.info("AOE4 user mods restored.", extra=CONSOLE)


@play_session
def launch_replay_via_steam(
    cfg: Config,
    replay_name: str,
    keep_mods: bool = False,
    on_started: Callable[[], None] | None = None,
    on_replay_end: Callable[[], None] | None = None,
    on_close_failed: Callable[[], None] | None = None,
) -> None:
    """Launch a current-build replay *through Steam* (``steam -applaunch``).

    The replay matches the installed build, so Steam launches the live install
    directly with the ``-dev -replay`` arguments — giving the game a real Steam
    session (which a direct spawn lacks, and which crashes mid-match on long
    replays). The persistent wrapper, if installed, sees no active request and
    passes this command straight through.

    When the replay is over the game is asked to close (see :mod:`gamelog`):
    this session was started for the replay, with the player's mods moved
    aside until it exits, so it should not linger as an ordinary one.
    ``on_replay_end`` / ``on_close_failed`` report that to the caller.
    """
    ensure_steam_running(cfg)
    mods_state = None if keep_mods else disable_user_mods(cfg)
    try:
        # Drop any stale old-build request so the wrapper passes this current-build
        # replay straight through instead of dispatching an old build.
        _clear_active_replay_request(cfg)
        args = [
            str(cfg.steam_exe), "-applaunch", cfg.app_id,
            "-dev", "-replay", f"playback:{replay_name}",
        ]
        watcher = _start_replay_end_watcher(cfg, replay_name, on_replay_end, on_close_failed)
        try:
            log.info("Launching AOE4 through Steam: %s", " ".join(args), extra=CONSOLE)
            subprocess.Popen(args)
            # The game runs as a child of Steam, so track Steam's own app "running"
            # flag (event-driven) rather than waiting on our forwarder Popen.
            _wait_for_steam_game_session(cfg, on_started=on_started)
        finally:
            if watcher is not None:
                watcher.stop()  # the game is gone (or never came): stop reading
    finally:
        restore_user_mods(mods_state)


@play_session
def launch_replay(
    cfg: Config,
    launch_dir: Path,
    replay_name: str,
    when: datetime | None = None,
    use_runasdate: bool = True,
    keep_mods: bool = False,
    dev: bool = True,
    on_started: Callable[[], None] | None = None,
    on_replay_end: Callable[[], None] | None = None,
    on_close_failed: Callable[[], None] | None = None,
) -> None:
    """Launch a reconstructed build through Steam's official AoE4 app session.

    Steam can only ``-applaunch`` the *current* install, so instead of launching
    the historical exe directly (which yields a broken Steam session and a
    mid-match crash), we install a persistent Steam LaunchOptions wrapper. Before
    each launch we write a one-shot ``active_request.json`` describing the
    reconstructed exe (and, for old builds, the RunAsDate shim) and call
    ``steam -applaunch``; the wrapper Steam starts then runs that exe with a real
    Steam app session.

    When the replay is over the game is asked to close (see :mod:`gamelog`): an
    old build's main menu has nothing left to offer. ``on_replay_end`` /
    ``on_close_failed`` report that to the caller.
    """
    launch_dir = Path(launch_dir)
    exe = find_executable(launch_dir)
    # Refused before mods or Steam are touched; the panel asks the same up front,
    # this covers every other caller.
    too_long = path_length_problem(cfg)
    if too_long:
        raise RuntimeError(too_long)
    ensure_steam_running(cfg)
    mods_state = None if keep_mods else disable_user_mods(cfg)
    try:
        restarted = _ensure_steam_wrapper_integration(cfg)

        runasdate_exe = None
        if use_runasdate and when is not None:
            try:
                runasdate_exe = tools.ensure_runasdate(cfg)
                log.info("Launching with RunAsDate shim: %s", f"{when:%Y-%m-%d %H:%M:%S}",
                         extra=CONSOLE)
            except Exception as exc:  # noqa: BLE001 - date shim is best-effort
                log.warning(
                    "%s\nRunAsDate unavailable; launching without the date shim "
                    "(old builds may show date warnings).", exc, extra=CONSOLE,
                )
                runasdate_exe = None

        _write_active_replay_request(
            cfg,
            launch_dir,
            exe,
            replay_name,
            dev,
            runasdate_exe=runasdate_exe,
            runasdate_when=when if runasdate_exe is not None else None,
        )
        if restarted:
            log.info("Steam replay wrapper is installed; "
                     "future old replays will not restart Steam.", extra=CONSOLE)

        args = [str(cfg.steam_exe), "-applaunch", cfg.app_id]
        # Started after the Steam restart above and right before the launch, so
        # everything the log held until now is behind the watcher's start.
        watcher = _start_replay_end_watcher(cfg, replay_name, on_replay_end, on_close_failed)
        try:
            log.info("Launching reconstructed AOE4 build through Steam: %s", " ".join(args),
                     extra=CONSOLE)
            subprocess.Popen(args, creationflags=_NO_WINDOW)
            _wait_for_steam_game_session(cfg, on_started=on_started)
        finally:
            if watcher is not None:
                watcher.stop()  # the game is gone (or never came): stop reading
    finally:
        try:
            _clear_active_replay_request(cfg)
        finally:
            restore_user_mods(mods_state)
