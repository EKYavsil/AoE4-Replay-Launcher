"""Picking a random match at a random level."""

from __future__ import annotations

import random
import threading
from pathlib import Path

import pytest

from aoe4replay import aoe4world, replay
from aoe4replay.guess import picker

from .test_guess_anonymize import ONE, TWO, entry, make, tick

VERSION = 12345
PAGES = 40
PER_PAGE = 5


def game(game_id: int = 1, first: int = 1000, second: int = 1000, **changes: object) -> dict:
    sides = ((ONE[1], ONE[0], first), (TWO[1], TWO[0], second))
    data = {
        "game_id": game_id, "patch": VERSION, "ongoing": False, "duration": 1200, "map": "Glade",
        "teams": [[{"player": {
            "profile_id": pid, "name": name, "mmr": mmr, "rating": 900,
            "civilization": "french",
        }}] for pid, name, mmr in sides],
    }
    return {**data, **changes}


@pytest.mark.parametrize(("data", "fits"), [
    (game(), True),
    (game(first=1000, second=1150), True),
    (game(first=1000, second=1151), False),
    (game(first=2000, second=1750), True),
    (game(first=2000, second=1749), False),
    (game(first=200, second=200), True),
    (game(first=200, second=199), False),
    (game(first=2900, second=2800), True),
    (game(patch=VERSION - 1), False),
    (game(patch=None), False),
    (game(ongoing=True), False),
    (game(duration=None), False),
    (game(duration=299), False),
    (game(duration=300), True),
    (game(duration=9000), True),
    (game(first=None), False),
    (game(teams=None), False),
    (game(teams=[[], []]), False),
    (game(teams=game()["teams"] * 2), False),
    (game(teams=[game()["teams"][0] * 2, game()["teams"][1]]), False),
])
def test_which_matches_can_be_used(data: dict, fits: bool) -> None:
    assert (picker.suitable(data, VERSION) is not None) is fits


def test_the_ladder_runs_from_strong_to_weak() -> None:
    positions = [picker.ladder_position(mmr) for mmr in range(3000, 0, -10)]
    assert positions == sorted(positions)
    assert positions[0] == 0
    assert positions[-1] == 1


class World:
    """A ladder whose players' MMR has little to do with their place on it."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, spread: int = 150) -> None:
        self.requests = 0
        self.downloads: list[int] = []
        self.missing: set[int] = set()
        self.replay = make([entry(*ONE), entry(*TWO)], [tick(8)])
        self.spread = spread
        self.patch = VERSION
        self.rating: int | None = 900  # in the matches
        self.profile: object = None    # what a player's own page says
        monkeypatch.setattr(aoe4world, "_get_json", self.page)
        monkeypatch.setattr(aoe4world, "player_games", self.games)
        monkeypatch.setattr(aoe4world, "download_replay", self.download)
        monkeypatch.setattr(replay, "read_version", lambda _path: VERSION)

    def page(self, url: str, strict: bool = False) -> dict:
        self.requests += 1
        if "/players/" in url:
            return self.profile
        number = int(url.rsplit("=", 1)[1])
        first = (number - 1) * PER_PAGE
        ids = range(first, first + PER_PAGE) if number <= PAGES else ()
        return {"total_count": PAGES * PER_PAGE, "per_page": PER_PAGE,
                "players": [{"profile_id": 1 + i} for i in ids]}

    def games(self, player: int, **_options: object) -> tuple[list[dict], int]:
        self.requests += 1
        rng = random.Random(player)
        usual = 2500 - 2400 * (player / (PAGES * PER_PAGE)) + rng.uniform(-1, 1) * self.spread
        found = []
        for index in range(10):
            mmr = max(100, round(usual + rng.uniform(-60, 60)))
            found.append(game(player * 100 + index, mmr, mmr + 10, patch=self.patch))
            for team in found[-1]["teams"]:
                team[0]["player"]["rating"] = self.rating
        return found, 10

    def download(self, game_id: int, _players: list[int], dest: Path) -> bool:
        self.downloads.append(game_id)
        if game_id in self.missing:
            return False
        dest.write_bytes(self.replay)
        return True


def test_a_pick_is_downloaded_hidden_and_described(monkeypatch, tmp_path: Path) -> None:
    World(monkeypatch)
    match = picker.Picker(tmp_path, lambda: (), random.Random(1)).pick(VERSION)
    assert match.target.name == ONE[0]
    assert match.opponent.mmr == match.target.mmr + 10
    assert match.target.civilization == "FRE"
    assert match.map == "Glade"
    assert ONE[0].encode("utf-16-le") not in match.path.read_bytes()
    assert list(tmp_path.iterdir()) == [match.path]  # the named original is gone


@pytest.mark.parametrize(("in_match", "profile", "rating"), [
    (900, {"modes": {"rm_solo": {"rating": 1300}}}, 900),
    (None, {"modes": {"rm_solo": {"rating": 1300}}}, 1300),
    (None, {"modes": {"rm_solo": {"rating": None}}}, None),
    (None, {"modes": {}}, None),
    (None, None, None),  # no answer
])
def test_a_match_without_a_rating_takes_the_players_present_one(
    monkeypatch, tmp_path: Path, in_match, profile, rating
) -> None:
    world = World(monkeypatch)
    world.rating, world.profile = in_match, profile
    match = picker.Picker(tmp_path, lambda: (), random.Random(1)).pick(VERSION)
    assert match.target.rating == rating


def test_a_slow_answer_about_the_rating_does_not_hold_the_match_back(
    monkeypatch, tmp_path: Path
) -> None:
    world = World(monkeypatch)
    world.rating = None
    answered = threading.Event()

    def page(url: str, strict: bool = False) -> object:
        if "/players/" in url:
            answered.wait(30)
        return world.page(url, strict)

    monkeypatch.setattr(aoe4world, "_get_json", page)
    monkeypatch.setattr(picker, "_RATING_WAIT", 0.05)
    match = picker.Picker(tmp_path, lambda: (), random.Random(1)).pick(VERSION)
    assert not answered.is_set()
    answered.set()
    assert match.path.is_file()
    assert match.target.rating is None


def test_target_is_the_first_player_in_the_replay_not_in_the_listing(
    monkeypatch, tmp_path: Path
) -> None:
    world = World(monkeypatch)
    world.replay = make([entry(*TWO), entry(*ONE)], [tick(8)])
    match = picker.Picker(tmp_path, lambda: (), random.Random(1)).pick(VERSION)
    assert match.target.name == TWO[0]
    assert match.target.mmr == match.opponent.mmr + 10


def test_every_level_comes_up_about_equally_often(monkeypatch, tmp_path: Path) -> None:
    world = World(monkeypatch)
    seen: list[int] = []
    chosen = picker.Picker(tmp_path, lambda: seen, random.Random(5))
    levels = []
    for _ in range(300):
        match = chosen.pick(VERSION)
        match.path.unlink()
        seen.append(match.game_id)
        levels.append(match.target.mmr)
    thirds = [sum(low <= level < low + 734 for level in levels) for low in (200, 934, 1668)]
    assert min(thirds) > 70
    assert min(levels) >= picker.MIN_MMR
    assert max(levels) > 2300
    assert len(set(seen)) == len(seen)
    assert world.requests < 300  # what was learned is used again


def test_a_ladder_shorter_than_expected_is_no_problem(monkeypatch, tmp_path: Path) -> None:
    World(monkeypatch)
    chosen = picker.Picker(tmp_path, lambda: (), random.Random(6))
    assert chosen._pages > PAGES
    assert chosen._player_near(1.0, set()) is not None
    assert chosen._pages == PAGES


def test_a_match_without_a_replay_is_skipped_for_good(monkeypatch, tmp_path: Path) -> None:
    world = World(monkeypatch)
    chosen = picker.Picker(tmp_path, lambda: (), random.Random(2))
    world.missing = {id_ for id_ in range(100_000) if id_ % 2}
    for _ in range(20):
        chosen.pick(VERSION)
    gone = [id_ for id_ in world.downloads if id_ in world.missing]
    assert gone
    assert len(gone) == len(set(gone))


def test_a_replay_that_cannot_be_hidden_is_never_handed_out(monkeypatch, tmp_path: Path) -> None:
    world = World(monkeypatch)
    world.replay = make([entry(*ONE)], [tick(8)])
    with pytest.raises(picker.NoMatchError):
        picker.Picker(tmp_path, lambda: (), random.Random(3)).pick(VERSION)
    assert list(tmp_path.iterdir()) == []


def test_another_versions_replay_is_never_handed_out(monkeypatch, tmp_path: Path) -> None:
    World(monkeypatch)
    monkeypatch.setattr(replay, "read_version", lambda _path: VERSION - 1)
    with pytest.raises(picker.NoMatchError):
        picker.Picker(tmp_path, lambda: (), random.Random(3)).pick(VERSION)


def test_the_search_gives_up_after_a_bounded_number_of_requests(
    monkeypatch, tmp_path: Path
) -> None:
    world = World(monkeypatch)
    world.patch = VERSION - 1
    with pytest.raises(picker.NoMatchError):
        picker.Picker(tmp_path, lambda: (), random.Random(4)).pick(VERSION)
    assert world.requests <= picker._LEVELS * picker._PLAYERS_PER_LEVEL * 2
    assert world.downloads == []


def test_a_cancelled_search_stops(monkeypatch, tmp_path: Path) -> None:
    world = World(monkeypatch)
    with pytest.raises(picker.Cancelled):
        picker.Picker(tmp_path, lambda: (), random.Random(4)).pick(VERSION, lambda: True)
    assert world.requests == 0
