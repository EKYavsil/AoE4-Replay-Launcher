"""The central logger: a file per process, the privacy filter, the command-line
output, and the guarantee that logging never breaks anything."""

from __future__ import annotations

import logging
import os
import threading
from pathlib import Path

import pytest

from aoe4replay import applog

log = logging.getLogger("aoe4replay.testmodule")


def _text(path: Path) -> str:
    for handler in logging.getLogger(applog.PACKAGE).handlers:
        handler.flush()
    return path.read_text(encoding="utf-8")


# --- privacy filter ------------------------------------------------------------

def test_home_folder_is_masked_in_every_slash_style() -> None:
    home = os.path.expanduser("~")
    for text in (home + r"\Desktop\x.rec", home.replace("\\", "/") + "/x",
                 repr([home + r"\x.exe"])):
        out = applog.redact(text)
        assert home.lower() not in out.lower()
        assert "%USERPROFILE%" in out


def test_other_users_folders_are_masked_but_public_is_not() -> None:
    out = applog.redact(r"D:\Users\SomeoneElse\file C:\Users\Public\x C:\Users\Default\y")
    assert "SomeoneElse" not in out
    assert r"C:\Users\Public" in out and r"C:\Users\Default" in out


def test_url_query_strings_are_dropped() -> None:
    out = applog.redact("blob https://x.blob.core.windows.net/c/r.gz?sv=1&sig=SECRET ok")
    assert "SECRET" not in out and "sig=" not in out
    assert "https://x.blob.core.windows.net/c/r.gz?<query> ok" in out


@pytest.mark.parametrize(
    "text",
    [
        "DepotDownloader -username bob -password hunter2 -qr",
        repr(["-username", "bob", "-password", "hunter2", "-remember-password"]),
    ],
)
def test_password_and_username_arguments_are_masked(text) -> None:
    out = applog.redact(text)
    assert "hunter2" not in out and "bob" not in out


def test_a_registered_secret_is_masked_case_insensitively() -> None:
    applog.add_secret("MySteamAcct_test")
    out = applog.redact("Logging 'mysteamacct_TEST' into Steam3...")
    assert "steamacct" not in out.lower()
    assert "<steam-user>" in out


def test_short_secrets_are_not_registered() -> None:
    applog.add_secret("ab")  # would mask ordinary words
    assert applog.redact("about a tab") == "about a tab"


def test_plain_text_is_left_alone() -> None:
    text = "profile 1000001 match 123456789 -replay playback:x.rec 42%"
    assert applog.redact(text) == text


# --- files ---------------------------------------------------------------------

def test_setup_writes_a_redacted_formatted_file(tmp_path) -> None:
    path = applog.setup("panel", log_file=tmp_path / "panel.log")
    assert path == tmp_path / "panel.log"
    log.info("Build left at %s", os.path.expanduser("~") + r"\x")
    text = _text(path)
    assert "INFO" in text and "testmodule" not in text.split("INFO")[0]
    assert "%USERPROFILE%" in text


def test_log_dir_falls_back_when_the_root_is_unusable(tmp_path, monkeypatch) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    folder = applog.log_dir(blocker)  # "<file>/logs" can't be made
    assert folder == tmp_path / "local" / "AoE4ReplayLauncher" / "logs"
    assert folder.is_dir()


def test_logs_never_go_inside_the_folder_an_update_replaces(tmp_path, monkeypatch) -> None:
    current = tmp_path / "AoE4ReplayLauncher" / "current"  # Velopack's app folder
    current.mkdir(parents=True)
    (current / "sq.version").write_text("1.10.2", encoding="utf-8")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    assert applog.log_dir(current) == tmp_path / "local" / "AoE4ReplayLauncher" / "logs"
    install_root = current.parent  # the normal case: the folder above "current"
    assert applog.log_dir(install_root) == install_root / "logs"


def test_rotation_keeps_the_file_bounded(tmp_path) -> None:
    path = applog.setup("cli", log_file=tmp_path / "cli.log", max_bytes=2_000, backups=2)
    for i in range(400):
        log.info("line %d %s", i, "x" * 40)
    assert path.stat().st_size <= 2_000 + 200
    assert (tmp_path / "cli.log.1").exists() and (tmp_path / "cli.log.2").exists()
    assert not (tmp_path / "cli.log.3").exists()


def test_a_file_that_cant_be_written_only_loses_lines(tmp_path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    applog.setup("panel", log_file=blocker / "sub" / "panel.log")
    log.error("still fine")  # must not raise
    applog.use_file(blocker / "other" / "wrapper.log")
    log.info("still fine")


def test_use_file_switches_and_keeps_the_same_file_open(tmp_path) -> None:
    applog.use_file(tmp_path / "a.log", max_bytes=1000, backups=1)
    first = applog.current_file()
    applog.use_file(tmp_path / "a.log", max_bytes=1000, backups=1)
    assert applog.current_file() == first
    applog.use_file(tmp_path / "b.log", max_bytes=1000, backups=1)
    log.info("to b")
    assert "to b" in _text(tmp_path / "b.log")


def test_reset_hands_records_back(tmp_path) -> None:
    applog.setup("panel", log_file=tmp_path / "p.log")
    applog.reset()
    package = logging.getLogger(applog.PACKAGE)
    assert package.propagate is True
    assert all(isinstance(h, logging.NullHandler) for h in package.handlers)


def test_debug_level_from_the_environment(tmp_path, monkeypatch) -> None:
    applog.setup("panel", log_file=tmp_path / "p.log")
    log.debug("hidden detail")
    monkeypatch.setenv(applog.LEVEL_ENV, "DEBUG")
    applog.setup("panel", log_file=tmp_path / "q.log")
    log.debug("shown detail")
    hidden = tmp_path / "p.log"  # opened lazily: nothing written, no file at all
    assert not hidden.exists() or "hidden detail" not in hidden.read_text(encoding="utf-8")
    assert "shown detail" in _text(tmp_path / "q.log")


# --- console: the command line shows plain lines -----------------------------------

def test_console_shows_only_former_prints_and_unformatted(tmp_path, capsys) -> None:
    applog.setup("cli", log_file=tmp_path / "cli.log", console=True)
    home = os.path.expanduser("~")
    log.info("Build left at: %s", home + r"\x", extra=applog.CONSOLE)
    log.info("diagnostic detail")
    try:
        raise ValueError("boom")
    except ValueError:
        log.warning("Chunk delta seed skipped (boom)", exc_info=True, extra=applog.CONSOLE)
    out = capsys.readouterr().out
    # The terminal is the user's own: the real path, no prefix, no traceback.
    assert out == f"Build left at: {home}\\x\nChunk delta seed skipped (boom)\n"
    text = _text(tmp_path / "cli.log")
    assert "diagnostic detail" in text and "Traceback" in text and home not in text


def test_console_handles_a_missing_stdout(tmp_path, monkeypatch) -> None:
    applog.setup("panel", log_file=tmp_path / "p.log", console=True)
    monkeypatch.setattr("sys.stdout", None)
    log.info("windowed app", extra=applog.CONSOLE)  # must not raise


# --- crash hooks ----------------------------------------------------------------

def test_thread_crash_is_logged_and_the_old_hook_still_runs(tmp_path, monkeypatch) -> None:
    seen = []
    monkeypatch.setattr(threading, "excepthook", lambda args: seen.append(args.exc_type))
    monkeypatch.setattr(applog, "_hooks_installed", False)
    monkeypatch.setattr(applog, "_exit_registered", True)  # no atexit in tests
    monkeypatch.setattr("sys.excepthook", lambda *a: None)
    monkeypatch.setattr("sys.unraisablehook", lambda *a: None)
    applog.setup("panel", log_file=tmp_path / "p.log")
    applog.install_hooks("panel")  # no crash_dir: faulthandler left alone

    def boom() -> None:
        raise RuntimeError("worker died")

    worker = threading.Thread(target=boom, name="worker-x")
    worker.start()
    worker.join()
    text = _text(tmp_path / "p.log")
    assert "Uncaught exception in thread worker-x" in text and "worker died" in text
    assert seen == [RuntimeError]
