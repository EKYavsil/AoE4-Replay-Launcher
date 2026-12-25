"""A long list of players with the same name is shown page by page."""

from __future__ import annotations

from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest

from aoe4replay import aoe4world
from aoe4replay.panel import NAMES_PER_PAGE, Panel, VirtualListCanvas


def person(number: int, name: str = "someone") -> dict:
    return {"name": name, "profile_id": number, "last_game_at": f"2026-01-01T00:{number:04}"}


@pytest.fixture
def server(monkeypatch):
    server = SimpleNamespace(exact=[], similar=[], asked=[], failing=set())

    def get_json(url, *, strict=False):
        query = parse_qs(urlparse(url).query)
        kind, page = "exact" if "exact" in query else "similar", int(query["page"][0])
        server.asked.append((kind, page, strict))
        if (kind, page) in server.failing:
            return None
        return {"players": getattr(server, kind)[(page - 1) * 50 : page * 50]}

    monkeypatch.setattr(aoe4world, "_get_json", get_json)
    return server


def test_every_player_with_the_name_is_found(server):
    server.exact = [person(n) for n in range(1, 84)]
    server.similar = [person(83), person(90, "Someone"), person(91, "someone else")]
    found = aoe4world.search_players("someone")
    assert [p["profile_id"] for p in found] == [90, *range(83, 0, -1)]
    assert server.asked == [("exact", 1, True), ("exact", 2, False), ("similar", 1, False)]


def test_a_later_page_that_fails_keeps_what_was_found(server):
    server.exact = [person(n) for n in range(1, 84)]
    server.failing = {("exact", 2)}
    assert len(aoe4world.search_players("someone")) == 50


def test_a_very_common_name_has_an_end(server):
    server.exact = server.similar = [person(n) for n in range(1, 2000)]
    assert len(aoe4world.search_players("someone")) == 500
    assert len(server.asked) == 14


class Label:
    text = ""

    def configure(self, text):
        self.text = text


class NameList(VirtualListCanvas):
    """Holds the rows without a window."""

    def __init__(self):
        self.ids = []

    def set_items(self, items, **_options):
        self.ids = [item["profile_id"] for item in items]


@pytest.fixture
def window():
    window = SimpleNamespace(
        _names_shown={}, _draw_suggestion_row=None, bar=None,
        after=lambda *_a: None, _set_scrollbar_visible=lambda *_a: None,
        _names_bar=lambda _frame: ("bar", "label"),
    )
    window._set_page_bar = lambda _frame, _bar, _label, page, more: setattr(
        window, "bar", (page, more)
    )
    for name in ("_render_suggestions", "_turn_names", "_forget_names"):
        setattr(window, name, getattr(Panel, name).__get__(window))
    return window


def show(window, count: int) -> tuple[NameList, Label]:
    frame, status = NameList(), Label()
    players = [{"profile_id": n} for n in range(count)]
    window._render_suggestions(players, "someone", frame, status, None, None)
    return frame, status


def test_the_pages_hold_everyone_and_the_count_is_the_whole(window):
    frame, status = show(window, 2 * NAMES_PER_PAGE + 1)
    seen = []
    for bar in ((1, True), (2, True), (3, False)):
        assert window.bar == bar
        assert status.text == f"{2 * NAMES_PER_PAGE + 1} players named 'someone' - pick one"
        seen += frame.ids
        assert window._turn_names(frame, 1)
    assert seen == list(range(2 * NAMES_PER_PAGE + 1))
    assert window.bar == (3, False)  # Next on the last page stays there
    for _ in range(4):
        window._turn_names(frame, -1)
    assert window.bar == (1, True) and frame.ids == list(range(NAMES_PER_PAGE))


def test_a_list_that_fits_has_one_page(window):
    show(window, NAMES_PER_PAGE)
    assert window.bar == (1, False)


def test_a_single_player_is_not_called_players(window):
    _frame, status = show(window, 1)
    assert status.text == "1 player named 'someone' - pick one"


def test_the_buttons_go_back_to_the_matches(window):
    frame, _status = show(window, NAMES_PER_PAGE + 1)
    window._forget_names(frame)
    assert window.bar == (1, False)
    assert not window._turn_names(frame, 1)
