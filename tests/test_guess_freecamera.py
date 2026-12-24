"""Finding the Free Camera toggle and turning it off."""

from __future__ import annotations

from pathlib import Path

import pytest
from PIL import Image

from aoe4replay.guess import freecamera
from aoe4replay.guess.freecamera import (
    ALREADY_OFF,
    CLOSED,
    NOT_FOUND,
    STILL_ON,
    STOPPED,
    FreeCameraCloser,
)

TEMPLATES = freecamera._templates()
find_toggle = freecamera.find_toggle  # the real one; the tests below stand in for it


def screen(width: int, height: int, on: bool | None, interface: float = 1.0) -> Image.Image:
    """A made-up game picture, with the toggle where the game would put it."""
    picture = Image.effect_noise((width, height), 60).convert("RGB")
    if on is not None:
        scale = height / 2160 * interface
        size = (round(116 * scale), round(68 * scale))
        toggle = TEMPLATES[on].resize(size, Image.Resampling.BILINEAR)
        picture.paste(toggle, (round(width - 138 * scale), round(99 * scale)))
    return picture


@pytest.mark.parametrize("on", [True, False])
@pytest.mark.parametrize(("width", "height", "interface"), [
    (1920, 1080, 1.0), (3840, 2160, 1.0), (2560, 1440, 1.25), (3440, 1440, 0.75),
    (1920, 1200, 1.5),
])
def test_the_toggle_is_found_at_any_size(width, height, interface, on) -> None:
    found = find_toggle(screen(width, height, on, interface), TEMPLATES)
    scale = height / 2160 * interface
    assert found is not None
    assert found.on is on
    assert abs(found.x - (width - 80 * scale)) < 12 * scale
    assert abs(found.y - 133 * scale) < 12 * scale


@pytest.mark.parametrize("picture", [
    screen(1920, 1080, None), Image.new("RGB", (1920, 1080)), Image.new("RGB", (3, 2)),
])
def test_nothing_is_found_where_there_is_no_toggle(picture: Image.Image) -> None:
    assert find_toggle(picture, TEMPLATES) is None


class Screen:
    """A stand-in for the game's window."""

    def __init__(self, on: bool | None = True, reacts: bool = True) -> None:
        self.on = on
        self.reacts = reacts
        self.front = True
        self.held = False
        self.clicks: list[tuple[int, int]] = []

    def use_real_pixels(self) -> None: ...

    def in_front(self) -> int | None:
        return 7 if self.front else None

    def picture(self, _window: int) -> tuple[Image.Image, int, int]:
        return screen(1920, 1080, self.on), 100, 50

    def busy(self) -> bool:
        return self.held

    def click(self, x: int, y: int) -> None:
        self.clicks.append((x, y))
        if self.reacts:
            self.on = not self.on


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (("LOG_POLL", 0.01), ("LOOK_EVERY", 0.001), ("LOOK_FOR", 0.6),
                        ("AFTER_CLICK", 0.001)):
        monkeypatch.setattr(FreeCameraCloser, name, value)

    def quick_find(picture: Image.Image, _templates: object) -> freecamera.Toggle | None:
        # The real search is tested above; here only what is done with its answer.
        spot = picture.crop((1851, 50, 1909, 84)).resize(freecamera._SAMPLE)
        for on, template in TEMPLATES.items():
            if freecamera.ImageStat.Stat(
                freecamera.ImageChops.difference(spot, template)
            ).mean[0] < 25:
                return freecamera.Toggle(on, 1880, 66, 1.0)
        return None

    monkeypatch.setattr(freecamera, "find_toggle", quick_find)


def closer(tmp_path: Path, stand_in: Screen, results: list[str]) -> FreeCameraCloser:
    return FreeCameraCloser(tmp_path / "warnings.log", results.append, stand_in)


@pytest.mark.parametrize(("stand_in", "result", "clicks"), [
    (Screen(on=True), CLOSED, 1),
    (Screen(on=False), ALREADY_OFF, 0),
    (Screen(on=None), NOT_FOUND, 0),
    (Screen(on=True, reacts=False), STILL_ON, 2),
], ids=["on", "off", "none", "stuck"])
def test_it_is_clicked_only_when_it_is_on(tmp_path, stand_in, result, clicks) -> None:
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == result
    assert len(stand_in.clicks) == clicks
    if clicks:
        assert stand_in.clicks[0] == (100 + 1880, 50 + 66)  # on the screen, not in the window


@pytest.mark.parametrize("change", [{"front": False}, {"held": True}])
def test_no_click_while_another_window_is_in_front_or_a_key_is_held(tmp_path, change) -> None:
    stand_in = Screen(on=True)
    vars(stand_in).update(change)
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == NOT_FOUND
    assert stand_in.clicks == []


def test_it_waits_for_the_match_of_the_session_just_launched(tmp_path: Path) -> None:
    log = tmp_path / "warnings.log"
    log.write_text("old session\n", encoding="utf-8")
    results: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), results)
    with log.open("a", encoding="utf-8") as fh:
        fh.write("GAME -- Starting mission: left over\n")
    assert waiting._tail.poll()[0] is False
    log.write_text("new\nGAME -- Starting mission: map\n", encoding="utf-8")
    waiting._run()
    assert results == [CLOSED]


def test_a_replay_that_ends_first_stops_the_wait(tmp_path: Path) -> None:
    results: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), results)
    waiting.stop()
    waiting._run()
    assert results == [STOPPED]


def test_a_failure_is_reported_as_not_found(tmp_path, monkeypatch) -> None:
    results: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), results)

    def broken() -> bool:
        raise OSError("no log")

    monkeypatch.setattr(waiting, "_wait_for_match", broken)
    waiting._run()
    assert results == [NOT_FOUND]
