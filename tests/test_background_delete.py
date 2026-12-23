"""Builds are taken out of use at once and their files deleted afterwards."""

import os
import threading
import types

import pytest

from aoe4replay import buildcache, panel, progress, service

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows file locking")


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setattr(buildcache.launch, "is_game_running", lambda: False)
    monkeypatch.setattr(service, "_SESSION_BUILT", set())
    return types.SimpleNamespace(project_root=tmp_path)


def build(cfg, name):
    folder = buildcache.build_dir(cfg, name)
    for part in ("a", "b"):
        (folder / part).mkdir(parents=True)
        (folder / part / "file.bin").write_bytes(b"x")
    return folder


def trash(cfg):
    return list((cfg.project_root / "launch_work").glob(f"{buildcache.TRASH_PREFIX}*"))


def ready(cfg, name):
    folder = buildcache.build_dir(cfg, name)
    return service._build_is_ready(cfg, name, folder, [], progress.Reporter(None))


def test_a_removed_build_is_gone_before_its_files_are_deleted(cfg):
    folder = build(cfg, "old")
    buildcache.mark_saved(cfg, "old")
    service._SESSION_BUILT.add("old")
    buildcache.delete_build(cfg, "old")
    assert not folder.exists() and not ready(cfg, "old")
    assert len(trash(cfg)) == 1
    build(cfg, "old")  # its place is free for a new one
    buildcache.empty_trash(cfg)
    assert trash(cfg) == [] and (folder / "a" / "file.bin").exists()


def test_cleanup_discards_only_unsaved_builds(cfg):
    kept, dropped = build(cfg, "kept"), build(cfg, "dropped")
    buildcache.mark_saved(cfg, "kept")
    buildcache.cleanup(cfg)
    assert kept.exists() and not dropped.exists() and len(trash(cfg)) == 1


def test_an_interrupted_deletion_is_finished_later(cfg):
    folder = build(cfg, "old")
    buildcache.cleanup(cfg)
    (trash(cfg)[0] / "a" / "file.bin").unlink()
    service.clean_workspace(cfg)  # leaves it to empty_trash
    assert len(trash(cfg)) == 1
    buildcache.empty_trash(cfg)
    assert trash(cfg) == [] and not folder.exists()


def test_leftover_work_folders_are_discarded(cfg):
    leftover = cfg.project_root / "launch_work" / "download_1"
    leftover.mkdir(parents=True)
    service.clean_workspace(cfg)
    assert not leftover.exists() and len(trash(cfg)) == 1


@windows_only
def test_a_build_with_an_open_file_stays_complete(cfg):
    folder = build(cfg, "old")
    with (folder / "a" / "file.bin").open("rb"):
        buildcache.cleanup(cfg)
        buildcache.empty_trash(cfg)
        assert len(list(folder.rglob("*.bin"))) == 2
    buildcache.cleanup(cfg)
    assert not folder.exists()


def test_a_file_deleted_by_another_process_is_skipped(cfg, monkeypatch):
    def no_repair(*_args, **_kwargs):
        raise AssertionError("permissions repaired for a missing file")

    monkeypatch.setattr(buildcache.subprocess, "run", no_repair)
    buildcache._force_rmtree(cfg.project_root / "missing")


def test_removing_a_saved_build_does_not_block_the_window(cfg, monkeypatch):
    build(cfg, "old")
    buildcache.mark_saved(cfg, "old")
    threads = []
    monkeypatch.setattr(buildcache, "empty_trash",
                        lambda _cfg: threads.append(threading.current_thread()))
    started = []
    real_start = threading.Thread.start
    monkeypatch.setattr(threading.Thread, "start",
                        lambda thread: (started.append(thread), real_start(thread)))
    window = types.SimpleNamespace(cfg=cfg, _playing=False, _confirm=lambda *_a, **_k: True,
                                   _refresh_saved_builds=lambda: None)
    window._empty_trash = lambda: panel.Panel._empty_trash(window)
    panel.Panel._delete_saved_build(window, "old")
    started[0].join(5)
    assert threads == [started[0]]
