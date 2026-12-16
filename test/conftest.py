"""Portable pytest defaults (loaded before any test module imports).

- Sound/popups default to disabled inside test runs unless the caller
  explicitly opted in, so CI never plays audio or blocks on a dialog.
- GUI tests that need a real display are skipped (not errored) when no
  Tk display is available, e.g. a headless Linux/macOS runner without
  Xvfb. On Windows and under Xvfb they run normally.
"""

from __future__ import annotations

import os

os.environ.setdefault("SHAI_NO_SOUND", "1")
os.environ.setdefault("SHAI_NO_POPUPS", "1")


def _tk_display_available() -> bool:
    import sys

    if sys.platform == "win32":
        return True
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        return False
    try:
        import tkinter as tk

        root = tk.Tk()
    except Exception:
        return False
    try:
        root.withdraw()
    except Exception:
        pass
    try:
        root.destroy()
    except Exception:
        pass
    return True


_GUI_MODULES = ("test_gui.py", "test_gui_tabs.py", "test_no_popups.py", "test_no_sound.py")


def pytest_collection_modifyitems(items):
    if _tk_display_available():
        return
    import pytest

    skip = pytest.mark.skip(reason="Tk display unavailable (headless without Xvfb)")
    for item in items:
        path = str(getattr(item, "path", "") or getattr(item, "fspath", ""))
        if any(name in path for name in _GUI_MODULES):
            item.add_marker(skip)
