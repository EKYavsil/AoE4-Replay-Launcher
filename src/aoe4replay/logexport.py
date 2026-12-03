"""Bundle every log a problem report needs into one zip.

The archive holds three groups, each in its own folder:

* ``launcher/``: the panel and command-line logs and their crash files.
* ``wrapper/``: the Steam wrapper's log, which covers every AoE4 launch.
* ``game/``: the game's own ``*.log`` files and its most recent session folders
  under ``LogFiles`` (older sessions add size without helping a report).

``steam-launch-options.txt`` describes the game's Steam launch options and the
wrapper's settings as they are at export time, masked like the logs.
``export-info.txt`` lists what went in and what could not be read.
A file that is missing or locked is skipped, never fatal: the export is most
useful exactly when something is already wrong.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import re
import tempfile
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

#: How many of the game's newest ``LogFiles`` session folders are included.
GAME_SESSIONS = 3
_WRAPPER_FALLBACK = "aoe4-replay-wrapper.log"


@dataclass
class ExportResult:
    files: int = 0
    bytes: int = 0
    skipped: list[str] = field(default_factory=list)


def _files(folder: Path) -> list[Path]:
    try:
        return sorted(p for p in folder.iterdir() if p.is_file())
    except OSError:
        return []


def _newest_dirs(folder: Path, count: int) -> list[Path]:
    dated: list[tuple[float, Path]] = []
    try:
        for entry in folder.iterdir():
            with contextlib.suppress(OSError):
                if entry.is_dir():
                    dated.append((entry.stat().st_mtime, entry))
    except OSError:
        return []
    dated.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in dated[:count]]


def gather(
    launcher_dirs: list[Path],
    wrapper_dir: Path | None,
    game_docs: Path | None,
    *,
    temp_dir: Path | None = None,
    sessions: int = GAME_SESSIONS,
) -> list[tuple[Path, str]]:
    """The files to archive, as ``(source, name inside the zip)`` pairs."""
    entries: list[tuple[Path, str]] = []
    seen: set[str] = set()
    names: set[str] = set()

    def add(path: Path, arcname: str) -> None:
        key = os.path.normcase(os.path.abspath(path))
        if key not in seen and arcname not in names:
            seen.add(key)
            names.add(arcname)
            entries.append((path, arcname))

    # The first folder is the usual one; any other (the per-user fallback) gets
    # its own subfolder so files with the same name don't collide.
    for index, folder in enumerate(launcher_dirs):
        prefix = "launcher/" if index == 0 else f"launcher/fallback{index}/"
        for path in _files(folder):
            add(path, f"{prefix}{path.name}")

    if wrapper_dir is not None:
        for path in _files(wrapper_dir):
            if path.name.startswith("wrapper") and ".log" in path.name:
                add(path, f"wrapper/{path.name}")
    fallback = Path(temp_dir or tempfile.gettempdir()) / _WRAPPER_FALLBACK
    if fallback.is_file():
        add(fallback, f"wrapper/{fallback.name}")

    if game_docs is not None:
        for path in _files(game_docs):
            if path.suffix.lower() == ".log":
                add(path, f"game/{path.name}")
        for session in _newest_dirs(game_docs / "LogFiles", sessions):
            for path in sorted(session.rglob("*")):
                with contextlib.suppress(OSError):
                    if path.is_file():
                        rel = path.relative_to(session).as_posix()
                        add(path, f"game/LogFiles/{session.name}/{rel}")
    return entries


def _yes(flag: bool) -> str:
    return "yes" if flag else "no"


def steam_report(cfg) -> str:
    """The game's Steam launch options and the wrapper's own settings, masked like
    the logs. Every part is read on its own: one that fails says so and the rest
    still shows. Never raises."""
    from . import applog, launch

    def show(value: str) -> str:
        return applog.redact(value) if value else "(empty)"

    lines = [f"Steam launch options for app {getattr(cfg, 'app_id', '?')}", ""]
    current: str | None = None
    planned: str | None = None
    try:
        localconfig = launch._localconfig_path(cfg)
        if localconfig.is_file():
            current = launch._get_launch_options(localconfig, cfg.app_id)
        else:
            lines.append("Steam's localconfig.vdf was not found for the signed-in account.")
    except Exception as exc:  # noqa: BLE001 - reported in the file instead
        lines.append(f"Current launch options could not be read: {applog.redact(str(exc))}")
    with contextlib.suppress(Exception):
        planned = launch._planned_launch_options(cfg)

    limit = launch._LAUNCH_OPTIONS_MAX_BYTES
    if current is not None:
        size = launch._launch_options_size(current)
        ours = launch._is_replay_wrapper_launch_options(current, planned or "")
        lines += [
            f"Current:  {show(current)}",
            f"  size {size} bytes (Steam keeps about 259; the launcher allows {limit})",
            f"  is the launcher's wrapper: {_yes(ours)}",
        ]
        if ours and "%command%" not in current:
            lines.append("  looks cut short: yes (no %command%, so normal Play cannot start)")
    if planned is not None:
        lines += [
            f"Planned:  {show(planned)}",
            f"  size {launch._launch_options_size(planned)} bytes, via "
            f"{'the shim' if 'steamshim.exe' in planned.lower() else 'the dispatcher'}",
        ]
        if current is not None:
            lines.append(f"  current matches it: {_yes(current == planned)}")
    with contextlib.suppress(Exception):
        problem = launch.wrapper_setup_problem(cfg)
        lines.append(f"Setup problem: {applog.redact(problem) if problem else 'none'}")

    lines += ["", "Wrapper folder:"]
    try:
        root = launch._steam_wrapper_root(cfg)
    except Exception as exc:  # noqa: BLE001
        lines.append(f"  not found: {applog.redact(str(exc))}")
        return "\n".join(lines) + "\n"

    shim_cfg = root / "shim.cfg"
    if shim_cfg.is_file():
        try:
            text = shim_cfg.read_text(encoding="utf-16-le").lstrip("﻿")
            check, prefix = [*text.splitlines(), "", ""][:2]
            present = bool(check) and Path(check).is_file()
            lines += [
                f"  shim.cfg check path: {show(check)} (exists: {_yes(present)})",
                f"  shim.cfg prefix: {show(prefix)}",
            ]
        except (OSError, UnicodeError) as exc:
            lines.append(f"  shim.cfg could not be read: {exc.__class__.__name__}")
    else:
        lines.append("  shim.cfg: none")
    lines.append(f"  steamshim.exe present: {_yes((root / 'steamshim.exe').is_file())}")

    dispatch = root / "dispatch.json"
    if dispatch.is_file():
        try:
            data = json.loads(dispatch.read_text(encoding="utf-8"))
            original = ""
            if isinstance(data, dict):
                original = str(data.get("original_launch_options") or "")
            lines.append(f"  user's own launch options kept: {show(original)}")
        except (OSError, ValueError) as exc:
            lines.append(f"  dispatch.json could not be read: {exc.__class__.__name__}")
    else:
        lines.append("  dispatch.json: none")
    lines.append(f"  replay request waiting: {_yes((root / 'active_request.json').is_file())}")
    return "\n".join(lines) + "\n"


# ---- masking ------------------------------------------------------------------
# The launcher's own logs are masked as they are written, but files from older
# versions are not, and the game's logs never are. Everything is masked again on
# the way into the zip, the same way plus the game's own personal fields.

# The game's log header: "USER [name]" and "COMPUTER [name]".
_GAME_FIELD_RE = re.compile(r"^(\s*(?:USER|COMPUTER) \[)[^\]\r\n]*(\])", re.MULTILINE)
_STEAM_NAME_RE = re.compile(r"Current Steam name is \[([^\]\r\n]+)\]")
_STEAM_ID_RE = re.compile(r"(?<!\d)7656119\d{10}(?!\d)")
_MIN_NAME = 3  # shorter names would mask ordinary words


def steam_names(entries: list[tuple[Path, str]]) -> set[str]:
    """Steam display names the game wrote into its logs, to mask everywhere."""
    names: set[str] = set()
    for source, arcname in entries:
        if not arcname.startswith("game/") or "warnings" not in arcname:
            continue
        with contextlib.suppress(OSError):
            text = source.read_bytes().decode("utf-8", errors="replace")
            names.update(n.strip() for n in _STEAM_NAME_RE.findall(text))
    return {n for n in names if len(n) >= _MIN_NAME}


def mask_log(data: bytes, names: set[str] | frozenset[str] = frozenset()) -> bytes:
    """``data`` with personal details masked: the Windows user and its home
    folder, URL query strings, the game's USER/COMPUTER fields, Steam names and
    Steam ids. Bytes that aren't UTF-8 (the game writes some paths in the system
    code page) pass through untouched."""
    from . import applog

    text = data.decode("utf-8", errors="surrogateescape")
    text = applog.redact(text)
    text = _GAME_FIELD_RE.sub(r"\1<masked>\2", text)
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(re.escape(name), "<steam-name>", text, flags=re.IGNORECASE)
    text = _STEAM_ID_RE.sub("<steam-id>", text)
    return text.encode("utf-8", errors="surrogateescape")


def write_zip(
    entries: list[tuple[Path, str]],
    dest: Path,
    *,
    header: str = "",
    extras: dict[str, str] | None = None,
    transform=None,
) -> ExportResult:
    """Write ``entries`` to ``dest`` (through a temporary file, so a failed export
    never leaves a half-written zip under the chosen name). ``extras`` are text
    files made at export time, stored under their given names. ``transform``
    (bytes -> bytes) is applied to each file; one it fails on is left out."""
    result = ExportResult()
    included: list[str] = []
    part = dest.with_name(dest.name + ".part")
    try:
        with zipfile.ZipFile(part, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for source, arcname in entries:
                try:
                    # Read whole: the game and the panel may still be appending,
                    # and a snapshot keeps the stored size and data consistent.
                    data = source.read_bytes()
                    stamp = time.localtime(source.stat().st_mtime)[:6]
                except OSError as exc:
                    result.skipped.append(f"{arcname} ({exc.strerror or exc})")
                    continue
                if transform is not None:
                    try:
                        data = transform(data)
                    except Exception:  # noqa: BLE001 - never ship a file unmasked
                        log.warning("Could not mask %s; left out of the export", arcname,
                                    exc_info=True)
                        result.skipped.append(f"{arcname} (could not be masked)")
                        continue
                info = zipfile.ZipInfo(arcname, date_time=max(stamp, (1980, 1, 1, 0, 0, 0)))
                info.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(info, data)
                result.files += 1
                result.bytes += len(data)
                included.append(f"{arcname}  ({len(data)} bytes)")
            for arcname, text in (extras or {}).items():
                data = text.encode("utf-8")
                zf.writestr(arcname, data)
                included.append(f"{arcname}  ({len(data)} bytes, made at export)")
            lines = [header.rstrip(), ""] if header else []
            lines += [f"Included ({result.files} files):", *included]
            if result.skipped:
                lines += ["", f"Skipped ({len(result.skipped)}):", *result.skipped]
            zf.writestr("export-info.txt", "\n".join(lines) + "\n")
        os.replace(part, dest)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink()
        raise
    return result


def export(cfg, dest: Path, *, version: str = "") -> ExportResult:
    """Collect every log for ``cfg`` into the zip at ``dest``."""
    from . import applog, launch

    launcher_dirs = [applog.log_dir(cfg.project_root)]
    fallback = applog._fallback_dir()
    if fallback.is_dir() and os.path.normcase(fallback) != os.path.normcase(launcher_dirs[0]):
        launcher_dirs.append(fallback)
    wrapper_dir = None
    with contextlib.suppress(Exception):
        wrapper_dir = launch._steam_wrapper_root(cfg)
    game_docs = getattr(cfg, "documents", None)
    entries = gather(launcher_dirs, wrapper_dir, game_docs)
    header = (
        f"AoE4 Replay Launcher {version}\n"
        f"Exported {time.strftime('%Y-%m-%d %H:%M:%S %z')}"
    )
    began = time.monotonic()
    extras = {}
    try:
        extras["steam-launch-options.txt"] = steam_report(cfg)
    except Exception:  # noqa: BLE001 - the logs still go out without it
        log.warning("Could not describe the Steam launch options", exc_info=True)
    names = steam_names(entries)
    result = write_zip(
        entries, Path(dest), header=header, extras=extras,
        transform=lambda data: mask_log(data, names),
    )
    log.info(
        "Logs exported: %d files, %d bytes, %d skipped, %.1f s",
        result.files, result.bytes, len(result.skipped), time.monotonic() - began,
    )
    for item in result.skipped:
        log.info("Log export skipped %s", item)
    return result
