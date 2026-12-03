"""The search box over the downloaded replays."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

from aoe4replay import replaysearch as rs


def _summary(**kw) -> dict:
    base = {"name1": "SAS", "civ1": "OTT", "name2": "Puppy", "civ2": "MON",
            "map": "Dry Arabia", "kind": "rm_1v1", "started_at": datetime(2026, 11, 10)}
    base.update(kw)
    return base


REPLAYS = {
    "a.rec": _summary(),
    "b.rec": None,  # no match details
    "c.rec": _summary(map="Frisian Marshes", civ1="ENG", civ2="FRE"),
    "d.rec": _summary(name1="Ann", name2="Bo",
                      team1=[{"name": "Ann", "civ": "HRE"}, {"name": "Cem", "civ": "JPN"}],
                      team2=[{"name": "Bo", "civ": "RUS"}, {"name": "Dee", "civ": "FRE"}]),
    "e.rec": _summary(name1="X", name2="Y",
                      _lobby=[{"name": "X", "civ": "CHI"}, {"name": "Y", "civ": "DEL"},
                              {"name": "Zed", "civ": "ABB"}]),
}


def _search(query: str) -> list[str]:
    paths = [Path(name) for name in REPLAYS]
    return [p.name for p in rs.search(paths, query, lambda p: REPLAYS[p.name])]


def test_an_empty_search_keeps_everything_in_order() -> None:
    assert _search("") == _search("   ") == list(REPLAYS)


def test_any_player_in_team_games_and_ffa_is_found() -> None:
    assert _search("dee") == ["d.rec", "b.rec"]   # a 4v4 teammate of the opponent
    assert _search("ZED") == ["e.rec", "b.rec"]   # a third FFA player
    assert _search(" sas ") == ["a.rec", "c.rec", "b.rec"]


def test_the_map_a_civ_tag_or_name_and_the_file_name_are_found() -> None:
    assert _search("frisian") == ["c.rec", "b.rec"]
    assert _search("fre") == ["c.rec", "d.rec", "b.rec"]
    assert _search("ottomans") == ["a.rec", "b.rec"]
    assert _search("e.rec") == ["e.rec", "b.rec"]


def test_no_match_still_lists_the_replays_without_details() -> None:
    assert _search("nobody") == ["b.rec"]


def test_players_lists_each_once() -> None:
    assert rs.players(REPLAYS["d.rec"]) == [
        ("Ann", "HRE"), ("Cem", "JPN"), ("Bo", "RUS"), ("Dee", "FRE"),
    ]
    assert rs.players(REPLAYS["a.rec"]) == [("SAS", "OTT"), ("Puppy", "MON")]


def test_every_civ_tag_the_rows_use_has_a_name() -> None:
    from aoe4replay import customgames, panel

    assert set(panel.CIV_IMAGES) <= set(rs.CIV_NAMES)
    assert set(customgames._RACE_ABBREV.values()) <= set(rs.CIV_NAMES)


def test_the_panel_searches_with_saved_details() -> None:
    from aoe4replay import panel

    ids = {"a.rec": 1, "b.rec": None, "c.rec": 3}
    fake = SimpleNamespace(
        _dl_files=[Path("a.rec"), Path("b.rec"), Path("c.rec")],
        dl_search=SimpleNamespace(get=lambda: "frisian"),
        _replay_game_id=lambda p: ids[p.name],
        _info_cache={1: _summary(), 3: _summary(map="Frisian Marshes")},
    )
    assert [p.name for p in panel.Panel._searched_downloads(fake)] == ["c.rec", "b.rec"]


def test_a_custom_lobby_of_more_than_two_hovers_like_an_ffa() -> None:
    from aoe4replay import panel

    lobby = [{"name": n, "civ": c, "_pid": i} for i, (n, c) in
             enumerate((("A", "FRE"), ("B", "ENG"), ("C", "MON")), 1)]
    custom = {"kind": "custom", "team1": [], "team2": [], "_lobby": lobby}
    shown = panel.Panel._with_lobby_rosters(custom)
    assert shown["team1"] == shown["team2"] == lobby and custom["team1"] == []  # a copy
    one_v_one = {"kind": "custom", "team1": [], "team2": [], "_lobby": lobby[:2]}
    assert panel.Panel._with_lobby_rosters(one_v_one) is one_v_one  # nothing to reveal
    ranked = {"kind": "rm_2v2", "team1": lobby[:2], "team2": lobby[2:], "_lobby": lobby}
    assert panel.Panel._with_lobby_rosters(ranked) is ranked  # real teams kept
