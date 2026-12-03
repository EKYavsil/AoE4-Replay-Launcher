from dataclasses import replace
from datetime import UTC, datetime

import pytest
from PIL import Image

from aoe4replay.recap import render, stats, year_match

from .games import ME, year_of_games

END = datetime(2027, 1, 1, tzinfo=UTC)


def full_recap(summary=None):
    base = stats.build_recap(ME, year_of_games(), END, tz=UTC)
    return year_match.append_year_match(base, ME, summary)


def test_every_template_the_cards_can_name_is_shipped():
    names = {
        "last1",
        "last2",
        "last3",
        "last5",
        "last6",
        "last7",
        "last8",
        "last9",
        "last10-brief",
        "last10-detail",
    }
    names |= {f"last4-{civ}" for civ in stats.CIV_NAMES}
    missing = [name for name in sorted(names) if not (render.TEMPLATES / f"{name}.webp").is_file()]
    assert missing == []


def test_every_civ_has_a_flag():
    assert [civ for civ in stats.CIV_NAMES if not (render.FLAGS / f"{civ}.png").is_file()] == []


def test_every_rank_badge_has_league_art():
    badges = {badge for _, badge in stats.RANK_POINT_TIERS}
    assert [b for b in sorted(badges) if not render.rank_icon_path(b).is_file()] == []


def test_ten_pages_at_the_artworks_own_size():
    recap = full_recap()
    images = render.render_cards(recap)
    assert len(images) == 10
    for card, image in zip(recap.cards, images, strict=True):
        with Image.open(render.TEMPLATES / f"{render.template_for(card)}.webp") as template:
            assert image.size == template.size
        assert image.mode == "RGB"


def test_the_detail_page_renders_with_a_summary():
    base = stats.build_recap(ME, year_of_games(), END, tz=UTC)
    data = {
        "gameId": base.match.game_id,
        "duration": 600,
        "players": [
            {
                "profileId": ME,
                "apm": 90,
                "resources": {"timestamps": [0, 300, 600], "total": [0, 800, 2400]},
            }
        ],
    }
    recap = year_match.append_year_match(base, ME, data)
    assert recap.cards[-1].template == "last10-detail"
    assert render.render_card(recap.cards[-1]).size == (1122, 1402)


def test_drawing_changes_the_artwork():
    card = full_recap().cards[0]
    with Image.open(render.TEMPLATES / "last1.webp") as template:
        blank = template.convert("RGB")
    assert render.render_card(card).tobytes() != blank.tobytes()


def test_a_civ_without_artwork_falls_back():
    card = replace(full_recap().cards[3], template="last4-a_future_civ")
    assert render.template_for(card) == render.FALLBACK_CIV_TEMPLATE
    assert render.render_card(card).size == (1122, 1402)
    assert render.template_for(replace(card, template="")) == render.FALLBACK_CIV_TEMPLATE


@pytest.mark.parametrize(
    "text, script",
    [
        ("Name", "latin"),
        ("Zoë Ångström", "latin"),
        ("公主病", "han"),
        ("ゆう", "han"),
        ("한국", "hangul"),
    ],
)
def test_scripts_pick_a_font_family(text, script):
    assert render._script(text) == script
    assert render.font(20, True, script) is not None


def test_long_text_is_shortened_to_fit():
    image = Image.new("RGB", (400, 100))
    draw = render.ImageDraw.Draw(image)
    render.fitted_text(draw, (0, 0), "W" * 200, 100, 30)
    # Nothing is drawn past the width given.
    assert image.crop((110, 0, 400, 100)).getbbox() is None


def test_jpeg_bytes():
    data = render.jpeg_bytes(Image.new("RGB", (10, 10)))
    assert data[:3] == b"\xff\xd8\xff"
