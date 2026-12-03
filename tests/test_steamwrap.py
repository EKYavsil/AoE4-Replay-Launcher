"""Unit tests for the Steam LaunchOptions wrapper (``steamwrap``).

Covers the routing the whole replay architecture rests on:
  * active replay request  -> runs the reconstructed target (incl. RunAsDate)
  * no / expired / corrupt request -> passes Steam's normal command through
  * one-shot consumption + TTL expiry of the request file
  * original LaunchOptions replay (``%command%`` substitution and arg append)
  * resilience: a corrupt dispatch/request must NEVER crash (else even normal
    Steam Play would fail) and a missing log key must not blow up
  * wrapper.log size-capped rotation

Processes are never actually spawned: ``_run_process`` is monkeypatched so each
test asserts *what command would run* without launching anything.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from aoe4replay import steamwrap


@pytest.fixture
def rec(monkeypatch, tmp_path):
    """Capture _run_process calls instead of spawning real processes."""
    calls: list[dict] = []

    def fake(cmd, cwd, log_path, *, shell=False, wait_image=None):
        calls.append({"cmd": cmd, "cwd": cwd, "shell": shell, "wait_image": wait_image})
        return 0

    monkeypatch.setattr(steamwrap, "_run_process", fake)
    # Keep the fallback log out of the real TEMP dir.
    monkeypatch.setattr(steamwrap, "_FALLBACK_LOG", tmp_path / "fallback.log")
    return calls


def _dispatch(tmp_path: Path, **extra) -> Path:
    data = {
        "mode": "dispatch",
        "app_id": "1466860",
        "request": str(tmp_path / "active_request.json"),
        "log": str(tmp_path / "wrapper.log"),
        "original_launch_options": "",
    }
    data.update(extra)
    path = tmp_path / "dispatch.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def _write_request(tmp_path: Path, *, make_target: bool = True, **extra) -> dict:
    game = tmp_path / "game"
    game.mkdir(parents=True, exist_ok=True)
    target = game / "RelicCardinal.exe"
    if make_target:
        target.write_text("", encoding="utf-8")
    req = {
        "token": "tok-123",
        "target": str(target),
        "cwd": str(game),
        "app_id": "1466860",
        "log": str(tmp_path / "wrapper.log"),
        "game_args": ["-replay", "playback:foo.rec"],
        "expires_at": time.time() + 180,
    }
    req.update(extra)
    (tmp_path / "active_request.json").write_text(json.dumps(req), encoding="utf-8")
    return req


# --- routing: request vs passthrough -----------------------------------------

def test_no_request_passes_steam_command_through(rec, tmp_path):
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, ["C:/steam/game.exe", "arg"])
    assert rc == 0
    assert len(rec) == 1
    assert rec[0]["cmd"] == ["C:/steam/game.exe", "arg"]


def test_active_request_runs_reconstructed_target(rec, tmp_path):
    _write_request(tmp_path)
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    cmd = rec[0]["cmd"]
    assert cmd[0].endswith("RelicCardinal.exe")
    assert "-replay" in cmd and "playback:foo.rec" in cmd
    # one-shot: the request is consumed (deleted) on read
    assert not (tmp_path / "active_request.json").exists()


def test_active_request_via_runasdate(rec, tmp_path):
    rad = tmp_path / "RunAsDate.exe"
    rad.write_text("", encoding="utf-8")
    _write_request(
        tmp_path,
        runasdate={"exe": str(rad), "date": "01/01/2022", "time": "12:00:00"},
    )
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    cmd = rec[0]["cmd"]
    assert cmd[0].endswith("RunAsDate.exe")
    assert "/movetime" in cmd and "01/01/2022" in cmd and "12:00:00" in cmd
    assert cmd[-2].endswith("RelicCardinal.exe") or cmd[-3].endswith("RelicCardinal.exe")
    # the wrapper must wait on the game image so Steam keeps the session alive
    assert rec[0]["wait_image"] == "RelicCardinal.exe"


def test_expired_request_falls_back_to_passthrough(rec, tmp_path):
    _write_request(tmp_path, expires_at=time.time() - 1)
    disp = _dispatch(tmp_path)
    steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rec[0]["cmd"] == ["steam-cmd"]  # normal game, not the (stale) target
    assert not (tmp_path / "active_request.json").exists()  # expired file cleaned up


# --- resilience: corrupt input must never crash normal Play ------------------

def test_corrupt_dispatch_json_passes_through(rec, tmp_path):
    path = tmp_path / "dispatch.json"
    path.write_text("{ not valid json", encoding="utf-8")
    rc = steamwrap.run_dispatch(path, ["steam-cmd"])
    assert rc == 0
    assert rec[0]["cmd"] == ["steam-cmd"]


def test_dispatch_not_an_object_passes_through(rec, tmp_path):
    path = tmp_path / "dispatch.json"
    path.write_text("[1, 2, 3]", encoding="utf-8")
    steamwrap.run_dispatch(path, ["steam-cmd"])
    assert rec[0]["cmd"] == ["steam-cmd"]


def test_missing_log_key_does_not_crash(rec, tmp_path):
    disp = _dispatch(tmp_path)
    data = json.loads(disp.read_text(encoding="utf-8"))
    data.pop("log")
    disp.write_text(json.dumps(data), encoding="utf-8")
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    assert rec[0]["cmd"] == ["steam-cmd"]


def test_corrupt_request_missing_keys_passes_through(rec, tmp_path):
    # valid JSON, but missing target/cwd/app_id -> must passthrough, never crash
    (tmp_path / "active_request.json").write_text('{"token": "x"}', encoding="utf-8")
    disp = _dispatch(tmp_path)
    steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rec[-1]["cmd"] == ["steam-cmd"]
    assert not (tmp_path / "active_request.json").exists()  # still consumed


def test_target_missing_returns_error_without_spawning(rec, tmp_path):
    _write_request(tmp_path, make_target=False)
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 2          # reconstructed exe genuinely absent
    assert rec == []        # nothing was launched


@pytest.mark.parametrize(
    "content",
    [
        "[1, 2, 3]",                                  # valid JSON, not an object
        '"just a string"',
        '{"token": "x", "expires_at": "soon"}',       # expiry not a number
        '{"token": "x", "expires_at": {"a": 1}}',     # expiry of the wrong type
        '{"token": "x", "expires_at": NaN}',          # not a usable time
        '{"token": "x", "expires_at": Infinity}',     # would never expire
    ],
)
def test_malformed_request_passes_through_and_is_dropped(rec, tmp_path, content):
    (tmp_path / "active_request.json").write_text(content, encoding="utf-8")
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    assert rec == [{"cmd": ["steam-cmd"], "cwd": None, "shell": False, "wait_image": None}]
    assert not (tmp_path / "active_request.json").exists()  # can't fail the next Play


@pytest.mark.parametrize("expiry", [float("inf"), float("nan")])
def test_complete_request_with_unusable_expiry_is_not_run(rec, tmp_path, expiry):
    # Everything else valid: only the expiry decides, and an infinite or NaN one
    # must not keep a stale request alive (it would hijack a later normal Play).
    _write_request(tmp_path, expires_at=expiry)
    steamwrap.run_dispatch(_dispatch(tmp_path), ["steam-cmd"])
    assert rec[0]["cmd"] == ["steam-cmd"]
    assert not (tmp_path / "active_request.json").exists()


def test_request_without_expiry_still_runs(rec, tmp_path):
    # An expiry is optional, as before: a missing one does not drop the request.
    _write_request(tmp_path, expires_at=None)
    rc = steamwrap.run_dispatch(_dispatch(tmp_path), ["steam-cmd"])
    assert rc == 0
    assert rec[0]["cmd"][0].endswith("RelicCardinal.exe")


def test_unwritable_log_does_not_stop_normal_play(rec, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")  # the log's "folder" is a file
    disp = _dispatch(tmp_path, log=str(blocker / "wrapper.log"))
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    assert rec[0]["cmd"] == ["steam-cmd"]


def test_unwritable_log_does_not_stop_a_replay(rec, tmp_path):
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("", encoding="utf-8")
    _write_request(tmp_path, log=str(blocker / "wrapper.log"))
    disp = _dispatch(tmp_path, log=str(blocker / "wrapper.log"))
    rc = steamwrap.run_dispatch(disp, ["steam-cmd"])
    assert rc == 0
    assert len(rec) == 1  # the replay only: no second (normal) game
    assert rec[0]["cmd"][0].endswith("RelicCardinal.exe")


def test_log_never_raises(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    steamwrap._log(blocker / "sub" / "wrapper.log", "line")  # folder can't be made
    log = tmp_path / "wrapper.log"
    steamwrap._log(log, "argv with an unpaired surrogate \udc80")
    assert "argv with an unpaired surrogate" in log.read_text(encoding="utf-8")


# --- original LaunchOptions replay -------------------------------------------

def test_passthrough_substitutes_percent_command(rec, tmp_path):
    disp = _dispatch(tmp_path, original_launch_options="mangohud %command% -foo")
    steamwrap.run_dispatch(disp, ["C:/game.exe", "arg"])
    cmd = rec[0]["cmd"]
    assert isinstance(cmd, str)  # %command% form runs a full command line string
    assert "mangohud" in cmd and "-foo" in cmd and "game.exe" in cmd


def test_passthrough_appends_extra_args(rec, tmp_path):
    disp = _dispatch(tmp_path, original_launch_options="-dx12 -console")
    steamwrap.run_dispatch(disp, ["C:/game.exe"])
    cmd = rec[0]["cmd"]
    assert cmd[0] == "C:/game.exe"
    assert "-dx12" in cmd and "-console" in cmd


@pytest.mark.parametrize("saved", [
    # A mistyped shim path kept as the user's own options.
    '"C:\\Users\\player\\AppData\\Local\\AoE4ReplayLauncher\\steam_wrapper\\steamsim.exe"'
    " %command%",
    # An older source-install wrapper, cut short by Steam.
    '"C:\\src\\.venv\\Scripts\\pythonw.exe" -m aoe4replay.steamwrap --dispatch "C:\\Use',
    # A wrapper module run by its script path.
    '"C:\\src\\pythonw.exe" "C:\\src\\aoe4replay\\steamwrap.py" --dispatch "C:\\d.json" %command%',
])
def test_passthrough_ignores_saved_options_that_name_a_wrapper(rec, tmp_path, saved):
    disp = _dispatch(tmp_path, original_launch_options=saved)
    rc = steamwrap.run_dispatch(disp, ["C:/game.exe", "arg"])
    assert rc == 0
    assert rec[0]["cmd"] == ["C:/game.exe", "arg"]  # the plain game, nothing else
    assert "ignored" in (tmp_path / "wrapper.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("own", ["-dx12 -console", "mangohud %command% -foo", "-nomovies"])
def test_passthrough_keeps_the_users_own_options(rec, tmp_path, own):
    disp = _dispatch(tmp_path, original_launch_options=own)
    steamwrap.run_dispatch(disp, ["C:/game.exe"])
    cmd = rec[0]["cmd"]
    text = cmd if isinstance(cmd, str) else " ".join(cmd)
    assert all(part in text for part in own.replace("%command%", "").split())


@pytest.mark.parametrize("text, expected", [
    ("", False),
    ("-dev -nomovies", False),
    ("%command% -nosound", False),
    ('"C:\\Tools\\overlay.exe" %command%', False),
    ("AOE4REPLAY", True),
    ("x\\steam_wrapper\\y", True),
    ('"C:\\x\\STEAMSHIM.EXE" %command%', True),
    ('"C:\\x\\launcher.exe" --steam-wrapper-dispatch "c.json"', True),
])
def test_looks_like_wrapper(text, expected):
    assert steamwrap.looks_like_wrapper(text) is expected


def test_launch_and_dispatcher_share_the_markers():
    from aoe4replay import launch

    assert launch._WRAPPER_MARKERS is steamwrap.WRAPPER_MARKERS


def test_passthrough_without_steam_command_returns_error(rec, tmp_path):
    disp = _dispatch(tmp_path)
    rc = steamwrap.run_dispatch(disp, [])
    assert rc == 2
    assert rec == []  # nothing to run


# --- log rotation ------------------------------------------------------------

def test_log_rotates_past_cap(monkeypatch, tmp_path):
    monkeypatch.setattr(steamwrap, "_LOG_MAX_BYTES", 200)
    log = tmp_path / "wrapper.log"
    for i in range(50):
        steamwrap._log(log, "x" * 40 + f" line {i}")
    assert log.exists()
    assert (tmp_path / "wrapper.log.1").exists()      # rolled over once
    assert log.stat().st_size < steamwrap._LOG_MAX_BYTES + 200  # current stays bounded
