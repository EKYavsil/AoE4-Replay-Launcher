"""Finding the Free Camera toggle and turning it off."""

from __future__ import annotations

from collections.abc import Iterator
from itertools import chain, count, repeat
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
        self.pointers: Iterator[int] = repeat(0)
        self.spoiled = 0  # clicks the viewer's mouse gets in the way of
        self.clicks: list[tuple[int, int]] = []

    def use_real_pixels(self) -> None: ...

    def in_front(self) -> int | None:
        return 7 if self.front else None

    def picture(self, _window: int) -> tuple[Image.Image, int, int]:
        return screen(1920, 1080, self.on), 100, 50

    def busy(self) -> bool:
        return self.held

    def pointer(self) -> tuple[int, int]:
        return next(self.pointers), 0

    def click(self, x: int, y: int) -> bool:
        if self.spoiled:
            self.spoiled -= 1
            return False
        self.clicks.append((x, y))
        if self.reacts:
            self.on = not self.on
        return True


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (("LOG_POLL", 0.01), ("LOOK_EVERY", 0.001), ("LOOK_FOR", 0.6),
                        ("STILL_FOR", 0.006), ("AFTER_CLICK", 0.001)):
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
    (Screen(on=True, reacts=False), STILL_ON, FreeCameraCloser.MAX_CLICKS),
], ids=["on", "off", "none", "stuck"])
def test_it_is_clicked_only_when_it_is_on(tmp_path, stand_in, result, clicks) -> None:
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == result
    assert len(stand_in.clicks) == clicks
    if clicks:
        assert stand_in.clicks[0] == (100 + 1880, 50 + 66)  # on the screen, not in the window


@pytest.mark.parametrize(("change", "result"), [
    ({"front": False}, NOT_FOUND),
    ({"held": True}, STILL_ON),
    ({"pointers": count()}, STILL_ON),
], ids=["behind", "held", "moving"])
def test_no_click_while_the_viewer_is_busy(tmp_path, change, result) -> None:
    stand_in = Screen(on=True)
    vars(stand_in).update(change)
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == result
    assert stand_in.clicks == []


def test_the_click_waits_until_the_mouse_rests(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(FreeCameraCloser, "LOOK_FOR", 20.0)  # ends as soon as it is off
    stand_in = Screen(on=True)
    stand_in.pointers = chain(range(20), repeat(20))
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == CLOSED
    assert len(stand_in.clicks) == 1
    assert next(stand_in.pointers) == 20


def test_clicks_the_viewer_got_in_the_way_of_are_tried_again(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(FreeCameraCloser, "LOOK_FOR", 20.0)  # ends as soon as it is off
    stand_in = Screen(on=True)
    stand_in.spoiled = FreeCameraCloser.MAX_CLICKS + 1  # they don't use up the clicks
    assert closer(tmp_path, stand_in, [])._turn_off(TEMPLATES) == CLOSED
    assert len(stand_in.clicks) == 1


class Mouse:
    """A stand-in for Windows' mouse; ``nudge`` is the viewer's own movement."""

    def __init__(self, nudge: int = 0) -> None:
        self.at = (400, 300)
        self.nudge = nudge
        self.buttons: list[int] = []

    def SetCursorPos(self, x: int, y: int) -> None:  # noqa: N802
        self.at = (x + self.nudge, y)
        self.nudge = 0

    def GetCursorPos(self, point) -> None:  # noqa: N802
        point._obj.x, point._obj.y = self.at

    def GetAsyncKeyState(self, _key: int) -> int:  # noqa: N802
        return 0

    def mouse_event(self, flag: int, *_rest: int) -> None:
        self.buttons.append(flag)


@pytest.mark.parametrize(("nudge", "buttons", "end"), [
    (0, [2, 4], (400, 300)), (2, [2, 4], (402, 300)), (60, [], (460, 300)),
])
def test_the_pointer_goes_back_and_a_moved_mouse_is_not_clicked(nudge, buttons, end) -> None:
    game_screen = freecamera.GameScreen()
    mouse = game_screen._user32 = Mouse(nudge)
    assert game_screen.click(1880, 66) is bool(buttons)
    assert mouse.buttons == buttons
    assert mouse.at == end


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
