"""Dialogs share the main window's icon and leave no icon handles behind."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

from aoe4replay import panel

windows_only = pytest.mark.skipif(os.name != "nt", reason="Windows behaviour")


def test_every_dialog_uses_the_shared_base():
    package = Path(panel.__file__).parent
    direct = [
        path.name
        for path in package.rglob("*.py")
        if "CTkToplevel(" in path.read_text(encoding="utf-8")
    ]
    assert direct == []


@windows_only
def test_dialogs_show_the_default_icon_and_leak_nothing():
    code = """
        import ctypes, sys, time, tkinter as tk
        import customtkinter as ctk
        from aoe4replay import panel, ui_theme
        try:
            root = ctk.CTk()
        except tk.TclError:
            sys.exit(77)
        user32 = ctypes.windll.user32
        user32.GetAncestor.restype = user32.SendMessageW.restype = ctypes.c_void_p
        user32.GetClassLongPtrW.restype = ctypes.c_void_p
        process = ctypes.c_void_p(-1)
        def icons(window):
            top = ctypes.c_void_p(user32.GetAncestor(window.winfo_id(), 2))
            own = [user32.SendMessageW(top, 0x7F, kind, 0) for kind in (0, 1)]
            shared = [user32.GetClassLongPtrW(top, index) for index in (-34, -14)]
            return own, shared
        def wait(ms):
            done = tk.BooleanVar(root)
            root.after(ms, done.set, True)
            root.wait_variable(done)
        def check():
            _own, shared = icons(root)
            assert all(shared), "no default icon"
            used = []
            for _ in range(8):
                # Busy for longer than customtkinter's delay while it is built.
                root.after(1, time.sleep, 0.25)
                time.sleep(0.005)
                dialog = ui_theme.Dialog(root)
                wait(230)
                assert icons(dialog) == ([None, None], shared), icons(dialog)
                dialog.destroy()
                wait(20)
                used.append(user32.GetGuiResources(process, 0))
            assert used[-1] - used[1] < 6, used
            print("checked")
        def start():
            try:
                check()
            finally:
                root.destroy()
        panel.Panel._apply_window_icon(root)
        root.after(600, start)
        root.mainloop()
    """
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", textwrap.dedent(code)], env=env,
                            capture_output=True, text=True, timeout=60)
    if result.returncode == 77:
        pytest.skip("no usable Tk")
    assert "checked" in result.stdout, result.stderr
