"""Portable pytest defaults (loaded before any test module imports).

- Sound/popups default to disabled inside test runs unless the caller
  explicitly opted in, so CI never plays audio or blocks on a dialog.
- GUI tests that need a real display are skipped (not errored) when no
  Tk display is available, e.g. a headless Linux/macOS runner without
  Xvfb. On Windows and under Xvfb they run normally.
"""

from __future__ import annotations

import os
import pathlib
import tempfile

os.environ.setdefault("SHAI_NO_SOUND", "1")
os.environ.setdefault("SHAI_NO_POPUPS", "1")


def _normalize_temp_env() -> None:
    """Point TMP/TEMP/TMPDIR at the resolved (long) temp directory.

    GitHub's Windows runners set %TEMP% to the 8.3 short form
    (``C:\\Users\\RUNNER~1\\...``) while product code resolves paths to
    the long form (``runneradmin``); without this, TemporaryDirectory
    paths and resolved product paths never compare equal under CI.
    """
    try:
        resolved = str(pathlib.Path(tempfile.gettempdir()).resolve())
    except (OSError, RuntimeError):
        return
    for var in ("TMPDIR", "TEMP", "TMP"):
        os.environ[var] = resolved
    # gettempdir() caches its first result; override the cache too or
    # TemporaryDirectory keeps returning the short-form base.
    tempfile.tempdir = resolved


_normalize_temp_env()


def _tk_display_available() -> bool:
    import sys

    if sys.platform == "win32":
        return True
    if sys.platform == "darwin":
        # Headless macOS CI runners have no reliable Aqua/Tk session and
        # GUI tests can hang there; GUI coverage runs on Windows and
        # Linux+Xvfb. Never probe by creating a Tk root on macOS.
        return False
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

    skip = pytest.mark.skip(
        reason="Tk display unavailable (headless without Xvfb; GUI skipped on macOS CI)"
    )
    for item in items:
        path = str(getattr(item, "path", "") or getattr(item, "fspath", ""))
        if any(name in path for name in _GUI_MODULES):
            item.add_marker(skip)
