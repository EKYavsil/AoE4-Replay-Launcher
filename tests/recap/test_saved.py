import json
import threading
from datetime import UTC, datetime
from types import SimpleNamespace

from PIL import Image

from aoe4replay.recap import saved, stats, ui

from .games import ME, year_of_games

YEAR_MATCH = saved.YearMatch(555, ME, 3000, (ME, 3000))


def pages(count, shade=0):
    return tuple(Image.new("RGB", (40, 60), (shade, page * 20, 90)) for page in range(count))


def colours(images):
    # JPEG may move a flat colour by a step or two; a tenth keeps pages apart.
    return [tuple(round(c / 10) for c in image.getpixel((20, 30))) for image in images]


def names(root):
    return sorted(path.name for path in saved.folder(root).iterdir())


def test_a_kept_recap_comes_back_whole(tmp_path):
    saved.store(tmp_path, "Zoë", pages(10), YEAR_MATCH)
    kept = saved.load(tmp_path)
    assert kept.name == "Zoë"
    assert colours(kept.images) == colours(pages(10))
    assert all(image.mode == "RGB" for image in kept.images)
    assert kept.year_match == YEAR_MATCH


def test_only_the_pages_and_a_small_note_are_kept(tmp_path):
    saved.store(tmp_path, "someone", pages(3), YEAR_MATCH)
    assert names(tmp_path) == ["page-01.jpg", "page-02.jpg", "page-03.jpg", "recap.json"]
    note = json.loads((saved.folder(tmp_path) / "recap.json").read_text(encoding="utf-8"))
    assert note == {
        "name": "someone",
        "pages": 3,
        "year_match": {
            "game_id": 555,
            "profile_id": ME,
            "opponent_id": 3000,
            "player_ids": [ME, 3000],
        },
    }


def test_the_folder_is_emptied_before_the_next_recap(tmp_path):
    saved.store(tmp_path, "first", pages(10, shade=1), YEAR_MATCH)
    stray = saved.folder(tmp_path) / "stray.bin"
    stray.write_bytes(b"x" * 100)
    saved.store(tmp_path, "second", pages(7, shade=2))
    assert names(tmp_path) == [f"page-{n:02}.jpg" for n in range(1, 8)] + ["recap.json"]
    kept = saved.load(tmp_path)
    assert kept.name == "second" and kept.year_match is None
    assert colours(kept.images) == colours(pages(7, shade=2))


def test_a_recap_without_pages_leaves_the_folder_empty(tmp_path):
    saved.store(tmp_path, "first", pages(3))
    saved.store(tmp_path, "nobody", ())
    assert names(tmp_path) == []
    assert saved.load(tmp_path) is None


def test_nothing_kept_loads_as_nothing(tmp_path):
    assert saved.load(tmp_path) is None


def test_pages_without_their_note_are_a_write_cut_short(tmp_path):
    saved.store(tmp_path, "someone", pages(3))
    (saved.folder(tmp_path) / "recap.json").unlink()
    assert saved.load(tmp_path) is None


def test_a_damaged_or_missing_page_drops_the_whole_set(tmp_path):
    saved.store(tmp_path, "someone", pages(3))
    (saved.folder(tmp_path) / "page-02.jpg").write_bytes(b"not an image")
    assert saved.load(tmp_path) is None
    saved.store(tmp_path, "someone", pages(3))
    (saved.folder(tmp_path) / "page-03.jpg").unlink()
    assert saved.load(tmp_path) is None


def test_a_page_in_another_format_is_not_trusted(tmp_path):
    saved.store(tmp_path, "someone", pages(2))
    pages(1)[0].save(saved.folder(tmp_path) / "page-02.jpg", format="PNG")
    assert saved.load(tmp_path) is None


def write_note(root, note):
    saved.store(root, "someone", pages(2))
    (saved.folder(root) / "recap.json").write_text(json.dumps(note), encoding="utf-8")


def test_a_note_that_makes_no_sense_is_ignored(tmp_path):
    for note in (
        [],
        {"name": 5, "pages": 2},
        {"name": "x", "pages": 0},
        {"name": "x", "pages": 99},
        {"name": "x", "pages": True},
        {"name": "x"},
    ):
        write_note(tmp_path, note)
        assert saved.load(tmp_path) is None, note


def test_a_damaged_year_match_only_hides_its_button(tmp_path):
    good = {"game_id": 5, "profile_id": ME, "opponent_id": None, "player_ids": [ME]}
    write_note(tmp_path, {"name": "x", "pages": 2, "year_match": good})
    assert saved.load(tmp_path).year_match == saved.YearMatch(5, ME, None, (ME,))
    for broken in (
        {**good, "game_id": "5"},
        {**good, "game_id": -1},
        {**good, "opponent_id": 0},
        {**good, "player_ids": []},
        {**good, "player_ids": [3000, ME]},  # the profile always comes first
        {**good, "player_ids": [ME, "3000"]},
        {**good, "player_ids": [ME] * 17},
        "not a match",
    ):
        write_note(tmp_path, {"name": "x", "pages": 2, "year_match": broken})
        kept = saved.load(tmp_path)
        assert kept is not None and kept.year_match is None, broken


def test_a_very_long_name_is_cut(tmp_path):
    saved.store(tmp_path, "n" * 500, pages(1))
    assert saved.load(tmp_path).name == "n" * 64


def test_forget_removes_the_recap_and_the_notice_choice(tmp_path):
    saved.store(tmp_path, "someone", pages(2), YEAR_MATCH)
    notice = tmp_path / "data" / saved.NOTICE_FILE
    notice.write_text("{}", encoding="utf-8")
    keep = tmp_path / "data" / "other.json"
    keep.write_text("{}", encoding="utf-8")
    saved.forget(tmp_path)
    assert [path.name for path in (tmp_path / "data").iterdir()] == ["other.json"]
    saved.forget(tmp_path)  # nothing left is fine too


def test_the_notice_choice_shares_the_file_forget_removes():
    assert ui.SETTINGS_FILE == saved.NOTICE_FILE


# --- the ids taken from a fresh recap -------------------------------------------------


def test_the_year_match_ids_come_from_the_recap():
    recap = stats.build_recap(ME, year_of_games(), datetime(2027, 1, 1, tzinfo=UTC), tz=UTC)
    year = ui.year_match_of(recap, ME)
    assert year.game_id == recap.match.game_id
    assert year.opponent_id == recap.match.opponent_id
    assert year.player_ids[0] == ME
    assert set(year.player_ids) == {ME, recap.match.opponent_id}


def test_no_year_match_means_no_ids():
    assert ui.year_match_of(stats.Recap("x", ()), ME) is None


def test_the_zip_carries_the_player_name():
    assert ui.zip_name_part("Zoë_9 [TAG]") == "Zoë_9 TAG"
    assert ui.zip_name_part("<>:/\\|?*") == ""


# --- the tab's side ------------------------------------------------------------------


def tab_for(root, token=0):
    return SimpleNamespace(
        panel=SimpleNamespace(cfg=SimpleNamespace(project_root=root)),
        _token=token,
        _store_lock=threading.Lock(),
    )


def test_a_finished_recap_is_kept_for_the_next_start(tmp_path):
    ui.RecapTab._store(tab_for(tmp_path, token=3), 3, "someone", pages(4), YEAR_MATCH)
    kept = saved.load(tmp_path)
    assert len(kept.images) == 4 and kept.year_match == YEAR_MATCH


def test_a_recap_overtaken_by_a_newer_search_is_not_kept(tmp_path):
    saved.store(tmp_path, "earlier", pages(2, shade=8))
    ui.RecapTab._store(tab_for(tmp_path, token=4), 3, "late", pages(5), None)
    assert saved.load(tmp_path).name == "earlier"


def test_a_failed_write_does_not_reach_the_user(tmp_path):
    blocker = tmp_path / "data"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    ui.RecapTab._store(tab_for(tmp_path), 0, "someone", pages(1), None)


class Shown:
    def __init__(self, token=0, busy=False):
        self._token = token
        self._busy = busy
        self._images = ()
        self._name = ""
        self._year = None
        self._profile_id = None
        self.calls = []
        self.status = SimpleNamespace(configure=lambda **o: self.calls.append(o["text"]))
        self.viewer = SimpleNamespace(update_idletasks=lambda: None)

    def _sync_replay_button(self):
        self.calls.append("button")

    def _show(self, which):
        self.calls.append(which)

    def show_page(self, page):
        self.calls.append(page)


def test_a_kept_recap_opens_the_viewer_with_its_button():
    tab = Shown()
    ui.RecapTab._restored(tab, 0, saved.Kept("someone", pages(3), YEAR_MATCH))
    assert len(tab._images) == 3
    assert (tab._name, tab._year, tab._profile_id) == ("someone", YEAR_MATCH, ME)
    assert tab.calls == ["someone's 2026", "button", "viewer", 0]


def test_a_kept_recap_never_covers_a_search_already_under_way():
    for tab in (Shown(token=1), Shown(busy=True)):
        ui.RecapTab._restored(tab, 0, saved.Kept("someone", pages(3)))
        assert tab._images == () and tab.calls == []


# --- the Game of the Year from a kept recap -------------------------------------------


class YearPanel:
    def __init__(self):
        self._downloading = False
        self.faces = []
        self.downloads = []
        self.errors = []
        self.notify = "notice"
        self.queued = []

    def _set_download_button_face(self, btn, state):
        self.faces.append(state)

    def _download(self, summary, btn, warning):
        self.downloads.append(summary)

    def _error(self, title, message):
        self.errors.append(message)

    def _api_error_text(self, exc):
        return f"api: {exc}"

    def after(self, _delay, callback):
        self.queued.append(callback)


def kept_tab(year=YEAR_MATCH):
    tab = SimpleNamespace(
        panel=YearPanel(), replay="button", _year=year, _recap=None, _fetching_year=False
    )
    tab._year_fetched = lambda *a: ui.RecapTab._year_fetched(tab, *a)
    tab._download_year_match = lambda *a: ui.RecapTab._download_year_match(tab, *a)
    return tab


def run_fetch(tab, monkeypatch, answer):
    asked = []

    def game_summary(game_id, ids, strict):
        asked.append((game_id, ids, strict))
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(ui.aoe4world, "game_summary", game_summary)
    started = []
    monkeypatch.setattr(
        ui.threading,
        "Thread",
        lambda target, **_k: SimpleNamespace(start=lambda: started.append(target)),
    )
    ui.RecapTab.download_year_match(tab)
    assert tab._fetching_year and tab.panel.faces == ["loading"]
    ui.RecapTab.download_year_match(tab)  # a second click while fetching does nothing
    assert len(started) == 1
    started[0]()
    for callback in tab.panel.queued:
        callback()
    return asked


def test_a_kept_year_match_is_fetched_again_then_downloaded(tmp_path, monkeypatch):
    tab = kept_tab()
    asked = run_fetch(tab, monkeypatch, {"game_id": 555})
    assert asked == [(555, (ME, 3000), True)]
    assert tab.panel.faces == ["loading", "normal"]
    assert tab.panel.downloads == [
        {"game_id": 555, "_id1": ME, "_id2": 3000, "_all_ids": [ME, 3000]}
    ]
    assert not tab._fetching_year


def test_a_match_aoe4world_no_longer_has_is_reported(monkeypatch):
    tab = kept_tab()
    run_fetch(tab, monkeypatch, None)
    assert tab.panel.downloads == []
    assert tab.panel.errors == ["aoe4world no longer has this match."]


def test_a_failed_fetch_is_reported(monkeypatch):
    tab = kept_tab()
    run_fetch(tab, monkeypatch, OSError("offline"))
    assert tab.panel.errors == ["api: offline"]
    assert tab.panel.faces[-1] == "normal"


def test_without_an_opponent_another_player_anchors_the_match(monkeypatch):
    tab = kept_tab(saved.YearMatch(555, ME, None, (ME, 42, 43)))
    asked = run_fetch(tab, monkeypatch, {"game_id": 555})
    assert asked[0][1] == (ME, 42)
    alone = kept_tab(saved.YearMatch(555, ME, None, (ME,)))
    asked = run_fetch(alone, monkeypatch, {"game_id": 555})
    assert asked[0][1] is None


def test_a_fetch_finishing_after_another_recap_opened_is_dropped(monkeypatch):
    tab = kept_tab()
    monkeypatch.setattr(ui.aoe4world, "game_summary", lambda *a, **k: {"game_id": 555})
    started = []
    monkeypatch.setattr(
        ui.threading,
        "Thread",
        lambda target, **_k: SimpleNamespace(start=lambda: started.append(target)),
    )
    ui.RecapTab.download_year_match(tab)
    tab._year = saved.YearMatch(9, ME, None, (ME,))
    started[0]()
    for callback in tab.panel.queued:
        callback()
    assert tab.panel.downloads == [] and not tab._fetching_year
