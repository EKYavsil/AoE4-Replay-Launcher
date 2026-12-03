"""AoE4 2026 Recap: a ten-page summary of one player's 2026.

A temporary feature, kept apart so it can be taken out in one go. Everything it
needs lives in this package (code, card artwork, flags) and in tests/recap. To
remove it, delete those two folders, the recap entry in
packaging/AoE4-Replay-Launcher.spec, and the lines in panel.py marked "recap".

Left in place, it still disappears on its own: the tab and the start-up notice
are shown only before ``END`` on the user's own clock, and the first start after
that removes the pages it kept in the data folder (see ``saved.forget``).
"""

from __future__ import annotations

from datetime import datetime

YEAR = 2026
# Local time. From this moment on the tab and the start-up notice are gone.
END = datetime(YEAR + 1, 1, 1)
TAB_NAME = "2026 Recap"


def is_active(now: datetime | None = None) -> bool:
    return (now or datetime.now()) < END
