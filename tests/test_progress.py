"""Playback progress: the promises the notification line makes to the user.

Every phase names itself; a percentage appears only where real work was counted,
never walks backwards inside a phase, and reaches the UI rate-limited; and the
long disk phases are both measured and cancellable inside a single large file.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import deltaseed, depot, progress, service
from aoe4replay.hashcache import HashCache
from aoe4replay.manifest import ManifestRecord


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="progress_test_"))


def _collect() -> tuple[progress.Reporter, list[progress.Event | None]]:
    events: list[progress.Event | None] = []
    return progress.Reporter(events.append), events


def _unthrottled(monkeypatch) -> None:
    monkeypatch.setattr(progress.Reporter, "MIN_INTERVAL", 0.0)


def _record(path: str, data: bytes) -> ManifestRecord:
    return ManifestRecord(
        path=path, size=len(data), chunks=1, sha1=hashlib.sha1(data).hexdigest()  # noqa: S324
    )


# --- Reporter ------------------------------------------------------------------


def test_phase_change_is_always_emitted_with_its_label() -> None:
    rep, events = _collect()
    rep.phase("seed")
    rep.phase("download")  # immediately after: a phase change is never throttled
    assert [e.key for e in events] == ["seed", "download"]
    assert events[0].label == progress.PHASES["seed"].label
    assert events[0].pct is None  # entering a phase claims no progress


def test_percentage_never_walks_backwards_inside_a_phase(monkeypatch) -> None:
    _unthrottled(monkeypatch)
    rep, events = _collect()
    rep.phase("download")
    rep.update(60)
    rep.update(5)  # e.g. DepotDownloader restarting after a reconnect
    assert events[-1].pct == 60


def test_a_new_phase_starts_its_percentage_afresh(monkeypatch) -> None:
    _unthrottled(monkeypatch)
    rep, events = _collect()
    rep.phase("seed")
    rep.update(90)
    rep.phase("verify")
    rep.update(10)
    assert events[-1].key == "verify"
    assert events[-1].pct == 10


def test_updates_are_throttled_but_completion_always_lands() -> None:
    rep, events = _collect()
    rep.phase("seed")
    for pct in range(1, 100):
        rep.update(pct)  # a burst far faster than MIN_INTERVAL
    rep.update(100)
    # the burst collapsed to (almost) nothing, and 100% was not dropped with it
    assert len(events) < 10
    assert events[-1].pct == 100


def test_a_broken_sink_never_reaches_the_worker() -> None:
    def explode(_event):
        raise RuntimeError("UI went away")

    rep = progress.Reporter(explode)
    rep.phase("download")  # must not raise
    rep.update(50, force=True)
    rep.clear()


def test_clear_sends_none() -> None:
    rep, events = _collect()
    rep.phase("launch")
    rep.clear()
    assert events[-1] is None
    assert rep.key is None


def test_update_before_any_phase_is_ignored() -> None:
    rep, events = _collect()
    rep.update(50, force=True)
    assert events == []


def test_unknown_phase_still_reads_as_words() -> None:
    rep, events = _collect()
    rep.phase("some_new_step")
    assert events[0].label == "Some new step"


def test_only_the_failed_close_is_an_alert() -> None:
    """The one line that asks the user to act is drawn in the warning colour;
    every other phase is progress."""
    alerts = {key for key, phase in progress.PHASES.items() if phase.alert}
    assert alerts == {"close_failed"}
    rep, events = _collect()
    rep.phase("close_failed")
    assert events[-1].alert and not events[-1].animated
    rep.phase("closing")
    assert not events[-1].alert and events[-1].animated


def test_percentages_are_clamped(monkeypatch) -> None:
    _unthrottled(monkeypatch)
    rep, events = _collect()
    rep.phase("store")
    rep.update(140)
    assert events[-1].pct == 100


# --- Event text and formatting -------------------------------------------------


def test_event_text_shows_only_what_is_known() -> None:
    assert progress.Event("x", "Working").text() == "Working"
    assert progress.Event("x", "Working", 42.4).text() == "Working 42%"
    assert (
        progress.Event("x", "Working", 42.4, "4.8 / 11.4 GB").text()
        == "Working 42% · 4.8 / 11.4 GB"
    )


def test_byte_pair_uses_the_totals_unit() -> None:
    gb = 1024**3
    # the left number stays in GB while it is still small, instead of reading
    # "512.0 MB / 11.4 GB" and then jumping units as it grows
    assert progress.fmt_byte_pair(gb // 2, int(11.4 * gb)) == "0.5 / 11.4 GB"
    assert progress.fmt_byte_pair(0, 0) == "0 / 0 B"


def test_count_is_grouped() -> None:
    assert progress.fmt_count(3204, 15454) == "3,204 / 15,454 files"


def test_sinks_render_percent_and_detail(monkeypatch) -> None:
    _unthrottled(monkeypatch)
    rep, events = _collect()
    rep.phase("verify")
    mb = 1024**2
    rep.bytes_sink()(512 * mb, 1024 * mb)
    assert events[-1].pct == 50
    assert events[-1].detail == "0.5 / 1.0 GB"
    rep.phase("saved")
    rep.count_sink()(1, 4)
    assert events[-1].detail == "1 / 4 files"


# --- deltaseed: the 10-18 GB copy and the hash pass are measured ----------------


def _seed_fixture(sizes: dict[str, int]) -> tuple[Path, Path, Path]:
    live, target = _tmp(), _tmp()
    for name, size in sizes.items():
        (live / name).write_bytes(b"x" * size)
    manifest_bin = live / "1_2.manifest"
    manifest_bin.write_bytes(b"m")
    return live, target, manifest_bin


def test_seed_copy_reports_bytes_from_zero_to_total(monkeypatch) -> None:
    # the Python block-copy path (a no-op on branches without the native copy)
    monkeypatch.setattr(deltaseed, "_NATIVE_COPY", None, raising=False)
    monkeypatch.setattr(deltaseed, "_BLOCK", 4)  # several blocks per file
    live, target, manifest_bin = _seed_fixture({"a.sga": 10, "b.sga": 7})
    try:
        calls: list[tuple[int, int]] = []
        deltaseed.prepare_seed(
            live, 1, 2, manifest_bin, ["a.sga", "b.sga", "new.sga"], target,
            on_progress=lambda done, total: calls.append((done, total)),
        )
        assert calls[0] == (0, 17)  # the size is on screen before the first block
        assert calls[-1] == (17, 17)
        dones = [d for d, _ in calls]
        assert dones == sorted(dones)  # only ever climbs
        assert len(calls) > 3  # it moved *inside* the files, not just between them
        assert (target / "a.sga").read_bytes() == b"x" * 10  # still a faithful copy
    finally:
        shutil.rmtree(live, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)


def test_seed_copy_honours_cancel_inside_one_large_file(monkeypatch) -> None:
    """The ✕ used to be checked only between files, so one multi-gigabyte
    archive was an uninterruptible wait."""
    # the Python block-copy path (a no-op on branches without the native copy)
    monkeypatch.setattr(deltaseed, "_NATIVE_COPY", None, raising=False)
    monkeypatch.setattr(deltaseed, "_BLOCK", 4)
    live, target, manifest_bin = _seed_fixture({"huge.sga": 64})
    try:
        cancel = threading.Event()
        seen: list[int] = []

        def on_progress(done: int, _total: int) -> None:
            seen.append(done)
            if done >= 8:  # two blocks into the only file
                cancel.set()

        with pytest.raises(depot.DownloadCancelled):
            deltaseed.prepare_seed(
                live, 1, 2, manifest_bin, ["huge.sga"], target,
                cancel=cancel, on_progress=on_progress,
            )
        assert max(seen) < 64  # it stopped part-way through the file
    finally:
        shutil.rmtree(live, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)


def test_verify_reports_bytes_hashed(monkeypatch) -> None:
    monkeypatch.setattr(deltaseed, "_BLOCK", 4)
    target = _tmp()
    try:
        data = b"0123456789"
        (target / "f.sga").write_bytes(data)
        calls: list[tuple[int, int]] = []
        deltaseed.verify_downloads(
            [_record("f.sga", data)], ["f.sga"], target,
            on_progress=lambda done, total: calls.append((done, total)),
        )
        assert calls[0] == (0, 10)
        assert calls[-1] == (10, 10)
    finally:
        shutil.rmtree(target, ignore_errors=True)


# --- service: the first long wait after Play ------------------------------------


def test_scan_is_cancellable_and_keeps_the_hashes_it_already_did(monkeypatch) -> None:
    """Cancelling the install scan used to discard every hash computed so far,
    so each retry started from zero — three attempts could make no progress."""
    root, install = _tmp(), _tmp()
    try:
        files = {"a.sga": b"alpha", "b.sga": b"bravo", "c.sga": b"charlie"}
        for name, data in files.items():
            (install / name).write_bytes(data)
        records = [_record(name, data) for name, data in files.items()]
        cfg = SimpleNamespace(project_root=root, steam_install=install)

        # Cancel once the first file has been settled. Hashes run a few files
        # ahead of the line, so which of the others got hashed is timing-
        # dependent; what must hold is that finished work survives.
        _unthrottled(monkeypatch)
        cancel = threading.Event()
        rep = progress.Reporter(lambda e: cancel.set() if e and e.pct else None)
        rep.phase("scan")
        with pytest.raises(depot.DownloadCancelled):
            service._plan_sources(cfg, records, rep, cancel=cancel)

        cache = HashCache(root / ".aoe4-work" / "seed-hash-cache.tsv")
        cache.load()
        first = str((install / "a.sga").resolve())
        assert first in cache._entries  # the work done before the cancel survived
        for name, data in files.items():  # and whatever was saved is right
            entry = cache._entries.get(str((install / name).resolve()))
            if entry:
                assert entry[2] == hashlib.sha1(data).hexdigest()  # noqa: S324
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(install, ignore_errors=True)


def test_scan_reports_a_file_count(monkeypatch) -> None:
    _unthrottled(monkeypatch)
    root, install = _tmp(), _tmp()
    try:
        files = {"a.sga": b"alpha", "b.sga": b"bravo"}
        for name, data in files.items():
            (install / name).write_bytes(data)
        records = [_record(name, data) for name, data in files.items()]
        cfg = SimpleNamespace(project_root=root, steam_install=install)
        rep, events = _collect()
        rep.phase("scan")

        _reuse, to_download, from_seed = service._plan_sources(cfg, records, rep)

        assert (from_seed, to_download) == (2, [])
        assert events[-1].pct == 100
        assert events[-1].detail == "2 / 2 files"
    finally:
        shutil.rmtree(root, ignore_errors=True)
        shutil.rmtree(install, ignore_errors=True)


# --- depot: the silent backoff is announced -------------------------------------


def test_retry_is_announced_before_the_backoff(monkeypatch) -> None:
    cancel = threading.Event()
    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "depot.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(tempfile.mkdtemp()))
    monkeypatch.setattr(depot, "_run_capturing", lambda *a, **k: (1, "transient CDN error"))
    monkeypatch.setattr(cancel, "wait", lambda _delay: True)  # cancel during the wait

    announced: list[tuple[int, int]] = []
    with pytest.raises(depot.DownloadCancelled):
        depot._run_with_retry(
            object(), ["-app", "x"], None, cancel,
            on_retry=lambda attempt, of: announced.append((attempt, of)),
        )
    assert announced == [(2, depot._MAX_ATTEMPTS)]


def test_fetch_manifest_passes_cancel_through(monkeypatch) -> None:
    """The live-manifest fetch inside the seed step was the one call the ✕
    could not reach."""
    seen: dict[str, object] = {}

    def fake_retry(cfg, args, progress=None, cancel=None, on_retry=None):
        seen["cancel"] = cancel
        raise depot.DownloadCancelled("Download cancelled.")

    monkeypatch.setattr(depot, "_run_with_retry", fake_retry)
    build = SimpleNamespace(depots=[SimpleNamespace(id="1466861", manifest="42")])
    monkeypatch.setattr(depot, "_depot_args", lambda cfg, b: [])
    monkeypatch.setattr(depot, "_auth_args", lambda cfg: [])
    cancel = threading.Event()
    d = _tmp()
    try:
        with pytest.raises(depot.DownloadCancelled):
            depot.fetch_manifest(object(), build, d, cancel=cancel)
        assert seen["cancel"] is cancel
    finally:
        shutil.rmtree(d, ignore_errors=True)
