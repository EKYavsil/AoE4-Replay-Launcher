"""Manifest parsing drops unsafe paths so no later filesystem join can escape
the build directory."""

from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from aoe4replay import manifest


def _line(name: str) -> str:
    # Size  Chunks  SHA1(40 hex)  Flags(hex)  Name
    return f"100 1 {'a' * 40} 0 {name}"


def test_parse_manifest_drops_unsafe_paths() -> None:
    d = Path(tempfile.mkdtemp(prefix="manifest_"))
    try:
        path = d / "manifest_1_2.txt"
        path.write_text(
            "\n".join(
                [
                    _line("good/file.sga"),
                    _line("../escape.txt"),
                    _line("/abs.txt"),
                    _line("sub/../../esc.txt"),
                    _line("C:/windows/system32/x.dll"),
                ]
            ),
            encoding="utf-8",
        )
        records = manifest.parse_manifest(path)
        assert {r.path for r in records} == {"good/file.sga"}  # only the safe one survives
    finally:
        shutil.rmtree(d, ignore_errors=True)
