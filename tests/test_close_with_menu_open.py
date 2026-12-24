"""Closing the window while a filter menu is open."""

import types

import pytest

from aoe4replay import panel


@pytest.fixture
def window(monkeypatch):
    done = []
    window = types.SimpleNamespace(
        done=done,
        later=[],
        _closed_hidden=False,
        _playing=False,
        _exit_panel=lambda: done.append("exit"),
        _close_hidden=lambda: done.append("hide"),
    )
    window.after = lambda _ms, call: window.later.append(call)
    window._on_close = lambda: panel.Panel._on_close(window)
    user32 = types.SimpleNamespace(EndMenu=lambda: done.append("end menu"))
    monkeypatch.setattr(panel.ctypes, "windll", types.SimpleNamespace(user32=user32),
                        raising=False)
    return window


def popup(during):
    """Open the menu of a filter button; ``during`` runs while it is on screen."""
    button = types.SimpleNamespace(
        _menu=types.SimpleNamespace(tk_popup=lambda _x, _y: during()),
        winfo_rootx=lambda: 0, winfo_rooty=lambda: 0, winfo_height=lambda: 0,
    )
    panel.ModeMenuButton._open_menu(button)


def test_the_menu_is_closed_before_the_window(window):
    popup(window._on_close)
    assert window.done == ["end menu"]
    window.later.pop()()
    assert window.done == ["end menu", "exit"] and not window.later


@pytest.mark.parametrize("playing, outcome", [(False, "exit"), (True, "hide")])
def test_without_a_menu_the_window_closes_at_once(window, monkeypatch, playing, outcome):
    window._playing = playing
    monkeypatch.setattr(panel.launch, "play_session",
                        types.SimpleNamespace(must_finish=lambda: True))
    window._on_close()
    assert window.done == [outcome] and not window.later


def test_a_menu_that_fails_to_open_does_not_block_closing(window):
    def fail():
        raise RuntimeError("no menu")

    with pytest.raises(RuntimeError):
        popup(fail)
    window._on_close()
    assert window.done == ["exit"]
