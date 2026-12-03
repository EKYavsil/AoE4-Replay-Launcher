"""Replay chat: the reader (format, clock, duplicate folding, bad files) and the
panel wiring (Chat beside Download, disabled until downloaded, layout room)."""

from __future__ import annotations

import gzip
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import replaychat
from aoe4replay.replaychat import ChatMessage, ReplayChatError, parse_chat, read_chat

# ---- a minimal replay in the real layout -----------------------------------

def _chunk(kind: bytes, cid: bytes, body: bytes) -> bytes:
    return kind + cid + struct.pack("<III", 1, len(body), 0) + body


def _header(tick_count: int) -> bytes:
    lead = b"\x00\x00\x0f\x30AOE4_RE\x00" + b"\x00" * 64
    post = _chunk(b"FOLD", b"POST", _chunk(b"DATA", b"DATA", struct.pack("<I", tick_count)))
    info = _chunk(b"FOLD", b"INFO", _chunk(b"DATA", b"PLAS", b"\x00" * 12))
    chunky = b"Relic Chunky\r\n\x1a\x00" + struct.pack("<II", 4, 1)
    return lead + chunky + post + chunky + _chunk(b"DATA", b"SDSC", b"\x01" * 9) + info


def _tick(sim_id: int, *, paused: bool = False) -> bytes:
    body = b"\x20" + struct.pack("<II", sim_id, 0 if paused else 0xABCDEF) + struct.pack("<I", 0)
    return struct.pack("<II", 0, len(body)) + body


def _wide(text: str) -> bytes:
    raw = text.encode("utf-16-le")
    return struct.pack("<I", len(raw) // 2) + raw


def _chat(sender: int, name: str, text: str) -> bytes:
    rest = struct.pack("<III", 0, sender, 0) + _wide(name) + _wide(text)
    body = struct.pack("<II", 1, len(rest)) + rest
    return struct.pack("<II", 1, len(body)) + body


def _event(sub: int, *values: int) -> bytes:
    body = struct.pack("<II", sub, 4 * len(values)) + struct.pack(f"<{len(values)}I", *values)
    return struct.pack("<II", 1, len(body)) + body


def _replay(records: list[bytes], ticks: int = 0) -> bytes:
    return _header(ticks) + b"".join(records)


def _ticks(start: int, stop: int) -> list[bytes]:
    return [_tick(i) for i in range(start, stop)]


# ---- reader ------------------------------------------------------------------

def test_reads_sender_name_text_and_match_clock() -> None:
    data = _replay([*_ticks(1, 81), _chat(1000001, "PlayerOne", "gl hf"), *_ticks(81, 90)])
    assert parse_chat(data) == [ChatMessage(10.0, 1000001, "PlayerOne", "gl hf")]


def test_clock_follows_the_simulation_not_the_record_count() -> None:
    # 0:05 of play, an 80-tick pause (the id stops), then 0:05 more and a line.
    records = [*_ticks(1, 41), *[_tick(40, paused=True) for _ in range(80)], *_ticks(41, 81)]
    records.append(_chat(1, "a", "gg"))
    (line,) = parse_chat(_replay(records))
    assert line.seconds == 10.0  # not 20.0: the pause did not move the match clock


def test_replay_length_is_the_last_tick_on_the_chat_clock_without_pauses() -> None:
    records = [*_ticks(1, 41), *[_tick(40, paused=True) for _ in range(80)], *_ticks(41, 4961)]
    log = replaychat.parse_chat_log(_replay(records))
    assert log.seconds == 620.0  # 4960 ticks; the 10 s pause is not counted
    assert log.clock == "10:20"


def test_a_replay_with_no_ticks_has_zero_length() -> None:
    assert replaychat.parse_chat_log(_replay([])).seconds == 0.0


def test_the_games_second_copy_of_a_line_is_dropped() -> None:
    records = [*_ticks(1, 9), _chat(1, "a", "gg"), *_ticks(9, 19), _chat(1, "a", "gg")]
    assert [m.text for m in parse_chat(_replay(records))] == ["gg"]


def test_a_line_typed_twice_still_shows_twice() -> None:
    records = [
        *_ticks(1, 9), _chat(1, "a", "gg"), *_ticks(9, 18), _chat(1, "a", "gg"),
        *_ticks(18, 200), _chat(1, "a", "gg"), *_ticks(200, 210), _chat(1, "a", "gg"),
    ]
    assert [m.text for m in parse_chat(_replay(records))] == ["gg", "gg"]


def test_a_line_retyped_right_after_its_copy_is_a_new_line() -> None:
    # gg, the game's copy of it, then gg typed again inside the window (+ its copy).
    records = [
        *_ticks(1, 9), _chat(1, "a", "gg"), *_ticks(9, 13), _chat(1, "a", "gg"),
        *_ticks(13, 17), _chat(1, "a", "gg"), *_ticks(17, 21), _chat(1, "a", "gg"),
    ]
    assert [m.text for m in parse_chat(_replay(records))] == ["gg", "gg"]


def test_a_long_event_of_another_kind_is_not_read_as_chat() -> None:
    # 32 bytes whose tail would decode as two empty strings if it were chat.
    records = [*_ticks(1, 9), _event(3, 0, 0, 0, 0, 0, 0)]
    assert parse_chat(_replay(records)) == []


def test_same_text_far_apart_is_two_lines_even_without_a_copy() -> None:
    records = [*_ticks(1, 9), _chat(1, "a", "ok"), *_ticks(9, 100), _chat(1, "a", "ok")]
    assert len(parse_chat(_replay(records))) == 2


def test_same_text_from_two_players_is_two_lines() -> None:
    records = [*_ticks(1, 9), _chat(1, "a", "gg"), _chat(2, "b", "gg")]
    assert [(m.sender_id, m.text) for m in parse_chat(_replay(records))] == [(1, "gg"), (2, "gg")]


def test_other_events_are_not_chat() -> None:
    records = [*_ticks(1, 9), _event(2, 1006), _event(0, 1003, 0), _chat(1, "a", "hi")]
    assert [m.text for m in parse_chat(_replay(records))] == ["hi"]


def test_a_malformed_chat_string_is_skipped_not_fatal() -> None:
    broken = struct.pack("<II", 1, 40) + struct.pack("<III", 0, 1, 0) + struct.pack("<I", 999)
    record = struct.pack("<II", 1, len(broken)) + broken
    records = [*_ticks(1, 9), record, _chat(1, "a", "still here")]
    assert [m.text for m in parse_chat(_replay(records))] == ["still here"]


def test_non_ascii_names_and_emoji_survive() -> None:
    records = [*_ticks(1, 9), _chat(1, "Cüno", "iyi oyunlar 🙂")]
    (line,) = parse_chat(_replay(records))
    assert (line.name, line.text) == ("Cüno", "iyi oyunlar 🙂")


def test_no_chat_is_an_empty_list() -> None:
    assert parse_chat(_replay(_ticks(1, 50))) == []


def test_a_truncated_replay_is_an_error() -> None:
    data = _replay([*_ticks(1, 9), _chat(1, "a", "gg")])
    with pytest.raises(ReplayChatError):
        parse_chat(data[:-3])


def test_a_file_that_is_not_a_replay_is_an_error() -> None:
    with pytest.raises(ReplayChatError):
        parse_chat(b"<html>404</html>")


def test_a_header_chunk_running_past_the_end_is_an_error() -> None:
    data = bytearray(_replay(_ticks(1, 3)))
    at = data.index(b"FOLDPOST")
    struct.pack_into("<I", data, at + 12, 10_000_000)
    with pytest.raises(ReplayChatError):
        parse_chat(bytes(data))


def test_read_chat_handles_gzip_and_raw_files(tmp_path: Path) -> None:
    data = _replay([*_ticks(1, 9), _chat(7, "z", "hello")])
    raw, packed = tmp_path / "raw.rec", tmp_path / "packed.rec"
    raw.write_bytes(data)
    packed.write_bytes(gzip.compress(data))
    assert read_chat(raw) == read_chat(packed) != []


def test_read_chat_turns_a_corrupt_gzip_into_a_chat_error(tmp_path: Path) -> None:
    bad = tmp_path / "bad.rec"
    bad.write_bytes(gzip.compress(b"x" * 500)[:30] + b"\xff" * 40)
    with pytest.raises(ReplayChatError):
        read_chat(bad)


def test_read_chat_turns_a_missing_file_into_a_chat_error(tmp_path: Path) -> None:
    with pytest.raises(ReplayChatError):
        read_chat(tmp_path / "gone.rec")


@pytest.mark.parametrize(
    ("seconds", "clock"),
    [(0, "00:00"), (9.9, "00:09"), (61, "01:01"), (3599, "59:59"), (3661, "1:01:01")],
)
def test_clock_reads_like_the_game(seconds: float, clock: str) -> None:
    assert ChatMessage(seconds, 1, "a", "b").clock == clock


def test_duplicate_window_matches_what_real_replays_need() -> None:
    # Copies were seen up to 19 ticks apart in every local replay.
    assert replaychat.DUPLICATE_WINDOW_TICKS >= 19


# ---- panel wiring --------------------------------------------------------------

def _chat_row(replay_path: Path | None):
    """Draw one match row's Chat button on a fake surface; return what it drew."""
    from aoe4replay import panel

    drawn: dict[str, list] = {"faces": [], "hitboxes": [], "show": []}
    surface = SimpleNamespace(
        hover_key=None,
        canvas=SimpleNamespace(create_image=lambda *_a, **kw: drawn["faces"].append(kw["image"])),
        add_hitbox=lambda box, action, **kw: drawn["hitboxes"].append((box, action, kw)),
    )
    fake = SimpleNamespace(
        _canvas_photo=lambda path, size: "normal",
        _canvas_hover_photo=lambda path, size: "hover",
        _canvas_disabled_photo=lambda path, size: "disabled",
        _show_chat=lambda path, summary: drawn["show"].append((path, summary)),
    )
    summary = {"game_id": 42}
    panel.Panel._draw_row_chat_button(fake, surface, summary, replay_path, 10.0, 50.0)
    return drawn, summary


def test_chat_is_disabled_and_inert_until_the_replay_is_downloaded() -> None:
    drawn, _ = _chat_row(None)
    assert drawn["faces"] == ["disabled"]
    assert drawn["hitboxes"] == []  # no click, no hover, no network call


def test_chat_on_a_downloaded_replay_opens_it(tmp_path: Path) -> None:
    replay_file = tmp_path / "AgeIV_Replay_42.rec"
    drawn, summary = _chat_row(replay_file)
    assert drawn["faces"] == ["normal"]
    ((_box, action, kw),) = drawn["hitboxes"]
    assert kw["key"] == ("chat", 42) and kw["redraw_on_hover"]
    action()
    assert drawn["show"] == [(replay_file, summary)]


def _done_fake():
    log: list[str] = []
    fake = SimpleNamespace(
        _downloading=True,
        _refresh_match_lists=lambda: log.append("refresh"),
        _set_download_button_face=lambda btn, state: log.append(state),
        _save_match_info=lambda: log.append("saved"),
        refresh_downloads=lambda: log.append("listed"),
        _show_deleted_warning=lambda warning: log.append("deleted"),
        _set_downloads_enabled=lambda enabled: None,
    )
    warning = SimpleNamespace(configure=lambda **_kw: None)
    return fake, warning, log


def test_a_finished_download_enables_chat_in_every_tab() -> None:
    from aoe4replay import panel

    fake, warning, log = _done_fake()
    panel.Panel._download_done(fake, object(), True, warning)
    assert log.index("refresh") > log.index("downloaded")
    assert fake._downloading is False


def test_a_replay_gone_from_the_server_leaves_chat_disabled() -> None:
    from aoe4replay import panel

    fake, warning, log = _done_fake()
    panel.Panel._download_done(fake, object(), False, warning)
    assert "deleted" in log and "refresh" not in log


def test_header_names_are_green_for_the_winner_and_red_for_the_loser() -> None:
    from aoe4replay import panel

    summary = {"_id1": 1, "_id2": 2, "winner": 2}
    assert panel.Panel._chat_result_colors(summary) == (panel.LOSS, panel.GREEN)
    assert panel.Panel._chat_result_colors({"_id1": 1, "_id2": 2}) == (panel.TEXT, panel.TEXT)
    assert panel.Panel._chat_result_colors(None) == (panel.TEXT, panel.TEXT)


def test_copy_chat_gives_one_line_per_message() -> None:
    from aoe4replay import panel

    messages = [ChatMessage(177, 1, "Ren", "hi"), ChatMessage(3661, 2, "B", "gg wp")]
    assert panel.Panel._chat_transcript(messages) == "[02:57] Ren: hi\n[1:01:01] B: gg wp"


def test_chat_modal_icons_ship() -> None:
    from aoe4replay import panel

    for name in ("chat", "map", "clock", "copy", "close"):
        assert (panel.ASSET_DIR / "theme" / f"icon-{name}.png").is_file()


def test_action_column_fits_download_and_chat_at_the_smallest_window() -> None:
    from aoe4replay import panel

    for width in (1180, 1400, 1920, 2560):
        left, right = panel._result_column_bounds(width)[6]
        assert right - left >= panel.ROW_ACTIONS_WIDTH


def test_chat_names_are_coloured_by_side() -> None:
    from aoe4replay import panel

    summary = {
        "team1": [{"_pid": 1}, {"_pid": "2"}],
        "team2": [{"_pid": 3}, {"_pid": None}],
    }
    colors = panel.Panel._chat_side_colors(summary)
    assert colors == {1: panel.GOLD_BRIGHT, 2: panel.GOLD_BRIGHT, 3: panel.CHAT_OTHER_SIDE}
    assert panel.Panel._chat_side_colors(None) == {}


def test_both_chat_faces_ship_with_the_sizes_the_rows_ask_for() -> None:
    from PIL import Image

    from aoe4replay import panel

    theme_dir = panel.ASSET_DIR / "theme"
    with Image.open(theme_dir / "button-chat-face.png") as big:
        assert big.size == (144, 42)  # same as Play / Delete
    with Image.open(theme_dir / "button-chat-small-face.png") as small:
        assert small.size == (panel.CHAT_SMALL_FACE_WIDTH, 36)  # same height as Download


# ---- the profanity-filtered copy ----------------------------------------------

def test_the_filtered_copy_folds_into_the_uncensored_line() -> None:
    data = _replay([
        *_ticks(1, 81), _chat(5, "Ren", "you are odd"),
        *_ticks(81, 91), _chat(5, "Ren", "you are ###"), *_ticks(91, 100),
    ])
    assert [m.text for m in parse_chat(data)] == ["you are odd"]


def test_a_filtered_copy_that_comes_first_still_leaves_the_uncensored_text() -> None:
    data = _replay([
        *_ticks(1, 81), _chat(5, "Ren", "### magic"),
        *_ticks(81, 91), _chat(5, "Ren", "zap magic"), *_ticks(91, 100),
    ])
    (line,) = parse_chat(data)
    assert line.text == "zap magic" and line.seconds == 10.0  # time of the first copy


def test_a_masked_line_from_another_player_or_too_late_is_its_own_message() -> None:
    data = _replay([
        *_ticks(1, 81), _chat(5, "Ren", "go mid"),
        *_ticks(81, 91), _chat(6, "Bo", "go ###"),  # another player
        *_ticks(91, 250), _chat(5, "Ren", "go ###"),  # Ren, but 20 s later
    ])
    assert [(m.name, m.text) for m in parse_chat(data)] == [
        ("Ren", "go mid"), ("Bo", "go ###"), ("Ren", "go ###"),
    ]


def test_masked_text_needs_the_same_length_and_only_hashes_where_it_differs() -> None:
    assert replaychat._censored_copy("goblins are bad", "####### are bad")
    assert not replaychat._censored_copy("abc", "abc")
    assert not replaychat._censored_copy("abc", "ab#d")
    assert not replaychat._censored_copy("abc", "xb#")


def test_a_saved_chat_folds_masked_copies_but_keeps_two_real_ggs() -> None:
    saved = [
        ChatMessage(10.0, 5, "Ren", "gg"), ChatMessage(11.5, 5, "Ren", "gg"),
        ChatMessage(20.0, 5, "Ren", "bad word"), ChatMessage(21.0, 5, "Ren", "### word"),
    ]
    assert [m.text for m in replaychat.fold_copies(saved)] == ["gg", "gg", "bad word"]


def test_a_filtered_copy_that_comes_back_late_still_folds() -> None:
    data = _replay([
        *_ticks(1, 81), _chat(5, "Mo", "darned it"),
        *_ticks(81, 134), _chat(5, "Mo", "###### ##"),  # 6.6 s later, as seen
        *_ticks(134, 140),
    ])
    assert [m.text for m in parse_chat(data)] == ["darned it"]


def test_deleting_a_replay_turns_its_download_button_back(tmp_path: Path) -> None:
    from aoe4replay import panel

    refreshed: list[bool] = []
    fake = SimpleNamespace(
        _canvas_download_states={1: "downloaded", 2: "downloaded", 3: "loading", 4: "deleted"},
        _refresh_match_lists=lambda: refreshed.append(True),
        # the match id comes from inside the file; here a stand-in for it
        _replay_game_id=lambda path: {"kept.rec": 2}.get(path.name),
    )
    kept = [tmp_path / "kept.rec"]
    panel.Panel._forget_deleted_downloads(fake, kept)
    # 1 was deleted: forgotten, so the row re-checks the disk (Download, Chat off).
    # 2 is still there; a download in progress and a server-deleted match stay.
    assert fake._canvas_download_states == {2: "downloaded", 3: "loading", 4: "deleted"}
    assert refreshed == [True]
    panel.Panel._forget_deleted_downloads(fake, kept)
    assert refreshed == [True]  # nothing changed: no needless repaint
