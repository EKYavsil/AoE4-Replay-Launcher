"""The start-up poster: when it is offered and what each answer does."""

from types import SimpleNamespace

import pytest
from PIL import Image

from aoe4replay import startup_notice as notice


@pytest.fixture
def host(tmp_path):
    switched = []
    return SimpleNamespace(
        cfg=SimpleNamespace(project_root=tmp_path),
        _tab_active_images={"Profile games": None, notice.TAB_NAME: None},
        _switch_tab=switched.append,
        switched=switched,
    )


@pytest.fixture
def answers(monkeypatch):
    """Answer the poster from a list; returns the list, emptied as it is asked."""
    waiting = []
    monkeypatch.setattr(notice, "poster_dialog", lambda panel: waiting.pop(0))
    return waiting


def test_the_choice_is_remembered(host):
    assert not notice.is_hidden(host)
    notice.hide(host)
    assert notice.is_hidden(host)


@pytest.mark.parametrize("text", ["", "not json", "[]", '{"hide_notice": "yes"}'])
def test_an_unreadable_choice_shows_the_notice(host, text):
    path = notice._settings_path(host)
    path.parent.mkdir()
    path.write_text(text, encoding="utf-8")
    assert not notice.is_hidden(host)


def test_a_choice_that_cannot_be_saved_is_not_an_error(host):
    (host.cfg.project_root / "data").write_text("a file, not a folder", encoding="utf-8")
    notice.hide(host)
    assert not notice.is_hidden(host)


def test_it_is_not_offered_without_its_tab(host, answers):
    del host._tab_active_images[notice.TAB_NAME]
    answers.append(True)
    notice.show(host)
    assert answers == [True]  # never asked
    assert host.switched == []


def test_it_is_not_offered_again_once_hidden(host, answers):
    answers += ["hide", True]
    notice.show(host)
    notice.show(host)
    assert answers == [True]  # asked once
    assert host.switched == []


def test_play_opens_the_tab_and_it_comes_back_next_time(host, answers):
    answers.append(True)
    notice.show(host)
    assert host.switched == [notice.TAB_NAME]
    assert not notice.is_hidden(host)


def test_closing_it_changes_nothing(host, answers):
    answers.append(None)
    notice.show(host)
    assert host.switched == []
    assert not notice.is_hidden(host)


def test_a_missing_poster_asks_the_same_in_words(monkeypatch, tmp_path):
    asked = []
    host = SimpleNamespace(
        _modal=lambda title, text, buttons: asked.append((title, buttons)) or "hide"
    )
    monkeypatch.setattr(notice, "POSTER", tmp_path / "missing.webp")
    assert notice.poster_dialog(host) == "hide"
    assert asked == [(notice.TAB_NAME, notice._CHOICES)]


def test_the_poster_ships_with_the_launcher():
    with Image.open(notice.POSTER) as poster:
        assert poster.width > poster.height


def test_it_offers_no_close_button():
    assert [value for _, value in notice._CHOICES] == ["hide", True]


def test_it_sits_over_the_window_and_stays_on_the_screen():
    assert notice._centre(400, 100, 1000, 1920) == 400
    assert notice._centre(1200, 100, 1000, 1920) == 360  # larger than the window
    assert notice._centre(400, -900, 1000, 1920) == 0
    assert notice._centre(400, 1700, 1000, 1920) == 1520
