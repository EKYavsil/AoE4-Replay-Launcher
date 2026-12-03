from datetime import UTC, datetime
from urllib.parse import parse_qs, urlsplit

import pytest

from aoe4replay import aoe4world
from aoe4replay.recap import history

from .games import ME, at, game

START = datetime(2026, 1, 1, tzinfo=UTC)
END = datetime(2026, 12, 3, tzinfo=UTC)


def page(
    number, games, *, next_page=None, profile=ME, since="2026-01-01T00:00:00.000Z", total=None
):
    return {
        "page": number,
        "count": len(games),
        "total_count": total if total is not None else len(games),
        "next_page": next_page,
        "filters": {"since": since, "profile_ids": [profile]},
        "games": games,
    }


@pytest.fixture
def api(monkeypatch):
    """Serve the given pages in order and record the requested urls."""
    calls: list[str] = []
    pages: list[object] = []

    def fake(url, retries=3, timeout=15, strict=False):
        calls.append(url)
        item = pages.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(aoe4world, "_get_json", fake)
    return calls, pages


def test_pages_are_followed_and_merged_oldest_first(api):
    calls, pages = api
    pages += [
        page(1, [game(2, at(5)), game(1, at(4))], next_page=2, total=3),
        page(2, [game(3, at(3))], total=3),
    ]
    seen = []
    result = history.download(ME, START, END, progress=lambda a, b: seen.append((a, b)))
    assert [g["game_id"] for g in result.games] == [3, 1, 2]
    assert result.profile_id == ME
    assert seen == [(2, 3), (3, 3)]
    query = parse_qs(urlsplit(calls[0]).query)
    assert query["since"] == ["2026-01-01T00:00:00+00:00"]
    assert query["limit"] == ["50"] and query["page"] == ["1"]


def test_games_outside_the_window_are_dropped(api):
    _, pages = api
    pages.append(page(1, [game(1, at(4)), game(2, datetime(2026, 12, 5, tzinfo=UTC))]))
    assert [g["game_id"] for g in history.download(ME, START, END).games] == [1]


def test_a_name_resolves_to_the_canonical_profile(api):
    _, pages = api
    pages.append(page(1, [game(1, at(4))], profile=777))
    assert history.download(ME, START, END).profile_id == 777


@pytest.mark.parametrize(
    "bad",
    [
        page(1, [game(1, at(4))], since="2025-06-01T00:00:00Z"),  # a different window
        page(2, [game(1, at(4))]),  # the wrong page number
        page(1, [game(1, at(4))], next_page=3),  # skips a page
        page(1, [], next_page=2),  # an empty page that claims more
        {**page(1, [game(1, at(4))]), "count": 5},
        {"games": []},
    ],
)
def test_an_inconsistent_page_stops_the_download(api, bad):
    _, pages = api
    pages.append(bad)
    with pytest.raises(history.HistoryUnavailable):
        history.download(ME, START, END)


def test_the_profile_must_not_change_between_pages(api):
    _, pages = api
    pages += [page(1, [game(1, at(4))], next_page=2), page(2, [game(2, at(5))], profile=999)]
    with pytest.raises(history.HistoryUnavailable):
        history.download(ME, START, END)


def test_request_failures_and_unknown_profiles(api):
    _, pages = api
    pages += [aoe4world.Aoe4WorldError("rate limited"), None]
    with pytest.raises(history.HistoryUnavailable, match="rate limited"):
        history.download(ME, START, END)
    with pytest.raises(history.HistoryUnavailable, match="not found"):
        history.download(ME, START, END)


def test_cancelling_stops_before_the_next_request(api):
    calls, pages = api
    pages += [page(1, [game(1, at(4))], next_page=2), page(2, [game(2, at(5))])]
    answers = iter([False, True])
    with pytest.raises(history.HistoryUnavailable, match="cancelled"):
        history.download(ME, START, END, cancelled=lambda: next(answers))
    assert len(calls) == 1


def test_match_summary_is_checked(api):
    calls, pages = api
    pages += [{"gameId": 5, "players": [{"profileId": ME}]}, {"gameId": 6, "players": []}]
    assert history.match_summary(ME, 5) is not None
    assert history.match_summary(ME, 5) is None
    assert calls[0] == f"https://aoe4world.com/players/{ME}/games/5/summary?camelize=true"
