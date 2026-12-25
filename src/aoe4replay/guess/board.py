"""How the Guess the Elo tab looks: three match cards over the guess bar.

Everything sits on one canvas and is laid out for a reference size, then scaled
to the window. The number box is the only real widget; the slider under it
always shows what the box holds, and dragging it writes into the box.
"""

from __future__ import annotations

import contextlib
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageEnhance, ImageOps, ImageTk

from .. import ui_theme as theme
from . import TAB_NAME, game

if TYPE_CHECKING:
    from .ui import GuessTab

STRIP_HEIGHT = 62
SLIDER_TOP = 3000    # a higher guess can still be typed
SLIDER_STEP = 10
_WIDTH, _HEIGHT = 1662, 726   # the canvas at the window's reference size
_CARD = (506, 474)
_BAR_HEIGHT = 210
_SMALLEST_TEXT = 13
_SLIDER_COLOURS = (
    (0.0, "#3b2a1c"), (0.25, "#5e6570"), (0.5, "#a87b2c"), (0.72, "#3a7d8f"), (1.0, "#8e2f22"),
)
_FACES = {  # a button's colours from top to bottom, and its edge
    "blue": ("#0a3f86", "#012a61", "#8a6233"),
    "green": ("#1c5a2b", "#113218", "#8a6233"),
}
_INTRO = (
    f"Watch {game.MATCHES} ranked 1v1 matches between hidden players, one after another.",
    "Guess the MMR of the player called Target. The closer you are, the more points you get.",
    "You can guess at any time, without watching to the end.",
)

Box = tuple[float, float, float, float]


@dataclass(frozen=True)
class Layout:
    scale: float
    cards: tuple[Box, ...]
    bar: Box
    slider: Box       # the coloured line itself


def layout(width: int, height: int) -> Layout:
    """Where the cards, the bar and the slider go on a canvas this large."""
    scale = max(0.55, min(1.8, width / _WIDTH, height / _HEIGHT))
    margin, gap = 35 * scale, 37 * scale
    bar_height = _BAR_HEIGHT * scale
    bar = (margin, height - 12 * scale - bar_height, width - margin, height - 12 * scale)
    card_width = (width - 2 * margin - gap * (game.MATCHES - 1)) / game.MATCHES
    cards = tuple(
        (left, 12 * scale, left + card_width, bar[1] - 18 * scale)
        for left in (margin + i * (card_width + gap) for i in range(game.MATCHES))
    )
    line = bar[1] + 132 * scale
    return Layout(
        scale, cards, bar, (bar[0] + 70 * scale, line, bar[2] - 70 * scale, line + 14 * scale)
    )


def slider_x(value: int, slider: Box) -> float:
    share = min(max(value, 0), SLIDER_TOP) / SLIDER_TOP
    return slider[0] + share * (slider[2] - slider[0])


def slider_value(x: float, slider: Box) -> int:
    share = (x - slider[0]) / max(1.0, slider[2] - slider[0])
    return round(min(max(share, 0.0), 1.0) * SLIDER_TOP / SLIDER_STEP) * SLIDER_STEP


def typed_ok(text: str) -> bool:
    """What the number box accepts while typing."""
    return text == "" or (text.isascii() and text.isdigit() and len(text) <= 4)


def _shade(size: tuple[int, int], top: str, bottom: str) -> Image.Image:
    ramp = Image.linear_gradient("L").resize(size)
    return ImageOps.colorize(ramp, top, bottom).convert("RGBA")


def _frame(
    size: tuple[int, int], top: str, bottom: str, edge: str, thick: int, corner: int
) -> Image.Image:
    """A bordered panel with a gold angle on two of its corners."""
    width, height = size
    image = Image.new("RGBA", (width + 6, height + 6))
    image.paste(_shade(size, top, bottom), (3, 3))
    draw = ImageDraw.Draw(image)
    draw.rectangle((3, 3, width + 2, height + 2), outline=edge, width=thick)
    right, low = width + 5, height + 5
    draw.line((0, corner, 0, 0, corner, 0), fill=theme.GOLD, width=2)
    draw.line((right, low - corner, right, low, right - corner, low), fill=theme.GOLD, width=2)
    return image


def _shield(size: tuple[int, int], text: str, dim: bool) -> Image.Image:
    from ..panel import _gold_text_raster

    big = (size[0] * 3, size[1] * 3)

    def shape(inset: int) -> Image.Image:
        mask = Image.new("L", big)
        left, right, top = inset, big[0] - 1 - inset, inset
        ImageDraw.Draw(mask).polygon(
            [(left, top), (right, top), (right, big[1] * 0.62), (big[0] / 2, big[1] - 1 - inset),
             (left, big[1] * 0.62)], fill=255,
        )
        return mask

    image = Image.new("RGBA", big)
    image.paste(_shade(big, "#f3cd77", "#8a5a22"), (0, 0), shape(0))
    image.paste(_shade(big, "#0b2c55", "#020f1f"), (0, 0), shape(max(6, big[0] // 34)))
    image = image.resize(size, Image.Resampling.LANCZOS)
    letter = _gold_text_raster(text, max(12, round(size[1] * 0.5)))
    left, top = (size[0] - letter.width) // 2, round(size[1] * 0.4) - letter.height // 2
    image.alpha_composite(letter, (max(0, left), max(0, top)))
    if dim:
        image.putalpha(image.getchannel("A").point(lambda value: round(value * 0.45)))
    return image


def _button(size: tuple[int, int], kind: str, state: str) -> Image.Image:
    top, bottom, edge = _FACES[kind]
    image = _shade(size, top, bottom)
    ImageDraw.Draw(image).rectangle((0, 0, size[0] - 1, size[1] - 1), outline=edge)
    if state == "hover":
        return ImageEnhance.Brightness(image).enhance(1.3)
    if state == "disabled":
        return ImageEnhance.Brightness(ImageEnhance.Color(image).enhance(0.35)).enhance(0.6)
    return image


def _slider_line(size: tuple[int, int]) -> Image.Image:
    image = Image.new("RGBA", size)
    for (start, left), (end, right) in zip(_SLIDER_COLOURS, _SLIDER_COLOURS[1:], strict=False):
        x1, x2 = round(start * size[0]), round(end * size[0])
        ramp = Image.linear_gradient("L").rotate(90).resize((max(1, x2 - x1), size[1]))
        image.paste(ImageOps.colorize(ramp, left, right), (x1, 0))
    ImageDraw.Draw(image).rectangle((0, 0, size[0] - 1, size[1] - 1), outline="#8a6233")
    return image


class Board:
    def __init__(self, tab: GuessTab, parent: ctk.CTkFrame) -> None:
        self.tab = tab
        self.panel = panel = tab.panel
        # The strip is a toolbar like the other tabs': notices are written on it.
        self.strip = ctk.CTkFrame(
            parent, height=STRIP_HEIGHT, fg_color=theme.PANEL, corner_radius=0
        )
        self.strip.pack(fill="x", padx=38)
        self.strip.pack_propagate(False)
        panel._texture_frame(self.strip)
        self.strip._canvas.bind("<Configure>", lambda _e: self.draw_strip(), add="+")
        self._notice_left: float | None = None

        self.canvas = canvas = tk.Canvas(
            parent, bg=theme.PANEL, bd=0, highlightthickness=0, relief=tk.FLAT, cursor="arrow"
        )
        canvas.pack(fill="both", expand=True)
        panel._tile_canvas_texture(
            canvas, panel._texture_photo(panel._texture_tile_path("theme/surface-panel.png")),
            layer="bottom",
        )
        self.text = tk.StringVar(master=canvas)
        self.entry = tk.Entry(
            canvas, textvariable=self.text, justify="center", bd=0, highlightthickness=0,
            relief=tk.FLAT, bg=theme.BG, fg=theme.TEXT, insertbackground=theme.GOLD_BRIGHT,
            selectbackground=theme.ACCENT_HOVER, selectforeground=theme.TEXT, validate="key",
            validatecommand=(canvas.register(typed_ok), "%P"),
        )
        self._empty = tk.Label(self.entry, text="?", bg=theme.BG, fg=theme.MUTED, cursor="xterm")
        self._empty.bind("<Button-1>", lambda _e: self.entry.focus_set())
        self._typing = False
        self.entry.bind("<FocusIn>", lambda _e: self._focus(True), add="+")
        self.entry.bind("<FocusOut>", lambda _e: self._focus(False), add="+")
        self.entry.bind("<Return>", lambda _e: tab.guess())
        self.text.trace_add("write", lambda *_a: self._follow_entry())

        self.layout: Layout | None = None
        self._images: dict[tuple, ImageTk.PhotoImage] = {}
        self._drawn_size = (0, 0)
        self._resize_job: str | None = None
        self._dots_job: str | None = None
        self._dots = 0
        self.buttons: dict[object, dict] = {}
        self._hover: object | None = None
        self._pressed: object | None = None
        self._grab: float | None = None  # while dragging: marker minus pointer
        canvas.bind("<Configure>", self._resized, add="+")
        canvas.bind("<Motion>", self._moved)
        canvas.bind("<Leave>", lambda _e: self._point_at(None))
        canvas.bind("<ButtonPress-1>", self._press)
        canvas.bind("<B1-Motion>", self._drag)
        canvas.bind("<ButtonRelease-1>", self._release)

    # ---- the pointer ------------------------------------------------------

    def _button_at(self, x: float, y: float) -> object | None:
        for key, button in self.buttons.items():
            left, top, right, bottom = button["box"]
            if button["command"] is not None and left <= x <= right and top <= y <= bottom:
                return key
        return None

    def _on_slider(self, x: float, y: float) -> bool:
        if self.layout is None or not self.tab.guessing:
            return False
        left, top, right, bottom = self.layout.slider
        reach = 14 * self.layout.scale
        return left - reach <= x <= right + reach and top - 38 * self.layout.scale <= y <= (
            bottom + 34 * self.layout.scale
        )

    def _point_at(self, key: object | None) -> None:
        if key == self._hover:
            return
        before, self._hover = self._hover, key
        for changed in (before, key):
            button = self.buttons.get(changed)
            if button is not None and button["command"] is not None:
                state = "hover" if changed == key else "normal"
                self.canvas.itemconfigure(button["item"], image=button["faces"](state))

    def _moved(self, event: tk.Event) -> None:
        key = self._button_at(event.x, event.y)
        self._point_at(key)
        cursor = "hand2" if key is not None or self._on_slider(event.x, event.y) else "arrow"
        if str(self.canvas.cget("cursor")) != cursor:
            self.canvas.configure(cursor=cursor)

    def _press(self, event: tk.Event) -> None:
        self._pressed = self._button_at(event.x, event.y)
        if self._pressed is not None or not self._on_slider(event.x, event.y):
            return
        value = self.value
        marker = slider_x(value, self.layout.slider) if value is not None else None
        if marker is not None and abs(marker - event.x) <= 12 * self.layout.scale:
            self._grab = marker - event.x  # held where it is until it is moved
            return
        self._grab = 0.0
        self._drag(event)

    def _drag(self, event: tk.Event) -> None:
        if self._grab is None or self.layout is None or not self.tab.guessing:
            return
        text = str(slider_value(event.x + self._grab, self.layout.slider))
        if text != self.text.get():
            self.text.set(text)
            self.entry.icursor("end")

    def _release(self, event: tk.Event) -> None:
        self._grab = None
        pressed, self._pressed = self._pressed, None
        if pressed is not None and pressed == self._button_at(event.x, event.y):
            self.buttons[pressed]["command"]()

    # ---- the number -------------------------------------------------------

    @property
    def value(self) -> int | None:
        text = self.text.get()
        return int(text) if text and typed_ok(text) else None

    def _follow_entry(self) -> None:
        self._sync_empty()
        self._place_marker()

    def _focus(self, typing: bool) -> None:
        self._typing = typing
        self._sync_empty()

    def _sync_empty(self) -> None:
        """An empty box shows a question mark until it is typed into."""
        if self.text.get() or self._typing:
            self._empty.place_forget()
        else:
            self._empty.place(relx=0.5, rely=0.5, anchor="center")

    def _place_marker(self) -> None:
        if self.layout is None or not self.canvas.find_withtag("marker"):
            return
        value, scale = self.value, self.layout.scale
        _, top, _, _ = self.layout.slider
        x = slider_x(SLIDER_TOP // 2 if value is None else value, self.layout.slider)
        colour = theme.MUTED if value is None else theme.TEXT
        half, middle = 10 * scale, top - 25 * scale
        self.canvas.coords("marker_pole", x, middle, x, top + 22 * scale)
        self.canvas.coords(
            "marker_head", x, middle - half, x + half, middle, x, middle + half, x - half, middle
        )
        self.canvas.itemconfigure("marker", fill=colour)

    # ---- drawing ----------------------------------------------------------

    def _resized(self, event: tk.Event) -> None:
        if (event.width, event.height) == self._drawn_size:
            return
        if self._drawn_size == (0, 0):
            self.draw()
            return
        if self._resize_job is not None:
            self.canvas.after_cancel(self._resize_job)
        self._resize_job = self.canvas.after(30, self.draw)

    def _picture(self, key: tuple, make: Callable[[], Image.Image]) -> ImageTk.PhotoImage:
        photo = self._images.get(key)
        if photo is None:
            photo = self._images[key] = ImageTk.PhotoImage(make(), master=self.canvas)
        return photo

    def _asset(self, name: str, size: tuple[float, float]) -> ImageTk.PhotoImage | None:
        from ..panel import ASSET_DIR

        whole = (max(1, round(size[0])), max(1, round(size[1])))

        def make() -> Image.Image:
            with Image.open(ASSET_DIR / name) as opened:
                return opened.convert("RGBA").resize(whole, Image.Resampling.LANCZOS)

        with contextlib.suppress(OSError, ValueError):
            return self._picture((name, whole), make)
        return None

    def _gold(self, text: str, size: float) -> ImageTk.PhotoImage:
        from ..panel import _gold_text_raster

        whole = max(_SMALLEST_TEXT, round(size))
        return self._picture(("gold", text, whole), lambda: _gold_text_raster(text, whole))

    def _image(self, x: float, y: float, photo: ImageTk.PhotoImage | None) -> int | None:
        if photo is None:
            return None
        return self.canvas.create_image(round(x), round(y), image=photo, tags="board")

    def _write(
        self, x: float, y: float, text: str, size: float, colour: str = theme.TEXT, *,
        bold: bool = False, anchor: str = "center", font: ctk.CTkFont | None = None,
    ) -> int:
        size = max(_SMALLEST_TEXT, round(size * self.layout.scale))
        return self.canvas.create_text(
            x, y, text=text, fill=colour, anchor=anchor, tags="board",
            font=font or self.panel._canvas_font(size, weight="bold" if bold else "normal"),
        )

    def _panel(
        self, box: Box, top: str, bottom: str, edge: str, thick: int = 1
    ) -> None:
        size = (round(box[2] - box[0]), round(box[3] - box[1]))
        corner = round(26 * self.layout.scale)
        photo = self._picture(
            ("frame", size, top, bottom, edge, thick),
            lambda: _frame(size, top, bottom, edge, thick, corner),
        )
        self.canvas.create_image(
            round(box[0]) - 3, round(box[1]) - 3, anchor="nw", image=photo, tags="board"
        )

    def _press_button(
        self, key: object, x: float, y: float, size: tuple[float, float], text: str, kind: str,
        command: Callable[[], None] | None, letters: float = 22,
    ) -> None:
        """A button centred on x, y; without a command it is drawn as disabled."""
        whole = (round(size[0] * self.layout.scale), round(size[1] * self.layout.scale))

        def face(state: str) -> ImageTk.PhotoImage:
            return self._picture(
                ("button", whole, kind, state), lambda: _button(whole, kind, state)
            )

        state = "disabled" if command is None else "hover" if key == self._hover else "normal"
        item = self._image(x, y, face(state))
        self._write(x, y, text, letters, theme.MUTED if command is None else theme.TEXT)
        self.buttons[key] = {
            "item": item, "faces": face, "command": command, "text": text,
            "box": (x - whole[0] / 2, y - whole[1] / 2, x + whole[0] / 2, y + whole[1] / 2),
        }

    def draw(self) -> None:
        """Draw the cards and the bar for the game as it is now."""
        if self._resize_job is not None:
            self.canvas.after_cancel(self._resize_job)
            self._resize_job = None
        width, height = self.canvas.winfo_width(), self.canvas.winfo_height()
        if width <= 1 or height <= 1:
            return
        if (width, height) != self._drawn_size:
            self._images.clear()
            self._drawn_size = (width, height)
        self.layout = layout(width, height)
        self.canvas.delete("board")
        self.buttons = {}
        self._draw_skyline(width)
        current = self.tab.game
        rounds = current.rounds if current is not None else [
            game.Round(number) for number in range(1, game.MATCHES + 1)
        ]
        for box, shown in zip(self.layout.cards, rounds, strict=True):
            self._draw_card(box, shown)
        if current is None:
            self._draw_start()
        elif current.finished:
            self._draw_result()
        else:
            self._draw_guess()
        if self._hover not in self.buttons:
            self._hover = None
            self.canvas.configure(cursor="arrow")
        self.draw_strip()
        self._keep_dots_moving()

    def _draw_skyline(self, width: int) -> None:
        """The header's town, faintly behind the cards."""
        from ..panel import ASSET_DIR

        height = round(231 * self.layout.scale)

        def make() -> Image.Image:
            with Image.open(ASSET_DIR / "theme/header-backdrop.png") as opened:
                town = opened.convert("RGBA").crop((560, 0, 1340, 112))
            town = town.resize((width, height), Image.Resampling.BICUBIC)
            fade = Image.linear_gradient("L").point(lambda v: round(127 * min(v, 255 - v) / 127))
            town.putalpha(fade.resize((width, height)))
            return town

        with contextlib.suppress(OSError):
            photo = self._picture(("town", width, height), make)
            middle = (self.layout.cards[0][1] + self.layout.bar[3]) / 2
            self._image(width / 2, middle, photo)

    def _draw_card(self, box: Box, shown: game.Round) -> None:
        scale = self.layout.scale
        x = (box[0] + box[2]) / 2
        top = (box[1] + box[3] - _CARD[1] * scale) / 2  # the content, centred in the card
        playing = self.tab.game
        ours = playing is not None and shown is playing.current
        if shown.state == game.GUESSED:
            self._panel(box, theme.PANEL_ALT, theme.PANEL_ALT, theme.GOLD_DARK)
            self._draw_open(x, top, box, shown)
        elif ours:
            self._panel(box, "#0a2c57", "#020f1f", theme.GOLD_BRIGHT, 2)
            self._draw_current(x, top, shown)
        else:
            self._panel(box, "#010d19", "#010d19", theme.GOLD_FAINT)
            self._shield_at(x, top + 169 * scale, (170, 198), str(shown.number), True)
            self._write(x, top + 317 * scale, "Locked", 28, theme.MUTED)
            if playing is not None:
                self._write(
                    x, top + 348 * scale, f"Unlocks after match {shown.number - 1}", 17, theme.MUTED
                )
        self._write(
            x, top + 24 * scale, f"M A T C H   {shown.number}", 17,
            theme.GOLD_BRIGHT if ours or shown.state == game.GUESSED else theme.MUTED, bold=True,
        )

    def _shield_at(
        self, x: float, y: float, size: tuple[int, int], text: str, dim: bool = False
    ) -> None:
        whole = (round(size[0] * self.layout.scale), round(size[1] * self.layout.scale))
        self._image(x, y, self._picture(
            ("shield", whole, text, dim), lambda: _shield(whole, text, dim)
        ))

    def _draw_current(self, x: float, top: float, shown: game.Round) -> None:
        """The match being guessed: who it is stays hidden."""
        scale, tab = self.layout.scale, self.tab
        self._shield_at(x, top + 163 * scale, (190, 222), "?")
        self._write(x, top + 308 * scale, "Target", 30, theme.GOLD_BRIGHT, bold=True)
        self._write(x, top + 339 * scale, "What is this player's MMR?", 18, theme.TEXT_SOFT)
        y, note = top + 399 * scale, top + 449 * scale
        if shown.state == game.FAILED:
            self._press_button(
                ("again", shown.number), x, y, (260, 62), "Try again", "blue",
                lambda: tab._prepare(shown), 24,
            )
            self._write(x, note, "No match could be found", 15, theme.LOSS)
        elif shown.state == game.READY:
            locked = self.panel._replay_actions_locked()
            self._press_button(
                ("play", shown.number), x, y, (260, 62),
                "▶  Watch again" if shown.watched and not locked else "▶  Watch", "green",
                None if locked else lambda: tab.watch(shown), 24,
            )
            text = (
                "Guess whenever you are ready" if shown.watched
                else "Opening the match in the game" if shown is tab.opening else "Ready to watch"
            )
            self._write(x, note, text, 15, theme.TEXT_SOFT if shown.watched else theme.MUTED)
        else:
            text = "Finding a match"
            font = self.panel._canvas_font(max(_SMALLEST_TEXT, round(20 * scale)))
            left = x - self.panel._canvas_text_width(text + "...", font) / 2
            item = self._write(left, y, text, 20, theme.TEXT_SOFT, anchor="w")
            self.canvas.addtag_withtag("dots", item)

    def _draw_open(self, x: float, top: float, box: Box, shown: game.Round) -> None:
        """A guessed match: who it was and what the guess is worth."""
        from ..panel import CIV_IMAGES, _fmt_duration

        scale, panel, match = self.layout.scale, self.panel, shown.match
        room = box[2] - box[0] - 40 * scale
        flag = CIV_IMAGES.get(match.target.civilization)
        if flag is not None:
            wide = min(450, 270 * scale)  # much larger than the file would blur
            photo = self._asset(f"flags/{flag}", (wide, wide * 208 / 336))
            self._image(x, top + 131 * scale, photo)
        else:
            self._shield_at(x, top + 131 * scale, (143, 167), match.target.civilization or "?")
        level = game.rank_level(match.target.rating)
        if level is not None:
            self._image(box[2] - 43 * scale, top + 48 * scale, self._league(level, 46 * scale))
        self._press_button(
            ("play", shown.number), box[0] + 43 * scale, top + 40 * scale, (46, 40), "▶",
            "green", None if panel._replay_actions_locked() else lambda: self.tab.watch(shown), 17,
        )
        size = max(_SMALLEST_TEXT, round(28 * scale))
        font = panel._canvas_player_font(match.target.name, size)
        self._write(
            x, top + 243 * scale, self._shortened(match.target.name, font, room), 28,
            theme.GOLD_BRIGHT, font=font,
        )
        facts = (match.map, _fmt_duration(match.duration))
        facts = "".join(f"  •  {fact}" for fact in facts if fact)
        size = max(_SMALLEST_TEXT, round(17 * scale))
        font = theme.player_font(match.opponent.name, size, weight="normal")
        left = room - panel._canvas_text_width("vs " + facts, font)
        self._write(
            x, top + 273 * scale, f"vs {self._shortened(match.opponent.name, font, left)}{facts}",
            17, theme.TEXT_SOFT, font=font,
        )
        for index, (name, value, colour) in enumerate((
            ("YOUR GUESS", shown.guess, theme.TEXT),
            ("REAL MMR", match.target.mmr, theme.GOLD_BRIGHT),
            ("OFF BY", abs(shown.distance), theme.TEXT),
        )):
            column = x + (index - 1) * room / 3
            self._write(column, top + 307 * scale, name, 12, theme.MUTED, bold=True)
            self._write(column, top + 336 * scale, f"{value:,}", 28, colour)
        if shown.points:
            self._image(x, top + 400 * scale, self._gold(f"{shown.points:,}", 56 * scale))
        else:
            self._write(x, top + 400 * scale, "0", 56, theme.LOSS, bold=True)
        self._write(x, top + 444 * scale, "points", 16, theme.MUTED)

    def _shortened(self, name: str, font: ctk.CTkFont, room: float) -> str:
        while len(name) > 1 and self.panel._canvas_text_width(name, font) > room:
            name = name[:-2].rstrip() + "…" if name.endswith("…") else name[:-1] + "…"
        return name

    def _new_game_button(self, x: float, y: float, size: tuple[int, int], letters: int) -> None:
        self._press_button(
            "new", x, y, size, "New game", "green",
            self.tab.new_game if self.tab.can_start else None, letters,
        )

    def _draw_guess(self) -> None:
        scale, bar = self.layout.scale, self.layout.bar
        x, top = (bar[0] + bar[2]) / 2, bar[1]
        self._panel(bar, theme.PANEL_ALT, theme.PANEL_ALT, theme.GOLD_DARK)
        left = bar[0] + 30 * scale
        self._write(
            left, top + 44 * scale, "TARGET'S MMR", 17, theme.GOLD_BRIGHT, bold=True, anchor="w"
        )
        self._write(
            left, top + 70 * scale, "Type a number or drag the marker", 16, theme.MUTED, anchor="w"
        )
        middle = top + 48 * scale
        box = (x - 230 * scale, middle - 30 * scale, x + 10 * scale, middle + 30 * scale)
        self.canvas.create_rectangle(*box, fill=theme.BG, outline=theme.GOLD, tags="board")
        font = self.panel._canvas_font(round(38 * scale), weight="bold")
        self.entry.configure(font=font)
        self._empty.configure(font=font)
        self._sync_empty()
        self.canvas.create_window(
            (box[0] + box[2]) / 2, middle, window=self.entry, tags="board",
            width=round(box[2] - box[0] - 10), height=round(box[3] - box[1] - 6),
        )
        self._press_button(
            "guess", x + 120 * scale, middle, (220, 60), "Lock in guess", "blue",
            self.tab.guess if self.tab.can_guess else None,
        )
        self._new_game_button(bar[2] - 110 * scale, middle, (164, 52), 21)
        self._draw_slider()

    def _draw_slider(self) -> None:
        scale, line = self.layout.scale, self.layout.slider
        size = (round(line[2] - line[0]), max(6, round(line[3] - line[1])))
        self.canvas.create_image(
            round(line[0]), round(line[1]), anchor="nw", tags="board",
            image=self._picture(("slider", size), lambda: _slider_line(size)),
        )
        for value in range(0, SLIDER_TOP + 1, 100):
            x, large = slider_x(value, line), value % 500 == 0
            start = line[3] + 4 * scale
            self.canvas.create_line(
                x, start, x, start + (14 if large else 7) * scale, fill=theme.MUTED, tags="board"
            )
            if large:
                self._write(x, line[3] + 31 * scale, f"{value:,}", 17, theme.TEXT_SOFT)
        self.canvas.create_line(
            0, 0, 0, 0, width=max(2, round(3 * scale)), tags=("board", "marker", "marker_pole")
        )
        self.canvas.create_polygon(
            0, 0, 0, 0, 0, 0, 0, 0, outline=theme.BG, width=2,
            tags=("board", "marker", "marker_head"),
        )
        self._place_marker()

    def _draw_banner(self) -> tuple[float, float]:
        """The bar when there is nothing to guess, with a large New game."""
        scale, bar = self.layout.scale, self.layout.bar
        middle = (bar[1] + bar[3]) / 2
        self._panel(bar, "#0a2444", "#020f1f", theme.GOLD)
        self._new_game_button(bar[2] - 177 * scale, middle, (250, 70), 26)
        return (bar[0] + bar[2]) / 2, bar[1]

    def _draw_start(self) -> None:
        x, top = self._draw_banner()
        scale, bar = self.layout.scale, self.layout.bar
        self._image(
            bar[0] + 117 * scale, (bar[1] + bar[3]) / 2,
            self._asset("sword.png", (130 * scale, 130 * scale)),
        )
        self._write(x, top + 46 * scale, "HOW TO PLAY", 18, theme.GOLD_BRIGHT, bold=True)
        for index, line in enumerate(_INTRO):
            self._write(x, top + (86 + index * 32) * scale, line, 18, theme.TEXT_SOFT)

    def _draw_result(self) -> None:
        x, top = self._draw_banner()
        scale, tab = self.layout.scale, self.tab
        self._write(
            x, top + 26 * scale, "★   NEW BEST SCORE   ★" if tab.new_best else "FINAL SCORE", 18,
            theme.GOLD_BRIGHT, bold=True,
        )
        self._image(x, top + 98 * scale, self._gold(f"{tab.game.score:,}", 100 * scale))
        most = f"of {game.MATCHES * game.MAX_POINTS:,}"
        if not tab.new_best:
            most += f"  •  Best {tab.record.best:,}"
        self._write(x, top + 176 * scale, most, 21, theme.TEXT_SOFT)
        bar = self.layout.bar
        prize = (
            self._asset("guess/trophy.png", (138 * scale, 176 * scale)) if tab.game.perfect
            else self._league(game.score_rank(tab.game.score), 120 * scale)
        )
        self._image(bar[0] + 117 * scale, (bar[1] + bar[3]) / 2, prize)

    def _league(self, rank: str, width: float) -> ImageTk.PhotoImage | None:
        from ..panel import LEAGUE_IMAGES

        league, division = rank.rsplit("_", 1)
        return self._asset(
            f"leagues/{LEAGUE_IMAGES[league]}{division}.png", (width, width * 1.5)
        )

    # ---- a search is under way --------------------------------------------

    def _keep_dots_moving(self) -> None:
        if self._dots_job is None and self.canvas.find_withtag("dots"):
            self._move_dots()

    def _move_dots(self) -> None:
        self._dots_job = None
        if not self.canvas.find_withtag("dots"):
            return
        self._dots = (self._dots + 1) % 4
        self.canvas.itemconfigure("dots", text="Finding a match" + "." * self._dots)
        self._dots_job = self.canvas.after(400, self._move_dots)

    # ---- the strip on top -------------------------------------------------

    def notice_shown(self, left: float | None) -> None:
        """A notice now starts at this x on the strip, or none is shown."""
        if left != self._notice_left:
            self._notice_left = left
            self.draw_strip()

    def draw_strip(self) -> None:
        """Which match it is, the title and the score; a notice takes the score's place."""
        canvas, panel = self.strip._canvas, self.panel
        width, middle = canvas.winfo_width(), STRIP_HEIGHT / 2
        canvas.delete("strip")
        if width <= 1:
            return
        playing = self.tab.game

        def write(x: float, y: float, text: str, size: int, colour: str, anchor: str) -> None:
            canvas.create_text(
                x, y, text=text, fill=colour, anchor=anchor, tags="strip",
                font=panel._canvas_font(size, weight="bold"),
            )

        canvas.create_line(
            0, STRIP_HEIGHT - 1, width, STRIP_HEIGHT - 1, fill=theme.GOLD_DARK, tags="strip"
        )
        write(12, middle, "MATCH", 15, theme.MUTED, "w")
        for index in range(game.MATCHES):
            x, half = 120 + index * 62, 23
            shown = playing.rounds[index] if playing is not None else None
            done = shown is not None and shown.state == game.GUESSED
            now = shown is not None and shown is playing.current
            canvas.create_polygon(
                x, middle - half, x + half, middle, x, middle + half, x - half, middle, width=2,
                fill="#8a5f22" if done else "#0a2c57" if now else theme.PANEL_ALT,
                outline=theme.GOLD_BRIGHT if done or now else theme.DIVIDER, tags="strip",
            )
            write(x, middle, str(index + 1), 19, theme.GOLD_BRIGHT if done or now else theme.MUTED,
                  "center")
        title = panel._gold_text_image_canvas(TAB_NAME, 32)
        notice = self._notice_left
        if notice is None or notice > width / 2 + title.width() / 2 + 50:
            canvas.create_image(width / 2, middle, image=title, tags="strip")
        if notice is not None:
            return
        record = self.tab.record
        guessed = playing is not None and playing.rounds[0].state == game.GUESSED
        score = f"{playing.score:,}" if guessed else "-"
        best = f"{record.best:,}" if record.games else "-"
        for x, name, icon, value, colour in (
            (width - 250, "SCORE", "score", score, theme.TEXT),
            (width - 80, "BEST", "best-score", best, theme.GOLD_BRIGHT),
        ):
            photo = self._asset(f"guess/{icon}.png", (42, 42))
            if photo is not None:
                canvas.create_image(x - 68, middle, image=photo, tags="strip")
            write(x, middle - 14, name, 13, theme.MUTED, "center")
            write(x, middle + 11, value, 25, colour, "center")
