"""The rules of a game: its matches, the points, and what is remembered."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

from .picker import Match

log = logging.getLogger(__name__)

MATCHES = 3
MAX_POINTS = 5000
_FULL_WITHIN = 25    # MMR: this close counts as spot on
_COST_PER_MMR = 10  # nothing is left from 500 MMR on
GUESS_RANGE = (0, 4000)
_REMEMBERED = 500   # matches that won't come up again

# What a match is doing.
WAITING = "waiting"      # its turn hasn't come
SEARCHING = "searching"  # being picked and downloaded
READY = "ready"          # can be watched and guessed
FAILED = "failed"        # none could be found
GUESSED = "guessed"


def points(guess: int, mmr: int) -> int:
    """How much a guess is worth: every MMR it is off costs the same, except
    that a guess close enough gets everything."""
    distance = abs(guess - mmr)
    if distance <= _FULL_WITHIN:
        return MAX_POINTS
    return max(0, MAX_POINTS - _COST_PER_MMR * distance)


# The rating each league and division starts at, as aoe4world places players.
_RANKS = (
    (1600, "conqueror_3"), (1500, "conqueror_2"), (1400, "conqueror_1"),
    (1350, "diamond_3"), (1300, "diamond_2"), (1200, "diamond_1"),
    (1150, "platinum_3"), (1100, "platinum_2"), (1000, "platinum_1"),
    (900, "gold_3"), (800, "gold_2"), (700, "gold_1"),
    (650, "silver_3"), (600, "silver_2"), (500, "silver_1"),
    (450, "bronze_3"), (400, "bronze_2"), (0, "bronze_1"),
)


def rank_level(rating: int | None) -> str | None:
    """The league a ladder rating belongs to, such as ``gold_2``."""
    if rating is None:
        return None
    return next((name for start, name in _RANKS if rating >= start), None)


def score_rank(score: int) -> str:
    """The league a finished game earns: all of them share the points evenly."""
    ranks = [name for _, name in reversed(_RANKS)]
    step = score * len(ranks) // (MATCHES * MAX_POINTS)
    return ranks[min(max(step, 0), len(ranks) - 1)]


def parse_guess(text: str) -> int | None:
    """The MMR typed by the user, or None when it isn't one."""
    text = text.strip()
    if not (text.isascii() and text.isdigit()) or len(text) > 4:
        return None
    value = int(text)
    return value if GUESS_RANGE[0] <= value <= GUESS_RANGE[1] else None


@dataclass
class Round:
    number: int
    state: str = WAITING
    match: Match | None = None
    launched: bool = False  # the game was opened with it, even if it never got to the match
    watched: bool = False
    guess: int | None = None

    @property
    def points(self) -> int:
        if self.guess is None or self.match is None:
            return 0
        return points(self.guess, self.match.target.mmr)

    @property
    def distance(self) -> int:
        """How far off the guess was, signed: positive when it was too high."""
        return self.guess - self.match.target.mmr


@dataclass
class Game:
    rounds: list[Round] = field(
        default_factory=lambda: [Round(number) for number in range(1, MATCHES + 1)]
    )

    @property
    def current(self) -> Round | None:
        """The match to guess now, or None when all of them are."""
        return next((r for r in self.rounds if r.state != GUESSED), None)

    @property
    def finished(self) -> bool:
        return self.current is None

    @property
    def score(self) -> int:
        return sum(r.points for r in self.rounds)

    @property
    def perfect(self) -> bool:
        """Every match was worth all of its points."""
        return self.score == MATCHES * MAX_POINTS


class Record:
    """Past results and the matches already shown, kept in one small file."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self.games = 0
        self.best = 0
        self.seen: list[int] = []
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        self.games = _count(data.get("games"))
        self.best = _count(data.get("best"))
        seen = data.get("seen")
        if isinstance(seen, list):
            self.seen = [i for i in seen if isinstance(i, int)][-_REMEMBERED:]

    def saw(self, game_id: int) -> None:
        if game_id not in self.seen:
            self.seen = [*self.seen, game_id][-_REMEMBERED:]
            self._save()

    def finished(self, score: int) -> bool:
        """Count a finished game. True when it is a new best score."""
        better = score > self.best
        self.games += 1
        self.best = max(self.best, score)
        self._save()
        return better

    def _save(self) -> None:
        data = {"games": self.games, "best": self.best, "seen": self.seen}
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(json.dumps(data), encoding="utf-8")
        except OSError:
            log.warning("Could not save the guessing game's results", exc_info=True)


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0
