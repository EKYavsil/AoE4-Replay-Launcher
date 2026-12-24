"""The guessing game's rules and what it remembers."""

from __future__ import annotations

from pathlib import Path

import pytest

from aoe4replay.guess import game
from aoe4replay.guess.picker import Match, Side


def match(mmr: int) -> Match:
    return Match(1, Path("x"), Side(1, "a", mmr, None, ""), Side(2, "b", mmr, None, ""), None, 60)


def test_too_high_and_too_low_cost_the_same() -> None:
    for off in range(0, 1000, 25):
        assert game.points(1000 + off, 1000) == game.points(1000 - off, 1000)


@pytest.mark.parametrize(("distance", "worth"), [
    (0, 5000), (25, 5000), (26, 4740), (50, 4500), (100, 4000), (200, 3000),
    (499, 10), (500, 0), (2000, 0),
])
def test_what_a_distance_is_worth(distance: int, worth: int) -> None:
    assert game.points(1500 + distance, 1500) == worth


def test_typing_the_same_number_every_time_does_not_pay() -> None:
    levels = range(200, 2401, 10)
    for guess in range(200, 2401, 100):
        average = sum(game.points(guess, mmr) for mmr in levels) / len(levels)
        assert average < game.MAX_POINTS / 4


@pytest.mark.parametrize(("typed", "value"), [
    ("1100", 1100), (" 850 ", 850), ("0", 0), ("4000", 4000), ("4001", None), ("", None),
    ("-5", None), ("12.5", None), ("abc", None), ("99999", None), ("\u0661\u0662", None),
])
def test_only_a_whole_number_in_range_is_a_guess(typed: str, value: int | None) -> None:
    assert game.parse_guess(typed) == value


def test_a_game_goes_through_its_matches_and_adds_them_up() -> None:
    played = game.Game()
    assert len(played.rounds) == 3
    for number, guess in enumerate((1000, 1300, 5), 1):
        current = played.current
        assert current.number == number
        current.match, current.guess, current.state = match(1000), guess, game.GUESSED
    assert played.finished
    assert played.score == 5000 + game.points(1300, 1000) + game.points(5, 1000)
    assert [r.distance for r in played.rounds] == [0, 300, -995]


def test_results_are_kept_between_starts(tmp_path: Path) -> None:
    path = tmp_path / "data" / "record.json"
    record = game.Record(path)
    assert record.finished(7000)
    assert not record.finished(6000)
    record.saw(42)
    record.saw(42)
    again = game.Record(path)
    assert (again.games, again.best, again.seen) == (2, 7000, [42])


def test_only_the_latest_matches_are_remembered(tmp_path: Path) -> None:
    record = game.Record(tmp_path / "record.json")
    record.seen = list(range(game._REMEMBERED))
    record.saw(9999)
    assert len(record.seen) == game._REMEMBERED
    assert record.seen[0] == 1
    assert record.seen[-1] == 9999


@pytest.mark.parametrize("content", [
    "", "{", "[]", '{"games": "3", "best": -5, "seen": 7}', '{"games": true, "seen": ["a", null]}',
])
def test_a_damaged_file_counts_as_none(tmp_path: Path, content: str) -> None:
    path = tmp_path / "record.json"
    path.write_text(content, encoding="utf-8")
    record = game.Record(path)
    assert (record.games, record.best, record.seen) == (0, 0, [])


@pytest.mark.parametrize(("rating", "level"), [
    (None, None), (-5, None), (0, "bronze_1"), (399, "bronze_1"), (400, "bronze_2"),
    (499, "bronze_3"), (500, "silver_1"), (650, "silver_3"), (700, "gold_1"), (999, "gold_3"),
    (1000, "platinum_1"), (1149, "platinum_2"), (1200, "diamond_1"), (1399, "diamond_3"),
    (1400, "conqueror_1"), (1600, "conqueror_3"), (2400, "conqueror_3"),
])
def test_the_league_of_a_rating(rating: int | None, level: str | None) -> None:
    assert game.rank_level(rating) == level


@pytest.mark.parametrize(("score", "rank"), [
    (0, "bronze_1"), (2499, "bronze_3"), (2500, "silver_1"), (5000, "gold_1"),
    (7500, "platinum_1"), (10_000, "diamond_1"), (12_499, "diamond_3"), (12_500, "conqueror_1"),
    (14_166, "conqueror_2"), (14_167, "conqueror_3"), (15_000, "conqueror_3"),
])
def test_the_rank_a_score_earns(score: int, rank: str) -> None:
    assert game.score_rank(score) == rank


def test_every_rank_can_be_earned_in_order() -> None:
    earned = [game.score_rank(score) for score in range(0, 15_001, 10)]
    assert list(dict.fromkeys(earned)) == [name for _, name in reversed(game._RANKS)]
