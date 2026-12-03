"""Turn one player's match list for the year into the recap's cards.

Every figure is worked out from the aoe4world games list alone. Days, hours and
the year's start follow the user's own clock (or the ``tz`` given).
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime, tzinfo
from itertools import groupby
from statistics import mean

from . import YEAR

MODES = {
    "rm_1v1": "1v1 Ranked",
    "rm_2v2": "2v2 Ranked",
    "rm_3v3": "3v3 Ranked",
    "rm_4v4": "4v4 Ranked",
    "qm_1v1": "1v1 Quick Match",
    "qm_2v2": "2v2 Quick Match",
    "qm_3v3": "3v3 Quick Match",
    "qm_4v4": "4v4 Quick Match",
    "qm_ffa": "FFA",
}
CIV_NAMES = {
    "abbasid_dynasty": "Abbasid Dynasty",
    "ayyubids": "Ayyubids",
    "byzantines": "Byzantines",
    "chinese": "Chinese",
    "delhi_sultanate": "Delhi Sultanate",
    "english": "English",
    "french": "French",
    "golden_horde": "Golden Horde",
    "holy_roman_empire": "Holy Roman Empire",
    "house_of_lancaster": "House of Lancaster",
    "japanese": "Japanese",
    "jeanne_darc": "Jeanne d'Arc",
    "jin_dynasty": "Jin Dynasty",
    "knights_templar": "Knights Templar",
    "macedonian_dynasty": "Macedonian Dynasty",
    "malians": "Malians",
    "mongols": "Mongols",
    "order_of_the_dragon": "Order of the Dragon",
    "ottomans": "Ottomans",
    "rus": "Rus",
    "scots": "Scots",
    "sengoku_daimyo": "Sengoku Daimyo",
    "tughlaq_dynasty": "Tughlaq Dynasty",
    "vikings": "Vikings",
    "zhu_xis_legacy": "Zhu Xi's Legacy",
}
COUNTRIES = {
    "tr": "Turkey",
    "ru": "Russia",
    "de": "Germany",
    "us": "USA",
    "cn": "China",
    "gb": "United Kingdom",
    "uk": "United Kingdom",
    "fr": "France",
    "pl": "Poland",
    "es": "Spain",
    "br": "Brazil",
    "nl": "Netherlands",
    "ua": "Ukraine",
    "ca": "Canada",
    "kr": "South Korea",
    "au": "Australia",
    "it": "Italy",
    "cz": "Czechia",
    "se": "Sweden",
    "dk": "Denmark",
    "no": "Norway",
    "fi": "Finland",
    "ro": "Romania",
    "bg": "Bulgaria",
    "in": "India",
    "jp": "Japan",
    "vn": "Vietnam",
    "tw": "Taiwan",
    "sa": "Saudi Arabia",
    "ir": "Iran",
}
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
MODE_GROUPS = ("1v1", "2v2", "3v3", "4v4", "ffa")
RANKED_BOARDS = {"rm_solo": "1v1 Ranked", "rm_team": "Team Ranked"}
NO_DATA = "No data"
MIN_RANKED_RESULTS = 10
MIN_SHORTEST_MATCH_SECONDS = 8 * 60
MIN_YEAR_MATCH_RESULTS = 10
YEAR_MATCH_PRIORITY = (
    (("rm", "1v1"), MIN_YEAR_MATCH_RESULTS),
    (("rm", "team"), MIN_YEAR_MATCH_RESULTS),
    (("qm", "1v1"), MIN_YEAR_MATCH_RESULTS),
    (("qm", "team"), 0),
)
# Ranked point floors, ordered from the highest published division down.
RANK_POINT_TIERS = (
    (1600, "conqueror_3"),
    (1500, "conqueror_2"),
    (1400, "conqueror_1"),
    (1350, "diamond_3"),
    (1300, "diamond_2"),
    (1200, "diamond_1"),
    (1150, "platinum_3"),
    (1100, "platinum_2"),
    (1000, "platinum_1"),
    (900, "gold_3"),
    (800, "gold_2"),
    (700, "gold_1"),
    (650, "silver_3"),
    (600, "silver_2"),
    (500, "silver_1"),
    (450, "bronze_3"),
    (400, "bronze_2"),
    (0, "bronze_1"),
)


def period_start(tz: tzinfo | None = None) -> datetime:
    """Midnight on 1 January of the recap year, on ``tz`` or the local clock."""
    if tz is not None:
        return datetime(YEAR, 1, 1, tzinfo=tz)
    return datetime(YEAR, 1, 1).astimezone()


def _local(moment: datetime, tz: tzinfo | None) -> datetime:
    return moment.astimezone(tz) if tz is not None else moment.astimezone()


@dataclass(frozen=True)
class PerformanceMatch:
    queue: str
    mode: str
    result: str
    duration: int
    map_name: str
    teammates: tuple[int, ...]
    opponents: tuple[int, ...]
    turkish_opponents: tuple[int, ...]


@dataclass(frozen=True)
class RatingPoint:
    value: int
    leaderboard: str

    @property
    def quick_mode(self) -> str:
        queue, mode, _ = split_mode(self.leaderboard)
        return mode if queue == "qm" else ""


@dataclass(frozen=True)
class YearMatchDetails:
    stats: tuple[tuple[str, str], ...]
    scores: tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]
    duration: int


@dataclass(frozen=True)
class Card:
    title: str
    hero: str
    caption: str
    rows: tuple[tuple[str, str], ...] = ()
    note: str = ""
    bars: tuple[int, ...] = ()
    rank_series: tuple[tuple[str, tuple[RatingPoint | None, ...]], ...] = ()
    template: str = ""
    rank_badges: tuple[str | None, ...] = ()
    year_match: YearMatchDetails | None = None
    civilization_flags: tuple[str, ...] = ()


@dataclass(frozen=True)
class Highlight:
    game_id: int
    opponent: str
    mmr: int
    date: datetime
    map_name: str
    mode: str
    civilization: str
    duration: int
    opponent_id: int | None = None
    player_mmr: int | None = None
    player_civilization: str = ""
    opponent_civilization: str = ""
    kind: str = ""
    rating_diff: int | None = None
    map_results: tuple[int, int] = (0, 0)
    civilization_results: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class Recap:
    name: str
    cards: tuple[Card, ...]
    match: Highlight | None = None
    match_game: dict | None = None  # the year match's games-list entry


def number(value: int) -> str:
    return f"{value:,}"


def duration_label(seconds: int) -> str:
    hours, minutes = divmod(seconds // 60, 60)
    return f"{number(hours)}h {minutes}m" if hours else f"{minutes}m"


def rank_badge(points: int | None) -> str | None:
    if points is None:
        return None
    return next((key for minimum, key in RANK_POINT_TIERS if points >= minimum), None)


def win_rate(tally: Counter) -> float:
    return tally["win"] / (tally["win"] + tally["loss"])


def rate_label(tally: Counter) -> str:
    if not tally["win"] + tally["loss"]:
        return NO_DATA
    return f"{100 * win_rate(tally):.1f}%"


def leaders(groups: dict, limit: int = 3) -> list:
    return sorted(groups, key=lambda key: (-groups[key].total(), key))[:limit]


def best_rate(groups: dict) -> tuple | None:
    eligible = [(key, tally) for key, tally in groups.items() if tally["win"] + tally["loss"] >= 10]
    if not eligible:
        return None
    return min(eligible, key=lambda item: (-win_rate(item[1]), -item[1].total(), item[0]))


def civ_name(key: str) -> str:
    if not key:
        return "Unknown"
    return CIV_NAMES.get(key) or key.replace("_", " ").title()


def games_label(count: int) -> str:
    return f"{number(count)} game" + ("" if count == 1 else "s")


def result_line(tally: Counter) -> str:
    return f"{games_label(tally.total())} · {number(tally['win'])} W / {number(tally['loss'])} L"


def count_and_rate(tally: Counter) -> str:
    return f"{games_label(tally.total())} · {rate_label(tally)}"


def date_label(moment: datetime) -> str:
    return f"{MONTHS[moment.month - 1]} {moment.day}, {moment.year}"


def mode_name(kind: str) -> str:
    base, suffix, _ = kind.partition("_nomad")
    return MODES.get(base, base.replace("_", " ").title()) + (" Nomad" if suffix else "")


def split_mode(kind: str) -> tuple[str, str, str]:
    queue, _, tail = kind.partition("_")
    mode, _, variant = tail.partition("_")
    return queue, mode, variant


def match_end_rating(value: int | None, change: int | None) -> int | None:
    if type(value) is int and type(change) is int:
        return value + change
    return None


def remember_rating(
    monthly: dict, board: str, date: datetime, game_id: int, point: RatingPoint
) -> None:
    key = board, date.month
    order = date, game_id
    previous = monthly.get(key)
    if previous is None or order > previous[0]:
        monthly[key] = order, point


def select_performance_matches(
    matches: list[PerformanceMatch],
) -> tuple[list[PerformanceMatch], str]:
    ranked = [match for match in matches if match.queue == "rm"]
    ranked_results = sum(match.result in ("win", "loss") for match in ranked)
    if ranked_results < MIN_RANKED_RESULTS and len(matches) > len(ranked):
        return matches, "Ranked and Quick Match" if ranked else "Quick Match"
    return ranked, "Ranked"


def player_tallies(
    matches: list[PerformanceMatch], profile_ids: Callable[[PerformanceMatch], tuple[int, ...]]
) -> dict[int, Counter]:
    selected, _ = select_performance_matches([match for match in matches if profile_ids(match)])
    tallies = defaultdict(Counter)
    for match in selected:
        for profile_id in profile_ids(match):
            tallies[profile_id][match.result] += 1
    return tallies


def game_time_card(matches: list[PerformanceMatch]) -> Card:
    by_result = defaultdict(list)
    elapsed = Counter()
    for match in matches:
        if match.duration:
            by_result[match.result].append(match.duration)
            elapsed[match.mode] += match.duration

    durations = [seconds for group in by_result.values() for seconds in group]
    shortest = min(
        (seconds for seconds in durations if seconds >= MIN_SHORTEST_MATCH_SECONDS), default=None
    )

    def average(group: list[int]) -> str:
        return duration_label(int(mean(group))) if group else NO_DATA

    return Card(
        "Your Playtime",
        average(durations),
        "Average match duration",
        (
            ("Average win duration", average(by_result["win"])),
            ("Average loss duration", average(by_result["loss"])),
            ("Shortest match", duration_label(shortest) if shortest is not None else NO_DATA),
            ("Longest match", duration_label(max(durations)) if durations else NO_DATA),
            ("Total 1v1 playtime", duration_label(elapsed["1v1"])),
            (
                "Total team playtime",
                duration_label(sum(elapsed[mode] for mode in ("2v2", "3v3", "4v4"))),
            ),
        ),
        template="last3",
    )


def build_recap(
    profile_id: int,
    games: list[dict],
    end: datetime,
    *,
    tz: tzinfo | None = None,
) -> Recap:
    start = period_start(tz)
    totals, days, hours, weekdays, months = (Counter() for _ in range(5))
    total_seconds = 0
    civs, countries = defaultdict(Counter), defaultdict(Counter)
    peak_rank = {}
    monthly_rank = {}
    monthly_quick = {}
    ranked_samples = Counter()
    names = {}
    performance_matches = []
    year_match_counts = Counter()
    year_matches: dict[tuple[str, str], Highlight] = {}
    year_match_games: dict[int, dict] = {}
    year_match_maps = defaultdict(Counter)
    year_match_civilizations = defaultdict(Counter)
    name = str(profile_id)
    for game in games:
        if game.get("state") != "processed" or game.get("ongoing"):
            continue
        date = _local(datetime.fromisoformat(game["started_at"]), tz)
        if not start <= date < end:
            continue
        teams = [
            {
                player["profile_id"]: player
                for entry in team
                if (player := entry.get("player")) and player.get("profile_id")
            }
            for team in game["teams"]
        ]
        own = next((i for i, team in enumerate(teams) if profile_id in team), None)
        if own is None:
            continue
        me = teams[own][profile_id]
        name = me.get("name") or name
        result = me.get("result") or "unknown"
        totals[result] += 1
        kind = game.get("kind") or ""
        queue, size, _ = split_mode(kind)
        competitive = queue in ("rm", "qm") and size in MODE_GROUPS and size != "ffa"
        year_match_group = (queue, "1v1" if size == "1v1" else "team") if competitive else None
        civ, map_name = me.get("civilization") or "", game.get("map") or ""
        if year_match_group is not None and result in ("win", "loss"):
            year_match_counts[year_match_group] += 1
            if map_name:
                year_match_maps[kind, map_name][result] += 1
            if civ:
                year_match_civilizations[kind, civ][result] += 1
        days[date.date()] += 1
        hours[date.hour] += 1
        weekdays[date.weekday()] += 1
        if date.year == YEAR:
            months[date.month] += 1
        if civ:
            civs[civ][result] += 1
        board = game.get("leaderboard")
        if date.year == YEAR:
            points = match_end_rating(me.get("rating"), me.get("rating_diff"))
            if board in RANKED_BOARDS and size != "ffa" and points is not None:
                peak_rank[board] = max(peak_rank.get(board, points), points)
                ranked_samples[board] += result in ("win", "loss")
                remember_rating(
                    monthly_rank, board, date, game["game_id"], RatingPoint(points, board)
                )
            elif competitive and queue == "qm":
                if points is None:
                    points = match_end_rating(me.get("mmr"), me.get("mmr_diff"))
                if points is not None:
                    group = "rm_solo" if size == "1v1" else "rm_team"
                    qm_board = (
                        board
                        if isinstance(board, str) and split_mode(board)[:2] == ("qm", size)
                        else f"qm_{size}"
                    )
                    remember_rating(
                        monthly_quick, group, date, game["game_id"], RatingPoint(points, qm_board)
                    )
        duration = game.get("duration")
        seconds = duration if type(duration) is int and duration > 0 else 0
        total_seconds += seconds
        teammate_ids = tuple(pid for pid in teams[own] if pid != profile_id)
        for pid in teammate_ids:
            names[pid] = teams[own][pid].get("name") or names.get(pid, str(pid))
        rivals = {
            pid: player for i, team in enumerate(teams) if i != own for pid, player in team.items()
        }
        codes = set()
        turkish_opponents = []
        for pid, player in rivals.items():
            names[pid] = player.get("name") or names.get(pid, str(pid))
            code = (player.get("country") or "").strip().lower()
            if len(code) == 2 and code.isascii() and code.isalpha() and code not in {"xx", "zz"}:
                codes.add(code)
            if code == "tr":
                turkish_opponents.append(pid)
            mmr = player.get("mmr")
            if (
                year_match_group is not None
                and result == "win"
                and player.get("result") == "loss"
                and type(mmr) is int
            ):
                previous = year_matches.get(year_match_group)
                if previous is None or (mmr, date, game["game_id"]) > (
                    previous.mmr,
                    previous.date,
                    previous.game_id,
                ):
                    rating_diff = me.get("rating_diff")
                    year_matches[year_match_group] = Highlight(
                        game["game_id"],
                        names[pid],
                        mmr,
                        date,
                        map_name,
                        mode_name(kind),
                        civ_name(civ),
                        duration or 0,
                        opponent_id=pid,
                        player_mmr=me.get("mmr") if type(me.get("mmr")) is int else None,
                        player_civilization=civ,
                        opponent_civilization=player.get("civilization") or "",
                        kind=kind,
                        rating_diff=rating_diff if type(rating_diff) is int else None,
                    )
                    year_match_games[game["game_id"]] = game
        if competitive:
            performance_matches.append(
                PerformanceMatch(
                    queue=queue,
                    mode=size,
                    result=result,
                    duration=seconds,
                    map_name=map_name,
                    teammates=teammate_ids,
                    opponents=tuple(rivals),
                    turkish_opponents=tuple(turkish_opponents),
                )
            )
            for code in codes:
                countries[code][result] += 1

    if not totals:
        return Recap(name, ())

    total_hours = number(total_seconds // 3600)
    selected_matches, performance_scope = select_performance_matches(performance_matches)
    results = [match.result for match in selected_matches]
    best_streak = max(
        (sum(1 for _ in run) for result, run in groupby(results) if result == "win"), default=0
    )
    cover = Card(
        f"AoE4 {YEAR} at a glance",
        games_label(totals.total()),
        "Completed games",
        (
            ("Your 1v1 peak", number(peak_rank["rm_solo"]) if "rm_solo" in peak_rank else NO_DATA),
            ("Your team peak", number(peak_rank["rm_team"]) if "rm_team" in peak_rank else NO_DATA),
            ("Your win rate", rate_label(Counter(results))),
            ("Longest win streak", number(best_streak)),
            ("Total hours played", total_hours),
        ),
        note=f"Win rate and streak · {performance_scope}" if selected_matches else "",
        template="last1",
        rank_badges=tuple(rank_badge(peak_rank.get(board)) for board in RANKED_BOARDS),
    )

    biggest_day, biggest_count = days.most_common(1)[0]
    busiest_hour = hours.most_common(1)[0][0]
    calendar = Card(
        "Your Play Calendar",
        f"{total_hours} hours",
        f"{number(len(days))} active days",
        (
            ("Most active day", f"{date_label(biggest_day)} · {games_label(biggest_count)}"),
            ("Most played weekday", WEEKDAYS[weekdays.most_common(1)[0][0]]),
            ("Peak playing hours", f"{busiest_hour:02}:00–{busiest_hour:02}:59"),
        ),
        bars=tuple(months[i] for i in range(1, len(MONTHS) + 1)),
        template="last2",
    )

    overview = game_time_card(selected_matches)

    def choices(title, groups, display, best_label, template, *, best_stats=rate_label):
        top = leaders(groups)
        rows = [(display(key), count_and_rate(groups[key])) for key in top]
        best = best_rate(groups)
        best_value = f"{display(best[0])}\n{best_stats(best[1])}" if best else "Needs 10 games"
        rows.append((best_label, best_value))
        return Card(
            title,
            display(top[0]) if top else NO_DATA,
            "Most played",
            tuple(rows),
            template=template,
        )

    favorites = leaders(civs, 1)
    civ_template = f"last4-{favorites[0]}" if favorites else ""
    civilization_card = choices(
        "Your Civilizations",
        civs,
        civ_name,
        "Highest win rate",
        civ_template,
        best_stats=count_and_rate,
    )

    maps = defaultdict(Counter)
    for match in selected_matches:
        if match.map_name:
            maps[match.map_name][match.result] += 1
    map_card = choices(
        "Your Map Journal", maps, str, "Your best map", "last5", best_stats=count_and_rate
    )

    selected_turkish_rivals = player_tallies(
        performance_matches, lambda match: match.turkish_opponents
    )
    country_rows = []
    for label, result, suffix in (
        ("Most wins against", "win", "W"),
        ("Most losses against", "loss", "L"),
    ):
        value = NO_DATA
        if countries:
            code = min(
                countries, key=lambda key: (-countries[key][result], -countries[key].total(), key)
            )
            if countries[code][result]:
                country = COUNTRIES.get(code, code.upper())
                value = f"{country} · {number(countries[code][result])} {suffix}"
        country_rows.append((label, value))
    country_rows.extend(
        (names[pid], result_line(selected_turkish_rivals[pid]))
        for pid in leaders(selected_turkish_rivals)
    )
    borders = Card(
        "Your Opponents' Countries",
        number(len(countries)),
        "Countries",
        tuple(country_rows),
        template="last6",
    )

    opponents = player_tallies(performance_matches, lambda match: match.opponents)
    frequent = leaders(opponents)
    rival = Card(
        "Your Archrival",
        names[frequent[0]] if frequent else "No opponents yet",
        "",
        tuple((names[pid], result_line(opponents[pid])) for pid in frequent),
        template="last7",
    )

    selected_teammates = player_tallies(performance_matches, lambda match: match.teammates)
    teammate_rows = tuple(
        (names[pid], count_and_rate(selected_teammates[pid]))
        for pid in leaders(selected_teammates, 5)
    )
    teammates = Card(
        "Your Best Teammate",
        teammate_rows[0][0] if teammate_rows else "No teammates yet",
        "",
        teammate_rows,
        template="last8",
    )

    rank_series = []
    for board, label in RANKED_BOARDS.items():
        points = []
        for month in range(1, len(MONTHS) + 1):
            key = board, month
            entry = monthly_rank.get(key)
            if entry is None and ranked_samples[board] < MIN_RANKED_RESULTS:
                entry = monthly_quick.get(key)
            points.append(entry)
        rank_series.append(
            (label, tuple(entry[1] if entry is not None else None for entry in points))
        )
    rank_card = Card(
        "ELO Progress",
        "",
        "Rating after each month's last recorded game",
        rank_series=tuple(rank_series),
        template="last9",
    )

    highlight = next(
        (
            year_matches[group]
            for group, minimum in YEAR_MATCH_PRIORITY
            if group in year_matches and year_match_counts[group] >= minimum
        ),
        None,
    )
    if highlight is not None:
        map_tally = year_match_maps[highlight.kind, highlight.map_name]
        civ_tally = year_match_civilizations[highlight.kind, highlight.player_civilization]
        highlight = replace(
            highlight,
            map_results=(map_tally["win"], map_tally["loss"]),
            civilization_results=(civ_tally["win"], civ_tally["loss"]),
        )
    return Recap(
        name,
        (
            cover,
            calendar,
            overview,
            civilization_card,
            map_card,
            borders,
            rival,
            teammates,
            rank_card,
        ),
        highlight,
        year_match_games.get(highlight.game_id) if highlight is not None else None,
    )
