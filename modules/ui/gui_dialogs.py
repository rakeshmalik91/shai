"""Dialogs and interaction adapters for the Shai desktop GUI."""
from __future__ import annotations
import json
import os
import pathlib
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from modules.ollama_manager import (
    DEFAULT_BASE_URL,
    DEFAULT_MODELS_DIR,
    OLLAMA_EXE,
    OllamaManager,
    _default_manager,
    download_ollama_binary,
    resolve_ollama_binary,
)
from modules.ui.gui_theme import THEME
from modules.logging_config import get_logger
from modules.engine import agent_runtime as engine
from modules.engine.interaction import InteractionHandler
from modules.commands.help import HELP_TEXT
from modules.provider_selection import PROVIDERS, get_available_models
from modules.ui.gui_window_utils import center_window
from modules.ui.popups import is_popups_disabled
from modules.ui.speech import (
    format_wake_words,
    normalize_wake_words,
    play_speech_cue,
)
from modules.ui.gui_tokens import (
    apply_token_env_vars, get_token_env_specs,
    persist_windows_user_env_vars, save_token_store,
)
LOGGER = get_logger("shai.gui")
_OLLAMA_FALLBACK_DL_STATE: dict | None = None

class GuiInteractionHandler(InteractionHandler):
    """Thread-safe InteractionHandler that prompts via Tkinter modal dialogs."""

    def __init__(self, ui_call, root=None, sound_enabled=True):
        """ui_call(fn) executes fn on the Tk main thread and returns its result."""
        self._ui_call = ui_call
        self._root = root
        self._sound_enabled = bool(sound_enabled)

    def confirm_action(
        self, prompt: str, category: str | None = None, tool: str | None = None
    ) -> bool:
        if is_popups_disabled():
            return False
        def _ask():
            if self._sound_enabled:
                play_speech_cue("alert", enabled=True)
            dialog = _ChoiceDialog(
                title="ShAI — Confirm Action",
                message=prompt.strip(),
                buttons=[
                    ("Yes", "yes"),
                    ("Yes to All", "all"),
                    ("No", "no"),
                ],
                default="no",
            )
            return dialog.result

        answer = self._ui_call(_ask)
        if answer == "all":
            settings = engine.load_approval_settings()
            settings["all"] = True
            engine.save_approval_settings(settings)
            return True
        return answer == "yes"

    def confirm_risky_action(
        self, prompt: str, category: str | None = None, tool: str | None = None
    ) -> bool:
        if is_popups_disabled():
            return False
        def _ask():
            if self._sound_enabled:
                play_speech_cue("alert", enabled=True)
            return messagebox.askyesno(
                "ShAI — Risky Action Confirmation", prompt.strip(), parent=self._root
            )

        return bool(self._ui_call(_ask))

    def select_choice(
        self, prompt: str, choices: list[str], default: str | None = None
    ) -> str:
        if is_popups_disabled():
            return default or "deny"
        def _ask():
            buttons = [(c, c) for c in choices] if choices else [("OK", default or "")]
            dialog = _ChoiceDialog(
                title="ShAI — Select Option",
                message=prompt.strip(),
                buttons=buttons,
                default=default,
            )
            return dialog.result or (default or "")

        return self._ui_call(_ask) or "deny"

    def confirm_os_command(self, preview: str) -> bool:
        if is_popups_disabled():
            return False
        def _ask():
            if self._sound_enabled:
                play_speech_cue("alert", enabled=True)
            return messagebox.askyesno(
                "ShAI — OS Command Approval",
                f"Run this exact command?\n\n{preview}",
                parent=self._root,
            )

        return bool(self._ui_call(_ask))

    def request_os_command_permission(
        self, command: str, subcommand: str | None = None
    ) -> str:
        if is_popups_disabled():
            return "deny"
        executable = command.split(None, 1)[0] if command.strip() else command

        def _ask():
            buttons = [
                ("Allow once", "once"),
                (f"Allow command ({executable})", "command"),
            ]
            if subcommand:
                buttons.append((f"Allow subcommand ({executable} {subcommand})", "subcommand"))
            buttons.extend([
                ("Allow exact command", "exact"),
                ("Deny", "deny"),
            ])
            dialog = _ChoiceDialog(
                title="ShAI — Command Permission",
                message=f"Command approval required:\n\n{command}",
                buttons=buttons,
                default="deny",
            )
            return dialog.result or "deny"

        return self._ui_call(_ask) or "deny"

    def request_command_whitelist(self, command: str) -> bool:
        if is_popups_disabled():
            return False
        def _ask():
            return messagebox.askyesno(
                "ShAI — Allowlist Command",
                f"Command is not in command_config.json's allowed_commands:\n\n{command}\n\n"
                "Allow this executable in future?",
                parent=self._root,
            )

        return bool(self._ui_call(_ask))


class _ChoiceDialog(tk.Toplevel):
    """Simple modal button-choice dialog."""

    def __init__(self, title: str, message: str, buttons: list[tuple[str, str]], default=None):
        super().__init__()
        self.title(title)
        self.configure(bg=THEME["bg"])
        self.resizable(False, False)
        self.result = default
        if is_popups_disabled():
            self.destroy()
            return

        frame = tk.Frame(self, bg=THEME["bg"], padx=16, pady=14)
        frame.pack(fill="both", expand=True)

        msg = tk.Label(
            frame,
            text=message,
            bg=THEME["bg"],
            fg=THEME["fg"],
            justify="left",
            wraplength=460,
            font=("Segoe UI", 10),
        )
        msg.pack(anchor="w", pady=(0, 12))

        btn_frame = tk.Frame(frame, bg=THEME["bg"])
        btn_frame.pack(fill="x")
        for label, value in buttons:
            btn = tk.Button(
                btn_frame,
                cursor="hand2",
                text=label,
                command=lambda v=value: self._choose(v),
                bg=THEME["button_bg"],
                fg=THEME["fg"],
                activebackground=THEME["button_active"],
                activeforeground=THEME["fg"],
                relief="flat",
                padx=10,
                pady=5,
                font=("Segoe UI", 9),
            )
            btn.pack(side="left", padx=(0, 6))

        self.protocol("WM_DELETE_WINDOW", lambda: self._choose(default))
        self.grab_set()
        self.transient()
        self.wait_window(self)

    def _choose(self, value):
        self.result = value
        self.destroy()


class HelpDialog(tk.Toplevel):
    """Modal dialog showing help text."""

    def __init__(self, parent):
        super().__init__(parent)
        if is_popups_disabled():
            self.destroy()
            return
        self.title("ShAI — Help")
        self.configure(bg=THEME["bg"])
        self.geometry("600x500")
        self.minsize(480, 380)

        container = tk.Frame(self, bg=THEME["bg"], padx=14, pady=12)
        container.pack(fill="both", expand=True)

        # Title
        title_label = tk.Label(
            container,
            text="ShAI Commands & Usage",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 12, "bold"),
        )
        title_label.pack(anchor="w", pady=(0, 10))

        # Scrollable text area
        text_frame = tk.Frame(container, bg=THEME["bg"])
        text_frame.pack(fill="both", expand=True)

        self.text_widget = tk.Text(
            text_frame,
            wrap="word",
            bg=THEME["surface"],
            fg=THEME["fg"],
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 9),
            state="disabled",
        )
        self.text_widget.pack(side="left", fill="both", expand=True)

        scrollbar = ttk.Scrollbar(
            text_frame,
            orient="vertical",
            style="ShAI.Vertical.TScrollbar",
            command=self.text_widget.yview,
        )
        scrollbar.pack(side="right", fill="y")
        self.text_widget.config(yscrollcommand=scrollbar.set)

        # Insert help text
        self.text_widget.config(state="normal")
        self.text_widget.insert("1.0", HELP_TEXT)
        self.text_widget.config(state="disabled")

        # Close button
        btn_frame = tk.Frame(container, bg=THEME["bg"])
        btn_frame.pack(fill="x", pady=(12, 0))
        close_btn = tk.Button(
            btn_frame,
            cursor="hand2",
            text="Close",
            command=self.destroy,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=16,
            pady=6,
            font=("Segoe UI", 9),
        )
        close_btn.pack(side="right")

        self.grab_set()
        self.transient(parent)
        self._center_on_parent(parent)
        self.wait_window(self)

    def _center_on_parent(self, parent):
        """Center this dialog on the parent window, offset slightly to the left."""
        self.update_idletasks()
        parent_x = parent.winfo_rootx()
        parent_y = parent.winfo_rooty()
        parent_w = parent.winfo_width()
        parent_h = parent.winfo_height()
        self_w = self.winfo_width()
        self_h = self.winfo_height()
        x = parent_x + (parent_w - self_w) // 2 - 150
        y = parent_y + (parent_h - self_h) // 2
        self.geometry(f"+{x}+{y}")


class ModelPickerDialog(tk.Toplevel):
    """Dialog to choose a provider and model without blocking the UI."""

    def __init__(self, parent, current_provider: str, current_model: str):
        super().__init__(parent)
        self.title("ShAI — Select Provider & Model")
        self.configure(bg=THEME["bg"])
        self.geometry("540x480")
        self.minsize(440, 380)
        self.selected: tuple[str, str] | None = None
        self._all_models: list[str] = []
        if is_popups_disabled():
            self.destroy()
            return

        container = tk.Frame(self, bg=THEME["bg"], padx=14, pady=12)
        container.pack(fill="both", expand=True)

        # Provider row
        prov_row = tk.Frame(container, bg=THEME["bg"])
        prov_row.pack(fill="x", pady=(0, 8))
        tk.Label(
            prov_row, text="Provider:", bg=THEME["bg"], fg=THEME["fg"], font=("Segoe UI", 10)
        ).pack(side="left")

        self.provider_var = tk.StringVar(
            value=current_provider if current_provider in PROVIDERS else list(PROVIDERS)[0]
        )
        provider_combo = ttk.Combobox(
            prov_row,
            textvariable=self.provider_var,
            values=list(PROVIDERS),
            state="readonly",
            width=22,
        )
        provider_combo.pack(side="left", padx=8)

        self.load_btn = tk.Button(
            prov_row,
            cursor="hand2",
            text="Load Models",
            command=self._load_models,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            disabledforeground=THEME["muted"],
            relief="flat",
            padx=10,
            pady=4,
        )
        self.load_btn.pack(side="left")

        self.status_label = tk.Label(
            prov_row, text="", bg=THEME["bg"], fg=THEME["muted"], font=("Segoe UI", 9)
        )
        self.status_label.pack(side="left", padx=8)

        # Filter row
        filter_row = tk.Frame(container, bg=THEME["bg"])
        filter_row.pack(fill="x", pady=(0, 6))
        tk.Label(
            filter_row, text="Filter:", bg=THEME["bg"], fg=THEME["fg"], font=("Segoe UI", 9)
        ).pack(side="left")
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *_: self._apply_filter())
        filter_entry = tk.Entry(
            filter_row,
            textvariable=self.filter_var,
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
        )
        filter_entry.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)

        # Models listbox
        list_frame = tk.Frame(container, bg=THEME["surface"])
        list_frame.pack(fill="both", expand=True, pady=(0, 8))
        scrollbar = ttk.Scrollbar(list_frame, orient="vertical", style="ShAI.Vertical.TScrollbar")
        scrollbar.pack(side="right", fill="y")
        self.listbox = tk.Listbox(
            list_frame,
            yscrollcommand=scrollbar.set,
            bg=THEME["surface"],
            fg=THEME["fg"],
            selectbackground=THEME["accent"],
            selectforeground="#11111b",
            relief="flat",
            font=("Consolas", 10),
        )
        self.listbox.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=self.listbox.yview)
        self.listbox.bind("<<ListboxSelect>>", self._on_listbox_select)
        self.listbox.bind("<Double-Button-1>", lambda _e: self._confirm())

        # Manual model entry
        manual_row = tk.Frame(container, bg=THEME["bg"])
        manual_row.pack(fill="x", pady=(0, 10))
        tk.Label(
            manual_row, text="Model ID:", bg=THEME["bg"], fg=THEME["fg"], font=("Segoe UI", 9)
        ).pack(side="left")
        self.model_var = tk.StringVar(value=current_model or "")
        model_entry = tk.Entry(
            manual_row,
            textvariable=self.model_var,
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            font=("Consolas", 10),
        )
        model_entry.pack(side="left", fill="x", expand=True, padx=(8, 0), ipady=4)

        # Actions
        action_row = tk.Frame(container, bg=THEME["bg"])
        action_row.pack(fill="x")
        tk.Button(
            action_row,
            cursor="hand2",
            text="Cancel",
            command=self.destroy,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=12,
            pady=5,
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            action_row,
            cursor="hand2",
            text="Use Selected",
            command=self._confirm,
            bg=THEME["accent"],
            fg="#11111b",
            relief="flat",
            padx=12,
            pady=5,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        self.transient(parent)
        self.grab_set()
        center_window(self, parent, width=540, height=480)
        self._load_models()

    def _load_models(self):
        provider = self.provider_var.get()
        self.load_btn.config(state="disabled")
        self.status_label.config(text="Loading...")
        self.listbox.delete(0, tk.END)

        def _worker():
            try:
                models = get_available_models(provider)
                error = None
            except Exception as exc:
                models = []
                error = str(exc)
            self.after(0, lambda: self._on_models_loaded(models, error))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_models_loaded(self, models: list[str], error: str | None):
        if not self.winfo_exists():
            return
        self.load_btn.config(state="normal")
        if error:
            self.status_label.config(text=f"Error: {error[:45]}")
            self._all_models = []
            return
        self._all_models = models
        self.status_label.config(text=f"{len(models)} models")
        self._apply_filter()

    def _apply_filter(self):
        needle = self.filter_var.get().strip().lower()
        self.listbox.delete(0, tk.END)
        for item in self._all_models:
            if not needle or needle in item.lower():
                self.listbox.insert(tk.END, item)

    def _on_listbox_select(self, _event=None):
        sel = self.listbox.curselection()
        if sel:
            self.model_var.set(self.listbox.get(sel[0]))

    def _confirm(self):
        provider = self.provider_var.get().strip()
        model = self.model_var.get().strip()
        if not provider or not model:
            if not is_popups_disabled():
                messagebox.showwarning("ShAI", "Please select or enter a model ID.", parent=self)
            return
        self.selected = (provider, model)
        self.destroy()


class SettingsDialog(tk.Toplevel):
    """Dialog to configure GUI preferences and provider API tokens."""

    def __init__(
        self,
        parent,
        gui_settings: dict | None = None,
        geometry_state: dict | None = None,
        app=None,
    ):
        super().__init__(parent)
        self.title("ShAI — Settings")
        self.configure(bg=THEME["bg"])
        self.geometry("700x520")
        self.minsize(600, 400)
        self.saved_vars: list[str] | None = None
        self.saved_gui_settings: dict | None = None
        self.saved_geometry: dict | None = None
        self._app = app
        if is_popups_disabled():
            self.destroy()
            return
        cfg = gui_settings or {}

        outer = tk.Frame(self, bg=THEME["bg"])
        outer.pack(fill="both", expand=True)

        body = tk.Frame(outer, bg=THEME["bg"])
        body.pack(fill="both", expand=True)

        # Left-hand tab sidebar
        sidebar = tk.Frame(body, bg=THEME["surface"], width=128)
        sidebar.pack(side="left", fill="y")
        sidebar.pack_propagate(False)

        self._content_frame = tk.Frame(body, bg=THEME["bg"], padx=16, pady=14)
        self._content_frame.pack(side="left", fill="both", expand=True)

        self._tab_buttons: dict[str, tk.Button] = {}
        self._tab_frames: dict[str, tk.Frame] = {}
        self._active_tab = "gui"

        for tab_key, tab_label in (("gui", "GUI"), ("tokens", "Tokens"), ("ollama", "Ollama")):
            btn = tk.Button(
                sidebar,
                cursor="hand2",
                text=tab_label,
                command=lambda k=tab_key: self._select_tab(k),
                bg=THEME["surface"],
                fg=THEME["muted"],
                activebackground=THEME["surface_alt"],
                activeforeground=THEME["fg"],
                relief="flat",
                anchor="w",
                padx=14,
                pady=10,
                font=("Segoe UI", 9, "bold"),
            )
            btn.pack(fill="x")
            self._tab_buttons[tab_key] = btn

        # Tab 1: GUI preferences
        gui_tab = tk.Frame(self._content_frame, bg=THEME["bg"])
        self._tab_frames["gui"] = gui_tab

        tk.Label(
            gui_tab,
            text="GUI Preferences",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 12))

        self._always_on_top_var = tk.BooleanVar(value=bool(cfg.get("always_on_top", False)))
        self._start_minimized_var = tk.BooleanVar(value=bool(cfg.get("start_minimized", False)))
        self._minimize_to_tray_var = tk.BooleanVar(value=bool(cfg.get("minimize_to_tray", True)))
        self._close_to_tray_var = tk.BooleanVar(value=bool(cfg.get("close_to_tray", True)))
        self._minimize_on_focus_loss_var = tk.BooleanVar(
            value=bool(cfg.get("minimize_on_focus_loss", False))
        )
        self._sound_cues_var = tk.BooleanVar(value=bool(cfg.get("sound_cues", True)))
        self._sound_cue_success_var = tk.BooleanVar(value=bool(cfg.get("sound_cue_success", True)))
        self._sound_cue_error_var = tk.BooleanVar(value=bool(cfg.get("sound_cue_error", True)))
        self._disable_listening_var = tk.BooleanVar(value=bool(cfg.get("disable_listening", False)))
        self._wake_words_var = tk.StringVar(value=format_wake_words(cfg.get("wake_words")))

        for label_text, var in (
            ("Always on top", self._always_on_top_var),
            ("Start minimized", self._start_minimized_var),
            ("Minimize to system tray", self._minimize_to_tray_var),
            ("Close to system tray", self._close_to_tray_var),
            ("Minimize to system tray when out of focus", self._minimize_on_focus_loss_var),
            ("Play sound on listen start/stop/send", self._sound_cues_var),
            ("Play sound on task complete (success)", self._sound_cue_success_var),
            ("Play sound on task error", self._sound_cue_error_var),
            ("Disable listening (speech input)", self._disable_listening_var),
        ):
            tk.Checkbutton(
                gui_tab,
                cursor="hand2",
                text=label_text,
                variable=var,
                bg=THEME["bg"],
                fg=THEME["fg"],
                selectcolor=THEME["surface"],
                activebackground=THEME["bg"],
                activeforeground=THEME["fg"],
                anchor="w",
                font=("Segoe UI", 9),
            ).pack(fill="x", pady=4)

        tk.Label(
            gui_tab,
            text="Wake words (comma-separated, e.g. Shai, Hey Shai):",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(fill="x", pady=(10, 2))
        self._wake_words_entry = tk.Entry(
            gui_tab,
            textvariable=self._wake_words_var,
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            font=("Segoe UI", 10),
        )
        self._wake_words_entry.pack(fill="x", ipady=4)
        tk.Label(
            gui_tab,
            text="Saying one of these phrases starts listening. "
            "Changes apply the next time wake-word listening starts.",
            bg=THEME["bg"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(2, 0))

        # Tab 2: API tokens
        tokens_tab = tk.Frame(self._content_frame, bg=THEME["bg"])
        self._tab_frames["tokens"] = tokens_tab

        tk.Label(
            tokens_tab,
            text="Set provider API tokens (applied to process environment variables):",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 10, "bold"),
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        self._vars: dict[str, tk.StringVar] = {}
        self._initial_tokens: dict[str, str] = {}
        self._entries: list[tk.Entry] = []

        form = tk.Frame(tokens_tab, bg=THEME["bg"])
        form.pack(fill="both", expand=True)

        for row_idx, (env_name, providers) in enumerate(get_token_env_specs()):
            label_text = f"{env_name}\n({', '.join(providers)})"
            tk.Label(
                form,
                text=label_text,
                bg=THEME["bg"],
                fg=THEME["muted"],
                font=("Segoe UI", 8),
                justify="left",
                anchor="w",
            ).grid(row=row_idx, column=0, sticky="w", padx=(0, 10), pady=5)

            initial_val = os.environ.get(env_name, "")
            self._initial_tokens[env_name] = initial_val
            var = tk.StringVar(value=initial_val)
            self._vars[env_name] = var
            entry = tk.Entry(
                form,
                textvariable=var,
                show="*",
                bg=THEME["surface"],
                fg=THEME["fg"],
                insertbackground=THEME["fg"],
                relief="flat",
                font=("Consolas", 10),
            )
            entry.grid(row=row_idx, column=1, sticky="ew", pady=5, ipady=4)
            self._entries.append(entry)

        form.columnconfigure(1, weight=1)

        # Tab 3: Ollama runtime & model management
        ollama_tab = tk.Frame(self._content_frame, bg=THEME["bg"])
        self._tab_frames["ollama"] = ollama_tab

        self._ollama_auto_start_var = tk.BooleanVar(value=bool(cfg.get("ollama_auto_start", True)))
        self._ollama_models_dir_var = tk.StringVar(value=str(cfg.get("ollama_models_dir", "") or ""))

        header = tk.Frame(ollama_tab, bg=THEME["bg"])
        header.pack(fill="x", pady=(0, 10))
        tk.Label(
            header,
            text="Ollama Runtime",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 11, "bold"),
            anchor="w",
        ).pack(side="left")
        self._ollama_refresh_btn = tk.Button(
            header,
            cursor="hand2",
            text="Refresh",
            command=self._ollama_refresh,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=8,
            pady=2,
            font=("Segoe UI", 9),
        )
        self._ollama_refresh_btn.pack(side="right")

        # ---- Runtime bar ----
        runtime_bar = tk.Frame(ollama_tab, bg=THEME["surface_alt"], padx=10, pady=6)
        runtime_bar.pack(fill="x", pady=(0, 4))

        self._ollama_status_var = tk.StringVar(value="Ollama Runtime: ● Stopped")
        self._ollama_status_label_widget = tk.Label(
            runtime_bar,
            textvariable=self._ollama_status_var,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        )
        self._ollama_status_label_widget.pack(side="left")

        self._ollama_toggle_btn = tk.Button(
            runtime_bar,
            cursor="hand2",
            text="Start",
            command=self._ollama_toggle,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9),
        )
        self._ollama_toggle_btn.pack(side="right", padx=(6, 0))
        tk.Checkbutton(
            runtime_bar,
            cursor="hand2",
            text="Auto-start on launch",
            variable=self._ollama_auto_start_var,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            selectcolor=THEME["surface"],
            activebackground=THEME["surface_alt"],
            activeforeground=THEME["fg"],
            anchor="w",
            font=("Segoe UI", 8),
        ).pack(side="right")

        self._ollama_status_text_var = tk.StringVar(value="")
        self._ollama_status_text_label = tk.Label(
            ollama_tab,
            textvariable=self._ollama_status_text_var,
            bg=THEME["bg"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
            justify="left",
        )

        # ---- Models folder ----
        folder_row = tk.Frame(ollama_tab, bg=THEME["bg"])
        self._ollama_folder_row = folder_row
        folder_row.pack(fill="x", pady=(2, 2))
        tk.Label(
            folder_row,
            text="Models folder:",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 9),
            anchor="w",
        ).pack(side="left")
        self._ollama_models_entry = tk.Entry(
            folder_row,
            textvariable=self._ollama_models_dir_var,
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            font=("Consolas", 9),
        )
        self._ollama_models_entry.pack(side="left", fill="x", expand=True, padx=(6, 6), ipady=3)
        tk.Button(
            folder_row,
            cursor="hand2",
            text="Browse",
            command=self._ollama_browse_models_dir,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=8,
            pady=3,
            font=("Segoe UI", 8),
        ).pack(side="right")
        tk.Label(
            ollama_tab,
            text="Defaults to ~/.shai/ollama/models when empty. Models persist across ShAI upgrades.",
            bg=THEME["bg"],
            fg=THEME["muted"],
            font=("Segoe UI", 7),
            anchor="w",
            justify="left",
        ).pack(fill="x", pady=(0, 8))

        # ---- Installed models ----
        list_lbl = tk.Frame(ollama_tab, bg=THEME["bg"])
        list_lbl.pack(fill="x", pady=(0, 2))
        tk.Label(
            list_lbl,
            text="Installed Models",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(side="left")
        tk.Button(
            list_lbl,
            cursor="hand2",
            text="Refresh",
            command=self._ollama_refresh,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        ).pack(side="right")

        list_container = tk.Frame(ollama_tab, bg=THEME["surface"], highlightthickness=1, highlightbackground=THEME["border"])
        list_container.pack(fill="both", expand=True, pady=(0, 8))

        self._ollama_models_canvas = tk.Canvas(list_container, bg=THEME["surface"], highlightthickness=0, height=160)
        self._ollama_models_scroll = ttk.Scrollbar(list_container, orient="vertical", command=self._ollama_models_canvas.yview)
        self._ollama_models_rows = tk.Frame(self._ollama_models_canvas, bg=THEME["surface"])
        self._ollama_models_rows.bind(
            "<Configure>",
            lambda _e: self._ollama_models_canvas.configure(scrollregion=self._ollama_models_canvas.bbox("all")),
        )
        self._ollama_models_window = self._ollama_models_canvas.create_window(
            (0, 0), window=self._ollama_models_rows, anchor="nw"
        )
        self._ollama_models_canvas.bind(
            "<Configure>",
            lambda e: self._ollama_models_canvas.itemconfig(self._ollama_models_window, width=e.width),
        )
        self._ollama_models_canvas.configure(yscrollcommand=self._ollama_models_scroll.set)
        self._ollama_models_canvas.pack(side="left", fill="both", expand=True)
        self._ollama_models_scroll.pack(side="right", fill="y")

        self._ollama_model_rows: list[tk.Frame] = []
        self._ollama_dl_row_widgets: dict[str, tuple[ttk.Progressbar, tk.StringVar]] = {}

        # ---- Download model ----
        dl_frame = tk.Frame(ollama_tab, bg=THEME["bg"])
        dl_frame.pack(fill="x", pady=(0, 2))
        tk.Label(
            dl_frame,
            text="Download Model",
            bg=THEME["bg"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(side="left")

        preset_models = ("qwen3.5:4b", "qwen2.5-coder:7b", "llama3.2:3b", "deepseek-r1:8b", "gemma4:12b")
        self._ollama_download_var = tk.StringVar(value=preset_models[0])
        self._ollama_download_combo = ttk.Combobox(
            dl_frame,
            textvariable=self._ollama_download_var,
            values=preset_models,
            width=24,
            font=("Segoe UI", 9),
        )
        self._ollama_download_combo.pack(side="left", padx=(8, 6))

        self._ollama_dl_btn = tk.Button(
            dl_frame,
            cursor="hand2",
            text="Download",
            command=self._ollama_download_toggle,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9),
        )
        self._ollama_dl_btn.pack(side="left")

        # Shown only while downloading the Ollama binary (model pulls render inline in the list).
        self._ollama_progress = ttk.Progressbar(
            ollama_tab,
            orient="horizontal",
            mode="determinate",
            length=220,
        )
        self._ollama_progress_var = tk.StringVar(value="")
        self._ollama_progress_label = tk.Label(
            ollama_tab,
            textvariable=self._ollama_progress_var,
            bg=THEME["bg"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
        )

        self._ollama_manager: OllamaManager | None = None
        self._ollama_last_installed_models: list[dict] = []
        dl_state = self._ollama_get_dl_state()
        dl_state["dialog"] = self
        self._ollama_sync_download_ui()

        self._ollama_refresh(auto_download=False)

        options_row = tk.Frame(tokens_tab, bg=THEME["bg"])
        options_row.pack(fill="x", pady=(8, 4))

        self._show_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            options_row,
            cursor="hand2",
            text="Show tokens",
            variable=self._show_var,
            command=self._toggle_visibility,
            bg=THEME["bg"],
            fg=THEME["fg"],
            selectcolor=THEME["surface"],
            activebackground=THEME["bg"],
            activeforeground=THEME["fg"],
            font=("Segoe UI", 9),
        ).pack(side="left")

        self._persist_var = tk.BooleanVar(value=(os.name == "nt"))
        if os.name == "nt":
            tk.Checkbutton(
                options_row,
                cursor="hand2",
                text="Also save to Windows user environment",
                variable=self._persist_var,
                bg=THEME["bg"],
                fg=THEME["fg"],
                selectcolor=THEME["surface"],
                activebackground=THEME["bg"],
                activeforeground=THEME["fg"],
                font=("Segoe UI", 9),
            ).pack(side="left", padx=(14, 0))

        action_row = tk.Frame(outer, bg=THEME["surface"], padx=14, pady=10)
        action_row.pack(fill="x", side="bottom")
        tk.Button(
            action_row,
            cursor="hand2",
            text="Cancel",
            command=self._on_cancel,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=12,
            pady=5,
        ).pack(side="right", padx=(6, 0))
        tk.Button(
            action_row,
            cursor="hand2",
            text="Save",
            command=self._save,
            bg=THEME["accent"],
            fg="#11111b",
            relief="flat",
            padx=14,
            pady=5,
            font=("Segoe UI", 9, "bold"),
        ).pack(side="right")

        self._select_tab("gui")
        self.protocol("WM_DELETE_WINDOW", self._save)
        self.bind("<Return>", lambda _e: self._save())
        if parent is not None and parent.winfo_viewable():
            self.transient(parent)
        self.grab_set()
        if not self._restore_geometry(geometry_state):
            center_window(self, width=600, height=380)
        self.lift()
        self.focus_force()

    def _restore_geometry(self, geometry_state: dict | None) -> bool:
        if not isinstance(geometry_state, dict):
            return False
        w = geometry_state.get("width")
        h = geometry_state.get("height")
        x = geometry_state.get("x")
        y = geometry_state.get("y")
        screen_w = self.winfo_screenwidth()
        screen_h = self.winfo_screenheight()
        if (
            isinstance(w, int) and not isinstance(w, bool) and w >= 500
            and isinstance(h, int) and not isinstance(h, bool) and h >= 320
            and isinstance(x, int) and not isinstance(x, bool) and 0 <= x < screen_w
            and isinstance(y, int) and not isinstance(y, bool) and 0 <= y < screen_h
        ):
            self.geometry(f"{w}x{h}+{x}+{y}")
            return True
        return False

    def _capture_geometry(self):
        try:
            self.update_idletasks()
            w = self.winfo_width()
            h = self.winfo_height()
            x = self.winfo_x()
            y = self.winfo_y()
            if w >= 500 and h >= 320:
                self.saved_geometry = {"width": w, "height": h, "x": x, "y": y}
        except tk.TclError:
            pass

    def _on_cancel(self):
        self._capture_geometry()
        self._ollama_detach_dialog()
        self.destroy()

    def _select_tab(self, tab_key: str):
        self._active_tab = tab_key
        for key, frame in self._tab_frames.items():
            if key == tab_key:
                frame.pack(fill="both", expand=True)
                self._tab_buttons[key].config(bg=THEME["surface_alt"], fg=THEME["accent"])
                if key == "ollama":
                    self._ollama_on_enter()
            else:
                frame.pack_forget()
                self._tab_buttons[key].config(bg=THEME["surface"], fg=THEME["muted"])

    def _toggle_visibility(self):
        mask = "" if self._show_var.get() else "*"
        for entry in self._entries:
            entry.config(show=mask)

    # ------------------------------------------------------------------ #
    # Ollama tab
    # ------------------------------------------------------------------ #

    def _ollama_get_dl_state(self) -> dict:
        if self._app is not None and hasattr(self._app, "_ollama_dl_state"):
            return self._app._ollama_dl_state
        global _OLLAMA_FALLBACK_DL_STATE
        if _OLLAMA_FALLBACK_DL_STATE is None:
            _OLLAMA_FALLBACK_DL_STATE = {
                "models": {},
                "binary_thread": None,
                "binary_pct": 0.0,
                "binary_text": "",
                "dialog": None,
            }
        return _OLLAMA_FALLBACK_DL_STATE

    def _ollama_detach_dialog(self):
        dl_state = self._ollama_get_dl_state()
        if dl_state.get("dialog") is self:
            dl_state["dialog"] = None

    def _ollama_sync_download_ui(self):
        dl_state = self._ollama_get_dl_state()
        bin_thread = dl_state.get("binary_thread")
        if bin_thread is not None and bin_thread.is_alive():
            self._ollama_apply_progress(dl_state.get("binary_pct", 0.0), dl_state.get("binary_text", ""))
        else:
            self._ollama_hide_binary_progress()
        self._ollama_dl_btn.config(text="Download")

    def _ollama_hide_binary_progress(self):
        try:
            self._ollama_progress.pack_forget()
            self._ollama_progress_label.pack_forget()
        except tk.TclError:
            pass

    def _ollama_safe_after(self, callback):
        """Schedule a callback on the dialog thread if the dialog still exists."""
        try:
            if self.winfo_exists():
                self.after(0, callback)
        except (tk.TclError, RuntimeError):
            pass

    def _ollama_get_manager(self) -> OllamaManager:
        models_dir = self._ollama_models_dir_var.get().strip() or None
        if self._app is not None and hasattr(self._app, "_get_ollama_manager"):
            self._app._ollama_models_dir = models_dir or ""
            self._ollama_manager = self._app._get_ollama_manager()
            return self._ollama_manager
        mgr = _default_manager()
        mgr.base_url = DEFAULT_BASE_URL
        mgr.models_dir = pathlib.Path(models_dir).expanduser() if models_dir else DEFAULT_MODELS_DIR
        mgr.runtime_mode = "auto"
        self._ollama_manager = mgr
        return mgr

    def _ollama_status_text(self, running: bool, binary_found: bool) -> tuple[str, str]:
        """Return (status_text, fg_color) for the runtime bar."""
        if running:
            if resolve_ollama_binary("bundled") is not None:
                return "Ollama Runtime: ● Running (bundled)", THEME["user"]
            return "Ollama Runtime: ● Running (system)", THEME["assistant"]
        if not binary_found:
            return "Ollama Runtime: ○ Not found", THEME["error"]
        return "Ollama Runtime: ○ Stopped", THEME["muted"]

    def _ollama_refresh(self, auto_download: bool = False):
        """Refresh runtime status and the installed-models list (async).

        ``auto_download`` starts the bundled binary download when no binary
        is found; only set this when the user has actively opened the Ollama
        tab, not during dialog construction.
        """
        if not hasattr(self, "_ollama_status_var"):
            return
        binary_found = resolve_ollama_binary("auto") is not None
        # Set the "not found" state immediately so the UI isn't blank while probing.
        text, color = self._ollama_status_text(False, binary_found)
        self._ollama_status_var.set(text)
        try:
            self._ollama_status_label_widget.config(fg=color)
        except tk.TclError:
            pass
        self._ollama_toggle_btn.config(text="Start")

        if not binary_found:
            self._ollama_show_download_binary()
            dl_state = self._ollama_get_dl_state()
            dl_thread = dl_state.get("binary_thread")
            if auto_download and not (dl_thread is not None and dl_thread.is_alive()):
                self._ollama_download_binary_toggle()
            self._ollama_render_model_list(running=False, models=[])
            return

        banner = getattr(self, "_ollama_download_banner", None)
        if banner is not None:
            try:
                banner.destroy()
            except tk.TclError:
                pass
            self._ollama_download_banner = None

        # Probe running status + list models on a worker thread to avoid freezing.
        mgr = self._ollama_get_manager()

        def _worker():
            running = mgr.is_running()
            models = mgr.list_models() if running else []
            self._ollama_safe_after(lambda: self._ollama_refresh_done(running, models))

        threading.Thread(target=_worker, daemon=True).start()

    def _ollama_refresh_done(self, running: bool, models: list[dict]):
        """Update UI after the async probe completes."""
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        text, color = self._ollama_status_text(running, True)
        self._ollama_status_var.set(text)
        try:
            self._ollama_status_label_widget.config(fg=color)
        except tk.TclError:
            pass
        self._ollama_toggle_btn.config(text="Stop" if running else "Start", state="normal")
        self._ollama_last_installed_models = list(models) if running else []
        self._ollama_render_model_list(running=running, models=self._ollama_last_installed_models)

    def _ollama_render_model_list(self, running: bool, models: list[dict]):
        """Render active downloads followed by installed models in the model list."""
        for row in getattr(self, "_ollama_model_rows", []):
            try:
                row.destroy()
            except tk.TclError:
                pass
        self._ollama_model_rows = []
        self._ollama_dl_row_widgets = {}

        dl_models = self._ollama_get_dl_state().get("models", {})
        for model_name, entry in list(dl_models.items()):
            self._ollama_add_downloading_row(model_name, entry)

        if not running:
            return
        for model in models:
            if model.get("name") in dl_models:
                continue
            self._ollama_add_model_row(model)

    def _ollama_show_download_binary(self):
        """Show a download-button when the ollama binary is unavailable."""
        # Remove any existing download banner.
        banner = getattr(self, "_ollama_download_banner", None)
        if banner is not None:
            try:
                banner.destroy()
            except tk.TclError:
                pass
        self._ollama_download_banner = None

        ollama_tab = self._tab_frames.get("ollama", self._content_frame)
        banner = tk.Frame(ollama_tab, bg=THEME["surface_alt"], padx=10, pady=8)
        self._ollama_download_banner = banner
        tk.Label(
            banner,
            text="Ollama binary not found — download it from GitHub releases?",
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        btn = tk.Button(
            banner,
            cursor="hand2",
            text="Download Ollama",
            command=self._ollama_download_binary_toggle,
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9),
        )
        btn.pack(side="left", padx=(8, 0))
        # Place the download banner just above the installed-models list.
        banner.pack(fill="x", before=self._ollama_models_canvas.master)

    def _ollama_download_binary_toggle(self):
        dl_state = self._ollama_get_dl_state()
        thread = dl_state.get("binary_thread")
        if thread is not None and thread.is_alive():
            return
        dl_state["binary_pct"] = 0.0
        dl_state["binary_text"] = "Downloading Ollama..."
        self._ollama_apply_progress(0.0, dl_state["binary_text"])
        t = threading.Thread(target=self._ollama_download_binary_worker, args=(dl_state,), daemon=True)
        dl_state["binary_thread"] = t
        t.start()

    def _ollama_download_binary_worker(self, dl_state: dict):
        try:
            def on_progress(downloaded, total):
                if total > 0:
                    pct = min(100.0, downloaded / float(total) * 100.0)
                    mb = downloaded / (1024 * 1024)
                    tmb = total / (1024 * 1024)
                    text = f"Downloading Ollama: {pct:.0f}% ({mb:.1f} / {tmb:.1f} MB)"
                else:
                    pct = 0.0
                    text = f"Downloading Ollama: {downloaded / (1024 * 1024):.1f} MB"
                dl_state["binary_pct"] = pct
                dl_state["binary_text"] = text
                dlg = dl_state.get("dialog")
                if dlg is not None:
                    dlg._ollama_safe_after(
                        lambda d=dlg, p=pct, s=text: d._ollama_apply_progress(p, s)
                    )

            binary = download_ollama_binary(on_progress=on_progress)
        except Exception:
            binary = None
            LOGGER.exception("ollama binary download failed")
        dl_state["binary_thread"] = None
        dl_state["binary_pct"] = 100.0 if binary is not None else 0.0
        dl_state["binary_text"] = f"Ollama downloaded to {binary}" if binary is not None else "Ollama download failed"
        dlg = dl_state.get("dialog")
        if dlg is not None:
            dlg._ollama_safe_after(lambda d=dlg, b=binary: d._ollama_download_binary_done(b))

    def _ollama_apply_progress(self, pct: float, text: str):
        try:
            if not self.winfo_exists():
                return
            if not self._ollama_progress.winfo_ismapped():
                self._ollama_progress.pack(fill="x", pady=(4, 1))
                self._ollama_progress_label.pack(fill="x")
            self._ollama_progress["value"] = pct
            self._ollama_progress_var.set(text)
        except tk.TclError:
            pass

    def _ollama_download_binary_done(self, binary):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        try:
            self._ollama_progress["value"] = 100
        except tk.TclError:
            pass
        if binary is not None:
            self._ollama_progress_var.set(f"Ollama downloaded to {binary}")
            self._ollama_hide_binary_progress()
            if hasattr(self, "_ollama_download_banner") and self._ollama_download_banner is not None:
                try:
                    self._ollama_download_banner.destroy()
                except tk.TclError:
                    pass
                self._ollama_download_banner = None
            self._ollama_refresh()
        else:
            self._ollama_progress_var.set("Ollama download failed")
            binary_path = pathlib.Path(__file__).resolve().parents[2] / "runtime" / "ollama" / OLLAMA_EXE
            messagebox.showwarning(
                "ShAI — Ollama",
                "Could not download the Ollama binary from GitHub releases.\n\n"
                "To use Ollama locally, manually place the ollama executable at:\n"
                f"{binary_path}\n\n"
                "Or set Runtime mode to 'system' if you already have Ollama installed.",
                parent=self,
            )

    def _ollama_on_enter(self):
        """Entering the ollama tab: refresh status and auto-download the
        bundled binary if missing. Never auto-start the server."""
        self._ollama_refresh(auto_download=True)

    def _ollama_append_status(self, message: str):
        """Update the status text label below the runtime bar."""
        if not hasattr(self, "_ollama_status_text_var"):
            return
        self._ollama_status_text_var.set(message)
        try:
            if message:
                if not self._ollama_status_text_label.winfo_ismapped():
                    self._ollama_status_text_label.pack(
                        fill="x", pady=(0, 4), before=self._ollama_folder_row
                    )
            else:
                self._ollama_status_text_label.pack_forget()
        except tk.TclError:
            pass

    def _ollama_add_downloading_row(self, model: str, entry: dict):
        row = tk.Frame(self._ollama_models_rows, bg=THEME["surface_alt"], padx=8, pady=4)
        row.pack(fill="x", pady=1)

        info = tk.Frame(row, bg=THEME["surface_alt"])
        info.pack(side="left", fill="x", expand=True, padx=(0, 8))
        tk.Label(
            info,
            text=model,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(anchor="w")

        status_var = tk.StringVar(value=entry.get("text", f"Pulling {model}..."))
        tk.Label(
            info,
            textvariable=status_var,
            bg=THEME["surface_alt"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(anchor="w")

        pbar = ttk.Progressbar(info, orient="horizontal", mode="determinate", length=160)
        pbar["value"] = entry.get("pct", 0.0)
        pbar.pack(fill="x", pady=(2, 0))

        cancel_btn = tk.Button(
            row,
            cursor="hand2",
            text="Cancel",
            command=lambda m=model: self._ollama_cancel_model_download(m),
            bg=THEME["error"],
            fg="#11111b",
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        )
        cancel_btn.pack(side="right")

        self._ollama_model_rows.append(row)
        self._ollama_dl_row_widgets[model] = (pbar, status_var)

    def _ollama_cancel_model_download(self, model: str):
        dl_models = self._ollama_get_dl_state().get("models", {})
        entry = dl_models.get(model)
        if entry is None:
            return
        entry["cancel_event"].set()
        entry["text"] = "Cancelling..."
        self._ollama_update_model_progress(model, entry.get("pct", 0.0), entry["text"])

    def _ollama_update_model_progress(self, model: str, pct: float, text: str):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        pair = self._ollama_dl_row_widgets.get(model)
        if pair is None:
            return
        pbar, status_var = pair
        try:
            pbar["value"] = pct
            status_var.set(text)
        except tk.TclError:
            pass

    def _ollama_add_model_row(self, model: dict):
        name = model.get("name", "?")
        size = model.get("size", 0)
        size_mb = size / (1024 * 1024) if isinstance(size, (int, float)) else 0
        details = []
        for key in ("parameter_size", "quantization_level", "family"):
            value = model.get(key)
            if value:
                details.append(str(value))
        badge = " · ".join(details)

        row = tk.Frame(self._ollama_models_rows, bg=THEME["surface_alt"], padx=8, pady=4)
        row.pack(fill="x", pady=1)

        info = tk.Frame(row, bg=THEME["surface_alt"])
        info.pack(side="left", fill="x", expand=True)
        tk.Label(
            info,
            text=name,
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            font=("Segoe UI", 9, "bold"),
            anchor="w",
        ).pack(anchor="w")
        meta = f"{size_mb:.1f} MB"
        if badge:
            meta += "  ·  " + badge
        tk.Label(
            info,
            text=meta,
            bg=THEME["surface_alt"],
            fg=THEME["muted"],
            font=("Segoe UI", 8),
            anchor="w",
        ).pack(anchor="w")

        btns = tk.Frame(row, bg=THEME["surface_alt"])
        btns.pack(side="right")
        use_btn = tk.Button(
            btns,
            cursor="hand2",
            text="Use",
            command=lambda m=name: self._ollama_use_model(m),
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        )
        use_btn.pack(side="left", padx=(0, 4))
        del_btn = tk.Button(
            btns,
            cursor="hand2",
            text="Delete",
            command=lambda m=name: self._ollama_delete_model(m),
            bg=THEME["error"],
            fg="#11111b",
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        )
        del_btn.pack(side="left")
        self._ollama_model_rows.append(row)

    def _ollama_toggle(self):
        self._ollama_toggle_btn.config(state="disabled")
        mgr = self._ollama_get_manager()

        def _worker():
            if mgr.is_running():
                self._ollama_safe_after(lambda: self._ollama_append_status("Stopping Ollama..."))
                stopped = mgr.stop()
                if not stopped and mgr.is_running():
                    self._ollama_safe_after(lambda: self._ollama_confirm_force_stop(mgr))
                    return
                self._ollama_safe_after(lambda: self._ollama_stop_done(True))
            else:
                self._ollama_safe_after(lambda: self._ollama_append_status("Starting Ollama..."))
                ok, message = mgr.start()
                self._ollama_safe_after(lambda: self._ollama_start_done(ok, message, mgr))

        threading.Thread(target=_worker, daemon=True).start()

    def _ollama_confirm_force_stop(self, mgr: OllamaManager):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        proceed = is_popups_disabled() or messagebox.askyesno(
            "ShAI — Ollama",
            "Ollama is running outside this ShAI session. Stop it anyway?",
            parent=self,
        )
        if not proceed:
            self._ollama_toggle_btn.config(state="normal")
            self._ollama_append_status("")
            self._ollama_refresh()
            return

        def _force_worker():
            ok = mgr.stop(force=True)
            self._ollama_safe_after(lambda: self._ollama_stop_done(ok))

        threading.Thread(target=_force_worker, daemon=True).start()

    def _ollama_stop_done(self, ok: bool = True):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._ollama_toggle_btn.config(state="normal")
        self._ollama_append_status("")
        if not ok and not is_popups_disabled():
            messagebox.showwarning(
                "ShAI — Ollama",
                "Could not stop the Ollama server.",
                parent=self,
            )
        self._ollama_refresh()

    def _ollama_start_done(self, ok: bool, message: str, mgr=None):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._ollama_toggle_btn.config(state="normal")
        self._ollama_append_status("")
        if not ok:
            if not is_popups_disabled():
                messagebox.showwarning(
                    "ShAI — Ollama",
                    f"Could not start Ollama: {message}",
                    parent=self,
                )
        else:
            # Save the manager instance so stop() can use the same one that owns the process
            self._ollama_manager = mgr
        self._ollama_refresh()

    def _ollama_browse_models_dir(self):
        initial = self._ollama_models_dir_var.get().strip() or str(pathlib.Path.home())
        chosen = filedialog.askdirectory(
            title="Select Ollama models folder",
            initialdir=initial,
            parent=self,
        )
        if chosen:
            self._ollama_models_dir_var.set(chosen)

    def _ollama_use_model(self, model: str):
        app = self._app
        if app is None:
            messagebox.showinfo("ShAI — Ollama", f"Selected model: {model}", parent=self)
            return
        try:
            app._apply_provider_model("ollama", model)
        except Exception as exc:  # pragma: no cover - defensive
            messagebox.showerror("ShAI — Ollama", f"Could not switch to ollama/{model}:\n{exc}", parent=self)
            return
        # Refresh the main window's ollama model dropdown and context meter.
        try:
            app._load_models_for_provider_async("ollama", auto_select_first=True)
        except Exception:
            pass
        try:
            app._refresh_context_meter(force=True)
        except Exception:
            pass
        self._ollama_append_status(f"Switched to ollama/{model}")

    def _ollama_delete_model(self, model: str):
        if not messagebox.askyesno(
            "ShAI — Ollama",
            f"Delete model '{model}'? This cannot be undone.",
            parent=self,
        ):
            return
        self._ollama_append_status(f"Deleting {model}...")
        mgr = self._ollama_get_manager()

        def _worker():
            ok = mgr.delete_model(model)
            self._ollama_safe_after(lambda: self._ollama_delete_done(model, ok))

        threading.Thread(target=_worker, daemon=True).start()

    def _ollama_delete_done(self, model: str, ok: bool):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._ollama_append_status("")
        if not ok and not is_popups_disabled():
            messagebox.showwarning(
                "ShAI — Ollama",
                f"Could not delete '{model}'. Is Ollama running?",
                parent=self,
            )
        self._ollama_refresh()

    def _ollama_download_toggle(self):
        model = self._ollama_download_var.get().strip()
        if not model:
            if not is_popups_disabled():
                messagebox.showwarning("ShAI — Ollama", "Enter a model tag to download.", parent=self)
            return

        dl_state = self._ollama_get_dl_state()
        dl_models = dl_state["models"]
        existing = dl_models.get(model)
        if existing is not None and existing.get("thread") is not None and existing["thread"].is_alive():
            self._ollama_append_status(f"Already downloading {model}")
            return

        entry = {
            "thread": None,
            "cancel_event": threading.Event(),
            "pct": 0.0,
            "text": f"Pulling {model}...",
        }
        dl_models[model] = entry
        running_now = self._ollama_toggle_btn.cget("text") == "Stop"
        self._ollama_render_model_list(running=running_now, models=self._ollama_last_installed_models)

        mgr = self._ollama_get_manager()
        app = self._app

        def _worker():
            if not mgr.is_running():
                ok, message = mgr.start()
                if not ok:
                    dl_models.pop(model, None)
                    dlg = dl_state.get("dialog")
                    if dlg is not None:
                        dlg._ollama_safe_after(lambda d=dlg, m=model, msg=message: d._ollama_download_start_failed(m, msg))
                    return
            total = 0

            def on_progress(status, digest, completed, total_bytes):
                nonlocal total
                total = total_bytes or total
                pct = 0.0
                if isinstance(total_bytes, (int, float)) and total_bytes > 0:
                    pct = min(100.0, (completed / float(total_bytes)) * 100.0)
                if isinstance(total_bytes, (int, float)) and total_bytes > 0:
                    tb = total_bytes / (1024 * 1024)
                    cb = completed / (1024 * 1024)
                    text = f"{status}  ({cb:.1f} / {tb:.1f} MB)"
                else:
                    text = status
                entry["pct"] = pct
                entry["text"] = text
                dlg = dl_state.get("dialog")
                if dlg is not None:
                    dlg._ollama_safe_after(
                        lambda d=dlg, m=model, p=pct, s=text: d._ollama_update_model_progress(m, p, s)
                    )

            success = False
            try:
                success = mgr.pull_model(model, on_progress=on_progress, cancel_event=entry["cancel_event"])
            except Exception:
                success = False
                LOGGER.exception("ollama pull failed")
            finally:
                dl_models.pop(model, None)
                dlg = dl_state.get("dialog")
                if dlg is not None:
                    dlg._ollama_safe_after(lambda d=dlg, ok=success, m=model: d._ollama_download_finished(ok, m))
                elif app is not None and success:
                    try:
                        app.root.after(0, lambda m=model: _on_background_pull_done(app, m))
                    except Exception:
                        pass

        def _on_background_pull_done(target_app, downloaded_model: str):
            try:
                target_app._append_output(f"\n[ShAI] Downloaded Ollama model: {downloaded_model}\n", "system")
            except Exception:
                pass
            try:
                target_app._load_models_for_provider_async("ollama", auto_select_first=True)
            except Exception:
                pass
            try:
                target_app._refresh_context_meter(force=True)
            except Exception:
                pass

        t = threading.Thread(target=_worker, daemon=True)
        entry["thread"] = t
        t.start()

    def _ollama_download_start_failed(self, model: str, message: str):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._ollama_refresh()
        if not is_popups_disabled():
            messagebox.showwarning(
                "ShAI — Ollama",
                f"Could not start Ollama for '{model}': {message}",
                parent=self,
            )

    def _ollama_download_finished(self, success: bool, model: str):
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self._ollama_append_status(f"Downloaded {model}" if success else f"Download cancelled or failed: {model}")
        self._ollama_refresh()
        if success:
            app = self._app
            if app is not None:
                try:
                    app._load_models_for_provider_async("ollama", auto_select_first=True)
                except Exception:
                    pass
                try:
                    app._refresh_context_meter(force=True)
                except Exception:
                    pass

    def _save(self):
        self._capture_geometry()
        self.saved_gui_settings = {
            "always_on_top": bool(self._always_on_top_var.get()),
            "start_minimized": bool(self._start_minimized_var.get()),
            "minimize_to_tray": bool(self._minimize_to_tray_var.get()),
            "close_to_tray": bool(self._close_to_tray_var.get()),
            "minimize_on_focus_loss": bool(self._minimize_on_focus_loss_var.get()),
            "sound_cues": bool(self._sound_cues_var.get()),
            "sound_cue_success": bool(self._sound_cue_success_var.get()),
            "sound_cue_error": bool(self._sound_cue_error_var.get()),
            "disable_listening": bool(self._disable_listening_var.get()),
            "wake_words": list(normalize_wake_words(self._wake_words_var.get())),
            "ollama_auto_start": bool(self._ollama_auto_start_var.get()),
            "ollama_models_dir": self._ollama_models_dir_var.get(),
        }
        tokens = {env_name: var.get() for env_name, var in self._vars.items()}
        if tokens != self._initial_tokens:
            self.saved_vars = apply_token_env_vars(tokens)
            try:
                save_token_store(tokens)
            except OSError as exc:
                LOGGER.warning("Could not save token store: %s", exc)
            if os.name == "nt" and self._persist_var.get():
                try:
                    persist_windows_user_env_vars(tokens)
                except OSError as exc:
                    if not is_popups_disabled():
                        messagebox.showwarning(
                            "ShAI — Settings",
                            f"Saved to current session, but could not persist to Windows user environment:\n{exc}",
                            parent=self,
                        )
        self._ollama_detach_dialog()
        self.destroy()
