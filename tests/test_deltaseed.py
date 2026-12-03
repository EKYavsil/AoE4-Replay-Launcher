"""Chunk-delta seeding: the depot.config wire format, traversal guards, the
read-only live seed, and the size/SHA-1 verification gate before storage."""

from __future__ import annotations

import hashlib
import shutil
import tempfile
import zlib
from pathlib import Path

import pytest

from aoe4replay import deltaseed
from aoe4replay.manifest import ManifestRecord


def _tmp() -> Path:
    return Path(tempfile.mkdtemp(prefix="deltaseed_test_"))


def test_depot_config_matches_real_depotdownloader_bytes() -> None:
    # A real DepotDownloader manifest-only depot.config inflates to exactly this
    # (depot 1466861, manifest INVALID_MANIFEST_ID = 0xFFFFFFFFFFFFFFFF).
    real = bytes.fromhex("0a0f08edc35910ffffffffffffffffff01")
    blob = deltaseed.depot_config_bytes(1466861, 0xFFFFFFFFFFFFFFFF)
    assert zlib.decompress(blob, -zlib.MAX_WBITS) == real


def test_depot_config_round_trips_real_manifest() -> None:
    blob = deltaseed.depot_config_bytes(1466861, 5901486414819026351)
    body = zlib.decompress(blob, -zlib.MAX_WBITS)

    def varint(b, i):
        shift = result = 0
        while True:
            x = b[i]
            i += 1
            result |= (x & 0x7F) << shift
            shift += 7
            if not x & 0x80:
                return result, i

    tag, i = varint(body, 0)
    assert tag == 0x0A  # field 1, length-delimited
    length, i = varint(body, i)
    entry = body[i : i + length]
    j = 0
    _, j = varint(entry, j)
    depot, j = varint(entry, j)
    _, j = varint(entry, j)
    manifest, j = varint(entry, j)
    assert depot == 1466861
    assert manifest == 5901486414819026351


def test_unsafe_relpaths_are_rejected() -> None:
    assert deltaseed._is_safe_relpath("a/b/c.sga")
    assert deltaseed._is_safe_relpath("data\\sub\\file.sga")
    assert not deltaseed._is_safe_relpath("../escape")
    assert not deltaseed._is_safe_relpath("a/../../escape")
    assert not deltaseed._is_safe_relpath("C:/abs")
    assert not deltaseed._is_safe_relpath("C:abs")  # Windows drive-relative
    assert not deltaseed._is_safe_relpath("/abs")  # Windows root-relative


def test_prepare_seed_copies_live_files_without_touching_them() -> None:
    live, target = _tmp(), _tmp()
    try:
        (live / "data").mkdir()
        src = live / "data" / "big.sga"
        src.write_bytes(b"live-bytes")
        manifest_bin = live / "1466861_999.manifest"
        manifest_bin.write_bytes(b"binary-manifest")
        Path(f"{manifest_bin}.sha").write_bytes(b"sha")

        seeded = deltaseed.prepare_seed(
            live, 1466861, 999, manifest_bin, ["data/big.sga", "data/new.sga"], target
        )

        assert seeded == 1  # only the existing live file is seeded
        dst = target / "data" / "big.sga"
        assert dst.read_bytes() == b"live-bytes"
        # a normal copy, not a hardlink -> editing the copy can't reach the live file
        dst.write_bytes(b"depotdownloader-rewrote-this")
        assert src.read_bytes() == b"live-bytes"
        # the previous-install metadata is in place
        cfg = target / ".DepotDownloader"
        assert (cfg / "1466861_999.manifest").read_bytes() == b"binary-manifest"
        assert (cfg / "1466861_999.manifest.sha").read_bytes() == b"sha"
        assert (cfg / "depot.config").read_bytes() == deltaseed.depot_config_bytes(1466861, 999)
    finally:
        shutil.rmtree(live, ignore_errors=True)
        shutil.rmtree(target, ignore_errors=True)


def _record(path: str, data: bytes) -> ManifestRecord:
    return ManifestRecord(path=path, size=len(data), chunks=1, sha1=hashlib.sha1(data).hexdigest())  # noqa: S324


def test_verify_passes_on_match_and_raises_on_corruption() -> None:
    target = _tmp()
    try:
        good = b"correct-content"
        (target / "f.sga").write_bytes(good)
        records = [_record("f.sga", good)]
        deltaseed.verify_downloads(records, ["f.sga"], target)  # no raise

        (target / "f.sga").write_bytes(b"corrupted")  # wrong bytes / size
        with pytest.raises(RuntimeError, match="mismatch"):
            deltaseed.verify_downloads(records, ["f.sga"], target)
    finally:
        shutil.rmtree(target, ignore_errors=True)


def test_verify_raises_on_missing_file() -> None:
    target = _tmp()
    try:
        with pytest.raises(RuntimeError, match="missing"):
            deltaseed.verify_downloads([_record("gone.sga", b"x")], ["gone.sga"], target)
    finally:
        shutil.rmtree(target, ignore_errors=True)


def test_cleanup_removes_depotdownloader_artifacts() -> None:
    target = _tmp()
    try:
        (target / ".DepotDownloader").mkdir()
        (target / ".DepotDownloader" / "depot.config").write_bytes(b"x")
        (target / "_filelist.txt").write_text("a")
        (target / "real.sga").write_bytes(b"keep")
        deltaseed.cleanup(target)
        assert not (target / ".DepotDownloader").exists()
        assert not (target / "_filelist.txt").exists()
        assert (target / "real.sga").exists()  # real game files survive
    finally:
        shutil.rmtree(target, ignore_errors=True)
