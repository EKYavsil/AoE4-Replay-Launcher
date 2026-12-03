"""The custom-games tab's two sources, and the shape they both have to produce.

The community match API answers in one request and with more detail; the official
one needs a request per match and cannot name a map. Either may be the one that
answers, so what matters is that a row looks the same whichever did, and that an
unreadable response falls through instead of breaking the tab.
"""

from __future__ import annotations

import io
import urllib.error

import pytest

from aoe4replay import customgames as cg


@pytest.fixture(autouse=True)
def _no_race_table(monkeypatch):
    """Keep the civ-id table out of these tests; it has its own request."""
    monkeypatch.setattr(cg, "_races_cache", {2121948: "JDA", 136150: "DEL"})


def test_races_table_is_not_remembered_when_the_request_fails(monkeypatch) -> None:
    """A single failed request must not cost civ icons for the rest of the run."""
    monkeypatch.setattr(cg, "_races_cache", None)
    monkeypatch.setattr(cg, "_get_json", lambda _url: None)
    assert cg._civ_abbrev_for(2121948) == ""
    assert cg._races_cache is None  # nothing cached, so the next call retries

    monkeypatch.setattr(
        cg, "_get_json", lambda _url: {"races": [{"id": 2121948, "name": "French_Ha_01"}]}
    )
    assert cg._civ_abbrev_for(2121948) == "JDA"


def test_races_table_maps_every_known_internal_name() -> None:
    """The twenty-five the server lists today all have an icon key."""
    assert len(cg._RACE_ABBREV) == 25
    assert len(set(cg._RACE_ABBREV.values())) == 25  # no two civs share a key
    assert cg._RACE_ABBREV["sultanate"] == "DEL"  # not "SUL": the icon key wins
    assert cg._RACE_ABBREV["vikings"] == "VIK"


def test_community_games_returns_none_when_the_response_is_unreadable(monkeypatch) -> None:
    """None means "ask the other service"; [] would mean "there are none"."""
    for bad in (None, {}, {"wrong_key": []}):
        monkeypatch.setattr(cg, "_get_json", lambda _url, b=bad: b)
        assert cg._community_games(1) is None


def test_community_games_survives_a_malformed_response(monkeypatch) -> None:
    for bad in (
        {"matchHistoryStats": "not a list"},
        {"matchHistoryStats": [None, 7, "x"]},
        {"matchHistoryStats": [{"matchtype_id": 0, "id": 1, "matchhistorymember": "no"}]},
        {"matchHistoryStats": [{"matchtype_id": 0, "id": 2}], "profiles": "not a list"},
    ):
        monkeypatch.setattr(cg, "_get_json", lambda _url, b=bad: b)
        rows = cg._community_games(1)
        assert isinstance(rows, list)


def test_community_games_builds_a_row_the_shared_renderer_can_draw(monkeypatch) -> None:
    import base64
    import json
    import zlib

    options = base64.b64encode(
        zlib.compress(
            json.dumps({"mapName": "lipany", "localizedMapName": "Lipany"}).encode()
        )
    ).decode()
    monkeypatch.setattr(
        cg,
        "_get_json",
        lambda _url: {
            "matchHistoryStats": [
                {
                    "id": 42,
                    "matchtype_id": 0,
                    "startgametime": 1_700_000_000,
                    "completiontime": 1_700_000_600,
                    "options": options,
                    "matchurls": [{"profile_id": 1}],
                    "matchhistorymember": [
                        {"profile_id": 1, "civilization_id": 2121948, "outcome": 1},
                        {"profile_id": 2, "civilization_id": 136150, "outcome": 0},
                    ],
                }
            ],
            "profiles": [
                {"profile_id": 1, "alias": "me"},
                {"profile_id": 2, "alias": "them"},
            ],
        },
    )
    (row,) = cg._community_games(1)
    assert row["game_id"] == 42
    assert (row["name1"], row["civ1"]) == ("me", "JDA")
    assert (row["name2"], row["civ2"]) == ("them", "DEL")
    assert row["map"] == "Lipany"  # the official API never names this
    assert row["duration"] == 600
    assert row["winner"] == 1  # outcome 1 for the queried profile
    assert row["kind"] == "custom"
    assert row["team1"] == [] and row["team2"] == []  # matchup hover stays off
    assert [p["name"] for p in row["_lobby"]] == ["me", "them"]
    assert row["_replay_available"] is True


def test_community_games_skips_other_match_types(monkeypatch) -> None:
    monkeypatch.setattr(
        cg,
        "_get_json",
        lambda _url: {"matchHistoryStats": [{"id": 1, "matchtype_id": 1}]},
    )
    assert cg._community_games(1) == []


# --- being rate limited ------------------------------------------------------
#
# A 429 is the one failure the user can act on, so it must reach them. The tab
# reads two Relic services and neither is aoe4world, so the message must not say
# otherwise either.


def _http_error(code: int):
    def raise_it(*_args, **_kwargs):
        raise urllib.error.HTTPError("url", code, "x", {}, io.BytesIO(b""))

    return raise_it


def test_a_rate_limited_community_api_falls_back_rather_than_failing(monkeypatch) -> None:
    """One throttled service is not an outage while the other still answers."""
    monkeypatch.setattr(cg, "_get_json", lambda _url: None)
    monkeypatch.setattr(cg, "_official_games", lambda _pid: [{"started_at": None}])
    assert cg.custom_games(1) == [{"started_at": None}]


def test_a_rate_limited_match_list_reaches_the_caller(monkeypatch) -> None:
    """``custom_games`` must not suppress the fallback's own failure."""
    monkeypatch.setattr(cg, "_get_json", lambda _url: None)
    monkeypatch.setattr(cg, "_post_json", _http_error(429))
    with pytest.raises(urllib.error.HTTPError) as caught:
        cg.custom_games(1)
    assert caught.value.code == 429


def test_a_rate_limited_detail_stops_instead_of_returning_blank_rows(monkeypatch) -> None:
    """Absorbing it would hand back ten rows of blanks that read as real data."""
    monkeypatch.setattr(cg, "_get_json", lambda _url: None)
    monkeypatch.setattr(cg, "match_list", lambda _pid: [{"matchId": "7"}] * 3)
    monkeypatch.setattr(cg, "match_detail", _http_error(429))
    with pytest.raises(urllib.error.HTTPError):
        cg.custom_games(1)


def test_an_ordinary_detail_failure_is_still_absorbed(monkeypatch) -> None:
    """A per-match hiccup must not cost the whole page — only a 429 stops."""
    monkeypatch.setattr(cg, "_get_json", lambda _url: None)
    monkeypatch.setattr(cg, "match_list", lambda _pid: [{"matchId": "7"}])
    monkeypatch.setattr(cg, "match_detail", _http_error(500))
    rows = cg.custom_games(1)
    assert len(rows) == 1 and rows[0]["game_id"] == 7


def test_the_panel_turns_a_429_into_the_actionable_message() -> None:
    """Flattening it into "something went wrong" loses the only usable advice."""
    from aoe4replay import aoe4world, panel

    rate_limited = urllib.error.HTTPError("url", 429, "x", {}, io.BytesIO(b""))
    assert panel.Panel._api_error_text(rate_limited, "x") == aoe4world.RATE_LIMIT_MSG
    # ...and the same wording the other tabs already show for aoe4world's 429.
    assert panel.Panel._api_error_text(aoe4world.Aoe4WorldError(aoe4world.RATE_LIMIT_MSG)) == (
        aoe4world.RATE_LIMIT_MSG
    )


def test_the_panel_names_the_service_it_actually_contacted() -> None:
    """The Custom tab never reads aoe4world; saying so sends the user elsewhere."""
    from aoe4replay import panel

    assert "aoe4world" in panel.Panel._api_error_text(OSError("x"))
    assert "aoe4world" not in panel.Panel._api_error_text(OSError("x"), "Relic")


# ---- one match by its id (details for a replay aoe4world doesn't know) ----------

def _match_payload(match_id: int, code: int = 0) -> bytes:
    import json as _json

    match = {
        "id": match_id, "matchtype_id": 0, "startgametime": 1795882265,
        "completiontime": 1795883215, "options": "",
        "matchhistorymember": [
            {"profile_id": 1, "civilization_id": 0, "outcome": 0},
            {"profile_id": 2, "civilization_id": 0, "outcome": 1},
        ],
        "matchurls": [{"profile_id": 2}],
    }
    return _json.dumps({
        "result": {"code": code}, "matchHistory": [match],
        "profiles": [{"profile_id": 1, "alias": "Ann"}, {"profile_id": 2, "alias": "Bo"}],
    }).encode()


def test_match_summary_by_id_is_seen_from_the_given_side(monkeypatch) -> None:
    monkeypatch.setattr(cg.nethttp, "get", lambda *_a, **_k: (200, _match_payload(9)))
    monkeypatch.setattr(cg, "_civ_abbrev_for", lambda _r: "ENG")
    row = cg.match_summary(9, 2)
    assert (row["name1"], row["name2"], row["winner"]) == ("Bo", "Ann", 2)
    assert row["duration"] == 950 and row["kind"] == "custom"
    row = cg.match_summary(9, None)  # no side known: the first listed
    assert row["name1"] == "Ann"


def test_match_summary_says_none_for_an_unknown_match(monkeypatch) -> None:
    monkeypatch.setattr(cg.nethttp, "get",
                        lambda *_a, **_k: (200, b'{"result": {"code": 0}, "matchHistory": []}'))
    assert cg.match_summary(9) is None
    monkeypatch.setattr(cg.nethttp, "get", lambda *_a, **_k: (200, _match_payload(8)))
    assert cg.match_summary(9) is None  # a different match came back


def test_match_summary_raises_when_it_could_not_ask(monkeypatch) -> None:
    monkeypatch.setattr(cg.nethttp, "get", lambda *_a, **_k: (500, b""))
    with pytest.raises(cg.MatchLookupError):
        cg.match_summary(9)
    monkeypatch.setattr(cg.nethttp, "get", lambda *_a, **_k: (200, b"<html>"))
    with pytest.raises(cg.MatchLookupError):
        cg.match_summary(9)
