"""One brake for every request to a game-data server.

Two parts, per server, and neither costs anything in normal use:

* A token bucket. A burst of requests goes out at once; only a sustained rate
  above the refill rate is spread out. One user's requests go one after another
  and each waits for its reply (0.4–1 s measured), which keeps them far below
  the refill rate, so in practice the bucket only ever smooths a burst of
  requests sent side by side.
* A 429 breaker. When a server answers 429 it is not asked again for a while:
  30 s, doubling with each further 429 up to 10 min (or what its Retry-After
  says, within that cap), with ±20 % jitter. Requests meanwhile fail at once
  with the reason instead of adding to the load. A successful reply after the
  pause clears the count, and so do 15 quiet minutes.
* Caution after a 429. A server that answered 429 may be counting a quota
  over minutes rather than a burst, so for 15 minutes after its last 429 its
  bucket refills at half speed. The pause ending (or a successful reply) does
  not end this; 15 minutes without a 429 does.

The pause survives a restart, so restarting is not a way round it, but it can
never stick: what is saved is the moment it ends as a UTC timestamp (no time
zone, daylight saving, locale or 12/24-hour format involved). On load a pause
already over is dropped, one that would run longer than the 10 min cap — a
clock moved back, a hand-edited file — is cut to the cap, and an unreadable
file is ignored. After loading, the remaining time is counted on the
monotonic clock, which no change to the system clock can move.
"""

from __future__ import annotations

import contextlib
import email.utils
import json
import logging
import math
import os
import random
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .applog import CONSOLE

log = logging.getLogger(__name__)

AOE4WORLD = "aoe4world"
WORLDSEDGE = "worldsedge"
RELIC = "relic"
AZURE = "azure"

# (burst, refill per second). Simulated with measured latencies: normal and
# heavy use (searches, 20 pages flipped at once, 10 downloads or FFA chats back
# to back, 100 pages as fast as replies come) never waits. The aoe4world burst
# also lets the first fill of 50 replays' details through (8 at a time: 3.8 s).
BUCKETS: dict[str, tuple[float, float]] = {
    AOE4WORLD: (50, 5.0),
    WORLDSEDGE: (10, 1.0),
    RELIC: (3, 0.2),  # the fallback host, and where past 429s most likely came from
}
# Azure has no bucket: it is blob storage, not an API, and the chat loader
# already holds it to 4 downloads at a time.
COOLDOWNS = (30, 60, 120, 240, 480, 600)  # seconds, by how many 429s in a row
MAX_COOLDOWN = 600.0
STRIKE_MEMORY = 15 * 60.0  # quiet seconds after which earlier 429s are forgotten
JITTER = 0.2
CAUTION_SECONDS = 15 * 60.0  # after a 429, the bucket refills slower for this long
CAUTION_FACTOR = 0.5         # ... at this fraction of its normal rate

# Clocks and randomness, replaceable in tests.
_monotonic = time.monotonic
_wall = time.time
_sleep = time.sleep
_uniform = random.uniform


def host_key(url: str) -> str | None:
    """Which braked server a URL belongs to; None for anything else."""
    host = (urlsplit(url).hostname or "").lower()
    if host == "aoe4world.com" or host.endswith(".aoe4world.com"):
        return AOE4WORLD
    if host == "worldsedgelink.com" or host.endswith(".worldsedgelink.com"):
        return WORLDSEDGE
    if host == "api.ageofempires.com":
        return RELIC
    if host.endswith(".blob.core.windows.net"):
        return AZURE
    return None


def message(seconds: float) -> str:
    wait = max(1, math.ceil(seconds))
    when = f"{wait} s" if wait < 90 else f"{math.ceil(wait / 60)} min"
    return (
        "This isn't a problem with the launcher — the server temporarily limited your "
        f"network for making too many requests (HTTP 429). Please try again in about {when}."
    )


class RateLimited(RuntimeError):
    """The server is paused after a 429; the request was not sent."""

    def __init__(self, host: str, seconds: float) -> None:
        self.host = host
        self.seconds = seconds
        super().__init__(message(seconds))


@dataclass
class _Host:
    tokens: float = 0.0
    stamp: float = 0.0
    blocked_until: float = 0.0  # monotonic
    strikes: int = 0
    last_429: float | None = None  # monotonic
    caution_until: float = 0.0  # monotonic: slower refill until then


_lock = threading.Lock()
_hosts: dict[str, _Host] = {}
_path: Path | None = None


def _state(key: str) -> _Host:
    host = _hosts.get(key)
    if host is None:
        burst = BUCKETS.get(key, (0, 0))[0]
        host = _hosts[key] = _Host(tokens=float(burst), stamp=_monotonic())
    return host


def acquire(key: str | None) -> None:
    """Wait for this server's bucket if needed; raise RateLimited if it is paused."""
    if key is None:
        return
    with _lock:
        host = _state(key)
        now = _monotonic()
        if host.blocked_until > now:
            log.debug("%s is paused for %.0f more s; request not sent",
                      key, host.blocked_until - now)
            raise RateLimited(key, host.blocked_until - now)
        bucket = BUCKETS.get(key)
        if bucket is None:
            return
        burst, rate = bucket
        if host.caution_until > now:
            rate *= CAUTION_FACTOR
        host.tokens = min(burst, host.tokens + (now - host.stamp) * rate)
        host.stamp = now
        host.tokens -= 1  # below zero means this request reserved a future token
        wait = -host.tokens / rate if host.tokens < 0 else 0.0
    if wait > 0:
        log.debug("Brake: waiting %.2f s before a request to %s", wait, key)
        _sleep(wait)


def _retry_after(value: object) -> float | None:
    """Seconds from a Retry-After header: a number or an HTTP date."""
    if value is None:
        return None
    text = str(value).strip()
    with contextlib.suppress(ValueError):
        seconds = float(text)
        return seconds if math.isfinite(seconds) and seconds > 0 else None
    with contextlib.suppress(TypeError, ValueError, IndexError, OverflowError):
        when = email.utils.parsedate_to_datetime(text)
        seconds = when.timestamp() - _wall()
        return seconds if seconds > 0 else None
    return None


def report(key: str | None, status: int, retry_after: object = None) -> None:
    """Tell the brake how a request to this server went."""
    if key is None:
        return
    changed = False
    with _lock:
        host = _state(key)
        now = _monotonic()
        if status == 429:
            host.caution_until = now + CAUTION_SECONDS
            asked = _retry_after(retry_after)
            if host.blocked_until > now:
                # A reply to a request sent before the pause began: same 429,
                # not a new strike. Only a longer Retry-After moves the end.
                log.info("[rate-limit] %s: another 429 from a request sent before the pause",
                         key)
                changed = True  # the caution window moved
                if asked:
                    host.blocked_until = max(host.blocked_until,
                                             now + min(asked, MAX_COOLDOWN))
            else:
                if host.last_429 is not None and now - host.last_429 > STRIKE_MEMORY:
                    host.strikes = 0
                base = COOLDOWNS[min(host.strikes, len(COOLDOWNS) - 1)]
                wait = base * _uniform(1 - JITTER, 1 + JITTER)
                if asked:
                    wait = max(wait, asked)
                wait = min(wait, MAX_COOLDOWN)
                host.strikes += 1
                host.last_429 = now
                host.blocked_until = now + wait
                changed = True
                log.warning("[rate-limit] %s: HTTP 429 (#%d in a row); "
                            "no requests to it for %.0f s", key, host.strikes, wait,
                            extra=CONSOLE)
                if asked:
                    log.info("[rate-limit] %s asked to wait %.0f s (Retry-After)", key, asked)
        elif status < 500 and host.strikes and host.blocked_until <= now:
            host.strikes = 0  # answered normally again: the run of 429s is over
            host.last_429 = None
            changed = True
            log.info("[rate-limit] %s answered normally again; its 429 count is reset", key)
    if changed:
        _save()


def urlopen(request: urllib.request.Request | str, *, timeout: float):
    """``urllib.request.urlopen`` through the brake."""
    url = request.full_url if isinstance(request, urllib.request.Request) else str(request)
    key = host_key(url)
    acquire(key)
    try:
        response = urllib.request.urlopen(request, timeout=timeout)  # noqa: S310
    except urllib.error.HTTPError as exc:
        headers = exc.headers if exc.headers is not None else {}
        report(key, exc.code, headers.get("Retry-After"))
        raise
    report(key, int(getattr(response, "status", None) or 200))
    return response


# ---- surviving a restart ----------------------------------------------------------

def configure(path: Path) -> None:
    """Keep pauses in ``path`` and pick up any still running from a previous run."""
    global _path
    with _lock:
        _path = Path(path)
        _load()


def _load() -> None:
    assert _path is not None
    try:
        data = json.loads(_path.read_text(encoding="utf-8"))
        hosts = data["hosts"]
        if not isinstance(hosts, dict):
            return
    except FileNotFoundError:
        return  # no pause was ever saved
    except (OSError, ValueError, KeyError, TypeError):
        log.info("Saved rate-limit state unreadable; starting without pauses")
        return  # a broken file: no pause
    wall, mono = _wall(), _monotonic()
    for key, saved in hosts.items():
        if key not in (AOE4WORLD, WORLDSEDGE, RELIC, AZURE) or not isinstance(saved, dict):
            continue
        host = _state(key)
        with contextlib.suppress(TypeError, ValueError):
            left = float(saved.get("until_utc", 0)) - wall
            if math.isfinite(left) and left > 0:
                host.blocked_until = mono + min(left, MAX_COOLDOWN)
        with contextlib.suppress(TypeError, ValueError):
            left = float(saved.get("caution_until_utc", 0)) - wall
            if math.isfinite(left) and left > 0:
                host.caution_until = mono + min(left, CAUTION_SECONDS)
        with contextlib.suppress(TypeError, ValueError):
            age = wall - float(saved.get("last_429_utc"))
            if math.isfinite(age) and 0 <= age <= STRIKE_MEMORY:
                host.strikes = max(0, min(int(saved.get("strikes", 0)), len(COOLDOWNS)))
                host.last_429 = mono - age
        if host.blocked_until > mono:
            log.info("[rate-limit] %s is still paused from the last run: %.0f s left",
                     key, host.blocked_until - mono)


def _save() -> None:
    with _lock:
        if _path is None:
            return
        wall, mono = _wall(), _monotonic()
        hosts = {}
        for key, host in _hosts.items():
            if not host.strikes and host.blocked_until <= mono and host.caution_until <= mono:
                continue
            entry: dict[str, float | int] = {
                "until_utc": wall + max(0.0, host.blocked_until - mono),
                "strikes": host.strikes,
                "caution_until_utc": wall + max(0.0, host.caution_until - mono),
            }
            if host.last_429 is not None:
                entry["last_429_utc"] = wall - (mono - host.last_429)
            hosts[key] = entry
        path = _path
    with contextlib.suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"version": 1, "hosts": hosts}), encoding="utf-8")
        os.replace(tmp, path)


def reset() -> None:
    """Forget every bucket and pause (tests, and nothing else)."""
    global _path
    with _lock:
        _hosts.clear()
        _path = None
