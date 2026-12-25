"""Where the guessing game's cards, bar and slider go, and how the slider counts."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image, ImageFilter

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


@pytest.mark.parametrize("radius", [1, 2, 3, 6, 13])
def test_thickened_lettering_is_what_a_maximum_filter_gives(radius: int) -> None:
    mask = Image.new("L", (90, 70))
    mask.paste(Image.effect_noise((50, 30), 90), (20, 20))
    expected = mask.filter(ImageFilter.MaxFilter(radius * 2 + 1))
    assert panel._thickened(mask, radius).tobytes() == expected.tobytes()
