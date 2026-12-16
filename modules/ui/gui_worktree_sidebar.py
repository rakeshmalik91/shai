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


class WorktreeSidebarPanel(tk.Frame):
    """Git worktree panel embedded in the main window (right sidebar)."""

    def __init__(self, parent, engine_ref):
        super().__init__(parent, bg=THEME["bg"])
        self.engine = engine_ref

        # Main container
        main = tk.Frame(self, bg=THEME["bg"], padx=8, pady=8)
        main.pack(fill="both", expand=True)

        # Toolbar
        toolbar = tk.Frame(main, bg=THEME["surface"])
        toolbar.pack(fill="x", pady=(0, 8))

        # Second row for Commit and Push buttons
        action_row = tk.Frame(toolbar, bg=THEME["surface"])
        action_row.pack(fill="x", pady=(4, 0))

        self.commit_btn = tk.Button(
            action_row,
            cursor="hand2",
            text="Commit",
            command=lambda: self.engine.handle_command("/commit"),
            bg=THEME["surface_alt"],
            fg=THEME["muted"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=2,
            font=("Segoe UI", 8),
        )
        self.commit_btn.pack(side="left", padx=(8, 0))
        ToolTip(self.commit_btn, "Stage and commit changes (/commit)")

        self.push_btn = tk.Button(
            action_row,
            cursor="hand2",
            text="Push",
            command=lambda: self.engine.handle_command("/push"),
            bg=THEME["surface_alt"],
            fg=THEME["muted"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=2,
            font=("Segoe UI", 8),
        )
        self.push_btn.pack(side="left", padx=(8, 0))
        ToolTip(self.push_btn, "Push commits to remote (/push)")

        # Branch/upstream label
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

        # Three sections container - use grid for equal height distribution
        sections_frame = tk.Frame(main, bg=THEME["bg"])
        sections_frame.pack(fill="both", expand=True)
        sections_frame.grid_rowconfigure(0, weight=1)
        sections_frame.grid_rowconfigure(1, weight=1)
        sections_frame.grid_rowconfigure(2, weight=1)
        sections_frame.grid_columnconfigure(0, weight=1)

        # Section 1: Latest Commits
        self.commits_frame = self._create_section(
            sections_frame, "Latest Commits", "\U0001f4dc"
        )
        self.commits_frame.grid(row=0, column=0, sticky="nsew", pady=(0, 4))

        # Section 2: Staged Files
        self.staged_frame = self._create_section(
            sections_frame,
            "Staged Files",
            "\u2705",
            columns=("file", "unstage"),
            actions=[("Unstage All", self._unstage_all)],
        )
        self.staged_frame.grid(row=1, column=0, sticky="nsew", pady=(0, 4))

        # Section 3: Unstaged Files
        self.unstaged_frame = self._create_section(
            sections_frame,
            "Unstaged Files",
            "\U0001f4dd",
            columns=("file", "stage", "discard"),
            actions=[("Stage All", self._stage_all), ("Discard All", self._discard_all)],
        )
        self.unstaged_frame.grid(row=2, column=0, sticky="nsew")

        # Store tree references
        self.commits_tree = self.commits_frame.tree
        self.staged_tree = self.staged_frame.tree
        self.unstaged_tree = self.unstaged_frame.tree

        # Bind click on unstage column
        self.staged_tree.bind("<Button-1>", self._on_staged_click)
        # Bind click on stage/discard columns
        self.unstaged_tree.bind("<Button-1>", self._on_unstaged_click)

        # Initial load
        self._refresh_all()

        # Start auto-refresh timer (20 seconds)
        self._refresh_timer = None
        self._start_auto_refresh()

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
        self._refresh_all()
        # Reschedule for next 20 seconds
        self._refresh_timer = self.after(20000, self._auto_refresh_callback)

    def close(self):
        """Close the worktree panel and stop auto-refresh."""
        self._stop_auto_refresh()
        self.destroy()

    def set_action_buttons_state(self, state: str):
        """Enable or disable the commit and push buttons."""
        if hasattr(self, "commit_btn") and self.commit_btn.winfo_exists():
            self.commit_btn.config(state=state)
        if hasattr(self, "push_btn") and self.push_btn.winfo_exists():
            self.push_btn.config(state=state)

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
                    command=command,
                    bg=THEME["surface_alt"],
                    fg=THEME["muted"],
                    activebackground=THEME["button_active"],
                    activeforeground=THEME["fg"],
                    disabledforeground=THEME["muted"],
                    relief="flat",
                    padx=8,
                    pady=2,
                    font=("Segoe UI", 8),
                    cursor="hand2",
                )
                btn.pack(side="right", padx=(0, 8))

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
        # Disable hover/active highlight on headings
        style.map(
            "Worktree.Treeview.Heading",
            background=[("active", THEME["bg"]), ("pressed", THEME["bg"])],
            foreground=[("active", THEME["fg"]), ("pressed", THEME["fg"])],
            relief=[("active", "flat"), ("pressed", "flat")],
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
            if "unstage" in columns:
                tree.heading("unstage", text="−")
                tree.column("unstage", width=34, minwidth=34, stretch=False, anchor="center")
            if "stage" in columns:
                tree.heading("stage", text="+")
                tree.column("stage", width=34, minwidth=34, stretch=False, anchor="center")
            if "discard" in columns:
                tree.heading("discard", text="×")
                tree.column("discard", width=34, minwidth=34, stretch=False, anchor="center")
        else:
            # Simple treeview (for commits)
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
            self.unstaged_tree.insert("", "end", values=("(none)", "", ""))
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
                staged_files.append((f"{status[0]}  {filepath}", filepath))
            if status[1] != " ":
                unstaged_files.append((f"{status[1]}  {filepath}", filepath))

        if not staged_files:
            self.staged_tree.insert("", "end", values=("(none)", ""))
        else:
            for display, filepath in staged_files:
                self.staged_tree.insert("", "end", values=(display, "−"), tags=(filepath,))

        if not unstaged_files:
            self.unstaged_tree.insert("", "end", values=("(none)", "", ""))
        else:
            for display, filepath in unstaged_files:
                self.unstaged_tree.insert("", "end", values=(display, "+", "×"), tags=(filepath,))

    def _on_staged_click(self, event):
        """Handle click on staged tree - check if unstage column was clicked."""
        region = self.staged_tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        column = self.staged_tree.identify_column(event.x)
        if column != "#2":  # unstage column
            return
        item = self.staged_tree.identify_row(event.y)
        if not item:
            return
        tags = self.staged_tree.item(item, "tags")
        if tags:
            filepath = tags[0]
            self._unstage_file(filepath)

    def _unstage_file(self, filepath):
        """Unstage a single file."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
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
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Unstage failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Unstage error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _unstage_all(self):
        """Unstage all staged files."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
                result = subprocess.run(
                    ["git", "reset", "HEAD"],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Unstage all failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Unstage all error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _on_unstaged_click(self, event):
        """Handle click on unstaged tree - check if stage or discard column was clicked."""
        region = self.unstaged_tree.identify("region", event.x, event.y)
        if region != "cell":
            return
        column = self.unstaged_tree.identify_column(event.x)
        item = self.unstaged_tree.identify_row(event.y)
        if not item:
            return
        tags = self.unstaged_tree.item(item, "tags")
        if not tags:
            return
        filepath = tags[0]
        if column == "#2":  # stage column
            self._stage_file(filepath)
        elif column == "#3":  # discard column
            self._discard_file(filepath)

    def _stage_file(self, filepath):
        """Stage a single file."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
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
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Stage failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Stage error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _discard_file(self, filepath):
        """Discard changes to a single file."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
                result = subprocess.run(
                    ["git", "checkout", "--", filepath],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Discard failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Discard error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _stage_all(self):
        """Stage all unstaged files."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
                result = subprocess.run(
                    ["git", "add", "."],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Stage all failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Stage all error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _discard_all(self):
        """Discard all unstaged changes."""
        import subprocess
        from modules.tools.git import _no_window_kwargs

        def worker():
            try:
                result = subprocess.run(
                    ["git", "checkout", "--", "."],
                    cwd=engine.ROOT,
                    capture_output=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=10,
                    **_no_window_kwargs(),
                )
                if result.returncode == 0:
                    self._schedule_ui(self._refresh_status)
                else:
                    self._schedule_ui(lambda err=result.stderr: self._show_error(f"Discard all failed: {err}"))
            except Exception as e:
                self._schedule_ui(lambda err=e: self._show_error(f"Discard all error: {err}"))

        threading.Thread(target=worker, daemon=True).start()

    def _show_error(self, message):
        """Show error message in status trees."""
        self.staged_tree.delete(*self.staged_tree.get_children())
        self.staged_tree.insert("", "end", values=(message, ""))

    def refresh(self):
        """Public method to trigger refresh from outside."""
        self._refresh_all()


