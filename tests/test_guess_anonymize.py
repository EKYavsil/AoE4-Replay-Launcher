"""Hiding the players of a 1v1 replay."""

from __future__ import annotations

import struct

import pytest

from aoe4replay import replaychat
from aoe4replay.guess import anonymize


def u32(value: int) -> bytes:
    return struct.pack("<I", value)


def text(value: str) -> bytes:
    raw = value.encode("utf-16-le")
    return u32(len(raw) // 2) + raw


def chunk(kind: bytes, body: bytes) -> bytes:
    return kind + u32(1) + u32(len(body)) + u32(0) + body


def entry(name: str, profile: int, platform: str, civ: bytes = b"french", flag: int = 0) -> bytes:
    return (
        b"\x01" + text(name) + u32(0) + u32(0) + b"\x01" + u32(len(civ)) + civ
        + b"\x07" * 30 + u32(profile) + u32(0) + bytes([flag]) + text(platform)
    )


def chat(profile: int, name: str, line: str) -> bytes:
    rest = u32(0) + u32(profile) + u32(0) + text(name) + text(line)
    return u32(1) + u32(len(rest)) + rest


def record(kind: int, body: bytes) -> bytes:
    return u32(kind) + u32(len(body)) + body


def tick(number: int) -> bytes:
    return record(0, b"\x00" + u32(number) + b"\x00" * 8)


ONE = ("Oakmaster", 1234567, "76561190000000001")
TWO = ("Ärla 山田", 7654321, "2533270000000002")


def make(entries: list[bytes] | None = None, records: list[bytes] | None = None) -> bytes:
    if entries is None:
        entries = [entry(*ONE, flag=1), entry(*TWO, civ=b"holy_roman_empire")]
    if records is None:
        records = [tick(8), record(1, chat(ONE[1], ONE[0], "good luck")), tick(16),
                   record(1, u32(9) + b"\x00" * 40), record(1, chat(TWO[1], TWO[0], "you too"))]
    info = chunk(b"FOLDINFO", chunk(b"DATADATA", b"\x05" * 12 + b"".join(entries) + b"\x06" * 9))
    chunky = b"Relic Chunky" + b"\r\n\x1a\x00" + u32(4) + u32(1)
    return (
        b"\x00\x00\x39\x30AOE4_RE\x00" + chunky + chunk(b"DATASDSC", b"\x02" * 20)
        + chunky + info + b"".join(records)
    )


def test_names_ids_and_platform_ids_are_replaced() -> None:
    copy, players = anonymize.anonymize(make())
    assert [(p.name, p.profile_id) for p in players] == [ONE[:2], TWO[:2]]
    shown = anonymize.read_players(copy[:replaychat._record_stream_start(copy)])
    assert [p.name for p in shown] == ["Target", "Player"]
    for name, profile, platform in (ONE, TWO):
        assert name.encode("utf-16-le") not in copy
        assert u32(profile) not in copy
        assert platform.encode("utf-16-le") not in copy


def test_the_chat_keeps_its_words_and_times_under_the_new_names() -> None:
    before = replaychat.parse_chat_log(make())
    after = replaychat.parse_chat_log(anonymize.anonymize(make())[0])
    assert [m.name for m in after.messages] == ["Target", "Player"]
    assert [(m.text, m.seconds) for m in after.messages] == [
        (m.text, m.seconds) for m in before.messages
    ]
    assert after.seconds == before.seconds


def test_the_recorded_match_is_untouched() -> None:
    records = [tick(8), record(1, u32(9) + bytes(range(60))), record(5, b"abc"), tick(16)]
    original = make(records=records)
    copy, _ = anonymize.anonymize(original)
    assert copy.endswith(b"".join(records))
    assert copy[:15] == original[:15]  # version and signature


def test_the_recorder_stays_the_recorder() -> None:
    header = anonymize.anonymize(make())[0]
    header = header[:replaychat._record_stream_start(header)]
    assert replaychat.recorder_id(header) == anonymize._FIRST_PROFILE


def test_a_one_letter_name_is_replaced_too() -> None:
    entries = [entry("x", 1111111, "76561190000000001"), entry(*TWO)]
    copy, players = anonymize.anonymize(make(entries, [tick(8)]))
    assert players[0].name == "x"
    assert len(anonymize.read_players(copy)) == 2


@pytest.mark.parametrize("data", [
    b"not a replay",
    make([entry(*ONE)], [tick(8)]),
    make([entry(*ONE), entry(*TWO), entry("Third", 555, "76561190000000003")], [tick(8)]),
    make([entry(*ONE), entry(*ONE)], [tick(8)]),
    make(records=[record(1, chat(999, "Watcher", "hello"))]),
    make([entry(*ONE).replace(b"french", b"FR NCH"), entry(*TWO)], [tick(8)]),
], ids=["not a replay", "one player", "three players", "same player", "outsider chat", "no civ"])
def test_anything_unexpected_is_refused(data: bytes) -> None:
    with pytest.raises(anonymize.AnonymizeError):
        anonymize.anonymize(data)
