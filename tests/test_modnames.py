"""Turning a mod guid into the mod's title.

The guid and pack number a replay records say nothing a user can act on, so a
refusal to launch is only useful if it can name what is missing. These tests pin
the parts that work without a network: the byte-order conversion, the compressed
lobby blob, what this process remembers, and the wording shown to the user. The
request functions are exercised by hand — this repo has no mocking layer — and
are deliberately built so that failing them only costs the title.
"""

from __future__ import annotations

import base64
import json
import zlib

import pytest

from aoe4replay import modnames

# Captured verbatim from a live match record: the one vector that pins the byte
# order against real server data rather than against our own encoder.
BERBER_ARC = "6EUxHbLxf0KLsAZ4Ufzw8Q=="
BERBER_GUID = "1d3145e8f1b2427f8bb0067851fcf0f1"
VASSAL_GUID = "1c7c6438b3dd4526a6451a6d2d1fc78c"
COASTAL_GUID = "6d4db008f83348758f67faed303f1e50"


@pytest.fixture(autouse=True)
def _forget() -> None:
    """Each test starts with this process knowing nothing."""
    modnames.forget()


class _Req:
    """Stand-in for ModRequirement: the formatters only read these two."""

    def __init__(self, guid: str, label: str) -> None:
        self.guid = guid
        self.label = label


def _entry(guid: str, name: str, pub_id: str = "") -> modnames.ModName:
    return modnames.ModName(guid, name, pub_id)


def _arc_id(guid: str) -> str:
    """Encode a guid the way the server does: first three groups byte-swapped."""
    raw = bytes.fromhex(guid)
    return base64.b64encode(raw[3::-1] + raw[5:3:-1] + raw[7:5:-1] + raw[8:]).decode()


def _options_blob(packs: list[dict], win_key: int = 662628252) -> str:
    """A match record's ``options`` field, trailing junk included.

    The real blob has bytes after the closing brace, which is why the decoder
    cannot use ``json.loads``; reproducing that here keeps the test honest.
    """
    payload = json.dumps(
        {
            "mapName": "coastalcliffs",
            "winConditionHelper": {"winKey": win_key, "modPackOptions": {"modPacks": packs}},
        }
    )
    return base64.b64encode(zlib.compress((payload + " \x00").encode())).decode()


# --- arcID -> guid ------------------------------------------------------------


def test_guid_from_arc_id_matches_a_captured_server_value() -> None:
    assert modnames.guid_from_arc_id(BERBER_ARC) == BERBER_GUID


def test_guid_from_arc_id_round_trips_known_guids() -> None:
    for guid in (BERBER_GUID, VASSAL_GUID, COASTAL_GUID):
        assert modnames.guid_from_arc_id(_arc_id(guid)) == guid


def test_guid_from_arc_id_is_not_a_plain_base64_decode() -> None:
    """The first three groups are byte-swapped; losing that mis-identifies mods.

    Encoding the guid's bytes straight through, with no swap, must *not* come
    back as the guid — otherwise the conversion has regressed into a no-op and
    every lookup would quietly resolve the wrong mod.
    """
    naive = base64.b64encode(bytes.fromhex(BERBER_GUID)).decode()
    assert modnames.guid_from_arc_id(naive) != BERBER_GUID


def test_guid_from_arc_id_rejects_rubbish() -> None:
    for bad in ("", "not base64!", base64.b64encode(b"short").decode(), None, 7):
        assert modnames.guid_from_arc_id(bad) is None


# --- the compressed options blob ---------------------------------------------


def test_decode_options_tolerates_trailing_bytes() -> None:
    blob = _options_blob([{"arcID": BERBER_ARC, "name": "The Berber Dynasties"}])
    decoded = modnames.decode_options(blob)
    assert decoded is not None
    assert decoded["mapName"] == "coastalcliffs"


def test_decode_options_rejects_rubbish() -> None:
    for bad in ("", "zzzz", base64.b64encode(b"not compressed").decode(), None):
        assert modnames.decode_options(bad) is None


def test_mod_packs_reads_title_pub_id_and_guid() -> None:
    blob = _options_blob(
        [
            {"arcID": BERBER_ARC, "name": "The Berber Dynasties", "pubID": "516923"},
            {"arcID": _arc_id(COASTAL_GUID), "name": "Coastal Cliffs", "pubID": "183524"},
        ]
    )
    packs = modnames.mod_packs(modnames.decode_options(blob))
    assert [(p.guid, p.name, p.pub_id) for p in packs] == [
        (BERBER_GUID, "The Berber Dynasties", "516923"),
        (COASTAL_GUID, "Coastal Cliffs", "183524"),
    ]
    assert packs[0].page_url.endswith("/mods/details/516923/")


def test_mod_packs_sanitises_a_hostile_title() -> None:
    """The title is third-party text shown verbatim; it must stay on one line."""
    blob = _options_blob([{"arcID": BERBER_ARC, "name": "a\nb\tc" + "x" * 200}])
    packs = modnames.mod_packs(modnames.decode_options(blob))
    assert "\n" not in packs[0].name and "\t" not in packs[0].name
    assert len(packs[0].name) <= 60


def test_mod_packs_skips_entries_without_a_usable_guid_or_title() -> None:
    blob = _options_blob(
        [{"arcID": "rubbish", "name": "ignored"}, {"arcID": BERBER_ARC, "name": "  "}]
    )
    assert modnames.mod_packs(modnames.decode_options(blob)) == []


# --- surviving a server that changed shape ------------------------------------


def test_dicts_keeps_only_dict_entries() -> None:
    """An undocumented endpoint can answer with a different shape entirely."""
    assert modnames._dicts([{"a": 1}, None, 7, "x", [], {"b": 2}]) == [{"a": 1}, {"b": 2}]
    for not_a_list in ("a list would go here", None, 7, {"a": 1}):
        assert modnames._dicts(not_a_list) == []


def test_resolve_by_match_survives_a_malformed_response(monkeypatch) -> None:
    """Returning nothing is fine; raising into a caller that wanted a label is not."""
    for bad in (
        None,
        {},
        {"matchHistory": "not a list"},
        {"matchHistory": [None, 7, "x"]},
        {"matchHistory": [{"options": "rubbish"}]},
    ):
        monkeypatch.setattr(modnames, "_get_json", lambda _u, _t, b=bad: b)
        assert modnames.resolve_by_match(1, timeout=1) == {}


def test_resolve_online_survives_a_malformed_response(monkeypatch) -> None:
    monkeypatch.setattr(modnames, "_get_json", lambda _u, _t: {"statGroups": "not a list"})
    assert modnames.resolve_online(["76561190000000000"], timeout=1) == {}


# --- what the process remembers ----------------------------------------------


def test_lookup_asks_once_and_then_remembers(monkeypatch) -> None:
    """A second ask for the same guid must not reach the network again."""
    calls = []

    def one_match(match_id, *, timeout=6.0):
        calls.append(match_id)
        return {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923")}

    monkeypatch.setattr(modnames, "resolve_by_match", one_match)
    first = modnames.lookup([BERBER_GUID], [], match_id=42)
    second = modnames.lookup([BERBER_GUID], [], match_id=42)
    assert first == second
    assert first[BERBER_GUID].name == "The Berber Dynasties"
    assert calls == [42]  # asked once


def test_lookup_remembers_everything_the_answer_carried(monkeypatch) -> None:
    """A response naming other mods answers the next replay for free."""
    monkeypatch.setattr(
        modnames,
        "resolve_by_match",
        lambda _m, timeout=6.0: {
            BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923"),
            COASTAL_GUID: _entry(COASTAL_GUID, "Coastal Cliffs", "183524"),
        },
    )
    modnames.lookup([BERBER_GUID], [], match_id=1)

    def must_not_run(*_a, **_k):
        raise AssertionError("asked the network for something already known")

    monkeypatch.setattr(modnames, "resolve_by_match", must_not_run)
    assert modnames.lookup([COASTAL_GUID], [], match_id=2)[COASTAL_GUID].name == (
        "Coastal Cliffs"
    )


def test_lookup_without_network_answers_only_from_what_is_known(monkeypatch) -> None:
    """How a UI thread asks: instant, and never a request."""
    monkeypatch.setattr(
        modnames,
        "resolve_by_match",
        lambda _m, timeout=6.0: {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties")},
    )
    assert modnames.lookup([BERBER_GUID], [], allow_network=False) == {}
    modnames.lookup([BERBER_GUID], [], match_id=1)
    assert set(modnames.lookup([BERBER_GUID], [], allow_network=False)) == {BERBER_GUID}


def test_lookup_handles_an_empty_request() -> None:
    assert modnames.lookup([], []) == {}
    assert modnames.lookup(["", None], []) == {}


def test_forget_makes_the_next_lookup_ask_again(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(
        modnames,
        "resolve_by_match",
        lambda m, timeout=6.0: calls.append(m)
        or {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties")},
    )
    modnames.lookup([BERBER_GUID], [], match_id=1)
    modnames.forget()
    modnames.lookup([BERBER_GUID], [], match_id=2)
    assert calls == [1, 2]


def test_lookup_never_raises_when_everything_fails(monkeypatch) -> None:
    """The refusal is already decided; a broken lookup only costs the label."""

    def boom(*_a, **_k):
        raise OSError("network gone")

    monkeypatch.setattr(modnames, "resolve_by_match", boom)
    monkeypatch.setattr(modnames, "resolve_online", boom)
    assert modnames.lookup([BERBER_GUID], ["76561190000000000"], match_id=1) == {}


# --- the wording the user sees ------------------------------------------------


def test_describe_inline_names_what_it_knows_and_falls_back_otherwise() -> None:
    known = _Req(BERBER_GUID, f"1056718486 ({BERBER_GUID})")
    unknown = _Req(VASSAL_GUID, f"828299298 ({VASSAL_GUID})")
    names = {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923")}
    text = modnames.describe_inline([known, unknown], names)
    assert "The Berber Dynasties (https://www.ageofempires.com/mods/details/516923/)" in text
    assert f"828299298 ({VASSAL_GUID})" in text  # untouched fallback


def test_describe_entries_names_each_requirement_once_with_its_page() -> None:
    """The name carries its own url, so a surface shows it once and links it."""
    known = _Req(BERBER_GUID, "unused")
    unknown = _Req(VASSAL_GUID, f"828299298 ({VASSAL_GUID})")
    names = {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923")}
    assert modnames.describe_entries([known, unknown], names) == [
        ("The Berber Dynasties", "https://www.ageofempires.com/mods/details/516923/"),
        (f"828299298 ({VASSAL_GUID})", None),  # nowhere to go -> not a link
    ]


def test_describe_omits_the_page_when_there_is_no_publisher_id() -> None:
    req = _Req(BERBER_GUID, "unused")
    names = {BERBER_GUID: _entry(BERBER_GUID, "Some Local Mod", "")}
    assert modnames.describe_entries([req], names) == [("Some Local Mod", None)]
    assert modnames.describe_inline([req], names) == "Some Local Mod"


def test_page_urls_collects_only_what_can_be_opened() -> None:
    known = _Req(BERBER_GUID, "x")
    local_only = _Req(VASSAL_GUID, "y")  # named, but no publisher id -> no page
    unknown = _Req(COASTAL_GUID, "z")
    names = {
        BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923"),
        VASSAL_GUID: _entry(VASSAL_GUID, "Some Local Mod", ""),
    }
    assert modnames.page_urls([known, local_only, unknown], names) == [
        "https://www.ageofempires.com/mods/details/516923/"
    ]


def test_page_urls_deduplicates_a_shared_page() -> None:
    """Two requirements can come from one mod pack, and one link is enough."""
    first = _Req(BERBER_GUID, "x")
    second = _Req(VASSAL_GUID, "y")
    entry = _entry(BERBER_GUID, "The Berber Dynasties", "516923")
    names = {BERBER_GUID: entry, VASSAL_GUID: entry}
    assert len(modnames.page_urls([first, second], names)) == 1


def test_all_named_reports_whether_the_caveat_is_still_needed() -> None:
    known = _Req(BERBER_GUID, "x")
    unknown = _Req(VASSAL_GUID, "y")
    names = {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties")}
    assert modnames.all_named([known], names)
    assert not modnames.all_named([known, unknown], names)


def test_subscribe_hint_mentions_a_page_only_when_there_is_one() -> None:
    """Promising a mod page that does not exist is worse than saying nothing."""
    req = _Req(BERBER_GUID, "x")
    with_page = {BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923")}
    no_page = {BERBER_GUID: _entry(BERBER_GUID, "Some Local Mod", "")}

    assert "mod page" in modnames.subscribe_hint([req], with_page)
    assert "page" not in modnames.subscribe_hint([req], no_page)
    # A named mod needs no "it may be titled differently" warning either way.
    assert "may differ" not in modnames.subscribe_hint([req], with_page)
    assert "may differ" not in modnames.subscribe_hint([req], no_page)


def test_subscribe_hint_warns_about_the_title_only_for_an_identifier() -> None:
    req = _Req(BERBER_GUID, "662628252 (…)")
    hint = modnames.subscribe_hint([req], {}, anchor="here")
    assert "may differ from the identifiers shown here" in hint
    assert "mod page" not in hint


def test_subscribe_hint_is_plural_for_several_pages() -> None:
    first, second = _Req(BERBER_GUID, "x"), _Req(VASSAL_GUID, "y")
    names = {
        BERBER_GUID: _entry(BERBER_GUID, "The Berber Dynasties", "516923"),
        VASSAL_GUID: _entry(VASSAL_GUID, "Vassal Gamemode", "397717"),
    }
    # No position word: the surface may list the pages above or below the text.
    assert "their mod pages" in modnames.subscribe_hint([first, second], names)
