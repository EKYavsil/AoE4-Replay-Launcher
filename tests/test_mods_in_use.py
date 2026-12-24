"""Moving the mods aside and back while something else has them open."""

import errno
import os
import threading
import types
from contextlib import contextmanager

import pytest

from aoe4replay import launch

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows file locking")
MODS = [f"extension/subscriptions/{n}/{n}.sga" for n in (1, 2, 3)] + ["extension/local/own.sga"]


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(launch, "is_game_running", lambda: False)
    monkeypatch.setattr(launch, "_LOCK_PATIENCE", 0.3)
    monkeypatch.setattr(launch, "_LOCK_RETRY", 0.05)
    cfg = types.SimpleNamespace(mods_dir=tmp_path / "mods")
    for name in MODS:
        put(cfg, name)
    return cfg


def put(cfg, name):
    path = cfg.mods_dir / name
    path.parent.mkdir(parents=True, exist_ok=True)
    guid = "1c7c6438b3dd4526a6451a6d2d1fc78c".encode("utf-16-le")
    path.write_bytes(b"_ARCHIVE" + bytes(4) + guid + bytes(8) + name.encode())


def live(cfg):
    return sorted(p.relative_to(cfg.mods_dir).as_posix() for p in cfg.mods_dir.rglob("*.sga"))


def backups(cfg):
    root = cfg.mods_dir.parent / ".aoe4-disabled-mods"
    return list(root.iterdir()) if root.exists() else []


@contextmanager
def opened(path, share=0):
    """Hold a file or folder open; ``share`` 0 lets nobody else in, 7 everybody."""
    import ctypes

    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateFileW.restype = ctypes.c_void_p
    handle = ctypes.c_void_p(
        kernel32.CreateFileW(str(path), 0x80000000, share, None, 3, 0x02000000, None)
    )
    closed = []

    def close():
        if not closed:
            closed.append(True)
            kernel32.CloseHandle(handle)

    try:
        yield close
    finally:
        close()


def test_a_mod_in_use_stops_play_and_leaves_every_mod_in_place(cfg):
    with opened(cfg.mods_dir / MODS[1]), pytest.raises(launch.ModsInUse, match=r"2\.sga"):
        launch.disable_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_a_short_lock_is_waited_out(cfg, monkeypatch):
    monkeypatch.setattr(launch, "_LOCK_PATIENCE", 5.0)
    with opened(cfg.mods_dir / MODS[1]) as close:
        threading.Timer(0.2, close).start()
        assert launch.disable_user_mods(cfg) is not None
    assert live(cfg) == []


def test_a_folder_open_in_explorer_does_not_stop_play(cfg):
    with opened(cfg.mods_dir / "extension", share=7):
        state = launch.disable_user_mods(cfg)
        assert live(cfg) == []
        launch.restore_user_mods(state)
    assert live(cfg) == sorted(MODS)


def test_mods_go_back_in_place_around_a_locked_file(cfg):
    state = launch.disable_user_mods(cfg)
    put(cfg, MODS[0])
    with opened(cfg.mods_dir / MODS[0]):
        launch.restore_user_mods(state)
        assert live(cfg) == sorted(MODS)
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_a_mod_that_could_not_go_back_goes_back_at_the_next_start(cfg):
    state = launch.disable_user_mods(cfg)
    with opened(state.disabled / MODS[1]):
        launch.restore_user_mods(state)
    assert len(live(cfg)) == 3
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


@pytest.mark.parametrize("back", [False, True])
def test_a_move_cut_short_is_undone_at_the_next_start(cfg, monkeypatch, back):
    class Killed(BaseException):
        pass

    state = launch.disable_user_mods(cfg) if back else None
    moves = []
    name = "replace" if back else "rename"
    real = {n: getattr(os, n) for n in ("rename", "replace")}

    def rename(source, target):
        if os.path.isdir(source):
            raise PermissionError("a folder is open")
        return step("rename", source, target)

    def step(which, source, target):
        if which == name:
            moves.append(source)
            if len(moves) == 3:
                raise Killed
        return real[which](source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", rename)
        patch.setattr(os, "replace", lambda source, target: step("replace", source, target))
        with pytest.raises(Killed):
            launch.restore_user_mods(state) if back else launch.disable_user_mods(cfg)
    assert 0 < len(live(cfg)) < 4
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_a_new_mod_that_cannot_be_read_is_not_deleted(cfg):
    state = launch.disable_user_mods(cfg)
    new = "extension/subscriptions/9/9.sga"
    put(cfg, new)
    with opened(cfg.mods_dir / new):
        launch.restore_user_mods(state)
    assert live(cfg) == sorted([*MODS, new])


def test_read_only_mods_go_back(cfg):
    (cfg.mods_dir / MODS[0]).chmod(0o444)
    state = launch.disable_user_mods(cfg)
    put(cfg, MODS[0])
    (cfg.mods_dir / MODS[0]).chmod(0o444)
    launch.restore_user_mods(state)
    assert live(cfg) == sorted(MODS) and not state.disabled.exists()


def test_a_backup_buried_in_the_mods_folder_is_taken_out(cfg):
    buried = cfg.mods_dir / "mods_20260101120000_ab12cd34"
    buried.mkdir()
    (cfg.mods_dir / "extension").rename(buried / "extension")
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_a_folder_that_cannot_be_read_does_not_pass_for_empty(cfg):
    with opened(cfg.mods_dir / "extension/subscriptions/2"), pytest.raises(launch.ModsInUse):
        launch.disable_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_mods_in_a_folder_that_cannot_be_read_go_back_later(cfg):
    state = launch.disable_user_mods(cfg)
    with opened(state.disabled / "extension/subscriptions/2"):
        launch.restore_user_mods(state)
    assert launch._archives_relative_to(state.disabled)
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_recovery_keeps_a_live_mod_it_cannot_read(cfg):
    launch.disable_user_mods(cfg)
    new = "extension/subscriptions/9/9.sga"
    put(cfg, new)
    with opened(cfg.mods_dir / new):
        launch.recover_user_mods(cfg)
    launch.recover_user_mods(cfg)
    assert new in live(cfg)


def test_backups_that_cannot_be_listed_are_left_for_later(cfg):
    state = launch.disable_user_mods(cfg)
    with opened(state.disabled.parent):
        launch.recover_user_mods(cfg)
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []


def test_a_new_mod_that_cannot_be_saved_is_not_deleted(cfg, monkeypatch):
    def full(*_args, **_kwargs):
        raise OSError(errno.ENOSPC, "disk full")

    state = launch.disable_user_mods(cfg)
    new = "extension/subscriptions/9/9.sga"
    put(cfg, new)
    monkeypatch.setattr(launch.shutil, "copy2", full)
    launch.restore_user_mods(state)
    assert live(cfg) == sorted([*MODS, new])


def test_recovery_keeps_an_archive_it_does_not_recognise(cfg):
    launch.disable_user_mods(cfg)
    new = "extension/local/odd.sga"
    put(cfg, new)
    (cfg.mods_dir / new).write_bytes(b"not a known header")
    launch.recover_user_mods(cfg)
    assert live(cfg) == sorted([*MODS, new])


def test_another_problem_is_not_blamed_on_a_program(cfg, monkeypatch):
    def rename(source, target):
        raise OSError(errno.ENAMETOOLONG, "The name is too long", str(source))

    monkeypatch.setattr(os, "rename", rename)
    with pytest.raises(launch.ModsInUse, match="The name is too long") as caught:
        launch.disable_user_mods(cfg)
    assert "in use" not in str(caught.value)
    assert live(cfg) == sorted(MODS) and backups(cfg) == []
