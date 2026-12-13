#!/usr/bin/env python3
"""Windows system-tray entry point (pythonw) for Shai.

Stdlib-only: uses the native Win32 tray icon in modules.ui.tray and
never imports a Qt binding (PySide6/PyQt), so it runs on machines
without any Qt package installed. Clicking the tray icon opens the
Tkinter GUI (gui.pyw); the tray menu's Exit stops both.
"""
import pathlib
import sys

_REPO_ROOT = str(pathlib.Path(__file__).resolve().parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from modules.ui.tray import main

if __name__ == "__main__":
    raise SystemExit(main())
