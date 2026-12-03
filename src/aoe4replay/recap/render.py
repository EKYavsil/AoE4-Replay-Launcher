"""Draw the recap's figures onto the card artwork, at the artwork's own size.

Layout coordinates are on a 448-unit-wide grid, scaled to each template. Text
uses fonts that ship with Windows: Segoe UI, and for player names in Chinese,
Japanese or Korean script, Microsoft YaHei or Malgun Gothic.
"""

from __future__ import annotations

import os
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from unicodedata import category, normalize

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .stats import MONTHS, Card, RatingPoint, Recap, YearMatchDetails, number
from .year_match import (
    CIV_GAMES,
    CIV_RATE,
    DATE,
    DURATION,
    ELO_GAINED,
    MAP,
    MAP_GAMES,
    MAP_RATE,
    MMR_GAP,
    MODE,
    OPPONENT_MMR,
    YOU,
    YOUR_MMR,
)

ASSETS = Path(__file__).with_name("assets")
TEMPLATES = ASSETS / "templates"
FLAGS = ASSETS / "flags"
RANK_ICONS = Path(__file__).resolve().parent.parent / "assets" / "leagues"
FONT_DIR = Path(os.environ.get("WINDIR") or r"C:\Windows") / "Fonts"
FONT_FILES = {
    # (script, bold): candidates in order of preference
    ("latin", False): ("segoeui.ttf", "arial.ttf"),
    ("latin", True): ("segoeuib.ttf", "arialbd.ttf"),
    ("hangul", False): ("malgun.ttf",),
    ("hangul", True): ("malgunbd.ttf", "malgun.ttf"),
    ("han", False): ("msyh.ttc", "YuGothR.ttc"),
    ("han", True): ("msyhbd.ttc", "msyh.ttc", "YuGothB.ttc"),
}
# The launcher's league art is named by short tier and division.
_TIER_FILES = {
    "conqueror": "conq",
    "diamond": "dia",
    "platinum": "plat",
    "gold": "gold",
    "silver": "silver",
    "bronze": "bronze",
}

WHITE = "#F6FAFF"
PALE_BLUE = "#C5DFFF"
DARK = "#102142"
QUICK_COLOR = "#FFCA7A"
MATCH_GOLD = "#F7CE78"
MATCH_CYAN = "#8CE6FC"
EMPTY = "—"
SHIFTED_CIVS = {
    "last4-scots": (144, 214, (292, 343, 395, 450)),
    "last4-jin_dynasty": (132, 214, (288, 341, 394, 452)),
    "last4-knights_templar": (140, 214, (288, 341, 394, 452)),
    "last4-vikings": (132, 214, (288, 341, 394, 452)),
}


def _script(text: str) -> str:
    for char in text:
        point = ord(char)
        if 0xAC00 <= point <= 0xD7AF or 0x1100 <= point <= 0x11FF or 0x3130 <= point <= 0x318F:
            return "hangul"
    if any("\u2e80" <= char <= "\uffef" for char in text):
        return "han"
    return "latin"


@lru_cache(maxsize=96)
def font(
    size: int, bold: bool = False, script: str = "latin"
) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in FONT_FILES[script, bold]:
        path = FONT_DIR / name
        if path.is_file():
            try:
                return ImageFont.truetype(str(path), size)
            except OSError:
                continue
    if script != "latin":
        return font(size, bold, "latin")
    return ImageFont.load_default(size)


@lru_cache(maxsize=2048)
def supported_glyph(char: str, script: str) -> bool:
    face = font(20, False, script)
    glyph, missing = face.getmask(char), face.getmask("\u0378")
    return glyph.size != missing.size or bytes(glyph) != bytes(missing)


def fitted_text(
    draw,
    position,
    text,
    width,
    size,
    *,
    bold=False,
    anchor="lt",
    color="#16212B",
    stroke_width=0,
    stroke_fill=None,
):
    text = " ".join(normalize("NFC", text).split())
    script = _script(text)
    visible = []
    base_visible = False
    for char in text:
        if category(char).startswith("M") and not base_visible:
            continue
        if char.isprintable() and (char.isascii() or supported_glyph(char, script)):
            visible.append(char)
            base_visible = not char.isspace()
        else:
            replacement = normalize("NFKC", char)
            base_visible = replacement.isascii() and replacement.isprintable()
            if base_visible:
                visible.append(replacement)
    if text:
        text = " ".join("".join(visible).split()) or EMPTY
    while size > 18 and draw.textlength(text, font=font(size, bold, script)) > width:
        size -= 2
    face = font(size, bold, script)
    if draw.textlength(text, font=face) > width:
        shortened = text
        while shortened and draw.textlength(shortened + "…", font=face) > width:
            shortened = shortened[:-1]
        text = shortened + "…"
    draw.text(
        position,
        text,
        font=face,
        fill=color,
        anchor=anchor,
        stroke_width=stroke_width,
        stroke_fill=stroke_fill,
    )


@lru_cache(maxsize=48)
def _load_icon(path: Path, size: tuple[int, int]) -> Image.Image | None:
    try:
        with Image.open(path) as source:
            icon = source.convert("RGBA")
            icon.thumbnail(size, Image.Resampling.LANCZOS)
            return icon
    except OSError:
        return None


def rank_icon_path(badge: str) -> Path:
    tier, _, division = badge.partition("_")
    return RANK_ICONS / f"{_TIER_FILES.get(tier, tier)}{division}.png"


class Canvas:
    """Use a 448-wide layout grid across the different source resolutions."""

    def __init__(self, image: Image.Image):
        self.image = image
        self.draw = ImageDraw.Draw(image)
        self.scale = image.width / 448

    def pixels(self, *coords):
        return tuple(round(value * self.scale) for value in coords)

    def text(self, x, y, value, width, size, *, color=WHITE, anchor="mm", bold=True, stroke=None):
        fitted_text(
            self.draw,
            self.pixels(x, y),
            value,
            round(width * self.scale),
            round(size * self.scale),
            bold=bold,
            anchor=anchor,
            color=color,
            stroke_width=round(self.scale / 2) if stroke else 0,
            stroke_fill=stroke,
        )

    def line(self, coords, color, width=1):
        self.draw.line(self.pixels(*coords), fill=color, width=max(1, round(width * self.scale)))

    def box(self, coords, fill, *, radius=0, outline=None):
        self.draw.rounded_rectangle(
            self.pixels(*coords),
            radius=round(radius * self.scale),
            fill=fill,
            outline=outline,
            width=max(1, round(self.scale)),
        )


def cover(canvas: Canvas, card: Card):
    icon_size = canvas.pixels(22, 22)
    for index, (y, (_, value)) in enumerate(
        zip((268, 319, 369, 419, 471), card.rows, strict=False)
    ):
        rank = card.rank_badges[index] if index < len(card.rank_badges) else None
        icon = _load_icon(rank_icon_path(rank), icon_size) if rank else None
        if icon is None:
            canvas.text(371, y, value, 84, 15, color="#FFF1C7")
            continue

        icon_x, center_y = canvas.pixels(339, y)
        canvas.image.paste(icon, (icon_x - icon.width // 2, center_y - icon.height // 2), icon)
        canvas.text(351, y, "-", 14, 15, color="#FFF1C7", anchor="lm")
        canvas.text(385.5, y, value, 54, 15, color="#FFF1C7")


def calendar(canvas: Canvas, card: Card):
    canvas.text(143, 171, card.hero, 190, 25, color=DARK)
    for y, (_, value) in zip((245, 283, 322), card.rows, strict=False):
        canvas.text(349, y, value, 119, 12)

    canvas.text(40, 370, "Games by month", 210, 15, anchor="lm")
    canvas.text(407, 370, card.caption, 123, 11, color=PALE_BLUE, anchor="rm")
    largest = max(card.bars, default=0)
    canvas.line((38, 482, 411, 482), "#5275A3")
    for index, (month, count) in enumerate(zip(MONTHS, card.bars, strict=False)):
        x = 54 + index * 31
        if count and largest:
            top = 482 - max(2, count / largest * 82)
            color = "#C8F661" if count == largest else "#79CBFF"
            canvas.box((x - 8, top, x + 8, 481), color, radius=2.5)
            canvas.text(x, top - 8, number(count), 30, 9.5, color=WHITE)
        canvas.text(x, 495, month, 29, 9.5, color=PALE_BLUE)


def game_time(canvas: Canvas, card: Card):
    canvas.text(139, 182, card.hero, 189, 46, color=DARK)
    for y, (_, value) in zip((284, 323, 362, 402, 442, 480), card.rows, strict=False):
        canvas.text(348, y, value, 116, 13.5)


def ranked_rows(canvas: Canvas, rows, centers, name_slot, value_slot, *, name_color=WHITE):
    name_x, name_width = name_slot
    value_x, value_width = value_slot
    for index, y in enumerate(centers):
        name, value = rows[index] if index < len(rows) else (EMPTY, EMPTY)
        canvas.text(name_x, y, name, name_width, 13.5, color=name_color)
        canvas.text(value_x, y, value, value_width, 11.5)


def best_value(canvas: Canvas, x, y, value, width):
    name, separator, rate = value.partition("\n")
    if separator:
        canvas.text(x, y - 5.5, name, width, 10.5)
        canvas.text(x, y + 5.5, rate, width, 9, color="#D4F88A")
    else:
        canvas.text(x, y, name, width, 10.5)


def civilizations(canvas: Canvas, card: Card):
    hero_x, hero_y, centers = SHIFTED_CIVS.get(card.template, (136, 200, (271, 322, 373, 426)))
    canvas.text(hero_x, hero_y, card.hero, 175, 21, color="#281B36")
    ranked_rows(canvas, card.rows[:-1], centers[:3], (188, 149), (352, 99), name_color="#241429")
    best_value(canvas, 352, centers[-1], card.rows[-1][1], 113)


def maps(canvas: Canvas, card: Card):
    canvas.text(222, 261, card.hero, 267, 23, color="#102D3D")
    ranked_rows(canvas, card.rows[:-1], (347, 394, 442), (155, 119), (362, 90))
    best_value(canvas, 358, 502, card.rows[-1][1], 96)


def countries(canvas: Canvas, card: Card):
    canvas.text(131, 145, card.hero, 123, 56, color=DARK)
    for y, (_, value) in zip((252, 297), card.rows[:2], strict=False):
        canvas.text(349, y, value, 116, 12.5)
    ranked_rows(canvas, card.rows[2:], (390, 425, 460), (180, 172), (352, 115))


def rivals(canvas: Canvas, card: Card):
    canvas.text(223, 210, card.hero, 360, 34, color="#3A101D")
    ranked_rows(canvas, card.rows, (351, 395, 439), (141, 128), (313, 185))


def teammates(canvas: Canvas, card: Card):
    canvas.text(222, 288, card.hero, 313, 21, color=DARK)
    ranked_rows(canvas, card.rows, (362, 404, 446, 488, 531), (155, 188), (336, 139))


def rank_chart(canvas: Canvas, monthly: tuple[RatingPoint | None, ...], top: int, color: str):
    left, right = 69, 408
    plot_top, bottom = top + 48, top + 133
    x_positions = [left + i * (right - left) / (len(MONTHS) - 1) for i in range(len(MONTHS))]
    for x, month in zip(x_positions, MONTHS, strict=True):
        canvas.text(x, top + 148, month, 28, 8.5, color=PALE_BLUE)

    points = [point for point in monthly if point is not None]
    if not points:
        canvas.text(224, top + 86, "No rating data", 306, 13, color=PALE_BLUE)
        canvas.text(362, top + 19, EMPTY, 92, 12)
        return

    last = points[-1]
    label = (
        f"QM {last.quick_mode} · {number(last.value)}"
        if last.quick_mode
        else f"Last {number(last.value)}"
    )
    canvas.text(362, top + 19, label, 92, 12)
    if any(point.quick_mode for point in points):
        canvas.text(277, top + 19, "● QM", 62, 10, color=QUICK_COLOR)
    values = [point.value for point in points]
    minimum, maximum = min(values), max(values)
    step = max(25, ((maximum - minimum + 149) // 150) * 50)
    padding = step // 4
    low = (minimum - padding) // step * step
    if minimum >= 0:
        low = max(0, low)
    high = (maximum + padding + step - 1) // step * step

    def y_position(value):
        return bottom - (value - low) * (bottom - plot_top) / (high - low)

    for value in range(low, high + 1, step):
        y = y_position(value)
        canvas.line((left, y, right, y), "#315B85", width=0.6)
        canvas.text(left - 7, y, number(value), 35, 8.5, color=PALE_BLUE, anchor="rm", bold=False)

    previous = None
    markers = []
    for x, point in zip(x_positions, monthly, strict=False):
        if point is None:
            previous = None
            continue
        y = y_position(point.value)
        point_color = QUICK_COLOR if point.quick_mode else color
        if previous is not None and previous[2] == point.leaderboard:
            canvas.line((*previous[:2], x, y), point_color, width=1.6)
        markers.append((x, y, point.value, point_color))
        previous = x, y, point.leaderboard
    for x, y, value, point_color in markers:
        canvas.box((x - 2.4, y - 2.4, x + 2.4, y + 2.4), point_color, radius=2.4)
        canvas.text(x, y - 7, number(value), 28, 8.5, color=point_color, stroke="#0B2B60")


def rank(canvas: Canvas, card: Card):
    for (_, values), top, color in zip(
        card.rank_series, (173, 348), ("#84DFFF", "#D8FA6B"), strict=False
    ):
        rank_chart(canvas, values, top, color)


@lru_cache(maxsize=32)
def civilization_flag(civ: str, size: tuple[int, int]) -> Image.Image | None:
    path = FLAGS / f"{civ}.png"
    if not civ or not path.is_file():
        return None
    try:
        with Image.open(path) as asset:
            return ImageOps.contain(asset.convert("RGBA"), size, method=Image.Resampling.LANCZOS)
    except OSError:
        return None


def year_match_header(canvas: Canvas, card: Card):
    for x, civ in zip((29.5, 421), card.civilization_flags, strict=False):
        flag = civilization_flag(civ, canvas.pixels(44, 52))
        if flag is not None:
            center_x, center_y = canvas.pixels(x, 121)
            canvas.image.paste(
                flag, (center_x - flag.width // 2, center_y - flag.height // 2), flag
            )
    values = dict(card.rows)
    canvas.text(122, 118.5, values.get(YOU, EMPTY), 90, 13, color=MATCH_CYAN)
    canvas.text(322, 118.5, card.hero, 92, 13)
    canvas.text(134.3, 140.5, values.get(YOUR_MMR, EMPTY), 50, 13, color=MATCH_CYAN)
    canvas.text(339.2, 140.5, values.get(OPPONENT_MMR, EMPTY), 50, 13)
    canvas.text(222, 145.7, values.get(MMR_GAP, EMPTY), 46, 13, color=MATCH_GOLD)
    for x, label in zip((81.3, 184, 284.5, 390.3), (MAP, MODE, DATE, DURATION), strict=True):
        canvas.text(x, 189.2, values.get(label, EMPTY), 64, 10.5)


def year_match_brief(canvas: Canvas, card: Card):
    year_match_header(canvas, card)
    values = dict(card.rows)
    for y, count, rate in (
        (271.2, MAP_GAMES, MAP_RATE),
        (365.8, CIV_GAMES, CIV_RATE),
    ):
        canvas.text(207.8, y, values.get(count, EMPTY), 106, 22, color=MATCH_CYAN)
        canvas.text(347.4, y, values.get(rate, EMPTY), 108, 22, color=MATCH_GOLD)
    canvas.text(276.4, 467.3, values.get(ELO_GAINED, EMPTY), 165, 25, color=MATCH_GOLD)


def year_match_scores(canvas: Canvas, details: YearMatchDetails):
    points = [point for series in details.scores for point in series]
    if not points:
        canvas.text(224, 423, "No score timeline", 345, 14, color=PALE_BLUE)
        return

    for series, label, x, color in zip(
        details.scores, ("You", "Opponent"), (313, 390), (MATCH_CYAN, MATCH_GOLD), strict=False
    ):
        if series:
            canvas.line((x - 26, 349, x - 16, 349), color, width=1.5)
            canvas.text(x, 349, label, 43, 9.5, color=color)

    end = max(1, details.duration, max(time for time, _ in points))
    peak = max(score for _, score in points)
    step = max(250, (peak + 999) // 1000 * 250)
    maximum = step * 4
    left, right, baseline, height = 62, 413, 483, 112
    for score in range(0, maximum + 1, step):
        y = baseline - score / maximum * height
        canvas.line((left, y, right, y), "#304863", width=0.65)
        canvas.text(left - 6, y, number(score), 36, 9, color=PALE_BLUE, anchor="rm")

    for series, color in zip(details.scores, (MATCH_CYAN, MATCH_GOLD), strict=False):
        xy = [
            (left + time / end * (right - left), baseline - score / maximum * height)
            for time, score in series
        ]
        if len(xy) > 1:
            canvas.line(tuple(coord for point in xy for coord in point), color, width=1.8)
        if xy:
            x, y = xy[-1]
            canvas.box((x - 2.2, y - 2.2, x + 2.2, y + 2.2), color, radius=2.2)

    for seconds, x in ((0, left), (end // 2, (left + right) / 2), (end, right)):
        minutes, remainder = divmod(seconds, 60)
        canvas.text(x, 496, f"{minutes}:{remainder:02}", 55, 9, color=PALE_BLUE)


def year_match_detail(canvas: Canvas, card: Card):
    year_match_header(canvas, card)
    details = card.year_match
    if details is None:
        return
    slots = (
        (102, 232.3),
        (239, 232.3),
        (384, 232.3),
        (100.6, 275.4),
        (239.3, 275.4),
        (380.6, 275.4),
        (100.7, 318.3),
        (243.3, 318.3),
        (384.2, 318.3),
    )
    for (x, y), (_, value) in zip(slots, details.stats, strict=False):
        canvas.text(x, y, value, 72, 11.5, color=MATCH_CYAN)
    year_match_scores(canvas, details)


DRAW_CARD = {
    "last1": cover,
    "last2": calendar,
    "last3": game_time,
    "last5": maps,
    "last6": countries,
    "last7": rivals,
    "last8": teammates,
    "last9": rank,
    "last10-brief": year_match_brief,
    "last10-detail": year_match_detail,
}
# A civilization page whose civ has no artwork of its own.
FALLBACK_CIV_TEMPLATE = "last4-english"


def template_for(card: Card) -> str:
    template = card.template or ""
    if template.startswith("last4-") or not template:
        if (TEMPLATES / f"{template}.webp").is_file():
            return template
        return FALLBACK_CIV_TEMPLATE
    return template


def render_card(card: Card) -> Image.Image:
    template = template_for(card)
    with Image.open(TEMPLATES / f"{template}.webp") as original:
        image = original.convert("RGB")
    canvas = Canvas(image)
    if template.startswith("last4-"):
        civilizations(canvas, card)
    else:
        DRAW_CARD[template](canvas, card)
    return image


def jpeg_bytes(image: Image.Image) -> bytes:
    output = BytesIO()
    image.save(output, format="JPEG", quality=92, subsampling=0, optimize=True)
    return output.getvalue()


def render_cards(recap: Recap) -> tuple[Image.Image, ...]:
    return tuple(render_card(card) for card in recap.cards)
