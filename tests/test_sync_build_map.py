"""sync_build_map merge: remote is authoritative per key, but local-only
enrichments (harvested version / replayVersionOverride) survive, and an
unreadable local map aborts the sync instead of being overwritten."""

from __future__ import annotations

import json
import shutil
import tempfile
from pathlib import Path

from aoe4replay import service


class _Cfg:
    def __init__(self, root: Path) -> None:
        self.project_root = root


def _fake_urlopen(payload: list):
    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return json.dumps(payload).encode("utf-8")

    def _open(_request, timeout=None):  # noqa: ARG001
        return _Resp()

    return _open


def _write_local(root: Path, entries: list | str) -> Path:
    path = root / "data" / "aoe4-build-map.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        entries if isinstance(entries, str) else json.dumps(entries), encoding="utf-8"
    )
    return path


def test_sync_preserves_local_version_but_takes_remote_manifest(monkeypatch) -> None:
    root = Path(tempfile.mkdtemp(prefix="sync_"))
    try:
        path = _write_local(root, [{
            "buildId": "b1",
            "depots": [{"id": "1", "manifest": "OLD"}],
            "version": 123,
            "replayVersionOverride": 456,
            "validFrom": "2025-01-01",
        }])
        # remote updates the manifest but carries no version/override
        remote = [{
            "buildId": "b1",
            "depots": [{"id": "1", "manifest": "NEW"}],
            "validFrom": "2025-01-01",
        }]
        monkeypatch.setattr(service.urllib.request, "urlopen", _fake_urlopen(remote))

        assert service.sync_build_map(_Cfg(root)) is True
        merged = {e["buildId"]: e for e in json.loads(path.read_text(encoding="utf-8"))}
        assert merged["b1"]["depots"][0]["manifest"] == "NEW"  # remote authoritative
        assert merged["b1"]["version"] == 123                  # local enrichment kept
        assert merged["b1"]["replayVersionOverride"] == 456
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_sync_aborts_on_unreadable_local(monkeypatch) -> None:
    root = Path(tempfile.mkdtemp(prefix="sync_"))
    try:
        path = _write_local(root, "{ this is not valid json")
        monkeypatch.setattr(
            service.urllib.request, "urlopen",
            _fake_urlopen([{"buildId": "b1", "depots": [{"id": "1", "manifest": "M"}]}]),
        )
        assert service.sync_build_map(_Cfg(root)) is False  # refused
        assert path.read_text(encoding="utf-8") == "{ this is not valid json"  # untouched
    finally:
        shutil.rmtree(root, ignore_errors=True)
