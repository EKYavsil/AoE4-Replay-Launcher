"""Replay timestamps are written in the recorder's OS locale; make sure the
formats we have seen in the wild keep parsing."""

from __future__ import annotations

from datetime import datetime

import pytest

from aoe4replay import replay

CASES = [
    ("06.12.2023 08:27", datetime(2023, 12, 6, 8, 27)),
    ("2023-12-06 08:27", datetime(2023, 12, 6, 8, 27)),
    ("12/06/2023 8:27 AM", datetime(2023, 12, 6, 8, 27)),
    ("2026. 03. 07. 23:35", datetime(2026, 3, 7, 23, 35)),  # year-first dotted locale
    ("2026. 3. 7. 23:35", datetime(2026, 3, 7, 23, 35)),  # unpadded variant
]


@pytest.mark.parametrize(("text", "expected"), CASES)
def test_parse_timestamp_text(text: str, expected: datetime) -> None:
    assert replay.parse_timestamp_text(text) == expected


def test_unparseable_timestamp_raises() -> None:
    with pytest.raises(ValueError, match="Could not parse"):
        replay.parse_timestamp_text("not a timestamp")
