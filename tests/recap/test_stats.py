from collections import Counter
from datetime import UTC, datetime, timedelta, timezone

from aoe4replay.recap import stats

from .games import ME, TZ, at, game, player, year_of_games

END = datetime(2027, 1, 1, tzinfo=UTC)


def build(games, tz=TZ):
    return stats.build_recap(ME, games, END, tz=tz)


def rows(card):
    return dict(card.rows)


# --- formatting -------------------------------------------------------------------


def test_numbers_and_durations_read_in_english():
    assert stats.number(1143) == "1,143"
    assert stats.duration_label(588 * 3600 + 37 * 60) == "588h 37m"
    assert stats.duration_label(19 * 60 + 59) == "19m"
    assert stats.rate_label(Counter(win=2, loss=1)) == "66.7%"
    assert stats.rate_label(Counter()) == stats.NO_DATA
    assert stats.games_label(1) == "1 game"
    assert stats.games_label(2) == "2 games"
    assert stats.date_label(datetime(2026, 3, 5)) == "Mar 5, 2026"


def test_civ_names():
    assert stats.civ_name("order_of_the_dragon") == "Order of the Dragon"
    assert stats.civ_name("some_new_civ") == "Some New Civ"
    assert stats.civ_name("") == "Unknown"


def test_rank_badges_follow_the_point_floors():
    assert stats.rank_badge(None) is None
    assert stats.rank_badge(1600) == "conqueror_3"
    assert stats.rank_badge(1599) == "conqueror_2"
    assert stats.rank_badge(0) == "bronze_1"


# --- which games count ------------------------------------------------------------


def test_no_games_means_no_pages():
    assert build([]).cards == ()


def test_unfinished_and_other_year_games_are_left_out():
    games = [
        game(1, at(5), state="ongoing"),
        game(2, datetime(2025, 12, 31, 12, tzinfo=UTC)),
        game(3, at(5)),
    ]
    games[0]["state"] = "processed"
    games[0]["ongoing"] = True
    recap = build(games)
    assert recap.cards[0].hero == "1 game"


def test_the_year_starts_at_local_midnight():
    # 23:30 UTC on Dec 31 is already Jan 1 three hours east of UTC.
    late = game(1, datetime(2025, 12, 31, 23, 30, tzinfo=UTC))
    east = timezone(timedelta(hours=3))
    assert build([late], tz=east).cards[0].hero == "1 game"
    assert build([late], tz=UTC).cards == ()


def test_hours_and_weekdays_follow_the_given_clock():
    east = timezone(timedelta(hours=3))
    calendar = build([game(1, datetime(2026, 6, 1, 22, tzinfo=UTC))], tz=east).cards[1]
    # 22:00 UTC on a Monday is 01:00 on Tuesday there.
    assert rows(calendar)["Peak playing hours"] == "01:00–01:59"
    assert rows(calendar)["Most played weekday"] == "Tuesday"


# --- the pages --------------------------------------------------------------------


def test_a_full_year_makes_nine_pages_before_the_year_match():
    recap = build(year_of_games())
    assert [card.template for card in recap.cards] == [
        "last1",
        "last2",
        "last3",
        "last4-english",
        "last5",
        "last6",
        "last7",
        "last8",
        "last9",
    ]


def test_cover():
    cover = build(year_of_games()).cards[0]
    assert cover.hero == "30 games"
    values = rows(cover)
    assert values["Your win rate"] == "66.7%"  # two wins, one loss, repeated
    assert values["Longest win streak"] == "2"
    assert values["Your 1v1 peak"] == "1,155"  # last rating 1,145 plus its 10
    assert values["Your team peak"] == stats.NO_DATA
    assert values["Total hours played"] == "12"  # 30 x 25 minutes
    assert cover.rank_badges == ("platinum_3", None)


def test_calendar():
    calendar = build(year_of_games()).cards[1]
    assert calendar.caption == "30 active days"
    assert rows(calendar)["Peak playing hours"] == "20:00–20:59"
    # One game a day from March 1 to March 30.
    assert calendar.bars == (0, 0, 30, 0, 0, 0, 0, 0, 0, 0, 0, 0)


def test_civilizations_need_ten_results_for_the_best_rate():
    civs = build(year_of_games(9)).cards[3]
    assert civs.hero == "English"
    assert civs.rows[-1] == ("Highest win rate", "Needs 10 games")
    civs = build(year_of_games(30)).cards[3]
    assert civs.rows[-1] == ("Highest win rate", "English\n30 games · 66.7%")


def test_the_streak_counts_wins_only():
    results = ["loss"] * 4 + ["win"] * 3 + ["loss"]
    games = [game(i, at(4, 1 + i), mine={"result": r}) for i, r in enumerate(results)]
    assert rows(build(games).cards[0])["Longest win streak"] == "3"


def test_quick_match_stands_in_when_ranked_is_thin():
    games = [game(i, at(4, 1 + i), kind="qm_1v1", board="qm_1v1") for i in range(12)]
    games += [game(100, at(5))]  # one ranked game: too few on its own
    cover = build(games).cards[0]
    assert cover.note == "Win rate and streak · Ranked and Quick Match"


def test_countries_and_turkish_opponents():
    page = build(year_of_games()).cards[5]
    assert page.hero == "2"  # Turkey and France
    named = [name for name, _ in page.rows[2:]]
    assert named == ["rival0"]
    assert page.rows[2][1].startswith("8 games")


def test_archrival_and_teammates():
    games = [game(i, at(2, 1 + i), kind="rm_2v2", board="rm_team", mates=[555]) for i in range(3)]
    recap = build(games)
    assert recap.cards[7].hero == "player555"
    assert rows(recap.cards[7])["player555"] == "3 games · 100.0%"


def test_elo_progress_keeps_each_months_last_rating():
    games = [
        game(1, at(3, 1), mine={"rating": 1000, "rating_diff": 20}),
        game(2, at(3, 20), mine={"rating": 1020, "rating_diff": -15}),
        game(3, at(5, 2), mine={"rating": 1005, "rating_diff": 30}),
    ]
    _, solo = build(games).cards[8].rank_series[0]
    assert [point.value if point else None for point in solo[2:5]] == [1005, None, 1035]


# --- the year match ---------------------------------------------------------------


def test_the_year_match_is_the_win_over_the_highest_mmr():
    recap = build(year_of_games())
    # Wins are the games whose index isn't 2 mod 3; rival MMR grows with the index.
    assert recap.match.game_id == 10_028
    assert recap.match.mmr == 1128
    assert recap.match_game["game_id"] == 10_028


def test_ranked_1v1_needs_ten_results_before_it_is_picked():
    few_ranked = [
        game(i, at(2, 1 + i), rivals=[player(9000 + i, result="loss", mmr=2000)]) for i in range(3)
    ]
    team_quick = [
        game(
            100, at(6), kind="qm_2v2", board="qm_2v2", rivals=[player(9100, result="loss", mmr=900)]
        )
    ]
    recap = build(few_ranked + team_quick)
    assert recap.match.game_id == 100


def test_no_year_match_without_a_win_over_a_known_mmr():
    games = [game(1, at(4), rivals=[player(2, result="loss", mmr=None)])]
    assert build(games).match is None
