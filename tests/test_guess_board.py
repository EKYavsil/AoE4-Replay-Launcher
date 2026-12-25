"""Where the guessing game's cards, bar and slider go, and how the slider counts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image, ImageChops, ImageFilter, ImageOps

from aoe4replay import panel
from aoe4replay.guess import TAB_NAME, board, game

SIZES = [
    (1170, 470), (1366, 560), (1662, 726), (1910, 880), (2550, 1190), (3830, 1950), (1170, 1900),
]


@pytest.mark.parametrize(("width", "height"), SIZES)
def test_everything_fits_without_overlapping(width: int, height: int) -> None:
    placed = board.layout(width, height)
    assert len(placed.cards) == game.MATCHES
    for left, top, right, bottom in (*placed.cards, placed.bar, placed.slider):
        assert 0 <= left < right <= width
        assert 0 <= top < bottom <= height
    for before, after in zip(placed.cards, placed.cards[1:], strict=False):
        assert before[2] < after[0]
    for card in placed.cards:
        assert card[3] < placed.bar[1]
        assert card[3] - card[1] >= board._CARD[1] * placed.scale - 2
    assert placed.bar[0] < placed.slider[0]
    assert placed.slider[2] < placed.bar[2]
    assert placed.slider[3] + 40 * placed.scale < placed.bar[3]


def test_the_slider_and_the_number_agree() -> None:
    line = board.layout(1662, 726).slider
    for value in range(0, board.SLIDER_TOP + 1, board.SLIDER_STEP):
        assert board.slider_value(board.slider_x(value, line), line) == value


def test_the_slider_stops_at_its_ends() -> None:
    line = board.layout(1662, 726).slider
    assert board.slider_value(line[0] - 500, line) == 0
    assert board.slider_value(line[2] + 500, line) == board.SLIDER_TOP
    assert board.slider_x(game.GUESS_RANGE[1], line) == line[2]


@pytest.mark.parametrize("text", ["", "0", "1137", "4000"])
def test_digits_can_be_typed(text: str) -> None:
    assert board.typed_ok(text)


@pytest.mark.parametrize("text", ["a", "-1", "1 0", "1.5", "12345", "\u0661"])
def test_nothing_else_can_be_typed(text: str) -> None:
    assert not board.typed_ok(text)


def test_every_league_has_a_badge() -> None:
    for rating in range(0, 1700, 50):
        league, division = game.rank_level(rating).rsplit("_", 1)
        name = f"leagues/{panel.LEAGUE_IMAGES[league]}{division}.png"
        assert (panel.ASSET_DIR / name).is_file()


def test_the_perfect_games_trophy_is_there() -> None:
    assert (panel.ASSET_DIR / "guess/trophy.png").is_file()


def test_only_the_guessing_game_hides_the_replay_list() -> None:
    host = SimpleNamespace()
    shown = panel.Panel._replay_list_shown
    assert shown(host)
    for name in panel._TAB_ORDER:
        host._active_tab = name
        assert shown(host) is (name != TAB_NAME)


def _switched(start: str, name: str) -> list[str]:
    """What a tab switch does, in order."""
    steps: list[str] = []

    def tab(own: str) -> SimpleNamespace:
        return SimpleNamespace(
            pack=lambda **_k: steps.append(f"show {own}"),
            pack_forget=lambda: steps.append(f"hide {own}") if own == start else None,
        )

    host = SimpleNamespace(
        _active_tab=start, profile_tab=tab("Profile games"), custom_tab=tab("Custom games"),
        h2h_tab=tab("Head-to-head"), saved_tab=tab("Saved builds"), guess_tab=tab(TAB_NAME),
        _reference_layout_signature=start != TAB_NAME,
        update_idletasks=lambda: steps.append("settle"),
        _refresh_saved_builds=lambda: None, _draw_header_navigation=lambda: None,
        _place_notification_bar=lambda: None, _schedule_stable_snapshot=lambda _ms: None,
    )

    def lay_out() -> None:
        steps.append("lay out")
        host._reference_layout_signature = host._active_tab != TAB_NAME

    host._layout_reference_canvas = lay_out
    panel.Panel._switch_tab(host, name)
    return steps


@pytest.mark.parametrize(("start", "name"), [
    ("Profile games", TAB_NAME), (TAB_NAME, "Saved builds"),
])
def test_a_tab_is_shown_once_its_room_has_its_final_size(start: str, name: str) -> None:
    assert _switched(start, name) == [f"hide {start}", "lay out", "settle", f"show {name}"]


def test_tabs_of_the_same_size_switch_without_waiting() -> None:
    assert "settle" not in _switched("Profile games", "Custom games")


@pytest.mark.parametrize("radius", [1, 2, 3, 6, 13])
def test_thickened_lettering_is_what_a_maximum_filter_gives(radius: int) -> None:
    mask = Image.new("L", (90, 70))
    mask.paste(Image.effect_noise((50, 30), 90), (20, 20))
    expected = mask.filter(ImageFilter.MaxFilter(radius * 2 + 1))
    assert panel._thickened(mask, radius).tobytes() == expected.tobytes()


def test_every_picture_of_the_tab_is_there() -> None:
    for name in ("map-1.jpg", "map-2.jpg", "map-3.jpg", "swords.png", "score.png"):
        with Image.open(panel.ASSET_DIR / "guess" / name) as opened:
            opened.load()


@pytest.mark.parametrize("kind", ["locked", "waiting", "current", "open"])
@pytest.mark.parametrize("size", [(362, 307), (517, 477), (1207, 1441), (1251, 301)])
def test_a_card_has_the_same_frame_on_every_side(kind: str, size: tuple[int, int]) -> None:
    image = board._card_image(None, size, size[1] / 477, kind)
    assert image.size == size
    outline = image.getchannel("A")
    assert outline.getpixel((0, 0)) == 0  # stepped in at the corners
    assert outline.getpixel((size[0] // 2, size[1] // 2)) == 255
    for turned in (ImageOps.mirror(outline), ImageOps.flip(outline)):
        assert ImageChops.difference(outline, turned).getbbox() is None


def test_the_frame_lines_are_whole_on_both_sides() -> None:
    lines, _shape = board._fret((517, 477), 1.0, "#ffffff", 2, False)
    seen = lines.getchannel("A")
    for x in (100, 400):
        assert [seen.getpixel((x, y)) for y in (0, 1, 2)] == [255, 255, 0]
        assert [seen.getpixel((x, 476 - y)) for y in (0, 1, 2)] == [255, 255, 0]
