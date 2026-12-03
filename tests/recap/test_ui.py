import zipfile
from datetime import datetime
from types import SimpleNamespace

from PIL import Image

from aoe4replay import panel, recap
from aoe4replay.recap import saved, ui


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
    assert button.options["text"] == "Play Game of the Year"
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


def test_a_finished_download_swaps_the_icon_to_play():
    button = FakeButton()
    adapter = ui._ReplayButton(button, icons={"download": "arrow", "play": "triangle"})
    assert button.options["image"] == "arrow"
    drive("loading", adapter)
    assert button.options["image"] == "arrow"
    drive("downloaded", adapter)
    assert button.options["image"] == "triangle"
    adapter.reset()
    assert button.options["image"] == "arrow"


def test_the_play_mark_points_right():
    mark = ui.play_triangle(40).getchannel("A")
    width, height = mark.size
    left = mark.crop((0, 0, width // 2, height)).histogram()[255:]
    right_edge = mark.crop((width * 3 // 4, height // 2 - 1, width, height // 2 + 1))
    assert sum(left) > 0 and right_edge.getbbox() is not None
    assert mark.getpixel((width // 4 + 2, 3)) == 0  # top left stays clear


class FakePanel:
    def __init__(self, downloads_dir):
        self.cfg = SimpleNamespace(downloads_dir=downloads_dir)
        self._downloading = False
        self.played = []
        self._asset_image = lambda *a, **k: "face picture"

    def _set_download_button_face(self, btn, state):
        panel.Panel._set_download_button_face(self, btn, state)

    def _play(self, path):
        self.played.append(path)


def year_tab(tmp_path, game_id=777):
    year = saved.YearMatch(game_id, 1001, 3000, (1001, 3000)) if game_id else None
    tab = SimpleNamespace(
        panel=FakePanel(tmp_path),
        replay=ui._ReplayButton(FakeButton()),
        _year=year,
        downloads=[],
    )
    tab.year_match_path = lambda: ui.RecapTab.year_match_path(tab)
    tab.download_year_match = lambda: tab.downloads.append(True)
    return tab


def test_a_replay_already_on_disk_is_offered_for_play(tmp_path):
    tab = year_tab(tmp_path)
    ui.RecapTab._sync_replay_button(tab)
    assert tab.replay.button.options["text"] == "Download Game of the Year"
    (tmp_path / "AgeIV_Replay_777.rec").write_bytes(b"x")
    ui.RecapTab._sync_replay_button(tab)
    assert tab.replay.button.options["text"] == "Play Game of the Year"


def test_a_running_download_keeps_its_face(tmp_path):
    tab = year_tab(tmp_path)
    tab.panel._downloading = True
    (tmp_path / "AgeIV_Replay_777.rec").write_bytes(b"x")
    ui.RecapTab._sync_replay_button(tab)
    assert not tab.replay._download_complete


def test_the_click_plays_once_downloaded_and_downloads_before(tmp_path):
    tab = year_tab(tmp_path)
    ui.RecapTab.replay_clicked(tab)
    assert tab.downloads == [True] and tab.panel.played == []
    replay_file = tmp_path / "AgeIV_Replay_777.rec"
    replay_file.write_bytes(b"x")
    ui.RecapTab._sync_replay_button(tab)
    ui.RecapTab.replay_clicked(tab)
    assert tab.panel.played == [replay_file]


def test_a_replay_removed_after_download_is_fetched_again(tmp_path):
    tab = year_tab(tmp_path)
    replay_file = tmp_path / "AgeIV_Replay_777.rec"
    replay_file.write_bytes(b"x")
    ui.RecapTab._sync_replay_button(tab)
    replay_file.unlink()
    ui.RecapTab.replay_clicked(tab)
    assert tab.panel.played == [] and tab.downloads == [True]
    assert tab.replay.button.options["text"] == "Download Game of the Year"


def test_no_game_id_means_no_replay_path(tmp_path):
    tab = year_tab(tmp_path, game_id=None)
    assert ui.RecapTab.year_match_path(tab) is None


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
