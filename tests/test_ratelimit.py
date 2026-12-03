"""The shared request brake: bucket, 429 pauses, restart, and where it is wired."""

from __future__ import annotations

import json
import urllib.error
from email.message import Message
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import aoe4world, fullchat, nethttp, ratelimit

A4W = "https://aoe4world.com/api/v0/games/1"
WE = "https://aoe-api.worldsedgelink.com/community/leaderboard/getReplayFiles"
RELIC = "https://api.ageofempires.com/api/GameStats/AgeIV/GetMatchReplay/"


class _Clock:
    """Wall and monotonic time that only move when told to (or on sleep)."""

    def __init__(self, monkeypatch, wall: float = 1_800_000_000.0) -> None:
        self.mono = 1000.0
        self.wall = wall
        self.slept: list[float] = []
        monkeypatch.setattr(ratelimit, "_monotonic", lambda: self.mono)
        monkeypatch.setattr(ratelimit, "_wall", lambda: self.wall)
        monkeypatch.setattr(ratelimit, "_sleep", self.sleep)
        monkeypatch.setattr(ratelimit, "_uniform", lambda low, high: 1.0)  # no jitter

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.advance(seconds)

    def advance(self, seconds: float) -> None:
        self.mono += seconds
        self.wall += seconds


@pytest.fixture
def clock(monkeypatch) -> _Clock:
    return _Clock(monkeypatch)


# ---- which servers -------------------------------------------------------------------

def test_only_the_game_data_servers_are_braked() -> None:
    assert ratelimit.host_key(A4W) == ratelimit.AOE4WORLD
    assert ratelimit.host_key(WE) == ratelimit.WORLDSEDGE
    assert ratelimit.host_key(RELIC) == ratelimit.RELIC
    assert ratelimit.host_key("https://x.blob.core.windows.net/a.gz?s=1") == ratelimit.AZURE
    for other in ("https://raw.githubusercontent.com/x", "https://flagcdn.com/w40/tr.png",
                  "https://api.github.com/repos/x", "https://evilaoe4world.com/x"):
        assert ratelimit.host_key(other) is None
    ratelimit.acquire(None)  # unbraked: a no-op


# ---- the bucket ----------------------------------------------------------------------

def test_a_burst_within_the_bucket_never_waits(clock) -> None:
    for _ in range(50):
        ratelimit.acquire(ratelimit.AOE4WORLD)
    assert clock.slept == []


def test_past_the_burst_requests_are_spread_at_the_refill_rate(clock) -> None:
    for _ in range(50):
        ratelimit.acquire(ratelimit.AOE4WORLD)
    ratelimit.acquire(ratelimit.AOE4WORLD)
    ratelimit.acquire(ratelimit.AOE4WORLD)
    assert clock.slept == pytest.approx([0.2, 0.2])  # 5 per second


def test_the_bucket_refills_while_idle(clock) -> None:
    for _ in range(10):
        ratelimit.acquire(ratelimit.WORLDSEDGE)
    clock.advance(10)  # 1 per second
    for _ in range(10):
        ratelimit.acquire(ratelimit.WORLDSEDGE)
    assert clock.slept == []


def test_one_user_flipping_pages_as_fast_as_replies_come_never_waits(clock) -> None:
    for _ in range(300):
        ratelimit.acquire(ratelimit.AOE4WORLD)
        clock.advance(0.55)  # the measured reply time
    assert clock.slept == []


def test_azure_has_no_bucket(clock) -> None:
    for _ in range(500):
        ratelimit.acquire(ratelimit.AZURE)
    assert clock.slept == []


# ---- the 429 pause -------------------------------------------------------------------

def test_a_429_pauses_that_server_only(clock) -> None:
    ratelimit.report(ratelimit.RELIC, 429)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds == pytest.approx(30) and "HTTP 429" in str(exc.value)
    ratelimit.acquire(ratelimit.AOE4WORLD)  # other servers carry on
    clock.advance(30)
    ratelimit.acquire(ratelimit.RELIC)  # over: no barrier left


def test_pauses_double_with_each_429_in_a_row_up_to_ten_minutes(clock) -> None:
    waits = []
    for _ in range(8):
        ratelimit.report(ratelimit.WORLDSEDGE, 429)
        with pytest.raises(ratelimit.RateLimited) as exc:
            ratelimit.acquire(ratelimit.WORLDSEDGE)
        waits.append(round(exc.value.seconds))
        clock.advance(exc.value.seconds)
    assert waits == [30, 60, 120, 240, 480, 600, 600, 600]


def test_jitter_stays_within_twenty_percent_and_under_the_cap(clock, monkeypatch) -> None:
    monkeypatch.setattr(ratelimit, "_uniform", lambda low, high: high)
    ratelimit.report(ratelimit.RELIC, 429)
    assert ratelimit._hosts["relic"].blocked_until - clock.mono == pytest.approx(36)
    ratelimit.reset()
    ratelimit._hosts.clear()
    for _ in range(6):
        clock.advance(ratelimit.MAX_COOLDOWN)
        ratelimit.report(ratelimit.RELIC, 429)
    assert ratelimit._hosts["relic"].blocked_until - clock.mono <= ratelimit.MAX_COOLDOWN


def test_a_normal_reply_after_the_pause_clears_the_count(clock) -> None:
    ratelimit.report(ratelimit.RELIC, 429)
    ratelimit.report(ratelimit.RELIC, 429)  # reply to a request sent before: same strike
    clock.advance(30)
    ratelimit.report(ratelimit.RELIC, 200)
    ratelimit.report(ratelimit.RELIC, 429)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds == pytest.approx(30)  # back at the first step


def test_fifteen_quiet_minutes_forget_earlier_429s(clock) -> None:
    ratelimit.report(ratelimit.RELIC, 429)
    clock.advance(16 * 60)
    ratelimit.report(ratelimit.RELIC, 429)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds == pytest.approx(30)


def test_retry_after_is_honoured_within_the_cap(clock) -> None:
    ratelimit.report(ratelimit.AOE4WORLD, 429, "90")
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.AOE4WORLD)
    assert exc.value.seconds == pytest.approx(90)
    clock.advance(90)
    ratelimit.report(ratelimit.AOE4WORLD, 429, "99999")
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.AOE4WORLD)
    assert exc.value.seconds == pytest.approx(ratelimit.MAX_COOLDOWN)


def test_retry_after_as_an_http_date(clock) -> None:
    from email.utils import formatdate

    ratelimit.report(ratelimit.AOE4WORLD, 429, formatdate(clock.wall + 120, usegmt=True))
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.AOE4WORLD)
    assert exc.value.seconds == pytest.approx(120, abs=1)


@pytest.mark.parametrize("junk", ["soon", "-5", "nan", "", "Tue, 99 Foo"])
def test_a_junk_retry_after_falls_back_to_the_ladder(clock, junk: str) -> None:
    ratelimit.report(ratelimit.AOE4WORLD, 429, junk)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.AOE4WORLD)
    assert exc.value.seconds == pytest.approx(30)


# ---- surviving a restart without ever sticking ----------------------------------------

def _restart(path: Path) -> None:
    """A new process: memory gone, only the file left."""
    ratelimit.reset()
    ratelimit.configure(path)


def test_a_pause_survives_a_restart(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    clock.advance(10)
    _restart(path)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds == pytest.approx(20)


def test_a_pause_that_ended_while_closed_is_gone_on_restart(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    clock.advance(31)
    _restart(path)
    ratelimit.acquire(ratelimit.RELIC)


def test_a_clock_moved_back_never_pauses_longer_than_the_cap(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    clock.wall -= 3 * 24 * 3600  # the system clock is set back three days
    _restart(path)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds <= ratelimit.MAX_COOLDOWN
    assert ratelimit._hosts["relic"].strikes == 0  # a 429 "in the future" is forgotten
    clock.mono += ratelimit.MAX_COOLDOWN  # and the pause still ends on time
    ratelimit.acquire(ratelimit.RELIC)


def test_a_clock_moved_forward_after_loading_does_not_stretch_the_pause(clock, tmp_path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    _restart(path)
    clock.wall -= 3600  # moved after loading: the monotonic count is what decides
    clock.mono += 30
    ratelimit.acquire(ratelimit.RELIC)


@pytest.mark.parametrize("content", [
    "{not json", "[]", '{"hosts": 5}', '{"hosts": {"relic": "x"}}',
    '{"hosts": {"relic": {"until_utc": "never"}}}',
    '{"hosts": {"relic": {"until_utc": 1e999}}}', '{"hosts": {"nowhere": {"until_utc": 9e9}}}',
])
def test_a_broken_file_means_no_pause(clock, tmp_path: Path, content: str) -> None:
    path = tmp_path / "rate-limits.json"
    path.write_text(content, encoding="utf-8")
    ratelimit.configure(path)
    for key in (ratelimit.RELIC, ratelimit.AOE4WORLD):
        ratelimit.acquire(key)


def test_the_file_holds_utc_numbers_not_local_text(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    saved = json.loads(path.read_text(encoding="utf-8"))["hosts"]["relic"]
    assert saved["until_utc"] == pytest.approx(clock.wall + 30)
    assert isinstance(saved["until_utc"], float) and saved["strikes"] == 1


def test_the_count_survives_a_restart_within_fifteen_minutes(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.RELIC, 429)
    clock.advance(40)
    _restart(path)
    ratelimit.report(ratelimit.RELIC, 429)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.acquire(ratelimit.RELIC)
    assert exc.value.seconds == pytest.approx(60)  # second step, not the first again


# ---- where it is wired ----------------------------------------------------------------

def test_urlopen_reports_a_429_with_its_retry_after(clock, monkeypatch) -> None:
    headers = Message()
    headers["Retry-After"] = "45"

    def refuse(request, timeout=None):  # noqa: ARG001
        raise urllib.error.HTTPError(RELIC, 429, "slow down", headers, None)

    monkeypatch.setattr(ratelimit.urllib.request, "urlopen", refuse)
    with pytest.raises(urllib.error.HTTPError):
        ratelimit.urlopen(RELIC, timeout=5)
    with pytest.raises(ratelimit.RateLimited) as exc:
        ratelimit.urlopen(RELIC, timeout=5)  # not even sent
    assert exc.value.seconds == pytest.approx(45)


def test_nethttp_sends_nothing_while_the_server_is_paused(clock, monkeypatch) -> None:
    def no_connection(*_a, **_k):
        raise AssertionError("a paused server must not be contacted")

    monkeypatch.setattr(nethttp._pool, "acquire", no_connection)
    ratelimit.report(ratelimit.AOE4WORLD, 429)
    with pytest.raises(ratelimit.RateLimited):
        nethttp.get(A4W)


def test_aoe4world_does_not_retry_a_429(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(aoe4world.nethttp, "get", lambda url, **_k: calls.append(url) or (429, b""))
    monkeypatch.setattr(aoe4world.time, "sleep", lambda _s: pytest.fail("no wait on 429"))
    with pytest.raises(aoe4world.Aoe4WorldError, match="429"):
        aoe4world._get_json(A4W, strict=True)
    assert len(calls) == 1


def test_aoe4world_retries_a_server_error_once(monkeypatch) -> None:
    calls: list[str] = []
    monkeypatch.setattr(aoe4world.nethttp, "get", lambda url, **_k: calls.append(url) or (503, b""))
    monkeypatch.setattr(aoe4world.time, "sleep", lambda _s: None)
    assert aoe4world._get_json(A4W) is None
    assert len(calls) == 2


def test_aoe4world_retries_a_network_error_with_jittered_waits(monkeypatch) -> None:
    waits: list[float] = []

    def down(*_a, **_k):
        raise OSError("offline")

    monkeypatch.setattr(aoe4world.nethttp, "get", down)
    monkeypatch.setattr(aoe4world.time, "sleep", waits.append)
    assert aoe4world._get_json(A4W) is None
    assert len(waits) == 2 and 0.5 <= waits[0] <= 1.5 and 1.5 <= waits[1] <= 3.0


def test_a_paused_aoe4world_fails_at_once_with_the_time_left(clock, monkeypatch) -> None:
    monkeypatch.setattr(aoe4world.time, "sleep", lambda _s: pytest.fail("no wait"))
    ratelimit.report(ratelimit.AOE4WORLD, 429)
    with pytest.raises(aoe4world.Aoe4WorldError, match="about 30 s"):
        aoe4world._get_json(A4W, strict=True)


def test_a_paused_worldsedge_still_falls_back_to_relic_for_a_download(
    clock, monkeypatch, tmp_path: Path
) -> None:
    replay = b"\x00\x10AOE4_RE" + b"\x00" * 48
    opened: list[str] = []

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

        def read(self):
            return replay

    monkeypatch.setattr(ratelimit.urllib.request, "urlopen",
                        lambda request, timeout=None: opened.append(request.full_url) or _Resp())
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    assert aoe4world.download_replay(1, [10, 20], tmp_path / "r.rec") is True
    assert opened and all("api.ageofempires.com" in url for url in opened)


def test_a_paused_relic_stops_the_fallback_with_the_reason(clock, monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(ratelimit.urllib.request, "urlopen",
                        lambda *_a, **_k: pytest.fail("nothing may be sent"))
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    ratelimit.report(ratelimit.RELIC, 429)
    with pytest.raises(RuntimeError, match="HTTP 429"):
        aoe4world.download_replay(1, [10, 20], tmp_path / "r.rec")


def test_a_paused_azure_leaves_the_full_chat_incomplete_not_cached(clock) -> None:
    from aoe4replay.replaychat import ChatLog

    def fetch(_url: str) -> bytes:
        raise ratelimit.RateLimited(ratelimit.AZURE, 30)

    result = fullchat.load_full_chat(
        1, ChatLog([], 0.0, 1),
        list_perspectives=lambda _m: [{"profile_id": 2, "url": "u", "size": 9}],
        fetch=fetch,
    )
    assert result.rate_limited and not result.complete  # so it is not saved as whole


def test_a_failed_detail_request_is_not_asked_again_for_ten_minutes(monkeypatch) -> None:
    import threading

    from aoe4replay import panel

    def failing(*_a, **_k):
        raise aoe4world.Aoe4WorldError("HTTP 503")

    monkeypatch.setattr(panel.aoe4world, "game_summary", failing)
    monkeypatch.setattr(panel.customgames, "match_summary",
                        lambda *_a, **_k: pytest.fail("no fallback on an aoe4world failure"))
    later: list = []
    fake = SimpleNamespace(
        _info_slots=threading.BoundedSemaphore(panel.INFO_PARALLEL),
        _match_service_slots=threading.BoundedSemaphore(panel.MATCH_SERVICE_PARALLEL),
        _info_fetching={7}, _info_failed={}, after=lambda _ms, fn: later.append(fn),
    )
    panel.Panel._fetch_info(fake, 7, None)
    for fn in later:
        fn()
    assert 7 not in fake._info_fetching
    wait = fake._info_failed[7] - panel.time.monotonic()
    assert panel.INFO_RETRY_SECONDS - 5 < wait <= panel.INFO_RETRY_SECONDS


def test_a_game_neither_service_knows_is_never_asked_again(monkeypatch) -> None:
    import threading

    from aoe4replay import panel

    monkeypatch.setattr(panel.aoe4world, "game_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(panel.customgames, "match_summary", lambda *_a, **_k: None)
    later: list = []
    fake = SimpleNamespace(
        _info_slots=threading.BoundedSemaphore(panel.INFO_PARALLEL),
        _match_service_slots=threading.BoundedSemaphore(panel.MATCH_SERVICE_PARALLEL),
        _info_fetching={7}, _info_failed={}, after=lambda _ms, fn: later.append(fn),
    )
    panel.Panel._fetch_info(fake, 7, None)
    for fn in later:
        fn()
    assert fake._info_failed[7] == float("inf")


def test_details_are_asked_for_only_when_due(monkeypatch) -> None:
    from aoe4replay import panel

    now = {"t": 100.0}
    monkeypatch.setattr(panel.time, "monotonic", lambda: now["t"])
    fake = SimpleNamespace(_info_fetching={5}, _info_failed={6: 700.0, 7: float("inf")})
    due = panel.Panel._info_due
    assert due(fake, 4)                    # never asked
    assert not due(fake, 5)                # a request is out
    assert not due(fake, 6)                # failed: ten minutes not over
    assert not due(fake, 7)                # aoe4world has no such game
    assert not due(fake, None) and not due(fake, 0)
    now["t"] = 700.0
    assert due(fake, 6) and not due(fake, 7)


def test_a_name_search_in_one_tab_never_drops_another_tabs_results(monkeypatch) -> None:
    """Searching in several tabs at once (a stress test did): each tab's search
    must still finish and re-enable its own Search button."""
    from aoe4replay import panel

    started: list[tuple] = []
    monkeypatch.setattr(panel.threading, "Thread",
                        lambda target, args, daemon: SimpleNamespace(
                            start=lambda: started.append(args)))
    monkeypatch.setattr(panel.aoe4world, "search_players", lambda q: [{"name": q}])
    shown: list[str] = []
    fake = SimpleNamespace(
        _suggest_tokens={},
        after=lambda _ms, fn: fn(),
        _load_country_flags=lambda _p: False,
        _render_suggestions=lambda players, query, frame, *_a: shown.append(frame.name),
        _suggest_worker=None,  # only handed to the (captured) thread
    )
    tabs = [SimpleNamespace(name=n, winfo_children=lambda: []) for n in ("custom", "profile")]
    status = SimpleNamespace(configure=lambda **_k: None)
    for frame in tabs:
        panel.Panel._suggest(fake, "sas", frame, status, None, None, None)
    for args in started:  # both searches finish after both have started
        panel.Panel._suggest_worker(fake, *args)
    assert shown == ["custom", "profile"]

    # A newer search in the same tab still supersedes the older one there.
    started.clear()
    shown.clear()
    panel.Panel._suggest(fake, "old", tabs[0], status, None, None, None)
    panel.Panel._suggest(fake, "new", tabs[0], status, None, None, None)
    for args in started:
        panel.Panel._suggest_worker(fake, *args)
    assert shown == ["custom"]


# ---- caution after a 429 ---------------------------------------------------------------

def _drain(key: str) -> None:
    for _ in range(int(ratelimit.BUCKETS[key][0])):
        ratelimit.acquire(key)


def test_after_a_429_the_bucket_refills_at_half_speed(clock) -> None:
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(31)  # the pause is over
    _drain(ratelimit.WORLDSEDGE)
    clock.slept.clear()
    ratelimit.acquire(ratelimit.WORLDSEDGE)
    assert clock.slept == pytest.approx([2.0])  # 1/s halved: one token per 2 s


def test_caution_ends_after_fifteen_quiet_minutes(clock) -> None:
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(ratelimit.CAUTION_SECONDS + 1)
    _drain(ratelimit.WORLDSEDGE)
    clock.slept.clear()
    ratelimit.acquire(ratelimit.WORLDSEDGE)
    assert clock.slept == pytest.approx([1.0])  # back to the normal rate


def test_a_successful_reply_does_not_end_caution_early(clock) -> None:
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(31)
    ratelimit.report(ratelimit.WORLDSEDGE, 200)  # clears the strike count...
    _drain(ratelimit.WORLDSEDGE)
    clock.slept.clear()
    ratelimit.acquire(ratelimit.WORLDSEDGE)
    assert clock.slept == pytest.approx([2.0])  # ...but not the caution


def test_each_429_restarts_the_caution_window(clock) -> None:
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(10 * 60)
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(10 * 60)  # 20 min after the first, 10 after the last
    _drain(ratelimit.WORLDSEDGE)
    clock.slept.clear()
    ratelimit.acquire(ratelimit.WORLDSEDGE)
    assert clock.slept == pytest.approx([2.0])


def test_without_a_429_nothing_is_slower(clock) -> None:
    for _ in range(300):
        ratelimit.acquire(ratelimit.WORLDSEDGE)
        clock.advance(1.0)
    assert clock.slept == []


def test_caution_survives_a_restart_and_is_capped(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(5 * 60)
    _restart(path)
    host = ratelimit._hosts["worldsedge"]
    assert host.caution_until - clock.mono == pytest.approx(10 * 60)
    clock.wall -= 3 * 24 * 3600  # a clock set back days...
    _restart(path)
    host = ratelimit._hosts["worldsedge"]
    assert host.caution_until - clock.mono <= ratelimit.CAUTION_SECONDS  # ...is capped


def test_caution_that_ended_while_closed_is_gone(clock, tmp_path: Path) -> None:
    path = tmp_path / "rate-limits.json"
    ratelimit.configure(path)
    ratelimit.report(ratelimit.WORLDSEDGE, 429)
    clock.advance(ratelimit.CAUTION_SECONDS + 1)
    _restart(path)
    assert ratelimit._hosts["worldsedge"].caution_until <= clock.mono



# ---- details of games aoe4world doesn't know (custom games) ----------------------------

def _details_fake(panel):
    import threading

    later: list = []
    fake = SimpleNamespace(
        _info_slots=threading.BoundedSemaphore(panel.INFO_PARALLEL),
        _match_service_slots=threading.BoundedSemaphore(panel.MATCH_SERVICE_PARALLEL),
        _info_fetching={7}, _info_failed={}, _info_cache={},
        after=lambda _ms, fn: later.append(fn),
    )
    return fake, later


def test_a_custom_game_gets_its_details_from_the_match_service(monkeypatch) -> None:
    from aoe4replay import panel

    asked: list = []
    monkeypatch.setattr(panel.aoe4world, "game_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(panel.customgames, "match_summary",
                        lambda game_id, side: asked.append((game_id, side)) or {"game_id": 7})
    monkeypatch.setattr(panel.replaychat, "read_recorder_id", lambda _p: 55)
    fake, _later = _details_fake(panel)
    panel.Panel._fetch_info(fake, 7, None, None, Path("added.rec"))
    assert asked == [(7, 55)]  # seen from whoever recorded the replay
    assert fake._info_cache[7] == {"game_id": 7} and 7 not in fake._info_failed


def test_the_searched_player_beats_the_recorder_for_the_side(monkeypatch) -> None:
    from aoe4replay import panel

    asked: list = []
    monkeypatch.setattr(panel.aoe4world, "game_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(panel.customgames, "match_summary",
                        lambda game_id, side: asked.append(side) or {"game_id": 7})
    monkeypatch.setattr(panel.replaychat, "read_recorder_id",
                        lambda _p: pytest.fail("no file read needed"))
    fake, _later = _details_fake(panel)
    panel.Panel._fetch_info(fake, 7, None, (11, 22), Path("x.rec"))
    assert asked == [11]


def test_a_failed_match_service_request_waits_ten_minutes(monkeypatch) -> None:
    from aoe4replay import panel

    def busy(*_a, **_k):
        raise panel.ratelimit.RateLimited(panel.ratelimit.WORLDSEDGE, 30)

    monkeypatch.setattr(panel.aoe4world, "game_summary", lambda *_a, **_k: None)
    monkeypatch.setattr(panel.customgames, "match_summary", busy)
    monkeypatch.setattr(panel.replaychat, "read_recorder_id", lambda _p: None)
    fake, later = _details_fake(panel)
    panel.Panel._fetch_info(fake, 7, None, None, Path("x.rec"))
    for fn in later:
        fn()
    wait = fake._info_failed[7] - panel.time.monotonic()
    assert panel.INFO_RETRY_SECONDS - 5 < wait <= panel.INFO_RETRY_SECONDS


def test_match_service_requests_go_one_at_a_time() -> None:
    from aoe4replay import panel

    assert panel.MATCH_SERVICE_PARALLEL == 1
