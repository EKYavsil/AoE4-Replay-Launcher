"""Safety guards of the Action's aoe4world version sync (scripts/fetch_current_patch.py)."""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

_SCRIPT = Path(__file__).parent.parent / "scripts" / "fetch_current_patch.py"
_spec = importlib.util.spec_from_file_location("fetch_current_patch", _SCRIPT)
fcp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fcp)


def _run(entries, patch, monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="fcp_test_"))
    try:
        mapfile = d / "map.json"
        mapfile.write_text(json.dumps(entries), encoding="utf-8")
        monkeypatch.setattr(fcp, "current_patch", lambda: patch)
        monkeypatch.setattr(sys, "argv", ["fetch_current_patch.py", str(mapfile)])
        fcp.main()
        loaded = json.loads(mapfile.read_text(encoding="utf-8"))
        return {e["buildId"]: e.get("version") for e in loaded}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _entries(*specs):
    # specs: (buildId, validFrom, version|None)
    return [
        {"buildId": b, "validFrom": vf, "validTo": None, "depots": [],
         **({"version": v} if v else {})}
        for b, vf, v in specs
    ]


def test_fills_latest_when_patch_is_new(monkeypatch):
    entries = _entries(("old", "2026-05-01", 100), ("new", "2026-06-01", None))
    assert _run(entries, 200, monkeypatch) == {"old": 100, "new": 200}


def test_noop_when_patch_already_covered(monkeypatch):
    entries = _entries(("old", "2026-05-01", 100), ("new", "2026-06-01", None))
    # players haven't moved to the new build yet -> aoe4world still shows 100
    assert _run(entries, 100, monkeypatch)["new"] is None  # not given the stale patch


def test_never_overwrites_a_differing_version(monkeypatch):
    entries = _entries(("old", "2026-05-01", 100), ("new", "2026-06-01", 150))
    assert _run(entries, 200, monkeypatch)["new"] == 150  # left for manual review


def test_picks_mode_patch(monkeypatch):
    sample = {"games": [{"patch": 10604}] * 8 + [{"patch": 99}] * 2}  # 99 = PUP outlier

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return json.dumps(sample).encode()

    monkeypatch.setattr(fcp.urllib.request, "urlopen", lambda *a, **k: _Resp())
    assert fcp.current_patch() == 10604
