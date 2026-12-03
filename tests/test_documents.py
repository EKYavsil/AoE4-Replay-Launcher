"""Finding the game's Documents folder when OneDrive has moved it.

OneDrive's "Back up your folders" redirects Documents, and the two failure
modes are not symmetric. Redirection switched on *before* the game ever ran
is handled by Windows itself: the known-folder API returns the OneDrive path
and nothing else is needed. Switched on *after* the game created its folder,
both paths exist, and trusting the API alone points the launcher at an empty
folder — ``installed_mods`` then reports nothing installed and every modded
replay is refused with "this mod is not installed" while it plainly is.

So the folder is not merely computed, it is recognised: among the candidates,
the one the game most recently wrote to wins. These tests pin that choice,
including the cases where the API is right and must not be second-guessed.

``Path.home`` is stubbed as well as the two lookups — the real home directory
is itself a candidate, and on a machine that actually plays the game its real
markers outrank any fixture.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from pathlib import Path

import pytest

from aoe4replay import config

SUB = config._GAME_DOCS_SUBPATH


@pytest.fixture
def home(monkeypatch) -> Path:
    """An isolated world: home, the known folder and OneDrive all under a temp dir."""
    root = Path(tempfile.mkdtemp(prefix="docs_test_"))
    monkeypatch.setattr(Path, "home", staticmethod(lambda: root))
    monkeypatch.setattr(config, "_registry_documents", lambda: None)
    monkeypatch.setenv("ONEDRIVE", str(root / "OneDrive"))
    monkeypatch.delenv("ONEDRIVECONSUMER", raising=False)
    monkeypatch.delenv("ONEDRIVECOMMERCIAL", raising=False)
    try:
        yield root
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _played(base: Path, *, marker: str = "local.ini", ago: float = 0.0) -> Path:
    """A game folder under ``base``, last touched ``ago`` seconds in the past."""
    folder = base.joinpath(*SUB)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / marker
    if marker in ("playback", "mods"):
        target.mkdir(exist_ok=True)
    else:
        target.write_text("x", encoding="ascii")
    stamp = time.time() - ago
    os.utime(target, (stamp, stamp))
    return folder


def _choose(monkeypatch, known: Path | None) -> Path:
    monkeypatch.setattr(config, "_known_documents", lambda: known)
    return config._default_documents()


def test_the_api_answer_is_taken_when_the_game_is_there(home, monkeypatch) -> None:
    """The normal case, redirection or not: do not out-think Windows."""
    plain = _played(home / "Documents")
    assert _choose(monkeypatch, home / "Documents") == plain


def test_redirection_switched_on_later_still_finds_the_real_data(home, monkeypatch) -> None:
    """The bug this exists for: the API says OneDrive, the data is still local.

    Taking the API's word here leaves ``installed_mods`` empty and refuses every
    modded replay with a reason that is false.
    """
    plain = _played(home / "Documents")
    assert _choose(monkeypatch, home / "OneDrive" / "Documents") == plain


def test_a_real_migration_resolves_to_the_folder_now_in_use(home, monkeypatch) -> None:
    """Both folders exist; the one the game still writes to is the live one."""
    _played(home / "Documents", ago=86400)
    moved = _played(home / "OneDrive" / "Documents")
    assert _choose(monkeypatch, home / "Documents") == moved


def test_an_abandoned_onedrive_copy_does_not_win(home, monkeypatch) -> None:
    """The reverse: redirection was turned off and the OneDrive copy went stale."""
    plain = _played(home / "Documents")
    _played(home / "OneDrive" / "Documents", ago=86400)
    assert _choose(monkeypatch, home / "OneDrive" / "Documents") == plain


def test_a_fresh_install_keeps_the_api_answer(home, monkeypatch) -> None:
    """No game folder anywhere: the API says where the game will create it."""
    onedrive = home / "OneDrive" / "Documents"
    assert _choose(monkeypatch, onedrive) == onedrive.joinpath(*SUB)


@pytest.mark.parametrize("marker", config._GAME_MARKERS)
def test_each_marker_alone_identifies_the_folder(home, monkeypatch, marker) -> None:
    """A player who never opened the mods browser still has the other markers,
    and one who only subscribed to a mod has only ``mods`` — any one is enough."""
    plain = _played(home / "Documents", marker=marker)
    assert _choose(monkeypatch, home / "OneDrive" / "Documents") == plain


def test_an_unrelated_folder_is_not_mistaken_for_the_game(home, monkeypatch) -> None:
    """Something else wrote a file there; that is not the game's folder."""
    (home / "Documents").joinpath(*SUB).mkdir(parents=True)
    ((home / "Documents").joinpath(*SUB) / "readme.txt").write_text("x", encoding="ascii")
    onedrive = home / "OneDrive" / "Documents"
    assert _choose(monkeypatch, onedrive) == onedrive.joinpath(*SUB)


def test_no_answer_from_windows_does_not_crash(home, monkeypatch) -> None:
    """Both lookups failing must still yield a usable path."""
    assert _choose(monkeypatch, None).parts[-2:] == SUB
