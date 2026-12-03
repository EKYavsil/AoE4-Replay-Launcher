"""Fetch the year's match list and the year match's summary from aoe4world.

Requests go through :func:`aoe4world._get_json`, so they share the launcher's
rate-limit brake with every other aoe4world call.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import urlencode

from .. import aoe4world
from .year_match import valid_summary

PAGE_SIZE = 50
# A safety stop well past any real year (about 40 games a day).
MAX_PAGES = 300


class HistoryUnavailable(Exception):
    """aoe4world did not return a complete, consistent match list."""


@dataclass(frozen=True)
class MatchHistory:
    profile_id: int
    end: datetime
    games: list[dict]


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def download(
    requested_id: int,
    start: datetime,
    end: datetime,
    *,
    progress: Callable[[int, int | None], None] | None = None,
    cancelled: Callable[[], bool] | None = None,
) -> MatchHistory:
    """Every game ``requested_id`` started in ``[start, end)``, oldest first.

    ``progress(loaded, total)`` is told after each page. ``cancelled()`` is asked
    before each request; when it says yes the download stops with
    :class:`HistoryUnavailable`.
    """
    since = start.astimezone(UTC).isoformat()
    page: int | None = 1
    profile_id = None
    records: dict[int, dict] = {}
    loaded = 0
    while page is not None:
        if cancelled is not None and cancelled():
            raise HistoryUnavailable("cancelled")
        if page > MAX_PAGES:
            raise HistoryUnavailable("too many pages")
        params = urlencode({"since": since, "limit": PAGE_SIZE, "page": page})
        url = f"{aoe4world._API}/players/{requested_id}/games?{params}"
        try:
            data = aoe4world._get_json(url, strict=True)
        except aoe4world.Aoe4WorldError as error:
            raise HistoryUnavailable(str(error)) from error
        if data is None:
            raise HistoryUnavailable("profile not found")
        try:
            (canonical,) = data["filters"]["profile_ids"]
            games = data["games"]
            next_page = data["next_page"]
            if (
                type(canonical) is not int
                or canonical <= 0
                or profile_id not in (None, canonical)
                or data["page"] != page
                or not isinstance(games, list)
                or data["count"] != len(games)
                or (page == 1 and not games and data["total_count"] != 0)
                or _parse(data["filters"]["since"]) != start
                or (next_page is not None and (next_page != page + 1 or not games))
            ):
                raise ValueError("unexpected paging or profile id")
            profile_id = canonical
            for game in games:
                game_id = game["game_id"]
                started_at = _parse(game["started_at"])
                if type(game_id) is not int or not isinstance(game["teams"], list):
                    raise ValueError("malformed game record")
                if start <= started_at < end:
                    records[game_id] = game
            loaded += len(games)
            total = data.get("total_count")
        except (KeyError, TypeError, ValueError) as error:
            raise HistoryUnavailable(f"unexpected page {page}: {error}") from error
        if progress is not None:
            progress(loaded, total if isinstance(total, int) else None)
        page = next_page

    games = sorted(records.values(), key=lambda game: (_parse(game["started_at"]), game["game_id"]))
    return MatchHistory(profile_id if profile_id is not None else requested_id, end, games)


def summary_url(profile_id: int, game_id: int) -> str:
    return f"https://aoe4world.com/players/{profile_id}/games/{game_id}/summary?camelize=true"


def match_summary(profile_id: int, game_id: int) -> dict | None:
    """The match summary when aoe4world has one for this game; otherwise None."""
    data = aoe4world._get_json(summary_url(profile_id, game_id), retries=2)
    return data if valid_summary(data, game_id, profile_id) else None
