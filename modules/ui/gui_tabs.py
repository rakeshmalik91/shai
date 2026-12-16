"""Tabbed multi-chat support for the Shai GUI.

Each :class:`ChatTab` owns its conversation history, mode, queued messages,
cancel event, provider/model snapshot and transcript widget. Tabs can be
triggered in parallel (same or different project folders/workspaces): every
tab's worker thread starts immediately and shows its own busy state, while
*because the shared engine keeps process-global project/provider/task state*
the actual engine turns are serialized through ``self._engine_lock`` (see
docs/CODE_REVIEW.md). A worker syncs the engine globals (project root,
provider/model, external cancel event, worker-tab thread-local) to its tab
after acquiring the lock, so concurrent tabs on different folders can never
cross-contaminate each other's runs.

Shared widget attributes on the app (``self.history``, ``self._mode``,
``self._queued_messages``, ``self._cancel_event``, ``self.transcript`` ...)
always refer to the *active* tab; switching tabs swaps those references to
the newly active tab's objects (by identity, so existing code and tests that
hold ``app._queued_messages`` etc. keep working). Background output is
rendered into the owning tab's transcript by temporarily swapping the
rendering state (``_render_to_tab``).
"""

from __future__ import annotations

import pathlib
import threading
import tkinter as tk
import uuid
from dataclasses import dataclass, field

from modules.conversation_history import ConversationHistory
from modules.ui.gui_theme import THEME
from modules.ui.popups import is_popups_disabled
from modules.workspaces import ChatTabConfig, WorkspaceStore

# Rendering-state attributes swapped per tab (see _save/_load_render_state).
_RENDER_STATE_ATTRS = (
    "_tool_batch_seq", "_active_tool_batch", "_tool_batches",
    "_code_block_seq", "_code_blocks", "_table_blocks",
    "_last_bubble_role", "_ansi_state", "_bubble_canvases",
    "_last_task_snapshot", "_last_context_key", "_last_queue_snapshot",
    "_turn_had_error",
)

_TAG_OPTION_NAMES = (
    "background", "foreground", "font", "justify", "lmargin1", "lmargin2",
    "offset", "overline", "relief", "rmargin", "spacing1", "spacing2",
    "spacing3", "strikeout", "tabs", "underline", "wrap", "elide",
)


@dataclass
class ChatTab:
    """Runtime state for one GUI chat tab."""

    id: str
    workspace_id: str
    folder: pathlib.Path
    title: str = ""
    mode: str = "agent"
    provider: str = ""
    model: str = ""
    history: list = field(default_factory=list)
    history_store: object = None
    queued_messages: list = field(default_factory=list)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    busy: bool = False
    draft_input: str = ""
    transcript_frame: object = None
    transcript: object = None
    transcript_scrollbar: object = None
    render_state: dict = field(default_factory=dict)
    rendered_history: bool = False

    @property
    def display_title(self) -> str:
        return self.title or (self.folder.name if str(self.folder) else "Chat")


class GuiTabsMixin:
    """Tab/workspace lifecycle for :class:`modules.ui.gui.ShaiGuiApp`."""

    # -- initialization ---------------------------------------------------

    def _init_tabs(self, initial_project=None, initial_folders=None):
        from modules.engine import agent_runtime as engine

        self._engine_lock = threading.Lock()
        self._tabs: list[ChatTab] = []
        self._active_tab: ChatTab | None = None
        self._tab_seq = 0
        self._workspace_store = WorkspaceStore(self._state_root)

        valid_folders = [
            pathlib.Path(p).expanduser().resolve()
            for p in (initial_folders or [])
            if p and pathlib.Path(p).expanduser().is_dir()
        ]
        saved_configs = self._workspace_store.list_tabs()
        workspace = self._workspace_store.active_workspace()
        if workspace is None:
            seed = valid_folders or [engine.ROOT]
            workspace = self._workspace_store.create_workspace("Default", seed)

        for config in saved_configs:
            folder = pathlib.Path(config.folder).expanduser()
            if not folder.is_dir():
                continue
            tab = self._make_tab(
                workspace_id=config.workspace_id,
                folder=folder.resolve(),
                tab_id=config.id,
                title=config.title,
                mode=config.mode,
            )
            if config.provider and config.model:
                tab.provider = config.provider
                tab.model = config.model
            self._tabs.append(tab)

        if not self._tabs and len(valid_folders) > 1:
            for folder in valid_folders:
                self._workspace_store.add_folder(workspace.id, folder)
                self._tabs.append(self._make_tab(workspace.id, folder))

        if not self._tabs:
            folder = pathlib.Path(engine.ROOT).expanduser().resolve()
            self._workspace_store.add_folder(workspace.id, folder)
            tab = self._make_tab(
                workspace.id, folder,
                mode=getattr(self, "_mode", "agent") or "agent",
            )
            self._tabs.append(tab)

        active_id = self._workspace_store.active_tab().id if self._workspace_store.active_tab() else ""
        chosen = next((t for t in self._tabs if t.id == active_id), None)
        if chosen is None:
            chosen = next(
                (t for t in self._tabs if t.folder == pathlib.Path(engine.ROOT).resolve()),
                self._tabs[0],
            )
        self._active_tab = chosen
        self._workspace_store.set_active_workspace(chosen.workspace_id)
        self._persist_tabs()

    def _make_tab(self, workspace_id, folder, tab_id="", title="", mode="agent"):
        from modules.engine import agent_runtime as engine

        self._tab_seq += 1
        resolved = pathlib.Path(folder).expanduser().resolve()
        store = ConversationHistory(resolved, "agent", engine.SYSTEM_PROMPT)
        tab = ChatTab(
            id=tab_id or f"tab-{self._tab_seq}-{uuid.uuid4().hex[:8]}",
            workspace_id=workspace_id,
            folder=resolved,
            title=title or resolved.name,
            mode=mode if mode in ("agent", "ask", "read-only") else "agent",
            history=store.load(),
            history_store=store,
        )
        # A tab opened on a folder adopts that folder's own default
        # provider/model from its .shai/model_routing.json when present;
        # restored tabs with a saved snapshot override this in _init_tabs.
        # (The currently selected global provider is only a fallback,
        # applied by the worker sync when the snapshot is empty.)
        try:
            from modules.model_routing import load_default_model

            default = load_default_model(resolved)
        except Exception:
            default = {}
        if default.get("provider") and default.get("model"):
            tab.provider = default["provider"]
            tab.model = default["model"]
        return tab

    def _bind_active_tab_transcript(self):
        """Attach the builder-created transcript widgets to the active tab."""
        tab = self._active_tab
        tab.transcript_frame = self.transcript_frame
        tab.transcript = self.transcript
        tab.transcript_scrollbar = self.transcript_scrollbar
        self.history = tab.history
        self.history_store = tab.history_store
        self._mode = tab.mode
        self._queued_messages = tab.queued_messages
        self._cancel_event = tab.cancel_event
        self._busy = tab.busy
        # A restored active tab may differ from the startup project: sync
        # the engine (tools root, task plan, approvals) to it before the
        # sidebar panels are created/restored.
        self._sidebar_refresh_pending = False
        if not self._engine_lock.locked():
            self._sync_engine_to_tab(tab)
        self._refresh_workspace_ui()
        self._refresh_tab_bar()

    # -- render-state swapping ---------------------------------------------

    def _save_render_state(self, tab):
        if tab is None:
            return
        tab.render_state = {name: getattr(self, name, None) for name in _RENDER_STATE_ATTRS}

    def _load_render_state(self, tab):
        if tab is None:
            return
        defaults = {
            "_tool_batch_seq": 0, "_active_tool_batch": None, "_tool_batches": {},
            "_code_block_seq": 0, "_code_blocks": {}, "_table_blocks": [],
            "_last_bubble_role": None, "_ansi_state": None, "_bubble_canvases": [],
            "_last_task_snapshot": None, "_last_context_key": None,
            "_last_queue_snapshot": None, "_turn_had_error": False,
        }
        for name in _RENDER_STATE_ATTRS:
            setattr(self, name, tab.render_state.get(name, defaults[name]))

    def _render_to_tab(self, tab, fn):
        """Run ``fn()`` (which appends to ``self.transcript``) against ``tab``."""
        if tab is None or tab is self._active_tab:
            return fn()
        active = self._active_tab
        self._save_render_state(active)
        saved_transcript = self.transcript
        saved_frame = self.transcript_frame
        saved_scrollbar = self.transcript_scrollbar
        saved_busy = self._busy
        self._load_render_state(tab)
        self.transcript = tab.transcript
        self._busy = tab.busy
        try:
            return fn()
        finally:
            self._save_render_state(tab)
            if active is not None:
                self._load_render_state(active)
            self.transcript = saved_transcript
            self.transcript_frame = saved_frame
            self.transcript_scrollbar = saved_scrollbar
            self._busy = saved_busy

    def _append_to_tab(self, tab, text, tag: str = "system", **kwargs):
        """Append output to ``tab``'s transcript (active or background)."""
        if tab is None or tab is self._active_tab:
            return self._append_output(text, tag, **kwargs)
        if tab.transcript is None:
            self._ensure_tab_transcript(tab)
        return self._render_to_tab(
            tab, lambda: self._append_output(text, tag, **kwargs)
        )

    def _put_for_tab(self, tab, kind, payload, tag=None):
        if tab is not None:
            self._event_queue.put((kind, payload, tag, tab.id))
        else:
            self._event_queue.put((kind, payload, tag))

    # -- transcript widgets --------------------------------------------------

    def _copy_transcript_tags(self, source, target):
        for tag in source.tag_names():
            options = {}
            for name in _TAG_OPTION_NAMES:
                try:
                    value = source.tag_cget(tag, name)
                except tk.TclError:
                    continue
                if value not in ("", None):
                    options[name] = value
            if options:
                try:
                    target.tag_config(tag, **options)
                except tk.TclError:
                    continue

    def _ensure_tab_transcript(self, tab):
        if tab.transcript is not None:
            return tab.transcript
        from tkinter import ttk

        frame = tk.Frame(self.content_frame, bg=THEME["bg"], padx=10, pady=4)
        scrollbar = ttk.Scrollbar(
            frame, orient="vertical", style="ShAI.Vertical.TScrollbar"
        )
        scrollbar.pack(side="right", fill="y")
        text = tk.Text(
            frame,
            wrap="word",
            state="disabled",
            bg=THEME["surface"],
            fg=THEME["fg"],
            insertbackground=THEME["fg"],
            relief="flat",
            padx=10,
            pady=8,
            font=("Consolas", 10),
            yscrollcommand=scrollbar.set,
        )
        text.pack(side="left", fill="both", expand=True)
        scrollbar.config(command=text.yview)
        source = next(
            (t.transcript for t in getattr(self, "_tabs", [])
             if t.transcript is not None and t is not tab),
            getattr(self, "transcript", None),
        )
        if source is not None:
            try:
                if source.winfo_exists():
                    self._copy_transcript_tags(source, text)
            except tk.TclError:
                pass
        self._bind_transcript_scroll(text)
        text.bind("<Configure>", self._on_transcript_configure, add="+")
        tab.transcript_frame = frame
        tab.transcript = text
        tab.transcript_scrollbar = scrollbar
        return text

    # -- activation / lifecycle ----------------------------------------------

    def _activate_tab(self, tab, render_history: bool = True):
        if tab is None:
            return
        previous = self._active_tab
        if previous is tab and getattr(tab, "transcript", None) is not None:
            self._refresh_tab_bar()
            return
        if previous is not None:
            previous.mode = self._mode
            try:
                previous.draft_input = self.input_box.get("1.0", "end-1c")
            except Exception:
                previous.draft_input = ""
            self._save_render_state(previous)
            try:
                if previous.transcript_frame is not None:
                    previous.transcript_frame.pack_forget()
            except tk.TclError:
                pass

        self._ensure_tab_transcript(tab)
        self._active_tab = tab
        self.history = tab.history
        self.history_store = tab.history_store
        self._mode = tab.mode
        self._queued_messages = tab.queued_messages
        self._cancel_event = tab.cancel_event
        self._busy = tab.busy
        self.transcript = tab.transcript
        self.transcript_frame = tab.transcript_frame
        self.transcript_scrollbar = tab.transcript_scrollbar
        self._load_render_state(tab)

        try:
            tab.transcript_frame.pack(
                fill="both", expand=True, before=self.context_bar
            )
        except tk.TclError:
            tab.transcript_frame.pack(fill="both", expand=True)

        try:
            self.input_box.delete("1.0", tk.END)
            if tab.draft_input:
                self.input_box.insert("1.0", tab.draft_input)
        except Exception:
            pass

        # Engine globals follow the active tab only when no other tab's
        # turn holds the engine lock; workers re-sync on lock acquisition.
        # Files/Worktree sidebars follow the same rule: refresh now if the
        # engine synced, otherwise defer until the running turn finishes
        # (_flush_pending_sidebar_refresh in the done-event handler).
        if not self._engine_lock.locked():
            self._sync_engine_to_tab(tab)
            if hasattr(self, "_refresh_sidebar_for_active_tab"):
                self._refresh_sidebar_for_active_tab()
        else:
            self._sidebar_refresh_pending = True

        self._set_busy(tab.busy, None)
        self._sync_input_history()
        self._refresh_header()
        self._refresh_workspace_ui()
        self._refresh_tab_bar()
        self._refresh_queue_panel(force=True)
        self._refresh_task_panel(force=True)
        self._refresh_context_meter(force=True)
        if render_history and not tab.rendered_history and tab.history:
            tab.rendered_history = True
            self._render_loaded_history()
        self._persist_tabs()
        # Slash commands queued in this tab while it was in the background
        # can only run against the live UI, so drain one now that it is active.
        if tab.queued_messages and not tab.busy and hasattr(self, "_submit_text"):
            try:
                self._submit_text(tab.queued_messages.pop(0))
            except Exception:
                pass
        self._focus_input()

    def _sync_engine_to_tab(self, tab):
        from modules.engine import agent_runtime as engine

        if pathlib.Path(engine.ROOT) != tab.folder:
            engine.set_project_root(tab.folder)
        if tab.provider and tab.model:
            engine.PROVIDER = tab.provider
            engine.MODEL = tab.model
        from modules.engine.process_control import set_external_cancel_event

        set_external_cancel_event(tab.cancel_event)

    def _new_tab(self, folder=None, workspace_id=None, mode=None, title=None, *, activate=True):
        from modules.engine import agent_runtime as engine

        active = self._active_tab
        target_folder = pathlib.Path(
            folder if folder is not None else (active.folder if active else engine.ROOT)
        ).expanduser().resolve()
        ws_id = workspace_id or (active.workspace_id if active else "")
        if not ws_id or self._workspace_store.get_workspace(ws_id) is None:
            ws_id = self._workspace_store.ensure_default_workspace([target_folder]).id
        self._workspace_store.add_folder(ws_id, target_folder)
        tab = self._make_tab(
            ws_id, target_folder,
            title=title or "",
            mode=mode or (active.mode if active else "agent"),
        )
        self._tabs.append(tab)
        if activate:
            self._activate_tab(tab, render_history=False)
            if not tab.history or len(tab.history) <= 1:
                self._append_output(
                    f"New chat in {tab.folder} (workspace tab).\n", "system"
                )
                tab.rendered_history = True
        self._persist_tabs()
        self._refresh_tab_bar()
        return tab

    def _close_tab(self, tab_id: str) -> bool:
        if len(getattr(self, "_tabs", [])) <= 1:
            return False
        tab = next((t for t in self._tabs if t.id == tab_id), None)
        if tab is None:
            return False
        tab.cancel_event.set()
        was_active = tab is self._active_tab
        self._tabs = [t for t in self._tabs if t.id != tab_id]
        if was_active:
            # Activate the neighbor while the closed tab's transcript is
            # still alive (it is the tag-copy source for a lazy neighbor).
            self._activate_tab(self._tabs[0])
        if tab.transcript_frame is not None:
            try:
                tab.transcript_frame.destroy()
            except tk.TclError:
                pass
        self._workspace_store.remove_tab(tab_id)
        if not was_active:
            self._refresh_tab_bar()
        self._persist_tabs()
        return True

    def _tab_by_id(self, tab_id):
        if not tab_id:
            return self._active_tab
        return next((t for t in getattr(self, "_tabs", []) if t.id == tab_id), None)

    def _persist_tabs(self):
        if not hasattr(self, "_workspace_store") or not getattr(self, "_tabs", None):
            return
        configs = []
        for tab in self._tabs:
            mode = self._mode if tab is self._active_tab else tab.mode
            configs.append(ChatTabConfig(
                id=tab.id,
                workspace_id=tab.workspace_id,
                folder=str(tab.folder),
                title=tab.title,
                mode=mode,
                provider=tab.provider,
                model=tab.model,
            ))
        active = self._active_tab
        self._workspace_store.replace_tabs(
            configs, active_tab_id=active.id if active else ""
        )

    # -- tab bar / workspace UI ---------------------------------------------

    def _chat_dropdown_label(self, tab, seen: dict) -> str:
        marker = "● " if tab.busy else ""
        queued = f" ({len(tab.queued_messages)} queued)" if tab.queued_messages else ""
        base = f"{marker}{tab.display_title} [{tab.mode}]{queued}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        return base if count == 1 else f"{base} #{count}"

    def _refresh_tab_bar(self):
        """Refresh the Chats dropdown (values, selection, close-button state)."""
        combo = getattr(self, "chats_combo", None)
        if combo is None:
            return
        try:
            if not combo.winfo_exists():
                return
        except tk.TclError:
            return
        seen: dict[str, int] = {}
        labels = [self._chat_dropdown_label(tab, seen) for tab in self._tabs]
        self._chat_dropdown_labels = labels
        combo["values"] = labels
        if self._active_tab in self._tabs:
            self.chats_var.set(labels[self._tabs.index(self._active_tab)])
        close_btn = getattr(self, "close_tab_btn", None)
        if close_btn is not None:
            try:
                close_btn.config(state="normal" if len(self._tabs) > 1 else "disabled")
            except tk.TclError:
                pass

    def _on_chats_combo(self, _event=None):
        try:
            index = self.chats_combo.current()
        except tk.TclError:
            return
        if 0 <= index < len(getattr(self, "_tabs", [])):
            self._activate_tab(self._tabs[index])

    def _on_close_active_tab_clicked(self):
        if self._active_tab is not None:
            self._close_tab(self._active_tab.id)

    def _refresh_workspace_ui(self):
        """Show the active workspace name on the hamburger button."""
        btn = getattr(self, "workspace_menu_btn", None)
        if btn is None or not hasattr(self, "_workspace_store"):
            return
        active = None
        if self._active_tab is not None:
            active = self._workspace_store.get_workspace(self._active_tab.workspace_id)
        if active is None:
            active = self._workspace_store.active_workspace()
        try:
            btn.config(text=f"☰ {active.name}" if active is not None else "☰")
        except tk.TclError:
            pass

    def _on_new_tab_clicked(self):
        self._new_tab()

    def _on_workspace_menu_clicked(self):
        """Open the hamburger menu: switch workspace or add a folder."""
        btn = getattr(self, "workspace_menu_btn", None)
        menu = tk.Menu(self.root, tearoff=0)
        active_id = None
        active_tab = getattr(self, "_active_tab", None)
        if active_tab is not None:
            active_id = active_tab.workspace_id
        for ws in self._workspace_store.list_workspaces():
            # No folder-count hint: a workspace's folder list accumulates
            # every folder ever opened in it, so the count is meaningless
            # clutter (open chats are shown in the Chats dropdown instead).
            marker = "✓ " if ws.id == active_id else "  "
            menu.add_command(
                label=f"{marker}{ws.name}",
                command=lambda ws_id=ws.id: self._select_workspace(ws_id),
            )
        menu.add_separator()
        menu.add_command(
            label="Add folder to this workspace…",
            command=self._add_folder_to_workspace_clicked,
        )
        if btn is not None:
            try:
                x = btn.winfo_rootx()
                y = btn.winfo_rooty() + btn.winfo_height()
                menu.tk_popup(x, y)
                return
            except tk.TclError:
                pass
        menu.post(0, 0)

    def _select_workspace(self, workspace_id: str):
        workspace = self._workspace_store.get_workspace(workspace_id)
        if workspace is None:
            return
        self._workspace_store.set_active_workspace(workspace.id)
        tab = next(
            (t for t in self._tabs if t.workspace_id == workspace.id), None
        )
        if tab is None:
            if workspace.folders:
                folder = workspace.folders[0]
            elif self._active_tab is not None:
                folder = self._active_tab.folder
            else:
                from modules.engine import agent_runtime as engine

                folder = engine.ROOT
            self._new_tab(folder=folder, workspace_id=workspace.id)
        else:
            self._activate_tab(tab)
        self._refresh_workspace_ui()
        self._append_output(f"\n[ShAI] Workspace: {workspace.name}\n", "system")

    def _add_folder_to_workspace_clicked(self):
        if is_popups_disabled():
            return
        from tkinter import filedialog

        from modules.engine import agent_runtime as engine

        chosen = filedialog.askdirectory(
            initialdir=str(engine.ROOT), title="Add Folder to Workspace"
        )
        if not chosen:
            return
        tab = self._active_tab
        ws_id = tab.workspace_id if tab else self._workspace_store.ensure_default_workspace().id
        self._workspace_store.add_folder(ws_id, chosen)
        self._new_tab(folder=chosen, workspace_id=ws_id)
