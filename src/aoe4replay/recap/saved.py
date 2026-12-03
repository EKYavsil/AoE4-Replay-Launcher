"""The last recap, kept on disk until the next recap replaces it.

The recap has a folder of its own. Storing a recap first empties that folder,
then writes the pages (the same JPEGs the download zip holds) and last a small
``recap.json``: the player's name and what the Game of the Year button needs to
fetch that match again. No match history is kept. The folder therefore never
holds more than one recap, and a set without its ``recap.json`` (a write cut
short) is not shown. Once the recap period is over :func:`forget` removes
everything the feature left in the data folder.
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import YEAR, render

if TYPE_CHECKING:
    from PIL import Image

_log = logging.getLogger(__name__)

FOLDER = f"recap-{YEAR}-pages"
# The start-up notice's "Don't show again" choice.
NOTICE_FILE = f"recap-{YEAR}.json"
INFO_FILE = "recap.json"
_PAGE = "page-{:02}.jpg"
# More than a recap ever has; anything past it is not read.
MAX_PAGES = 16
_MAX_NAME = 64


@dataclass(frozen=True)
class YearMatch:
    """Enough to fetch the Game of the Year and download its replay again."""

    game_id: int
    profile_id: int
    opponent_id: int | None
    player_ids: tuple[int, ...]  # the profile first, then everyone else in the game


@dataclass(frozen=True)
class Kept:
    name: str
    images: tuple[Image.Image, ...]
    year_match: YearMatch | None = None


def folder(root: Path) -> Path:
    return root / "data" / FOLDER


def store(root: Path, name: str, images, year_match: YearMatch | None = None) -> None:
    """Empty the folder, then keep these pages; no pages leaves it empty."""
    target = folder(root)
    shutil.rmtree(target, ignore_errors=True)
    if target.exists():
        raise OSError(f"could not empty {target}")
    target.mkdir(parents=True)
    images = tuple(images)[:MAX_PAGES]
    if not images:
        return
    for number, image in enumerate(images, 1):
        (target / _PAGE.format(number)).write_bytes(render.jpeg_bytes(image))
    info = {"name": name[:_MAX_NAME], "pages": len(images)}
    if year_match is not None:
        info["year_match"] = {
            "game_id": year_match.game_id,
            "profile_id": year_match.profile_id,
            "opponent_id": year_match.opponent_id,
            "player_ids": list(year_match.player_ids),
        }
    # Written last: its presence says every page above is complete.
    (target / INFO_FILE).write_text(json.dumps(info), encoding="utf-8")


def _positive_id(value: object) -> bool:
    return type(value) is int and value > 0


def _year_match(data: object) -> YearMatch | None:
    if not isinstance(data, dict):
        return None
    game_id, profile_id = data.get("game_id"), data.get("profile_id")
    opponent_id, player_ids = data.get("opponent_id"), data.get("player_ids")
    if not (
        _positive_id(game_id)
        and _positive_id(profile_id)
        and (opponent_id is None or _positive_id(opponent_id))
        and isinstance(player_ids, list)
        and 0 < len(player_ids) <= 16
        and all(_positive_id(pid) for pid in player_ids)
        and player_ids[0] == profile_id
    ):
        return None
    return YearMatch(game_id, profile_id, opponent_id, tuple(player_ids))


def load(root: Path) -> Kept | None:
    """The kept recap, or None when there is none or it is incomplete or damaged."""
    from PIL import Image as PILImage

    target = folder(root)
    try:
        info = json.loads((target / INFO_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(info, dict):
        return None
    name, count = info.get("name"), info.get("pages")
    if not isinstance(name, str) or type(count) is not int or not 0 < count <= MAX_PAGES:
        return None
    pages = []
    for number in range(1, count + 1):
        try:
            with PILImage.open(target / _PAGE.format(number)) as source:
                if source.format != "JPEG":
                    raise ValueError("not a JPEG")
                pages.append(source.convert("RGB"))
        except Exception:  # noqa: BLE001 - a damaged page drops the set, not the tab
            _log.warning("Kept recap page %d is unreadable", number, exc_info=True)
            return None
    return Kept(name[:_MAX_NAME], tuple(pages), _year_match(info.get("year_match")))


def forget(root: Path) -> None:
    """Remove the kept recap and the notice choice."""
    shutil.rmtree(folder(root), ignore_errors=True)
    try:
        (root / "data" / NOTICE_FILE).unlink(missing_ok=True)
    except OSError:
        _log.warning("Could not remove the recap notice choice", exc_info=True)
