"""Read the in-game chat out of an AoE4 replay file.

A replay is a header, one or more "Relic Chunky" blocks, and then a flat stream
of records, each ``<u32 type><u32 length><body>``:

* type 0 is a simulation tick. Its body starts with a flag byte and then the
  u32 simulation tick id. The game runs 8 ticks per second, so ``id / 8`` is the
  match clock. The id stops advancing while the match is paused, so it stays in
  step with the clock the player saw, which a count of records would not.
* type 1 is an event. Subtype 1 is a chat line::

      <u32 1><u32 len><u32 0><u32 sender profile id><u32 0>
      <u32 n><n UTF-16LE chars: sender name><u32 m><m UTF-16LE chars: text>

The game stores every chat line twice, 0.5–2.5 s apart: first as the player
typed it, then as the server sent it back through its profanity filter, which
masks each letter of a filtered word with ``#``. Each pair is folded into one
message showing what the player typed (uncensored); a line the player really
typed twice still shows twice.

Nothing here writes to the replay.
"""

from __future__ import annotations

import gzip
import re
import struct
import zlib
from dataclasses import dataclass
from pathlib import Path

from . import replay

TICKS_PER_SECOND = 8
# The two copies of one line land at most ~2.4 s apart in every replay seen so
# far; 3 s keeps a margin without swallowing a line typed again on purpose.
DUPLICATE_WINDOW_TICKS = 3 * TICKS_PER_SECOND
# The filtered copy can come back later (6.6 s seen). Its shape — same player,
# same length, every difference a "#" — can't be typed by chance, so it gets a
# wider window than an identical copy, which could be a line really retyped.
MASKED_WINDOW_TICKS = 15 * TICKS_PER_SECOND

_CHUNKY_MAGIC = b"Relic Chunky"
_CHUNKY_HEADER = 24  # magic(12) + "\r\n\x1a\x00"(4) + version(4) + platform(4)
_CHUNK_HEADER = 20   # type(4) + id(4) + version(4) + size(4) + name length(4)
_RECORD_TICK = 0
_RECORD_EVENT = 1
_EVENT_CHAT = 1
_U32 = struct.Struct("<I")


class ReplayChatError(Exception):
    """The file is not a replay this reader understands."""


@dataclass(frozen=True)
class ChatMessage:
    seconds: float      # match clock when the line was sent
    sender_id: int      # aoe4world / Relic profile id of the sender
    name: str
    text: str

    @property
    def clock(self) -> str:
        """``mm:ss`` (or ``h:mm:ss``) like the in-game clock."""
        return format_clock(self.seconds)


def format_clock(seconds: float) -> str:
    """``mm:ss`` (or ``h:mm:ss``) like the in-game clock."""
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02}:{secs:02}" if hours else f"{minutes:02}:{secs:02}"


def _u32(data: bytes, offset: int) -> int:
    if offset < 0 or offset + 4 > len(data):
        raise ReplayChatError("unexpected end of replay data")
    return _U32.unpack_from(data, offset)[0]


def _skip_chunks(data: bytes, offset: int, end: int) -> int:
    """Walk FOLD/DATA chunks from ``offset`` and return where they stop."""
    while offset + _CHUNK_HEADER <= end and data[offset:offset + 4] in (b"FOLD", b"DATA"):
        size = _u32(data, offset + 12)
        body = offset + _CHUNK_HEADER + _u32(data, offset + 16)
        if body + size > end:
            raise ReplayChatError("a header chunk runs past the end of the replay")
        folder = data[offset:offset + 4] == b"FOLD"
        if folder and _skip_chunks(data, body, body + size) != body + size:
            raise ReplayChatError("a header folder holds an unknown chunk")
        offset = body + size
    return offset


def _record_stream_start(data: bytes) -> int:
    offset = data.find(_CHUNKY_MAGIC)
    if offset < 0:
        raise ReplayChatError("no chunky header: not an AoE4 replay")
    while data.startswith(_CHUNKY_MAGIC, offset):
        offset = _skip_chunks(data, offset + _CHUNKY_HEADER, len(data))
    return offset


def _utf16(body: bytes, offset: int) -> tuple[str, int]:
    count = _u32(body, offset)
    start, stop = offset + 4, offset + 4 + 2 * count
    if stop > len(body):
        raise ReplayChatError("a chat string runs past its record")
    return body[start:stop].decode("utf-16-le", errors="replace"), stop


def _chat_line(body: bytes, tick: int) -> ChatMessage | None:
    """The chat line in an event body, or None for any other event."""
    if len(body) < 24 or _u32(body, 0) != _EVENT_CHAT:
        return None
    try:
        name, offset = _utf16(body, 20)
        text, _ = _utf16(body, offset)
    except ReplayChatError:
        return None  # an event of another shape that happens to start with 1
    return ChatMessage(tick / TICKS_PER_SECOND, _u32(body, 12), name, text)


@dataclass(frozen=True)
class ChatLog:
    messages: list[ChatMessage]
    seconds: float      # how long the replay runs, on the same clock as the chat
    # Profile id of the player who recorded this replay. A replay keeps only the
    # chat its recorder typed, so this is whose messages ``messages`` are.
    recorder_id: int | None = None

    @property
    def clock(self) -> str:
        return format_clock(self.seconds)


def parse_chat(data: bytes) -> list[ChatMessage]:
    """Every chat line in decompressed replay bytes, in the order it was sent."""
    return parse_chat_log(data).messages


def parse_chat_log(data: bytes) -> ChatLog:
    """The chat and the replay's length, read in one pass over the records."""
    offset = _record_stream_start(data)
    tick = 0
    lines: list[tuple[int, ChatMessage]] = []
    while offset + 8 <= len(data):
        kind, length = _u32(data, offset), _u32(data, offset + 4)
        body_start = offset + 8
        if body_start + length > len(data):
            raise ReplayChatError("the replay is cut short (truncated record)")
        if kind == _RECORD_TICK:
            if length >= 5:
                tick = _U32.unpack_from(data, body_start + 1)[0]
        elif kind == _RECORD_EVENT:
            line = _chat_line(data[body_start:body_start + length], tick)
            if line is not None:
                lines.append((tick, line))
        offset = body_start + length
    if offset != len(data):
        raise ReplayChatError("the replay ends inside a record header")
    header = data[:_record_stream_start(data)]
    return ChatLog(_fold_duplicates(lines), tick / TICKS_PER_SECOND, recorder_id(header))


_NO_PLAYER = 0xFFFFFFFF  # an empty or AI slot
_PLATFORM_ID = re.compile(rb"(?:[0-9]\x00){5,24}")


def recorder_id(header: bytes) -> int | None:
    """The profile id of the player who recorded the replay, from its header.

    Each human player's entry carries ``<u32 profile id><u32 0><u8 flag><u32 n>
    <n UTF-16 digits: Steam/Xbox id>``, and the flag is 1 only for the recorder.
    In 107 local replays (every build seen) exactly one real player carried it,
    and in all 49 with chat that player was the one who wrote it. None when the
    header doesn't name exactly one recorder."""
    flagged: set[int] = set()
    for offset in range(len(header) - 13):
        if header[offset + 4:offset + 8] != b"\x00\x00\x00\x00" or header[offset + 8] > 1:
            continue
        count = _U32.unpack_from(header, offset + 9)[0]
        if not 5 <= count <= 24:
            continue
        digits = header[offset + 13:offset + 13 + 2 * count]
        if len(digits) != 2 * count or not _PLATFORM_ID.fullmatch(digits):
            continue
        profile = _U32.unpack_from(header, offset)[0]
        if header[offset + 8] == 1 and profile not in (0, _NO_PLAYER):
            flagged.add(profile)
    return flagged.pop() if len(flagged) == 1 else None


def merge_chat(logs: list[ChatLog]) -> list[ChatMessage]:
    """One match's chat from several players' replays of it, in time order.

    Each replay holds only its own recorder's lines, so the union is the whole
    chat. The simulation clock is shared by every perspective, so the
    timestamps line up. A line that turns up in two replays is kept once."""
    seen: set[tuple[float, int, str]] = set()
    merged: list[ChatMessage] = []
    for log in logs:
        for message in log.messages:
            key = (message.seconds, message.sender_id, message.text)
            if key not in seen:
                seen.add(key)
                merged.append(message)
    merged.sort(key=lambda message: message.seconds)  # stable within one second
    return merged


def _censored_copy(original: str, masked: str) -> bool:
    """``masked`` is ``original`` with some letters replaced by ``#``, the way
    the server's profanity filter sends a line back."""
    return (
        len(original) == len(masked)
        and original != masked
        and all(a == b or b == "#" for a, b in zip(original, masked, strict=True))
    )


def _fold_duplicates(
    lines: list[tuple[int, ChatMessage]], *, identical: bool = True
) -> list[ChatMessage]:
    """Drop the game's second copy of each line, and only that copy.

    The copy is the same line again, or the same line with filtered words
    masked by ``#``. Either way the uncensored text is what stays, at the time
    of the first copy."""
    kept: list[ChatMessage] = []
    waiting: list[tuple[int, int]] = []  # (tick, index in kept) of unpaired originals
    for tick, line in lines:
        waiting = [(t, i) for t, i in waiting if tick - t <= MASKED_WINDOW_TICKS]
        pair = None
        for entry in waiting:
            first = kept[entry[1]]
            if (first.sender_id, first.name) != (line.sender_id, line.name):
                continue
            same = (
                identical and first.text == line.text
                and tick - entry[0] <= DUPLICATE_WINDOW_TICKS
            )
            if same or _censored_copy(first.text, line.text):
                pair = entry
                break
            if _censored_copy(line.text, first.text):
                # The masked copy came first: keep its time, take this text.
                kept[entry[1]] = ChatMessage(first.seconds, first.sender_id, first.name,
                                             line.text)
                pair = entry
                break
        if pair is not None:
            waiting.remove(pair)  # this was the copy; the next identical line is new
            continue
        waiting.append((tick, len(kept)))
        kept.append(line)
    return kept


def fold_copies(messages: list[ChatMessage]) -> list[ChatMessage]:
    """Fold masked copies in a list already folded once (a chat saved before
    they were recognised), using each message's own time. Identical copies were
    folded when it was made, so two equal lines left in it were both typed."""
    pairs = [(round(m.seconds * TICKS_PER_SECOND), m) for m in messages]
    return _fold_duplicates(pairs, identical=False)


def read_chat(path: Path) -> list[ChatMessage]:
    """Every chat line in a replay file (gzip or raw)."""
    return read_chat_log(path).messages


def read_chat_log(path: Path) -> ChatLog:
    """The chat and length of a replay file (gzip or raw)."""
    try:
        data = replay._read_replay_bytes(path)
    except (OSError, EOFError, ValueError, zlib.error) as exc:  # a corrupt gzip raises any of these
        raise ReplayChatError(f"could not read the replay: {exc}") from exc
    return parse_chat_log(data)


# ---- pauses --------------------------------------------------------------------

# A pause shorter than this isn't noticed as a freeze while watching.
PAUSE_MIN_SECONDS = 10


@dataclass(frozen=True)
class Pause:
    at: float       # match clock (seconds) where the match stood still
    seconds: float  # how long it stood still, in real time

    @property
    def clock(self) -> str:
        return format_clock(self.at)


def find_pauses(data: bytes) -> list[Pause]:
    """Where a match was paused, from decompressed replay bytes.

    The game keeps recording tick records while paused (8 a second), but the
    simulation id stops advancing and the checksum is 0. Playback then shows a
    frozen match for as long as the pause lasted, with nothing on screen saying
    so. A pause still running when the replay ends is left out: there is no
    frozen stretch to warn about, the replay just ends."""
    offset = _record_stream_start(data)
    pauses: list[Pause] = []
    sim = None
    run_start = run_sim = None
    records = 0
    while offset + 8 <= len(data):
        kind, length = _u32(data, offset), _u32(data, offset + 4)
        if kind == _RECORD_TICK and length >= 9:
            records += 1
            tick_id, checksum = struct.unpack_from("<II", data, offset + 9)
            if tick_id == sim and checksum == 0:
                if run_start is None:
                    run_start, run_sim = records, tick_id
            else:
                if run_start is not None:
                    seconds = (records - run_start) / TICKS_PER_SECOND
                    if seconds >= PAUSE_MIN_SECONDS:
                        pauses.append(Pause(run_sim / TICKS_PER_SECOND, seconds))
                run_start = None
            sim = tick_id
        offset += 8 + length
    return pauses


def read_pauses(path: Path) -> list[Pause]:
    """Where a replay file's match was paused (gzip or raw)."""
    try:
        data = replay._read_replay_bytes(path)
    except (OSError, EOFError, ValueError, zlib.error) as exc:
        raise ReplayChatError(f"could not read the replay: {exc}") from exc
    return find_pauses(data)


def read_recorder_id(path: Path) -> int | None:
    """Who recorded a replay file, from its header alone (no full read)."""
    try:
        head = replay._read_head(Path(path))
        return recorder_id(head[:_record_stream_start(head)])
    except (OSError, EOFError, ValueError, zlib.error, ReplayChatError):
        return None


def chat_log_from_bytes(raw: bytes) -> ChatLog:
    """The chat of a replay held in memory, as downloaded (gzip or raw)."""
    try:
        data = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    except (OSError, EOFError, ValueError, zlib.error) as exc:
        raise ReplayChatError(f"could not read the replay: {exc}") from exc
    return parse_chat_log(data)
