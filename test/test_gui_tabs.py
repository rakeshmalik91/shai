"""Tests for tabbed multi-chat GUI support and ~/.shai workspace state.

Covers: default workspace seeding at startup, multiple parallel chat tabs
bound to different folders, background transcript routing, tab/workspace
persistence across restarts, and closing tabs.
"""

import json
import os
import pathlib
import queue
import sys
import tempfile
import threading
import time
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.ui import gui  # noqa: E402
from modules.ui.popups import NO_POPUPS_ENV_VAR  # noqa: E402


class GuiTabTests(unittest.TestCase):
    def setUp(self):
        try:
            self.tk_root = tk.Tk()
            self.tk_root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display not available: {exc}")
        self._popups_patch = patch.dict(os.environ)
        self._popups_patch.start()
        os.environ.pop(NO_POPUPS_ENV_VAR, None)
        # ignore_cleanup_errors: on Windows a just-closed log/history file in
        # the temp project can briefly be locked by AV/indexer scans.
        self.temp_dir = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp_dir.cleanup)
        self.project = pathlib.Path(self.temp_dir.name) / "proj-a"
        self.project.mkdir()
        self.other = pathlib.Path(self.temp_dir.name) / "proj-b"
        self.other.mkdir()
        self.orig_root = gui.engine.ROOT
        self.orig_provider = gui.engine.PROVIDER
        self.orig_model = gui.engine.MODEL
        gui.engine.set_project_root(self.project)
        self.state_patch = patch.object(
            gui, "APP_STATE_ROOT", pathlib.Path(self.temp_dir.name)
        )
        self.state_patch.start()
        self.wake_patch = patch.object(gui, "WakeWordSession")
        self.wake_patch.start()
        self.sound_patch = patch.object(gui, "play_speech_cue")
        self.sound_patch.start()
        self._apps = []

    def tearDown(self):
        for app in self._apps:
            try:
                app._exit_app()
            except Exception:
                pass
        self._apps.clear()
        self.sound_patch.stop()
        self.wake_patch.stop()
        self.state_patch.stop()
        self._popups_patch.stop()
        gui.engine.set_project_root(self.orig_root)
        gui.engine.PROVIDER = self.orig_provider
        gui.engine.MODEL = self.orig_model
        try:
            self.tk_root.destroy()
        except tk.TclError:
            pass

    def _make_app(self, root=None):
        root = root or self.tk_root
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
                patch.object(gui, "load_provider_config",
                             return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(root, enable_tray=False)
        self._apps.append(app)
        return app

    def test_startup_seeds_default_workspace_and_one_tab(self):
        app = self._make_app()
        self.assertEqual(len(app._tabs), 1)
        self.assertEqual(app._active_tab.folder, self.project.resolve())
        state_file = pathlib.Path(self.temp_dir.name) / ".shai" / "workspaces.json"
        self.assertTrue(state_file.is_file())
        data = json.loads(state_file.read_text(encoding="utf-8"))
        self.assertEqual(data["version"], 1)
        self.assertEqual(len(data["workspaces"]), 1)
        self.assertIn(str(self.project.resolve()), data["workspaces"][0]["folders"])
        self.assertEqual(len(data["tabs"]), 1)
        self.assertIn("Default", str(app.workspace_menu_btn.cget("text")))

    def test_chats_dropdown_first_and_wide_hamburger_at_right_edge(self):
        app = self._make_app()
        self.tk_root.deiconify()
        self.tk_root.update_idletasks()
        self.assertFalse(hasattr(app, "tab_strip_frame"))
        self.assertFalse(hasattr(app, "tab_bar_tabs_frame"))
        self.assertFalse(hasattr(app, "workspace_combo"))
        # Order on the row: Chats dropdown, +, hamburger at the right edge.
        self.assertIs(app.chats_combo.master, app.new_tab_btn.master)
        self.assertIs(app.workspace_menu_btn.master, app.new_tab_btn.master)
        # Same packed row (widgets are vertically centered, heights differ).
        for widget in (app.new_tab_btn, app.workspace_menu_btn):
            self.assertLess(
                abs(widget.winfo_y() - app.chats_combo.winfo_y()),
                app.chats_combo.winfo_height(),
            )
        self.assertLess(app.chats_combo.winfo_x(), app.new_tab_btn.winfo_x())
        self.assertLess(
            app.new_tab_btn.winfo_x(), app.workspace_menu_btn.winfo_x()
        )
        bar_w = app.chats_combo.master.winfo_width()
        self.assertGreaterEqual(
            app.workspace_menu_btn.winfo_x()
            + app.workspace_menu_btn.winfo_width(),
            bar_w - 20,
        )
        # The dropdown gets the expandable space: far wider than "+".
        self.assertGreater(
            app.chats_combo.winfo_width(), app.new_tab_btn.winfo_width() * 3
        )
        self.assertEqual(len(app.chats_combo["values"]), 1)
        self.assertEqual(str(app.new_tab_btn.cget("text")), "+")
        # Uniform button sizes across the top rows: every button/combobox
        # shares one height (modulo a couple of pixels of themed padding).
        self.tk_root.update_idletasks()
        heights = {
            "mode_combo": app.mode_combo.winfo_height(),
            "project_btn": app.project_btn.winfo_height(),
            "settings_btn": app.settings_btn.winfo_height(),
            "chats_combo": app.chats_combo.winfo_height(),
            "new_tab_btn": app.new_tab_btn.winfo_height(),
            "close_tab_btn": app.close_tab_btn.winfo_height(),
            "workspace_menu_btn": app.workspace_menu_btn.winfo_height(),
            "left_panel_btn": app.left_panel_btn.winfo_height(),
        }
        spread = max(heights.values()) - min(heights.values())
        self.assertLessEqual(spread, 4, heights)

    def test_hamburger_select_workspace_switches_and_creates_tab(self):
        app = self._make_app()
        first = app._active_tab
        second_ws = app._workspace_store.create_workspace("Second", [self.other])
        app._select_workspace(second_ws.id)
        self.assertNotEqual(app._active_tab.workspace_id, first.workspace_id)
        self.assertEqual(app._active_tab.folder, self.other.resolve())
        self.assertIn("Second", str(app.workspace_menu_btn.cget("text")))
        # Selecting the first workspace again reactivates its tab.
        app._select_workspace(first.workspace_id)
        self.assertIs(app._active_tab, first)

    def test_chats_dropdown_switches_tabs_and_close_button(self):
        app = self._make_app()
        first = app._active_tab
        second = app._new_tab(self.other)
        self.assertEqual(len(app.chats_combo["values"]), 2)
        self.assertEqual(str(app.close_tab_btn.cget("state")), "normal")
        # Select the first entry in the dropdown: switches back to tab A.
        app.chats_combo.current(0)
        app._on_chats_combo(None)
        self.assertIs(app._active_tab, first)
        # Close button closes the selected (active) tab.
        app._on_close_active_tab_clicked()
        self.assertEqual(app._tabs, [second])
        self.assertIs(app._active_tab, second)
        self.assertEqual(str(app.close_tab_btn.cget("state")), "disabled")

    def test_min_width_accounts_for_open_sidebar(self):
        app = self._make_app()
        self.tk_root.deiconify()
        self.tk_root.update_idletasks()

        def hide_sidebar():
            if not app._sidebar_visible:
                return
            app._toggle_left_panel()
            self.tk_root.update_idletasks()

        hide_sidebar()
        self.assertEqual(app.root.minsize()[0], 450)
        app._toggle_left_panel()
        self.tk_root.update_idletasks()
        self.assertGreaterEqual(app.root.minsize()[0], 770)
        app._toggle_left_panel()
        self.tk_root.update_idletasks()
        self.assertEqual(app.root.minsize()[0], 450)
        app._toggle_left_panel()
        self.tk_root.update_idletasks()
        self.assertGreaterEqual(app.root.minsize()[0], 770)

    def test_new_tab_adopts_folder_default_provider_model(self):
        app = self._make_app()
        routing = {
            "version": 1,
            "default": {"provider": "gemini", "model": "gemini-folder-b"},
        }
        (self.other / ".shai").mkdir(parents=True, exist_ok=True)
        (self.other / ".shai" / "model_routing.json").write_text(
            json.dumps(routing), encoding="utf-8"
        )
        tab_b = app._new_tab(self.other)
        self.assertEqual(tab_b.provider, "gemini")
        self.assertEqual(tab_b.model, "gemini-folder-b")
        # The first tab keeps the startup selection.
        first = app._tabs[0]
        self.assertEqual((first.provider, first.model), ("openai", "gpt-4o"))

    def test_apply_provider_model_while_engine_locked_skips_project_save(self):
        app = self._make_app()
        app._engine_lock.acquire()
        try:
            with patch.object(gui, "save_provider_config") as save_mock:
                app._apply_provider_model("gemini", "gemini-x")
            save_mock.assert_not_called()
            self.assertEqual(app._active_tab.provider, "gemini")
            self.assertEqual(app._active_tab.model, "gemini-x")
        finally:
            app._engine_lock.release()

    def test_new_tab_on_other_folder_switches_and_persists(self):
        app = self._make_app()
        first = app._active_tab
        second = app._new_tab(self.other)
        self.assertIs(app._active_tab, second)
        self.assertEqual(second.folder, self.other.resolve())
        self.assertEqual(len(app._tabs), 2)
        workspace = app._workspace_store.get_workspace(second.workspace_id)
        self.assertIn(str(self.other.resolve()), workspace.folders)
        self.assertIn(str(self.project.resolve()), workspace.folders)
        # Original tab is untouched and reachable again.
        app._activate_tab(first)
        self.assertIs(app._active_tab, first)
        self.assertEqual(first.folder, self.project.resolve())

    def test_background_output_routes_to_owning_tab_transcript(self):
        app = self._make_app()
        first = app._active_tab
        second = app._new_tab(self.other)
        app._activate_tab(first)
        app._append_to_tab(second, "\nbackground-marker-xyz\n", "assistant")
        self.assertIn(
            "background-marker-xyz",
            second.transcript.get("1.0", "end-1c"),
        )
        self.assertNotIn(
            "background-marker-xyz",
            first.transcript.get("1.0", "end-1c"),
        )

    def test_tabs_restored_on_restart_from_user_home_state(self):
        app = self._make_app()
        app._new_tab(self.other)
        app._save_current_gui_state()
        app._exit_app()
        self._apps.remove(app)

        root2 = tk.Tk()
        root2.withdraw()

        def _destroy_root2():
            try:
                root2.destroy()
            except tk.TclError:
                pass

        self.addCleanup(_destroy_root2)
        gui.engine.set_project_root(self.project)
        app2 = self._make_app(root2)
        self.assertEqual(len(app2._tabs), 2)
        folders = {tab.folder for tab in app2._tabs}
        self.assertEqual(
            folders, {self.project.resolve(), self.other.resolve()}
        )

    def test_close_tab_activates_neighbor_and_last_tab_refuses(self):
        app = self._make_app()
        first = app._active_tab
        second = app._new_tab(self.other)
        self.assertTrue(app._close_tab(second.id))
        self.assertIs(app._active_tab, first)
        self.assertEqual(len(app._tabs), 1)
        self.assertFalse(app._close_tab(first.id))
        self.assertEqual(len(app._tabs), 1)

    def test_slash_newtab_and_tabs_listing(self):
        app = self._make_app()
        app._submit_text("/newtab")
        self.assertEqual(len(app._tabs), 2)
        app._submit_text("/tabs")
        text = app.transcript.get("1.0", "end-1c")
        self.assertIn("Open chat tabs:", text)

    def test_single_new_chat_button_replaces_tab_and_folder_buttons(self):
        app = self._make_app()
        self.assertFalse(hasattr(app, "add_folder_btn"))
        self.assertEqual(str(app.new_tab_btn.cget("text")), "+")
        # Right-click path (folder picker) still opens a tab in the chosen folder.
        with patch("tkinter.filedialog.askdirectory", return_value=str(self.other)):
            app._add_folder_to_workspace_clicked()
        self.assertEqual(app._active_tab.folder, self.other.resolve())
        self.assertEqual(len(app._tabs), 2)

    def test_files_sidebar_refreshes_when_tab_switches(self):
        (self.project / "a-marker.txt").write_text("a", encoding="utf-8")
        (self.other / "b-marker.txt").write_text("b", encoding="utf-8")
        app = self._make_app()
        self.tk_root.deiconify()
        self.tk_root.update_idletasks()
        # Sidebar is restored visible in worktree mode by default; close it,
        # then open it in files mode.
        app._sidebar_visible = False
        app._sidebar_mode = "files"
        app._toggle_left_panel()
        self.tk_root.update_idletasks()
        explorer = app._file_explorer
        self.assertTrue(
            any(p.endswith("a-marker.txt") for p in explorer._tree_items.values())
        )
        tab_b = app._new_tab(self.other)
        self.assertTrue(
            any(p.endswith("b-marker.txt") for p in explorer._tree_items.values())
        )
        self.assertEqual(
            explorer.path_label.cget("text"), str(self.other.resolve())
        )
        app._activate_tab(app._tabs[0])
        self.assertTrue(
            any(p.endswith("a-marker.txt") for p in explorer._tree_items.values())
        )
        self.assertIs(app._active_tab.folder, app._tabs[0].folder)
        self.assertEqual(tab_b.folder, self.other.resolve())

    def test_worktree_sidebar_refreshes_when_tab_switches(self):
        from unittest.mock import Mock

        app = self._make_app()
        self.tk_root.deiconify()
        self.tk_root.update_idletasks()
        # Startup restores the sidebar (worktree by default); only toggle
        # it on when it is not already showing.
        if getattr(app, "_worktree_sidebar", None) is None:
            app._toggle_left_panel()
            self.tk_root.update_idletasks()
        panel = app._worktree_sidebar
        self.assertIsNotNone(panel)
        panel.refresh = Mock()
        app._new_tab(self.other)
        panel.refresh.assert_called_once()

    def test_overflow_retry_compacts_and_retries(self):
        app = self._make_app()
        tab = app._active_tab
        tab.history.append({"role": "user", "content": "x" * 5000})
        overflow = gui.engine.APIRequestError(
            "API error 400: the prompt is longer than the context length "
            "currently available to the model",
            status_code=400,
        )
        calls = []

        def flaky(history):
            calls.append(len(history))
            if len(calls) == 1:
                raise overflow
            return {"ok": True}

        result = app._call_with_overflow_retry(tab, flaky)
        self.assertEqual(result, {"ok": True})
        self.assertEqual(len(calls), 2)
        queued = [item for item in app._event_queue.queue if item[0] == "output"]
        self.assertTrue(any("compacted history and retrying" in str(i[1]) for i in queued))

    def test_queue_text_stream_tags_worker_tab_events(self):
        q = queue.Queue()
        stream = gui.QueueTextStream(q, tag="system")
        gui.set_worker_tab_id("tab-xyz")
        try:
            stream.write("from worker\n")
        finally:
            gui.set_worker_tab_id(None)
        item = q.get_nowait()
        self.assertEqual(item, ("output", "from worker\n", "system", "tab-xyz"))
        stream.write("from main\n")
        self.assertEqual(q.get_nowait(), ("output", "from main\n", "system"))

    def test_parallel_trigger_second_tab_busy_while_first_runs(self):
        app = self._make_app()
        tab_a = app._active_tab
        tab_b = app._new_tab(self.other)
        app._activate_tab(tab_a)

        release = threading.Event()
        started = []

        def fake_ask(history, text):
            started.append(text)
            release.wait(timeout=15)
            history.append({"role": "assistant", "content": f"reply:{text}"})

        with patch.object(gui.engine, "ask_model", side_effect=fake_ask):
            app._submit_text("first")
            deadline = time.time() + 10
            while not started and time.time() < deadline:
                time.sleep(0.02)
            self.assertEqual(started, ["first"])
            self.assertTrue(tab_a.busy)

            # Trigger tab B while A is still running: B becomes busy
            # immediately (parallel trigger), its engine turn waits for
            # the serialized engine slot.
            app._activate_tab(tab_b)
            app._submit_text("second")
            self.assertTrue(tab_b.busy)
            time.sleep(0.3)
            self.assertEqual(started, ["first"])

            release.set()
            deadline = time.time() + 10
            while time.time() < deadline:
                app._poll_events()
                if not tab_a.busy and not tab_b.busy:
                    break
                time.sleep(0.02)
            app._poll_events()

        self.assertEqual(started, ["first", "second"])
        self.assertFalse(tab_a.busy)
        self.assertFalse(tab_b.busy)
        a_contents = [m.get("content") for m in tab_a.history if isinstance(m, dict)]
        b_contents = [m.get("content") for m in tab_b.history if isinstance(m, dict)]
        self.assertIn("reply:first", a_contents)
        self.assertIn("reply:second", b_contents)
        self.assertNotIn("reply:second", a_contents)
        self.assertNotIn("reply:first", b_contents)


if __name__ == "__main__":
    unittest.main()
