"""Tests for the user-home workspace/tab store (``~/.shai/workspaces.json``)."""

import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.workspaces import (  # noqa: E402
    ChatTabConfig,
    WorkspaceStore,
    user_shai_dir,
)


class WorkspaceStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name)

    def test_user_shai_dir_defaults_and_env_override(self):
        self.assertEqual(user_shai_dir(self.home), self.home / ".shai")
        with mock.patch.dict(os.environ, {"SHAI_HOME": str(self.home)}):
            self.assertEqual(user_shai_dir(), self.home / ".shai")

    def test_create_workspace_with_multiple_folders_and_persistence(self):
        store = WorkspaceStore(self.home)
        folder_a = self.home / "a"
        folder_b = self.home / "b"
        folder_a.mkdir()
        folder_b.mkdir()
        ws = store.create_workspace("Mine", [folder_a, folder_b, folder_a])
        self.assertEqual(len(ws.folders), 2)  # de-duplicated

        reloaded = WorkspaceStore(self.home)
        loaded = reloaded.list_workspaces()
        self.assertEqual(len(loaded), 1)
        self.assertEqual(loaded[0].name, "Mine")
        self.assertEqual(len(loaded[0].folders), 2)
        self.assertTrue((self.home / ".shai" / "workspaces.json").is_file())

    def test_ensure_default_workspace_is_idempotent(self):
        store = WorkspaceStore(self.home)
        first = store.ensure_default_workspace([self.home])
        second = store.ensure_default_workspace([self.home])
        self.assertEqual(first.id, second.id)
        self.assertEqual(first.name, "Default")
        self.assertEqual(len(store.list_workspaces()), 1)

    def test_add_and_remove_folder(self):
        store = WorkspaceStore(self.home)
        ws = store.create_workspace("W", [self.home])
        other = self.home / "other"
        other.mkdir()
        self.assertTrue(store.add_folder(ws.id, other))
        self.assertFalse(store.add_folder(ws.id, other))  # already present
        self.assertEqual(len(store.get_workspace(ws.id).folders), 2)
        self.assertTrue(store.remove_folder(ws.id, other))
        self.assertEqual(len(store.get_workspace(ws.id).folders), 1)

    def test_rename_and_delete_workspace_removes_its_tabs(self):
        store = WorkspaceStore(self.home)
        ws = store.create_workspace("Old")
        self.assertTrue(store.rename_workspace(ws.id, "New"))
        self.assertEqual(store.get_workspace(ws.id).name, "New")
        store.upsert_tab(ChatTabConfig("tab-1", ws.id, str(self.home)), activate=True)
        self.assertTrue(store.delete_workspace(ws.id))
        self.assertEqual(store.list_workspaces(), [])
        self.assertEqual(store.list_tabs(), [])

    def test_tabs_round_trip_and_active_selection(self):
        store = WorkspaceStore(self.home)
        ws = store.create_workspace("W", [self.home])
        tab = store.upsert_tab(
            ChatTabConfig("tab-1", ws.id, str(self.home), title="Chat",
                          mode="ask", provider="ollama", model="m1"),
            activate=True,
        )
        self.assertEqual(tab.id, "tab-1")
        reloaded = WorkspaceStore(self.home)
        active = reloaded.active_tab()
        self.assertIsNotNone(active)
        self.assertEqual(active.id, "tab-1")
        self.assertEqual(active.mode, "ask")
        self.assertEqual(active.provider, "ollama")
        self.assertTrue(reloaded.set_active_workspace(ws.id))

    def test_invalid_mode_is_coerced_to_agent(self):
        tab = ChatTabConfig.from_dict(
            {"id": "t", "workspace_id": "w", "folder": "/tmp", "mode": "bogus"}
        )
        self.assertEqual(tab.mode, "agent")

    def test_corrupt_state_file_degrades_to_empty(self):
        store = WorkspaceStore(self.home)
        store.create_workspace("W")
        store.path.write_text("{not json", encoding="utf-8")
        reloaded = WorkspaceStore(self.home)
        self.assertEqual(reloaded.list_workspaces(), [])
        # And it can recover by saving a fresh default workspace.
        ws = reloaded.ensure_default_workspace([self.home])
        self.assertEqual(ws.name, "Default")
        data = json.loads(store.path.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertIn("workspaces", data)
        self.assertIn("tabs", data)

    def test_replace_tabs_filters_unknown_workspaces(self):
        store = WorkspaceStore(self.home)
        ws = store.create_workspace("W")
        store.replace_tabs([
            ChatTabConfig("tab-1", ws.id, str(self.home)),
            ChatTabConfig("tab-2", "missing-ws", str(self.home)),
        ], active_tab_id="tab-1")
        self.assertEqual([t.id for t in store.list_tabs()], ["tab-1"])
        self.assertEqual(store.active_tab().id, "tab-1")


if __name__ == "__main__":
    unittest.main()
