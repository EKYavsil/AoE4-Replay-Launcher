"""Build cache: atomic saved-id list, corruption-safe cleanup, cheap verify, and
hard-link-aware sizing."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

import pytest

from aoe4replay import buildcache, progress, service
from aoe4replay.manifest import ManifestRecord


class _Cfg:
    """Minimal stand-in: buildcache only reads cfg.project_root."""

    def __init__(self, root: Path) -> None:
        self.project_root = root


def _tmp_cfg() -> _Cfg:
    return _Cfg(Path(tempfile.mkdtemp(prefix="buildcache_test_")))


def _rec(path: str, size: int) -> ManifestRecord:
    return ManifestRecord(path=path, size=size, chunks=1, sha1="x")


def test_saved_list_round_trips_atomically() -> None:
    cfg = _tmp_cfg()
    try:
        assert buildcache.load_saved(cfg) == set()  # absent -> empty
        buildcache.mark_saved(cfg, "2026-03-04-live")
        buildcache.mark_saved(cfg, "2025-07-16-live")
        assert buildcache.is_saved(cfg, "2026-03-04-live")
        assert buildcache.load_saved(cfg) == {"2026-03-04-live", "2025-07-16-live"}
        buildcache.unmark_saved(cfg, "2026-03-04-live")
        assert not buildcache.is_saved(cfg, "2026-03-04-live")
        assert buildcache.load_saved(cfg) == {"2025-07-16-live"}
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_corrupt_list_reads_as_unknown_and_blocks_cleanup(monkeypatch) -> None:
    cfg = _tmp_cfg()
    try:
        buildcache._saved_path(cfg).parent.mkdir(parents=True, exist_ok=True)
        buildcache._saved_path(cfg).write_text("{ this is not valid json", encoding="utf-8")
        assert buildcache.load_saved(cfg) is None  # unreadable -> unknown
        # cleanup must NOT delete anything when the saved set is unknown
        leftover = buildcache.build_dir(cfg, "some-build")
        leftover.mkdir(parents=True)
        (leftover / "f").write_text("x")
        monkeypatch.setattr(buildcache.launch, "is_game_running", lambda: False)
        buildcache.cleanup(cfg)
        assert leftover.exists()  # preserved, because we couldn't confirm it's unsaved
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_cleanup_removes_unsaved_keeps_saved(monkeypatch) -> None:
    cfg = _tmp_cfg()
    try:
        monkeypatch.setattr(buildcache.launch, "is_game_running", lambda: False)
        for bid in ("keep-me", "drop-me"):
            d = buildcache.build_dir(cfg, bid)
            d.mkdir(parents=True)
            (d / "f").write_text("x")
        buildcache.mark_saved(cfg, "keep-me")
        buildcache.cleanup(cfg)
        assert buildcache.build_dir(cfg, "keep-me").exists()
        assert not buildcache.build_dir(cfg, "drop-me").exists()
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_delete_build_unmarks_and_removes_dir() -> None:
    cfg = _tmp_cfg()
    try:
        d = buildcache.build_dir(cfg, "b")
        d.mkdir(parents=True)
        (d / "f").write_text("x")
        buildcache.mark_saved(cfg, "b")
        buildcache.delete_build(cfg, "b")
        assert not buildcache.is_saved(cfg, "b")
        assert not d.exists()
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_verify_sizes_passes_and_fails() -> None:
    d = Path(tempfile.mkdtemp(prefix="bc_verify_"))
    try:
        (d / "a.sga").write_bytes(b"0123456789")
        records = [_rec("a.sga", 10)]
        assert buildcache.verify_sizes(records, d)
        assert not buildcache.verify_sizes([_rec("a.sga", 11)], d)  # wrong size
        assert not buildcache.verify_sizes([_rec("missing.sga", 1)], d)  # absent
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_verify_sizes_tolerates_runtime_logs() -> None:
    """A .log the game rewrites on launch drifts in size (depot vs live vs store), so
    it must not flag a build as stale. Non-log files stay strictly size-checked."""
    d = Path(tempfile.mkdtemp(prefix="bc_verify_log_"))
    try:
        (d / "a.sga").write_bytes(b"0123456789")
        (d / "Aegis_RelicCardinal.log").write_bytes(b"y" * 1609)  # manifest expects 1611
        logrec = _rec("Aegis_RelicCardinal.log", 1611)
        assert buildcache.verify_sizes([_rec("a.sga", 10), logrec], d)  # wrong-size log OK
        assert service._is_runtime_log("dir/Aegis_RelicCardinal.log")
        assert not service._is_runtime_log("data.sga")
        # a wrong-size NON-log still fails the check
        assert not buildcache.verify_sizes([_rec("a.sga", 11), logrec], d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_build_is_ready_decision_matrix(monkeypatch) -> None:
    d = Path(tempfile.mkdtemp(prefix="bc_ready_"))
    try:
        reports: list[str] = []
        report = progress.Reporter(lambda e: e is not None and reports.append(e.key))
        cfg = object()  # _build_is_ready only passes cfg to (monkeypatched) buildcache
        service._SESSION_BUILT.clear()

        # missing dir -> not ready
        assert service._build_is_ready(cfg, "x", d / "nope", [], report) is False

        # composed this session -> trusted, no checks
        service._SESSION_BUILT.add("x")
        assert service._build_is_ready(cfg, "x", d, [], report) is True
        service._SESSION_BUILT.discard("x")

        # saved + size check passes -> ready
        monkeypatch.setattr(buildcache, "is_saved", lambda c, b: True)
        monkeypatch.setattr(buildcache, "verify_sizes", lambda r, t, progress=None: True)
        assert service._build_is_ready(cfg, "x", d, [], report) is True
        service._SESSION_BUILT.discard("x")

        # saved but stale -> not ready, user told it's rebuilding
        monkeypatch.setattr(buildcache, "verify_sizes", lambda r, t, progress=None: False)
        reports.clear()
        assert service._build_is_ready(cfg, "y", d, [], report) is False
        assert "rebuild" in reports

        # not saved, not this session -> not ready
        monkeypatch.setattr(buildcache, "is_saved", lambda c, b: False)
        assert service._build_is_ready(cfg, "z", d, [], report) is False
    finally:
        service._SESSION_BUILT.clear()
        shutil.rmtree(d, ignore_errors=True)


def test_build_dir_rejects_traversal_ids() -> None:
    cfg = _tmp_cfg()
    try:
        for bad in (".", "..", ""):
            with pytest.raises(ValueError):
                buildcache.build_dir(cfg, bad)
        # a normal build id still maps to its own child directory
        assert buildcache.build_dir(cfg, "2026-03-04-live").name == "2026-03-04-live"
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_mark_saved_refuses_to_overwrite_unreadable_list() -> None:
    cfg = _tmp_cfg()
    try:
        path = buildcache._saved_path(cfg)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{ not valid json", encoding="utf-8")
        assert buildcache.load_saved(cfg) is None  # unreadable -> unknown
        buildcache.mark_saved(cfg, "new-build")  # must NOT clobber the file
        assert buildcache.load_saved(cfg) is None  # still unreadable, not replaced
        assert path.read_text(encoding="utf-8") == "{ not valid json"
    finally:
        shutil.rmtree(cfg.project_root, ignore_errors=True)


def test_delta_size_excludes_hard_linked_seed_files() -> None:
    d = Path(tempfile.mkdtemp(prefix="bc_size_"))
    try:
        build = d / "build"
        build.mkdir()
        # a file unique to the build (delta) -> counted
        (build / "delta.sga").write_bytes(b"x" * 100)
        # a file hard-linked to something outside the build (like the live install)
        # -> shared, should be excluded
        outside = d / "live_file"
        outside.write_bytes(b"y" * 1000)
        os.link(outside, build / "seed.sga")
        assert buildcache.delta_size(build) == 100  # only the delta file's bytes
    finally:
        shutil.rmtree(d, ignore_errors=True)
