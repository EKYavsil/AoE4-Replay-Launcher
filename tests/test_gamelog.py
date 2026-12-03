"""Auto-closing the game when its replay is over.

The one promise that matters: the game is never closed while someone is watching
or playing it. Every test that asserts "does not fire" is a way the detector was
deliberately built to stay quiet; the lines are copied from real game logs
recorded live on both a current and a reconstructed build.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

import pytest

from aoe4replay import gamelog, launch

NAME = "replay_bfddcbe89702.rec"


def _ts(i: int) -> str:
    return f"(I) [22:43:{i % 60:02d}.{i % 1000:03d}] [000025976]: "


def header(name: str = NAME, run: str | None = None) -> list[str]:
    run = run if run is not None else f"-dev -replay playback:{name}"
    return [
        "RelicCardinal started at 2026-11-21 22:39 [Coordinated Universal Time UTC 00:00]",
        "OS Win 10.0.26200.0, 32768MB Physical Memory, 16384 Physical Available",
        f"RUN-OPTIONS [{run}]",
        "WORKING-DIR [c:\\program files (x86)\\steam\\steamapps\\common\\Age of Empires IV\\]",
        "USER [player]",
        "COMPUTER [GAMING-PC]",
        "LOCALE [en-US]",
        "",
    ]


MATCH_START = [
    _ts(1) + "[Match Flow] MatchSetup::StartMatch() - m_matchStatus = ST_STARTING "
    "[match type: 18, session id -2]",
    _ts(2) + "[Match Flow] MatchSetupManager::Update() - MatchSetup::ST_LOADING",
    _ts(3) + "[Match Flow] GameApp::RequestGameBegin()",
    _ts(4) + "PlaybackSynchronization::GetSyncCommand - info, recorded game finished.",
]
NATURAL_END = [
    _ts(10) + "GAME OVER",
    _ts(11) + "Core_DelayedGameOver() - Match end. Reason = 12",
    _ts(12) + "MatchSetupManager::RequestLeaveGameMatch - RequestGameEnd()",
    _ts(13) + "GameObj::ShutdownGameObj",
    _ts(14) + "GameApp::UpdateStateTransitionUnloadingGame - Set target state to "
    "AS_FrontEnd. (Current State: 8)",
    _ts(15) + "UI Async loading data:ui\\Lobby\\Pages\\MainMenuPage.xaml",
]
LEAVE_MATCH = [  # "leave match" from the in-game menu: no Match end at all
    _ts(20) + "MatchSetupManager::RequestLeaveGameMatch - RequestGameEnd()",
    _ts(21) + "GameApp::UpdateStateTransitionUnloadingGame - Set target state to "
    "AS_FrontEnd. (Current State: 8)",
]
RESTART = [  # "restart replay": reloads in the world, never via the front end
    _ts(30) + "SessionID : fffffffffffffffe - Disconnect called with reasonID 1000 - "
    "Relic::Game::SPMatchSetup::RestartMatch>",
    _ts(31) + "[Match Flow] MatchSetupManager::Update() - MatchSetup::ST_LOADING",
    _ts(32) + "[Match Flow] GameApp::RequestGameBegin()",
    _ts(33) + "PlaybackSynchronization::GetSyncCommand - info, recorded game finished.",
]
QUIT = [_ts(40) + "[GameApp] Requesting game quit with reason: Presentation"] * 5


def run(lines: list[str], *, reset: bool = True, name: str = NAME) -> tuple[
    gamelog.ReplayEndDetector, list[int]
]:
    """Feed lines (optionally after a log reset); return the detector and the
    indices of the lines on which it fired."""
    det = gamelog.ReplayEndDetector(name)
    if reset:
        det.reset()
    fired = [i for i, line in enumerate(lines) if det.feed(line)]
    return det, fired


# --- it fires, once, on the right line ---------------------------------------------


def test_fires_on_the_front_end_line_after_a_natural_end() -> None:
    lines = header() + MATCH_START + NATURAL_END
    det, fired = run(lines)
    assert fired == [lines.index(NATURAL_END[4])]
    assert det.should_close


def test_fires_when_the_viewer_leaves_the_match() -> None:
    lines = header() + MATCH_START + LEAVE_MATCH
    _, fired = run(lines)
    assert fired == [len(lines) - 1]


def test_fires_on_the_session_copy_format_too() -> None:
    """Per-session copies prefix lines with a bare clock instead of (I) [...];
    matching is on the message, so both read the same."""
    messages = [line.split("]: ", 1)[1] for line in MATCH_START + LEAVE_MATCH]
    bare = [f"19:42:5{i % 10}.094   {message}" for i, message in enumerate(messages)]
    _, fired = run(header() + bare)
    assert fired


def test_a_restart_followed_by_a_real_end_still_fires() -> None:
    _, fired = run(header() + MATCH_START + RESTART + RESTART + NATURAL_END)
    assert len(fired) == 1


def test_a_version_suffixed_playback_name_binds() -> None:
    name = "replay_ace488187afa_v11308.rec"
    _, fired = run(header(name) + MATCH_START + LEAVE_MATCH, name=name)
    assert fired


# --- it never fires while the replay is being watched -------------------------------


def test_restarting_the_replay_never_fires() -> None:
    _, fired = run(header() + MATCH_START + RESTART + RESTART + RESTART)
    assert fired == []


def test_recorded_game_finished_and_game_over_alone_never_fire() -> None:
    lines = header() + MATCH_START + NATURAL_END[:3]  # up to and including the leave
    _, fired = run(lines)
    assert fired == []


def test_front_end_without_leaving_the_match_never_fires() -> None:
    _, fired = run(header() + MATCH_START + [NATURAL_END[4]])
    assert fired == []


def test_front_end_from_another_state_never_fires() -> None:
    """State 8 is in-game. A front-end transition from anywhere else (a load
    that failed, say) is the game showing its own error, not a replay ending."""
    other = NATURAL_END[4].replace("(Current State: 8)", "(Current State: 5)")
    _, fired = run(header() + MATCH_START + [NATURAL_END[2], other])
    assert fired == []


def test_leaving_before_any_match_began_never_fires() -> None:
    _, fired = run(header() + LEAVE_MATCH)
    assert fired == []


def test_a_leave_cancelled_by_a_restart_does_not_carry_over() -> None:
    """Leave, then the match begins again: the old "leaving" must not combine
    with some later front-end line."""
    lines = header() + MATCH_START + [LEAVE_MATCH[0]] + RESTART + [LEAVE_MATCH[1]]
    _, fired = run(lines)
    assert fired == []


def test_quitting_the_game_mid_replay_never_fires() -> None:
    det, fired = run(header() + MATCH_START + QUIT + LEAVE_MATCH)
    assert fired == []
    assert det.state == gamelog.INERT


# --- it never acts on a session that is not the one we launched --------------------


def test_lines_before_the_log_reset_are_never_trusted() -> None:
    """The previous run of the same replay leaves its own header and front-end
    line behind, with the same playback name."""
    previous = header() + MATCH_START + NATURAL_END
    det, fired = run(previous, reset=False)
    assert fired == []
    assert det.state == gamelog.AWAIT_RESET


def test_another_replays_session_is_ignored() -> None:
    det, fired = run(header("replay_000000000000.rec") + MATCH_START + NATURAL_END)
    assert fired == []
    assert det.state == gamelog.INERT


@pytest.mark.parametrize(
    "run_options",
    [
        f"-dev -replay playback:{NAME}.bak",  # longer name, same prefix
        f"-dev -replay xplayback:{NAME}",
        f"-dev -replay playback:{NAME[:-4]}",  # shorter name
        f"-dev playback:{NAME}",  # no -replay at all
        "-dev",  # the game started normally
        "",
    ],
)
def test_the_header_must_name_our_replay_exactly(run_options: str) -> None:
    _, fired = run(header(run=run_options) + MATCH_START + NATURAL_END)
    assert fired == []


def test_a_header_without_run_options_is_not_ours() -> None:
    lines = [line for line in header() if not line.startswith("RUN-OPTIONS")]
    lines += [_ts(i) + "filler" for i in range(gamelog._HEADER_LINES)]
    det, fired = run(lines + header() + MATCH_START + NATURAL_END)
    assert fired == []  # a RUN-OPTIONS that turns up late is never accepted
    assert det.state == gamelog.INERT


def test_a_second_reset_before_the_end_stands_down() -> None:
    det = gamelog.ReplayEndDetector(NAME)
    det.reset()
    for line in header() + MATCH_START:
        det.feed(line)
    det.reset()  # the game relaunched, or another instance rewrote the log
    fired = [line for line in header() + MATCH_START + NATURAL_END if det.feed(line)]
    assert fired == []
    assert det.state == gamelog.INERT


def test_an_untrustworthy_playback_name_is_never_matched() -> None:
    det, fired = run(header("a b.rec") + MATCH_START + NATURAL_END, name="a b.rec")
    assert fired == []
    assert det.state == gamelog.INERT


# --- one shot -----------------------------------------------------------------------


def test_after_acting_it_never_fires_again() -> None:
    """The game was asked to close and did not: whatever happens in that session
    afterwards — a real match the player starts, left to the menu — is not ours."""
    det, fired = run(header() + MATCH_START + NATURAL_END)
    assert fired
    det.consume()
    later = MATCH_START + NATURAL_END + MATCH_START + LEAVE_MATCH
    assert [line for line in later if det.feed(line)] == []
    det.reset()
    assert [line for line in header() + MATCH_START + NATURAL_END if det.feed(line)] == []
    assert det.state == gamelog.DONE


@pytest.mark.parametrize("line", [MATCH_START[0], MATCH_START[2], QUIT[0]])
def test_a_match_or_quit_during_the_grace_period_cancels_the_close(line: str) -> None:
    det, _ = run(header() + MATCH_START + NATURAL_END)
    assert det.should_close
    det.feed(line)
    assert not det.should_close
    assert det.state == gamelog.INERT


# --- reading the log file -----------------------------------------------------------


@pytest.fixture
def tmp() -> Path:
    d = Path(tempfile.mkdtemp(prefix="gamelog_test_"))
    yield d
    shutil.rmtree(d, ignore_errors=True)


def _write(path: Path, lines: list[str], mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8", newline="") as fh:
        fh.write("".join(f"{line}\r\n" for line in lines))


def test_tail_never_returns_what_was_there_before(tmp: Path) -> None:
    log = tmp / "warnings.log"
    _write(log, header() + MATCH_START + NATURAL_END)
    tail = gamelog.LogTail(log)
    assert tail.poll() == (False, [])
    _write(log, ["new line"], mode="a")
    assert tail.poll() == (False, ["new line"])  # and CRLF is stripped


def test_tail_holds_a_partial_line_until_it_is_finished(tmp: Path) -> None:
    log = tmp / "warnings.log"
    log.write_bytes(b"")
    tail = gamelog.LogTail(log)
    with log.open("ab") as fh:
        fh.write(b"GameApp::UpdateStateTransition")
    # content in a log that was empty when we started: written from its first
    # byte by a session that began after us, i.e. a reset
    assert tail.poll() == (True, [])
    with log.open("ab") as fh:
        fh.write(b"UnloadingGame\r\nnext")
    assert tail.poll() == (False, ["GameApp::UpdateStateTransitionUnloadingGame"])


def test_tail_catches_an_in_place_rewrite_that_outgrew_the_old_size(tmp: Path) -> None:
    """Same file, truncated and refilled past the old length between two polls:
    neither identity nor size gives it away, the rewritten header does."""
    log = tmp / "warnings.log"
    _write(log, ["previous session that crashed early"])
    tail = gamelog.LogTail(log)
    _write(log, header() + MATCH_START * 20)  # mode "w": truncated in place
    reset, lines = tail.poll()
    assert reset
    assert lines[0].startswith("RelicCardinal started")


def test_tail_growth_with_an_unchanged_start_is_not_a_reset(tmp: Path) -> None:
    log = tmp / "warnings.log"
    _write(log, header())
    tail = gamelog.LogTail(log)
    for _ in range(3):
        _write(log, MATCH_START, mode="a")
        reset, lines = tail.poll()
        assert not reset
        assert lines == MATCH_START


def test_tail_reports_a_truncation_as_a_reset(tmp: Path) -> None:
    log = tmp / "warnings.log"
    _write(log, ["old"] * 100)
    tail = gamelog.LogTail(log)
    _write(log, header()[:3])  # rewritten from scratch, now smaller
    reset, lines = tail.poll()
    assert reset
    assert lines[2].startswith("RUN-OPTIONS")


def test_tail_reports_a_replaced_file_even_when_it_is_bigger(tmp: Path) -> None:
    """A rewrite that outgrows the old size between two polls is still caught by
    the file's identity, not just by its size shrinking."""
    log = tmp / "warnings.log"
    _write(log, ["old"])
    tail = gamelog.LogTail(log)
    os.remove(log)
    _write(log, header() + ["x" * 200] * 50)
    reset, lines = tail.poll()
    assert reset
    assert lines[0].startswith("RelicCardinal started")


def test_tail_treats_a_log_created_after_it_started_as_a_reset(tmp: Path) -> None:
    log = tmp / "warnings.log"
    tail = gamelog.LogTail(log)
    assert tail.poll() == (False, [])  # missing: nothing, no error
    _write(log, header()[:1])
    assert tail.poll()[0] is True


# --- the watcher thread -------------------------------------------------------------


@pytest.fixture
def fast(monkeypatch) -> None:
    monkeypatch.setattr(gamelog.ReplayEndWatcher, "POLL", 0.01)
    monkeypatch.setattr(gamelog.ReplayEndWatcher, "GRACE", 0.05)
    monkeypatch.setattr(gamelog.ReplayEndWatcher, "CLOSE_WAIT", 0.3)


class Recorder:
    def __init__(self, close_result: object = True) -> None:
        self.calls: list[str] = []
        self.close_result = close_result
        self.done = threading.Event()

    def close_game(self):
        self.calls.append("close")
        if isinstance(self.close_result, Exception):
            raise self.close_result
        return self.close_result

    def on_end(self) -> None:
        self.calls.append("end")

    def on_close_failed(self) -> None:
        self.calls.append("failed")
        self.done.set()


def _watcher(log: Path, rec: Recorder) -> gamelog.ReplayEndWatcher:
    return gamelog.ReplayEndWatcher(
        log, NAME, close_game=rec.close_game, on_end=rec.on_end,
        on_close_failed=rec.on_close_failed,
    )


def _wait(predicate, timeout: float = 3.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


def test_watcher_closes_once_after_the_replay_ends(tmp: Path, fast) -> None:
    log = tmp / "warnings.log"
    _write(log, header() + MATCH_START + NATURAL_END)  # the previous run
    rec = Recorder()
    w = _watcher(log, rec).start()
    try:
        time.sleep(0.05)
        assert rec.calls == []  # the previous run's end is never acted on
        _write(log, header())  # our launch rewrites the log
        time.sleep(0.05)
        _write(log, MATCH_START + NATURAL_END, mode="a")
        assert _wait(lambda: "close" in rec.calls)
        assert rec.calls[:2] == ["end", "close"]  # told the UI first, then asked
    finally:
        w.stop()  # the game exited
    time.sleep(0.4)
    assert rec.calls == ["end", "close"]  # closed in time: no failure reported
    assert w.state == gamelog.DONE


def test_watcher_reports_a_close_that_did_not_happen(tmp: Path, fast) -> None:
    log = tmp / "warnings.log"
    log.write_bytes(b"")
    rec = Recorder()
    w = _watcher(log, rec).start()
    try:
        _write(log, header() + MATCH_START + LEAVE_MATCH)
        assert rec.done.wait(3.0)  # game still "running" after CLOSE_WAIT
        assert rec.calls == ["end", "close", "failed"]  # asked once, never again
    finally:
        w.stop()


@pytest.mark.parametrize("result", [False, None, OSError("access denied")])
def test_watcher_reports_a_close_that_could_not_be_requested(
    tmp: Path, fast, result: object
) -> None:
    log = tmp / "warnings.log"
    log.write_bytes(b"")
    rec = Recorder(close_result=result)
    w = _watcher(log, rec).start()
    try:
        _write(log, header() + MATCH_START + LEAVE_MATCH)
        assert rec.done.wait(3.0)
        assert rec.calls == ["end", "close", "failed"]
    finally:
        w.stop()


def test_watcher_never_closes_a_session_it_did_not_see_start(tmp: Path, fast) -> None:
    """No reset ever happens (our launch failed, say): the old log keeps
    growing with someone else's session and must never be acted on."""
    log = tmp / "warnings.log"
    _write(log, header() + MATCH_START)
    rec = Recorder()
    w = _watcher(log, rec).start()
    try:
        _write(log, NATURAL_END, mode="a")
        time.sleep(0.3)
        assert rec.calls == []
    finally:
        w.stop()


def test_watcher_stands_down_if_a_match_starts_during_the_grace(tmp: Path, monkeypatch) -> None:
    monkeypatch.setattr(gamelog.ReplayEndWatcher, "POLL", 0.01)
    monkeypatch.setattr(gamelog.ReplayEndWatcher, "GRACE", 0.5)
    log = tmp / "warnings.log"
    log.write_bytes(b"")
    rec = Recorder()
    w = _watcher(log, rec).start()
    try:
        _write(log, header() + MATCH_START + NATURAL_END)
        assert _wait(lambda: w.state == gamelog.ENDED)
        _write(log, MATCH_START, mode="a")  # the player picked another match
        time.sleep(0.8)
        assert rec.calls == []
        assert w.state == gamelog.INERT
    finally:
        w.stop()


def test_watcher_stops_cleanly_before_any_end(tmp: Path, fast) -> None:
    log = tmp / "warnings.log"
    log.write_bytes(b"")
    rec = Recorder()
    w = _watcher(log, rec).start()
    _write(log, header() + MATCH_START)
    time.sleep(0.05)
    w.stop()
    assert not w._thread.is_alive()
    _write(log, NATURAL_END, mode="a")
    time.sleep(0.1)
    assert rec.calls == []


# --- closing the game ---------------------------------------------------------------


def test_game_pids_parses_tasklist_csv(monkeypatch) -> None:
    out = (
        '"RelicCardinal.exe","3660","Console","1","3,224,528 K"\r\n'
        '"RelicCardinal.exe","4100","Console","1","12 K"\r\n'
    )
    monkeypatch.setattr(
        launch.subprocess, "run",
        lambda *a, **k: type("R", (), {"stdout": out})(),
    )
    assert launch._game_pids() == {3660, 4100}


def test_game_pids_is_empty_when_nothing_runs(monkeypatch) -> None:
    out = "INFO: No tasks are running which match the specified criteria.\r\n"
    monkeypatch.setattr(
        launch.subprocess, "run",
        lambda *a, **k: type("R", (), {"stdout": out})(),
    )
    assert launch._game_pids() == set()


def test_close_request_does_nothing_without_a_game_process(monkeypatch) -> None:
    monkeypatch.setattr(launch, "_game_pids", lambda: set())
    touched: list[object] = []
    monkeypatch.setattr(launch.ctypes, "WinDLL", lambda *a, **k: touched.append(a))
    assert launch.request_game_close() is False
    assert touched == []  # no window API was even loaded


def test_close_request_leaves_the_shared_user32_untouched(monkeypatch) -> None:
    """The prototypes it declares live on a private handle, so the panel's own
    user32 calls can neither be broken by it nor break it."""
    monkeypatch.setattr(launch, "_game_pids", lambda: {999999})  # no such window
    shared = launch.ctypes.windll.user32
    before = {n: getattr(shared, n).argtypes for n in ("EnumWindows", "PostMessageW")}
    assert launch.request_game_close() is False  # the pid owns no window
    after = {n: getattr(shared, n).argtypes for n in ("EnumWindows", "PostMessageW")}
    assert before == after
