"""A match's whole chat, gathered from every player's replay of it.

A replay keeps only the chat its own recorder typed (see
:func:`replaychat.recorder_id`), so the whole conversation means fetching the
other players' replays too. One list request names them all; replays the list
marks as gone are skipped without a request, and the rest download at most
``MAX_PARALLEL`` at a time. A failed one is retried after a growing wait, and a
rate limit that persists stops the run instead of pressing on. Only the merged
chat is kept, in a small cache beside the downloads; the other replays are never
written to disk.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import threading
import time
import urllib.error
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from pathlib import Path

from . import aoe4world, ratelimit, replaychat
from .replaychat import ChatLog, ChatMessage

# Not "log": the chat code below already uses that name for a ChatLog.
_log = logging.getLogger(__name__)

# Downloads running at once. Measured on 8-player FFA matches: 4 at a time took
# 12 s where 2 at a time took 19 s over the same four matches, with no errors;
# 7 at once let one stalled file hold up the rest. The files come from Azure
# blob storage, not an API host: the only API request is the one list call.
MAX_PARALLEL = 4
# Waits before the second and third try of a download that failed in a way that
# may pass (rate limit, server error, network). A file that is gone is not retried.
RETRY_WAITS = (5.0, 15.0)
CACHE_NAME = ".match-chat.json"


class Cancelled(Exception):
    """The chat window was closed while the full chat was loading."""


@dataclass
class FullChat:
    messages: list[ChatMessage]
    players: int                                     # replays listed for the match
    missing: list[int] = field(default_factory=list)  # players whose replay is gone
    failed: list[int] = field(default_factory=list)   # players whose download failed
    rate_limited: bool = False                         # stopped early on a rate limit
    # The longest replay's length: a player who left early recorded a shorter one.
    seconds: float = 0.0

    @property
    def complete(self) -> bool:
        """Nothing more could be had by trying again later."""
        return not self.failed and not self.rate_limited


def _profile(entry: dict) -> int | None:
    try:
        return int(entry.get("profile_id"))
    except (TypeError, ValueError):
        return None


def _gone(entry: dict) -> bool:
    """The list marks a deleted replay with a size of -1 (seen on ~40% of FFA
    entries); asking for it would only return 404."""
    try:
        return int(entry.get("size")) <= 0
    except (TypeError, ValueError):
        return False  # no size given: try it


def _retryable(exc: Exception) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(exc, (urllib.error.URLError, TimeoutError, ConnectionError))


def load_full_chat(
    match_id: int,
    own: ChatLog,
    *,
    on_progress: Callable[[int, int], None] | None = None,
    on_messages: Callable[[list[ChatMessage]], None] | None = None,
    cancelled: Callable[[], bool] = lambda: False,
    sleep: Callable[[float], None] = time.sleep,
    list_perspectives: Callable[[int], list[dict]] = aoe4world.replay_perspectives,
    fetch: Callable[[str], bytes] = aoe4world.fetch_perspective,
    max_parallel: int = MAX_PARALLEL,
) -> FullChat:
    """Merge ``own`` (the replay already on disk) with every other player's.

    ``on_progress(done, total)`` reports downloads finished out of those needed,
    and ``on_messages`` gets the merged chat each time a replay adds to it, so
    the window can fill in as they arrive. Raises RuntimeError if the replay
    list can't be fetched, and :class:`Cancelled` once ``cancelled()`` turns
    true and the chat is not whole. Downloads already under way when it turns
    true still finish; if those were the last ones the whole chat is returned,
    so closing the window a moment early doesn't throw the work away."""
    if cancelled():
        raise Cancelled
    entries = list_perspectives(match_id)
    others: list[tuple[int, str]] = []
    result = FullChat([], players=0)
    seen = {own.recorder_id}
    for entry in entries:
        pid = _profile(entry)
        if pid is None or pid in seen:
            continue
        seen.add(pid)
        if _gone(entry):
            result.missing.append(pid)
        else:
            others.append((pid, entry["url"]))
    result.players = len(others) + len(result.missing) + (own.recorder_id is not None)
    stop = threading.Event()  # a lasting rate limit: start nothing more

    def pause(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if cancelled() or stop.is_set():
                return
            sleep(min(0.1, deadline - time.monotonic()))

    def download(pid: int, url: str) -> tuple[str, bytes | None]:
        """("ok", data), ("gone", None), ("failed", None) or ("limited", None)."""
        for attempt in range(len(RETRY_WAITS) + 1):
            if cancelled() or stop.is_set():
                return "failed", None
            try:
                return "ok", fetch(url)
            except ratelimit.RateLimited:
                # The brake has paused this server after a 429: not a gone file.
                return "limited", None
            except Exception as exc:  # noqa: BLE001 - sorted into retry / gone below
                _log.info("Chat replay for profile %s, attempt %d: %s: %s",
                          pid, attempt + 1, type(exc).__name__, exc)
                if not _retryable(exc):
                    return "gone", None
                if attempt == len(RETRY_WAITS):
                    limited = isinstance(exc, urllib.error.HTTPError) and exc.code == 429
                    return ("limited" if limited else "failed"), None
                pause(RETRY_WAITS[attempt])
        return "failed", None

    logs = [own]
    total = len(others)
    done = 0
    abandoned = 0
    if on_progress:
        on_progress(0, total)
    pool = ThreadPoolExecutor(max_workers=max(1, max_parallel))
    try:
        running = {pool.submit(download, pid, url): pid for pid, url in others}
        while running:
            finished, _ = wait(running, timeout=0.2, return_when=FIRST_COMPLETED)
            if cancelled():
                # Start nothing new, but let the downloads already under way
                # land: their bytes are paid for, and if they were the last
                # ones the chat is still whole and worth keeping.
                for future in list(running):
                    if future.cancel():
                        running.pop(future)
                        abandoned += 1  # never ran: the chat isn't whole
            for future in finished:
                pid = running.pop(future)
                outcome, data = future.result()
                if outcome == "limited":
                    # Still limited after backing off: the rest would be too.
                    result.rate_limited = True
                    stop.set()
                if outcome == "gone":
                    result.missing.append(pid)
                elif data is None:
                    result.failed.append(pid)
                else:
                    try:
                        log = replaychat.chat_log_from_bytes(data)
                    except replaychat.ReplayChatError as exc:
                        _log.info("Chat replay for profile %s can't be read: %s", pid, exc)
                        result.missing.append(pid)
                    else:
                        logs.append(log)
                        if log.messages and on_messages:
                            on_messages(replaychat.merge_chat(logs))
                done += 1
                if on_progress:
                    on_progress(done, total)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    if cancelled() and (abandoned or not result.complete):
        _log.info("Full chat for match %s: window closed before it finished", match_id)
        raise Cancelled
    result.messages = replaychat.merge_chat(logs)
    result.seconds = max(log.seconds for log in logs)
    # Counts only: never the messages or who wrote them.
    _log.info(
        "Full chat for match %s: %d perspective(s) listed, %d read, %d gone, %d failed%s; "
        "%d message(s)",
        match_id, result.players, len(logs) - 1, len(result.missing), len(result.failed),
        ", stopped by a rate limit" if result.rate_limited else "", len(result.messages),
    )
    return result


# ---- cache ----------------------------------------------------------------------

def _read_cache(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def cached(downloads_dir: Path, game_id: int) -> FullChat | None:
    """The full chat saved for a match, or None."""
    entry = _read_cache(downloads_dir / CACHE_NAME).get(str(game_id))
    if not isinstance(entry, dict):
        return None
    try:
        messages = replaychat.fold_copies([
            ChatMessage(float(seconds), int(sender), str(name), str(text))
            for seconds, sender, name, text in entry["messages"]
        ])  # a chat saved before masked copies were folded still shows them once
        return FullChat(
            messages, int(entry["players"]), [int(p) for p in entry.get("missing", [])],
            seconds=float(entry.get("seconds", 0.0)),
        )
    except (KeyError, TypeError, ValueError):
        return None


def save(downloads_dir: Path, game_id: int, chat: FullChat) -> None:
    """Keep a complete full chat, so opening it again needs no downloads. One
    that a retry could still improve is not kept."""
    if not chat.complete:
        return
    path = downloads_dir / CACHE_NAME
    data = _read_cache(path)
    data[str(game_id)] = {
        "messages": [[m.seconds, m.sender_id, m.name, m.text] for m in chat.messages],
        "players": chat.players,
        "missing": chat.missing,
        "seconds": chat.seconds,
    }
    try:
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        _log.warning("Could not save the full chat of match %s", game_id, exc_info=True)


def prune(downloads_dir: Path, alive: set[int]) -> None:
    """Drop the saved chat of matches whose replay is no longer downloaded."""
    path = downloads_dir / CACHE_NAME
    data = _read_cache(path)
    kept = {k: v for k, v in data.items() if k.isdigit() and int(k) in alive}
    if len(kept) != len(data):
        with contextlib.suppress(OSError):
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(kept, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)
