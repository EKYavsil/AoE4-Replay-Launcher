"""Waiting for a server that is slow, silent or gone."""

import json
import threading
import time
from types import SimpleNamespace

import pytest

from aoe4replay import aoe4world, nethttp, panel, ratelimit

URL = "https://aoe4world.com/api/v0/x"


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    monkeypatch.setattr(nethttp, "_NEXT_TRY_AFTER", 0.1)
    monkeypatch.setattr(nethttp, "_NEXT_TRY_UNHURRIED", 0.4)
    monkeypatch.setattr(nethttp, "_RETRY_WAIT", (0.0, 0.0))
    monkeypatch.setattr(nethttp, "_NOBODY_AFTER", 0.5)
    monkeypatch.setattr(nethttp, "_NO_ANSWER_AFTER", 1.0)
    monkeypatch.setattr(nethttp, "_LAST_CHANCE", 0.5)


@pytest.fixture
def server(monkeypatch):
    """Each request takes the next step: (seconds, status), or an exception."""
    fake = SimpleNamespace(steps=[], calls=0, stage="connected")
    release = threading.Event()

    def get(_url, *, progress, **_k):
        step = fake.steps[min(fake.calls, len(fake.steps) - 1)]
        fake.calls += 1
        progress.sent = time.monotonic()
        if isinstance(step, Exception):
            raise step
        progress.connected = True
        progress.answering = fake.stage == "answering"
        seconds, status = step
        release.wait(seconds)
        return status, b'{"n": %d}' % status

    monkeypatch.setattr(nethttp, "get", get)
    yield fake
    release.set()


def test_a_slow_answer_is_used_even_after_a_second_request(server):
    server.steps = [(0.25, 200), (30, 201)]
    assert nethttp.get_patiently(URL, json.loads)[0] == 200
    assert server.calls > 1


def test_a_lost_request_does_not_hold_up_the_answer(server):
    server.steps = [(30, 200), (0, 201)]
    began = time.monotonic()
    assert nethttp.get_patiently(URL, json.loads)[0] == 201
    assert time.monotonic() - began < 0.9 and server.calls == 2


def test_nothing_is_sent_beside_an_answer_that_is_arriving(server):
    server.stage = "answering"
    server.steps = [(1.2, 200)]  # longer than every limit
    assert nethttp.get_patiently(URL, json.loads)[0] == 200
    assert server.calls == 1


def test_a_request_nobody_waits_for_is_not_repeated_early(server):
    server.steps = [(0.25, 200)]
    nethttp.get_patiently(URL, json.loads, hurry=False)
    assert server.calls == 1


def test_a_running_request_can_still_win_over_two_server_errors(server):
    server.steps = [(0.4, 200), (0, 503)]
    assert nethttp.get_patiently(URL, json.loads)[0] == 200
    assert server.calls == 3


def test_a_pause_leaves_the_running_request_its_chance(server):
    server.steps = [(0.3, 200), ratelimit.RateLimited("host", 30)]
    assert nethttp.get_patiently(URL, json.loads)[0] == 200
    assert server.calls == 2  # none after the pause


def test_waiting_for_the_brake_is_not_waiting_for_the_server(monkeypatch):
    calls = []

    def get(_url, *, progress, **_k):
        calls.append(1)
        time.sleep(0.7)  # longer than an unreachable server is waited for
        progress.sent = time.monotonic()
        return 200, b"1"

    monkeypatch.setattr(nethttp, "get", get)
    assert nethttp.get_patiently(URL, json.loads) == (200, 1)
    assert len(calls) == 1


def test_a_request_held_by_the_brake_still_gets_its_chance(monkeypatch):
    calls = []

    def get(_url, *, progress, **_k):
        calls.append(1)
        if len(calls) > 1:
            time.sleep(0.6)  # held back until after the first one is given up on
        progress.sent = time.monotonic()
        if len(calls) == 1:
            time.sleep(5)
        return 200, b"2"

    monkeypatch.setattr(nethttp, "get", get)
    assert nethttp.get_patiently(URL, json.loads) == (200, 2)


def test_an_answer_that_is_not_json_is_asked_for_again(monkeypatch):
    bodies = [b"<html>", b"[1]"]
    monkeypatch.setattr(nethttp, "get", lambda *_a, **_k: (200, bodies.pop(0)))
    assert aoe4world._get_json(URL, strict=True) == [1]


def test_an_answer_that_never_is_json_is_asked_for_three_times(monkeypatch):
    calls = []
    monkeypatch.setattr(nethttp, "get", lambda *_a, **_k: calls.append(1) or (200, b"<html>"))
    with pytest.raises(aoe4world.Aoe4WorldError, match="unexpected response"):
        aoe4world._get_json(URL, strict=True)
    assert len(calls) == 3


def test_the_time_limit_starts_after_the_brake(monkeypatch):
    def get(_url, *, progress, **_k):
        time.sleep(0.6)
        progress.sent = time.monotonic()
        time.sleep(0.25)
        return 200, b"1"

    monkeypatch.setattr(nethttp, "get", get)
    assert nethttp.get_patiently(URL, json.loads) == (200, 1)


class FakeConnection:
    """Connects; what happens to the request is up to ``request``."""

    made = 0

    def __init__(self, *_a, **_k):
        type(self).made += 1
        self.timeouts = []
        self.sock = SimpleNamespace(settimeout=self.timeouts.append)

    def connect(self):
        pass

    def close(self):
        pass

    def request(self, *_a, **_k):
        raise ConnectionResetError

    def getresponse(self):
        return SimpleNamespace(status=200, will_close=False, getheader=lambda _n: None,
                               read=lambda: b"1")


@pytest.fixture
def connection(monkeypatch):
    kind = type("Connection", (FakeConnection,), {"made": 0})
    monkeypatch.setattr(nethttp, "_HappyEyeballsHTTPSConnection", kind)
    monkeypatch.setattr(nethttp, "_pool", nethttp._Pool())
    return kind


def test_one_patient_try_is_one_request(connection):
    with pytest.raises(ConnectionResetError):
        nethttp.get("https://example.test/", progress=nethttp._Try(first=True))
    assert connection.made == 1
    with pytest.raises(ConnectionResetError):
        nethttp.get("https://example.test/")  # the plain form repeats by itself
    assert connection.made == 3


def test_an_answer_that_has_begun_may_not_stall(connection, monkeypatch):
    monkeypatch.setattr(connection, "request", lambda *_a, **_k: None)
    nethttp.get("https://example.test/", timeout=75, progress=nethttp._Try(first=True))
    (_, conn), = nethttp._pool._idle[("example.test", 443)]
    assert conn.timeouts[-1] == nethttp._STALLED_AFTER


def test_a_silent_request_does_not_hold_back_the_server_error(server, monkeypatch):
    monkeypatch.setattr(nethttp, "_NO_ANSWER_AFTER", 20.0)
    server.steps = [(30, 200), (0, 503)]
    began = time.monotonic()
    assert nethttp.get_patiently(URL, json.loads)[0] == 503
    assert time.monotonic() - began < 3 and server.calls == 3


def test_the_message_tells_a_silent_server_from_a_missing_connection(server):
    server.steps = [(30, 200)]
    with pytest.raises(aoe4world.Aoe4WorldError, match="not answering right now"):
        aoe4world._get_json(URL, strict=True)
    assert server.calls <= nethttp._MAX_TRIES
    server.steps = [nethttp.Unreachable("no route")]
    with pytest.raises(aoe4world.Aoe4WorldError, match="check your connection"):
        aoe4world._get_json(URL, strict=True)


def test_an_old_idle_connection_is_closed_instead_of_reused(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(nethttp, "time", SimpleNamespace(monotonic=lambda: now[0]))
    pool = nethttp._Pool()
    old, new = (SimpleNamespace(closed=False) for _ in range(2))
    for conn in (old, new):
        conn.close = lambda conn=conn: setattr(conn, "closed", True)
    pool.release("host", 443, old)
    now[0] = 50.0
    pool.release("host", 443, new)
    now[0] = 70.0
    assert pool.acquire("host", 443) is new and old.closed and not new.closed
    assert pool.acquire("host", 443) is None


def test_a_long_wait_is_shown_unless_something_newer_is(monkeypatch):
    jobs = {}

    class Label:
        text = ""

        def configure(self, text):
            self.text = text

        def cget(self, _name):
            return self.text

    window = SimpleNamespace(
        after=lambda _ms, job: jobs.setdefault(len(jobs), job) and len(jobs) - 1,
        after_cancel=lambda key: jobs.update({key: lambda: pytest.fail("cancelled")}),
    )
    label = Label()
    show = panel.Panel._show_waiting
    show(window, label, "Loading\u2026")
    jobs[0]()
    assert label.text.startswith("Loading\u2026 no answer yet")
    show(window, label, "Loading\u2026")
    label.configure("50 games")
    jobs[1]()
    assert label.text == "50 games"
