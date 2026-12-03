"""Download cancellation: a set cancel event aborts with DownloadCancelled
instead of running/retrying DepotDownloader."""

from __future__ import annotations

import shutil
import tempfile
import threading
from pathlib import Path

import pytest

from aoe4replay import buildmap, depot, service


def test_download_cancelled_is_reexported() -> None:
    # the panel catches it via the service module
    assert service.DownloadCancelled is depot.DownloadCancelled


def test_run_with_retry_aborts_before_running_when_already_cancelled(monkeypatch) -> None:
    ran = {"called": False}

    def _fake_capture(exe, args, progress, cancel=None, cwd=None):  # pragma: no cover
        ran["called"] = True
        return 0, ""

    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "depot.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(tempfile.mkdtemp()))
    monkeypatch.setattr(depot, "_run_capturing", _fake_capture)

    cancel = threading.Event()
    cancel.set()
    with pytest.raises(depot.DownloadCancelled):
        depot._run_with_retry(object(), ["-app", "x"], None, cancel)
    assert ran["called"] is False  # cancelled before the process was even started


def test_run_with_retry_aborts_in_backoff_on_cancel(monkeypatch) -> None:
    """A transient failure schedules a retry; a cancel during the backoff wait
    aborts immediately rather than sleeping out the delay."""
    cancel = threading.Event()

    def _fake_capture(exe, args, progress, cancel=None, cwd=None):
        return 1, "transient CDN error"  # non-fatal -> would normally retry

    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "depot.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(tempfile.mkdtemp()))
    monkeypatch.setattr(depot, "_run_capturing", _fake_capture)
    # the cancellable backoff calls cancel.wait(delay); simulate the user cancelling then
    monkeypatch.setattr(cancel, "wait", lambda _delay: True)

    with pytest.raises(depot.DownloadCancelled):
        depot._run_with_retry(object(), ["-app", "x"], None, cancel)


def test_run_with_retry_raises_steam_auth_error_on_login_failure(monkeypatch) -> None:
    """A login/auth failure surfaces as SteamAuthError so the GUI can reconnect."""
    monkeypatch.setattr(depot.tools, "ensure_depotdownloader", lambda cfg: "depot.exe")
    monkeypatch.setattr(depot, "_login_state_dir", lambda cfg: Path(tempfile.mkdtemp()))
    monkeypatch.setattr(
        depot, "_run_capturing", lambda *a, **k: (1, "Logon requires a webauth token")
    )
    with pytest.raises(depot.SteamAuthError):
        depot._run_with_retry(object(), ["-app", "x"])


def test_fetch_manifest_ignores_empty_cached_and_refetches(monkeypatch) -> None:
    """An empty/corrupt cached manifest must not be reused — it would cause a
    permanent 'no records' error; fetch_manifest re-fetches instead."""
    d = Path(tempfile.mkdtemp(prefix="manfetch_"))
    try:
        build = buildmap.Build(
            name="b", build_id="b", valid_from=None, valid_to=None,
            depots=(buildmap.Depot(id="1466861", manifest="999"),),
        )
        expected = d / "manifest_1466861_999.txt"
        expected.write_text("", encoding="utf-8")  # empty cache -> must be ignored

        def fake_fetch(cfg, args, *a, **k):  # the (mocked) DepotDownloader writes a good one
            expected.write_text(f"100 1 {'a' * 40} 0 file.sga\n", encoding="utf-8")

        monkeypatch.setattr(depot, "_run_with_retry", fake_fetch)
        monkeypatch.setattr(depot, "_depot_args", lambda cfg, build: [])
        monkeypatch.setattr(depot, "_auth_args", lambda cfg: [])

        got = depot.fetch_manifest(object(), build, d)
        assert got == expected
        assert depot.parse_manifest(got)  # the re-fetched manifest has records
    finally:
        shutil.rmtree(d, ignore_errors=True)
