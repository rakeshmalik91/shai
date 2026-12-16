"""Dialogs and interaction adapters for the Shai desktop GUI."""
from __future__ import annotations
import os
import threading
import tkinter as tk
from tkinter import messagebox, ttk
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
    ):
        super().__init__(parent)
        self.title("ShAI — Settings")
        self.configure(bg=THEME["bg"])
        self.geometry("600x380")
        self.minsize(500, 320)
        self.saved_vars: list[str] | None = None
        self.saved_gui_settings: dict | None = None
        self.saved_geometry: dict | None = None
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

        for tab_key, tab_label in (("gui", "GUI"), ("tokens", "Tokens")):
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
        self.destroy()

    def _select_tab(self, tab_key: str):
        self._active_tab = tab_key
        for key, frame in self._tab_frames.items():
            if key == tab_key:
                frame.pack(fill="both", expand=True)
                self._tab_buttons[key].config(bg=THEME["surface_alt"], fg=THEME["accent"])
            else:
                frame.pack_forget()
                self._tab_buttons[key].config(bg=THEME["surface"], fg=THEME["muted"])

    def _toggle_visibility(self):
        mask = "" if self._show_var.get() else "*"
        for entry in self._entries:
            entry.config(show=mask)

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
        self.destroy()
