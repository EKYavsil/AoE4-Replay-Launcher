"""The country flags next to player names come with the application."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PIL import Image

from aoe4replay import panel

FLAGS = sorted((panel.ASSET_DIR / "countries").glob("*.png"))


def test_the_whole_set_is_there() -> None:
    assert len(FLAGS) > 240
    assert all(len(path.stem) == 2 and path.stem.isalpha() for path in FLAGS)


def test_every_flag_can_be_read() -> None:
    for path in FLAGS:
        with Image.open(path) as flag:
            flag.load()
            assert flag.width == 40


@pytest.mark.parametrize("country", ["tr", "DE", " gb "])
def test_a_country_code_finds_its_flag(country: str) -> None:
    asked: list[tuple] = []
    host = SimpleNamespace(
        _asset_image=lambda *a: asked.append(a), _canvas_photo=lambda *a: asked.append(a)
    )
    panel.Panel._country_image(host, country)
    panel.Panel._canvas_country_photo(host, country)
    name = f"countries/{country.strip().lower()}.png"
    assert asked == [(name, (24, 18))] * 2
    assert (panel.ASSET_DIR / name).is_file()


@pytest.mark.parametrize("country", ["", "zz", "unknown"])
def test_an_unknown_country_has_no_flag(country: str) -> None:
    assert not (panel.ASSET_DIR / panel._country_file(country)).is_file()
