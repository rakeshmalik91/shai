"""User-home workspace and open-tab configuration for Shai.

Workspaces group one or more project folders. Open GUI chats ("tabs") each
belong to a workspace and are bound to one of its folders (the folder is the
tab's engine project root). Both are persisted in a single user-level file,
``<user-home>/.shai/workspaces.json`` (override the home base with the
``SHAI_HOME`` environment variable, mainly for tests), so tabs and
workspaces survive restarts independently of any single project repository.

Per-project conversation history stays where it has always lived, in
``<folder>/.shai/history.json``; this module only stores *configuration*
(which workspaces exist, which folders they contain, which tabs are open),
never chat transcripts.
"""

from __future__ import annotations

import json
import os
import pathlib
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field

STATE_FILENAME = "workspaces.json"
HOME_ENV_VAR = "SHAI_HOME"


def user_shai_dir(home: pathlib.Path | str | None = None) -> pathlib.Path:
    """Return ``<user-home>/.shai`` (or ``$SHAI_HOME/.shai`` when overridden)."""
    if home is not None:
        return pathlib.Path(home).expanduser() / ".shai"
    override = os.environ.get(HOME_ENV_VAR, "").strip()
    if override:
        return pathlib.Path(override).expanduser() / ".shai"
    return pathlib.Path.home() / ".shai"


def _new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def _clean_folders(folders) -> list[str]:
    """Resolve, de-duplicate and drop empty folder entries."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for folder in folders or []:
        if not isinstance(folder, (str, os.PathLike)):
            continue
        text = str(folder).strip()
        if not text:
            continue
        resolved = str(pathlib.Path(text).expanduser())
        try:
            resolved = str(pathlib.Path(resolved).resolve())
        except OSError:
            pass
        key = resolved.casefold() if os.name == "nt" else resolved
        if key in seen:
            continue
        seen.add(key)
        cleaned.append(resolved)
    return cleaned


@dataclass
class Workspace:
    """A named group of project folders."""

    id: str
    name: str
    folders: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "folders": list(self.folders)}

    @classmethod
    def from_dict(cls, data) -> "Workspace | None":
        if not isinstance(data, dict):
            return None
        ws_id = str(data.get("id") or "").strip()
        name = str(data.get("name") or "").strip()
        if not ws_id or not name:
            return None
        return cls(id=ws_id, name=name, folders=_clean_folders(data.get("folders")))


@dataclass
class ChatTabConfig:
    """Persistent description of one open chat tab (no transcript data)."""

    id: str
    workspace_id: str
    folder: str
    title: str = ""
    mode: str = "agent"
    provider: str = ""
    model: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "workspace_id": self.workspace_id,
            "folder": self.folder,
            "title": self.title,
            "mode": self.mode,
            "provider": self.provider,
            "model": self.model,
        }

    @classmethod
    def from_dict(cls, data) -> "ChatTabConfig | None":
        if not isinstance(data, dict):
            return None
        tab_id = str(data.get("id") or "").strip()
        workspace_id = str(data.get("workspace_id") or "").strip()
        folder = str(data.get("folder") or "").strip()
        if not tab_id or not workspace_id or not folder:
            return None
        mode = str(data.get("mode") or "agent").strip()
        if mode not in ("agent", "ask", "read-only"):
            mode = "agent"
        return cls(
            id=tab_id,
            workspace_id=workspace_id,
            folder=str(pathlib.Path(folder).expanduser()),
            title=str(data.get("title") or "").strip(),
            mode=mode,
            provider=str(data.get("provider") or "").strip(),
            model=str(data.get("model") or "").strip(),
        )


class WorkspaceStore:
    """Thread-safe CRUD over ``<home>/.shai/workspaces.json``.

    Loads lazily and persists atomically (tempfile + ``os.replace``) after
    every mutation, mirroring :class:`modules.conversation_history`.
    Corrupt or missing files degrade to an empty state instead of raising.
    """

    def __init__(self, home: pathlib.Path | str | None = None):
        self._dir = user_shai_dir(home)
        self.path = self._dir / STATE_FILENAME
        self._lock = threading.RLock()
        self._workspaces: list[Workspace] = []
        self._tabs: list[ChatTabConfig] = []
        self._active_workspace_id = ""
        self._active_tab_id = ""
        self._loaded = False

    # -- persistence -----------------------------------------------------

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            return
        if not isinstance(data, dict):
            return
        workspaces = []
        seen_ids: set[str] = set()
        for item in data.get("workspaces") or []:
            workspace = Workspace.from_dict(item)
            if workspace is None or workspace.id in seen_ids:
                continue
            seen_ids.add(workspace.id)
            workspaces.append(workspace)
        self._workspaces = workspaces
        workspace_ids = {ws.id for ws in workspaces}
        tabs = []
        seen_tabs: set[str] = set()
        for item in data.get("tabs") or []:
            tab = ChatTabConfig.from_dict(item)
            if tab is None or tab.id in seen_tabs or tab.workspace_id not in workspace_ids:
                continue
            seen_tabs.add(tab.id)
            tabs.append(tab)
        self._tabs = tabs
        active_workspace = str(data.get("active_workspace_id") or "")
        self._active_workspace_id = (
            active_workspace if active_workspace in workspace_ids
            else (workspaces[0].id if workspaces else "")
        )
        active_tab = str(data.get("active_tab_id") or "")
        self._active_tab_id = (
            active_tab if any(t.id == active_tab for t in tabs)
            else (tabs[0].id if tabs else "")
        )

    def _save_locked(self) -> None:
        payload = {
            "version": 1,
            "created_at": int(time.time()),
            "active_workspace_id": self._active_workspace_id,
            "active_tab_id": self._active_tab_id,
            "workspaces": [ws.to_dict() for ws in self._workspaces],
            "tabs": [tab.to_dict() for tab in self._tabs],
        }
        self._dir.mkdir(parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(
            prefix=".workspaces-", suffix=".tmp", dir=str(self._dir)
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, str(self.path))
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def save(self) -> pathlib.Path:
        with self._lock:
            self._ensure_loaded()
            self._save_locked()
            return self.path

    # -- workspaces ------------------------------------------------------

    def list_workspaces(self) -> list[Workspace]:
        with self._lock:
            self._ensure_loaded()
            return [Workspace(ws.id, ws.name, list(ws.folders)) for ws in self._workspaces]

    def get_workspace(self, workspace_id: str) -> Workspace | None:
        with self._lock:
            self._ensure_loaded()
            for ws in self._workspaces:
                if ws.id == workspace_id:
                    return Workspace(ws.id, ws.name, list(ws.folders))
            return None

    def active_workspace(self) -> Workspace | None:
        with self._lock:
            self._ensure_loaded()
            return self.get_workspace(self._active_workspace_id)

    def create_workspace(self, name: str, folders=()) -> Workspace:
        cleaned_name = str(name or "").strip() or "Workspace"
        with self._lock:
            self._ensure_loaded()
            workspace = Workspace(
                id=_new_id("ws"), name=cleaned_name, folders=_clean_folders(folders)
            )
            self._workspaces.append(workspace)
            self._active_workspace_id = workspace.id
            self._save_locked()
            return Workspace(workspace.id, workspace.name, list(workspace.folders))

    def ensure_default_workspace(self, folders=()) -> Workspace:
        """Return the active workspace, creating a 'Default' one if none exists."""
        with self._lock:
            self._ensure_loaded()
            active = self.get_workspace(self._active_workspace_id) if self._active_workspace_id else None
            if active is not None:
                if folders:
                    changed = False
                    for folder in _clean_folders(folders):
                        if folder not in active.folders:
                            active_folders = [*active.folders, folder]
                            self._set_folders_locked(active.id, active_folders)
                            changed = True
                    if changed:
                        active = self.get_workspace(active.id)
                return active
            return self.create_workspace("Default", folders)

    def _set_folders_locked(self, workspace_id: str, folders) -> bool:
        for ws in self._workspaces:
            if ws.id == workspace_id:
                ws.folders = _clean_folders(folders)
                return True
        return False

    def rename_workspace(self, workspace_id: str, name: str) -> bool:
        cleaned = str(name or "").strip()
        if not cleaned:
            return False
        with self._lock:
            self._ensure_loaded()
            for ws in self._workspaces:
                if ws.id == workspace_id:
                    ws.name = cleaned
                    self._save_locked()
                    return True
            return False

    def delete_workspace(self, workspace_id: str) -> bool:
        """Delete a workspace and its tabs; keep at least the record consistent."""
        with self._lock:
            self._ensure_loaded()
            before = len(self._workspaces)
            self._workspaces = [ws for ws in self._workspaces if ws.id != workspace_id]
            if len(self._workspaces) == before:
                return False
            self._tabs = [t for t in self._tabs if t.workspace_id != workspace_id]
            if self._active_workspace_id == workspace_id:
                self._active_workspace_id = self._workspaces[0].id if self._workspaces else ""
            if not any(t.id == self._active_tab_id for t in self._tabs):
                self._active_tab_id = self._tabs[0].id if self._tabs else ""
            self._save_locked()
            return True

    def set_active_workspace(self, workspace_id: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            if any(ws.id == workspace_id for ws in self._workspaces):
                self._active_workspace_id = workspace_id
                self._save_locked()
                return True
            return False

    def add_folder(self, workspace_id: str, folder) -> bool:
        with self._lock:
            self._ensure_loaded()
            for ws in self._workspaces:
                if ws.id == workspace_id:
                    updated = _clean_folders([*ws.folders, folder])
                    if updated == ws.folders:
                        return False
                    ws.folders = updated
                    self._save_locked()
                    return True
            return False

    def remove_folder(self, workspace_id: str, folder) -> bool:
        target = _clean_folders([folder])
        if not target:
            return False
        with self._lock:
            self._ensure_loaded()
            for ws in self._workspaces:
                if ws.id == workspace_id:
                    updated = [f for f in ws.folders if f != target[0]]
                    if updated == ws.folders:
                        return False
                    ws.folders = updated
                    self._save_locked()
                    return True
            return False

    # -- tabs ------------------------------------------------------------

    def list_tabs(self) -> list[ChatTabConfig]:
        with self._lock:
            self._ensure_loaded()
            return [
                ChatTabConfig(t.id, t.workspace_id, t.folder, t.title, t.mode, t.provider, t.model)
                for t in self._tabs
            ]

    def tabs_for_workspace(self, workspace_id: str) -> list[ChatTabConfig]:
        return [t for t in self.list_tabs() if t.workspace_id == workspace_id]

    def get_tab(self, tab_id: str) -> ChatTabConfig | None:
        with self._lock:
            self._ensure_loaded()
            for tab in self._tabs:
                if tab.id == tab_id:
                    return ChatTabConfig(
                        tab.id, tab.workspace_id, tab.folder,
                        tab.title, tab.mode, tab.provider, tab.model,
                    )
            return None

    def active_tab(self) -> ChatTabConfig | None:
        with self._lock:
            self._ensure_loaded()
            return self.get_tab(self._active_tab_id) if self._active_tab_id else None

    def upsert_tab(self, tab: ChatTabConfig, *, activate: bool = False) -> ChatTabConfig:
        with self._lock:
            self._ensure_loaded()
            stored = ChatTabConfig(
                tab.id or _new_id("tab"),
                tab.workspace_id,
                str(pathlib.Path(tab.folder).expanduser()),
                tab.title,
                tab.mode if tab.mode in ("agent", "ask", "read-only") else "agent",
                tab.provider,
                tab.model,
            )
            for index, existing in enumerate(self._tabs):
                if existing.id == stored.id:
                    self._tabs[index] = stored
                    break
            else:
                self._tabs.append(stored)
            if activate:
                self._active_tab_id = stored.id
                self._active_workspace_id = stored.workspace_id
            self._save_locked()
            return ChatTabConfig(
                stored.id, stored.workspace_id, stored.folder,
                stored.title, stored.mode, stored.provider, stored.model,
            )

    def remove_tab(self, tab_id: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            before = len(self._tabs)
            self._tabs = [t for t in self._tabs if t.id != tab_id]
            if len(self._tabs) == before:
                return False
            if self._active_tab_id == tab_id:
                remaining = self.list_tabs()
                self._active_tab_id = remaining[0].id if remaining else ""
                if self._active_tab_id:
                    chosen = self.get_tab(self._active_tab_id)
                    if chosen is not None:
                        self._active_workspace_id = chosen.workspace_id
            self._save_locked()
            return True

    def set_active_tab(self, tab_id: str) -> bool:
        with self._lock:
            self._ensure_loaded()
            tab = self.get_tab(tab_id)
            if tab is None:
                return False
            self._active_tab_id = tab.id
            self._active_workspace_id = tab.workspace_id
            self._save_locked()
            return True

    def replace_tabs(self, tabs, active_tab_id: str = "") -> None:
        """Replace the whole open-tab list (used by the GUI on every change)."""
        with self._lock:
            self._ensure_loaded()
            cleaned: list[ChatTabConfig] = []
            seen: set[str] = set()
            workspace_ids = {ws.id for ws in self._workspaces}
            for item in tabs:
                tab = item if isinstance(item, ChatTabConfig) else ChatTabConfig.from_dict(item)
                if tab is None or tab.id in seen or tab.workspace_id not in workspace_ids:
                    continue
                seen.add(tab.id)
                cleaned.append(tab)
            self._tabs = cleaned
            if any(t.id == active_tab_id for t in cleaned):
                self._active_tab_id = active_tab_id
                chosen = next(t for t in cleaned if t.id == active_tab_id)
                self._active_workspace_id = chosen.workspace_id
            elif cleaned:
                self._active_tab_id = cleaned[0].id
            else:
                self._active_tab_id = ""
            self._save_locked()
