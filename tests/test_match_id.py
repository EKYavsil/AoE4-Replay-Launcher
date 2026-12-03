"""The match id read from inside a replay, not from its file name."""

from __future__ import annotations

import gzip
import struct
from pathlib import Path

from aoe4replay import replay


def _chunk(kind: bytes, cid: bytes, body: bytes) -> bytes:
    return kind + cid + struct.pack("<III", 1, len(body), 0) + body


def _replay(info: bytes) -> bytes:
    lead = b"\x00\x00\x0f\x30AOE4_RE\x00" + b"\x00" * 64
    chunky = b"Relic Chunky\r\n\x1a\x00" + struct.pack("<II", 4, 1)
    post = _chunk(b"FOLD", b"POST", _chunk(b"DATA", b"DATA", struct.pack("<I", 80)))
    infofold = _chunk(b"FOLD", b"INFO", _chunk(b"DATA", b"DATA", info)
                      + _chunk(b"DATA", b"PLAS", b"\x00" * 12))
    return lead + chunky + post + chunky + _chunk(b"DATA", b"SDSC", b"\x01" * 9) + infofold


def _with_id(match_id: int) -> bytes:
    # the lead-in seen in every real replay: <u32 8><u32 ?><u64 0><u64 id>
    return b"\xaa" * 40 + struct.pack("<IIQQ", 8, 0x258A6AED, 0, match_id) + b"\xbb" * 30


def test_the_id_comes_from_inside_whatever_the_name(tmp_path: Path) -> None:
    path = tmp_path / "my favourite game.rec"
    path.write_bytes(_replay(_with_id(123456789)))
    assert replay.read_match_id(path) == 123456789


def test_a_gzip_replay_is_read_without_unpacking_all_of_it(tmp_path: Path) -> None:
    path = tmp_path / "AgeIV_Replay_1.rec"  # the name is ignored
    path.write_bytes(gzip.compress(_replay(_with_id(987654321)) + b"\x00" * 5_000_000))
    assert replay.read_match_id(path) == 987654321


def test_an_offline_match_has_no_id(tmp_path: Path) -> None:
    path = tmp_path / "AgeIV_Replay_5.rec"
    path.write_bytes(_replay(b"\x00" * 200))
    assert replay.read_match_id(path) is None


def test_two_different_ids_mean_none_rather_than_a_guess(tmp_path: Path) -> None:
    path = tmp_path / "x.rec"
    path.write_bytes(_replay(_with_id(111111111) + _with_id(222222222)))
    assert replay.read_match_id(path) is None


def test_the_pattern_outside_the_info_chunk_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / "x.rec"
    path.write_bytes(_replay(b"\x00" * 50) + _with_id(333333333))  # in the stream
    assert replay.read_match_id(path) is None


def test_unreadable_files_give_none(tmp_path: Path) -> None:
    broken = tmp_path / "broken.rec"
    broken.write_bytes(b"\x1f\x8b" + b"\xff" * 50)  # a corrupt gzip
    assert replay.read_match_id(broken) is None
    assert replay.read_match_id(tmp_path / "missing.rec") is None
    junk = tmp_path / "junk.rec"
    junk.write_bytes(b"not a replay at all")
    assert replay.read_match_id(junk) is None


def test_a_row_says_loading_only_while_details_can_still_come() -> None:
    from types import SimpleNamespace

    from aoe4replay import panel

    fake = SimpleNamespace(_info_fetching={1}, _info_failed={2: 1e18, 3: float("inf")})
    text = panel.Panel._details_placeholder
    assert text(fake, 1) == "Loading details…"     # being asked for now
    assert text(fake, 4) == "Loading details…"     # about to be asked for
    assert text(fake, 2) == "No match details"     # aoe4world couldn't give them
    assert text(fake, 3) == "No match details"     # aoe4world has no such game
    assert text(fake, None) == "No match details"  # no match id inside the file
    fake._info_fetching.add(2)
    assert text(fake, 2) == "Loading details…"     # asked again after the wait
