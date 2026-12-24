"""Configuration loading.

Defaults live here; a ``config.local.toml`` (preferred) or ``config.toml`` at the
project root overlays them. Local config is gitignored so a Steam username never
gets committed. Relative paths are resolved against the project root.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import sys
import time
import tomllib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from . import applog

log = logging.getLogger(__name__)

# Built-in defaults, mirrored by config.example.toml for documentation.
_DEFAULTS: dict[str, dict[str, str]] = {
    "paths": {
        "steam_install": "",  # empty = auto-detect via Steam (any drive / library folder)
        "steam_exe": "",  # empty = auto-detect via Steam
        "repo": "repo",
        "depotdownloader": "tools/DepotDownloader.exe",
        "restic": "tools/restic.exe",
        "runasdate": "tools/RunAsDate.exe",
        "documents": "",  # empty = auto-detect the real Documents folder (handles OneDrive)
    },
    "steam": {"username": ""},
    "app": {"app_id": "1466860", "default_depot": "1466861"},
}

_CONFIG_FILENAMES = ("config.local.toml", "config.toml")
_BROKEN_SUFFIX = ".broken-"  # added to the name of a file that could not be read


class ConfigError(ValueError):
    """The config file is there but cannot be used."""

    def __init__(self, path: Path, reason: str) -> None:
        super().__init__(f"{path.name}: {reason}")
        self.path = path
        self.reason = reason


@dataclass(frozen=True)
class Config:
    """Resolved, absolute configuration for one invocation."""

    project_root: Path
    steam_install: Path
    steam_exe: Path
    repo: Path
    depotdownloader: Path
    restic: Path
    runasdate: Path
    documents: Path
    steam_username: str
    app_id: str
    default_depot: str

    @property
    def playback_dir(self) -> Path:
        return self.documents / "playback"

    @property
    def downloads_dir(self) -> Path:
        return self.project_root / "downloads"

    @property
    def mods_dir(self) -> Path:
        return self.documents / "mods"


def _looks_like_root(path: Path) -> bool:
    return (path / "data" / "aoe4-build-map.json").is_file() or (path / "pyproject.toml").is_file()


def _writable_dir(path: Path) -> bool:
    """True if we can create ``path`` and write a file inside it."""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write_test"
        probe.write_text("", encoding="ascii")
        probe.unlink()
        return True
    except OSError:
        return False


def _seed_runtime_data(root: Path) -> None:
    """First run of the packaged exe: copy the files the source tree ships
    (config + an initial build map / manifest history) out of the PyInstaller
    bundle into the writable ``root``. The build map then self-updates from the
    network at startup, so the bundled copy is only a starting point. Existing
    files are never overwritten, so user edits and accumulated data survive.
    """
    meipass = getattr(sys, "_MEIPASS", None)
    if not meipass:
        return
    seed = Path(meipass) / "seed_data"
    (root / "data").mkdir(parents=True, exist_ok=True)
    pairs = [
        (seed / "config.example.toml", root / "config.example.toml"),
        (seed / "config.example.toml", root / "config.local.toml"),
        (seed / "aoe4-build-map.json", root / "data" / "aoe4-build-map.json"),
        (seed / "aoe4-manifest-history.json", root / "data" / "aoe4-manifest-history.json"),
    ]
    for src, dst in pairs:
        if src.is_file() and not dst.exists():
            with contextlib.suppress(OSError):
                shutil.copyfile(src, dst)


def _frozen_root() -> Path:
    """Writable data root for the packaged exe.

    Velopack (our installer / auto-update framework) runs the app from
    ``<RootAppDir>/current/`` and **replaces that whole ``current`` folder on
    every update**, so all persistent data (config, build map, the multi-GB
    restic repo, downloads, tools) must live in ``RootAppDir`` — one level up —
    which Velopack preserves across updates. We detect a Velopack install by its
    ``sq.version`` marker next to the exe (or ``Update.exe`` in RootAppDir).

    Without Velopack (legacy plain-PyInstaller portable build) data stays next to
    the exe as before. If neither location is writable (e.g. under Program Files),
    fall back to ``%LocalAppData%\\AoE4ReplayLauncher``.
    """
    exe_dir = Path(sys.executable).resolve().parent
    root_app_dir = exe_dir.parent
    is_velopack = (exe_dir / "sq.version").is_file() or (root_app_dir / "Update.exe").is_file()
    if is_velopack and _writable_dir(root_app_dir):
        return root_app_dir
    if _writable_dir(exe_dir):
        return exe_dir
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or str(Path.home())
    root = Path(base) / "AoE4ReplayLauncher"
    root.mkdir(parents=True, exist_ok=True)
    return root


def find_project_root() -> Path:
    """Locate the project root: where data/, config and the restic repo live.

    With an editable install the package sits in ``<repo>/src/aoe4replay`` so the
    third parent is the repo. With a plain ``pip install .`` the package is copied
    into site-packages (its third parent would be ``.venv/Lib``), so fall back to
    an env override (set by the launcher) or a search up from the working
    directory for the project marker. A frozen (PyInstaller) build keeps its data
    next to the exe (or under %APPDATA%) and seeds it from the bundle on first run.
    """
    override = os.environ.get("AOE4REPLAY_ROOT")
    if override:
        return Path(override).expanduser().resolve()

    if getattr(sys, "frozen", False):
        root = _frozen_root()
        _seed_runtime_data(root)
        return root

    # Editable install: src/aoe4replay/config.py -> parents[2] is the repo root.
    editable = Path(__file__).resolve().parents[2]
    if _looks_like_root(editable):
        return editable

    # Plain install (copied to site-packages): the user runs from the cloned repo.
    cwd = Path.cwd().resolve()
    for candidate in (cwd, *cwd.parents):
        if _looks_like_root(candidate):
            return candidate
    return editable  # last resort, keeps the previous behaviour


def _resolve(root: Path, value: str) -> Path:
    p = Path(value).expanduser()
    return p if p.is_absolute() else (root / p)


# AoE4 stores its data under the user's real Documents folder, which Windows can
# redirect to OneDrive (and localise, e.g. "Belgeler"). A hardcoded ~/Documents
# misses that, so the replay lands where the game never looks. These resolve the
# actual folder. An empty config value (or the old hardcoded default) auto-detects.
_OLD_DEFAULT_DOCUMENTS = "~/Documents/My Games/Age of Empires IV"
_GAME_DOCS_SUBPATH = ("My Games", "Age of Empires IV")


def _known_documents() -> Path | None:
    """The real Documents folder via the Windows known-folder API (a single
    instant lookup — no scanning — that honours OneDrive redirection)."""
    try:
        import ctypes
        from ctypes import wintypes

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        # FOLDERID_Documents = {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
        folder = _GUID(
            0xFDD39AD0, 0x238F, 0x46AF,
            (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7),
        )
        ptr = ctypes.c_wchar_p()
        if ctypes.windll.shell32.SHGetKnownFolderPath(
            ctypes.byref(folder), 0, None, ctypes.byref(ptr)
        ) != 0:
            return None
        try:
            return Path(ptr.value) if ptr.value else None
        finally:
            ctypes.windll.ole32.CoTaskMemFree(ptr)
    except Exception:  # noqa: BLE001 - any failure falls through to other methods
        return None


def _registry_documents() -> Path | None:
    """The Documents folder from the user shell-folders registry key (fallback)."""
    try:
        import winreg

        sub = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub) as handle:
            value, _ = winreg.QueryValueEx(handle, "Personal")
        return Path(os.path.expandvars(value))
    except OSError:
        return None


# Files the game itself writes, used to recognise its folder among candidates.
# Deliberately not "mods": a player with no mods still has the others.
_GAME_MARKERS = ("local.ini", "warnings.log", "playback", "mods")


def _documents_candidates() -> list[Path]:
    """Every Documents folder the game's data could plausibly sit in, best first.

    The known-folder API is asked first because it is the answer Windows itself
    gives, redirection included. The OneDrive roots are listed as well for the
    case the API and the game disagree — see :func:`_default_documents`.
    """
    sources = (
        _known_documents(),
        _registry_documents(),
        Path.home() / "Documents",
        *(
            Path(value) / "Documents"
            for value in (
                os.environ.get("ONEDRIVE"),
                os.environ.get("ONEDRIVECONSUMER"),
                os.environ.get("ONEDRIVECOMMERCIAL"),
            )
            if value
        ),
    )
    found: list[Path] = []
    for base in sources:
        if base is None:
            continue
        base = Path(base)
        if base not in found:
            found.append(base)
    return found


def _game_folder_age(path: Path) -> float | None:
    """How recently the game touched this folder, or None if it never did."""
    stamps = []
    for marker in _GAME_MARKERS:
        with contextlib.suppress(OSError):
            stamps.append((path / marker).stat().st_mtime)
    return max(stamps) if stamps else None


def _default_documents() -> Path:
    """``<real Documents>/My Games/Age of Empires IV``, verified to be the one.

    The known-folder API already honours OneDrive redirection, so normally its
    answer is simply right. What it cannot tell us is whether the game agrees:
    turning redirection on *after* the game has created its folder leaves the
    data in the un-redirected path while the API reports the redirected one. Both
    then exist, and reading the wrong one makes the launcher believe no mods are
    installed — which now refuses every modded replay.

    So the candidates are checked for files the game writes itself, and the most
    recently touched wins: whichever folder the game is actually using is the one
    being written to on every launch. With no candidate showing any sign of the
    game — a fresh install — the API's answer stands, since that is where the
    game will create it.
    """
    candidates = [base.joinpath(*_GAME_DOCS_SUBPATH) for base in _documents_candidates()]
    live = [(age, path) for path in candidates if (age := _game_folder_age(path)) is not None]
    if live:
        return max(live, key=lambda pair: pair[0])[1]
    if candidates:
        return candidates[0]
    return Path.home().joinpath("Documents", *_GAME_DOCS_SUBPATH)


# The game and Steam may live on any drive / in any Steam library folder, so a
# hardcoded "C:\Program Files (x86)\Steam\..." misses most non-default setups.
# These find the real locations from Steam's own registry + libraryfolders.vdf.
_OLD_DEFAULT_STEAM_INSTALL = "C:/Program Files (x86)/Steam/steamapps/common/Age of Empires IV"
_OLD_DEFAULT_STEAM_EXE = "C:/Program Files (x86)/Steam/steam.exe"


def _steam_path() -> Path | None:
    """Steam's install directory from the registry (works on any drive)."""
    import winreg

    for hive, sub, name in (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    ):
        try:
            with winreg.OpenKey(hive, sub) as handle:
                value, _ = winreg.QueryValueEx(handle, name)
        except OSError:
            continue
        path = Path(value)
        if path.is_dir():
            return path
    return None


def _steam_libraries(steam: Path) -> list[Path]:
    """All Steam library folders: the main install plus those in libraryfolders.vdf."""
    import re

    libraries = [steam]
    for vdf in (
        steam / "steamapps" / "libraryfolders.vdf",
        steam / "config" / "libraryfolders.vdf",
    ):
        try:
            text = vdf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        # Both vdf shapes store library paths as drive-rooted quoted values.
        for raw in re.findall(r'"[^"]*"\s+"([A-Za-z]:[^"]*)"', text):
            libraries.append(Path(raw.replace("\\\\", "\\")))
        break
    seen: set[str] = set()
    unique: list[Path] = []
    for lib in libraries:
        key = str(lib).lower()
        if key not in seen:
            seen.add(key)
            unique.append(lib)
    return unique


def _find_game_install(app_id: str) -> Path | None:
    """Locate the installed game across Steam's library folders, or None."""
    import re

    steam = _steam_path()
    if steam is None:
        return None
    for lib in _steam_libraries(steam):
        acf = lib / "steamapps" / f"appmanifest_{app_id}.acf"
        try:
            text = acf.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        match = re.search(r'"installdir"\s+"([^"]+)"', text)
        if match:
            return lib / "steamapps" / "common" / match.group(1)
    return None


def _default_steam_install(app_id: str) -> Path:
    """The installed game folder (any drive/library), or the legacy default."""
    return _find_game_install(app_id) or Path(_OLD_DEFAULT_STEAM_INSTALL)


def _default_steam_exe() -> Path:
    """steam.exe next to the detected Steam install, or the legacy default."""
    steam = _steam_path()
    if steam is not None and (steam / "steam.exe").is_file():
        return steam / "steam.exe"
    return Path(_OLD_DEFAULT_STEAM_EXE)


def _deep_merge(base: dict, overlay: dict) -> dict:
    out = {k: dict(v) if isinstance(v, dict) else v for k, v in base.items()}
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _parse(path: Path) -> dict:
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8-sig"))  # some editors add a BOM
    except UnicodeDecodeError as exc:
        raise ConfigError(path, "it is not saved as UTF-8 text") from exc
    except tomllib.TOMLDecodeError as exc:
        reason = str(exc)
        if "Unescaped" in reason or "hex value" in reason:
            reason += '. Write folders with "/" instead of "\\"'
        raise ConfigError(path, reason) from exc
    except OSError as exc:
        raise ConfigError(path, exc.strerror or str(exc)) from exc
    for section, defaults in _DEFAULTS.items():
        values = data.get(section, {})
        if not isinstance(values, dict):
            raise ConfigError(path, f"[{section}] has to be a section")
        for key in defaults:
            value = values.get(key, "")
            if not isinstance(value, str) and (section == "paths" or not isinstance(value, int)):
                raise ConfigError(path, f"{key} has to be text in quotes")
    return data


def set_aside(path: Path) -> Path:
    """Rename a config file that cannot be read, so that the defaults apply."""
    kept = path.with_name(f"{path.name}{_BROKEN_SUFFIX}{datetime.now():%Y%m%d%H%M%S}")
    path.rename(kept)
    log.warning("Set the unreadable %s aside as %s", path.name, kept.name)
    return kept


def files_set_aside(root: Path) -> list[Path]:
    return [path for name in _CONFIG_FILENAMES for path in root.glob(f"{name}{_BROKEN_SUFFIX}*")]


def _write(path: Path, text: str) -> None:
    """Replace the file in one step: cut short, the previous one is still whole."""
    partial = path.with_name(path.name + ".part")
    try:
        with partial.open("w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        for wait in (0.02, 0.05, 0.1, 0.2, None):
            try:
                os.replace(partial, path)
                return
            except PermissionError:  # a virus scanner holds a new file for a moment
                if wait is None:
                    raise
                time.sleep(wait)
    except OSError:
        with contextlib.suppress(OSError):
            partial.unlink(missing_ok=True)
        # A program that has the file open can forbid replacing but not writing it.
        path.write_text(text, encoding="utf-8")


def _read_config_file(root: Path, explicit: Path | None) -> dict:
    # An explicitly supplied --config must exist (and parse) — a typo'd path must
    # fail loudly, not silently fall back to defaults / project-local discovery.
    if explicit is not None and not explicit.is_file():
        raise FileNotFoundError(f"Config file not found: {explicit}")
    candidates = [explicit] if explicit else [root / name for name in _CONFIG_FILENAMES]
    for path in candidates:
        if path and path.is_file():
            try:
                data = _parse(path)
            except ConfigError:
                log.error("Config file %s cannot be used", path.name, exc_info=True)
                raise
            log.debug("Config read from %s", path.name)
            return data
    log.debug("No config file; using the defaults")
    return {}


def set_steam_username(root: Path, username: str) -> None:
    """Persist the Steam username into config.local.toml (created from the example
    if missing), updating only the [steam] username so other settings are kept."""
    import re

    path = root / "config.local.toml"
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        example = root / "config.example.toml"
        if example.is_file():
            text = example.read_text(encoding="utf-8")
        else:
            text = '[steam]\nusername = ""\n'
    line = f"username = {json.dumps(username, ensure_ascii=False)}"
    if re.search(r"(?m)^\s*username\s*=.*$", text):
        text = re.sub(r"(?m)^\s*username\s*=.*$", lambda _match: line, text, count=1)
    elif "[steam]" in text:
        text = text.replace("[steam]", f"[steam]\n{line}", 1)
    else:
        text = text.rstrip() + f"\n\n[steam]\n{line}\n"
    _write(path, text)
    applog.add_secret(username)
    log.info("Saved Steam account %s", "set" if username else "cleared")


def set_path_overrides(root: Path, overrides: dict[str, str]) -> None:
    """Persist ``[paths]`` overrides into config.local.toml so a user-picked folder
    sticks. Written with forward slashes in basic strings (no backslash-escaping
    headaches); other settings are preserved."""
    import re

    path = root / "config.local.toml"
    if path.is_file():
        text = path.read_text(encoding="utf-8")
    else:
        example = root / "config.example.toml"
        text = example.read_text(encoding="utf-8") if example.is_file() else "[paths]\n"
    for key, value in overrides.items():
        line = f'{key} = "{value.replace(chr(92), "/")}"'
        pattern = rf"(?m)^\s*{re.escape(key)}\s*=.*$"
        if re.search(pattern, text):
            text = re.sub(pattern, line, text, count=1)
        elif "[paths]" in text:
            text = text.replace("[paths]", f"[paths]\n{line}", 1)
        else:
            text = f"[paths]\n{line}\n{text}"
    _write(path, text)
    log.info("Saved path setting(s): %s", ", ".join(f"{k}={v}" for k, v in overrides.items()))


def load(config_path: Path | None = None) -> Config:
    """Load configuration, overlaying a local config file onto the defaults."""
    root = find_project_root()
    data = _deep_merge(_DEFAULTS, _read_config_file(root, config_path))

    paths = data["paths"]
    app_id = str(data["app"]["app_id"])

    # Auto-detect machine-specific paths unless the user set an explicit value
    # (empty or the old hardcoded default both mean "auto-detect").
    documents_cfg = paths["documents"]
    documents = (
        _default_documents()
        if documents_cfg in ("", _OLD_DEFAULT_DOCUMENTS)
        else _resolve(root, documents_cfg)
    )
    steam_install_cfg = paths["steam_install"]
    steam_install = (
        _default_steam_install(app_id)
        if steam_install_cfg in ("", _OLD_DEFAULT_STEAM_INSTALL)
        else _resolve(root, steam_install_cfg)
    )
    steam_exe_cfg = paths["steam_exe"]
    steam_exe = (
        _default_steam_exe()
        if steam_exe_cfg in ("", _OLD_DEFAULT_STEAM_EXE)
        else _resolve(root, steam_exe_cfg)
    )
    username = str(data["steam"]["username"])
    applog.add_secret(username)  # never written to a log in the clear
    _log_resolved(root, documents, documents_cfg, steam_install, steam_install_cfg,
                  steam_exe, bool(username))
    return Config(
        project_root=root,
        steam_install=steam_install,
        steam_exe=steam_exe,
        repo=_resolve(root, paths["repo"]),
        depotdownloader=_resolve(root, paths["depotdownloader"]),
        restic=_resolve(root, paths["restic"]),
        runasdate=_resolve(root, paths["runasdate"]),
        documents=documents,
        steam_username=username,
        app_id=app_id,
        default_depot=str(data["app"]["default_depot"]),
    )


_last_resolved: tuple | None = None


def _log_resolved(root, documents, documents_cfg, steam_install, steam_install_cfg,
                  steam_exe, signed_in) -> None:
    """The paths this run uses, once per process (and again only if they change:
    the panel reloads the config after a sign-in)."""
    global _last_resolved
    with contextlib.suppress(Exception):
        current = (root, documents, steam_install, steam_exe, signed_in)
        if current == _last_resolved:
            return
        _last_resolved = current
        log.info("Data root: %s", root)
        log.info("Game documents: %s (%s; folder %s)", documents,
                 "detected" if documents_cfg in ("", _OLD_DEFAULT_DOCUMENTS) else "configured",
                 "exists" if documents.is_dir() else "missing")
        log.info("Game install: %s (%s; folder %s)", steam_install,
                 "detected" if steam_install_cfg in ("", _OLD_DEFAULT_STEAM_INSTALL)
                 else "configured",
                 "exists" if steam_install.is_dir() else "missing")
        log.info("Steam: %s (%s); saved Steam login: %s", steam_exe,
                 "found" if steam_exe.is_file() else "missing", "yes" if signed_in else "no")
