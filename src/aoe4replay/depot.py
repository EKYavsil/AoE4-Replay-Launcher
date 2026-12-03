"""DepotDownloader wrapper: fetch manifests and download build deltas."""

from __future__ import annotations

import contextlib
import logging
import re
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from pathlib import Path

from . import applog, steamqr, tools
from .applog import CONSOLE
from .buildmap import Build
from .config import Config
from .manifest import parse_manifest

log = logging.getLogger(__name__)

_MAX_ATTEMPTS = 4
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class DownloadCancelled(RuntimeError):
    """Raised when the user cancels a download (so callers don't retry/treat it
    as a failure)."""


class SteamAuthError(RuntimeError):
    """Raised when a download fails because the saved Steam login expired or was
    rejected — the GUI clears the cached identity and reconnects on retry."""


# Substrings in DepotDownloader output that mean "the saved login is no good".
# "access token was rejected" is the bundled build's message for an expired saved
# login. The bare words "access token" are not used: the same build also prints
# "Insufficient privileges to get access token for app {0}", which is about what
# the account owns, not about the login, and must not wipe a working sign-in.
_AUTH_FAIL_MARKERS = (
    "invalidpassword", "invalid password", "logon requires",
    "access token was rejected", "two-factor", "auth code",
)


def _is_auth_failure(output: str) -> bool:
    return any(s in output.lower() for s in _AUTH_FAIL_MARKERS)


def _is_rate_limited(output: str) -> bool:
    low = output.lower()
    return "ratelimit" in low or "rate limit" in low

# Steam Guard prompt fingerprints (substrings, case-insensitive). These come
# from the SteamKit2 / DepotDownloader build we ship and are verified against the
# bundled binary; keep them in one place so a version bump is easy to re-check.
_CONFIRM = "use the steam mobile app to confirm"  # phone push — no code to type
_DEVICE = "auth code from your authenticator"  # mobile authenticator TOTP
_EMAIL = ("auth code sent to the email", "code sent to your email")  # mailed code
_INCORRECT = ("is incorrect", "previous 2-factor")
_EMAIL_RE = re.compile(r"email at\s+(.+?)\s*:", re.I)
_ACCOUNT_RE = re.compile(r"login with\s+-username\s+(\S+)", re.I)

# on_2fa(kind, email, previous_was_wrong) -> code | None
#   kind == "confirm": phone push; return value ignored (nothing to type)
#   kind == "device" : authenticator code; return the 6-digit code
#   kind == "email"  : mailed code; ``email`` is the (masked) address Steam shows
Prompt2FA = Callable[[str, str | None, bool], "str | None"]


def _classify_2fa(low: str) -> str | None:
    if _CONFIRM in low:
        return "confirm"
    if _DEVICE in low:
        return "device"
    if any(s in low for s in _EMAIL):
        return "email"
    return None


def _kill_on_cancel(proc: subprocess.Popen, cancel: threading.Event | None) -> None:
    """Kill ``proc`` if ``cancel`` is set — the reader's ``read(1)`` blocks, so a
    watchdog thread is the only way to unblock a user-cancelled sign-in."""
    if cancel is None:
        return

    def _watch() -> None:
        # Wake periodically so the watcher also exits when the process finishes on
        # its own — otherwise it would block on cancel forever and leak a thread.
        while not cancel.wait(0.2):
            if proc.poll() is not None:
                return
        with contextlib.suppress(Exception):
            proc.kill()

    threading.Thread(target=_watch, daemon=True).start()


def _login_state_dir(cfg: Config) -> Path:
    """Where DepotDownloader keeps its remembered-login ``account.config``.

    DepotDownloader reads/writes account.config relative to its working directory,
    so pin it to a fixed dir inside the data root (which is recomputed from the exe
    location every launch). That way the saved Steam download login travels with the
    app folder when it's moved and survives Velopack updates, instead of landing in
    whatever ambient CWD the process happened to start in (and getting lost).
    """
    d = cfg.project_root / "steam_session"
    d.mkdir(parents=True, exist_ok=True)
    return d


def steam_login(
    cfg: Config,
    build: Build,
    username: str,
    password: str,
    on_2fa: Prompt2FA,
    cancel: threading.Event | None = None,
) -> None:
    """Sign in with username/password (no console), caching the credential.

    Steam Guard is reported through ``on_2fa`` so the UI can tell the user
    exactly what is happening — approve a push on the phone, type the
    authenticator code, or type the mailed code — instead of one generic prompt.
    A throwaway manifest-only fetch forces the authentication. Raises on failure.
    """
    exe = tools.ensure_depotdownloader(cfg)
    applog.add_secret(username)  # masked in every log line from here on
    log.info("Steam sign-in started (account and password)")
    began = time.monotonic()
    tmp = Path(tempfile.mkdtemp(prefix="aoe4login_"))
    args = [
        *_depot_args(cfg, build),
        "-manifest-only", "-dir", str(tmp),
        "-username", username, "-password", password, "-remember-password",
    ]
    proc = subprocess.Popen(  # noqa: S603
        [str(exe), *args],
        cwd=str(_login_state_dir(cfg)),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        bufsize=0, creationflags=_NO_WINDOW,
    )
    _kill_on_cancel(proc, cancel)
    transcript: list[str] = []
    try:
        line = bytearray()
        handled = False  # a prompt on the current line was already answered
        incorrect = False  # the previous code was rejected
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            if ch in (b"\n", b"\r"):
                text = bytes(line).decode("utf-8", "replace")
                if text.strip():
                    transcript.append(text.strip())
                if any(s in text.lower() for s in _INCORRECT):
                    incorrect = True
                line.clear()
                handled = False
                continue
            line += ch
            if handled:
                continue
            # Prompts are written without a trailing newline (they wait for input),
            # so detect them on the partial line as it is typed out.
            decoded = bytes(line).decode("utf-8", "replace")
            kind = _classify_2fa(decoded.lower())
            if kind is None:
                continue
            handled = True
            log.info("Steam Guard asks for: %s%s", kind,
                     " (the previous code was rejected)" if incorrect else "")
            if kind == "confirm":
                on_2fa("confirm", None, False)  # show "approve on your phone"; no input
                continue
            email = None
            if kind == "email":
                m = _EMAIL_RE.search(decoded)
                email = m.group(1).strip() if m else None
            code = on_2fa(kind, email, incorrect)
            incorrect = False
            if not code:
                log.info("Steam sign-in cancelled at the Steam Guard prompt")
                proc.kill()
                raise RuntimeError("Steam sign-in was cancelled.")
            proc.stdin.write((code + "\n").encode())
            proc.stdin.flush()
            line.clear()
        proc.wait()
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(tmp, ignore_errors=True)
    if proc.returncode != 0:
        message = _login_error(transcript)
        log.warning("Steam sign-in failed after %.0f s (exit %s): %s",
                    time.monotonic() - began, proc.returncode, message)
        raise RuntimeError(message)
    log.info("Steam sign-in succeeded after %.0f s", time.monotonic() - began)


def steam_login_qr(
    cfg: Config,
    build: Build,
    on_qr: Callable[[list[list[bool]]], None],
    on_approved: Callable[[], None] | None = None,
    cancel: threading.Event | None = None,
) -> str | None:
    """Sign in by QR code (no password): the user scans it in the Steam Mobile
    App and approves. Returns the signed-in account name (so later downloads can
    reuse the cached token silently), or raises on failure/timeout.

    ``on_qr`` is called with a fresh module matrix to display, and again whenever
    Steam refreshes the challenge. ``on_approved`` fires once the scan succeeds.
    """
    exe = tools.ensure_depotdownloader(cfg)
    log.info("Steam sign-in started (QR code)")
    began = time.monotonic()
    codes_shown = 0
    tmp = Path(tempfile.mkdtemp(prefix="aoe4qr_"))
    args = [
        *_depot_args(cfg, build),
        "-manifest-only", "-dir", str(tmp), "-qr", "-remember-password",
    ]
    proc = subprocess.Popen(  # noqa: S603
        [str(exe), *args],
        cwd=str(_login_state_dir(cfg)),
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        bufsize=0, creationflags=_NO_WINDOW,
    )
    _kill_on_cancel(proc, cancel)
    asm = steamqr.QrAssembler()
    transcript: list[str] = []
    account: str | None = None
    try:
        line = bytearray()
        while True:
            ch = proc.stdout.read(1)
            if not ch:
                break
            # The QR rows are newline-terminated; finalise only on "\n" (keeping
            # any trailing "\r") so a "\r\n" never injects a blank QR row.
            if ch != b"\n":
                line += ch
                continue
            raw = bytes(line)
            line.clear()
            matrix = asm.feed_line(raw)
            if matrix is not None:
                codes_shown += 1
                log.info("Steam sign-in QR code %s", "shown" if codes_shown == 1 else
                         f"refreshed ({codes_shown})")
                on_qr(matrix)
            text = raw.decode("utf-8", "replace").strip()
            if not text:
                continue
            transcript.append(text)
            m = _ACCOUNT_RE.search(text)
            if m:
                account = m.group(1)
                applog.add_secret(account)  # masked in every log line from here on
                log.info("Steam sign-in QR approved")
                if on_approved is not None:
                    on_approved()
        proc.wait()
    finally:
        with contextlib.suppress(OSError):
            shutil.rmtree(tmp, ignore_errors=True)
    if proc.returncode != 0:
        message = _login_error(transcript)
        log.warning("Steam QR sign-in failed after %.0f s (exit %s): %s",
                    time.monotonic() - began, proc.returncode, message)
        raise RuntimeError(message)
    log.info("Steam QR sign-in finished after %.0f s (%s)", time.monotonic() - began,
             "account found" if account else "no account name in the output")
    return account


def _login_error(transcript: list[str]) -> str:
    """Turn DepotDownloader's (hidden) output into a meaningful sign-in error."""
    text = "\n".join(transcript).lower()
    if "ratelimit" in text or "rate limit" in text:
        return (
            "Steam is temporarily blocking sign-in attempts after too many tries. "
            "Wait ~15-30 minutes, then try again (this is a Steam limit, not your "
            "password)."
        )
    if ("twofactor" in text or "two-factor" in text or "auth code" in text) and (
        "mismatch" in text or "invalid" in text or "incorrect" in text
    ):
        return "The Steam Guard code was not accepted. Try again with a fresh code."
    if "invalidpassword" in text or "invalid password" in text:
        return (
            "Steam rejected the sign-in. This is usually too many recent attempts "
            "(rate limiting) — wait a few minutes and try again — or a wrong password."
        )
    if "not available" in text or "no license" in text or "not own" in text:
        return (
            "Signed in, but this Steam account can't access the Age of Empires IV "
            "files. Use the account that actually owns the game."
        )
    for ln in reversed(transcript):
        if ln.strip():
            return f"Steam sign-in failed: {ln.strip()}"
    return "Steam sign-in failed. Please try again."


_PCT_RE = re.compile(r"(\d{1,3}(?:\.\d+)?)\s*%")


def _run_capturing(
    exe: Path,
    args: list[str],
    progress: Callable[[float], None] | None,
    cancel: threading.Event | None = None,
    cwd: str | None = None,
) -> tuple[int, str]:
    r"""Run DepotDownloader, reporting the latest percentage and returning the
    ``(returncode, recent non-progress output)`` so the caller can classify a
    failure instead of blindly retrying it.

    DepotDownloader rewrites its progress in place with carriage returns
    (``10%\r25%\r``) rather than newlines, so read byte by byte and treat both
    ``\r`` and ``\n`` as a progress boundary — a line-based reader would block
    until a newline and leave the panel stuck near 0%.
    """
    proc = subprocess.Popen(  # noqa: S603
        [str(exe), *args],
        cwd=cwd,
        stdin=subprocess.DEVNULL,  # never let a stale-login password prompt block forever
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        bufsize=0,
        creationflags=_NO_WINDOW,
    )
    _kill_on_cancel(proc, cancel)  # a user cancel kills the process -> stdout EOF below
    last = -1.0
    line = bytearray()
    tail: list[str] = []  # recent status/error lines, for failure classification
    assert proc.stdout is not None
    while True:
        char = proc.stdout.read(1)
        if not char:
            break
        if char in (b"\r", b"\n"):
            text = bytes(line).decode("utf-8", "replace")
            match = _PCT_RE.search(text)
            if match:
                pct = float(match.group(1))
                if pct != last:
                    last = pct
                    if progress:
                        progress(pct)
            elif text.strip():
                tail.append(text.strip())
                del tail[:-40]  # keep only the last ~40 lines
            line.clear()
        else:
            line += char
    proc.wait()
    if cancel is not None and cancel.is_set():
        raise DownloadCancelled("Download cancelled.")
    return proc.returncode, "\n".join(tail)


def _fatal_download_error(output: str) -> str | None:
    """A non-transient DepotDownloader failure (retrying won't help), or None."""
    low = output.lower()
    if _is_rate_limited(low):
        return (
            "Steam is rate-limiting this account after too many attempts. "
            "Wait ~15-30 minutes, then try again."
        )
    if _is_auth_failure(low):
        return (
            "Steam sign-in failed (the saved login expired or was rejected). "
            "Reconnect your Steam account and try again."
        )
    if any(s in low for s in ("no license", "not own", "no subscription", "not available")):
        return (
            "This Steam account can't access the Age of Empires IV files. "
            "Use the account that owns the game."
        )
    if any(s in low for s in ("access is denied", "unauthorizedaccess", "could not create")):
        return "A file access error stopped the download (permissions or a locked file)."
    return None


def _auth_args(cfg: Config) -> list[str]:
    if cfg.steam_username:
        return ["-username", cfg.steam_username, "-remember-password"]
    return ["-qr"]


def _run_with_retry(
    cfg: Config,
    args: list[str],
    progress: Callable[[float], None] | None = None,
    cancel: threading.Event | None = None,
    on_retry: Callable[[int, int], None] | None = None,
) -> None:
    """Run DepotDownloader, retrying transient Steam/CDN failures.

    ``on_retry(attempt, of)`` is called when a retry is about to be waited out,
    so the caller can say so on screen: the backoff is up to two minutes of
    total silence otherwise, which is indistinguishable from a hang.
    """
    exe = tools.ensure_depotdownloader(cfg)
    state_dir = str(_login_state_dir(cfg))  # reuse the remembered login written at sign-in
    mode = "manifest" if "-manifest-only" in args else "files"
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        if cancel is not None and cancel.is_set():
            raise DownloadCancelled("Download cancelled.")
        log.info("DepotDownloader attempt %d/%d", attempt, _MAX_ATTEMPTS, extra=CONSOLE)
        began = time.monotonic()
        try:
            returncode, output = _run_capturing(exe, args, progress, cancel, cwd=state_dir)
        except DownloadCancelled:
            log.info("DepotDownloader (%s) cancelled after %.0f s", mode,
                     time.monotonic() - began)
            raise
        elapsed = time.monotonic() - began
        if returncode == 0:
            log.info("DepotDownloader (%s) finished in %.0f s", mode, elapsed)
            return
        # The last lines it printed are the best clue to why; the account name in
        # them is masked by the log filter.
        log.warning("DepotDownloader (%s) exited with %s after %.0f s; last output:\n%s",
                    mode, returncode, elapsed, "\n".join(output.splitlines()[-15:]))
        # Don't burn minutes retrying an error a retry can't fix (wrong/expired
        # login, no license, permission); fail fast with a clear reason.
        fatal = _fatal_download_error(output)
        if fatal:
            # An auth failure gets a distinct type so the GUI can clear the stale
            # saved login and reconnect, instead of looping the same silent failure.
            # Not while Steam is rate-limiting, though: the message already says to
            # wait, and a login that is really stale is caught on the next try.
            if _is_auth_failure(output) and not _is_rate_limited(output):
                log.warning("Classified as a dead Steam login: %s", fatal)
                raise SteamAuthError(fatal)
            log.warning("Classified as not worth retrying: %s", fatal)
            raise RuntimeError(fatal)
        if attempt == _MAX_ATTEMPTS:
            tail = " ".join(output.strip().splitlines()[-3:])
            raise RuntimeError(
                f"DepotDownloader failed after {_MAX_ATTEMPTS} attempts. {tail}".strip()
            )
        delay = min(120, 30 * attempt)
        log.info("DepotDownloader failed (likely transient Steam CDN); retrying in %ds...",
                 delay, extra=CONSOLE)
        if on_retry is not None:
            try:
                on_retry(attempt + 1, _MAX_ATTEMPTS)
            except Exception:  # noqa: BLE001 - a progress line must not stop the retry
                log.debug("on_retry callback failed", exc_info=True)
        # Cancellable backoff: a cancel during the wait aborts immediately.
        if cancel is not None:
            if cancel.wait(delay):
                raise DownloadCancelled("Download cancelled.")
        else:
            time.sleep(delay)


def _depot_args(cfg: Config, build: Build) -> list[str]:
    depot = build.depots[0]
    return [
        "-app", cfg.app_id,
        "-depot", depot.id,
        "-manifest", depot.manifest,
    ]


def fetch_manifest(
    cfg: Config,
    build: Build,
    manifest_dir: Path,
    cancel: threading.Event | None = None,
    on_retry: Callable[[int, int], None] | None = None,
) -> Path:
    """Download the manifest-only text for a build's primary depot.

    DepotDownloader names the file ``manifest_<depotId>_<manifestId>.txt``. We
    reuse a cached file only when it is *that exact* depot+manifest — a different
    manifest id is a different build (e.g. after a build-map correction or a
    misplaced cache file), and reusing it would reconstruct the wrong file set.

    ``cancel`` matters more than it looks: fetching a manifest goes through the
    same four attempts and up to two minutes of backoff as a download, and
    without it the ✕ button did nothing at all for that whole stretch.
    """
    manifest_dir = Path(manifest_dir)
    manifest_dir.mkdir(parents=True, exist_ok=True)
    depot = build.depots[0]
    expected = f"manifest_{depot.id}_{depot.manifest}.txt"

    # Reuse a cached manifest only if it actually parses to file records — an
    # empty/truncated file left by an interrupted fetch would otherwise be reused
    # and cause a permanent "no records" error (or a silently incomplete build).
    cached = next(iter(manifest_dir.rglob(expected)), None)
    if cached is not None and parse_manifest(cached):
        log.info("Manifest %s for depot %s: using the cached copy", depot.manifest, depot.id)
        return cached
    if cached is not None:
        log.info("Cached manifest %s has no file records; fetching it again", depot.manifest)

    log.info("Fetching manifest %s for depot %s (%s)", depot.manifest, depot.id,
             "saved login" if getattr(cfg, "steam_username", "") else "QR sign-in")
    args = [*_depot_args(cfg, build), "-manifest-only", "-dir", str(manifest_dir), *_auth_args(cfg)]
    _run_with_retry(cfg, args, cancel=cancel, on_retry=on_retry)

    written = next(iter(manifest_dir.rglob(expected)), None)
    if written is None:
        log.error("DepotDownloader finished but did not write %s", expected)
        raise FileNotFoundError(
            f"Expected manifest {expected!r} was not written to {manifest_dir} "
            f"(depot {depot.id}, manifest {depot.manifest})."
        )
    return written


def download_files(
    cfg: Config,
    build: Build,
    target_dir: Path,
    file_list: list[str],
    progress: Callable[[float], None] | None = None,
    cancel: threading.Event | None = None,
    on_retry: Callable[[int, int], None] | None = None,
) -> None:
    """Download a specific list of files for a build into ``target_dir`` (with retry).

    ``progress`` is called with the latest download percentage (0-100) if given.
    A set ``cancel`` event kills the download and raises ``DownloadCancelled``.
    ``on_retry(attempt, of)`` fires before a backoff wait.
    """
    target_dir = Path(target_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    # Keep the filelist inside the target so it is removed together with it.
    filelist_path = target_dir / "_filelist.txt"
    filelist_path.write_text("\n".join(file_list), encoding="utf-8")

    args = [
        *_depot_args(cfg, build),
        "-dir", str(target_dir),
        "-filelist", str(filelist_path),
        *_auth_args(cfg),
    ]
    log.info("Downloading %d file(s) of build %s with DepotDownloader",
             len(file_list), build.build_id)
    _run_with_retry(cfg, args, progress, cancel, on_retry)
