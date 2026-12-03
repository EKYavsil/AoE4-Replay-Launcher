"""The recap's last card: the year's best win, with its match summary when one exists."""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from math import isfinite

from .stats import (
    Card,
    Highlight,
    Recap,
    YearMatchDetails,
    civ_name,
    date_label,
    duration_label,
    games_label,
    number,
    rate_label,
)

EMPTY = "—"
UNIT_AGE_TAG = re.compile(r"[ _-](?:age[ _-]?)?[1-4]$", re.IGNORECASE)
VILLAGER_TOKEN = re.compile(r"(?:^|[\W_])(?:villagers?)(?:$|[\W_])", re.IGNORECASE)
AGE_ACTIONS = (
    ("Feudal Age", "feudalAge", "feudal_age"),
    ("Castle Age", "castleAge", "castle_age"),
    ("Imperial Age", "imperialAge", "imperial_age"),
)

# Row keys the card artwork reads back by name.
YOU = "You"
YOUR_MMR = "Your pre-match MMR"
OPPONENT_MMR = "Opponent's pre-match MMR"
MMR_GAP = "MMR gap"
MAP = "Map"
MODE = "Game mode"
DATE = "Date"
DURATION = "Match duration"
MAP_GAMES = "Games on this map"
MAP_RATE = "Win rate on this map"
CIV_GAMES = "Games with this civ"
CIV_RATE = "Win rate with this civ"
ELO_GAINED = "ELO gained in this match"


def valid_summary(data, game_id: int, profile_id: int) -> bool:
    return (
        isinstance(data, dict)
        and str(data.get("gameId") or data.get("game_id")) == str(game_id)
        and isinstance(data.get("players"), list)
        and any(
            isinstance(player, dict)
            and str(player.get("profileId") or player.get("profile_id")) == str(profile_id)
            for player in data["players"]
        )
    )


def fields(value) -> dict:
    return value if isinstance(value, dict) else {}


def metric(value) -> int | None:
    if type(value) is int and value >= 0:
        return value
    if type(value) is float and isfinite(value) and value >= 0:
        return round(value)
    return None


def numeric_label(value) -> str:
    parsed = metric(value)
    return number(parsed) if parsed is not None else EMPTY


def score_series(player: dict) -> tuple[tuple[int, int], ...]:
    resources = fields(player.get("resources"))
    times, scores = resources.get("timestamps"), resources.get("total")
    if not isinstance(times, list) or not isinstance(scores, list):
        return ()
    points = {}
    for time, score in zip(times, scores, strict=False):
        seconds, value = metric(time), metric(score)
        if seconds is not None and value is not None:
            points[seconds] = value
    return tuple(sorted(points.items()))


def age_up_times(player: dict) -> tuple[tuple[str, str], ...]:
    actions = fields(player.get("actions"))
    ages = []
    for label, camel, snake in AGE_ACTIONS:
        values = actions.get(camel) or actions.get(snake)
        seconds = (
            min((value for item in values if (value := metric(item)) is not None), default=None)
            if isinstance(values, list)
            else None
        )
        if seconds is None:
            ages.append((label, EMPTY))
        else:
            minutes, seconds = divmod(seconds, 60)
            ages.append((label, f"{minutes}:{seconds:02}"))
    return tuple(ages)


def most_produced_unit(player: dict) -> str:
    build_order = player.get("buildOrder") or player.get("build_order")
    if not isinstance(build_order, list):
        return EMPTY
    counts = Counter()
    names = {}
    for item in build_order:
        if (
            not isinstance(item, dict)
            or item.get("type") != "Unit"
            or not isinstance(item.get("finished"), list)
        ):
            continue
        name = item.get("name")
        source_name = UNIT_AGE_TAG.sub("", name.strip()) if isinstance(name, str) else ""
        icon = item.get("icon")
        icon_name = icon.rsplit("/", 1)[-1].split(".", 1)[0] if isinstance(icon, str) else ""
        key = UNIT_AGE_TAG.sub("", icon_name).casefold() or source_name.casefold()
        if VILLAGER_TOKEN.search(key) or VILLAGER_TOKEN.search(source_name):
            continue
        produced = sum(
            (seconds := metric(value)) is not None and seconds > 0 for value in item["finished"]
        )
        if key and produced:
            counts[key] += produced
            if source_name:
                names.setdefault(key, source_name)
    if not counts:
        return EMPTY
    key, count = counts.most_common(1)[0]
    label = names.get(key) or key.replace("_", " ").replace("-", " ").title()
    return f"{label} · {number(count)}"


def summarize_match(
    profile_id: int, match: Highlight, summary: dict | None
) -> YearMatchDetails | None:
    if not valid_summary(summary, match.game_id, profile_id):
        return None

    players = {
        str(player.get("profileId") or player.get("profile_id")): player
        for player in summary["players"]
        if isinstance(player, dict)
    }
    own = players[str(profile_id)]
    rival = players.get(str(match.opponent_id), {}) if match.opponent_id is not None else {}
    gathered = fields(own.get("totalResourcesGathered") or own.get("total_resources_gathered"))
    spent = fields(own.get("totalResourcesSpent") or own.get("total_resources_spent"))
    counters = fields(own.get("_stats"))
    stats = (
        ("APM", numeric_label(own.get("apm"))),
        ("Resources gathered", numeric_label(gathered.get("total"))),
        ("Resources spent", numeric_label(spent.get("total"))),
        ("Units killed", numeric_label(counters.get("ekills"))),
        ("Units lost", numeric_label(counters.get("edeaths"))),
        ("Most produced unit", most_produced_unit(own)),
        *age_up_times(own),
    )
    scores = score_series(own), score_series(rival)
    if not any(value != EMPTY for _, value in stats) and not any(scores):
        return None
    duration = metric(summary.get("duration")) or metric(match.duration) or 0
    return YearMatchDetails(stats, scores, duration)


def record_labels(results: tuple[int, int]) -> tuple[str, str]:
    wins, losses = results
    if not wins + losses:
        return EMPTY, EMPTY
    return games_label(wins + losses), rate_label(Counter(win=wins, loss=losses)).replace(
        ".0%", "%"
    )


def year_match_card(
    profile_id: int, player_name: str, match: Highlight | None, summary: dict | None
) -> Card:
    if match is None:
        return Card(
            "Game of the Year",
            "No eligible win",
            "",
            ((YOU, player_name),),
            note="No win against an opponent with a known MMR.",
            template="last10-brief",
        )

    details = summarize_match(profile_id, match, summary)
    difference = abs(match.mmr - match.player_mmr) if match.player_mmr is not None else None
    rows = (
        (YOU, player_name),
        (YOUR_MMR, numeric_label(match.player_mmr)),
        (OPPONENT_MMR, number(match.mmr)),
        (MMR_GAP, numeric_label(difference)),
        (MAP, match.map_name or "Unknown"),
        (MODE, match.mode or "Unknown"),
        (DATE, date_label(match.date)),
        (DURATION, duration_label(match.duration) if match.duration else "No data"),
        ("Your civilization", civ_name(match.player_civilization)),
        ("Opponent's civilization", civ_name(match.opponent_civilization)),
    )
    if details is None:
        map_count, map_rate = record_labels(match.map_results)
        civ_count, civ_rate = record_labels(match.civilization_results)
        change = match.rating_diff
        elo_change = EMPTY if change is None else number(change)
        if change is not None and change > 0:
            elo_change = f"+{elo_change}"
        rows += (
            (MAP_GAMES, map_count),
            (MAP_RATE, map_rate),
            (CIV_GAMES, civ_count),
            (CIV_RATE, civ_rate),
            (ELO_GAINED, elo_change),
        )
    return Card(
        "Game of the Year",
        match.opponent,
        "",
        rows,
        template="last10-detail" if details else "last10-brief",
        year_match=details,
        civilization_flags=(match.player_civilization, match.opponent_civilization),
    )


def append_year_match(recap: Recap, profile_id: int, summary: dict | None) -> Recap:
    if not recap.cards:
        return recap
    card = year_match_card(profile_id, recap.name, recap.match, summary)
    return replace(recap, cards=(*recap.cards, card))
