"""The 2026 Recap tab and the start-up notice that points to it.

The tab reuses the panel's own pieces: the profile search with its name
suggestions, the toolbar counter for progress, and the Download flow for the
Game of the Year's replay.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import subprocess
import threading
import zipfile
from datetime import datetime
from pathlib import Path
from tkinter import filedialog
from typing import TYPE_CHECKING

import customtkinter as ctk

from .. import aoe4world
from .. import ui_theme as theme
from . import END, TAB_NAME, YEAR, history, is_active, render, saved, stats, year_match

if TYPE_CHECKING:
    from PIL import Image

    from ..panel import Panel

_log = logging.getLogger(__name__)
SETTINGS_FILE = saved.NOTICE_FILE
POSTER = Path(__file__).with_name("assets") / "notice.webp"
_POSTER_WIDTH = 760
# The window's own close button dismisses it, so there is no Close here.
_NOTICE_CHOICES = [("Don't show again", "hide"), ("View my recap", True)]
# The tab's title in the season's colours: the other titles' metal finish,
# running from green at the top down to red.
FESTIVE_TOP = (88, 214, 104)
FESTIVE_BOTTOM = (226, 44, 48)
_INTRO = (
    f"Search for a player to see their {YEAR} in ten pages.\n"
    f"Covers games played from January 1, {YEAR}, until today."
)
# Space between the page and the edges of its area.
_CARD_MARGIN = 14
_SAVE_LABEL = f"Download {YEAR} Recap"
_REPLAY_LABELS = {
    "normal": "Download Game of the Year",
    "loading": "Downloading…",
    "downloaded": "Play Game of the Year",
}
_ICON_SIZE = (26, 26)


def _settings_path(panel: Panel) -> Path:
    return panel.cfg.project_root / "data" / SETTINGS_FILE


def notice_hidden(panel: Panel) -> bool:
    try:
        data = json.loads(_settings_path(panel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("hide_notice") is True


def hide_notice(panel: Panel) -> None:
    path = _settings_path(panel)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hide_notice": True}), encoding="utf-8")
    except OSError:
        _log.warning("Could not save the recap notice choice", exc_info=True)


def poster_dialog(panel: Panel) -> object:
    """The start-up notice: the recap poster with its two choices under it.

    Blocks until one is chosen and returns its value: True to view, "hide" for
    good, None when the window is closed. Clicking the poster views the recap.
    Without the poster file the same choices come as text.
    """
    from PIL import Image as PILImage

    try:
        with PILImage.open(POSTER) as source:
            poster = source.convert("RGB")
    except OSError:
        _log.warning("The recap poster could not be read", exc_info=True)
        return panel._modal(
            f"AoE4 {YEAR} Recap",
            f"Your AoE4 {YEAR} Recap is ready!\n\n"
            "See your year in ten pages: your civilizations, maps, rivals, teammates, "
            "ELO progress and your Game of the Year.",
            buttons=_NOTICE_CHOICES,
        )

    win = ctk.CTkToplevel(panel)
    win.withdraw()
    win.title(f"AoE4 {YEAR} Recap")
    panel._apply_icon_to_window(win)
    win.resizable(False, False)
    win.configure(fg_color=theme.BG)
    win.transient(panel)
    result: dict[str, object] = {"value": None}

    def choose(value: object) -> None:
        result["value"] = value
        with contextlib.suppress(Exception):
            win.grab_release()
        win.destroy()

    shell = ctk.CTkFrame(win, **theme.panel_style(strong=True))
    shell.pack(fill="both", expand=True, padx=8, pady=8)
    # Never taller than 70 % of the screen, room left for the buttons.
    scale = win._get_window_scaling()
    tallest = win.winfo_screenheight() / scale * 0.7
    width = min(_POSTER_WIDTH, round(tallest * poster.width / poster.height))
    size = (width, round(width * poster.height / poster.width))
    picture = ctk.CTkLabel(
        shell,
        text="",
        image=ctk.CTkImage(light_image=poster, dark_image=poster, size=size),
        cursor="hand2",
    )
    picture.pack(padx=14, pady=(14, 12))
    picture.bind("<Button-1>", lambda _e: choose(True))
    row = ctk.CTkFrame(shell, fg_color="transparent")
    row.pack(padx=14, pady=(0, 16), anchor="e")
    for index, (label, value) in enumerate(_NOTICE_CHOICES):
        primary = index == len(_NOTICE_CHOICES) - 1
        ctk.CTkButton(
            row,
            text=label,
            width=120,
            height=40,
            font=panel.font_bold,
            command=lambda v=value: choose(v),
            **theme.button_style("primary" if primary else "neutral"),
        ).pack(side="left", padx=(8, 0))
    win.protocol("WM_DELETE_WINDOW", lambda: choose(None))
    win.bind("<Escape>", lambda _e: choose(None))

    win.update_idletasks()
    x = centre(
        win.winfo_reqwidth(), panel.winfo_rootx(), panel.winfo_width(), win.winfo_screenwidth()
    )
    y = centre(
        win.winfo_reqheight(), panel.winfo_rooty(), panel.winfo_height(), win.winfo_screenheight()
    )
    win.geometry(f"+{x}+{y}")
    win.deiconify()
    win.grab_set()
    win.lift(panel)
    win.focus_force()
    win.wait_window()
    return result["value"]


def festive_title(text: str, size: int):
    """The tab title in the other titles' metal finish, green above and red below.

    The finish is drawn in white, keeping its edge, shadow and highlight, then
    tinted row by row across the letters' own height, so the change sits in the
    middle of the letters rather than in the empty space around them.
    """
    from PIL import Image as PILImage
    from PIL import ImageChops

    from ..panel import _gold_text_raster

    white = (255, 255, 255)
    metal = _gold_text_raster(text, size, top=white, bottom=white)
    alpha = metal.getchannel("A")
    if alpha.getbbox() is None:
        return metal
    upper, lower = _letter_body(alpha)
    tint = PILImage.new("RGB", metal.size)
    for y in range(metal.height):
        share = min(1.0, max(0.0, (y - upper) / max(1, lower - upper)))
        share = share * share * (3 - 2 * share)  # a short blend between the two
        colour = tuple(
            round(top + (bottom - top) * share)
            for top, bottom in zip(FESTIVE_TOP, FESTIVE_BOTTOM, strict=True)
        )
        tint.paste(colour, (0, y, metal.width, y + 1))
    coloured = ImageChops.multiply(metal.convert("RGB"), tint)
    coloured.putalpha(alpha)
    return coloured


def _letter_body(alpha) -> tuple[int, int]:
    """The first and last rows the letters fill, leaving out tails such as a p's.

    A row counts when it holds at least a quarter of the fullest row's ink, so
    the thin strokes of a descender alone don't stretch the range.
    """
    width, height = alpha.size
    pixels = alpha.load()
    ink = [sum(pixels[x, y] for x in range(width)) for y in range(height)]
    floor = max(ink) / 4
    rows = [y for y, amount in enumerate(ink) if amount >= floor]
    return rows[0], rows[-1]


def festive_title_photo(panel: Panel, text: str, size: int, *, active: bool):
    """The tab title as a Tk image; a resting tab is a little dimmer, as the others."""
    from PIL import ImageEnhance, ImageTk

    try:
        image = festive_title(text, size)
        if not active:
            alpha = image.getchannel("A")
            image = ImageEnhance.Brightness(image.convert("RGB")).enhance(0.78)
            image.putalpha(alpha)
        return ImageTk.PhotoImage(image, master=panel)
    except (OSError, ValueError):
        _log.warning("Could not draw the recap tab title", exc_info=True)
        return None


def show_startup_notice(panel: Panel) -> None:
    """Offer the recap once the window is up, until the user turns it off."""
    if not is_active() or notice_hidden(panel):
        return
    choice = poster_dialog(panel)
    _log.info("Recap notice: %s", {True: "view", "hide": "hidden for good"}.get(choice, "closed"))
    if choice == "hide":
        hide_notice(panel)
    elif choice is True:
        panel._switch_tab(TAB_NAME)
        with contextlib.suppress(Exception):
            panel.recap.entry.focus_set()


class RecapTab:
    def __init__(self, panel: Panel, parent: ctk.CTkFrame) -> None:
        from ..panel import SwitchingLabel, VirtualListCanvas

        self.panel = panel
        self._token = 0
        self._busy = False
        self._recap: stats.Recap | None = None
        self._profile_id: int | None = None
        self._images: tuple[Image.Image, ...] = ()
        # Known for a fresh recap and for one kept from an earlier start alike.
        self._name = ""
        self._year: saved.YearMatch | None = None
        self._fetching_year = False
        self._fit_job: str | None = None
        # Keeps two recaps finishing close together from writing at once.
        self._store_lock = threading.Lock()

        self.search_bar = ctk.CTkFrame(parent, height=90, **theme.panel_style(strong=True))
        bar = self.search_bar
        bar.pack(fill="x", padx=38, pady=(7, 7))
        bar.pack_propagate(False)
        panel._texture_frame(bar)
        self.entry = panel._entry(bar, "Profile ID or name", 240)
        self.entry.pack(side="left", padx=(23, 0), pady=19)
        self.entry.bind("<Return>", lambda _e: self.search())
        self.search_btn = panel._accent_button(bar, "Search", 138, self.search, icon_name="search")
        self.search_btn.pack(side="left", padx=0, pady=19)
        self.save_btn = ctk.CTkButton(
            bar,
            text=_SAVE_LABEL,
            image=panel._asset_image("theme/icon-download-section.png", (26, 26)),
            compound="left",
            width=250,
            height=48,
            font=panel.font_bold,
            command=self.save_pages,
            **theme.button_style("neutral"),
        )
        self.replay_btn = ctk.CTkButton(
            bar,
            text=_REPLAY_LABELS["normal"],
            image=panel._asset_image("theme/icon-download-section.png", _ICON_SIZE),
            compound="left",
            width=290,
            height=48,
            font=panel.font_bold,
            command=self.replay_clicked,
            **theme.button_style("primary"),
        )
        self.replay = _ReplayButton(
            self.replay_btn,
            icons={
                "download": panel._asset_image("theme/icon-download-section.png", _ICON_SIZE),
                "play": play_icon(),
            },
        )
        for control in (self.entry, self.search_btn, self.save_btn, self.replay_btn):
            control.configure(height=48, corner_radius=0)

        # The toolbar counter: progress and results, drawn like every other tab's.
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
        panel._section_bar(shell, "calendar", f"AoE4 {YEAR} Recap")
        self.body = ctk.CTkFrame(shell, fg_color=theme.PANEL, corner_radius=0)
        self.body.pack(fill="both", expand=True, padx=14, pady=(0, 10))

        self.suggestions = VirtualListCanvas(
            self.body, panel, panel._draw_suggestion_row, row_height=64
        )
        self.hint = ctk.CTkLabel(
            self.body,
            text=_INTRO,
            font=theme.font(15),
            text_color=theme.MUTED,
            fg_color=theme.PANEL,
            justify="center",
        )
        # One page in the middle; the pager below turns it, a click enlarges it.
        self.viewer = ctk.CTkFrame(self.body, fg_color=theme.PANEL, corner_radius=0)
        self.card = ctk.CTkLabel(self.viewer, text="", fg_color=theme.PANEL, cursor="hand2")
        self.card.place(relx=0.5, rely=0.5, anchor="center")
        self.card.bind("<Button-1>", lambda _e: self.open_large())
        self.viewer.bind("<Configure>", self._schedule_fit, add="+")

        # The same pager as the match lists, at the bottom of the tab.
        self.pager = ctk.CTkFrame(parent, width=368, height=42, fg_color="transparent")
        self.pager.pack_propagate(False)
        self.pager_prev = ctk.CTkButton(
            self.pager,
            text="",
            image=panel._asset_image("theme/button-prev-face.png", (104, 30)),
            width=108,
            height=42,
            font=panel.font_bold,
            command=lambda: self.turn(-1),
            **theme.button_style("gold"),
        )
        self.pager_prev.pack(side="left", padx=(0, 6))
        self.pager_label = ctk.CTkLabel(
            self.pager, text="", text_color=theme.TEXT_SOFT, font=panel.font_bold, width=120
        )
        self.pager_label.pack(side="left", padx=4)
        self.pager_next = ctk.CTkButton(
            self.pager,
            text="",
            image=panel._asset_image("theme/button-next-face.png", (104, 30)),
            width=108,
            height=42,
            font=panel.font_bold,
            command=lambda: self.turn(1),
            **theme.button_style("gold"),
        )
        self.pager_next.pack(side="left", padx=(6, 0))
        self.large: LargePage | None = None
        self._page = 0
        self._show("hint")
        self._restore()

    # ---- layout -------------------------------------------------------------

    def _show(self, which: str) -> None:
        for name, widget in (
            ("hint", self.hint),
            ("suggestions", self.suggestions),
            ("viewer", self.viewer),
        ):
            if name == which:
                widget.pack(fill="both", expand=True)
            else:
                widget.pack_forget()
        has_pages = which == "viewer" and bool(self._images)
        if has_pages:
            if not self.save_btn.winfo_manager():
                self.save_btn.pack(side="left", padx=0, pady=19, after=self.search_btn)
            if not self.pager.place_info():
                self.body.pack_configure(pady=(0, 45))
                self.pager.place(relx=0.5, x=0, rely=1, y=-4, anchor="s")
                self.pager.lift()
        else:
            self.save_btn.pack_forget()
            if self.pager.place_info():
                self.pager.place_forget()
                self.body.pack_configure(pady=(0, 10))
        self._update_replay_button()

    def _update_replay_button(self) -> None:
        show = (
            bool(self._images)
            and bool(self.viewer.winfo_manager())
            and self._year is not None
            and not self.replay.deleted
        )
        if show and not self.replay_btn.winfo_manager():
            self.replay_btn.pack(side="left", padx=0, pady=19, after=self.save_btn)
        elif not show:
            self.replay_btn.pack_forget()

    def _schedule_fit(self, _event=None) -> None:
        if self._fit_job is not None:
            with contextlib.suppress(Exception):
                self.viewer.after_cancel(self._fit_job)
        self._fit_job = self.viewer.after(60, self._fit)

    def _fit(self) -> None:
        """Size the current page to the area's height (and width) without overflow."""
        self._fit_job = None
        if not self._images:
            return
        image = self._images[self._page]
        scale = self.viewer._get_widget_scaling()
        width = self.viewer.winfo_width() / scale - 2 * _CARD_MARGIN
        height = self.viewer.winfo_height() / scale - 2 * _CARD_MARGIN
        if width < 30 or height < 30:
            return
        ratio = min(width / image.width, height / image.height)
        size = (max(1, round(image.width * ratio)), max(1, round(image.height * ratio)))
        self.card.configure(image=ctk.CTkImage(light_image=image, dark_image=image, size=size))

    def show_page(self, page: int) -> None:
        if not self._images:
            return
        self._page = max(0, min(page, len(self._images) - 1))
        last = len(self._images) - 1
        self.pager_label.configure(text=f"Page {self._page + 1} / {last + 1}")
        self.pager_prev.configure(state="normal" if self._page > 0 else "disabled")
        self.pager_next.configure(state="normal" if self._page < last else "disabled")
        self._fit()
        if self.large is not None and self.large.winfo_exists():
            self.large.show(self._images[self._page])

    def turn(self, step: int) -> None:
        self.show_page(self._page + step)

    def open_large(self) -> None:
        """The current page at up to 90 % of the screen height, over the window's middle."""
        if not self._images:
            return
        if self.large is None or not self.large.winfo_exists():
            self.large = LargePage(self.panel, on_turn=self.turn)
        self.large.show(self._images[self._page])
        self.large.lift()
        self.large.focus_force()

    # ---- search -------------------------------------------------------------

    def _set_busy(self, busy: bool) -> None:
        self._busy = busy
        self.search_btn.configure(state="disabled" if busy else "normal")

    def search(self) -> None:
        if self._busy:
            return
        value = self.entry.get().strip()
        if not value:
            return
        self._token += 1
        self._set_busy(True)
        self.status.configure(text="Resolving…")
        token = self._token

        def worker() -> None:
            try:
                kind, resolved = self.panel._resolve_value(value)
            except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
                message = self.panel._api_error_text(exc)
                self.panel.after(0, lambda: self._failed(token, message))
                return
            self.panel.after(0, lambda: self._after_resolve(token, kind, resolved))

        threading.Thread(target=worker, name="recap-resolve", daemon=True).start()

    def _after_resolve(self, token: int, kind: str, resolved: object) -> None:
        if token != self._token:
            return
        if kind == "id":
            self.load(int(resolved))
            return
        self._show("suggestions")
        self.panel._suggest(
            resolved,
            self.suggestions,
            self.status,
            self.entry,
            after_pick=self.load,
            on_ready=lambda: self._set_busy(False),
        )

    def load(self, profile_id: int) -> None:
        self._token += 1
        token = self._token
        self._set_busy(True)
        self.entry.delete(0, "end")
        self.entry.insert(0, str(profile_id))
        self._images = ()
        self._recap = None
        self._profile_id = profile_id
        self._name = ""
        self._year = None
        if self.large is not None and self.large.winfo_exists():
            self.large.destroy()
        self.hint.configure(text=f"Preparing the {YEAR} recap…\nA busy year can take a minute.")
        self._show("hint")
        self.status.configure(text="Loading games…")
        _log.info("Recap requested for profile %s", profile_id)

        def progress(loaded: int, total: int | None) -> None:
            text = f"Loading games… {stats.number(loaded)}"
            if total:
                text += f" / {stats.number(total)}"
            self.panel.after(0, lambda: token == self._token and self.status.configure(text=text))

        def worker() -> None:
            try:
                start = stats.period_start()
                end = min(datetime.now(), END).astimezone()
                matches = history.download(
                    profile_id,
                    start,
                    end,
                    progress=progress,
                    cancelled=lambda: token != self._token,
                )
                recap = stats.build_recap(matches.profile_id, matches.games, end)
                if recap.cards:
                    self.panel.after(
                        0,
                        lambda: (
                            token == self._token
                            and self.status.configure(text="Drawing your recap…")
                        ),
                    )
                    summary = (
                        history.match_summary(matches.profile_id, recap.match.game_id)
                        if recap.match is not None
                        else None
                    )
                    recap = year_match.append_year_match(recap, matches.profile_id, summary)
                images = render.render_cards(recap)
                year = year_match_of(recap, matches.profile_id)
                self._store(token, recap.name, images, year)
            except history.HistoryUnavailable as exc:
                if token != self._token:
                    return
                _log.info("Recap for %s unavailable: %s", profile_id, exc)
                message = (
                    "aoe4world couldn't return this player's full match history. "
                    "Try again in a little while."
                )
                self.panel.after(0, lambda: self._failed(token, message))
                return
            except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
                _log.warning("Recap for %s failed", profile_id, exc_info=True)
                message = self.panel._api_error_text(exc)
                self.panel.after(0, lambda: self._failed(token, message))
                return
            self.panel.after(
                0, lambda: self._loaded(token, matches.profile_id, recap, images, year)
            )

        threading.Thread(target=worker, name="recap-load", daemon=True).start()

    def _store(self, token: int, name: str, images: tuple, year: saved.YearMatch | None) -> None:
        """Keep this recap for the next start, in place of the previous one."""
        with self._store_lock:
            if token != self._token:
                return  # a newer search is on its way and will store its own
            try:
                saved.store(self.panel.cfg.project_root, name, images, year)
            except Exception:  # noqa: BLE001 - the recap still shows, just isn't kept
                _log.warning("Could not keep the recap pages", exc_info=True)

    def _restore(self) -> None:
        """Show the pages kept from the last recap, unless a search beat us to it."""
        token = self._token
        root = self.panel.cfg.project_root

        def worker() -> None:
            kept = saved.load(root)
            if kept is not None:
                self.panel.after(0, lambda: self._restored(token, kept))

        threading.Thread(target=worker, name="recap-restore", daemon=True).start()

    def _restored(self, token: int, kept: saved.Kept) -> None:
        if token != self._token or self._busy:
            return
        self._images = kept.images
        self._name = kept.name
        self._year = kept.year_match
        self._profile_id = kept.year_match.profile_id if kept.year_match else None
        _log.info("Recap: %d kept page(s) shown", len(kept.images))
        self.status.configure(text=f"{kept.name}'s {YEAR}")
        self._sync_replay_button()
        self._page = 0
        self._show("viewer")
        self.viewer.update_idletasks()
        self.show_page(0)

    def _loaded(
        self,
        token: int,
        profile_id: int,
        recap: stats.Recap,
        images: tuple,
        year: saved.YearMatch | None,
    ) -> None:
        if token != self._token:
            return
        self._set_busy(False)
        self._profile_id = profile_id
        self._recap = recap
        self._images = images
        self._name = recap.name
        self._year = year
        _log.info("Recap for %s: %d page(s)", profile_id, len(images))
        if not images:
            self.status.configure(text=f"No games in {YEAR}")
            self.hint.configure(text=f"This player has no completed games in {YEAR} yet.")
            self._show("hint")
            return
        self.status.configure(text=f"{recap.name}'s {YEAR}")
        self._sync_replay_button()
        self._page = 0
        self._show("viewer")
        self.viewer.update_idletasks()
        self.show_page(0)

    def _failed(self, token: int, message: str) -> None:
        if token != self._token:
            return
        self._set_busy(False)
        self.status.configure(text="")
        self.panel._error(f"{YEAR} Recap", message)

    # ---- actions ------------------------------------------------------------

    def save_pages(self) -> None:
        if not self._images:
            return
        desktop = Path.home() / "Desktop"
        safe_name = zip_name_part(self._name)
        picked = filedialog.asksaveasfilename(
            parent=self.panel,
            title="Save the recap pages",
            defaultextension=".zip",
            initialfile=f"AoE4-{YEAR}-Recap{'-' + safe_name if safe_name else ''}.zip",
            initialdir=str(desktop if desktop.is_dir() else Path.home()),
            filetypes=[("Zip archive", "*.zip")],
        )
        if not picked:
            return
        dest = Path(picked)
        images = self._images
        self.save_btn.configure(state="disabled", text="Saving…")

        def done(error: Exception | None) -> None:
            with contextlib.suppress(Exception):
                self.save_btn.configure(state="normal", text=_SAVE_LABEL)
            if error is not None:
                self.panel._info("Save failed", f"The pages could not be saved.\n\n{error}")
                return
            with contextlib.suppress(OSError):
                subprocess.Popen(["explorer", f"/select,{os.path.normpath(dest)}"])

        def worker() -> None:
            error: Exception | None = None
            try:
                save_zip(images, dest)
            except Exception as exc:  # noqa: BLE001 - reported in a dialog
                error = exc
                _log.warning("Saving the recap pages failed", exc_info=True)
            self.panel.after(0, lambda: done(error))

        threading.Thread(target=worker, name="recap-save", daemon=True).start()

    def year_match_path(self) -> Path | None:
        """Where the Download flow saves the Game of the Year's replay."""
        if self._year is None:
            return None
        return self.panel.cfg.downloads_dir / f"AgeIV_Replay_{self._year.game_id}.rec"

    def _sync_replay_button(self) -> None:
        """Offer Play when this recap's replay is already on disk, else Download."""
        if self.panel._downloading:
            return  # the running download sets the face when it ends
        self.replay.reset()
        path = self.year_match_path()
        if path is not None and path.is_file():
            self.panel._set_download_button_face(self.replay, "downloaded")

    def replay_clicked(self) -> None:
        if self.replay._download_complete:
            path = self.year_match_path()
            if path is not None and path.is_file():
                self.panel._play(path)
                return
            # Removed since it was downloaded: fetch it again.
            self.replay.reset()
        self.download_year_match()

    def download_year_match(self) -> None:
        year, recap = self._year, self._recap
        if year is None or self._fetching_year or self.panel._downloading:
            return
        if recap is not None and recap.match_game is not None:
            summary = aoe4world.match_summary(
                recap.match_game, year.profile_id, year.opponent_id or 0
            )
            self._download_year_match(year, summary)
            return
        # Kept from an earlier start: only the ids are on disk, so the match is
        # fetched once more for the details the Downloads list shows.
        self._fetching_year = True
        self.panel._set_download_button_face(self.replay, "loading")
        others = [pid for pid in year.player_ids if pid != year.profile_id]
        second = year.opponent_id or (others[0] if others else None)
        pair = (year.profile_id, second) if second is not None else None

        def worker() -> None:
            error = None
            try:
                summary = aoe4world.game_summary(year.game_id, pair, strict=True)
            except Exception as exc:  # noqa: BLE001 - reported in a dialog
                summary, error = None, self.panel._api_error_text(exc)
            if summary is None and error is None:
                error = "aoe4world no longer has this match."
            self.panel.after(0, lambda: self._year_fetched(year, summary, error))

        threading.Thread(target=worker, name="recap-year-match", daemon=True).start()

    def _year_fetched(self, year: saved.YearMatch, summary: dict | None, error: str | None) -> None:
        self._fetching_year = False
        if year is not self._year:
            return  # another recap is on screen now
        with contextlib.suppress(Exception):
            self.panel._set_download_button_face(self.replay, "normal")
        if summary is None:
            self.panel._error("Download failed", error or "")
            return
        self._download_year_match(year, summary)

    def _download_year_match(self, year: saved.YearMatch, summary: dict) -> None:
        summary["_id1"], summary["_id2"] = year.profile_id, year.opponent_id
        summary["_all_ids"] = list(year.player_ids)
        self.panel._download(summary, self.replay, self.panel.notify)


def year_match_of(recap: stats.Recap, profile_id: int) -> saved.YearMatch | None:
    """The ids the Game of the Year button needs, from a freshly built recap."""
    game = recap.match_game
    game_id = game.get("game_id") if game is not None else None
    if recap.match is None or type(game_id) is not int:
        return None
    others = (pid for pid in aoe4world._player_ids(game) if pid != profile_id)
    return saved.YearMatch(game_id, profile_id, recap.match.opponent_id, (profile_id, *others))


def zip_name_part(name: str) -> str:
    """The player's name as it can stand in a file name."""
    return "".join(ch for ch in name if ch.isalnum() or ch in "-_ ").strip()


class LargePage(ctk.CTkToplevel):
    """One page as large as the screen allows, centred on the launcher window.

    A click or Escape closes it; Left and Right turn the page underneath too.
    """

    def __init__(self, panel: Panel, *, on_turn) -> None:
        super().__init__(panel)
        self.panel = panel
        self.withdraw()
        self.title(f"AoE4 {YEAR} Recap")
        panel._apply_icon_to_window(self)
        self.configure(fg_color=theme.BG)
        self.resizable(False, False)
        self.transient(panel)
        self.card = ctk.CTkLabel(self, text="", fg_color=theme.BG, cursor="hand2")
        self.card.pack()
        self.card.bind("<Button-1>", lambda _e: self.destroy())
        self.bind("<Escape>", lambda _e: self.destroy())
        self.bind("<Left>", lambda _e: on_turn(-1))
        self.bind("<Right>", lambda _e: on_turn(1))
        self._placed = False

    def show(self, image) -> None:
        scale = self._get_window_scaling()
        height = min(image.height, round(self.winfo_screenheight() / scale * 0.9))
        size = (round(image.width * height / image.height), height)
        self.card.configure(image=ctk.CTkImage(light_image=image, dark_image=image, size=size))
        # Pages differ a little in width, so each one is centred again.
        self.update_idletasks()
        self.geometry(self._centred())
        if not self._placed:
            self._placed = True
            self.deiconify()

    def _centred(self) -> str:
        panel = self.panel
        x = centre(
            self.winfo_reqwidth(),
            panel.winfo_rootx(),
            panel.winfo_width(),
            self.winfo_screenwidth(),
        )
        y = centre(
            self.winfo_reqheight(),
            panel.winfo_rooty(),
            panel.winfo_height(),
            self.winfo_screenheight(),
        )
        return f"+{x}+{y}"


def centre(size: int, window_start: int, window_size: int, screen_size: int) -> int:
    """Where a box of ``size`` starts so it sits over the window's middle.

    On an axis where the box is larger than the window, it is centred on the
    screen instead; either way it stays on the screen.
    """
    if size <= window_size:
        start = window_start + (window_size - size) // 2
    else:
        start = (screen_size - size) // 2
    return max(0, min(start, screen_size - size))


class _ReplayButton:
    """Lets the shared download flow drive the Game of the Year's text button.

    The flow swaps the match rows' picture faces, which carry their own words,
    and records the state on the button. Here that state becomes the label and
    icon (Play once downloaded), and a replay that is gone from the server hides
    the button instead of removing it.
    """

    def __init__(self, button: ctk.CTkButton, icons: dict | None = None) -> None:
        object.__setattr__(self, "button", button)
        object.__setattr__(self, "icons", icons or {})
        self.reset()

    def reset(self) -> None:
        object.__setattr__(self, "deleted", False)
        object.__setattr__(self, "_download_complete", False)
        object.__setattr__(self, "_download_face_state", "normal")
        style = {**theme.button_style("primary"), "corner_radius": 0}
        if "download" in self.icons:
            style["image"] = self.icons["download"]
        self.button.configure(text=_REPLAY_LABELS["normal"], **style)

    def __setattr__(self, name: str, value) -> None:
        object.__setattr__(self, name, value)
        if name == "_download_face_state" and value in _REPLAY_LABELS:
            options = {"text": _REPLAY_LABELS[value]}
            icon = self.icons.get("play" if value == "downloaded" else "download")
            if icon is not None:
                options["image"] = icon
            self.button.configure(**options)

    def configure(self, **options) -> None:
        options.pop("image", None)  # the rows' faces spell their own words
        options.pop("corner_radius", None)  # keep the toolbar's square edges
        if options:
            self.button.configure(**options)

    def destroy(self) -> None:
        object.__setattr__(self, "deleted", True)
        self.button.pack_forget()

    def winfo_exists(self) -> bool:
        return bool(self.button.winfo_exists())


def play_triangle(size: int = 26, colour=(255, 255, 255)) -> Image.Image:
    """A right-pointing play mark, drawn large and scaled down for smooth edges."""
    from PIL import Image as PILImage
    from PIL import ImageDraw

    big = size * 4
    mark = PILImage.new("RGBA", (big, big), (0, 0, 0, 0))
    inset = big * 0.2
    left = inset + big * 0.06  # nudged right so the mark looks centred
    ImageDraw.Draw(mark).polygon(
        [(left, inset), (big - inset + big * 0.06, big / 2), (left, big - inset)],
        fill=(*colour, 255),
    )
    return mark.resize((size, size), PILImage.LANCZOS)


def play_icon() -> ctk.CTkImage:
    mark = play_triangle(_ICON_SIZE[0] * 2)
    return ctk.CTkImage(light_image=mark, dark_image=mark, size=_ICON_SIZE)


def save_zip(images, dest: Path) -> None:
    """Write the pages as numbered JPEGs into one zip, replacing ``dest`` whole."""
    partial = dest.with_name(dest.name + ".partial")
    try:
        with zipfile.ZipFile(partial, "w", compression=zipfile.ZIP_STORED) as archive:
            for page, image in enumerate(images, 1):
                archive.writestr(f"recap-{page:02}.jpg", render.jpeg_bytes(image))
        partial.replace(dest)
    finally:
        with contextlib.suppress(OSError):
            partial.unlink()
