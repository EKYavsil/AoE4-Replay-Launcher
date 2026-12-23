"""Robust HTTP GET: Happy Eyeballs dual-stack racing + keep-alive reuse.

Why this exists: some users have broken or slow IPv6. Python's stdlib connects
sequentially in getaddrinfo order (IPv6 first on a dual-stack host), so a dead
IPv6 address is *waited out* — often hundreds of milliseconds — before IPv4 is
tried. The panel opens a fresh connection per API call, so that penalty multiplies
across a search and makes the whole app feel slow on such networks.

This module (RFC 8305, "Happy Eyeballs") races the address families with a short
stagger and uses whichever connects first, so:

  * broken / slow IPv6  -> IPv4 wins the race at once (no long wait);
  * IPv6-only network   -> IPv4 has no address, IPv6 is used (nothing breaks);
  * IPv4 degraded        -> IPv6 wins the race (the fallback is preserved).

Connections are pooled per host and reused (keep-alive), so a multi-call search
pays the TCP + TLS handshake once instead of on every request. TLS still uses the
standard library's verifying default context, so certificate checking is intact.
"""

from __future__ import annotations

import contextlib
import http.client
import logging
import os
import queue
import random
import selectors
import socket
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from . import ratelimit

log = logging.getLogger(__name__)

# RFC 8305 "Connection Attempt Delay": how long one attempt gets a head start
# before the next address is raced. 150 ms sits inside the RFC's 100-250 ms
# guidance — long enough that a healthy first attempt usually wins on its own,
# short enough that a dead IPv6 address never stalls the connection.
_ATTEMPT_DELAY = 0.15
_CONNECT_TIMEOUT = 15.0  # also for each step of the TLS handshake
# A pooled connection the server had closed shows it within this long.
_QUICK_FAILURE = 3.0
_DEFAULT_PORT = {"https": 443, "http": 80}
_MAX_IDLE_PER_HOST = 4
# An idle connection older than this is not reused: after a sleep or a change of
# network it can be dead without a sign, and a request on it waits out its timeout.
_MAX_IDLE_SECONDS = 60.0
_DEFAULT_UA = "aoe4-replay-launcher"


@dataclass
class _Try:
    """How far one request of :func:`get_patiently` has come."""

    first: bool
    sent: float | None = None  # monotonic; None while the brake holds it back
    connected: bool = False
    answering: bool = False  # the answer has begun to arrive


class Unreachable(OSError):
    """No connection could be made, as opposed to a server that is slow to answer."""


def _ordered_addresses(host: str, port: int) -> list[tuple]:
    """``getaddrinfo`` results interleaved IPv4-first.

    IPv4-first means a dual-stack host whose IPv6 is broken connects on the very
    first attempt. Interleaving still queues an IPv6 attempt one stagger later, so
    an IPv6-only result set (no IPv4) or an IPv4-degraded host connects over IPv6.
    """
    infos = socket.getaddrinfo(host, port, socket.AF_UNSPEC, socket.SOCK_STREAM)
    v4 = [info for info in infos if info[0] == socket.AF_INET]
    v6 = [info for info in infos if info[0] == socket.AF_INET6]
    ordered: list[tuple] = []
    while v4 or v6:
        if v4:
            ordered.append(v4.pop(0))
        if v6:
            ordered.append(v6.pop(0))
    return ordered


def happy_eyeballs_connect(host: str, port: int, timeout: float) -> socket.socket:
    """Connect to ``host:port`` racing address families; return the first socket
    that completes. Raises :class:`TimeoutError` if the overall timeout elapses,
    or :class:`OSError` if every candidate address fails. The returned socket is
    blocking with no per-operation timeout set (the caller sets one).
    """
    addresses = _ordered_addresses(host, port)
    if not addresses:
        raise OSError(f"could not resolve {host!r}")
    deadline = time.monotonic() + timeout
    selector = selectors.DefaultSelector()
    pending: dict[socket.socket, tuple] = {}
    errors: list[OSError] = []
    index = 0
    next_start = 0.0  # monotonic time the next attempt may begin (0 => immediately)

    def _begin_next() -> None:
        nonlocal index
        family, socktype, proto, _canon, sockaddr = addresses[index]
        index += 1
        sock = socket.socket(family, socktype, proto)
        try:
            sock.setblocking(False)
            sock.connect(sockaddr)
        except BlockingIOError:
            pass  # expected: the non-blocking connect is now in flight
        except OSError as exc:  # e.g. an immediately-unreachable address
            errors.append(exc)
            sock.close()
            return
        selector.register(sock, selectors.EVENT_WRITE)
        pending[sock] = sockaddr

    try:
        while True:
            now = time.monotonic()
            if now >= deadline:
                raise TimeoutError(f"connecting to {host!r} timed out")
            # Start the next candidate as soon as its stagger slot arrives; the
            # first starts immediately. Attempts run concurrently and race.
            if index < len(addresses) and now >= next_start:
                _begin_next()
                next_start = now + _ATTEMPT_DELAY
            if not pending and index >= len(addresses):
                break  # every address has been tried and none is still in flight
            # Wake for whichever comes first: the next stagger slot or the deadline.
            wait = deadline - now
            if index < len(addresses):
                wait = min(wait, max(0.0, next_start - now))
            # On Windows a *failed* non-blocking connect is reported through the
            # exception set; selectors.SelectSelector folds that into EVENT_WRITE,
            # so both success and failure surface here and SO_ERROR tells them apart.
            for key, _mask in selector.select(max(0.0, wait)):
                sock = key.fileobj
                selector.unregister(sock)
                del pending[sock]
                err = sock.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                if err == 0:
                    sock.setblocking(True)
                    return sock  # winner; the finally clause closes the losers
                errors.append(OSError(err, os.strerror(err)))
                sock.close()
        raise errors[-1] if errors else OSError(f"could not connect to {host!r}")
    finally:
        for sock in pending:
            with contextlib.suppress(Exception):
                selector.unregister(sock)
            sock.close()
        selector.close()


class _HappyEyeballsHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection whose TCP connect uses Happy Eyeballs racing.

    Only ``connect`` is overridden; TLS (the stdlib's verifying default context),
    HTTP framing and keep-alive are inherited unchanged, so certificate
    verification and hostname checking stay in force.
    """

    def connect(self) -> None:
        timeout = self.timeout if isinstance(self.timeout, (int, float)) else 15.0
        connect_timeout = min(timeout, _CONNECT_TIMEOUT)
        sock = happy_eyeballs_connect(self.host, self.port, connect_timeout)
        sock.settimeout(connect_timeout)  # for each step of the TLS handshake
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)
        self.sock.settimeout(timeout)


def _close(conn) -> None:
    with contextlib.suppress(Exception):
        conn.close()


class _Pool:
    """A small thread-safe pool of idle keep-alive connections, keyed by host.

    Each worker thread checks a connection out for its exclusive use and checks it
    back in when the response is fully read, so no connection is ever shared by two
    in-flight requests (``http.client`` connections are not re-entrant).
    """

    def __init__(self, max_idle: int = _MAX_IDLE_PER_HOST) -> None:
        # host -> [(when it became idle, connection)], oldest first
        self._idle: dict[
            tuple[str, int], list[tuple[float, http.client.HTTPSConnection]]
        ] = {}
        self._lock = threading.Lock()
        self._max_idle = max_idle

    def acquire(self, host: str, port: int) -> http.client.HTTPSConnection | None:
        expired = []
        try:
            with self._lock:
                bucket = self._idle.get((host, port), [])
                while bucket and time.monotonic() - bucket[0][0] > _MAX_IDLE_SECONDS:
                    expired.append(bucket.pop(0)[1])
                return bucket.pop()[1] if bucket else None
        finally:
            for conn in expired:
                _close(conn)

    def release(self, host: str, port: int, conn: http.client.HTTPSConnection) -> None:
        with self._lock:
            bucket = self._idle.setdefault((host, port), [])
            if len(bucket) < self._max_idle:
                bucket.append((time.monotonic(), conn))
                return
        _close(conn)  # pool full: drop the surplus connection


_pool = _Pool()


def get(
    url: str,
    *,
    timeout: float = 15.0,
    headers: dict | None = None,
    progress: _Try | None = None,
) -> tuple[int, bytes]:
    """GET ``url`` and return ``(status, body)``.

    Reuses a pooled keep-alive connection when one is available, and transparently
    retries once on a fresh connection if a pooled one had been closed by the
    server while idle, or if a fresh one failed. Raises :class:`Unreachable` when
    no connection could be made, and another OSError on a transport failure.

    ``progress`` is for :func:`get_patiently`, which does the repeating itself: only
    a pooled connection found closed is then replaced here.
    """
    parts = urlsplit(url)
    host = parts.hostname
    if not host:
        raise ValueError(f"URL has no host: {url!r}")
    port = parts.port or _DEFAULT_PORT.get(parts.scheme, 443)
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    request_headers = {
        "User-Agent": _DEFAULT_UA,
        "Accept-Encoding": "identity",  # no gzip: the body is parsed as-is
        "Connection": "keep-alive",
    }
    if headers:
        request_headers.update(headers)

    # The game-data servers go through the shared brake (raises RateLimited
    # while one is paused after a 429); anything else is not braked.
    brake = ratelimit.host_key(url)
    ratelimit.acquire(brake)
    if progress is not None:
        progress.sent = time.monotonic()
    last_exc: Exception | None = None
    for attempt in range(2):
        began = time.monotonic()
        may_reuse = attempt == 0 and (progress is None or progress.first)
        pooled = _pool.acquire(host, port) if may_reuse else None
        conn = pooled or _HappyEyeballsHTTPSConnection(host, port, timeout=timeout)
        try:
            if pooled is None:
                try:
                    conn.connect()
                except OSError as exc:
                    raise Unreachable(f"{type(exc).__name__}: {exc}") from exc
                if progress is not None:
                    progress.connected = True
            else:
                pooled.sock.settimeout(timeout)
            conn.request("GET", path, headers=request_headers)
            resp = conn.getresponse()
            if progress is not None:
                progress.answering = True
                if conn.sock is not None:  # None: the whole answer is here already
                    conn.sock.settimeout(_STALLED_AFTER)
            body = resp.read()  # drain fully so the socket can be reused
            status = resp.status
            ratelimit.report(brake, status, resp.getheader("Retry-After"))
            if resp.will_close:
                _close(conn)
            else:
                _pool.release(host, port, conn)
            log.debug("GET %s%s -> %d (%d bytes, %.0f ms)", host, parts.path, status,
                      len(body), (time.monotonic() - began) * 1000)
            return status, body
        except (OSError, http.client.HTTPException) as exc:
            # A connection taken from the pool may have been closed server-side
            # while idle, so the first write fails; retry once with a fresh one.
            _close(conn)
            last_exc = exc
            log.debug("GET %s%s failed on attempt %d: %s: %s", host, parts.path,
                      attempt + 1, type(exc).__name__, exc)
            quick = time.monotonic() - began <= _QUICK_FAILURE
            if progress is not None:
                progress.answering = False
                if pooled is None or not quick:
                    break
    assert last_exc is not None  # the loop either returns or records an exception
    raise last_exc


# ---- a server that may be slow -----------------------------------------------------

_MAX_TRIES = 6
_NEXT_TRY_AFTER = 8.0       # an unanswered request gets company after this long
_NEXT_TRY_UNHURRIED = 12.0  # ... or this long, when nobody is waiting for it
_RETRY_WAIT = (0.5, 1.5)    # ... and a failed one is repeated after this long
_NOBODY_AFTER = 40.0        # give up if no connection could be made by then
_NO_ANSWER_AFTER = 75.0     # ... or if connected, but nothing was answered
_POLL = 0.05                # how often the waiting thread looks at all this
_LAST_CHANCE = 30.0         # what still runs when no more are sent gets this long
_STALLED_AFTER = 15.0       # an answer that stops arriving for this long has failed


def get_patiently(
    url: str,
    parse: Callable[[bytes], object],
    *,
    headers: dict | None = None,
    hurry: bool = True,
) -> tuple[int, object]:
    """:func:`get` for a server that is sometimes slow and sometimes drops requests.

    A request without an answer is left running and sent once more beside it; the
    first answer wins. So a slow answer is never thrown away, and a lost request
    costs seconds. After two server errors or a 429 no more are sent, and that is the
    result unless a request still running brings an answer. Without ``hurry`` a slow
    server is spared most of the second requests.

    Returns the status and, below 400, the parsed body; a body ``parse`` rejects with
    a ValueError counts as a failed request. All times start when a request has
    passed the brake.
    """
    results: queue.Queue = queue.Queue()
    interval = _NEXT_TRY_AFTER if hurry else _NEXT_TRY_UNHURRIED
    tries: list[_Try] = []
    running: list[_Try] = []
    unreachable = server_errors = rejected = 0
    outcome: tuple[int, object] | Exception | None = None  # if no answer comes
    may_try = True
    stopped: float | None = None  # when may_try became False
    started = time.monotonic()
    retry_at: float | None = started

    def ask(this: _Try) -> None:
        try:
            status, body = get(url, timeout=_NO_ANSWER_AFTER, headers=headers, progress=this)
            results.put((this, (status, parse(body) if status < 400 else None)))
        except Exception as exc:  # noqa: BLE001 - handed to the waiting caller
            results.put((this, exc))

    while True:
        now = time.monotonic()
        answering = any(this.answering for this in running)
        began = tries[0].sent if tries else None
        last_sent = tries[-1].sent if tries else None  # None: held back by the brake
        limit = _NO_ANSWER_AFTER if any(this.connected for this in tries) else _NOBODY_AFTER
        over = began is not None and now - began >= limit and not answering
        waited_out = stopped is not None and now - stopped >= _LAST_CHANCE and not answering
        due = (retry_at is not None and now >= retry_at) or (
            bool(running) and last_sent is not None and now >= last_sent + interval
        )
        # Once an answer is arriving, a second one would only share its bandwidth.
        if may_try and due and not over and not answering and len(tries) < _MAX_TRIES:
            this = _Try(first=not tries)
            tries.append(this)
            running.append(this)
            retry_at = None
            threading.Thread(target=ask, args=(this,), daemon=True).start()
        elif waited_out or (
            not running and (over or not may_try or len(tries) >= _MAX_TRIES)
        ):
            break
        elif over and last_sent is not None and now - last_sent >= interval:
            break  # the last request has had its chance too
        try:
            this, result = results.get(timeout=_POLL)
        except queue.Empty:
            continue
        running.remove(this)
        if isinstance(result, tuple) and result[0] < 500 and result[0] != 429:
            return result
        # What the server said tells more than a connection that failed.
        if not isinstance(outcome, tuple) or isinstance(result, tuple):
            outcome = result
        if isinstance(result, ratelimit.RateLimited) or (
            isinstance(result, tuple) and result[0] == 429
        ):
            outcome = result
            may_try = False
        elif isinstance(result, tuple):
            server_errors += 1
            may_try = may_try and server_errors < 2
        elif isinstance(result, ValueError):
            rejected += 1
            may_try = may_try and rejected < 3
        elif isinstance(result, Unreachable):
            unreachable += 1
            if unreachable >= 3 and time.monotonic() - started < _NEXT_TRY_AFTER:
                may_try = False  # offline or refused: that will not change in a moment
        if not may_try:
            stopped = stopped or time.monotonic()
        elif not running:
            retry_at = time.monotonic() + random.uniform(*_RETRY_WAIT)
    if isinstance(outcome, tuple):
        return outcome
    if isinstance(outcome, (ratelimit.RateLimited, ValueError)):
        raise outcome
    if any(this.connected for this in tries):
        raise TimeoutError("connected, but no answer") from outcome
    raise Unreachable(str(outcome or "no connection")) from outcome
