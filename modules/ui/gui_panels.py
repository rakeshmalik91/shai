"""Tkinter panels and reusable widgets for the Shai desktop GUI."""
from __future__ import annotations
import pathlib
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import messagebox, ttk
from modules.engine import agent_runtime as engine
from modules.ui.gui_theme import THEME

class FileExplorer(tk.Frame):
    """File explorer panel embedded in the main window (left sidebar)."""

    def __init__(self, parent, engine, on_close=None):
        super().__init__(parent, bg=THEME["bg"])
        self.engine = engine
        self._tree_items = {}  # Map tree item IDs to file paths
        self._on_close = on_close

        # Main container
        container = tk.Frame(self, bg=THEME["bg"], padx=8, pady=8)
        container.pack(fill="both", expand=True)

        # Toolbar (styled like main GUI tab bar)
        toolbar = tk.Frame(container, bg=THEME["surface"])
        toolbar.pack(fill="x", pady=(0, 8))

        # Refresh button (styled like active tab)
        refresh_btn = tk.Button(
            toolbar,
            cursor="hand2",
            text="⟳ Refresh",
            command=self._refresh_tree,
            bg=THEME["surface_alt"],
            fg=THEME["accent"],
            activebackground=THEME["surface_alt"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=14,
            pady=8,
            font=("Segoe UI", 9, "bold"),
        )
        refresh_btn.pack(side="left")

        # Path label
        self.path_label = tk.Label(
            toolbar,
            text="Project Root",
            bg=THEME["surface"],
            fg=THEME["fg"],
            font=("Segoe UI", 9),
        )
        self.path_label.pack(side="left", padx=(10, 0))

        # Treeview with scrollbar
        tree_frame = tk.Frame(container, bg=THEME["surface"])
        tree_frame.pack(fill="both", expand=True)

        # Configure Treeview style
        style = ttk.Style()
        style.configure(
            "ShAI.Treeview",
            background=THEME["surface"],
            foreground=THEME["fg"],
            fieldbackground=THEME["surface"],
            borderwidth=0,
            font=("Consolas", 9),
        )
        style.map(
            "ShAI.Treeview",
            background=[("selected", THEME["accent"])],
            foreground=[("selected", "#11111b")],
        )
        style.configure(
            "ShAI.Treeview.Heading",
            background=THEME["bg"],
            foreground=THEME["fg"],
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )

        self.tree = ttk.Treeview(
            tree_frame,
            style="ShAI.Treeview",
            show="tree",
            selectmode="browse",
        )
        self.tree.pack(side="left", fill="both", expand=True)

        # Scrollbar
        scrollbar = ttk.Scrollbar(
            tree_frame,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
            command=self.tree.yview,
        )
        scrollbar.pack(side="right", fill="y")
        self.tree.configure(yscrollcommand=scrollbar.set)

        # Bind events
        self.tree.bind("<<TreeviewOpen>>", self._on_tree_open)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self.tree.bind("<Double-Button-1>", self._on_double_click)
        self.tree.bind("<Button-3>", self._on_right_click)  # Context menu

        # Context menu
        self._create_context_menu()

        # Load initial tree
        self._refresh_tree()

        # Start auto-refresh timer (20 seconds)
        self._refresh_timer = None
        self._start_auto_refresh()

    def close(self):
        """Close the file explorer panel."""
        self._stop_auto_refresh()
        if self._on_close:
            self._on_close()
        self.destroy()

    def _start_auto_refresh(self):
        """Start the auto-refresh timer."""
        self._stop_auto_refresh()  # Ensure no existing timer
        self._refresh_timer = self.after(20000, self._auto_refresh_callback)

    def _stop_auto_refresh(self):
        """Stop the auto-refresh timer."""
        if self._refresh_timer is not None:
            self.after_cancel(self._refresh_timer)
            self._refresh_timer = None

    def _auto_refresh_callback(self):
        """Callback for auto-refresh timer."""
        self._refresh_tree()
        # Reschedule for next 20 seconds
        self._refresh_timer = self.after(20000, self._auto_refresh_callback)

    def _refresh_tree(self):
        """Refresh the file tree from the project root."""
        self.tree.delete(*self.tree.get_children())
        self._tree_items.clear()

        # Get project root
        try:
            from modules.tools.filesystem import common
            root_path = common.ROOT
        except Exception:
            root_path = Path(".").resolve()

        root_name = root_path.name or str(root_path)
        root_item = self.tree.insert("", "end", text=f"📁 {root_name}", open=True)
        self._tree_items[root_item] = str(root_path)
        self._populate_tree(root_item, root_path)

        self.path_label.config(text=str(root_path))

    def _populate_tree(self, parent_item, parent_path):
        """Populate tree with immediate children of parent_path."""
        try:
            entries = sorted(parent_path.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))
        except (PermissionError, OSError):
            return

        for entry in entries:
            # Skip hidden files/dirs
            if entry.name.startswith("."):
                continue

            # Check access
            try:
                relative = entry.relative_to(Path(self._tree_items[parent_item])).as_posix()
                from modules.tools.filesystem import require_access
                require_access(relative, "view")
            except (ValueError, Exception):
                continue

            if entry.is_dir():
                text = f"📁 {entry.name}"
                item = self.tree.insert(parent_item, "end", text=text, open=False)
                self._tree_items[item] = str(entry)
                # Add dummy child to show expand arrow
                self.tree.insert(item, "end", text="")
            else:
                text = f"📄 {entry.name}"
                item = self.tree.insert(parent_item, "end", text=text)
                self._tree_items[item] = str(entry)

    def _on_tree_open(self, event):
        """Load children when a directory is expanded."""
        item = self.tree.focus()
        if not item:
            return

        # Check if already populated (has real children, not dummy)
        children = self.tree.get_children(item)
        if children and self.tree.item(children[0], "text") == "":
            # Remove dummy and populate
            self.tree.delete(children[0])
            path = Path(self._tree_items[item])
            self._populate_tree(item, path)

    def _on_tree_select(self, event):
        """Update path label on selection."""
        item = self.tree.focus()
        if item and item in self._tree_items:
            path = self._tree_items[item]
            self.path_label.config(text=path)

    def _on_double_click(self, event):
        """Open file on double-click."""
        item = self.tree.identify_row(event.y)
        if item and item in self._tree_items:
            path = self._tree_items[item]
            if Path(path).is_file():
                self._open_file(path)

    def _on_right_click(self, event):
        """Show context menu on right-click."""
        item = self.tree.identify_row(event.y)
        if item:
            self.tree.selection_set(item)
            self.tree.focus(item)
            self.context_menu.tk_popup(event.x_root, event.y_root)

    def _create_context_menu(self):
        """Create right-click context menu."""
        self.context_menu = tk.Menu(self, tearoff=0, bg=THEME["surface"], fg=THEME["fg"],
                                     activebackground=THEME["accent"], activeforeground="#11111b",
                                     relief="flat", font=("Segoe UI", 9))
        self.context_menu.add_command(label="Open", command=self._open_selected)
        self.context_menu.add_command(label="Open in Editor", command=self._open_in_editor)
        self.context_menu.add_separator()
        self.context_menu.add_command(label="Copy Path", command=self._copy_path)
        self.context_menu.add_command(label="Refresh", command=self._refresh_tree)

    def _open_selected(self):
        """Open the selected file or folder."""
        item = self.tree.focus()
        if item and item in self._tree_items:
            path = self._tree_items[item]
            if Path(path).is_file():
                self._open_file(path)
            else:
                # Toggle folder
                self.tree.item(item, open=not self.tree.item(item, "open"))

    def _open_in_editor(self):
        """Open the selected file in the main editor."""
        item = self.tree.focus()
        if item and item in self._tree_items:
            path = self._tree_items[item]
            if Path(path).is_file():
                # Send command to main window to open file
                self.engine.handle_command(f"/open {path}")

    def _open_file(self, path):
        """Open a file in the main window."""
        self.engine.handle_command(f"/open {path}")

    def _copy_path(self):
        """Copy the selected file path to clipboard."""
        item = self.tree.focus()
        if item and item in self._tree_items:
            path = self._tree_items[item]
            self.clipboard_clear()
            self.clipboard_append(path)

    def _on_close(self):
        """Handle window close."""
        self.destroy()


class ToolTip:
    """Lightweight hover tooltip for Tkinter widgets."""

    def __init__(self, widget: tk.Misc, text: str, delay_ms: int = 400):
        self.widget = widget
        self.text = text
        self.delay_ms = delay_ms
        self._after_id: str | None = None
        self._tip_window: tk.Toplevel | None = None
        widget.bind("<Enter>", self._schedule, add="+")
        widget.bind("<Leave>", self._hide, add="+")
        widget.bind("<ButtonPress>", self._hide, add="+")
        widget.bind("<Destroy>", self._hide, add="+")

    def set_text(self, text: str) -> None:
        self.text = text

    def _schedule(self, _event=None) -> None:
        self._cancel()
        self._after_id = self.widget.after(self.delay_ms, self.show)

    def _cancel(self) -> None:
        if self._after_id is not None:
            try:
                self.widget.after_cancel(self._after_id)
            except tk.TclError:
                pass
            self._after_id = None

    @staticmethod
    def _work_area(widget: tk.Misc) -> tuple[int, int, int, int]:
        if sys.platform == "win32":
            try:
                import ctypes
                from ctypes import wintypes

                rect = wintypes.RECT()
                if ctypes.windll.user32.SystemParametersInfoW(48, 0, ctypes.byref(rect), 0):
                    return rect.left, rect.top, rect.right, rect.bottom
            except Exception:
                pass
        return 0, 0, widget.winfo_screenwidth(), widget.winfo_screenheight()

    def show(self) -> None:
        if self._tip_window is not None or not self.text:
            return
        try:
            wx = self.widget.winfo_rootx()
            wy = self.widget.winfo_rooty()
            wh = self.widget.winfo_height()
            work_left, work_top, work_right, work_bottom = self._work_area(self.widget)
        except tk.TclError:
            return
        tip = tk.Toplevel(self.widget)
        tip.wm_overrideredirect(True)
        try:
            tip.wm_attributes("-topmost", True)
        except tk.TclError:
            pass
        label = tk.Label(
            tip,
            text=self.text,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            relief="solid",
            borderwidth=1,
            padx=6,
            pady=3,
            font=("Segoe UI", 8),
        )
        label.pack()
        tip.update_idletasks()
        tip_w = tip.winfo_reqwidth()
        tip_h = tip.winfo_reqheight()

        x = wx + 10
        if x + tip_w > work_right - 4:
            x = max(work_left + 4, work_right - tip_w - 4)
        x = max(work_left + 4, x)

        y = wy + wh + 4
        if y + tip_h > work_bottom - 4:
            y_above = wy - tip_h - 4
            y = y_above if y_above >= work_top + 4 else max(work_top + 4, work_bottom - tip_h - 4)

        tip.wm_geometry(f"+{x}+{y}")
        self._tip_window = tip

    def _hide(self, _event=None) -> None:
        self._cancel()
        if self._tip_window is not None:
            try:
                self._tip_window.destroy()
            except tk.TclError:
                pass
            self._tip_window = None


from modules.ui.gui_window_utils import center_window  # noqa: E402,F401
