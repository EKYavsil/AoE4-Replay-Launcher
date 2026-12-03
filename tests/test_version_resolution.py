"""Resolution is exe-version-first: an unparseable timestamp (e.g. a non-Gregorian
locale calendar) must NOT block resolving a replay whose version is in the map."""

from __future__ import annotations

import shutil
import tempfile
from datetime import datetime
from pathlib import Path

import pytest

from aoe4replay import buildmap, replay, service


def _fake_replay(timestamp: str) -> bytes:
    # 4 pad bytes, AOE4_RE, 1 pad byte, then the UTF-16-LE timestamp string
    return b"\x00\x00\x00\x00AOE4_RE\x00" + timestamp.encode("utf-16-le") + b"\x00\x00"


def test_read_timestamp_optional_none_on_unparseable() -> None:
    d = Path(tempfile.mkdtemp(prefix="rts_"))
    try:
        good = d / "good.rec"
        good.write_bytes(_fake_replay("06.12.2023 08:27"))
        assert replay.read_timestamp_optional(good) is not None  # parses fine

        bad = d / "bad.rec"
        bad.write_bytes(_fake_replay("٠٧/٠٥/٤٧ ٠٨:١٢"))  # Arabic-Indic digits -> unparseable
        assert replay.read_timestamp_optional(bad) is None  # returns None, doesn't raise

        nope = d / "nope.rec"
        nope.write_bytes(b"no signature here")
        assert replay.read_timestamp_optional(nope) is None
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _build(version: int) -> buildmap.Build:
    return buildmap.Build(
        name="2025-07-16-live", build_id="2025-07-16-live",
        valid_from=None, valid_to=None, depots=(), version=version,
    )


def test_build_for_replay_resolves_by_version_without_timestamp(monkeypatch) -> None:
    monkeypatch.setattr(service.replay, "read_version", lambda _p: 5602)
    monkeypatch.setattr(service.buildmap, "load_build_map", lambda _p: [_build(5602)])
    monkeypatch.setattr(service, "_build_map_path", lambda _c: Path("x"))
    # stamp=None (timestamp couldn't be read) must still resolve via the version
    got = service._build_for_replay(object(), Path("dummy.rec"), None)
    assert got.build_id == "2025-07-16-live"


def test_build_for_replay_raises_without_version_or_timestamp(monkeypatch) -> None:
    monkeypatch.setattr(service.replay, "read_version", lambda _p: None)
    monkeypatch.setattr(service.buildmap, "load_build_map", lambda _p: [])
    monkeypatch.setattr(service, "_build_map_path", lambda _c: Path("x"))
    with pytest.raises(RuntimeError):
        service._build_for_replay(object(), Path("dummy.rec"), None)


def test_year_first_slash_timestamp_parses() -> None:
    assert replay.parse_timestamp_text("2026/2/18 22:09") == datetime(2026, 2, 18, 22, 9)


def test_build_for_replay_uses_aoe4world_utc_when_timestamp_unreadable(monkeypatch) -> None:
    # version not in the map + timestamp unreadable (stamp=None), but the replay
    # carries an aoe4world game id -> resolve by aoe4world UTC instead of raising
    monkeypatch.setattr(service.replay, "read_version", lambda _p: 9999)
    monkeypatch.setattr(service.buildmap, "load_build_map", lambda _p: [_build(5602)])
    monkeypatch.setattr(service, "_build_map_path", lambda _c: Path("x"))
    monkeypatch.setattr(service.replay, "read_match_id", lambda _p: 12345)
    monkeypatch.setattr(service.aoe4world, "game_started_at_utc", lambda _g: datetime(2025, 8, 1))
    seen: dict = {}
    monkeypatch.setattr(
        service, "resolve_build",
        lambda _cfg, when: seen.update(when=when) or _build(0),
    )
    service._build_for_replay(object(), Path("renamed.rec"), None)  # any name; stamp=None
    assert seen["when"] == datetime(2025, 8, 1)  # used aoe4world UTC, didn't raise


def test_replay_build_is_saved_locally(monkeypatch) -> None:
    here = Path(tempfile.mkdtemp(prefix="saved_"))
    try:
        monkeypatch.setattr(service.replay, "read_version", lambda _p: 5602)
        monkeypatch.setattr(service.buildmap, "load_build_map", lambda _p: [_build(5602)])
        monkeypatch.setattr(service, "_build_map_path", lambda _c: Path("x"))
        monkeypatch.setattr(service.buildcache, "build_dir", lambda _c, _b: here)

        monkeypatch.setattr(service.buildcache, "is_saved", lambda _c, _b: True)
        assert service.replay_build_is_saved_locally(object(), Path("r.rec")) is True

        monkeypatch.setattr(service.buildcache, "is_saved", lambda _c, _b: False)
        assert service.replay_build_is_saved_locally(object(), Path("r.rec")) is False

        monkeypatch.setattr(service.replay, "read_version", lambda _p: None)
        assert service.replay_build_is_saved_locally(object(), Path("r.rec")) is False
    finally:
        shutil.rmtree(here, ignore_errors=True)


def _dated_build() -> buildmap.Build:
    return buildmap.Build(
        name="b", build_id="b", depots=(),
        valid_from=datetime(2025, 7, 16), valid_to=datetime(2025, 10, 30),
    )


def test_runasdate_when_clamps_to_validity() -> None:
    b = _dated_build()

    def stamp(value: datetime) -> replay.ReplayStamp:
        return replay.ReplayStamp(text="?", value=value)

    # a timestamp that parsed to a wrong year is clamped into the validity window
    assert service._runasdate_when(stamp(datetime(1447, 5, 7)), b) == b.valid_from
    assert service._runasdate_when(stamp(datetime(2047, 1, 1)), b) == b.valid_to
    # an in-range timestamp is used as-is
    assert service._runasdate_when(stamp(datetime(2025, 8, 1)), b) == datetime(2025, 8, 1)
    # no timestamp -> the build's start date
    assert service._runasdate_when(None, b) == b.valid_from
