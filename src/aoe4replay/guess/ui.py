"""The Guess the Elo tab: three matches, one guess each.

It is built from the panel's own pieces: the search bar's entry and buttons,
the match lists' rows and column header, the toolbar counter for progress and
the usual Play flow for watching.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import threading
import tkinter as tk
from typing import TYPE_CHECKING

import customtkinter as ctk

from .. import gamelog, launch, service
from .. import ui_theme as theme
from . import TAB_NAME, freecamera, game, picker

if TYPE_CHECKING:
    from ..panel import Panel, VirtualListCanvas

_log = logging.getLogger(__name__)

RECORD_FILE = "guess-the-elo.json"
FOLDER = "guess-the-elo"
ROW_HEIGHT = 78
_ACTION_WIDTH = 168
# The share of the row left of ACTION that each column takes.
_COLUMNS = (
    ("MATCH", 0.10), ("PLAYERS", 0.46), ("YOUR GUESS", 0.12), ("MMR", 0.10),
    ("OFF BY", 0.10), ("POINTS", 0.12),
)
_INTRO = (
    f"Watch {game.MATCHES} ranked 1v1 matches between hidden players, one after another.\n"
    "Guess the MMR of the player called Target. The closer you are, the more points you get.\n"
    "You can guess at any time, without watching to the end."
)
# Short: it shares the bar with the entry and the buttons.
_CAMERA_REMINDER = "! Turn Free Camera off in the game (top right)"


def column_bounds(width: int) -> list[tuple[float, float]]:
    """Left and right edge of every column, ACTION last, for a row this wide."""
    left, right = 9.0, max(10.0, width - 14.0 - _ACTION_WIDTH)
    bounds = []
    position = left
    for _, share in _COLUMNS:
        end = position + (right - left) * share
        bounds.append((position, end))
        position = end
    bounds.append((position, position + _ACTION_WIDTH))
    return bounds


def off_by(distance: int) -> str:
    return f"{distance:+,}" if distance else "0"


class GuessTab:
    def __init__(self, panel: Panel, parent: ctk.CTkFrame) -> None:
        from ..panel import SwitchingLabel, VirtualListCanvas

        self.panel = panel
        self.game: game.Game | None = None
        self._token = 0  # bumped per game: answers for an older one are dropped
        self._closer: freecamera.FreeCameraCloser | None = None
        data = panel.cfg.project_root / "data"
        self._folder = data / FOLDER
        # Matches prepared for a game that was never finished.
        shutil.rmtree(self._folder, ignore_errors=True)
        self.record = game.Record(data / RECORD_FILE)
        self.picker = picker.Picker(self._folder, lambda: self.record.seen)

        self.search_bar = ctk.CTkFrame(parent, height=90, **theme.panel_style(strong=True))
        bar = self.search_bar
        bar.pack(fill="x", padx=38, pady=(7, 7))
        bar.pack_propagate(False)
        panel._texture_frame(bar)
        self.entry = panel._entry(bar, "MMR guess", 240)
        self.entry.pack(side="left", padx=(23, 0), pady=19)
        self.entry.bind("<Return>", lambda _e: self.guess())
        self.guess_btn = panel._accent_button(bar, "Guess", 138, self.guess)
        self.guess_btn.pack(side="left", padx=0, pady=19)
        self.new_btn = panel._accent_button(bar, "New game", 138, self.new_game)
        self.new_btn.pack(side="left", padx=(12, 0), pady=19)
        for control in (self.entry, self.guess_btn, self.new_btn):
            control.configure(height=48, corner_radius=0)

        # The toolbar counter: progress and the score, drawn like every other tab's.
        self.status = SwitchingLabel(
            panel.notification_count_slot,
            on_text_change=panel._profile_status_changed,
            text="",
            width=228,
            height=40,
            font=panel.font_bold,
            text_color=theme.GOLD_BRIGHT,
            fg_color="transparent",
            corner_radius=0,
            anchor="e",
            justify="center",
            wraplength=218,
        )

        shell = ctk.CTkFrame(parent, **theme.panel_style(strong=True))
        shell.pack(fill="both", expand=True, padx=24, pady=(0, 9))
        panel._texture_frame(shell)
        panel._section_bar(shell, "swords", TAB_NAME)
        self.header = tk.Canvas(
            shell, height=34, bg=theme.BG_RAISED, bd=0, highlightthickness=0, relief=tk.FLAT
        )
        self.header.pack(fill="x", padx=14, pady=(3, 0))
        self.header.bind("<Configure>", lambda _e: self._draw_header())
        self.rows = VirtualListCanvas(shell, panel, self._draw_row, row_height=ROW_HEIGHT)
        self.rows.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        self.rows.canvas.bind("<Configure>", self._fit_scrollbar, add="+")
        panel._set_scrollbar_visible(self.rows, False)
        theme.add_corner_ornaments(shell, bg=theme.PANEL_ALT)
        self.rule = theme.PanelBottomRule(parent, bg=theme.PANEL_ALT)
        self.rule.place(x=38, y=89, relwidth=1, width=-76, height=14)
        self._show()

    # ---- the game ---------------------------------------------------------

    def new_game(self) -> None:
        panel = self.panel
        if panel._playing:
            return
        underway = (
            self.game is not None
            and not self.game.finished
            and any(r.watched for r in self.game.rounds)
        )
        if underway and not panel._confirm(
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
            self.panel._info(TAB_NAME, "Press Play and watch the match first.")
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
        _log.info("Guessing game finished: %d points%s", score, ", a new best" if best else "")
        self._show()
        result = f"Final score: {score:,} of {game.MATCHES * game.MAX_POINTS:,}"
        if best and not first:
            result += "\n\nThat is your new best score!"
        elif not best:
            result += f"\n\nYour best score is {self.record.best:,}."
        if not self.panel._playing:  # else once the replay is over
            self._drop_files()
        self.panel._info("Game over", result)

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
        )
        panel._play(path)
        if not panel._playing:
            return  # refused, and the panel has said why
        current.watched = True
        self.record.saw(current.match.game_id)
        self._closer = closer
        closer.start()
        self._show()

    def playback_finished(self) -> None:
        """The panel's replay is over, whoever started it."""
        if self._closer is not None:
            self._closer.stop()
            self._closer = None
        if self.game is not None and self.game.finished:
            self._drop_files()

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
        current.state = game.SEARCHING
        current.match = None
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
        for old in self.game.rounds if self.game is not None else ():
            if old.match is not None:
                self._remove(old.match)

    # ---- drawing ----------------------------------------------------------

    def refresh(self) -> None:
        """Redraw after the panel locked or freed the Play buttons."""
        self.new_btn.configure(state="disabled" if self.panel._playing else "normal")
        self.rows._clear_hover()
        self.rows.refresh(immediate=True)

    def _show(self) -> None:
        """Bring the rows, the buttons and the counter in line with the game."""
        current = self.game.current if self.game is not None else None
        ready = current is not None and current.state == game.READY and current.watched
        self.guess_btn.configure(state="normal" if ready else "disabled")
        rounds = self.game.rounds if self.game is not None else []
        items = [{"_canvas_key": ("guess", r.number), "round": r} for r in rounds]
        self.rows.set_items([*items, {"_canvas_key": ("guess", "foot")}])
        self._fit_scrollbar()
        # Only a change is written: a new text takes over the shared notice line.
        text = self._status_text(current)
        if str(self.status.cget("text")) != text:
            self.status.configure(text=text)

    def _status_text(self, current: game.Round | None) -> str:
        if self.game is None:
            return ""
        if current is not None and current.state == game.SEARCHING:
            return f"Finding match {current.number}…"
        return f"{self.game.score:,} points"

    def _foot_lines(self) -> list[str]:
        played = ""
        if self.record.games:
            plural = "" if self.record.games == 1 else "s"
            played = (
                f"Best score {self.record.best:,}  •  {self.record.games:,} game{plural} finished"
            )
        if self.game is None:
            return [*_INTRO.split("\n"), *([played] if played else [])]
        most = game.MATCHES * game.MAX_POINTS
        if self.game.finished:
            return [f"Final score {self.game.score:,} of {most:,}", played]
        return [f"Score so far {self.game.score:,} of {most:,}", *([played] if played else [])]

    def _fit_scrollbar(self, _event: tk.Event | None = None) -> None:
        tall = len(self.rows.items) * ROW_HEIGHT > self.rows.canvas.winfo_height() > 1
        if tall != self.rows._scrollbar_requested:
            self.panel._set_scrollbar_visible(self.rows, tall)

    def _draw_header(self) -> None:
        canvas = self.header
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        canvas.delete("all")
        texture = self.panel._canvas_photo("theme/surface-raised.png")
        if texture is not None:
            for x in range(0, width, max(1, texture.width())):
                canvas.create_image(x, 0, anchor="nw", image=texture)
        names = [name for name, _ in _COLUMNS] + ["ACTION"]
        for index, (name, (left, right)) in enumerate(
            zip(names, column_bounds(width), strict=True)
        ):
            beside = index == 1
            canvas.create_text(
                left + 6 if beside else (left + right) / 2,
                height / 2 + 1,
                anchor="w" if beside else "center",
                text=name,
                fill=theme.TEXT_SOFT,
                font=self.panel._canvas_font(14, weight="bold"),
            )

    def _draw_row(
        self, surface: VirtualListCanvas, item: dict, row_y: float, row_height: int,
        width: int, _index: int,
    ) -> None:
        shown: game.Round | None = item.get("round")
        if shown is None:
            self._draw_foot(surface, row_y, width)
            return
        panel, canvas = self.panel, surface.canvas
        _, top, _, bottom = panel._canvas_row_background(
            surface, row_y, row_height, width, left=9, right=14
        )
        middle = (top + bottom) / 2
        bounds = column_bounds(width)

        def cell(column: int, text: str, colour: str = theme.TEXT) -> None:
            left, right = bounds[column]
            canvas.create_text(
                (left + right) / 2, middle, text=text, fill=colour,
                font=panel.font_bold, tags="list_dynamic",
            )

        cell(0, str(shown.number), theme.GOLD_BRIGHT)
        left, right = bounds[1]
        if shown.state == game.GUESSED:
            self._draw_players(canvas, shown.match, left + 6, right - 10, top)
            cell(2, f"{shown.guess:,}")
            cell(3, f"{shown.match.target.mmr:,}", theme.GOLD_BRIGHT)
            cell(4, off_by(shown.distance))
            cell(5, f"{shown.points:,}", theme.GREEN if shown.points else theme.LOSS)
        else:
            canvas.create_text(
                left + 6, middle, anchor="w", text=self._row_text(shown),
                fill=theme.TEXT if shown.state == game.READY else theme.MUTED,
                font=panel.font_normal, width=max(40, right - left - 16), tags="list_dynamic",
            )
        self._draw_action(surface, shown, sum(bounds[-1]) / 2, middle + 1)

    def _row_text(self, shown: game.Round) -> str:
        ours = self.game is not None and shown is self.game.current
        if shown.state == game.SEARCHING and ours:
            return "Finding a match…"
        if shown.state == game.FAILED and ours:
            return "No match could be found. Press the arrow to try again."
        if shown.state == game.READY and ours:
            if shown.watched:
                return "Target  vs  Player.  Type Target's MMR above whenever you are ready."
            return "Target  vs  Player.  Press Play to watch."
        return "Up next"

    def _draw_players(
        self, canvas: tk.Canvas, match: picker.Match, left: float, right: float, top: float
    ) -> None:
        """Who was behind Target and Player, shown once the guess is in."""
        from ..panel import CIV_FLAG_SIZE, _fmt_duration

        panel = self.panel
        half = (right - left) / 2
        for index, side in enumerate((match.target, match.opponent)):
            x = left + index * half
            flag = panel._canvas_civ_photo(side.civilization)
            if flag is not None:
                canvas.create_image(x, top + 25, anchor="w", image=flag, tags="list_dynamic")
            x += CIV_FLAG_SIZE[0] + 8
            name, room = side.name, left + (index + 1) * half - x - 12
            font = panel._canvas_player_font(name)
            while len(name) > 1 and panel._canvas_text_width(name, font) > room:
                name = name[:-2].rstrip() + "…" if name.endswith("…") else name[:-1] + "…"
            canvas.create_text(
                x, top + 25, anchor="w", text=name, font=font, tags="list_dynamic",
                fill=theme.GOLD_BRIGHT if index == 0 else theme.TEXT,
            )
        facts = [
            f"Rating {match.target.rating:,}" if match.target.rating is not None else "",
            match.map or "",
            _fmt_duration(match.duration),
        ]
        canvas.create_text(
            left, top + 54, anchor="w", text="  •  ".join(f for f in facts if f),
            fill=theme.TEXT_SOFT, font=panel.font_meta, tags="list_dynamic",
        )

    def _draw_action(
        self, surface: VirtualListCanvas, shown: game.Round, x: float, y: float
    ) -> None:
        panel = self.panel
        ours = self.game is not None and shown is self.game.current
        if shown.state == game.FAILED and ours:
            key, face, size = ("again", shown.number), "theme/icon-refresh.png", (30, 30)
            locked, command = False, lambda: self._prepare(shown)
        elif self.game.finished:
            return  # the replays are deleted with the end of the game
        elif shown.state == game.GUESSED or (shown.state == game.READY and ours):
            key, face, size = ("play", shown.number), "theme/button-play-face.png", (144, 42)
            locked, command = panel._replay_actions_locked(), lambda: self.watch(shown)
        else:
            return
        if locked:
            image = panel._canvas_disabled_photo(face, size)
        elif surface.hover_key == key:
            image = panel._canvas_hover_photo(face, size)
        else:
            image = panel._canvas_photo(face, size)
        if image is not None:
            surface.canvas.create_image(x, y, image=image, tags="list_dynamic")
        if not locked:
            half_width, half_height = size[0] / 2 + 2, size[1] / 2 + 2
            surface.add_hitbox(
                (x - half_width, y - half_height, x + half_width, y + half_height),
                command, key=key, redraw_on_hover=True,
            )

    def _draw_foot(self, surface: VirtualListCanvas, row_y: float, width: int) -> None:
        """Under the matches: the score, or how to play before the first game."""
        finished = self.game is not None and self.game.finished
        y = row_y + 22
        for index, line in enumerate(self._foot_lines()):
            leading = index == 0 and self.game is not None
            surface.canvas.create_text(
                width / 2, y, text=line, tags="list_dynamic", justify="center",
                fill=theme.GOLD_BRIGHT if leading and finished
                else theme.TEXT if leading else theme.TEXT_SOFT,
                font=self.panel.font_bold if leading else self.panel.font_normal,
            )
            y += 26
