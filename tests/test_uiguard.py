"""Window freezes and crashes: main-thread garbage collection, the hang record,
fatal errors reaching the crash file, and minimizing with <Unmap> bindings."""

import gc
import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from aoe4replay import applog, uiguard

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows behaviour")


class FakeWidget:
    def __init__(self):
        self.jobs = {}
        self.cancelled = []

    def after(self, _ms, callback):
        name = f"job{len(self.jobs)}"
        self.jobs[name] = callback
        return name

    def after_cancel(self, name):
        self.cancelled.append(name)


@pytest.fixture
def guard(monkeypatch):
    """A guard on a fake clock, with the collector and the hang dump recorded."""
    calls = {"collect": [], "arm": [], "disarm": 0, "count": (0, 0, 0), "now": 1000.0}

    def disarm():
        calls["disarm"] += 1

    monkeypatch.setattr(uiguard.gc, "disable", lambda: calls.setdefault("disabled", True))
    monkeypatch.setattr(uiguard.gc, "get_count", lambda: calls["count"])
    monkeypatch.setattr(uiguard.gc, "collect", calls["collect"].append)
    monkeypatch.setattr(uiguard.time, "monotonic", lambda: calls["now"])
    monkeypatch.setattr(uiguard.applog, "arm_hang_dump", calls["arm"].append)
    monkeypatch.setattr(uiguard.applog, "disarm_hang_dump", disarm)
    widget = FakeWidget()
    made = uiguard.UiGuard(widget)
    made.start()
    return made, widget, calls


def test_automatic_collection_is_off_and_the_timer_keeps_going(guard):
    made, widget, calls = guard
    assert calls["disabled"]
    for _ in range(3):
        widget.jobs[made._job]()
    assert len(widget.jobs) == 4
    assert calls["arm"] == [uiguard.HANG_SECONDS] * 3


@pytest.mark.parametrize(
    ("count", "later", "expected"),
    [
        ((uiguard.YOUNG_OBJECTS - 1, 50, 50), 999, []),
        ((uiguard.YOUNG_OBJECTS, 0, 0), 999, [0]),
        ((uiguard.YOUNG_OBJECTS, 10, 0), 999, [1]),
        ((uiguard.YOUNG_OBJECTS, 10, 10), 999, [2]),
        ((uiguard.YOUNG_OBJECTS, 10, 10), 5, [1]),  # a full one is not due yet
    ],
)
def test_only_the_generation_that_is_due_is_collected(guard, count, later, expected):
    made, widget, calls = guard
    calls["count"] = count
    calls["now"] += later
    widget.jobs[made._job]()
    assert calls["collect"] == expected


def test_a_failed_tick_does_not_end_the_timer(guard, monkeypatch):
    made, widget, _calls = guard
    monkeypatch.setattr(uiguard.gc, "get_count", lambda: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        widget.jobs[made._job]()
    assert made._job in widget.jobs and len(widget.jobs) == 2


def test_a_window_that_recovers_is_logged(guard, monkeypatch):
    made, widget, calls = guard
    lines = []
    monkeypatch.setattr(uiguard.log, "warning", lambda text, *a: lines.append(text % a))
    widget.jobs[made._job]()
    calls["now"] += 2
    widget.jobs[made._job]()
    assert lines == []
    calls["now"] += 33
    widget.jobs[made._job]()
    assert lines == ["The window did not respond for 33 s"]


def test_stop_ends_the_timer_and_the_hang_dump(guard):
    made, widget, calls = guard
    job = made._job
    made.stop()
    made.stop()
    assert widget.cancelled == [job]
    assert calls["disarm"] == 2


def run(code, *args, exe=sys.executable):
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    return subprocess.run([exe, "-c", textwrap.dedent(code), *map(str, args)], env=env,
                          capture_output=True, text=True, timeout=60)


def test_a_stall_writes_every_thread_to_the_crash_file(tmp_path):
    run("""
        import sys, time
        from pathlib import Path
        from aoe4replay import applog
        applog.install_hooks("panel", Path(sys.argv[1]))
        def answering():
            for _ in range(4):
                applog.arm_hang_dump(0.5); time.sleep(0.2)
        def stuck(): time.sleep(1.2)
        answering(); applog.disarm_hang_dump(); time.sleep(0.7)
        assert not (Path(sys.argv[1]) / "panel-crash.log").stat().st_size
        applog.arm_hang_dump(0.3); stuck()
    """, tmp_path)
    text = (tmp_path / "panel-crash.log").read_text(encoding="utf-8")
    assert text.count("Timeout") == 1 and "in stuck" in text


def test_the_hang_dump_needs_a_crash_file(monkeypatch):
    monkeypatch.setattr(applog, "_fault_file", None)
    monkeypatch.setattr(applog.faulthandler, "dump_traceback_later", lambda *a, **k: 1 / 0)
    applog.arm_hang_dump(1)


@windows_only
def test_a_fatal_error_without_a_console_reaches_the_crash_file(tmp_path):
    # The base interpreter: a venv's pythonw.exe hands its child standard handles.
    windowed = Path(sys.base_prefix) / "pythonw.exe"
    if not windowed.exists():
        pytest.skip("no windowed interpreter")
    script = tmp_path / "fatal.pyw"
    script.write_text(textwrap.dedent("""
        import ctypes, sys
        from pathlib import Path
        from aoe4replay import applog
        assert sys.stderr is None
        applog.install_hooks("panel", Path(sys.argv[1]))
        def failing(): ctypes.pythonapi.Py_FatalError(b"probe message")
        failing()
    """), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    # Explicitly no standard handles, like a program opened from Explorer;
    # otherwise it would inherit the test runner's.
    none = subprocess.STARTUPINFO(dwFlags=subprocess.STARTF_USESTDHANDLES,
                                  hStdInput=0, hStdOutput=0, hStdError=0)
    subprocess.run([str(windowed), str(script), str(tmp_path)], env=env, timeout=60,
                   startupinfo=none)
    text = (tmp_path / "panel-crash.log").read_text(encoding="utf-8", errors="replace")
    assert "probe message" in text and "in failing" in text


def test_an_earlier_crash_record_is_mentioned_in_the_log(tmp_path, monkeypatch):
    lines = []
    monkeypatch.setattr(applog.log, "info", lambda text, *a: lines.append(text % a))
    crash = tmp_path / "panel-crash.log"
    applog._note_earlier_crash(crash)
    crash.write_bytes(b"")
    applog._note_earlier_crash(crash)
    assert lines == []
    crash.write_bytes(b"dump")
    applog._note_earlier_crash(crash)
    assert len(lines) == 1 and "panel-crash.log holds 4 bytes" in lines[0]


@windows_only
def test_minimizing_survives_unmap_bindings():
    result = run("""
        import ctypes, sys, tkinter as tk
        from aoe4replay import panel
        try:
            root = tk.Tk()
        except tk.TclError:
            sys.exit(77)
        root.geometry("200x100+50+50"); root.overrideredirect(True)
        tk.Canvas(root).pack()
        seen = []
        root.bind("<Unmap>", lambda event: seen.append(event.widget))
        user32 = ctypes.windll.user32
        hwnd = []
        root._custom_chrome = True
        root._cancel_window_resize = root._begin_resize_snapshot = lambda: None
        root._native_window_handle = lambda: hwnd[0]
        def minimize():
            hwnd.append(user32.GetParent(root.winfo_id()) or root.winfo_id())
            panel.Panel._minimize_window(root)
            root.after(600, finish)
        def finish():
            print("iconic", bool(user32.IsIconic(ctypes.c_void_p(hwnd[0]))), "seen", bool(seen))
            root.destroy()
        root.after(300, minimize)
        root.mainloop()
    """)
    if result.returncode == 77:
        pytest.skip("no usable Tk")
    assert result.returncode == 0, result.stderr
    assert "iconic True seen True" in result.stdout


def test_collection_state_is_left_alone_by_these_tests():
    assert gc.isenabled()
