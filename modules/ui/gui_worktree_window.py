"""Shared dependencies for the split worktree views."""
from __future__ import annotations

import pathlib
from pathlib import Path
import subprocess
import threading
import tkinter as tk
from tkinter import messagebox, ttk

from modules.engine import agent_runtime as engine
from modules.ui.gui_theme import THEME
from modules.ui.gui_panels import ToolTip


class WorktreePanel(tk.Toplevel):
    """Git worktree panel showing commits, staged, and unstaged files in a separate window."""

    def __init__(self, parent, engine_ref):
        super().__init__(parent)
        self.engine = engine_ref
        self.title("ShAI Worktree")
        self.geometry("400x600")
        self.minsize(350, 400)

        # Match theme
        self.configure(bg=THEME["bg"])

        # Position to the left of main window
        self._position_left_of_parent(parent)

        # Make it stay on top but not modal
        self.transient(parent)
        self.attributes("-topmost", True)
        self.after(100, lambda: self.attributes("-topmost", False))

        # Handle close
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        # Build UI
        self._build_ui()

        # Initial load
        self._refresh_all()

    def _position_left_of_parent(self, parent):
        """Position this window to the left of the parent window."""
        try:
            parent.update_idletasks()
            px = parent.winfo_rootx()
            py = parent.winfo_rooty()
            ph = parent.winfo_height()
            self.update_idletasks()
            w = self.winfo_width()
            h = self.winfo_height()
            # Place to the left, vertically centered
            x = max(0, px - w - 10)
            y = py + (ph - h) // 2
            self.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _build_ui(self):
        """Build the three-panel UI."""
        # Main container
        main = tk.Frame(self, bg=THEME["bg"], padx=8, pady=8)
        main.pack(fill="both", expand=True)

        # Toolbar
        toolbar = tk.Frame(main, bg=THEME["surface"])
        toolbar.pack(fill="x", pady=(0, 8))

        refresh_btn = tk.Button(
            toolbar,
            cursor="hand2",
            text="\u27f3 Refresh",
            command=self._refresh_all,
            bg=THEME["surface_alt"],
            fg=THEME["accent"],
            activebackground=THEME["surface_alt"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=14,
            pady=6,
            font=("Segoe UI", 9, "bold"),
        )
        refresh_btn.pack(side="left")

        # Second row for branch/upstream label
        branch_row = tk.Frame(toolbar, bg=THEME["surface"])
        branch_row.pack(fill="x", pady=(4, 0))

        # Branch/Upstream label
        self.branch_label = tk.Label(
            branch_row,
            text="",
            bg=THEME["surface"],
            fg=THEME["accent"],
            font=("Segoe UI", 9, "bold"),
        )
        self.branch_label.pack(side="left", padx=(0, 10))

        # Third row for path label
        path_row = tk.Frame(toolbar, bg=THEME["surface"])
        path_row.pack(fill="x", pady=(4, 0))

        # Path label
        try:
            from modules.tools.filesystem import common
            root_path = str(common.ROOT)
        except Exception:
            root_path = str(Path(".").resolve())

        self.path_label = tk.Label(
            path_row,
            text=root_path,
            bg=THEME["surface"],
            fg=THEME["muted"],
            font=("Segoe UI", 9),
        )
        self.path_label.pack(side="left")

        # Three sections container
        sections_frame = tk.Frame(main, bg=THEME["bg"])
        sections_frame.pack(fill="both", expand=True)

        # Section 1: Latest Commits
        self.commits_frame = self._create_section(
            sections_frame, "Latest Commits", "\U0001f4dc"
        )
        self.commits_frame.pack(fill="both", expand=True, pady=(0, 8))

        # Section 2: Staged Files
        self.staged_frame = self._create_section(
            sections_frame, "Staged Files", "\u2705",
            columns=("file", "unstage"),
            actions=[("Unstage All", self._unstage_all)]
        )
        self.staged_frame.pack(fill="both", expand=True, pady=(0, 8))

        # Section 3: Unstaged Files
        self.unstaged_frame = self._create_section(
            sections_frame, "Unstaged Files", "\U0001f4dd",
            columns=("file", "stage", "discard"),
            actions=[("Stage All", self._stage_all)]
        )
        self.unstaged_frame.pack(fill="both", expand=True)

        # Store tree references
        self.commits_tree = self.commits_frame.tree
        self.staged_tree = self.staged_frame.tree
        self.unstaged_tree = self.unstaged_frame.tree

    def _create_section(self, parent, title, icon, columns=None, actions=None):
        """Create a section with a treeview."""
        frame = tk.Frame(parent, bg=THEME["bg"])
        frame.title = title

        # Header
        header = tk.Frame(frame, bg=THEME["surface"])
        header.pack(fill="x", pady=(0, 4))

        tk.Label(
            header,
            text=f"{icon}  {title}",
            bg=THEME["surface"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
        ).pack(side="left", padx=8, pady=4)

        # Action buttons on the right side of header
        if actions:
            for text, command in actions:
                btn = tk.Button(
                    header,
                    text=text,
                    bg=THEME["bg"],
                    fg=THEME["fg"],
                    activebackground=THEME["accent"],
                    activeforeground="#11111b",
                    font=("Segoe UI", 8),
                    bd=0,
                    padx=8,
                    pady=2,
                    cursor="hand2",
                    command=command,
                )
                btn.pack(side="right", padx=4, pady=2)

        # Treeview
        tree_frame = tk.Frame(frame, bg=THEME["surface"])
        tree_frame.pack(fill="both", expand=True)

        style = ttk.Style()
        style.configure(
            "Worktree.Treeview",
            background=THEME["surface"],
            foreground=THEME["fg"],
            fieldbackground=THEME["surface"],
            borderwidth=0,
            font=("Consolas", 9),
        )
        style.map(
            "Worktree.Treeview",
            background=[("selected", THEME["accent"])],
            foreground=[("selected", "#11111b")],
        )
        style.configure(
            "Worktree.Treeview.Heading",
            background=THEME["bg"],
            foreground=THEME["fg"],
            relief="flat",
            font=("Segoe UI", 9, "bold"),
        )

        if columns:
            # Treeview with columns for actions
            tree = ttk.Treeview(
                tree_frame,
                style="Worktree.Treeview",
                show="headings",
                selectmode="browse",
                columns=columns,
            )
            # Configure columns
            tree.heading("file", text="File")
            tree.column("file", width=250, minwidth=150, stretch=True, anchor="w")
            if "stage" in columns:
                tree.heading("stage", text="+")
                tree.column("stage", width=34, minwidth=34, stretch=False, anchor="center")
            if "discard" in columns:
                tree.heading("discard", text="X")
                tree.column("discard", width=34, minwidth=34, stretch=False, anchor="center")
            if "unstage" in columns:
                tree.heading("unstage", text="−")
                tree.column("unstage", width=34, minwidth=34, stretch=False, anchor="center")
        else:
            # Simple treeview (for commits and staged)
            tree = ttk.Treeview(
                tree_frame,
                style="Worktree.Treeview",
                show="tree",
                selectmode="browse",
            )
            tree.column("#0", width=300, minwidth=200, stretch=False)

        tree.pack(side="left", fill="both", expand=True)
        tree.update_idletasks()
        scrollbar = ttk.Scrollbar(
            tree_frame,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
            command=tree.yview,
        )
        scrollbar.pack(side="right", fill="y")
        tree.configure(yscrollcommand=scrollbar.set)

        frame.tree = tree
        return frame

    def _refresh_all(self):
        """Refresh all three sections in background threads."""
        self._refresh_branch_label()
        self._refresh_commits()
        self._refresh_status()

    def _schedule_ui(self, callback):
        """Schedule a Tk callback safely when a background worker completes."""
        try:
            if self.winfo_exists():
                self.after(0, callback)
                return True
        except (tk.TclError, RuntimeError):
            pass
        return False

    def _refresh_branch_label(self):
        """Fetch and display current branch and upstream info."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                # Get current branch name
                result = subprocess.run(
                    ["git", "branch", "--show-current"],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=5,
                    **_no_window_kwargs(),
                )
                branch = result.stdout.strip() if result.returncode == 0 else ""

                # Get upstream info
                upstream = ""
                if branch:
                    result2 = subprocess.run(
                        ["git", "rev-parse", "--abbrev-ref", f"{branch}@{{u}}"],
                        cwd=engine.ROOT,
                        capture_output=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=5,
                        **_no_window_kwargs(),
                    )
                    if result2.returncode == 0:
                        upstream = result2.stdout.strip()

                self._schedule_ui(lambda: self._update_branch_label(branch, upstream))
            except Exception:
                self._schedule_ui(lambda: self._update_branch_label("", ""))

        threading.Thread(target=worker, daemon=True).start()

    def _update_branch_label(self, branch, upstream):
        """Update the branch/upstream label."""
        if not self.branch_label.winfo_exists():
            return
        if branch:
            if upstream:
                self.branch_label.config(text=f"🌿 {branch} → {upstream}")
            else:
                self.branch_label.config(text=f"🌿 {branch} (no upstream)")
        else:
            self.branch_label.config(text="🌿 (detached)")

    def _refresh_commits(self):
        """Fetch latest commits in background."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "log", "--oneline", "-20"],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                output = result.stdout.strip() if result.returncode == 0 else result.stderr.strip()
                self._schedule_ui(lambda: self._update_commits_tree(output))
            except Exception as e:
                self._schedule_ui(lambda error=e: self._update_commits_tree(f"Error: {error}"))

        threading.Thread(target=worker, daemon=True).start()

    def _update_commits_tree(self, output):
        """Update commits tree with fetched data."""
        if not self.commits_tree.winfo_exists():
            return
        self.commits_tree.delete(*self.commits_tree.get_children())
        if not output or output.startswith("Error"):
            self.commits_tree.insert("", "end", text=output or "(no commits)")
            return
        for line in output.splitlines():
            if line.strip():
                self.commits_tree.insert("", "end", text=line.strip())

    def _refresh_status(self):
        """Fetch git status (staged/unstaged) in background."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "status", "--porcelain"],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                output = result.stdout.strip() if result.returncode == 0 else result.stderr.strip()
                self._schedule_ui(lambda: self._update_status_trees(output))
            except Exception as e:
                self._schedule_ui(lambda error=e: self._update_status_trees(f"Error: {error}"))

        threading.Thread(target=worker, daemon=True).start()

    def _update_status_trees(self, output):
        """Update staged and unstaged trees with fetched data."""
        if not self.staged_tree.winfo_exists() or not self.unstaged_tree.winfo_exists():
            return
        self.staged_tree.delete(*self.staged_tree.get_children())
        self.unstaged_tree.delete(*self.unstaged_tree.get_children())

        if not output or output.startswith("Error"):
            msg = output or "(clean)"
            self.staged_tree.insert("", "end", values=(msg, ""))
            self.unstaged_tree.insert("", "end", values=("", "", ""))
            return

        staged_files = []
        unstaged_files = []

        for line in output.splitlines():
            if len(line) < 3:
                continue
            status = line[:2]
            filepath = line[3:].strip()
            # First char = staged, second char = unstaged
            if status[0] != " " and status[0] != "?":
                staged_files.append((status[0], filepath))
            if status[1] != " ":
                unstaged_files.append((status[1], filepath))

        if not staged_files:
            self.staged_tree.insert("", "end", values=("(none)", ""))
        else:
            for status_char, filepath in staged_files:
                # Insert with values for each column: file, unstage button
                self.staged_tree.insert("", "end", values=(f" {status_char}  {filepath}", "−"))

        if not unstaged_files:
            self.unstaged_tree.insert("", "end", values=("(none)", "", ""))
        else:
            for status_char, filepath in unstaged_files:
                # Insert with values for each column: file, stage button, discard button
                self.unstaged_tree.insert("", "end", values=(f" {status_char}  {filepath}", "+", "X"))

        # Bind click events for stage/discard buttons
        self.unstaged_tree.bind("<Button-1>", self._on_unstaged_click)
        # Bind click events for unstage button
        self.staged_tree.bind("<Button-1>", self._on_staged_click)


    def _on_unstaged_click(self, event):
        """Handle clicks on stage/discard buttons in unstaged tree."""
        # Identify the row and column clicked
        region = self.unstaged_tree.identify("region", event.x, event.y)
        if region != "cell":
            return

        column = self.unstaged_tree.identify_column(event.x)
        item_id = self.unstaged_tree.identify_row(event.y)

        if not item_id:
            return

        # Get the file path from the first column
        values = self.unstaged_tree.item(item_id, "values")
        if not values or len(values) < 1:
            return

        file_text = values[0]
        # Extract filepath from "M  filepath" format
        filepath = file_text.split("  ", 1)[-1] if "  " in file_text else file_text

        if column == "#2":  # Stage column
            self._stage_file(filepath)
        elif column == "#3":  # Discard column
            self._discard_file(filepath)


    def _on_staged_click(self, event):
        """Handle clicks on unstage button in staged tree."""
        # Identify the row and column clicked
        region = self.staged_tree.identify("region", event.x, event.y)
        if region != "cell":
            return

        column = self.staged_tree.identify_column(event.x)
        item_id = self.staged_tree.identify_row(event.y)

        if not item_id:
            return

        # Get the file path from the first column
        values = self.staged_tree.item(item_id, "values")
        if not values or len(values) < 1:
            return

        file_text = values[0]
        # Extract filepath from "M  filepath" format
        filepath = file_text.split("  ", 1)[-1] if "  " in file_text else file_text

        if column == "#2":  # Unstage column
            self._unstage_file(filepath)

    def _unstage_file(self, filepath):
        """Unstage a file."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "reset", "HEAD", "--", filepath],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self.after(0, self._refresh_status)
                else:
                    self.after(0, lambda: messagebox.showerror("Error", f"Failed to unstage {filepath}: {result.stderr}"))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Error", f"Failed to unstage {filepath}: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _stage_all(self):
        """Stage all unstaged files."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "add", "."],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self.after(0, self._refresh_status)
                else:
                    self.after(0, lambda: messagebox.showerror("Error", f"Failed to stage all: {result.stderr}"))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Error", f"Failed to stage all: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _unstage_all(self):
        """Unstage all staged files."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "reset", "HEAD"],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=15,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self.after(0, self._refresh_status)
                else:
                    self.after(0, lambda: messagebox.showerror("Error", f"Failed to unstage all: {result.stderr}"))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Error", f"Failed to unstage all: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _stage_file(self, filepath):
        """Stage a file."""
        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                result = subprocess.run(
                    ["git", "add", "--", filepath],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self.after(0, self._refresh_status)
                else:
                    self.after(0, lambda: messagebox.showerror("Error", f"Failed to stage {filepath}: {result.stderr}"))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Error", f"Failed to stage {filepath}: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _discard_file(self, filepath):
        """Discard changes to a file."""
        if not messagebox.askyesno("Discard Changes", f"Discard all changes to {filepath}? This cannot be undone."):
            return

        def worker():
            try:
                from modules.tools.git import _no_window_kwargs
                tracked = subprocess.run(
                    ["git", "ls-files", "--error-unmatch", "--", filepath],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                command = (["git", "restore", "--worktree", "--", filepath]
                           if tracked.returncode == 0
                           else ["git", "clean", "-f", "--", filepath])
                result = subprocess.run(
                    command,
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self.after(0, self._refresh_status)
                else:
                    self.after(0, lambda: messagebox.showerror("Error", f"Failed to discard {filepath}: {result.stderr}"))
            except Exception as e:
                self.after(0, lambda: messagebox.showerror("Error", f"Failed to discard {filepath}: {e}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_close(self):
        """Handle window close."""
        self.destroy()

    def refresh(self):
        """Public method to trigger refresh from outside."""
        self._refresh_all()
