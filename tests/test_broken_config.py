"""A config file that cannot be read, and writing one that always can."""

import os
import types

import pytest

from aoe4replay import config, panel, service

GOOD = '[paths]\nrepo = "elsewhere"\nsteam_install = ""\n\n[steam]\nusername = "someone"\n'


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("AOE4REPLAY_ROOT", str(tmp_path))
    path = tmp_path / "config.local.toml"
    path.write_text(GOOD, encoding="utf-8")
    return path


@pytest.fixture
def boxes(monkeypatch):
    """Message boxes answered with ``boxes.answer``; their texts are kept."""
    boxes = types.SimpleNamespace(answer=7, shown=[])

    def show(_owner, text, _title, _flags):
        boxes.shown.append(text)
        return boxes.answer

    monkeypatch.setattr(panel.ctypes, "windll", types.SimpleNamespace(
        user32=types.SimpleNamespace(MessageBoxW=show)), raising=False)
    return boxes


BROKEN = {
    "backslashes": (GOOD.replace('steam_install = ""', 'steam_install = "D:\\Games"').encode(),
                    'with "/"'),
    "user folder": (GOOD.replace('steam_install = ""', 'steam_install = "C:\\users"').encode(),
                    'with "/"'),
    "no closing quote": (GOOD.replace('"someone"', '"someone').encode(), "line 6"),
    "UTF-16": (GOOD.encode("utf-16"), "UTF-8"),
    "a number for a path": (GOOD.replace('"elsewhere"', "5").encode(), "repo"),
    "a value for a section": (b"paths = 1\n", "[paths]"),
    "zeros": (bytes(200), "line 1"),
}


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_file_is_named_with_the_reason(local, name):
    content, reason = BROKEN[name]
    local.write_bytes(content)
    with pytest.raises(config.ConfigError) as caught:
        config.load()
    assert caught.value.path == local and reason in caught.value.reason


def test_the_folder_hint_is_only_given_for_folders(local):
    local.write_bytes(BROKEN["no closing quote"][0])
    with pytest.raises(config.ConfigError) as caught:
        config.load()
    assert "Write folders" not in caught.value.reason


def test_a_byte_order_mark_is_fine(local):
    local.write_text(GOOD, encoding="utf-8-sig")
    assert config.load().steam_username == "someone"
    config.set_steam_username(local.parent, "other")
    assert config.load().steam_username == "other"


def test_a_good_file_is_not_asked_about(local, boxes):
    assert panel.load_config().steam_username == "someone" and boxes.shown == []


def test_no_leaves_the_file_to_the_user(local, boxes):
    local.write_bytes(bytes(200))
    assert panel.load_config() is None
    assert local.read_bytes() == bytes(200) and len(boxes.shown) == 1
    assert str(local) in boxes.shown[0]


def test_yes_starts_with_the_defaults_and_keeps_the_file(local, boxes):
    boxes.answer = 6
    local.write_bytes(bytes(200))
    cfg = panel.load_config()
    assert cfg.steam_username == "" and cfg.repo == local.parent / "repo"
    (kept,) = config.files_set_aside(local.parent)
    assert kept.read_bytes() == bytes(200) and not local.exists()


def test_a_file_that_cannot_be_renamed_ends_with_a_message(local, boxes, monkeypatch):
    def fail(_path):
        raise PermissionError(13, "in use")

    boxes.answer = 6
    local.write_bytes(bytes(200))
    monkeypatch.setattr(config, "set_aside", fail)
    assert panel.load_config() is None
    assert len(boxes.shown) == 2 and "in use" in boxes.shown[1]


def test_a_broken_file_given_by_path_is_an_error(local, boxes, tmp_path):
    other = tmp_path / "other.toml"
    other.write_bytes(bytes(200))
    with pytest.raises(config.ConfigError):
        panel.load_config(other)
    assert boxes.shown == []


@pytest.mark.parametrize("name", ['a"b', "a\\b", "a\\g<0>", "\u00e9mile"])
def test_any_account_name_can_be_read_back(local, name):
    config.set_steam_username(local.parent, name)
    cfg = config.load()
    assert cfg.steam_username == name and cfg.repo.name == "elsewhere"


def test_writing_cut_short_leaves_the_previous_file(local, monkeypatch):
    class Killed(BaseException):
        pass

    def die(*_args):
        raise Killed

    monkeypatch.setattr(os, "replace", die)
    with pytest.raises(Killed):
        config.set_steam_username(local.parent, "other")
    assert local.read_text(encoding="utf-8") == GOOD


def test_a_short_lock_is_waited_out(local, monkeypatch):
    replace, tries = os.replace, []

    def busy_once(source, target):
        tries.append(source)
        if len(tries) == 1:
            raise PermissionError(13, "in use")
        replace(source, target)

    monkeypatch.setattr(os, "replace", busy_once)
    monkeypatch.setattr(type(local), "write_text", None)  # not written in place
    config.set_steam_username(local.parent, "other")
    assert len(tries) == 2 and config.load().steam_username == "other"


def test_a_file_that_cannot_be_replaced_is_written_in_place(local, monkeypatch):
    def fail(*_args):
        raise PermissionError(13, "in use")

    monkeypatch.setattr(os, "replace", fail)
    config.set_steam_username(local.parent, "other")
    assert config.load().steam_username == "other"
    assert [p.name for p in local.parent.iterdir()] == [local.name]


def test_a_factory_reset_removes_the_file_set_aside(local, monkeypatch):
    config.set_aside(local)
    monkeypatch.setattr(service, "_force_rmtree", lambda _path: None)
    service.factory_reset(types.SimpleNamespace(
        project_root=local.parent, repo=local.parent / "repo",
        downloads_dir=local.parent / "downloads"))
    assert config.files_set_aside(local.parent) == []
