"""Path lengths an older-build replay depends on, checked against Windows' limit.

The game, RunAsDate and the Steam shim are not long-path aware: past 259 UTF-16
units a file can't be opened or started (a working directory allows one fewer).
Paths here are built to exact lengths and never created.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import launch

# "<root>\launch_work\builds\<id>" adds this many characters to the root.
BUILDS = len("\\launch_work\\builds\\")


def _root(length: int) -> Path:
    path = Path("C:\\" + "r" * (length - 3))
    assert launch._win_len(path) == length
    return path


def _cfg(root: Path, runasdate: Path | None = None):
    return SimpleNamespace(
        project_root=root, runasdate=runasdate or Path("C:\\t\\RunAsDate.exe")
    )


@pytest.fixture(autouse=True)
def short_programs(monkeypatch):
    """The launcher itself sits at a short path unless a test says otherwise."""
    monkeypatch.setattr(launch, "_shim_check_path", lambda: "C:\\app\\launcher.exe")
    monkeypatch.setattr(launch.sys, "executable", "C:\\py\\python.exe")
    monkeypatch.setattr(launch.sys, "frozen", False, raising=False)
    monkeypatch.setattr(launch, "_longest_build_id", lambda _cfg: 15)


def _deepest_root_limit() -> int:
    """The longest root whose deepest game file still fits."""
    return launch._MAX_FILE_PATH - BUILDS - 15 - 1 - launch._DEEPEST_GAME_FILE


def test_a_short_folder_is_fine():
    root = Path("C:\\Users\\player\\Desktop\\AoE4ReplayLauncher")
    assert launch.path_length_problem(_cfg(root)) is None


def test_the_deepest_file_at_the_limit_is_fine():
    assert launch.path_length_problem(_cfg(_root(_deepest_root_limit()))) is None


def test_one_character_past_it_is_refused():
    problem = launch.path_length_problem(_cfg(_root(_deepest_root_limit() + 1)))
    assert problem
    assert f"{_deepest_root_limit() + 1} characters long" in problem
    assert f"at most {_deepest_root_limit()}" in problem
    assert "C:\\AoE4ReplayLauncher" in problem


def test_a_root_whose_deepest_files_reach_274_is_refused():
    # 154 + 36 for the build folder + 84 for the deepest file: past the limit,
    # where the game closes while loading.
    assert launch.path_length_problem(_cfg(_root(154)))


def test_game_program_edge():
    # The game's exe is 18 characters past its folder.
    exe_tail = len("\\RelicCardinal.exe")
    ok = _root(launch._MAX_FILE_PATH - BUILDS - 15 - exe_tail)
    # Fits as a program, though its deeper files are already past the limit.
    assert "game program" not in (launch.path_length_problem(_cfg(ok)) or "")
    too_long = _root(launch._MAX_FILE_PATH - BUILDS - 15 - exe_tail + 1)
    problem = launch.path_length_problem(_cfg(too_long))
    assert problem and problem.startswith("The replay build's game program")
    assert "(259)" in problem


def test_the_game_program_check_covers_its_folder_as_working_directory():
    # Windows allows a working directory one character less than a file (258).
    # Whenever the build folder passes that, its exe is already past 259.
    exe_tail = len("\\" + launch._GAME_IMAGE)
    assert launch._MAX_FILE_PATH - exe_tail < 258


def test_runasdate_edge():
    fits = Path("C:\\" + "t" * (launch._MAX_FILE_PATH - 3))
    assert launch.path_length_problem(_cfg(Path("C:\\r"), fits)) is None
    over = Path("C:\\" + "t" * (launch._MAX_FILE_PATH - 2))
    problem = launch.path_length_problem(_cfg(Path("C:\\r"), over))
    assert problem and problem.startswith("RunAsDate") and "(259)" in problem


def test_launcher_program_edge(monkeypatch):
    monkeypatch.setattr(launch, "_shim_check_path", lambda: "C:\\" + "a" * 256)
    assert launch.path_length_problem(_cfg(Path("C:\\r"))) is None
    monkeypatch.setattr(launch, "_shim_check_path", lambda: "C:\\" + "a" * 257)
    problem = launch.path_length_problem(_cfg(Path("C:\\r")))
    assert problem and problem.startswith("The launcher program")


def test_source_install_python_is_checked(monkeypatch):
    monkeypatch.setattr(launch.sys, "executable", "C:\\" + "p" * 300)
    problem = launch.path_length_problem(_cfg(Path("C:\\r")))
    assert problem and "Python" in problem


def test_packaged_build_does_not_check_python_separately(monkeypatch):
    monkeypatch.setattr(launch.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launch.sys, "executable", "C:\\" + "p" * 300)
    # In a packaged build sys.executable is the launcher exe, already checked
    # through the shim's path; this fake leaves only the long interpreter path.
    assert launch.path_length_problem(_cfg(Path("C:\\r"))) is None


def test_a_program_that_cannot_start_is_named_first():
    problem = launch.path_length_problem(_cfg(_root(240)))
    assert problem and problem.startswith("The replay build's game program")


def test_lengths_are_counted_in_utf16_units():
    assert launch._win_len("Escritório") == 10
    assert launch._win_len("a\U0001F600b") == 4  # an emoji takes two units


def test_the_check_never_raises():
    assert launch.path_length_problem(SimpleNamespace()) is None


# --- the build id length ---------------------------------------------------------

def test_longest_build_id_comes_from_the_build_map(tmp_path, monkeypatch):
    monkeypatch.undo()
    data = tmp_path / "data"
    data.mkdir()
    (data / "aoe4-build-map.json").write_text(json.dumps([
        {"buildId": "2026-11-12-live", "name": "x"},
        {"buildId": "2022-01-11-live-hotfix-1", "name": "y"},
    ]), encoding="utf-8")
    assert launch._longest_build_id(SimpleNamespace(project_root=tmp_path)) == 24


@pytest.mark.parametrize("content", [None, "not json", "{}", "[]", '[{"name": "x"}]'])
def test_longest_build_id_falls_back(tmp_path, monkeypatch, content):
    monkeypatch.undo()
    if content is not None:
        (tmp_path / "data").mkdir()
        (tmp_path / "data" / "aoe4-build-map.json").write_text(content, encoding="utf-8")
    cfg = SimpleNamespace(project_root=tmp_path)
    assert launch._longest_build_id(cfg) == launch._LONGEST_BUILD_ID


# --- launching -------------------------------------------------------------------

def test_launch_refuses_before_touching_mods_or_steam(monkeypatch, tmp_path):
    touched: list[str] = []
    monkeypatch.setattr(launch, "find_executable", lambda _d: tmp_path / "RelicCardinal.exe")
    monkeypatch.setattr(launch, "path_length_problem", lambda _cfg: "too long")
    monkeypatch.setattr(launch, "ensure_steam_running", lambda _cfg: touched.append("steam"))
    monkeypatch.setattr(launch, "disable_user_mods", lambda _cfg: touched.append("mods"))
    with pytest.raises(RuntimeError, match="too long"):
        launch.launch_replay(SimpleNamespace(), tmp_path, "r.rec")
    assert touched == []


def test_launch_goes_on_when_the_paths_fit(monkeypatch, tmp_path):
    reached: list[str] = []

    def stop(_cfg):
        reached.append("steam")
        raise RuntimeError("stop here")

    monkeypatch.setattr(launch, "find_executable", lambda _d: tmp_path / "RelicCardinal.exe")
    monkeypatch.setattr(launch, "path_length_problem", lambda _cfg: None)
    monkeypatch.setattr(launch, "ensure_steam_running", stop)
    with pytest.raises(RuntimeError, match="stop here"):
        launch.launch_replay(SimpleNamespace(), tmp_path, "r.rec")
    assert reached == ["steam"]
