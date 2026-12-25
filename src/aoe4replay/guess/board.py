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
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter, ImageOps, ImageTk

from .. import ui_theme as theme
from . import TAB_NAME, game

if TYPE_CHECKING:
    from .ui import GuessTab

STRIP_HEIGHT = 62
SLIDER_TOP = 3000    # a higher guess can still be typed
SLIDER_STEP = 10
_WIDTH, _HEIGHT = 1662, 726   # the canvas at the window's reference size
_CARD = (517, 476)
_BAR_HEIGHT = 182
_PENNANT = (158, 195)
_MAP_TOPS = (0.33, 0.24, 0.04)  # share of what a wide card cuts off a map, cut above
_FOOTER_LINE = 5     # above the canvas's lower edge
_LINE = "#97745a"    # the thin bronze lines of the frames
_FAINT_LINE = "#55432f"
_GROUND = "#010d17"
_BLUE = 0.8          # how strongly the match being guessed is tinted
_CREAM = "#ead9b4"
_SMALLEST_TEXT = 13
_SLIDER_COLOURS = (
    (0.0, "#3b2a1c"), (0.25, "#5e6570"), (0.5, "#a87b2c"), (0.72, "#3a7d8f"), (1.0, "#8e2f22"),
)
_FACES = {  # a button's colours from top to bottom, and its edge
    "blue": ("#0a3f86", "#012a61", "#8a7345"),
    "green": ("#174b20", "#0a250e", "#8a7f4c"),
}
_INTRO = (
    f"Watch {game.MATCHES} random ranked 1v1 matches with hidden player names.",
    "Guess the Target player's MMR. The closer you are, the more points you earn.",
    "You can guess at any time during the replay.",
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
    margin, gap = 30 * scale, 25 * scale
    bar_bottom = height - _FOOTER_LINE - 22 * scale
    bar = (margin, bar_bottom - _BAR_HEIGHT * scale, width - margin, bar_bottom)
    card_width = (width - 2 * margin - gap * (game.MATCHES - 1)) / game.MATCHES
    cards = tuple(
        (left, 17 * scale, left + card_width, bar[1] - 23 * scale)
        for left in (margin + i * (card_width + gap) for i in range(game.MATCHES))
    )
    line = bar[1] + 112 * scale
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


def _fret(
    size: tuple[int, int], scale: float, colour: str, thick: int, double: bool
) -> tuple[Image.Image, Image.Image]:
    """Thin lines around a panel, stepping in at the corners, and the shape they
    enclose. ``double`` adds a second line above and below."""
    width, height = size
    quarter = ((width + 1) // 2, (height + 1) // 2)
    lines, shape = Image.new("RGBA", quarter), Image.new("L", quarter, 255)
    draw, inside = ImageDraw.Draw(lines), ImageDraw.Draw(shape)
    unit = 1.132 * scale
    first = 5 * unit if double else 0.0

    def at(x: float, y: float) -> tuple[int, int]:
        return round(x * unit) + thick // 2, round(first + y * unit) + thick // 2

    far = 2 * max(size) / unit
    paths = [
        ((far, 0), (10, 0), (10, 10.5), (5, 10.5), (5, 19), (0, 19)),
        ((21, 0), (21, 5), (10, 5)),
        ((0, far), (0, 7), (5, 7), (5, 4), (10, 4)),
        ((10, 10), (13.5, 10), (13.5, 7)),
    ]
    if double:
        paths.append(((far, -5), (10, -5), (10, 0)))
    for path in paths:
        draw.line([at(*point) for point in path], fill=colour, width=thick)
    for x, y in ((10, 4), (5, 7)):  # what lies outside the steps
        right, low = at(x, y)
        inside.rectangle((0, 0, right - thick, low - thick), fill=0)

    def whole(corner: Image.Image) -> Image.Image:
        image = Image.new(corner.mode, size)
        flipped = ImageOps.mirror(corner)
        for part, x in ((corner, 0), (flipped, width - quarter[0])):
            image.paste(part, (x, 0))
            image.paste(ImageOps.flip(part), (x, height - quarter[1]))
        return image

    return whole(lines), whole(shape)


def _panel_image(
    size: tuple[int, int], scale: float, top: str, bottom: str, edge: str, double: bool
) -> Image.Image:
    lines, shape = _fret(size, scale, edge, max(1, round(scale)), double)
    image = _shade(size, top, bottom)
    image.putalpha(shape)
    image.alpha_composite(lines)
    return image


def _card_image(
    art: Image.Image | None, size: tuple[int, int], scale: float, kind: str, above: float = 0.5
) -> Image.Image:
    """A match's map in its frame: ``locked``, ``waiting``, ``current`` or ``open``."""
    width, height = size
    if art is None:
        image = Image.new("RGB", size, theme.PANEL_ALT)
    else:
        image = ImageOps.fit(art, size, Image.Resampling.LANCZOS, centering=(0.5, above))
    if kind == "open":
        image = Image.blend(image, Image.new("RGB", size, "#010b16"), 0.7)
    else:  # where text is written the map steps back
        heading, below = (150, -224, -186, 150), {
            "locked": (52, 68, 104, 130), "waiting": (100, 68, 134, 150),
            "current": (130, 35, 238, 175),
        }[kind]
        mask = Image.new("L", size)
        for half, top, bottom, strength in (heading, below):
            ImageDraw.Draw(mask).rectangle(
                (width / 2 - half * scale, height / 2 + top * scale,
                 width / 2 + half * scale, height / 2 + bottom * scale), fill=strength,
            )
        image.paste("#010b16", (0, 0), mask.filter(ImageFilter.GaussianBlur(14 * scale)))
    if kind == "current":
        blue = _shade(size, "#072548", "#010a16").convert("RGB")
        image = ImageChops.add(image, ImageEnhance.Brightness(blue).enhance(_BLUE))
    colour, thick = (theme.GOLD_BRIGHT, 2) if kind == "current" else (_LINE, 1)
    lines, shape = _fret(size, scale, colour, max(thick, round(thick * scale)), False)
    image = image.convert("RGBA")
    image.putalpha(shape)
    image.alpha_composite(lines)
    return image


def _metal(mask: Image.Image, top: str, bottom: str) -> Image.Image:
    """``mask`` in worn gold with a light upper edge."""
    box = mask.getbbox() or (0, 0, *mask.size)
    image = Image.new("RGB", mask.size, bottom)
    ramp = _shade((mask.width, max(1, box[3] - box[1])), top, bottom).convert("RGB")
    grain = Image.effect_noise(ramp.size, 26).filter(ImageFilter.GaussianBlur(2))
    ramp = ImageChops.add(ramp, Image.merge("RGB", (grain,) * 3), offset=-128)
    image.paste(ramp, (0, box[1]))
    depth = max(1, mask.height // 90)
    edge = ImageChops.subtract(mask, ImageChops.offset(mask, depth, depth))
    image.paste("#fbe6a6", (0, 0), edge.point(lambda value: round(value * 0.6)))
    image.putalpha(mask)
    return image


def _pennant(text: str) -> Image.Image:
    """The blue pennant with a gold rim and room for its shadow, larger than it is
    ever shown."""
    from ..panel import _lettering_font

    big = (_PENNANT[0] * 3, _PENNANT[1] * 3)
    room = round(big[0] * 0.06)

    def shape(inset: float) -> Image.Image:
        mask = Image.new("L", big)
        left, right, top = room + inset, big[0] - 1 - room - inset, room + inset
        shoulder, tip = big[1] * 0.63 - inset * 0.4, big[1] - 1 - room - inset * 1.3
        ImageDraw.Draw(mask).polygon(
            [(left, top), (right, top), (right, shoulder), (big[0] / 2, tip), (left, shoulder)],
            fill=255,
        )
        return mask

    shadow = shape(-room * 0.2).filter(ImageFilter.GaussianBlur(room * 0.45))
    image = Image.new("RGBA", big, "#00050b")
    image.putalpha(shadow.point(lambda value: round(value * 0.85)))
    rim = big[0] * 0.028
    image.alpha_composite(_metal(shape(0), "#efc678", "#9a6430"))
    image.paste("#02070e", (0, 0), shape(rim))
    cloth = _shade(big, "#0b2a50", "#01070f").convert("RGB")
    grain = Image.effect_noise(big, 40).filter(ImageFilter.GaussianBlur(3))
    cloth = ImageChops.add(cloth, Image.merge("RGB", (grain,) * 3), offset=-128)
    image.paste(cloth, (0, 0), shape(rim * 1.35).filter(ImageFilter.GaussianBlur(rim * 0.3)))

    letter = Image.new("L", big)
    ImageDraw.Draw(letter).text(
        (big[0] / 2, big[1] * 0.425), text, fill=255, anchor="mm",
        font=_lettering_font(round(big[1] * 0.43)),
    )
    dark = Image.new("RGBA", big, "#00040a")
    dark.putalpha(ImageChops.offset(letter, 4, 5).filter(ImageFilter.GaussianBlur(4)))
    image.alpha_composite(dark)
    image.alpha_composite(_metal(letter, "#f0c552", "#a96f1f"))
    return image


def _spaced_title(text: str, size: int) -> Image.Image:
    """Small gold capitals set a little apart."""
    from ..panel import _lettering_font

    font, gap = _lettering_font(size * 4), size * 0.36
    width = sum(font.getlength(letter) + gap for letter in text)
    mask = Image.new("L", (round(width), round(size * 5)))
    draw, x = ImageDraw.Draw(mask), 0.0
    for letter in text:
        draw.text((x, mask.height / 2), letter, font=font, fill=255, anchor="lm")
        x += font.getlength(letter) + gap
    image = _metal(mask, "#fbcf62", "#d5892b")
    return image.resize((mask.width // 4, mask.height // 4), Image.Resampling.LANCZOS)


def _padlock(size: tuple[int, int]) -> Image.Image:
    big = (size[0] * 8, size[1] * 8)
    width, height = big
    mask = Image.new("L", big)
    draw = ImageDraw.Draw(mask)
    thick, top = round(width * 0.15), round(height * 0.44)
    left, right = round(width * 0.17), round(width * 0.83)
    draw.arc((left, 0, right, right - left), 180, 360, fill=255, width=thick)
    middle = (right - left) // 2
    draw.rectangle((left, middle, left + thick, top), fill=255)
    draw.rectangle((right - thick, middle, right, top), fill=255)
    draw.rounded_rectangle((0, top, width - 1, height - 1), width // 14, fill=255)
    image = _metal(mask, "#f0d59c", "#ab7c3c")
    draw = ImageDraw.Draw(image)
    x, y, hole = width / 2, height * 0.66, width * 0.085
    draw.ellipse((x - hole, y - hole, x + hole, y + hole), fill="#1a1006")
    draw.rectangle((x - hole / 2, y, x + hole / 2, y + hole * 2.4), fill="#1a1006")
    return image.resize(size, Image.Resampling.LANCZOS)


def _button(size: tuple[int, int], kind: str, state: str) -> Image.Image:
    top, bottom, edge = _FACES[kind]
    big = (size[0] * 3, size[1] * 3)
    mask = Image.new("L", big)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big[0] - 1, big[1] - 1), 8, fill=255)
    image = _shade(big, edge, "#4c4a2c")
    inner = Image.new("L", big)
    ImageDraw.Draw(inner).rounded_rectangle((4, 4, big[0] - 5, big[1] - 5), 6, fill=255)
    image.paste(_shade(big, top, bottom), (0, 0), inner)
    image.putalpha(mask)
    image = image.resize(size, Image.Resampling.LANCZOS)
    if state == "hover":
        return ImageEnhance.Brightness(image).enhance(1.3)
    if state == "disabled":
        return ImageEnhance.Brightness(ImageEnhance.Color(image).enhance(0.35)).enhance(0.6)
    return image


def _play_mark(size: tuple[int, int], disabled: bool) -> Image.Image:
    mask = Image.new("L", (size[0] * 6, size[1] * 6))
    ImageDraw.Draw(mask).polygon(
        [(0, 0), (mask.width - 1, mask.height / 2), (0, mask.height - 1)], fill=255
    )
    colours = (theme.MUTED, theme.MUTED) if disabled else ("#f8dc8c", "#c98f35")
    return _metal(mask, *colours).resize(size, Image.Resampling.LANCZOS)


def _fading_line(height: int) -> Image.Image:
    """An upright line that fades out at both ends."""
    image = Image.new("RGBA", (1, height), _LINE)
    fade = Image.linear_gradient("L").point(lambda v: min(255, 5 * min(v, 255 - v)))
    image.putalpha(fade.resize((1, height)))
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
        self.panel = tab.panel
        parent.configure(fg_color=_GROUND)
        # The strip is a toolbar like the other tabs': notices are written on it.
        self.strip = ctk.CTkFrame(
            parent, height=STRIP_HEIGHT, fg_color=_GROUND, corner_radius=0
        )
        self.strip.pack(fill="x", padx=30)
        self.strip.pack_propagate(False)
        self.strip._canvas.bind("<Configure>", lambda _e: self.draw_strip(), add="+")
        self._notice_left: float | None = None

        self.canvas = canvas = tk.Canvas(
            parent, bg=_GROUND, bd=0, highlightthickness=0, relief=tk.FLAT, cursor="arrow"
        )
        canvas.pack(fill="both", expand=True)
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
        self._maps: dict[int, Image.Image | None] = {}
        self._pennants: dict[str, Image.Image] = {}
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
        self, box: Box, top: str = "#010f1b", bottom: str = "#010c17", edge: str = _LINE
    ) -> None:
        size, scale = (round(box[2] - box[0]), round(box[3] - box[1])), self.layout.scale
        photo = self._picture(
            ("panel", size, top, bottom, edge),
            lambda: _panel_image(size, scale, top, bottom, edge, True),
        )
        self.canvas.create_image(
            round(box[0]), round(box[1]), anchor="nw", image=photo, tags="board"
        )

    def _map(self, number: int) -> Image.Image | None:
        from ..panel import ASSET_DIR

        if number not in self._maps:
            self._maps[number] = None
            with contextlib.suppress(OSError), Image.open(
                ASSET_DIR / f"guess/map-{number}.jpg"
            ) as opened:
                self._maps[number] = opened.convert("RGB")
        return self._maps[number]

    def _card(self, box: Box, number: int, kind: str) -> None:
        size, scale = (round(box[2] - box[0]), round(box[3] - box[1])), self.layout.scale
        photo = self._picture(
            ("card", number, size, kind),
            lambda: _card_image(self._map(number), size, scale, kind, _MAP_TOPS[number - 1]),
        )
        self.canvas.create_image(
            round(box[0]), round(box[1]), anchor="nw", image=photo, tags="board"
        )

    def _press_button(
        self, key: object, x: float, y: float, size: tuple[float, float], text: str, kind: str,
        command: Callable[[], None] | None, letters: float = 22, *, play: bool = False,
    ) -> None:
        """A button centred on x, y; without a command it is drawn as disabled.
        ``play`` puts a play mark before the text."""
        whole = (round(size[0] * self.layout.scale), round(size[1] * self.layout.scale))

        def face(state: str) -> ImageTk.PhotoImage:
            return self._picture(
                ("button", whole, kind, state), lambda: _button(whole, kind, state)
            )

        state = "disabled" if command is None else "hover" if key == self._hover else "normal"
        item = self._image(x, y, face(state))
        font = self.panel._canvas_font(
            max(_SMALLEST_TEXT, round(letters * self.layout.scale)), weight="normal"
        )
        middle = x
        if play:
            mark = (max(9, round(letters * 0.66 * self.layout.scale)),
                    max(10, round(letters * 0.76 * self.layout.scale)))
            gap = letters * 0.72 * self.layout.scale if text else 0.0
            wide = mark[0] + gap + (self.panel._canvas_text_width(text, font) if text else 0)
            middle = x + (mark[0] + gap) / 2
            self._image(x - wide / 2 + mark[0] / 2, y, self._picture(
                ("play", mark, command is None), lambda: _play_mark(mark, command is None)
            ))
        self._write(
            middle, y, text, letters, theme.MUTED if command is None else theme.TEXT, font=font
        )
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
        line = height - _FOOTER_LINE
        self.canvas.create_line(14, line, width - 14, line, fill=_FAINT_LINE, tags="board")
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

    def _draw_card(self, box: Box, shown: game.Round) -> None:
        scale = self.layout.scale
        x = (box[0] + box[2]) / 2
        top = (box[1] + box[3] - _CARD[1] * scale) / 2  # the content, centred in the card
        playing = self.tab.game
        ours = playing is not None and shown is playing.current
        if shown.state == game.GUESSED:
            self._card(box, shown.number, "open")
            self._draw_open(x, top, box, shown)
        elif ours:
            self._card(box, shown.number, "current")
            self._draw_current(x, top, shown)
        else:
            self._card(box, shown.number, "locked" if playing is None else "waiting")
            self._pennant_at(x, top, str(shown.number))
            lock = (max(12, round(23 * scale)), max(16, round(30 * scale)))
            self._image(
                x, top + 289 * scale, self._picture(("lock", lock), lambda: _padlock(lock))
            )
            self._write(x, top + 324 * scale, "Locked", 24)
            if playing is not None:
                self._write(
                    x, top + 353 * scale, f"Unlocks after match {shown.number - 1}", 16,
                    theme.TEXT_SOFT,
                )
        self._draw_heading(x, top + 33 * scale, shown.number, _LINE if not ours else theme.GOLD)

    def _draw_heading(self, x: float, y: float, number: int, line: str) -> None:
        scale = self.layout.scale
        self._write(x, y, f"M A T C H   {number}", 19, _CREAM, bold=True)
        for side in (-1, 1):
            self.canvas.create_line(
                x + side * 81 * scale, y, x + side * 137 * scale, y, fill=line,
                width=max(1, round(1.5 * scale)), tags="board",
            )

    def _pennant_at(self, x: float, top: float, text: str) -> None:
        scale = self.layout.scale
        size = (round(_PENNANT[0] * scale), round(_PENNANT[1] * scale))
        if text not in self._pennants:
            self._pennants[text] = _pennant(text)
        photo = self._picture(
            ("pennant", size, text),
            lambda: self._pennants[text].resize(size, Image.Resampling.LANCZOS),
        )
        self._image(x, top + 161 * scale, photo)

    def _draw_current(self, x: float, top: float, shown: game.Round) -> None:
        """The match being guessed: who it is stays hidden."""
        scale, tab = self.layout.scale, self.tab
        self._pennant_at(x, top, "?")
        self._write(x, top + 288 * scale, "Target", 30, theme.GOLD_BRIGHT, bold=True)
        self._write(x, top + 319 * scale, "What is this player's MMR?", 18, theme.TEXT_SOFT)
        y, note = top + 379 * scale, top + 432 * scale
        if shown.state == game.FAILED:
            self._press_button(
                ("again", shown.number), x, y, (262, 57), "Try again", "blue",
                lambda: tab._prepare(shown), 25,
            )
            self._write(x, note, "No match could be found", 16, theme.LOSS)
        elif shown.state == game.READY:
            locked = self.panel._replay_actions_locked()
            self._press_button(
                ("play", shown.number), x, y, (262, 57),
                "Watch again" if shown.watched and not locked else "Watch", "green",
                None if locked else lambda: tab.watch(shown), 25, play=True,
            )
            text = (
                "Guess whenever you are ready" if shown.watched
                else "Opening the match in the game" if shown is tab.opening else "Ready to watch"
            )
            self._write(x, note, text, 16, theme.TEXT_SOFT)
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
            wide = min(450, 262 * scale)  # much larger than the file would blur
            photo = self._asset(f"flags/{flag}", (wide, wide * 208 / 336))
            self._image(x, top + 137 * scale, photo)
        else:
            self._write(x, top + 137 * scale, match.target.civilization or "?", 40)
        level = game.rank_level(match.target.rating)
        if level is not None:
            self._image(box[2] - 47 * scale, top + 54 * scale, self._league(level, 46 * scale))
        self._press_button(
            ("play", shown.number), box[0] + 47 * scale, top + 46 * scale, (46, 40), "",
            "green", None if panel._replay_actions_locked() else lambda: self.tab.watch(shown), 20,
            play=True,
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
            self._write(column, top + 307 * scale, name, 12, theme.TEXT_SOFT, bold=True)
            self._write(column, top + 335 * scale, f"{value:,}", 28, colour)
        if shown.points:
            self._image(x, top + 396 * scale, self._gold(f"{shown.points:,}", 56 * scale))
        else:
            self._write(x, top + 396 * scale, "0", 56, theme.LOSS, bold=True)
        self._write(x, top + 438 * scale, "points", 16, theme.TEXT_SOFT)

    def _shortened(self, name: str, font: ctk.CTkFont, room: float) -> str:
        while len(name) > 1 and self.panel._canvas_text_width(name, font) > room:
            name = name[:-2].rstrip() + "…" if name.endswith("…") else name[:-1] + "…"
        return name

    def _new_game_button(self, x: float, y: float, size: tuple[int, int], letters: int) -> None:
        self._press_button(
            "new", x, y, size, "New Game", "green",
            self.tab.new_game if self.tab.can_start else None, letters, play=True,
        )

    def _draw_guess(self) -> None:
        scale, bar = self.layout.scale, self.layout.bar
        x, top = (bar[0] + bar[2]) / 2, bar[1]
        self._panel(bar)
        left = bar[0] + 30 * scale
        self._write(
            left, top + 38 * scale, "TARGET'S MMR", 17, theme.GOLD_BRIGHT, bold=True, anchor="w"
        )
        self._write(
            left, top + 63 * scale, "Type a number or drag the marker", 16, theme.TEXT_SOFT,
            anchor="w",
        )
        middle = top + 46 * scale
        # the box and its button are the same size and meet in the middle of the bar
        wide, high = round(230 * scale), round(54 * scale)
        seam, upper = round(x), round(middle) - high // 2
        box = (seam - wide, upper, seam - 1, upper + high - 1)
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
            "guess", seam + wide // 2, upper + high // 2, (230, 54), "Lock in guess", "blue",
            self.tab.guess if self.tab.can_guess else None,
        )
        self._new_game_button(bar[2] - 122 * scale, middle, (184, 50), 21)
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
                self._write(x, line[3] + 28 * scale, f"{value:,}", 17, theme.TEXT_SOFT)
        self.canvas.create_line(
            0, 0, 0, 0, width=max(2, round(3 * scale)), tags=("board", "marker", "marker_pole")
        )
        self.canvas.create_polygon(
            0, 0, 0, 0, 0, 0, 0, 0, outline=theme.BG, width=2,
            tags=("board", "marker", "marker_head"),
        )
        self._place_marker()

    def _draw_banner(self) -> tuple[float, float]:
        """The bar when there is nothing to guess, with a large New Game."""
        scale, bar = self.layout.scale, self.layout.bar
        middle, tall = (bar[1] + bar[3]) / 2, round(104 * scale)
        self._panel(bar)
        for x in (bar[0] + 251 * scale, bar[2] - 341 * scale):
            self._image(x, middle, self._picture(("line", tall), lambda: _fading_line(tall)))
        self._new_game_button(bar[2] - 172 * scale, middle, (262, 57), 25)
        return (bar[0] + bar[2]) / 2, bar[1]

    def _draw_start(self) -> None:
        x, top = self._draw_banner()
        scale, bar = self.layout.scale, self.layout.bar
        self._image(
            bar[0] + 132 * scale, (bar[1] + bar[3]) / 2,
            self._asset("guess/swords.png", (132 * scale, 129 * scale)),
        )
        size = max(_SMALLEST_TEXT, round(20 * scale))
        self._image(x, top + 35 * scale, self._picture(
            ("title", size), lambda: _spaced_title("HOW TO PLAY", size)
        ))
        for index, line in enumerate(_INTRO):
            self._write(x, top + (72 + index * 31) * scale, line, 19)

    def _draw_result(self) -> None:
        x, top = self._draw_banner()
        scale, tab = self.layout.scale, self.tab
        self._write(
            x, top + 27 * scale, "★   NEW BEST SCORE   ★" if tab.new_best else "FINAL SCORE", 18,
            theme.GOLD_BRIGHT, bold=True,
        )
        self._image(x, top + 88 * scale, self._gold(f"{tab.game.score:,}", 84 * scale))
        most = f"of {game.MATCHES * game.MAX_POINTS:,}"
        if not tab.new_best:
            most += f"  •  Best {tab.record.best:,}"
        self._write(x, top + 152 * scale, most, 20, theme.TEXT_SOFT)
        bar = self.layout.bar
        prize = (
            self._asset("guess/trophy.png", (118 * scale, 150 * scale)) if tab.game.perfect
            else self._league(game.score_rank(tab.game.score), 100 * scale)
        )
        self._image(bar[0] + 132 * scale, (bar[1] + bar[3]) / 2, prize)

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
            0, STRIP_HEIGHT - 1, width, STRIP_HEIGHT - 1, fill=_LINE, tags="strip"
        )
        write(25, middle, "MATCH", 15, _CREAM, "w")
        for index in range(game.MATCHES):
            x, half = 131 + index * 61, 22
            shown = playing.rounds[index] if playing is not None else None
            done = shown is not None and shown.state == game.GUESSED
            now = shown is not None and shown is playing.current
            canvas.create_polygon(
                x, middle - half, x + half, middle, x, middle + half, x - half, middle,
                width=2 if done or now else 1,
                fill="#8a5f22" if done else "#0a2c57" if now else "#010812",
                outline=theme.GOLD_BRIGHT if done or now else _LINE, tags="strip",
            )
            write(x, middle, str(index + 1), 19,
                  theme.GOLD_BRIGHT if done or now else _CREAM, "center")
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
        for x, name, icon, value in (
            (width - 266, "SCORE", "score", score), (width - 96, "BEST", "best-score", best),
        ):
            photo = self._asset(f"guess/{icon}.png", (42, 42))
            if photo is not None:
                canvas.create_image(x - 68, middle, image=photo, tags="strip")
            write(x, middle - 14, name, 13, _CREAM, "center")
            if name == "BEST" and record.games:
                canvas.create_image(x, middle + 11, image=self._gold(value, 25), tags="strip")
            else:
                write(x, middle + 11, value, 25, theme.TEXT, "center")
        canvas.create_line(
            width - 212, middle - 15, width - 212, middle + 15, fill=_FAINT_LINE, tags="strip"
        )
