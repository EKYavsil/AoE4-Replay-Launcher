"""A game update Steam has not installed yet: noticed before a replay is played."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import launch, panel, replay, service


@pytest.fixture
def cfg(tmp_path: Path) -> SimpleNamespace:
    install = tmp_path / "steamapps" / "common" / "Game"
    install.mkdir(parents=True)
    return SimpleNamespace(steam_install=install, app_id="42")


def manifest(cfg: SimpleNamespace, text: str) -> None:
    (cfg.steam_install.parent.parent / "appmanifest_42.acf").write_text(text, encoding="utf-8")


@pytest.mark.parametrize(("flags", "pending"), [
    ("4", False), ("6", True), ("1038", True), ("12", False), ("68", False),
])
def test_the_flags_of_the_manifest_tell(cfg, flags: str, pending: bool) -> None:
    manifest(cfg, f'"AppState"\n{{\n\t"appid"\t\t"42"\n\t"StateFlags"\t\t"{flags}"\n}}\n')
    assert launch.game_update_pending(cfg) is pending


@pytest.mark.parametrize("text", [None, "", '"StateFlags" "x"', "\x00\x01"])
def test_an_unreadable_manifest_means_no_update(cfg, text: str | None) -> None:
    if text is not None:
        manifest(cfg, text)
    assert launch.game_update_pending(cfg) is False


@pytest.mark.parametrize(("version", "saved", "first"), [
    (20, False, True),    # would open on the updated game
    (20, True, True),
    (21, False, True),    # would be downloaded a second time
    (21, True, False),    # has its own copy already
    (19, False, False),   # plays on its own copy either way
    (None, False, False),
])
def test_only_replays_the_update_matters_to_wait(
    cfg, monkeypatch: pytest.MonkeyPatch, version: int | None, saved: bool, first: bool
) -> None:
    monkeypatch.setattr(launch, "game_update_pending", lambda _cfg: True)
    monkeypatch.setattr(launch, "installed_game_version", lambda _cfg: 20)
    monkeypatch.setattr(replay, "read_version", lambda _path: version)
    monkeypatch.setattr(service, "replay_build_is_saved_locally", lambda _cfg, _path: saved)
    assert service.should_update_first(cfg, Path("a.rec")) is first
    monkeypatch.setattr(launch, "game_update_pending", lambda _cfg: False)
    assert service.should_update_first(cfg, Path("a.rec")) is False


def test_going_on_without_the_update_is_asked_once() -> None:
    answers = [None, "go on"]
    asked: list[str] = []
    window = SimpleNamespace(_ignore_update=False)

    def modal(title: str, _message: str, **_options: object) -> str | None:
        asked.append(title)
        return answers.pop(0)

    window._modal = modal
    stops = [panel.Panel._stop_for_update(window, "text", "Play anyway") for _ in range(4)]
    assert stops == [True, False, False, False]
    assert len(asked) == 2
