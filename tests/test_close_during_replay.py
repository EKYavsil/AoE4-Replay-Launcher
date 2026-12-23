"""Closing the launcher while a replay plays: the mods moved aside still go back."""

import os
import threading
import types
import uuid

import pytest

from aoe4replay import launch, panel

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows behaviour")
SUBSCRIBED = "extension/subscriptions/397717/a.sga"
ADDED = "extension/local/mine.sga"


@pytest.fixture
def mods(tmp_path, monkeypatch):
    """Two mods, with the game closed until ``running`` says otherwise."""
    cfg = types.SimpleNamespace(mods_dir=tmp_path / "mods", running=False)
    monkeypatch.setattr(launch, "is_game_running", lambda: cfg.running)
    for name in (SUBSCRIBED, ADDED):
        put(cfg, name)
    return cfg


def put(cfg, name, extra=b""):
    path = cfg.mods_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    guid = "1c7c6438b3dd4526a6451a6d2d1fc78c".encode("utf-16-le")
    path.write_bytes(b"_ARCHIVE" + bytes(4) + guid + bytes(8) + extra)


def live(cfg):
    return {p.relative_to(cfg.mods_dir).as_posix() for p in cfg.mods_dir.rglob("*.sga")}


def backups(cfg):
    return list((cfg.mods_dir.parent / ".aoe4-disabled-mods").iterdir())


def test_mods_are_not_moved_under_a_running_game(mods):
    launch.disable_user_mods(mods)
    mods.running = True
    launch.recover_user_mods(mods)
    assert live(mods) == set() and len(backups(mods)) == 1
    mods.running = False
    launch.recover_user_mods(mods)
    assert live(mods) == {SUBSCRIBED, ADDED} and backups(mods) == []


def test_a_mod_added_by_hand_returns_beside_downloaded_ones(mods):
    launch.disable_user_mods(mods)
    put(mods, SUBSCRIBED)  # the game fetched its subscription again
    launch.recover_user_mods(mods)
    assert live(mods) == {SUBSCRIBED, ADDED} and backups(mods) == []


def test_a_backup_with_another_version_is_kept(mods):
    launch.disable_user_mods(mods)
    put(mods, SUBSCRIBED, b"newer")
    launch.recover_user_mods(mods)
    assert (mods.mods_dir / SUBSCRIBED).read_bytes().endswith(b"newer")
    assert len(backups(mods)) == 1


def test_no_launch_begins_once_the_launcher_may_exit():
    session = launch._PlaySession()
    with session:
        assert session.must_finish()
    assert not session.must_finish()
    with pytest.raises(RuntimeError), session:
        pass


@pytest.mark.parametrize(
    "start",
    [
        lambda: launch.launch_replay(None, "build", "x.rec"),
        lambda: launch.launch_replay_via_steam(None, "x.rec"),
    ],
)
def test_the_launcher_may_not_exit_during_either_launch(start, monkeypatch):
    seen = []

    def stop(*_args):
        seen.append(launch.play_session.must_finish())
        raise RuntimeError("stop here")

    monkeypatch.setattr(launch, "find_executable", stop)
    monkeypatch.setattr(launch, "ensure_steam_running", stop)
    with pytest.raises(RuntimeError, match="stop here"):
        start()
    assert seen == [True] and not launch.play_session._active


class FakePanel:
    _on_close = panel.Panel._on_close

    def __init__(self, playing):
        self._closed_hidden = False
        self._playing = playing
        self.calls = []

    def _close_hidden(self):
        self._closed_hidden = True
        self.calls.append("hide")

    def _exit_panel(self):
        self.calls.append("exit")


@pytest.mark.parametrize(
    ("playing", "launched", "expected"),
    [(False, False, ["exit"]), (True, False, ["exit"]), (True, True, ["hide"])],
)
def test_the_process_stays_only_for_a_launched_replay(monkeypatch, playing, launched, expected):
    session = launch._PlaySession()
    session._active = int(launched)
    monkeypatch.setattr(launch, "play_session", session)
    window = FakePanel(playing)
    window._on_close()
    if launched:
        window._on_close()  # nothing more to do while it waits
    assert window.calls == expected


@windows_only
def test_starting_again_shows_the_waiting_window(monkeypatch):
    monkeypatch.setattr(panel, "_INSTANCE_NAME", f"test_{uuid.uuid4().hex}")
    assert not panel._show_hidden()  # nobody is waiting
    asked = []

    def show(shown):
        asked.append(True)
        shown()

    panel._listen_for_show(show)
    assert panel._show_hidden() and asked == [True]


@windows_only
@pytest.mark.parametrize("cleared", [False, True])
def test_the_wait_ends_without_steam_reporting_it(monkeypatch, cleared):
    import winreg

    real_open = winreg.OpenKey
    monkeypatch.setattr(
        winreg, "OpenKey",
        lambda _hive, _name, *rest: real_open(winreg.HKEY_CURRENT_USER, "Environment", *rest),
    )
    state = {"flag": True, "steam": True}
    monkeypatch.setattr(launch, "_STEAM_GONE_CHECK_MS", 50)
    monkeypatch.setattr(launch, "steam_app_running", lambda _app: state["flag"])
    monkeypatch.setattr(launch, "_process_running", lambda _image: state["steam"])
    monkeypatch.setattr(launch, "is_game_running", lambda: False)
    waiter = threading.Thread(
        target=launch._wait_for_steam_running_state, args=("1", False, None), daemon=True
    )
    waiter.start()
    waiter.join(0.4)
    assert waiter.is_alive()
    state["flag" if cleared else "steam"] = False
    waiter.join(5)
    assert not waiter.is_alive()
