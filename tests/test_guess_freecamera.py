"""Setting the replay up: Free Camera off and one step faster."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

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
# The real ones; the tests below stand in for them.
find_toggle, says_1x = freecamera.find_toggle, freecamera.says_1x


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
    assert abs(found.plus[0] - (width - 57 * scale)) < 12 * scale
    assert abs(found.plus[1] - 426 * scale) < 20 * scale


@pytest.mark.parametrize("picture", [
    screen(1920, 1080, None), Image.new("RGB", (1920, 1080)), Image.new("RGB", (3, 2)),
])
def test_nothing_is_found_where_there_is_no_toggle(picture: Image.Image) -> None:
    assert find_toggle(picture, TEMPLATES) is None


@pytest.mark.parametrize("scale", [0.35, 0.5, 0.67, 1.0, 1.5])
def test_only_the_normal_speed_is_taken_for_it(scale: float) -> None:
    one = freecamera._normal_speed()
    toggle = freecamera.Toggle(False, round(600 * scale), round(100 * scale), 1.0, scale)
    left, top, right, bottom = (
        round(600 * scale + 80 * scale - 230 * scale), round(369 * scale),
        round(600 * scale + 80 * scale - 199 * scale), round(417 * scale),
    )
    with Image.open(freecamera.ASSETS / "speed-1.png") as source:
        digit = source.convert("RGB").resize((right - left, bottom - top))
    panel = Image.new("RGB", (round(700 * scale), round(500 * scale)), digit.getpixel((0, 0)))
    assert not says_1x(panel, toggle, one)
    panel.paste(digit, (left, top))
    assert says_1x(panel, toggle, one)
    panel.paste(digit.transpose(Image.Transpose.ROTATE_90).resize(digit.size), (left, top))
    assert not says_1x(panel, toggle, one)
    assert not says_1x(Image.new("RGB", (40, 30)), toggle, one)


TOGGLE, PLUS = (100 + 1880, 50 + 66), (100 + 1892, 50 + 212)  # on the screen


class Screen:
    """A stand-in for the game's window."""

    def __init__(self, on: bool | None = True, reacts: bool = True) -> None:
        self.on = on
        self.speed = 1
        self.reacts = reacts
        self.front = True
        self.held = False
        self.spoiled = 0  # clicks the viewer gets in the way of
        self.missed = 0   # presses of + that land beside it
        self.clicks: list[tuple[int, int]] = []

    def use_real_pixels(self) -> None: ...

    def in_front(self) -> int | None:
        return 7 if self.front else None

    def picture(self, _window: int) -> tuple[Image.Image, int, int]:
        shown = Image.new("RGB", (1920, 1080))
        shown.info.update(on=self.on, speed=self.speed)
        return shown, 100, 50

    def busy(self) -> bool:
        return self.held

    def click(self, spots: list[tuple[int, int]]) -> int:
        if self.spoiled:
            self.spoiled -= 1
            return 0
        self.clicks += spots
        if self.reacts:
            self.on = self.on is not (TOGGLE in spots)
            if PLUS in spots and self.missed:
                self.missed -= 1
            elif PLUS in spots:
                self.speed *= 2
        return len(spots)


@pytest.fixture(autouse=True)
def _quick(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in (("LOG_POLL", 0.01), ("LOOK_EVERY", 0.001), ("LOOK_FOR", 0.6),
                        ("LOOK_AGAIN", 0.001), ("AFTER_CLICK", 0.001), ("SETTLE", 0.0)):
        monkeypatch.setattr(FreeCameraCloser, name, value)

    # The real search is tested above; here only what is done with its answer.
    def quick_find(picture: Image.Image, _templates: object) -> freecamera.Toggle | None:
        on = picture.info["on"]
        return None if on is None else freecamera.Toggle(on, 1880, 66, 1.0, 0.5)

    monkeypatch.setattr(freecamera, "find_toggle", quick_find)
    monkeypatch.setattr(
        freecamera, "says_1x", lambda picture, _toggle, _one: picture.info["speed"] == 1
    )


def closer(tmp_path: Path, stand_in: Screen, events: list[str]) -> FreeCameraCloser:
    return FreeCameraCloser(
        tmp_path / "warnings.log", lambda: events.append("started"), lambda: True, stand_in
    )


def set_up(tmp_path: Path, stand_in: Screen) -> str:
    return closer(tmp_path, stand_in, [])._set_up(TEMPLATES)


@pytest.mark.parametrize(("stand_in", "result", "clicks"), [
    (Screen(on=True), CLOSED, [TOGGLE, PLUS]),
    (Screen(on=False), ALREADY_OFF, [PLUS]),
    (Screen(on=None), NOT_FOUND, []),
], ids=["on", "off", "none"])
def test_the_camera_is_closed_and_the_speed_raised_once(
    tmp_path, stand_in, result, clicks
) -> None:
    assert set_up(tmp_path, stand_in) == result
    assert stand_in.clicks == clicks
    assert stand_in.speed == (2 if clicks else 1)


def test_a_toggle_that_does_not_react_is_given_up(tmp_path: Path) -> None:
    stand_in = Screen(reacts=False)
    assert set_up(tmp_path, stand_in) == STILL_ON
    assert stand_in.clicks.count(TOGGLE) == FreeCameraCloser.MAX_CLICKS
    assert stand_in.clicks.count(PLUS) == FreeCameraCloser.MAX_CLICKS


@pytest.mark.parametrize("missed", [1, 3])
def test_the_speed_is_tried_again_until_it_changed(tmp_path: Path, missed: int) -> None:
    stand_in = Screen(on=True)
    stand_in.missed = missed
    assert set_up(tmp_path, stand_in) == CLOSED
    assert stand_in.clicks == [TOGGLE, PLUS] + [PLUS] * missed
    assert stand_in.speed == 2


def test_a_speed_that_does_not_change_is_given_up(tmp_path: Path) -> None:
    stand_in = Screen(on=True)
    stand_in.missed = 99
    assert set_up(tmp_path, stand_in) == CLOSED
    assert stand_in.clicks.count(PLUS) == FreeCameraCloser.MAX_CLICKS


@pytest.mark.parametrize(("on", "result", "clicks"), [
    (True, CLOSED, [TOGGLE]), (False, ALREADY_OFF, []),
])
def test_later_in_the_match_the_speed_is_left_alone(
    tmp_path, monkeypatch, on, result, clicks
) -> None:
    monkeypatch.setattr(FreeCameraCloser, "FASTER_WITHIN", 0.0)
    stand_in = Screen(on=on)
    assert set_up(tmp_path, stand_in) == result
    assert stand_in.clicks == clicks


def test_no_click_while_the_viewer_is_busy(tmp_path: Path) -> None:
    stand_in = Screen(on=True)
    stand_in.held = True
    assert set_up(tmp_path, stand_in) == STILL_ON
    assert stand_in.clicks == []


def test_time_away_from_the_game_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FreeCameraCloser, "LOOK_FOR", 0.1)
    monkeypatch.setattr(FreeCameraCloser, "FASTER_WITHIN", 0.1)
    stand_in = Screen(on=True)
    stand_in.front = False
    threading.Timer(0.4, setattr, (stand_in, "front", True)).start()
    assert set_up(tmp_path, stand_in) == CLOSED
    assert stand_in.clicks == [TOGGLE, PLUS]


def test_the_game_is_given_a_moment_after_the_viewer_comes_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Drowsy(Screen):
        """Misses clicks for a while after it came to the front."""

        def come_back(self) -> None:
            self.awake = time.monotonic() + 0.1
            self.front = True

        def click(self, spots: list[tuple[int, int]]) -> int:
            if time.monotonic() < self.awake:
                self.clicks += spots
                return len(spots)
            return super().click(spots)

    monkeypatch.setattr(FreeCameraCloser, "SETTLE", 0.25)
    stand_in = Drowsy(on=True)
    stand_in.front = False
    threading.Timer(0.05, stand_in.come_back).start()
    assert set_up(tmp_path, stand_in) == CLOSED
    assert stand_in.clicks == [TOGGLE, PLUS]
    assert stand_in.speed == 2


def test_a_replay_that_ends_behind_other_windows_is_left_alone(tmp_path: Path) -> None:
    stand_in = Screen(on=True)
    stand_in.front = False
    waiting = closer(tmp_path, stand_in, [])
    threading.Timer(0.1, waiting.stop).start()
    assert waiting._set_up(TEMPLATES) == STOPPED
    assert stand_in.clicks == []


def test_clicks_the_viewer_got_in_the_way_of_are_tried_again(tmp_path: Path) -> None:
    stand_in = Screen(on=True)
    stand_in.spoiled = FreeCameraCloser.MAX_CLICKS + 1  # they don't use up the clicks
    assert set_up(tmp_path, stand_in) == CLOSED
    assert stand_in.clicks == [TOGGLE, PLUS]


class Mouse:
    """A stand-in for Windows' mouse, moved by the viewer all the time."""

    def __init__(self, held_after: int | None = None) -> None:
        self.at = (400, 300)
        self.held_after = held_after  # clicks until the viewer presses something
        self.pressed: list[tuple[int, tuple[int, int]]] = []
        self.limits = self.whole = (0, 0, 3840, 2160)

    def move(self, x: int, y: int) -> None:
        left, top, right, bottom = self.limits
        self.at = (min(max(self.at[0] + x, left), right - 1),
                   min(max(self.at[1] + y, top), bottom - 1))

    def GetClipCursor(self, rect) -> None:  # noqa: N802
        box = rect._obj
        box.left, box.top, box.right, box.bottom = self.limits

    def ClipCursor(self, rect) -> None:  # noqa: N802
        box = rect._obj
        self.limits = (box.left, box.top, box.right, box.bottom)
        self.move(0, 0)

    def SetCursorPos(self, x: int, y: int) -> None:  # noqa: N802
        self.at = (x, y)

    def GetCursorPos(self, point) -> None:  # noqa: N802
        point._obj.x, point._obj.y = self.at

    def GetAsyncKeyState(self, _key: int) -> int:  # noqa: N802
        return -1 if len(self.pressed) // 2 == self.held_after else 0

    def mouse_event(self, flag: int, *_rest: int) -> None:
        self.pressed.append((flag, self.at))


@pytest.mark.parametrize(("held_after", "spots"), [(None, 2), (1, 1), (0, 0)])
def test_the_pointer_is_held_on_each_button_and_goes_back(
    monkeypatch: pytest.MonkeyPatch, held_after: int | None, spots: int
) -> None:
    game_screen = freecamera.GameScreen()
    mouse = game_screen._user32 = Mouse(held_after)
    now = [0.0]
    moved: list[tuple[int, int]] = []

    def sleep(seconds: float) -> None:
        now[0] += seconds
        mouse.move(30, 9)
        moved.append(mouse.at)

    monkeypatch.setattr(
        freecamera, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep)
    )
    places = [(1880, 66), (1892, 212)]
    assert game_screen.click(places) == spots
    assert mouse.pressed == [(flag, at) for at in places[:spots] for flag in (2, 4)]
    assert set(moved) <= set(places)  # it never got off the button
    assert mouse.at == (400, 300)
    assert mouse.limits == mouse.whole
    assert now[0] < 0.6


def test_it_waits_for_the_match_of_the_session_just_launched(tmp_path: Path) -> None:
    log = tmp_path / "warnings.log"
    log.write_text("old session\n", encoding="utf-8")
    events: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), events)
    with log.open("a", encoding="utf-8") as fh:
        fh.write("GAME -- Starting mission: left over\n")
    assert waiting._tail.poll()[0] is False
    log.write_text("new\nGAME -- Starting mission: map\n", encoding="utf-8")
    assert waiting._work() == CLOSED
    assert events == ["started"]


def test_a_match_the_log_says_nothing_about_counts_as_started_in_the_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FreeCameraCloser, "SURELY_STARTED", 0.05)
    started: list[float] = []
    waiting = closer(tmp_path, Screen(on=True), [])
    began = time.monotonic()
    waiting._on_started = lambda: started.append(time.monotonic() - began)
    threading.Timer(0.3, waiting.stop).start()
    assert waiting._wait_for_match() is False
    assert len(started) == 1
    assert started[0] >= 0.05


def test_the_wait_for_a_silent_log_begins_when_the_game_opens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(FreeCameraCloser, "SURELY_STARTED", 0.05)
    events: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), events)
    waiting._game_runs = lambda: False  # Steam is still updating it
    threading.Timer(0.3, waiting.stop).start()
    assert waiting._wait_for_match() is False
    assert events == []


@pytest.mark.parametrize("at_once", [True, False], ids=["one look", "two looks"])
def test_a_game_closed_while_loading_never_started_the_match(
    tmp_path: Path, at_once: bool
) -> None:
    log = tmp_path / "warnings.log"
    log.write_text("old session\n", encoding="utf-8")
    events: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), events)
    start = "GAME -- Starting mission: map\n"
    log.write_text(
        "new\n[GameApp] Requesting game quit with reason: Presentation\n"
        + (start if at_once else ""), encoding="utf-8",
    )
    if not at_once:
        def finish_loading() -> None:
            with log.open("a", encoding="utf-8") as fh:
                fh.write(start)

        threading.Timer(0.1, finish_loading).start()
        threading.Timer(0.4, waiting.stop).start()
    assert waiting._work() == STOPPED
    assert events == []


def test_a_replay_that_ends_first_stops_the_wait(tmp_path: Path) -> None:
    events: list[str] = []
    waiting = closer(tmp_path, Screen(on=True), events)
    waiting.stop()
    assert waiting._work() == STOPPED
    assert events == []


def test_a_failure_only_goes_to_the_log(tmp_path, monkeypatch, caplog) -> None:
    waiting = closer(tmp_path, Screen(on=True), [])

    def broken() -> bool:
        raise OSError("no log")

    monkeypatch.setattr(waiting, "_wait_for_match", broken)
    waiting._run()
    assert "Free Camera could not be checked" in caplog.text
