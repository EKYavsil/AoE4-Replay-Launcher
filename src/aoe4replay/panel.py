"""customtkinter desktop panel: find, download and play head-to-head replays.

Double-clicking AoE4-Replay-Launcher.vbs opens this. Enter two profile
ids (or find them by name), list every head-to-head match, download a replay
(tried from both players' perspectives), and play any downloaded replay through
the normal watch flow. The panel stays open across game launches.
"""

from __future__ import annotations

import calendar as _calendar
import contextlib
import ctypes
import hashlib
import io
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
import urllib.error
import webbrowser
import zlib
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

from .config import Config

# Not "log": this module uses that name for replay chat logs.
_log = logging.getLogger(__name__)


def _ensure_tcl_tk() -> None:
    """Point Tcl/Tk at the base Python install.

    A Windows venv's pythonw.exe frequently can't locate Tcl/Tk on its own, so
    importing tkinter/customtkinter crashes (silently, under pythonw). Set the
    library paths from the base interpreter before any Tk window is created.
    """
    if os.environ.get("TCL_LIBRARY"):
        return
    if getattr(sys, "frozen", False):
        # In the packaged build Tcl/Tk ships under _tcl_data / _tk_data next to
        # the bundled modules; point Tk at them so it can find its init scripts.
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
        tcl, tk = base / "_tcl_data", base / "_tk_data"
        if tcl.is_dir():
            os.environ["TCL_LIBRARY"] = str(tcl)
        if tk.is_dir():
            os.environ["TK_LIBRARY"] = str(tk)
        return
    tcl_root = Path(sys.base_prefix) / "tcl"
    if not tcl_root.is_dir():
        return
    for tcl in sorted(tcl_root.glob("tcl8.*"), reverse=True):
        os.environ["TCL_LIBRARY"] = str(tcl)
        tk = tcl_root / tcl.name.replace("tcl", "tk", 1)
        if tk.is_dir():
            os.environ["TK_LIBRARY"] = str(tk)
        break


_ensure_tcl_tk()

# DPI awareness has to be selected before tkinter/customtkinter are imported.
# CustomTkinter otherwise registers its own mode first and Windows virtualizes a
# 3072 px work area as 3840 Tk pixels at 125% display scaling.  That makes right-
# aligned controls land outside the physical window and leaves visible content
# looking disproportionately small.
if sys.platform == "win32":
    with contextlib.suppress(Exception):
        ctypes.windll.shcore.SetProcessDpiAwareness(2)

import tkinter as tk  # noqa: E402
from tkinter import filedialog  # noqa: E402

import customtkinter as ctk  # noqa: E402 - must follow _ensure_tcl_tk()
from PIL import (  # noqa: E402
    Image,
    ImageChops,
    ImageDraw,
    ImageEnhance,
    ImageFont,
    ImageGrab,
    ImageTk,
)

# Keep the reference coordinate system physical-pixel exact on mixed-DPI
# desktops.  Windows remains per-monitor DPI aware, while CustomTkinter's
# second widget-scaling pass is disabled so 1672x941 never becomes a 125%
# interpretation of the same layout on another monitor.
if sys.platform == "win32":
    ctk.deactivate_automatic_dpi_awareness()

from . import (  # noqa: E402
    __version__,
    aoe4world,
    buildcache,
    config,
    customgames,
    fullchat,
    launch,
    logexport,
    modnames,
    nethttp,
    progress,
    ratelimit,
    replay,
    replaychat,
    replaymods,
    replaysearch,
    service,
    startup_notice,
    steamqr,
    uiguard,
)
from . import (  # noqa: E402
    ui_theme as theme,
)
from .guess import TAB_NAME as GUESS_TAB  # noqa: E402
from .guess.ui import GuessTab  # noqa: E402

# ---- palette / glyphs -----------------------------------------------------

# Keep the short names used throughout this presentation module while sourcing
# every visual decision from the dedicated AoE4 theme layer.
BG = theme.BG
PANEL = theme.PANEL
CARD = theme.CARD
ACCENT = theme.ACCENT
ACCENT_HOVER = theme.ACCENT_HOVER
DANGER = theme.DANGER
DANGER_HOVER = theme.DANGER_HOVER
NEUTRAL = theme.NEUTRAL
NEUTRAL_HOVER = theme.NEUTRAL_HOVER
GREEN = theme.GREEN
PLAY_GREEN = theme.PLAY_GREEN
PLAY_GREEN_HOVER = theme.PLAY_GREEN_HOVER
LOSS = theme.LOSS
TEXT = theme.TEXT
MUTED = theme.MUTED
DIVIDER = theme.DIVIDER
GOLD = theme.GOLD
GOLD_BRIGHT = theme.GOLD_BRIGHT
GOLD_DARK = theme.GOLD_DARK
BRONZE = theme.BRONZE

ICON_CAL = "📅"
ICON_KIND = "⚔"
ICON_CLOCK = "🕐"
ICON_GAMES = "🎮"
ICON_DL = "⬇"
ICON_FILE = "📄"
ICON_PLAY = "▶"
ICON_TRASH = "🗑"
ICON_RELOAD = "↻"
ICON_SEARCH = "🔍"

ASSET_DIR = Path(__file__).with_name("assets")

# Player-game headers and virtual rows must use one coordinate system. RESULT
# is a dedicated fixed-width column whose centre is the exact window/canvas
# centre; this puts every Victory badge on the header's central diamond axis.
# The four information columns retain their established proportions, PLAYERS
# absorbs the remaining right-hand space, and ACTION keeps a safe minimum.
RESULT_COLUMN_WEIGHTS = (16, 10, 12, 9)
RESULT_COLUMN_WIDTH = 120.0
RESULT_ACTION_FRACTION = 0.12
# ACTION holds Download (144) and Chat side by side, with a little air around them.
CHAT_SMALL_FACE_WIDTH = 104
ROW_ACTION_GAP = 8
ROW_ACTIONS_WIDTH = 144 + ROW_ACTION_GAP + CHAT_SMALL_FACE_WIDTH
RESULT_ACTION_MIN_WIDTH = ROW_ACTIONS_WIDTH + 12.0
# Space between the 148 px slots of Play | Chat | Delete. Each 144 px face sits
# centred in its slot, so the visible gap is this + 4: 13 px, the same as the
# gap between "Add replay file" and "Delete all replays" above the list.
DOWNLOAD_ROW_BUTTON_GAP = 9
# While the divider is dragged, the panes follow once the mouse rests this long.
SPLIT_SETTLE_MS = 200
INFO_PARALLEL = 8          # downloaded replays' detail requests at once
NAMES_PER_PAGE = 25        # players a name search lists at once
SLOW_ANSWER_MS = 8000      # a search says it is still waiting after this
INFO_RETRY_SECONDS = 600   # a failed detail request is asked again after this
MATCH_SERVICE_PARALLEL = 1  # WorldsEdge detail requests at once (it 429s sooner)
CHAT_MODAL_WIDTH = 600
CHAT_MODAL_MAX_HEIGHT = 420
CHAT_MODAL_KEY = "#000a16"  # see-through colour behind the rounded corners
CHAT_OTHER_SIDE = "#9fc3e6"  # the opposing side's names in the chat modal
RESULT_CONTENT_LEFT = 6.0
RESULT_CONTENT_RIGHT = 26.0
WINDOW_RESIZE_DRAG_THRESHOLD = 7


def _result_column_bounds(
    width: int,
    *,
    include_result: bool = True,
) -> tuple[tuple[float, float], ...]:
    """Return the canonical Profile Games column bounds for a canvas width.

    ``include_result`` controls whether RESULT is painted, not the geometry.
    Head to Head leaves that slot visually empty so every shared heading and
    value remains on exactly the same x coordinate as Profile Games.
    """

    left = RESULT_CONTENT_LEFT
    right = max(left + 6.0, float(width) - RESULT_CONTENT_RIGHT)
    available = right - left
    action_width = min(
        available,
        max(RESULT_ACTION_MIN_WIDTH, available * RESULT_ACTION_FRACTION),
    )
    action_left = right - action_width
    result_half = RESULT_COLUMN_WIDTH / 2
    result_center = min(
        max(float(width) / 2, left + result_half),
        action_left - result_half,
    )
    result_left = result_center - result_half
    result_right = result_center + result_half
    table_width = max(0.0, result_left - left)
    weight_total = float(sum(RESULT_COLUMN_WEIGHTS))
    bounds: list[tuple[float, float]] = []
    cursor = left
    for weight in RESULT_COLUMN_WEIGHTS:
        next_cursor = cursor + table_width * weight / weight_total
        bounds.append((cursor, next_cursor))
        cursor = next_cursor
    # Eliminate accumulated floating-point drift at the fixed RESULT boundary;
    # headers and rows should share the exact same adjoining coordinate.
    if bounds:
        bounds[-1] = (bounds[-1][0], result_left)
    bounds.append((result_left, result_right))
    bounds.append((result_right, action_left))
    bounds.append((action_left, right))
    return tuple(bounds)


def _thickened(mask: Image.Image, radius: int) -> Image.Image:
    """``mask`` with every shape ``radius`` pixels larger on all sides.

    The same picture as a MaxFilter of that size, whose time grows with the
    square of the radius: laying the mask over itself, each time twice as far
    apart, takes a few passes.
    """

    span = radius * 2
    size = (mask.width + span, mask.height + span)
    grown = Image.new("L", size)
    grown.paste(mask, (0, 0))
    for across in (True, False):
        reached = 0
        while reached < span:
            step = min(reached + 1, span - reached)
            moved = Image.new("L", size)
            moved.paste(grown, (step, 0) if across else (0, step))
            grown = ImageChops.lighter(grown, moved)
            reached += step
    return grown.crop((radius, radius, radius + mask.width, radius + mask.height))


def _metallic_gold_from_mask(mask: Image.Image, *, outline: bool = True) -> Image.Image:
    """Fill an antialiased text mask with a restrained, embossed gold finish.

    Lettering uses one uninterrupted transition from a pale upper gold to a
    redder lower bronze. Keeping this treatment in one helper gives every
    heading the same metallic finish.
    """

    mask = mask.convert("L")
    width, height = mask.size
    result = Image.new("RGBA", mask.size, (0, 0, 0, 0))
    if not mask.getbbox():
        return result

    top_gold = (255, 226, 132)
    bottom_bronze = (178, 78, 24)
    gradient = Image.new("RGBA", mask.size)
    draw = ImageDraw.Draw(gradient)
    for y in range(height):
        position = y / max(1, height - 1)
        color = tuple(
            round(
                top_gold[channel]
                + (bottom_bronze[channel] - top_gold[channel]) * position
            )
            for channel in range(3)
        )
        draw.line((0, y, width, y), fill=(*color, 255))
    gradient.putalpha(mask)

    if outline:
        radius = max(1, round(height * 0.018))
        expanded = _thickened(mask, radius)
        border = ImageChops.subtract(expanded, mask)
        shadow = Image.new("L", mask.size, 0)
        shadow.paste(expanded, (max(1, radius), max(1, radius)))
        shadow = ImageChops.subtract(shadow, expanded)
        shadow_layer = Image.new("RGBA", mask.size, (9, 4, 1, 0))
        shadow_layer.putalpha(shadow.point(lambda value: round(value * 0.72)))
        result.alpha_composite(shadow_layer)
        border_layer = Image.new("RGBA", mask.size, (48, 24, 7, 0))
        border_layer.putalpha(border)
        result.alpha_composite(border_layer)

    result.alpha_composite(gradient)

    # A hairline highlight on upper glyph edges sells the engraved-metal effect.
    shifted_down = Image.new("L", mask.size, 0)
    shifted_down.paste(mask, (0, max(1, round(height * 0.012))))
    upper_edge = ImageChops.subtract(mask, shifted_down)
    highlight = Image.new("RGBA", mask.size, (255, 246, 190, 0))
    highlight.putalpha(upper_edge.point(lambda value: round(value * 0.58)))
    result.alpha_composite(highlight)
    return result


def _lettering_font(size: int):
    """The bold serif of headings drawn as pictures."""
    font_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    for name in ("palab.ttf", "georgiab.ttf"):
        with contextlib.suppress(OSError):
            return ImageFont.truetype(str(font_dir / name), size)
    return ImageFont.load_default()


def _gold_text_raster(
    text: str,
    font_size: int,
    *,
    align: str = "left",
) -> Image.Image:
    """Render crisp transparent Palatino lettering with the shared gold finish."""

    scale = 4
    font = _lettering_font(font_size * scale)
    probe = Image.new("L", (1, 1))
    draw = ImageDraw.Draw(probe)
    spacing = max(scale, round(font_size * scale * 0.10))
    bounds = draw.multiline_textbbox(
        (0, 0), text, font=font, spacing=spacing, align=align
    )
    pad = 3 * scale
    width = max(scale, math.ceil(bounds[2] - bounds[0] + pad * 2))
    height = max(scale, math.ceil(bounds[3] - bounds[1] + pad * 2))
    mask = Image.new("L", (width, height), 0)
    ImageDraw.Draw(mask).multiline_text(
        (pad - bounds[0], pad - bounds[1]),
        text,
        font=font,
        fill=255,
        spacing=spacing,
        align=align,
    )
    gold = _metallic_gold_from_mask(mask)
    return gold.resize(
        (max(1, round(width / scale)), max(1, round(height / scale))),
        Image.Resampling.LANCZOS,
    )

INFO_GITHUB_URL = "https://github.com/EKYavsil/AoE4-Replay-Launcher"

# Tabs whose match count and loading state are reported through a label of their
# own in the toolbar's counter slot (see Panel._counter_label). Every stage of
# the notification path has to agree on the list, which is why it lives here
# rather than being spelled out at each gate.
_COUNTER_TABS = ("Profile games", "Custom games", "Head-to-head")
# The header tabs, in order.
_TAB_ORDER = ("Profile games", "Custom games", "Head-to-head", GUESS_TAB, "Saved builds")
# Five titles only fit the header at this size.
_NAV_TITLE_SIZE = 21

# How long after a list's contents change no hover may open. Hit regions are
# rebuilt the instant rows are drawn, and the pointer is often already resting
# where one lands — right after clicking Search, for instance. Opening the first
# tip into that half-settled surface is what could leave one behind.
_HOVER_SETTLE_SECONDS = 2.0
# While a roster tip is up, how often the pointer is checked against its name.
ROSTER_TIP_CHECK_MS = 150

# Game-mode filter: dropdown label -> aoe4world `leaderboard` value (None = no filter,
# applied server-side alongside the date `since`). FFA is quick-match only in AoE4
# (qm_ffa); there is no ranked FFA leaderboard.
_MODE_LEADERBOARDS = {
    "All modes": None,
    "Ranked 1v1": "rm_1v1",
    "Ranked 2v2": "rm_2v2",
    "Ranked 3v3": "rm_3v3",
    "Ranked 4v4": "rm_4v4",
    "Quick Match 1v1": "qm_1v1",
    "Quick Match 2v2": "qm_2v2",
    "Quick Match 3v3": "qm_3v3",
    "Quick Match 4v4": "qm_4v4",
    "Free-for-All": "qm_ffa",
}
# Civilization filter: dropdown label -> aoe4world `civilization` value (None = no
# filter). Server-side, it matches the civ the searched profile played (Player 1
# in Head to Head), never the opponent's. The API takes one lowercase id per
# request and answers an unknown one with 404, so only these ids are ever sent.
_CIV_FILTERS = {
    "All civs": None,
    "Abbasid Dynasty": "abbasid_dynasty",
    "Ayyubids": "ayyubids",
    "Byzantines": "byzantines",
    "Chinese": "chinese",
    "Delhi Sultanate": "delhi_sultanate",
    "English": "english",
    "French": "french",
    "Golden Horde": "golden_horde",
    "Holy Roman Empire": "holy_roman_empire",
    "House of Lancaster": "house_of_lancaster",
    "Japanese": "japanese",
    "Jeanne d'Arc": "jeanne_darc",
    "Jin Dynasty": "jin_dynasty",
    "Knights Templar": "knights_templar",
    "Macedonian Dynasty": "macedonian_dynasty",
    "Malians": "malians",
    "Mongols": "mongols",
    "Order of the Dragon": "order_of_the_dragon",
    "Ottomans": "ottomans",
    "Rus": "rus",
    "Scots": "scots",
    "Sengoku Daimyo": "sengoku_daimyo",
    "Tughlaq Dynasty": "tughlaq_dynasty",
    "Vikings": "vikings",
    "Zhu Xi's Legacy": "zhu_xis_legacy",
}
# The civ button keeps the width of its neighbours, so a name too long for it
# shows in a shorter form there; the menu always lists the full name.
_CIV_BUTTON_LABELS = {
    "Abbasid Dynasty": "Abbasid",
    "Delhi Sultanate": "Delhi",
    "Golden Horde": "Horde",
    "Holy Roman Empire": "HRE",
    "House of Lancaster": "Lancaster",
    "Knights Templar": "Templars",
    "Macedonian Dynasty": "Macedonian",
    "Order of the Dragon": "Dragon",
    "Sengoku Daimyo": "Sengoku",
    "Tughlaq Dynasty": "Tughlaq",
    "Zhu Xi's Legacy": "Zhu Xi",
}
INFO_DISCORD_URL = "https://discord.gg/HsmQ8wQFA5"
INFO_GMAIL_URL = "https://mail.google.com/mail/?view=cm&fs=1&to=eyavsil44@gmail.com"

CIV_IMAGES = {
    "ABB": "Abbasid_Dynasty_AoE4.png",
    "AYY": "Ayyubids_AoE4.png",
    "BYZ": "Byzantines_AoE4.png",
    "CHI": "Chinese_AoE4.png",
    "DEL": "Delhi_Sultanate_AoE4.png",
    "ENG": "English_AoE4.png",
    "FRE": "French_AoE4.png",
    "GOL": "Golden_Horde_AoE4.png",
    "HRE": "HRE_AoE4.png",
    "JDA": "Jeanne_d_Arc_AoE4.png",
    "JIN": "Jin_Dynasty_AoE4.png",
    "JPN": "Japanese_AoE4.png",
    "LAN": "House_of_Lancaster_AoE4.png",
    "MAC": "Macedonian_Dynasty_AoE4.png",
    "MAL": "Malians_AoE4.png",
    "MON": "Mongols_AoE4.png",
    "OOD": "Order_of_the_Dragon_AoE4.png",
    "OTT": "Ottomans_AoE4.png",
    "RUS": "Rus_AoE4.png",
    "SCO": "Scots_AoE4.png",
    "SEN": "Sengoku_Daimyo_AoE4.png",
    "VIK": "Vikings_AoE4.png",
    "TMP": "Knights_Templar_campaign_AoE4.png",
    "TUG": "Tughlaq_Dynasty_AoE4.png",
    "ZXL": "Zhu_Xis_Legacy_AoE4.png",
}

# Every civ flag is drawn at this size, which keeps the shape of its frame. A civ
# without a flag shows its code in a box of the same size.
CIV_FLAG_SIZE = (42, 26)
CIV_FLAG_SLOT = 48  # the room a flag gets in a matchup

LEAGUE_IMAGES = {
    "bronze": "bronze",
    "silver": "silver",
    "gold": "gold",
    "platinum": "plat",
    "diamond": "dia",
    "conqueror": "conq",
}


def _fmt_duration(seconds: object) -> str:
    try:
        return f"{max(1, round(int(seconds) / 60))} min"
    except (TypeError, ValueError):
        return "?"


def _match_text(s: dict) -> str:
    when = s["started_at"].strftime("%Y-%m-%d %H:%M") if s["started_at"] else "?"
    c1 = f" [{s['civ1']}]" if s.get("civ1") else ""
    c2 = f" [{s['civ2']}]" if s.get("civ2") else ""
    mark1 = " ✓" if s["winner"] == s.get("_id1") else ""
    mark2 = " ✓" if s["winner"] == s.get("_id2") else ""
    return (
        f"{when} UTC  |  {s['kind']}  |  {s['map']}  |  {_fmt_duration(s['duration'])}"
        f"   —   {s['name1']}{c1}{mark1}  vs  {s['name2']}{c2}{mark2}"
    )


class CalendarPopup(theme.Dialog):
    """A small dark-themed month calendar; clicking a day calls on_pick(date)."""

    WEEKDAYS = ("Mo", "Tu", "We", "Th", "Fr", "Sa", "Su")

    def __init__(self, parent, title: str, on_pick, initial: date | None = None) -> None:
        super().__init__(parent)
        self.title(title)
        self.configure(fg_color=PANEL)
        self.resizable(False, False)
        self.on_pick = on_pick
        self._view = (initial or date.today()).replace(day=1)
        self._bold = theme.font(13, weight="bold")
        self._norm = theme.font(12)

        head = ctk.CTkFrame(self, **theme.panel_style(strong=True))
        head.pack(fill="x", padx=10, pady=(10, 4))
        ctk.CTkButton(
            head, text="‹", width=34, height=30, command=self._prev,
            **theme.button_style("gold"),
        ).pack(side="left")
        self._title = ctk.CTkLabel(head, text="", text_color=TEXT, font=self._bold, width=150)
        self._title.pack(side="left", expand=True)
        ctk.CTkButton(
            head, text="›", width=34, height=30, command=self._next,
            **theme.button_style("gold"),
        ).pack(side="right")
        self._grid = ctk.CTkFrame(self, fg_color=PANEL)
        self._grid.pack(padx=10, pady=(0, 10))

        self._render()
        self.transient(parent)
        self.after(80, self._center_on_parent)
        self.after(150, self._safe_grab)

    def _safe_grab(self) -> None:
        with contextlib.suppress(Exception):
            self.grab_set()

    def _render(self) -> None:
        for child in self._grid.winfo_children():
            child.destroy()
        self._title.configure(text=self._view.strftime("%B %Y"))
        for col, name in enumerate(self.WEEKDAYS):
            ctk.CTkLabel(
                self._grid, text=name, width=34, text_color=MUTED, font=self._norm
            ).grid(row=0, column=col, padx=1, pady=1)
        weeks = _calendar.Calendar(firstweekday=0).monthdayscalendar(
            self._view.year, self._view.month
        )
        today = date.today()
        for row, week in enumerate(weeks, start=1):
            for col, day in enumerate(week):
                if day == 0:
                    continue
                picked = date(self._view.year, self._view.month, day)
                ctk.CTkButton(
                    self._grid, text=str(day), width=34, height=30, corner_radius=2,
                    fg_color=GOLD_DARK if picked == today else CARD,
                    hover_color=theme.GOLD_FAINT, text_color=TEXT, font=self._norm,
                    border_width=1, border_color=GOLD if picked == today else theme.GOLD_FAINT,
                    command=lambda d=picked: self._pick(d),
                ).grid(row=row, column=col, padx=1, pady=1)

    def _shift_month(self, delta: int) -> None:
        month = self._view.month - 1 + delta
        self._view = date(self._view.year + month // 12, month % 12 + 1, 1)
        self._render()

    def _prev(self) -> None:
        self._shift_month(-1)

    def _next(self) -> None:
        self._shift_month(1)

    def _pick(self, picked: date) -> None:
        # Hide now, but destroy a little later so customtkinter's own scheduled
        # callbacks (focus/lift) don't fire on an already-destroyed window.
        with contextlib.suppress(Exception):
            self.grab_release()
        self.withdraw()
        self.after(400, self.destroy)
        self.on_pick(picked)

    def _center_on_parent(self) -> None:
        with contextlib.suppress(Exception):
            self.update_idletasks()
            px, py = self.master.winfo_rootx(), self.master.winfo_rooty()
            pw = self.master.winfo_width()
            self.geometry(f"+{px + pw // 2 - self.winfo_width() // 2}+{py + 90}")


class IconEntry(ctk.CTkFrame):
    """Bordered search field with an image icon and a CTkEntry-compatible API."""

    def __init__(
        self,
        master,
        *,
        placeholder: str,
        width: int,
        font: ctk.CTkFont,
        icon: ctk.CTkImage | None,
    ) -> None:
        super().__init__(
            master,
            width=width,
            height=48,
            fg_color="#03101c",
            border_color=GOLD_DARK,
            border_width=1,
            corner_radius=3,
        )
        self.pack_propagate(False)
        self.icon_label = ctk.CTkLabel(
            self,
            text="" if icon else "⌕",
            image=icon,
            width=46,
            text_color=theme.TEXT_SOFT,
            fg_color="transparent",
        )
        self.icon_label.pack(side="left", padx=(7, 0), fill="y")
        self.entry = ctk.CTkEntry(
            self,
            placeholder_text=placeholder,
            height=44,
            font=font,
            fg_color="#03101c",
            border_width=0,
            text_color=TEXT,
            placeholder_text_color=MUTED,
            corner_radius=0,
        )
        self.entry.pack(side="left", fill="both", expand=True, padx=(0, 7), pady=2)

    def get(self) -> str:
        return self.entry.get()

    def delete(self, first, last=None) -> None:
        self.entry.delete(first, last)

    def insert(self, index, string) -> None:
        self.entry.insert(index, string)

    def bind(self, sequence=None, command=None, add=None):
        if hasattr(self, "entry"):
            if add is None:
                return self.entry.bind(sequence, command)
            return self.entry.bind(sequence, command, add)
        if add is None:
            return super().bind(sequence, command)
        return super().bind(sequence, command, add)

    def focus_set(self) -> None:
        self.entry.focus_set()


class ModeMenuButton(ctk.CTkButton):
    """Theme-matched game-mode selector that keeps its current value visible."""

    menu_is_open = False  # at most one can be, whichever button it belongs to

    def __init__(
        self,
        master,
        *,
        values: list[str],
        font: ctk.CTkFont,
        command,
        button_labels: dict[str, str] | None = None,
    ) -> None:
        self._on_select = command
        self._button_labels = dict(button_labels or {})
        self._value = tk.StringVar(master=master, value=values[0])
        self._menu = tk.Menu(
            master,
            tearoff=False,
            bg=PANEL,
            fg=TEXT,
            activebackground=NEUTRAL_HOVER,
            activeforeground=GOLD_BRIGHT,
            bd=1,
            relief=tk.SOLID,
            font=(theme.FONT_BODY, 11),
        )
        for value in values:
            self._menu.add_radiobutton(
                label=value,
                value=value,
                variable=self._value,
                command=lambda selected=value: self._select(selected),
            )
        super().__init__(
            master,
            text=self._button_text(values[0]),
            width=138,
            height=48,
            font=font,
            anchor="w",
            command=self._open_menu,
            **theme.button_style("neutral"),
        )

    def _button_text(self, value: str) -> str:
        return f"  {self._button_labels.get(value, value)}   ▾"

    def _open_menu(self) -> None:
        ModeMenuButton.menu_is_open = True
        try:  # returns once the menu is gone; Windows runs its own loop until then
            self._menu.tk_popup(self.winfo_rootx(), self.winfo_rooty() + self.winfo_height())
        finally:
            ModeMenuButton.menu_is_open = False

    def _select(self, value: str) -> None:
        self._value.set(value)
        self.configure(text=self._button_text(value))
        self._on_select(value)

    def set(self, value: str) -> None:
        self._value.set(value)
        self.configure(text=self._button_text(value))


class SwitchingLabel(ctk.CTkLabel):
    """A CTk label that reports text changes to its layout controller."""

    def __init__(self, master, *, on_text_change, **kwargs) -> None:
        self._on_text_change = None
        super().__init__(master, **kwargs)
        self._on_text_change = on_text_change

    def configure(self, require_redraw: bool = False, **kwargs) -> None:
        super().configure(require_redraw=require_redraw, **kwargs)
        if self._on_text_change is not None and "text" in kwargs:
            self._on_text_change(str(kwargs["text"]))

    def set_text_silently(self, text: str) -> None:
        callback = self._on_text_change
        self._on_text_change = None
        try:
            super().configure(text=text)
        finally:
            self._on_text_change = callback


class CanvasButtonProxy:
    """Small controller-compatible handle for a button drawn on a virtual list.

    The download controller historically receives a ``CTkButton`` and keeps that
    object while the worker thread runs.  Canvas rows do not own widgets, so this
    proxy preserves the tiny stateful part of that contract without recreating a
    hidden button for every result.
    """

    def __init__(self, surface: VirtualListCanvas, key: object) -> None:
        self.surface = surface
        self.key = key
        self._download_complete = False
        self._download_face_state = "normal"

    def configure(self, **_kwargs) -> None:
        self.surface.refresh()

    def winfo_exists(self) -> bool:
        return bool(
            self.surface.winfo_exists()
            and self.surface.contains_key(self.key)
        )


class VirtualListCanvas(tk.Frame):
    """A smooth, windowed list rendered by one native Tk Canvas.

    Only rows intersecting the viewport are materialised as Canvas items.  A
    fifty-result page therefore costs roughly the same as a ten-result page,
    instead of constructing 35--40 CTk widgets per row.  The class deliberately
    exposes the two private attributes used by the old scrollable-frame helpers
    so page/splitter code can migrate without a second layout rewrite.
    """

    def __init__(
        self,
        master,
        owner: Panel,
        renderer,
        *,
        row_height: int,
        background: str = PANEL,
    ) -> None:
        super().__init__(master, bg=background, bd=0, highlightthickness=0)
        self.owner = owner
        self.renderer = renderer
        self.row_height = max(1, int(row_height))
        self.items: list[object] = []
        self._keys: set[object] = set()
        self._offset = 0.0
        self._target_offset = 0.0
        self._scroll_job: str | None = None
        self._redraw_job: str | None = None
        self._scrollbar_requested = False
        self._dragging_scrollbar = False
        self._drag_thumb_offset = 0.0
        self._hit_regions: list[dict[str, object]] = []
        self._hover_key: object | None = None
        self._hover_leave = None
        self._hover_redraw = False
        self._last_size = (0, 0)
        self.canvas = tk.Canvas(
            self,
            bg=background,
            bd=0,
            highlightthickness=0,
            relief=tk.FLAT,
            cursor="arrow",
        )
        self.canvas.pack(fill="both", expand=True)
        # Compatibility with the former CTkScrollableFrame call sites.
        self._parent_frame = self
        self._parent_canvas = self
        self.canvas.bind("<Configure>", self._on_configure)
        self.canvas.bind("<MouseWheel>", self._on_mousewheel)
        self.canvas.bind("<ButtonPress-1>", self._on_button_press)
        self.canvas.bind("<B1-Motion>", self._on_button_drag)
        self.canvas.bind("<ButtonRelease-1>", self._on_button_release)
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)

    @property
    def hover_key(self) -> object | None:
        return self._hover_key

    def contains_key(self, key: object) -> bool:
        return key in self._keys

    def set_items(self, items, *, renderer=None, row_height: int | None = None) -> None:
        self.owner._disarm_hover()
        self._clear_hover()
        self.items = list(items)
        self._keys = {
            item.get("_canvas_key", index) if isinstance(item, dict) else index
            for index, item in enumerate(self.items)
        }
        if renderer is not None:
            self.renderer = renderer
        if row_height is not None:
            self.row_height = max(1, int(row_height))
        self._offset = 0.0
        self._target_offset = 0.0
        self.refresh(immediate=True)
        self.owner._schedule_stable_snapshot(260)

    def clear(self) -> None:
        self.set_items([])

    def show_scrollbar(self, visible: bool) -> None:
        self._scrollbar_requested = bool(visible)
        self.refresh()

    def refresh(self, *, immediate: bool = False) -> None:
        if not self.winfo_exists():
            return
        if self._redraw_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._redraw_job)
            self._redraw_job = None
        if immediate:
            self._redraw()
        else:
            self._redraw_job = self.after_idle(self._redraw)

    def _on_configure(self, event: tk.Event) -> None:
        size = (int(event.width), int(event.height))
        if size == self._last_size:
            return
        self._last_size = size
        self._clamp_offsets()
        self.refresh()

    def _max_offset(self) -> float:
        viewport = max(1, self.canvas.winfo_height())
        return float(max(0, len(self.items) * self.row_height - viewport))

    def _clamp_offsets(self) -> None:
        maximum = self._max_offset()
        self._offset = min(maximum, max(0.0, self._offset))
        self._target_offset = min(maximum, max(0.0, self._target_offset))

    def yview_moveto(self, fraction: float) -> None:
        maximum = self._max_offset()
        self._offset = self._target_offset = maximum * min(1.0, max(0.0, float(fraction)))
        self.refresh(immediate=True)

    def yview_scroll(self, number: int, what: str) -> None:
        amount = self.row_height if what == "units" else max(1, self.canvas.winfo_height() - 30)
        self._target_offset += int(number) * amount
        self._clamp_offsets()
        self._start_scroll_animation()

    def _on_mousewheel(self, event: tk.Event) -> str:
        self._clear_hover()
        self.owner._hide_roster_tip()
        steps = event.delta / 120 if event.delta else 0
        if not steps:
            return "break"
        # Accumulate wheel impulses, then ease toward the target at display rate.
        self._target_offset -= steps * max(48, round(self.row_height * 0.82))
        self._clamp_offsets()
        self._start_scroll_animation()
        return "break"

    def _start_scroll_animation(self) -> None:
        if self._scroll_job is None:
            self._scroll_job = self.after(16, self._animate_scroll)

    def _animate_scroll(self) -> None:
        self._scroll_job = None
        delta = self._target_offset - self._offset
        if abs(delta) < 0.75:
            self._offset = self._target_offset
            self.refresh(immediate=True)
            self.owner._schedule_stable_snapshot(220)
            return
        self._offset += delta * 0.38
        self.refresh(immediate=True)
        self._scroll_job = self.after(16, self._animate_scroll)

    def add_hitbox(
        self,
        bounds: tuple[float, float, float, float],
        command=None,
        *,
        cursor: str = "hand2",
        key: object | None = None,
        on_enter=None,
        on_leave=None,
        redraw_on_hover: bool = False,
    ) -> None:
        self._hit_regions.append(
            {
                "bounds": bounds,
                "command": command,
                "cursor": cursor,
                "key": key if key is not None else ("hitbox", *bounds),
                "on_enter": on_enter,
                "on_leave": on_leave,
                "redraw": bool(redraw_on_hover),
            }
        )

    def _hit_at(self, x: float, y: float):
        for region in reversed(self._hit_regions):
            x1, y1, x2, y2 = region["bounds"]
            if x1 <= x <= x2 and y1 <= y <= y2:
                return region
        return None

    def _set_hover_region(self, region) -> None:
        key = region["key"] if region is not None else None
        if key == self._hover_key:
            return
        old_leave = self._hover_leave
        redraw = self._hover_redraw or bool(region and region["redraw"])
        self._hover_key = key
        self._hover_leave = region["on_leave"] if region is not None else None
        self._hover_redraw = bool(region and region["redraw"])
        if callable(old_leave):
            old_leave()
        if region is not None and callable(region["on_enter"]):
            region["on_enter"]()
        if redraw:
            self.refresh(immediate=True)

    def _clear_hover(self) -> None:
        self._set_hover_region(None)

    def _on_leave(self, _event: tk.Event) -> None:
        self.canvas.configure(cursor="arrow")
        self._clear_hover()

    def _scrollbar_geometry(self) -> tuple[float, float, float, float] | None:
        height = self.canvas.winfo_height()
        total = len(self.items) * self.row_height
        if not self._scrollbar_requested or total <= height or height <= 1:
            return None
        track_top, track_bottom = 6.0, float(height - 6)
        track_height = max(1.0, track_bottom - track_top)
        thumb_height = max(38.0, track_height * height / total)
        travel = max(1.0, track_height - thumb_height)
        fraction = self._offset / max(1.0, total - height)
        thumb_top = track_top + travel * fraction
        return float(self.canvas.winfo_width() - 13), thumb_top, 8.0, thumb_height

    def _on_motion(self, event: tk.Event) -> None:
        hit = self._hit_at(event.x, event.y)
        self._set_hover_region(hit)
        over_scrollbar = event.x >= self.canvas.winfo_width() - 18 and self._scrollbar_geometry()
        cursor = hit["cursor"] if hit else "hand2" if over_scrollbar else "arrow"
        self.canvas.configure(cursor=cursor)

    def _on_button_press(self, event: tk.Event) -> str | None:
        geometry = self._scrollbar_geometry()
        if geometry and event.x >= self.canvas.winfo_width() - 18:
            _x, thumb_top, _width, thumb_height = geometry
            self._dragging_scrollbar = True
            if thumb_top <= event.y <= thumb_top + thumb_height:
                self._drag_thumb_offset = event.y - thumb_top
            else:
                self._drag_thumb_offset = thumb_height / 2
                self._move_thumb_to(event.y)
            return "break"
        hit = self._hit_at(event.x, event.y)
        if hit is not None and callable(hit["command"]):
            hit["command"]()
            return "break"
        return None

    def _on_button_drag(self, event: tk.Event) -> str | None:
        if not self._dragging_scrollbar:
            return None
        self._move_thumb_to(event.y)
        return "break"

    def _on_button_release(self, _event: tk.Event) -> str | None:
        if not self._dragging_scrollbar:
            return None
        self._dragging_scrollbar = False
        return "break"

    def _move_thumb_to(self, pointer_y: float) -> None:
        geometry = self._scrollbar_geometry()
        if geometry is None:
            return
        _x, _thumb_top, _width, thumb_height = geometry
        track_top = 6.0
        travel = max(1.0, self.canvas.winfo_height() - 12.0 - thumb_height)
        fraction = (pointer_y - self._drag_thumb_offset - track_top) / travel
        self._offset = self._target_offset = self._max_offset() * min(1.0, max(0.0, fraction))
        self.refresh(immediate=True)

    def _draw_background(self, width: int, height: int) -> None:
        photo = self.owner._canvas_photo("theme/surface-panel-tile.png")
        if photo is None:
            return
        tile_w, tile_h = max(1, photo.width()), max(1, photo.height())
        for y in range(0, height, tile_h):
            for x in range(0, width, tile_w):
                self.canvas.create_image(
                    x, y, anchor="nw", image=photo, tags=("list_dynamic", "list_background")
                )

    def _draw_scrollbar(self) -> None:
        geometry = self._scrollbar_geometry()
        if geometry is None:
            return
        x, thumb_top, width, thumb_height = geometry
        self.canvas.create_rectangle(
            x,
            5,
            x + width,
            self.canvas.winfo_height() - 5,
            fill=theme.BG_RAISED,
            outline="",
            tags="list_dynamic",
        )
        self.canvas.create_rectangle(
            x,
            thumb_top,
            x + width,
            thumb_top + thumb_height,
            fill=GOLD_DARK,
            outline=BRONZE,
            width=1,
            tags="list_dynamic",
        )

    @staticmethod
    def visible_window(
        offset: float, row_height: int, viewport_height: int, item_count: int
    ) -> tuple[int, int, float]:
        """Return ``first, stop, y`` for the rows intersecting one viewport."""

        if item_count <= 0 or row_height <= 0 or viewport_height <= 0:
            return 0, 0, 0.0
        offset = max(0.0, float(offset))
        first = min(item_count, int(offset // row_height))
        row_y = first * row_height - offset
        visible = math.ceil((viewport_height + row_height - row_y) / row_height)
        return first, min(item_count, first + max(1, visible)), row_y

    def _redraw(self) -> None:
        self._redraw_job = None
        if not self.winfo_exists():
            return
        canvas = self.canvas
        width, height = canvas.winfo_width(), canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        self._clamp_offsets()
        canvas.delete("list_dynamic")
        self._hit_regions.clear()
        self._draw_background(width, height)
        first, stop, row_y = self.visible_window(
            self._offset, self.row_height, height, len(self.items)
        )
        # One extra row above and below avoids gaps while eased scrolling moves.
        index = first
        while index < stop:
            self.renderer(self, self.items[index], row_y, self.row_height, width, index)
            row_y += self.row_height
            index += 1
        self._draw_scrollbar()


class Panel(ctk.CTk):
    def report_callback_exception(self, exc, val, tb) -> None:  # Tk's own hook
        """A Tk callback (a click, an ``after()`` job) raised. Tk only prints it
        to a console, which the packaged app does not have, so it went nowhere;
        record it, then let Tk do what it always did."""
        with contextlib.suppress(Exception):
            _log.error("Error in a window callback", exc_info=(exc, val, tb))
        with contextlib.suppress(Exception):
            super().report_callback_exception(exc, val, tb)

    def __init__(self, cfg: Config) -> None:
        super().__init__()
        self._ui_guard = uiguard.UiGuard(self)
        self._ui_guard.start()  # before the first worker thread
        with contextlib.suppress(Exception):
            _log.info("Panel opening: Tk %s, screen %dx%d, Tk scaling %.2f", tk.TkVersion,
                      self.winfo_screenwidth(), self.winfo_screenheight(),
                      float(self.tk.call("tk", "scaling")))
        self.cfg = cfg
        # 429 pauses outlive a restart (see ratelimit); a stale one is dropped here.
        ratelimit.configure(cfg.project_root / "data" / "rate-limits.json")
        self.title("AoE4 Replay Launcher")
        self._custom_chrome = sys.platform == "win32"
        self._window_maximized = False
        self._window_restore_geometry = "1672x941"
        self._window_restore_size = (1672, 941)
        self._window_min_size = (1180, 680)
        self._title_drag_origin: tuple[int, int, int, int] | None = None
        self._native_resize_active = False
        self._window_resize_origin: tuple[str, int, int, int, int, int, int] | None = None
        self._window_resize_pending: tuple[int, int, int, int] | None = None
        self._window_resize_deadzone_anchor: tuple[int, int] | None = None
        self._window_resize_last_pointer: tuple[int, int] | None = None
        self._window_resize_job: str | None = None
        self._window_transition_active = False
        self._window_transition_job: str | None = None
        self._window_rect_generation = 0
        self._resize_snapshot_active = False
        self._resize_snapshot_source: Image.Image | None = None
        self._resize_snapshot_photo: ImageTk.PhotoImage | None = None
        self._resize_snapshot_fill_item: int | None = None
        self._resize_snapshot_item: int | None = None
        self._resize_snapshot_edge = ""
        self._resize_snapshot_finish_job: str | None = None
        self._resize_hold_reflow_job: str | None = None
        self._resize_responsive_pending = False
        self._stable_snapshot_source: Image.Image | None = None
        self._stable_snapshot_photo: ImageTk.PhotoImage | None = None
        self._stable_snapshot_size = (0, 0)
        self._stable_snapshot_job: str | None = None
        self._stable_snapshot_busy = False
        self._native_resize_cursor_widget: tk.Misc | None = None
        self._native_resize_cursor_previous = ""
        self._native_resize_cursor_applied = ""
        self._native_hwnd = 0
        self._chrome_restore_pending = False
        if self._custom_chrome:
            self.overrideredirect(True)
        self._apply_window_icon()
        left, top, right, bottom = self._work_area()
        initial_width = min(1672, right - left)
        initial_height = min(941, bottom - top)
        initial_x = left + max(0, (right - left - initial_width) // 2)
        initial_y = top + max(0, (bottom - top - initial_height) // 2)
        initial_geometry = (
            f"{initial_width}x{initial_height}+{initial_x}+{initial_y}"
        )
        self._window_restore_geometry = initial_geometry
        self.geometry(initial_geometry)
        self.minsize(*self._window_min_size)
        ctk.set_appearance_mode("dark")

        self._searching = False
        self._playing = False
        self._closed_hidden = False  # closed by the user, waiting for the game to end
        self._ignore_update = False  # the user chose to play with a game update waiting
        self._game_running = False  # AoE4 open per the Steam registry -> lock actions
        self._game_open_notice = False  # the red "close the game" line is on screen
        self._game_watcher = None  # event-driven watcher of the Steam "running" value
        self._downloading = False  # a replay download is running -> block a second
        self._cancel_event: threading.Event | None = None  # set while a download runs
        self._play_buttons: list[ctk.CTkButton] = []
        self._dl_files: list[Path] = []  # all downloaded replays, newest-first (paged)
        self._dl_page = 1  # currently shown page of the downloaded-replays list
        self._dl_buttons: list[object] = []  # live CTk/canvas Download controllers
        self._canvas_download_states: dict[int, str] = {}
        self._info_fetching: set[int] = set()
        # "Don't show again" on the paused-match notice: for this run only.
        self._pause_notice_hidden = False
        self._dl_view: list[Path] = []  # the downloaded replays the search lets through
        self._dl_search_job: str | None = None
        # Details aoe4world couldn't give: game id -> monotonic time to ask again
        # (inf for "no such game"). Without it every list refresh asked again.
        self._info_failed: dict[int, float] = {}
        # At most this many detail requests at once (a page can need 50).
        self._info_slots = threading.BoundedSemaphore(INFO_PARALLEL)
        # The match-service fallback for games aoe4world doesn't know: one at a time.
        self._match_service_slots = threading.BoundedSemaphore(MATCH_SERVICE_PARALLEL)
        self._stamp_cache: dict[tuple, datetime] = {}  # (path, mtime, size) -> replay time
        self._match_id_cache: dict[tuple, int | None] = {}  # (path, mtime, size) -> match id
        # Match id -> its replay in the downloads folder, rebuilt on every refresh.
        self._downloaded_ids: dict[int, Path] = {}
        self._info_cache: dict[int, dict] = self._load_match_info()  # persisted across runs
        # scrolling any list dismisses an open roster tooltip — a prime way it could
        # otherwise be stranded (a canvas scroll doesn't fire <Leave> on the moved name)
        self.bind_all("<MouseWheel>", self._route_match_mousewheel, add="+")
        self._images: dict[tuple[str, tuple[int, int]], ctk.CTkImage] = {}
        self._hover_images: dict[tuple[str, tuple[int, int]], ctk.CTkImage] = {}
        self._texture_photos: dict[str, tk.PhotoImage] = {}
        self._canvas_photos: dict[tuple[str, tuple[int, int] | None, bool], tk.PhotoImage] = {}
        self._canvas_hover_photos: dict[tuple[str, tuple[int, int]], tk.PhotoImage] = {}
        self._canvas_disabled_photos: dict[tuple[str, tuple[int, int]], tk.PhotoImage] = {}
        self._canvas_fonts: dict[tuple[str, int, str], ctk.CTkFont] = {}
        self._country_sources: dict[str, Image.Image] = {}
        self._country_images: dict[str, ctk.CTkImage] = {}
        self._country_failures: set[str] = set()
        # Bumped per name search, one count per list (each tab its own): a newer
        # search supersedes an older one in the same tab only. A single shared
        # count let a search in one tab drop another tab's results, leaving that
        # tab "Searching…" with Search disabled for good.
        self._suggest_tokens: dict[int, int] = {}
        # Per list showing names: the page, and what _render_suggestions needs.
        self._names_shown: dict[int, tuple[int, tuple]] = {}
        self._info_window: ctk.CTkToplevel | None = None
        self._active_tab = "Profile games"
        self._hover_armed_at = 0.0  # no tip may open before this monotonic time
        # profile-games tab paging state
        # Custom tab: one profile, one unpaginated server-capped list.
        self._cg_profile: int | None = None
        self._cg_searching = False
        self._pg_profile: int | None = None
        self._pg_page = 0  # currently displayed page
        self._pg_start_page = 1  # first page of the view (date-jump aware); Prev stops here
        self._pg_total: int | None = None
        # page-navigation cache: page -> (summaries, raw_count). Only the current
        # page's cards ever exist on screen (widgets are the scarce resource; the
        # summary data is cheap), which keeps Windows handle use bounded.
        self._pg_page_cache: dict[int, tuple[list[dict], int]] = {}
        self._pg_searching = False
        self._pg_since: str | None = None  # API server-side lower bound (YYYY-MM-DD)
        self._pg_until: date | None = None  # client-side upper bound
        self._pg_mode: str | None = None  # server-side leaderboard filter (rm_1v1, qm_ffa, …)
        self._pg_civ: str | None = None  # server-side civilization filter (french, …)
        self._h2h_ids: tuple[int, int] | None = None
        self._h2h_page = 0  # currently displayed h2h page
        self._h2h_start_page = 1
        self._h2h_total: int | None = None
        self._h2h_page_cache: dict[int, tuple[list[dict], int]] = {}
        self._h2h_since: str | None = None
        self._h2h_until: date | None = None
        self._h2h_mode: str | None = None  # server-side leaderboard filter
        self._h2h_civ: str | None = None  # server-side civ filter (Player 1's civ)
        self._split_initialized = False
        self._split_min_main_height = 380
        self._split_min_download_height = 150
        self._split_ratio = 678 / 941
        self._split_last_height = 0  # previous tick's splitter height (settle check)
        self._split_attempts = 0  # safety cap so a never-settling size still places
        self._grip_drag_offset = 0
        self._grip_target_y = 0
        self._responsive_repaint_job: str | None = None
        self._notification_texts = {"status": "", "notify": ""}
        self._active_notification_channel: str | None = None
        self._notice_canvas_items: dict[int, tuple[ctk.CTkFrame, tk.Canvas, int]] = {}
        # The "still working" marker drawn beside the notification while a long
        # operation runs (see _notice_spin_tick). One item per notice surface,
        # created lazily next to that surface's text item.
        self._notice_spin_items: dict[int, int] = {}
        self._notice_counter_items: dict[int, int] = {}  # see _draw_notice_counter
        self._notice_spin_job: str | None = None
        self._notice_spin_step = 0
        self._notice_fill = MUTED
        self._playing_name = ""
        self._cancel_visible = False

        # restore mods if a previous session was force-closed while a replay ran
        # Each step is best-effort: a failure is logged and the panel opens anyway.
        def startup_step(name: str, step: Callable[[], object]) -> None:
            try:
                step()
            except Exception:  # noqa: BLE001
                _log.warning("Startup step failed: %s", name, exc_info=True)

        startup_step("recover mods", lambda: launch.recover_user_mods(self.cfg))
        # if the app was moved/updated, re-point the persistent Steam shim at the live exe
        startup_step("refresh the Steam shim path", lambda: launch.heal_wrapper_paths(self.cfg))
        # drop an orphaned replay request from a crashed session, so a stale request
        # can't make a later normal Play open the wrong (old) build
        startup_step("clear an old replay request",
                     lambda: launch._clear_active_replay_request(self.cfg))
        # drop composed builds left over from previous sessions (keeps saved ones)
        startup_step("build cache cleanup", lambda: buildcache.cleanup(self.cfg))
        # also sweep transient restore/download scratch dirs every launch — with the
        # build cache reconstructions are rarer, so they'd otherwise pile up
        startup_step("work folder cleanup", lambda: service.clean_workspace(self.cfg))
        self._empty_trash()
        self._keep_asked: set[str] = set()  # builds we've offered to keep this session
        # clean unsaved composed builds when the panel closes too (frees disk sooner;
        # buildcache.cleanup itself skips while a game is running)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        if self._custom_chrome:
            self.bind("<Map>", self._restore_chrome_after_minimize, add="+")
            self.bind(
                "<Visibility>", self._restore_chrome_after_minimize, add="+"
            )
            # CustomTkinter fills the top-level with nested native child HWNDs.
            # bind_all guarantees the invisible outer resize target is observed
            # whichever child happens to be under the pointer.
            self.bind_all("<Motion>", self._update_native_resize_cursor, add="+")
            self.bind_all(
                "<ButtonPress-1>", self._begin_native_window_resize, add="+"
            )
            self.bind_all("<B1-Motion>", self._drag_native_window_resize, add="+")
            self.bind_all(
                "<ButtonRelease-1>", self._finish_native_window_resize, add="+"
            )

        self._build_ui()
        self.bind_all(
            "<KeyRelease>",
            lambda _event: self._schedule_stable_snapshot(260),
            add="+",
        )
        self.bind_all(
            "<ButtonRelease-1>",
            lambda _event: self._schedule_stable_snapshot(260),
            add="+",
        )
        self._compact_layout: bool | None = None
        self._responsive_signature: tuple[bool, bool, int, int] | None = None
        self.bind("<Configure>", self._on_responsive_layout, add="+")
        if self._custom_chrome:
            self.after(40, self._expose_in_taskbar)
        self.refresh_downloads()
        self._schedule_stable_snapshot(600)
        # learn builds released while the panel was closed (background, best-effort)
        threading.Thread(
            target=lambda: service.sync_build_map(self.cfg), daemon=True
        ).start()
        # check for a newer app release in the background (Velopack auto-update)
        threading.Thread(target=self._check_for_updates, daemon=True).start()
        self.after(1200, lambda: startup_notice.show(self))
        self._start_game_watch()  # lock Play/Delete while AoE4 is open (registry watch)
        # Minimizing the window drops an open roster tip. The handler sees every
        # child's <Unmap> too (the toplevel's tag is on all of them), so it acts
        # only on the window's own.
        self.bind(
            "<Unmap>",
            lambda event: self._hide_roster_tip() if event.widget is self else None,
            add="+",
        )

    # ---- Steam sign-in ----------------------------------------------------

    def _prompt_steam_login(self, on_success=None) -> None:
        win = theme.Dialog(self)
        win.title("Connect your Steam account")
        win.resizable(False, False)
        win.configure(fg_color=BG)
        win.transient(self)
        # Center over the main window (like the other modals) instead of the
        # window manager's default top-left placement.
        win.update_idletasks()
        login_width, login_height = 500, 630
        cx = self.winfo_rootx() + (self.winfo_width() - login_width) // 2
        cy = self.winfo_rooty() + (self.winfo_height() - login_height) // 2
        win.geometry(
            f"{login_width}x{login_height}+{max(cx, 0)}+{max(cy, 0)}"
        )
        win.after(200, win.grab_set)
        win.protocol("WM_DELETE_WINDOW", self._close_login)  # the X just closes this dialog
        self._login_win = win
        self._login_on_success = on_success
        self._login_cancel = threading.Event()
        self._awaiting_guard = False
        self._qr_image = None  # keep a reference so the CTkImage isn't garbage-collected

        shell = ctk.CTkFrame(win, **theme.panel_style(strong=True))
        shell.pack(fill="both", expand=True, padx=8, pady=8)
        login_title_image = self._gold_text_image("CONNECT YOUR STEAM ACCOUNT", 18)
        login_title_size = login_title_image.cget("size")
        ctk.CTkLabel(
            shell,
            text="",
            image=login_title_image,
            width=login_title_size[0],
            height=login_title_size[1],
            fg_color="transparent",
        ).pack(pady=(22, 2))
        theme.OrnateRule(shell, bg=PANEL, color=GOLD_DARK, height=12).pack(
            fill="x", padx=24
        )
        ctk.CTkLabel(
            shell,
            text="Replays only play on the exact build they were recorded on, so the\n"
                 "tool downloads that build from Steam using your own account.",
            text_color=MUTED, font=self.font_meta, justify="center",
        ).pack(pady=(0, 10))

        # Swappable area: the QR view or the username/password view live here.
        self._login_body = ctk.CTkFrame(shell, fg_color="transparent")
        self._login_body.pack(fill="both", expand=True, padx=20)

        self._login_status = ctk.CTkLabel(
            shell, text="", text_color=MUTED, font=self.font_meta,
            justify="center", wraplength=400,
        )
        self._login_status.pack(pady=(6, 6))

        ctk.CTkButton(
            shell, text="Why is this needed?", width=170, height=34, font=self.font_meta,
            command=self._show_steam_privacy,
            **theme.button_style("neutral"),
        ).pack(pady=(0, 16))

        self._login_show_qr()

    def _login_set_status(self, text: str, color: str) -> None:
        with contextlib.suppress(Exception):
            self._login_status.configure(text=text, text_color=color)

    def _clear_login_body(self) -> None:
        for child in self._login_body.winfo_children():
            child.destroy()

    # ---- QR sign-in (default) --------------------------------------------

    def _login_show_qr(self) -> None:
        self._login_cancel.set()  # stop any previous sign-in attempt
        self._login_cancel = threading.Event()
        self._awaiting_guard = False
        self._clear_login_body()

        ctk.CTkLabel(
            self._login_body,
            text="Scan this with the Steam Mobile App and approve the sign-in.",
            text_color=TEXT, font=self.font_normal, justify="center", wraplength=400,
        ).pack(pady=(4, 10))
        self._qr_label = ctk.CTkLabel(
            self._login_body, text="Preparing QR code…", text_color=MUTED,
            font=self.font_meta, width=259, height=259,
        )
        self._qr_label.pack(pady=4)
        ctk.CTkButton(
            self._login_body, text="Use username & password instead",
            width=260, height=38, font=self.font_bold,
            command=self._login_show_password,
            **theme.button_style("neutral"),
        ).pack(pady=(14, 4))

        self._login_set_status("Waiting for you to scan the code…", GREEN)
        self._login_start_qr()

    def _login_start_qr(self) -> None:
        cancel = self._login_cancel

        def on_qr(matrix) -> None:
            self.after(0, lambda m=matrix: self._login_render_qr(m))

        def on_approved() -> None:
            self.after(0, lambda: self._login_set_status("Approved! Finishing sign-in…", GREEN))

        def worker() -> None:
            error = None
            account = None
            try:
                account = service.steam_login_qr(self.cfg, on_qr, on_approved, cancel)
            except Exception as exc:  # noqa: BLE001 - report sign-in failures
                error = str(exc)
                if not cancel.is_set():
                    _log.warning("QR sign-in failed", exc_info=True)
            if cancel.is_set():
                _log.info("QR sign-in abandoned (dialog closed or switched to password)")
                return  # dialog was closed or switched to password — ignore
            self.after(0, lambda: self._login_qr_done(error, account))

        threading.Thread(target=worker, daemon=True).start()

    def _login_render_qr(self, matrix) -> None:
        try:
            img = steamqr.render_image(matrix, scale=7).convert("RGB")
            self._qr_image = ctk.CTkImage(img, size=(img.width, img.height))
            self._qr_label.configure(image=self._qr_image, text="")
        except Exception:  # noqa: BLE001 - the dialog may have closed meanwhile
            _log.warning("Could not show the sign-in QR code", exc_info=True)

    def _login_qr_done(self, error: str | None, account: str | None) -> None:
        if not error:
            self._connect_succeeded(account or "")
            return
        self._clear_login_body()
        ctk.CTkLabel(
            self._login_body, text="The QR sign-in didn't complete.",
            text_color=TEXT, font=self.font_normal,
        ).pack(pady=(24, 10))
        ctk.CTkButton(
            self._login_body, text="Show a new QR code", width=240, height=40,
            font=self.font_bold, command=self._login_show_qr,
            **theme.button_style("primary"),
        ).pack(pady=6)
        ctk.CTkButton(
            self._login_body, text="Use username & password instead", width=240, height=38,
            font=self.font_bold, command=self._login_show_password,
            **theme.button_style("neutral"),
        ).pack(pady=6)
        self._login_set_status(error, LOSS)

    # ---- Username / password fallback ------------------------------------

    def _login_show_password(self) -> None:
        self._login_cancel.set()  # stop the QR attempt
        self._login_cancel = threading.Event()
        self._awaiting_guard = False
        self._clear_login_body()

        self._login_user = ctk.CTkEntry(
            self._login_body, placeholder_text="Username", width=300, height=42,
            font=self.font_normal, **theme.entry_style(),
        )
        self._login_user.pack(pady=6)
        self._login_pass = ctk.CTkEntry(
            self._login_body, placeholder_text="Password", show="*", width=300, height=42,
            font=self.font_normal, **theme.entry_style(),
        )
        self._login_pass.pack(pady=6)
        # Steam Guard code field — created hidden, revealed only when Steam asks.
        self._login_guard = ctk.CTkEntry(
            self._login_body, placeholder_text="Code", width=300, height=42,
            font=self.font_normal, **theme.entry_style(),
        )

        self._login_btnrow = ctk.CTkFrame(self._login_body, fg_color="transparent")
        self._login_btnrow.pack(pady=(12, 0))
        ctk.CTkButton(
            self._login_btnrow, text="Back to QR", width=145, height=42, font=self.font_bold,
            command=self._login_show_qr,
            **theme.button_style("neutral"),
        ).pack(side="left", padx=6)
        self._login_btn = ctk.CTkButton(
            self._login_btnrow, text="Connect", width=145, height=42, font=self.font_bold,
            command=self._connect_steam,
            **theme.button_style("primary"),
        )
        self._login_btn.pack(side="left", padx=6)
        self._login_user.after(250, self._login_user.focus)
        self._login_pass.bind("<Return>", lambda _e: self._connect_steam())
        self._login_guard.bind("<Return>", lambda _e: self._connect_steam())
        self._login_set_status("Your password is sent only to Steam and never saved.", MUTED)

    def _connect_steam(self) -> None:
        if self._awaiting_guard:  # waiting for a 2FA code -> submit it
            code = self._login_guard.get().strip()
            if not code:
                return
            self._awaiting_guard = False
            self._guard_code = code
            self._login_btn.configure(state="disabled")
            self._login_guard.configure(state="disabled")
            self._login_set_status("Verifying…", GREEN)
            self._guard_event.set()
            return

        username = self._login_user.get().strip()
        password = self._login_pass.get()
        if not username or not password:
            self._login_set_status("Enter your username and password.", LOSS)
            return
        for widget in (self._login_btn, self._login_user, self._login_pass):
            widget.configure(state="disabled")
        self._login_set_status("Connecting to Steam…", GREEN)
        cancel = self._login_cancel

        def worker() -> None:
            error = None
            try:
                service.steam_login(self.cfg, username, password, self._on_2fa, cancel)
            except Exception as exc:  # noqa: BLE001 - report sign-in failures
                error = str(exc)
                if not cancel.is_set():
                    # The traceback holds code lines, never the password's value.
                    _log.warning("Password sign-in failed", exc_info=True)
            if cancel.is_set():
                _log.info("Password sign-in abandoned (dialog closed)")
                return
            self.after(0, lambda: self._connect_done(error, username))

        threading.Thread(target=worker, daemon=True).start()

    def _on_2fa(self, kind: str, email: str | None, incorrect: bool) -> str | None:
        """Called from the sign-in worker thread for each Steam Guard challenge.

        For a phone push there is nothing to type, so we only update the UI and
        return ``None``; for an authenticator/email code we reveal the field and
        block until the user submits it.
        """
        if kind == "confirm":
            self.after(0, lambda: self._login_set_status(
                "Check your phone: approve the sign-in in your Steam Mobile App.", GREEN
            ))
            return None
        self._guard_event = threading.Event()
        self._guard_code = None
        self.after(0, lambda: self._show_guard_field(kind, email, incorrect))
        self._guard_event.wait()
        return self._guard_code

    def _show_guard_field(self, kind: str, email: str | None, incorrect: bool) -> None:
        self._awaiting_guard = True
        if not self._login_guard.winfo_ismapped():
            self._login_guard.pack(pady=6, before=self._login_btnrow)
        self._login_guard.configure(state="normal")
        self._login_guard.delete(0, "end")
        if kind == "email":
            where = f" sent to {email}" if email else " sent to your email"
            msg = f"Enter the Steam Guard code{where}."
            self._login_guard.configure(placeholder_text="Email code")
        else:  # device / authenticator
            msg = "Enter the 6-digit code from your Steam Mobile App authenticator."
            self._login_guard.configure(placeholder_text="Authenticator code")
        if incorrect:
            msg = "That code wasn't accepted. " + msg
        self._login_btn.configure(state="normal", text="Submit code")
        self._login_set_status(msg, LOSS if incorrect else GREEN)
        self._login_guard.focus()

    def _connect_done(self, error: str | None, username: str) -> None:
        self._awaiting_guard = False
        if error:
            for widget in (self._login_btn, self._login_user, self._login_pass):
                with contextlib.suppress(Exception):
                    widget.configure(state="normal")
            with contextlib.suppress(Exception):
                self._login_btn.configure(text="Connect")
                self._login_guard.delete(0, "end")
                self._login_guard.pack_forget()
            self._login_set_status("Sign-in failed.", LOSS)
            self._error("Steam sign-in", error)  # show the real reason
            return
        self._connect_succeeded(username)

    def _connect_succeeded(self, username: str) -> None:
        _log.info("Steam connected%s", "" if username else " (no account name to save)")
        if username:
            config.set_steam_username(self.cfg.project_root, username)  # for silent downloads
            self.cfg = config.load()
        self._close_login()
        if self._login_on_success is not None:
            self._login_on_success()

    def _close_login(self) -> None:
        with contextlib.suppress(Exception):
            self._login_cancel.set()  # kill any running DepotDownloader sign-in
        # If a worker is blocked waiting for a 2FA code, release it as cancelled so
        # the thread doesn't hang forever on a window that no longer exists.
        self._awaiting_guard = False
        self._guard_code = None
        with contextlib.suppress(Exception):
            self._guard_event.set()
        with contextlib.suppress(Exception):
            self._login_win.grab_release()
            self._login_win.destroy()

    def _show_steam_privacy(self) -> None:
        self._info(
            "Why is this needed?",
            "Replays only play on the exact game build they were recorded on, so the "
            "tool downloads that historical build from Steam — which needs you to sign "
            "in with your own Steam account that owns the game.\n\n"
            "The easiest way is the QR code: scan it in the Steam Mobile App and approve "
            "— nothing is typed. You can also use a username and password instead.\n\n"
            "Everything stays on your PC:\n\n"
            "• Signing in goes through Steam's own official downloader. With QR no "
            "password is entered at all; with a password it is sent only to Steam to "
            "sign in once and is never written to disk or shared.\n\n"
            "• Only Steam's remembered-login token and your Steam account name are "
            "cached locally (in config.local.toml) so future downloads are silent.\n\n"
            "• This is the normal way open-source tools download game files you "
            "already own.",
        )

    # ---- custom window chrome --------------------------------------------

    def _native_window_handle(self) -> int:
        """Return Tk's real top-level HWND instead of its child drawing HWND."""

        if self._native_hwnd:
            with contextlib.suppress(Exception):
                if ctypes.windll.user32.IsWindow(ctypes.c_void_p(self._native_hwnd)):
                    return self._native_hwnd
        self.update_idletasks()
        child = int(self.winfo_id())
        if not self._custom_chrome:
            self._native_hwnd = child
            return self._native_hwnd
        parent = int(ctypes.windll.user32.GetParent(child))
        self._native_hwnd = parent or child
        return self._native_hwnd

    def _expose_in_taskbar(self) -> None:
        """Expose the custom window normally and enable Windows-native sizing."""

        if not self._custom_chrome or not self.winfo_exists():
            return
        with contextlib.suppress(Exception):
            hwnd = self._native_window_handle()
            user32 = ctypes.windll.user32
            # Keep the captionless AoE frame free of the native sizing border.
            # WS_THICKFRAME is enabled only for the duration of an actual edge
            # drag and removed as soon as Windows exits its sizing loop.
            style = int(user32.GetWindowLongW(hwnd, -16))
            user32.SetWindowLongW(hwnd, -16, style & ~0x00040000)  # WS_THICKFRAME
            # Windows 11 otherwise paints its own light activation border around
            # WS_THICKFRAME. Suppress that second frame and keep square corners;
            # the AoE artwork remains the only visible window outline.
            with contextlib.suppress(Exception):
                dwmapi = ctypes.windll.dwmapi
                no_rounding = ctypes.c_int(1)  # DWMWCP_DONOTROUND
                dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd),
                    33,  # DWMWA_WINDOW_CORNER_PREFERENCE
                    ctypes.byref(no_rounding),
                    ctypes.sizeof(no_rounding),
                )
                no_border = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
                dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(hwnd),
                    34,  # DWMWA_BORDER_COLOR
                    ctypes.byref(no_border),
                    ctypes.sizeof(no_border),
                )
            ex_style = int(user32.GetWindowLongW(hwnd, -20))
            # A frameless Tk window can acquire WS_EX_TOPMOST while its native
            # styles are being rebuilt.  Clear it explicitly so fullscreen and
            # foreground applications are allowed to cover the launcher.
            ex_style = (ex_style | 0x00040000) & ~(0x00000080 | 0x00000008)
            user32.SetWindowLongW(hwnd, -20, ex_style)
            set_window_pos = user32.SetWindowPos
            set_window_pos.argtypes = (
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            )
            set_window_pos.restype = ctypes.c_int
            set_window_pos(
                ctypes.c_void_p(hwnd),
                ctypes.c_void_p(-2),  # HWND_NOTOPMOST
                0,
                0,
                0,
                0,
                0x0033,  # NOSIZE | NOMOVE | NOACTIVATE | FRAMECHANGED
            )

    def _bind_titlebar_drag(self, *widgets: tk.Misc) -> None:
        for widget in widgets:
            widget.bind("<ButtonPress-1>", self._start_title_drag, add="+")
            widget.bind("<B1-Motion>", self._drag_titlebar, add="+")
            widget.bind("<Double-Button-1>", lambda _event: self._toggle_maximize_window(), add="+")

    def _header_art_press(self, event: tk.Event) -> str | None:
        """Route clicks on chrome painted directly into the panorama asset."""

        if event.y <= 65:
            if 1362 <= event.x < 1404:
                self._show_info()
                return "break"
            if 1437 <= event.x < 1483:
                self._minimize_window()
                return "break"
            if 1483 <= event.x < 1538:
                self._toggle_maximize_window()
                return "break"
            if event.x >= 1538:
                self._on_close()
                return "break"
        self._start_title_drag(event)
        return None

    def _header_art_double_click(self, event: tk.Event) -> str | None:
        if event.y <= 65 and (
            1362 <= event.x < 1404 or event.x >= 1437
        ):
            return "break"
        self._toggle_maximize_window()
        return "break"

    def _start_title_drag(self, event: tk.Event) -> None:
        if self._native_resize_active:
            return
        if self._window_maximized:
            if not self._begin_window_transition():
                return
            ratio = (event.x_root - self.winfo_rootx()) / max(1, self.winfo_width())
            self._restore_window(stabilize=False)
            self.update_idletasks()
            x = int(event.x_root - self.winfo_width() * ratio)
            y = max(0, event.y_root - 24)
            self.geometry(f"+{x}+{y}")
        self._title_drag_origin = (
            event.x_root,
            event.y_root,
            self.winfo_x(),
            self.winfo_y(),
        )

    def _drag_titlebar(self, event: tk.Event) -> None:
        if self._title_drag_origin is None:
            return
        sx, sy, wx, wy = self._title_drag_origin
        self.geometry(f"+{wx + event.x_root - sx}+{wy + event.y_root - sy}")

    def _minimize_window(self) -> None:
        if not self._custom_chrome:
            self.iconify()
            return
        self._cancel_window_resize()
        self._begin_resize_snapshot()
        try:
            hwnd = self._native_window_handle()
            user32 = ctypes.windll.user32
            user32.ShowWindowAsync.argtypes = (ctypes.c_void_p, ctypes.c_int)
            user32.ShowWindowAsync.restype = ctypes.c_int
            self._chrome_restore_pending = True
            # Async on purpose. ShowWindow would deliver Tk's <Unmap> bindings
            # before it returns, inside this ctypes call, where tkinter has no
            # thread state to restore: Python then aborts the whole process.
            user32.ShowWindowAsync(ctypes.c_void_p(hwnd), 6)  # SW_MINIMIZE
        except Exception:
            self._chrome_restore_pending = False
            self.iconify()

    def _restore_chrome_after_minimize(self, _event: tk.Event | None = None) -> None:
        if not self._custom_chrome or not self._chrome_restore_pending:
            return
        with contextlib.suppress(Exception):
            if ctypes.windll.user32.IsIconic(
                ctypes.c_void_p(self._native_window_handle())
            ):
                return
        if self.state() == "iconic":
            return
        self._chrome_restore_pending = False
        # The HWND and every Tk child remained mapped while minimized.  A small,
        # asynchronous invalidation is enough; rebuilding override-redirect
        # chrome here remapped the full widget tree and caused the visible stall.
        if self._resize_snapshot_active:
            self.after(24, self._finish_resize_snapshot)
        self._schedule_window_repaint(delay=16)

    def _work_area(self) -> tuple[int, int, int, int]:
        if self._custom_chrome:
            class Rect(ctypes.Structure):
                _fields_ = [
                    ("left", ctypes.c_long),
                    ("top", ctypes.c_long),
                    ("right", ctypes.c_long),
                    ("bottom", ctypes.c_long),
                ]

            class MonitorInfo(ctypes.Structure):
                _fields_ = [
                    ("cbSize", ctypes.c_ulong),
                    ("rcMonitor", Rect),
                    ("rcWork", Rect),
                    ("dwFlags", ctypes.c_ulong),
                ]

            # Maximise against the monitor that actually contains this window.
            # SystemParametersInfoW returns only the primary work area, which made
            # a secondary-monitor window jump, overflow, or stop short at random.
            with contextlib.suppress(Exception):
                user32 = ctypes.windll.user32
                user32.MonitorFromWindow.argtypes = (ctypes.c_void_p, ctypes.c_uint)
                user32.MonitorFromWindow.restype = ctypes.c_void_p
                user32.GetMonitorInfoW.argtypes = (
                    ctypes.c_void_p,
                    ctypes.POINTER(MonitorInfo),
                )
                user32.GetMonitorInfoW.restype = ctypes.c_int
                monitor = user32.MonitorFromWindow(
                    ctypes.c_void_p(self._native_window_handle()), 2
                )  # MONITOR_DEFAULTTONEAREST
                info = MonitorInfo()
                info.cbSize = ctypes.sizeof(MonitorInfo)
                if monitor and user32.GetMonitorInfoW(
                    ctypes.c_void_p(monitor), ctypes.byref(info)
                ):
                    work = info.rcWork
                    return work.left, work.top, work.right, work.bottom

            rect = Rect()
            with contextlib.suppress(Exception):
                if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                    return rect.left, rect.top, rect.right, rect.bottom
        return 0, 0, self.winfo_screenwidth(), self.winfo_screenheight()

    def _set_window_rect(self, width: int, height: int, x: int, y: int) -> None:
        """Apply size and position atomically to Tk and the native HWND."""

        spec = self._window_geometry_spec(width, height, x, y)
        self.geometry(spec)
        if self._custom_chrome:
            with contextlib.suppress(Exception):
                user32 = ctypes.windll.user32
                user32.SetWindowPos(
                    ctypes.c_void_p(self._native_window_handle()),
                    None,
                    int(x),
                    int(y),
                    int(width),
                    int(height),
                    0x0014,  # SWP_NOZORDER | SWP_NOACTIVATE
                )

    @staticmethod
    def _centered_window_rect(
        width: int,
        height: int,
        work_area: tuple[int, int, int, int],
        min_size: tuple[int, int],
    ) -> tuple[int, int, int, int]:
        """Clamp a restored window to one monitor and centre it there."""

        left, top, right, bottom = work_area
        available_width = max(1, right - left)
        available_height = max(1, bottom - top)
        min_width, min_height = min_size
        width = min(available_width, max(min_width, int(width)))
        height = min(available_height, max(min_height, int(height)))
        x = left + (available_width - width) // 2
        y = top + (available_height - height) // 2
        return width, height, x, y

    def _begin_window_transition(self) -> bool:
        """Serialise custom-chrome maximize/restore requests.

        Windows emits both press and double-click messages during a rapid title
        interaction.  Without this guard a maximize can immediately be undone by
        the second message while Tk is still applying the first geometry.
        """

        if self._window_transition_active:
            return False
        self._window_transition_active = True
        if self._window_transition_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._window_transition_job)
        # Screenshot capture can fail on a protected/transitioning desktop.  This
        # fail-safe prevents that exceptional path from leaving the lock engaged.
        self._window_transition_job = self.after(500, self._end_window_transition)
        return True

    def _end_window_transition(self) -> None:
        job = self._window_transition_job
        self._window_transition_job = None
        self._window_transition_active = False
        if job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(job)

    def _set_window_rect_stably(
        self, width: int, height: int, x: int, y: int
    ) -> None:
        """Apply one native window rectangle and verify it after Tk's idle pass."""

        target = (int(width), int(height), int(x), int(y))
        self._window_rect_generation += 1
        generation = self._window_rect_generation
        self._set_window_rect(*target)

        def reassert() -> None:
            if generation != self._window_rect_generation or not self.winfo_exists():
                return
            actual = (
                self.winfo_width(),
                self.winfo_height(),
                self.winfo_x(),
                self.winfo_y(),
            )
            if actual != target:
                self._set_window_rect(*target)

        self.after_idle(reassert)
        self.after(72, reassert)

    def _toggle_maximize_window(self) -> None:
        if not self._begin_window_transition():
            return
        if self._window_maximized:
            self._restore_window()
            return
        self._begin_resize_snapshot()
        self.update_idletasks()
        self._window_restore_size = (self.winfo_width(), self.winfo_height())
        self._window_restore_geometry = self.geometry()
        left, top, right, bottom = self._work_area()
        self._window_maximized = True
        self._set_window_rect_stably(right - left, bottom - top, left, top)
        self.after(32, self._finish_resize_snapshot)
        self._schedule_window_repaint()
        with contextlib.suppress(Exception):
            self._draw_header_controls()

    def _restore_window(self, *, stabilize: bool = True) -> None:
        self._begin_resize_snapshot()
        self._window_maximized = False
        width, height, x, y = self._centered_window_rect(
            *self._window_restore_size,
            self._work_area(),
            self._window_min_size,
        )
        if stabilize:
            self._set_window_rect_stably(width, height, x, y)
        else:
            # In a drag-from-maximized gesture the caller immediately moves the
            # restored window under the pointer, so no delayed centred retry.
            self._window_rect_generation += 1
            self._set_window_rect(width, height, x, y)
        self._window_restore_geometry = self._window_geometry_spec(width, height, x, y)
        self.after(32, self._finish_resize_snapshot)
        self._schedule_window_repaint()
        with contextlib.suppress(Exception):
            self._draw_header_controls()

    def _edge_at(self, x_root: int, y_root: int) -> str:
        if not self._custom_chrome or self._window_maximized:
            return ""
        x = x_root - self.winfo_rootx()
        y = y_root - self.winfo_rooty()
        width = self.winfo_width()
        height = self.winfo_height()
        margin = 14
        return "se" if x >= width - margin and y >= height - margin else ""

    def _update_native_resize_cursor(self, event: tk.Event) -> None:
        if self._native_resize_active:
            return
        edge = self._edge_at(event.x_root, event.y_root)
        if not edge:
            self._clear_native_resize_cursor()
            return
        cursor_names = {
            "n": "size_ns",
            "s": "size_ns",
            "e": "size_we",
            "w": "size_we",
            "nw": "size_nw_se",
            "se": "size_nw_se",
            "ne": "size_ne_sw",
            "sw": "size_ne_sw",
        }
        cursor_ids = {
            "n": 32645,
            "s": 32645,  # IDC_SIZENS
            "e": 32644,
            "w": 32644,  # IDC_SIZEWE
            "nw": 32642,
            "se": 32642,  # IDC_SIZENWSE
            "ne": 32643,
            "sw": 32643,  # IDC_SIZENESW
        }
        cursor_name = cursor_names[edge]
        widget = event.widget
        if widget is not self._native_resize_cursor_widget:
            self._clear_native_resize_cursor()
            with contextlib.suppress(Exception):
                self._native_resize_cursor_previous = str(widget.cget("cursor"))
                widget.configure(cursor=cursor_name)
                self._native_resize_cursor_widget = widget
                self._native_resize_cursor_applied = cursor_name
        elif cursor_name != self._native_resize_cursor_applied:
            with contextlib.suppress(Exception):
                widget.configure(cursor=cursor_name)
                self._native_resize_cursor_applied = cursor_name
        # Tk applies a configured cursor at the next WM_SETCURSOR dispatch.
        # Set it once immediately too, then let the widget option keep it stable.
        with contextlib.suppress(Exception):
            user32 = ctypes.windll.user32
            user32.LoadCursorW.argtypes = (ctypes.c_void_p, ctypes.c_void_p)
            user32.LoadCursorW.restype = ctypes.c_void_p
            user32.SetCursor.argtypes = (ctypes.c_void_p,)
            user32.SetCursor.restype = ctypes.c_void_p
            cursor = user32.LoadCursorW(
                ctypes.c_void_p(), ctypes.c_void_p(cursor_ids[edge])
            )
            if cursor:
                user32.SetCursor(cursor)

    def _clear_native_resize_cursor(self) -> None:
        """Restore the edge widget without overwriting another cursor owner."""

        widget = self._native_resize_cursor_widget
        previous = self._native_resize_cursor_previous
        applied = self._native_resize_cursor_applied
        self._native_resize_cursor_widget = None
        self._native_resize_cursor_previous = ""
        self._native_resize_cursor_applied = ""
        if widget is None:
            return
        with contextlib.suppress(Exception):
            if widget.winfo_exists() and str(widget.cget("cursor")) == applied:
                widget.configure(cursor=previous)

    @staticmethod
    def _resized_window_geometry(
        edge: str,
        start_x: int,
        start_y: int,
        start_width: int,
        start_height: int,
        delta_x: int,
        delta_y: int,
        min_width: int,
        min_height: int,
    ) -> tuple[int, int, int, int]:
        """Return ``width, height, x, y`` for a borderless edge drag."""

        width = start_width
        height = start_height
        x = start_x
        y = start_y
        if "w" in edge:
            width = max(min_width, start_width - delta_x)
            x = start_x + start_width - width
        elif "e" in edge:
            width = max(min_width, start_width + delta_x)
        if "n" in edge:
            height = max(min_height, start_height - delta_y)
            y = start_y + start_height - height
        elif "s" in edge:
            height = max(min_height, start_height + delta_y)
        return width, height, x, y

    @staticmethod
    def _window_geometry_spec(width: int, height: int, x: int, y: int) -> str:
        return f"{width}x{height}{x:+d}{y:+d}"

    def _begin_native_window_resize(self, event: tk.Event) -> str | None:
        """Start a frame-limited borderless resize without blocking Tk's loop."""

        if self._native_resize_active:
            return "break"
        edge = self._edge_at(event.x_root, event.y_root)
        if not edge:
            return None
        self._native_resize_active = True
        self._title_drag_origin = None
        self._window_resize_pending = None
        self._cancel_resize_hold_reflow()
        self._window_resize_deadzone_anchor = (
            int(event.x_root),
            int(event.y_root),
        )
        self._window_resize_last_pointer = self._window_resize_deadzone_anchor
        self._window_resize_origin = (
            edge,
            int(event.x_root),
            int(event.y_root),
            self.winfo_x(),
            self.winfo_y(),
            self.winfo_width(),
            self.winfo_height(),
        )
        return "break"

    def _drag_native_window_resize(self, event: tk.Event) -> str | None:
        if not self._native_resize_active or self._window_resize_origin is None:
            return None
        edge, pointer_x, pointer_y, x, y, width, height = self._window_resize_origin
        current_pointer = (int(event.x_root), int(event.y_root))
        deadzone_anchor = self._window_resize_deadzone_anchor
        if deadzone_anchor is not None:
            crossed = self._pointer_crossed_drag_threshold(
                deadzone_anchor,
                current_pointer,
            )
            if not crossed:
                return "break"
            if self._resize_snapshot_item is not None and not self._resize_snapshot_active:
                # The previous stable frame is still being uncovered. Apply the
                # larger movement underneath it, then require a fresh threshold
                # before another freeze so pointer jitter cannot flash the UI.
                self._window_resize_deadzone_anchor = current_pointer
            else:
                self._window_resize_deadzone_anchor = None
                if not self._resize_snapshot_active:
                    self._begin_resize_snapshot(edge=edge)
        elif not self._resize_snapshot_active and self._resize_snapshot_item is None:
            self._begin_resize_snapshot(edge=edge)
        self._window_resize_last_pointer = current_pointer
        min_width, min_height = self._window_min_size
        self._window_resize_pending = self._resized_window_geometry(
            edge,
            x,
            y,
            width,
            height,
            int(event.x_root) - pointer_x,
            int(event.y_root) - pointer_y,
            min_width,
            min_height,
        )
        if self._window_resize_job is None:
            # One geometry mutation per display frame keeps Tk's layout queue
            # bounded even when Windows delivers hundreds of mouse events.
            self._window_resize_job = self.after(
                16, self._apply_pending_window_resize
            )
        self._cancel_resize_hold_reflow()
        # Do not keep the frozen frame until button release. Once the pointer
        # pauses briefly, reflow the real interface at the current size even
        # while the mouse button remains held. A resumed drag freezes a fresh
        # stable frame on the next motion event.
        self._resize_hold_reflow_job = self.after(
            140, self._settle_native_window_resize_while_held
        )
        return "break"

    @staticmethod
    def _pointer_crossed_drag_threshold(
        anchor: tuple[int, int],
        current: tuple[int, int],
    ) -> bool:
        """Return whether pointer travel is large enough to be intentional."""

        return max(
            abs(current[0] - anchor[0]),
            abs(current[1] - anchor[1]),
        ) >= WINDOW_RESIZE_DRAG_THRESHOLD

    def _cancel_resize_hold_reflow(self) -> None:
        if self._resize_hold_reflow_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._resize_hold_reflow_job)
        self._resize_hold_reflow_job = None

    def _settle_native_window_resize_while_held(self) -> None:
        """Reveal a fully reflowed interface after a short held-pointer pause."""

        self._resize_hold_reflow_job = None
        if not self._native_resize_active or not self.winfo_exists():
            return
        if self._window_resize_last_pointer is not None:
            self._window_resize_deadzone_anchor = self._window_resize_last_pointer
        if self._window_resize_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._window_resize_job)
            self._window_resize_job = None
        self._apply_pending_window_resize()
        if self._resize_snapshot_active:
            self._finish_resize_snapshot()

    def _apply_pending_window_resize(self) -> None:
        self._window_resize_job = None
        geometry = self._window_resize_pending
        self._window_resize_pending = None
        if geometry is None or not self.winfo_exists():
            return
        width, height, x, y = geometry
        spec = self._window_geometry_spec(width, height, x, y)
        self._set_window_rect(width, height, x, y)
        if not self._window_maximized:
            self._window_restore_geometry = spec
            self._window_restore_size = (width, height)

    def _finish_native_window_resize(self, _event: tk.Event | None = None) -> str | None:
        if not self._native_resize_active:
            return None
        self._cancel_resize_hold_reflow()
        if self._window_resize_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._window_resize_job)
            self._window_resize_job = None
        self._apply_pending_window_resize()
        self._native_resize_active = False
        self._window_resize_origin = None
        self._window_resize_deadzone_anchor = None
        self._window_resize_last_pointer = None
        self._clear_native_resize_cursor()
        if self._resize_snapshot_active:
            self._resize_snapshot_finish_job = self.after(
                24, self._finish_resize_snapshot
            )
        self._schedule_window_repaint(delay=24)
        return "break"

    def _cancel_window_resize(self) -> None:
        self._cancel_resize_hold_reflow()
        if self._window_resize_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._window_resize_job)
        self._window_resize_job = None
        self._window_resize_pending = None
        self._window_resize_origin = None
        self._window_resize_deadzone_anchor = None
        self._window_resize_last_pointer = None
        self._native_resize_active = False
        self._clear_native_resize_cursor()

    @staticmethod
    def _resize_snapshot_origin(
        edge: str,
        target_width: int,
        target_height: int,
        source_width: int,
        source_height: int,
    ) -> tuple[int, int]:
        """Anchor a frozen frame to the edges that did not move during resize."""

        x = target_width - source_width if "w" in edge else 0
        y = target_height - source_height if "n" in edge else 0
        return x, y

    def _begin_resize_snapshot(self, *, edge: str = "") -> None:
        """Freeze one composited frame while Windows changes the outer geometry.

        Reflowing the remaining CTk toolbar/header tree on every pointer message is
        still substantially slower than drawing the virtual lists.  Keeping the
        last complete frame on the root Canvas makes live resize immediate; the
        real controls are laid out underneath it when the pointer pauses or the
        gesture ends.
        """

        if self._resize_snapshot_active or not hasattr(self, "reference_canvas"):
            return
        if getattr(self, "_roster_tip_shown", False):
            # The frame below may be grabbed off the screen: take the tip down
            # and repaint first, or it would be frozen into the picture.
            self._hide_roster_tip()
            self._repaint_now()
        if self._resize_snapshot_finish_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._resize_snapshot_finish_job)
            self._resize_snapshot_finish_job = None
        try:
            x, y = self.winfo_rootx(), self.winfo_rooty()
            width, height = self.winfo_width(), self.winfo_height()
            if width <= 1 or height <= 1:
                return
            cached = (
                self._stable_snapshot_source is not None
                and self._stable_snapshot_size == (width, height)
            )
            source = (
                self._stable_snapshot_source
                if cached
                else ImageGrab.grab(
                    bbox=(x, y, x + width, y + height), all_screens=True
                ).convert("RGB")
            )
        except (OSError, ValueError, tk.TclError):
            return
        try:
            photo = (
                self._stable_snapshot_photo
                if cached and self._stable_snapshot_photo is not None
                else ImageTk.PhotoImage(source, master=self.reference_canvas)
            )
        except (ValueError, tk.TclError):
            return
        self._resize_snapshot_source = source
        self._resize_snapshot_photo = photo
        self._resize_snapshot_edge = edge
        # A persistent Canvas image survives normal Tk expose/repaint events. It
        # is deliberately not scaled: newly exposed space shows this solid AoE
        # night navy until the real controls reflow once at pointer release.
        self._resize_snapshot_fill_item = self.reference_canvas.create_rectangle(
            0,
            0,
            width,
            height,
            fill=BG,
            outline="",
            tags="resize_snapshot",
        )
        self._resize_snapshot_item = self.reference_canvas.create_image(
            0,
            0,
            anchor="nw",
            image=photo,
            tags="resize_snapshot",
        )
        self.reference_canvas.itemconfigure(self._main_canvas_window, state="hidden")
        self.reference_canvas.itemconfigure(
            self._download_canvas_window, state="hidden"
        )
        self._resize_snapshot_active = True
        if self._resize_snapshot_item is not None:
            self.reference_canvas.tag_raise("resize_snapshot")
        self._resize_snapshot_to(width, height)

    def _resize_snapshot_to(self, width: int, height: int) -> None:
        source = self._resize_snapshot_source
        item = self._resize_snapshot_item
        if not self._resize_snapshot_active or source is None:
            return
        width, height = max(1, int(width)), max(1, int(height))
        if item is None:
            return
        try:
            source_width, source_height = source.size
            x, y = self._resize_snapshot_origin(
                self._resize_snapshot_edge,
                width,
                height,
                source_width,
                source_height,
            )
            fill_item = self._resize_snapshot_fill_item
            if fill_item is not None:
                self.reference_canvas.coords(fill_item, 0, 0, width, height)
                self.reference_canvas.tag_raise(fill_item)
            self.reference_canvas.coords(item, x, y)
            self.reference_canvas.tag_raise(item)
        except tk.TclError:
            return

    def _finish_resize_snapshot(self) -> None:
        """Reflow live controls once, then uncover them after their idle paint."""

        self._resize_snapshot_finish_job = None
        if not self._resize_snapshot_active:
            return
        self._resize_snapshot_to(
            self.reference_canvas.winfo_width(),
            self.reference_canvas.winfo_height(),
        )
        self._resize_snapshot_active = False
        self._reference_layout_signature = None
        if self._resize_responsive_pending:
            self._resize_responsive_pending = False
            event = tk.Event()
            event.widget = self
            event.width = self.winfo_width()
            event.height = self.winfo_height()
            self._on_responsive_layout(event)
        self._layout_reference_canvas(
            self.reference_canvas.winfo_width(),
            self.reference_canvas.winfo_height(),
        )
        # The snapshot remains above the live windows while their pending CTk
        # dimensions settle, eliminating the partially repainted intermediate.
        self.after(80, self._reveal_resize_snapshot)

    def _reveal_resize_snapshot(self) -> None:
        with contextlib.suppress(tk.TclError):
            self.reference_canvas.itemconfigure(
                self._main_canvas_window, state="normal"
            )
            self.reference_canvas.itemconfigure(
                self._download_canvas_window,
                state="normal" if self._replay_list_shown() else "hidden",
            )
        self._drop_resize_snapshot()
        self._end_window_transition()

    def _drop_resize_snapshot(self) -> None:
        if hasattr(self, "reference_canvas"):
            with contextlib.suppress(tk.TclError):
                self.reference_canvas.delete("resize_snapshot")
        self._resize_snapshot_fill_item = None
        self._resize_snapshot_item = None
        self._resize_snapshot_photo = None
        self._resize_snapshot_source = None
        self._resize_snapshot_edge = ""
        self._schedule_stable_snapshot(180)

    def _repaint_now(self) -> None:
        """Paint the window now (what is pending, children included), so a grab
        taken right after sees the current state."""
        with contextlib.suppress(Exception):
            if os.name == "nt":
                # RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW
                ctypes.windll.user32.RedrawWindow(
                    ctypes.c_void_p(self._native_window_handle()), None, None,
                    0x0001 | 0x0080 | 0x0100,
                )
            self.update_idletasks()

    def _schedule_stable_snapshot(self, delay: int = 250) -> None:
        """Refresh the next resize frame after the live UI has become idle."""

        if not self.winfo_exists() or self._resize_snapshot_active:
            return
        if self._stable_snapshot_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._stable_snapshot_job)
        self._stable_snapshot_job = self.after(
            max(1, int(delay)), self._capture_stable_snapshot
        )

    def _capture_stable_snapshot(self) -> None:
        self._stable_snapshot_job = None
        if self._stable_snapshot_busy or self._resize_snapshot_active:
            return
        if getattr(self, "_roster_tip_shown", False):
            # A capture now would hold the tip; take it once the tip is gone.
            self._schedule_stable_snapshot(400)
            return
        tips_before = getattr(self, "_roster_tip_shows", 0)
        with contextlib.suppress(Exception):
            if os.name == "nt":
                user32 = ctypes.windll.user32
                if user32.IsIconic(ctypes.c_void_p(self._native_window_handle())):
                    return
        x, y = self.winfo_rootx(), self.winfo_rooty()
        width, height = self.winfo_width(), self.winfo_height()
        if width <= 1 or height <= 1:
            return
        geometry = (x, y, width, height)
        hwnd = self._native_window_handle() if os.name == "nt" else 0
        self._stable_snapshot_busy = True

        def worker() -> None:
            source = None
            with contextlib.suppress(OSError, ValueError):
                source = (
                    ImageGrab.grab(window=hwnd)
                    if hwnd
                    else ImageGrab.grab(
                        bbox=(x, y, x + width, y + height), all_screens=True
                    )
                ).convert("RGB")
            with contextlib.suppress(Exception):
                self.after(0, lambda: finish(source, geometry))

        def finish(source: Image.Image | None, captured_geometry) -> None:
            self._stable_snapshot_busy = False
            current = (
                self.winfo_rootx(),
                self.winfo_rooty(),
                self.winfo_width(),
                self.winfo_height(),
            )
            if (
                source is not None
                and captured_geometry == current
                and source.size == current[2:]
                and not self._resize_snapshot_active
                # A tip shown while the grab ran may be in the picture: drop it.
                and getattr(self, "_roster_tip_shows", 0) == tips_before
                and not getattr(self, "_roster_tip_shown", False)
            ):
                self._stable_snapshot_source = source
                self._stable_snapshot_size = current[2:]
                self._stable_snapshot_photo = None
                with contextlib.suppress(ValueError, tk.TclError):
                    self._stable_snapshot_photo = ImageTk.PhotoImage(
                        source, master=self.reference_canvas
                    )

        threading.Thread(target=worker, daemon=True).start()

    def _schedule_window_repaint(self, delay: int = 16) -> None:
        """Coalesce a lightweight asynchronous window invalidation."""

        if self._responsive_repaint_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._responsive_repaint_job)
        self._responsive_repaint_job = self.after(
            max(1, delay), self._force_window_repaint
        )

    def _on_responsive_layout(self, event: tk.Event) -> None:
        """Keep both filter toolbars usable below the 1672 px reference width."""

        if event.widget is not self:
            return
        if self._resize_snapshot_active:
            self._resize_responsive_pending = True
            return
        compact = event.width < 1600
        nav_offset = self._header_nav_offset_at(event.width, compact)
        # Every search box in every tab is this wide: Profile Games, Custom
        # Games, both Head to Head boxes and the downloaded-replays search.
        if compact:
            profile_control_width = 160
        elif event.width >= 2200:
            profile_control_width = 280
        else:
            profile_control_width = 240
        h2h_entry_width = profile_control_width
        signature = (compact, nav_offset, profile_control_width, h2h_entry_width)
        previous_signature = self._responsive_signature
        if signature == previous_signature:
            return
        initial_layout = previous_signature is None
        density_changed = initial_layout or self._compact_layout != compact
        nav_changed = initial_layout or previous_signature[:2] != signature[:2]
        self._responsive_signature = signature
        self._compact_layout = compact
        sizes = {
            "profile_control": profile_control_width,
            # Date Filter has the widest default content. A single compact width
            # keeps all four actions equal and releases the unused toolbar space.
            "profile_action": 138,
            "h2h_entry": h2h_entry_width,
        }
        profile_width = sizes["profile_control"]
        action_width = sizes["profile_action"]
        if initial_layout or previous_signature[2] != profile_control_width:
            for box in (self.p_entry, self.c_entry, self.dl_search):
                box.configure(width=profile_width)
        if initial_layout or previous_signature[3] != h2h_entry_width:
            self.entry1.configure(width=sizes["h2h_entry"])
            self.entry2.configure(width=sizes["h2h_entry"])
        if initial_layout:
            self.p_filter_btn.configure(width=action_width)
            self.h_filter_btn.configure(width=action_width)
            self.p_filter_mode.configure(width=action_width)
            self.h_filter_mode.configure(width=action_width)
            self.p_filter_civ.configure(width=action_width)
            self.h_filter_civ.configure(width=action_width)
            search_size = (action_width - 10, 40)
            clear_size = (action_width - 10, 40)
            self.p_filter_clear.configure(width=action_width)
            self.h_filter_clear.configure(width=action_width)
            # Every tab's Search button: same width, same face.
            for search in (self.p_search_btn, self.search_btn, self.c_search_btn):
                search.configure(width=action_width)
                self._set_full_face_button_asset(
                    search, "theme/button-search-face.png", search_size
                )
            self._set_full_face_button_asset(
                self.p_filter_clear, "theme/button-clear-face.png", clear_size
            )
            self._set_full_face_button_asset(
                self.h_filter_clear, "theme/button-clear-face.png", clear_size
            )
        # The match counter and every inline notification share one toolbar dock.
        # Keep the counter portion stable while the message portion absorbs the
        # remaining width.
        if density_changed:
            self.notification_count_slot.configure(width=200 if compact else 240)
            for counter in (
                self.p_status, getattr(self, "c_status", None),
                getattr(self, "h_status", None),
            ):
                if counter is not None:
                    counter.configure(
                        width=188 if compact else 228,
                        wraplength=178 if compact else 218,
                    )
            self._place_notification_bar(compact=compact)
        if compact:
            if density_changed:
                self.reference_brand_label.place_forget()
                self._set_scrollbar_visible(
                    self.games, len(self._surface_children(self.games)) > 5
                )
                self._set_scrollbar_visible(
                    self.matches, len(self._surface_children(self.matches)) > 5
                )
                self._set_scrollbar_visible(
                    self.downloads, len(self._surface_children(self.downloads)) > 2
                )
                self._set_scrollbar_visible(
                    self.saved_list, getattr(self, "_saved_build_count", 0) > 4
                )
                compact_brand = self._gold_text_image("AoE IV", 18)
                compact_brand_size = compact_brand.cget("size")
                self.brand_title_label.configure(
                    image=compact_brand,
                    width=compact_brand_size[0],
                    height=compact_brand_size[1],
                )
                compact_subtitle = self._gold_text_image("REPLAY LAUNCHER", 10)
                compact_subtitle_size = compact_subtitle.cget("size")
                self.brand_subtitle_label.configure(
                    text="",
                    image=compact_subtitle,
                    width=compact_subtitle_size[0],
                    height=compact_subtitle_size[1],
                )
        else:
            if density_changed:
                self.reference_brand_label.place(x=0, y=-5)
                self.reference_brand_label.lift()
                # Keep short lists visually clean, but expose a real scrollbar
                # as soon as additional rows require scrolling.
                self._set_scrollbar_visible(
                    self.games, len(self._surface_children(self.games)) > 5
                )
                self._set_scrollbar_visible(
                    self.matches, len(self._surface_children(self.matches)) > 5
                )
                self._set_scrollbar_visible(
                    self.downloads, len(self._surface_children(self.downloads)) > 2
                )
                self._set_scrollbar_visible(
                    self.saved_list, getattr(self, "_saved_build_count", 0) > 7
                )
                full_brand = self._gold_text_image("AoE IV", 26)
                full_brand_size = full_brand.cget("size")
                self.brand_title_label.configure(
                    image=full_brand,
                    width=full_brand_size[0],
                    height=full_brand_size[1],
                )
                self.brand_title_label.place_configure(x=142, y=24)
                full_subtitle = self._gold_text_image("REPLAY LAUNCHER", 13)
                full_subtitle_size = full_subtitle.cget("size")
                self.brand_subtitle_label.configure(
                    text="",
                    image=full_subtitle,
                    width=full_subtitle_size[0],
                    height=full_subtitle_size[1],
                )
                self.brand_subtitle_label.place_configure(x=142, y=63)

        if nav_changed:
            self._place_header_nav(nav_offset, event.width)
            if compact:
                self._place_compact_brand_text(event.width)
        if density_changed:
            live_headers = []
            for label, normal_width, compact_width in self._responsive_headers:
                if label.winfo_exists():
                    label.configure(
                        width=compact_width if compact else normal_width
                    )
                    live_headers.append((label, normal_width, compact_width))
            self._responsive_headers = live_headers

            live_cells = []
            for label, normal_width, compact_width in self._responsive_cells:
                if label.winfo_exists():
                    label.configure(
                        width=compact_width if compact else normal_width
                    )
                    live_cells.append((label, normal_width, compact_width))
            self._responsive_cells = live_cells

    def _force_window_repaint(self) -> None:
        """Invalidate a resized window without synchronously flushing its children."""

        self._responsive_repaint_job = None
        if not self.winfo_exists():
            return
        if os.name != "nt":
            return
        with contextlib.suppress(Exception):
            hwnd = self._native_window_handle()
            # RDW_INVALIDATE | RDW_NOERASE | RDW_ALLCHILDREN.  Crucially this
            # omits RDW_UPDATENOW: Tk can service paints in its normal idle
            # order instead of blocking on every nested CTk child at once.
            redraw_window = ctypes.windll.user32.RedrawWindow
            redraw_window.argtypes = (
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint,
            )
            redraw_window.restype = ctypes.c_int
            redraw_window(ctypes.c_void_p(hwnd), None, None, 0x00A1)

    # ---- layout -----------------------------------------------------------

    def _build_ui(self) -> None:
        self.configure(fg_color=BG)
        self._responsive_headers: list[tuple[ctk.CTkLabel, int, int]] = []
        self._responsive_cells: list[tuple[ctk.CTkLabel, int, int]] = []
        self._reference_skin_items: dict[str, int] = {}
        self._reference_layout_signature: tuple[int, int, int, bool] | None = None
        self.font_normal = theme.font(17)
        self.font_bold = theme.font(17)
        self.font_head = theme.font(21, weight="bold", family=theme.FONT_DISPLAY)
        self.font_section = theme.font(21, weight="bold", family=theme.FONT_DISPLAY)
        self.font_meta = theme.font(16)

        # Reference-coordinate hybrid shell: Canvas owns the exact 1672x941
        # geometry and ornament pixels; live CTk panels remain real child
        # windows so entries, buttons, scrolling and accessibility still work.
        self.reference_canvas = tk.Canvas(
            self,
            bg=BG,
            bd=0,
            highlightthickness=0,
            relief=tk.FLAT,
            cursor="arrow",
        )
        self.reference_canvas.pack(fill="both", expand=True)
        root_texture = self._texture_photo("theme/surface-background-tile.png")
        self._root_texture_items = self._tile_canvas_texture(
            self.reference_canvas, root_texture, layer="bottom"
        )
        self.splitter = self.reference_canvas  # compatibility for layout helpers
        self.main_pane = ctk.CTkFrame(
            self.reference_canvas, fg_color=BG, corner_radius=0
        )
        self.download_pane = ctk.CTkFrame(
            self.reference_canvas, fg_color=BG, corner_radius=0
        )
        self._texture_frame(self.main_pane, "theme/surface-background.png")
        self._texture_frame(self.download_pane, "theme/surface-background.png")
        self._main_canvas_window = self.reference_canvas.create_window(
            5, 5, anchor="nw", window=self.main_pane
        )
        self._download_canvas_window = self.reference_canvas.create_window(
            5, 683, anchor="nw", window=self.download_pane
        )
        self.reference_canvas.bind("<Configure>", self._on_splitter_configure)
        # Listen at the toplevel too: moving from the bare divider onto either
        # embedded panel does not reliably emit <Leave> for a Canvas window item.
        self.bind("<Motion>", self._on_splitter_motion, add="+")
        self.reference_canvas.bind(
            "<Leave>", lambda _event: self.reference_canvas.configure(cursor="arrow")
        )
        self.reference_canvas.bind("<ButtonPress-1>", self._on_splitter_press)
        self.reference_canvas.bind("<B1-Motion>", self._drag_split_grip)
        self.reference_canvas.bind("<ButtonRelease-1>", self._on_splitter_release)

        # Section shells already draw their own borders and corner ornaments.
        # Keeping another framed parent here produced the duplicate outer frame
        # visible around the main content near the split line.
        self.tabs_shell = ctk.CTkFrame(
            self.main_pane,
            fg_color=PANEL,
            corner_radius=0,
            border_width=0,
        )
        self.tabs_shell.pack(fill="both", expand=True)
        self._texture_frame(self.tabs_shell)

        self.header = ctk.CTkFrame(
            self.tabs_shell, fg_color=BG, corner_radius=0, height=112
        )
        header = self.header
        header.pack(fill="x")
        header.pack_propagate(False)

        header_art_image = self._asset_image("theme/header-backdrop.png", (1600, 112))
        self.header_art = ctk.CTkLabel(
            header,
            text="",
            image=header_art_image,
            width=1600,
            height=112,
            fg_color="transparent",
        )
        self.header_art.place(relx=1, x=-1, y=-5, anchor="ne")
        self.header_art.bind("<ButtonPress-1>", self._header_art_press)
        self.header_art.bind("<B1-Motion>", self._drag_titlebar)
        self.header_art.bind(
            "<Double-Button-1>", self._header_art_double_click
        )

        # Window controls (info / minimise / maximise / close) are painted into the
        # backdrop bitmap. Overlay a small Canvas on that strip showing the exact same
        # pixels (so it's invisible normally) and draw a soft square frame only under
        # the pointer — modern hover feedback the flat bitmap can't give on its own.
        self._chrome_strip_w = 250  # rightmost slice of the 1600-wide backdrop
        self._chrome_hover_region: str | None = None
        self._chrome_photo_cache: dict[bool, dict[str, ImageTk.PhotoImage]] = {}
        self._chrome_bg_item: int | None = None
        # Per-control geometry in the strip's own coordinates (backdrop x - 1350):
        # name, x-centre of the baked icon, its bounding box (lifted up on render),
        # a clean x to copy over the vacated spot, and the action. From a backdrop scan.
        self._chrome_buttons = [
            ("info", 26, (13, 28, 39, 52), 63, self._show_info),
            ("min", 106, (98, 37, 116, 46), 128, self._minimize_window),
            ("max", 158, (149, 29, 167, 51), 179, self._toggle_maximize_window),
            ("close", 210, (201, 32, 219, 46), 231, self._on_close),
        ]
        self.header_controls = tk.Canvas(
            header, width=self._chrome_strip_w, height=66,
            bg=BG, bd=0, highlightthickness=0,
        )
        self.header_controls.place(relx=1.0, x=-1, y=-5, anchor="ne")
        self._draw_chrome_backdrop()
        self.header_controls.bind("<Motion>", self._on_chrome_motion)
        self.header_controls.bind("<Leave>", self._on_chrome_leave)
        self.header_controls.bind("<ButtonPress-1>", self._on_chrome_click)
        self.header_controls.bind("<B1-Motion>", self._drag_titlebar, add="+")
        self.header_controls.bind(
            "<Double-Button-1>", self._header_art_double_click, add="+"
        )

        # CTk's "transparent" child widgets repaint their parent's flat
        # ``fg_color``; they do not reveal bitmap content underneath.  That made
        # the three navigation buttons look like dark rectangular patches over
        # the textured header.  Keep the backdrop, lettering and active rule on
        # one native Canvas instead, where PNG alpha is composited correctly.
        self._header_nav_parent = header
        self._header_nav_offset = 0
        self.header_nav = tk.Canvas(
            header,
            width=780,
            height=72,
            bg=BG,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=True,
        )
        # The initial 1672 px window uses the compact navigation geometry so
        # its first label cannot slide under the 500 px brand lockup.
        self.header_nav.place(relx=0.5, x=0, y=39, anchor="n")
        self._header_nav_backdrop = self._texture_photo(
            "theme/header-backdrop.png"
        )
        self._header_nav_backdrop_item = self.header_nav.create_image(
            0,
            -44,
            anchor="nw",
            image=self._header_nav_backdrop,
            tags="nav_backdrop",
        )
        self._tab_active_images: dict[str, tk.PhotoImage | None] = {}
        self._tab_inactive_images: dict[str, tk.PhotoImage | None] = {}
        tab_titles = {
            "Profile games": "Profile Games",
            "Custom games": "Custom Games",
            "Head-to-head": "Head to Head",
            "Saved builds": "Saved Builds",
            GUESS_TAB: GUESS_TAB,
        }
        for name, display_title in tab_titles.items():
            # Active and inactive states are derived from this exact same bold
            # mask. Only the metal colour changes, never size or weight.
            self._tab_active_images[name] = self._nav_title_photo(
                display_title, active=True
            )
            self._tab_inactive_images[name] = self._nav_title_photo(
                display_title, active=False
            )
        self.header_nav.bind("<Button-1>", self._header_nav_click)
        self.header_nav.bind("<Key-Left>", self._header_nav_previous)
        self.header_nav.bind("<Key-Right>", self._header_nav_next)
        self.header_nav.bind("<Return>", self._header_nav_activate)
        self.header_nav.bind("<space>", self._header_nav_activate)
        header.bind("<Configure>", self._header_nav_parent_configure, add="+")
        self._draw_header_navigation()

        # Use the launcher icon in compact layouts too. The normal layout uses
        # the same file inside the composited brand lockup.
        logo = self._asset_image("logo.png", (82, 82))
        if logo:
            self.logo_label = ctk.CTkLabel(
                header,
                text="",
                image=logo,
                width=86,
                height=86,
                fg_color="transparent",
            )
            self.logo_label.place(x=20, y=13)
        brand_title_image = self._gold_text_image("AoE IV", 26)
        brand_title_size = brand_title_image.cget("size")
        self.brand_title_label = ctk.CTkLabel(
            header,
            text="",
            image=brand_title_image,
            width=brand_title_size[0],
            height=brand_title_size[1],
            anchor="w",
            fg_color="transparent",
        )
        self.brand_title_label.place(x=142, y=24)
        brand_subtitle_image = self._gold_text_image("REPLAY LAUNCHER", 13)
        brand_subtitle_size = brand_subtitle_image.cget("size")
        self.brand_subtitle_label = ctk.CTkLabel(
            header,
            text="",
            image=brand_subtitle_image,
            width=brand_subtitle_size[0],
            height=brand_subtitle_size[1],
            anchor="w",
            fg_color="transparent",
        )
        self.brand_subtitle_label.place(x=142, y=63)

        # Keep the crest and wordmark in one composited lockup while navigation
        # and window controls remain independent interactive widgets.
        reference_brand = self._header_brand_image()
        self.reference_brand_label = ctk.CTkLabel(
            header,
            text="",
            image=reference_brand,
            width=500,
            height=112,
            fg_color="transparent",
        )
        self.reference_brand_label.place(x=0, y=-5)

        # Window chrome lives inside ``header_art`` so the panorama remains
        # uninterrupted and is scaled by one DPI-aware widget.
        ctk.CTkFrame(header, width=735, height=1, fg_color=GOLD_DARK).place(
            x=500, y=3
        )

        drag_widgets = [
            header,
            self.brand_title_label,
            self.brand_subtitle_label,
            self.reference_brand_label,
        ]
        if logo:
            drag_widgets.append(self.logo_label)
        self._bind_titlebar_drag(*drag_widgets)

        theme.OrnateRule(
            self.tabs_shell, bg=theme.BG_RAISED, color=GOLD_DARK, height=14
        ).pack(fill="x")
        # Shared operation status/progress dock.  It stays in the toolbar's old
        # MATCHES position, aligned with the search/filter controls.  The counter,
        # errors and download/playback progress all live inside this one frame.
        # Two text rows provide enough room for the longest built-in notification.
        self.notify_bar = ctk.CTkFrame(
            self.tabs_shell,
            fg_color="transparent",
            width=570,
            height=48,
            corner_radius=0,
        )
        notify_bar = self.notify_bar
        notify_bar.pack_propagate(False)
        self.notification_count_slot = ctk.CTkFrame(
            notify_bar,
            fg_color="transparent",
            width=240,
            height=46,
            corner_radius=0,
        )
        self.notification_count_slot.pack_propagate(False)
        notify_right = ctk.CTkFrame(
            notify_bar,
            fg_color="transparent",
            width=30,
            height=46,
            corner_radius=0,
        )
        self.notification_cancel_slot = notify_right
        notify_right.pack(side="right", fill="y")
        notify_right.pack_propagate(False)
        message_stack = ctk.CTkFrame(
            notify_bar, fg_color="transparent", corner_radius=0
        )
        self.notification_message_stack = message_stack
        self.status = SwitchingLabel(
            message_stack,
            on_text_change=lambda text: self._inline_notification_changed("status", text),
            text="",
            height=42,
            anchor="e",
            justify="right",
            text_color=MUTED,
            font=theme.font(11),
        )
        self.notify = SwitchingLabel(
            message_stack,
            on_text_change=lambda text: self._inline_notification_changed("notify", text),
            text="",
            height=42,
            anchor="e",
            justify="right",
            text_color=LOSS,
            font=theme.font(11),
        )
        # Tiny "✕" box (info-button style) right next to the download progress;
        # hidden until a cancellable download is running (see _show_cancel).
        self._cancel_x_image = self._x_glyph_image(22)  # kept referenced so it survives
        self._cancel_button = ctk.CTkButton(
            self.tabs_shell, text="", image=self._cancel_x_image,  # centred drawn ✕
            width=32, height=32, command=self._cancel_download,  # square
            **theme.button_style("danger"),
        )
        self.tab_content = ctk.CTkFrame(self.tabs_shell, fg_color=PANEL, corner_radius=0)
        self.tab_content.pack(fill="both", expand=True)
        self.profile_tab = ctk.CTkFrame(self.tab_content, fg_color=PANEL, corner_radius=0)
        self.custom_tab = ctk.CTkFrame(self.tab_content, fg_color=PANEL, corner_radius=0)
        self.h2h_tab = ctk.CTkFrame(self.tab_content, fg_color=PANEL, corner_radius=0)
        self.saved_tab = ctk.CTkFrame(self.tab_content, fg_color=PANEL, corner_radius=0)
        self.guess_tab = ctk.CTkFrame(self.tab_content, fg_color=PANEL, corner_radius=0)
        for textured_tab in (
            self.tab_content,
            self.profile_tab,
            self.custom_tab,
            self.h2h_tab,
            self.saved_tab,
        ):
            self._texture_frame(textured_tab)
        self._build_profile_tab(self.profile_tab)
        self._build_custom_tab(self.custom_tab)
        self._build_h2h_tab(self.h2h_tab)
        self._build_saved_tab(self.saved_tab)
        self.guess = GuessTab(self, self.guess_tab)
        self._switch_tab("Profile games")

        dl_shell = ctk.CTkFrame(self.download_pane, **theme.panel_style(strong=True))
        dl_shell.pack(fill="both", expand=True, padx=24)
        self._texture_frame(dl_shell)
        self.dl_header = ctk.CTkFrame(
            dl_shell, fg_color=PANEL, height=44, corner_radius=0
        )
        dl_header = self.dl_header
        dl_header.pack(fill="x", padx=(19, 29))
        dl_header.pack_propagate(False)
        self._texture_frame(dl_header, "theme/surface-dark.png")
        title_box = ctk.CTkFrame(dl_header, fg_color="transparent")
        title_box.pack(side="left", fill="y")
        self.dl_title_icon = ctk.CTkLabel(
            title_box,
            text="",
            image=self._asset_image("theme/icon-download-section.png", (36, 36)),
            width=40,
            height=40,
            fg_color="transparent",
        )
        self.dl_title_icon.pack(side="left", padx=(11, 0))
        downloaded_title_image = self._gold_text_image("Downloaded Replays", 23)
        downloaded_title_size = downloaded_title_image.cget("size")
        self.dl_title_label = ctk.CTkLabel(
            title_box,
            text="",
            image=downloaded_title_image,
            width=downloaded_title_size[0],
            height=downloaded_title_size[1],
            fg_color="transparent",
        )
        self.dl_title_label.pack(side="left", padx=(6, 32))
        self.dl_count_label = ctk.CTkLabel(
            title_box, text="", text_color=MUTED, font=self.font_meta
        )
        dl_actions = ctk.CTkFrame(dl_header, fg_color="transparent")
        dl_actions.pack(side="right", pady=(0, 2))
        self.dl_add_btn = ctk.CTkButton(
            dl_actions,
            text="",
            image=self._asset_image("theme/button-add-replay-face.png", (176, 38)),
            compound="left",
            width=180,
            height=42,
            font=self.font_bold,
            command=self._import_replay,
            **theme.button_style("primary"),
        )
        self._set_full_face_button_asset(
            self.dl_add_btn, "theme/button-add-replay-face.png", (176, 38)
        )
        self.dl_add_btn.pack(side="left", padx=(0, 12))
        # shown only when there's more than one replay (see _render_downloads_page) —
        # a download-watch-delete-one-at-a-time user never needs a "delete all".
        self.dl_delete_all_btn = ctk.CTkButton(
            dl_actions,
            text="",
            image=self._asset_image("theme/button-delete-all-face.png", (196, 38)),
            compound="left",
            width=200,
            height=42,
            font=self.font_bold,
            command=self._delete_all_replays,
            **theme.button_style("danger"),
        )
        self._set_full_face_button_asset(
            self.dl_delete_all_btn, "theme/button-delete-all-face.png", (196, 38)
        )
        theme.OrnateRule(
            dl_header, bg=PANEL, color=GOLD_DARK, center=False, height=16
        ).pack(
            side="left", fill="x", expand=True, padx=(0, 12), pady=14
        )

        # The search box over the list (local only; see replaysearch).
        self.dl_tools = ctk.CTkFrame(dl_shell, fg_color="transparent")
        self.dl_tools.pack(fill="x", padx=(30, 40), pady=(6, 2))
        # The same box as the profile search, at the same width (responsive layout).
        self.dl_search = self._entry(self.dl_tools, "Player, map or civ", 240)
        self.dl_search.pack(side="left")
        self.dl_search.bind("<KeyRelease>", lambda _e: self._dl_search_changed(), add="+")
        self.dl_search_count = ctk.CTkLabel(
            self.dl_tools, text="", text_color=MUTED, font=self.font_meta
        )
        self.dl_search_count.pack(side="right")
        self.downloads = VirtualListCanvas(
            dl_shell,
            self,
            self._draw_download_row,
            row_height=87,
        )
        self.downloads.pack(fill="both", expand=True, padx=10, pady=(0, 4))
        self._set_scrollbar_visible(self.downloads, False)
        # Page navigation for the downloaded list, mirroring the search tabs: at most
        # one page (50) of rows is built at a time so the widget/handle count stays
        # bounded. Sits fixed below the scroll area (only shown past 50 replays).
        self.dl_pager = ctk.CTkFrame(
            dl_shell, width=338, height=42, fg_color="transparent"
        )
        self.dl_pager.pack_propagate(False)
        self.dl_pager_prev = ctk.CTkButton(
            self.dl_pager,
            text="",
            image=self._asset_image("theme/button-prev-face.png", (104, 30)),
            width=108,
            height=42,
            font=self.font_bold,
            command=self.on_dl_prev_page,
            **theme.button_style("gold"),
        )
        self.dl_pager_prev.pack(side="left", padx=(0, 6))
        self.dl_pager_label = ctk.CTkLabel(
            self.dl_pager, text="", text_color=theme.TEXT_SOFT, font=self.font_bold, width=90
        )
        self.dl_pager_label.pack(side="left", padx=4)
        self.dl_pager_next = ctk.CTkButton(
            self.dl_pager,
            text="",
            image=self._asset_image("theme/button-next-face.png", (104, 30)),
            width=108,
            height=42,
            font=self.font_bold,
            command=self.on_dl_next_page,
            **theme.button_style("gold"),
        )
        self.dl_pager_next.pack(side="left", padx=(6, 0))
        theme.add_corner_ornaments(dl_shell, bg=theme.PANEL_ALT)
        dl_header.lift()
        self.after(40, self._set_initial_split)

    def _set_initial_split(self) -> None:
        if not self.reference_canvas.winfo_exists():
            return
        self.update_idletasks()
        height = self.reference_canvas.winfo_height()
        self._split_attempts += 1
        if height <= 100 and self._split_attempts < 15:
            self.after(40, self._set_initial_split)
            return
        self._grip_target_y = round(height * (678 / 941))
        self._split_ratio = 678 / 941
        self._split_initialized = True
        self._layout_reference_canvas()

    def _on_splitter_configure(self, event: tk.Event) -> None:
        if event.widget is not self.reference_canvas:
            return
        if self._resize_snapshot_active:
            self._resize_snapshot_to(event.width, event.height)
            return
        if not self._split_initialized:
            self._grip_target_y = round(event.height * (678 / 941))
        elif not getattr(self, "_split_dragging", False):
            self._grip_target_y = round(
                event.height * getattr(self, "_split_ratio", 678 / 941)
            )
        self._layout_reference_canvas(event.width, event.height)

    def _on_splitter_press(self, event: tk.Event) -> None:
        if not self._over_split_grip(event.x, event.y):
            return
        self._split_dragging = True
        self._grip_drag_offset = event.y - self._grip_target_y
        self._split_preview_y = self._grip_target_y
        self._show_split_ghost(self._split_preview_y)
        self.reference_canvas.configure(cursor="sb_v_double_arrow")

    def _show_split_ghost(self, y: int) -> None:
        """A thin gold line where the divider will land. While dragging only this
        moves: resizing both panes on every mouse move re-laid-out everything in
        them (tabs, textures, list rows) dozens of times a second, which made the
        drag stutter. The panes take the new split once, on release.

        On Windows the line is its own tiny borderless window. A widget moved
        over the panes left gold trails on a fast drag: the panes repaint the
        strip it uncovers only when no mouse moves are waiting, and while
        dragging there always are. A separate window is composed by Windows,
        which puts back what was under it with no repaint; it never takes focus
        and lets the mouse through."""
        canvas = self.reference_canvas
        width = max(1, canvas.winfo_width() - 48)
        hwnd = self._split_ghost_hwnd() if sys.platform == "win32" else 0
        if hwnd:
            set_window_pos = ctypes.windll.user32.SetWindowPos
            set_window_pos.argtypes = (
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
                ctypes.c_int, ctypes.c_int, ctypes.c_uint,
            )
            set_window_pos(
                ctypes.c_void_p(hwnd), ctypes.c_void_p(0),  # HWND_TOP
                canvas.winfo_rootx() + 24, canvas.winfo_rooty() + y - 1, width, 2,
                0x0010 | 0x0040,  # SWP_NOACTIVATE | SWP_SHOWWINDOW
            )
            return
        ghost = getattr(self, "_split_ghost", None)  # elsewhere: a widget over the panes
        if ghost is None:
            ghost = self._split_ghost = tk.Frame(
                canvas, bg=GOLD_BRIGHT, height=2, bd=0, highlightthickness=0,
            )
        ghost.place(x=24, y=y - 1, width=width, height=2)
        ghost.lift()

    def _split_ghost_hwnd(self) -> int:
        """The preview line's own window, made once; 0 if it can't be made."""
        hwnd = getattr(self, "_split_ghost_window_hwnd", None)
        if hwnd is not None:
            return hwnd
        hwnd = 0
        with contextlib.suppress(Exception):
            window = tk.Toplevel(self)
            window.withdraw()
            window.overrideredirect(True)
            window.configure(bg=GOLD_BRIGHT)
            window.transient(self)  # stays above the launcher
            window.update_idletasks()
            user32 = ctypes.windll.user32
            inner = int(window.winfo_id())
            hwnd = int(user32.GetParent(ctypes.c_void_p(inner))) or inner
            ex_style = int(user32.GetWindowLongW(ctypes.c_void_p(hwnd), -20))
            # WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW | WS_EX_TRANSPARENT | WS_EX_LAYERED
            user32.SetWindowLongW(
                ctypes.c_void_p(hwnd), -20, ex_style | 0x08000000 | 0x80 | 0x20 | 0x80000
            )
            # Layered windows draw only once given an opacity: fully opaque.
            user32.SetLayeredWindowAttributes(ctypes.c_void_p(hwnd), 0, 255, 0x2)
            self._split_ghost_toplevel = window
        self._split_ghost_window_hwnd = hwnd
        return hwnd

    def _hide_split_ghost(self) -> None:
        hwnd = getattr(self, "_split_ghost_window_hwnd", 0)
        if hwnd:
            with contextlib.suppress(Exception):
                ctypes.windll.user32.ShowWindow(ctypes.c_void_p(hwnd), 0)  # SW_HIDE
        ghost = getattr(self, "_split_ghost", None)
        if ghost is not None:
            ghost.place_forget()

    def _replay_list_shown(self) -> bool:
        """The guessing game uses the whole window; every other tab has the list."""
        return getattr(self, "_active_tab", "") != GUESS_TAB

    def _over_split_grip(self, x: int, y: int) -> bool:
        """Return whether canvas-local coordinates touch the compact grip."""

        if not self._replay_list_shown():
            return False
        center = self.reference_canvas.winfo_width() // 2
        return abs(x - center) <= 16 and abs(y - self._grip_target_y) <= 11

    def _on_splitter_motion(self, event: tk.Event) -> None:
        """Show the resize cursor only while the pointer is over the grip."""

        x = event.x_root - self.reference_canvas.winfo_rootx()
        y = event.y_root - self.reference_canvas.winfo_rooty()
        over_grip = self._over_split_grip(x, y)
        cursor = (
            "sb_v_double_arrow"
            if over_grip or getattr(self, "_split_dragging", False)
            else "arrow"
        )
        self.reference_canvas.configure(cursor=cursor)

    def _on_splitter_release(self, _event: tk.Event) -> None:
        if not getattr(self, "_split_dragging", False):
            return
        self._split_dragging = False
        self._cancel_split_settle()
        self._hide_split_ghost()
        self._grip_target_y = getattr(self, "_split_preview_y", self._grip_target_y)
        height = max(1, self.reference_canvas.winfo_height())
        self._split_ratio = self._grip_target_y / height
        self.reference_canvas.configure(cursor="arrow")
        self._layout_reference_canvas()

    def _position_split_grip(self) -> None:
        self._layout_reference_canvas()

    def _start_grip_drag(self, event: tk.Event) -> None:
        self._on_splitter_press(event)

    def _drag_split_grip(self, event: tk.Event) -> None:
        if not getattr(self, "_split_dragging", False):
            return
        height = self.reference_canvas.winfo_height()
        y = event.y - self._grip_drag_offset
        self._split_preview_y = max(
            self._split_min_main_height,
            min(y, height - self._split_min_download_height),
        )
        self._show_split_ghost(self._split_preview_y)
        # The panes follow once the mouse rests a moment (or on release): every
        # move restarts the wait, so a fast drag never lays them out mid-way.
        self._cancel_split_settle()
        self._split_settle_job = self.after(SPLIT_SETTLE_MS, self._settle_split_preview)

    def _cancel_split_settle(self) -> None:
        job = getattr(self, "_split_settle_job", None)
        if job is not None:
            with contextlib.suppress(tk.TclError):
                self.after_cancel(job)
        self._split_settle_job = None

    def _settle_split_preview(self) -> None:
        """The mouse stopped while dragging: lay the panes out at the line."""
        self._split_settle_job = None
        if not getattr(self, "_split_dragging", False):
            return
        self._grip_target_y = self._split_preview_y
        self._layout_reference_canvas()

    def _finish_grip_drag(self, _event: tk.Event) -> None:
        self._on_splitter_release(_event)

    def _layout_reference_canvas(
        self, width: int | None = None, height: int | None = None
    ) -> None:
        """Place live panels on the reference coordinate canvas."""

        canvas = self.reference_canvas
        if not canvas.winfo_exists():
            return
        width = width or canvas.winfo_width()
        height = height or canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        # The divider is user state, so store and reapply it as a proportion.
        # Maximize/restore can resize the Canvas while the live panes are hidden
        # under a snapshot; in that path no second <Configure> is guaranteed.
        # Recomputing here prevents an old pixel Y from silently changing 80/20
        # into a different split at the new window height.
        if (
            self._split_initialized
            and not getattr(self, "_split_dragging", False)
            and height != self._split_last_height
        ):
            self._grip_target_y = round(height * self._split_ratio)
        split_y = max(
            self._split_min_main_height,
            min(self._grip_target_y, height - self._split_min_download_height),
        )
        self._grip_target_y = split_y
        self._split_last_height = height
        listed = self._replay_list_shown()
        signature = (width, height, split_y, listed)
        if signature == self._reference_layout_signature:
            return
        self._reference_layout_signature = signature
        main_top = 5
        # Reserve a real uncovered band for all three grip strokes.  Previously
        # the download panel began at +3 and painted over the bottom stroke.
        main_bottom = split_y - 10 if listed else height - 19
        download_top = split_y + 10
        download_bottom = height - 19
        panel_width = max(1, width - 10)
        canvas.coords(self._main_canvas_window, 5, main_top)
        canvas.itemconfigure(
            self._main_canvas_window,
            width=panel_width,
            height=max(260, main_bottom - main_top),
        )
        canvas.coords(self._download_canvas_window, 5, download_top)
        canvas.itemconfigure(
            self._download_canvas_window,
            width=panel_width,
            height=max(150, download_bottom - download_top),
        )
        if not self._resize_snapshot_active:  # else once the snapshot is lifted
            canvas.itemconfigure(
                self._download_canvas_window, state="normal" if listed else "hidden"
            )
        self._draw_reference_canvas(width, height, split_y)
        for name in ("split_left", "split_right", "grip_top", "grip_middle", "grip_bottom"):
            canvas.itemconfigure(
                self._reference_skin_items[name], state="normal" if listed else "hidden"
            )

    def _draw_reference_canvas(self, width: int, height: int, split_y: int) -> None:
        """Resize the persistent ornamental shell behind the child windows."""

        canvas = self.reference_canvas
        outer = GOLD_DARK
        faint = theme.GOLD_FAINT
        items = self._reference_skin_items
        if not items:
            items.update(
                {
                    "outer": canvas.create_rectangle(
                        0,
                        0,
                        0,
                        0,
                        outline=faint,
                        width=1,
                        tags="reference_skin",
                    ),
                    "split_left": canvas.create_line(
                        0, 0, 0, 0, fill=outer, tags="reference_skin"
                    ),
                    "split_right": canvas.create_line(
                        0, 0, 0, 0, fill=outer, tags="reference_skin"
                    ),
                    "grip_top": canvas.create_line(
                        0, 0, 0, 0,
                        fill=GOLD_BRIGHT,
                        width=2,
                        capstyle=tk.ROUND,
                        tags="reference_skin",
                    ),
                    "grip_middle": canvas.create_line(
                        0, 0, 0, 0,
                        fill=GOLD_BRIGHT,
                        width=2,
                        capstyle=tk.ROUND,
                        tags="reference_skin",
                    ),
                    "grip_bottom": canvas.create_line(
                        0, 0, 0, 0,
                        fill=GOLD_BRIGHT,
                        width=2,
                        capstyle=tk.ROUND,
                        tags="reference_skin",
                    ),
                    "footer_version": canvas.create_text(
                        0,
                        0,
                        text=f"v{__version__}",
                        fill=MUTED,
                        font=(theme.FONT_BODY, 10),
                        anchor="w",
                        tags="reference_skin",
                    ),
                    "footer_author": canvas.create_text(
                        0,
                        0,
                        text="by Zavarash",
                        fill=MUTED,
                        font=(theme.FONT_BODY, 10),
                        anchor="e",
                        tags="reference_skin",
                    ),
                    "footer_author_mark": canvas.create_polygon(
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        0,
                        fill="",
                        outline=GOLD_DARK,
                        width=1,
                        tags="reference_skin",
                    ),
                    "footer_author_dot": canvas.create_oval(
                        0,
                        0,
                        0,
                        0,
                        fill=GOLD_BRIGHT,
                        outline="",
                        tags="reference_skin",
                    ),
                }
            )
            for index in range(4):
                items[f"corner_outer_{index}"] = canvas.create_line(
                    0,
                    0,
                    0,
                    0,
                    0,
                    0,
                    fill=outer,
                    width=1,
                    tags="reference_skin",
                )
                items[f"corner_inner_{index}"] = canvas.create_line(
                    0,
                    0,
                    0,
                    0,
                    0,
                    0,
                    fill=faint,
                    width=1,
                    tags="reference_skin",
                )

        canvas.coords(items["outer"], 1, 1, width - 2, height - 2)
        center = width // 2
        canvas.coords(items["split_left"], 29, split_y, center - 25, split_y)
        canvas.coords(
            items["split_right"], center + 25, split_y, width - 29, split_y
        )
        canvas.coords(
            items["grip_top"], center - 11, split_y - 6, center + 11, split_y - 6
        )
        canvas.coords(
            items["grip_middle"], center - 11, split_y, center + 11, split_y
        )
        canvas.coords(
            items["grip_bottom"], center - 11, split_y + 6, center + 11, split_y + 6
        )
        canvas.coords(items["footer_version"], 18, height - 10)
        canvas.coords(items["footer_author"], width - 18, height - 10)
        author_box = canvas.bbox(items["footer_author"])
        mark_x = (author_box[0] - 11) if author_box else width - 102
        mark_y = height - 10
        canvas.coords(
            items["footer_author_mark"],
            mark_x,
            mark_y - 5,
            mark_x + 5,
            mark_y,
            mark_x,
            mark_y + 5,
            mark_x - 5,
            mark_y,
        )
        canvas.coords(
            items["footer_author_dot"],
            mark_x - 1.5,
            mark_y - 1.5,
            mark_x + 1.5,
            mark_y + 1.5,
        )
        corners = (
            (2, 1, 2, 1),
            (2, 1, height - 2, -1),
            (width - 2, -1, 2, 1),
            (width - 2, -1, height - 2, -1),
        )
        for index, (x, sx, y, sy) in enumerate(corners):
            canvas.coords(
                items[f"corner_outer_{index}"],
                x,
                y + sy * 28,
                x,
                y,
                x + sx * 28,
                y,
            )
            canvas.coords(
                items[f"corner_inner_{index}"],
                x + sx * 5,
                y + sy * 22,
                x + sx * 5,
                y + sy * 5,
                x + sx * 22,
                y + sy * 5,
            )
        if self._root_texture_items:
            canvas.tag_lower("surface_texture")
            canvas.tag_raise("reference_skin", "surface_texture")
        else:
            canvas.tag_lower("reference_skin")

    @staticmethod
    def _sync_scrollable_width(
        frame: ctk.CTkScrollableFrame,
        viewport_width: int | None = None,
        *,
        force: bool = False,
    ) -> None:
        """Keep a scrollable frame and its fluid rows locked to its live viewport."""

        canvas = getattr(frame, "_parent_canvas", None)
        window_id = getattr(frame, "_create_window_id", None)
        if canvas is not None and window_id is not None:
            if viewport_width is None:
                viewport_width = canvas.winfo_width()
            if viewport_width > 1:
                viewport_width = int(viewport_width)
                content_height = max(
                    1,
                    canvas.winfo_height(),
                    frame.winfo_reqheight(),
                )
                current_size = (viewport_width, content_height)
                previous_size = getattr(frame, "_synced_viewport_size", None)
                if current_size == previous_size and not force:
                    return
                width_changed = (
                    previous_size is None or previous_size[0] != viewport_width
                )
                canvas.itemconfigure(
                    window_id,
                    width=viewport_width,
                    height=content_height,
                )
                canvas.configure(
                    scrollregion=(0, 0, viewport_width, content_height)
                )
                if width_changed:
                    row_width = max(1, viewport_width - 12)
                    for child in frame.winfo_children():
                        if (
                            getattr(child, "_fluid_viewport_row", False)
                            and getattr(child, "_fluid_viewport_width", None)
                            != row_width
                        ):
                            child.configure(width=row_width)
                            child._fluid_viewport_width = row_width
                frame._synced_viewport_size = current_size

    def _on_scrollable_viewport_configure(
        self, frame: ctk.CTkScrollableFrame, event: tk.Event
    ) -> None:
        """Keep live rows matched to a changed viewport width."""

        self._sync_scrollable_width(frame, event.width)

    @staticmethod
    def _set_scrollbar_visible(frame: ctk.CTkScrollableFrame, visible: bool) -> None:
        """Toggle the bar while permanently reserving its layout gutter.

        ``grid_remove`` normally gives the scrollbar's column back to the
        viewport.  When results then make the bar visible, every fluid row is
        narrowed and appears to jump left.  A fixed grid-column minimum keeps
        the viewport width identical in both states.
        """

        if isinstance(frame, VirtualListCanvas):
            frame.show_scrollbar(visible)
            return

        scrollbar = getattr(frame, "_scrollbar", None)
        if scrollbar is not None:
            parent = getattr(frame, "_parent_frame", None)
            if parent is not None:
                with contextlib.suppress(Exception):
                    requested = int(scrollbar.winfo_reqwidth())
                    configured = int(float(scrollbar.cget("width")))
                    reserved = max(12, requested, configured)
                    parent.grid_columnconfigure(1, minsize=reserved)
            if visible:
                scrollbar.grid()
            else:
                scrollbar.grid_remove()

        # Page rendering can reset the embedded window to its requested width.
        # Reassert the current viewport synchronously; the Canvas <Configure>
        # binding also handles width changes that occur after rows already exist.
        Panel._sync_scrollable_width(frame, force=True)
        frame.after_idle(
            lambda target=frame: Panel._sync_scrollable_width(target, force=True)
        )

    def _switch_tab(self, name: str) -> None:
        _log.debug("Tab: %s", name)
        self._active_tab = name
        if name == "Saved builds":
            self._refresh_saved_builds()
        tabs = {
            "Profile games": self.profile_tab,
            "Custom games": self.custom_tab,
            "Head-to-head": self.h2h_tab,
            "Saved builds": self.saved_tab,
            GUESS_TAB: self.guess_tab,
        }
        for tab_name, frame in tabs.items():
            if tab_name != name:
                frame.pack_forget()
        before = self._reference_layout_signature
        self._layout_reference_canvas()  # one tab takes the replay list's room
        if self._reference_layout_signature != before:
            # Settle the new room first, or the tab is drawn for the old one too.
            self.update_idletasks()
        tabs[name].pack(fill="both", expand=True)
        self._draw_header_navigation()
        self._place_notification_bar()
        self._schedule_stable_snapshot(260)

    def _place_notification_bar(self, *, compact: bool | None = None) -> None:
        """Render notifications directly on the active textured toolbar."""

        if not hasattr(self, "notify_bar"):
            return
        # A transparent CTk child still repaints its parent's flat colour, which
        # produced the visible dark rectangle.  The labels remain state holders,
        # but the visible string is drawn on the toolbar's own textured Canvas.
        self.notify_bar.place_forget()
        self._sync_toolbar_notice()
        if self._cancel_visible:
            self._place_cancel_button()

    def _counter_label(self):
        """The counter label belonging to the visible tab, or None for the rest.

        Each search tab owns one and they share the toolbar slot; without this,
        whichever searched last would have its count read as the others'.
        """
        return {
            "Profile games": getattr(self, "p_status", None),
            "Custom games": getattr(self, "c_status", None),
            "Head-to-head": getattr(self, "h_status", None),
        }.get(getattr(self, "_active_tab", "Profile games"))

    def _show_profile_status(self) -> None:
        """Expose profile status only when no newer notification has replaced it."""

        if self._active_notification_channel is not None:
            return
        if hasattr(self, "notification_message_stack"):
            self.notification_message_stack.pack_forget()
        if not self.notification_count_slot.winfo_manager():
            self.notification_count_slot.pack(
                side="right",
                fill="y",
                padx=(5, 5),
                before=self.notification_cancel_slot,
            )
        active = self._counter_label()
        for name in ("p_status", "c_status", "h_status"):
            label = getattr(self, name, None)
            if label is None or label is active:
                continue
            label.pack_forget()
        if active is not None and not active.winfo_manager():
            active.pack(fill="both", expand=True, padx=2, pady=3)
        self._render_toolbar_notice()

    def _operation_notice_active(self) -> bool:
        """True while a replay is being prepared or played.

        That operation owns the shared notification line for its whole run. A
        profile search or the MATCHES counter finishing meanwhile must not take
        it over: clearing it wiped both the "Playing: …" status and the progress
        line in one go, leaving a multi-gigabyte download with no sign of life.
        """
        return bool(getattr(self, "_playing", False))

    def _profile_status_changed(self, text: str) -> None:
        """A new count/loading state replaces any older inline notification."""

        if text and self._operation_notice_active():
            return  # the running replay keeps the line; see _operation_notice_active
        if text and self._game_open_notice:
            # Likewise the red "close the game" line: it is the only thing that
            # says why Play does nothing, so a search must not erase it. What the
            # search has to say is drawn under it.
            self._write_game_open_notice()
            return
        if text:
            self._clear_inline_notifications()
            if getattr(self, "_active_tab", "Profile games") in _COUNTER_TABS:
                self._show_profile_status()
        else:
            self._sync_toolbar_notice()  # the text is drawn on the toolbar: erase it there

    def _inline_notification_changed(self, channel: str, text: str) -> None:
        """Show only the newest notification in place of the MATCHES value."""

        other = "notify" if channel == "status" else "status"
        self._notification_texts[channel] = text
        if text:
            self._notification_texts[other] = ""
            other_widget = getattr(self, other, None)
            if isinstance(other_widget, SwitchingLabel):
                other_widget.set_text_silently("")
            self._active_notification_channel = channel
        elif self._active_notification_channel == channel:
            self._active_notification_channel = None
            if self._game_open_notice:  # nothing newer to say, and the game is still open
                self._write_game_open_notice()
                return
        self._sync_toolbar_notice()

    def _clear_inline_notifications(self) -> None:
        self._notification_texts = {"status": "", "notify": ""}
        self._active_notification_channel = None
        for name in ("status", "notify"):
            widget = getattr(self, name, None)
            if isinstance(widget, SwitchingLabel):
                widget.set_text_silently("")
        self._sync_toolbar_notice()

    def _sync_toolbar_notice(self) -> None:
        """Mutually swap MATCHES and the newest right-aligned notification."""

        if not hasattr(self, "notification_message_stack"):
            return
        stack = self.notification_message_stack
        for widget in (getattr(self, "status", None), getattr(self, "notify", None)):
            if widget is not None:
                widget.pack_forget()
        channel = self._active_notification_channel
        text = self._notification_texts.get(channel, "") if channel else ""
        if channel and text:
            self.notification_count_slot.pack_forget()
            if not stack.winfo_manager():
                stack.pack(side="left", fill="both", expand=True, padx=(4, 4), pady=3)
            getattr(self, channel).pack(fill="both", expand=True)
            self._render_toolbar_notice()
            return
        stack.pack_forget()
        if (
            (counter := self._counter_label()) is not None
            and str(counter.cget("text"))
        ):
            self._show_profile_status()
        else:
            self.notification_count_slot.pack_forget()
        self._render_toolbar_notice()

    def _notice_surface(self) -> ctk.CTkFrame | None:
        return {
            "Profile games": getattr(self, "profile_search_bar", None),
            "Custom games": getattr(self, "custom_search_bar", None),
            "Head-to-head": getattr(self, "h2h_search_bar", None),
            "Saved builds": getattr(self, "saved_section_bar", None),
            GUESS_TAB: getattr(getattr(self, "guess", None), "search_bar", None),
        }.get(getattr(self, "_active_tab", "Profile games"))

    def _ensure_notice_canvas_item(
        self, surface: ctk.CTkFrame
    ) -> tuple[tk.Canvas, int] | None:
        key = id(surface)
        cached = self._notice_canvas_items.get(key)
        if cached is not None:
            return cached[1], cached[2]
        canvas = getattr(surface, "_canvas", None)
        if canvas is None:
            return None
        item = canvas.create_text(
            0,
            0,
            text="",
            anchor="e",
            justify="right",
            fill=MUTED,
            font=(theme.FONT_BODY, 12),
            tags="toolbar_notice_text",
        )
        self._notice_canvas_items[key] = (surface, canvas, item)
        canvas.bind(
            "<Configure>",
            lambda _event, target=surface: self._layout_notice_canvas_item(target),
            add="+",
        )
        return canvas, item

    def _layout_notice_canvas_item(self, surface: ctk.CTkFrame) -> None:
        cached = self._notice_canvas_items.get(id(surface))
        if cached is None:
            return
        _, canvas, item = cached
        right_pad = 52 if self._cancel_visible and surface is self._notice_surface() else 16
        right = max(1, canvas.winfo_width() - right_pad)
        middle = max(1, canvas.winfo_height() // 2)
        below = self._notice_counter_items.get(id(surface))
        half = 0
        if below is not None and canvas.itemcget(below, "text"):
            _, top, _, bottom = canvas.bbox(below)
            half = (bottom - top) // 2  # two lines, centred together
            canvas.coords(below, right, middle + half)
            canvas.tag_raise(below)
        canvas.coords(item, right, middle - half)
        canvas.tag_raise(item)

    def _draw_notice_counter(self, surface: ctk.CTkFrame, canvas: tk.Canvas) -> None:
        """Under the red "close the game" line, what the visible tab's search says."""
        counter = self._counter_label()
        if counter is None or not str(counter.cget("text")):
            return
        below = self._notice_counter_items.get(id(surface))
        if below is None:
            below = canvas.create_text(
                0, 0, anchor="e", justify="right", font=(theme.FONT_BODY, 12),
                tags="toolbar_notice_counter",
            )
            self._notice_counter_items[id(surface)] = below
        canvas.itemconfigure(
            below, text=str(counter.cget("text")), fill=self._label_text_color(counter)
        )

    @staticmethod
    def _label_text_color(label: ctk.CTkLabel) -> str:
        color = label.cget("text_color")
        return label._apply_appearance_mode(color)

    def _render_toolbar_notice(self) -> None:
        """Draw the right-aligned notice text with no child background."""

        for key, (_, canvas, item) in self._notice_canvas_items.items():
            canvas.itemconfigure(item, text="")
            spin = self._notice_spin_items.get(key)
            below = self._notice_counter_items.get(key)
            for extra in (spin, below):
                if extra is not None:
                    canvas.itemconfigure(extra, text="")
        surface = self._notice_surface()
        if surface is None:
            return
        ensured = self._ensure_notice_canvas_item(surface)
        if ensured is None:
            return
        canvas, item = ensured
        channel = self._active_notification_channel
        if channel and self._notification_texts.get(channel):
            label = getattr(self, channel)
            text = self._notification_texts[channel]
        elif (
            (counter := self._counter_label()) is not None
            and str(counter.cget("text"))
        ):
            label = counter
            text = str(counter.cget("text"))
        else:
            label = self.status
            text = ""
        guessing = getattr(self, "_active_tab", "") == GUESS_TAB
        if guessing and text == "Ready.":
            text = ""  # the score belongs there
        self._notice_fill = self._label_text_color(label)
        canvas.itemconfigure(item, text=text, fill=self._notice_fill)
        if channel and text == self._GAME_OPEN_NOTICE:
            self._draw_notice_counter(surface, canvas)
        self._layout_notice_canvas_item(surface)
        if guessing:
            self.guess.board.notice_shown(canvas.bbox(item)[0] if text else None)
        self._draw_notice_spin()

    # ---- "still working" marker -----------------------------------------
    #
    # A long operation must never look frozen, and a percentage alone cannot
    # promise that: plenty of phases have nothing honest to measure, and even a
    # measured one can sit on the same whole number for a while on a slow disk.
    # So while one runs, a small marker moves beside the line. It is drawn as its
    # own canvas item, to the left of the text, rather than appended to it: the
    # text is right-aligned, so changing its length would shift every character
    # — the percentage included — back and forth on each frame.
    #
    # Each frame is one dot in three fixed slots, so the item's width never
    # changes either and the marker itself stays put.

    _NOTICE_SPIN_FRAMES = ("•  ", " • ", "  •", " • ")
    _NOTICE_SPIN_MS = 240
    _NOTICE_SPIN_GAP = 10  # px between the marker and the text it belongs to

    def _start_notice_spin(self) -> None:
        if self._notice_spin_job is None:
            self._notice_spin_job = self.after(self._NOTICE_SPIN_MS, self._notice_spin_tick)
        self._draw_notice_spin()

    def _stop_notice_spin(self) -> None:
        if self._notice_spin_job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(self._notice_spin_job)
            self._notice_spin_job = None
        self._draw_notice_spin()

    def _notice_spin_tick(self) -> None:
        if not self._operation_notice_active():
            self._notice_spin_job = None
            self._draw_notice_spin()  # nothing is running any more: clear it
            return
        self._notice_spin_step = (self._notice_spin_step + 1) % len(self._NOTICE_SPIN_FRAMES)
        # Reschedule before drawing: the drawer reads a pending job as "running".
        self._notice_spin_job = self.after(self._NOTICE_SPIN_MS, self._notice_spin_tick)
        self._draw_notice_spin()

    def _draw_notice_spin(self) -> None:
        """Place (or clear) the marker beside the current notice text."""
        surface = self._notice_surface()
        if surface is None:
            return
        cached = self._notice_canvas_items.get(id(surface))
        if cached is None:
            return
        _, canvas, text_item = cached
        spin = self._notice_spin_items.get(id(surface))
        running = self._notice_spin_job is not None
        bbox = canvas.bbox(text_item) if running else None
        has_text = bool(bbox) and bool(str(canvas.itemcget(text_item, "text")))
        if spin is None:
            if not (running and has_text):
                return
            spin = canvas.create_text(
                0,
                0,
                text="",
                anchor="e",
                fill=self._notice_fill,
                font=(theme.FONT_BODY, 12),
                tags="toolbar_notice_spin",
            )
            self._notice_spin_items[id(surface)] = spin
        if not (running and has_text):
            canvas.itemconfigure(spin, text="")
            return
        canvas.itemconfigure(
            spin,
            text=self._NOTICE_SPIN_FRAMES[self._notice_spin_step],
            fill=self._notice_fill,
        )
        canvas.coords(
            spin,
            max(1, bbox[0] - self._NOTICE_SPIN_GAP),
            max(1, canvas.winfo_height() // 2),
        )
        canvas.tag_raise(spin)

    def _place_cancel_button(self) -> None:
        y = {"Saved builds": 146, GUESS_TAB: 141}.get(
            getattr(self, "_active_tab", "Profile games"), 162
        )
        self._cancel_button.place(relx=1.0, x=-54, y=y, anchor="ne")
        self._cancel_button.lift()

    def _x_glyph_image(
        self, size: int = 22, stroke: float = 3.4, color: str = TEXT
    ) -> ctk.CTkImage:
        """A crisp, centred ✕ drawn as an image so the cancel button's glyph is
        pixel-centred and sized independently of any font's vertical metrics (a
        large ``×`` character sits low and stretches the button instead)."""
        from PIL import ImageDraw

        ss = 4  # supersample for smooth diagonals, then shrink
        s = size * ss
        m = int(s * 0.16)
        w = max(1, int(stroke * ss))
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.line((m, m, s - m, s - m), fill=color, width=w)
        draw.line((s - m, m, m, s - m), fill=color, width=w)
        return ctk.CTkImage(img.resize((size, size), Image.LANCZOS), size=(size, size))

    def _export_glyph_image(
        self, size: int = 16, stroke: float = 1.8, color: str = TEXT
    ) -> ctk.CTkImage:
        """The usual export mark (an arrow rising out of an open tray), drawn so it
        matches the other drawn glyphs instead of depending on emoji fonts."""
        from PIL import ImageDraw

        ss = 4
        s = size * ss
        m = int(s * 0.12)
        w = max(1, int(stroke * ss))
        c = s // 2
        head = int(s * 0.24)
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        tray_top = int(s * 0.52)
        draw.line(
            [(m, tray_top), (m, s - m), (s - m, s - m), (s - m, tray_top)],
            fill=color, width=w, joint="curve",
        )
        draw.line((c, m, c, int(s * 0.68)), fill=color, width=w)
        draw.line([(c - head, m + head), (c, m), (c + head, m + head)],
                  fill=color, width=w, joint="curve")
        return ctk.CTkImage(img.resize((size, size), Image.LANCZOS), size=(size, size))

    def _header_nav_geometry(
        self,
    ) -> tuple[tuple[str, int, int], ...]:
        """Return the hit/rule bounds for each header tab.

        Each slot hugs its own title plus 8 px, and the gaps share what is left
        of the 6-772 px span inside the 780 px canvas. Clearing the 500 px brand
        lockup is the canvas *offset*'s job (see ``_header_nav_parent_configure``)
        rather than a wider first margin.
        """

        cached = getattr(self, "_nav_geometry_cache", None)
        if cached is not None:
            return cached
        slots = []
        for name in _TAB_ORDER:
            image = self._tab_active_images.get(name)
            slots.append((name, (image.width() if image is not None else 120) + 8))
        left, right = 6, 772
        gap = (right - left - sum(width for _, width in slots)) / (len(slots) - 1)
        geometry = []
        x = float(left)
        for name, width in slots:
            geometry.append((name, round(x), round(x + width)))
            x += width + gap
        self._nav_geometry_cache = tuple(geometry)
        return self._nav_geometry_cache

    def _draw_header_navigation(self) -> None:
        """Composite transparent tab art and its rule over the live backdrop."""

        if not hasattr(self, "header_nav") or not self.header_nav.winfo_exists():
            return
        self.header_nav.delete("nav_foreground")
        for name, left, right in self._header_nav_geometry():
            image = (
                self._tab_active_images[name]
                if name == self._active_tab
                else self._tab_inactive_images[name]
            )
            if image is not None:
                self.header_nav.create_image(
                    (left + right) // 2,
                    22,
                    anchor="n",
                    image=image,
                    tags="nav_foreground",
                )
            if name != self._active_tab:
                continue
            center = (left + right) // 2
            gap = 9
            self.header_nav.create_line(
                left,
                67,
                center - gap,
                67,
                fill=GOLD,
                width=1,
                tags="nav_foreground",
            )
            self.header_nav.create_line(
                center + gap,
                67,
                right,
                67,
                fill=GOLD,
                width=1,
                tags="nav_foreground",
            )
            self.header_nav.create_line(
                left + 5,
                71,
                center - gap - 4,
                71,
                fill=GOLD_DARK,
                width=1,
                tags="nav_foreground",
            )
            self.header_nav.create_line(
                center + gap + 4,
                71,
                right - 5,
                71,
                fill=GOLD_DARK,
                width=1,
                tags="nav_foreground",
            )
            self.header_nav.create_polygon(
                center,
                60,
                center + 7,
                67,
                center,
                74,
                center - 7,
                67,
                fill=BG,
                outline=GOLD,
                width=1,
                tags="nav_foreground",
            )
            self.header_nav.create_polygon(
                center,
                64,
                center + 3,
                67,
                center,
                70,
                center - 3,
                67,
                fill=GOLD_BRIGHT,
                outline="",
                tags="nav_foreground",
            )

    def _draw_header_controls(self) -> None:
        """Swap the single panorama between maximize and restore chrome art."""

        if not hasattr(self, "header_art"):
            return
        filename = (
            "theme/header-backdrop-maximized.png"
            if self._window_maximized
            else "theme/header-backdrop.png"
        )
        image = self._asset_image(filename, (1600, 112))
        if image is not None:
            self.header_art.configure(image=image)
        self._draw_chrome_backdrop()  # keep the controls overlay in sync with the state

    _CHROME_LIFT = 0        # keep the controls where they're baked (no repositioning)
    _CHROME_ICON_CY = 40    # baked vertical centre of the icons within the strip
    _CHROME_GLOW_W = 46     # equal hover-cell size (frameless background brighten)
    _CHROME_GLOW_H = 40
    _CHROME_GLOW_ALPHA = 32  # 0-255: subtle, like a modern title-bar button hover

    def _chrome_backdrop_name(self) -> str:
        return (
            "theme/header-backdrop-maximized.png"
            if self._window_maximized
            else "theme/header-backdrop.png"
        )

    def _chrome_photos(self) -> dict[str, ImageTk.PhotoImage]:
        """Build (and cache per maximize state) the strip images: a ``base`` with the
        controls lifted, plus one variant per control with a soft frameless glow
        composited behind it. Swapping these gives modern hover with no seams."""
        state = self._window_maximized
        cached = self._chrome_photo_cache.get(state)
        if cached is not None:
            return cached
        from PIL import Image, ImageDraw

        lift = self._CHROME_LIFT
        strip = (
            Image.open(ASSET_DIR / self._chrome_backdrop_name())
            .convert("RGBA")
            .crop((1600 - self._chrome_strip_w, 0, 1600, 66))
            .copy()
        )
        if lift:  # optionally raise the baked icons; disabled (lift=0) keeps them exact
            icons = [strip.crop(box) for _n, _cx, box, _s, _a in self._chrome_buttons]
            for (_n, _cx, box, esrc, _a), icon in zip(
                self._chrome_buttons, icons, strict=True
            ):
                x0, y0, x1, y1 = box
                # Erase the baked icon with a clean same-row patch, then repaste only
                # its glyph (a luminance mask drops the dark local background) higher.
                strip.paste(strip.crop((esrc, y0, esrc + (x1 - x0), y1)), (x0, y0))
                mask = icon.convert("L").point(
                    lambda v: 0 if v < 40 else min(255, (v - 40) * 3)
                )
                strip.paste(icon, (x0, y0 - lift), mask)
        photos = {"base": ImageTk.PhotoImage(strip, master=self.header_controls)}
        cy = self._CHROME_ICON_CY - lift
        gw, gh = self._CHROME_GLOW_W, self._CHROME_GLOW_H
        for name, cx, _box, _s, _a in self._chrome_buttons:
            overlay = Image.new("RGBA", strip.size, (0, 0, 0, 0))
            ImageDraw.Draw(overlay).rounded_rectangle(
                (cx - gw / 2, cy - gh / 2, cx + gw / 2, cy + gh / 2),
                radius=9, fill=(255, 255, 255, self._CHROME_GLOW_ALPHA),
            )
            merged = Image.alpha_composite(strip, overlay)
            photos[name] = ImageTk.PhotoImage(merged, master=self.header_controls)
        self._chrome_photo_cache[state] = photos
        return photos

    def _draw_chrome_backdrop(self) -> None:
        """Show the base strip, or the hovered control's glow variant."""
        if not hasattr(self, "header_controls"):
            return
        with contextlib.suppress(Exception):
            photos = self._chrome_photos()
            photo = photos.get(self._chrome_hover_region or "base", photos["base"])
            if self._chrome_bg_item is None:
                self._chrome_bg_item = self.header_controls.create_image(
                    0, 0, anchor="nw", image=photo
                )
            else:
                self.header_controls.itemconfigure(self._chrome_bg_item, image=photo)
            self.header_controls._chrome_ref = photo  # keep a reference alive

    def _chrome_region_at(self, x: float, y: float) -> str | None:
        cy = self._CHROME_ICON_CY - self._CHROME_LIFT
        if abs(y - cy) > self._CHROME_GLOW_H / 2:
            return None
        for name, cx, _box, _s, _a in self._chrome_buttons:
            if abs(x - cx) <= self._CHROME_GLOW_W / 2:
                return name
        return None

    def _on_chrome_motion(self, event: tk.Event) -> None:
        region = self._chrome_region_at(event.x, event.y)
        self.header_controls.configure(cursor="hand2" if region else "arrow")
        if region != self._chrome_hover_region:
            self._chrome_hover_region = region
            self._draw_chrome_backdrop()

    def _on_chrome_leave(self, _event: tk.Event) -> None:
        if self._chrome_hover_region is not None:
            self._chrome_hover_region = None
            self._draw_chrome_backdrop()

    def _on_chrome_click(self, event: tk.Event) -> str | None:
        region = self._chrome_region_at(event.x, event.y)
        for name, _cx, _box, _s, action in self._chrome_buttons:
            if name == region:
                action()
                return "break"
        self._start_title_drag(event)  # empty strip acts like the title bar
        return None

    def _header_nav_offset_at(self, width: int, compact: bool) -> int:
        """How far from the window's centre the tabs belong at this width."""

        if compact:
            # The 500 px brand lockup is hidden at this density, so the tab
            # canvas can stay centred — except near the 1180 px minimum window,
            # where centring would slide its right edge under the window
            # controls. Nudge left by exactly the overlap, and only then.
            slack = (width - self._chrome_strip_w) - (width / 2 + 390) - 8
            return min(0, round(slack))
        # The brand lockup occupies x 0-500 whatever the window width, so
        # the nav is nudged right by however much centring would push its
        # first title under it — which is nothing once the window is wide
        # enough, where the original -44 reference offset takes over again.
        return max(-44, round(886 - width / 2))

    def _place_compact_brand_text(self, width: int) -> None:
        """Show the name beside the logo, or the logo alone where the tabs need
        its place."""

        x = 112
        text_end = x + self.brand_subtitle_label.cget("width")
        nav_left = width / 2 + self._header_nav_offset - int(self.header_nav.cget("width")) / 2
        if nav_left + self._header_nav_geometry()[0][1] >= text_end + 8:
            self.brand_title_label.place(x=x, y=27)
            self.brand_subtitle_label.place(x=x, y=62)
        else:
            self.brand_title_label.place_forget()
            self.brand_subtitle_label.place_forget()

    def _place_header_nav(self, offset: int, header_width: int) -> None:
        """Place the nav canvas, keeping its backdrop crop in step."""

        self._header_nav_offset = offset
        self.header_nav.place_configure(relx=0.5, x=offset)
        self._draw_header_navigation()
        self._align_header_nav_background(header_width)

    def _align_header_nav_background(self, header_width: int | None = None) -> None:
        """Align the Canvas crop with the identically placed header bitmap."""

        if not hasattr(self, "_header_nav_backdrop_item"):
            return
        width = header_width or self._header_nav_parent.winfo_width()
        nav_width = int(self.header_nav.cget("width"))
        nav_offset = getattr(self, "_header_nav_offset", 0)
        nav_left = round(width * 0.5 + nav_offset - nav_width / 2)
        backdrop_left = width - 1 - 1600
        self.header_nav.coords(
            self._header_nav_backdrop_item,
            backdrop_left - nav_left,
            -44,
        )

    def _header_nav_parent_configure(self, event: tk.Event) -> None:
        self._align_header_nav_background(event.width)

    def _header_nav_click(self, event: tk.Event) -> None:
        self.header_nav.focus_set()
        for name, left, right in self._header_nav_geometry():
            if left <= event.x <= right:
                self._switch_tab(name)
                return

    def _header_nav_step(self, delta: int) -> None:
        index = (_TAB_ORDER.index(self._active_tab) + delta) % len(_TAB_ORDER)
        self._switch_tab(_TAB_ORDER[index])

    def _header_nav_previous(self, _event: tk.Event) -> str:
        self._header_nav_step(-1)
        return "break"

    def _header_nav_next(self, _event: tk.Event) -> str:
        self._header_nav_step(1)
        return "break"

    def _header_nav_activate(self, _event: tk.Event) -> str:
        self._switch_tab(self._active_tab)
        return "break"

    def _show_info(self) -> None:
        if self._info_window is not None and self._info_window.winfo_exists():
            self._info_window.focus()
            self._info_window.lift()
            return

        window = theme.Dialog(self)
        self._info_window = window
        window.title("About")
        window.geometry("560x720")
        window.resizable(False, False)
        window.configure(fg_color=BG)
        window.transient(self)
        window.grab_set()
        window.protocol("WM_DELETE_WINDOW", self._close_info)

        shell = ctk.CTkFrame(window, **theme.panel_style(strong=True))
        shell.pack(fill="both", expand=True, padx=8, pady=8)
        about_title_image = self._gold_text_image(
            "AoE IV\nREPLAY LAUNCHER", 20, align="center"
        )
        about_title_size = about_title_image.cget("size")
        ctk.CTkLabel(
            shell,
            text="",
            image=about_title_image,
            width=about_title_size[0],
            height=about_title_size[1],
            fg_color="transparent",
        ).pack(pady=(24, 8))
        theme.OrnateRule(shell, bg=PANEL, color=GOLD_DARK, height=14).pack(
            fill="x", padx=28
        )
        ctk.CTkLabel(
            shell,
            text=(
                "AoE4 Replay Launcher is a free, unofficial, and open-source program "
                "that allows you to download and watch all available Age of "
                "Empires IV replays.\n\n"
                "Under normal circumstances, game replays become unusable after "
                "a patch. This program plays these replays by reconstructing the "
                "older game versions whenever necessary.\n\n"
                "You must own a legitimate Steam copy of Age of Empires IV to "
                "use it. External tools and files are downloaded automatically "
                "when needed.\n\n"
                "For any issues, suggestions, or contact, you can use the "
                "buttons below."
            ),
            text_color=theme.TEXT_SOFT,
            font=self.font_normal,
            wraplength=500,
            justify="left",
            anchor="w",
        ).pack(fill="x", padx=30, pady=(0, 20))

        links = ctk.CTkFrame(shell, fg_color="transparent")
        links.pack()
        for icon_path, icon_size, url in (
            ("social/github.png", (42, 42), INFO_GITHUB_URL),
            ("social/discord.png", (42, 42), INFO_DISCORD_URL),
            ("social/gmail.png", (36, 27), INFO_GMAIL_URL),
        ):
            icon = self._asset_image(icon_path, icon_size)
            ctk.CTkButton(
                links,
                text="",
                image=icon,
                width=66,
                height=66,
                fg_color=CARD,
                hover_color=NEUTRAL_HOVER,
                border_width=1,
                border_color=GOLD_DARK,
                corner_radius=3,
                command=lambda target=url: webbrowser.open(target),
            ).pack(side="left", padx=8)

        # Decorative logo below the links — larger than the icons, not clickable.
        dclogo = self._asset_image("dclogo.png", (100, 100))
        if dclogo:
            ctk.CTkLabel(shell, text="", image=dclogo, fg_color="transparent").pack(
                pady=(22, 18)
            )

        # Placed rather than packed, so it sits in the corner without adding height.
        export_button = ctk.CTkButton(
            shell, text="Export logs", width=124, height=30, font=self.font_meta,
            image=self._export_glyph_image(), compound="left",
            **theme.button_style("neutral"),
        )
        export_button.configure(command=lambda: self._export_logs(export_button))
        export_button.place(relx=1.0, rely=1.0, anchor="se", x=-12, y=-12)

        window.update_idletasks()
        # Text does not always shrink with the window scaling, so on some displays
        # the content is taller than 720: grow downward until all of it shows.
        need = window._reverse_window_scaling(window.winfo_reqheight())
        room = window._reverse_window_scaling(window.winfo_screenheight() - 80)
        height = max(720, min(need, room))
        if height > 720:
            window.geometry(f"560x{height}")
            window.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - window.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - window.winfo_height()) // 2
        window.geometry(f"+{x}+{y}")
        window.focus()

    def _export_logs(self, button: ctk.CTkButton) -> None:
        """Save every launcher, wrapper and game log into one zip the user picks."""
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        desktop = Path.home() / "Desktop"
        picked = filedialog.asksaveasfilename(
            parent=self._info_window or self,
            title="Save the logs",
            defaultextension=".zip",
            initialfile=f"AoE4ReplayLauncher-logs-{stamp}.zip",
            initialdir=str(desktop if desktop.is_dir() else Path.home()),
            filetypes=[("Zip archive", "*.zip")],
        )
        if not picked:
            return
        dest = Path(picked)
        _log.info("Log export requested")
        button.configure(state="disabled", text="Exporting…")

        def done(error: Exception | None) -> None:
            with contextlib.suppress(Exception):
                button.configure(state="normal", text="Export logs")
            if error is not None:
                self._info("Export failed", f"The logs could not be saved.\n\n{error}")
                return
            # Show the new zip in Explorer, selected, ready to attach to a report.
            with contextlib.suppress(OSError):
                subprocess.Popen(["explorer", f"/select,{os.path.normpath(dest)}"])

        def worker() -> None:
            error: Exception | None = None
            try:
                logexport.export(self.cfg, dest, version=__version__)
            except Exception as exc:  # noqa: BLE001 - reported in a dialog
                error = exc
                _log.warning("Exporting the logs failed", exc_info=True)
            self.after(0, lambda: done(error))

        threading.Thread(target=worker, name="log-export", daemon=True).start()

    def _close_info(self) -> None:
        if self._info_window is not None:
            self._info_window.grab_release()
            self._info_window.destroy()
            self._info_window = None

    # ---- themed modal dialogs (replace the native white messageboxes) -------

    def _modal(
        self, title, message, *, buttons, danger=False, title_color=TEXT,
        links=None, tail=None,
    ):
        """A panel-themed modal matching the sign-in / info dialogs.

        ``buttons`` is a list of ``(label, value)``; the last one is the primary
        action (accent, or red when ``danger``). Blocks until the user chooses
        and returns that value (``None`` if the window is just closed).

        ``links`` is an optional list of ``(text, url)`` drawn under the message,
        each on its own line and clickable when it has a url, for a dialog that
        names things the reader may want to open. ``tail`` is a second block of
        message text placed after them."""
        if self._closed_hidden:  # nobody could answer it
            _log.info("Dialog not shown, the window is closed: %s", title)
            return None
        prev_grab = None
        with contextlib.suppress(Exception):
            prev_grab = self.grab_current()
        owner = prev_grab if prev_grab is not None and prev_grab.winfo_exists() else self
        win = theme.Dialog(owner)
        win.title(title)
        win.resizable(False, False)
        win.configure(fg_color=BG)
        # A nested message (notably Steam privacy) belongs to the currently
        # grabbed modal, not the main window. This keeps it above its caller.
        win.transient(owner)
        result = {"value": None}

        shell = ctk.CTkFrame(win, **theme.panel_style(strong=True))
        shell.pack(fill="both", expand=True, padx=8, pady=8)

        ctk.CTkLabel(
            shell, text=title.upper(), text_color=title_color,
            font=theme.font(18, weight="bold", family=theme.FONT_DISPLAY),
            wraplength=440, justify="left",
        ).pack(padx=28, pady=(24, 8), anchor="w")
        theme.OrnateRule(shell, bg=PANEL, color=GOLD_DARK, height=12).pack(
            fill="x", padx=24
        )
        ctk.CTkLabel(
            shell, text=message, text_color=theme.TEXT_SOFT, font=self.font_normal,
            wraplength=440, justify="left",
        ).pack(padx=28, pady=(8, 20) if not links else (8, 6), anchor="w")

        if links:
            # The named things themselves, each its own line, so a name is written
            # once and is the link — not printed as text and again as an address.
            # An entry without a url stays plain: it has nowhere to go.
            link_box = ctk.CTkFrame(shell, fg_color="transparent")
            link_box.pack(fill="x", padx=44, pady=(0, 6))
            for text, url in links:
                item = ctk.CTkLabel(
                    link_box,
                    text=text,
                    text_color=GOLD_BRIGHT if url else theme.TEXT_SOFT,
                    font=ctk.CTkFont(
                        family=theme.FONT_BODY, size=16, underline=bool(url)
                    ),
                    cursor="hand2" if url else "",
                    anchor="w",
                    wraplength=424,
                    justify="left",
                )
                item.pack(fill="x", anchor="w", pady=1)
                if not url:
                    continue
                item.bind("<Button-1>", lambda _e, target=url: webbrowser.open(target))
                item.bind("<Enter>", lambda _e, w=item: w.configure(text_color=GOLD))
                item.bind("<Leave>", lambda _e, w=item: w.configure(text_color=GOLD_BRIGHT))

        if tail:
            ctk.CTkLabel(
                shell, text=tail, text_color=theme.TEXT_SOFT, font=self.font_normal,
                wraplength=440, justify="left",
            ).pack(padx=28, pady=(6, 20), anchor="w")

        def _choose(value):
            result["value"] = value
            with contextlib.suppress(Exception):
                win.grab_release()
            win.destroy()
            if prev_grab is not None:
                with contextlib.suppress(Exception):
                    if prev_grab.winfo_exists():
                        prev_grab.grab_set()

        row = ctk.CTkFrame(shell, fg_color="transparent")
        row.pack(padx=28, pady=(0, 22), anchor="e")
        for index, (label, value) in enumerate(buttons):
            primary = index == len(buttons) - 1
            kind = "danger" if primary and danger else "primary" if primary else "neutral"
            ctk.CTkButton(
                row, text=label, width=120, height=40, font=self.font_bold,
                command=lambda v=value: _choose(v),
                **theme.button_style(kind),
            ).pack(side="left", padx=(8, 0))
        win.protocol("WM_DELETE_WINDOW", lambda: _choose(None))

        win.update_idletasks()
        w, h = win.winfo_reqwidth(), win.winfo_reqheight()
        x = owner.winfo_rootx() + (owner.winfo_width() - w) // 2
        y = owner.winfo_rooty() + (owner.winfo_height() - h) // 2
        win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()
        win.lift(owner)
        win.focus_force()
        win.after_idle(lambda: win.winfo_exists() and win.lift(owner))
        win.wait_window()
        return result["value"]

    def _info(self, title: str, message: str) -> None:
        self._modal(title, message, buttons=[("OK", True)])

    # ---- replay chat ------------------------------------------------------

    def _show_chat(self, path: Path, summary: dict | None) -> None:
        """Read a replay's chat off the UI thread, then show it in a modal. A full
        chat loaded earlier for the match is shown instead, with no download."""
        game_id = int((summary or {}).get("game_id") or 0) or self._replay_game_id(path)
        downloads_dir = self.cfg.downloads_dir

        def worker() -> None:
            try:
                log = replaychat.read_chat_log(path)
            except Exception as exc:  # noqa: BLE001 - any unreadable file reads as "no chat"
                _log.warning("Could not read the chat of %s: %s: %s",
                             path.name, type(exc).__name__, exc)
                detail = str(exc)
                self.after(0, lambda: self._error(
                    "Chat unavailable",
                    f"The chat in this replay couldn't be read.\n\n{detail}",
                ))
                return
            full = fullchat.cached(downloads_dir, game_id) if game_id else None
            # Counts only, never the messages.
            _log.info("Chat opened for %s: %d message(s) in this replay%s", path.name,
                      len(log.messages), ", full chat from the cache" if full else "")
            self.after(0, lambda: self._chat_modal(log, summary, game_id=game_id, full=full))

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _chat_side_colors(summary: dict | None) -> dict[int, str]:
        """Sender profile id -> name colour: the searched side in gold, the
        other side in a cool tone, so who said what reads at a glance."""
        summary = summary or {}
        colors: dict[int, str] = {}
        for team, key, color in (
            ("team1", "_id1", GOLD_BRIGHT), ("team2", "_id2", CHAT_OTHER_SIDE),
        ):
            players = [p.get("_pid") for p in summary.get(team) or []] or [summary.get(key)]
            for pid in players:
                with contextlib.suppress(TypeError, ValueError):
                    colors[int(pid)] = color
        return colors

    @staticmethod
    def _chat_result_colors(summary: dict | None) -> tuple[str, str]:
        """Name colours for the two sides in the header: green for the side
        that won, red for the side that lost, plain when the result is unknown."""
        summary = summary or {}
        winner = summary.get("winner")
        if winner is None:
            return TEXT, TEXT
        first = GREEN if winner == summary.get("_id1") else LOSS
        second = GREEN if winner == summary.get("_id2") else LOSS
        return first, second

    @staticmethod
    def _chat_transcript(messages: list[replaychat.ChatMessage]) -> str:
        """The chat as plain text for the clipboard, one ``[mm:ss] name: text`` a line."""
        return "\n".join(f"[{m.clock}] {m.name}: {m.text}" for m in messages)

    @staticmethod
    def _chat_recorder_name(log: replaychat.ChatLog, summary: dict | None) -> str | None:
        """Name of the player who recorded the replay: from the match's rosters,
        else from their own messages; None when neither says."""
        pid = log.recorder_id
        if pid is None:
            return None
        summary = summary or {}
        for team in ("team1", "team2"):
            for player in summary.get(team) or []:
                if player.get("_pid") == pid and player.get("name"):
                    return str(player["name"])
        for key, name in (("_id1", "name1"), ("_id2", "name2")):
            if summary.get(key) == pid and summary.get(name):
                return str(summary[name])
        return next((m.name for m in log.messages if m.sender_id == pid), None)

    @staticmethod
    def _chat_note(
        recorder: str | None,
        full: fullchat.FullChat | None,
        *,
        loading: tuple[int, int] | None = None,
        error: str | None = None,
    ) -> str:
        """The line under the match row: what the list holds, or is missing.

        A single replay holds only its recorder's lines, so until the other
        players' replays are in, the note says whose messages are showing."""
        whose = f"{recorder}'s" if recorder else "the recording player's"
        if loading is not None:
            done, total = loading
            step = f" {done}/{total}" if total else ""
            return f"Loading the chat…{step}"
        if error is not None:
            return f"Only {whose} messages are shown: {error}"
        if full is None:
            return (
                f"Only {whose} messages: a replay keeps just the chat of the player "
                "who recorded it."
            )
        gone = len(full.missing) + len(full.failed)
        if not gone:
            return ""
        if full.rate_limited:
            why = "the replay service is busy; open the chat again in a few minutes"
        elif full.failed:
            why = "some downloads failed; open the chat again to retry"
        else:
            why = "their replays are no longer available"
        players = "player's" if gone == 1 else "players'"
        return f"{gone} {players} messages are missing: {why}."

    def _chat_modal(
        self,
        log: replaychat.ChatLog,
        summary: dict | None,
        *,
        game_id: int | None = None,
        full: fullchat.FullChat | None = None,
    ) -> None:
        self._close_chat_window()
        win = theme.Dialog(self)
        self._chat_window = win
        win.title("Match chat")
        # A borderless popover with rounded corners: the window itself is the
        # see-through key colour, and the rounded shell is drawn on top of it.
        win.overrideredirect(True)
        win.resizable(False, False)
        win.configure(fg_color=CHAT_MODAL_KEY)
        with contextlib.suppress(tk.TclError):
            win.attributes("-transparentcolor", CHAT_MODAL_KEY)
        win.transient(self)
        # Set when the window goes. A full-chat load that hasn't started yet is
        # then dropped; one already running finishes and saves its result, so
        # a window closed by mistake costs no second download when reopened.
        closed = threading.Event()
        state = {"messages": full.messages if full else log.messages}

        surface = theme.PANEL_ALT
        shell = ctk.CTkFrame(
            win, fg_color=surface, bg_color=CHAT_MODAL_KEY, border_color=GOLD_DARK,
            border_width=1, corner_radius=14,
        )
        shell.pack(fill="both", expand=True)

        def close(_event=None) -> None:
            closed.set()
            if getattr(self, "_chat_window", None) is win:
                self._chat_window = None
                self._chat_close = None
            with contextlib.suppress(tk.TclError):
                win.destroy()
            # The chat took keyboard focus with focus_force, and Windows does not
            # hand it back to the frameless launcher when the chat goes: fields
            # would look focused but get no keys. Give it back explicitly, to the
            # widget the click just landed on (a field), else the last one used.
            self.after_idle(self._return_focus_to_launcher)

        self._chat_close = close

        # Title row: icon + MATCH CHAT, and a close cross on the right.
        recorder = self._chat_recorder_name(log, summary)
        auto_load = bool(game_id) and full is None
        # While loading, the list area says so; the note is for what is shown.
        note_text = "" if auto_load else self._chat_note(recorder, full)
        header = ctk.CTkFrame(shell, fg_color="transparent")
        header.pack(fill="x", padx=28, pady=(22, 0))
        ctk.CTkLabel(
            header, text="", image=self._asset_image("theme/icon-chat.png", (24, 24)),
        ).pack(side="left", padx=(0, 12))
        ctk.CTkLabel(
            header, text="MATCH CHAT", text_color=GOLD_BRIGHT,
            font=theme.font(20, weight="bold", family=theme.FONT_DISPLAY),
        ).pack(side="left")
        close_icon = self._asset_image("theme/icon-close.png", (18, 18))
        close_hover = self._hover_asset_image("theme/icon-close.png", (18, 18)) or close_icon
        close_btn = ctk.CTkLabel(header, text="", image=close_icon, cursor="hand2")
        close_btn.pack(side="right")
        close_btn.bind("<Button-1>", close)
        close_btn.bind("<Enter>", lambda _e: close_btn.configure(image=close_hover))
        close_btn.bind("<Leave>", lambda _e: close_btn.configure(image=close_icon))

        # Match row: who played (coloured by result) on the left; map and the
        # replay's own length (same clock as the chat) on the right.
        info = ctk.CTkFrame(shell, fg_color="transparent")
        info.pack(fill="x", padx=28, pady=(14, 0))
        if summary:
            color1, color2 = self._chat_result_colors(summary)
            for text, color, font in (
                (summary.get("name1") or "?", color1, self.font_bold),
                ("vs", MUTED, self.font_normal),
                (summary.get("name2") or "?", color2, self.font_bold),
            ):
                ctk.CTkLabel(info, text=text, text_color=color, font=font).pack(
                    side="left", padx=(0, 8)
                )
        def length_text(full_chat: fullchat.FullChat | None) -> str:
            # A player who left early recorded a shorter replay than the match.
            seconds = max(log.seconds, full_chat.seconds if full_chat else 0.0)
            return replaychat.format_clock(seconds)

        facts = [("theme/icon-clock.png", length_text(full))]
        if summary and summary.get("map"):
            facts.insert(0, ("theme/icon-map.png", str(summary["map"])))
        length_label = None
        for position, (icon, text) in enumerate(reversed(facts)):
            # Packed from the right edge inwards, with air between the facts.
            label = ctk.CTkLabel(
                info, text=text, text_color=theme.TEXT_SOFT, font=self.font_normal,
            )
            label.pack(side="right", padx=(0, 18 if position else 0))
            if icon.endswith("clock.png"):
                length_label = label
            ctk.CTkLabel(info, text="", image=self._asset_image(icon, (18, 18))).pack(
                side="right", padx=(0, 8)
            )
        # Whose messages these are (or which are missing), right under the match.
        note = ctk.CTkLabel(
            shell, text=note_text, text_color=MUTED, font=self.font_meta,
            wraplength=CHAT_MODAL_WIDTH, justify="left", anchor="w",
        )
        note_slot = ctk.CTkFrame(shell, fg_color="transparent", height=1)
        note_slot.pack(fill="x", padx=28)
        theme.OrnateRule(shell, bg=surface, color=GOLD_DARK, height=12).pack(
            fill="x", padx=CHAT_MODAL_WIDTH // 4, pady=(14, 10)
        )

        def show_note(text: str, color: str = MUTED) -> None:
            note.configure(text=text, text_color=color)
            if text:
                note.pack(in_=note_slot, fill="x", pady=(8, 0))
            else:
                note.pack_forget()

        show_note(note_text)

        # The messages live in their own frame, so a full-chat load can redraw
        # them in place without rebuilding the window.
        content = ctk.CTkFrame(shell, fg_color="transparent")
        content.pack(fill="x")
        colors = self._chat_side_colors(summary)
        scroll: dict[str, ctk.CTkScrollableFrame | None] = {"body": None}

        def render(messages: list[replaychat.ChatMessage]) -> None:
            for child in content.winfo_children():
                child.destroy()
            scroll["body"] = None
            if not messages:
                ctk.CTkLabel(
                    content, text="No one wrote in the chat during this match.",
                    text_color=theme.TEXT_SOFT, font=self.font_normal,
                ).pack(padx=28, pady=(10, 18), anchor="w")
                return
            body = ctk.CTkScrollableFrame(
                content, width=CHAT_MODAL_WIDTH, height=CHAT_MODAL_MAX_HEIGHT,
                fg_color="transparent",
                scrollbar_button_color=GOLD_DARK, scrollbar_button_hover_color=GOLD,
            )
            body.pack(fill="both", padx=22, pady=(0, 10))
            scroll["body"] = body
            for index, message in enumerate(messages):
                row = ctk.CTkFrame(
                    body, corner_radius=6,
                    fg_color=theme.CARD_HOVER if index % 2 == 0 else "transparent",
                )
                row.pack(fill="x", pady=(0, 4))
                row.grid_columnconfigure(1, weight=1)
                ctk.CTkLabel(
                    row, text=message.clock, text_color=MUTED, font=self.font_meta,
                ).grid(row=0, column=0, sticky="nw", padx=(16, 14), pady=(10, 0))
                ctk.CTkLabel(
                    row, text=message.name, text_color=colors.get(message.sender_id, TEXT),
                    font=self.font_bold, anchor="w",
                ).grid(row=0, column=1, sticky="w", pady=(8, 0), padx=(0, 16))
                ctk.CTkLabel(
                    row, text=message.text, text_color=theme.TEXT_SOFT,
                    font=self.font_normal, anchor="w", justify="left",
                    wraplength=CHAT_MODAL_WIDTH - 130,
                ).grid(row=1, column=1, sticky="w", pady=(0, 10), padx=(0, 16))

        # Footer: a thin rule, the message count and Copy chat.
        ctk.CTkFrame(shell, height=1, fg_color=DIVIDER).pack(fill="x", padx=28)
        footer = ctk.CTkFrame(shell, fg_color="transparent")
        footer.pack(fill="x", padx=28, pady=(14, 20))
        count = ctk.CTkLabel(footer, text="", text_color=theme.TEXT_SOFT, font=self.font_normal)
        count.pack(side="left", pady=8)
        copy_btn = ctk.CTkButton(
            footer, text="Copy chat", width=140, height=40, font=self.font_bold,
            image=self._asset_image("theme/icon-copy.png", (18, 18)), compound="left",
            **theme.button_style("gold"),
        )

        def copy() -> None:
            self.clipboard_clear()
            self.clipboard_append(self._chat_transcript(state["messages"]))
            copy_btn.configure(text="Copied")
            win.after(
                1500,
                lambda: copy_btn.winfo_exists() and copy_btn.configure(text="Copy chat"),
            )

        copy_btn.configure(command=copy)

        def show(messages: list[replaychat.ChatMessage]) -> None:
            state["messages"] = messages
            render(messages)
            total = len(messages)
            count.configure(text=f"{total} message" + ("" if total == 1 else "s"))
            if not messages:
                copy_btn.pack_forget()
            elif not copy_btn.winfo_manager():
                copy_btn.pack(side="right")

        if not auto_load:
            show(state["messages"])
        else:
            # The whole chat appears at once when every replay is in, rather
            # than growing line by line; until then the list area says it's
            # loading and how far along it is.
            for child in content.winfo_children():
                child.destroy()
            loading = ctk.CTkLabel(
                content, text=self._chat_note(recorder, None, loading=(0, 0)),
                text_color=theme.TEXT_SOFT, font=self.font_normal,
            )
            loading.pack(padx=28, pady=(10, 18), anchor="w")

            def progress(done: int, total: int) -> None:
                if not closed.is_set() and loading.winfo_exists():
                    loading.configure(
                        text=self._chat_note(recorder, None, loading=(done, total))
                    )

            def finished(result: fullchat.FullChat) -> None:
                if closed.is_set():
                    return
                if length_label is not None:
                    length_label.configure(text=length_text(result))
                show_note(self._chat_note(recorder, result))
                show(result.messages)
                fit()

            def failed(message: str) -> None:
                if "HTTP 429" in message:  # the long rate-limit text, said briefly
                    message = ("the replay service is limiting requests; open the "
                               "chat again in a few minutes.")
                if not closed.is_set():
                    show_note(self._chat_note(recorder, None, error=message))
                    show(log.messages)  # what this replay alone holds
                    fit()

            lock = getattr(self, "_full_chat_lock", None)
            if lock is None:
                lock = self._full_chat_lock = threading.Lock()

            def worker() -> None:
                # One load at a time: a window opened while an earlier load is
                # still running (its window may be closed) waits for it instead of
                # running beside it, then finds its result saved if it was this match.
                with lock:
                    if closed.is_set():
                        return  # closed while queued: never started, nothing lost
                    # The run this one waited for may have just saved this very
                    # match: then there is nothing to fetch.
                    saved = fullchat.cached(self.cfg.downloads_dir, game_id)
                    if saved is not None:
                        self.after(0, lambda: finished(saved))
                        return
                    try:
                        result = fullchat.load_full_chat(
                            game_id, log,
                            on_progress=lambda d, t: self.after(0, lambda: progress(d, t)),
                        )
                    except fullchat.Cancelled:
                        return
                    except Exception as exc:  # noqa: BLE001 - shown in the window, not raised
                        _log.warning("Full chat for match %s failed: %s: %s",
                                     game_id, type(exc).__name__, exc)
                        text = str(exc) or "the replay service couldn't be reached."
                        self.after(0, lambda: failed(text))
                        return
                    # Saved inside the lock, so a window waiting on it finds it
                    # (and even if this window was closed as the last file landed).
                    fullchat.save(self.cfg.downloads_dir, game_id, result)
                self.after(0, lambda: finished(result))

            threading.Thread(target=worker, daemon=True).start()

        win.protocol("WM_DELETE_WINDOW", close)
        win.bind("<Escape>", close)
        # A click anywhere in the launcher closes it. This listens for the click
        # itself, not for focus leaving: CTkToplevel hides and re-shows itself
        # right after opening (to colour its title bar), which drops focus.
        if not getattr(self, "_chat_outside_click_bound", False):
            self.bind("<ButtonPress>", self._close_chat_on_outside_click, add="+")
            self._chat_outside_click_bound = True

        def fit() -> None:
            """Size the list to its messages (up to the cap; it scrolls past that)
            and keep the window centred on the launcher."""
            win.update_idletasks()
            body = scroll["body"]
            if body is not None:
                body.configure(height=min(CHAT_MODAL_MAX_HEIGHT, body.winfo_reqheight()))
                win.update_idletasks()
            w, h = win.winfo_reqwidth(), win.winfo_reqheight()
            x = self.winfo_rootx() + (self.winfo_width() - w) // 2
            y = self.winfo_rooty() + (self.winfo_height() - h) // 2
            win.geometry(f"{w}x{h}+{max(x, 0)}+{max(y, 0)}")

        fit()
        # No grab: the launcher stays clickable, and a click on it closes this.
        win.lift(self)
        win.focus_force()
        win.after_idle(lambda: win.winfo_exists() and win.lift(self))

    def _return_focus_to_launcher(self) -> None:
        with contextlib.suppress(tk.TclError, KeyError):
            # A chat opened in the meantime (the previous one closes as the next
            # opens) keeps the focus it just took.
            if not self.winfo_exists() or getattr(self, "_chat_window", None) is not None:
                return
            target = self.focus_lastfor() or self
            target.focus_force()

    def _close_chat_window(self) -> None:
        close = getattr(self, "_chat_close", None)
        if close is not None:
            close()

    def _close_chat_on_outside_click(self, _event=None) -> None:
        """Bound on the main window, so it only sees clicks outside the chat
        (the chat window's own widgets carry its tag, not the main window's)."""
        self._close_chat_window()

    def _error(self, title: str, message: str) -> None:
        self._modal(title, message, buttons=[("OK", True)], title_color=LOSS)

    def _confirm(
        self, title: str, message: str, *,
        ok: str = "Yes", cancel: str = "Cancel", danger: bool = False,
    ) -> bool:
        return self._modal(
            title, message, buttons=[(cancel, False), (ok, True)], danger=danger,
        ) is True

    def _apply_window_icon(self) -> None:
        """Show the app logo on the window title bar / taskbar.

        customtkinter installs its own default icon shortly after the window is
        created, so apply ours now and again after a short delay so it sticks.
        It is also registered once as the default every dialog falls back to
        (see :class:`ui_theme.Dialog`).
        """
        icon = ASSET_DIR / "app.ico"
        logo = ASSET_DIR / "logo.png"
        if not icon.is_file() and not logo.is_file():
            return

        photo = getattr(self, "_window_icon_photo", None)
        if photo is None and logo.is_file():
            with contextlib.suppress(OSError, ValueError, tk.TclError):
                with Image.open(logo) as source:
                    source = source.convert("RGBA")
                    source.thumbnail((64, 64), Image.Resampling.LANCZOS)
                    photo = ImageTk.PhotoImage(source, master=self)
                self._window_icon_photo = photo

        def _set() -> None:
            with contextlib.suppress(Exception):
                if self.winfo_exists():
                    if photo is not None:
                        self.iconphoto(False, photo)
                    if icon.is_file():
                        self.iconbitmap(str(icon))

        _set()
        try:
            self.iconbitmap(default=str(icon))
        except tk.TclError:  # no usable .ico: the logo serves as the default
            if photo is not None:
                with contextlib.suppress(tk.TclError):
                    self.iconphoto(True, photo)
        self.after(80, _set)
        self.after(300, _set)

    def _asset_image(
        self, relative_path: str, size: tuple[int, int]
    ) -> ctk.CTkImage | None:
        key = (relative_path, size)
        if key in self._images:
            return self._images[key]
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            image = ctk.CTkImage(Image.open(path), size=size)
        except (OSError, ValueError):
            return None
        self._images[key] = image
        return image

    def _hover_asset_image(
        self, relative_path: str, size: tuple[int, int]
    ) -> ctk.CTkImage | None:
        """Return a cached brightened CTk image for a full-face button hover."""

        key = (relative_path, size)
        cached = self._hover_images.get(key)
        if cached is not None:
            return cached
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            with Image.open(path) as opened:
                source = opened.convert("RGBA")
            alpha = source.getchannel("A")
            source = ImageEnhance.Brightness(source).enhance(1.28)
            source = ImageEnhance.Contrast(source).enhance(1.06)
            source.putalpha(alpha)
            image = ctk.CTkImage(source, size=size)
        except (OSError, ValueError):
            return None
        self._hover_images[key] = image
        return image

    @staticmethod
    def _show_full_face_hover(button: ctk.CTkButton, hovered: bool) -> None:
        """Swap an image-backed button's complete face instead of only its border."""

        if not button.winfo_exists():
            return
        disabled = str(button.cget("state")) == "disabled"
        image = getattr(
            button,
            "_full_face_normal" if disabled or not hovered else "_full_face_hover",
            None,
        )
        if image is not None:
            button.configure(image=image)

    def _set_full_face_button_asset(
        self,
        button: ctk.CTkButton,
        relative_path: str,
        size: tuple[int, int],
    ) -> None:
        """Install normal/hover face art and bind the swap exactly once."""

        normal = self._asset_image(relative_path, size)
        hover = self._hover_asset_image(relative_path, size)
        button._full_face_normal = normal
        button._full_face_hover = hover or normal
        if normal is not None:
            button.configure(image=normal)
        if getattr(button, "_full_face_hover_bound", False):
            return
        button._full_face_hover_bound = True
        button.bind(
            "<Enter>",
            lambda _event, target=button: self._show_full_face_hover(target, True),
            add="+",
        )
        button.bind(
            "<Leave>",
            lambda _event, target=button: self._show_full_face_hover(target, False),
            add="+",
        )

    def _canvas_photo(
        self,
        relative_path: str,
        size: tuple[int, int] | None = None,
        *,
        crop: bool = False,
    ) -> tk.PhotoImage | None:
        """Return a cached native-Tk image for the virtual Canvas surfaces."""

        key = (relative_path, size, crop)
        cached = self._canvas_photos.get(key)
        if cached is not None:
            return cached
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            with Image.open(path) as opened:
                source = opened.convert("RGBA")
            if size is not None:
                if crop:
                    width, height = size
                    if source.width < width or source.height < height:
                        repeats_x = max(1, math.ceil(width / source.width))
                        repeats_y = max(1, math.ceil(height / source.height))
                        tiled = Image.new(
                            "RGBA",
                            (source.width * repeats_x, source.height * repeats_y),
                        )
                        for tile_y in range(repeats_y):
                            for tile_x in range(repeats_x):
                                tiled.alpha_composite(
                                    source,
                                    dest=(tile_x * source.width, tile_y * source.height),
                                )
                        source = tiled
                    source = source.crop((0, 0, width, height))
                elif source.size != size:
                    source = source.resize(size, Image.Resampling.LANCZOS)
            photo = ImageTk.PhotoImage(source, master=self)
        except (OSError, ValueError, tk.TclError):
            return None
        self._canvas_photos[key] = photo
        return photo

    def _canvas_hover_photo(
        self, relative_path: str, size: tuple[int, int]
    ) -> tk.PhotoImage | None:
        """Return a brighter cached face for virtual Canvas button hover."""

        key = (relative_path, size)
        cached = self._canvas_hover_photos.get(key)
        if cached is not None:
            return cached
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            with Image.open(path) as opened:
                source = opened.convert("RGBA")
            if source.size != size:
                source = source.resize(size, Image.Resampling.LANCZOS)
            alpha = source.getchannel("A")
            source = ImageEnhance.Brightness(source).enhance(1.28)
            source = ImageEnhance.Contrast(source).enhance(1.06)
            source.putalpha(alpha)
            photo = ImageTk.PhotoImage(source, master=self)
        except (OSError, ValueError, tk.TclError):
            return None
        self._canvas_hover_photos[key] = photo
        return photo

    def _canvas_disabled_photo(
        self, relative_path: str, size: tuple[int, int]
    ) -> tk.PhotoImage | None:
        """Return a cached muted face for an inactive virtual-list button."""

        key = (relative_path, size)
        cached = self._canvas_disabled_photos.get(key)
        if cached is not None:
            return cached
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            with Image.open(path) as opened:
                source = opened.convert("RGBA")
            if source.size != size:
                source = source.resize(size, Image.Resampling.LANCZOS)
            alpha = source.getchannel("A")
            source = ImageEnhance.Color(source).enhance(0.18)
            source = ImageEnhance.Brightness(source).enhance(0.58)
            source.putalpha(alpha)
            photo = ImageTk.PhotoImage(source, master=self)
        except (OSError, ValueError, tk.TclError):
            return None
        self._canvas_disabled_photos[key] = photo
        return photo

    def _gold_text_image_canvas(self, text: str, font_size: int) -> tk.PhotoImage:
        """The same artwork for drawing on a Canvas."""
        key = (f"__gold_text__/{font_size}/{text}", None, False)
        photo = self._canvas_photos.get(key)
        if photo is None:
            photo = ImageTk.PhotoImage(_gold_text_raster(text, font_size), master=self)
            self._canvas_photos[key] = photo
        return photo

    def _gold_text_image(
        self,
        text: str,
        font_size: int,
        *,
        align: str = "left",
    ) -> ctk.CTkImage:
        """Return cached transparent heading artwork with a metallic gold fill."""

        source = _gold_text_raster(text, font_size, align=align)
        key = (f"__gold_text__/{font_size}/{align}/{text}", source.size)
        cached = self._images.get(key)
        if cached is not None:
            return cached
        image = ctk.CTkImage(source, size=source.size)
        self._images[key] = image
        return image

    def _nav_title_photo(self, text: str, *, active: bool) -> tk.PhotoImage | None:
        """Render every tab from one bold mask; vary colour only."""

        state = "active" if active else "inactive"
        key = f"__nav_title__/{state}/{text}"
        if key in self._texture_photos:
            return self._texture_photos[key]
        try:
            source = _gold_text_raster(text, _NAV_TITLE_SIZE)
            if not active:
                alpha = source.getchannel("A")
                neutral = ImageEnhance.Color(source).enhance(0.08)
                neutral = ImageEnhance.Brightness(neutral).enhance(0.88)
                warm = Image.new("RGBA", source.size, theme.TEXT_SOFT)
                source = Image.blend(neutral, warm, 0.38)
                source.putalpha(alpha)
            photo = ImageTk.PhotoImage(source, master=self)
        except (OSError, ValueError, tk.TclError):
            return None
        self._texture_photos[key] = photo
        return photo

    def _gold_asset_image(
        self, relative_path: str, size: tuple[int, int]
    ) -> ctk.CTkImage | None:
        """Return an existing monochrome icon recoloured to the theme gold."""

        key = (f"__gold__/{relative_path}", size)
        cached = self._images.get(key)
        if cached is not None:
            return cached
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            with Image.open(path) as source:
                alpha = source.convert("RGBA").getchannel("A")
            tinted = Image.new("RGBA", alpha.size, GOLD_BRIGHT)
            tinted.putalpha(alpha)
            image = ctk.CTkImage(tinted, size=size)
        except (OSError, ValueError):
            return None
        self._images[key] = image
        return image

    def _header_brand_image(self) -> ctk.CTkImage | None:
        """Return the composited launcher crest and wordmark."""

        key = ("__header_brand__", (500, 112))
        if key in self._images:
            return self._images[key]
        reference_path = ASSET_DIR / "theme" / "reference-header-left.png"
        logo_path = ASSET_DIR / "logo.png"
        if not reference_path.is_file() or not logo_path.is_file():
            return None
        try:
            with Image.open(reference_path) as source:
                composite = source.convert("RGBA")
            # Stretch a clean vertical strip of the original navy background
            # across the old crest while preserving the ornamental outer edge.
            clean_patch = composite.crop((126, 5, 138, 109)).resize(
                (112, 104), Image.Resampling.BICUBIC
            )
            composite.paste(clean_patch, (18, 5))
            # Remove the old full game name as well.  The shorter product label
            # avoids presenting the launcher as an official Age of Empires app.
            clean_wordmark = composite.crop((126, 5, 138, 109)).resize(
                (370, 104), Image.Resampling.BICUBIC
            )
            composite.paste(clean_wordmark, (130, 5))
            with Image.open(logo_path) as source:
                logo = source.convert("RGBA").resize(
                    (94, 94), Image.Resampling.LANCZOS
                )
            composite.alpha_composite(logo, dest=(25, 9))
            title_image = _gold_text_raster("AoE IV", 28)
            composite.alpha_composite(title_image, dest=(136, 18))
            subtitle_image = _gold_text_raster("REPLAY LAUNCHER", 18)
            composite.alpha_composite(subtitle_image, dest=(136, 59))
            image = ctk.CTkImage(composite, size=(500, 112))
        except (OSError, ValueError):
            return None
        self._images[key] = image
        return image

    def _match_vs_image(self) -> ctk.CTkImage:
        """Render the separator once so CTk resize redraws cannot ghost its text."""

        key = ("__match_vs__", (44, 28))
        cached = self._images.get(key)
        if cached is not None:
            return cached
        source = Image.new("RGBA", (88, 56), (0, 0, 0, 0))
        font_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        try:
            font = ImageFont.truetype(str(font_dir / "palab.ttf"), 36)
        except OSError:
            font = ImageFont.load_default()
        draw = ImageDraw.Draw(source)
        bounds = draw.textbbox((0, 0), "vs", font=font)
        text_width = bounds[2] - bounds[0]
        text_height = bounds[3] - bounds[1]
        draw.text(
            ((88 - text_width) / 2 - bounds[0], (56 - text_height) / 2 - bounds[1]),
            "vs",
            font=font,
            fill=theme.TEXT_SOFT,
        )
        image = ctk.CTkImage(source, size=(44, 28))
        self._images[key] = image
        return image

    def _texture_photo(self, relative_path: str) -> tk.PhotoImage | None:
        """Load a full-resolution texture once for native Tk Canvas surfaces."""

        if relative_path in self._texture_photos:
            return self._texture_photos[relative_path]
        path = ASSET_DIR / relative_path
        if not path.is_file():
            return None
        try:
            image = tk.PhotoImage(master=self, file=str(path))
        except tk.TclError:
            return None
        self._texture_photos[relative_path] = image
        return image

    def _readable_nav_inactive_photo(self, asset_name: str) -> tk.PhotoImage | None:
        """Keep inactive tab weight intact while reducing the contrast illusion."""

        key = f"__nav_inactive_readable__/{asset_name}"
        if key in self._texture_photos:
            return self._texture_photos[key]
        path = ASSET_DIR / "theme" / f"nav-{asset_name}-inactive.png"
        if not path.is_file():
            return None
        try:
            with Image.open(path) as source:
                original = source.convert("RGBA")
            alpha = original.getchannel("A")
            image = ImageEnhance.Brightness(original).enhance(1.35)
            image.putalpha(alpha)
            photo = ImageTk.PhotoImage(image, master=self)
        except (OSError, ValueError, tk.TclError):
            return None
        self._texture_photos[key] = photo
        return photo

    @staticmethod
    def _texture_tile_path(relative_path: str) -> str:
        """Return the seamless-tile companion path for a generated surface."""

        path = Path(relative_path)
        return str(path.with_name(f"{path.stem}-tile{path.suffix}")).replace(
            "\\", "/"
        )

    def _tile_canvas_texture(
        self,
        canvas: tk.Canvas,
        image: tk.PhotoImage | None,
        *,
        layer: str,
        border_item: int | None = None,
        border_width: int = 0,
    ) -> dict[tuple[int, int], int]:
        """Cover a Canvas with stable tiles, adding only newly exposed cells.

        A resize never destroys and recreates the full texture.  Existing tiles
        stay in place while only missing rows/columns are added (or surplus
        ones removed after shrinking), avoiding both blank blocks and flicker.
        """

        items: dict[tuple[int, int], int] = {}
        if image is None:
            return items
        tile_width = max(1, image.width())
        tile_height = max(1, image.height())
        last_size = (-1, -1)
        last_grid = (-1, -1)

        def arrange(event: tk.Event | None = None) -> None:
            nonlocal last_size, last_grid
            width = (
                event.width
                if event is not None and event.widget is canvas
                else canvas.winfo_width()
            )
            height = (
                event.height
                if event is not None and event.widget is canvas
                else canvas.winfo_height()
            )
            size = (width, height)
            if size == last_size:
                return
            columns = max(1, (max(1, width) + tile_width - 1) // tile_width)
            rows = max(1, (max(1, height) + tile_height - 1) // tile_height)
            grid = (columns, rows)
            if grid != last_grid:
                required = {
                    (column, row)
                    for row in range(rows)
                    for column in range(columns)
                }
                for position in tuple(items):
                    if position not in required:
                        canvas.delete(items.pop(position))
                for column, row in sorted(required - items.keys()):
                    items[(column, row)] = canvas.create_image(
                        column * tile_width,
                        row * tile_height,
                        anchor="nw",
                        image=image,
                        tags="surface_texture",
                    )
                last_grid = grid
            if layer == "bottom":
                canvas.tag_lower("surface_texture")
            elif layer == "above_inner":
                with contextlib.suppress(tk.TclError):
                    canvas.tag_raise("surface_texture", "inner_parts")
            if border_item is not None:
                inset = max(1, border_width)
                canvas.coords(
                    border_item,
                    inset,
                    inset,
                    max(inset, width - inset - 1),
                    max(inset, height - inset - 1),
                )
                canvas.tag_raise(border_item, "surface_texture")
            last_size = size

        canvas.bind("<Configure>", arrange, add="+")
        arrange()
        return items

    def _texture_frame(
        self, frame: ctk.CTkFrame, relative_path: str = "theme/surface-panel.png"
    ) -> None:
        """Layer a persistent texture over a CTkFrame's solid inner paint."""

        if getattr(frame, "_surface_texture_items", None) is not None:
            return
        image = self._texture_photo(self._texture_tile_path(relative_path))
        if image is None:
            image = self._texture_photo(relative_path)
        canvas = getattr(frame, "_canvas", None)
        if image is None or canvas is None:
            return
        border_width = int(frame.cget("border_width"))
        border_item = None
        if border_width:
            border_color = frame._apply_appearance_mode(frame.cget("border_color"))
            border_item = canvas.create_rectangle(
                0,
                0,
                0,
                0,
                outline=border_color,
                width=border_width,
                tags="surface_texture_border",
            )
            frame._surface_texture_border = border_item
        frame._surface_texture_items = self._tile_canvas_texture(
            canvas,
            image,
            layer="above_inner",
            border_item=border_item,
            border_width=border_width,
        )

    def _texture_scrollable(
        self,
        frame: ctk.CTkScrollableFrame,
        relative_path: str = "theme/surface-panel.png",
    ) -> None:
        """Texture the empty viewport behind a CTkScrollableFrame's live rows."""

        canvas = getattr(frame, "_parent_canvas", None)
        if canvas is None:
            return
        canvas.bind(
            "<Configure>",
            lambda event, target=frame: self._on_scrollable_viewport_configure(
                target, event
            ),
            add="+",
        )
        frame.bind(
            "<Configure>",
            lambda _event, target=frame: self._sync_scrollable_width(target),
            add="+",
        )
        image = self._texture_photo(self._texture_tile_path(relative_path))
        if image is None:
            image = self._texture_photo(relative_path)
        if image is None:
            return
        frame._viewport_texture_items = self._tile_canvas_texture(
            canvas, image, layer="bottom"
        )
        # CTkScrollableFrame places a plain Tk frame over its Canvas.  Its solid
        # background otherwise hides the texture wherever rows exist, most
        # noticeably in the downloaded-replays section.  A placed Canvas does
        # not affect requested size and tiles its full responsive content area.
        texture_canvas = tk.Canvas(
            frame,
            bg=PANEL,
            bd=0,
            highlightthickness=0,
        )
        texture_canvas.place(x=0, y=0, relwidth=1, relheight=1)
        self._tile_canvas_texture(texture_canvas, image, layer="bottom")
        # ``Canvas.lower`` means "lower an item tag", unlike the widget-level
        # Tk command.  Call the latter explicitly so this surface sits behind
        # the live scrollable rows.
        texture_canvas.tk.call("lower", texture_canvas._w)
        frame._surface_texture_label = texture_canvas

    @staticmethod
    def _surface_children(frame: tk.Misc) -> list[tk.Misc]:
        """Return live content children without a persistent texture widget."""

        if isinstance(frame, VirtualListCanvas):
            return list(frame.items)
        texture = getattr(frame, "_surface_texture_label", None)
        return [child for child in frame.winfo_children() if child is not texture]

    def _clear_surface_children(self, frame: tk.Misc) -> None:
        self._forget_names(frame)
        if isinstance(frame, VirtualListCanvas):
            frame.clear()
            return
        for child in self._surface_children(frame):
            child.destroy()

    def _civ_image(self, civ: str | None) -> ctk.CTkImage | None:
        filename = CIV_IMAGES.get(civ or "")
        if not filename:
            return None
        return self._asset_image(f"flags/{filename}", CIV_FLAG_SIZE)

    def _league_image(self, rank: str) -> ctk.CTkImage | None:
        try:
            league, division = rank.lower().rsplit("_", 1)
        except ValueError:
            return None
        prefix = LEAGUE_IMAGES.get(league)
        if not prefix or division not in {"1", "2", "3"}:
            return None
        return self._asset_image(f"leagues/{prefix}{division}.png", (26, 39))

    def _canvas_league_photo(self, rank: str) -> tk.PhotoImage | None:
        """Canvas equivalent of ``_league_image`` for virtual suggestions."""

        try:
            league, division = rank.lower().rsplit("_", 1)
        except ValueError:
            return None
        prefix = LEAGUE_IMAGES.get(league)
        if not prefix or division not in {"1", "2", "3"}:
            return None
        return self._canvas_photo(f"leagues/{prefix}{division}.png", (26, 39))

    def _country_image(self, country: str) -> ctk.CTkImage | None:
        code = country.strip().lower()
        if code in self._country_images:
            return self._country_images[code]
        source = self._country_sources.get(code)
        if source is None:
            return None
        image = ctk.CTkImage(source, size=(24, 18))
        self._country_images[code] = image
        return image

    def _load_country_flags(self, players: list[dict]) -> bool:
        """Fetch each result's country flag from flagcdn over Happy Eyeballs +
        keep-alive: one pooled connection serves every flag, so a network with slow
        or broken IPv6 no longer pays a fresh (and possibly stalled) connect per
        flag — which was the real cost that made name searches feel slow. Returns
        True if at least one new flag was loaded (so the caller can refresh)."""
        codes = {
            str(player.get("country") or "").strip().lower()
            for player in players
            if len(str(player.get("country") or "").strip()) == 2
        }
        loaded = False
        for code in codes:
            if code in self._country_sources or code in self._country_failures:
                continue
            try:
                status, body = nethttp.get(
                    f"https://flagcdn.com/w40/{code}.png",
                    timeout=5,
                    headers={"User-Agent": "aoe4-replay-launcher"},
                )
                if status != 200:
                    raise OSError(f"flag request failed (HTTP {status})")
                with Image.open(io.BytesIO(body)) as image:
                    self._country_sources[code] = image.convert("RGBA").copy()
                loaded = True
            except (OSError, ValueError):
                self._country_failures.add(code)
        return loaded

    def _entry(self, parent: ctk.CTkFrame, placeholder: str, width: int) -> IconEntry:
        return IconEntry(
            parent,
            placeholder=placeholder,
            width=width,
            font=self.font_normal,
            icon=self._asset_image("theme/icon-search.png", (26, 26)),
        )

    def _accent_button(
        self,
        parent,
        text,
        width,
        command,
        *,
        icon_name: str | None = None,
        height: int = 48,
    ) -> ctk.CTkButton:
        reference_content = {
            "Search": ("search-face", (max(90, width - 4), max(30, height - 8))),
            "Download": ("download-face", (max(90, width - 4), max(28, height - 8))),
        }.get(text)
        button = ctk.CTkButton(
            parent,
            text="" if reference_content else text,
            image=(
                self._asset_image(
                    f"theme/button-{reference_content[0]}.png",
                    reference_content[1],
                )
                if reference_content
                else self._asset_image(f"theme/icon-{icon_name}.png", (26, 26))
                if icon_name
                else None
            ),
            compound="left",
            width=width,
            height=height,
            font=self.font_bold,
            command=command,
            **theme.button_style("primary"),
        )
        if reference_content:
            self._set_full_face_button_asset(
                button,
                f"theme/button-{reference_content[0]}.png",
                reference_content[1],
            )
        return button

    def _section_bar(self, parent: ctk.CTkFrame, icon_name: str, title: str) -> ctk.CTkFrame:
        bar = ctk.CTkFrame(parent, fg_color=PANEL, height=51, corner_radius=0)
        bar.pack(fill="x", padx=14, pady=(3, 0))
        bar.pack_propagate(False)
        self._texture_frame(bar, "theme/surface-dark.png")
        icon_asset = (
            f"theme/icon-{icon_name}-section.png"
            if icon_name == "file"
            else "sword.png"
            if icon_name == "swords"
            else f"theme/icon-{icon_name}.png"
        )
        icon_label = ctk.CTkLabel(
            bar,
            text="",
            image=self._asset_image(
                icon_asset,
                (34, 34) if icon_name == "swords" else (32, 32),
            ),
            width=41,
            height=38,
            fg_color="transparent",
        )
        icon_label.pack(
            side="left",
            padx=(15, 0) if icon_name == "swords" else (5, 0),
        )
        display_title = {
            "Player games": "Player Games",
            "Head-to-head matches": "Head to Head Matches",
            "Saved builds": "Saved Builds",
        }.get(title, title)
        title_image = self._gold_text_image(display_title, 23)
        title_size = title_image.cget("size")
        title_label = ctk.CTkLabel(
            bar,
            text="",
            image=title_image,
            fg_color="transparent",
            width=title_size[0],
            height=title_size[1],
        )
        title_label.pack(side="left", padx=(6, 12))
        theme.OrnateRule(bar, bg=PANEL, color=GOLD_DARK, center=False, height=16).pack(
            side="left", fill="x", expand=True, pady=15
        )
        return bar

    def _draw_column_header(
        self,
        row: tk.Canvas,
        *,
        include_result: bool = True,
        lobby_column: bool = False,
    ) -> None:
        """Draw headings from the exact same bounds used by virtual rows."""

        width = row.winfo_width()
        height = row.winfo_height()
        if width <= 1 or height <= 1:
            return
        row.delete("header_dynamic")
        texture = self._canvas_photo("theme/surface-raised.png")
        if texture is not None:
            tile_width = max(1, texture.width())
            for x in range(0, width, tile_width):
                row.create_image(
                    x,
                    0,
                    anchor="nw",
                    image=texture,
                    tags="header_dynamic",
                )
        bounds = _result_column_bounds(width, include_result=include_result)
        headings = [
            (0, "DATE (UTC)", 15),
            # "LOBBY", not "PLAYERS": column 5 already carries that heading, and
            # this one is the lobby's size rather than the matchup.
            (1, "LOBBY" if lobby_column else "MODE", 14),
            (2, "MAP", 14),
            (3, "DURATION", 14),
        ]
        if include_result:
            headings.append((4, "RESULT", 14))
        headings.extend(((5, "PLAYERS", 14), (6, "ACTION", 14)))
        for column_index, text, font_size in headings:
            left, right = bounds[column_index]
            centered = column_index >= 4
            row.create_text(
                (left + right) / 2
                if centered
                else left + (8 if column_index == 0 else 6),
                height / 2 + 1,
                anchor="center" if centered else "w",
                text=text,
                fill=theme.TEXT_SOFT,
                font=self._canvas_font(font_size, weight="bold"),
                tags="header_dynamic",
            )

    def _column_header(
        self,
        parent: ctk.CTkFrame,
        *,
        include_result: bool = True,
        lobby_column: bool = False,
    ) -> tk.Canvas:
        row = tk.Canvas(
            parent,
            height=34,
            bg=theme.BG_RAISED,
            bd=0,
            highlightthickness=0,
            relief=tk.FLAT,
        )
        # Match the virtual list's outer width exactly. Any different padding
        # would reintroduce proportional drift on ultrawide/full-screen layouts.
        row.pack(fill="x", padx=14, pady=(3, 0))
        row.bind(
            "<Configure>",
            lambda _event, canvas=row, result=include_result, lobby=lobby_column: (
                self._draw_column_header(
                    canvas, include_result=result, lobby_column=lobby
                )
            ),
        )
        return row

    def _build_custom_tab(self, parent: ctk.CTkFrame) -> None:
        """Custom-lobby games for one profile.

        Deliberately narrower than Profile Games: the official endpoint serves at
        most ten matches per profile and ignores ``page``, ``recordCount`` and
        ``sortDirection``, so there is nothing for a pager to page through and no
        date range the server could honour. Offering either control would promise
        reach the API does not have.
        """

        self.custom_search_bar = ctk.CTkFrame(
            parent, height=90, **theme.panel_style(strong=True)
        )
        top = self.custom_search_bar
        top.pack(fill="x", padx=38, pady=(7, 7))
        top.pack_propagate(False)
        self._texture_frame(top)
        self.c_entry = self._entry(top, "Profile ID or name", 240)  # see responsive layout
        self.c_entry.pack(side="left", padx=(23, 0), pady=19)
        self.c_entry.bind("<Return>", lambda _e: self.on_custom_search())
        self.c_search_btn = self._accent_button(
            top, "Search", 138, self.on_custom_search, icon_name="search"
        )
        self.c_search_btn.pack(side="left", padx=0, pady=19)
        for control in (self.c_entry, self.c_search_btn):
            control.configure(height=48, corner_radius=0)

        games_shell = ctk.CTkFrame(parent, **theme.panel_style(strong=True))
        games_shell.pack(fill="both", expand=True, padx=24, pady=(0, 9))
        self._texture_frame(games_shell)
        section = self._section_bar(games_shell, "swords", "Custom games")
        self.c_refresh_btn = ctk.CTkButton(
            section,
            text="",
            image=self._gold_asset_image("theme/icon-refresh.png", (28, 28)),
            width=55,
            height=44,
            command=self._refresh_custom,
            **theme.button_style("gold"),
        )
        self.c_status = SwitchingLabel(
            self.notification_count_slot,
            on_text_change=self._profile_status_changed,
            text="",
            width=228,
            height=40,
            font=self.font_bold,
            text_color=GOLD_BRIGHT,
            fg_color="transparent",
            corner_radius=0,
            anchor="e",
            justify="center",
            wraplength=218,
        )
        self.c_column_header = self._column_header(games_shell, lobby_column=True)
        self.custom_list = VirtualListCanvas(
            games_shell,
            self,
            self._draw_game_row,
            row_height=64,
        )
        self.custom_list.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        self._set_scrollbar_visible(self.custom_list, False)
        # The custom games fit one page; only a long list of names needs this.
        self.c_pager, self.c_pager_label = self._page_bar(
            parent,
            lambda: self._cg_searching or self._turn_names(self.custom_list, -1),
            lambda: self._cg_searching or self._turn_names(self.custom_list, 1),
        )
        theme.add_corner_ornaments(games_shell, bg=theme.PANEL_ALT)
        # The same diamond rule under the search bar as Profile Games and H2H.
        self.c_filter_rule = theme.PanelBottomRule(parent, bg=theme.PANEL_ALT)
        self.c_filter_rule.place(x=38, y=89, relwidth=1, width=-76, height=14)

    def _page_bar(self, parent, on_prev, on_next) -> tuple[ctk.CTkFrame, ctk.CTkLabel]:
        """Previous, the page number and Next, for ``_set_page_bar`` to show."""
        bar = ctk.CTkFrame(parent, width=338, height=42, fg_color="transparent")
        bar.pack_propagate(False)

        def button(face: str, command) -> ctk.CTkButton:
            return ctk.CTkButton(
                bar,
                text="",
                image=self._asset_image(f"theme/button-{face}-face.png", (104, 30)),
                width=108,
                height=42,
                font=self.font_bold,
                command=command,
                **theme.button_style("gold"),
            )

        button("prev", on_prev).pack(side="left", padx=(0, 6))
        label = ctk.CTkLabel(
            bar, text="", text_color=theme.TEXT_SOFT, font=self.font_bold, width=90
        )
        label.pack(side="left", padx=4)
        button("next", on_next).pack(side="left", padx=(6, 0))
        return bar, label

    @staticmethod
    def _set_page_bar(surface, bar, label, page: int, has_next: bool) -> None:
        """Say which page of ``surface`` is shown; the bar itself is only there when
        there's somewhere to go."""
        text = f"Page {page}"
        if label.cget("text") != text:
            label.configure(text=text)
        if page > 1 or has_next:
            # Re-running pack/place for an overlay already on screen caused a
            # redundant transient geometry pass on every page transition.
            if not bar.place_info():
                surface._parent_frame.pack_configure(pady=(0, 39))
                bar.place(relx=0.5, x=0, rely=1, y=-4, anchor="s")
                bar.lift()
        elif bar.place_info():
            bar.place_forget()
            surface._parent_frame.pack_configure(pady=(0, 4))

    def _build_profile_tab(self, parent: ctk.CTkFrame) -> None:
        self.profile_search_bar = ctk.CTkFrame(
            parent, height=90, **theme.panel_style(strong=True)
        )
        top = self.profile_search_bar
        top.pack(fill="x", padx=38, pady=(7, 7))
        top.pack_propagate(False)
        self._texture_frame(top)
        self.p_entry = self._entry(top, "Profile ID or name", 240)  # see responsive layout
        self.p_entry.pack(side="left", padx=(23, 0), pady=19)
        self.p_entry.bind("<Return>", lambda _e: self.on_profile_search())
        self.p_search_btn = self._accent_button(
            top, "Search", 138, self.on_profile_search, icon_name="search"
        )
        self.p_search_btn.pack(side="left", padx=0, pady=19)
        (
            self.p_filter_box,
            self.p_filter_btn,
            self.p_filter_clear,
            self.p_filter_mode,
            self.p_filter_civ,
        ) = self._make_filter_box(
            top,
            self._open_profile_filter,
            self._reset_profile,
            self._apply_profile_mode,
            self._apply_profile_civ,
        )
        # Present the profile controls as one continuous 48 px-high toolbar group.
        # Square inner edges avoid dark wedges between adjacent rounded widgets.
        for control in (
            self.p_entry,
            self.p_filter_btn,
            self.p_filter_mode,
            self.p_filter_civ,
            self.p_search_btn,
            self.p_filter_clear,
        ):
            control.configure(height=48, corner_radius=0)
        self.p_status = SwitchingLabel(
            self.notification_count_slot,
            on_text_change=self._profile_status_changed,
            text="",
            width=228,
            height=40,
            font=self.font_bold,
            text_color=GOLD_BRIGHT,
            fg_color="transparent",
            corner_radius=0,
            anchor="e",
            justify="center",
            wraplength=218,
        )

        games_shell = ctk.CTkFrame(parent, **theme.panel_style(strong=True))
        games_shell.pack(fill="both", expand=True, padx=24, pady=(0, 9))
        self._texture_frame(games_shell)
        section = self._section_bar(games_shell, "swords", "Player games")
        self.p_refresh_btn = ctk.CTkButton(
            section,
            text="",
            image=self._gold_asset_image("theme/icon-refresh.png", (28, 28)),
            width=55,
            height=44,
            command=self._refresh_profile,
            **theme.button_style("gold"),
        )
        self.p_column_header = self._column_header(games_shell)
        self.games = VirtualListCanvas(
            games_shell,
            self,
            self._draw_game_row,
            row_height=64,
        )
        self.games.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        self._set_scrollbar_visible(self.games, False)
        # Page navigation (replaces "Load more"): only one page of cards is on screen
        # at a time, so the widget/handle count stays bounded no matter how deep you go.
        self.pager, self.pager_label = self._page_bar(
            parent, self.on_prev_page, self.on_next_page
        )
        theme.add_corner_ornaments(games_shell, bg=theme.PANEL_ALT)
        self.p_filter_rule = theme.PanelBottomRule(parent, bg=theme.PANEL_ALT)
        self.p_filter_rule.place(x=38, y=89, relwidth=1, width=-76, height=14)

    def _build_h2h_tab(self, parent: ctk.CTkFrame) -> None:
        self.h2h_search_bar = ctk.CTkFrame(
            parent, height=90, **theme.panel_style(strong=True)
        )
        top = self.h2h_search_bar
        top.pack(fill="x", padx=38, pady=(7, 7))
        top.pack_propagate(False)
        self._texture_frame(top)
        self.entry1 = self._entry(top, "Player 1 ID or name", 240)  # see responsive layout
        self.entry2 = self._entry(top, "Player 2 ID or name", 240)
        self.entry1.pack(side="left", padx=(23, 0), pady=19)
        self.entry2.pack(side="left", padx=0, pady=19)
        self.search_btn = self._accent_button(
            top, "Search", 138, self.on_search, icon_name="search"
        )
        self.search_btn.pack(side="left", padx=0, pady=19)
        (
            self.h_filter_box,
            self.h_filter_btn,
            self.h_filter_clear,
            self.h_filter_mode,
            self.h_filter_civ,
        ) = self._make_filter_box(
            top,
            self._open_h2h_filter,
            self._reset_h2h,
            self._apply_h2h_mode,
            self._apply_h2h_civ,
        )
        # Match Profile Games: one continuous, equal-height toolbar group whose
        # inner edges remain square when the filters and Clear button appear.
        for control in (
            self.entry1,
            self.entry2,
            self.h_filter_btn,
            self.h_filter_mode,
            self.h_filter_civ,
            self.search_btn,
            self.h_filter_clear,
        ):
            control.configure(height=48, corner_radius=0)
        self.h_status = SwitchingLabel(
            self.notification_count_slot,
            on_text_change=self._profile_status_changed,
            text="",
            width=228,
            height=40,
            font=self.font_bold,
            text_color=GOLD_BRIGHT,
            fg_color="transparent",
            corner_radius=0,
            anchor="e",
            justify="center",
            wraplength=218,
        )
        # far-right refresh: reload this head-to-head from page 1 with a fresh API
        # call. Packed only once matches are actually listed (see _h2h_render_page).
        matches_shell = ctk.CTkFrame(parent, **theme.panel_style(strong=True))
        matches_shell.pack(fill="both", expand=True, padx=24, pady=(0, 9))
        self._texture_frame(matches_shell)
        section = self._section_bar(matches_shell, "swords", "Head-to-head matches")
        self.h_refresh_btn = ctk.CTkButton(
            section,
            text="",
            image=self._gold_asset_image("theme/icon-refresh.png", (28, 28)),
            width=55,
            height=44,
            command=self._refresh_h2h,
            **theme.button_style("gold"),
        )
        self.h_column_header = self._column_header(
            matches_shell,
            include_result=False,
        )
        self.matches = VirtualListCanvas(
            matches_shell,
            self,
            self._draw_game_row,
            row_height=64,
        )
        self.matches.pack(fill="both", expand=True, padx=14, pady=(0, 4))
        self._set_scrollbar_visible(self.matches, False)
        # Page navigation for head-to-head, mirroring the profile tab: one page of
        # cards on screen at a time keeps the widget/handle count bounded.
        self.h_pager, self.h_pager_label = self._page_bar(
            parent, self.on_h2h_prev_page, self.on_h2h_next_page
        )
        theme.add_corner_ornaments(matches_shell, bg=theme.PANEL_ALT)
        self.h_filter_rule = theme.PanelBottomRule(parent, bg=theme.PANEL_ALT)
        self.h_filter_rule.place(x=38, y=89, relwidth=1, width=-76, height=14)

    # ---- row cards --------------------------------------------------------

    def _cell(
        self,
        parent,
        text,
        column: int,
        *,
        color=TEXT,
        anchor="w",
        icon_name: str | None = None,
        padx: tuple[int, int] = (10, 2),
    ) -> ctk.CTkLabel:
        icon_size = {
            "calendar": (40, 26),
            "swords": (40, 28),
            "map": (32, 28),
            "clock": (34, 26),
        }.get(icon_name, (26, 26))
        if icon_name == "swords":
            icon_asset = "sword-cell.png"
        elif icon_name == "map":
            icon_asset = "map.png"
        elif icon_name == "clock":
            icon_asset = "time-cell.png"
        else:
            icon_asset = f"theme/icon-{icon_name}-cell.png"
        lbl = ctk.CTkLabel(
            parent,
            text=text,
            image=(
                self._asset_image(
                    icon_asset,
                    icon_size,
                )
                if icon_name else None
            ),
            compound="left",
            width=1,
            anchor=anchor,
            text_color=color,
            font=self.font_normal,
        )
        lbl.grid(
            row=0,
            column=column,
            sticky="ew",
            padx=padx,
            pady=(14, 4),
        )
        return lbl

    def _matchup(
        self,
        parent: ctk.CTkFrame,
        s: dict,
        *,
        align_table: bool = False,
        flush_left: bool = False,
        show_replay_icon: bool = False,
    ) -> ctk.CTkFrame:
        """Build a stable result/players grid shared by every replay list."""

        mf = ctk.CTkFrame(parent, fg_color="transparent")
        self._texture_frame(mf, "theme/surface-card.png")
        name_width = 96 if self._compact_layout else 124
        # Equal elastic gutters keep one compact, symmetric matchup centred in
        # the PLAYERS column.  The fixed middle follows the natural reading
        # order: result | nick | flag | vs | flag | nick | result.
        columns = (
            (
                (0, 0, 0),
                (1, 0, 0),
                (2, 0, 0),
                (3, 44, 0),
                (4, 52, 0),
                (5, 44, 0),
                (6, 0, 0),
                (7, 0, 0),
                (8, 0, 1),
            )
            if flush_left
            else (
                (0, 0, 1),
                (1, 92, 0),
                (2, name_width, 0),
                (3, 44, 0),
                (4, 52, 0),
                (5, 44, 0),
                (6, name_width, 0),
                (7, 92, 0),
                (8, 0, 1),
            )
        )
        for column, min_size, weight in columns:
            mf.grid_columnconfigure(column, minsize=min_size, weight=weight)
        mf.grid_rowconfigure(0, weight=1)

        winner = s.get("winner")
        left_won = winner == s.get("_id1")
        right_won = winner == s.get("_id2")
        result_known = left_won or right_won

        def add_player(
            name: str,
            civ: str | None,
            won: bool,
            roster: list[dict] | None,
            *,
            result_column: int,
            civ_column: int,
            name_column: int,
            name_anchor: str,
            leading_replay: bool = False,
            show_victory: bool = False,
        ) -> None:
            color = GREEN if won else LOSS if result_known else TEXT
            display_name = name
            civ_image = self._civ_image(civ)
            ctk.CTkLabel(
                mf,
                text="" if civ_image else (civ or "?"),
                image=civ_image,
                width=CIV_FLAG_SIZE[0],
                height=CIV_FLAG_SIZE[1],
                text_color=MUTED,
                font=self.font_normal,
                fg_color="transparent",
            ).grid(row=0, column=civ_column, padx=3)

            player_slot = ctk.CTkFrame(mf, fg_color="transparent")
            player_slot.grid(
                row=0,
                column=min(result_column, name_column),
                columnspan=2,
                sticky="nsew",
                padx=2,
            )
            player_group = ctk.CTkFrame(player_slot, fg_color="transparent")
            player_group.pack(
                side="right" if result_column < name_column else "left",
                fill="y",
            )

            name_label = ctk.CTkLabel(
                player_group,
                text=display_name,
                height=45,
                anchor=name_anchor,
                text_color=color,
                font=theme.player_font(name, size=17),
                fg_color="transparent",
            )
            victory_label = None
            if show_victory:
                victory_label = ctk.CTkLabel(
                    player_group,
                    text="",
                    image=self._asset_image("victory.png", (64, 48)),
                    width=64,
                    height=48,
                    fg_color="transparent",
                )
            replay_label = None
            if leading_replay:
                replay_label = ctk.CTkLabel(
                    player_group,
                    text="",
                    image=self._asset_image("replay.png", (25, 28)),
                    width=25,
                    height=28,
                    fg_color="transparent",
                )
            if result_column < name_column:
                if replay_label is not None:
                    replay_label.pack(side="left", padx=(0, 12))
                if victory_label is not None:
                    victory_label.pack(side="left", padx=(0, 9))
                name_label.pack(side="left")
            else:
                name_label.pack(side="left")
                if victory_label is not None:
                    victory_label.pack(side="left", padx=(9, 0))
            if roster and len(roster) > 1:
                self._bind_team_tooltip(name_label, roster)

        add_player(
            s["name1"],
            s.get("civ1"),
            left_won,
            s.get("team1"),
            result_column=1,
            civ_column=3,
            name_column=2,
            name_anchor="e",
            leading_replay=show_replay_icon,
            show_victory=left_won and not show_replay_icon,
        )
        ctk.CTkLabel(
            mf,
            text="",
            image=self._match_vs_image(),
            width=44,
            height=28,
            anchor="center",
            fg_color="transparent",
        ).grid(row=0, column=4, sticky="ew")
        add_player(
            s["name2"],
            s.get("civ2"),
            right_won,
            s.get("team2"),
            result_column=7,
            civ_column=5,
            name_column=6,
            name_anchor="w",
            show_victory=False,
        )
        return mf

    def _bind_team_tooltip(self, widget, roster: list[dict]) -> None:
        """Hovering the name pops the full team (name + civ). The roster is already
        in the summary (the games list carries every player) — no extra request."""
        widget.configure(cursor="hand2")
        widget.bind("<Enter>", lambda _e: self._show_roster_tip(widget, roster))
        widget.bind("<Leave>", lambda _e: self._hide_roster_tip())
        widget.bind("<Destroy>", lambda _e: self._hide_roster_tip())  # card rebuilt mid-hover

    def _roster_tip_panel(self) -> ctk.CTkFrame:
        """The roster tip: one panel inside the launcher window, placed over the
        rest of it while shown and unplaced otherwise.

        Being part of the window, it shares the window's fate: minimizing,
        switching to another app or a window on top simply cover or hide it
        along with the launcher, and nothing outside the app can keep it on
        screen. (It used to be a separate always-on-top window, which outlived
        all of those and needed a poll, a watchdog and a time cap to reclaim.)"""
        tip = getattr(self, "_roster_tip", None)
        if tip is None or not tip.winfo_exists():
            tip = self._roster_tip = ctk.CTkFrame(self, **theme.panel_style(strong=True))
        return tip

    def _show_canvas_roster_tip(
        self,
        surface: VirtualListCanvas,
        bounds: tuple[float, float, float, float],
        roster: list[dict],
    ) -> None:
        self._show_roster_tip(surface.canvas, roster, canvas_bounds=bounds)

    def _show_roster_tip(
        self,
        widget,
        roster: list[dict],
        *,
        canvas_bounds: tuple[float, float, float, float] | None = None,
    ) -> None:
        if self._hover_disarmed():
            return
        tip = self._roster_tip_panel()
        for child in tip.winfo_children():  # rebuild the content for this roster
            child.destroy()
        for player in roster:
            line = ctk.CTkFrame(tip, fg_color="transparent")
            line.pack(fill="x", padx=12, pady=3)
            flag = self._civ_image(player.get("civ"))
            # A flag and an abbreviation occupy an identical box, so every line in
            # the roster aligns. A flag brings its own frame.
            badge = ctk.CTkFrame(
                line,
                width=CIV_FLAG_SIZE[0],
                height=CIV_FLAG_SIZE[1],
                fg_color="transparent",
                border_width=0 if flag else 1,
                border_color=GOLD_DARK,
                corner_radius=0,
            )
            badge.pack(side="left", padx=(0, 8))
            badge.pack_propagate(False)
            ctk.CTkLabel(  # flag image, or the civ abbreviation when no flag exists
                badge, text="" if flag else (player.get("civ") or ""), image=flag,
                text_color=MUTED, font=self.font_normal,
            ).pack(fill="both", expand=True)
            ctk.CTkLabel(
                line,
                text=player["name"],
                text_color=TEXT,
                font=theme.player_font(player["name"], size=12, weight="normal"),
                anchor="w",
            ).pack(side="left")
        # Geometry only (no input events), to learn the real size: a tall FFA
        # roster (up to 8 rows) must fit inside the window, flipped if need be.
        tip.update_idletasks()
        width, height = tip.winfo_reqwidth(), tip.winfo_reqheight()
        window_w, window_h = self.winfo_width(), self.winfo_height()
        origin_x = widget.winfo_rootx() - self.winfo_rootx()
        origin_y = widget.winfo_rooty() - self.winfo_rooty()
        if canvas_bounds is None:
            left, top, bottom = origin_x, origin_y, origin_y + widget.winfo_height()
            self._roster_tip_canvas_source = None
        else:
            x1, y1, _x2, y2 = canvas_bounds
            left, top, bottom = origin_x + round(x1), origin_y + round(y1), origin_y + round(y2)
            self._roster_tip_canvas_source = (widget, canvas_bounds)
        # Below the name, or above it when that would run off the window; never
        # over the name itself, so the pointer stays on what it is hovering.
        y = bottom + 4 if bottom + 4 + height <= window_h - 8 else max(8, top - height - 4)
        x = max(8, min(left, window_w - width - 8))
        # Mark it shown and start the pointer check before it goes on screen, so
        # nothing that fails from here on can leave a tip up with no check.
        self._roster_tip_src = widget
        self._roster_tip_shown = True
        self._roster_tip_shows = getattr(self, "_roster_tip_shows", 0) + 1
        self._schedule_roster_tip_check()
        try:
            # Tk's own place: these are real pixels, not CTk-scaled units.
            tk.Frame.place(tip, x=x, y=y)
            tip.lift()
        except tk.TclError:
            self._hide_roster_tip()

    def _disarm_hover(self, seconds: float = _HOVER_SETTLE_SECONDS) -> None:
        """Hide any open tip and refuse to open another until the surface settles.

        Called whenever a list's contents are replaced, so it covers every tab and
        both kinds of hover (canvas rows and the bound card labels) from one place.
        """
        self._hover_armed_at = time.monotonic() + max(0.0, seconds)
        self._hide_roster_tip()

    def _hover_disarmed(self) -> bool:
        return time.monotonic() < getattr(self, "_hover_armed_at", 0.0)

    def _pointer_over_src(self) -> bool:
        """True only while the pointer is over the hovered name in this app's
        window: Tk's hit test (``winfo_containing``) answers None when another
        app's window is under the pointer, so a covered launcher counts as "not
        over". For a canvas row the pointer must also be inside the name's box."""
        try:
            pointer = self.winfo_pointerxy()
            under = self.winfo_containing(*pointer)
            if under is None:
                return False
            canvas_source = getattr(self, "_roster_tip_canvas_source", None)
            if canvas_source is not None:
                canvas, bounds = canvas_source
                if not canvas.winfo_exists() or str(under) != str(canvas):
                    return False
                local_x = pointer[0] - canvas.winfo_rootx()
                local_y = pointer[1] - canvas.winfo_rooty()
                x1, y1, x2, y2 = bounds
                return x1 <= local_x <= x2 and y1 <= local_y <= y2
            # A CTk label is a composite: the pointer is over one of its inner
            # tk widgets, whose path starts with the label's own.
            widget = getattr(self, "_roster_tip_src", None)
            if widget is None or not widget.winfo_exists():
                return False
            wpath, upath = str(widget), str(under)
            return upath == wpath or upath.startswith(wpath + ".")
        except Exception:  # noqa: BLE001 - any Tk hiccup reads as "not over" (hide)
            return False

    def _schedule_roster_tip_check(self) -> None:
        if getattr(self, "_roster_tip_check_job", None) is None:
            self._roster_tip_check_job = self.after(ROSTER_TIP_CHECK_MS, self._check_roster_tip)

    def _check_roster_tip(self) -> None:
        """While a tip is up, hide it once the pointer is no longer on its name —
        a backstop for a <Leave> Tk didn't deliver. It ends with the tip."""
        self._roster_tip_check_job = None
        if not getattr(self, "_roster_tip_shown", False):
            return
        if self._pointer_over_src():
            self._schedule_roster_tip_check()
        else:
            self._hide_roster_tip()

    def _hide_roster_tip(self) -> None:
        self._roster_tip_shown = False
        job = getattr(self, "_roster_tip_check_job", None)
        if job is not None:
            with contextlib.suppress(Exception):
                self.after_cancel(job)
            self._roster_tip_check_job = None
        self._roster_tip_canvas_source = None
        tip = getattr(self, "_roster_tip", None)
        if tip is not None:
            with contextlib.suppress(Exception):
                tk.Frame.place_forget(tip)

    @staticmethod
    def _canvas_ellipsis(value: object, limit: int) -> str:
        text = str(value or "?")
        return text if len(text) <= limit else f"{text[: max(1, limit - 1)]}…"

    def _canvas_row_background(
        self,
        surface: VirtualListCanvas,
        y: float,
        height: int,
        width: int,
        *,
        left: int = 6,
        right: int = 14,
    ) -> tuple[float, float, float, float]:
        canvas = surface.canvas
        top = y + 3
        bottom = y + height - 3
        row_right = max(left + 1, width - right - (12 if surface._scrollbar_requested else 0))
        strip = self._canvas_photo(
            "theme/surface-card-tile.png", (1024, max(1, int(bottom - top))), crop=True
        )
        if strip is not None:
            for x in range(left, int(row_right), 1024):
                canvas.create_image(
                    x,
                    top,
                    anchor="nw",
                    image=strip,
                    tags="list_dynamic",
                )
        canvas.create_rectangle(
            left,
            top,
            row_right,
            bottom,
            fill="",
            outline=theme.CARD_BORDER,
            width=1,
            tags="list_dynamic",
        )
        return float(left), top, float(row_right), bottom

    def _canvas_icon_text(
        self,
        canvas: tk.Canvas,
        x: float,
        y: float,
        icon_path: str,
        icon_size: tuple[int, int],
        text: str,
        *,
        gap: int = 8,
        color: str = TEXT,
        font=None,
    ) -> None:
        image = self._canvas_photo(icon_path, icon_size)
        if image is not None:
            canvas.create_image(
                x,
                y,
                anchor="w",
                image=image,
                tags="list_dynamic",
            )
        canvas.create_text(
            x + icon_size[0] + gap,
            y,
            anchor="w",
            text=text,
            fill=color,
            font=font or self.font_normal,
            tags="list_dynamic",
        )

    def _canvas_civ_photo(self, civ: str | None) -> tk.PhotoImage | None:
        filename = CIV_IMAGES.get(civ or "")
        if not filename:
            return None
        return self._canvas_photo(f"flags/{filename}", CIV_FLAG_SIZE)

    def _canvas_country_photo(self, country: str) -> tk.PhotoImage | None:
        code = country.strip().lower()
        key = (f"__country__/{code}", (24, 18), False)
        cached = self._canvas_photos.get(key)
        if cached is not None:
            return cached
        source = self._country_sources.get(code)
        if source is None:
            return None
        try:
            photo = ImageTk.PhotoImage(
                source.resize((24, 18), Image.Resampling.LANCZOS), master=self
            )
        except (ValueError, tk.TclError):
            return None
        self._canvas_photos[key] = photo
        return photo

    def _canvas_text_width(self, text: str, font=None) -> int:
        selected = font or self.font_normal
        with contextlib.suppress(Exception):
            return int(selected.measure(text))
        return max(8, len(text) * 9)

    def _canvas_font(
        self,
        size: int,
        *,
        weight: str = "normal",
        family: str = theme.FONT_BODY,
    ) -> ctk.CTkFont:
        key = (family, int(size), weight)
        cached = self._canvas_fonts.get(key)
        if cached is None:
            cached = theme.font(size, weight=weight, family=family)
            self._canvas_fonts[key] = cached
        return cached

    def _canvas_player_font(self, text: str, size: int = 17) -> ctk.CTkFont:
        has_cjk = any(
            0x3400 <= ord(char) <= 0x4DBF
            or 0x4E00 <= ord(char) <= 0x9FFF
            or 0xF900 <= ord(char) <= 0xFAFF
            for char in text
        )
        family = "Microsoft YaHei UI" if has_cjk else theme.FONT_BODY
        return self._canvas_font(size, weight="bold", family=family)

    @staticmethod
    def _with_lobby_rosters(summary: dict) -> dict:
        """A custom game of more than two players lists everyone in ``_lobby``
        but has no team rosters, so its names had no hover. Show the lobby
        behind both names, the way an FFA does; the hover is the shared roster
        tip, so its guards apply. Other games are returned as they are."""
        lobby = summary.get("_lobby") or []
        if len(lobby) > 2 and not summary.get("team1") and not summary.get("team2"):
            return {**summary, "team1": lobby, "team2": lobby}
        return summary

    def _draw_canvas_matchup(
        self,
        surface: VirtualListCanvas,
        summary: dict,
        left: float,
        right: float,
        center_y: float,
        *,
        compact: bool = False,
        replay_icon: bool = False,
        hover_identity: object | None = None,
    ) -> None:
        canvas = surface.canvas
        winner = summary.get("winner")
        left_won = winner == summary.get("_id1")
        right_won = winner == summary.get("_id2")
        result_known = left_won or right_won
        full_name1 = str(summary.get("name1") or "?")
        full_name2 = str(summary.get("name2") or "?")
        # The PLAYERS column has a large dedicated share of the row. Keep the
        # actual nicknames visible instead of truncating them pre-emptively.
        name1 = full_name1
        name2 = full_name2
        roster1 = summary.get("team1")
        roster2 = summary.get("team2")
        hover_roster1 = roster1 if roster1 and len(roster1) > 1 else None
        hover_roster2 = roster2 if roster2 and len(roster2) > 1 else None
        hover_identity = (
            hover_identity
            if hover_identity is not None
            else summary.get("_canvas_key") or summary.get("game_id")
        )
        font1 = self._canvas_player_font(str(summary.get("name1") or ""), size=17)
        font2 = self._canvas_player_font(str(summary.get("name2") or ""), size=17)
        color1 = GREEN if left_won else LOSS if result_known else TEXT
        color2 = GREEN if right_won else LOSS if result_known else TEXT
        # A row may ask for the unknown marker to be spelled out — in the civ slot
        # and in a missing opponent's name — instead of the silent gap that leaves
        # the matchup looking truncated. Only rows that set the flag change.
        mark_unknown = bool(summary.get("_mark_unknown_civ"))
        # A placeholder is not a player: hold it in the same muted tone as the civ
        # mark and the hover, rather than a win/loss colour that would read as a
        # real opponent having won.
        if mark_unknown:
            # Colour *and* weight: the player font is bold, which would make the
            # placeholder shout louder than the real name beside it.
            if full_name1 == customgames.UNKNOWN:
                color1, font1 = MUTED, self._canvas_font(17)
            if full_name2 == customgames.UNKNOWN:
                color2, font2 = MUTED, self._canvas_font(17)
        victory = self._canvas_photo("victory.png", (64, 48))
        replay_photo = self._canvas_photo("replay.png", (25, 28)) if replay_icon else None
        civ1 = self._canvas_civ_photo(summary.get("civ1"))
        civ2 = self._canvas_civ_photo(summary.get("civ2"))

        def civ_piece(photo, key: str):
            if photo is not None or not mark_unknown:
                return ("image", photo, CIV_FLAG_SLOT)
            # No icon exists for this civ, so print the three letters instead —
            # the same ones the hover's roster lines fall back to.
            return ("civ_mark", str(summary.get(key) or customgames.UNKNOWN), CIV_FLAG_SLOT)

        civ1_piece = civ_piece(civ1, "civ1")
        civ2_piece = civ_piece(civ2, "civ2")
        name1_width = self._canvas_text_width(name1, font1)
        name2_width = self._canvas_text_width(name2, font2)
        available = max(1, right - left)
        stable_table = compact and not replay_icon
        pieces: list[tuple[str, object, int]] = []
        if stable_table:
            # Result now has its own centred column. Keep only the symmetric
            # player cells here so names and flags never move between outcomes.
            fixed_width = 44 + 2 * CIV_FLAG_SLOT
            remaining = max(1.0, available - fixed_width)
            name_slot = round(min(130.0, remaining / 2))
            pieces = [
                ("text1", name1, name_slot),
                civ1_piece,
                ("vs", "vs", 44),
                civ2_piece,
                ("text2", name2, name_slot),
            ]
        else:
            if replay_photo is not None:
                # Draw the 25 px film asset flush with the metadata's left
                # edge, then preserve the existing reading gap separately.
                # This moves only the film image; victory keeps its position.
                pieces.append(("image", replay_photo, 25))
                pieces.append(("spacer", None, 24))
            if not replay_icon and left_won and victory is not None:
                pieces.append(("image", victory, 61))
            pieces.extend(
                [
                    ("text1", name1, name1_width + 9),
                    civ1_piece,
                    ("vs", "vs", 44),
                    civ2_piece,
                    ("text2", name2, name2_width + 9),
                ]
            )
            # Never put Victory on the right. A right-side win means the
            # searched/left player lost, so downloaded rows show no badge.
        total = sum(piece[2] for piece in pieces)
        x = left if replay_icon else left + max(0.0, (available - total) / 2)
        if total > available:
            x = left
        for kind, value, piece_width in pieces:
            if kind == "image" and value is not None:
                canvas.create_image(
                    x + piece_width / 2,
                    center_y,
                    image=value,
                    tags="list_dynamic",
                )
            elif kind == "text1":
                text_x = x + piece_width - 6 if stable_table else x + 2
                canvas.create_text(
                    text_x,
                    center_y,
                    anchor="e" if stable_table else "w",
                    text=value,
                    fill=color1,
                    font=font1,
                    tags="list_dynamic",
                )
                if hover_roster1:
                    bounds = (
                        x,
                        center_y - 16,
                        x + piece_width if stable_table else x + name1_width + 6,
                        center_y + 16,
                    )
                    surface.add_hitbox(
                        bounds,
                        key=("roster", hover_identity, 1),
                        on_enter=lambda target=surface, area=bounds, team=hover_roster1: (
                            self._show_canvas_roster_tip(target, area, team)
                        ),
                        on_leave=self._hide_roster_tip,
                    )
            elif kind == "text2":
                canvas.create_text(
                    x + 2,
                    center_y,
                    anchor="w",
                    text=value,
                    fill=color2,
                    font=font2,
                    tags="list_dynamic",
                )
                if hover_roster2:
                    bounds = (
                        x,
                        center_y - 16,
                        x + piece_width if stable_table else x + name2_width + 6,
                        center_y + 16,
                    )
                    surface.add_hitbox(
                        bounds,
                        key=("roster", hover_identity, 2),
                        on_enter=lambda target=surface, area=bounds, team=hover_roster2: (
                            self._show_canvas_roster_tip(target, area, team)
                        ),
                        on_leave=self._hide_roster_tip,
                    )
            elif kind == "civ_mark":
                # An empty frame the exact size of a civ flag with the
                # abbreviation inside it, so the slot lines up with the real flags
                # in the rows above and below instead of floating in a gap. Colour
                # and font are the roster hover's own fallback, which already reads
                # well, rather than the heavier "vs" lettering.
                box_width, box_height = CIV_FLAG_SIZE
                box_left = x + (piece_width - box_width) / 2
                canvas.create_rectangle(
                    box_left,
                    center_y - box_height / 2,
                    box_left + box_width,
                    center_y + box_height / 2,
                    fill="",
                    # The theme's dark-gold rule colour, warm like the lettering
                    # inside it; CARD_BORDER would read as a cold hole in the row.
                    outline=GOLD_DARK,
                    width=1,
                    tags="list_dynamic",
                )
                canvas.create_text(
                    x + piece_width / 2,
                    center_y,
                    text=value,
                    fill=MUTED,
                    font=self._canvas_font(17),
                    tags="list_dynamic",
                )
            elif kind == "vs":
                canvas.create_text(
                    x + piece_width / 2,
                    center_y,
                    text="vs",
                    fill=theme.TEXT_SOFT,
                    font=self._canvas_font(
                        16, weight="bold", family=theme.FONT_DISPLAY
                    ),
                    tags="list_dynamic",
                )
            x += piece_width

    def _draw_game_row(
        self,
        surface: VirtualListCanvas,
        summary: dict,
        row_y: float,
        row_height: int,
        width: int,
        _index: int,
    ) -> None:
        canvas = surface.canvas
        left, top, right, bottom = self._canvas_row_background(
            surface, row_y, row_height, width
        )
        center_y = (top + bottom) / 2 + 1
        include_result = surface is not getattr(self, "matches", None)
        # On the custom-games surface MODE is always the literal "custom", so the
        # slot is spent on the lobby size instead.
        is_custom = surface is getattr(self, "custom_list", None)
        columns = _result_column_bounds(width, include_result=include_result)
        # Head to Head intentionally leaves RESULT empty, but all shared
        # columns retain Profile Games' canonical positions.
        player_index = 5
        action_index = 6
        starts = [column[0] for column in columns[:action_index]]
        ends = [column[1] for column in columns[:action_index]]
        action_left, action_right = columns[action_index]
        # Download, then Chat to its right, centred together in ACTION.
        action_width = 144
        action_x = (action_left + action_right - ROW_ACTIONS_WIDTH) / 2
        chat_x = action_x + action_width + ROW_ACTION_GAP
        when = (
            summary["started_at"].strftime("%Y-%m-%d %H:%M")
            if summary.get("started_at")
            else "?"
        )
        self._canvas_icon_text(
            canvas,
            starts[0] + 8,
            center_y,
            "theme/icon-calendar-cell.png",
            (40, 32),
            when,
            gap=7,
        )
        lobby = summary.get("_lobby") or []
        self._canvas_icon_text(
            canvas,
            starts[1] + 6,
            center_y,
            "sword-cell.png",
            (32, 24),
            (f"{len(lobby)} player" + ("s" if len(lobby) != 1 else ""))
            if is_custom
            else str(summary.get("kind") or "?"),
            gap=8,
        )
        if is_custom and len(lobby) > 1:
            # Same hover contract as the matchup names: the shared tip, the shared
            # hide-on-leave, and therefore the same poll and watchdog backstops.
            # A single-player row has nothing to reveal, so it registers nothing.
            lobby_bounds = (starts[1], center_y - 16, ends[1], center_y + 16)
            surface.add_hitbox(
                lobby_bounds,
                key=("lobby", int(summary.get("game_id") or 0)),
                on_enter=lambda target=surface, area=lobby_bounds, team=lobby: (
                    self._show_canvas_roster_tip(target, area, team)
                ),
                on_leave=self._hide_roster_tip,
            )
        self._canvas_icon_text(
            canvas,
            starts[2] + 6,
            center_y,
            "map.png",
            (28, 24),
            self._canvas_ellipsis(summary.get("map"), 18),
            gap=8,
        )
        self._canvas_icon_text(
            canvas,
            starts[3] + 6,
            center_y,
            "time-cell.png",
            (30, 24),
            _fmt_duration(summary.get("duration")),
            gap=8,
        )
        if include_result:
            result_asset = None
            if summary.get("winner") == summary.get("_id1"):
                result_asset = self._canvas_photo("victory.png", (64, 48))
            elif summary.get("winner") == summary.get("_id2"):
                # Defeat has a narrower optical footprint than Victory. A small
                # proportional scale-up equalises their perceived weight while
                # remaining safely inside the 64 px row.
                result_asset = self._canvas_photo("defeat.png", (66, 55))
            if result_asset is not None:
                result_left, result_right = columns[4]
                canvas.create_image(
                    (result_left + result_right) / 2,
                    center_y,
                    image=result_asset,
                    tags="list_dynamic",
                )
        self._draw_canvas_matchup(
            surface,
            summary,
            starts[player_index] + 2,
            ends[player_index] - 2,
            center_y,
            compact=True,
        )
        game_id = int(summary.get("game_id") or 0)
        # The replay on disk for this match, whatever it is called (an added
        # replay keeps its own name); a fresh download gets the standard name.
        destination = self._downloaded_ids.get(game_id) or (
            self.cfg.downloads_dir / f"AgeIV_Replay_{game_id}.rec"
        )
        state = self._canvas_download_states.get(game_id)
        if state is None:
            state = "downloaded" if destination.is_file() else "normal"
            self._canvas_download_states[game_id] = state
        # A server-deleted replay has no button: leave the action column empty for
        # that match (the rest of the row still shows). This is the last thing drawn
        # in the row, so returning early is safe.
        if state == "deleted":
            return
        face_name = {
            "normal": "button-download-face.png",
            "loading": "button-downloading-face.png",
            "downloaded": "button-downloaded-face.png",
        }[state]
        button_key = ("download", game_id)
        face_path = f"theme/{face_name}"
        face = (
            self._canvas_hover_photo(face_path, (144, 36))
            if surface.hover_key == button_key and state == "normal"
            else self._canvas_photo(face_path, (144, 36))
        )
        if face is not None:
            canvas.create_image(
                action_x + action_width / 2,
                center_y,
                image=face,
                tags="list_dynamic",
            )
        # Downloaded and in-progress faces are status indicators, not actions.
        # Leaving them out of the hit map keeps both the hand cursor and hover
        # highlight off; only a genuinely clickable Download button reacts.
        if state == "normal":
            surface.add_hitbox(
                (action_x, center_y - 20, action_x + action_width, center_y + 20),
                lambda s=summary, target=surface: self._canvas_download_click(s, target),
                key=button_key,
                redraw_on_hover=True,
            )
        self._draw_row_chat_button(
            surface,
            summary,
            destination if state == "downloaded" and destination.is_file() else None,
            chat_x,
            center_y,
        )

    def _draw_row_chat_button(
        self,
        surface: VirtualListCanvas,
        summary: dict,
        replay_path: Path | None,
        left: float,
        center_y: float,
    ) -> None:
        """Chat, right of Download. It only reads a replay already on disk, so
        it stays disabled (and makes no network call) until the match is
        downloaded."""
        game_id = int(summary.get("game_id") or 0)
        chat_key = ("chat", game_id)
        face_path = "theme/button-chat-small-face.png"
        size = (CHAT_SMALL_FACE_WIDTH, 36)
        disabled = replay_path is None
        if disabled:
            face = self._canvas_disabled_photo(face_path, size)
        elif surface.hover_key == chat_key:
            face = self._canvas_hover_photo(face_path, size)
        else:
            face = self._canvas_photo(face_path, size)
        if face is not None:
            surface.canvas.create_image(
                left + CHAT_SMALL_FACE_WIDTH / 2,
                center_y,
                image=face,
                tags="list_dynamic",
            )
        if not disabled:
            surface.add_hitbox(
                (left, center_y - 20, left + CHAT_SMALL_FACE_WIDTH, center_y + 20),
                lambda p=replay_path, s=summary: self._show_chat(p, s),
                key=chat_key,
                redraw_on_hover=True,
            )

    def _canvas_download_click(
        self, summary: dict, surface: VirtualListCanvas
    ) -> None:
        game_id = int(summary.get("game_id") or 0)
        if not game_id or self._canvas_download_states.get(game_id) == "downloaded":
            return
        proxy = CanvasButtonProxy(surface, ("game", game_id))
        proxy._download_face_state = self._canvas_download_states.get(game_id, "normal")
        proxy._download_complete = proxy._download_face_state == "downloaded"
        self._dl_buttons.append(proxy)
        self._download(summary, proxy, self.notify)

    def _draw_download_row(
        self,
        surface: VirtualListCanvas,
        item: dict,
        row_y: float,
        row_height: int,
        width: int,
        _index: int,
    ) -> None:
        canvas = surface.canvas
        path: Path = item["path"]
        summary = item.get("summary")
        left, top, right, bottom = self._canvas_row_background(
            surface, row_y, row_height, width, left=9, right=14
        )
        # Play | Chat | Delete, right-aligned.
        delete_x = right - 15 - 148
        chat_x = delete_x - DOWNLOAD_ROW_BUTTON_GAP - 148
        play_x = chat_x - DOWNLOAD_ROW_BUTTON_GAP - 148
        play_key = ("play", str(path))
        delete_key = ("delete", str(path))
        chat_key = ("chat", str(path))
        play_path = "theme/button-play-face.png"
        delete_path = "theme/button-delete-face.png"
        chat_path = "theme/button-chat-face.png"
        # Chat only reads the file, so the playback lock never applies to it.
        chat_face = (
            self._canvas_hover_photo(chat_path, (144, 42))
            if surface.hover_key == chat_key
            else self._canvas_photo(chat_path, (144, 42))
        )
        actions_disabled = self._replay_actions_locked()
        if actions_disabled:
            play_face = self._canvas_disabled_photo(play_path, (144, 42))
            delete_face = self._canvas_disabled_photo(delete_path, (144, 42))
        else:
            play_face = (
                self._canvas_hover_photo(play_path, (144, 42))
                if surface.hover_key == play_key
                else self._canvas_photo(play_path, (144, 42))
            )
            delete_face = (
                self._canvas_hover_photo(delete_path, (144, 42))
                if surface.hover_key == delete_key
                else self._canvas_photo(delete_path, (144, 42))
            )
        button_y = (top + bottom) / 2 + 1
        if play_face is not None:
            canvas.create_image(play_x + 74, button_y, image=play_face, tags="list_dynamic")
        if delete_face is not None:
            canvas.create_image(delete_x + 74, button_y, image=delete_face, tags="list_dynamic")
        if chat_face is not None:
            canvas.create_image(chat_x + 74, button_y, image=chat_face, tags="list_dynamic")
        surface.add_hitbox(
            (chat_x, button_y - 23, chat_x + 148, button_y + 23),
            lambda p=path, s=summary: self._show_chat(p, s),
            key=chat_key,
            redraw_on_hover=True,
        )
        if not actions_disabled:
            surface.add_hitbox(
                (play_x, button_y - 23, play_x + 148, button_y + 23),
                lambda p=path: self._play(p),
                key=play_key,
                redraw_on_hover=True,
            )
            surface.add_hitbox(
                (delete_x, button_y - 23, delete_x + 148, button_y + 23),
                lambda p=path: self._delete(p),
                key=delete_key,
                redraw_on_hover=True,
            )
        content_left = left + 24
        content_right = play_x - 18
        if summary:
            when = (
                summary["started_at"].strftime("%Y-%m-%d %H:%M")
                if summary.get("started_at")
                else "?"
            )
            meta = (
                f"{when} UTC  •  {summary.get('kind') or '?'}  •  "
                f"{summary.get('map') or '?'}  •  {_fmt_duration(summary.get('duration'))}"
            )
            canvas.create_text(
                content_left,
                top + 21,
                anchor="w",
                text=meta,
                fill=theme.TEXT_SOFT,
                font=self.font_meta,
                tags="list_dynamic",
            )
            self._draw_canvas_matchup(
                surface,
                self._with_lobby_rosters(summary),
                content_left,
                content_right,
                top + 60,
                replay_icon=True,
                hover_identity=item.get("_canvas_key"),
            )
        else:
            file_icon = self._canvas_photo("theme/icon-file.png", (18, 18))
            if file_icon is not None:
                canvas.create_image(
                    content_left,
                    top + 25,
                    anchor="w",
                    image=file_icon,
                    tags="list_dynamic",
                )
            canvas.create_text(
                content_left + 27,
                top + 25,
                anchor="w",
                text=path.name,
                fill=TEXT,
                font=self.font_bold,
                tags="list_dynamic",
            )
            canvas.create_text(
                content_left,
                top + 58,
                anchor="w",
                text=self._details_placeholder(item.get("game_id")),
                fill=theme.TEXT_SOFT,
                font=self.font_meta,
                tags="list_dynamic",
            )

    def _draw_suggestion_row(
        self,
        surface: VirtualListCanvas,
        player: dict,
        row_y: float,
        row_height: int,
        width: int,
        _index: int,
    ) -> None:
        canvas = surface.canvas
        left, top, right, bottom = self._canvas_row_background(
            surface, row_y, row_height, width
        )
        center_y = (top + bottom) / 2
        button_width = 86
        button_left = right - button_width - 12
        pid = int(player["profile_id"])
        button_key = ("select", pid)
        hovered = surface.hover_key == button_key
        canvas.create_rectangle(
            button_left,
            center_y - 22,
            button_left + button_width,
            center_y + 22,
            fill=ACCENT_HOVER if hovered else ACCENT,
            outline=BRONZE,
            width=1,
            tags="list_dynamic",
        )
        canvas.create_text(
            button_left + button_width / 2,
            center_y,
            text="Select",
            fill=TEXT,
            font=self.font_bold,
            tags="list_dynamic",
        )
        surface.add_hitbox(
            (button_left, center_y - 22, button_left + button_width, center_y + 22),
            lambda p=pid, target=surface: self._pick_suggestion(
                p,
                target,
                target._suggest_target_entry,
                target._suggest_after_pick,
            ),
            key=button_key,
            redraw_on_hover=True,
        )
        x = left + 14
        name = str(player.get("name") or "?")
        name_font = self._canvas_player_font(name, size=17)
        canvas.create_text(
            x,
            center_y,
            anchor="w",
            text=name,
            fill=TEXT,
            font=name_font,
            tags="list_dynamic",
        )
        x += self._canvas_text_width(name, name_font) + 10
        country = str(player.get("country") or "")
        country_photo = self._canvas_country_photo(country)
        if country_photo is not None:
            canvas.create_image(x, center_y, anchor="w", image=country_photo, tags="list_dynamic")
            x += 32
        elif country:
            canvas.create_text(
                x,
                center_y,
                anchor="w",
                text=country,
                fill=MUTED,
                font=self.font_meta,
                tags="list_dynamic",
            )
            x += self._canvas_text_width(country, self.font_meta) + 8
        rank = str(player.get("rank") if player.get("rank") != "unranked" else "-")
        rank_number = f" #{player['rank_num']}" if player.get("rank_num") else ""
        details = (
            f"id: {pid}  |  last: {player.get('last_game') or '--'}  |"
        )
        canvas.create_text(
            x,
            center_y,
            anchor="w",
            text=details,
            fill=MUTED,
            font=self.font_normal,
            tags="list_dynamic",
        )
        x += self._canvas_text_width(details, self.font_normal) + 8
        league_photo = self._canvas_league_photo(rank)
        if league_photo is not None:
            canvas.create_image(
                x,
                center_y,
                anchor="w",
                image=league_photo,
                tags="list_dynamic",
            )
            x += 32
            rank_text = rank_number.strip()
        else:
            rank_text = f"{rank}{rank_number}"
        if rank_text:
            canvas.create_text(
                x,
                center_y,
                anchor="w",
                text=rank_text,
                fill=MUTED,
                font=self.font_meta,
                tags="list_dynamic",
            )

    def _draw_message_row(
        self,
        surface: VirtualListCanvas,
        item: dict,
        row_y: float,
        _row_height: int,
        _width: int,
        _index: int,
    ) -> None:
        surface.canvas.create_text(
            12,
            row_y + 24,
            anchor="w",
            text=str(item.get("message") or ""),
            fill=MUTED,
            font=self.font_normal,
            tags="list_dynamic",
        )

    def _game_card(self, parent: ctk.CTkFrame, summary: dict) -> None:
        viewport = getattr(parent, "_parent_canvas", None)
        viewport_width = viewport.winfo_width() if viewport is not None else 1
        row = ctk.CTkFrame(
            parent,
            width=max(1, viewport_width - 12),
            height=58,
            fg_color=CARD,
            corner_radius=3,
            border_width=1,
            border_color=theme.CARD_BORDER,
        )
        row._fluid_viewport_row = True
        row.grid_propagate(False)
        self._texture_frame(row, "theme/surface-card.png")
        row.pack(fill="x", padx=6, pady=3)
        self._configure_result_grid(row)
        when = summary["started_at"].strftime("%Y-%m-%d %H:%M") if summary["started_at"] else "?"
        self._cell(
            row,
            when,
            0,
            icon_name="calendar",
            padx=(22, 2),
        )
        self._cell(row, summary["kind"], 1, icon_name="swords")
        self._cell(row, f"  {summary['map'] or '?'}", 2, icon_name="map")
        self._cell(
            row,
            _fmt_duration(summary["duration"]),
            3,
            icon_name="clock",
        )
        warning = self.notify
        btn = self._accent_button(
            row,
            "Download",
            148,
            command=lambda: None,
            icon_name="download",
            height=40,
        )
        btn.configure(command=lambda s=summary, b=btn, w=warning: self._download(s, b, w))
        btn.grid(
            row=0,
            column=5,
            padx=(4, 15),
            pady=(12, 2),
        )
        btn._download_complete = False
        btn._download_face_state = "normal"
        self._dl_buttons.append(btn)  # tracked so stale buttons can be pruned after row rebuilds
        self._matchup(row, summary, align_table=True).grid(
            row=0, column=4, sticky="ew", padx=(4, 8), pady=(10, 2)
        )

    # ---- profile resolution (id directly, or pick from name suggestions) ---

    def _suggest(self, query, frame, status, target_entry, after_pick, on_ready=None) -> None:
        """Show name-search suggestions inline in ``frame``; picking one fills
        ``target_entry`` with the chosen id and (optionally) runs ``after_pick``.
        ``on_ready`` (if given) fires once fetching stops — the list is shown, or
        the search ended with an error / no results — so the Search button can be
        re-enabled without leaving a window for an overlapping search."""
        self._forget_names(frame)
        if isinstance(frame, VirtualListCanvas):
            frame.clear()
        else:
            for child in frame.winfo_children():
                child.destroy()
        self._show_waiting(status, f"Searching '{query}'…")
        token = self._suggest_tokens.get(id(frame), 0) + 1
        self._suggest_tokens[id(frame)] = token  # supersedes this tab's older search
        args = (query, frame, status, target_entry, after_pick, on_ready, token)
        threading.Thread(target=self._suggest_worker, args=args, daemon=True).start()

    @staticmethod
    def _api_error_text(exc: Exception, service: str = "aoe4world") -> str:
        # Every search tab's worker turns its error into a message here, so this
        # is where the error itself is recorded: expected ones (already logged
        # where they happened) in a line, anything else with its traceback.
        expected = (aoe4world.Aoe4WorldError, ratelimit.RateLimited, urllib.error.HTTPError)
        with contextlib.suppress(Exception):
            if isinstance(exc, expected):
                _log.info("Request to %s failed: %s: %s", service, type(exc).__name__, exc)
            else:
                _log.warning("Request to %s failed", service, exc_info=exc)
        # A failed request must read as a failure, not as "no results found".
        if isinstance(exc, aoe4world.Aoe4WorldError):
            return str(exc)
        # Every source we read can throttle, and a rate limit is the one failure
        # the user can actually act on, so it must survive the translation here
        # rather than being flattened into "something went wrong". The shared
        # wording names no host on purpose: it is the user's network being
        # limited, not one server misbehaving.
        if isinstance(exc, ratelimit.RateLimited):
            return str(exc)  # paused after a 429, with how long is left
        if isinstance(exc, urllib.error.HTTPError) and exc.code == 429:
            return aoe4world.RATE_LIMIT_MSG
        return f"Something went wrong contacting {service}."

    @staticmethod
    def _game_rows(
        games: list, profile_id: int, opponent: int | None, until: date | None
    ) -> list[dict]:
        """The rows for one page of games, seen from ``profile_id``. Without an
        ``opponent`` each game's own is shown. A malformed game loses only its row;
        when not one can be read, that is reported as a failed request."""
        rows: list[dict] = []
        unreadable = 0
        for game in games:
            try:
                other = aoe4world._opponent_of(game, profile_id) if opponent is None else opponent
                if other is None:
                    continue
                row = aoe4world.match_summary(game, profile_id, other)
                if not row["game_id"]:
                    continue
                # client-side upper bound (the API has no 'until'); since handles the lower
                if until and row["started_at"] and row["started_at"].date() > until:
                    continue
                row["_id1"], row["_id2"] = profile_id, other
                row["_all_ids"] = [profile_id, other] + [
                    p for p in aoe4world._player_ids(game) if p not in (profile_id, other)
                ]
            except Exception:  # noqa: BLE001 - whatever is wrong with it, the others are fine
                if not unreadable:
                    _log.warning("Skipping a game aoe4world sent malformed", exc_info=True)
                unreadable += 1
            else:
                rows.append(row)
        if unreadable:
            _log.warning("%d of %d game(s) could not be read", unreadable, len(games))
            if unreadable == len(games):
                raise aoe4world.Aoe4WorldError(aoe4world.UNREADABLE_MSG)
        return rows

    def _can_search(self, *values: str) -> bool:
        """Whether every field holds something to look up; says so if not. Asked
        before a search starts, so a refused one leaves the tab as it was."""
        if all(values):
            return True
        self._info("Invalid", "Enter a profile ID or a name.")
        return False

    def _show_waiting(self, label, text: str) -> None:
        """Show ``text`` while a request runs, and say so if the answer takes long."""
        label.configure(text=text)
        late = f"{text} no answer yet, still trying"
        waits = self.__dict__.setdefault("_waits", {})
        if label in waits:
            self.after_cancel(waits[label][0])

        def still_waiting() -> None:
            if label.cget("text") == text:  # nothing newer is shown
                label.configure(text=late)

        waits[label] = (self.after(SLOW_ANSWER_MS, still_waiting), (text, late))

    def _clear_waiting(self, label) -> None:
        """Take back what ``_show_waiting`` wrote, for a search that ends without a
        result to replace it. A newer text is left alone."""
        job, texts = self.__dict__.setdefault("_waits", {}).pop(label, (None, ()))
        if job is not None:
            self.after_cancel(job)
        if label.cget("text") in texts:
            label.configure(text="")

    def _h2h_failed(self, message: str) -> None:
        self._set_h2h_busy(False)
        self.h_status.configure(text=message)

    def _profile_failed(self, message: str) -> None:
        self._set_profile_busy(False)
        if not self.p_status.winfo_manager():
            self._show_profile_status()
        self.p_status.configure(text=message)

    def _suggest_worker(
        self, query, frame, status, target_entry, after_pick, on_ready=None, token=None
    ) -> None:
        try:
            players = aoe4world.search_players(query)
        except Exception as exc:  # noqa: BLE001 - never leave the suggestion box hung
            msg = self._api_error_text(exc)

            def fail() -> None:
                if token is not None and token != self._suggest_tokens.get(id(frame)):
                    return  # a newer search superseded this one
                status.configure(text=msg)
                if on_ready is not None:
                    on_ready()

            self.after(0, fail)
            return

        # Show the list at once; flags are fetched afterwards so a slow flagcdn
        # can never hold the results back (it used to block the whole render).
        def render() -> None:
            if token is not None and token != self._suggest_tokens.get(id(frame)):
                return  # superseded — the newer search owns the frame now
            self._render_suggestions(
                players, query, frame, status, target_entry, after_pick, on_ready
            )

        self.after(0, render)

        # Load flags over Happy Eyeballs + keep-alive, then refresh so they pop in,
        # unless a newer search has taken over in the meantime. The page on screen
        # does not wait for the flags of the later ones.
        def refresh() -> None:
            if token is None or token == self._suggest_tokens.get(id(frame)):
                frame.refresh()  # the page and the scroll position stay

        for part in (players[:NAMES_PER_PAGE], players[NAMES_PER_PAGE:]):
            if self._load_country_flags(part):
                self.after(0, refresh)

    def _render_suggestions(
        self, players, query, frame, status, target_entry, after_pick, on_ready=None, page=1
    ) -> None:
        shown = players[(page - 1) * NAMES_PER_PAGE : page * NAMES_PER_PAGE]
        if isinstance(frame, VirtualListCanvas):
            frame.clear()
        else:
            for child in frame.winfo_children():
                child.destroy()
        self.after(0, lambda: self._scroll_to_top(frame))
        if on_ready is not None:
            on_ready()  # waiting for the user now -> a fresh search is allowed
        if not players:
            status.configure(text=f"No profile named '{query}'.")
            return
        who = "1 player" if len(players) == 1 else f"{len(players)} players"
        status.configure(text=f"{who} named '{query}' - pick one")
        self._names_shown[id(frame)] = (
            page, (players, query, frame, status, target_entry, after_pick)
        )
        self._set_page_bar(
            frame, *self._names_bar(frame), page, page * NAMES_PER_PAGE < len(players)
        )
        if isinstance(frame, VirtualListCanvas):
            frame._suggest_target_entry = target_entry
            frame._suggest_after_pick = after_pick
            prepared = []
            for player in shown:
                item = dict(player)
                item["_canvas_key"] = ("suggestion", int(player["profile_id"]))
                prepared.append(item)
            frame.set_items(
                prepared,
                renderer=self._draw_suggestion_row,
                row_height=70,
            )
            self._set_scrollbar_visible(frame, len(shown) > 5)
            return
        for player in shown:
            rank = player["rank"] if player["rank"] != "unranked" else "-"
            rnum = f" #{player['rank_num']}" if player["rank_num"] else ""
            viewport = getattr(frame, "_parent_canvas", None)
            viewport_width = viewport.winfo_width() if viewport is not None else 1
            row = ctk.CTkFrame(
                frame,
                width=max(1, viewport_width - 12),
                height=64,
                fg_color=CARD,
                corner_radius=3,
                border_width=1,
                border_color=theme.CARD_BORDER,
            )
            row._fluid_viewport_row = True
            row.pack_propagate(False)
            self._texture_frame(row, "theme/surface-card.png")
            row.pack(fill="x", padx=6, pady=4)
            pid = player["profile_id"]
            select = self._accent_button(
                row,
                "Select",
                80,
                command=lambda p=pid: self._pick_suggestion(p, frame, target_entry, after_pick),
                height=48,
            )
            select.pack(side="right", padx=10, pady=8)

            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(
                side="left",
                fill="x",
                expand=True,
                padx=12,
                pady=6,
            )
            ctk.CTkLabel(
                info,
                text=player["name"],
                text_color=TEXT,
                font=theme.player_font(player["name"], size=17),
            ).pack(side="left")

            country = player["country"] or ""
            country_image = self._country_image(country)
            ctk.CTkLabel(
                info,
                text="" if country_image else (country or "-"),
                image=country_image,
                text_color=MUTED,
                font=self.font_meta,
            ).pack(side="left", padx=(7, 0))
            ctk.CTkLabel(
                info,
                text=f"  |  id: {pid}  |  last: {player['last_game'] or '--'}",
                text_color=MUTED,
                font=self.font_normal,
            ).pack(side="left")

            league_image = self._league_image(rank)
            ctk.CTkLabel(
                info,
                text=rnum if league_image else f"  {rank}{rnum}",
                image=league_image,
                compound="left",
                text_color=MUTED,
                font=self.font_meta,
            ).pack(side="left", padx=(7, 0))
        self._set_scrollbar_visible(frame, len(shown) > 5)

    def _names_bar(self, frame) -> tuple[ctk.CTkFrame, ctk.CTkLabel]:
        """The page bar below ``frame``; names share it with the matches."""
        if frame is self.games:
            return self.pager, self.pager_label
        if frame is self.matches:
            return self.h_pager, self.h_pager_label
        return self.c_pager, self.c_pager_label

    def _turn_names(self, frame, step: int) -> bool:
        """Turn the page of the names listed in ``frame``. False if it lists none,
        so the bar's buttons are for the matches there."""
        if id(frame) not in self._names_shown:
            return False
        page, search = self._names_shown[id(frame)]
        if 0 <= (page + step - 1) * NAMES_PER_PAGE < len(search[0]):
            self._render_suggestions(*search, page=page + step)
        return True

    def _forget_names(self, frame) -> None:
        """``frame`` stops listing names, and their page bar goes with them."""
        if self._names_shown.pop(id(frame), None) is not None:
            self._set_page_bar(frame, *self._names_bar(frame), 1, False)

    def _pick_suggestion(self, profile_id, frame, target_entry, after_pick) -> None:
        target_entry.delete(0, "end")
        target_entry.insert(0, str(profile_id))
        self._forget_names(frame)
        if isinstance(frame, VirtualListCanvas):
            frame.clear()
        else:
            for child in frame.winfo_children():
                child.destroy()
        if after_pick is not None:
            after_pick(profile_id)

    # ---- head-to-head search ----------------------------------------------

    @staticmethod
    def _resolve_value(value: str) -> tuple[str, object]:
        """Disambiguate an input field: a numeric string is only treated as a
        profile id if such a profile actually exists (a player's name can be all
        digits), otherwise it's resolved as a name."""
        if value.isdigit() and aoe4world.validate_profile(int(value)) is not None:
            return ("id", int(value))
        return ("name", value)

    def _set_h2h_busy(self, busy: bool) -> None:
        """Disable the head-to-head Search button while a request is running, so a
        second search can't overlap and let a stale result open over a newer one.
        The button is left enabled while waiting for the user to pick a profile."""
        self._searching = busy
        self.search_btn.configure(state="disabled" if busy else "normal")

    def _set_profile_busy(self, busy: bool) -> None:
        """Same, for the player-games (profile) tab's Search button."""
        self._pg_searching = busy
        self.p_search_btn.configure(state="disabled" if busy else "normal")

    def _scroll_to_top(self, scroll_frame) -> None:
        """Jump a CTkScrollableFrame back to the top, so a fresh result set isn't
        left scrolled where a previous load-more'd list ended."""
        with contextlib.suppress(Exception):
            if isinstance(scroll_frame, VirtualListCanvas):
                scroll_frame.yview_moveto(0.0)
            else:
                scroll_frame._parent_canvas.yview_moveto(0.0)

    @staticmethod
    def _widget_is_inside(widget: tk.Misc, ancestor: tk.Misc) -> bool:
        current = widget
        while current is not None:
            if current is ancestor:
                return True
            current = getattr(current, "master", None)
        return False

    @classmethod
    def _wheel_is_over(cls, event: tk.Event, widget: tk.Misc) -> bool:
        """Hit-test in root coordinates, with ancestry as a safe fallback."""

        with contextlib.suppress(Exception):
            x_root = int(event.x_root)
            y_root = int(event.y_root)
            left = widget.winfo_rootx()
            top = widget.winfo_rooty()
            if (
                left <= x_root < left + widget.winfo_width()
                and top <= y_root < top + widget.winfo_height()
            ):
                return True
        return cls._widget_is_inside(event.widget, widget)

    def _route_match_mousewheel(self, event: tk.Event) -> str | None:
        """Dismiss the roster tip, then let CTk perform its native wheel scroll.

        Falling through to the native widget path gives games, matches and
        downloads the same pixel-based CustomTkinter behaviour and avoids a
        redundant full-window repaint on every wheel tick.
        """

        del event
        self._hide_roster_tip()
        return None

    def on_search(self) -> None:
        if self._searching:
            return
        v1 = self.entry1.get().strip()
        v2 = self.entry2.get().strip()
        if not self._can_search(v1, v2):
            return
        self._drop_h2h_filter()  # a fresh search isn't bound by an old date range
        self._set_h2h_busy(True)
        self._show_waiting(self.h_status, "Resolving…")
        threading.Thread(target=self._h2h_resolve, args=(v1, v2), daemon=True).start()

    def _drop_h2h_filter(self) -> None:
        self._h2h_since = None
        self._h2h_until = None
        self._h2h_mode = None
        self._h2h_civ = None
        self._h2h_start_page = 1
        self._h2h_page_cache = {}
        self.h_filter_btn.configure(text="Date filter")
        self.h_filter_mode.set("All modes")
        self.h_filter_civ.set("All civs")
        self.h_filter_clear.pack_forget()
        self.h_filter_box.pack_forget()
        self.h_pager.place_forget()
        self.matches._parent_frame.pack_configure(pady=(0, 4))
        self.notify.configure(text="")

    def _h2h_resolve(self, v1: str, v2: str) -> None:
        try:
            r1, r2 = self._resolve_value(v1), self._resolve_value(v2)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._h2h_failed(msg))
            return
        self.after(0, lambda: self._h2h_after_resolve(r1, r2))

    def _h2h_after_resolve(self, r1: tuple, r2: tuple) -> None:
        # Stay busy (Search disabled) through the name-suggestion fetch; the button
        # re-enables only once the list is shown (waiting for a pick) or at a
        # terminal state, so a second search can't overlap and clobber the results.
        # One Search click chains the whole flow: pick field 1 (if it's a name),
        # then field 2 (if a name), then list the matches automatically.
        if r1[0] == "name":  # field 1 is a name (or numeric non-profile) -> pick one
            self._suggest(
                r1[1], self.matches, self.h_status, self.entry1,
                after_pick=lambda pid: self._h2h_pick2(pid, r2),
                on_ready=lambda: self._set_h2h_busy(False),
            )
            return
        self._h2h_pick2(r1[1], r2)

    def _h2h_pick2(self, id1: int, r2: tuple) -> None:
        """Field 1 is resolved to ``id1``; now resolve field 2 (pick one if it's a
        name) and then list the head-to-head matches."""
        if r2[0] == "name":
            self._set_h2h_busy(True)  # disable again during the field-2 fetch
            self._suggest(
                r2[1], self.matches, self.h_status, self.entry2,
                after_pick=lambda pid: self._h2h_begin(id1, pid),
                on_ready=lambda: self._set_h2h_busy(False),
            )
            return
        self._h2h_begin(id1, r2[1])

    def _h2h_begin(self, id1: int, id2: int) -> None:
        if id1 == id2:
            self._set_h2h_busy(False)
            self._clear_waiting(self.h_status)
            self._info("Invalid", "Enter two different profiles.")
            return
        self._start_h2h(id1, id2)

    def _start_h2h(self, id1: int, id2: int) -> None:
        self._h2h_ids = (id1, id2)
        self._h2h_page = 0
        self._h2h_start_page = 1
        self._h2h_total = None
        self._h2h_page_cache = {}
        self._set_h2h_busy(True)
        self._clear_surface_children(self.matches)
        self.h_pager.place_forget()
        self.matches._parent_frame.pack_configure(pady=(0, 4))
        # the date/mode filter becomes available once a search is running
        self.h_filter_box.pack(side="left", padx=0, pady=19, before=self.search_btn)
        if not self.h_filter_clear.winfo_manager():
            self.h_filter_clear.pack(
                side="left", padx=0, pady=19, after=self.search_btn
            )
        self._show_waiting(self.h_status, "Searching…")
        threading.Thread(target=self._h2h_page_begin, args=(id1, id2), daemon=True).start()

    def _h2h_page_begin(self, id1: int, id2: int) -> None:
        """Load the first h2h page; jump straight to the [from, to] window's start
        when an upper-bound date filter is set (the API has no 'until')."""
        try:
            start_page = 1
            if self._h2h_until:
                since = (self._h2h_until + timedelta(days=1)).isoformat()
                _, prefix = aoe4world.player_games(
                    id1,
                    1,
                    since=since,
                    leaderboard=self._h2h_mode,
                    opponent=id2,
                    civilization=self._h2h_civ,
                )
                if prefix:
                    start_page = prefix // 50 + 1
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._h2h_failed(msg))
            return
        self._h2h_start_page = start_page
        self._h2h_page_cache = {}
        self._h2h_worker(id1, id2, start_page)

    def on_h2h_prev_page(self) -> None:
        if self._searching or self._turn_names(self.matches, -1):
            return
        if self._h2h_ids is None or self._h2h_page <= self._h2h_start_page:
            return
        self._lock_h2h_pager()  # lock now, before any await -> no rapid double-fire
        self._h2h_go_to_page(self._h2h_page - 1)

    def on_h2h_next_page(self) -> None:
        if self._searching or self._turn_names(self.matches, 1):
            return
        if self._h2h_ids is None:
            return
        _, raw_count = self._h2h_page_cache.get(self._h2h_page, ([], 0))
        if raw_count < 50:  # last page -> nothing more to load
            return
        self._lock_h2h_pager()
        self._h2h_go_to_page(self._h2h_page + 1)

    def _lock_h2h_pager(self) -> None:
        """Lock navigation in the controller without repainting either button.

        The synchronous ``_searching`` guard rejects rapid repeat clicks. Changing
        CTk's visual state here rebuilt both buttons for one frame and looked like
        a small horizontal jump.
        """
        self._set_h2h_busy(True)  # _searching=True + Search disabled

    def _refresh_h2h(self) -> None:
        """↻ Reload this head-to-head from its first page with a fresh API call —
        e.g. to pull in a match that just finished. Keeps the active date/mode/civ
        filters; drops the page cache."""
        if self._searching or self._h2h_ids is None:
            return
        self._start_h2h(*self._h2h_ids)

    def _h2h_go_to_page(self, page: int) -> None:
        if page in self._h2h_page_cache:
            self._h2h_render_page(page)
            return
        if self._h2h_ids is None:
            return
        self._show_waiting(self.h_status, "Searching…")  # pager already locked by the caller
        id1, id2 = self._h2h_ids
        threading.Thread(target=self._h2h_worker, args=(id1, id2, page), daemon=True).start()

    def _h2h_worker(self, id1: int, id2: int, page: int) -> None:
        try:
            games, total = aoe4world.player_games(
                id1,
                page,
                since=self._h2h_since,
                leaderboard=self._h2h_mode,
                opponent=id2,
                civilization=self._h2h_civ,
            )
            summaries = self._game_rows(games, id1, id2, self._h2h_until)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._h2h_failed(msg))
            return
        self._h2h_page_cache[page] = (summaries, len(games))
        self._h2h_total = total
        _log.info("Head-to-head %s vs %s page %d: %d game(s), %d shown (total %s)",
                  id1, id2, page, len(games), len(summaries), total)
        self.after(0, lambda: self._h2h_render_page(page))

    def _h2h_render_page(self, page: int) -> None:
        self._set_h2h_busy(False)
        self._h2h_page = page
        self.h_refresh_btn.pack(side="right", padx=(10, 2), pady=1)
        summaries, raw_count = self._h2h_page_cache.get(page, ([], 0))
        self._hide_roster_tip()  # a page swap destroys the cards; drop any open hover first
        for summary in summaries:
            summary["_canvas_key"] = ("game", int(summary.get("game_id") or 0))
        self.matches.set_items(
            summaries, renderer=self._draw_game_row, row_height=64
        )
        self._set_scrollbar_visible(self.matches, len(summaries) > 5)
        self.after(0, lambda: self._scroll_to_top(self.matches))
        count = len(summaries)
        self.h_status.configure(text=f"{count} match(es)." if count else "No matches found.")
        self._h2h_update_pager(page, raw_count)

    def _h2h_update_pager(self, page: int, raw_count: int) -> None:
        self._set_page_bar(
            self.matches, self.h_pager, self.h_pager_label,
            page - self._h2h_start_page + 1,
            raw_count >= 50,  # a full page means more remain
        )

    # ---- date-range filter (calendar) -------------------------------------

    def _make_filter_box(self, parent, on_open, on_reset, on_mode_change, on_civ_change):
        """A (hidden) box holding the 'Date filter' button, a game-mode dropdown, a
        civilization dropdown, and a reset (✕) button. Same height as the
        search/entry widgets. Date, mode and civ are independent server-side
        filters; any combination can be active."""
        box = ctk.CTkFrame(parent, fg_color="transparent")
        btn = ctk.CTkButton(
            box,
            text="Date filter",
            image=self._asset_image("theme/icon-calendar.png", (26, 26)),
            compound="left",
            width=138,
            height=48,
            font=self.font_bold,
            command=on_open, **theme.button_style("neutral"),
        )
        btn.pack(side="left")
        mode = ModeMenuButton(
            box,
            values=list(_MODE_LEADERBOARDS),
            font=self.font_bold,
            command=on_mode_change,
        )
        mode.set("All modes")
        mode.pack(side="left", padx=0)
        civ = ModeMenuButton(
            box,
            values=list(_CIV_FILTERS),
            font=self.font_bold,
            command=on_civ_change,
            button_labels=_CIV_BUTTON_LABELS,
        )
        civ.set("All civs")
        civ.pack(side="left", padx=0)
        clear = ctk.CTkButton(
            parent,
            text="",
            image=self._asset_image("theme/button-clear-face.png", (140, 40)),
            compound="left",
            width=138,
            height=48,
            font=self.font_bold,
            command=on_reset, **theme.button_style("neutral"),
        )
        self._set_full_face_button_asset(
            clear, "theme/button-clear-face.png", (140, 40)
        )
        return box, btn, clear, mode, civ

    def _pick_date_range(self, on_done) -> None:
        """Open a 'From' calendar, then a 'To' calendar; call on_done(from, to)."""
        CalendarPopup(
            self,
            "From date",
            lambda f: CalendarPopup(self, "To date", lambda t: on_done(f, t), initial=f),
        )

    def _open_profile_filter(self) -> None:
        self._pick_date_range(self._apply_profile_filter)

    def _apply_profile_filter(self, from_date: date, to_date: date) -> None:
        if to_date < from_date:
            from_date, to_date = to_date, from_date
        self._pg_since = from_date.isoformat()
        self._pg_until = to_date
        self.p_filter_btn.configure(text=f"{from_date}  →  {to_date}")
        self.p_filter_clear.pack(
            side="left", padx=0, pady=19, after=self.p_search_btn
        )
        if self._pg_profile is not None:
            self._start_profile(self._pg_profile)

    def _apply_profile_mode(self, label: str) -> None:
        self._pg_mode = _MODE_LEADERBOARDS.get(label)
        if self._pg_profile is not None:
            self._start_profile(self._pg_profile)

    def _apply_profile_civ(self, label: str) -> None:
        self._pg_civ = _CIV_FILTERS.get(label)
        if self._pg_profile is not None:
            self._start_profile(self._pg_profile)

    def _reset_profile(self) -> None:
        """✕ resets the tab's top to its initial (just-opened) state."""
        self._pg_profile = None
        self._pg_since = None
        self._pg_until = None
        self._pg_mode = None
        self._pg_civ = None
        self._pg_page = 0
        self._pg_start_page = 1
        self._pg_total = None
        self._pg_page_cache = {}
        self.p_entry.delete(0, "end")
        self.p_filter_btn.configure(text="Date filter")
        self.p_filter_mode.set("All modes")
        self.p_filter_civ.set("All civs")
        self.p_filter_clear.pack_forget()
        self.p_filter_box.pack_forget()
        self.p_status.pack_forget()
        self.notification_count_slot.pack_forget()
        self.pager.place_forget()
        self.games._parent_frame.pack_configure(pady=(0, 4))
        self.p_refresh_btn.pack_forget()
        self._clear_surface_children(self.games)
        self.p_status.configure(text="")
        self.notify.configure(text="")

    def _open_h2h_filter(self) -> None:
        self._pick_date_range(self._apply_h2h_filter)

    def _apply_h2h_filter(self, from_date: date, to_date: date) -> None:
        if to_date < from_date:
            from_date, to_date = to_date, from_date
        self._h2h_since = from_date.isoformat()
        self._h2h_until = to_date
        self.h_filter_btn.configure(text=f"{from_date}  →  {to_date}")
        self.h_filter_clear.pack(side="left", padx=0, pady=19, after=self.search_btn)
        if self._h2h_ids:
            self._start_h2h(*self._h2h_ids)

    def _apply_h2h_mode(self, label: str) -> None:
        self._h2h_mode = _MODE_LEADERBOARDS.get(label)
        if self._h2h_ids:
            self._start_h2h(*self._h2h_ids)

    def _apply_h2h_civ(self, label: str) -> None:
        self._h2h_civ = _CIV_FILTERS.get(label)
        if self._h2h_ids:
            self._start_h2h(*self._h2h_ids)

    def _reset_h2h(self) -> None:
        """✕ resets the tab's top to its initial (just-opened) state."""
        self._h2h_ids = None
        self._h2h_page = 0
        self._h2h_start_page = 1
        self._h2h_total = None
        self._h2h_page_cache = {}
        self._h2h_since = None
        self._h2h_until = None
        self._h2h_mode = None
        self._h2h_civ = None
        self.entry1.delete(0, "end")
        self.entry2.delete(0, "end")
        self.h_filter_btn.configure(text="Date filter")
        self.h_filter_mode.set("All modes")
        self.h_filter_civ.set("All civs")
        self.h_filter_clear.pack_forget()
        self.h_filter_box.pack_forget()
        self.h_pager.place_forget()
        self.matches._parent_frame.pack_configure(pady=(0, 4))
        self.h_refresh_btn.pack_forget()
        self._clear_surface_children(self.matches)
        self.h_status.configure(text="")
        self.notify.configure(text="")

    # ---- profile games (paginated on demand) ------------------------------

    def on_profile_search(self) -> None:
        if self._pg_searching:
            return
        value = self.p_entry.get().strip()
        if not self._can_search(value):
            return
        self._drop_profile_filter()  # a fresh search isn't bound by an old date range
        if not self.p_status.winfo_manager():
            self._show_profile_status()
        self._set_profile_busy(True)
        self._show_waiting(self.p_status, "Resolving…")
        threading.Thread(target=self._profile_resolve, args=(value,), daemon=True).start()

    def _drop_profile_filter(self) -> None:
        self._pg_since = None
        self._pg_until = None
        self._pg_mode = None
        self._pg_civ = None
        self.p_filter_btn.configure(text="Date filter")
        self.p_filter_mode.set("All modes")
        self.p_filter_civ.set("All civs")
        self.p_filter_clear.pack_forget()
        self.p_filter_box.pack_forget()
        self.notify.configure(text="")

    def _profile_resolve(self, value: str) -> None:
        try:
            kind, resolved = self._resolve_value(value)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._profile_failed(msg))
            return
        self.after(0, lambda: self._profile_after_resolve(kind, resolved))

    def _profile_after_resolve(self, kind: str, resolved: object) -> None:
        if kind == "id":
            self._start_profile(resolved)
            return
        # a name (or a numeric non-profile) -> pick one inline (Search re-enables
        # once the list is shown), then list its games.
        self.pager.place_forget()
        self.games._parent_frame.pack_configure(pady=(0, 4))
        self._suggest(
            resolved, self.games, self.p_status, self.p_entry,
            after_pick=self._start_profile,
            on_ready=lambda: self._set_profile_busy(False),
        )

    def on_custom_search(self) -> None:
        if self._cg_searching:
            return
        value = self.c_entry.get().strip()
        if not self._can_search(value):
            return
        if not self.c_status.winfo_manager():
            self._show_profile_status()
        self._set_custom_busy(True)
        self._show_waiting(self.c_status, "Resolving…")
        threading.Thread(target=self._custom_resolve, args=(value,), daemon=True).start()

    def _custom_resolve(self, value: str) -> None:
        try:
            kind, resolved = self._resolve_value(value)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._custom_failed(msg))
            return
        self.after(0, lambda: self._custom_after_resolve(kind, resolved))

    def _custom_after_resolve(self, kind: str, resolved: object) -> None:
        if kind == "id":
            self._start_custom(resolved)
            return
        self._suggest(
            resolved,
            self.custom_list,
            self.c_status,
            self.c_entry,
            after_pick=self._start_custom,
            on_ready=lambda: self._set_custom_busy(False),
        )

    def _start_custom(self, pid: int) -> None:
        self.c_entry.delete(0, "end")
        self.c_entry.insert(0, str(pid))
        self._cg_profile = pid
        self._clear_surface_children(self.custom_list)
        if not self.c_status.winfo_manager():
            self._show_profile_status()
        self._set_custom_busy(True)
        self._show_waiting(self.c_status, "Loading…")
        threading.Thread(target=self._custom_worker, args=(pid,), daemon=True).start()

    def _custom_worker(self, pid: int) -> None:
        try:
            rows = customgames.custom_games(pid)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            # Custom lobbies come from Relic, never from aoe4world; naming the
            # wrong service sends the user to check the wrong thing.
            msg = self._api_error_text(exc, "the game's match service")
            self.after(0, lambda: self._custom_failed(msg))
            return
        self.after(0, lambda: self._render_custom(pid, rows))

    def _render_custom(self, pid: int, rows: list[dict]) -> None:
        if self._cg_profile != pid:
            _log.debug("Custom games for %s arrived after a newer search; dropped", pid)
            return  # a newer search already took over
        self._set_custom_busy(False)
        self.c_refresh_btn.pack(side="right", padx=(10, 2), pady=1)
        self._hide_roster_tip()  # the previous rows are about to be destroyed
        self._forget_names(self.custom_list)
        for row in rows:
            row["_canvas_key"] = ("game", int(row.get("game_id") or 0))
        self.custom_list.set_items(rows, renderer=self._draw_game_row, row_height=64)
        self._set_scrollbar_visible(self.custom_list, len(rows) > 5)
        if not rows:
            self.c_status.configure(text="No custom games")
        elif len(rows) >= customgames.MAX_MATCHES:
            # Say why the list stops here, so a player with a long custom history
            # doesn't read the ceiling as a bug in the launcher.
            self.c_status.configure(text=f"{len(rows)} custom games (all the game exposes)")
        else:
            self.c_status.configure(text=f"{len(rows)} custom games")

    def _custom_failed(self, message: str) -> None:
        self._set_custom_busy(False)
        self.c_status.configure(text="")
        self._error("Custom games", message)

    def _set_custom_busy(self, busy: bool) -> None:
        """Disable the Custom tab's Search button while a request is running."""
        self._cg_searching = busy
        self.c_search_btn.configure(state="disabled" if busy else "normal")

    def _refresh_custom(self) -> None:
        if self._cg_profile is not None:
            self._start_custom(self._cg_profile)

    def _start_profile(self, pid: int) -> None:
        self.p_entry.delete(0, "end")
        self.p_entry.insert(0, str(pid))
        self._pg_profile = pid
        self._pg_page = 0
        self._pg_start_page = 1
        self._pg_total = None
        self._pg_page_cache = {}
        self._clear_surface_children(self.games)
        self.pager.place_forget()
        self.games._parent_frame.pack_configure(pady=(0, 4))
        # the date filter becomes available once a player is selected
        self.p_filter_box.pack(side="left", padx=0, pady=19, before=self.p_search_btn)
        if not self.p_filter_clear.winfo_manager():
            self.p_filter_clear.pack(
                side="left", padx=0, pady=19, after=self.p_search_btn
            )
        if not self.p_status.winfo_manager():
            self._show_profile_status()
        self._set_profile_busy(True)
        self._show_waiting(self.p_status, "Loading…")
        threading.Thread(target=self._profile_begin, args=(pid,), daemon=True).start()

    def _profile_begin(self, pid: int) -> None:
        """Load the first page of a profile. With an upper bound the API can't
        express, jump straight to the page where the [from, to] window begins
        instead of paging through everything newer than 'to'."""
        try:
            start_page = 1
            if self._pg_until:
                since = (self._pg_until + timedelta(days=1)).isoformat()
                # prefix must be counted within the same mode and civ, or the
                # page offset would be wrong when those filters are also active.
                _, prefix = aoe4world.player_games(
                    pid, 1, since=since, leaderboard=self._pg_mode, civilization=self._pg_civ
                )
                if prefix:
                    start_page = prefix // 50 + 1
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._profile_failed(msg))
            return
        self._pg_start_page = start_page
        self._pg_page_cache = {}
        self._profile_worker(pid, start_page)

    def on_prev_page(self) -> None:
        if self._pg_searching or self._turn_names(self.games, -1):
            return
        if self._pg_profile is None or self._pg_page <= self._pg_start_page:
            return
        self._lock_profile_pager()  # lock now, before any await -> no rapid double-fire
        self._go_to_page(self._pg_page - 1)

    def on_next_page(self) -> None:
        if self._pg_searching or self._turn_names(self.games, 1):
            return
        if self._pg_profile is None:
            return
        _, raw_count = self._pg_page_cache.get(self._pg_page, ([], 0))
        if raw_count < 50:  # last page -> nothing more to load
            return
        self._lock_profile_pager()
        self._go_to_page(self._pg_page + 1)

    def _lock_profile_pager(self) -> None:
        """Lock navigation immediately without changing the button rendering.

        ``_pg_searching`` is checked before every page action, so it provides the
        same double-click protection without CTk's one-frame disabled-state redraw.
        """
        self._pg_searching = True

    def _refresh_profile(self) -> None:
        """↻ Reload the current profile from its first page with a fresh API call —
        e.g. to pull in a match that just finished, whose replay may still be
        arriving. Keeps the active date/mode/civ filters; drops the page cache."""
        if self._pg_searching or self._pg_profile is None:
            return
        self._start_profile(self._pg_profile)

    def _go_to_page(self, page: int) -> None:
        """Show ``page``: instantly from the RAM cache when already fetched, else
        fetch it. Only the current page's cards are ever built, so the widget/handle
        count stays bounded however far you page. (The caller has already locked
        the pager.)"""
        if page in self._pg_page_cache:
            self._render_page(page)
            return
        self.p_search_btn.configure(state="disabled")
        self._show_waiting(self.p_status, "Loading…")
        threading.Thread(
            target=self._profile_worker, args=(self._pg_profile, page), daemon=True
        ).start()

    def _profile_worker(self, pid: int, page: int) -> None:
        try:
            games, total = aoe4world.player_games(
                pid,
                page,
                since=self._pg_since,
                leaderboard=self._pg_mode,
                civilization=self._pg_civ,
            )
            summaries = self._game_rows(games, pid, None, self._pg_until)
        except Exception as exc:  # noqa: BLE001 - report instead of wedging the UI
            msg = self._api_error_text(exc)
            self.after(0, lambda: self._profile_failed(msg))
            return
        self._pg_page_cache[page] = (summaries, len(games))
        self._pg_total = total
        _log.info("Profile %s page %d: %d game(s) from aoe4world, %d shown (total %s)",
                  pid, page, len(games), len(summaries), total)
        self.after(0, lambda: self._render_page(page))

    def _render_page(self, page: int) -> None:
        """Replace the on-screen cards with this page's, destroying the previous
        page's widgets so only one page's worth ever exist at once."""
        self._pg_searching = False
        self._pg_page = page
        self.p_search_btn.configure(state="normal")
        self.p_refresh_btn.pack(side="right", padx=(10, 2), pady=1)
        summaries, raw_count = self._pg_page_cache.get(page, ([], 0))
        self._hide_roster_tip()  # a page swap destroys the cards; drop any open hover first
        for summary in summaries:
            summary["_canvas_key"] = ("game", int(summary.get("game_id") or 0))
        self.games.set_items(
            summaries, renderer=self._draw_game_row, row_height=64
        )
        self._set_scrollbar_visible(self.games, len(summaries) > 5)
        self.after(0, lambda: self._scroll_to_top(self.games))
        count = len(summaries)
        if self._pg_until:
            text = f"{count} MATCHES" if count else "NO MATCHES"
        else:
            total = self._pg_total or count
            text = f"{total} MATCHES" if total else "NO MATCHES"
        self.p_status.configure(text=text)
        self._update_pager(page, raw_count)

    def _update_pager(self, page: int, raw_count: int) -> None:
        self._set_page_bar(
            self.games, self.pager, self.pager_label,
            page - self._pg_start_page + 1,
            raw_count >= 50,  # a full page means more remain
        )

    # ---- download ---------------------------------------------------------

    def _set_download_button_face(
        self, btn: ctk.CTkButton | CanvasButtonProxy, state: str
    ) -> None:
        """Swap one same-sized bitmap without rebuilding the CTk button geometry."""

        if isinstance(btn, CanvasButtonProxy):
            game_id = btn.key[1] if isinstance(btn.key, tuple) else btn.key
            self._canvas_download_states[int(game_id)] = state
            btn._download_complete = state == "downloaded"
            btn._download_face_state = state
            if state != "normal":
                btn.surface._clear_hover()
                btn.surface.canvas.configure(cursor="arrow")
            btn.surface.refresh()
            return

        faces = {
            "normal": "theme/button-download-face.png",
            "loading": "theme/button-downloading-face.png",
            "downloaded": "theme/button-downloaded-face.png",
        }
        completed = state == "downloaded"
        previous_completed = getattr(btn, "_download_complete", False)
        btn._download_complete = completed
        if getattr(btn, "_download_face_state", None) == state:
            return

        # Width, height, text and CTk state stay immutable. Updating any of those
        # options makes CustomTkinter briefly rebuild its internal grid. The
        # controller guards clicks while downloading, so only the same-sized image
        # changes here; the colour style changes once, when completion turns green.
        options = {"image": self._asset_image(faces[state], (144, 32))}
        if completed != previous_completed:
            options.update(theme.button_style("success" if completed else "primary"))
        btn.configure(**options)
        btn._download_face_state = state

    def _set_downloads_enabled(self, enabled: bool) -> None:
        """Record the global lock without repainting every Download button.

        ``_downloading`` is the authoritative synchronous click guard. Keeping the
        CTk widgets in one visual state prevents the mass disabled/normal redraw
        that used to produce a momentary shift in the action column.
        """
        del enabled
        self._dl_buttons = [b for b in self._dl_buttons if b.winfo_exists()]

    def _download(
        self,
        summary: dict,
        btn: ctk.CTkButton | CanvasButtonProxy,
        warning: ctk.CTkLabel,
    ) -> None:
        if self._downloading or getattr(btn, "_download_complete", False):
            # One replay at a time; a completed face is intentionally inert too.
            return
        self._downloading = True
        self._set_downloads_enabled(False)  # disable every Download button while this runs
        self._set_download_button_face(btn, "loading")
        game_id = summary["game_id"]
        dest = self.cfg.downloads_dir / f"AgeIV_Replay_{game_id}.rec"

        _log.info("Download requested: match %s", game_id)

        def worker() -> None:
            began = time.monotonic()
            try:
                ok = aoe4world.download_replay(
                    game_id,
                    summary.get("_all_ids") or [summary["_id1"], summary["_id2"]],
                    dest,
                )
            except Exception as exc:  # noqa: BLE001 - surface any download failure to the user
                _log.warning("Download of match %s failed after %.0f s", game_id,
                             time.monotonic() - began, exc_info=True)
                message = str(exc)
                self.after(0, lambda: self._download_error(btn, message))
                return
            _log.info("Download of match %s: %s (%.0f s)", game_id,
                      "saved" if ok else "the replay has been deleted", time.monotonic() - began)
            if ok:
                self._info_cache[game_id] = summary  # show its details in the list
                # persist who was searched so the right player shows after a restart
                self._save_search_context(game_id, summary["_id1"], summary["_id2"])
            self.after(0, lambda: self._download_done(btn, ok, warning))

        threading.Thread(target=worker, daemon=True).start()

    def _refresh_match_lists(self) -> None:
        """Repaint every match list, so the same match in every tab shows its
        Chat enabled once its replay is downloaded."""
        for name in ("games", "matches", "custom_list"):
            surface = getattr(self, name, None)
            if surface is not None:
                with contextlib.suppress(tk.TclError):
                    surface.refresh()

    def _download_done(
        self,
        btn: ctk.CTkButton | CanvasButtonProxy,
        ok: bool,
        warning: ctk.CTkLabel,
    ) -> None:
        self._downloading = False
        # the button/row may have been rebuilt (new search/reset) during the download
        if ok:
            with contextlib.suppress(Exception):
                self._set_download_button_face(btn, "downloaded")
            warning.configure(text="")  # a successful download clears any prior warning
            self._save_match_info()  # persist the summary (set by the worker) across runs
            self.refresh_downloads()
            self._refresh_match_lists()  # enable Chat for this match in every tab
        else:
            # The replay is gone from the server: remove its Download button for that
            # match. On the virtual canvas that means marking it "deleted" so the row
            # renderer draws no button (the old CTk path destroyed the widget outright).
            if isinstance(btn, CanvasButtonProxy):
                self._set_download_button_face(btn, "deleted")
            else:
                with contextlib.suppress(Exception):
                    btn.destroy()
            self._show_deleted_warning(warning)
        self._set_downloads_enabled(True)  # re-enable the rest (a finished one stays disabled)

    def _show_deleted_warning(self, warning: ctk.CTkLabel) -> None:
        # clear first so a repeat failure visibly re-appears (re-written, not stale)
        with contextlib.suppress(Exception):
            warning.configure(text="")
            warning.after(
                80, lambda: warning.configure(text="Replay has been deleted!", text_color=LOSS)
            )

    def _download_error(
        self, btn: ctk.CTkButton | CanvasButtonProxy, message: str
    ) -> None:
        self._downloading = False
        with contextlib.suppress(Exception):
            self._set_download_button_face(btn, "normal")
        self._set_downloads_enabled(True)
        self._error("Download failed", message)

    # ---- downloaded list + play ------------------------------------------

    def _existing_replay(self, data: bytes) -> str | None:
        """Name of a download with the same replay content as ``data``, else None.

        Compares decompressed content (a download may be stored gzip-compressed
        while an import is raw), so the same replay isn't added twice.
        """
        digest = hashlib.sha1(data).digest()
        folder = self.cfg.downloads_dir
        for existing in folder.glob("*.rec") if folder.exists() else []:
            try:
                if hashlib.sha1(replay._read_replay_bytes(existing)).digest() == digest:
                    return existing.name
            except Exception:  # noqa: BLE001 - a corrupt existing file (e.g. truncated
                continue       # gzip -> EOFError) must be skipped, not abort the import
        return None

    def _import_replay(self) -> None:
        """Let the user add one or more replays from disk (.rec or .gz); store as .rec."""
        paths = filedialog.askopenfilenames(
            title="Select replay file(s)",
            filetypes=[("AoE4 replay", "*.rec *.gz"), ("All files", "*.*")],
        )
        if not paths:
            return
        added = 0
        skipped: list[str] = []
        for path in paths:
            src = Path(path)
            try:
                data = replay._read_replay_bytes(src)  # transparently decompresses gzip
            except Exception as exc:  # noqa: BLE001 - report any read/decompress failure
                skipped.append(f"{src.name}: {exc}")
                continue
            if b"AOE4_RE" not in data[:256]:
                skipped.append(f"{src.name}: not a valid AoE4 replay (no AOE4_RE header)")
                continue
            duplicate = self._existing_replay(data)
            if duplicate:
                skipped.append(f"{src.name}: already added as {duplicate}")
                continue
            self.cfg.downloads_dir.mkdir(parents=True, exist_ok=True)
            dest = self.cfg.downloads_dir / f"{src.stem}.rec"
            counter = 2
            while dest.exists():
                dest = self.cfg.downloads_dir / f"{src.stem}_{counter}.rec"
                counter += 1
            dest.write_bytes(data)
            added += 1
        _log.info("Import: %d of %d replay(s) added%s", added, len(paths),
                  "".join(f"\n  skipped {line}" for line in skipped))
        if added:
            self.refresh_downloads()
            self.status.configure(text=f"Added {added} replay(s).")
        if skipped:
            detail = "\n".join(skipped)
            if added:
                self._info("Some replays were skipped", detail)
            else:
                self._error("Import failed", detail)

    def _replay_game_id(self, path: Path) -> int | None:
        """The online match id recorded inside a replay (not taken from its
        name, so an added replay called anything still gets its details).
        Cached per (path, mtime, size): only the header is read, once."""
        try:
            st = path.stat()
        except OSError:
            return None
        key = (str(path), st.st_mtime_ns, st.st_size)
        if key not in self._match_id_cache:
            self._match_id_cache[key] = replay.read_match_id(path)
        return self._match_id_cache[key]

    def _replay_order_key(self, path: Path) -> datetime:
        """Chronological sort key: the replay's own recorded time, so a manually added
        replay slots in by its match date instead of jumping to the top by filename.
        Cached per (path, mtime, size) so repeated refreshes don't re-read files;
        falls back to the file's mtime when the embedded timestamp can't be read."""
        try:
            st = path.stat()
        except OSError:
            return datetime.min
        key = (str(path), st.st_mtime_ns, st.st_size)
        cached = self._stamp_cache.get(key)
        if cached is not None:
            return cached
        try:
            stamp = replay.read_timestamp_optional(path)
        except (OSError, EOFError, ValueError, zlib.error):
            # Unreadable right now: a truncated or corrupt gzip, or a file another
            # program holds open. Sorting must not fail on one file (it also runs
            # while the window is being built, where a failure stops the app from
            # opening), so place it by its file time, and don't cache that guess,
            # so it moves to its real place once it can be read.
            return datetime.fromtimestamp(st.st_mtime)
        value = stamp.value if stamp is not None else datetime.fromtimestamp(st.st_mtime)
        self._stamp_cache[key] = value
        return value

    def refresh_downloads(self) -> None:
        folder = self.cfg.downloads_dir
        self._dl_files = (
            sorted(folder.glob("*.rec"), key=self._replay_order_key, reverse=True)
            if folder.exists() else []
        )
        self._downloaded_ids = {}
        for path in self._dl_files:
            game_id = self._replay_game_id(path)
            if game_id and game_id not in self._downloaded_ids:
                self._downloaded_ids[game_id] = path
        self._prune_match_info(self._dl_files)  # forget replays deleted in-app or manually
        self._dl_view = self._searched_downloads()
        self._forget_deleted_downloads(self._dl_files)
        self._dl_page = min(max(1, self._dl_page), self._dl_total_pages())  # clamp after delete
        self._render_downloads_page()

    def _forget_deleted_downloads(self, files: list[Path]) -> None:
        """A match whose replay was deleted (in the app, by Delete all, or by
        hand) shows Download again, and its Chat goes back to disabled. The
        match lists remember "downloaded" per game, so without this the old
        face stayed until the launcher was restarted."""
        alive = {self._replay_game_id(p) for p in files}
        gone = [
            game_id for game_id, state in self._canvas_download_states.items()
            if state == "downloaded" and game_id not in alive
        ]
        if not gone:
            return
        for game_id in gone:
            del self._canvas_download_states[game_id]  # re-read from disk on next draw
        self._refresh_match_lists()

    def _dl_search_changed(self) -> None:
        # Search once typing pauses, not on every key.
        if self._dl_search_job is not None:
            with contextlib.suppress(tk.TclError):
                self.after_cancel(self._dl_search_job)
        self._dl_search_job = self.after(150, self._dl_search_apply)

    def _dl_search_apply(self) -> None:
        self._dl_search_job = None
        self._dl_page = 1
        self._dl_view = self._searched_downloads()
        self._render_downloads_page()
        self.after(0, lambda: self._scroll_to_top(self.downloads))

    def _searched_downloads(self) -> list[Path]:
        """The downloaded replays matching the search box, newest first; those
        without match details come last while a search is typed."""

        def summary_for(path: Path) -> dict | None:
            game_id = self._replay_game_id(path)
            return self._info_cache.get(game_id) if game_id else None

        query = self.dl_search.get() if hasattr(self, "dl_search") else ""
        return replaysearch.search(self._dl_files, query, summary_for)

    def _dl_total_pages(self) -> int:
        return max(1, (len(self._dl_view) + 49) // 50)

    def on_dl_prev_page(self) -> None:
        if self._dl_page > 1:
            self._dl_page -= 1
            self._render_downloads_page()
            self.after(0, lambda: self._scroll_to_top(self.downloads))

    def on_dl_next_page(self) -> None:
        if self._dl_page < self._dl_total_pages():
            self._dl_page += 1
            self._render_downloads_page()
            self.after(0, lambda: self._scroll_to_top(self.downloads))

    def _update_dl_pager(self) -> None:
        total_pages = self._dl_total_pages()
        if total_pages <= 1:  # 50 or fewer -> no navigation needed
            self.dl_pager.pack_forget()
            return
        page_text = f"Page {self._dl_page}"
        if self.dl_pager_label.cget("text") != page_text:
            self.dl_pager_label.configure(text=page_text)
        if not self.dl_pager.winfo_manager():
            # The list was packed first with expand=True. Insert the pager before
            # it in packing order so the list cannot consume the pager's parcel
            # when the split pane or the outer window becomes short.
            self.dl_pager.pack(
                side="bottom",
                pady=(0, 6),
                before=self.downloads,
            )

    def _render_downloads_page(self) -> None:
        self._hide_roster_tip()  # a page swap destroys the rows; drop any open hover first
        self._play_buttons.clear()
        if not self._dl_files:
            self._set_scrollbar_visible(self.downloads, False)
            self.dl_pager.pack_forget()
            self.dl_delete_all_btn.pack_forget()
            self.dl_count_label.configure(text="0 replays")
            self.dl_search_count.configure(text="")
            self.downloads.set_items(
                [{"_canvas_key": "empty", "message": "No downloaded replays yet."}],
                renderer=self._draw_message_row,
                row_height=50,
            )
            return
        total = len(self._dl_files)
        searching = bool(self.dl_search.get().strip())
        self.dl_search_count.configure(
            text=f"{len(self._dl_view)} of {total} replays" if searching else ""
        )
        if not self._dl_view:
            self._set_scrollbar_visible(self.downloads, False)
            self.dl_pager.pack_forget()
            self.downloads.set_items(
                [{"_canvas_key": "empty", "message": "No replays match the search."}],
                renderer=self._draw_message_row,
                row_height=50,
            )
            return
        context = self._load_search_context()  # game_id -> [searched_id, opponent_id]
        start = (self._dl_page - 1) * 50
        visible_paths = self._dl_view[start : start + 50]
        items = []
        for path in visible_paths:
            game_id = self._replay_game_id(path)
            info = self._info_cache.get(game_id) if game_id else None
            items.append(
                {
                    "_canvas_key": ("replay", str(path)),
                    "path": path,
                    "game_id": game_id,
                    "summary": info,
                }
            )
            if info is None and self._info_due(game_id):
                ctx = context.get(str(game_id))
                ids = (int(ctx[0]), int(ctx[1])) if ctx and len(ctx) >= 2 else None
                self._info_fetching.add(game_id)
                args = (game_id, None, ids, path)
                threading.Thread(target=self._fetch_info, args=args, daemon=True).start()
        self.downloads.set_items(
            items,
            renderer=self._draw_download_row,
            row_height=87,
        )
        count = len(self._dl_files)
        visible_count = len(visible_paths)
        self._set_scrollbar_visible(self.downloads, visible_count > 2)
        self.dl_count_label.configure(text=f"{count} replay{'s' if count != 1 else ''}")
        if count > 1:  # a one-in-one-out user never sees a pointless "delete all"
            self.dl_delete_all_btn.pack(side="right")
        else:
            self.dl_delete_all_btn.pack_forget()
        self._update_dl_pager()

    def _render_download_summary(self, parent: ctk.CTkFrame, summary: dict) -> None:
        # Download rows are (re)built here — including asynchronously by _fetch_info
        # once a match's details arrive — so drop any open hover first; otherwise a
        # tooltip whose source label is about to be destroyed could be stranded.
        self._hide_roster_tip()
        for child in parent.winfo_children():
            child.destroy()
        when = (
            summary["started_at"].strftime("%Y-%m-%d %H:%M")
            if summary["started_at"]
            else "?"
        )
        ctk.CTkLabel(
            parent,
            text=f"{when} UTC  •  {summary['kind']}  •  {summary['map']}"
            f"  •  {_fmt_duration(summary['duration'])}",
            anchor="w",
            text_color=theme.TEXT_SOFT,
            font=self.font_meta,
        ).pack(anchor="w")
        self._download_matchup(parent, summary).pack(anchor="w", pady=(7, 0))

    def _download_matchup(self, parent: ctk.CTkFrame, summary: dict) -> ctk.CTkFrame:
        """Use the shared player renderer, flush with the downloaded row metadata."""

        return self._matchup(
            parent,
            summary,
            flush_left=True,
            show_replay_icon=True,
        )

    # --- search context: remember which profiles the user searched for, so a
    # downloaded team/FFA replay still shows that player across sessions ---------

    def _search_context_path(self) -> Path:
        return self.cfg.downloads_dir / ".search-context.json"

    def _load_search_context(self) -> dict:
        try:
            data = json.loads(self._search_context_path().read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            pass  # nothing saved yet
        except Exception:  # noqa: BLE001 - a broken file reads as empty
            _log.warning("Could not read the saved search context", exc_info=True)
        return {}

    def _write_search_context(self, data: dict) -> None:
        try:
            path = self._search_context_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 - a cache; the app works without it
            _log.warning("Could not save the search context", exc_info=True)

    def _save_search_context(self, game_id: int, id1: int, id2: int) -> None:
        data = self._load_search_context()
        data[str(game_id)] = [int(id1), int(id2)]
        self._write_search_context(data)

    # --- match-info cache: a match summary is static once the match is over, so we
    # persist it and reuse it across runs — no per-replay API call on startup. An
    # entry is dropped when its replay file is gone (deleted in-app or manually).
    # All writes run on the UI thread, so concurrent fetches never clash. ----------

    def _match_info_path(self) -> Path:
        return self.cfg.downloads_dir / ".match-info.json"

    @staticmethod
    def _encode_summary(summary: dict) -> dict:
        d = dict(summary)
        started = d.get("started_at")
        d["started_at"] = started.isoformat() if isinstance(started, datetime) else None
        return d

    @staticmethod
    def _decode_summary(d: dict) -> dict:
        d = dict(d)
        started = d.get("started_at")
        d["started_at"] = None
        if isinstance(started, str):
            with contextlib.suppress(ValueError):
                d["started_at"] = datetime.fromisoformat(started)
        return d

    def _load_match_info(self) -> dict[int, dict]:
        try:
            raw = json.loads(self._match_info_path().read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {
                    int(k): self._decode_summary(v)
                    for k, v in raw.items() if k.isdigit() and isinstance(v, dict)
                }
        except FileNotFoundError:
            pass  # nothing saved yet
        except Exception:  # noqa: BLE001 - a broken file reads as empty (details refetched)
            _log.warning("Could not read the saved match details", exc_info=True)
        return {}

    def _save_match_info(self) -> None:
        try:
            path = self._match_info_path()
            # snapshot the dict (a concurrent fetch may mutate it) before serialising
            data = {str(g): self._encode_summary(s) for g, s in list(self._info_cache.items())}
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(data), encoding="utf-8")
            os.replace(tmp, path)
        except Exception:  # noqa: BLE001 - a cache; details are refetched without it
            _log.warning("Could not save the match details", exc_info=True)

    def _prune_match_info(self, files: list[Path]) -> None:
        """Drop cached info + search context for replays whose file is gone, so
        deleting a replay (in-app or manually) drops its stored info too."""
        alive = {self._replay_game_id(p) for p in files}
        alive.discard(None)
        fullchat.prune(self.cfg.downloads_dir, alive)
        stale = [g for g in list(self._info_cache) if g not in alive]
        if stale:
            for g in stale:
                self._info_cache.pop(g, None)
            self._save_match_info()
        ctx = self._load_search_context()
        kept = {k: v for k, v in ctx.items() if not (k.isdigit() and int(k) not in alive)}
        if len(kept) != len(ctx):
            self._write_search_context(kept)

    def _details_placeholder(self, game_id: int | None) -> str:
        """What a downloaded replay's row says while it has no details: still
        loading, or none to be had — no match id inside the file (an offline
        game), or aoe4world couldn't give them (asked again later if that may
        pass, and the row fills in if they come)."""
        if game_id and (game_id in self._info_fetching or game_id not in self._info_failed):
            return "Loading details…"
        return "No match details"

    def _info_due(self, game_id: int | None) -> bool:
        """Should this replay's details be asked for now? Not while a request
        for them is out, and not before a failed one may be retried."""
        if not game_id or game_id in self._info_fetching:
            return False
        return time.monotonic() >= self._info_failed.get(game_id, 0.0)

    def _fetch_info(
        self,
        game_id: int,
        label: ctk.CTkLabel | None,
        ids: tuple[int, int] | None = None,
        path: Path | None = None,
    ) -> None:
        retry_in = float("inf")  # no answer to wait for: neither service has the game
        try:
            with self._info_slots:
                summary = aoe4world.game_summary(game_id, ids, strict=True)
            if summary is None:
                # aoe4world doesn't know it (custom games): ask the game's own
                # match service. Only on that answer — never on an aoe4world
                # failure or 429 — and one request at a time, since WorldsEdge
                # is the stricter server. Seen from the searched player if there
                # was one, else from whoever recorded the replay.
                side = ids[0] if ids else (
                    replaychat.read_recorder_id(path) if path is not None else None
                )
                with self._match_service_slots:
                    summary = customgames.match_summary(game_id, side)
        except Exception as exc:  # noqa: BLE001 - failed, not "no such game": ask again later
            summary = None
            retry_in = INFO_RETRY_SECONDS
            # A rate limit or a network error, not "no details": the row will
            # read "No match details" all the same, so this is the only record.
            _log.info("Details for match %s failed (%s: %s); asking again in %d s",
                      game_id, type(exc).__name__, exc, INFO_RETRY_SECONDS)
        if not summary:
            if retry_in == float("inf"):
                _log.info("No details exist for match %s (neither aoe4world nor the match "
                          "service knows it)", game_id)
            until = time.monotonic() + retry_in

            def forget() -> None:
                self._info_fetching.discard(game_id)
                self._info_failed[game_id] = until
                downloads = getattr(self, "downloads", None)
                if isinstance(downloads, VirtualListCanvas):
                    downloads.refresh()  # "Loading details…" -> "No match details"

            self.after(0, forget)
            return
        self._info_cache[game_id] = summary

        def update() -> None:
            self._info_fetching.discard(game_id)
            if label is not None:
                # Legacy fallback for any non-virtual surface.
                with contextlib.suppress(Exception):
                    self._render_download_summary(label.master, summary)
            elif self.dl_search.get().strip():
                # The replay was listed last as "no details yet"; with them it is
                # judged like the rest, so search again.
                self._dl_view = self._searched_downloads()
                self._render_downloads_page()
            elif isinstance(self.downloads, VirtualListCanvas):
                for item in self.downloads.items:
                    if isinstance(item, dict) and item.get("game_id") == game_id:
                        item["summary"] = summary
                self.downloads.refresh()
            self._save_match_info()  # persist so this replay isn't refetched next run

        self.after(0, update)

    def _replay_actions_locked(self) -> bool:
        """Play/Delete are blocked while we're mid-playback (worker busy) or while
        AoE4 is actually running (from the event-driven Steam-registry watch)."""
        return self._playing or self._game_running

    def _apply_action_lock(self) -> None:
        """Repaint the Play/Delete controls to match the current lock state."""
        # First, so the explanation follows the lock even before the replay
        # list exists (the game may already be open when the launcher starts).
        self._sync_game_open_notice()
        if not hasattr(self, "downloads"):
            return
        with contextlib.suppress(tk.TclError):
            self.downloads._clear_hover()
            self.downloads.canvas.configure(cursor="arrow")
            self.downloads.refresh(immediate=True)
            self.guess.refresh()
        if hasattr(self, "dl_delete_all_btn"):
            self.dl_delete_all_btn.configure(
                state="disabled" if self._replay_actions_locked() else "normal"
            )

    _GAME_OPEN_NOTICE = "! Close AoE IV to play"  # short: it shares the bar with the filters

    def _sync_game_open_notice(self) -> None:
        """Say, in red, why Play is locked while the game is open.

        Only when the game runs *outside* a replay of ours — during our own
        playback the line already reads "Playing: …" and Play is locked for that
        reason instead. Removed when the game closes, but only if it is still
        the line on screen: a newer message is never wiped on its behalf.
        """
        if not hasattr(self, "notify"):
            return  # the toolbar is not built yet; the next lock change retries
        show = self._game_running and not self._playing
        if show == self._game_open_notice:
            return
        self._game_open_notice = show
        if show:
            self._write_game_open_notice()
        elif str(self.notify.cget("text")) == self._GAME_OPEN_NOTICE:
            self.notify.configure(text="")

    def _write_game_open_notice(self) -> None:
        self.notify.configure(text=self._GAME_OPEN_NOTICE, text_color=LOSS)

    def _set_playing(self, playing: bool) -> None:
        """Keep replay action hitboxes and their visual state in sync."""
        if self._playing == playing:
            return
        self._playing = playing
        self._apply_action_lock()

    def _start_game_watch(self) -> None:
        """Reflect AoE4's open/closed state (launched by us or externally) on the
        Play/Delete controls, via an event-driven registry watch — no polling: the
        watcher thread sleeps until Steam flips the value, then calls back here."""
        self._game_running = launch.steam_app_running(self.cfg.app_id)  # initial state
        _log.info("Game is %s at startup", "running" if self._game_running else "not running")
        self._apply_action_lock()

        def on_change(running: bool) -> None:
            # Called from the watcher thread; hop to the UI thread to repaint.
            self.after(0, lambda r=running: self._on_game_state_change(r))

        try:
            self._game_watcher = launch.SteamRunWatcher(self.cfg.app_id, on_change)
            self._game_watcher.start()
        except Exception:  # noqa: BLE001 - Play/Delete then only lock while we play
            _log.warning("Game-running watch could not start", exc_info=True)

    def _on_game_state_change(self, running: bool) -> None:
        if running == self._game_running:
            return
        self._game_running = running
        self._apply_action_lock()
        if not running and not self._playing:
            # Mods left aside by a session that ended early, not put back at
            # startup because the game was still open.
            threading.Thread(
                target=launch.recover_user_mods, args=(self.cfg,), daemon=True
            ).start()

    def _delete(self, path: Path) -> None:
        if self._replay_actions_locked():
            return
        if not self._confirm(
            "Delete replay", f"Delete {path.name}?", ok="Delete", danger=True
        ):
            return
        try:
            path.unlink()
        except OSError as exc:
            _log.warning("Could not delete replay %s: %s", path.name, exc)
            self._error("Delete failed", str(exc))
            return
        _log.info("Deleted replay %s", path.name)
        self.refresh_downloads()

    def _play(self, path: Path) -> None:
        if self._playing:
            return
        _log.info("Play requested: %s", path.name)
        if self._game_running or launch.is_game_running():
            _log.info("Play refused: the game is already running")
            self._info(
                "Game running", "Age of Empires IV is already running. Close it first."
            )
            return
        # A replay whose mod content isn't installed cannot be played at all, so say
        # so before the install/Steam/sign-in steps rather than after them.
        # service.watch_replay refuses it too — that is the authoritative gate and
        # the one the CLI goes through; this exists so a refusal reads as a refusal
        # instead of arriving as a red "Playback failed" modal.
        absent: list[replaymods.ModRequirement] = []
        try:
            absent = replaymods.missing_for(self.cfg, path)
        except Exception:  # noqa: BLE001 - watch_replay checks again, authoritatively
            _log.warning("Mod check before Play failed", exc_info=True)
        if absent:
            _log.info("Play refused: %d required mod(s) are not installed", len(absent))
            # Name them from what is already known locally — free, so the dialog
            # can open at once. Only a guid nobody has seen is worth a request,
            # and that one goes off the UI thread.
            names: dict[str, modnames.ModName] = {}
            with contextlib.suppress(Exception):
                names = modnames.lookup(
                    [req.guid for req in absent], [], allow_network=False
                )
            if modnames.all_named(absent, names):
                self._report_missing_mods(absent, names)
            else:
                self._resolve_missing_mod_names(path, absent, names)
            return
        # Make sure we know where the game is installed (auto-detect, else ask).
        if not self._ensure_game_install():
            _log.info("Play stopped: the game install was not found or chosen")
            return
        # Steam must be open and signed in to launch the game (for any build) —
        # check this before the connect dialog, otherwise (e.g. game not found)
        # we'd wrongly jump straight to the account-connect dialog.
        try:
            launch.ensure_steam_running(self.cfg)
        except Exception as exc:  # noqa: BLE001 - surface "open Steam" as a warning
            _log.info("Play stopped: Steam is not ready (%s)", exc)
            self._info("Steam not running", str(exc))
            return
        update_first = False
        try:
            update_first = service.should_update_first(self.cfg, path)
        except Exception:  # noqa: BLE001 - only decides whether to warn first
            _log.warning("Could not tell whether a game update is waiting", exc_info=True)
        if update_first and self._stop_for_update(
            "Steam has an update for Age of Empires IV waiting and installs it before "
            "the game opens, so this replay may not play correctly.\n\n"
            "Update the game in Steam first, then try again.",
            "Play anyway",
        ):
            return
        # An old build installs the persistent Steam wrapper, which needs a one-time
        # Steam restart. Warn the user (the account picker may appear) before it runs.
        restart_warn = False
        setup_problem = None
        too_long = None
        try:
            if not service._is_current_build(self.cfg, path):
                too_long = launch.path_length_problem(self.cfg)
                setup_problem = launch.wrapper_setup_problem(self.cfg)
                restart_warn = (
                    setup_problem is None and launch.wrapper_restart_pending(self.cfg)
                )
        except Exception:  # noqa: BLE001 - only decides whether to warn first
            _log.warning("Could not tell whether Steam needs a restart", exc_info=True)
        # Said before anything is downloaded or Steam is restarted.
        if too_long:
            _log.info("Play stopped: the launcher's folder path is too long")
            self._info("Folder path too long", too_long)
            return
        if setup_problem:
            # Said before the restart notice: the setup would be refused anyway.
            _log.info("Play stopped: the Steam wrapper can't be set up here")
            self._info("Can't set up replays", setup_problem)
            return
        if restart_warn:
            if not self._confirm(
                "Steam will restart once",
                "To set up the replay connection, we'll restart Steam once. "
                "If the account picker appears, please select your account manually to "
                "continue.",
                ok="Continue", cancel="Cancel",
            ):
                _log.info("Play cancelled at the Steam restart notice")
                return
            _log.info("Steam restart accepted for the wrapper setup")
            # Do the one-time restart NOW — before the download/sign-in — off the UI
            # thread, then continue to the (possibly needed) sign-in and play.
            self._setup_wrapper_then_play(path)
            return
        self._continue_play(path)

    def _stop_for_update(self, message: str, go_on: str) -> bool:
        """Say that a game update is waiting. False if the user goes on without it,
        which is then not asked again."""
        if self._ignore_update:
            return False
        _log.info("Steam has a game update waiting")
        if self._modal(
            "Game update waiting", message, buttons=[(go_on, "go on"), ("OK", None)]
        ) is None:
            return True
        _log.info("Going on without the game update")
        self._ignore_update = True
        return False

    def _report_missing_mods(
        self, absent: list, names: dict[str, modnames.ModName]
    ) -> None:
        """Refuse the playback, naming the mods wherever a title is known."""

        # The names are listed once, as the links themselves, between the lead
        # sentence and the rest — so nothing is written twice and the thing the
        # reader wants to open is the thing they see. A name with no page stays
        # on the same line, just not clickable.
        self._modal(
            "Mod required",
            "This replay was recorded with mod content that is not installed:",
            buttons=[("Close", True)],
            links=modnames.describe_entries(absent, names),
            tail=modnames.subscribe_hint(absent, names),
        )

    def _resolve_missing_mod_names(
        self, path: Path, absent: list, names: dict[str, modnames.ModName]
    ) -> None:
        """Ask the match API for the titles nothing local knew, then report.

        The refusal itself is already settled — this waits only for a label, so
        the replay controls lock for the moment it takes and the requests run on
        a worker. The UI thread never makes a network call, and a lookup that
        fails or times out simply reports the identifiers.
        """

        self._set_playing(True)
        self.status.configure(text="Identifying the missing mod…")

        def worker() -> None:
            found = dict(names)
            with contextlib.suppress(Exception):  # modnames.lookup logs its own failures
                found.update(
                    modnames.lookup(
                        [req.guid for req in absent],
                        replaymods.player_steam_ids(path),
                        match_id=self._replay_game_id(Path(path)),
                    )
                )
            self.after(0, lambda: self._missing_mod_names_ready(absent, found))

        threading.Thread(target=worker, daemon=True).start()

    def _missing_mod_names_ready(
        self, absent: list, names: dict[str, modnames.ModName]
    ) -> None:
        self._set_playing(False)
        self.status.configure(text="")
        self._report_missing_mods(absent, names)

    def _continue_play(self, path: Path) -> None:
        # Connect a Steam account only when it's actually needed: an old build has
        # to be downloaded, but a replay on the installed build plays without it.
        if self._needs_steam_connection(path):
            self._prompt_steam_login(
                on_success=lambda: self._start_play(path, just_connected=True)
            )
            return
        self._start_play(path)

    def _setup_wrapper_then_play(self, path: Path) -> None:
        """Install the Steam wrapper (the one-time restart) up front, off the UI
        thread, then continue. Runs right after the user confirms — before any
        download or Steam sign-in — so the restart isn't deferred to the end."""
        self._set_playing(True)  # block replay actions while Steam restarts
        for btn in self._play_buttons:
            btn.configure(state="disabled")
        # A Steam restart takes tens of seconds with nothing to measure; the
        # marker is what tells the user it is still going.
        self.status.configure(text="Setting up Steam for replays")
        self._start_notice_spin()

        def worker() -> None:
            err = None
            try:
                launch.ensure_steam_wrapper(self.cfg)
            except Exception as exc:  # noqa: BLE001 - surface a restart failure
                _log.warning("Steam wrapper setup failed", exc_info=True)
                err = str(exc)
            self.after(0, lambda: self._wrapper_setup_done(path, err))

        threading.Thread(target=worker, daemon=True).start()

    def _wrapper_setup_done(self, path: Path, err: str | None) -> None:
        # Stop the marker now rather than on its next tick: _continue_play may
        # open the sign-in dialog, and a dot must not keep moving behind it.
        self._stop_notice_spin()
        self._set_playing(False)  # _continue_play / _start_play re-acquires it
        for btn in self._play_buttons:
            btn.configure(state="normal")
        self.notify.configure(text="")
        if err:
            self.status.configure(text="Ready.")
            self._info("Steam isn't ready yet", err)
            return
        self._continue_play(path)

    def _game_exe_at(self, path: Path) -> bool:
        with contextlib.suppress(Exception):
            launch.find_executable(path)
            return True
        return False

    def _ensure_game_install(self) -> bool:
        """Auto-detected install missing? Let the user pick it (saved to config)."""
        if self._game_exe_at(self.cfg.steam_install):
            return True
        _log.info("Game install not found at %s; asking the user", self.cfg.steam_install)
        self._info(
            "Find Age of Empires IV",
            "Couldn't locate your Age of Empires IV install automatically.\n\n"
            "Please select the game's install folder — the one that contains "
            "RelicCardinal.exe (e.g. ...\\steamapps\\common\\Age of Empires IV).",
        )
        picked = filedialog.askdirectory(title="Select the Age of Empires IV install folder")
        if not picked:
            self._info(
                "Game not found", "The Age of Empires IV install folder is required to play."
            )
            return False
        if not self._game_exe_at(Path(picked)):
            _log.info("Picked folder has no RelicCardinal.exe: %s", picked)
            self._info(
                "Wrong folder",
                "That folder doesn't contain the game (RelicCardinal.exe). Try again.",
            )
            return False
        config.set_path_overrides(self.cfg.project_root, {"steam_install": picked})
        self.cfg = config.load()
        return True

    def _needs_steam_connection(self, path: Path) -> bool:
        if self.cfg.steam_username:  # already connected -> downloads are silent
            return False
        try:
            replay_version = replay.read_version(path)
            installed = launch.installed_game_version(self.cfg)
            if replay_version is not None and replay_version == installed:
                return False  # current build -> no download -> no connection needed
        except Exception:  # noqa: BLE001 - can't tell: fall through to the next check
            _log.info("Could not compare the replay with the installed version", exc_info=True)
        # A build the user has saved locally plays with no download, so it needs no
        # Steam connection (offline / cached playback).
        try:
            if service.replay_build_is_saved_locally(self.cfg, path):
                return False
        except Exception:  # noqa: BLE001 - can't tell: ask for a connection to be safe
            _log.info("Could not check for a locally saved build", exc_info=True)
        _log.info("Play needs a Steam connection (an older build will be downloaded)")
        return True  # old / unknown build -> will download -> needs a connection

    def _start_play(self, path: Path, just_connected: bool = False) -> None:
        self._set_playing(True)
        self._cancel_event = threading.Event()
        for btn in self._play_buttons:
            btn.configure(state="disabled")
        self._playing_name = path.name
        self.status.configure(text=f"Playing: {path.name}")
        warning = self.notify
        # Show the first phase straight away, from the UI thread, so the line and
        # its marker are moving before the worker has even started.
        first = progress.PHASES["check"]
        self._play_progress(
            warning,
            progress.Event(
                first.key,
                "Signed in to Steam — checking the replay" if just_connected else first.label,
            ),
        )

        def report(event: progress.Event | None) -> None:
            # Worker thread: hand the event to Tk. Throttling already happened in
            # progress.Reporter, so this cannot flood the event loop.
            self.after(0, lambda e=event: self._play_progress(warning, e))

        def worker() -> None:
            error = None
            built = None
            built_size = 0
            cancelled = False
            auth_failed = False
            began = time.monotonic()
            try:
                built = service.watch_replay(
                    self.cfg, path, report=report, cancel=self._cancel_event,
                    before_launch=lambda: self._pause_notice_before_launch(path),
                )
                _log.info("Playback of %s finished after %.0f s (%s)", path.name,
                          time.monotonic() - began,
                          f"reconstructed build {built}" if built else "installed build")
                if built:  # for the question whether to keep it
                    with contextlib.suppress(OSError):
                        built_size = buildcache.delta_size(
                            buildcache.build_dir(self.cfg, built))
            except service.DownloadCancelled:
                cancelled = True  # user cancelled — not a failure, no error modal
                _log.info("Playback of %s cancelled after %.0f s", path.name,
                          time.monotonic() - began)
            except service.SteamAuthError:
                auth_failed = True  # saved login expired — clear it and reconnect
                _log.warning("Playback of %s stopped: the saved Steam login is no longer valid",
                             path.name)
            except Exception as exc:  # noqa: BLE001 - report launch/build failures
                # The modal shows the message; the log keeps the whole story.
                _log.error("Playback of %s failed after %.0f s", path.name,
                           time.monotonic() - began, exc_info=True)
                error = str(exc)
            self.after(
                0,
                lambda: self._play_finished(
                    error, warning, built, cancelled, auth_failed, path, built_size
                ),
            )

        threading.Thread(target=worker, daemon=True).start()

    @staticmethod
    def _pause_notice_text(pauses: list[replaychat.Pause]) -> str:
        def how_long(seconds: float) -> str:
            minutes, rest = divmod(round(seconds), 60)
            if not minutes:
                return f"{rest} s"
            return f"{minutes} min {rest} s" if rest else f"{minutes} min"

        times = "\n".join(f"•  {pause.clock}, for {how_long(pause.seconds)}" for pause in pauses)
        when = "the time below" if len(pauses) == 1 else "the times below"
        return (
            f"This match was paused, so the replay may look frozen at {when}. "
            f"Just wait.\n\n{times}"
        )

    def _pause_notice_before_launch(self, path: Path) -> None:
        """Worker thread, everything ready, the game not started yet: if the
        match was paused, say where, and start once the viewer has read it.
        "Don't show again" holds until the launcher is closed."""
        if self._pause_notice_hidden:
            return
        try:
            pauses = replaychat.read_pauses(path)
        except Exception as exc:  # noqa: BLE001 - a notice that can't be worked out is skipped
            _log.info("Pause check skipped: %s: %s", type(exc).__name__, exc)
            return
        if not pauses:
            return
        _log.info("Match was paused %d time(s); showing the notice", len(pauses))
        answered = threading.Event()

        def ask() -> None:
            try:
                choice = self._modal(
                    "Paused match", self._pause_notice_text(pauses),
                    buttons=[("Don't show again", "hide"), ("OK", "ok")],
                )
                if choice == "hide":
                    self._pause_notice_hidden = True
                    _log.info("Pause notice hidden for this session")
            finally:
                answered.set()  # either way the replay starts

        self.after(0, ask)
        answered.wait()

    def _show_cancel(self, show: bool) -> None:
        """Show the tiny ✕ cancel box next to the progress (only while downloading)."""
        if not hasattr(self, "_cancel_button"):
            return
        self._cancel_visible = show
        if show:
            self._cancel_button.configure(state="normal")
            self._place_cancel_button()
        else:
            self._cancel_button.place_forget()
        self._render_toolbar_notice()

    def _cancel_download(self) -> None:
        _log.info("Cancel pressed")
        if self._cancel_event is not None:
            self._cancel_event.set()
        self._cancel_button.configure(state="disabled")  # stays a tiny ✕, just greyed
        # Not "download": the ✕ is offered from the first scan of the install,
        # well before anything is fetched.
        self.notify.configure(text="Cancelling", text_color=GREEN)

    def _play_progress(
        self, warning: ctk.CTkLabel, event: progress.Event | None
    ) -> None:
        """Draw one progress event from the playback worker.

        ``None`` means no phase is running any more — the game has started, or
        the run is over — and the line goes back to the plain status.
        """
        if event is None:
            self._stop_notice_spin()
            self._show_cancel(False)
            warning.configure(text="")
            if self._playing and self._playing_name:
                # The game is up. Say what is playing instead of leaving the bar
                # blank: it is also the only explanation for why Play is locked.
                self.status.configure(text=f"Playing: {self._playing_name}")
            return
        # A cancel already asked for keeps the ✕ greyed and its wording: the
        # worker may still be finishing the phase it was in.
        if self._cancel_event is not None and self._cancel_event.is_set():
            return
        # The ✕ only where the worker really checks the cancel event.
        self._show_cancel(event.cancellable)
        # green while work runs; red when the line asks the user to do something
        # (the same red as the "game is open" notice); removed when done
        warning.configure(text=event.text(), text_color=LOSS if event.alert else GREEN)
        if event.animated:
            self._start_notice_spin()
        else:
            self._stop_notice_spin()  # an outcome, not work still going on

    @staticmethod
    def _fmt_size(num: float) -> str:
        for unit in ("B", "KB", "MB", "GB"):
            if num < 1024:
                return f"{num:.0f} {unit}" if unit == "B" else f"{num:.1f} {unit}"
            num /= 1024
        return f"{num:.1f} TB"

    def _build_saved_tab(self, parent: ctk.CTkFrame) -> None:
        shell = ctk.CTkFrame(parent, **theme.panel_style(strong=True))
        shell.pack(fill="both", expand=True, padx=24, pady=(8, 9))
        self._texture_frame(shell)
        self.saved_section_bar = self._section_bar(shell, "file", "Saved builds")
        container = ctk.CTkFrame(shell, fg_color="transparent")
        container.pack(fill="both", expand=True, padx=14, pady=(0, 9))
        self._texture_frame(container)
        self.saved_total = ctk.CTkLabel(
            container, text="", text_color=GOLD_BRIGHT, font=self.font_meta
        )
        # Danger zone (packed first at the bottom so the list fills the space above it):
        # bulk deletes for reclaiming disk once old replays are gone from the server.
        # A top-only ornament avoids the old boxed bottom edge colliding with
        # the main splitter line. Its centred diamond shares the split grip's
        # horizontal axis, visually tying the two controls together.
        danger = ctk.CTkFrame(
            container,
            fg_color=CARD,
            corner_radius=0,
            border_width=0,
        )
        danger.pack(side="bottom", fill="x", pady=(14, 0))
        self._texture_frame(danger, "theme/surface-card.png")
        theme.OrnateRule(
            danger,
            bg=CARD,
            color=GOLD_DARK,
            highlight=GOLD_BRIGHT,
            height=16,
            center=True,
        ).pack(fill="x")
        danger_content = ctk.CTkFrame(
            danger, fg_color="transparent", corner_radius=0
        )
        danger_content.pack(fill="x")
        ctk.CTkLabel(
            danger_content,
            text="",
            image=self._asset_image("theme/icon-warning-danger.png", (24, 24)),
            width=30,
            height=34,
            fg_color="transparent",
        ).pack(side="left", padx=(10, 0), pady=7)
        ctk.CTkLabel(
            danger_content,
            text="DANGER ZONE",
            text_color=LOSS,
            font=self.font_bold,
        ).pack(side="left", padx=(4, 12), pady=10)
        self._reset_btn = ctk.CTkButton(
            danger_content, text="Factory reset", height=36, font=self.font_bold,
            command=self._factory_reset,
            **theme.button_style("danger"),
        )
        self._reset_btn.pack(side="right", padx=10, pady=8)
        self.saved_list = ctk.CTkScrollableFrame(
            container,
            fg_color=PANEL,
            corner_radius=0,
            scrollbar_button_color=GOLD_DARK,
            scrollbar_button_hover_color=GOLD,
        )
        self.saved_list.pack(fill="both", expand=True)
        self._texture_scrollable(self.saved_list)
        self.saved_list.bind(
            "<Configure>",
            lambda _event: self.after_idle(self._draw_saved_empty_message),
            add="+",
        )
        self._saved_build_count = 0
        self._set_scrollbar_visible(self.saved_list, False)
        theme.add_corner_ornaments(shell, bg=theme.PANEL_ALT)
        # Mask only the straight lower border of the Saved Builds shell. The
        # corner ornaments remain intact, while the shared splitter below is the
        # sole horizontal rule under Danger Zone.
        self.saved_bottom_border_mask = tk.Frame(
            shell,
            height=3,
            bg=theme.PANEL_ALT,
            bd=0,
            highlightthickness=0,
        )
        self.saved_bottom_border_mask.place(
            x=34,
            rely=1,
            y=0,
            relwidth=1,
            width=-68,
            anchor="sw",
        )
        self.saved_bottom_border_mask.lift()

    def _refresh_saved_builds(self) -> None:
        if not hasattr(self, "saved_list"):
            return
        self._clear_surface_children(self.saved_list)
        texture_canvas = getattr(self.saved_list, "_surface_texture_label", None)
        if texture_canvas is not None:
            texture_canvas.delete("saved_empty_message")
        saved = buildcache.load_saved(self.cfg) or set()
        self._saved_build_count = len(saved)
        if not saved:
            self.saved_total.configure(text="")
            self.saved_total.pack_forget()
            self._set_scrollbar_visible(self.saved_list, False)
            self.after_idle(self._draw_saved_empty_message)
            return
        if not self.saved_total.winfo_manager():
            # CTkScrollableFrame.pack() manages its outer container; the public
            # object is the inner scrolling frame and is therefore not itself a
            # valid Tk ``before`` sibling.
            saved_list_container = getattr(
                self.saved_list, "_parent_frame", self.saved_list
            )
            self.saved_total.pack(
                anchor="w", pady=(0, 8), before=saved_list_container
            )
        self._set_scrollbar_visible(
            self.saved_list,
            len(saved) > (4 if self._compact_layout else 7),
        )
        self._saved_size_labels = {}
        for build_id in sorted(saved, reverse=True):
            row = ctk.CTkFrame(
                self.saved_list,
                fg_color=CARD,
                corner_radius=3,
                border_width=1,
                border_color=theme.CARD_BORDER,
            )
            self._texture_frame(row, "theme/surface-card.png")
            row.pack(fill="x", padx=6, pady=3)
            ctk.CTkButton(
                row, text="Remove", width=90, height=34, font=self.font_bold,
                command=lambda b=build_id: self._delete_saved_build(b),
                **theme.button_style("danger"),
            ).pack(side="right", padx=10, pady=8)
            info = ctk.CTkFrame(row, fg_color="transparent")
            info.pack(side="left", fill="x", expand=True, padx=12, pady=8)
            ctk.CTkLabel(
                info, text=build_id, text_color=TEXT, font=self.font_bold
            ).pack(side="left")
            size_label = ctk.CTkLabel(
                info, text="    calculating size…", text_color=MUTED, font=self.font_meta
            )
            size_label.pack(side="left", padx=(8, 0))
            self._saved_size_labels[build_id] = size_label
        self.saved_total.configure(text=f"{len(saved)} saved build(s) · calculating…")

        # Sizing rglob-stats ~14k files per build; do it off the UI thread so the
        # tab opens instantly even on a slow disk.
        ids = list(saved)

        def worker() -> None:
            sizes = {bid: (buildcache.delta_size(buildcache.build_dir(self.cfg, bid))
                           if buildcache.build_dir(self.cfg, bid).is_dir() else None)
                     for bid in ids}
            self.after(0, lambda: self._apply_saved_sizes(sizes))

        threading.Thread(target=worker, daemon=True).start()

    def _draw_saved_empty_message(self) -> None:
        """Paint the empty-state copy on the texture with no opaque label box."""

        if getattr(self, "_saved_build_count", 0):
            return
        canvas = getattr(self.saved_list, "_surface_texture_label", None)
        if canvas is None or not canvas.winfo_exists():
            return
        canvas.delete("saved_empty_message")
        canvas.create_text(
            24,
            24,
            text=(
                "No saved builds yet.\n\n"
                "After watching an old replay you'll be asked if you want to keep "
                "its build for instant replays."
            ),
            fill=MUTED,
            font=(theme.FONT_BODY, 16),
            justify="left",
            anchor="nw",
            width=max(240, self.saved_list.winfo_width() - 80),
            tags="saved_empty_message",
        )

    def _apply_saved_sizes(self, sizes: dict) -> None:
        labels = getattr(self, "_saved_size_labels", {})
        total = 0
        for build_id, size in sizes.items():
            label = labels.get(build_id)
            if label is None or not label.winfo_exists():
                continue
            if size is None:
                label.configure(text="    not built — rebuilt on next play")
            else:
                total += size
                label.configure(text=f"    {self._fmt_size(size)}")
        with contextlib.suppress(Exception):
            self.saved_total.configure(
                text=f"{len(sizes)} saved build(s) · {self._fmt_size(total)} on disk"
            )

    def _delete_saved_build(self, build_id: str) -> None:
        if self._playing:
            self._info(
                "Busy",
                "A replay is playing right now. Close it before removing a build —"
                " the one in use may be this build.",
            )
            return
        if not self._confirm(
            "Remove this saved build?",
            f"Remove the saved {build_id} build?\n\n"
            "Replays from this build will start slower next time (it gets rebuilt), "
            "but it won't need to be downloaded again.",
            ok="Remove", danger=True,
        ):
            return
        try:
            buildcache.delete_build(self.cfg, build_id)
        except Exception:  # noqa: BLE001 - the list below shows what is still there
            _log.warning("Removing saved build %s failed", build_id, exc_info=True)
        self._refresh_saved_builds()
        self._empty_trash()

    def _empty_trash(self) -> None:
        """Delete discarded builds off the UI thread; closing waits for the rest."""
        threading.Thread(
            target=buildcache.empty_trash, args=(self.cfg,), daemon=True
        ).start()

    def _delete_all_replays(self) -> None:
        if self._downloading or self._playing:
            self._info("Busy", "Finish the current download or replay first.")
            return
        folder = self.cfg.downloads_dir
        recs = list(folder.glob("*.rec")) if folder.is_dir() else []
        if not recs:
            self._info("No replays", "There are no downloaded replays to delete.")
            return
        n = len(recs)
        if not self._confirm(
            "Delete all replays?",
            f"Permanently delete all {n} downloaded replay{'s' if n != 1 else ''}?\n\n"
            "This can't be undone. Builds and your Steam sign-in are kept — only the "
            "replay files are removed.",
            ok="Delete all", danger=True,
        ):
            return
        try:
            service.delete_all_replays(self.cfg)
        except Exception:  # noqa: BLE001 - the list below shows what is still there
            _log.warning("Deleting all replays failed", exc_info=True)
        self.refresh_downloads()

    def _factory_reset(self) -> None:
        if self._downloading or self._playing or self._searching or self._pg_searching:
            self._info(
                "Busy", "Finish the current download, search or replay before resetting."
            )
            return
        if not self._confirm(
            "Factory reset",
            "This permanently erases EVERYTHING and returns the app to its first-run "
            "state:\n\n"
            "•  All saved & cached builds (the entire build store)\n"
            "•  All downloaded replays\n"
            "•  Your Steam sign-in\n"
            "•  All downloaded tool files\n\n"
            "This cannot be undone — every build must be re-downloaded and you'll need "
            "to sign in to Steam again.",
            ok="Reset everything", danger=True,
        ):
            return
        # Deleting the store can take a while (tens of GB) -> off the UI thread.
        self._reset_btn.configure(state="disabled", text="Resetting…")
        threading.Thread(target=self._factory_reset_worker, daemon=True).start()

    def _factory_reset_worker(self) -> None:
        error = None
        try:
            service.factory_reset(self.cfg)
        except Exception as exc:  # noqa: BLE001 - report instead of crashing the UI
            _log.error("Factory reset failed", exc_info=True)
            error = str(exc)
        self.after(0, lambda: self._factory_reset_done(error))

    def _factory_reset_done(self, error: str | None) -> None:
        if error:
            with contextlib.suppress(Exception):
                self._reset_btn.configure(state="normal", text="⚠  Factory reset")
            self._info_cache.clear()  # its replays are gone; don't rewrite stale entries
            with contextlib.suppress(Exception):
                self.refresh_downloads()
                self._refresh_saved_builds()
            self._info("Factory reset", f"Some files could not be removed:\n{error}")
            return
        # Success -> relaunch so the app comes back up in a clean first-run state
        # (Steam sign-in prompt, empty lists) instead of asking the user to restart.
        with contextlib.suppress(Exception):
            self._reset_btn.configure(text="Restarting…")
        self.after(400, self._restart_app)

    def _restart_app(self) -> None:
        """Launch a fresh instance with the exact original command (dev ``-m`` run or
        the packaged exe), inheriting the current environment (e.g. AOE4REPLAY_ROOT),
        then close this window so only the clean instance remains."""
        args = list(getattr(sys, "orig_argv", None) or [sys.executable, *sys.argv])
        self._cancel_window_resize()
        self._ui_guard.stop()
        _release_single_instance()  # drop the mutex first so the new instance isn't blocked
        try:
            subprocess.Popen(args)
            _log.info("Restarting the app after the factory reset")
        except Exception:  # noqa: BLE001 - this window still closes; the user reopens it
            _log.error("Could not start a new instance after the factory reset",
                       exc_info=True)
        with contextlib.suppress(Exception):
            self.destroy()

    def _on_close(self) -> None:
        """Close the window; during a replay the process stays until it is over."""
        if self._closed_hidden:
            return
        if ModeMenuButton.menu_is_open:
            # The menu's loop does not end with the window: it would stay on screen,
            # and the process with it. Close it first and leave from the main loop.
            ctypes.windll.user32.EndMenu()
            self.after(10, self._on_close)
            return
        if self._playing and launch.play_session.must_finish():
            self._close_hidden()
            return
        self._exit_panel()

    def _close_hidden(self) -> None:
        """Hide the window. ``_play_finished`` exits once the game has closed and the
        mods moved aside for the replay are back."""
        _log.info("Window closed during a replay; exiting when the game has closed")
        self._closed_hidden = True
        self._cancel_window_resize()
        self._hide_roster_tip()
        self._close_chat_window()
        for child in list(self.winfo_children()):
            if isinstance(child, theme.Dialog):
                child.destroy()
        self.withdraw()
        _listen_for_show(lambda shown: self.after(0, self._show_again, shown))

    def _show_again(self, shown: Callable[[], None]) -> None:
        _log.info("Window shown again")
        self._closed_hidden = False
        self.deiconify()
        self.lift()
        self.focus_force()
        shown()  # only now: unanswered, the new process opens a window itself

    def _exit_panel(self) -> None:
        _log.info("Window closing%s", " during a replay or download" if self._playing else "")
        self._ui_guard.stop()
        self._cancel_window_resize()
        self._hide_roster_tip()  # and its pointer check
        if self._notice_spin_job is not None:  # and the progress marker's timer
            with contextlib.suppress(Exception):
                self.after_cancel(self._notice_spin_job)
            self._notice_spin_job = None
        if self._game_watcher is not None:  # wake the registry-watch thread so it exits
            with contextlib.suppress(Exception):
                self._game_watcher.stop()
        # Cancel an in-flight download so DepotDownloader is killed rather than
        # orphaned (it would otherwise keep running after the window closes).
        # Give the watchdog a moment to act before we exit.
        if self._playing and self._cancel_event is not None:
            self._cancel_event.set()
            time.sleep(0.4)
        # Don't clean while a play/reconstruction is active — its build dir is in
        # use (and a game may be running); startup cleanup catches it next time.
        if not self._playing:
            self.guess.close()
            try:
                buildcache.cleanup(self.cfg)
            except Exception:  # noqa: BLE001 - startup cleanup tries again
                _log.warning("Build cache cleanup on close failed", exc_info=True)
        self.destroy()
        # Deleting the files takes seconds. The window is gone by now, and the
        # launcher can already be opened again.
        _release_single_instance()
        buildcache.empty_trash(self.cfg)

    def _play_finished(
        self,
        error: str | None,
        warning: ctk.CTkLabel,
        built_build_id: str | None = None,
        cancelled: bool = False,
        auth_failed: bool = False,
        path: Path | None = None,
        built_size: int = 0,
    ) -> None:
        self._set_playing(False)
        self.guess.playback_finished()
        self._playing_name = ""
        self._cancel_event = None
        if self._closed_hidden:  # nobody is looking: no dialogs, just leave
            _log.info("The replay is over; exiting now")
            self._exit_panel()
            return
        self._stop_notice_spin()
        self._show_cancel(False)
        for btn in self._play_buttons:
            btn.configure(state="normal")
        warning.configure(text="")  # remove any download progress message
        if cancelled:
            self.status.configure(text="Cancelled.")
            return
        if auth_failed:
            # The saved Steam login expired/was rejected. Clear it and open the
            # connect dialog straight away (instead of a "press Play again" notice),
            # then retry the same replay automatically once reconnected.
            try:
                config.set_steam_username(self.cfg.project_root, "")
                self.cfg = config.load()
            except Exception:  # noqa: BLE001 - the reconnect dialog still opens
                _log.warning("Could not clear the expired Steam login", exc_info=True)
            self.status.configure(text="Steam login expired — reconnect to continue.")
            if path is not None:
                self._prompt_steam_login(
                    on_success=lambda: self._start_play(path, just_connected=True)
                )
            return
        if error:
            self.status.configure(text="Playback failed.")
            self._error("Playback failed", error)
            return
        self.status.configure(text="Ready.")
        if built_build_id:
            self._maybe_offer_keep(built_build_id, built_size)

    def _maybe_offer_keep(self, build_id: str, size: int) -> None:
        """Offer to keep a reconstructed build for instant future opens — at most
        once per build per session, and never if it is already saved."""
        if build_id in self._keep_asked:
            return
        with contextlib.suppress(Exception):
            if buildcache.is_saved(self.cfg, build_id):
                return
        self._keep_asked.add(build_id)  # asked once this session, whatever the answer
        disk = f"about {self._fmt_size(size)} of" if size else "more"
        keep = self._confirm(
            "Keep this build for faster replays?",
            f"Save the {build_id} build?\n\n"
            f"Saving it uses {disk} disk space, but replays from this build will open "
            "instantly next time — no rebuilding.",
            ok="Save", cancel="Not now",
        )
        _log.info("Keep build %s offered (%d bytes): %s", build_id, size,
                  "saved" if keep else "not now")
        if not keep:
            return
        try:
            buildcache.mark_saved(self.cfg, build_id)
            self.status.configure(text=f"Saved {build_id} for instant replays.")
            self._refresh_saved_builds()
        except Exception:  # noqa: BLE001
            _log.warning("Saving build %s failed", build_id, exc_info=True)

    # ---- auto-update (Velopack) ------------------------------------------

    def _check_for_updates(self) -> None:
        """Background check for a newer release; offer to install if found.

        Silent no-op when not running as a Velopack install (dev/source run,
        the legacy build, or offline) — UpdateManager raises in those cases.
        """
        try:
            import velopack

            mgr = velopack.UpdateManager(velopack.GithubSource(INFO_GITHUB_URL, None, False))
            info = mgr.check_for_updates()
        except ImportError:
            _log.info("Update check skipped: not a packaged install")
            return
        except Exception as exc:  # noqa: BLE001 - an update check must never break startup
            # Also what a source run or the legacy build raises; not necessarily a fault.
            _log.info("Update check skipped or failed: %s: %s", type(exc).__name__, exc)
            return
        if not info:
            _log.info("Update check: this is the latest version (%s)", __version__)
            return
        self.after(0, lambda: self._offer_update(mgr, info))

    def _offer_update(self, mgr, info) -> None:
        version = ""
        with contextlib.suppress(Exception):
            version = str(info.target_full_release.version)
        label = f" ({version})" if version else ""
        _log.info("Update available: %s (running %s)", version or "?", __version__)
        if not self._confirm(
            "Update available",
            f"A new version{label} of AoE4 Replay Launcher is available.\n\n"
            "Your downloaded builds, saved builds and settings are kept — only the "
            "app itself is updated. Update now?",
            ok="Update", cancel="Later",
        ):
            _log.info("Update postponed by the user")
            return
        _log.info("Update accepted; downloading")
        threading.Thread(target=lambda: self._run_update(mgr, info), daemon=True).start()

    def _run_update(self, mgr, info) -> None:
        def progress(pct: int) -> None:
            self.after(
                0,
                lambda p=pct: self.status.configure(text=f"Downloading update… {int(p)}%"),
            )

        try:
            self.after(0, lambda: self.status.configure(text="Downloading update…"))
            mgr.download_updates(info, progress)
            self.after(0, lambda: self.status.configure(text="Installing update…"))
            _log.info("Update downloaded; installing and restarting")
            mgr.apply_updates_and_restart(info)  # exits and relaunches the new version
        except Exception as exc:  # noqa: BLE001
            _log.error("Update failed", exc_info=True)
            self.after(0, lambda e=exc: self._error(
                "Update failed",
                f"The update could not be applied:\n{e}\n\nYou can still download the "
                "latest version manually from the Releases page.",
            ))


_single_instance_handle = None  # kept alive for the process lifetime
_INSTANCE_NAME = "AoE4ReplayLauncher_SingleInstance"


def _events():
    """kernel32 with the event functions declared."""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.CreateEventW.restype = kernel32.OpenEventW.restype = ctypes.c_void_p
    kernel32.OpenEventW.argtypes = (ctypes.c_uint, ctypes.c_int, ctypes.c_wchar_p)
    kernel32.CreateEventW.argtypes = (
        ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_wchar_p)
    for name in ("SetEvent", "CloseHandle"):
        getattr(kernel32, name).argtypes = (ctypes.c_void_p,)
    kernel32.WaitForSingleObject.argtypes = (ctypes.c_void_p, ctypes.c_uint)
    return kernel32


def _listen_for_show(show: Callable[[Callable[[], None]], None]) -> None:
    """Call ``show`` when the launcher is started again (see :func:`_show_hidden`)."""
    kernel32 = _events()
    asked = kernel32.CreateEventW(None, 0, 0, _INSTANCE_NAME + "_Show")
    shown = kernel32.CreateEventW(None, 0, 0, _INSTANCE_NAME + "_Shown")

    def wait() -> None:
        kernel32.WaitForSingleObject(asked, 0xFFFF_FFFF)
        kernel32.CloseHandle(asked)
        with contextlib.suppress(RuntimeError, tk.TclError):  # exiting just now
            show(lambda: (kernel32.SetEvent(shown), kernel32.CloseHandle(shown)))

    threading.Thread(target=wait, daemon=True).start()


def _show_hidden() -> bool:
    """Ask a launcher that was closed during a replay to show its window."""
    kernel32 = _events()
    asked = kernel32.OpenEventW(2, 0, _INSTANCE_NAME + "_Show")
    shown = kernel32.OpenEventW(0x100000, 0, _INSTANCE_NAME + "_Shown")
    if not asked or not shown:
        return False
    ctypes.windll.user32.AllowSetForegroundWindow(-1)
    kernel32.SetEvent(asked)
    answered = kernel32.WaitForSingleObject(shown, 3000) == 0
    kernel32.CloseHandle(asked)
    kernel32.CloseHandle(shown)
    return answered


def _acquire_single_instance(name: str | None = None) -> bool:
    """True if we hold the single-instance lock; False if another panel has it.

    Uses a named Windows mutex: the OS releases it automatically when the process
    exits (even on a crash), so a previous run can never leave a stale lock that
    blocks the next launch. Fails open (returns True) if the mutex can't be made,
    so a quirk never wrongly locks the user out.
    """
    global _single_instance_handle
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name or _INSTANCE_NAME)
        already = kernel32.GetLastError() == 183  # ERROR_ALREADY_EXISTS
    except Exception:  # noqa: BLE001 - never block startup on a lock check failure
        _log.warning("Single-instance check failed; opening anyway", exc_info=True)
        return True
    if not handle:
        _log.warning("Single-instance lock could not be created; opening anyway")
        return True
    if already:
        kernel32.CloseHandle(handle)
        return False
    _single_instance_handle = handle  # hold it open so the lock stays for our lifetime
    return True


def _release_single_instance() -> None:
    """Close our named-mutex handle so a relaunch (after a factory reset) can take the
    lock immediately instead of racing our still-exiting process and being told the
    app is 'already running'."""
    global _single_instance_handle
    if _single_instance_handle is None:
        return
    with contextlib.suppress(Exception):
        import ctypes

        ctypes.windll.kernel32.CloseHandle(_single_instance_handle)
    _single_instance_handle = None


def load_config(path: Path | None = None) -> Config | None:
    """The configuration, or None to leave. A file that cannot be read is the user's to
    decide on: it may name another drive for the build store, so the defaults are not
    taken without asking. One given by ``path`` has to be right."""
    try:
        return config.load(path)
    except config.ConfigError as exc:
        if path is not None:
            raise
        problem = exc
    answer = ctypes.windll.user32.MessageBoxW(
        0,
        f"Your settings file can't be read:\n\n{problem.path}\n{problem.reason}\n\n"
        "Yes: start with the default settings. You may have to sign in to Steam again. "
        "The file is kept under another name.\n\n"
        "No: close, so you can correct the file.",
        "AoE4 Replay Launcher",
        0x04 | 0x30,  # Yes / No, warning icon
    )
    if answer != 6:  # Yes
        _log.info("Closing: the settings file is left for the user to correct")
        return None
    try:
        config.set_aside(problem.path)
    except OSError as exc:
        _log.error("Could not set the settings file aside", exc_info=True)
        ctypes.windll.user32.MessageBoxW(
            0,
            f"The file could not be renamed:\n\n{exc.strerror or exc}\n\n"
            "Close the program that uses it and try again.",
            "AoE4 Replay Launcher",
            0x10,
        )
        return None
    return load_config()


def run(cfg: Config) -> None:
    if sys.version_info < (3, 12):
        import ctypes

        _log.error("Python %s is too old; 3.12 or newer is needed", sys.version.split()[0])
        ctypes.windll.user32.MessageBoxW(
            0,
            "AoE4 Replay Launcher needs Python 3.12 or newer.\n\n"
            f"You're running Python {sys.version_info.major}.{sys.version_info.minor}. "
            "Install Python 3.12+ from python.org, recreate the .venv, then run "
            "'pip install .' again (see README.md).",
            "AoE4 Replay Launcher",
            0x10,
        )
        return
    alone = _acquire_single_instance()
    if not alone:
        if _show_hidden():
            _log.info("The launcher was still waiting for a replay to end; showing it")
            return
        alone = _acquire_single_instance()  # it may have exited just now
    if not alone:
        import ctypes

        _log.info("Another panel is already open; this one closes")
        ctypes.windll.user32.MessageBoxW(
            0,
            "AoE4 Replay Launcher is already running.\n\n"
            "Check your taskbar for the open window.",
            "AoE4 Replay Launcher",
            0x40,  # information icon
        )
        return
    try:
        Panel(cfg).mainloop()
    except Exception:  # noqa: BLE001 - last resort so a startup failure isn't silent
        import ctypes
        import traceback

        _log.critical("The panel stopped with an error", exc_info=True)

        message = (
            "AoE4 Replay Launcher couldn't start.\n\n"
            f"{traceback.format_exc()}\n"
            "If this is a fresh install, run 'pip install .' in the project folder "
            "(see README.md)."
        )
        # native MessageBox works even if Tcl/Tk itself failed to initialise
        ctypes.windll.user32.MessageBoxW(0, message, "AoE4 Replay Launcher", 0x10)
        raise
