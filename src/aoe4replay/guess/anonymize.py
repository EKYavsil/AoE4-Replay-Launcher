"""Make a copy of a 1v1 replay that doesn't say who is playing.

A replay names its players in two places: the header's player entries (name,
profile id, Steam/Xbox id) and every chat line (name, profile id). Both are
rewritten here; the recorded match itself is untouched, so the game plays the
copy like the original.

A header entry reads ``<u8 1><u32 n><name: n UTF-16><u32 team><u32><u8 1>
<u32 n><civ: n ASCII> … <u32 profile id><u32 0><u8 recorder flag><u32 n>
<platform id: n UTF-16 digits>``.

The reader is strict: anything it doesn't recognise raises
:class:`AnonymizeError`, so a copy that might still show a name is never made.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass

from .. import replaychat

#: What the players are called instead, in the order the file lists them. The
#: game opens a replay on the first player in the file. The other one is left
#: nameless, as a space: a name has to have at least one character.
LABELS = ("Target", " ")
# Stand-in profile ids: far above any real one, and still a positive i32.
_FIRST_PROFILE = 2_100_000_001

_CHUNK_HEADER = 20
_ENTRY_REACH = 600  # bytes between an entry's name and its platform id, at most
_NAME_MAX = 40
_CIV = re.compile(rb"[a-z0-9_]{2,40}")
_DIGITS = re.compile(rb"(?:[0-9]\x00){5,24}")
_U32 = struct.Struct("<I")


class AnonymizeError(Exception):
    """The replay is not laid out the way this rewriter knows."""


@dataclass(frozen=True)
class PlayerEntry:
    name: str
    profile_id: int
    name_offset: int      # of the name's length
    platform_offset: int  # of the platform id's digits
    platform_length: int  # in digits


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise AnonymizeError("unexpected end of the replay")
    return _U32.unpack_from(data, offset)[0]


def _name_at(header: bytes, offset: int) -> str | None:
    """The player name whose length is at ``offset``, if an entry starts there."""
    if offset < 1 or header[offset - 1] != 1:
        return None
    count = _u32(header, offset)
    end = offset + 4 + 2 * count
    if not 1 <= count <= _NAME_MAX or end + 13 > len(header):
        return None
    if _u32(header, end) >= 8 or header[end + 8] != 1:
        return None
    civ_length = _u32(header, end + 9)
    if not _CIV.fullmatch(header[end + 13:end + 13 + min(civ_length, 64)]):
        return None
    try:
        name = header[offset + 4:end].decode("utf-16-le")
    except UnicodeDecodeError:
        return None
    return name if name.isprintable() else None


def read_players(header: bytes) -> list[PlayerEntry]:
    """The human players in the header, in file order."""
    entries = []
    for match in _DIGITS.finditer(header):
        start = match.start()
        if (
            start < 13
            or _u32(header, start - 4) * 2 != len(match.group())
            or _u32(header, start - 9) != 0
            or header[start - 5] > 1
        ):
            continue
        for offset in range(start - 13, max(0, start - _ENTRY_REACH), -1):
            name = _name_at(header, offset)
            if name is not None:
                break
        else:
            raise AnonymizeError("a player entry without a readable name")
        entries.append(PlayerEntry(
            name, _u32(header, start - 13), offset, start, len(match.group()) // 2
        ))
    return entries


def _utf16(text: str) -> bytes:
    """``text`` the way the file stores it: its length, then UTF-16."""
    return _U32.pack(len(text)) + text.encode("utf-16-le")


def _rewrite_header(
    header: bytes, players: list[PlayerEntry], stand_ins: dict[int, tuple[str, int]]
) -> bytes:
    edits: list[tuple[int, int, bytes]] = []  # start, end, replacement
    for number, entry in enumerate(players, 1):
        label, profile = stand_ins[entry.profile_id]
        name_end = entry.name_offset + 4 + len(entry.name.encode("utf-16-le"))
        edits.append((entry.name_offset, name_end, _utf16(label)))
        edits.append((
            entry.platform_offset,
            entry.platform_offset + 2 * entry.platform_length,
            str(number).zfill(entry.platform_length).encode("utf-16-le"),
        ))
        real = re.escape(_U32.pack(entry.profile_id))
        edits.extend(
            (found.start(), found.end(), _U32.pack(profile))
            for found in re.finditer(real, header)
        )
    grown = sum(len(new) - (end - start) for start, end, new in edits)

    # The entries live in the INFO folder's DATA chunk: both sizes change.
    folder = header.find(b"FOLDINFO")
    if folder < 0:
        raise AnonymizeError("no player section")
    data = folder + _CHUNK_HEADER + _u32(header, folder + 16)
    body = data + _CHUNK_HEADER + _u32(header, data + 16)
    body_end = body + _u32(header, data + 12)
    if header[data:data + 8] != b"DATADATA" or not all(
        body <= entry.name_offset and entry.platform_offset < body_end for entry in players
    ):
        raise AnonymizeError("the players are not where they should be")
    for chunk in (folder, data):
        size = chunk + 12
        edits.append((size, size + 4, _U32.pack(_u32(header, size) + grown)))

    out = bytearray()
    position = 0
    for start, end, new in sorted(edits):
        if start < position:
            raise AnonymizeError("two fields overlap")
        out += header[position:start] + new
        position = end
    return bytes(out + header[position:])


def _rewrite_chat(body: bytes, stand_ins: dict[int, tuple[str, int]]) -> bytes:
    """One chat record's body with its sender replaced."""
    sender = _u32(body, 12)
    if sender not in stand_ins:
        raise AnonymizeError("a chat line from somebody who is not playing")
    label, profile = stand_ins[sender]
    old = _u32(body, 20)
    size = _u32(body, 4) + 2 * (len(label) - old)
    return (
        body[:4] + _U32.pack(size) + body[8:12] + _U32.pack(profile) + body[16:20]
        + _utf16(label) + body[24 + 2 * old:]
    )


def anonymize(data: bytes) -> tuple[bytes, list[PlayerEntry]]:
    """The copy with hidden players, and who they really are, in file order."""
    try:
        start = replaychat._record_stream_start(data)
    except replaychat.ReplayChatError as exc:
        raise AnonymizeError(str(exc)) from exc
    header = data[:start]
    players = read_players(header)
    if len(players) != len(LABELS) or len({p.profile_id for p in players}) != len(LABELS):
        raise AnonymizeError(f"{len(players)} players instead of {len(LABELS)}")
    stand_ins = {
        entry.profile_id: (label, _FIRST_PROFILE + index)
        for index, (entry, label) in enumerate(zip(players, LABELS, strict=True))
    }
    new_header = _rewrite_header(header, players, stand_ins)

    out = bytearray(new_header)
    offset = start
    while offset + 8 <= len(data):
        kind, size = _u32(data, offset), _u32(data, offset + 4)
        body = data[offset + 8:offset + 8 + size]
        if kind == replaychat._RECORD_EVENT and replaychat._chat_line(body, 0) is not None:
            body = _rewrite_chat(body, stand_ins)
            out += _U32.pack(kind) + _U32.pack(len(body)) + body
        else:
            out += data[offset:offset + 8 + size]
        offset += 8 + size
    out += data[offset:]  # a recording cut short ends inside a record
    result = bytes(out)
    _check(result, len(new_header), players)
    return result, players


def _check(copy: bytes, header_length: int, players: list[PlayerEntry]) -> None:
    """The copy still reads like a replay and its header names nobody."""
    try:
        start = replaychat._record_stream_start(copy)
    except replaychat.ReplayChatError as exc:
        raise AnonymizeError(f"the copy is damaged: {exc}") from exc
    header = copy[:start]
    if start != header_length or [p.name for p in read_players(header)] != list(LABELS):
        raise AnonymizeError("the copy is damaged")
    for entry in players:
        # A name of a letter or two is found in any binary data by chance.
        named = len(entry.name) > 3 and entry.name.encode("utf-16-le") in header
        if named or _U32.pack(entry.profile_id) in header:
            raise AnonymizeError("a player is still named")
