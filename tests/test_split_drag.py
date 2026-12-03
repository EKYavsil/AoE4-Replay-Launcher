"""Dragging the divider moves only a preview line; the panes follow once."""

from __future__ import annotations

from types import SimpleNamespace

from aoe4replay import panel


def _fake(height: int = 900):
    shown: list[int] = []
    layouts: list[int] = []
    fake = SimpleNamespace(
        reference_canvas=SimpleNamespace(
            winfo_width=lambda: 1200, winfo_height=lambda: height, configure=lambda **_k: None
        ),
        _grip_target_y=600, _split_min_main_height=380, _split_min_download_height=150,
        _over_split_grip=lambda _x, _y: True,
    )
    fake.timers = []
    fake.after = lambda ms, fn: fake.timers.append((ms, fn)) or f"job{len(fake.timers)}"
    fake.after_cancel = lambda job: fake.timers.__setitem__(
        int(job[3:]) - 1, (None, None))
    fake._show_split_ghost = lambda y: shown.append(y)
    fake._hide_split_ghost = lambda: shown.append(-1)
    fake._layout_reference_canvas = lambda *a: layouts.append(fake._grip_target_y)
    fake._cancel_split_settle = lambda: panel.Panel._cancel_split_settle(fake)
    fake._settle_split_preview = lambda: panel.Panel._settle_split_preview(fake)
    return fake, shown, layouts


def _drag(fake, ys):
    panel.Panel._on_splitter_press(fake, SimpleNamespace(x=600, y=600))
    for y in ys:
        panel.Panel._drag_split_grip(fake, SimpleNamespace(x=600, y=y))
    panel.Panel._on_splitter_release(fake, SimpleNamespace())


def test_the_panes_move_once_on_release_not_on_every_mouse_move() -> None:
    fake, shown, layouts = _fake()
    _drag(fake, range(600, 499, -5))
    assert layouts == [500]                 # one re-layout, at the end
    assert shown[0] == 600 and shown[-2] == 500 and shown[-1] == -1  # line hidden after
    assert round(fake._split_ratio, 4) == round(500 / 900, 4)


def test_the_preview_stops_at_the_minimum_pane_sizes() -> None:
    fake, shown, layouts = _fake(height=900)
    _drag(fake, [100])                       # far above: the top pane keeps 380
    assert layouts == [380]
    fake, shown, layouts = _fake(height=900)
    _drag(fake, [890])                       # far below: the bottom pane keeps 150
    assert layouts == [750]


def test_a_click_off_the_grip_starts_no_drag() -> None:
    fake, shown, layouts = _fake()
    fake._over_split_grip = lambda _x, _y: False
    _drag(fake, [500])
    assert shown == [] and layouts == []


def test_the_panes_follow_when_the_mouse_rests_mid_drag() -> None:
    fake, shown, layouts = _fake()
    panel.Panel._on_splitter_press(fake, SimpleNamespace(x=600, y=600))
    for y in (590, 580, 570):
        panel.Panel._drag_split_grip(fake, SimpleNamespace(x=600, y=y))
    live = [(ms, fn) for ms, fn in fake.timers if fn is not None]
    assert len(live) == 1 and live[0][0] == panel.SPLIT_SETTLE_MS  # one wait, restarted
    assert layouts == []                    # nothing yet: the mouse kept moving
    live[0][1]()                            # it rested: the wait runs out
    assert layouts == [570]                 # the panes followed, still dragging
    panel.Panel._drag_split_grip(fake, SimpleNamespace(x=600, y=550))
    panel.Panel._on_splitter_release(fake, SimpleNamespace())
    assert layouts == [570, 550]            # and once more where it was let go
    assert all(fn is None for _ms, fn in fake.timers[-1:])  # the last wait cancelled


def test_a_wait_that_runs_out_after_release_does_nothing() -> None:
    fake, shown, layouts = _fake()
    panel.Panel._on_splitter_press(fake, SimpleNamespace(x=600, y=600))
    panel.Panel._drag_split_grip(fake, SimpleNamespace(x=600, y=520))
    pending = fake.timers[-1][1]
    panel.Panel._on_splitter_release(fake, SimpleNamespace())
    pending()                               # fired anyway (cancel raced)
    assert layouts == [520]
