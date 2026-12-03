"""Concurrency hardening: the restic password is created atomically (one winner,
never two), and the build map is written atomically (never corrupt).

Python's default thread handling only *prints* an unhandled worker exception and
lets ``join()`` return normally, so a real error (e.g. a Windows PermissionError
during concurrent writes) would slip through as a warning while the test still
"passes". These tests therefore capture every worker exception and fail on it.
"""

from __future__ import annotations

import json
import shutil
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path

from aoe4replay import buildmap, resticrepo


class _Cfg:
    def __init__(self, root: Path) -> None:
        self.project_root = root


def _run_workers(targets: list[Callable[[], None]]) -> None:
    """Run targets concurrently and fail loudly if ANY of them raised."""
    errors: list[BaseException] = []

    def guard(fn: Callable[[], None]) -> Callable[[], None]:
        def inner() -> None:
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001 - re-surfaced to the test below
                errors.append(exc)

        return inner

    threads = [threading.Thread(target=guard(fn)) for fn in targets]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors, f"worker thread(s) raised: {errors!r}"


def test_ensure_password_atomic_under_race() -> None:
    root = Path(tempfile.mkdtemp(prefix="pw_"))
    try:
        cfg = _Cfg(root)
        seen: list[str] = []
        barrier = threading.Barrier(20)

        def go() -> None:
            barrier.wait()  # maximise the race
            seen.append(resticrepo._ensure_password(cfg).read_text(encoding="ascii"))

        _run_workers([go for _ in range(20)])

        pw = (root / ".restic-password").read_text(encoding="ascii")
        assert len(pw) == 48  # exactly one secrets.token_hex(24)
        assert all(s == pw for s in seen)  # every racer agreed on the one password
        assert not list(root.glob(".restic-password.*"))  # no leftover temp files
    finally:
        shutil.rmtree(root, ignore_errors=True)


def _build(n: int) -> buildmap.Build:
    return buildmap.Build(
        name=f"b{n}", build_id=f"b{n}", valid_from=None, valid_to=None, depots=()
    )


def test_save_build_map_is_atomic_and_clean() -> None:
    root = Path(tempfile.mkdtemp(prefix="map_"))
    try:
        path = root / "aoe4-build-map.json"
        buildmap.save_build_map([_build(1)], path)
        assert json.loads(path.read_text(encoding="utf-8"))[0]["buildId"] == "b1"
        assert not list(root.glob("*.tmp"))  # temp consumed by os.replace
    finally:
        shutil.rmtree(root, ignore_errors=True)


def test_save_build_map_never_corrupt_under_concurrent_writers() -> None:
    root = Path(tempfile.mkdtemp(prefix="map_"))
    try:
        path = root / "aoe4-build-map.json"

        def go(n: int) -> None:
            for _ in range(30):
                buildmap.save_build_map([_build(n)], path)

        _run_workers([lambda n=i: go(n) for i in range(5)])

        json.loads(path.read_text(encoding="utf-8"))  # always valid JSON (atomic write)
        assert not list(root.glob("*.tmp"))
    finally:
        shutil.rmtree(root, ignore_errors=True)
