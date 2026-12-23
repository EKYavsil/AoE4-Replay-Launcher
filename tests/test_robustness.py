"""Executable selection and corruption-tolerant caches."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

import pytest

from aoe4replay import aoe4world, launch, replaymods
from aoe4replay.contentindex import ContentIndex
from aoe4replay.hashcache import HashCache


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="robust_test_"))


def test_find_executable_prefers_game_and_ignores_editor_or_telemetry() -> None:
    d = _tmp()
    try:
        (d / "EssenceEditor.exe").write_bytes(b"")
        (d / "AgeTelemetry.exe").write_bytes(b"")
        (d / "sub").mkdir()
        (d / "sub" / "RelicCardinal.exe").write_bytes(b"")
        assert launch.find_executable(d).name == "RelicCardinal.exe"
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_find_executable_raises_when_only_editor_or_telemetry() -> None:
    d = _tmp()
    try:
        (d / "EssenceEditor.exe").write_bytes(b"")
        (d / "AgeTelemetry.exe").write_bytes(b"")  # would have matched the old loose fallback
        with pytest.raises(FileNotFoundError):
            launch.find_executable(d)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_hashcache_tolerates_corrupt_lines_and_round_trips() -> None:
    d = _tmp()
    try:
        cache = d / "hash.tsv"
        cache.write_text("good\t10\t20\tabc\nhalf-written-line\nbad\tNOTINT\t20\tdef\n")
        hc = HashCache(cache)
        hc.load()  # must not raise on the corrupt lines
        assert hc._entries == {"good": (10, 20, "abc")}
        hc.save()  # atomic write
        reloaded = HashCache(cache)
        reloaded.load()
        assert reloaded._entries == {"good": (10, 20, "abc")}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_get_json_strict_raises_on_failure_but_soft_returns_none(monkeypatch) -> None:
    def boom(*_a, **_k):
        raise OSError("network down")

    monkeypatch.setattr(aoe4world.nethttp, "get", boom)
    # soft (build resolution) swallows it; strict (GUI) surfaces it as an error
    assert aoe4world._get_json("http://x", retries=1) is None
    with pytest.raises(aoe4world.Aoe4WorldError):
        aoe4world._get_json("http://x", retries=1, strict=True)


def test_get_json_404_is_not_found_not_a_failure(monkeypatch) -> None:
    monkeypatch.setattr(aoe4world.nethttp, "get", lambda *_a, **_k: (404, b""))
    # a clean 404 is a real (empty) answer, so it's None even in strict mode
    assert aoe4world._get_json("http://x", retries=1, strict=True) is None


def test_get_json_429_is_reported_as_the_rate_limit_message(monkeypatch) -> None:
    monkeypatch.setattr(aoe4world.nethttp, "get", lambda *_a, **_k: (429, b""))
    with pytest.raises(aoe4world.Aoe4WorldError) as exc:
        aoe4world._get_json("http://x", retries=1, strict=True)
    assert "429" in str(exc.value)  # the clear "not the launcher" rate-limit text


def test_get_json_parses_a_200_body(monkeypatch) -> None:
    monkeypatch.setattr(aoe4world.nethttp, "get", lambda *_a, **_k: (200, b'{"ok": true}'))
    assert aoe4world._get_json("http://x", retries=1, strict=True) == {"ok": True}


def test_contentindex_tolerates_corrupt_lines() -> None:
    d = _tmp()
    try:
        idx_path = d / "index.tsv"
        idx_path.write_text("123\tsha1\tsnap\t/p\ngarbage\nNOTINT\tsha2\tsnap2\t/q\n")
        idx = ContentIndex(idx_path)
        idx.load()  # must not raise
        assert idx.lookup(123, "sha1") is not None
        assert len(idx) == 1
    finally:
        shutil.rmtree(d, ignore_errors=True)


# --- temporary mods handling ---------------------------------------------------
#
# Disabling the user's mods for a vanilla replay has to put them back exactly as
# they were. The game recreates the mods folder while it runs — and re-downloads
# the subscriptions it finds missing — so "the folder came back with files in it"
# used to be read as "the user installed something", parking a full duplicate of
# their mods beside the live folder on most launches and never cleaning it up.


@pytest.fixture(autouse=True)
def _no_game(monkeypatch):
    monkeypatch.setattr(launch, "is_game_running", lambda: False)


class _ModsCfg:
    """Stand-in for Config: the mods helpers only read ``mods_dir``."""

    def __init__(self, mods_dir: Path) -> None:
        self.mods_dir = mods_dir


_MOD_A = "1c7c6438b3dd4526a6451a6d2d1fc78c"
_MOD_B = "1d3145e8f1b2427f8bb0067851fcf0f1"


def _sga(path: Path, guid: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"_ARCHIVE" + b"\x00" * 4 + guid.encode("utf-16-le") + b"\x00" * 8)


def _skeleton(mods: Path) -> None:
    """What the game leaves behind: the folder tree plus bookkeeping, no archives."""
    (mods / "extension").mkdir(parents=True, exist_ok=True)
    (mods / "replacement").mkdir(parents=True, exist_ok=True)
    (mods / "mods_meta_data.lua").write_text("items = {}\n", encoding="utf-8")


def test_restore_discards_a_recreated_folder_that_only_duplicates_the_backup() -> None:
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        archive = cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga"
        _sga(archive, _MOD_A)
        state = launch.disable_user_mods(cfg)
        assert state is not None and not cfg.mods_dir.exists()

        # The game comes back and re-downloads the same subscription, byte for byte.
        _skeleton(cfg.mods_dir)
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga", _MOD_A)

        launch.restore_user_mods(state)

        assert archive.is_file()
        assert list(d.glob("mods.replay-conflict-*")) == []
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_restore_keeps_a_mod_subscribed_to_while_the_replay_ran() -> None:
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga", _MOD_A)
        state = launch.disable_user_mods(cfg)

        _skeleton(cfg.mods_dir)
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "516923" / "b.sga", _MOD_B)

        launch.restore_user_mods(state)

        guids = {m.guid for m in replaymods.mods_in(cfg.mods_dir)}
        assert guids == {_MOD_A, _MOD_B}  # merged, not orphaned
        assert list(d.glob("mods.replay-conflict-*")) == []
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_restore_drops_the_bare_skeleton() -> None:
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga", _MOD_A)
        state = launch.disable_user_mods(cfg)
        _skeleton(cfg.mods_dir)

        launch.restore_user_mods(state)

        assert {m.guid for m in replaymods.mods_in(cfg.mods_dir)} == {_MOD_A}
        assert not (cfg.mods_dir / "mods_meta_data.lua").exists()
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_recover_prunes_only_duplicate_conflict_folders() -> None:
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        rel = Path("extension") / "subscriptions" / "397717" / "a.sga"
        _sga(cfg.mods_dir / rel, _MOD_A)
        # A proven duplicate of the live folder.
        _sga(d / "mods.replay-conflict-20260101000000" / rel, _MOD_A)
        # Holds a mod the user no longer has — must survive untouched.
        unique = d / "mods.replay-conflict-20260102000000"
        _sga(unique / "extension" / "subscriptions" / "516923" / "b.sga", _MOD_B)
        # Nothing in it at all.
        (d / "mods.replay-conflict-20260103000000").mkdir()

        launch.recover_user_mods(cfg)

        assert not (d / "mods.replay-conflict-20260101000000").exists()
        assert not (d / "mods.replay-conflict-20260103000000").exists()
        assert {m.guid for m in replaymods.mods_in(unique)} == {_MOD_B}
        assert {m.guid for m in replaymods.mods_in(cfg.mods_dir)} == {_MOD_A}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_recover_restores_a_backup_when_the_live_folder_holds_no_real_mod() -> None:
    # A force-closed session leaves the mods disabled; the game then recreates the
    # folder with bookkeeping files, which used to block recovery forever.
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga", _MOD_A)
        launch.disable_user_mods(cfg)  # state dropped: the process "died" here
        _skeleton(cfg.mods_dir)

        launch.recover_user_mods(cfg)

        assert {m.guid for m in replaymods.mods_in(cfg.mods_dir)} == {_MOD_A}
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_recover_leaves_real_mods_in_place() -> None:
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "397717" / "a.sga", _MOD_A)
        launch.disable_user_mods(cfg)
        # The user re-subscribed to something else in the meantime.
        _sga(cfg.mods_dir / "extension" / "subscriptions" / "516923" / "b.sga", _MOD_B)

        launch.recover_user_mods(cfg)

        # The live folder wins; the backup is left for manual review, not merged.
        assert {m.guid for m in replaymods.mods_in(cfg.mods_dir)} == {_MOD_B}
        assert list((d / ".aoe4-disabled-mods").iterdir())
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_recover_keeps_a_conflict_folder_whose_archive_differs_in_content() -> None:
    # An archive's 64-hex filename is NOT a hash of its bytes, so a matching name
    # is not proof of a duplicate. Deleting on the strength of the path alone could
    # throw away a different build of the same subscription.
    d = _tmp()
    try:
        cfg = _ModsCfg(d / "mods")
        rel = Path("extension") / "subscriptions" / "397717" / "a.sga"
        _sga(cfg.mods_dir / rel, _MOD_A)
        same_path_other_bytes = d / "mods.replay-conflict-20260104000000"
        _sga(same_path_other_bytes / rel, _MOD_A)
        # Same subscription, same filename, same guid — different contents.
        with (same_path_other_bytes / rel).open("ab") as handle:
            handle.write(b"an older build of this mod")

        launch.recover_user_mods(cfg)

        assert same_path_other_bytes.is_dir()
        assert (same_path_other_bytes / rel).is_file()
    finally:
        shutil.rmtree(d, ignore_errors=True)
