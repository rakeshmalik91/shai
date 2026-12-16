"""Tkinter desktop GUI for the Shai AI assistant.

Supports Ask mode (chat only, no tools), Read-Only mode (chat with read-only
project inspection tools), and Agent mode (full coding agent with tools),
using the shared Shai engine and pluggable InteractionHandler.
"""
from __future__ import annotations

from datetime import datetime
import json
import os
import pathlib
from pathlib import Path
import queue
import re
import subprocess
import sys
import textwrap
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from modules.agent_safeguards import compact_conversation_history
from modules.commands.help import HELP_TEXT
from modules.commands.registry import normalize_command
from modules.commands.shai_command import resolve_shai_command
from modules.context_meter import (
    estimate_messages_tokens,
    format_context_status,
    get_context_window,
    history_char_budget,
    is_context_overflow_error,
    log_and_display_usage,
    resolve_context_limit,
)
from modules.conversation_history import ConversationHistory
from modules.engine import agent_runtime as engine
from modules.engine.interaction import InteractionHandler, set_interaction_handler
from modules.engine.process_control import IterationInterrupted, set_external_cancel_event
from modules.ui.popups import is_popups_disabled
from modules.logging_config import get_logger, init_default_logging
from modules.model_routing import resolve_model as resolve_routed_model
from modules.ollama_manager import (
    DEFAULT_BASE_URL,
    DEFAULT_MODELS_DIR,
    OllamaManager,
    download_ollama_binary,
    resolve_ollama_binary,
)
from modules.provider_selection import (
    PROVIDERS,
    get_available_models,
    get_provider_config,
    get_saved_context_window,
    get_selected_model_details,
    initialize_provider,
    load_config as load_provider_config,
    save_config as save_provider_config,
)
from modules.reasoning_handlers import display_reasoning_summary
from modules.tools import TOOL_DISPATCH_READ_ONLY
from modules.tools.os_command import OSCommandRejected, parse_os_command_line
from modules.ui.agent_cli import display_os_command_result
from modules.ui.chat_runtime import response_text
from modules.ui.gui_theme import THEME
from modules.ui.gui_builder import GuiBuilderMixin
from modules.ui.gui_tabs import ChatTab, GuiTabsMixin
from modules.ui.gui_tokens import (
    get_token_env_specs, apply_token_env_vars, persist_windows_user_env_vars,
    save_token_store, load_windows_user_env_vars, load_saved_tokens_into_env,
)
from modules.ui.gui_helpers import (
    _parse_table_row, split_markdown_tables, parse_markdown_inline, strip_ansi,
    format_tool_label_for_ui, strip_non_sgr_ansi, parse_ansi_segments,
    _split_diff_blocks, split_markdown_code_blocks,
)
from modules.ui.speech import (
    DEFAULT_WAKE_WORDS,
    SpeechToTextSession,
    WakeWordSession,
    is_speech_cancel_command,
    is_speech_stop_listening_command,
    normalize_wake_words,
    play_speech_cue,
)
from modules.ui.tray import (
    WindowsTrayIcon,
    ensure_app_icons,
    ensure_listening_icons,
    format_tray_notification,
    set_windows_app_id,
)

LOGGER = get_logger("shai.gui")

CODE_PREVIEW_LINES = 4
CONTINUOUS_SPEECH_AUTO_SEND_MS = 300
SPEECH_ANIM_INTERVAL_MS = 350
SPEECH_PULSE_COLORS = ("#f38ba8", "#f5a3b8", "#f9c6d3", "#f5a3b8")
APP_STATE_ROOT = pathlib.Path.home()
DEFAULT_TOKEN_STORE_PATH = pathlib.Path.home() / ".shai" / "tokens.json"

MODE_LABELS = {
    "ask": "Ask (Chat Only)",
    "read-only": "Read-Only (Inspect)",
    "agent": "Agent (Code & Tools)",
}
LABEL_TO_MODE = {label: mode for mode, label in MODE_LABELS.items()}

PROVIDER_LABELS = {
    "kilo": "Kilo Gateway (paid/non-free)",
    "kilo-free": "Kilo Gateway (free only)",
    "ollama": "Ollama (local)",
}

# Dark palette (Catppuccin Mocha-inspired)

ANSI_FG_COLORS = {
    30: "#585b70",  # black / dark gray
    31: "#f38ba8",  # red
    32: "#a6e3a1",  # green
    33: "#f9e2af",  # yellow
    34: "#89b4fa",  # blue
    35: "#cba6f7",  # magenta
    36: "#89dceb",  # cyan
    37: "#cdd6f4",  # white
    90: "#6c7086",  # bright black
    91: "#f38ba8",  # bright red
    92: "#a6e3a1",  # bright green
    93: "#f9e2af",  # bright yellow
    94: "#89b4fa",  # bright blue
    95: "#f5c2e7",  # bright magenta
    96: "#94e2d5",  # bright cyan
    97: "#ffffff",  # bright white
}

ANSI_BG_COLORS = {
    40: "#11111b",
    41: "#452432",
    42: "#243b2c",
    43: "#423a26",
    44: "#24314a",
    45: "#3b2c4a",
    46: "#243d45",
    47: "#45475a",
}
































def default_window_geometry(screen_w: int, screen_h: int) -> tuple[int, int, int, int]:
    """Return default (width, height, x, y) anchored at the bottom-right corner."""
    width = max(420, int(screen_w * 0.30))
    height = max(420, int(screen_h * 0.80))
    x = max(0, screen_w - width)
    y = max(0, screen_h - height)
    return width, height, x, y


def gui_state_path(project_root: pathlib.Path | str) -> pathlib.Path:
    """Return the path to the GUI state file."""
    return pathlib.Path(project_root) / ".shai" / "app_state.json"


def load_gui_state(project_root: pathlib.Path | str) -> dict:
    """Load persisted GUI state from <project_root>/.shai/gui_state.json."""
    target = gui_state_path(project_root)
    if not target.is_file():
        return {}
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def save_gui_state(project_root: pathlib.Path | str, state: dict) -> pathlib.Path:
    """Persist GUI window geometry and preferences to .shai/gui_state.json."""
    target = gui_state_path(project_root)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return target


# Thread-local carrying the id of the chat tab whose worker is running on
# this thread, so engine print() output can be routed to that tab's
# transcript. Threads spawned by the engine (API/process helpers) do not
# inherit it; their rare direct prints land on the active tab.
_WORKER_TAB = threading.local()


def set_worker_tab_id(tab_id: str | None) -> None:
    _WORKER_TAB.id = tab_id


def get_worker_tab_id() -> str | None:
    return getattr(_WORKER_TAB, "id", None)


class QueueTextStream:
    """Thread-safe text stream that forwards stdout/stderr to a UI queue.

    Essential for `.pyw` / `pythonw.exe` on Windows where `sys.stdout` and
    `sys.stderr` are `None` by default.

    Events are 3-tuples ``(kind, payload, tag)`` normally, and 4-tuples with
    the originating tab id appended when written from a tab worker thread.
    """

    supports_ansi_colors = True

    def __init__(self, event_queue: queue.Queue, tag: str = "system"):
        self._queue = event_queue
        self._tag = tag

    def _put(self, kind: str, payload, tag) -> None:
        tab_id = get_worker_tab_id()
        if tab_id:
            self._queue.put((kind, payload, tag, tab_id))
        else:
            self._queue.put((kind, payload, tag))

    def write(self, data: str) -> int:
        if not data:
            return 0
        cleaned = strip_non_sgr_ansi(str(data))
        if not cleaned:
            return len(data)

        if "\r" not in cleaned:
            self._put("output", cleaned, self._tag)
            return len(data)

        # Handle carriage-return progress/spinner updates without polluting the transcript.
        parts = cleaned.split("\n")
        for line in parts[:-1]:
            resolved = line.rsplit("\r", 1)[-1]
            if strip_ansi(resolved).strip():
                self._put("output", resolved + "\n", self._tag)

        tail = parts[-1]
        if "\r" in tail:
            progress = strip_ansi(tail.rsplit("\r", 1)[-1]).strip()
            self._put("progress", progress, None)
        elif tail:
            self._put("output", tail, self._tag)
        return len(data)

    def flush(self) -> None:
        pass

    def isatty(self) -> bool:
        return False






















class ShaiGuiApp(GuiBuilderMixin, GuiTabsMixin):
    """Main Tkinter desktop application for Shai.

    Supports multiple chat tabs (see modules.ui.gui_tabs): each tab is a
    parallel chat bound to a folder inside a workspace, with its own
    history, mode, queue and cancel event. Engine turns are serialized
    through ``self._engine_lock`` because the engine keeps process-global
    project/provider/task state.
    """

    MODE_LABELS = MODE_LABELS
    ANSI_FG_COLORS = ANSI_FG_COLORS
    ANSI_BG_COLORS = ANSI_BG_COLORS
    PROVIDERS = PROVIDERS

    def __init__(
        self,
        root: tk.Tk,
        initial_project: str | None = None,
        enable_tray: bool = True,
        preload_models: bool = True,
        state_root: pathlib.Path | str | None = None,
        enable_wake_word: bool = True,
        initial_folders: list | None = None,
    ):
        self.root = root
        self.root.title("ShAI — AI Coding Assistant")
        self.root.minsize(450, 600)
        self.root.configure(bg=THEME["bg"])
        self._state_root = pathlib.Path(state_root) if state_root else APP_STATE_ROOT
        self._tray: WindowsTrayIcon | None = None
        self._icon_photo = None

        self._event_queue: queue.Queue = queue.Queue()
        self._poll_after_id: str | None = None
        self._drag_scroll_y: int | None = None
        self._queued_messages: list[str] = []
        self._editing_queued_message = False
        self._busy = False
        self._cancel_event = threading.Event()
        self._has_progress = False
        self._ansi_state: dict | None = None
        self._tool_batch_seq = 0
        self._active_tool_batch: dict | None = None
        self._tool_batches: dict[int, dict] = {}
        self._code_block_seq = 0
        self._code_blocks: dict[int, dict] = {}
        self._table_blocks: list[dict] = []
        self._last_bubble_role: str | None = None
        self._last_task_snapshot: list[tuple[str, str]] | None = None
        self._last_context_key: tuple | None = None
        self._bubble_canvases: list[tk.Canvas] = []
        self._mode = "agent"
        self._input_history: list[str] = []
        self._input_history_idx = 0
        self._speech_session: SpeechToTextSession | None = None
        self._speech_mode: str | None = None
        self._speech_auto_send_after_id: str | None = None
        self._speech_pending_auto_send = False
        self._speech_anim_after_id: str | None = None
        self._speech_anim_step = 0
        self._restore_listening = False
        self._always_on_top = False
        self._start_minimized = False
        self._minimize_to_tray = True
        self._close_to_tray = True
        self._minimize_on_focus_loss = False
        self._sound_cues = True
        self._sound_cue_success = True
        self._sound_cue_error = True
        self._disable_listening = False
        self._wake_words: tuple[str, ...] = DEFAULT_WAKE_WORDS
        self._turn_had_error = False
        self._settings_geometry: dict | None = None
        self._modal_dialog_open = False
        self._wake_word_enabled = bool(enable_wake_word) and sys.platform == "win32"
        self._wake_session: WakeWordSession | None = None

        # Ollama bundling config (persisted in ~/.shai/app_state.json).
        self._ollama_auto_start = True
        self._ollama_models_dir = ""
        self._ollama_manager: OllamaManager | None = None
        self._ollama_dl_state: dict = {
            "models": {},
            "binary_thread": None,
            "binary_pct": 0.0,
            "binary_text": "",
            "dialog": None,
        }

        # Redirect stdout/stderr so print() and pythonw.exe work seamlessly.
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        sys.stdout = QueueTextStream(self._event_queue, "system")
        sys.stderr = QueueTextStream(self._event_queue, "error")

        init_default_logging(engine.load_config())
        set_interaction_handler(GuiInteractionHandler(self._run_on_ui_thread, self.root, sound_enabled=self._sound_cues))
        set_external_cancel_event(self._cancel_event)
        engine.STATUS.on_tool_event = self._on_tool_event
        load_saved_tokens_into_env()

        if initial_project:
            try:
                target = pathlib.Path(initial_project).expanduser().resolve()
                if target.is_dir():
                    engine.set_project_root(target)
            except Exception as exc:
                LOGGER.warning("Could not switch to initial project %s: %s", initial_project, exc)

        self._restore_gui_state()
        self._apply_app_icon(enable_tray=enable_tray)

        self._init_provider_state()
        engine.cleanup_old_backups()
        engine._load_task_plan()

        # Tabs/workspaces (~/.shai/workspaces.json): restores open chats or
        # seeds a default workspace + tab for the initial project. The
        # active tab's history/store become self.history/self.history_store.
        self._init_tabs(initial_project=initial_project, initial_folders=initial_folders)
        previous_provider = self._active_tab.history_store.metadata().get("provider")
        if previous_provider and previous_provider != engine.PROVIDER and engine.PROVIDER != "unknown":
            self._active_tab.history = engine.history_for_new_provider(self._active_tab.history)
        if engine.PROVIDER != "unknown" and engine.MODEL:
            self._active_tab.history_store.save(
                self._active_tab.history, provider=engine.PROVIDER, model=engine.MODEL
            )
            if self._active_tab.provider == "" and self._active_tab.model == "":
                self._active_tab.provider = engine.PROVIDER
                self._active_tab.model = engine.MODEL

        self._build_ui()
        self._bind_active_tab_transcript()
        self._restore_sidebar_state()
        self._sync_input_history()
        self._refresh_header()
        self._append_output(
            f"ShAI GUI ready.\nProject: {engine.ROOT}\n"
            f"Provider: {engine.PROVIDER} | Model: {engine.MODEL or '(not set)'}\n"
            "Switch between Ask (chat only), Read-Only, and Agent (tools) above.\n"
            "Type /help for slash commands. Enter sends; Shift+Enter inserts a newline.\n",
            "system",
        )
        self._render_loaded_history()
        if preload_models and engine.PROVIDER in PROVIDERS:
            if (
                engine.PROVIDER == "ollama"
                and self._ollama_auto_start
                and resolve_ollama_binary("auto") is not None
            ):
                threading.Thread(target=self._auto_start_ollama_worker, daemon=True).start()
            self._load_models_for_provider_async(
                engine.PROVIDER, auto_select_first=False, quiet=True
            )

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_window_unmap)
        self.root.bind("<FocusOut>", self._on_window_focus_out)
        for target in (self.root, self.input_box):
            target.bind("<Control-m>", self._on_mic_cont_shortcut)
            target.bind("<Control-M>", self._on_mic_cont_shortcut)
            target.bind("<Control-t>", lambda _e=None: (self._on_new_tab_clicked(), "break")[1])
            target.bind("<Control-T>", lambda _e=None: (self._on_new_tab_clicked(), "break")[1])
            target.bind("<Control-w>", lambda _e=None: (
                self._close_tab(self._active_tab.id) if self._active_tab else None, "break")[1])
            target.bind("<Control-W>", lambda _e=None: (
                self._close_tab(self._active_tab.id) if self._active_tab else None, "break")[1])
            target.bind("<Control-Shift-A>", lambda _e=None: (self._on_attach_clicked(), "break")[1])
            target.bind("<Control-Shift-a>", lambda _e=None: (self._on_attach_clicked(), "break")[1])
            target.bind("<Control-e>", lambda _e=None: (self._toggle_left_panel(), "break")[1])
            target.bind("<Control-E>", lambda _e=None: (self._toggle_left_panel(), "break")[1])
        self._poll_after_id = self.root.after(50, self._poll_events)
        self.root.after_idle(self._focus_input)
        self._set_speech_state(self._speech_mode)
        if not self._disable_listening:
            if self._restore_listening:
                self.root.after_idle(lambda: self.start_speech_listening(continuous=True))
            elif self._wake_word_enabled:
                self.root.after_idle(self._start_wake_word_listening)

    def _init_provider_state(self):
        saved = load_provider_config()
        saved_provider = saved.get("provider")
        saved_model = saved.get("model")
        if saved_provider in PROVIDERS and saved_model:
            provider, model = initialize_provider(auto_select=True)
            engine.PROVIDER = provider
            engine.MODEL = model
        else:
            engine.PROVIDER = saved_provider if saved_provider in PROVIDERS else "unknown"
            engine.MODEL = saved_model or ""

    def _run_on_ui_thread(self, fn):
        """Execute fn on the Tkinter main thread from a worker thread and wait."""
        if threading.current_thread() is threading.main_thread():
            return fn()
        done = threading.Event()
        box = {}

        def _invoke():
            try:
                box["value"] = fn()
            except Exception as exc:
                box["error"] = exc
            finally:
                done.set()

        self._event_queue.put(("call", _invoke, None))
        done.wait()
        if "error" in box:
            raise box["error"]
        return box.get("value")


    def _refresh_header(self):
        active_tab = getattr(self, "_active_tab", None)
        project_path = pathlib.Path(active_tab.folder) if active_tab is not None else pathlib.Path(engine.ROOT)
        project_name = project_path.name or str(project_path)
        self.root.title(f"ShAI - {project_path}")
        self.project_btn.config(text=f"📁 {project_name}")
        self._project_tooltip.set_text(f"Project: {project_path} (click to switch)")
        self.mode_var.set(MODE_LABELS[self._mode])
        if hasattr(self, "provider_var") and engine.PROVIDER in PROVIDERS:
            self.provider_var.set(engine.PROVIDER)
        if hasattr(self, "model_var"):
            self.model_var.set(engine.MODEL or "")
        self._refresh_context_meter(force=True)
        self._refresh_task_panel(force=True)
        self._refresh_autoapprove_btn()
        self._refresh_attach_btn()

    def _refresh_context_meter(self, force: bool = False):
        history = getattr(self, "history", [])
        key = (len(history), engine.PROVIDER, engine.MODEL)
        if not force and key == self._last_context_key:
            return
        self._last_context_key = key

        estimated = estimate_messages_tokens(history) if history else 0
        context_limit = (
            get_context_window(engine.PROVIDER, engine.MODEL, engine.load_config())
            if engine.PROVIDER != "unknown" and engine.MODEL
            else None
        )
        if context_limit:
            pct = min(100.0, (estimated / float(context_limit)) * 100.0)
            self.context_var.set(
                f"Context: {estimated:,} / {context_limit:,} tokens ({pct:.1f}%)"
            )
            self.context_progress["value"] = pct
        else:
            self.context_var.set(f"Context: ~{estimated:,} tokens")
            self.context_progress["value"] = 0

    def _toggle_autoapprove(self):
        """Toggle YES_TO_ALL (auto-approve all tool actions) and persist it."""
        new_state = not bool(engine.YES_TO_ALL)
        engine.YES_TO_ALL = new_state
        try:
            engine.save_yes_to_all(new_state)
        except Exception:
            LOGGER.exception("Could not persist auto-approve setting")
        self._refresh_autoapprove_btn()

    def _refresh_autoapprove_btn(self):
        """Update the auto-approve button appearance to match YES_TO_ALL."""
        btn = getattr(self, "autoapprove_btn", None)
        if btn is None:
            return
        on = bool(engine.YES_TO_ALL)
        btn.config(
            text="🔓" if on else "🔒",
            bg="#a6e3a1" if on else THEME["surface_alt"],
            fg="#11111b" if on else THEME["fg"],
        )
        tip = getattr(self, "_autoapprove_tooltip", None)
        if tip is not None:
            tip.set_text(
                "Auto-approve mode: ON — every tool action is allowed without a prompt (click to turn off)"
                if on
                else                 "Auto-approve mode: OFF — each tool action asks for approval (click to turn on)"
            )

    def _model_supports_attachments(self):
        """Return True when the current model reports non-text input types (image/file/etc.)."""
        try:
            from modules.model_config import get_model_config
            cfg = get_model_config(engine.PROVIDER, engine.MODEL or "")
            input_types = cfg.get("supported_input_types", ["text"]) or ["text"]
            return any(str(t).strip().lower() not in ("text",) for t in input_types)
        except Exception:
            return False

    def _refresh_attach_btn(self):
        """Enable/disable the attach button based on model capability and set its tooltip."""
        btn = getattr(self, "attach_btn", None)
        if btn is None:
            return
        capable = self._model_supports_attachments()
        btn.config(state="normal" if capable else "disabled",
                   bg=THEME["surface_alt"] if capable else THEME["surface"],
                   fg=THEME["fg"] if capable else THEME["muted"])
        tip = getattr(self, "_attach_tooltip", None)
        if tip is not None:
            model_label = f"{engine.PROVIDER}/{engine.MODEL or '(unset)'}"
            if capable:
                tip.set_text("Attach files or images to the chat (Ctrl+Shift+A)")
            else:
                tip.set_text(
                    f"Attach files or images to the chat — disabled: {model_label} does not "
                    "support file/image input (supported_input_types is text-only)"
                )

    def _on_attach_clicked(self):
        """Open a file picker and insert the chosen file paths into the prompt input."""
        self._modal_dialog_open = True
        try:
            paths = filedialog.askopenfilenames(
                title="Attach files to chat",
                initialdir=str(engine.ROOT),
            )
        finally:
            self._modal_dialog_open = False
        if not paths:
            return
        self.input_box.focus_set()
        current = self.input_box.get("1.0", tk.END).strip()
        if current:
            self.input_box.insert(tk.END, " ")
        self.input_box.insert(tk.END, " ".join(paths))
        self.input_box.see(tk.END)

    def _refresh_task_panel(self, force: bool = False):
        plan = list(getattr(engine, "TASK_PLAN", []) or [])
        snapshot = [(str(item.get("status", "pending")), str(item.get("title", ""))) for item in plan]
        if not force and snapshot == self._last_task_snapshot:
            return
        self._last_task_snapshot = snapshot

        for child in self.task_items_frame.winfo_children():
            child.destroy()

        if not snapshot:
            self.task_panel.pack_forget()
            return

        done_count = sum(1 for status, _ in snapshot if status == "completed")
        self.task_header_var.set(f"Tasks ({done_count}/{len(snapshot)}):")
        status_styles = {
            "completed": ("x", THEME["user"]),
            "in_progress": ("~", THEME["assistant"]),
            "blocked": ("!", THEME["error"]),
            "pending": (" ", THEME["muted"]),
        }
        for status, title in snapshot:
            char, color = status_styles.get(status, (" ", THEME["muted"]))
            tk.Label(
                self.task_items_frame,
                text=f"  [{char}] {title}",
                bg=THEME["surface"],
                fg=color,
                font=("Consolas", 8),
                anchor="w",
            ).pack(fill="x")

        # Show/hide scrollbar based on content height vs canvas height
        self.task_canvas.configure(height=75)
        self.task_canvas.update_idletasks()
        content_height = self.task_canvas.bbox("all")
        if content_height and content_height[3] > 75:
            self.task_scrollbar.pack(side="right", fill="y")
        else:
            self.task_scrollbar.pack_forget()

        if not self.task_panel.winfo_manager():
            self.task_panel.pack(fill="x", padx=10, pady=(2, 2), before=self.context_bar)

    def _refresh_queue_panel(self, force: bool = False):
        """Refresh the message queue panel display."""
        queue = list(self._queued_messages)
        snapshot = [(i, msg) for i, msg in enumerate(queue)]
        if not force and snapshot == getattr(self, "_last_queue_snapshot", None):
            return
        self._last_queue_snapshot = snapshot

        for child in self.queue_items_frame.winfo_children():
            child.destroy()

        if not snapshot:
            self.queue_panel.pack_forget()
            return

        self.queue_header_var.set(f"Message Queue ({len(snapshot)}):")
        for idx, msg in snapshot:
            item_frame = tk.Frame(self.queue_items_frame, bg=THEME["surface"])
            item_frame.pack(fill="x", pady=1)

            # Remove button (packed first on right so it's always visible)
            remove_btn = tk.Button(
                item_frame,
                text="✕",
                command=lambda i=idx: self._remove_queued_message(i),
                bg=THEME["error"],
                fg="#11111b",
                activebackground="#f38ba8",
                activeforeground="#11111b",
                relief="flat",
                padx=4,
                pady=0,
                font=("Segoe UI", 7, "bold"),
            )
            remove_btn.pack(side="right", padx=(2, 0))
            ToolTip(remove_btn, "Remove from queue")

            # Edit button
            edit_btn = tk.Button(
                item_frame,
                text="✎",
                command=lambda i=idx: self._edit_queued_message(i),
                bg=THEME["button_bg"],
                fg=THEME["fg"],
                activebackground=THEME["button_active"],
                activeforeground=THEME["fg"],
                relief="flat",
                padx=4,
                pady=0,
                font=("Segoe UI", 7, "bold"),
            )
            edit_btn.pack(side="right", padx=(2, 0))
            ToolTip(edit_btn, "Edit message")

            # Move down button
            down_btn = tk.Button(
                item_frame,
                text="▼",
                command=lambda i=idx: self._move_queued_message(i, 1),
                bg=THEME["button_bg"],
                fg=THEME["fg"],
                activebackground=THEME["button_active"],
                activeforeground=THEME["fg"],
                relief="flat",
                padx=4,
                pady=0,
                font=("Segoe UI", 7),
                state="normal" if idx < len(snapshot) - 1 else "disabled",
            )
            down_btn.pack(side="right", padx=(2, 0))
            ToolTip(down_btn, "Move down")

            # Move up button
            up_btn = tk.Button(
                item_frame,
                text="▲",
                command=lambda i=idx: self._move_queued_message(i, -1),
                bg=THEME["button_bg"],
                fg=THEME["fg"],
                activebackground=THEME["button_active"],
                activeforeground=THEME["fg"],
                relief="flat",
                padx=4,
                pady=0,
                font=("Segoe UI", 7),
                state="normal" if idx > 0 else "disabled",
            )
            up_btn.pack(side="right", padx=(2, 0))
            ToolTip(up_btn, "Move up")

            # Message preview (truncated) - packed last so it takes remaining space
            preview = msg[:80] + ("..." if len(msg) > 80 else "")
            tk.Label(
                item_frame,
                text=f"  {idx + 1}. {preview}",
                bg=THEME["surface"],
                fg=THEME["fg"],
                font=("Consolas", 8),
                anchor="w",
                cursor="hand2",
            ).pack(side="left", fill="x", expand=True)

        # Pack queue panel before context_bar (after task_panel if visible)
        if not self.queue_panel.winfo_manager():
            if self.task_panel.winfo_manager():
                self.queue_panel.pack(fill="x", padx=10, pady=(2, 2), before=self.context_bar)
            else:
                self.queue_panel.pack(fill="x", padx=10, pady=(2, 2), before=self.context_bar)

        # Show/hide scrollbar based on content height vs canvas height
        self.queue_canvas.configure(height=50)
        self.queue_canvas.update_idletasks()
        content_height = self.queue_canvas.bbox("all")
        if content_height and content_height[3] > 50:
            self.queue_scrollbar.pack(side="right", fill="y")
        else:
            self.queue_scrollbar.pack_forget()

    def _on_queue_items_configure(self, event):
        """Update scroll region when items frame changes size."""
        self.queue_canvas.configure(scrollregion=self.queue_canvas.bbox("all"))

    def _on_queue_canvas_configure(self, event):
        """Update canvas window width when canvas resizes."""
        self.queue_canvas.itemconfig(self.queue_canvas_window, width=event.width)

    def _on_queue_mousewheel(self, event):
        """Handle mouse wheel scrolling on the queue canvas."""
        self.queue_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _on_task_items_configure(self, event):
        """Update scroll region when task items frame changes size."""
        self.task_canvas.configure(scrollregion=self.task_canvas.bbox("all"))

    def _on_task_canvas_configure(self, event):
        """Update canvas window width when task canvas resizes."""
        self.task_canvas.itemconfig(self.task_canvas_window, width=event.width)

    def _on_task_mousewheel(self, event):
        """Handle mouse wheel scrolling on the task canvas."""
        self.task_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    def _clear_message_queue(self):
        """Clear all queued messages."""
        self._queued_messages.clear()
        self._refresh_queue_panel(force=True)

    def _send_all_queued(self):
        """Send all queued messages sequentially."""
        if not self._queued_messages:
            return
        # The _poll_events already handles sending queued messages one by one
        # when a turn completes. This just ensures the first one starts if idle.
        if not self._busy:
            next_msg = self._queued_messages.pop(0)
            self._submit_text(next_msg)
        self._refresh_queue_panel(force=True)

    def _remove_queued_message(self, index: int):
        """Remove a specific message from the queue."""
        if 0 <= index < len(self._queued_messages):
            self._queued_messages.pop(index)
            self._refresh_queue_panel(force=True)

    def _edit_queued_message(self, index: int):
        """Remove a specific message from the queue and put it in the input box for editing."""
        if 0 <= index < len(self._queued_messages):
            msg = self._queued_messages.pop(index)
            self._refresh_queue_panel(force=True)
            # Put the message in the input box for editing
            self.input_box.delete("1.0", tk.END)
            self.input_box.insert("1.0", msg)
            self.input_box.focus_set()
            # Mark that we're editing a queued message so send will just re-queue it
            self._editing_queued_message = True

    def _move_queued_message(self, index: int, direction: int):
        """Move a queued message up or down."""
        new_index = index + direction
        if 0 <= new_index < len(self._queued_messages):
            self._queued_messages[index], self._queued_messages[new_index] = (
                self._queued_messages[new_index],
                self._queued_messages[index],
            )
            self._refresh_queue_panel(force=True)

    def _collapse_active_tool_batch(self):
        batch = self._active_tool_batch
        if batch is None:
            return
        if not batch["collapsed"]:
            batch["collapsed"] = True
            self.transcript.tag_config(batch["body_tag"], elide=True)
            self._update_tool_batch_header(batch)
        self._active_tool_batch = None

    def _insert_styled_text(self, text: str, tag: str = "system", target: tk.Text | None = None):
        widget = target or self.transcript
        if "\x1b[" in text or self._ansi_state is not None:
            segments, new_state = parse_ansi_segments(text, self._ansi_state)
            has_active_style = any(new_state.values())
            self._ansi_state = new_state if has_active_style else None
            for chunk, style in segments:
                tags: list[str] = []
                if style.get("fg") in ANSI_FG_COLORS:
                    tags.append(f"ansi_fg_{style['fg']}")
                elif style.get("dim"):
                    tags.append("ansi_dim")
                elif tag:
                    tags.append(tag)
                if style.get("bg") in ANSI_BG_COLORS:
                    tags.append(f"ansi_bg_{style['bg']}")
                if style.get("bold"):
                    tags.append("ansi_bold")
                if style.get("underline"):
                    tags.append("ansi_underline")
                self._insert_markdown_text(chunk, tag, target=widget, base_tags=tuple(tags))
        else:
            self._insert_markdown_text(text, tag, target=widget)

    def _configure_markdown_tags(
        self, widget: tk.Text, base_bg: str | None = None, base_fg: str | None = None
    ):
        widget.tag_config("md_bold", font=("Segoe UI", 10, "bold"))
        widget.tag_config("md_italic", font=("Segoe UI", 10, "italic"))
        widget.tag_config(
            "md_code", background="#282a3e", foreground="#f9e2af", font=("Consolas", 9)
        )
        widget.tag_config("md_link", foreground=THEME["accent"], underline=True)
        widget.tag_config(
            "md_h1", foreground=THEME["accent"], font=("Segoe UI", 12, "bold"), spacing1=4, spacing3=2
        )
        widget.tag_config(
            "md_h2", foreground=THEME["accent"], font=("Segoe UI", 11, "bold"), spacing1=3, spacing3=2
        )
        widget.tag_config(
            "md_h3", foreground="#b4befe", font=("Segoe UI", 10, "bold"), spacing1=2, spacing3=1
        )
        widget.tag_config(
            "md_quote", foreground=THEME["muted"], font=("Segoe UI", 10, "italic")
        )
        if base_bg:
            widget.tag_config(
                "user",
                foreground=base_fg or THEME["user"],
                background=base_bg,
                font=("Segoe UI", 10),
            )
            widget.tag_config(
                "assistant",
                foreground=base_fg or THEME["fg"],
                background=base_bg,
                font=("Segoe UI", 10),
            )
        widget.tag_config("ansi_bold", font=("Segoe UI", 10, "bold"))
        widget.tag_config("ansi_dim", foreground=THEME["muted"])
        widget.tag_config("ansi_underline", underline=True)
        for code, color in ANSI_FG_COLORS.items():
            widget.tag_config(f"ansi_fg_{code}", foreground=color)
        for code, color in ANSI_BG_COLORS.items():
            widget.tag_config(f"ansi_bg_{code}", background=color)

    def _insert_markdown_text(
        self,
        text: str,
        tag: str = "system",
        target: tk.Text | None = None,
        base_tags: tuple[str, ...] | None = None,
    ):
        widget = target or self.transcript
        root_tags = base_tags if base_tags is not None else ((tag,) if tag else ())
        if tag not in ("assistant", "system", "user"):
            widget.insert(tk.END, text, root_tags)
            return
        lines = text.splitlines(keepends=True)
        for line in lines:
            ending = "\n" if line.endswith("\n") else ""
            raw = line[:-1] if ending else line
            stripped = raw.lstrip()
            extra_line_tags: tuple[str, ...] = ()
            if tag != "user":
                if stripped.startswith("### "):
                    raw = stripped[4:]
                    extra_line_tags = ("md_h3",)
                elif stripped.startswith("## "):
                    raw = stripped[3:]
                    extra_line_tags = ("md_h2",)
                elif stripped.startswith("# "):
                    raw = stripped[2:]
                    extra_line_tags = ("md_h1",)
                elif stripped.startswith("> "):
                    raw = "│ " + stripped[2:]
                    extra_line_tags = ("md_quote",)
                elif stripped.startswith(("- ", "* ")):
                    indent = raw[: len(raw) - len(stripped)]
                    raw = f"{indent}• {stripped[2:]}"
            for span_text, span_tags in parse_markdown_inline(raw):
                combined = tuple(t for t in (*root_tags, *extra_line_tags, *span_tags) if t)
                widget.insert(tk.END, span_text, combined)
            if ending:
                widget.insert(tk.END, ending, root_tags)

    @staticmethod
    def _draw_rounded_rect(
        canvas: tk.Canvas, x1: int, y1: int, x2: int, y2: int, r: int = 12, **kwargs
    ) -> int:
        r = max(2, min(r, (x2 - x1) // 2, (y2 - y1) // 2))
        points = (
            x1 + r, y1,
            x2 - r, y1,
            x2, y1,
            x2, y1 + r,
            x2, y2 - r,
            x2, y2,
            x2 - r, y2,
            x1 + r, y2,
            x1, y2,
            x1, y2 - r,
            x1, y1 + r,
            x1, y1,
        )
        return canvas.create_polygon(points, smooth=True, **kwargs)

    def _is_in_transcript_area(self, widget: tk.Misc | None) -> bool:
        cur = widget
        while cur is not None:
            if cur is self.transcript_frame or cur is self.transcript:
                return True
            cur = getattr(cur, "master", None)
        return False

    def _on_global_mousewheel(self, event):
        try:
            if not self.transcript.winfo_exists():
                return None
            target = self.root.winfo_containing(event.x_root, event.y_root) or event.widget
        except (tk.TclError, AttributeError, KeyError):
            # winfo_containing() raises KeyError (e.g. 'popdown') when the
            # pointer is over a Tk-internal widget such as a posted tk.Menu
            # or ttk.Combobox dropdown: Tk created it, so it is missing from
            # Python's widget children dict that _nametowidget() walks.
            # Fall back to event.widget, which is outside the transcript
            # for such popdowns, so the transcript does not scroll behind them.
            target = getattr(event, "widget", None)
        if self._is_in_transcript_area(target):
            return self._on_child_mousewheel(event)
        return None

    def _on_child_mousewheel(self, event):
        delta = getattr(event, "delta", 0)
        if delta:
            px = int(-delta / 2)
            if px == 0:
                px = -8 if delta > 0 else 8
            self.transcript.yview_scroll(px, "pixels")
        elif getattr(event, "num", None) == 4:
            self.transcript.yview_scroll(-40, "pixels")
        elif getattr(event, "num", None) == 5:
            self.transcript.yview_scroll(40, "pixels")
        return "break"

    def _on_transcript_drag_start(self, event):
        self._drag_scroll_y = getattr(event, "y_root", None)
        return "break"

    def _on_transcript_drag_move(self, event):
        y_root = getattr(event, "y_root", None)
        if y_root is not None and self._drag_scroll_y is not None:
            dy = self._drag_scroll_y - y_root
            self._drag_scroll_y = y_root
            if dy:
                self.transcript.yview_scroll(dy, "pixels")
        return "break"

    def _bind_transcript_scroll(self, widget: tk.Misc):
        widget.bind("<MouseWheel>", self._on_child_mousewheel)
        widget.bind("<Shift-MouseWheel>", lambda _e: "break")
        widget.bind("<Button-4>", self._on_child_mousewheel)
        widget.bind("<Button-5>", self._on_child_mousewheel)
        widget.bind("<Button-2>", self._on_transcript_drag_start)
        widget.bind("<B2-Motion>", self._on_transcript_drag_move)
        for child in widget.winfo_children():
            self._bind_transcript_scroll(child)

    def _insert_rounded_bubble(
        self,
        role_tag: str,
        text: str,
        timestamp: str | None = None,
        is_history: bool = False,
    ):
        cleaned = text.strip()
        if not cleaned:
            return
        is_user = role_tag == "user"
        display_text = cleaned[4:].strip() if is_user and cleaned.startswith("You:") else cleaned
        if not display_text:
            return

        if is_history:
            bubble_bg = "#1c332b" if is_user else "#1e2238"
            bubble_border = "#2d5446" if is_user else "#313654"
            sender_fg = THEME["user"] if is_user else THEME["assistant"]
            body_fg = THEME["user"] if is_user else THEME["fg"]
        else:
            bubble_bg = "#1c332b" if is_user else "#1e2238"
            bubble_border = "#2d5446" if is_user else "#313654"
            sender_fg = THEME["user"] if is_user else THEME["assistant"]
            body_fg = THEME["user"] if is_user else THEME["fg"]
        sender_label = "You" if is_user else "ShAI"
        ts_text = timestamp or datetime.now().strftime("%H:%M")
        show_header = self._last_bubble_role != role_tag
        self._last_bubble_role = role_tag

        canvas = tk.Canvas(
            self.transcript,
            bg=THEME["surface"],
            highlightthickness=0,
            borderwidth=0,
        )
        self._bubble_canvases.append(canvas)

        inner = tk.Frame(canvas, bg=bubble_bg, padx=10, pady=8)
        if show_header:
            hdr = tk.Frame(inner, bg=bubble_bg)
            hdr.pack(fill="x", pady=(0, 3))
            tk.Label(
                hdr,
                text=sender_label,
                bg=bubble_bg,
                fg=sender_fg,
                font=("Segoe UI", 8, "bold"),
            ).pack(side="left")
            tk.Label(
                hdr,
                text=ts_text,
                bg=bubble_bg,
                fg=THEME["muted"],
                font=("Segoe UI", 8),
            ).pack(side="right", padx=(14, 0))

        plain_text = strip_ansi(display_text)
        transcript_px = max(400, self.transcript.winfo_width() - 32)
        max_chars = max(24, min(62, int(transcript_px * 0.72 / 8)))
        max_line_len = max((len(l) for l in plain_text.splitlines()), default=1)
        body_w = max(14, min(max_chars, max_line_len + 2))

        body_holder = tk.Frame(inner, bg=bubble_bg)
        body_holder.pack(fill="x", expand=True)

        body = tk.Text(
            body_holder,
            wrap="word",
            bg=bubble_bg,
            fg=body_fg,
            relief="flat",
            borderwidth=0,
            highlightthickness=0,
            font=("Segoe UI", 10),
            width=body_w,
            height=1,
        )
        self._configure_markdown_tags(body, base_bg=bubble_bg, base_fg=body_fg)
        self._insert_styled_text(display_text, role_tag, target=body)
        est_lines = sum(
            max(1, len(textwrap.wrap(ln, width=max(1, body_w - 1), break_long_words=True, break_on_hyphens=False)))
            for ln in (plain_text.splitlines() or [""])
        )
        body.config(height=max(1, est_lines), state="disabled")
        body.pack(fill="both", expand=True)

        win_id = canvas.create_window(2, 2, window=inner, anchor="nw")

        def _sync_bubble(_event=None):
            if body.winfo_width() > 40:
                actual = int((body.count("1.0", tk.END, "displaylines") or (1,))[0] or 1)
                if actual != int(body.cget("height")):
                    body.config(height=max(1, actual))
                ypix = body.count("1.0", tk.END, "ypixels")
                if ypix and ypix[0]:
                    target_h = int(ypix[0]) + 4
                    body_holder.pack_propagate(False)
                    body_holder.config(width=max(80, body.winfo_reqwidth()), height=target_h)
            inner.update_idletasks()
            w = max(120, inner.winfo_reqwidth() + 4)
            h = max(36, inner.winfo_reqheight() + 4)
            canvas.config(width=w, height=h)
            canvas.delete("bubble_bg")
            bg_id = self._draw_rounded_rect(
                canvas, 1, 1, w - 1, h - 1, r=12, fill=bubble_bg, outline=bubble_border, width=1, tags="bubble_bg"
            )
            canvas.tag_lower(bg_id, win_id)

        inner.bind("<Configure>", _sync_bubble)
        body.bind("<Configure>", _sync_bubble)
        _sync_bubble()
        self.root.after_idle(_sync_bubble)

        self._bind_transcript_scroll(canvas)

        align_tag = "bubble_right" if is_user else "bubble_left"
        self.transcript.insert(tk.END, cleaned + "\n", ("bubble_hidden",))
        line_start = self.transcript.index(tk.END + "-1c")
        self.transcript.window_create(tk.END, window=canvas, pady=5)
        self.transcript.insert(tk.END, "\n")
        self.transcript.tag_add(align_tag, line_start, self.transcript.index(tk.END + "-1c"))

    def _diff_title(self, lines: list[str]) -> str:
        for line in lines[:4]:
            if line.startswith("diff --git "):
                parts = line.split()
                if len(parts) >= 4:
                    return f"diff: {parts[3][2:] if parts[3].startswith('b/') else parts[3]}"
            if line.startswith("+++ "):
                path = line[4:].strip()
                return f"diff: {path[2:] if path.startswith('b/') else path}"
        return "diff"

    def _diff_line_tag(self, line: str) -> str:
        if line.startswith(("diff --git ", "index ", "--- ", "+++ ", "new file ", "deleted file ", "old mode ", "new mode ", "rename ")):
            return "diff_file"
        if line.startswith("@@ "):
            return "diff_hunk"
        if line.startswith("+"):
            return "diff_add"
        if line.startswith("-"):
            return "diff_del"
        return "diff_ctx"

    def _format_code_block_header(self, block: dict) -> str:
        arrow = "▶" if block["collapsed"] else "▼"
        label = block["label"]
        total = block["total"]
        if block["collapsed"]:
            hidden = total - CODE_PREVIEW_LINES
            return f" {arrow} {label} ({total} lines, {hidden} hidden — click to expand)\n"
        return f" {arrow} {label} ({total} lines — click to collapse)\n"

    def _toggle_code_block(self, block_id: int):
        block = self._code_blocks.get(block_id)
        if not block:
            return
        block["collapsed"] = not block["collapsed"]
        self.transcript.tag_config(block["body_tag"], elide=block["collapsed"])
        header_lbl = block.get("header_label")
        if header_lbl is not None:
            header_lbl.config(text=self._format_code_block_header(block).strip())
        body_text = block.get("body_text")
        if body_text is not None:
            self._populate_code_box_text(block)
        ranges = self.transcript.tag_ranges(block["header_tag"])
        if len(ranges) >= 2:
            self.transcript.config(state="normal")
            self.transcript.replace(
                ranges[0],
                ranges[1],
                self._format_code_block_header(block),
                ("code_header", block["header_tag"]),
            )
            self.transcript.config(state="disabled")

    def _populate_code_box_text(self, block: dict):
        body_text: tk.Text = block["body_text"]
        lines: list[str] = block["lines"]
        is_diff = block["lang"] == "diff"
        visible = lines[:CODE_PREVIEW_LINES] if block["collapsed"] else lines
        body_text.config(state="normal")
        body_text.delete("1.0", tk.END)
        for idx, line in enumerate(visible):
            clean_line = strip_ansi(line)
            line_tag = self._diff_line_tag(clean_line) if is_diff else "code"
            suffix = "\n" if idx < len(visible) - 1 else ""
            body_text.insert(tk.END, clean_line + suffix, (line_tag,))
        body_text.config(height=max(1, min(len(visible), 22)), state="disabled")

    def _copy_code_block(self, block: dict, copy_btn: tk.Button):
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(strip_ansi(l) for l in block["lines"]))
            copy_btn.config(text="Copied!")
            self.root.after(1200, lambda: copy_btn.winfo_exists() and copy_btn.config(text="Copy"))
        except tk.TclError:
            pass

    def _open_code_popout(self, block: dict):
        if is_popups_disabled():
            return
        win = tk.Toplevel(self.root)
        win.title(f"ShAI — {block.get('label', 'code')}")
        win.configure(bg=THEME["bg"])
        win.geometry("760x520")
        win.minsize(420, 280)

        top = tk.Frame(win, bg=THEME["surface"], padx=10, pady=6)
        top.pack(fill="x")
        tk.Label(
            top,
            text=f"{block.get('label', 'code')} ({block.get('total', 0)} lines)",
            bg=THEME["surface"],
            fg=THEME["accent"],
            font=("Consolas", 10, "bold"),
            anchor="w",
        ).pack(side="left", fill="x", expand=True)
        copy_btn = tk.Button(
            top,
            cursor="hand2",
            text="Copy",
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=10,
            pady=3,
            font=("Segoe UI", 9),
        )
        copy_btn.config(command=lambda: self._copy_code_block(block, copy_btn))
        copy_btn.pack(side="right")

        body_frame = tk.Frame(win, bg=THEME["bg"], padx=8, pady=8)
        body_frame.pack(fill="both", expand=True)
        v_scroll = ttk.Scrollbar(body_frame, orient="vertical", style="ShAI.Vertical.TScrollbar")
        v_scroll.pack(side="right", fill="y")
        h_scroll = ttk.Scrollbar(body_frame, orient="horizontal", style="ShAI.Horizontal.TScrollbar")
        h_scroll.pack(side="bottom", fill="x")

        txt = tk.Text(
            body_frame,
            wrap="none",
            bg="#11111b",
            fg=THEME["fg"],
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 10),
            yscrollcommand=v_scroll.set,
            xscrollcommand=h_scroll.set,
        )
        txt.tag_config("code", background="#11111b", foreground=THEME["fg"])
        txt.tag_config("diff_file", background="#1e2030", foreground=THEME["accent"], font=("Consolas", 10, "bold"))
        txt.tag_config("diff_hunk", background="#1b2432", foreground="#94e2d5", font=("Consolas", 10, "bold"))
        txt.tag_config("diff_add", background="#193326", foreground="#a6e3a1")
        txt.tag_config("diff_del", background="#3b1e28", foreground="#f38ba8")
        txt.tag_config("diff_ctx", background="#11111b", foreground="#bac2de")

        is_diff = block.get("lang") == "diff"
        lines = block.get("lines", [])
        for idx, line in enumerate(lines):
            clean = strip_ansi(line)
            line_tag = self._diff_line_tag(clean) if is_diff else "code"
            suffix = "\n" if idx < len(lines) - 1 else ""
            txt.insert(tk.END, clean + suffix, (line_tag,))
        txt.config(state="disabled")
        txt.pack(side="left", fill="both", expand=True)
        v_scroll.config(command=txt.yview)
        h_scroll.config(command=txt.xview)
        center_window(win, width=760, height=520)
        win.lift()
        win.focus_force()
        return win

    def _insert_code_lines(self, lang: str, lines: list[str], extra_tag: str | None = None):
        is_diff = lang == "diff"
        for line in lines:
            clean_line = strip_ansi(line)
            base_tag = self._diff_line_tag(clean_line) if is_diff else "code"
            tags = (base_tag, extra_tag) if extra_tag else (base_tag,)
            self.transcript.insert(tk.END, clean_line + "\n", tags)

    def _on_transcript_configure(self, event):
        box_w = max(200, event.width - 44)
        try:
            self.transcript.xview_moveto(0)
        except tk.TclError:
            pass
        for block in self._code_blocks.values():
            spacer = block.get("width_spacer")
            if spacer is not None:
                try:
                    if spacer.winfo_exists():
                        spacer.config(width=box_w)
                except tk.TclError:
                    pass
        for tblock in self._table_blocks:
            outer = tblock.get("outer")
            if outer is None:
                continue
            try:
                if not outer.winfo_exists():
                    continue
            except tk.TclError:
                continue
            col_widths = self._compute_table_col_widths(
                tblock["col_max_chars"], box_w
            )
            for c_idx, lbl_list in enumerate(tblock["col_labels"]):
                wl = col_widths[c_idx]
                for lbl in lbl_list:
                    lbl.config(wraplength=wl)
        # Resize bubble canvases to fit new transcript width
        self._resize_bubble_canvases(box_w)

    def _resize_bubble_canvases(self, box_w: int):
        """Resize all bubble canvases to fit within the transcript width."""
        for canvas in self._bubble_canvases:
            try:
                if not canvas.winfo_exists():
                    continue
            except tk.TclError:
                continue
            # Get the inner frame (first child of canvas)
            children = canvas.winfo_children()
            if not children:
                continue
            inner = children[0]
            # Update the inner frame's wraplength for text widgets
            self._update_bubble_wraplengths(inner, box_w)
            # Force inner to recalculate size
            inner.update_idletasks()
            # Update canvas size
            w = max(120, inner.winfo_reqwidth() + 4)
            h = max(36, inner.winfo_reqheight() + 4)
            canvas.config(width=w, height=h)
            # Redraw the rounded rectangle background
            canvas.delete("bubble_bg")
            # Get the window item (the inner frame)
            items = canvas.find_all()
            if items:
                win_id = items[0]
                # Determine bubble colors from the inner frame
                bubble_bg = inner.cget("bg")
                # Try to determine border color from theme
                bubble_border = "#2d5446" if bubble_bg == "#1c332b" else "#313654"
                self._draw_rounded_rect(
                    canvas, 1, 1, w - 1, h - 1, r=12, fill=bubble_bg, outline=bubble_border, width=1, tags="bubble_bg"
                )
                canvas.tag_lower("bubble_bg", win_id)

    def _update_bubble_wraplengths(self, widget, box_w: int):
        """Recursively update wraplength for all Text and Label widgets in a bubble."""
        for child in widget.winfo_children():
            if isinstance(child, tk.Text):
                # Text widget: use wrap option instead of wraplength
                child.config(wrap="word")
            elif isinstance(child, tk.Label):
                # Label widget: set wraplength
                child.config(wraplength=max(80, box_w - 40))
            # Recurse into nested frames
            if isinstance(child, (tk.Frame, tk.LabelFrame)):
                self._update_bubble_wraplengths(child, box_w)

    def _insert_code_block(self, lang: str, lines: list[str]):
        label = self._diff_title(lines) if lang == "diff" else (lang or "code")
        self._code_block_seq += 1
        block_id = self._code_block_seq
        header_tag = f"code_hdr_{block_id}"
        body_tag = f"code_body_{block_id}"
        collapsible = len(lines) > CODE_PREVIEW_LINES
        block = {
            "id": block_id,
            "lang": lang,
            "label": label,
            "lines": list(lines),
            "total": len(lines),
            "header_tag": header_tag,
            "body_tag": body_tag,
            "collapsed": collapsible,
        }
        self._code_blocks[block_id] = block
        self.transcript.tag_config(body_tag, elide=collapsible)

        box = tk.Frame(
            self.transcript,
            bg="#11111b",
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        block["box_frame"] = box

        t_width = self.transcript.winfo_width()
        box_w = max(200, (t_width if t_width > 40 else 360) - 40)
        width_spacer = tk.Frame(box, width=box_w, height=1, bg="#11111b")
        width_spacer.pack(fill="x")
        block["width_spacer"] = width_spacer

        header_bar = tk.Frame(box, bg="#1e2030", padx=8, pady=4)
        header_bar.pack(fill="x")

        popout_btn = tk.Button(
            header_bar,
            cursor="hand2",
            text="↗",
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8, "bold"),
            command=lambda b=block: self._open_code_popout(b),
        )
        popout_btn.pack(side="right", padx=(4, 0))
        ToolTip(popout_btn, "Open in separate window")
        block["popout_btn"] = popout_btn

        copy_btn = tk.Button(
            header_bar,
            cursor="hand2",
            text="Copy",
            bg=THEME["button_bg"],
            fg=THEME["fg"],
            activebackground=THEME["button_active"],
            activeforeground=THEME["fg"],
            relief="flat",
            padx=6,
            pady=1,
            font=("Segoe UI", 8),
        )
        copy_btn.config(command=lambda b=block, btn=copy_btn: self._copy_code_block(b, btn))
        copy_btn.pack(side="right", padx=(6, 0))
        block["copy_btn"] = copy_btn

        hdr_title = (
            self._format_code_block_header(block).strip()
            if collapsible
            else f"{label} ({len(lines)} lines)"
        )
        header_lbl = tk.Label(
            header_bar,
            text=hdr_title,
            width=1,
            bg="#1e2030",
            fg=THEME["accent"],
            font=("Consolas", 9, "bold"),
            anchor="w",
            cursor="hand2" if collapsible else "",
        )
        header_lbl.pack(side="left", fill="x", expand=True)
        block["header_label"] = header_lbl

        if collapsible:
            for w in (header_bar, header_lbl):
                w.bind("<Button-1>", lambda _e, bid=block_id: self._toggle_code_block(bid))

        h_scroll = ttk.Scrollbar(
            box,
            orient="horizontal",
            style="ShAI.Horizontal.TScrollbar",
        )
        body_text = tk.Text(
            box,
            wrap="none",
            width=1,
            bg="#11111b",
            fg=THEME["fg"],
            relief="flat",
            padx=8,
            pady=6,
            font=("Consolas", 9),
            height=max(1, min(CODE_PREVIEW_LINES if collapsible else len(lines), 22)),
            borderwidth=0,
            highlightthickness=0,
            xscrollcommand=h_scroll.set,
        )
        h_scroll.config(command=body_text.xview)
        body_text.tag_config("code", background="#11111b", foreground=THEME["fg"])
        body_text.tag_config("diff_file", background="#1e2030", foreground=THEME["accent"], font=("Consolas", 9, "bold"))
        body_text.tag_config("diff_hunk", background="#1b2432", foreground="#94e2d5", font=("Consolas", 9, "bold"))
        body_text.tag_config("diff_add", background="#193326", foreground="#a6e3a1")
        body_text.tag_config("diff_del", background="#3b1e28", foreground="#f38ba8")
        body_text.tag_config("diff_ctx", background="#11111b", foreground="#bac2de")
        body_text.pack(fill="x", expand=True)
        h_scroll.pack(fill="x")
        block["h_scroll"] = h_scroll
        block["body_text"] = body_text
        self._populate_code_box_text(block)
        self._bind_transcript_scroll(box)
        body_text.bind(
            "<Shift-MouseWheel>",
            lambda e, bt=body_text: (
                bt.xview_scroll(int(-e.delta / 60) or (-1 if e.delta > 0 else 1), "units"),
                "break",
            )[1],
        )

        self.transcript.window_create(tk.END, window=box, padx=10, pady=4, stretch=True)
        self.transcript.insert(tk.END, "\n")

    @staticmethod
    def _compute_table_col_widths(col_max_chars: list[int], box_w: int) -> list[int]:
        num_cols = max(1, len(col_max_chars))
        content_budget = max(100, box_w - (18 * num_cols) - 4)
        weights = [max(5, min(m, 40)) for m in col_max_chars]
        total_w = max(1, sum(weights))
        widths = [max(44, int(content_budget * w / total_w)) for w in weights]
        if sum(widths) > content_budget:
            scale = content_budget / float(sum(widths))
            widths = [max(36, int(w * scale)) for w in widths]
        return widths

    @staticmethod
    def _clean_table_cell_text(raw: str) -> tuple[str, bool]:
        spans = parse_markdown_inline(raw)
        if not spans:
            return raw, False
        text = "".join(s for s, _ in spans)
        all_bold = all("md_bold" in tags for _, tags in spans)
        return text, all_bold

    def _insert_table_block(self, headers: list[str], rows: list[list[str]]):
        t_width = self.transcript.winfo_width()
        box_w = max(200, (t_width if t_width > 40 else 360) - 44)
        num_cols = max(1, len(headers))

        clean_headers = [self._clean_table_cell_text(h) for h in headers]
        clean_rows = [[self._clean_table_cell_text(c) for c in r] for r in rows]

        col_max_chars = [
            max([len(clean_headers[c][0])] + [len(r[c][0]) for r in clean_rows])
            for c in range(num_cols)
        ]
        col_widths = self._compute_table_col_widths(col_max_chars, box_w)

        outer = tk.Frame(
            self.transcript,
            bg=THEME["border"],
            highlightthickness=1,
            highlightbackground=THEME["border"],
        )
        grid_frame = tk.Frame(outer, bg=THEME["border"])
        grid_frame.pack(fill="both", expand=True)

        col_labels: list[list[tk.Label]] = [[] for _ in range(num_cols)]

        for c_idx, (h_text, _) in enumerate(clean_headers):
            cell = tk.Label(
                grid_frame,
                text=h_text,
                bg="#1e2030",
                fg=THEME["accent"],
                font=("Segoe UI", 9, "bold"),
                anchor="w",
                justify="left",
                padx=8,
                pady=5,
                wraplength=col_widths[c_idx],
            )
            cell.grid(row=0, column=c_idx, sticky="nsew", padx=(0, 1 if c_idx < num_cols - 1 else 0), pady=(0, 1))
            grid_frame.columnconfigure(c_idx, weight=max(1, col_max_chars[c_idx]))
            col_labels[c_idx].append(cell)

        for r_idx, row in enumerate(clean_rows, start=1):
            row_bg = "#11111b" if r_idx % 2 == 1 else "#181825"
            for c_idx, (val, is_bold) in enumerate(row):
                cell = tk.Label(
                    grid_frame,
                    text=val,
                    bg=row_bg,
                    fg=THEME["fg"],
                    font=("Segoe UI", 9, "bold" if is_bold else "normal"),
                    anchor="w",
                    justify="left",
                    padx=8,
                    pady=4,
                    wraplength=col_widths[c_idx],
                )
                cell.grid(
                    row=r_idx,
                    column=c_idx,
                    sticky="nsew",
                    padx=(0, 1 if c_idx < num_cols - 1 else 0),
                    pady=(0, 1 if r_idx < len(clean_rows) else 0),
                )
                col_labels[c_idx].append(cell)

        self._table_blocks.append({
            "outer": outer,
            "col_max_chars": col_max_chars,
            "col_labels": col_labels,
        })
        self._bind_transcript_scroll(outer)
        raw_table = "\n".join(
            " | ".join(c[0] for c in r) for r in [clean_headers, *clean_rows]
        )
        self.transcript.insert(tk.END, raw_table + "\n", ("bubble_hidden",))
        self.transcript.window_create(tk.END, window=outer, padx=10, pady=6)
        self.transcript.insert(tk.END, "\n")

    def _insert_session_separator(self, label: str = "Current Session"):
        self._last_bubble_role = None
        self.transcript.config(state="normal")
        sep = tk.Frame(self.transcript, bg=THEME["surface"])
        t_width = self.transcript.winfo_width()
        sep_w = max(240, (t_width if t_width > 40 else 360) - 36)
        width_spacer = tk.Frame(sep, width=sep_w, height=1, bg=THEME["surface"])
        width_spacer.pack(fill="x")
        row = tk.Frame(sep, bg=THEME["surface"])
        row.pack(fill="x", pady=2)
        tk.Frame(row, bg=THEME["border"], height=1).pack(side="left", fill="x", expand=True)
        tk.Label(
            row,
            text=f"  {label}  ",
            bg=THEME["surface"],
            fg=THEME["muted"],
            font=("Segoe UI", 8, "bold"),
        ).pack(side="left")
        tk.Frame(row, bg=THEME["border"], height=1).pack(side="left", fill="x", expand=True)
        self._bind_transcript_scroll(sep)
        self.transcript.insert(tk.END, f"--- {label} ---\n", ("bubble_hidden",))
        self.transcript.window_create(tk.END, window=sep, padx=10, pady=6)
        self.transcript.insert(tk.END, "\n")
        self.transcript.see(tk.END)
        self.transcript.config(state="disabled")

    def _append_output(
        self,
        text: str,
        tag: str = "system",
        collapse_long: bool = False,
        is_history: bool = False,
    ):
        if text.strip():
            self._collapse_active_tool_batch()
        self.transcript.config(state="normal")
        if tag in ("assistant", "system", "user"):
            treat_as_assistant_bubble = (
                tag == "system"
                and self._busy
                and not collapse_long
                and not text.lstrip().startswith(("[ShAI]", "Model context window:", "Selected:"))
            )
            bubble_role = "assistant" if (tag == "assistant" or treat_as_assistant_bubble) else tag
            for part in split_markdown_code_blocks(text):
                if part[0] == "code":
                    self._insert_code_block(part[1], part[2])
                elif part[1]:
                    chunk = part[1]
                    lines = chunk.splitlines()
                    if collapse_long and len(lines) > CODE_PREVIEW_LINES + 2:
                        self._insert_code_block("output", lines)
                    elif bubble_role in ("user", "assistant") and chunk.strip():
                        for seg in split_markdown_tables(chunk):
                            if seg[0] == "table":
                                self._insert_table_block(seg[1], seg[2])
                            elif seg[1].strip():
                                self._insert_rounded_bubble(bubble_role, seg[1], is_history=is_history)
                    else:
                        self._insert_styled_text(chunk, tag)
        else:
            self._insert_styled_text(text, tag)
        self.transcript.see(tk.END)
        self.transcript.config(state="disabled")

    def _format_tool_batch_header(self, batch: dict) -> str:
        arrow = "▶" if batch["collapsed"] else "▼"
        count = batch["count"]
        noun = "tool call" if count == 1 else "tool calls"
        err = f", {batch['errors']} error" if batch["errors"] == 1 else (
            f", {batch['errors']} errors" if batch["errors"] > 1 else ""
        )
        return f"{arrow} {count} {noun}{err}\n"

    def _toggle_tool_batch(self, batch_id: int):
        batch = self._tool_batches.get(batch_id)
        if not batch:
            return
        batch["collapsed"] = not batch["collapsed"]
        self.transcript.tag_config(batch["body_tag"], elide=batch["collapsed"])
        self._update_tool_batch_header(batch)

    def _update_tool_batch_header(self, batch: dict):
        ranges = self.transcript.tag_ranges(batch["header_tag"])
        if len(ranges) >= 2:
            self.transcript.config(state="normal")
            self.transcript.replace(
                ranges[0],
                ranges[1],
                self._format_tool_batch_header(batch),
                ("tool_header", batch["header_tag"]),
            )
            self.transcript.config(state="disabled")

    def _append_tool_event(self, tool_label: str, error: bool = False):
        tool_label = format_tool_label_for_ui(tool_label)
        self.transcript.config(state="normal")
        batch = self._active_tool_batch
        if batch is None:
            self._tool_batch_seq += 1
            batch_id = self._tool_batch_seq
            header_tag = f"tool_batch_hdr_{batch_id}"
            body_tag = f"tool_batch_body_{batch_id}"
            batch = {
                "id": batch_id,
                "header_tag": header_tag,
                "body_tag": body_tag,
                "count": 0,
                "errors": 0,
                "collapsed": False,
            }
            self._tool_batches[batch_id] = batch
            self._active_tool_batch = batch

            self.transcript.tag_config(body_tag, elide=False)
            self.transcript.tag_bind(
                header_tag, "<Button-1>", lambda _e, bid=batch_id: self._toggle_tool_batch(bid)
            )
            self.transcript.tag_bind(
                header_tag, "<Enter>", lambda _e: self.transcript.config(cursor="hand2")
            )
            self.transcript.tag_bind(
                header_tag, "<Leave>", lambda _e: self.transcript.config(cursor="")
            )
            self.transcript.insert(
                tk.END, self._format_tool_batch_header(batch), ("tool_header", header_tag)
            )

        if error:
            batch["errors"] += 1
            self._turn_had_error = True
            line = f"  [Tool] {tool_label} — ERROR\n"
            line_tag = "error"
        else:
            batch["count"] += 1
            line = f"  [Tool] {tool_label}\n"
            line_tag = "tool"

        # Keep body lines right after the header (before any trailing text).
        self.transcript.insert(tk.END, line, (line_tag, batch["body_tag"]))
        self.transcript.see(tk.END)
        self.transcript.config(state="disabled")
        self._update_tool_batch_header(batch)

    def _set_busy(self, busy: bool, status_text: str | None = None):
        self._busy = busy
        active_tab = getattr(self, "_active_tab", None)
        if active_tab is not None:
            active_tab.busy = busy
        if hasattr(self, "_refresh_tab_bar"):
            self._refresh_tab_bar()
        state = "disabled" if busy else "normal"
        if busy:
            self.send_btn.config(
                text="Stop",
                command=self._on_stop_clicked,
                state="normal",
                bg="#452432",
                fg=THEME["error"],
                activebackground="#5c2b3d",
                activeforeground=THEME["error"],
            )
            self._send_tooltip.set_text("Stop current request")
        else:
            self._cancel_event.clear()
            self.send_btn.config(
                text="Send",
                command=self._on_send_clicked,
                state="normal",
                bg=THEME["accent"],
                fg="#11111b",
                activebackground="#b4befe",
                activeforeground="#11111b",
            )
            self._send_tooltip.set_text("Send message (Enter; Shift+Enter for newline)")
        self.mode_combo.config(state="disabled" if busy else "readonly")
        self.project_btn.config(state=state)
        self.provider_combo.config(state="disabled" if busy else "readonly")
        self.model_combo.config(state="disabled" if busy else "readonly")
        for btn in self._action_buttons:
            btn.config(state=state)
        # Allow opening settings even while busy
        self.settings_btn.config(state="normal")
        # Allow opening help even while busy
        self.help_btn.config(state="normal")
        # Allow file explorer and worktree even while busy
        self.left_panel_btn.config(state="normal")
        # Update worktree sidebar commit/push buttons if panel is open
        if hasattr(self, "_worktree_sidebar") and self._worktree_sidebar is not None:
            self._worktree_sidebar.set_action_buttons_state(state)
        if status_text is not None:
            self.status_var.set(status_text)

    def _on_stop_clicked(self):
        if not self._busy:
            return
        self._queued_messages.clear()
        self._refresh_queue_panel(force=True)
        self._cancel_event.set()
        self.send_btn.config(state="disabled")
        self.status_var.set("Stopping...")

    def _poll_events(self):
        self._poll_after_id = None
        try:
            while True:
                item = self._event_queue.get_nowait()
                kind, payload, tag = item[0], item[1], item[2]
                tab_id = item[3] if len(item) > 3 else None
                tab = self._tab_by_id(tab_id) if hasattr(self, "_tab_by_id") else None
                is_active_tab = tab is None or tab is getattr(self, "_active_tab", None)
                if kind == "output":
                    if is_active_tab:
                        self._append_output(payload, tag or "system")
                    elif tab is not None and tab.transcript is not None:
                        self._render_to_tab(
                            tab, lambda p=payload, t=tag: self._append_output(p, t or "system")
                        )
                elif kind == "tool":
                    if is_active_tab:
                        self._append_tool_event(payload, bool(tag))
                    elif tab is not None and tab.transcript is not None:
                        self._render_to_tab(
                            tab, lambda p=payload, t=tag: self._append_tool_event(p, bool(t))
                        )
                elif kind == "progress":
                    if not is_active_tab:
                        continue
                    if payload:
                        self._has_progress = True
                        self.status_var.set(payload)
                    else:
                        self._has_progress = False
                        if self._busy:
                            self.status_var.set("Working...")
                elif kind == "call":
                    try:
                        payload()
                    except Exception:
                        LOGGER.exception("Error in queued call")
                elif kind == "refresh_worktree":
                    if hasattr(self, '_worktree_panel') and self._worktree_panel and self._worktree_panel.winfo_exists():
                        self._worktree_panel.refresh()
                elif kind == "done":
                    if tab is not None:
                        tab.busy = False
                    # The finished worker released the engine lock before
                    # queueing "done": deferred sidebar refreshes (tab
                    # switched mid-turn) can now sync to the active tab.
                    self._flush_pending_sidebar_refresh()
                    if not is_active_tab:
                        # Background tab finished: keep its queue moving for
                        # ordinary messages; slash commands wait until the
                        # tab is activated again (they need the live UI).
                        self._refresh_tab_bar()
                        if tab is not None and tab.queued_messages:
                            peek = tab.queued_messages[0].strip()
                            if peek and not peek.startswith("/"):
                                try:
                                    next_msg = tab.queued_messages.pop(0)
                                    self._submit_text_for_tab(tab, next_msg)
                                except Exception:
                                    LOGGER.exception("Error sending queued background message")
                        continue
                    self._collapse_active_tool_batch()
                    self._has_progress = False
                    self._set_busy(False, "Idle")
                    self._refresh_header()
                    # Play completion sound based on success/error
                    if self._sound_cues:
                        try:
                            from modules.ui.speech import play_completion_sound
                            if self._turn_had_error and self._sound_cue_error:
                                play_completion_sound("error", enabled=self._sound_cues)
                            elif not self._turn_had_error and self._sound_cue_success:
                                play_completion_sound("success", enabled=self._sound_cue_success)
                        except Exception:
                            LOGGER.exception("Error playing completion sound")
                    self._turn_had_error = False
                    if self._queued_messages:
                        try:
                            next_msg = self._queued_messages.pop(0)
                            self._submit_text(next_msg)
                            self._refresh_queue_panel(force=True)
                        except Exception:
                            LOGGER.exception("Error sending queued message")
                    elif self._speech_mode == "continuous":
                        self.status_var.set("Listening (continuous)...")
                        if self._speech_pending_auto_send:
                            self._auto_send_continuous_speech()
                elif kind == "wake_word":
                    if self._disable_listening:
                        return
                    if self._speech_mode != "continuous":
                        self.start_speech_listening(continuous=True)
                elif kind == "speech_text":
                    if is_speech_stop_listening_command(payload):
                        self._speech_pending_auto_send = False
                        self._cancel_continuous_auto_send()
                        self.stop_speech_listening()
                        if self._tray is not None and self._is_in_taskbar():
                            self._tray.show_notification(
                                "ShAI — Paused",
                                "Stopped listening. Say 'Shai' to resume.",
                            )
                    elif self._busy and is_speech_cancel_command(payload):
                        self._speech_pending_auto_send = False
                        self._cancel_continuous_auto_send()
                        self._on_stop_clicked()
                        if self._tray is not None and self._is_in_taskbar():
                            self._tray.show_notification(
                                "ShAI — Stopped",
                                "Stopped current request.",
                            )
                    else:
                        self._insert_transcribed_text(payload)
                        if self._speech_mode == "continuous":
                            self._schedule_continuous_auto_send()
                            if self._tray is not None and self._is_in_taskbar():
                                self._tray.show_notification(
                                    "ShAI — Heard",
                                    format_tray_notification(payload),
                                )
                elif kind == "speech_error":
                    self._append_output(f"\n[ShAI] Speech error: {payload}\n", "error")
                    self._speech_session = None
                    self._set_speech_state(None)
                elif kind == "speech_done":
                    if self._speech_session is None or not self._speech_session.is_running:
                        self._speech_session = None
                        self._set_speech_state(None)
        except queue.Empty:
            pass
        except Exception:
            LOGGER.exception("Error in _poll_events")

        if self._busy and self._mode == "agent" and not self._has_progress:
            phase = getattr(engine.STATUS, "phase", "Working")
            self.status_var.set(phase)

        self._refresh_task_panel()
        self._refresh_context_meter()

        try:
            self._poll_after_id = self.root.after(60, self._poll_events)
        except tk.TclError:
            self._poll_after_id = None

    def _on_mode_combo(self, _event=None):
        selected = LABEL_TO_MODE.get(self.mode_var.get(), "agent")
        self.set_mode(selected)

    def set_mode(self, new_mode: str):
        """Switch between ask, read-only, and agent modes."""
        if new_mode not in MODE_LABELS:
            return
        if new_mode == self._mode:
            return
        self._mode = new_mode
        if getattr(self, "_active_tab", None) is not None:
            self._active_tab.mode = new_mode
            self._persist_tabs()
        self._refresh_header()
        self._append_output(f"\n[ShAI] Switched to {MODE_LABELS[new_mode]}.\n", "system")

    def _choose_project_dialog(self):
        if is_popups_disabled():
            return
        self._modal_dialog_open = True
        try:
            chosen = filedialog.askdirectory(initialdir=str(engine.ROOT), title="Select Project Folder")
        finally:
            self._modal_dialog_open = False
        if chosen:
            self._switch_project(chosen)

    def _update_root_minsize_for_sidebar(self):
        """Keep a 450px minimum for the *main* area even with a sidebar open.

        The base window minimum is 450x600; when the 320px Files/Worktree
        sidebar is showing, the total minimum becomes 450+320 so the chat
        area (input row, transcript, context meter) is never squeezed
        below its usable width.
        """
        sidebar_width = 320 if getattr(self, "_sidebar_visible", False) else 0
        try:
            self.root.minsize(450 + sidebar_width, 600)
        except tk.TclError:
            pass

    def _toggle_left_panel(self):
        """Toggle the left sidebar panel (Files / Worktree) open or closed."""
        sidebar_width = 320
        if self._sidebar_visible:
            # Stop/close the active panel (cancels auto-refresh timers etc.)
            panel = getattr(self, "_file_explorer", None) or getattr(self, "_worktree_sidebar", None)
            if panel is not None:
                try:
                    panel.close()
                except Exception:
                    pass
            # Hide sidebar - shrink from left, keep right edge fixed
            self.sidebar_frame.pack_forget()
            self._sidebar_visible = False
            self._update_root_minsize_for_sidebar()
            try:
                geo = self.root.geometry()
                import re
                match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo)
                if match:
                    w, h, x, y = map(int, match.groups())
                    new_w = max(450, w - sidebar_width)
                    new_x = x + sidebar_width  # Move right edge to stay fixed
                    self.root.geometry(f"{new_w}x{h}+{new_x}+{y}")
            except Exception:
                pass
        else:
            # Show sidebar - expand to left, keep right edge fixed
            try:
                geo = self.root.geometry()
                import re
                match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo)
                if match:
                    w, h, x, y = map(int, match.groups())
                    new_w = w + sidebar_width
                    new_x = x - sidebar_width  # Move left edge to keep right edge fixed
                    self.root.geometry(f"{new_w}x{h}+{new_x}+{y}")
            except Exception:
                pass
            self.sidebar_frame.pack(side="left", fill="y", before=self.content_frame)
            self._sidebar_visible = True
            self._sidebar_mode = self._sidebar_mode or "worktree"
            self._update_root_minsize_for_sidebar()
            self._refresh_sidebar_mode_buttons()
            # Clear existing widgets in sidebar content
            for widget in self.sidebar_content.winfo_children():
                widget.destroy()
            if self._sidebar_mode == "files":
                self._file_explorer = FileExplorer(self.sidebar_content, self)
                self._file_explorer.pack(fill="both", expand=True)
            else:
                self._worktree_sidebar = WorktreeSidebarPanel(self.sidebar_content, self)
                self._worktree_sidebar.pack(fill="both", expand=True)

    def _refresh_sidebar_mode_buttons(self):
        """Highlight the active Files/Worktree mode button in the left panel header."""
        files_btn = getattr(self, "sidebar_files_btn", None)
        worktree_btn = getattr(self, "sidebar_worktree_btn", None)
        if files_btn is None or worktree_btn is None:
            return
        if self._sidebar_mode == "files":
            files_btn.config(bg=THEME["accent"], fg="#11111b")
            worktree_btn.config(bg=THEME["surface_alt"], fg=THEME["fg"])
        else:
            worktree_btn.config(bg=THEME["accent"], fg="#11111b")
            files_btn.config(bg=THEME["surface_alt"], fg=THEME["fg"])

    def _set_sidebar_mode(self, mode: str):
        """Switch the left panel content between Files and Worktree."""
        if mode not in ("files", "worktree") or mode == self._sidebar_mode:
            return
        self._sidebar_mode = mode
        # Close the active panel (cancels auto-refresh timers etc.)
        for attr in ("_file_explorer", "_worktree_sidebar"):
            panel = getattr(self, attr, None)
            if panel is not None:
                try:
                    panel.close()
                except Exception:
                    pass
                setattr(self, attr, None)
        self._refresh_sidebar_mode_buttons()
        # Clear content and create the new panel
        for widget in self.sidebar_content.winfo_children():
            widget.destroy()
        if mode == "files":
            self._file_explorer = FileExplorer(self.sidebar_content, self)
            self._file_explorer.pack(fill="both", expand=True)
        else:
            self._worktree_sidebar = WorktreeSidebarPanel(self.sidebar_content, self)
            self._worktree_sidebar.pack(fill="both", expand=True)

    def _open_worktree_panel(self):
        """Open the Git worktree panel in a separate window."""
        if not hasattr(self, "_worktree_panel") or self._worktree_panel is None:
            self._worktree_panel = WorktreePanel(self.root, engine)
        else:
            # If already exists, bring to front and refresh
            self._worktree_panel.deiconify()
            self._worktree_panel.lift()
            self._worktree_panel.refresh()
            try:
                sidebar_width = 320
                geo = self.root.geometry()
                import re
                match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo)
                if match:
                    w, h, x, y = map(int, match.groups())
                    new_w = w + sidebar_width
                    new_x = x - sidebar_width  # Move left edge to keep right edge fixed
                    # Ensure window doesn't go off-screen left
                    if new_x < 0:
                        new_x = 0
                    self.root.geometry(f"{new_w}x{h}+{new_x}+{y}")
            except Exception:
                pass

    def _refresh_sidebar_for_active_tab(self):
        """Re-root the Files/Worktree sidebars to the active tab's folder.

        Both panels read the engine-synced project root (tools root for
        Files, ``engine.ROOT`` for Worktree), so this must run after the
        engine has been synced to the active tab. Only the panel currently
        shown in the sidebar (plus the separate worktree window, if open)
        is refreshed; destroyed/stale panel references are skipped.
        """
        try:
            mode = getattr(self, "_sidebar_mode", None)
            if mode == "files":
                panel = getattr(self, "_file_explorer", None)
                if panel is not None and panel.winfo_exists():
                    panel._refresh_tree()
            elif mode == "worktree":
                panel = getattr(self, "_worktree_sidebar", None)
                if panel is not None and panel.winfo_exists():
                    panel.refresh()
            window = getattr(self, "_worktree_panel", None)
            if window is not None and window.winfo_exists():
                window.refresh()
        except tk.TclError:
            pass

    def _flush_pending_sidebar_refresh(self):
        """Sync/refresh sidebars deferred while another tab held the engine."""
        if not getattr(self, "_sidebar_refresh_pending", False):
            return
        self._sidebar_refresh_pending = False
        active = getattr(self, "_active_tab", None)
        if active is not None and not self._engine_lock.locked():
            self._sync_engine_to_tab(active)
        self._refresh_sidebar_for_active_tab()

    def _switch_project(self, path_str: str, tab=None):
        tab = tab or getattr(self, "_active_tab", None)
        try:
            new_root = pathlib.Path(path_str).expanduser().resolve()
            if not new_root.is_dir():
                self._append_to_tab(tab, f"\n[ShAI] Error: '{path_str}' is not a directory.\n", "error")
                return
        except Exception as exc:
            self._append_to_tab(tab, f"\n[ShAI] Error: Invalid path '{path_str}': {exc}\n", "error")
            return

        is_active = tab is None or tab is getattr(self, "_active_tab", None)
        if tab is not None:
            tab.folder = new_root
            tab.title = new_root.name
            tab.history_store = ConversationHistory(new_root, "agent", engine.SYSTEM_PROMPT)
            tab.history = tab.history_store.load()
            tab.rendered_history = False
            self._workspace_store.add_folder(tab.workspace_id, new_root)
        if is_active:
            # Engine globals follow the active tab only when no other tab's
            # turn holds the engine lock; that tab's worker re-syncs anyway.
            if not getattr(self, "_engine_lock", threading.Lock()).locked():
                engine.set_project_root(new_root)
            self.history_store = tab.history_store if tab is not None else ConversationHistory(engine.ROOT, "agent", engine.SYSTEM_PROMPT)
            self.history = tab.history if tab is not None else self.history_store.load()
            self._sync_input_history()
        store = tab.history_store if tab is not None else self.history_store
        hist = tab.history if tab is not None else self.history
        # Metadata belongs to this tab's folder: prefer its snapshot over
        # the (possibly other tab's) engine-global selection.
        save_provider = (tab.provider if tab is not None and tab.provider else engine.PROVIDER)
        save_model = (tab.model if tab is not None and tab.model else engine.MODEL)
        if save_provider != "unknown" and save_model:
            store.save(hist, provider=save_provider, model=save_model)
        if is_active:
            self._refresh_header()
        self._append_to_tab(tab, f"\n[ShAI] Project switched to: {new_root}\n", "system")
        if is_active:
            self._render_loaded_history()
            # Files/Worktree sidebars follow the tab's new folder.
            if not getattr(self, "_engine_lock", threading.Lock()).locked():
                self._refresh_sidebar_for_active_tab()
            else:
                self._sidebar_refresh_pending = True
        self._persist_tabs()
        self._refresh_tab_bar()
        if is_active:
            self._save_current_gui_state()

    def _ensure_models_loaded_for_dropdown(self):
        provider = self.provider_var.get().strip()
        if not provider or provider in self._models_cache or self._models_loading_for == provider:
            if provider in self._models_cache:
                self.model_combo["values"] = self._models_cache[provider]
            return
        self._load_models_for_provider_async(provider, auto_select_first=False)

    def _load_models_for_provider_async(
        self, provider: str, auto_select_first: bool = False, quiet: bool = False
    ):
        self._models_loading_for = provider
        if not quiet:
            self.status_var.set(f"Loading {provider} models...")

        def _worker():
            try:
                models = get_available_models(provider)
                error = None
            except Exception as exc:
                models = []
                error = str(exc)
            self._event_queue.put((
                "call",
                lambda: self._on_provider_models_loaded(
                    provider, models, error, auto_select_first, quiet
                ),
                None,
            ))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_provider_models_loaded(
        self,
        provider: str,
        models: list[str],
        error: str | None,
        auto_select_first: bool,
        quiet: bool = False,
    ):
        self._models_loading_for = None
        if not self._busy:
            self.status_var.set("Idle")
        if error:
            if not quiet:
                self._append_output(f"\n[ShAI] Could not load {provider} models: {error}\n", "error")
            return
        self._models_cache[provider] = models
        if self.provider_var.get().strip() != provider:
            return
        self.model_combo["values"] = models
        if auto_select_first and models:
            chosen = engine.MODEL if (engine.PROVIDER == provider and engine.MODEL in models) else models[0]
            self.model_var.set(chosen)
            self._apply_provider_model(provider, chosen)

    def _on_provider_combo(self, _event=None):
        provider = self.provider_var.get().strip()
        if provider in self._models_cache:
            models = self._models_cache[provider]
            self.model_combo["values"] = models
            if models:
                chosen = engine.MODEL if (engine.PROVIDER == provider and engine.MODEL in models) else models[0]
                self.model_var.set(chosen)
                self._apply_provider_model(provider, chosen)
            return
        self._load_models_for_provider_async(provider, auto_select_first=True)

    def _on_model_combo(self, _event=None):
        provider = self.provider_var.get().strip()
        model = self.model_var.get().strip()
        if not provider or not model:
            return "break"
        if provider == engine.PROVIDER and model == engine.MODEL:
            return "break"
        self._apply_provider_model(provider, model)
        return "break"

    def _apply_provider_model(self, new_provider: str, new_model: str):
        # save_provider_config writes the *active project's*
        # .shai/model_routing.json. While another tab's turn holds the
        # engine lock the engine root belongs to that tab, so persisting
        # now would write this tab's choice into the wrong folder: update
        # only this tab's snapshot in that case (its worker re-syncs and
        # snapshots on its next turn).
        engine_locked = getattr(self, "_engine_lock", None) is not None and self._engine_lock.locked()
        if engine_locked:
            if getattr(self, "_active_tab", None) is not None:
                self._active_tab.provider = new_provider
                self._active_tab.model = new_model
            engine.PROVIDER = new_provider
            engine.MODEL = new_model
            self._persist_tabs()
            self._refresh_header()
            self._append_output(
                f"\n[ShAI] Switched this tab to: {new_provider} / {new_model} "
                "(project default not saved while another chat is running)\n",
                "system",
            )
            return
        if getattr(self, "_active_tab", None) is not None:
            self._sync_engine_to_tab(self._active_tab)
        engine.PROVIDER = new_provider
        engine.MODEL = new_model
        save_provider_config(new_provider, new_model)
        try:
            metadata = get_selected_model_details(new_provider, new_model)
            context_limit = metadata.get("context_window") or get_saved_context_window(
                new_provider, new_model
            )
            if context_limit:
                save_provider_config(new_provider, new_model, context_limit)
        except Exception:
            pass
        self.history = engine.history_for_new_provider(self.history)
        if getattr(self, "_active_tab", None) is not None:
            self._active_tab.history = self.history
            self._active_tab.provider = new_provider
            self._active_tab.model = new_model
            self._persist_tabs()
        self.history_store.save(self.history, provider=engine.PROVIDER, model=engine.MODEL)
        self._refresh_header()
        self._append_output(
            f"\n[ShAI] Switched to: {engine.PROVIDER} / {engine.MODEL}\n", "system"
        )
        # When switching to ollama with no binary or no models, open the
        # settings Ollama tab so the user can download the runtime/model.
        if new_provider == "ollama" and not engine_locked:
            self._ollama_maybe_redirect_to_settings()

    def _get_ollama_manager(self) -> OllamaManager:
        """Return the app-wide OllamaManager instance, keeping models_dir in sync."""
        models_dir = (self._ollama_models_dir or "").strip() or None
        if self._ollama_manager is None:
            self._ollama_manager = OllamaManager(
                base_url=DEFAULT_BASE_URL,
                models_dir=models_dir,
                runtime_mode="auto",
            )
        else:
            self._ollama_manager.models_dir = (
                pathlib.Path(models_dir).expanduser() if models_dir else DEFAULT_MODELS_DIR
            )
        return self._ollama_manager

    def _auto_start_ollama_worker(self):
        try:
            self._get_ollama_manager().start()
        except Exception:
            LOGGER.exception("Ollama auto-start failed")

    def _ollama_maybe_redirect_to_settings(self):
        """If ollama binary or models are missing, open settings on the Ollama tab."""
        if resolve_ollama_binary("auto") is None:
            self.root.after(0, lambda: self._open_settings_dialog("ollama"))
            return

        def _worker():
            mgr = self._get_ollama_manager()
            running = mgr.is_running()
            models = mgr.list_models() if running else []
            self.root.after(0, lambda: self._ollama_redirect_done(models))

        threading.Thread(target=_worker, daemon=True).start()

    def _ollama_redirect_done(self, models: list):
        if not models:
            self.root.after(0, lambda: self._open_settings_dialog("ollama"))

    def _choose_model_dialog(self):
        dialog = ModelPickerDialog(self.root, engine.PROVIDER, engine.MODEL)
        self._modal_dialog_open = True
        try:
            self.root.wait_window(dialog)
        finally:
            self._modal_dialog_open = False
        if not dialog.selected:
            return
        self._apply_provider_model(*dialog.selected)

    def _open_settings_dialog(self, initial_tab: str | None = None):
        dialog = SettingsDialog(
            self.root,
            gui_settings={
                "always_on_top": self._always_on_top,
                "start_minimized": self._start_minimized,
                "minimize_to_tray": self._minimize_to_tray,
                "close_to_tray": self._close_to_tray,
                "minimize_on_focus_loss": self._minimize_on_focus_loss,
                "sound_cues": self._sound_cues,
                "sound_cue_success": self._sound_cue_success,
                "sound_cue_error": self._sound_cue_error,
                "disable_listening": self._disable_listening,
                "wake_words": list(self._wake_words),
                "ollama_auto_start": self._ollama_auto_start,
                "ollama_models_dir": self._ollama_models_dir,
            },
            geometry_state=self._settings_geometry,
            app=self,
        )
        if initial_tab:
            dialog._select_tab(initial_tab)
        self._modal_dialog_open = True
        try:
            self.root.wait_window(dialog)
        finally:
            self._modal_dialog_open = False
        state_dirty = False
        if dialog.saved_geometry is not None:
            self._settings_geometry = dialog.saved_geometry
            state_dirty = True
        if dialog.saved_gui_settings is not None:
            self._always_on_top = bool(dialog.saved_gui_settings.get("always_on_top", False))
            self._start_minimized = bool(dialog.saved_gui_settings.get("start_minimized", False))
            self._minimize_to_tray = bool(dialog.saved_gui_settings.get("minimize_to_tray", True))
            self._close_to_tray = bool(dialog.saved_gui_settings.get("close_to_tray", True))
            self._minimize_on_focus_loss = bool(
                dialog.saved_gui_settings.get("minimize_on_focus_loss", False)
            )
            self._sound_cues = bool(dialog.saved_gui_settings.get("sound_cues", True))
            self._sound_cue_success = bool(dialog.saved_gui_settings.get("sound_cue_success", True))
            self._sound_cue_error = bool(dialog.saved_gui_settings.get("sound_cue_error", True))
            self._apply_listening_disabled(
                bool(dialog.saved_gui_settings.get("disable_listening", False))
            )
            _previous_wake_words = self._wake_words
            self._wake_words = normalize_wake_words(
                dialog.saved_gui_settings.get("wake_words")
            )
            if (
                self._wake_words != _previous_wake_words
                and self._wake_session is not None
                and self._wake_session.is_running
            ):
                # Restart so the running listener picks up the new phrases.
                self._stop_wake_word_listening()
                self._start_wake_word_listening()
            self._apply_always_on_top()
            self._ollama_auto_start = bool(dialog.saved_gui_settings.get("ollama_auto_start", True))
            self._ollama_models_dir = dialog.saved_gui_settings.get("ollama_models_dir") or ""
            state_dirty = True
        if state_dirty:
            self._save_current_gui_state()
        if dialog.saved_vars is not None:
            configured = ", ".join(dialog.saved_vars) if dialog.saved_vars else "(none)"
            self._append_output(
                f"\n[ShAI] Updated environment tokens. Active: {configured}\n", "system"
            )
        if engine.PROVIDER == "ollama":
            try:
                self._load_models_for_provider_async("ollama", auto_select_first=True)
            except Exception:
                pass
            try:
                self._refresh_context_meter(force=True)
            except Exception:
                pass

    def _on_enter_key(self, event):
        if event.state & 0x1:  # Shift+Enter -> newline
            return None
        self._on_send_clicked()
        return "break"

    def _on_history_up(self, _event=None):
        if not self._input_history or self._input_history_idx <= 0:
            return None
        cursor_line = self.input_box.index("insert").split(".")[0]
        if cursor_line != "1":
            return None
        self._input_history_idx -= 1
        self.input_box.delete("1.0", tk.END)
        self.input_box.insert("1.0", self._input_history[self._input_history_idx])
        return "break"

    def _on_history_down(self, _event=None):
        if not self._input_history:
            return None
        cursor_line = self.input_box.index("insert").split(".")[0]
        end_line = self.input_box.index("end-1c").split(".")[0]
        if cursor_line != end_line:
            return None
        if self._input_history_idx < len(self._input_history) - 1:
            self._input_history_idx += 1
            text = self._input_history[self._input_history_idx]
        else:
            self._input_history_idx = len(self._input_history)
            text = ""
        self.input_box.delete("1.0", tk.END)
        self.input_box.insert("1.0", text)
        return "break"

    def _on_ctrl_backspace(self, _event=None):
        """Delete the word before the cursor (Ctrl+Backspace)."""
        cursor = self.input_box.index("insert")
        # Find start of previous word
        start = self.input_box.index(f"{cursor} wordstart")
        # If cursor is already at word start, go to previous word
        if start == cursor:
            start = self.input_box.index(f"{cursor} -1c wordstart")
        self.input_box.delete(start, cursor)
        return "break"

    def _sync_input_history(self):
        self._input_history = self.history_store.input_history()
        self._input_history_idx = len(self._input_history)

    @staticmethod
    def _extract_message_text(content) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict) and block.get("type") == "text" and block.get("text"):
                    parts.append(str(block["text"]))
            return "\n".join(parts)
        return ""

    def _render_loaded_history(self):
        rendered = False
        for item in self.history:
            if not isinstance(item, dict):
                continue
            role = item.get("role")
            if role not in ("user", "assistant"):
                continue
            text = self._extract_message_text(item.get("content", "")).strip()
            if not text:
                continue
            if role == "user":
                self._append_output(f"\nYou: {text}\n", "user", is_history=True)
            else:
                self._append_output(f"\n{text}\n", "assistant", is_history=True)
            rendered = True
        if rendered:
            self._insert_session_separator("Current Session")

    def _on_send_clicked(self):
        text = self.input_box.get("1.0", "end-1c").strip()
        if not text:
            return
        self.input_box.delete("1.0", tk.END)
        self.history_store.add_input(text)
        self._sync_input_history()
        # If we were editing a queued message, just queue it at the end
        if self._editing_queued_message:
            self._editing_queued_message = False
            self._queued_messages.append(text)
            self._append_output(
                f"\n[ShAI] Queued ({len(self._queued_messages)}): {text}\n",
                "system",
            )
            self._refresh_queue_panel(force=True)
            return
        self._submit_text(text)

    def _submit_text(self, user_text: str):
        """Submit text to the active tab (legacy entry point)."""
        return self._submit_text_for_tab(getattr(self, "_active_tab", None), user_text)

    def _submit_text_for_tab(self, tab, user_text: str):
        """Submit text to a specific tab; slash commands run on the active tab."""
        active = getattr(self, "_active_tab", None)
        if tab is None:
            tab = active
        is_active = tab is active
        tab_busy = tab.busy if tab is not None else self._busy
        if tab_busy:
            if is_active and is_speech_cancel_command(user_text):
                self._on_stop_clicked()
                return
            queued = tab.queued_messages if tab is not None else self._queued_messages
            queued.append(user_text)
            self._append_to_tab(
                tab,
                f"\n[ShAI] Queued ({len(queued)}): {user_text}\n",
                "system",
            )
            if is_active:
                self._refresh_queue_panel(force=True)
            else:
                self._refresh_tab_bar()
            return

        mode = tab.mode if tab is not None else self._mode
        natural_command = resolve_shai_command(user_text, mode)
        if natural_command:
            self._append_to_tab(tab, f"\n[ShAI] Interpreted as {natural_command}.\n", "system")
            user_text = natural_command
        user_text = normalize_command(user_text)

        if user_text == "/exit":
            if is_active:
                self._exit_app()
            return
        if user_text in ("/model", "/switch", "/switch-model"):
            if is_active:
                self._choose_model_dialog()
            return
        if user_text == "/settings":
            if is_active:
                self._open_settings_dialog()
            return
        if user_text in ("/newtab", "/new-tab"):
            if is_active:
                self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
                self._new_tab(folder=tab.folder if tab else None,
                              workspace_id=tab.workspace_id if tab else None)
            return
        if user_text == "/closetab":
            if is_active and tab is not None:
                self._close_tab(tab.id)
            return
        if user_text == "/tabs":
            lines = ["\nOpen chat tabs:"]
            for item in getattr(self, "_tabs", []):
                marker = "●" if item.busy else "○"
                lines.append(f"  {marker} {item.display_title} — {item.folder} [{item.mode}]")
            self._append_to_tab(tab, "\n".join(lines) + "\n", "system")
            return
        if user_text == "/workspace" or user_text.startswith("/workspace "):
            self._handle_workspace_command(tab, user_text)
            return
        if user_text == "/help":
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            self._append_to_tab(tab, "\n" + HELP_TEXT + "\n", "system", collapse_long=False)
            return
        if user_text == "/reset":
            if not is_active:
                return
            self._modal_dialog_open = True
            try:
                if is_popups_disabled():
                    confirmed = False
                else:
                    confirmed = messagebox.askyesno(
                        "ShAI — Confirm Reset",
                        "Clear conversation history and current task plan?",
                        parent=self.root,
                    )
            finally:
                self._modal_dialog_open = False
            if not confirmed:
                self._focus_input()
                return
            self._focus_input()
            self.history = [{"role": "system", "content": engine.SYSTEM_PROMPT}]
            if tab is not None:
                tab.history = self.history
            self.history_store.clear()
            engine.TASK_PLAN = []
            engine.STATUS.update(task_plan=[])
            engine._save_task_plan()
            self.transcript.config(state="normal")
            self.transcript.delete("1.0", tk.END)
            self.transcript.config(state="disabled")
            self._refresh_task_panel(force=True)
            self._refresh_context_meter(force=True)
            self._append_output("Conversation history cleared.\n", "system")
            return
        if user_text.startswith("/project "):
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            self._switch_project(user_text[len("/project "):].strip(), tab=tab)
            return
        if user_text == "/ask":
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            if is_active:
                self.set_mode("ask")
            elif tab is not None:
                tab.mode = "ask"
                self._persist_tabs()
            return
        if user_text in ("/read-only", "/ro"):
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            if is_active:
                self.set_mode("read-only")
            elif tab is not None:
                tab.mode = "read-only"
                self._persist_tabs()
            return
        if user_text == "/code":
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            if is_active:
                self.set_mode("agent")
            elif tab is not None:
                tab.mode = "agent"
                self._persist_tabs()
            return
        if user_text in ("/todo", "/task"):
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            if not engine.TASK_PLAN:
                self._append_to_tab(tab, "\n[ShAI] No tasks in the current plan.\n", "system")
            else:
                lines = ["\nTask plan:"]
                for item in engine.TASK_PLAN:
                    char = {"pending": " ", "in_progress": "~", "completed": "x", "blocked": "!"}.get(
                        item.get("status", "pending"), " "
                    )
                    lines.append(f"  [{char}] {item.get('title', '')}")
                self._append_to_tab(tab, "\n".join(lines) + "\n", "system")
            return
        if user_text == "/files":
            self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
            self._append_to_tab(tab, "\n" + engine.list_files() + "\n", "system", collapse_long=True)
            return

        eff_provider = (tab.provider if tab is not None and tab.provider else engine.PROVIDER)
        eff_model = (tab.model if tab is not None and tab.model else engine.MODEL)
        if eff_provider == "unknown" or not eff_model:
            self._append_to_tab(tab, "\n[ShAI] Please select a provider and model first.\n", "warning")
            if is_active:
                self._choose_model_dialog()
                eff_provider = tab.provider if tab is not None and tab.provider else engine.PROVIDER
                eff_model = tab.model if tab is not None and tab.model else engine.MODEL
            if eff_provider == "unknown" or not eff_model:
                return

        self._start_tab_turn(tab, user_text)

    def _handle_workspace_command(self, tab, user_text: str):
        """Handle ``/workspace`` (list), ``/workspace add <path>``, ``/workspace create <name>``."""
        parts = user_text.split(None, 2)
        store = self._workspace_store
        if len(parts) == 1 or parts[1] == "list":
            lines = ["\nWorkspaces (stored in ~/.shai/workspaces.json):"]
            active = store.active_workspace()
            for ws in store.list_workspaces():
                marker = "*" if active is not None and ws.id == active.id else " "
                lines.append(f" {marker} {ws.name}")
                for folder in ws.folders:
                    lines.append(f"     - {folder}")
            self._append_to_tab(tab, "\n".join(lines) + "\n", "system")
            return
        if parts[1] == "add" and len(parts) == 3:
            target = pathlib.Path(parts[2].strip()).expanduser()
            if not target.is_dir():
                self._append_to_tab(tab, f"\n[ShAI] Error: '{parts[2]}' is not a directory.\n", "error")
                return
            ws_id = tab.workspace_id if tab is not None else store.ensure_default_workspace().id
            store.add_folder(ws_id, target)
            self._append_to_tab(tab, f"\n[ShAI] Added {target.resolve()} to the active workspace.\n", "system")
            return
        if parts[1] == "create" and len(parts) == 3:
            ws = store.create_workspace(parts[2].strip())
            self._refresh_workspace_ui()
            self._append_to_tab(tab, f"\n[ShAI] Created workspace '{ws.name}'.\n", "system")
            return
        self._append_to_tab(
            tab,
            "\n[ShAI] Usage: /workspace | /workspace list | /workspace add <path> | /workspace create <name>\n",
            "system",
        )

    def _start_tab_turn(self, tab, user_text: str):
        """Start a worker turn for ``tab`` immediately (parallel trigger).

        The worker thread starts now and marks its tab busy; engine
        execution itself is serialized behind ``self._engine_lock``.
        """
        if tab is not None:
            tab.cancel_event.clear()
            if tab is getattr(self, "_active_tab", None):
                self._turn_had_error = False
                self._append_output(f"\nYou: {user_text}\n", "user")
                self._set_busy(True, "Running...")
            else:
                tab.busy = True
                self._append_to_tab(tab, f"\nYou: {user_text}\n", "user")
                self._refresh_tab_bar()
        else:
            self._cancel_event.clear()
            self._turn_had_error = False
            self._append_output(f"\nYou: {user_text}\n", "user")
            self._set_busy(True, "Running...")
        threading.Thread(
            target=self._run_worker_turn, args=(user_text, tab), daemon=True
        ).start()

    def _acquire_engine_lock(self, tab) -> bool:
        """Wait for the serialized engine slot; abort if the tab is cancelled."""
        lock = getattr(self, "_engine_lock", None)
        if lock is None:
            return True
        cancel = tab.cancel_event if tab is not None else self._cancel_event
        while not lock.acquire(timeout=0.05):
            if cancel.is_set():
                return False
        return True

    def _run_worker_turn(self, user_text: str, tab=None):
        tab = tab if tab is not None else getattr(self, "_active_tab", None)
        set_worker_tab_id(tab.id if tab is not None else None)
        lock = getattr(self, "_engine_lock", None)
        acquired = False
        try:
            acquired = self._acquire_engine_lock(tab)
            if not acquired:
                self._put_for_tab(tab, "output", "\n[ShAI] Interrupted.\n", "warning")
                return
            if tab is not None:
                self._sync_engine_to_tab(tab)
            mode = tab.mode if tab is not None else self._mode
            history = tab.history if tab is not None else self.history
            if user_text == "/status":
                self._put_for_tab(tab, "output", "\n" + engine.git_status() + "\n", "system")
                return
            if user_text == "/diff":
                self._put_for_tab(tab, "output", "\n" + engine.git_diff() + "\n", "system")
                return
            if user_text == "/commit-push":
                self._put_for_tab(tab, "output", "\n" + engine.git_commit_push() + "\n", "system")
                self._event_queue.put(("refresh_worktree", None, None))
                return
            if user_text == "/push":
                self._put_for_tab(tab, "output", "\n" + engine.git_push() + "\n", "system")
                self._event_queue.put(("refresh_worktree", None, None))
                return
            if user_text.startswith("/commit"):
                message_only = "--message-only" in user_text.split()
                self._put_for_tab(
                    tab, "output", "\n" + engine.git_commit(message_only=message_only) + "\n", "system"
                )
                self._event_queue.put(("refresh_worktree", None, None))
                return
            if user_text.startswith(("/exec ", "/os-command ")) or user_text in ("/exec", "/os-command"):
                if mode != "agent":
                    self._put_for_tab(
                        tab, "output", "\n[ShAI] os_command is available only in Agent mode.\n", "warning"
                    )
                    return
                command_text = user_text.split(None, 1)[1] if len(user_text.split(None, 1)) > 1 else ""
                executable, arguments = parse_os_command_line(command_text)
                result = engine.os_command(executable, arguments, manual=True)
                display_os_command_result(result)
                return

            if mode == "ask":
                self._run_ask_turn(user_text, tab)
            elif mode == "read-only":
                self._run_read_only_turn(user_text, tab)
            else:
                engine.ask_model(history, user_text)
        except IterationInterrupted:
            self._put_for_tab(tab, "output", "\n[ShAI] Interrupted.\n", "warning")
        except OSCommandRejected as exc:
            self._put_for_tab(tab, "output", f"\n[ShAI] {exc}\n", "error")
        except Exception as exc:
            LOGGER.exception("GUI turn failed")
            self._put_for_tab(tab, "output", f"\nError: {exc}\n", "error")
        finally:
            if acquired:
                if tab is not None and engine.PROVIDER != "unknown" and engine.MODEL:
                    tab.provider = engine.PROVIDER
                    tab.model = engine.MODEL
                if engine.PROVIDER != "unknown" and engine.MODEL:
                    store = tab.history_store if tab is not None else self.history_store
                    hist = tab.history if tab is not None else self.history
                    store.save(hist, provider=engine.PROVIDER, model=engine.MODEL)
                active = getattr(self, "_active_tab", None)
                set_external_cancel_event(
                    active.cancel_event if active is not None else threading.Event()
                )
                if lock is not None:
                    lock.release()
            set_worker_tab_id(None)
            self._put_for_tab(tab, "done", None, None)

    def _resolve_tab(self, tab):
        return tab if tab is not None else getattr(self, "_active_tab", None)

    def _set_tab_history(self, tab, history):
        if tab is not None:
            tab.history = history
            if tab is getattr(self, "_active_tab", None):
                self.history = history
        else:
            self.history = history

    def _compact_history(self, tab=None):
        tab = self._resolve_tab(tab)
        safeguards = engine.load_config().get("agent_safeguards", {})
        if safeguards.get("enabled", True) is False:
            return

        def _limit(key, default):
            val = safeguards.get(key, default)
            return default if isinstance(val, bool) or not isinstance(val, int) or val < 1 else val

        # Bound by the model's effective context (e.g. Ollama's resolved
        # num_ctx) as well as the char-based safeguards: a 90k-char budget
        # is ~22k tokens, far beyond a local model's context window.
        budget_limit = resolve_context_limit(
            engine.PROVIDER, engine.MODEL, engine.load_config()
        )
        current = tab.history if tab is not None else self.history
        compacted = compact_conversation_history(
            current,
            max_chars=history_char_budget(
                budget_limit, _limit("max_history_chars", 90000)
            ),
            max_tool_result_chars=_limit("max_tool_result_chars", 8000),
            keep_recent_turns=_limit("keep_recent_turns", 4),
            max_recent_tool_cycles=_limit("max_recent_tool_cycles", 6),
        )
        self._set_tab_history(tab, compacted)

    def _call_with_overflow_retry(self, tab, call_fn):
        """Call the provider, compacting harder and retrying on overflow.

        ``call_fn(history)`` receives the tab's current history list each
        attempt; on a context-length error the history is compacted to a
        progressively smaller budget (to 3 retries) before re-raising.
        """
        safeguards = engine.load_config().get("agent_safeguards", {})

        def _limit(key, default):
            val = safeguards.get(key, default)
            return default if isinstance(val, bool) or not isinstance(val, int) or val < 1 else val

        budget = history_char_budget(
            resolve_context_limit(engine.PROVIDER, engine.MODEL, engine.load_config()),
            _limit("max_history_chars", 90000),
        )
        attempt = 0
        while True:
            current = tab.history if tab is not None else self.history
            try:
                return call_fn(current)
            except Exception as exc:
                if attempt >= 3 or not is_context_overflow_error(exc):
                    raise
                attempt += 1
                budget = max(4000, int(budget * 0.6))
                compacted = compact_conversation_history(
                    current,
                    max_chars=budget,
                    max_tool_result_chars=_limit("max_tool_result_chars", 8000),
                    keep_recent_turns=_limit("keep_recent_turns", 4),
                    max_recent_tool_cycles=_limit("max_recent_tool_cycles", 6),
                )
                self._set_tab_history(tab, compacted)
                self._put_for_tab(
                    tab,
                    "output",
                    f"\n[Shai] Prompt exceeds the model context; compacted history and retrying ({attempt}/3).\n",
                    "warning",
                )

    def _run_ask_turn(self, user_text: str, tab=None):
        tab = self._resolve_tab(tab)
        history = tab.history if tab is not None else self.history
        store = tab.history_store if tab is not None else self.history_store
        history.append({"role": "user", "content": user_text})
        self._compact_history(tab)
        history = tab.history if tab is not None else self.history
        store.save(history, provider=engine.PROVIDER, model=engine.MODEL)

        route = resolve_routed_model(
            "chat", tab.folder if tab is not None else engine.ROOT,
            engine.PROVIDER, engine.MODEL,
        )
        eff_provider, eff_model = route["provider"], route["model"]
        context_limit = get_context_window(eff_provider, eff_model, engine.load_config())
        estimated_tokens = estimate_messages_tokens(history)
        context_status = format_context_status(estimated_tokens, context_limit)
        self._put_for_tab(tab, "output", f"[ShAI] {context_status}\n", "system")

        response = self._call_with_overflow_retry(
            tab, lambda h: engine.api_request_for_role(h, "chat")
        )
        history = tab.history if tab is not None else self.history
        log_and_display_usage(
            LOGGER, response, get_provider_config(eff_provider)["format"],
            estimated_tokens, context_limit
        )
        display_reasoning_summary(eff_provider, response)
        answer = response_text(response, eff_provider)
        if answer:
            self._put_for_tab(tab, "output", f"\n{answer}\n", "assistant")
            history.append({"role": "assistant", "content": answer})

    def _run_read_only_turn(self, user_text: str, tab=None):
        tab = self._resolve_tab(tab)
        history = tab.history if tab is not None else self.history
        store = tab.history_store if tab is not None else self.history_store
        history.append({"role": "user", "content": user_text})
        self._compact_history(tab)
        history = tab.history if tab is not None else self.history
        store.save(history, provider=engine.PROVIDER, model=engine.MODEL)

        route = resolve_routed_model(
            "orchestrator", tab.folder if tab is not None else engine.ROOT,
            engine.PROVIDER, engine.MODEL,
        )
        eff_provider, eff_model = route["provider"], route["model"]
        context_limit = get_context_window(eff_provider, eff_model, engine.load_config())
        estimated_tokens = estimate_messages_tokens(history)
        context_status = format_context_status(estimated_tokens, context_limit)
        self._put_for_tab(tab, "output", f"[ShAI] {context_status}\n", "system")

        response = self._call_with_overflow_retry(
            tab, lambda h: engine.api_request_for_role(h, "orchestrator")
        )
        history = tab.history if tab is not None else self.history
        log_and_display_usage(
            LOGGER, response, get_provider_config(eff_provider)["format"],
            estimated_tokens, context_limit
        )
        display_reasoning_summary(eff_provider, response)
        answer, tool_calls = response_text(response, eff_provider)

        if tool_calls:
            if get_provider_config(engine.PROVIDER)["format"] == "anthropic":
                content = []
                if answer:
                    content.append({"type": "text", "text": answer})
                for tc in tool_calls:
                    content.append({
                        "type": "tool_use",
                        "id": tc["id"],
                        "name": tc["function"]["name"],
                        "input": json.loads(tc["function"]["arguments"]),
                    })
                history.append({"role": "assistant", "content": content})
            else:
                msg = {"role": "assistant", "content": answer or ""}
                msg["tool_calls"] = tool_calls
                history.append(msg)

            for tc in tool_calls:
                call_id = tc["id"]
                fn_data = tc["function"]
                name = fn_data.get("name")
                raw_args = fn_data.get("arguments", "{}")
                self._put_for_tab(tab, "tool", name, False)
                try:
                    args = json.loads(raw_args)
                    if not isinstance(args, dict):
                        raise ValueError("Tool arguments must be an object.")
                except Exception as exc:
                    result = {"error": f"Invalid tool arguments: {exc}"}
                else:
                    if name in TOOL_DISPATCH_READ_ONLY:
                        try:
                            result = TOOL_DISPATCH_READ_ONLY[name](**args)
                        except Exception as exc:
                            result = {"error": str(exc)}
                    else:
                        result = {"error": f"Unknown tool: {name}"}

                tool_content = (
                    "Error: " + result["error"]
                    if isinstance(result, dict) and "error" in result
                    else str(result)
                )
                history.append({
                    "role": "tool", "tool_call_id": call_id, "content": tool_content
                })

            response = self._call_with_overflow_retry(
                tab, lambda h: engine.api_request_for_role(h, "orchestrator")
            )
            history = tab.history if tab is not None else self.history
            log_and_display_usage(
                LOGGER, response, get_provider_config(eff_provider)["format"],
                estimate_messages_tokens(history), context_limit
            )
            display_reasoning_summary(eff_provider, response)
            answer, _ = response_text(response, eff_provider)

        if answer:
            self._put_for_tab(tab, "output", f"\n{answer}\n", "assistant")
            history.append({"role": "assistant", "content": answer})

    def _restore_gui_state(self):
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        def_w, def_h, def_x, def_y = default_window_geometry(screen_w, screen_h)
        saved = load_gui_state(self._state_root)

        w = saved.get("width")
        h = saved.get("height")
        x = saved.get("x")
        y = saved.get("y")

        width = w if isinstance(w, int) and not isinstance(w, bool) and w >= 420 else def_w
        height = h if isinstance(h, int) and not isinstance(h, bool) and h >= 420 else def_h
        pos_x = x if isinstance(x, int) and not isinstance(x, bool) and 0 <= x < screen_w else def_x
        pos_y = y if isinstance(y, int) and not isinstance(y, bool) and 0 <= y < screen_h else def_y
        # A restored-visible sidebar (320px) must keep a 450px main area:
        # widen legacy/default geometries to 770px total and keep the
        # window fully on screen (Tk would otherwise clamp the width
        # against minsize while leaving x unchanged, overflowing right).
        if saved.get("sidebar_visible", True) is not False:
            width = max(width, 450 + 320)
            pos_x = min(pos_x, max(0, screen_w - width))

        self._default_geometry = (width, height, pos_x, pos_y)
        self.root.geometry(f"{width}x{height}+{pos_x}+{pos_y}")
        if saved.get("zoomed") is True:
            try:
                self.root.state("zoomed")
            except tk.TclError:
                pass

        saved_mode = saved.get("mode")
        if saved_mode in MODE_LABELS:
            self._mode = saved_mode
        self._restore_listening = saved.get("listening") is True
        self._always_on_top = saved.get("always_on_top") is True
        self._start_minimized = saved.get("start_minimized") is True
        self._minimize_to_tray = saved.get("minimize_to_tray", True) is not False
        self._close_to_tray = saved.get("close_to_tray", True) is not False
        self._minimize_on_focus_loss = saved.get("minimize_on_focus_loss") is True
        self._sound_cues = saved.get("sound_cues", True) is not False
        self._sound_cue_success = saved.get("sound_cue_success", True) is not False
        self._sound_cue_error = saved.get("sound_cue_error", True) is not False
        self._disable_listening = saved.get("disable_listening") is True
        self._wake_words = normalize_wake_words(saved.get("wake_words"))
        self._ollama_auto_start = saved.get("ollama_auto_start", True) is not False
        self._ollama_models_dir = saved.get("ollama_models_dir") or ""
        if not isinstance(self._ollama_models_dir, str):
            self._ollama_models_dir = str(self._ollama_models_dir)
        saved_settings_geo = saved.get("settings_geometry")
        self._settings_geometry = saved_settings_geo if isinstance(saved_settings_geo, dict) else None
        self._sidebar_visible = saved.get("sidebar_visible", True) is not False
        self._sidebar_mode = saved.get("sidebar_mode", "worktree")
        self._apply_always_on_top()
        if self._start_minimized:
            try:
                if self._minimize_to_tray:
                    self.root.withdraw()
                else:
                    self.root.iconify()
            except tk.TclError:
                pass
        elif saved.get("window_open") is False:
            try:
                self.root.withdraw()
            except tk.TclError:
                pass

    def _restore_sidebar_state(self):
        """Restore sidebar visibility and mode after UI is built."""
        if self._sidebar_visible:
            # Pack sidebar frame without modifying geometry (geometry already restored in _restore_gui_state)
            self.sidebar_frame.pack(side="left", fill="y", before=self.content_frame)
            # Force layout update so sidebar is visible when window first appears
            self.root.update_idletasks()
            self._refresh_sidebar_mode_buttons()
            # Clear existing widgets in sidebar content (header stays intact)
            for widget in self.sidebar_content.winfo_children():
                widget.destroy()
            if self._sidebar_mode == "files":
                self._file_explorer = FileExplorer(self.sidebar_content, self)
                self._file_explorer.pack(fill="both", expand=True)
            elif self._sidebar_mode == "worktree":
                self._worktree_sidebar = WorktreeSidebarPanel(self.sidebar_content, self)
                self._worktree_sidebar.pack(fill="both", expand=True)
        # Restored-visible sidebar keeps the 450px main-area minimum.
        self._update_root_minsize_for_sidebar()

    def _save_current_gui_state(self, window_open: bool | None = None):
        try:
            self.root.update_idletasks()
            w = self.root.winfo_width()
            h = self.root.winfo_height()
            x = self.root.winfo_x()
            y = self.root.winfo_y()
            # Avoid overwriting valid dimensions when window was never mapped (e.g. headless tests).
            if w <= 1 or h <= 1:
                w, h, x, y = getattr(self, "_default_geometry", default_window_geometry(
                    self.root.winfo_screenwidth(), self.root.winfo_screenheight()
                ))
            zoomed = False
            is_open = True if window_open is None else bool(window_open)
            try:
                state = self.root.state()
                zoomed = state == "zoomed"
                if window_open is None:
                    is_open = state != "withdrawn"
            except tk.TclError:
                pass
            save_gui_state(self._state_root, {
                "width": w,
                "height": h,
                "x": x,
                "y": y,
                "zoomed": zoomed,
                "mode": self._mode,
                "last_project": str(self._active_tab.folder) if getattr(self, "_active_tab", None) is not None else str(engine.ROOT),
                "listening": self._speech_mode == "continuous",
                "window_open": is_open,
                "always_on_top": self._always_on_top,
                "start_minimized": self._start_minimized,
                "minimize_to_tray": self._minimize_to_tray,
                "close_to_tray": self._close_to_tray,
                "minimize_on_focus_loss": self._minimize_on_focus_loss,
                "sound_cues": self._sound_cues,
                "sound_cue_success": self._sound_cue_success,
                "sound_cue_error": self._sound_cue_error,
                "disable_listening": self._disable_listening,
                "wake_words": list(self._wake_words),
                "settings_geometry": self._settings_geometry,
                "sidebar_visible": self._sidebar_visible,
                "sidebar_mode": self._sidebar_mode,
                "ollama_auto_start": bool(getattr(self, "_ollama_auto_start", True)),
                "ollama_models_dir": getattr(self, "_ollama_models_dir", "") or "",
            })
            if hasattr(self, "history_store") and hasattr(self, "history"):
                self.history_store.save(
                    self.history,
                    provider=engine.PROVIDER if engine.PROVIDER != "unknown" else None,
                    model=engine.MODEL or None,
                )
            # Persist workspaces + open tabs to ~/.shai/workspaces.json.
            if hasattr(self, "_persist_tabs"):
                self._persist_tabs()
        except Exception as exc:
            LOGGER.warning("Could not save GUI state: %s", exc)

    def _set_window_icon(self, ico_path: pathlib.Path, png_path: pathlib.Path):
        if os.name == "nt" and ico_path.is_file():
            try:
                self.root.iconbitmap(str(ico_path))
            except tk.TclError:
                pass
            try:
                import ctypes
                user32 = ctypes.windll.user32
                hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
                for icon_type, size in ((0, 16), (1, 32)):
                    hicon = user32.LoadImageW(None, str(ico_path), 1, size, size, 0x0010)
                    if hicon:
                        user32.SendMessageW(hwnd, 0x0080, icon_type, hicon)
            except Exception:
                pass
        if png_path.is_file():
            try:
                self._icon_photo = tk.PhotoImage(file=str(png_path))
                self.root.iconphoto(True, self._icon_photo)
            except tk.TclError:
                pass

    def _apply_app_icon(self, enable_tray: bool = True):
        try:
            ico_path, png_path = ensure_app_icons()
            self._set_window_icon(ico_path, png_path)
            if enable_tray and os.name == "nt" and ico_path.is_file():
                self._tray = WindowsTrayIcon(
                    ico_path,
                    tooltip="ShAI — AI Coding Assistant",
                    on_show=lambda: self._event_queue.put(("call", self._show_window, None)),
                    on_toggle_window=lambda: self._event_queue.put(
                        ("call", self._toggle_window, None)
                    ),
                    on_toggle_listening=lambda: self._event_queue.put(
                        ("call", self._on_mic_cont_clicked, None)
                    ),
                    on_settings=lambda: self._event_queue.put(
                        ("call", self._open_settings_dialog, None)
                    ),
                    on_restart=lambda: self._event_queue.put(("call", self.restart_app, None)),
                    on_exit=lambda: self._event_queue.put(("call", self._exit_app, None)),
                )
                self._tray.start()
        except Exception as exc:
            LOGGER.warning("Could not initialize app icon/tray: %s", exc)

    def _force_windows_foreground(self):
        if sys.platform != "win32":
            return
        try:
            import ctypes

            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
            fg_hwnd = user32.GetForegroundWindow()
            if fg_hwnd and fg_hwnd != hwnd:
                fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, None)
                cur_tid = kernel32.GetCurrentThreadId()
                attached = bool(fg_tid and cur_tid and fg_tid != cur_tid and user32.AttachThreadInput(cur_tid, fg_tid, True))
                try:
                    user32.BringWindowToTop(hwnd)
                    user32.SetForegroundWindow(hwnd)
                finally:
                    if attached:
                        user32.AttachThreadInput(cur_tid, fg_tid, False)
            else:
                user32.BringWindowToTop(hwnd)
                user32.SetForegroundWindow(hwnd)
        except Exception:
            pass

    def _focus_input(self):
        try:
            if self.root.state() == "withdrawn":
                return
            self.root.update_idletasks()
            self._force_windows_foreground()
            self.root.lift()
            self.root.focus_force()
            self.input_box.focus_force()
        except tk.TclError:
            pass

    def _show_window(self):
        try:
            self.root.deiconify()
            self._focus_input()
            self._save_current_gui_state(window_open=True)
        except tk.TclError:
            pass

    def _toggle_window(self):
        try:
            if self.root.state() in ("withdrawn", "iconic"):
                self._show_window()
            else:
                self._hide_to_tray()
        except tk.TclError:
            self._show_window()

    def _hide_to_tray(self):
        self._save_current_gui_state(window_open=False)
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def _apply_always_on_top(self):
        try:
            self.root.attributes("-topmost", bool(self._always_on_top))
        except tk.TclError:
            pass

    def _on_window_unmap(self, event):
        if event.widget is not self.root or self._tray is None or not self._minimize_to_tray:
            return
        try:
            if self.root.state() == "iconic":
                self._hide_to_tray()
        except tk.TclError:
            pass

    def _on_window_focus_out(self, event):
        if event.widget is not self.root or self._tray is None or not self._minimize_on_focus_loss:
            return
        try:
            self.root.after(120, self._check_focus_loss_hide)
        except tk.TclError:
            pass

    def _check_focus_loss_hide(self):
        if self._tray is None or not self._minimize_on_focus_loss:
            return
        # Don't minimize if a modal dialog is open (e.g., settings, model picker)
        if self._modal_dialog_open:
            return
        # Don't minimize if any modal dialog (grab) is active (e.g., confirmation dialogs)
        try:
            if self.root.grab_current() is not None:
                return
        except (tk.TclError, KeyError):
            pass
        try:
            if self.root.state() in ("withdrawn", "iconic"):
                return
            if self.root.focus_displayof() is None:
                self._hide_to_tray()
        except (tk.TclError, KeyError):
            pass

    def restart_app(self):
        """Save state, tear down the UI/tray, and relaunch the current GUI process."""
        args = list(sys.argv)
        if args and args[0]:
            args[0] = str(pathlib.Path(args[0]).resolve())
        else:
            args = [str(pathlib.Path(__file__).resolve())]
        self._save_current_gui_state()
        proc = subprocess.Popen([sys.executable, *args], cwd=os.getcwd())
        if sys.platform == "win32" and isinstance(getattr(proc, "pid", None), int):
            try:
                import ctypes

                ctypes.windll.user32.AllowSetForegroundWindow(proc.pid)
            except Exception:
                pass
        self._exit_app()

    def _on_tool_event(self, event: str, tool_label: str, error: bool):
        tab_id = get_worker_tab_id()
        tab = self._tab_by_id(tab_id) if tab_id else None
        if event == "started":
            if tab is not None:
                self._event_queue.put(("tool", tool_label, False, tab.id))
            else:
                self._event_queue.put(("tool", tool_label, False))
        elif event == "finished" and error:
            if tab is not None:
                self._event_queue.put(("tool", tool_label, True, tab.id))
            else:
                self._event_queue.put(("tool", tool_label, True))

    def _on_close(self):
        if self._tray is not None and self._close_to_tray:
            self._hide_to_tray()
            return
        self._exit_app()

    def _on_mic_cont_shortcut(self, _event=None):
        self._on_mic_cont_clicked()
        return "break"

    def _on_mic_cont_clicked(self):
        if self._disable_listening:
            return
        if (
            self._speech_mode == "continuous"
            and self._speech_session is not None
            and self._speech_session.is_running
        ):
            self.stop_speech_listening()
        else:
            self.start_speech_listening(continuous=True)

    def _is_in_taskbar(self) -> bool:
        try:
            if self.root.state() in ("withdrawn", "iconic"):
                return True
        except tk.TclError:
            pass
        try:
            return self.root.focus_displayof() is None
        except tk.TclError:
            return False

    def _update_taskbar_listening_icon(self, listening: bool):
        try:
            ico_path, png_path = (
                ensure_listening_icons() if listening else ensure_app_icons()
            )
            self._set_window_icon(ico_path, png_path)
            if self._tray is not None:
                tip = (
                    "ShAI — Listening (continuous)"
                    if listening
                    else "ShAI — AI Coding Assistant"
                )
                self._tray.set_icon(ico_path, tooltip=tip, listening=listening)
        except Exception:
            pass

    def _set_speech_state(self, mode: str | None):
        self._speech_mode = mode
        idle_cfg = {
            "bg": THEME["surface_alt"],
            "fg": THEME["fg"],
            "activebackground": THEME["border"],
            "activeforeground": THEME["fg"],
        }
        active_cfg = {
            "bg": THEME["error"],
            "fg": "#11111b",
            "activebackground": "#eba0ac",
            "activeforeground": "#11111b",
        }
        disabled_cfg = {
            "bg": THEME["surface"],
            "fg": THEME["muted"],
            "activebackground": THEME["surface"],
            "activeforeground": THEME["muted"],
        }
        if self._disable_listening:
            self.mic_cont_btn.pack_forget()
            self._stop_speech_animation()
            self._update_taskbar_listening_icon(False)
        else:
            self.mic_cont_btn.pack(side="right", padx=(0, 6))
            if mode == "continuous":
                self.mic_cont_btn.config(**active_cfg)
                self._mic_cont_tooltip.text = (
                    "Listening continuously — click or press Ctrl+M to stop"
                )
                if not self._busy:
                    self.status_var.set("Listening (continuous)...")
                self._start_speech_animation()
                self._update_taskbar_listening_icon(True)
            else:
                self._stop_speech_animation()
                self.mic_cont_btn.config(**idle_cfg)
                self._mic_cont_tooltip.text = (
                    "Continuous listening — auto-sends on pause (Ctrl+M)"
                )
                if not self._busy and self.status_var.get().startswith("Listening"):
                    self.status_var.set("Idle")
                self._update_taskbar_listening_icon(False)

    def _start_speech_animation(self):
        self._stop_speech_animation()
        self._speech_anim_step = 0
        try:
            self._speech_anim_after_id = self.root.after(
                SPEECH_ANIM_INTERVAL_MS, self._tick_speech_animation
            )
        except tk.TclError:
            self._speech_anim_after_id = None

    def _stop_speech_animation(self):
        if self._speech_anim_after_id is not None:
            try:
                self.root.after_cancel(self._speech_anim_after_id)
            except tk.TclError:
                pass
            self._speech_anim_after_id = None

    def _tick_speech_animation(self):
        self._speech_anim_after_id = None
        if self._speech_mode != "continuous":
            return
        self._speech_anim_step += 1
        color = SPEECH_PULSE_COLORS[self._speech_anim_step % len(SPEECH_PULSE_COLORS)]
        try:
            self.mic_cont_btn.config(bg=color)
            self._speech_anim_after_id = self.root.after(
                SPEECH_ANIM_INTERVAL_MS, self._tick_speech_animation
            )
        except tk.TclError:
            self._speech_anim_after_id = None

    def _cancel_continuous_auto_send(self):
        if self._speech_auto_send_after_id is not None:
            try:
                self.root.after_cancel(self._speech_auto_send_after_id)
            except tk.TclError:
                pass
            self._speech_auto_send_after_id = None

    def _schedule_continuous_auto_send(self):
        self._speech_pending_auto_send = False
        self._cancel_continuous_auto_send()
        try:
            self._speech_auto_send_after_id = self.root.after(
                CONTINUOUS_SPEECH_AUTO_SEND_MS, self._auto_send_continuous_speech
            )
        except tk.TclError:
            self._speech_auto_send_after_id = None

    def _play_cue(self, cue: str):
        play_speech_cue(cue, enabled=self._sound_cues)

    def _auto_send_continuous_speech(self):
        self._speech_auto_send_after_id = None
        if self._speech_mode != "continuous":
            self._speech_pending_auto_send = False
            return
        if self._busy:
            self._speech_pending_auto_send = True
            return
        self._speech_pending_auto_send = False
        if self.input_box.get("1.0", "end-1c").strip():
            self._play_cue("send")
            self._on_send_clicked()

    def _insert_transcribed_text(self, text: str):
        snippet = (text or "").strip()
        if not snippet:
            return
        existing = self.input_box.get("1.0", "end-1c")
        if existing and not existing[-1].isspace():
            self.input_box.insert(tk.END, " " + snippet)
        else:
            self.input_box.insert(tk.END, snippet)
        self.input_box.see(tk.END)
        self.input_box.focus_set()

    def _apply_listening_disabled(self, disabled: bool):
        """Apply the listening preference immediately and persistently."""
        was_disabled = self._disable_listening
        self._disable_listening = bool(disabled)
        if self._disable_listening:
            self._stop_wake_word_listening()
            self.stop_speech_listening(resume_wake_word=False)
        elif was_disabled and self._wake_word_enabled:
            self.root.after_idle(self._start_wake_word_listening)
        self._set_speech_state(self._speech_mode)

    def _start_wake_word_listening(self):
        if self._disable_listening:
            return
        if not self._wake_word_enabled or self._speech_mode == "continuous":
            return
        if self._wake_session is not None and self._wake_session.is_running:
            return
        session = WakeWordSession(
            wake_words=self._wake_words,
            on_wake=lambda text: self._event_queue.put(("wake_word", text, None)),
        )
        self._wake_session = session
        session.start()

    def _stop_wake_word_listening(self):
        session = self._wake_session
        self._wake_session = None
        if session is not None:
            session.stop()

    def start_speech_listening(self, continuous: bool = False):
        if self._disable_listening:
            self._stop_wake_word_listening()
            return
        self._stop_wake_word_listening()
        self.stop_speech_listening(resume_wake_word=False)
        mode = "continuous" if continuous else "single"
        self._set_speech_state(mode)
        session = SpeechToTextSession(
            continuous=continuous,
            on_text=lambda text: self._event_queue.put(("speech_text", text, None)),
            on_error=lambda err: self._event_queue.put(("speech_error", err, None)),
            on_done=lambda: self._event_queue.put(("speech_done", None, None)),
        )
        self._speech_session = session
        session.start()
        self._play_cue("start")

    def stop_speech_listening(self, resume_wake_word: bool = True):
        was_listening = self._speech_session is not None or self._speech_mode is not None
        self._speech_pending_auto_send = False
        self._cancel_continuous_auto_send()
        session = self._speech_session
        self._speech_session = None
        if session is not None:
            session.stop()
        self._set_speech_state(None)
        if was_listening:
            self._play_cue("stop")
        if resume_wake_word and self._wake_word_enabled:
            self._start_wake_word_listening()

    def handle_command(self, command: str):
        """Handle slash commands from the file explorer."""
        if command.startswith("/open "):
            path = command[6:].strip()
            if path:
                self._open_file_in_editor(path)

    def _open_file_in_editor(self, path: str):
        """Open a file in the system's default editor."""
        if is_popups_disabled():
            return
        import subprocess
        import sys
        try:
            file_path = pathlib.Path(path)
            if not file_path.is_absolute():
                file_path = pathlib.Path(engine.ROOT) / path
            if sys.platform == "win32":
                os.startfile(file_path)  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                subprocess.Popen(["open", file_path])
            else:
                subprocess.Popen(["xdg-open", file_path])
        except Exception as e:
            self.status_var.set(f"Failed to open file: {e}")

    def _exit_app(self):
        self._save_current_gui_state()
        if self._poll_after_id is not None:
            try:
                self.root.after_cancel(self._poll_after_id)
            except tk.TclError:
                pass
            self._poll_after_id = None
        self._wake_word_enabled = False
        self._stop_wake_word_listening()
        self.stop_speech_listening(resume_wake_word=False)
        set_external_cancel_event(None)
        if getattr(engine.STATUS, "on_tool_event", None) == self._on_tool_event:
            engine.STATUS.on_tool_event = None
        if getattr(self, "_ollama_dl_state", None) is not None:
            for entry in list(self._ollama_dl_state.get("models", {}).values()):
                try:
                    entry["cancel_event"].set()
                except Exception:
                    pass
        if getattr(self, "_ollama_manager", None) is not None:
            try:
                self._ollama_manager.stop()
            except Exception:
                LOGGER.exception("Failed to stop Ollama server on exit")
        if self._tray is not None:
            self._tray.stop()
            self._tray = None
        sys.stdout = self._orig_stdout
        sys.stderr = self._orig_stderr
        self.root.destroy()


def resolve_startup_gui_project(argv: list[str] | None = None, state_root: pathlib.Path | str | None = None) -> str | None:
    """Return CLI project argument if given, else last_project from gui_state.json."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0]:
        return args[0]
    saved = load_gui_state(state_root or APP_STATE_ROOT)
    last_project = saved.get("last_project")
    if isinstance(last_project, str) and last_project.strip():
        candidate = pathlib.Path(last_project).expanduser()
        if candidate.is_dir():
            return str(candidate)
    return None


def main(argv: list[str] | None = None) -> int:
    """Launch the Shai Tkinter GUI.

    Accepts zero or more project folders: the first is the initial project
    and, when several existing folders are given, they seed one workspace
    with a chat tab per folder (restored tabs from ~/.shai/workspaces.json
    take precedence on later launches).
    """
    set_windows_app_id()
    args = list(sys.argv[1:] if argv is None else argv)
    initial_project = resolve_startup_gui_project(args)
    initial_folders = [
        arg for arg in args
        if arg and pathlib.Path(arg).expanduser().is_dir()
    ] or None

    root = tk.Tk()
    ShaiGuiApp(root, initial_project=initial_project, initial_folders=initial_folders)
    root.mainloop()
    return 0


# GUI implementation details are kept in focused modules.
from modules.ui.gui_panels import FileExplorer, ToolTip  # noqa: E402,F401
from modules.ui.gui_worktree import (  # noqa: E402,F401
    WorktreeSidebarPanel, WorktreePanel, center_window,
)
from modules.ui.gui_dialogs import (  # noqa: E402,F401
    GuiInteractionHandler, _ChoiceDialog, HelpDialog, ModelPickerDialog, SettingsDialog,
)


if __name__ == "__main__":
    raise SystemExit(main())
