"""Main-window widget construction mixin for the Shai desktop GUI."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from modules.engine import agent_runtime as engine
from modules.ui.gui_theme import THEME
from modules.ui.gui_panels import ToolTip
from modules.ui.gui_dialogs import HelpDialog


class GuiBuilderMixin:
    """Build the main window widgets; behavior remains on the app controller."""

    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "TCombobox",
            fieldbackground=THEME["surface_alt"],
            background=THEME["button_bg"],
            foreground=THEME["fg"],
            arrowcolor=THEME["fg"],
            bordercolor=THEME["border"],
            lightcolor=THEME["surface_alt"],
            darkcolor=THEME["surface_alt"],
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", THEME["surface_alt"]), ("disabled", THEME["surface"])],
            background=[("readonly", THEME["button_bg"]), ("active", THEME["button_active"])],
            foreground=[("readonly", THEME["fg"]), ("disabled", THEME["muted"])],
            selectbackground=[("readonly", THEME["surface_alt"])],
            selectforeground=[("readonly", THEME["fg"])],
        )
        self.root.option_add("*TCombobox*Listbox.background", THEME["surface"])
        self.root.option_add("*TCombobox*Listbox.foreground", THEME["fg"])
        self.root.option_add("*TCombobox*Listbox.selectBackground", THEME["accent"])
        self.root.option_add("*TCombobox*Listbox.selectForeground", "#11111b")
        style.configure(
            "Shai.Horizontal.TProgressbar",
            troughcolor=THEME["surface"],
            background=THEME["accent"],
            bordercolor=THEME["border"],
            lightcolor=THEME["accent"],
            darkcolor=THEME["accent"],
            thickness=6,
        )
        style.layout(
            "ShAI.Vertical.TScrollbar",
            [
                (
                    "Vertical.Scrollbar.trough",
                    {
                        "sticky": "ns",
                        "children": [
                            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
                        ],
                    },
                )
            ],
        )
        style.configure(
            "ShAI.Vertical.TScrollbar",
            gripcount=0,
            background=THEME["button_bg"],
            darkcolor=THEME["button_bg"],
            lightcolor=THEME["button_bg"],
            troughcolor=THEME["surface"],
            bordercolor=THEME["surface"],
            relief="flat",
            width=10,
        )
        style.map(
            "ShAI.Vertical.TScrollbar",
            background=[("active", THEME["button_active"]), ("pressed", THEME["accent"])],
        )
        style.layout(
            "ShAI.Horizontal.TScrollbar",
            [
                (
                    "Horizontal.Scrollbar.trough",
                    {
                        "sticky": "ew",
                        "children": [
                            ("Horizontal.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
                        ],
                    },
                )
            ],
        )
        style.configure(
            "ShAI.Horizontal.TScrollbar",
            gripcount=0,
            background=THEME["button_bg"],
            darkcolor=THEME["button_bg"],
            lightcolor=THEME["button_bg"],
            troughcolor=THEME["surface"],
            bordercolor=THEME["surface"],
            relief="flat",
            width=8,
        )
        style.map(
            "ShAI.Horizontal.TScrollbar",
            background=[("active", THEME["button_active"]), ("pressed", THEME["accent"])],
        )
        # One shared dropdown style so every combobox in the top rows has
        # the same height as the adjacent buttons (Segoe UI 10 buttons
        # with pady 4 measure ~36px; a bare combobox is ~21px, hence the
        # extra vertical padding).
        style.configure("ShAI.TCombobox", font=("Segoe UI", 10), padding=(6, 7))

        # Top toolbar
        top = tk.Frame(self.root, bg=THEME["surface"], padx=10, pady=8)
        top.pack(fill="x")

        tk.Label(
            top, text="Mode:", bg=THEME["surface"], fg=THEME["muted"], font=("Segoe UI", 10, "bold")
        ).pack(side="left")
        self.mode_var = tk.StringVar(value=self.MODE_LABELS[self._mode])
        self.mode_combo = ttk.Combobox(
            top,
            textvariable=self.mode_var,
            values=list(self.MODE_LABELS.values()),
            state="readonly",
            width=21,
            style="ShAI.TCombobox",
        )
        self.mode_combo.pack(side="left", padx=(6, 12))
        self.mode_combo.bind("<<ComboboxSelected>>", self._on_mode_combo)
        ToolTip(self.mode_combo, "Switch mode: Ask (chat only), Read-Only (inspect), or Agent (tools)")

        self.settings_btn = tk.Button(
            top,
            cursor="hand2",
            text="⚙",
            command=self._open_settings_dialog,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10),
        )
        self.settings_btn.pack(side="right")
        ToolTip(self.settings_btn, "Configure provider API tokens (/settings)")

        self.project_btn = tk.Button(
            top,
            cursor="hand2",
            text="Project...",
            command=self._choose_project_dialog,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10),
        )
        self.project_btn.pack(side="right", padx=(0, 6))
        self._project_tooltip = ToolTip(self.project_btn, "Select working project folder (/project <path>)")

        # Workspace row, left to right: Chats dropdown (expands to fill
        # the row), "+" new-chat button, ✕ close-chat button, and on the
        # right edge the ☰ hamburger holding the workspace switcher.
        # Workspaces group project folders and every open tab is a
        # parallel chat bound to one folder; configuration lives in
        # ~/.shai/workspaces.json (modules.workspaces).
        tab_bar = tk.Frame(self.root, bg=THEME["surface"], padx=10, pady=4)
        tab_bar.pack(fill="x")
        self.chats_var = tk.StringVar(value="")
        self.chats_combo = ttk.Combobox(
            tab_bar,
            textvariable=self.chats_var,
            values=[],
            state="readonly",
            width=36,
            style="ShAI.TCombobox",
        )
        self.chats_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.chats_combo.bind("<<ComboboxSelected>>", self._on_chats_combo)
        ToolTip(self.chats_combo, "Switch open chat tab (● = busy)")
        # "+" new-chat button: left-click opens a tab in the current
        # folder; right-click opens a folder picker and a tab in the
        # chosen folder (which is also added to the active workspace).
        self.new_tab_btn = tk.Button(
            tab_bar,
            cursor="hand2",
            text="+",
            command=self._on_new_tab_clicked,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=10,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        self.new_tab_btn.pack(side="left", padx=(0, 4))
        self.new_tab_btn.bind(
            "<Button-3>",
            lambda _e=None: (self._add_folder_to_workspace_clicked(), "break")[1],
        )
        ToolTip(
            self.new_tab_btn,
            "New chat tab in this folder (Ctrl+T); right-click to choose another folder",
        )
        self.close_tab_btn = tk.Button(
            tab_bar,
            cursor="hand2",
            text="✕",
            command=self._on_close_active_tab_clicked,
            bg=THEME["button_bg"],
            fg=THEME["muted"],
            activebackground="#5c2b3d",
            activeforeground=THEME["error"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=10,
            pady=4,
            height=1,
            font=("Segoe UI", 10),
        )
        self.close_tab_btn.pack(side="left", padx=(0, 6))
        ToolTip(self.close_tab_btn, "Close the selected chat tab (Ctrl+W)")
        # Hamburger on the right edge: workspace switcher menu. Its label
        # shows the active workspace name (updated by _refresh_workspace_ui).
        self.workspace_menu_btn = tk.Button(
            tab_bar,
            cursor="hand2",
            text="☰",
            command=self._on_workspace_menu_clicked,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=10,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        self.workspace_menu_btn.pack(side="right")
        ToolTip(
            self.workspace_menu_btn,
            "Workspaces — switch workspace or add a folder to this workspace",
        )

        # Quick action bar
        actions = tk.Frame(self.root, bg=THEME["bg"], padx=10, pady=4)
        actions.pack(fill="x")
        self._action_buttons: list[tk.Button] = []

        # Left panel toggle button - icon only, opens/closes the Files/Worktree sidebar.
        self.left_panel_btn = tk.Button(
            actions,
            cursor="hand2",
            text="🗄",
            command=self._toggle_left_panel,
            bg=THEME["surface_alt"],
            fg=THEME["accent"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        self._action_buttons.append(self.left_panel_btn)
        self.left_panel_btn.pack(side="left", padx=(0, 5))
        ToolTip(self.left_panel_btn, "Toggle left panel (Files / Worktree)")

        reset_btn = tk.Button(
            actions,
            cursor="hand2",
            text="Reset",
            command=lambda: self._submit_text("/reset"),
            bg="#452432",
            fg=THEME["error"],
            activebackground="#5c2b3d",
            activeforeground=THEME["error"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        reset_btn.pack(side="right")
        ToolTip(reset_btn, "Clear conversation history and task plan (/reset)")
        self._action_buttons.append(reset_btn)

        self.help_btn = tk.Button(
            actions,
            cursor="hand2",
            text="?",
            command=lambda: HelpDialog(self.root),
            bg=THEME["surface_alt"],
            fg=THEME["muted"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        self.help_btn.pack(side="right", padx=(0, 5))
        ToolTip(self.help_btn, "Show available commands")
        self._action_buttons.append(self.help_btn)

        # Auto-approve toggle button (YES_TO_ALL): lets the agent run every
        # tool action without per-action approval prompts. Off by default.
        # Icon-only: 🔓 = on (green), 🔒 = off. No text label.
        self.autoapprove_var = tk.BooleanVar(value=bool(engine.YES_TO_ALL))
        self.autoapprove_btn = tk.Button(
            actions,
            cursor="hand2",
            text="🔓" if self.autoapprove_var.get() else "🔒",
            command=self._toggle_autoapprove,
            bg="#a6e3a1" if self.autoapprove_var.get() else THEME["surface_alt"],
            fg="#11111b" if self.autoapprove_var.get() else THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI", 10, "bold"),
        )
        self.autoapprove_btn.pack(side="right", padx=(0, 5))
        self._autoapprove_tooltip = ToolTip(
            self.autoapprove_btn,
            "Auto-approve mode: ON — every tool action is allowed without a prompt"
            if self.autoapprove_var.get()
            else "Auto-approve mode: OFF — each tool action asks for approval",
        )
        self._action_buttons.append(self.autoapprove_btn)

        # Attach files/images/folders button: opens a file picker and inserts
        # the chosen paths into the prompt input. Disabled when the current
        # model reports no non-text supported_input_types (e.g. no image),
        # with a tooltip explaining why.
        self.attach_btn = tk.Button(
            actions,
            cursor="hand2",
            text="📁",
            command=self._on_attach_clicked,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=4,
            height=1,
            font=("Segoe UI Emoji", 11),
        )
        self.attach_btn.pack(side="right", padx=(0, 5))
        self._attach_tooltip = ToolTip(
            self.attach_btn,
            "Attach files or images to the chat (disabled: current model does not support file/image input)",
        )
        self._action_buttons.append(self.attach_btn)

        # Main container for sidebar + content
        self.main_container = tk.Frame(self.root, bg=THEME["bg"])
        self.main_container.pack(fill="both", expand=True)

        # Left sidebar (File Explorer / Worktree Panel) - initially hidden
        # Use 320 width to accommodate both panels
        self.sidebar_frame = tk.Frame(self.main_container, bg=THEME["surface"], width=320)
        self.sidebar_frame.pack(side="left", fill="y")
        self.sidebar_frame.pack_propagate(False)  # Maintain width
        self.sidebar_frame.pack_forget()  # Hide initially

        # Sidebar header with Files/Worktree mode switcher
        self.sidebar_header = tk.Frame(self.sidebar_frame, bg=THEME["surface_alt"])
        self.sidebar_header.pack(fill="x")

        self.sidebar_files_btn = tk.Button(
            self.sidebar_header,
            cursor="hand2",
            text="📁",
            command=lambda: self._set_sidebar_mode("files"),
            bg=THEME["surface_alt"],
            fg=THEME["accent"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=3,
            height=1,
            font=("Segoe UI Emoji", 11),
        )
        self.sidebar_files_btn.pack(side="left")
        ToolTip(self.sidebar_files_btn, "Files panel")

        self.sidebar_worktree_btn = tk.Button(
            self.sidebar_header,
            cursor="hand2",
            text="🌳",
            command=lambda: self._set_sidebar_mode("worktree"),
            bg=THEME["surface_alt"],
            fg=THEME["accent"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=8,
            pady=3,
            height=1,
            font=("Segoe UI Emoji", 11),
        )
        self.sidebar_worktree_btn.pack(side="left")
        ToolTip(self.sidebar_worktree_btn, "Worktree panel")

        # Sidebar content container (holds FileExplorer or WorktreeSidebarPanel)
        self.sidebar_content = tk.Frame(self.sidebar_frame, bg=THEME["surface"])
        self.sidebar_content.pack(fill="both", expand=True)

        # Right main content area
        self.content_frame = tk.Frame(self.main_container, bg=THEME["bg"])
        self.content_frame.pack(side="left", fill="both", expand=True)

        # Transcript area (now in content_frame)
        self.transcript_frame = tk.Frame(self.content_frame, bg=THEME["bg"], padx=10, pady=4)
        self.transcript_frame.pack(fill="both", expand=True)
        transcript_frame = self.transcript_frame

        self.transcript_scrollbar = ttk.Scrollbar(
            transcript_frame,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
        )
        self.transcript_scrollbar.pack(side="right", fill="y")

        self.transcript = tk.Text(
            transcript_frame,
            wrap="word",
            state="disabled",
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 10),
            yscrollcommand=self.transcript_scrollbar.set,
        )
        self.transcript.pack(side="left", fill="both", expand=True)
        self.transcript_scrollbar.config(command=self.transcript.yview)
        self._bind_transcript_scroll(self.transcript)
        self.transcript.bind("<Configure>", self._on_transcript_configure, add="+")
        self.root.bind_all("<MouseWheel>", self._on_global_mousewheel, add="+")
        self.root.bind_all("<Button-4>", self._on_global_mousewheel, add="+")
        self.root.bind_all("<Button-5>", self._on_global_mousewheel, add="+")
        self.transcript.tag_config(
            "user",
            foreground=THEME["user"],
            background="#1c332b",
            font=("Segoe UI", 10, "bold"),
            lmargin1=72,
            lmargin2=72,
            rmargin=12,
            spacing1=5,
            spacing3=5,
        )
        self.transcript.tag_config(
            "assistant",
            foreground=THEME["fg"],
            background="#1e2238",
            font=("Segoe UI", 10),
            lmargin1=10,
            lmargin2=10,
            rmargin=48,
            spacing1=2,
            spacing3=2,
        )
        self.transcript.tag_config(
            "assistant_header",
            foreground=THEME["assistant"],
            background="#1e2238",
            font=("Segoe UI", 8, "bold"),
            lmargin1=10,
            rmargin=48,
            spacing1=6,
        )
        self.transcript.tag_config("bubble_hidden", elide=True)
        self.transcript.tag_config("bubble_right", justify="right", rmargin=10, spacing1=4, spacing3=4)
        self.transcript.tag_config("bubble_left", justify="left", lmargin1=10, spacing1=4, spacing3=4)
        self.transcript.tag_config("system", foreground=THEME["system"])
        self.transcript.tag_config("tool", foreground=THEME["tool"])
        self.transcript.tag_config("tool_header", foreground=THEME["tool"], font=("Consolas", 10, "bold"))
        self.transcript.tag_config("md_bold", font=("Segoe UI", 10, "bold"))
        self.transcript.tag_config("md_italic", font=("Segoe UI", 10, "italic"))
        self.transcript.tag_config(
            "md_code", background="#282a3e", foreground="#f9e2af", font=("Consolas", 9)
        )
        self.transcript.tag_config("md_link", foreground=THEME["accent"], underline=True)
        self.transcript.tag_config(
            "md_h1", foreground=THEME["accent"], font=("Segoe UI", 12, "bold"), spacing1=6, spacing3=3
        )
        self.transcript.tag_config(
            "md_h2", foreground=THEME["accent"], font=("Segoe UI", 11, "bold"), spacing1=5, spacing3=2
        )
        self.transcript.tag_config(
            "md_h3", foreground="#b4befe", font=("Segoe UI", 10, "bold"), spacing1=4, spacing3=2
        )
        self.transcript.tag_config(
            "md_quote", foreground=THEME["muted"], font=("Segoe UI", 10, "italic")
        )
        self.transcript.tag_config(
            "code", background="#11111b", foreground=THEME["fg"], font=("Consolas", 9),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config(
            "code_header", background="#1e2030", foreground=THEME["accent"], font=("Consolas", 9, "bold"),
            lmargin1=8, lmargin2=8, rmargin=10, spacing1=4, spacing3=2,
        )
        self.transcript.tag_config(
            "diff_file", background="#1e2030", foreground=THEME["accent"], font=("Consolas", 9, "bold"),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config(
            "diff_hunk", background="#1b2432", foreground="#94e2d5", font=("Consolas", 9, "bold"),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config(
            "diff_add", background="#193326", foreground="#a6e3a1", font=("Consolas", 9),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config(
            "diff_del", background="#3b1e28", foreground="#f38ba8", font=("Consolas", 9),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config(
            "diff_ctx", background="#11111b", foreground="#bac2de", font=("Consolas", 9),
            lmargin1=10, lmargin2=10, rmargin=10,
        )
        self.transcript.tag_config("warning", foreground=THEME["warning"])
        self.transcript.tag_config("error", foreground=THEME["error"])
        self.transcript.tag_config("ansi_bold", font=("Consolas", 10, "bold"))
        self.transcript.tag_config("ansi_dim", foreground=THEME["muted"])
        self.transcript.tag_config("ansi_underline", underline=True)
        for code, color in self.ANSI_FG_COLORS.items():
            self.transcript.tag_config(f"ansi_fg_{code}", foreground=color)
        for code, color in self.ANSI_BG_COLORS.items():
            self.transcript.tag_config(f"ansi_bg_{code}", background=color)

        # Current task list (shown above context meter & input when active)
        self.task_panel = tk.Frame(
            self.content_frame, bg=THEME["surface"], padx=10, pady=5, highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        self.task_header_var = tk.StringVar(value="Tasks")
        tk.Label(
            self.task_panel,
            textvariable=self.task_header_var,
            bg=THEME["surface"],
            fg=THEME["accent"],
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(fill="x")

        # Scrollable task items frame (canvas + scrollbar)
        self.task_canvas = tk.Canvas(
            self.task_panel,
            bg=THEME["surface"],
            highlightthickness=0,
            height=75,  # Initial height for ~2-3 items
        )
        self.task_scrollbar = ttk.Scrollbar(
            self.task_panel,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
            command=self.task_canvas.yview,
        )
        self.task_canvas.configure(yscrollcommand=self.task_scrollbar.set)

        self.task_items_frame = tk.Frame(self.task_canvas, bg=THEME["surface"])
        self.task_canvas_window = self.task_canvas.create_window(
            (0, 0), window=self.task_items_frame, anchor="nw"
        )

        # Bind events for scrolling
        self.task_items_frame.bind("<Configure>", self._on_task_items_configure)
        self.task_canvas.bind("<Configure>", self._on_task_canvas_configure)
        self.task_canvas.bind("<Enter>", lambda e: self.task_canvas.bind_all("<MouseWheel>", self._on_task_mousewheel))
        self.task_canvas.bind("<Leave>", lambda e: self.task_canvas.unbind_all("<MouseWheel>"))

        # Pack canvas (scrollbar will be shown/hidden dynamically)
        self.task_canvas.pack(fill="x", pady=(2, 0))

        # Message queue panel (shown below task list when messages are queued)
        self.queue_panel = tk.Frame(
            self.content_frame, bg=THEME["surface"], padx=10, pady=5, highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        queue_header_frame = tk.Frame(self.queue_panel, bg=THEME["surface"])
        queue_header_frame.pack(fill="x")
        self.queue_header_var = tk.StringVar(value="Message Queue")
        tk.Label(
            queue_header_frame,
            textvariable=self.queue_header_var,
            bg=THEME["surface"],
            fg=THEME["accent"],
            font=("Segoe UI", 8, "bold"),
            anchor="w",
        ).pack(side="left")
        # Queue control buttons
        self.queue_clear_btn = tk.Button(
            queue_header_frame,
            cursor="hand2",
            text="Clear",
            command=self._clear_message_queue,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 7),
        )
        self.queue_clear_btn.pack(side="right", padx=(4, 0))
        ToolTip(self.queue_clear_btn, "Clear all queued messages")
        self.queue_send_all_btn = tk.Button(
            queue_header_frame,
            cursor="hand2",
            text="Send All",
            command=self._send_all_queued,
            bg=THEME["accent"],
            fg="#11111b",
            activebackground="#b4befe",
            activeforeground="#11111b",
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 7, "bold"),
        )
        self.queue_send_all_btn.pack(side="right", padx=(4, 0))
        ToolTip(self.queue_send_all_btn, "Send all queued messages sequentially")

        # Scrollable queue items frame (canvas + scrollbar)
        self.queue_canvas = tk.Canvas(
            self.queue_panel,
            bg=THEME["surface"],
            highlightthickness=0,
            height=50,  # Initial height for ~1-2 items
        )
        self.queue_scrollbar = ttk.Scrollbar(
            self.queue_panel,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
            command=self.queue_canvas.yview,
        )
        self.queue_canvas.configure(yscrollcommand=self.queue_scrollbar.set)

        self.queue_items_frame = tk.Frame(self.queue_canvas, bg=THEME["surface"])
        self.queue_canvas_window = self.queue_canvas.create_window(
            (0, 0), window=self.queue_items_frame, anchor="nw"
        )

        # Bind events for scrolling
        self.queue_items_frame.bind("<Configure>", self._on_queue_items_configure)
        self.queue_canvas.bind("<Configure>", self._on_queue_canvas_configure)
        self.queue_canvas.bind("<Enter>", lambda e: self.queue_canvas.bind_all("<MouseWheel>", self._on_queue_mousewheel))
        self.queue_canvas.bind("<Leave>", lambda e: self.queue_canvas.unbind_all("<MouseWheel>"))

        # Pack canvas (scrollbar will be shown/hidden dynamically)
        self.queue_canvas.pack(fill="x", pady=(2, 0))

        # Context window meter (above prompt input box)
        self.context_bar = tk.Frame(self.content_frame, bg=THEME["bg"], padx=10, pady=2)
        self.context_bar.pack(fill="x")
        self.context_var = tk.StringVar(value="Context: —")
        tk.Label(
            self.context_bar,
            textvariable=self.context_var,
            bg=THEME["bg"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(side="left")
        self.context_progress = ttk.Progressbar(
            self.context_bar,
            style="Shai.Horizontal.TProgressbar",
            orient="horizontal",
            mode="determinate",
            maximum=100,
            length=120,
        )
        self.context_progress.pack(side="left", fill="x", expand=True, padx=(10, 0))

        # Provider & Model selector bar (right above prompt input box)
        model_bar = tk.Frame(self.content_frame, bg=THEME["bg"], padx=10, pady=2)
        model_bar.pack(fill="x")
        tk.Label(
            model_bar, text="Provider:", bg=THEME["bg"], fg=THEME["muted"], font=("Segoe UI", 8)
        ).pack(side="left")
        self.provider_var = tk.StringVar(
            value=engine.PROVIDER if engine.PROVIDER in self.PROVIDERS else list(self.PROVIDERS)[0]
        )
        self.provider_combo = ttk.Combobox(
            model_bar,
            textvariable=self.provider_var,
            values=list(self.PROVIDERS),
            state="readonly",
            width=12,
        )
        self.provider_combo.pack(side="left", padx=(4, 8))
        self.provider_combo.bind("<<ComboboxSelected>>", self._on_provider_combo)
        ToolTip(self.provider_combo, "Select AI provider")

        tk.Label(
            model_bar, text="Model:", bg=THEME["bg"], fg=THEME["muted"], font=("Segoe UI", 8)
        ).pack(side="left")
        self.model_var = tk.StringVar(value=engine.MODEL or "")
        self.model_combo = ttk.Combobox(
            model_bar,
            textvariable=self.model_var,
            values=[engine.MODEL] if engine.MODEL else [],
            state="readonly",
            postcommand=self._ensure_models_loaded_for_dropdown,
        )
        self.model_combo.pack(side="left", fill="x", expand=True, padx=(4, 0))
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_combo)
        self.model_combo.bind("<Return>", self._on_model_combo)
        ToolTip(self.model_combo, "Select model for the active provider")
        self._models_cache: dict[str, list[str]] = {}
        self._models_loading_for: str | None = None

        # Input area
        self.input_frame = tk.Frame(self.content_frame, bg=THEME["bg"], padx=10, pady=6)
        self.input_frame.pack(fill="x")
        input_frame = self.input_frame

        self.send_btn = tk.Button(
            input_frame,
            cursor="hand2",
            text="Send",
            command=self._on_send_clicked,
            bg=THEME["accent"],
            fg="#11111b",
            activebackground="#b4befe",
            activeforeground="#11111b",
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=16,
            pady=12,
            font=("Segoe UI", 10, "bold"),
        )
        self.send_btn.pack(side="right")
        self._send_tooltip = ToolTip(self.send_btn, "Send message (Enter; Shift+Enter for newline)")

        self.mic_cont_btn = tk.Button(
            input_frame,
            cursor="hand2",
            text="🎤",
            command=self._on_mic_cont_clicked,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            activebackground=THEME["border"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=10,
            pady=12,
            font=("Segoe UI", 10, "bold"),
        )
        self.mic_cont_btn.pack(side="right", padx=(0, 6))
        self._mic_cont_tooltip = ToolTip(
            self.mic_cont_btn,
            "Continuous listening — auto-sends on pause (Ctrl+M)",
        )

        self.input_box = tk.Text(
            input_frame,
            width=1,
            height=3,
            wrap="word",
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            padx=8,
            pady=6,
            font=("Segoe UI", 10),
        )
        self.input_box.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.input_box.bind("<Return>", self._on_enter_key)
        self.input_box.bind("<Up>", self._on_history_up)
        self.input_box.bind("<Down>", self._on_history_down)
        self.input_box.bind("<Control-BackSpace>", self._on_ctrl_backspace)
        self.input_box.focus_set()

        # Status bar
        status_bar = tk.Frame(self.root, bg=THEME["surface"], padx=10, pady=4)
        status_bar.pack(fill="x")
        self.status_var = tk.StringVar(value="Idle")
        tk.Label(
            status_bar,
            textvariable=self.status_var,
            bg=THEME["surface"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
