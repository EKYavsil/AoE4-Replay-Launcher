import json
import os
import zipfile
from pathlib import Path

import pytest

from aoe4replay import logexport


def _write(path: Path, text: str = "line\n", mtime: float | None = None) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def layout(tmp_path):
    logs = tmp_path / "root" / "logs"
    _write(logs / "panel.log", "panel\n")
    _write(logs / "panel.log.1", "older panel\n")
    _write(logs / "panel-crash.log", "")

    wrapper = tmp_path / "steam_wrapper"
    _write(wrapper / "wrapper.log", "wrapper\n")
    _write(wrapper / "wrapper.log.1", "older wrapper\n")
    _write(wrapper / "wrapper-crash.log", "")
    _write(wrapper / "dispatch.json", "{}")
    _write(wrapper / "active_request.json", "{}")

    docs = tmp_path / "docs"
    _write(docs / "warnings.log", "game warnings\n")
    _write(docs / "news.log", "news\n")
    _write(docs / "local.ini", "[settings]\n")
    _write(docs / "session_data.txt", "session\n")
    for day in range(1, 6):
        session = docs / "LogFiles" / f"Session_{day:02d}"
        _write(session / f"warnings.{day}.txt", f"day {day}\n")
        _write(session / "mapgen" / "map01" / "log.txt", "map\n")
        os.utime(session, (1_700_000_000 + day * 86_400,) * 2)

    temp = tmp_path / "temp"
    temp.mkdir()
    return {"logs": logs, "wrapper": wrapper, "docs": docs, "temp": temp}


def _names(entries):
    return [arcname for _, arcname in entries]


def test_gather_groups_every_source(layout):
    entries = logexport.gather(
        [layout["logs"]], layout["wrapper"], layout["docs"], temp_dir=layout["temp"]
    )
    names = set(_names(entries))
    assert {"launcher/panel.log", "launcher/panel.log.1", "launcher/panel-crash.log"} <= names
    assert {"wrapper/wrapper.log", "wrapper/wrapper.log.1", "wrapper/wrapper-crash.log"} <= names
    assert {"game/warnings.log", "game/news.log"} <= names


def test_gather_leaves_out_config_and_state_files(layout):
    names = _names(logexport.gather(
        [layout["logs"]], layout["wrapper"], layout["docs"], temp_dir=layout["temp"]
    ))
    for name in names:
        assert not name.endswith((".json", ".ini")), name
        assert "session_data" not in name


def test_gather_takes_only_the_newest_game_sessions(layout):
    names = _names(logexport.gather(
        [], None, layout["docs"], temp_dir=layout["temp"], sessions=2
    ))
    sessions = {n.split("/")[2] for n in names if n.startswith("game/LogFiles/")}
    assert sessions == {"Session_05", "Session_04"}
    assert "game/LogFiles/Session_05/mapgen/map01/log.txt" in names


def test_gather_default_session_count(layout):
    names = _names(logexport.gather([], None, layout["docs"], temp_dir=layout["temp"]))
    sessions = {n.split("/")[2] for n in names if n.startswith("game/LogFiles/")}
    assert len(sessions) == logexport.GAME_SESSIONS


def test_gather_includes_the_temp_wrapper_fallback(layout):
    _write(layout["temp"] / "aoe4-replay-wrapper.log", "fallback\n")
    names = _names(logexport.gather([], None, None, temp_dir=layout["temp"]))
    assert names == ["wrapper/aoe4-replay-wrapper.log"]


def test_gather_tolerates_missing_folders(tmp_path):
    missing = tmp_path / "nope"
    entries = logexport.gather([missing], missing, missing, temp_dir=missing)
    assert entries == []


def test_gather_keeps_a_second_launcher_folder_apart(layout, tmp_path):
    other = tmp_path / "fallback_logs"
    _write(other / "panel.log", "fallback panel\n")
    names = _names(logexport.gather(
        [layout["logs"], other], None, None, temp_dir=layout["temp"]
    ))
    assert "launcher/panel.log" in names
    assert "launcher/fallback1/panel.log" in names


def test_gather_never_lists_one_file_twice(layout):
    entries = logexport.gather(
        [layout["logs"], layout["logs"]], None, None, temp_dir=layout["temp"]
    )
    sources = [os.path.normcase(str(p)) for p, _ in entries]
    assert len(sources) == len(set(sources))


def test_write_zip_round_trip(layout, tmp_path):
    entries = logexport.gather(
        [layout["logs"]], layout["wrapper"], layout["docs"], temp_dir=layout["temp"]
    )
    dest = tmp_path / "out" / "logs.zip"
    dest.parent.mkdir()
    result = logexport.write_zip(entries, dest, header="Header line")

    assert result.files == len(entries)
    assert result.skipped == []
    with zipfile.ZipFile(dest) as zf:
        assert zf.testzip() is None
        assert zf.read("launcher/panel.log") == b"panel\n"
        assert zf.read("game/warnings.log") == b"game warnings\n"
        info = zf.read("export-info.txt").decode()
    assert info.startswith("Header line\n")
    assert f"Included ({len(entries)} files):" in info
    assert "Skipped" not in info
    assert not (dest.parent / "logs.zip.part").exists()


def test_write_zip_skips_unreadable_files(layout, tmp_path):
    good = layout["logs"] / "panel.log"
    entries = [(good, "launcher/panel.log"), (tmp_path / "gone.log", "launcher/gone.log")]
    dest = tmp_path / "logs.zip"
    result = logexport.write_zip(entries, dest)

    assert result.files == 1
    assert len(result.skipped) == 1 and result.skipped[0].startswith("launcher/gone.log")
    with zipfile.ZipFile(dest) as zf:
        assert "launcher/gone.log" not in zf.namelist()
        assert "launcher/gone.log" in zf.read("export-info.txt").decode()


def test_write_zip_counts_bytes(layout, tmp_path):
    source = _write(tmp_path / "big.log", "x" * 5000)
    result = logexport.write_zip([(source, "launcher/big.log")], tmp_path / "logs.zip")
    assert result.bytes == 5000


def test_write_zip_keeps_old_timestamps_valid(tmp_path):
    source = _write(tmp_path / "ancient.log", "old\n", mtime=0)
    dest = tmp_path / "logs.zip"
    logexport.write_zip([(source, "game/ancient.log")], dest)
    with zipfile.ZipFile(dest) as zf:
        assert zf.getinfo("game/ancient.log").date_time >= (1980, 1, 1, 0, 0, 0)


def test_write_zip_leaves_nothing_behind_on_failure(layout, tmp_path, monkeypatch):
    dest = tmp_path / "logs.zip"

    def boom(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(logexport.os, "replace", boom)
    with pytest.raises(OSError, match="disk full"):
        logexport.write_zip([(layout["logs"] / "panel.log", "launcher/panel.log")], dest)
    assert not dest.exists()
    assert not (tmp_path / "logs.zip.part").exists()


def test_write_zip_replaces_an_existing_file(layout, tmp_path):
    dest = _write(tmp_path / "logs.zip", "not a zip")
    logexport.write_zip([(layout["logs"] / "panel.log", "launcher/panel.log")], dest)
    with zipfile.ZipFile(dest) as zf:
        assert "launcher/panel.log" in zf.namelist()


def test_export_uses_the_config_locations(layout, tmp_path, monkeypatch):
    from aoe4replay import applog, launch

    monkeypatch.setattr(applog, "log_dir", lambda _root=None: layout["logs"])
    monkeypatch.setattr(applog, "_fallback_dir", lambda: tmp_path / "no_fallback")
    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: layout["wrapper"])
    monkeypatch.setenv("TEMP", str(layout["temp"]))
    monkeypatch.setenv("TMP", str(layout["temp"]))
    monkeypatch.setattr(logexport.tempfile, "gettempdir", lambda: str(layout["temp"]))
    monkeypatch.setattr(logexport, "steam_report", lambda _cfg: "launch options report\n")

    class Cfg:
        project_root = tmp_path / "root"
        documents = layout["docs"]

    dest = tmp_path / "export.zip"
    result = logexport.export(Cfg(), dest, version="9.9.9")
    with zipfile.ZipFile(dest) as zf:
        names = set(zf.namelist())
        info = zf.read("export-info.txt").decode()
    assert {"launcher/panel.log", "wrapper/wrapper.log", "game/warnings.log"} <= names
    assert "AoE4 Replay Launcher 9.9.9" in info
    assert "steam-launch-options.txt" in info
    assert result.files == len(names) - 2  # the info file and the Steam report


def test_export_survives_a_missing_wrapper_location(layout, tmp_path, monkeypatch):
    from aoe4replay import applog, launch

    def broken(_cfg):
        raise RuntimeError("no LOCALAPPDATA")

    monkeypatch.setattr(applog, "log_dir", lambda _root=None: layout["logs"])
    monkeypatch.setattr(applog, "_fallback_dir", lambda: tmp_path / "no_fallback")
    monkeypatch.setattr(launch, "_steam_wrapper_root", broken)
    monkeypatch.setattr(logexport.tempfile, "gettempdir", lambda: str(layout["temp"]))
    monkeypatch.setattr(logexport, "steam_report", lambda _cfg: "launch options report\n")

    class Cfg:
        project_root = tmp_path / "root"
        documents = None

    dest = tmp_path / "export.zip"
    logexport.export(Cfg(), dest)
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
    assert "launcher/panel.log" in names
    assert not any(n.startswith(("wrapper/", "game/")) for n in names)


def test_export_adds_the_steam_report(layout, tmp_path, monkeypatch):
    from aoe4replay import applog

    monkeypatch.setattr(applog, "log_dir", lambda _root=None: layout["logs"])
    monkeypatch.setattr(applog, "_fallback_dir", lambda: tmp_path / "no_fallback")
    monkeypatch.setattr(logexport.tempfile, "gettempdir", lambda: str(layout["temp"]))
    monkeypatch.setattr(logexport, "steam_report", lambda _cfg: "report body\n")

    class Cfg:
        project_root = tmp_path / "root"
        documents = None

    dest = tmp_path / "export.zip"
    logexport.export(Cfg(), dest)
    with zipfile.ZipFile(dest) as zf:
        assert zf.read("steam-launch-options.txt") == b"report body\n"


def test_export_goes_on_when_the_steam_report_fails(layout, tmp_path, monkeypatch):
    from aoe4replay import applog

    def broken(_cfg):
        raise RuntimeError("report failed")

    monkeypatch.setattr(applog, "log_dir", lambda _root=None: layout["logs"])
    monkeypatch.setattr(applog, "_fallback_dir", lambda: tmp_path / "no_fallback")
    monkeypatch.setattr(logexport.tempfile, "gettempdir", lambda: str(layout["temp"]))
    monkeypatch.setattr(logexport, "steam_report", broken)

    class Cfg:
        project_root = tmp_path / "root"
        documents = None

    dest = tmp_path / "export.zip"
    logexport.export(Cfg(), dest)
    with zipfile.ZipFile(dest) as zf:
        names = zf.namelist()
    assert "launcher/panel.log" in names
    assert "steam-launch-options.txt" not in names


# --- the Steam launch options report ------------------------------------------------

LIMIT_PLANNED = '"C:\\Wrap\\steamshim.exe" %command%'


@pytest.fixture
def report_env(tmp_path, monkeypatch):
    from aoe4replay import launch

    localconfig = tmp_path / "localconfig.vdf"
    wrapper = tmp_path / "steam_wrapper"
    wrapper.mkdir()
    state = {"options": "-dev"}
    monkeypatch.setattr(launch, "_localconfig_path", lambda _cfg=None: localconfig)
    monkeypatch.setattr(launch, "_get_launch_options", lambda _p, _a: state["options"])
    monkeypatch.setattr(launch, "_planned_launch_options", lambda _cfg: LIMIT_PLANNED)
    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: wrapper)
    monkeypatch.setattr(launch, "wrapper_setup_problem", lambda _cfg: None)
    localconfig.write_text("synthetic", encoding="utf-8")

    class Cfg:
        app_id = "1466860"

    return {"cfg": Cfg(), "wrapper": wrapper, "state": state, "localconfig": localconfig}


def test_report_shows_current_and_planned_options(report_env):
    text = logexport.steam_report(report_env["cfg"])
    assert "app 1466860" in text
    assert "Current:  -dev" in text
    assert "size 4 bytes" in text
    assert "is the launcher's wrapper: no" in text
    assert f"Planned:  {LIMIT_PLANNED}" in text
    assert "via the shim" in text
    assert "current matches it: no" in text
    assert "Setup problem: none" in text
    # The user's own options never carry %command%; that is not a cut wrapper.
    assert "looks cut short" not in text


def test_report_flags_a_cut_wrapper(report_env):
    report_env["state"]["options"] = '"C:\\Wrap\\steamshim.ex'
    text = logexport.steam_report(report_env["cfg"])
    assert "is the launcher's wrapper: yes" in text
    assert "looks cut short: yes" in text


def test_report_calls_matching_options_a_match(report_env):
    report_env["state"]["options"] = LIMIT_PLANNED
    text = logexport.steam_report(report_env["cfg"])
    assert "current matches it: yes" in text
    assert "looks cut short" not in text


def test_report_says_empty_options_are_empty(report_env):
    report_env["state"]["options"] = ""
    assert "Current:  (empty)" in logexport.steam_report(report_env["cfg"])


def test_report_masks_the_home_folder(report_env):
    home = str(Path.home())
    raw = f'"{home}\\tools\\overlay.exe" %command%'
    report_env["state"]["options"] = raw
    text = logexport.steam_report(report_env["cfg"])
    assert home not in text
    assert "%USERPROFILE%" in text
    # Measured on what Steam holds, not on the masked copy shown.
    assert f"size {len(raw.encode('utf-8'))} bytes" in text


def test_report_lists_the_wrapper_folder(report_env, tmp_path):
    wrapper = report_env["wrapper"]
    check = tmp_path / "steamwrap.py"
    check.write_text("", encoding="utf-8")
    (wrapper / "shim.cfg").write_text(f"{check}\nprefix --dispatch\n", encoding="utf-16-le")
    (wrapper / "steamshim.exe").write_bytes(b"MZ")
    (wrapper / "dispatch.json").write_text(
        json.dumps({"original_launch_options": "-nomovies"}), encoding="utf-8"
    )
    (wrapper / "active_request.json").write_text("{}", encoding="utf-8")
    text = logexport.steam_report(report_env["cfg"])
    assert "(exists: yes)" in text
    assert "shim.cfg prefix: prefix --dispatch" in text
    assert "steamshim.exe present: yes" in text
    assert "user's own launch options kept: -nomovies" in text
    assert "replay request waiting: yes" in text


def test_report_handles_an_empty_wrapper_folder(report_env):
    text = logexport.steam_report(report_env["cfg"])
    assert "shim.cfg: none" in text
    assert "dispatch.json: none" in text
    assert "steamshim.exe present: no" in text
    assert "replay request waiting: no" in text


def test_report_survives_damaged_wrapper_files(report_env):
    wrapper = report_env["wrapper"]
    (wrapper / "dispatch.json").write_text("{not json", encoding="utf-8")
    (wrapper / "shim.cfg").write_bytes(b"\x00\xd8")  # a lone UTF-16 surrogate
    text = logexport.steam_report(report_env["cfg"])
    assert "dispatch.json could not be read" in text
    assert "shim.cfg" in text


def test_report_goes_on_when_steam_cannot_be_read(report_env, monkeypatch):
    from aoe4replay import launch

    def signed_out(_cfg=None):
        raise RuntimeError("Please open Steam and log into your account, then try again.")

    monkeypatch.setattr(launch, "_localconfig_path", signed_out)
    text = logexport.steam_report(report_env["cfg"])
    assert "Current launch options could not be read" in text
    assert "Planned:" in text
    assert "dispatch.json: none" in text


def test_report_notes_a_missing_localconfig(report_env):
    report_env["localconfig"].unlink()
    text = logexport.steam_report(report_env["cfg"])
    assert "localconfig.vdf was not found" in text
    assert "Current:" not in text


def test_report_shows_a_setup_problem(report_env, monkeypatch):
    from aoe4replay import launch

    monkeypatch.setattr(launch, "wrapper_setup_problem", lambda _cfg: "path too long")
    assert "Setup problem: path too long" in logexport.steam_report(report_env["cfg"])


def test_report_without_a_wrapper_folder(report_env, monkeypatch):
    from aoe4replay import launch

    def missing(_cfg):
        raise RuntimeError("no LOCALAPPDATA")

    monkeypatch.setattr(launch, "_steam_wrapper_root", missing)
    text = logexport.steam_report(report_env["cfg"])
    assert "not found: no LOCALAPPDATA" in text


# --- masking ---------------------------------------------------------------------

GAME_HEADER = (
    "RelicCardinal started at 2026-01-01 10:00\r\n"
    "RUN-OPTIONS [-dev -replay playback:r.rec]\r\n"
    "USER [someone]\r\n"
    "COMPUTER [SOMEONE-PC]\r\n"
    "(I) [10:00:01] GAME -- Current Steam name is [PlayerOne]\r\n"
)


def test_mask_hides_the_game_header_fields():
    out = logexport.mask_log(GAME_HEADER.encode()).decode()
    assert "USER [<masked>]" in out and "COMPUTER [<masked>]" in out
    assert "someone" not in out and "SOMEONE-PC" not in out
    assert "RUN-OPTIONS [-dev -replay playback:r.rec]" in out  # other fields stay


def test_mask_hides_user_folders_in_every_spelling():
    raw = (
        r"WORKING-DIR [C:\Users\someone\Games\build\]" "\n"
        r"argv=['C:\\Users\\someone\\app.exe']" "\n"
        r"c:\users\someone\onedrive\x.sga" "\n"
        "C:/Users/someone/y\n"
        r"C:\Users\Public\shared" "\n"
    )
    out = logexport.mask_log(raw.encode()).decode()
    assert "someone" not in out
    assert r"C:\Users\Public\shared" in out
    assert out.count("\n") == raw.count("\n")


def test_mask_hides_steam_names_found_in_the_game_logs(tmp_path):
    warnings = tmp_path / "warnings.log"
    warnings.write_bytes(GAME_HEADER.encode())
    other = tmp_path / "network.txt"
    other.write_bytes(b"peer playerone joined\nPLAYERONE left\n")
    entries = [(warnings, "game/warnings.log"), (other, "game/LogFiles/s/network.txt")]
    names = logexport.steam_names(entries)
    assert names == {"PlayerOne"}
    assert b"layerone" not in logexport.mask_log(other.read_bytes(), names).lower()
    assert b"PlayerOne" not in logexport.mask_log(warnings.read_bytes(), names)


def test_names_only_come_from_the_game_warnings(tmp_path):
    panel = tmp_path / "panel.log"
    panel.write_bytes(b"Current Steam name is [NotFromHere]\n")
    assert logexport.steam_names([(panel, "launcher/panel.log")]) == set()


def test_very_short_steam_names_are_not_masked(tmp_path):
    warnings = tmp_path / "warnings.log"
    warnings.write_bytes(b"Current Steam name is [Bo]\n")
    assert logexport.steam_names([(warnings, "game/warnings.log")]) == set()


def test_mask_hides_steam_ids_but_not_other_numbers():
    raw = b"id 76561198000000001 seen; match 1234567890; long 9876561198000000001234\n"
    out = logexport.mask_log(raw)
    assert b"76561198000000001 " not in out and b"<steam-id>" in out
    assert b"1234567890" in out
    assert b"9876561198000000001234" in out  # part of a longer number


def test_mask_keeps_bytes_that_are_not_utf8():
    raw = b"path c:\\games\\Masa\xfcst\xfc\\x.sga ok\n"
    assert logexport.mask_log(raw) == raw


def test_mask_is_idempotent():
    once = logexport.mask_log(GAME_HEADER.encode(), {"PlayerOne"})
    assert logexport.mask_log(once, {"PlayerOne"}) == once


def test_a_file_that_cannot_be_masked_is_left_out(tmp_path):
    good = _write(tmp_path / "a.log", "fine\n")
    bad = _write(tmp_path / "b.log", "secret\n")

    def transform(data):
        if b"secret" in data:
            raise ValueError("boom")
        return data

    dest = tmp_path / "out.zip"
    result = logexport.write_zip(
        [(good, "launcher/a.log"), (bad, "launcher/b.log")], dest, transform=transform
    )
    with zipfile.ZipFile(dest) as zf:
        assert zf.namelist().count("launcher/b.log") == 0
        assert zf.read("launcher/a.log") == b"fine\n"
        assert "launcher/b.log (could not be masked)" in zf.read("export-info.txt").decode()
    assert result.files == 1


def test_export_masks_what_goes_into_the_zip(layout, tmp_path, monkeypatch):
    from aoe4replay import applog

    _write(layout["docs"] / "warnings.log", GAME_HEADER)
    _write(layout["wrapper"] / "wrapper.log", "argv=['C:\\Users\\someone\\x.exe']\n")
    monkeypatch.setattr(applog, "log_dir", lambda _root=None: layout["logs"])
    monkeypatch.setattr(applog, "_fallback_dir", lambda: tmp_path / "no_fallback")
    monkeypatch.setattr(logexport.tempfile, "gettempdir", lambda: str(layout["temp"]))
    monkeypatch.setattr(logexport, "steam_report", lambda _cfg: "report\n")
    from aoe4replay import launch

    monkeypatch.setattr(launch, "_steam_wrapper_root", lambda _cfg: layout["wrapper"])

    class Cfg:
        project_root = tmp_path / "root"
        documents = layout["docs"]

    dest = tmp_path / "export.zip"
    logexport.export(Cfg(), dest)
    with zipfile.ZipFile(dest) as zf:
        blob = b"".join(zf.read(n) for n in zf.namelist())
    for private in (b"someone", b"SOMEONE-PC", b"PlayerOne"):
        assert private not in blob
