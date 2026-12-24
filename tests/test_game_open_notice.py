"""The red line that says why Play is locked while the game is open."""

from types import SimpleNamespace

import pytest

from aoe4replay import panel

Panel = panel.Panel
RED = Panel._GAME_OPEN_NOTICE


class Canvas:
    """Text items only: each is 20 high, on a bar 400 wide and 90 high."""

    def __init__(self):
        self.items = []

    def create_text(self, x, y, text="", **options):
        self.items.append({"text": text, "at": (x, y), **options})
        return len(self.items) - 1

    def itemconfigure(self, item, **options):
        self.items[item].update(options)

    def itemcget(self, item, name):
        return self.items[item][name]

    def coords(self, item, x, y):
        self.items[item]["at"] = (x, y)

    def bbox(self, item):
        x, y = self.items[item]["at"]
        return (x - 100, y - 10, x, y + 10)

    def tag_raise(self, _item):
        pass

    def winfo_width(self):
        return 400

    def winfo_height(self):
        return 90


@pytest.fixture
def window():
    surface, canvas = object(), Canvas()
    window = SimpleNamespace(
        _active_tab="Profile games", _playing=False, _game_running=False,
        _game_open_notice=False, _GAME_OPEN_NOTICE=RED, _cancel_visible=False,
        _notification_texts={"status": "", "notify": ""}, _active_notification_channel=None,
        _notice_spin_items={}, _notice_counter_items={},
        _notice_canvas_items={id(surface): (surface, canvas, canvas.create_text(0, 0))},
        _notice_surface=lambda: surface, _label_text_color=lambda label: label.color,
        _draw_notice_spin=lambda: None, _show_profile_status=lambda: None,
    )
    window._ensure_notice_canvas_item = lambda _surface: (canvas, 0)
    for name in (
        "_inline_notification_changed", "_profile_status_changed", "_write_game_open_notice",
        "_sync_game_open_notice", "_render_toolbar_notice", "_draw_notice_counter",
        "_layout_notice_canvas_item", "_counter_label", "_operation_notice_active",
        "_clear_inline_notifications",
    ):
        setattr(window, name, getattr(Panel, name).__get__(window))
    window._sync_toolbar_notice = window._render_toolbar_notice

    class Label:
        def __init__(self, changed, color):
            self.changed, self.color, self.text = changed, color, ""

        def configure(self, text, text_color=None):
            self.text, self.color = text, text_color or self.color
            self.changed(text)

        def cget(self, _name):
            return self.text

    window.status = Label(lambda t: window._inline_notification_changed("status", t), "grey")
    window.notify = Label(lambda t: window._inline_notification_changed("notify", t), "red")
    window.p_status = Label(window._profile_status_changed, "gold")

    def drawn():
        shown = [item for item in canvas.items if item["text"]]
        return [item["text"] for item in sorted(shown, key=lambda item: item["at"][1])]

    def game(running):
        window._game_running = running
        window._sync_game_open_notice()

    window.drawn, window.game, window.canvas = drawn, game, canvas
    return window


def test_a_search_is_reported_under_the_line(window):
    window.game(True)
    assert window.drawn() == [RED]
    for text in ("Resolving\u2026", "No profile named 'x'.", "3 MATCHES"):
        window.notify.configure(text="")  # every search starts by dropping older notices
        window.p_status.configure(text=text)
        assert window.drawn() == [RED, text]
    red, gold = window.canvas.items
    assert (red["fill"], gold["fill"]) == (panel.LOSS, "gold")
    assert gold["at"][1] - red["at"][1] == 20 and sum(i["at"][1] for i in (red, gold)) == 90


def test_the_line_survives_clearing_the_tab(window):
    window.game(True)
    window.p_status.configure(text="3 MATCHES")
    window.p_status.configure(text="")
    window.notify.configure(text="")
    assert window.drawn() == [RED]
    assert window.canvas.items[0]["at"][1] == 45  # alone, so centred again


def test_only_the_count_is_left_when_the_game_closes(window):
    window.game(True)
    window.p_status.configure(text="3 MATCHES")
    window.game(False)
    assert window.drawn() == ["3 MATCHES"]
    window.notify.configure(text="")
    assert window.drawn() == ["3 MATCHES"]


def test_a_newer_message_stays_until_the_next_search(window):
    window.game(True)
    window.p_status.configure(text="3 MATCHES")
    window.status.configure(text="Added 1 replay(s).")
    assert window.drawn() == ["Added 1 replay(s)."]
    window.p_status.configure(text="5 MATCHES")
    assert window.drawn() == [RED, "5 MATCHES"]


def test_another_tab_does_not_show_the_count(window):
    window.game(True)
    window.p_status.configure(text="3 MATCHES")
    window._active_tab = "Saved builds"
    window._render_toolbar_notice()
    assert window.drawn() == [RED]


def test_a_replay_of_ours_keeps_its_own_line(window):
    window._playing = True
    window.game(True)
    window.status.configure(text="Playing: match.rec")
    window.p_status.configure(text="3 MATCHES")
    assert window.drawn() == ["Playing: match.rec"]
