"""Paused matches: finding the pauses in a replay, and telling the viewer
right before the game starts (never touching the replay itself)."""

from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import replaychat, service


def _chunk(kind: bytes, cid: bytes, body: bytes) -> bytes:
    return kind + cid + struct.pack("<III", 1, len(body), 0) + body


def _replay(ticks: list[tuple[int, int]]) -> bytes:
    """``ticks``: (simulation id, checksum) per tick record, 8 records a second."""
    lead = b"\x00\x00\x0f\x30AOE4_RE\x00" + b"\x00" * 64
    chunky = b"Relic Chunky\r\n\x1a\x00" + struct.pack("<II", 4, 1)
    info = _chunk(b"FOLD", b"INFO", _chunk(b"DATA", b"PLAS", b"\x00" * 12))
    records = b""
    for sim, checksum in ticks:
        body = b"\x20" + struct.pack("<III", sim, checksum, 0)
        records += struct.pack("<II", 0, len(body)) + body
    return lead + chunky + info + records


def _play(start: int, stop: int) -> list[tuple[int, int]]:
    return [(i, 0xABC) for i in range(start, stop)]


def _paused(sim: int, seconds: float) -> list[tuple[int, int]]:
    return [(sim, 0)] * int(seconds * 8)


def test_a_pause_is_found_with_its_match_time_and_real_length() -> None:
    data = _replay(_play(1, 81) + _paused(80, 30) + _play(81, 200))
    (pause,) = replaychat.find_pauses(data)
    assert pause.at == 10.0 and pause.clock == "00:10"
    assert pause.seconds == pytest.approx(30, abs=0.2)


def test_short_pauses_and_a_pause_at_the_very_end_are_left_out() -> None:
    data = _replay(
        _play(1, 81) + _paused(80, 5) + _play(81, 161) + _paused(160, 25)
        + _play(161, 241) + _paused(240, 60)  # still paused when the replay ends
    )
    assert [p.clock for p in replaychat.find_pauses(data)] == ["00:20"]


def test_no_pause_means_nothing_to_say() -> None:
    assert replaychat.find_pauses(_replay(_play(1, 500))) == []


def test_read_pauses_reports_a_missing_file_as_a_chat_error(tmp_path: Path) -> None:
    with pytest.raises(replaychat.ReplayChatError):
        replaychat.read_pauses(tmp_path / "gone.rec")


# ---- the notice text ----------------------------------------------------------------

def test_the_notice_lists_each_pause_in_plain_words() -> None:
    from aoe4replay import panel

    text = panel.Panel._pause_notice_text([
        replaychat.Pause(69.25, 62.6), replaychat.Pause(1091.75, 30.6),
        replaychat.Pause(3600, 120),
    ])
    assert text == (
        "This match was paused, so the replay may look frozen at the times below. "
        "Just wait.\n\n"
        "•  01:09, for 1 min 3 s\n•  18:11, for 31 s\n•  1:00:00, for 2 min"
    )
    one = panel.Panel._pause_notice_text([replaychat.Pause(1091.75, 30.6)])
    assert one.startswith(
        "This match was paused, so the replay may look frozen at the time below."
    )


# ---- asking right before the launch --------------------------------------------------

def _notice_fake(monkeypatch, pauses, choice):
    from aoe4replay import panel

    asked: list = []
    monkeypatch.setattr(panel.replaychat, "read_pauses", lambda _p: pauses)
    fake = SimpleNamespace(
        _pause_notice_hidden=False,
        after=lambda _ms, fn: fn(),
        _modal=lambda title, text, buttons: asked.append((title, buttons)) or choice,
        _pause_notice_text=panel.Panel._pause_notice_text,
    )
    return panel, fake, asked


def test_a_paused_match_is_announced_and_ok_starts_it(monkeypatch) -> None:
    panel, fake, asked = _notice_fake(monkeypatch, [replaychat.Pause(10, 30)], "ok")
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))  # returns: launch goes on
    ((title, buttons),) = asked
    assert title == "Paused match"
    assert [label for label, _ in buttons] == ["Don't show again", "OK"]
    assert fake._pause_notice_hidden is False


def test_dont_show_again_holds_for_the_rest_of_the_run(monkeypatch) -> None:
    panel, fake, asked = _notice_fake(monkeypatch, [replaychat.Pause(10, 30)], "hide")
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))
    assert len(asked) == 1 and fake._pause_notice_hidden is True
    # A new launcher starts with the notice on again.
    import inspect

    init = inspect.getsource(panel.Panel.__init__)
    assert "self._pause_notice_hidden = False" in init


def test_no_pause_or_an_unreadable_replay_asks_nothing(monkeypatch) -> None:
    panel, fake, asked = _notice_fake(monkeypatch, [], "ok")
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))

    def broken(_p):
        raise replaychat.ReplayChatError("bad")

    monkeypatch.setattr(panel.replaychat, "read_pauses", broken)
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))
    assert asked == []


def test_closing_the_notice_or_an_error_in_it_still_starts_the_replay(monkeypatch) -> None:
    panel, fake, _asked = _notice_fake(monkeypatch, [replaychat.Pause(10, 30)], None)
    panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))  # closed: no hang

    def boom(*_a, **_k):
        raise RuntimeError("window failed")

    fake._modal = boom
    with pytest.raises(RuntimeError):  # surfaces on the UI side...
        panel.Panel._pause_notice_before_launch(fake, Path("r.rec"))
    # ...but the worker is never left waiting: the answer is set in a finally.


# ---- the hook in the playback flow ------------------------------------------------------

def _fast_path(monkeypatch, tmp_path: Path, order: list[str]) -> None:
    monkeypatch.setattr(service.launch, "is_game_running", lambda: False)
    monkeypatch.setattr(service.launch, "ensure_steam_running", lambda _c: None)
    monkeypatch.setattr(service.replay, "read_timestamp_optional", lambda _p: None)
    monkeypatch.setattr(service.replaymods, "required_mods", lambda _p: [])
    monkeypatch.setattr(service, "_is_current_build", lambda _c, _p: True)
    monkeypatch.setattr(
        service.replay, "copy_to_playback",
        lambda *_a, **_k: order.append("copy") or service.replay.PlaybackReplay(
            "p.rec", tmp_path / "p.rec", False),
    )
    monkeypatch.setattr(service.launch, "launch_replay_via_steam",
                        lambda *_a, **_k: order.append("launch"))


def test_the_notice_comes_after_everything_is_ready_and_before_the_game(
    monkeypatch, tmp_path: Path
) -> None:
    order: list[str] = []
    _fast_path(monkeypatch, tmp_path, order)
    service.watch_replay(SimpleNamespace(playback_dir=tmp_path), tmp_path / "r.rec",
                         before_launch=lambda: order.append("notice"))
    assert order == ["copy", "notice", "launch"]


def test_the_reconstructed_build_path_also_asks_before_launching(
    monkeypatch, tmp_path: Path
) -> None:
    order: list[str] = []
    _fast_path(monkeypatch, tmp_path, order)
    monkeypatch.setattr(service, "_is_current_build", lambda _c, _p: False)
    build = SimpleNamespace(name="b", build_id="1", path_id="1", replay_version_override=None)
    monkeypatch.setattr(service, "_build_for_replay", lambda *_a: build)
    monkeypatch.setattr(service.replay, "read_version", lambda _p: 1)
    monkeypatch.setattr(service, "_work_dir", lambda _c: tmp_path)
    monkeypatch.setattr(service.depot, "fetch_manifest", lambda *_a, **_k: tmp_path / "m")
    monkeypatch.setattr(service.manifest, "parse_manifest", lambda _p: ["record"])
    monkeypatch.setattr(service.buildcache, "build_dir", lambda _c, _b: tmp_path / "build")
    monkeypatch.setattr(service, "_build_is_ready", lambda *_a: True)
    monkeypatch.setattr(service, "_runasdate_when", lambda *_a: None)
    monkeypatch.setattr(service.launch, "launch_replay",
                        lambda *_a, **_k: order.append("launch"))
    service.watch_replay(SimpleNamespace(playback_dir=tmp_path), tmp_path / "r.rec",
                         before_launch=lambda: order.append("notice"))
    assert order == ["copy", "notice", "launch"]
