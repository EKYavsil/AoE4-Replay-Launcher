"""The civilization filter on a player's games list."""

import gc
from types import SimpleNamespace

import pytest

from aoe4replay import aoe4world, panel


@pytest.fixture
def requested(monkeypatch):
    urls: list[str] = []

    def fake_get_json(url, **_kwargs):
        urls.append(url)
        return {"games": [], "total_count": 0}

    monkeypatch.setattr(aoe4world, "_get_json", fake_get_json)
    return urls


def test_civilization_is_sent_to_the_api(requested):
    aoe4world.player_games(123, 2, civilization="french")
    assert requested == [f"{aoe4world._API}/players/123/games?page=2&civilization=french"]


def test_no_civilization_leaves_the_url_alone(requested):
    aoe4world.player_games(123, 1, civilization=None)
    assert requested == [f"{aoe4world._API}/players/123/games?page=1"]


def test_civilization_combines_with_the_other_filters(requested):
    aoe4world.player_games(
        123, 1, since="2026-01-02", leaderboard="rm_1v1", opponent=456, civilization="rus"
    )
    url = requested[0]
    for part in ("since=2026-01-02", "leaderboard=rm_1v1",
                 "opponent_profile_id=456", "civilization=rus"):
        assert f"&{part}" in url


def test_the_menu_starts_with_no_filter():
    labels = list(panel._CIV_FILTERS)
    assert labels[0] == "All civs"
    assert panel._CIV_FILTERS["All civs"] is None
    assert labels[1:] == sorted(labels[1:])


def test_every_civ_id_is_a_plain_lowercase_api_id():
    ids = [v for v in panel._CIV_FILTERS.values() if v is not None]
    assert len(ids) == len(set(ids))
    for civ in ids:
        assert civ == civ.lower()
        assert civ.replace("_", "").isalpha()


def test_the_menu_covers_every_civ_with_a_flag():
    ids = [v for v in panel._CIV_FILTERS.values() if v is not None]
    assert {aoe4world._civ_abbrev(civ) for civ in ids} == set(panel.CIV_IMAGES)


@pytest.mark.parametrize("label, expected", [("French", "french"), ("All civs", None)])
def test_choosing_a_civ_reloads_the_profile_with_it(label, expected):
    started: list[int] = []
    fake = SimpleNamespace(_pg_civ="old", _pg_profile=7, _start_profile=started.append)
    panel.Panel._apply_profile_civ(fake, label)
    assert fake._pg_civ == expected
    assert started == [7]


def test_choosing_a_civ_before_any_search_loads_nothing():
    started: list[int] = []
    fake = SimpleNamespace(_pg_civ=None, _pg_profile=None, _start_profile=started.append)
    panel.Panel._apply_profile_civ(fake, "Rus")
    assert fake._pg_civ == "rus"
    assert started == []


def test_choosing_a_civ_reloads_head_to_head():
    started: list[tuple[int, int]] = []
    fake = SimpleNamespace(
        _h2h_civ=None, _h2h_ids=(1, 2), _start_h2h=lambda a, b: started.append((a, b))
    )
    panel.Panel._apply_h2h_civ(fake, "Mongols")
    assert fake._h2h_civ == "mongols"
    assert started == [(1, 2)]


def test_short_button_labels_belong_to_menu_entries():
    assert set(panel._CIV_BUTTON_LABELS) <= set(panel._CIV_FILTERS)


def test_every_civ_keeps_the_button_at_the_mode_buttons_width():
    ctk = pytest.importorskip("customtkinter")
    try:
        root = ctk.CTk()
    except Exception as exc:  # noqa: BLE001 - no display available
        pytest.skip(f"no Tk display: {exc}")
    try:
        root.geometry("+-3000+-3000")
        button = panel.ModeMenuButton(
            root,
            values=list(panel._CIV_FILTERS),
            font=panel.theme.font(17),
            command=lambda _v: None,
            button_labels=panel._CIV_BUTTON_LABELS,
        )
        button.configure(width=138, height=48, corner_radius=0)
        button.pack(side="left")
        too_wide = []
        for label in panel._CIV_FILTERS:
            button.set(label)
            root.update()
            if root._reverse_window_scaling(button.winfo_width()) > 138:
                too_wide.append(label)
        assert too_wide == []
    finally:
        root.destroy()
        # Collect the menu's Tk variable here, on this thread, so its cleanup
        # never runs later inside another test's worker thread.
        button = None
        gc.collect()
