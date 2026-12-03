"""Shared test setup."""

from __future__ import annotations

import pytest

from aoe4replay import applog, ratelimit


@pytest.fixture(autouse=True)
def _fresh_brake():
    """The request brake keeps per-server state for the whole process; a 429 one
    test provokes must not pause the servers for the next."""
    ratelimit.reset()
    yield
    ratelimit.reset()


@pytest.fixture(autouse=True)
def _fresh_log():
    """A test that points the log at a file (the wrapper does on every call)
    must not leave it open, or send the next tests' lines there."""
    applog.reset()
    yield
    applog.reset()
