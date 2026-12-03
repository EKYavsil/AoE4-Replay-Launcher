"""Mod detection, which a hard refusal to launch now depends on.

A false negative only costs a broken playback; a false *positive* makes a replay
that plays fine today permanently unplayable, because there is no override. The
tests below pin both directions, and in particular that an unreadable replay
degrades to "vanilla, play it" rather than to a block.
"""

from __future__ import annotations

import gzip
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from aoe4replay import replaymods

_GUID = "1c7c6438b3dd4526a6451a6d2d1fc78c"  # Vassal Gamemode, confirmed in the field
_OTHER = "1d3145e8f1b2427f8bb0067851fcf0f1"  # The Berber Dynasties
_BASE = "0" * 32


@pytest.fixture
def tmp_dir() -> Iterator[Path]:
    # pytest's own tmp_path root is not always writable here; the rest of the
    # suite uses tempfile.mkdtemp for the same reason (see test_robustness.py).
    path = Path(tempfile.mkdtemp(prefix="replaymods_test_"))
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


class _Cfg:
    """Stand-in for Config: replaymods only ever reads ``mods_dir``."""

    def __init__(self, mods_dir: Path) -> None:
        self.mods_dir = mods_dir


def _fake_sga(path: Path, guid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # _ARCHIVE (8 bytes) + 4 filler + the guid as UTF-16LE at 0x0C (64 bytes).
    path.write_bytes(b"_ARCHIVE" + b"\x00" * 4 + guid.encode("utf-16-le") + b"\x00" * 8)


def _replay_bytes(*refs: str) -> bytes:
    # A NUL after each ref terminates the match the way the real format does.
    return b"RELICCHUNKY\x00" + b"".join(f"{ref}\x00".encode() for ref in refs)


def _fake_replay(path: Path, *refs: str) -> Path:
    path.write_bytes(_replay_bytes(*refs))
    return path


def test_required_mods_keeps_order_drops_base_game_and_duplicates(tmp_dir: Path) -> None:
    rec = _fake_replay(
        tmp_dir / "r.rec",
        f"{_BASE}:149419911",  # base game's own tuning pack — not a mod
        f"{_GUID}:1056718486",
        f"{_OTHER}:elitegorge",
        f"{_GUID}:1056718486",  # the string table repeats refs
    )
    found = replaymods.required_mods(rec)
    assert [(r.guid, r.name) for r in found] == [
        (_GUID, "1056718486"),
        (_OTHER, "elitegorge"),
    ]


def test_required_mods_reports_the_name_verbatim(tmp_dir: Path) -> None:
    # A game mode carries only a server-assigned number and the replay holds no
    # other name for it; nothing may be prettified or guessed from the digits.
    rec = _fake_replay(tmp_dir / "r.rec", f"{_GUID}:828299298")
    assert [r.name for r in replaymods.required_mods(rec)] == ["828299298"]


def test_required_mods_reads_a_gzipped_download(tmp_dir: Path) -> None:
    # Every aoe4world download takes this branch.
    rec = tmp_dir / "r.rec"
    rec.write_bytes(gzip.compress(_replay_bytes(f"{_GUID}:1056718486")))
    assert [r.guid for r in replaymods.required_mods(rec)] == [_GUID]


def test_required_mods_ignores_refs_past_the_scan_window(tmp_dir: Path) -> None:
    # The cap keeps a long match's multi-megabyte command stream out of the scan.
    rec = tmp_dir / "r.rec"
    rec.write_bytes(b"\x00" * replaymods._SCAN_BYTES + f"{_GUID}:1056718486\x00".encode())
    assert replaymods.required_mods(rec) == []


def test_required_mods_never_raises_on_an_unreadable_replay(tmp_dir: Path) -> None:
    # The whole point: a detection failure must degrade to "vanilla, play it",
    # never to a block the user cannot clear.
    assert replaymods.required_mods(tmp_dir / "missing.rec") == []
    empty = tmp_dir / "empty.rec"
    empty.write_bytes(b"")
    assert replaymods.required_mods(empty) == []


def test_mods_in_reads_guid_and_subscription_from_the_archive(tmp_dir: Path) -> None:
    _fake_sga(tmp_dir / "extension" / "subscriptions" / "397717" / "abc.sga", _GUID)
    found = replaymods.mods_in(tmp_dir)
    assert [(m.guid, m.subscription) for m in found] == [(_GUID, "397717")]


def test_mods_in_rejects_non_archives(tmp_dir: Path) -> None:
    sub = tmp_dir / "extension" / "subscriptions" / "1"
    sub.mkdir(parents=True)
    (sub / "wrong_magic.sga").write_bytes(b"NOTANSGA" + b"\x00" * 68)
    (sub / "not_hex.sga").write_bytes(
        b"_ARCHIVE" + b"\x00" * 4 + ("z" * 32).encode("utf-16-le") + b"\x00" * 8
    )
    (sub / "truncated.sga").write_bytes(b"_ARCHIVE\x00\x00")
    assert replaymods.mods_in(tmp_dir) == []


def test_mods_in_ignores_a_folder_holding_only_bookkeeping_files(tmp_dir: Path) -> None:
    # The skeleton the game recreates on every launch is not "the user's mods" —
    # the bug this guards is a stray file being mistaken for an installed mod.
    (tmp_dir / "extension").mkdir(parents=True)
    (tmp_dir / "replacement").mkdir(parents=True)
    (tmp_dir / "mods_meta_data.lua").write_text("items = {}\n", encoding="utf-8")
    assert replaymods.mods_in(tmp_dir) == []


def test_missing_for_matches_by_guid_not_by_name(tmp_dir: Path) -> None:
    # A mod's guid is stable across versions; its archive filename and the
    # replay's pack id are not, so only the guid may decide "is it installed?".
    mods = tmp_dir / "mods"
    archive = mods / "extension" / "subscriptions" / "397717" / "unrelated_name.sga"
    _fake_sga(archive, _GUID)
    cfg = _Cfg(mods)
    rec = _fake_replay(tmp_dir / "r.rec", f"{_GUID}:somethingelse")

    assert replaymods.missing_for(cfg, rec) == []

    archive.unlink()
    absent = replaymods.missing_for(cfg, rec)
    assert [(r.guid, r.name) for r in absent] == [(_GUID, "somethingelse")]


def test_missing_for_passes_a_vanilla_replay(tmp_dir: Path) -> None:
    cfg = _Cfg(tmp_dir / "mods")  # no mods folder at all
    rec = _fake_replay(tmp_dir / "r.rec", f"{_BASE}:149419911")
    assert replaymods.required_mods(rec) == []
    assert replaymods.missing_for(cfg, rec) == []


def test_missing_from_reuses_already_read_requirements(tmp_dir: Path) -> None:
    mods = tmp_dir / "mods"
    _fake_sga(mods / "extension" / "subscriptions" / "397717" / "a.sga", _GUID)
    needed = [
        replaymods.ModRequirement(guid=_GUID, name="828299298"),
        replaymods.ModRequirement(guid=_OTHER, name="1056718486"),
    ]
    absent = replaymods.missing_from(needed, _Cfg(mods))
    assert [r.guid for r in absent] == [_OTHER]
    assert replaymods.missing_from([], _Cfg(mods)) == []
