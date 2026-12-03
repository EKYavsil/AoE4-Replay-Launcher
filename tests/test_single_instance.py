"""Single-instance lock: a second panel launch is refused while the first holds
the named mutex (which the OS frees automatically on process exit)."""

from __future__ import annotations

import os
import uuid

import pytest


@pytest.mark.skipif(os.name != "nt", reason="uses a Windows named mutex")
def test_second_instance_is_refused() -> None:
    from aoe4replay import panel

    name = "aoe4_test_" + uuid.uuid4().hex
    assert panel._acquire_single_instance(name) is True   # first holds the lock
    assert panel._acquire_single_instance(name) is False  # second is refused
