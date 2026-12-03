"""Synthetic aoe4world games-list entries for the recap tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

ME = 1001
TZ = UTC


def player(
    pid,
    *,
    name=None,
    civ="english",
    result="win",
    country="de",
    mmr=1200,
    rating=None,
    rating_diff=None,
    mmr_diff=None,
):
    return {
        "profile_id": pid,
        "name": name or f"player{pid}",
        "civilization": civ,
        "result": result,
        "country": country,
        "mmr": mmr,
        "mmr_diff": mmr_diff,
        "rating": rating,
        "rating_diff": rating_diff,
    }


def game(
    game_id,
    when,
    *,
    mine=None,
    rivals=(),
    mates=(),
    kind="rm_1v1",
    board="rm_solo",
    map_name="Dry Arabia",
    duration=1500,
    state="processed",
):
    """One finished game for ``ME`` (``mine`` overrides its player fields)."""
    own = [player(ME, **(mine or {}))]
    own += [player(pid, result=(mine or {}).get("result", "win")) for pid in mates]
    if not rivals:
        rivals = [player(2000 + game_id % 7, result="loss" if own[0]["result"] == "win" else "win")]
    return {
        "game_id": game_id,
        "started_at": when.isoformat(),
        "state": state,
        "ongoing": False,
        "kind": kind,
        "leaderboard": board,
        "map": map_name,
        "duration": duration,
        "teams": [[{"player": p} for p in own], [{"player": p} for p in rivals]],
    }


def at(month, day=10, hour=20):
    return datetime(2026, month, day, hour, tzinfo=TZ)


def year_of_games(count=30, start=None):
    """``count`` ranked 1v1 games, one a day, alternating two wins and a loss."""
    start = start or at(3, 1)
    games = []
    for index in range(count):
        result = "loss" if index % 3 == 2 else "win"
        rival = player(
            3000 + index % 4,
            name=f"rival{index % 4}",
            result="loss" if result == "win" else "win",
            mmr=1100 + index,
            country="tr" if index % 4 == 0 else "fr",
            civ="french",
        )
        games.append(
            game(
                10_000 + index,
                start + timedelta(days=index),
                mine={"result": result, "rating": 1000 + index * 5, "rating_diff": 10, "mmr": 1150},
                rivals=[rival],
                map_name="Dry Arabia" if index % 2 else "Lipany",
            )
        )
    return games
