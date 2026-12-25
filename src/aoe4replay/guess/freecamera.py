"""Set the replay up: Free Camera off, so the viewer sees what Target looked at,
and one step faster than the 1x it starts at.

The game always starts a replay like that and offers no setting, launch option
or dependable key for either. What it does have is a replay panel with both
buttons, glued to the top right corner of the screen: only its size changes,
with the resolution and the player's interface scale. So the Free Camera toggle
is looked for in a picture of the game's own window, over every size it can
have; it also tells where the + button of the speed is.

Anything in doubt means no click at all: the game not in front, a key or mouse
button held down, or a toggle that isn't recognised twice in a row. Once the
toggle was seen off it is the viewer's, and + is pressed again only while the
panel still says 1X.
"""

from __future__ import annotations

import ctypes
import logging
import os
import threading
import time
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path

from PIL import Image, ImageChops, ImageGrab, ImageStat

from .. import gamelog, launch

log = logging.getLogger(__name__)

ASSETS = Path(__file__).parent.parent / "assets" / "guess"

# The toggle in a 3840x2160 picture at interface scale 100 %.
_REFERENCE_HEIGHT = 2160
_FROM_RIGHT, _FROM_TOP = 80, 133   # its centre, from the top right corner
_HALF_WIDTH, _HALF_HEIGHT = 58, 34
_SAMPLE = (58, 34)                 # both pictures are compared at this size
_SCALES = [step / 100 for step in range(40, 202)]
_FINE = (0.985, 0.99, 0.995, 1.0, 1.005, 1.01, 1.015)
# Mean difference per channel. The toggle itself scores below 12 at any size;
# everything else, a dimmed or covered panel included, scores well above.
_LIMIT = 14.0
# The + button of the same panel, given like the toggle.
_PLUS_FROM_RIGHT, _PLUS_FROM_TOP = 57, 426
# The digit of the speed next to it: left, top, right, bottom, given the same way.
_DIGIT = (230, 402, 199, 450)
_DIGIT_SAMPLE = (10, 16)
# Mean difference from a 1: about 10 at the smallest sizes, 35 for other digits.
_DIGIT_LIMIT = 18.0

_MATCH_STARTED = "GAME -- Starting mission:"

# What became of it.
CLOSED = "closed"            # it was on; now it is off
ALREADY_OFF = "already_off"
STILL_ON = "still_on"        # recognised, but it could not be turned off
NOT_FOUND = "not_found"      # never recognised: nothing was clicked
STOPPED = "stopped"          # the replay ended first


@dataclass(frozen=True)
class Toggle:
    on: bool
    x: int  # centre, in the picture
    y: int
    score: float
    scale: float = 1.0

    @property
    def plus(self) -> tuple[int, int]:
        """The button that makes the replay faster."""
        return (
            round(self.x + (_FROM_RIGHT - _PLUS_FROM_RIGHT) * self.scale),
            round(self.y + (_PLUS_FROM_TOP - _FROM_TOP) * self.scale),
        )


def _templates() -> dict[bool, Image.Image]:
    found = {}
    for on, name in ((True, "free-camera-on.png"), (False, "free-camera-off.png")):
        with Image.open(ASSETS / name) as source:
            found[on] = source.convert("RGB").resize(_SAMPLE, Image.Resampling.BILINEAR)
    return found


def _normal_speed() -> Image.Image:
    with Image.open(ASSETS / "speed-1.png") as source:
        return source.convert("L").resize(_DIGIT_SAMPLE, Image.Resampling.BILINEAR)


def says_1x(picture: Image.Image, toggle: Toggle, one: Image.Image) -> bool:
    """Whether the panel the toggle belongs to shows the speed a replay starts at."""
    left, top, right, bottom = _DIGIT
    shifts = [step * toggle.scale for step in (-4, -2, 0, 2, 4)]

    def difference(dx: float, dy: float) -> float:
        box = (
            toggle.x + (_FROM_RIGHT - left) * toggle.scale + dx,
            toggle.y + (top - _FROM_TOP) * toggle.scale + dy,
            toggle.x + (_FROM_RIGHT - right) * toggle.scale + dx,
            toggle.y + (bottom - _FROM_TOP) * toggle.scale + dy,
        )
        if box[0] < 0 or box[1] < 0 or box[2] > picture.width or box[3] > picture.height:
            return 255.0
        digit = picture.resize(_DIGIT_SAMPLE, Image.Resampling.BILINEAR, box).convert("L")
        return ImageStat.Stat(ImageChops.difference(digit, one)).mean[0]

    return min(difference(dx, dy) for dx in shifts for dy in shifts) < _DIGIT_LIMIT


def find_toggle(picture: Image.Image, templates: dict[bool, Image.Image]) -> Toggle | None:
    """The toggle in a picture of the whole game window, or None."""
    picture = picture.convert("RGB")
    base = picture.height / _REFERENCE_HEIGHT

    def measure(scale: float, shift_x: int = 0, shift_y: int = 0) -> tuple:
        x = picture.width - _FROM_RIGHT * scale + shift_x
        y = _FROM_TOP * scale + shift_y
        box = (
            max(0.0, x - _HALF_WIDTH * scale), max(0.0, y - _HALF_HEIGHT * scale),
            min(float(picture.width), x + _HALF_WIDTH * scale),
            min(float(picture.height), y + _HALF_HEIGHT * scale),
        )
        if box[2] - box[0] < 2 or box[3] - box[1] < 2:
            return (255.0, False, scale, x, y)
        sample = picture.resize(_SAMPLE, Image.Resampling.BILINEAR, box=box)
        return min(
            (
                sum(ImageStat.Stat(ImageChops.difference(sample, template)).mean) / 3,
                on, scale, x, y,
            )
            for on, template in templates.items()
        )

    scale = min(measure(base * step) for step in _SCALES)[2]
    reach = max(1, round(3 * scale))
    score, on, exact, x, y = min(
        measure(scale * factor, dx, dy)
        for factor in _FINE
        for dx in range(-reach, reach + 1)
        for dy in range(-reach, reach + 1)
    )
    if score >= _LIMIT:
        return None
    return Toggle(on, round(x), round(y), round(score, 1), exact)


class GameScreen:
    """The game's window: its picture, and clicks in it."""

    _HELD_KEYS = (0x01, 0x02, 0x04, 0x10, 0x11, 0x12)  # mouse buttons, Shift, Ctrl, Alt
    _QUERY_LIMITED = 0x1000

    def __init__(self) -> None:
        # Private handles, so these prototypes stay out of the panel's own calls.
        user32 = self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)
        ]
        user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
        user32.GetClipCursor.argtypes = user32.ClipCursor.argtypes = [
            ctypes.POINTER(wintypes.RECT)
        ]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        user32.SetThreadDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        user32.SetThreadDpiAwarenessContext.restype = ctypes.c_void_p
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)
        ]

    def use_real_pixels(self) -> None:
        """This thread measures and clicks in physical pixels on every monitor."""
        self._user32.SetThreadDpiAwarenessContext(ctypes.c_void_p(-4))

    def in_front(self) -> int | None:
        """The game's window when it is the one in front."""
        window = self._user32.GetForegroundWindow()
        if not window:
            return None
        pid = wintypes.DWORD()
        self._user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        process = self._kernel32.OpenProcess(self._QUERY_LIMITED, False, pid.value)
        if not process:
            return None
        try:
            name = ctypes.create_unicode_buffer(1024)
            size = wintypes.DWORD(len(name))
            if not self._kernel32.QueryFullProcessImageNameW(
                process, 0, name, ctypes.byref(size)
            ):
                return None
        finally:
            self._kernel32.CloseHandle(process)
        ours = os.path.basename(name.value).lower() == launch._GAME_IMAGE.lower()
        return window if ours else None

    def picture(self, window: int) -> tuple[Image.Image, int, int]:
        """What the window shows, and where its top left corner is on the screen."""
        size, corner = wintypes.RECT(), wintypes.POINT(0, 0)
        self._user32.GetClientRect(window, ctypes.byref(size))
        self._user32.ClientToScreen(window, ctypes.byref(corner))
        box = (corner.x, corner.y, corner.x + size.right, corner.y + size.bottom)
        return ImageGrab.grab(box, all_screens=True).convert("RGB"), corner.x, corner.y

    def busy(self) -> bool:
        """The viewer is holding a mouse button or a modifier key."""
        return any(self._user32.GetAsyncKeyState(key) < 0 for key in self._HELD_KEYS)

    def _hold(self, x: int, y: int, seconds: float) -> None:
        """Keep the pointer there, whatever the viewer does with the mouse."""
        spot = wintypes.RECT(x, y, x + 1, y + 1)
        until = time.monotonic() + seconds
        while True:
            # Repeated, as the game may set limits of its own.
            self._user32.ClipCursor(ctypes.byref(spot))
            self._user32.SetCursorPos(x, y)
            if time.monotonic() >= until:
                return
            time.sleep(0.005)

    def click(self, spots: list[tuple[int, int]]) -> int:
        """Click each spot and put the pointer back where it was.

        Returns how many were clicked. The rest is left out when the viewer
        presses something meanwhile: it would become another kind of click.
        """
        before, limits = wintypes.POINT(), wintypes.RECT()
        self._user32.GetCursorPos(ctypes.byref(before))
        self._user32.GetClipCursor(ctypes.byref(limits))
        clicked = 0
        try:
            for x, y in spots:
                self._hold(x, y, 0.12)  # the button has to notice the pointer first
                if self.busy():
                    break
                self._user32.mouse_event(0x0002, 0, 0, 0, 0)
                self._hold(x, y, 0.06)
                self._user32.mouse_event(0x0004, 0, 0, 0, 0)
                self._hold(x, y, 0.05)
                clicked += 1
        finally:
            self._user32.ClipCursor(ctypes.byref(limits))
            self._user32.SetCursorPos(before.x, before.y)
        return clicked


class FreeCameraCloser:
    """Waits for the replay to start, then sets it up once: Free Camera off, 2x.

    Create it before the game is launched (the log's earlier content is then
    behind it), :meth:`start` it with the launch and :meth:`stop` it when the
    replay is over. ``on_started`` is called on this object's own thread once the
    match is on the screen; ``game_runs`` tells whether the game is open yet.
    """

    LOG_POLL = 0.25
    # s after the game opened, which an update can hold up. A match starts within
    # 30; should the log ever stop telling, it counts as started by now.
    SURELY_STARTED = 90.0
    LOOK_EVERY = 0.4
    LOOK_AGAIN = 0.1     # once something was recognised
    # Both in seconds of the match with the game in front: a viewer who is
    # elsewhere when it starts finds it set up the same way on coming back.
    LOOK_FOR = 60.0
    FASTER_WITHIN = 6.0  # later the speed is the viewer's
    SETTLE = 1.5         # s after coming back: the game misses clicks until then
    AFTER_CLICK = 0.6
    MAX_CLICKS = 5

    def __init__(
        self, log_path: Path, on_started: Callable[[], None],
        game_runs: Callable[[], bool], screen: GameScreen | None = None,
    ) -> None:
        self._tail = gamelog.LogTail(log_path)
        self._on_started = on_started
        self._game_runs = game_runs
        self._screen = screen
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="free-camera", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        try:
            result = self._work()
        except Exception:  # noqa: BLE001 - the replay plays on; the viewer can click it
            log.warning("Free Camera could not be checked", exc_info=True)
            result = NOT_FOUND
        log.info("Free Camera: %s", result)

    def _work(self) -> str:
        if not self._wait_for_match():
            return STOPPED
        if self._screen is None:
            self._screen = GameScreen()
        self._screen.use_real_pixels()
        return self._set_up(_templates())

    def _wait_for_match(self) -> bool:
        opened: float | None = None  # when the game was first seen running
        told = False
        ours = False  # the log was rewritten: this is the session just launched
        while not self._stop.wait(self.LOG_POLL):
            was_reset, lines = self._tail.poll()
            ours = ours or was_reset
            news = next(
                (line for line in lines if _MATCH_STARTED in line or gamelog._QUIT in line), ""
            ) if ours else ""
            if gamelog._QUIT in news:
                return False  # it still finishes loading, and says so, before it closes
            started = bool(news)
            if opened is None and self._game_runs():
                opened = time.monotonic()
            surely = opened is not None and time.monotonic() > opened + self.SURELY_STARTED
            if not told and (started or surely):
                told = True
                self._on_started()
            if started:
                return True
        return False

    def _set_up(self, templates: dict[bool, Image.Image]) -> str:
        screen = self._screen
        watched = 0.0    # s the game was in front so far
        last: float | None = None  # when it was last seen there
        ready = 0.0      # when it takes clicks again
        away = False
        clicks = 0
        presses = 0      # of +
        faster = False   # and it worked
        one = _normal_speed()
        recognised = False
        seen: bool | None = None  # the state the previous look found
        while watched < self.LOOK_FOR:
            if self._stop.wait(self.LOOK_EVERY if seen is None else self.LOOK_AGAIN):
                return STOPPED
            window = screen.in_front()
            if window is None:
                last = seen = None
                away = True
                continue
            now = time.monotonic()
            if away:
                away = False
                ready = now + self.SETTLE
            watched += now - last if last is not None else 0.0
            last = now
            picture, left, top = screen.picture(window)
            toggle = find_toggle(picture, templates)
            if toggle is None:
                seen = None
                continue
            if toggle.on != seen:
                seen = toggle.on  # believed only when the next look agrees
                continue
            recognised = True
            spots = [(toggle.x, toggle.y)] if toggle.on else []
            if presses and not faster:
                faster = not says_1x(picture, toggle, one)
            if not faster and presses < self.MAX_CLICKS and (
                presses or watched < self.FASTER_WITHIN
            ):
                spots.append(toggle.plus)
            if not spots:
                return CLOSED if clicks else ALREADY_OFF
            if toggle.on and clicks == self.MAX_CLICKS:
                return STILL_ON
            if now < ready or screen.busy() or screen.in_front() != window:
                continue
            seen = None
            clicked = screen.click([(left + x, top + y) for x, y in spots])
            log.info("Replay panel clicked at %s (score %.1f)", spots[:clicked], toggle.score)
            clicks += toggle.on and clicked > 0
            presses += toggle.plus in spots[:clicked]
            if self._stop.wait(self.AFTER_CLICK):
                return STOPPED
        return STILL_ON if recognised else NOT_FOUND
