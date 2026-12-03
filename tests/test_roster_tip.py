"""The roster tip lives inside the launcher window, and no capture of the
window may freeze it into a picture."""

from __future__ import annotations

from types import SimpleNamespace

from aoe4replay import panel


def test_there_is_no_separate_always_on_top_tip_window_any_more() -> None:
    import inspect

    source = inspect.getsource(panel.Panel)
    assert "_roster_tip_watchdog" not in source and "_roster_tip_deadline" not in source
    assert "-topmost" not in inspect.getsource(panel.Panel._roster_tip_panel)


def test_a_resize_snapshot_takes_the_tip_down_before_grabbing() -> None:
    calls: list[str] = []
    fake = SimpleNamespace(
        _resize_snapshot_active=False, reference_canvas=object(),
        _roster_tip_shown=True, _resize_snapshot_finish_job=None,
        _hide_roster_tip=lambda: calls.append("hide"),
        _repaint_now=lambda: calls.append("repaint"),
        winfo_rootx=lambda: 0, winfo_rooty=lambda: 0,
        winfo_width=lambda: calls.append("measure") or 1, winfo_height=lambda: 1,
    )
    panel.Panel._begin_resize_snapshot(fake)
    assert calls[:3] == ["hide", "repaint", "measure"]  # gone and painted before any grab


def _capture_fake(monkeypatch, *, shown: bool, show_during_grab: bool = False):
    scheduled: list[int] = []
    fake = SimpleNamespace(
        _stable_snapshot_job="job", _stable_snapshot_busy=False,
        _resize_snapshot_active=False, _roster_tip_shown=shown, _roster_tip_shows=3,
        _stable_snapshot_source=None, _stable_snapshot_size=None, _stable_snapshot_photo=None,
        reference_canvas=None,
        _schedule_stable_snapshot=lambda delay: scheduled.append(delay),
        _native_window_handle=lambda: 0,
        winfo_rootx=lambda: 0, winfo_rooty=lambda: 0,
        winfo_width=lambda: 4, winfo_height=lambda: 3,
        after=lambda _ms, fn: fn(),
    )

    class _Image:
        size = (4, 3)

        def convert(self, _mode):
            return self

    def grab(**_kw):
        if show_during_grab:  # a tip opened while the grab was running
            fake._roster_tip_shows += 1
            fake._roster_tip_shown = True
        return _Image()

    monkeypatch.setattr(panel.os, "name", "posix")  # take the plain bbox path
    monkeypatch.setattr(panel.ImageGrab, "grab", grab)
    monkeypatch.setattr(panel.ImageTk, "PhotoImage", lambda *a, **k: "photo")
    monkeypatch.setattr(panel.threading, "Thread",
                        lambda target, daemon: SimpleNamespace(start=target))
    return fake, scheduled


def test_no_stable_snapshot_is_taken_while_a_tip_is_up(monkeypatch) -> None:
    fake, scheduled = _capture_fake(monkeypatch, shown=True)
    panel.Panel._capture_stable_snapshot(fake)
    assert scheduled == [400] and fake._stable_snapshot_source is None  # tried later


def test_a_snapshot_taken_while_a_tip_opened_is_thrown_away(monkeypatch) -> None:
    fake, _ = _capture_fake(monkeypatch, shown=False, show_during_grab=True)
    panel.Panel._capture_stable_snapshot(fake)
    assert fake._stable_snapshot_source is None


def test_a_clean_snapshot_is_kept(monkeypatch) -> None:
    fake, _ = _capture_fake(monkeypatch, shown=False)
    panel.Panel._capture_stable_snapshot(fake)
    assert fake._stable_snapshot_source is not None and fake._stable_snapshot_photo == "photo"


def _pointer_fake(under, pointer=(150, 75), bounds=(100, 60, 220, 90)):
    canvas = type("C", (), {"winfo_exists": lambda s: True, "winfo_rootx": lambda s: 0,
                            "winfo_rooty": lambda s: 0, "__str__": lambda s: ".c"})()
    target = canvas if under == "canvas" else under
    return SimpleNamespace(
        winfo_pointerxy=lambda: pointer, winfo_containing=lambda x, y: target,
        _roster_tip_canvas_source=(canvas, bounds), _roster_tip_src=None,
    )


def test_the_pointer_counts_only_over_the_name_in_this_window() -> None:
    assert panel.Panel._pointer_over_src(_pointer_fake("canvas")) is True
    assert panel.Panel._pointer_over_src(_pointer_fake(None)) is False  # another app on top
    assert panel.Panel._pointer_over_src(_pointer_fake("canvas", pointer=(400, 75))) is False
    other = type("W", (), {"__str__": lambda s: ".elsewhere"})()
    assert panel.Panel._pointer_over_src(_pointer_fake(other)) is False  # our tip, a button…


def test_the_check_stops_with_the_tip() -> None:
    later: list = []
    fake = SimpleNamespace(_roster_tip_shown=False, _roster_tip_check_job="j",
                           after=lambda ms, fn: later.append(fn))
    panel.Panel._check_roster_tip(fake)
    assert later == [] and fake._roster_tip_check_job is None


def _show_fake(monkeypatch, place_error: bool):
    order: list[str] = []

    class _Tip:
        def winfo_children(self):
            return []

        def update_idletasks(self):
            pass

        def winfo_reqwidth(self):
            return 100

        def winfo_reqheight(self):
            return 40

        def lift(self):
            order.append("lift")

    tip = _Tip()

    def place(_widget, **_kw):
        order.append("place")
        if place_error:
            raise panel.tk.TclError("bad window")

    monkeypatch.setattr(panel.tk.Frame, "place", place)
    source = SimpleNamespace(winfo_rootx=lambda: 0, winfo_rooty=lambda: 0)
    fake = SimpleNamespace(
        _hover_disarmed=lambda: False, _roster_tip_panel=lambda: tip,
        winfo_width=lambda: 900, winfo_height=lambda: 600,
        winfo_rootx=lambda: 0, winfo_rooty=lambda: 0,
        _schedule_roster_tip_check=lambda: order.append(f"check:{fake._roster_tip_shown}"),
        _hide_roster_tip=lambda: order.append("hide"),
    )
    panel.Panel._show_roster_tip(fake, source, [], canvas_bounds=(10, 10, 50, 30))
    return order


def test_the_check_is_running_before_the_tip_goes_on_screen(monkeypatch) -> None:
    assert _show_fake(monkeypatch, place_error=False) == ["check:True", "place", "lift"]


def test_a_tip_that_fails_to_go_on_screen_is_taken_down(monkeypatch) -> None:
    assert _show_fake(monkeypatch, place_error=True) == ["check:True", "place", "hide"]
