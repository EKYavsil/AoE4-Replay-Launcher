"""The search box over the downloaded replays.

Local only: it reads the match details already saved for each replay, and
asks no server. A query matches any player's name (every player in a team game
or an FFA), the map, a civ (its tag or its name) or the file name. A replay
whose details aren't known can't be judged, so it isn't dropped: it is listed
after the ones that matched. The list keeps its own order (newest first).
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path

# Civ tags as rows show them, with names, so "french" finds FRE.
CIV_NAMES: dict[str, str] = {
    "ABB": "Abbasid Dynasty", "AYY": "Ayyubids", "BYZ": "Byzantines", "CHI": "Chinese",
    "DEL": "Delhi Sultanate", "ENG": "English", "FRE": "French", "GOL": "Golden Horde",
    "HRE": "Holy Roman Empire", "JDA": "Jeanne d'Arc", "JIN": "Jin Dynasty",
    "JPN": "Japanese", "LAN": "House of Lancaster", "MAC": "Macedonian Dynasty",
    "MAL": "Malians", "MON": "Mongols", "OOD": "Order of the Dragon", "OTT": "Ottomans",
    "RUS": "Rus", "SCO": "Scots", "SEN": "Sengoku Daimyo", "TMP": "Knights Templar",
    "TUG": "Tughlaq Dynasty", "VIK": "Vikings", "ZXL": "Zhu Xi's Legacy",
}


def players(summary: dict) -> list[tuple[str, str]]:
    """Every player in a match as (name, civ tag): the full rosters when the
    details have them (team games, FFA, custom lobbies), else the two sides."""
    found: list[tuple[str, str]] = []
    rosters = [*(summary.get("team1") or []), *(summary.get("team2") or [])]
    rosters += summary.get("_lobby") or []
    for player in rosters:
        if isinstance(player, dict):
            entry = (str(player.get("name") or ""), str(player.get("civ") or ""))
            if entry not in found:
                found.append(entry)
    named = {name for name, _ in found}
    for side in ("1", "2"):  # the two sides, when no roster lists them
        entry = (str(summary.get(f"name{side}") or ""), str(summary.get(f"civ{side}") or ""))
        if entry[0] and entry[0] not in named:
            found.append(entry)
            named.add(entry[0])
    return found


def matches(query: str, summary: dict, path: Path) -> bool:
    needle = query.strip().casefold()
    texts = [path.name, str(summary.get("map") or "")]
    for name, civ in players(summary):
        texts += [name, civ, CIV_NAMES.get(civ, "")]
    return any(needle in text.casefold() for text in texts if text)


def search(
    paths: Iterable[Path], query: str, summary_for: Callable[[Path], dict | None]
) -> list[Path]:
    """The replays matching ``query``, in the list's own order, followed by
    the ones without match details. An empty query lets everything through."""
    paths = list(paths)
    if not query.strip():
        return paths
    found: list[Path] = []
    unknown: list[Path] = []
    for path in paths:
        summary = summary_for(path)
        if summary is None:
            unknown.append(path)
        elif matches(query, summary, path):
            found.append(path)
    return found + unknown
