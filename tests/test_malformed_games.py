"""aoe4world answers with games or players that are not shaped as they should be."""

import types
from datetime import date

import pytest

from aoe4replay import aoe4world, panel

ME, OTHER = 11, 22


def game(game_id, **changes):
    teams = [[{"player": {"profile_id": pid, "name": f"P{pid}", "civilization": "french",
                          "result": result}}]
             for pid, result in ((ME, "win"), (OTHER, "loss"))]
    return {"game_id": game_id, "started_at": f"2026-01-{game_id:02d}T10:00:00.000Z",
            "map": "Dry Arabia", "kind": "rm_1v1", "duration": 900, "teams": teams} | changes


MALFORMED = [None, 7, "x", [], {"game_id": 2, "teams": 5}, game(2, started_at=5),
             game(2, kind=5), game(2, map=None, teams=[[{"player": {"profile_id": {}}}]])]


@pytest.fixture
def window(monkeypatch):
    """The two searches of the panel, run on the calling thread."""
    window = types.SimpleNamespace(
        rendered=[], failed=[], answer=[],
        _h2h_since=None, _h2h_mode=None, _h2h_civ=None, _h2h_until=None, _h2h_page_cache={},
        _pg_since=None, _pg_mode=None, _pg_civ=None, _pg_until=None, _pg_page_cache={},
        after=lambda _ms, call: call(),
        _game_rows=panel.Panel._game_rows,
        _api_error_text=panel.Panel._api_error_text,
    )
    window._render_page = window._h2h_render_page = window.rendered.append
    window._profile_failed = window._h2h_failed = window.failed.append
    monkeypatch.setattr(aoe4world, "player_games",
                        lambda *_args, **_kwargs: (window.answer, len(window.answer)))
    return window


def search(window, tab):
    """Load page 1; returns the ids shown."""
    if tab == "profile":
        panel.Panel._profile_worker(window, ME, 1)
        cache = window._pg_page_cache
    else:
        panel.Panel._h2h_worker(window, ME, OTHER, 1)
        cache = window._h2h_page_cache
    assert len(window.rendered) + len(window.failed) == 1  # it always ends, and once
    return [row["game_id"] for row in cache[1][0]] if window.rendered else None


@pytest.mark.parametrize("tab", ["profile", "h2h"])
@pytest.mark.parametrize("bad", MALFORMED, ids=str)
def test_a_malformed_game_does_not_take_the_others_with_it(window, tab, bad):
    window.answer = [game(1), bad, game(3)]
    shown = search(window, tab)
    assert shown[0] == 1 and shown[-1] == 3


@pytest.mark.parametrize("tab", ["profile", "h2h"])
def test_a_page_without_one_readable_game_is_a_failure(window, tab):
    window.answer = [None, game(2, kind=5)]
    assert search(window, tab) is None
    assert window.failed == [aoe4world.UNREADABLE_MSG]


@pytest.mark.parametrize("tab", ["profile", "h2h"])
def test_an_empty_page_is_not_a_failure(window, tab):
    assert search(window, tab) == []


@pytest.mark.parametrize("tab", ["profile", "h2h"])
def test_the_rows_keep_who_was_searched_and_the_end_date(window, tab):
    window.answer = [game(1), game(9)]
    window._pg_until = window._h2h_until = date(2026, 1, 5)
    assert search(window, tab) == [1]
    row = (window._pg_page_cache or window._h2h_page_cache)[1][0][0]
    assert (row["_id1"], row["_id2"], row["_all_ids"]) == (ME, OTHER, [ME, OTHER])
    assert row["winner"] == ME


def test_malformed_players_are_left_out_of_the_name_search(monkeypatch):
    players = [None, {"name": 5, "profile_id": 1}, {"name": "Someone", "profile_id": "x"},
               {"name": "Someone"}, {"name": "someone", "profile_id": 7}]
    monkeypatch.setattr(aoe4world, "_get_json", lambda *_args, **_kwargs: players)
    assert [p["profile_id"] for p in aoe4world.search_players("Someone")] == [7]
