"""A replay that can't be read right now must not break the downloaded list.

The list sorts by each replay's recorded time and reads its match id while
refreshing, which also runs while the window is being built. A truncated or
corrupt gzip, or a file another program holds open, must not raise there.
"""

from __future__ import annotations

import gzip
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from aoe4replay import panel, replay


def _gz(payload: bytes) -> bytes:
    return gzip.compress(payload)


def _truncated(path: Path) -> Path:
    data = _gz(os.urandom(200_000))
    path.write_bytes(data[: len(data) // 2])  # cut mid-stream -> EOFError
    return path


def _corrupt(path: Path) -> Path:
    data = bytearray(_gz(b"AOE4_RE" + b"\x00" * 50_000 + os.urandom(50_000)))
    for i in range(20, 400):
        data[i] ^= 0xFF  # mangled deflate data -> zlib.error
    path.write_bytes(bytes(data))
    return path


def _bad_header(path: Path) -> Path:
    path.write_bytes(b"\x1f\x8b" + b"not really gzip at all")  # -> BadGzipFile (OSError)
    return path


BREAKERS = [_truncated, _corrupt, _bad_header]


@pytest.mark.parametrize("make", BREAKERS)
def test_match_id_of_an_unreadable_replay_is_none(tmp_path, make) -> None:
    assert replay.read_match_id(make(tmp_path / "x.rec")) is None


@pytest.mark.parametrize("make", BREAKERS)
def test_an_unreadable_replay_sorts_by_file_time(tmp_path, make) -> None:
    path = make(tmp_path / "x.rec")
    owner = SimpleNamespace(_stamp_cache={})
    key = panel.Panel._replay_order_key(owner, path)
    assert key == datetime.fromtimestamp(path.stat().st_mtime)
    assert owner._stamp_cache == {}  # a guess, not remembered


def test_a_file_that_cant_be_opened_sorts_by_file_time(tmp_path, monkeypatch) -> None:
    path = tmp_path / "locked.rec"
    path.write_bytes(b"whatever")

    def locked(_path):
        raise PermissionError(13, "The process cannot access the file")

    monkeypatch.setattr(replay, "_read_replay_bytes", locked)
    owner = SimpleNamespace(_stamp_cache={})
    key = panel.Panel._replay_order_key(owner, path)
    assert key == datetime.fromtimestamp(path.stat().st_mtime)
    assert owner._stamp_cache == {}


def test_a_readable_replay_without_a_timestamp_is_unchanged(tmp_path) -> None:
    # A readable file without a timestamp falls back to the file time, and that is cached.
    path = tmp_path / "plain.rec"
    path.write_bytes(b"no signature here")
    owner = SimpleNamespace(_stamp_cache={})
    key = panel.Panel._replay_order_key(owner, path)
    assert key == datetime.fromtimestamp(path.stat().st_mtime)
    assert len(owner._stamp_cache) == 1


def test_sorting_a_folder_with_a_broken_replay_does_not_fail(tmp_path) -> None:
    good = tmp_path / "good.rec"
    good.write_bytes(b"no signature here")
    _truncated(tmp_path / "bad1.rec")
    _corrupt(tmp_path / "bad2.rec")
    owner = SimpleNamespace(_stamp_cache={})
    ordered = sorted(
        tmp_path.glob("*.rec"),
        key=lambda p: panel.Panel._replay_order_key(owner, p),
        reverse=True,
    )
    assert len(ordered) == 3
