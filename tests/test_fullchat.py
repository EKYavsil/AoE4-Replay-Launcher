"""Full match chat: who recorded a replay, merging perspectives, and the loader
(4 at a time, gone replays skipped, retries, rate limit, cancel) with its cache."""

from __future__ import annotations

import gzip
import struct
import urllib.error
from pathlib import Path

import pytest

from aoe4replay import fullchat, replaychat
from aoe4replay.replaychat import ChatLog, ChatMessage


def _chunk(kind: bytes, cid: bytes, body: bytes) -> bytes:
    return kind + cid + struct.pack("<III", 1, len(body), 0) + body


def _player(profile: int, recorder: bool, platform_id: str = "76561198000000001") -> bytes:
    wide = platform_id.encode("utf-16-le")
    return (
        b"\xff\xff\xff\xff" + struct.pack("<II", profile, 0) + bytes([int(recorder)])
        + struct.pack("<I", len(platform_id)) + wide + b"\x00" * 8
    )


def _replay(players: bytes, chat: list[tuple[int, int, str, str]], ticks: int = 100) -> bytes:
    lead = b"\x00\x00\x0f\x30AOE4_RE\x00" + b"\x00" * 64
    chunky = b"Relic Chunky\r\n\x1a\x00" + struct.pack("<II", 4, 1)
    info = _chunk(b"FOLD", b"INFO", _chunk(b"DATA", b"PLAS", players))
    records = b""
    by_tick = {tick: (sender, name, text) for tick, sender, name, text in chat}
    for tick in range(1, ticks + 1):
        body = b"\x20" + struct.pack("<III", tick, 1, 0)
        records += struct.pack("<II", 0, len(body)) + body
        if tick in by_tick:
            sender, name, text = by_tick[tick]
            rest = struct.pack("<III", 0, sender, 0)
            for part in (name, text):
                rest += struct.pack("<I", len(part)) + part.encode("utf-16-le")
            event = struct.pack("<II", 1, len(rest)) + rest
            records += struct.pack("<II", 1, len(event)) + event
    return lead + chunky + info + records


# ---- who recorded it ----------------------------------------------------------

def test_the_recorder_is_the_player_with_the_flag() -> None:
    data = _replay(_player(11, False) + _player(22, True) + _player(33, False), [])
    assert replaychat.parse_chat_log(data).recorder_id == 22


def test_an_empty_slot_with_the_flag_is_not_a_recorder() -> None:
    data = _replay(_player(11, True) + _player(0xFFFFFFFF, True), [])
    assert replaychat.parse_chat_log(data).recorder_id == 11


def test_no_or_two_flagged_players_means_unknown() -> None:
    assert replaychat.parse_chat_log(_replay(_player(11, False), [])).recorder_id is None
    two = _player(11, True) + _player(22, True)
    assert replaychat.parse_chat_log(_replay(two, [])).recorder_id is None


def test_chat_log_from_bytes_reads_gzip_and_raw() -> None:
    data = _replay(_player(5, True), [(16, 5, "A", "hi")])
    for raw in (data, gzip.compress(data)):
        log = replaychat.chat_log_from_bytes(raw)
        assert log.recorder_id == 5 and [m.text for m in log.messages] == ["hi"]


# ---- merging ------------------------------------------------------------------

def _log(recorder: int, *lines: tuple[float, str]) -> ChatLog:
    return ChatLog([ChatMessage(t, recorder, f"p{recorder}", text) for t, text in lines], 600.0,
                   recorder)


def test_merge_orders_every_players_lines_by_match_time() -> None:
    merged = replaychat.merge_chat([_log(1, (10, "gl"), (300, "gg")), _log(2, (12, "hf"))])
    assert [(m.sender_id, m.text) for m in merged] == [(1, "gl"), (2, "hf"), (1, "gg")]


def test_merge_keeps_a_line_seen_in_two_replays_once() -> None:
    merged = replaychat.merge_chat([_log(1, (10, "gl")), _log(1, (10, "gl"))])
    assert len(merged) == 1


# ---- the loader -----------------------------------------------------------------

class _Fake:
    """Replay list + blob downloads, with a fake clock that only moves on sleep."""

    def __init__(self, files: dict[int, object]) -> None:
        self.files = files      # profile -> bytes, or an exception (or a list of them)
        self.fetched: list[int] = []
        self.slept = 0.0
        self.list_calls = 0

    def list(self, match_id: int) -> list[dict]:
        self.list_calls += 1
        return [{"profile_id": pid, "url": f"blob/{pid}"} for pid in self.files]

    def fetch(self, url: str) -> bytes:
        pid = int(url.rsplit("/", 1)[1])
        self.fetched.append(pid)
        result = self.files[pid]
        if isinstance(result, list):
            result = result.pop(0) if len(result) > 1 else result[0]
        if isinstance(result, Exception):
            raise result
        return result

    def sleep(self, seconds: float) -> None:
        self.slept += seconds


def _run(fake: _Fake, own: ChatLog, monkeypatch, **kw) -> fullchat.FullChat:
    clock = {"now": 0.0}
    monkeypatch.setattr(fullchat.time, "monotonic", lambda: clock["now"])

    def sleep(seconds: float) -> None:
        fake.sleep(seconds)
        clock["now"] += seconds

    return fullchat.load_full_chat(
        42, own, sleep=sleep, list_perspectives=fake.list, fetch=fake.fetch, **kw
    )


def _http(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("u", code, "x", {}, None)


def test_loads_every_other_players_replay_and_merges(monkeypatch) -> None:
    own = _log(1, (2.5, "gl"))
    fake = _Fake({
        1: AssertionError("our own replay must not be downloaded again"),
        2: _replay(_player(2, True), [(80, 2, "Bo", "hf")]),
        3: _replay(_player(3, True), [(40, 3, "Cy", "wp")]),
    })
    steps: list[tuple[int, int]] = []
    shown: list[list[str]] = []
    result = _run(
        fake, own, monkeypatch, max_parallel=1,
        on_progress=lambda d, t: steps.append((d, t)),
        on_messages=lambda m: shown.append([x.text for x in m]),
    )
    assert fake.list_calls == 1 and fake.fetched == [2, 3]
    assert [m.text for m in result.messages] == ["gl", "wp", "hf"]  # 2.5 s, 5 s, 10 s
    assert result.players == 3 and result.complete and not result.missing
    assert steps == [(0, 2), (1, 2), (2, 2)]
    # The window fills in as each replay lands, already in time order.
    assert shown == [["gl", "hf"], ["gl", "wp", "hf"]]
    assert fake.slept == 0  # no waiting when nothing fails
    assert result.seconds == 600.0  # the longest replay (ours here) sets the length


def test_replays_the_list_marks_as_gone_are_never_requested(monkeypatch) -> None:
    fake = _Fake({2: _replay(_player(2, True), []), 3: AssertionError("gone")})
    real_list = fake.list

    def listed(match_id: int) -> list[dict]:
        entries = real_list(match_id)
        entries[1]["size"] = -1  # how WorldsEdge marks a deleted replay
        entries[0]["size"] = 900_000
        return entries

    monkeypatch.setattr(fake, "list", listed)
    result = _run(fake, _log(1), monkeypatch)
    assert fake.fetched == [2] and result.missing == [3] and result.complete
    assert result.players == 3


def test_no_more_than_four_downloads_run_at_once() -> None:
    import threading
    import time as real_time

    lock = threading.Lock()
    active = {"now": 0, "most": 0}
    data = _replay(_player(9, True), [])

    def fetch(_url: str) -> bytes:
        with lock:
            active["now"] += 1
            active["most"] = max(active["most"], active["now"])
        real_time.sleep(0.05)
        with lock:
            active["now"] -= 1
        return data

    entries = [{"profile_id": pid, "url": f"blob/{pid}"} for pid in range(2, 12)]
    result = fullchat.load_full_chat(
        42, _log(1), list_perspectives=lambda _m: entries, fetch=fetch
    )
    assert active["most"] == fullchat.MAX_PARALLEL == 4
    assert result.complete and not result.failed


def test_a_gone_replay_is_skipped_without_retrying(monkeypatch) -> None:
    fake = _Fake({2: _http(404), 3: _replay(_player(3, True), [])})
    result = _run(fake, _log(1), monkeypatch)
    assert sorted(fake.fetched) == [2, 3] and result.missing == [2] and result.complete


def test_a_passing_failure_is_retried_after_a_wait(monkeypatch) -> None:
    fake = _Fake({2: [_http(503), _replay(_player(2, True), [(8, 2, "Bo", "hi")])]})
    result = _run(fake, _log(1), monkeypatch)
    assert fake.fetched == [2, 2] and [m.text for m in result.messages] == ["hi"]
    assert fake.slept == pytest.approx(fullchat.RETRY_WAITS[0])


def test_a_lasting_rate_limit_stops_the_run(monkeypatch) -> None:
    fake = _Fake({2: [_http(429)], 3: _replay(_player(3, True), []), 4: b""})
    result = _run(fake, _log(1, (5, "gl")), monkeypatch, max_parallel=1)
    assert fake.fetched == [2] * (len(fullchat.RETRY_WAITS) + 1)  # never reached 3 or 4
    assert result.rate_limited and not result.complete
    assert sorted(result.failed) == [2, 3, 4]
    assert [m.text for m in result.messages] == ["gl"]  # what we had is still shown


def test_closing_the_window_as_the_last_download_runs_still_keeps_the_chat(monkeypatch) -> None:
    fake = _Fake({2: _replay(_player(2, True), [(8, 2, "Bo", "gg")])})
    closed = {"now": False}

    def fetch(url: str) -> bytes:
        closed["now"] = True  # closed while the only download is under way
        return _Fake.fetch(fake, url)

    monkeypatch.setattr(fake, "fetch", fetch)
    result = _run(fake, _log(1), monkeypatch, cancelled=lambda: closed["now"])
    assert result.complete and [m.text for m in result.messages] == ["gg"]


def test_closing_the_window_starts_no_new_download(monkeypatch) -> None:
    fake = _Fake({2: _replay(_player(2, True), []), 3: _replay(_player(3, True), [])})
    closed = {"now": False}

    def fetch(url: str) -> bytes:
        closed["now"] = True  # the window closes while the first download runs
        return _Fake.fetch(fake, url)

    monkeypatch.setattr(fake, "fetch", fetch)
    with pytest.raises(fullchat.Cancelled):
        _run(fake, _log(1), monkeypatch, max_parallel=1, cancelled=lambda: closed["now"])
    assert fake.fetched == [2]


def test_a_list_failure_is_an_error_for_the_window() -> None:
    def broken(_match_id: int) -> list[dict]:
        raise RuntimeError("Rate limited")

    with pytest.raises(RuntimeError, match="Rate limited"):
        fullchat.load_full_chat(1, _log(1), list_perspectives=broken, fetch=lambda u: b"")


# ---- cache ----------------------------------------------------------------------

def test_a_complete_full_chat_is_cached_and_pruned_with_its_replay(tmp_path: Path) -> None:
    chat = fullchat.FullChat([ChatMessage(3.5, 1, "Ä", "gg ü")], players=2, missing=[9],
                             seconds=4161.0)
    fullchat.save(tmp_path, 42, chat)
    again = fullchat.cached(tmp_path, 42)
    assert again is not None and again.messages == chat.messages
    assert again.players == 2 and again.missing == [9] and again.seconds == 4161.0
    fullchat.prune(tmp_path, alive={7})
    assert fullchat.cached(tmp_path, 42) is None


def test_an_incomplete_full_chat_is_not_cached(tmp_path: Path) -> None:
    fullchat.save(tmp_path, 42, fullchat.FullChat([], players=2, failed=[2]))
    assert fullchat.cached(tmp_path, 42) is None


def test_a_broken_cache_reads_as_empty(tmp_path: Path) -> None:
    (tmp_path / fullchat.CACHE_NAME).write_text("{not json", encoding="utf-8")
    assert fullchat.cached(tmp_path, 42) is None


# ---- what the window says -------------------------------------------------------

def test_note_while_loading_and_when_no_other_replays_can_be_had() -> None:
    from aoe4replay import panel

    note = panel.Panel._chat_note
    assert note("SAS", None, loading=(0, 0)) == "Loading the chat…"
    assert note("SAS", None, loading=(2, 6)).endswith("… 2/6")
    assert note("SAS", None).startswith("Only SAS's messages")  # imported, no match id
    assert note(None, None).startswith("Only the recording player's messages")
    assert note("SAS", None, error="Rate limited").startswith("Only SAS's messages are shown")


def test_note_after_the_load_says_what_is_missing() -> None:
    from aoe4replay import panel

    note = panel.Panel._chat_note
    assert note("SAS", fullchat.FullChat([], 2)) == ""
    assert note("SAS", fullchat.FullChat([], 4, missing=[3])).startswith(
        "1 player's messages are missing"
    )
    busy = note("SAS", fullchat.FullChat([], 4, failed=[2, 3], rate_limited=True))
    assert "2 players' messages" in busy and "busy" in busy


def test_recorder_name_comes_from_the_rosters_then_the_chat() -> None:
    from aoe4replay import panel

    log = ChatLog([ChatMessage(1, 7, "Seven", "x")], 60.0, 7)
    summary = {"team2": [{"_pid": 7, "name": "Roster Seven"}]}
    assert panel.Panel._chat_recorder_name(log, summary) == "Roster Seven"
    assert panel.Panel._chat_recorder_name(log, {"_id1": 7, "name1": "One"}) == "One"
    assert panel.Panel._chat_recorder_name(log, None) == "Seven"
    assert panel.Panel._chat_recorder_name(ChatLog([], 60.0, None), summary) is None


def test_closing_the_chat_gives_keyboard_focus_back_to_the_launcher() -> None:
    from types import SimpleNamespace

    from aoe4replay import panel

    forced: list[str] = []
    field = SimpleNamespace(focus_force=lambda: forced.append("field"))
    fake = SimpleNamespace(
        winfo_exists=lambda: True, _chat_window=None, focus_lastfor=lambda: field,
        focus_force=lambda: forced.append("window"),
    )
    panel.Panel._return_focus_to_launcher(fake)
    assert forced == ["field"]  # the field the click landed on, not just the window
    fake._chat_window = object()  # a new chat already took focus
    panel.Panel._return_focus_to_launcher(fake)
    assert forced == ["field"]
