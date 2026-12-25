"""What the Guess the Elo tab does with a game, without drawing it."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import launch, panel, service
from aoe4replay.guess import freecamera, game, picker, ui
from aoe4replay.guess.picker import Match, Side


class Entry:
    def __init__(self) -> None:
        self.text = ""

    def get(self) -> str:
        return self.text

    def delete(self, *_span: object) -> None:
        self.text = ""


class Host:
    """The parts of the panel the tab talks to."""

    def __init__(self, root: Path) -> None:
        self.cfg = SimpleNamespace(project_root=root, documents=root, app_id="1")
        self._playing = False
        self.said: list[str] = []
        self.answer = True
        self.starts = True
        self.played: list[Path] = []

    def _replay_actions_locked(self) -> bool:
        return self._playing

    def _ensure_game_install(self) -> bool:
        return True

    def _stop_for_update(self, _message: str, go_on: str) -> bool:
        self.said.append(f"{go_on}?")
        return not self.answer

    def _info(self, title: str, _message: str) -> None:
        self.said.append(title)

    def _error(self, _title: str, message: str) -> None:
        self.said.append(message)

    def _confirm(self, title: str, _message: str, **_options: object) -> bool:
        self.said.append(f"{title}?")
        return self.answer

    def _api_error_text(self, exc: Exception) -> str:
        return f"failed: {exc}"

    def _play(self, path: Path) -> None:
        self.played.append(path)
        self._playing = self.starts

    def after(self, _delay: int, call, *args: object) -> None:
        call(*args)


class Camera:
    made: list[Camera] = []
    starts = True  # the match opens in the game at once

    def __init__(self, _log: Path, on_started, _game_runs) -> None:
        self.on_started = on_started
        self.running, self.used = False, False
        Camera.made.append(self)

    def start(self) -> None:
        self.running = self.used = True
        if self.starts:
            self.on_started()

    def stop(self) -> None:
        self.running = False


@pytest.fixture
def tab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ui.GuessTab:
    class Now:
        """Runs the background work at once."""

        def __init__(self, target, **_options: object) -> None:
            self.start = target

    monkeypatch.setattr(ui, "threading", SimpleNamespace(Thread=Now))
    monkeypatch.setattr(launch, "installed_game_version", lambda _cfg: 7)
    monkeypatch.setattr(launch, "game_update_pending", lambda _cfg: False)
    monkeypatch.setattr(service, "_is_current_build", lambda _cfg, path: path.is_file())
    monkeypatch.setattr(freecamera, "FreeCameraCloser", Camera)
    Camera.made = []
    made = object.__new__(ui.GuessTab)
    made.panel = Host(tmp_path)
    made.game, made._token, made._closer, made.opening = None, 0, None, None
    made.record = game.Record(tmp_path / "record.json")
    made.entry = Entry()
    made._show = lambda: None
    numbers = iter(range(1, 100))

    def pick(_version: int, _cancelled) -> Match:
        number = next(numbers)
        path = tmp_path / f"match-{number}.rec"
        path.write_bytes(b"replay")
        return Match(number, path, Side(1, "a", 1000, 900, ""), Side(2, "b", 990, None, ""), "", 9)

    made.picker = SimpleNamespace(pick=pick)
    return made


def play_and_guess(tab: ui.GuessTab, text: str) -> None:
    tab.watch(tab.game.current)
    tab.panel._playing = False
    tab.playback_finished()
    tab.entry.text = text
    tab.guess()


def test_a_new_game_gets_all_its_matches_ready_in_turn(tab: ui.GuessTab) -> None:
    tab.new_game()
    assert [r.state for r in tab.game.rounds] == [game.READY] * 3
    assert len({r.match.game_id for r in tab.game.rounds}) == 3


def test_a_whole_game(tab: ui.GuessTab) -> None:
    tab.new_game()
    for text in ("1000", "1010", "1300"):
        play_and_guess(tab, text)
    assert tab.game.finished
    assert tab.record.games == 1
    assert tab.record.best == tab.game.score == 5000 + 5000 + 2000
    assert tab.record.seen == [1, 2, 3]
    assert tab.panel.said == []
    assert [camera.used for camera in Camera.made] == [True] * 3
    assert not any(camera.running for camera in Camera.made)


def test_only_beating_an_earlier_game_is_a_new_best(tab: ui.GuessTab) -> None:
    for text, better in (("1100", False), ("1000", True), ("1200", False)):
        tab.new_game()
        for _ in range(game.MATCHES):
            play_and_guess(tab, text)
        assert tab.new_best is better


def test_a_perfect_game_needs_every_point(tab: ui.GuessTab) -> None:
    for last, perfect in (("1026", False), ("1025", True)):
        tab.new_game()
        for text in ("1000", "975", last):
            assert not tab.game.perfect
            play_and_guess(tab, text)
        assert tab.game.perfect is perfect


def test_a_guess_can_be_locked_in_once_the_match_was_watched(tab: ui.GuessTab) -> None:
    assert (tab.guessing, tab.can_guess) == (False, False)
    tab.new_game()
    assert (tab.guessing, tab.can_guess) == (True, False)
    tab.watch(tab.game.current)
    assert tab.can_guess
    tab.entry.text = "1000"
    tab.guess()
    assert (tab.guessing, tab.can_guess) == (True, False)


def test_every_match_can_be_watched_until_the_next_game(tab: ui.GuessTab) -> None:
    tab.new_game()
    finished = tab.game
    paths = [r.match.path for r in finished.rounds]
    for _ in paths:
        play_and_guess(tab, "1000")
    assert finished.finished
    before = (tab.record.games, tab.record.best, list(tab.record.seen))
    tab.panel.played.clear()
    for played in finished.rounds:
        tab.watch(played)
        tab.panel._playing = False
        tab.playback_finished()
    assert tab.panel.played == paths
    assert (tab.record.games, tab.record.best, list(tab.record.seen)) == before
    assert all(path.exists() for path in paths)
    tab.new_game()
    assert not any(path.exists() for path in paths)
    assert all(r.match.path.exists() for r in tab.game.rounds)


def test_the_last_guess_can_be_made_during_the_replay(tab: ui.GuessTab) -> None:
    tab.new_game()
    play_and_guess(tab, "1000")
    play_and_guess(tab, "1000")
    tab.watch(tab.game.current)
    tab.entry.text = "1000"
    tab.guess()
    assert tab.game.finished
    tab.panel._playing = False
    tab.playback_finished()
    assert tab.can_start
    assert all(r.match.path.exists() for r in tab.game.rounds)


def test_closing_the_launcher_deletes_an_unfinished_games_replays(tab: ui.GuessTab) -> None:
    tab._folder = tab.panel.cfg.project_root / "guess"
    tab._folder.mkdir()
    (tab._folder / "match.rec").write_bytes(b"x")
    tab.close()
    assert not tab._folder.exists()


def test_no_guess_before_the_match_was_watched(tab: ui.GuessTab) -> None:
    tab.guess()
    tab.new_game()
    tab.entry.text = "1000"
    tab.guess()
    assert tab.game.current.number == 1
    assert len(tab.panel.said) == 2


def test_a_match_can_be_guessed_once_it_started_in_the_game(
    tab: ui.GuessTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Camera, "starts", False)
    tab.new_game()
    current = tab.game.current
    tab.watch(current)
    assert tab.opening is current
    assert not tab.can_guess
    tab.entry.text = "1000"
    tab.guess()
    assert tab.game.current is current
    assert tab.record.seen == []
    Camera.made[-1].on_started()
    assert tab.opening is None
    assert tab.can_guess
    assert tab.record.seen == [current.match.game_id]


def test_a_game_closed_before_the_match_started_does_not_count(
    tab: ui.GuessTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Camera, "starts", False)
    tab.new_game()
    tab.watch(tab.game.current)
    tab.panel._playing = False
    tab.playback_finished()
    Camera.made[-1].on_started()  # too late
    assert tab.opening is None
    assert not tab.can_guess
    assert tab.can_start  # it may never start: a new game is the way out
    monkeypatch.setattr(Camera, "starts", True)
    tab.watch(tab.game.current)
    assert tab.can_guess


@pytest.mark.parametrize("goes_on", [True, False])
def test_no_match_is_picked_while_a_game_update_waits(
    tab: ui.GuessTab, monkeypatch: pytest.MonkeyPatch, goes_on: bool
) -> None:
    monkeypatch.setattr(launch, "game_update_pending", lambda _cfg: True)
    tab.panel.answer = goes_on
    tab.new_game()
    assert tab.panel.said == ["Start anyway?"]
    assert (tab.game is not None) is goes_on


def test_a_wrong_entry_changes_nothing(tab: ui.GuessTab) -> None:
    tab.new_game()
    play_and_guess(tab, "strong")
    assert tab.panel.said == ["Invalid"]
    assert tab.game.current.number == 1
    assert tab.entry.text == "strong"


def test_a_refused_launch_does_not_count_as_watched(tab: ui.GuessTab) -> None:
    tab.new_game()
    tab.panel.starts = False
    tab.watch(tab.game.current)
    assert not tab.game.current.watched
    assert not Camera.made[0].used
    assert tab.record.seen == []


def test_a_match_for_an_older_game_version_is_replaced_not_played(
    tab: ui.GuessTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab.new_game()
    before = tab.game.current.match.game_id
    monkeypatch.setattr(service, "_is_current_build", lambda _cfg, _path: False)
    tab.watch(tab.game.current)
    assert tab.panel.played == []
    assert tab.game.current.state == game.READY
    assert tab.game.current.match.game_id != before


def test_a_replaced_match_has_to_be_watched_too(
    tab: ui.GuessTab, monkeypatch: pytest.MonkeyPatch
) -> None:
    tab.new_game()
    tab.watch(tab.game.current)
    tab.panel._playing = False
    tab.playback_finished()
    old = tab.game.current.match.path
    monkeypatch.setattr(service, "_is_current_build", lambda _cfg, _path: False)
    tab.watch(tab.game.current)
    assert not old.exists()
    assert not tab.can_guess
    tab.entry.text = "1000"
    tab.guess()
    assert tab.game.current.number == 1


def test_a_game_nobody_watched_yet_is_not_replaced(tab: ui.GuessTab) -> None:
    assert tab.can_start
    tab.new_game()
    untouched = tab.game
    matches = [r.match for r in untouched.rounds]
    for _ in range(20):
        tab.new_game()
    assert not tab.can_start
    assert tab.game is untouched
    assert [r.match for r in untouched.rounds] == matches
    assert tab.panel.said == []
    tab.watch(tab.game.current)
    assert not tab.can_start  # not during the replay either
    tab.panel._playing = False
    assert tab.can_start


def test_leaving_a_game_underway_is_confirmed(tab: ui.GuessTab) -> None:
    tab.new_game()
    tab.watch(tab.game.current)
    tab.panel._playing = False
    underway = tab.game
    tab.panel.answer = False
    tab.new_game()
    assert tab.game is underway
    tab.panel.answer = True
    tab.new_game()
    assert tab.game is not underway
    assert not underway.rounds[0].match.path.exists()


def test_an_answer_for_an_older_game_is_dropped_with_its_file(tab: ui.GuessTab) -> None:
    tab.new_game()
    late = tab.picker.pick(7, lambda: False)
    tab._prepared(tab._token - 1, tab.game.rounds[0], late, "")
    assert tab.game.rounds[0].match is not late
    assert not late.path.exists()


def test_only_the_current_match_reports_a_failure(tab: ui.GuessTab) -> None:
    good, answers = tab.picker.pick, iter([True, False, True, True])

    def pick(version: int, cancelled) -> Match:
        if next(answers):
            return good(version, cancelled)
        raise picker.NoMatchError("none")

    tab.picker = SimpleNamespace(pick=pick)
    tab.new_game()
    assert [r.state for r in tab.game.rounds] == [game.READY, game.FAILED, game.WAITING]
    assert tab.panel.said == []
    play_and_guess(tab, "1000")  # its turn has come: tried again
    assert [r.state for r in tab.game.rounds] == [game.GUESSED, game.READY, game.READY]


def test_a_service_error_is_shown(tab: ui.GuessTab) -> None:
    def pick(_version: int, _cancelled) -> Match:
        raise RuntimeError("no network")

    tab.picker = SimpleNamespace(pick=pick)
    tab.new_game()
    assert tab.game.current.state == game.FAILED
    assert tab.panel.said == ["failed: no network"]


def test_the_header_holds_every_tab_in_order_without_overlap() -> None:
    host = SimpleNamespace(_tab_active_images={
        name: SimpleNamespace(width=lambda: 135) for name in panel._TAB_ORDER
    })
    slots = panel.Panel._header_nav_geometry(host)
    assert [name for name, _, _ in slots] == list(panel._TAB_ORDER)
    assert panel._TAB_ORDER[-2:] == (ui.TAB_NAME, "Saved builds")
    assert (slots[0][1], slots[-1][2]) == (6, 772)
    assert all(a[2] < b[1] for a, b in zip(slots, slots[1:], strict=False))


class Label:
    """A header label: its width, and whether it is shown."""

    shown = True

    def cget(self, _option: str) -> int:
        return 111

    def place(self, **_where: int) -> None:
        self.shown = True

    def place_forget(self) -> None:
        self.shown = False


@pytest.mark.parametrize("width", range(1180, 2100, 20))
def test_the_header_tabs_cover_neither_the_name_nor_the_window_buttons(width: int) -> None:
    host = SimpleNamespace(
        _chrome_strip_w=250,
        header_nav=SimpleNamespace(cget=lambda _option: "780"),
        _header_nav_geometry=lambda: (("first", 6, 140), ("last", 640, 772)),
        brand_title_label=Label(),
        brand_subtitle_label=Label(),
    )
    compact = width < 1600
    host._header_nav_offset = panel.Panel._header_nav_offset_at(host, width, compact)
    canvas = width / 2 + host._header_nav_offset - 390
    left, right = canvas + 6, canvas + 772
    assert right <= width - 250
    if not compact:
        assert left >= 500  # the logo and the name are one picture here
        return
    panel.Panel._place_compact_brand_text(host, width)
    assert host.brand_title_label.shown is host.brand_subtitle_label.shown
    assert left >= (112 + 111 if host.brand_title_label.shown else 106)
    assert host.brand_title_label.shown or width < 1300
