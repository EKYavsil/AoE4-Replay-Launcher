"""download_replay: the WorldsEdge blob source is primary (one metadata call, then
a direct Azure-blob download); the legacy per-perspective Relic endpoint is the
fallback. A definitive 'no replay' (delete) is never second-guessed; any other
failure falls through to the other source."""

from __future__ import annotations

import gzip
import json
import shutil
import tempfile
import urllib.error
from pathlib import Path

import pytest

from aoe4replay import aoe4world

_RAW_REPLAY = b"\x00\x10" + b"AOE4_RE" + b"\x00" * 48  # raw, contains the signature
_GZIP_REPLAY = gzip.compress(_RAW_REPLAY)             # how the blob source serves it

_WE = "worldsedgelink.com"       # metadata host (primary)
_RELIC = "api.ageofempires.com"  # legacy per-perspective host (fallback)
_BLOB = "blob.core.windows.net"  # Azure blob — the actual replay bytes


class _Resp:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def read(self) -> bytes:
        return self._data


def _blob(i: int) -> str:
    return f"https://x.{_BLOB}/cloudfiles/{i}/age4/M_1.gz?sig=x"


def _entry(url: str, datatype: int = 0, pid: int = 1) -> dict:
    return {"profile_id": pid, "matchhistory_id": 1, "url": url, "size": 1, "datatype": datatype}


def _we_payload(entries: list[dict], code: int = 0) -> bytes:
    return json.dumps(
        {"result": {"code": code, "message": "x"}, "expiryUnix": 0,
         "replayFiles": entries or None}
    ).encode()


def _install(monkeypatch, handler) -> list[str]:
    """Route urlopen by URL through ``handler(url) -> bytes`` (raise inside it to
    simulate an HTTP/network error). Returns the ordered list of URLs opened."""
    order: list[str] = []

    def fake_open(req, timeout=None):  # noqa: ARG001
        order.append(req.full_url)
        return _Resp(handler(req.full_url))

    monkeypatch.setattr(aoe4world.urllib.request, "urlopen", fake_open)
    return order


def test_primary_worldsedge_success(monkeypatch) -> None:
    """One metadata call + one blob download; the legacy host is never touched and
    the replay is stored as received (gzip)."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        blob = _blob(1)

        def handler(url):
            if _WE in url:  # aux datatype-1 entry present -> must be ignored
                return _we_payload([_entry(blob, 0), _entry(_blob(9), 1)])
            if url == blob:
                return _GZIP_REPLAY
            raise AssertionError(f"unexpected url {url}")

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is True
        assert dest.read_bytes() == _GZIP_REPLAY  # stored as received
        assert sum(_WE in u for u in order) == 1  # a single metadata request
        assert not any(_RELIC in u for u in order)  # legacy host untouched
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_worldsedge_not_found_does_not_fall_back(monkeypatch) -> None:
    """A delete (NOT_FOUND) is definitive on every source, so the fallback must not
    run — the match simply has no replay."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"

        def handler(url):
            if _WE in url:
                return _we_payload([], code=2)  # NOT_FOUND
            raise AssertionError(f"fallback must not run for a delete: {url}")

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is False
        assert not dest.exists()
        assert not any(_RELIC in u for u in order)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_worldsedge_rate_limited_falls_back_to_relic(monkeypatch) -> None:
    """When the primary is rate-limited (not a delete), the legacy per-perspective
    endpoint is tried and can still succeed."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"

        def handler(url):
            if _WE in url:
                raise urllib.error.HTTPError(url, 429, "rate", {}, None)
            if _RELIC in url:
                return _RAW_REPLAY
            raise AssertionError(url)

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is True
        assert dest.read_bytes() == _RAW_REPLAY
        assert any(_RELIC in u for u in order)  # fell back to the legacy host
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_both_sources_rate_limited_raises_rate_limit(monkeypatch) -> None:
    """Both sources down with a 429 -> a RuntimeError carrying the actionable
    'wait and retry' note (not a silent failure)."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"

        def handler(url):
            raise urllib.error.HTTPError(url, 429, "rate", {}, None)

        _install(monkeypatch, handler)
        with pytest.raises(RuntimeError) as ei:
            aoe4world.download_replay(1, [10, 20], dest)
        assert "429" in str(ei.value)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_worldsedge_tries_real_replays_in_order(monkeypatch) -> None:
    """datatype-0 entries are tried in listed order until one is a valid replay; a
    failing blob and a non-replay blob are skipped, aux (datatype-1) is never
    opened."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        b1, b2, b3, aux = _blob(1), _blob(2), _blob(3), _blob(9)

        def handler(url):
            if _WE in url:
                return _we_payload(
                    [_entry(aux, 1), _entry(b1, 0), _entry(b2, 0), _entry(b3, 0)]
                )
            if url == b1:
                raise urllib.error.URLError("boom")  # network error -> next
            if url == b2:
                return gzip.compress(b'{"error":"x"}')  # 200 but not a replay -> next
            if url == b3:
                return _GZIP_REPLAY  # valid
            raise AssertionError(url)

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10], dest) is True
        assert dest.read_bytes() == _GZIP_REPLAY
        assert aux not in order  # datatype-1 never opened
        assert order.index(b1) < order.index(b2) < order.index(b3)  # listed order
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_relic_fallback_tries_each_perspective(monkeypatch) -> None:
    """After the primary is unavailable, the fallback probes perspectives in turn;
    a 404 on the first falls through to the second, which has the replay."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        relic_order: list[str] = []

        def handler(url):
            if _WE in url:
                raise urllib.error.URLError("down")  # primary unavailable
            relic_order.append(url)
            if len(relic_order) == 1:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            return _RAW_REPLAY

        _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is True
        assert len(relic_order) == 2
        assert dest.read_bytes() == _RAW_REPLAY
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_relic_fallback_dedupes_ids(monkeypatch) -> None:
    """The fallback tries each unique perspective once; all-404 -> False (deleted)."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"

        def handler(url):
            if _WE in url:
                raise urllib.error.URLError("down")  # primary unavailable -> fall back
            raise urllib.error.HTTPError(url, 404, "nf", {}, None)

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 10, 20, 20], dest) is False
        assert len([u for u in order if _RELIC in u]) == 2  # each unique id once
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_non_replay_gzip_never_saved(monkeypatch) -> None:
    """A gzip-compressed error body (no AOE4_RE) from the blob must not be saved; the
    match then has no valid replay from either source -> False, nothing written."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        blob = _blob(1)

        def handler(url):
            if _WE in url:
                return _we_payload([_entry(blob, 0)])
            if url == blob:
                return gzip.compress(b'{"error":"nope"}')  # gzip, but no signature
            if _RELIC in url:
                raise urllib.error.HTTPError(url, 404, "nf", {}, None)
            raise AssertionError(url)

        _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10], dest) is False
        assert not dest.exists()  # nothing written
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_game_summary_anchors_on_searched_ids(monkeypatch) -> None:
    """A team/FFA replay shows the searched player (ids=), not two arbitrary reps."""
    game = {
        "game_id": 1,
        "teams": [
            [{"profile_id": 10, "name": "A", "result": "win", "civilization": "english"}],
            [{"profile_id": 20, "name": "B", "result": "loss", "civilization": "french"}],
            [{"profile_id": 30, "name": "C", "result": "loss", "civilization": "rus"}],
        ],
        "kind": "rm_team", "map": "Dry Arabia", "duration": 600,
        "started_at": "2025-01-01T00:00:00Z",
    }
    monkeypatch.setattr(aoe4world, "_get_json", lambda url, **k: game)

    default = aoe4world.game_summary(1)  # no ids -> first two team representatives
    assert default["_id1"] == 10

    anchored = aoe4world.game_summary(1, ids=(30, 10))  # searched player 30
    assert anchored["_id1"] == 30
    assert anchored["name1"] == "C"
    assert anchored["_id2"] == 10


def test_worldsedge_downloads_the_searched_players_perspective_first(monkeypatch) -> None:
    """The server lists perspectives in its own order; the searched player (first
    in profile_ids) is tried first, then the opponent, then the rest as listed.
    A replay holds only its recorder's chat, so this is whose chat Chat shows."""
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        listed = [_entry(_blob(1), pid=30), _entry(_blob(2), pid=20), _entry(_blob(3), pid=10)]

        def handler(url):
            if _WE in url:
                return _we_payload(listed)
            return _GZIP_REPLAY

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is True
        assert [u for u in order if _BLOB in u] == [_blob(3)]  # profile 10, not the listed first
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_a_missing_searched_perspective_falls_through_to_the_next(monkeypatch) -> None:
    d = Path(tempfile.mkdtemp(prefix="dl_"))
    try:
        dest = d / "r.rec"
        listed = [_entry(_blob(1), pid=30), _entry(_blob(2), pid=20), _entry(_blob(3), pid=10)]

        def handler(url):
            if _WE in url:
                return _we_payload(listed)
            if url == _blob(3):  # the searched player's blob is gone
                raise urllib.error.HTTPError(url, 404, "gone", {}, None)
            return _GZIP_REPLAY

        order = _install(monkeypatch, handler)
        assert aoe4world.download_replay(1, [10, 20], dest) is True
        assert [u for u in order if _BLOB in u] == [_blob(3), _blob(2)]  # then the opponent
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_preferred_order_keeps_the_rest_as_listed_and_tolerates_odd_ids() -> None:
    entries = [
        {"profile_id": 5}, {"profile_id": "20"}, {"profile_id": None}, {"profile_id": 7},
        {"profile_id": 10},
    ]
    ordered = aoe4world._preferred_first(entries, [10, None, 20, 10])
    assert [e["profile_id"] for e in ordered] == [10, "20", 5, None, 7]


def test_custom_games_put_the_searched_player_first_in_the_download_order() -> None:
    from aoe4replay import customgames

    order = customgames._download_order(30, 20, [10, 20, None, 30, 40, 0])
    assert order == [30, 20, 10, 40]
    assert customgames._download_order(None, 0, [10, 20]) == [10, 20]
