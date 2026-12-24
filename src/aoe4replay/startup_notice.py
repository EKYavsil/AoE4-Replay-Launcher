"""The start-up notice: a poster that points to one of the panel's tabs.

It opens shortly after the window does and comes back at every start until the
user turns it off. It stays away while the tab it points to is not in the panel.
"""

from __future__ import annotations

import contextlib
import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

import customtkinter as ctk

from . import ui_theme as theme
from .guess import TAB_NAME  # the tab the notice opens

if TYPE_CHECKING:
    from .panel import Panel

_log = logging.getLogger(__name__)
# The "Don't show again" choice.
SETTINGS_FILE = "guess-the-elo-notice.json"
POSTER = Path(__file__).with_name("assets") / "startup-notice.webp"
_POSTER_WIDTH = 760
# The window's own close button dismisses it, so there is no Close here.
_CHOICES = [("Don't show again", "hide"), ("Play now", True)]


def _settings_path(panel: Panel) -> Path:
    return panel.cfg.project_root / "data" / SETTINGS_FILE


def is_hidden(panel: Panel) -> bool:
    try:
        data = json.loads(_settings_path(panel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(data, dict) and data.get("hide_notice") is True


def hide(panel: Panel) -> None:
    path = _settings_path(panel)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"hide_notice": True}), encoding="utf-8")
    except OSError:
        _log.warning("Could not save the start-up notice choice", exc_info=True)


def poster_dialog(panel: Panel) -> object:
    """The poster with its two choices under it.

    Blocks until one is chosen and returns its value: True to open the tab,
    "hide" for good, None when the window is closed. Clicking the poster opens
    the tab. Without the poster file the same choices come as text.
    """
    from PIL import Image as PILImage

    try:
        with PILImage.open(POSTER) as source:
            poster = source.convert("RGB")
    except OSError:
        _log.warning("The start-up poster could not be read", exc_info=True)
        return panel._modal(
            TAB_NAME,
            "Watch a replay without names, then guess the player's Elo.\n\n"
            "The closer your guess, the more points you score.",
            buttons=_CHOICES,
        )

    win = theme.Dialog(panel)
    win.withdraw()
    win.title(TAB_NAME)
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
    for index, (label, value) in enumerate(_CHOICES):
        primary = index == len(_CHOICES) - 1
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
    x = _centre(
        win.winfo_reqwidth(), panel.winfo_rootx(), panel.winfo_width(), win.winfo_screenwidth()
    )
    y = _centre(
        win.winfo_reqheight(), panel.winfo_rooty(), panel.winfo_height(), win.winfo_screenheight()
    )
    win.geometry(f"+{x}+{y}")
    win.deiconify()
    win.grab_set()
    win.lift(panel)
    win.focus_force()
    win.wait_window()
    return result["value"]


def _centre(size: int, window_start: int, window_size: int, screen_size: int) -> int:
    """Where a box of ``size`` starts so it sits over the window's middle.

    On an axis where the box is larger than the window, it is centred on the
    screen instead; either way it stays on the screen.
    """
    if size <= window_size:
        start = window_start + (window_size - size) // 2
    else:
        start = (screen_size - size) // 2
    return max(0, min(start, screen_size - size))


def show(panel: Panel) -> None:
    """Offer the tab once the window is up, until the user turns the notice off."""
    if TAB_NAME not in panel._tab_active_images or is_hidden(panel):
        return
    choice = poster_dialog(panel)
    _log.info(
        "Start-up notice: %s", {True: "opened", "hide": "hidden for good"}.get(choice, "closed")
    )
    if choice == "hide":
        hide(panel)
    elif choice is True:
        panel._switch_tab(TAB_NAME)
