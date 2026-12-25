"""The Guess the Elo tab: three matches, one guess each.

This is the game itself: getting the matches, watching them through the usual
Play flow and taking the guesses. ``board`` draws it.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
from typing import TYPE_CHECKING

import customtkinter as ctk

from .. import gamelog, launch, service
from .. import ui_theme as theme
from . import TAB_NAME, freecamera, game, picker
from .board import Board

if TYPE_CHECKING:
    from ..panel import Panel

_log = logging.getLogger(__name__)

RECORD_FILE = "guess-the-elo.json"
FOLDER = "guess-the-elo"
# Short: it shares the strip with the title.
_CAMERA_REMINDER = "! Turn Free Camera off in the game (top right)"


class GuessTab:
    def __init__(self, panel: Panel, parent: ctk.CTkFrame) -> None:
        self.panel = panel
        self.game: game.Game | None = None
        self.new_best = False  # the finished game beat an earlier best score
        self._token = 0  # bumped per game: answers for an older one are dropped
        self._closer: freecamera.FreeCameraCloser | None = None
        self.opening: game.Round | None = None  # launched, but not on the screen yet
        data = panel.cfg.project_root / "data"
        self._folder = data / FOLDER
        # Matches prepared for a game that was never finished.
        shutil.rmtree(self._folder, ignore_errors=True)
        self.record = game.Record(data / RECORD_FILE)
        self.picker = picker.Picker(self._folder, lambda: self.record.seen)

        self.board = Board(self, parent)
        self.entry = self.board.entry
        self.search_bar = self.board.strip  # where the panel writes its notices

    @property
    def guessing(self) -> bool:
        """A game is on, so a number can be entered."""
        return self.game is not None and not self.game.finished

    @property
    def can_guess(self) -> bool:
        current = self.game.current if self.game is not None else None
        return current is not None and current.state == game.READY and current.watched

    @property
    def can_start(self) -> bool:
        """A new game would differ from this one: until a match was opened it
        would only throw away hidden matches and download others. One that never
        starts in the game must not hold the player here."""
        return not self.panel._playing and (
            self.game is None or any(r.launched for r in self.game.rounds)
        )

    # ---- the game ---------------------------------------------------------

    def new_game(self) -> None:
        panel = self.panel
        if not self.can_start:
            return
        if self.guessing and not panel._confirm(
            "New game", "Leave this game and start a new one? Its score won't count.",
            ok="New game",
        ):
            return
        if not panel._ensure_game_install():
            return
        self._drop_files()
        self._token += 1
        self.game = game.Game()
        _log.info("Guessing game started")
        self.entry.delete(0, "end")
        self._prepare(self.game.rounds[0])

    def guess(self) -> None:
        current = self.game.current if self.game is not None else None
        if current is None:
            self.panel._info(TAB_NAME, "Press New game first.")
            return
        if current.state != game.READY:
            self.panel._info(TAB_NAME, "The match is not ready yet.")
            return
        if not current.watched:
            self.panel._info(TAB_NAME, "You can guess once the match has started in the game.")
            return
        value = game.parse_guess(self.entry.get())
        if value is None:
            low, high = game.GUESS_RANGE
            self.panel._info("Invalid", f"Enter a whole number from {low} to {high}.")
            return
        current.guess = value
        current.state = game.GUESSED
        _log.info("Match %d guessed: %d points", current.number, current.points)
        self.entry.delete(0, "end")
        if self.game.finished:
            self._finish()
            return
        following = self.game.current
        if following.state in (game.WAITING, game.FAILED):
            self._prepare(following)
        self._show()

    def _finish(self) -> None:
        score = self.game.score
        first = self.record.games == 0
        best = self.record.finished(score)
        self.new_best = best and not first
        _log.info("Guessing game finished: %d points%s", score, ", a new best" if best else "")
        self._show()

    def watch(self, current: game.Round) -> None:
        panel = self.panel
        if panel._replay_actions_locked() or current.match is None:
            return
        path = current.match.path
        try:
            playable = service._is_current_build(panel.cfg, path)
        except (OSError, ValueError):
            playable = False
        if not playable:
            # The game was updated since, or the file is gone.
            _log.info("Match %d no longer plays on the installed game", current.number)
            if current.state == game.GUESSED:
                panel._info("Can't be played", "This match no longer plays on your game's version.")
                return
            panel._info(
                "Match replaced",
                "This match no longer plays on your game's version, so another one is "
                "being picked.",
            )
            self._prepare(current)
            return
        # Made before the launch, so the log's earlier content is behind it.
        closer = freecamera.FreeCameraCloser(
            panel.cfg.documents / gamelog.LOG_NAME,
            lambda result: panel.after(0, self._camera_done, result),
            lambda: panel.after(0, self._match_started, current),
        )
        panel._play(path)
        if not panel._playing:
            return  # refused, and the panel has said why
        current.launched = True
        if not current.watched:
            self.opening = current
        self._closer = closer
        closer.start()
        self._show()

    def _match_started(self, current: game.Round) -> None:
        """The match is on the screen: from now on it can be guessed."""
        if self.opening is not current:
            return  # seen before, or its replay is over already
        self.opening = None
        current.watched = True
        self.record.saw(current.match.game_id)
        _log.info("Match %d started in the game", current.number)
        self._show()

    def playback_finished(self) -> None:
        """The panel's replay is over, whoever started it."""
        if self._closer is not None:
            self._closer.stop()
            self._closer = None
        if self.opening is not None:
            _log.info("Match %d never started in the game", self.opening.number)
            self.opening = None
            self._show()

    def close(self) -> None:
        """The launcher is closing: leave no replay behind."""
        self._token += 1
        shutil.rmtree(self._folder, ignore_errors=True)

    def _camera_done(self, result: str) -> None:
        if result in (freecamera.NOT_FOUND, freecamera.STILL_ON) and self.panel._playing:
            self.panel.notify.configure(text=_CAMERA_REMINDER, text_color=theme.LOSS)

    # ---- getting matches --------------------------------------------------

    def _prepare(self, current: game.Round) -> None:
        """Pick and download this match in the background."""
        if current.match is not None:  # it no longer plays
            self._remove(current.match)
        current.state = game.SEARCHING
        current.match = None
        current.launched = current.watched = False
        token = self._token
        self._show()

        def worker() -> None:
            match, error = None, ""
            try:
                version = launch.installed_game_version(self.panel.cfg)
                if version is None:
                    error = "Couldn't read your game's version."
                else:
                    match = self.picker.pick(version, lambda: token != self._token)
            except picker.Cancelled:
                return
            except picker.NoMatchError as exc:
                error = str(exc)
            except Exception as exc:  # noqa: BLE001 - report instead of wedging the tab
                _log.warning("Could not get a match to guess", exc_info=True)
                error = self.panel._api_error_text(exc)
            self.panel.after(0, lambda: self._prepared(token, current, match, error))

        threading.Thread(target=worker, name="guess-picker", daemon=True).start()

    def _prepared(
        self, token: int, current: game.Round, match: picker.Match | None, error: str
    ) -> None:
        if token != self._token:
            if match is not None:
                self._remove(match)
            return
        current.match = match
        current.state = game.READY if match is not None else game.FAILED
        self._show()
        if match is None:
            _log.info("Match %d could not be found", current.number)
            # One prepared ahead stays quiet: it is tried again when its turn comes.
            if current is self.game.current:
                self.panel._error(TAB_NAME, error)
            return
        _log.info("Match %d is ready", current.number)
        following = next((r for r in self.game.rounds if r.state == game.WAITING), None)
        if following is not None:
            self._prepare(following)

    @staticmethod
    def _remove(match: picker.Match) -> None:
        with contextlib.suppress(OSError):
            match.path.unlink(missing_ok=True)

    def _drop_files(self) -> None:
        """Delete this game's replays: they can be watched until the next one."""
        for old in self.game.rounds if self.game is not None else ():
            if old.match is not None:
                self._remove(old.match)

    # ---- drawing ----------------------------------------------------------

    def refresh(self) -> None:
        """Redraw after the panel locked or freed the Play buttons."""
        self.board.draw()

    def _show(self) -> None:
        """Bring the screen in line with the game."""
        self.board.draw()
