import zipfile
from datetime import datetime
from types import SimpleNamespace

from PIL import Image

from aoe4replay import panel, recap
from aoe4replay.recap import ui


def fake_panel(root):
    return SimpleNamespace(cfg=SimpleNamespace(project_root=root))


def test_the_recap_ends_at_local_new_year():
    assert recap.is_active(datetime(2026, 12, 31, 23, 59, 59))
    assert not recap.is_active(datetime(2027, 1, 1, 0, 0))
    assert not recap.is_active(datetime(2027, 3, 1))


def test_the_notice_choice_is_remembered(tmp_path):
    host = fake_panel(tmp_path)
    assert not ui.notice_hidden(host)
    ui.hide_notice(host)
    assert ui.notice_hidden(host)
    assert (tmp_path / "data" / ui.SETTINGS_FILE).is_file()


def test_an_unreadable_choice_file_shows_the_notice(tmp_path):
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / ui.SETTINGS_FILE).write_text("not json", encoding="utf-8")
    assert not ui.notice_hidden(fake_panel(tmp_path))


def test_the_notice_is_skipped_once_hidden_or_after_the_end(tmp_path, monkeypatch):
    asked = []
    host = SimpleNamespace(
        cfg=SimpleNamespace(project_root=tmp_path), _switch_tab=lambda name: None
    )
    monkeypatch.setattr(ui, "poster_dialog", lambda panel: asked.append(panel) or "hide")
    monkeypatch.setattr(ui, "is_active", lambda: False)
    ui.show_startup_notice(host)
    assert asked == []
    monkeypatch.setattr(ui, "is_active", lambda: True)
    ui.show_startup_notice(host)  # answered "Don't show again"
    ui.show_startup_notice(host)
    assert len(asked) == 1


def test_view_opens_the_tab(tmp_path, monkeypatch):
    switched = []
    host = SimpleNamespace(cfg=SimpleNamespace(project_root=tmp_path), _switch_tab=switched.append)
    monkeypatch.setattr(ui, "poster_dialog", lambda panel: True)
    monkeypatch.setattr(ui, "is_active", lambda: True)
    ui.show_startup_notice(host)
    assert switched == [recap.TAB_NAME]
    assert not ui.notice_hidden(host)  # it comes back next time


def test_closing_the_notice_changes_nothing(tmp_path, monkeypatch):
    switched = []
    host = SimpleNamespace(cfg=SimpleNamespace(project_root=tmp_path), _switch_tab=switched.append)
    monkeypatch.setattr(ui, "is_active", lambda: True)
    for answer in (None, False):
        monkeypatch.setattr(ui, "poster_dialog", lambda panel, a=answer: a)
        ui.show_startup_notice(host)
    assert switched == []
    assert not ui.notice_hidden(host)


def test_the_poster_ships_with_the_recap():
    with Image.open(ui.POSTER) as poster:
        assert poster.width > poster.height  # a landscape poster


def test_save_zip_writes_numbered_pages(tmp_path):
    dest = tmp_path / "recap.zip"
    ui.save_zip([Image.new("RGB", (8, 8), "red")] * 10, dest)
    with zipfile.ZipFile(dest) as archive:
        assert archive.namelist() == [f"recap-{n:02}.jpg" for n in range(1, 11)]
    assert not (tmp_path / "recap.zip.partial").exists()


def test_five_header_titles_share_the_four_title_span(monkeypatch):
    widths = {
        "Profile games": 141,
        "Custom games": 152,
        "Head-to-head": 138,
        "Saved builds": 132,
        recap.TAB_NAME: 112,
    }
    host = SimpleNamespace(
        _tab_active_images={
            name: SimpleNamespace(width=lambda w=w: w) for name, w in widths.items()
        }
    )
    # Whatever today's date, lay out the five-tab header.
    monkeypatch.setattr(panel, "_TAB_ORDER", tuple(widths))
    geometry = panel.Panel._spread_nav_geometry(host)
    assert [name for name, _, _ in geometry] == list(widths)
    assert geometry[0][1] == 6 and geometry[-1][2] == 772
    for (_, _, right), (_, left, _) in zip(geometry, geometry[1:], strict=False):
        assert left - right >= 10  # titles never touch
    for name, left, right in geometry:
        assert right - left == widths[name] + 8


# --- the large page's position ----------------------------------------------------


def test_a_page_that_fits_sits_over_the_window_middle():
    assert ui.centre(400, window_start=100, window_size=1000, screen_size=1920) == 400


def test_a_page_larger_than_the_window_is_centred_on_the_screen():
    assert ui.centre(1400, window_start=20, window_size=940, screen_size=2160) == 380


def test_the_page_stays_on_the_screen():
    assert ui.centre(400, window_start=-300, window_size=500, screen_size=1920) == 0
    assert ui.centre(400, window_start=1800, window_size=500, screen_size=1920) == 1520
    assert ui.centre(3000, window_start=0, window_size=100, screen_size=2000) == 0


# --- the Game of the Year button --------------------------------------------------


class FakeButton:
    def __init__(self):
        self.options = {}
        self.packed = True

    def configure(self, **options):
        self.options.update(options)

    def pack_forget(self):
        self.packed = False

    def winfo_exists(self):
        return True


def drive(state, adapter):
    host = SimpleNamespace(_asset_image=lambda *a, **k: "face picture")
    panel.Panel._set_download_button_face(host, adapter, state)


def test_the_download_states_become_the_button_text():
    button = FakeButton()
    adapter = ui._ReplayButton(button)
    assert button.options["text"] == "Download Game of the Year"
    drive("loading", adapter)
    assert button.options["text"] == "Downloading…"
    drive("downloaded", adapter)
    assert button.options["text"] == "Game of the Year downloaded"
    assert adapter._download_complete
    # The rows' picture faces and their rounded corners never reach this button.
    assert "image" not in button.options
    assert button.options["corner_radius"] == 0


def test_a_failed_download_returns_to_the_first_label():
    button = FakeButton()
    adapter = ui._ReplayButton(button)
    drive("loading", adapter)
    drive("normal", adapter)
    assert button.options["text"] == "Download Game of the Year"
    assert not adapter._download_complete


def test_a_deleted_replay_hides_the_button_until_the_next_recap():
    button = FakeButton()
    adapter = ui._ReplayButton(button)
    adapter.destroy()
    assert adapter.deleted and not button.packed
    adapter.reset()
    assert not adapter.deleted
    assert button.options["text"] == "Download Game of the Year"


# --- the notice's choices and the tab's colours -------------------------------------


def test_the_notice_offers_no_close_button():
    assert [value for _, value in ui._NOTICE_CHOICES] == ["hide", True]


def test_the_tab_title_runs_from_green_at_the_top_to_red_below():
    title = ui.festive_title(recap.TAB_NAME, 42)
    alpha = title.getchannel("A")
    left, upper, right, lower = alpha.getbbox()

    def mean_colour(y_from, y_to):
        totals, count = [0, 0, 0], 0
        for y in range(y_from, y_to):
            for x in range(left, right):
                if alpha.getpixel((x, y)) == 255:
                    r, g, b, _ = title.getpixel((x, y))
                    totals = [totals[0] + r, totals[1] + g, totals[2] + b]
                    count += 1
        return [value / count for value in totals]

    height = lower - upper
    top_r, top_g, _ = mean_colour(upper + height // 8, upper + height * 3 // 8)
    low_r, low_g, _ = mean_colour(upper + height * 5 // 8, upper + height * 7 // 8)
    assert top_g > top_r  # green above
    assert low_r > low_g  # red below


def test_the_default_finish_is_still_gold():
    gold = panel._gold_text_raster("Gold", 30)
    same = panel._gold_text_raster("Gold", 30, top=(255, 226, 132), bottom=(178, 78, 24))
    assert gold.tobytes() == same.tobytes()


def test_a_descender_does_not_stretch_the_colour_change():
    # Letters fill rows 10-29; one thin tail hangs down to row 39.
    alpha = Image.new("L", (100, 50), 0)
    alpha.paste(255, (5, 10, 95, 30))
    alpha.paste(255, (40, 30, 44, 40))
    assert ui._letter_body(alpha) == (10, 29)
