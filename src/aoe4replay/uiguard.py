"""Keep Tk objects on the Tk thread, and record a window that stops answering.

Python's cyclic garbage collector runs on whichever thread happens to allocate.
When that is a worker and the garbage holds a Tk font, image or variable, its
destructor has to call into Tk and so waits for the main loop. If the main
thread is at that moment waiting for the same worker (``Thread.start`` does, and
so does a lock the worker holds), neither ever continues and the window freezes.
:class:`UiGuard` turns automatic collection off and collects from a Tk timer
instead, which always runs on the main thread.

The same timer keeps pushing back a dump of every thread's stack to the crash
file (see :func:`applog.arm_hang_dump`). It is written only when the timer stops
running, that is, when the window no longer answers.
"""

from __future__ import annotations

import contextlib
import gc
import logging
import time

from . import applog

log = logging.getLogger(__name__)

TICK_MS = 500
#: The window counts as frozen after this long without a tick.
HANG_SECONDS = 20
#: New objects needed before a collection is worth it.
YOUNG_OBJECTS = 2000
#: Younger collections between two of the next older generation.
OLDER_EVERY = 10
#: A full collection looks at every object, so it is also spaced out in time.
FULL_SECONDS = 60


class UiGuard:
    def __init__(self, widget) -> None:
        self._widget = widget
        self._job: str | None = None
        self._last_tick: float | None = None
        self._last_full = time.monotonic()

    def start(self) -> None:
        """Call on the main thread before any worker starts."""
        gc.disable()
        self._schedule()

    def stop(self) -> None:
        """End the timer when the window closes. Collection stays off: the
        process is about to exit, and workers may still be running."""
        if self._job is not None:
            with contextlib.suppress(Exception):
                self._widget.after_cancel(self._job)
            self._job = None
        applog.disarm_hang_dump()

    def _schedule(self) -> None:
        self._job = self._widget.after(TICK_MS, self._tick)

    def _tick(self) -> None:
        self._job = None
        try:
            now = time.monotonic()
            if self._last_tick is not None and now - self._last_tick > HANG_SECONDS:
                log.warning("The window did not respond for %.0f s", now - self._last_tick)
            self._last_tick = now
            applog.arm_hang_dump(HANG_SECONDS)
            self._collect(now)
        finally:
            self._schedule()

    def _collect(self, now: float) -> None:
        """One collection at most, of the oldest generation that is due."""
        young, middle, old = gc.get_count()
        if young < YOUNG_OBJECTS:
            return
        if old >= OLDER_EVERY and now - self._last_full >= FULL_SECONDS:
            self._last_full = now
            gc.collect(2)
        elif middle >= OLDER_EVERY:
            gc.collect(1)
        else:
            gc.collect(0)
