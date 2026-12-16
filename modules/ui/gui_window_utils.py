"""Tkinter window placement helpers shared by GUI dialogs and panels."""
from __future__ import annotations
import tkinter as tk

def center_window(
    window: tk.Misc,
    parent: tk.Misc | None = None,
    width: int | None = None,
    height: int | None = None,
) -> None:
    """Center a Tk window over its parent (or screen if parent is unmapped)."""
    window.update_idletasks()
    win_w = width or window.winfo_width() or window.winfo_reqwidth()
    win_h = height or window.winfo_height() or window.winfo_reqheight()

    if parent is not None and parent.winfo_viewable():
        parent.update_idletasks()
        base_x = parent.winfo_rootx()
        base_y = parent.winfo_rooty()
        base_w = parent.winfo_width()
        base_h = parent.winfo_height()
    else:
        base_x = 0
        base_y = 0
        base_w = window.winfo_screenwidth()
        base_h = window.winfo_screenheight()

    x = max(0, base_x + (base_w - win_w) // 2)
    y = max(0, base_y + (base_h - win_h) // 2)
    window.geometry(f"{win_w}x{win_h}+{x}+{y}")
    window.update_idletasks()


