"""Version-first build resolution: the locale-independent primary key."""

from __future__ import annotations

from datetime import datetime

from aoe4replay import buildmap


def _build(bid: str, version: int = 0, valid_from: datetime | None = None) -> buildmap.Build:
    return buildmap.Build(
        name=bid, build_id=bid, valid_from=valid_from, valid_to=None,
        depots=(buildmap.Depot(id="1466861", manifest="m"),), version=version,
    )


def test_build_for_version_returns_exact_match() -> None:
    builds = [_build("a", 5602), _build("b", 8719), _build("c", 9737)]
    assert buildmap.build_for_version(8719, builds).build_id == "b"


def test_build_for_version_none_when_unknown() -> None:
    builds = [_build("a", 5602), _build("b", 8719)]
    assert buildmap.build_for_version(9999, builds) is None
    assert buildmap.build_for_version(0, builds) is None  # replay with no version


def test_build_for_version_none_on_collision() -> None:
    # Two builds claiming the same version must NOT be guessed between.
    builds = [_build("a", 8719), _build("b", 8719)]
    assert buildmap.build_for_version(8719, builds) is None


def test_version_round_trips_through_entry() -> None:
    entry = buildmap.build_to_entry(_build("a", 8719))
    assert entry["version"] == 8719
    assert buildmap._build_from_dict(entry).version == 8719


def test_entry_omits_version_when_absent() -> None:
    assert "version" not in buildmap.build_to_entry(_build("a", 0))
