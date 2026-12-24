"""Turn the replay's Free Camera off, so the viewer sees what Target looked at.

The game always starts a replay with Free Camera on and offers no setting,
launch option or dependable key for it. What it does have is a toggle in the
replay panel, which is glued to the top right corner of the screen: only its
size changes, with the resolution and the player's interface scale. So the
toggle is looked for in a picture of the game's own window, over every size it
can have, and clicked only when it is there and on.

Anything in doubt means no click at all: the game not in front, a key or mouse
button held down, a mouse in use, or a toggle that isn't recognised twice in a
row. Once the toggle was seen off, it is the viewer's: it isn't touched again.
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


def _templates() -> dict[bool, Image.Image]:
    found = {}
    for on, name in ((True, "free-camera-on.png"), (False, "free-camera-off.png")):
        with Image.open(ASSETS / name) as source:
            found[on] = source.convert("RGB").resize(_SAMPLE, Image.Resampling.BILINEAR)
    return found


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
    score, on, _, x, y = min(
        measure(scale * factor, dx, dy)
        for factor in _FINE
        for dx in range(-reach, reach + 1)
        for dy in range(-reach, reach + 1)
    )
    return Toggle(on, round(x), round(y), round(score, 1)) if score < _LIMIT else None


class GameScreen:
    """The game's window: its picture, and one click in it."""

    _HELD_KEYS = (0x01, 0x02, 0x04, 0x10, 0x11, 0x12)  # mouse buttons, Shift, Ctrl, Alt
    _QUERY_LIMITED = 0x1000
    _DRIFT = 3  # px the pointer may be off before the viewer counts as moving it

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

    def pointer(self) -> tuple[int, int]:
        """Where the mouse pointer is on the screen."""
        at = wintypes.POINT()
        self._user32.GetCursorPos(ctypes.byref(at))
        return at.x, at.y

    def click(self, x: int, y: int) -> bool:
        """Click there and put the pointer back where it was.

        False, without a click, when the viewer moved the mouse meanwhile: the
        click would have landed somewhere else.
        """
        before = self.pointer()
        self._user32.SetCursorPos(x, y)
        time.sleep(0.15)
        now = self.pointer()
        undisturbed = (
            max(abs(now[0] - x), abs(now[1] - y)) <= self._DRIFT and not self.busy()
        )
        if undisturbed:
            self._user32.mouse_event(0x0002, 0, 0, 0, 0)
            time.sleep(0.06)
            self._user32.mouse_event(0x0004, 0, 0, 0, 0)
            time.sleep(0.15)
            now = self.pointer()
        # The viewer's own movement in the meantime is kept.
        self._user32.SetCursorPos(before[0] + now[0] - x, before[1] + now[1] - y)
        return undisturbed


class FreeCameraCloser:
    """Waits for the replay to start, then turns Free Camera off once.

    Create it before the game is launched (the log's earlier content is then
    behind it), :meth:`start` it with the launch and :meth:`stop` it when the
    replay is over. ``on_result`` gets one of the outcomes above, on this
    object's own thread.
    """

    LOG_POLL = 0.25
    LOOK_EVERY = 0.4
    LOOK_FOR = 60.0      # s after the match started
    STILL_FOR = 0.3      # s the mouse has to rest before a click
    AFTER_CLICK = 0.6
    MAX_CLICKS = 5

    def __init__(
        self, log_path: Path, on_result: Callable[[str], None], screen: GameScreen | None = None
    ) -> None:
        self._tail = gamelog.LogTail(log_path)
        self._on_result = on_result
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
        self._on_result(result)

    def _work(self) -> str:
        if not self._wait_for_match():
            return STOPPED
        if self._screen is None:
            self._screen = GameScreen()
        self._screen.use_real_pixels()
        return self._turn_off(_templates())

    def _wait_for_match(self) -> bool:
        ours = False  # the log was rewritten: this is the session just launched
        while not self._stop.wait(self.LOG_POLL):
            was_reset, lines = self._tail.poll()
            ours = ours or was_reset
            if ours and any(_MATCH_STARTED in line for line in lines):
                return True
        return False

    def _mouse_rests(self) -> bool:
        """The viewer isn't using the mouse; watched for a moment."""
        start = self._screen.pointer()
        for _ in range(6):
            if self._screen.busy() or self._stop.wait(self.STILL_FOR / 6):
                return False
            if self._screen.pointer() != start:
                return False
        return not self._screen.busy()

    def _turn_off(self, templates: dict[bool, Image.Image]) -> str:
        screen = self._screen
        deadline = time.monotonic() + self.LOOK_FOR
        clicks = 0
        recognised = False
        seen: bool | None = None  # the state the previous look found
        while time.monotonic() < deadline:
            if self._stop.wait(self.LOOK_EVERY):
                return STOPPED
            window = screen.in_front()
            toggle = None
            if window is not None:
                picture, left, top = screen.picture(window)
                toggle = find_toggle(picture, templates)
            if toggle is None:
                seen = None
                continue
            if toggle.on != seen:
                seen = toggle.on  # believed only when the next look agrees
                continue
            recognised = True
            if not toggle.on:
                return CLOSED if clicks else ALREADY_OFF
            if clicks == self.MAX_CLICKS:
                return STILL_ON
            if not self._mouse_rests() or screen.in_front() != window:
                continue
            seen = None
            if not screen.click(left + toggle.x, top + toggle.y):
                continue
            clicks += 1
            log.info("Free Camera toggle clicked at %d, %d (score %.1f)",
                     toggle.x, toggle.y, toggle.score)
            if self._stop.wait(self.AFTER_CLICK):
                return STOPPED
        return STILL_ON if recognised else NOT_FOUND
