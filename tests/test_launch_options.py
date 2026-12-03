import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import launch

APP_ID = "1466860"


def _vdf(launch_options: str | None) -> str:
    inner = ""
    if launch_options is not None:
        escaped = launch_options.replace("\\", "\\\\").replace('"', '\\"')
        inner = f'\t\t\t\t\t\t"LaunchOptions"\t\t"{escaped}"\n'
    return (
        '"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n'
        '\t\t\t"Steam"\n\t\t\t{\n\t\t\t\t"apps"\n\t\t\t\t{\n'
        f'\t\t\t\t\t"{APP_ID}"\n\t\t\t\t\t{{\n{inner}\t\t\t\t\t}}\n'
        "\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n"
    )


def _prefix(folder: str) -> str:
    return (
        f'"{folder}\\.venv\\Scripts\\pythonw.exe" -m aoe4replay.steamwrap '
        '--dispatch "C:\\Users\\player\\AppData\\Local\\AoE4ReplayLauncher'
        '\\steam_wrapper\\dispatch.json"'
    )


SHORT_PREFIX = _prefix("C:\\Tools\\launcher")
LONG_PREFIX = _prefix("C:\\Users\\player\\OneDrive\\Escritório\\" + "very-long-folder-name\\" * 6)


@pytest.fixture
def steam(tmp_path, monkeypatch):
    """A fake Steam: localconfig.vdf, the wrapper folder, and recorded restarts."""
    localconfig = tmp_path / "localconfig.vdf"
    wrapper = tmp_path / "steam_wrapper"
    calls: list[str] = []
    state = SimpleNamespace(
        cfg=SimpleNamespace(app_id=APP_ID),
        localconfig=localconfig,
        wrapper=wrapper,
        calls=calls,
        prefix=SHORT_PREFIX,
    )
    monkeypatch.setattr(launch, "_localconfig_path", lambda _cfg=None: localconfig)
    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: wrapper)
    monkeypatch.setattr(launch, "_deploy_shim", lambda _cfg: None)
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: None)
    monkeypatch.setattr(launch, "_dispatcher_prefix", lambda _path: state.prefix)
    monkeypatch.setattr(
        launch, "_shutdown_steam", lambda _cfg, settle=0: calls.append("shutdown")
    )
    monkeypatch.setattr(launch, "_start_steam", lambda _cfg: calls.append("start"))
    monkeypatch.setattr(launch, "_wait_for_steam_ready", lambda *a, **k: None)
    monkeypatch.setattr(launch.sys, "frozen", False, raising=False)

    def set_options(value: str | None) -> None:
        localconfig.write_text(_vdf(value), encoding="utf-8")

    def options() -> str:
        return launch._get_launch_options(localconfig, APP_ID)

    def dispatch() -> dict:
        return json.loads((wrapper / "dispatch.json").read_text(encoding="utf-8"))

    def set_dispatch(original: str) -> None:
        wrapper.mkdir(parents=True, exist_ok=True)
        (wrapper / "dispatch.json").write_text(
            json.dumps({"mode": "dispatch", "original_launch_options": original}),
            encoding="utf-8",
        )

    state.set_options = set_options
    state.options = options
    state.dispatch = dispatch
    state.set_dispatch = set_dispatch
    return state


# --- recognising our own wrapper ---------------------------------------------

@pytest.mark.parametrize("value", [
    SHORT_PREFIX + " %command%",
    '"C:\\Apps\\AoE4ReplayLauncher\\AoE4 Replay Launcher.exe" --steam-wrapper-dispatch '
    '"C:\\cfg\\dispatch.json" %command%',
    '"C:\\Users\\player\\AppData\\Local\\AoE4ReplayLauncher\\steam_wrapper\\steamshim.exe" '
    "%command%",
    '"C:\\old\\launcher.exe" --steam-wrapper "C:\\cfg\\wrapper.json" %command%',
    # A script path instead of ``-m``.
    '"C:\\src\\.venv\\Scripts\\pythonw.exe" "C:\\src\\aoe4replay\\steamwrap.py" '
    '--dispatch "C:\\cfg\\dispatch.json" %command%',
    # The wrapper module copied out of the package.
    '"C:\\x\\pythonw.exe" "C:\\x\\steamwrap.py" --dispatch "C:\\c.json" %command%',
    # Cut short by Steam, at different points.
    SHORT_PREFIX[:60],
    '"C:\\x\\.venv\\Scripts\\pythonw.exe" -m aoe4replay.ste',
    '"C:\\x\\pythonw.exe" -m aoe4replay.steamwrap --dispatch "C:\\Users\\play',
    # Any letter case.
    '"C:\\SRC\\PYTHONW.EXE" -M AOE4REPLAY.STEAMWRAP --DISPATCH "C:\\CFG\\DISPATCH.JSON"',
    '"C:\\x\\a.exe" "C:\\Users\\p\\AppData\\Local\\AoE4ReplayLauncher\\steam_wrapper\\x.json"',
])
def test_wrapper_forms_are_recognised(value):
    assert launch._is_replay_wrapper_launch_options(value)


@pytest.mark.parametrize("value", [
    "",
    "-dev",
    "-nomovies -windowed",
    "%command% -nosound",
    "PROTON_LOG=1 %command%",
    '"C:\\Tools\\fps_overlay.exe" %command%',
    "-replay playback:game.rec",
])
def test_user_options_are_not_taken_for_ours(value):
    assert not launch._is_replay_wrapper_launch_options(value)
    assert not launch._is_replay_wrapper_launch_options(value, SHORT_PREFIX + " %command%")


def test_a_cut_copy_without_markers_is_recognised_against_the_planned_text():
    desired = '"D:\\g\\py\\pythonw.exe" -m mod --dispatch "D:\\c.json" %command%'
    cut = desired[:22]
    assert not launch._is_replay_wrapper_launch_options(cut)
    assert launch._is_replay_wrapper_launch_options(cut, desired)


def test_a_tiny_leading_fragment_is_not_enough():
    desired = SHORT_PREFIX + " %command%"
    assert not launch._is_replay_wrapper_launch_options('"C:\\', desired)


def test_sanitize_drops_wrapper_text_and_keeps_user_text():
    script_form = '"C:\\s\\pythonw.exe" "C:\\s\\aoe4replay\\steamwrap.py" --dispatch "C:\\Us'
    assert launch._sanitize_original_launch_options(script_form) == ""
    assert launch._sanitize_original_launch_options("  -dev -nomovies ") == "-dev -nomovies"


# --- sizes --------------------------------------------------------------------

def test_size_counts_utf8_bytes():
    assert launch._launch_options_size("abc") == 3
    assert launch._launch_options_size("Escritório") == 11


def test_message_names_the_size_and_a_short_folder():
    message = launch._launch_options_too_long_message(300)
    assert "300" in message
    assert str(launch._LAUNCH_OPTIONS_MAX_BYTES) in message
    assert "C:\\AoE4ReplayLauncher" in message


def test_the_fixtures_sit_on_each_side_of_the_limit():
    limit = launch._LAUNCH_OPTIONS_MAX_BYTES
    assert launch._launch_options_size(SHORT_PREFIX + " %command%") <= limit
    assert launch._launch_options_size(LONG_PREFIX + " %command%") > limit


# --- installing the wrapper -----------------------------------------------------

def test_install_writes_short_options_and_restarts_steam(steam):
    steam.set_options("-dev")
    assert launch._ensure_steam_wrapper_integration(steam.cfg) is True
    assert steam.options() == SHORT_PREFIX + " %command%"
    assert steam.calls == ["shutdown", "start"]
    assert steam.dispatch()["original_launch_options"] == "-dev"


def test_install_refuses_options_steam_would_cut(steam):
    steam.prefix = LONG_PREFIX
    steam.set_options("-dev")
    before = steam.localconfig.read_bytes()
    with pytest.raises(RuntimeError, match="too long for Steam's launch options"):
        launch._ensure_steam_wrapper_integration(steam.cfg)
    assert steam.calls == []  # Steam never closed
    assert steam.localconfig.read_bytes() == before  # nothing written
    assert steam.options() == "-dev"


def test_long_options_already_in_place_are_left_working(steam):
    steam.prefix = LONG_PREFIX
    steam.set_options(LONG_PREFIX + " %command%")
    assert launch._ensure_steam_wrapper_integration(steam.cfg) is False
    assert steam.calls == []


def test_dispatch_config_is_refreshed_even_when_nothing_changes(steam):
    steam.set_options(SHORT_PREFIX + " %command%")
    steam.set_dispatch("-dev")
    (steam.wrapper / "dispatch.json").unlink()
    assert launch._ensure_steam_wrapper_integration(steam.cfg) is False
    assert (steam.wrapper / "dispatch.json").is_file()


def test_a_foreign_wrapper_form_keeps_the_saved_user_options(steam):
    steam.set_dispatch("-nomovies")
    steam.set_options(
        '"C:\\s\\pythonw.exe" "C:\\s\\aoe4replay\\steamwrap.py" --dispatch "C:\\cfg\\d.json" '
        "%command%"
    )
    launch._ensure_steam_wrapper_integration(steam.cfg)
    assert steam.dispatch()["original_launch_options"] == "-nomovies"
    assert steam.options() == SHORT_PREFIX + " %command%"


def test_a_cut_wrapper_is_never_saved_as_user_options(steam):
    steam.set_dispatch("")
    steam.set_options(SHORT_PREFIX[:70])
    launch._ensure_steam_wrapper_integration(steam.cfg)
    assert steam.dispatch()["original_launch_options"] == ""


def test_a_cut_wrapper_with_no_markers_keeps_the_saved_user_options(steam):
    fragment = SHORT_PREFIX[:30]
    assert not any(marker in fragment.lower() for marker in launch._WRAPPER_MARKERS)
    steam.set_dispatch("-dev")
    steam.set_options(fragment)
    launch._ensure_steam_wrapper_integration(steam.cfg)
    assert steam.dispatch()["original_launch_options"] == "-dev"


def test_saved_user_options_polluted_by_a_wrapper_are_cleaned(steam):
    steam.set_dispatch('"C:\\s\\pythonw.exe" "C:\\s\\aoe4replay\\steamwrap.py" --dispatch "C:\\Use')
    steam.set_options(SHORT_PREFIX[:70])
    launch._ensure_steam_wrapper_integration(steam.cfg)
    assert steam.dispatch()["original_launch_options"] == ""


# --- the panel's up-front check -----------------------------------------------

def test_setup_problem_is_none_for_short_options(steam):
    steam.set_options("-dev")
    assert launch.wrapper_setup_problem(steam.cfg) is None


def test_setup_problem_explains_options_that_are_too_long(steam):
    steam.prefix = LONG_PREFIX
    steam.set_options("")
    problem = launch.wrapper_setup_problem(steam.cfg)
    assert problem and "too long" in problem
    assert steam.calls == []


def test_setup_problem_is_none_when_long_options_already_work(steam):
    steam.prefix = LONG_PREFIX
    steam.set_options(LONG_PREFIX + " %command%")
    assert launch.wrapper_setup_problem(steam.cfg) is None


def test_setup_problem_never_raises(steam, monkeypatch):
    def broken(_path):
        raise OSError("unreadable")

    monkeypatch.setattr(launch, "_dispatcher_prefix", broken)
    assert launch.wrapper_setup_problem(steam.cfg) is None


def test_restart_pending_matches_the_install_decision(steam):
    steam.set_options("-dev")
    assert launch.wrapper_restart_pending(steam.cfg) is True
    steam.set_options(SHORT_PREFIX + " %command%")
    assert launch.wrapper_restart_pending(steam.cfg) is False


def test_planned_options_use_the_shim_in_a_packaged_build(steam, monkeypatch, tmp_path):
    monkeypatch.setattr(launch.sys, "frozen", True, raising=False)
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: tmp_path / "steamshim.exe")
    planned = launch._planned_launch_options(steam.cfg)
    assert planned == f'"{Path(steam.wrapper) / "steamshim.exe"}" %command%'


# --- the shim in a source install -----------------------------------------------

def _read_shim_cfg(wrapper: Path) -> list[str]:
    return (wrapper / "shim.cfg").read_text(encoding="utf-16-le").splitlines()


@pytest.fixture
def built_shim(tmp_path, monkeypatch):
    """A source tree with ``packaging/steamshim.exe`` built."""
    shim = tmp_path / "packaging" / "steamshim.exe"
    shim.parent.mkdir()
    shim.write_bytes(b"MZ shim build")
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: shim)
    return shim


def test_source_install_deploys_a_built_shim(steam, built_shim, monkeypatch):
    monkeypatch.undo()  # the real _deploy_shim, with the fakes set up again below
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: built_shim)
    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: steam.wrapper)
    monkeypatch.setattr(launch.sys, "frozen", False, raising=False)
    deployed = launch._deploy_shim(steam.cfg)
    assert deployed == steam.wrapper / "steamshim.exe"
    assert deployed.read_bytes() == b"MZ shim build"


def test_no_shim_without_a_build(steam, monkeypatch):
    monkeypatch.undo()
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: None)
    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: steam.wrapper)
    assert launch._deploy_shim(steam.cfg) is None


def test_source_install_with_a_shim_writes_short_options(steam, built_shim, monkeypatch):
    shim = steam.wrapper / "steamshim.exe"
    monkeypatch.setattr(launch, "_deploy_shim", lambda _cfg: shim)
    steam.prefix = LONG_PREFIX  # a folder far too long for the direct form
    steam.set_options("-dev")

    assert launch.wrapper_setup_problem(steam.cfg) is None
    assert launch._ensure_steam_wrapper_integration(steam.cfg) is True
    assert steam.options() == f'"{shim}" %command%'
    check, prefix = _read_shim_cfg(steam.wrapper)
    assert prefix == LONG_PREFIX
    assert check == launch._shim_check_path()


def test_source_check_path_is_the_wrapper_module(monkeypatch):
    from aoe4replay import steamwrap

    monkeypatch.setattr(launch.sys, "frozen", False, raising=False)
    check = Path(launch._shim_check_path())
    assert check == Path(steamwrap.__file__).resolve()
    assert check.is_file()


def test_packaged_check_path_is_the_exe(monkeypatch):
    monkeypatch.setattr(launch.sys, "frozen", True, raising=False)
    assert launch._shim_check_path() == str(Path(launch.sys.executable))


def test_planned_options_use_a_built_shim_in_a_source_install(steam, built_shim):
    planned = launch._planned_launch_options(steam.cfg)
    assert planned == f'"{steam.wrapper / "steamshim.exe"}" %command%'


def test_planned_options_fall_back_to_the_dispatcher_without_a_shim(steam, monkeypatch):
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: None)
    assert launch._planned_launch_options(steam.cfg) == SHORT_PREFIX + " %command%"


def test_heal_refreshes_a_stale_interpreter(steam, built_shim):
    launch._write_shim_cfg(steam.cfg, launch._shim_check_path(), _prefix("C:\\old\\venv"))
    launch.heal_wrapper_paths(steam.cfg)
    assert _read_shim_cfg(steam.wrapper) == [launch._shim_check_path(), SHORT_PREFIX]


def test_heal_refreshes_a_moved_launcher(steam, built_shim):
    launch._write_shim_cfg(steam.cfg, "C:\\gone\\steamwrap.py", SHORT_PREFIX)
    launch.heal_wrapper_paths(steam.cfg)
    assert _read_shim_cfg(steam.wrapper)[0] == launch._shim_check_path()


def test_heal_leaves_a_current_config_alone(steam, built_shim, monkeypatch):
    launch._write_shim_cfg(steam.cfg, launch._shim_check_path(), SHORT_PREFIX)
    writes: list[str] = []
    monkeypatch.setattr(launch, "_write_shim_cfg", lambda *a: writes.append("write"))
    launch.heal_wrapper_paths(steam.cfg)
    assert writes == []


def test_heal_does_nothing_before_setup(steam, built_shim):
    launch.heal_wrapper_paths(steam.cfg)
    assert not (steam.wrapper / "shim.cfg").exists()


def test_heal_does_nothing_without_a_shim(steam, monkeypatch):
    launch._write_shim_cfg(steam.cfg, "C:\\gone\\steamwrap.py", "old prefix")
    monkeypatch.setattr(launch, "_bundled_shim_path", lambda: None)
    launch.heal_wrapper_paths(steam.cfg)
    assert _read_shim_cfg(steam.wrapper) == ["C:\\gone\\steamwrap.py", "old prefix"]
