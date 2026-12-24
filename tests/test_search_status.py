"""What the toolbar says about a search that was refused, or belongs to another tab."""

from types import SimpleNamespace

import pytest

from aoe4replay import panel

Panel = panel.Panel


class Label:
    def __init__(self, text=""):
        self.text = text

    def configure(self, text):
        self.text = text

    def cget(self, _name):
        return self.text


@pytest.fixture
def window():
    window = SimpleNamespace(jobs={}, dialogs=[], ready=[])
    window.after = lambda _ms, job: window.jobs.setdefault(len(window.jobs), job) and (
        len(window.jobs) - 1
    )
    window.after_cancel = lambda key: window.jobs.pop(key, None)
    window._info = lambda _title, message: window.dialogs.append(message)
    for name in ("_can_search", "_show_waiting", "_clear_waiting"):
        setattr(window, name, getattr(Panel, name).__get__(window))
    return window


@pytest.mark.parametrize("values, allowed", [
    (("ab",), True), (("7",), True), (("7", "ab"), True),
    (("",), False), (("a",), False), (("7", ""), False), (("", "7"), False),
])
def test_what_can_be_searched(window, values, allowed):
    assert window._can_search(*values) is allowed
    assert len(window.dialogs) == (not allowed)


@pytest.mark.parametrize("search, busy, entries", [
    ("on_profile_search", "_pg_searching", {"p_entry": " "}),
    ("on_custom_search", "_cg_searching", {"c_entry": "a"}),
    ("on_search", "_searching", {"entry1": "", "entry2": "7"}),
    ("on_search", "_searching", {"entry1": "7", "entry2": ""}),
])
def test_a_refused_search_touches_nothing(window, search, busy, entries):
    # Anything else it would use is missing here, so using it fails the test.
    setattr(window, busy, False)
    for name, value in entries.items():
        setattr(window, name, SimpleNamespace(get=lambda value=value: value))
    getattr(Panel, search)(window)
    assert len(window.dialogs) == 1 and not window.jobs


@pytest.mark.parametrize("late", [False, True])
def test_a_name_too_short_takes_the_waiting_text_back(window, late):
    # A single digit passes as an ID and turns into a name when no such ID exists.
    status = Label()
    window._show_waiting(status, "Resolving\u2026")
    if late:
        window.jobs[0]()
        assert "still trying" in status.text
    Panel._suggest(window, "5", None, status, None, None, lambda: window.ready.append(1))
    assert status.text == "" and window.dialogs and window.ready and not window.jobs


def test_the_same_profile_twice_takes_the_waiting_text_back(window):
    window.h_status = Label()
    window._set_h2h_busy = window.ready.append
    window._show_waiting(window.h_status, "Resolving\u2026")
    Panel._h2h_begin(window, 11, 11)
    assert window.h_status.text == "" and window.ready == [False] and not window.jobs


def test_a_newer_text_is_not_taken_back(window):
    status = Label()
    window._show_waiting(status, "Loading\u2026")
    status.configure("50 games")
    window._clear_waiting(status)
    window._clear_waiting(status)  # nothing left to take back
    assert status.text == "50 games" and not window.jobs


def test_each_search_tab_has_a_counter_of_its_own():
    labels = {name: Label() for name in ("p_status", "c_status", "h_status")}
    tabs = ("Profile games", "Custom games", "Head-to-head")
    owned = [Panel._counter_label(SimpleNamespace(_active_tab=tab, **labels)) for tab in tabs]
    assert owned == list(labels.values())
    assert set(tabs) <= set(panel._COUNTER_TABS)
    assert Panel._counter_label(SimpleNamespace(_active_tab="Saved builds", **labels)) is None


@pytest.mark.parametrize("count, text", [(0, "No matches found."), (2, "2 match(es).")])
def test_a_head_to_head_result_leaves_the_shared_line_alone(count, text):
    def nothing(*_a, **_k):
        return None

    window = SimpleNamespace(
        status=Label("Playing: match.rec"), h_status=Label(),
        _h2h_page_cache={1: ([{"game_id": n + 1} for n in range(count)], count)},
        h_refresh_btn=SimpleNamespace(pack=nothing),
        matches=SimpleNamespace(set_items=nothing), _draw_game_row=None,
        _set_h2h_busy=nothing, _hide_roster_tip=nothing, _set_scrollbar_visible=nothing,
        _h2h_update_pager=nothing, after=nothing,
    )
    Panel._h2h_render_page(window, 1)
    assert (window.h_status.text, window.status.text) == (text, "Playing: match.rec")


def test_an_emptied_counter_is_redrawn():
    drawn = []
    window = SimpleNamespace(
        _operation_notice_active=lambda: False, _game_open_notice=False,
        _sync_toolbar_notice=lambda: drawn.append("synced"),
    )
    Panel._profile_status_changed(window, "")
    assert drawn == ["synced"]
