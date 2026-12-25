"""Find a random ranked 1v1 at a random level and get it ready to watch.

A level is drawn first, evenly over the whole range, so a 500 comes up as often
as a 1500. aoe4world lists players by ladder points, not MMR, and the two only
loosely agree; so the search starts on the ladder page where that MMR is usual,
looks at a random player's recent games there, and moves up or down by how far
those games were off.

Only matches played on the installed game version are taken: the replay has to
start at once, without a build download.
"""

from __future__ import annotations

import contextlib
import logging
import random
import statistics
import threading
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from .. import aoe4world, replay, replaymods
from . import anonymize

log = logging.getLogger(__name__)

MIN_MMR = 200
#: The level is drawn up to here, about where the ladder's best stand. It is not
#: a limit on the match: at the top anyone stronger is welcome too.
TOP_LEVEL = 2400
_MAX_GAP = 150          # MMR between the two players
_MAX_GAP_TOP = 250      # the best rarely meet someone that close
_TOP_FROM = 1900
_MIN_SECONDS = 300      # a shorter match shows nothing to judge a player by
_NEAR = 100             # MMR between the drawn level and the match
_PLAYERS_PER_LEVEL = 8
_LEVELS = 3
_DOWNLOADS_PER_PLAYER = 2

_RATING_WAIT = 5.0      # s; the match is not held back for a badge any longer

_LADDER = "rm_solo"
_DEFAULT_PAGES = 380    # until the first answer says how many there are
# Usual MMR along the ladder, from its first page (0) to its last (1).
_CURVE = (
    (0.0, 2250), (0.005, 1900), (0.015, 1650), (0.04, 1500), (0.08, 1360),
    (0.15, 1230), (0.25, 1110), (0.37, 1040), (0.5, 960), (0.62, 870),
    (0.74, 780), (0.84, 650), (0.92, 540), (0.97, 420), (1.0, 270),
)


class NoMatchError(Exception):
    """Nothing suitable turned up; the message is for the user."""


class Cancelled(Exception):
    """The game this match was for is over."""


@dataclass(frozen=True)
class Side:
    profile_id: int
    name: str
    mmr: int
    rating: int | None
    civilization: str  # the short code the match lists use; "" when unknown


@dataclass(frozen=True)
class Match:
    game_id: int
    path: Path       # the copy with hidden players
    target: Side     # whose MMR is guessed; the replay opens on this player
    opponent: Side
    map: str | None
    duration: int | None


@dataclass(frozen=True)
class _Candidate:
    game: dict
    sides: tuple[Side, Side]

    @property
    def level(self) -> int:
        # aoe4world lists the players in the replay's order nearly always, and
        # the first one in the replay becomes Target.
        return self.sides[0].mmr


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _sides(game: dict) -> tuple[Side, Side] | None:
    """Both players of a 1v1, or None when anything needed is missing."""
    teams = game.get("teams")
    if not isinstance(teams, list) or len(teams) != 2:
        return None
    sides = []
    for team in teams:
        if not isinstance(team, list) or len(team) != 1:
            return None
        player = aoe4world._slot_player(team[0])
        if player is None:
            return None
        profile, mmr = _whole(player.get("profile_id")), _whole(player.get("mmr"))
        if profile is None or mmr is None:
            return None
        sides.append(Side(
            profile, str(player.get("name") or "?"), mmr, _whole(player.get("rating")),
            aoe4world._civ_abbrev(player.get("civilization")),
        ))
    return sides[0], sides[1]


def suitable(game: dict, version: int) -> tuple[Side, Side] | None:
    """The two players when the match can be used in the game, else None."""
    if game.get("patch") != version or game.get("ongoing"):
        return None
    if (_whole(game.get("duration")) or 0) < _MIN_SECONDS:
        return None
    if _whole(game.get("game_id")) is None:
        return None
    sides = _sides(game)
    if sides is None:
        return None
    strongest = max(side.mmr for side in sides)
    weakest = min(side.mmr for side in sides)
    allowed = _MAX_GAP_TOP if strongest >= _TOP_FROM else _MAX_GAP
    return sides if weakest >= MIN_MMR and strongest - weakest <= allowed else None


def _rating_now(profile_id: int) -> int | None:
    """The player's ladder rating today. Matches from before their placement in
    the season come without one. None while they still have no league, or when
    the answer takes too long."""
    answer: list[object] = []
    asking = threading.Thread(
        target=lambda: answer.append(
            aoe4world._get_json(f"{aoe4world._API}/players/{profile_id}")
        ),
        name="guess-rating", daemon=True,
    )
    asking.start()
    asking.join(_RATING_WAIT)
    data = answer[0] if answer else None
    modes = data.get("modes") if isinstance(data, dict) else None
    solo = modes.get(_LADDER) if isinstance(modes, dict) else None
    return _whole(solo.get("rating")) if isinstance(solo, dict) else None


def tolerance(level: float) -> float:
    """How far a match may be from the drawn level. Wider at the very top, where
    only a handful of players are."""
    return _NEAR + max(0.0, level - _TOP_FROM) * 0.3


def ladder_position(mmr: float) -> float:
    """Where on the ladder (0 first, 1 last) players of this MMR usually are."""
    if mmr >= _CURVE[0][1]:
        return 0.0
    for (upper, strong), (lower, weak) in zip(_CURVE, _CURVE[1:], strict=False):
        if mmr >= weak:
            return upper + (strong - mmr) / (strong - weak) * (lower - upper)
    return 1.0


class Picker:
    """Picks matches for one launcher session; what it learns is reused."""

    def __init__(
        self, folder: Path, seen: Callable[[], Iterable[int]], rng: random.Random | None = None
    ) -> None:
        self._folder = Path(folder)
        self._seen = seen
        self._rng = rng or random.Random()  # noqa: S311 - a game, not security
        self._pages = _DEFAULT_PAGES
        self._ladder: dict[int, list[int]] = {}       # page -> profile ids
        self._games: dict[int, list[dict]] = {}       # profile id -> recent games
        self._unusable: set[int] = set()              # match ids without a usable replay
        self._last_players: list[int] = []            # nobody comes up twice in a row

    def pick(self, version: int, cancelled: Callable[[], bool] = lambda: False) -> Match:
        """A match on game ``version``, downloaded and with its players hidden.

        Raises :class:`NoMatchError` when none turns up, ``Aoe4WorldError`` or
        ``RuntimeError`` when a service doesn't answer.
        """
        for _ in range(_LEVELS):
            level = self._rng.uniform(MIN_MMR, TOP_LEVEL)
            match = self._pick_at(level, version, cancelled)
            if match is not None:
                return match
        raise NoMatchError(
            "Couldn't find a match played on your game's version. Right after a game "
            "update there are few of them: try again later. If your game is not up to "
            "date, update it first."
        )

    def _pick_at(
        self, level: float, version: int, cancelled: Callable[[], bool]
    ) -> Match | None:
        position = ladder_position(level)
        asked: set[int] = set()
        heading, push = 0, 1.0
        for _ in range(_PLAYERS_PER_LEVEL):
            if cancelled():
                raise Cancelled
            player = self._player_near(position, asked)
            if player is None:
                return None
            asked.add(player)
            candidates = self._candidates(player, version)
            near = [c for c in candidates if abs(c.level - level) <= tolerance(level)]
            self._rng.shuffle(near)
            for candidate in near[:_DOWNLOADS_PER_PLAYER]:
                if cancelled():
                    raise Cancelled
                match = self._prepare(candidate, version)
                if match is not None:
                    self._last_players = [
                        *self._last_players, match.target.profile_id, match.opponent.profile_id
                    ][-12:]
                    return match
            if candidates and not near:
                usual = statistics.median(c.level for c in candidates)
                # Too strong here: go down the ladder. The step is what usually
                # separates the two levels, and doubles while the same way keeps
                # falling short: early in a season points say little about MMR.
                way = 1 if usual > level else -1
                push = push * 2 if way == heading else 1.0
                heading = way
                step = abs(ladder_position(level) - ladder_position(usual))
                step = max(step, 1 / max(1, self._pages - 1)) * push
                position = min(1.0, max(0.0, position + way * step))
        return None

    def _player_near(self, position: float, asked: set[int]) -> int | None:
        page = 1 + round(position * (self._pages - 1))
        if not self._ladder_page(page):
            # Early in a season the ladder is much shorter; the answer said so.
            page = 1 + round(position * (self._pages - 1))
        # The first and last pages run out of new players; their neighbours don't.
        for step in (0, 1, -1, 2, -2):
            number = page + step
            if not 1 <= number <= self._pages:
                continue
            players = [
                p for p in self._ladder_page(number)
                if p not in asked and p not in self._last_players
            ]
            if players:
                return self._rng.choice(players)
        return None

    def _ladder_page(self, number: int) -> list[int]:
        if number not in self._ladder:
            data = aoe4world._get_json(
                f"{aoe4world._API}/leaderboards/{_LADDER}?page={number}", strict=True
            )
            if not isinstance(data, dict):
                return []
            total, size = _whole(data.get("total_count")), _whole(data.get("per_page"))
            if total and size:
                self._pages = max(1, -(-total // size))
            self._ladder[number] = [
                p["profile_id"] for p in aoe4world._players_of(data)
                if _whole(p.get("profile_id")) is not None
            ]
        return self._ladder[number]

    def _candidates(self, player: int, version: int) -> list[_Candidate]:
        if player not in self._games:
            games, _ = aoe4world.player_games(player, leaderboard=_LADDER)
            self._games[player] = [g for g in games if isinstance(g, dict)]
        gone = self._unusable.union(self._seen())
        found = []
        for game in self._games[player]:
            sides = suitable(game, version)
            if sides is not None and game["game_id"] not in gone:
                found.append(_Candidate(game, sides))
        return found

    def _prepare(self, candidate: _Candidate, version: int) -> Match | None:
        """Download the replay and hide its players; None when it can't be used."""
        game_id = candidate.game["game_id"]
        self._folder.mkdir(parents=True, exist_ok=True)
        original = self._folder / f"{uuid.uuid4().hex}.download"
        try:
            if not aoe4world.download_replay(
                game_id, [side.profile_id for side in candidate.sides], original
            ):
                log.info("Match %s has no replay; trying another", game_id)
                self._unusable.add(game_id)
                return None
            try:
                if replay.read_version(original) != version:
                    raise anonymize.AnonymizeError("recorded on another game version")
                if replaymods.required_mods(original):
                    raise anonymize.AnonymizeError("it needs mods")
                copy, players = anonymize.anonymize(replay._read_replay_bytes(original))
                by_id = {side.profile_id: side for side in candidate.sides}
                target, opponent = (by_id.get(p.profile_id) for p in players)
                if target is None or opponent is None:
                    raise anonymize.AnonymizeError("its players are not the ones listed")
            except (anonymize.AnonymizeError, OSError, ValueError, EOFError) as exc:
                log.info("Match %s can't be used (%s); trying another", game_id, exc)
                self._unusable.add(game_id)
                return None
        finally:
            with contextlib.suppress(OSError):
                original.unlink(missing_ok=True)
        if target.rating is None:
            target = replace(target, rating=_rating_now(target.profile_id))
        path = self._folder / f"match-{uuid.uuid4().hex[:8]}.rec"
        path.write_bytes(copy)
        return Match(
            game_id, path, target, opponent,
            candidate.game.get("map"), _whole(candidate.game.get("duration")),
        )
