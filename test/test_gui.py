"""Unit tests for the Shai Tkinter GUI and .pyw launcher."""
import sys
from unittest.mock import MagicMock  # noqa: F401  (used by tests on every platform)

if sys.platform == "win32":
    # Mock termios and tty for Windows compatibility (used by
    # conversation_history and process_control). Only needed on Windows;
    # on POSIX the real modules must stay importable.
    sys.modules.setdefault("termios", MagicMock())
    sys.modules.setdefault("tty", MagicMock())

import os
import pathlib as _pathlib

# modules.ui.gui resolves pathlib.Path.home() at import time. Point it at the
# real home directory (portable: USERPROFILE on Windows, HOME elsewhere)
# without hard-coding any developer's machine or clobbering an explicit value.
os.environ.setdefault("USERPROFILE", str(_pathlib.Path.home()))
os.environ.setdefault("HOME", str(_pathlib.Path.home()))
import pathlib
import queue
import re
import tempfile
import tkinter as tk
import unittest
from unittest.mock import patch

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.ui import gui
from modules.ui.popups import NO_POPUPS_ENV_VAR


class GuiHelpersTests(unittest.TestCase):
    def setUp(self):
        # These tests exercise real dialogs, so opt back in even when the
        # runner was invoked with --no-popups (SHAI_NO_POPUPS=1).
        self._popups_env_patch = patch.dict(os.environ)
        self._popups_env_patch.start()
        os.environ.pop(NO_POPUPS_ENV_VAR, None)

    def tearDown(self):
        self._popups_env_patch.stop()

    def test_strip_ansi_removes_escape_sequences(self):
        colored = "\033[1;32m[ShAI]\033[0m Hello \033[31mworld\033[0m"
        self.assertEqual(gui.strip_ansi(colored), "[ShAI] Hello world")

    def test_format_tool_label_for_ui_formats_json_params(self):
        self.assertEqual(gui.format_tool_label_for_ui("git_status ({})"), "git_status")
        self.assertEqual(
            gui.format_tool_label_for_ui('read_file ({"limit":200,"offset":0,"path":"a.py"})'),
            "read_file (path=a.py, offset=0, limit=200)",
        )
        self.assertEqual(gui.format_tool_label_for_ui("read_file (2 calls)"), "read_file (2 calls)")

    def test_queue_text_stream_captures_and_reports_non_tty(self):
        q = queue.Queue()
        stream = gui.QueueTextStream(q, tag="system")
        self.assertFalse(stream.isatty())
        self.assertTrue(stream.supports_ansi_colors)
        written = stream.write("\033[34mhello\033[0m\n")
        stream.flush()
        self.assertGreater(written, 0)
        kind, payload, tag = q.get_nowait()
        self.assertEqual((kind, payload, tag), ("output", "\033[34mhello\033[0m\n", "system"))

    def test_parse_ansi_segments_extracts_posix_colors_and_bold(self):
        segments, state = gui.parse_ansi_segments("\033[1;32mOK\033[0m plain \033[2;37mdim\033[0m")
        self.assertEqual(segments[0], ("OK", {"fg": 32, "bg": None, "bold": True, "dim": False, "underline": False}))
        self.assertEqual(segments[1], (" plain ", {"fg": None, "bg": None, "bold": False, "dim": False, "underline": False}))
        self.assertEqual(segments[2], ("dim", {"fg": 37, "bg": None, "bold": False, "dim": True, "underline": False}))
        self.assertFalse(any(state.values()))

    def test_split_markdown_code_blocks(self):
        text = "Intro\n```python\na = 1\nb = 2\n```\nOutro"
        parts = gui.split_markdown_code_blocks(text)
        self.assertEqual(parts, [
            ("text", "Intro\n"),
            ("code", "python", ["a = 1", "b = 2"]),
            ("text", "\nOutro"),
        ])

        diff_text = (
            "diff --git a/x.py b/x.py\n--- a/x.py\n+++ b/x.py\n@@ -1 +1 @@\n"
            '-s = "```python\\na\\n```"\n+s = "```python\\nb\\n```"\n'
        )
        diff_parts = gui.split_markdown_code_blocks(diff_text)
        self.assertEqual(len(diff_parts), 1)
        self.assertEqual(diff_parts[0][0], "code")
        self.assertEqual(diff_parts[0][1], "diff")
        self.assertEqual(len(diff_parts[0][2]), 6)

    def test_parse_markdown_inline_formats_bold_italic_code_and_links(self):
        spans = gui.parse_markdown_inline("Use **bold**, **`boldcode`**, *italic*, `code`, and [docs](https://example.com).")
        self.assertIn(("bold", ("md_bold",)), spans)
        self.assertIn(("boldcode", ("md_bold", "md_code")), spans)
        self.assertIn(("italic", ("md_italic",)), spans)
        self.assertIn(("code", ("md_code",)), spans)
        self.assertIn(("docs", ("md_link",)), spans)
        # Intraword underscores (e.g. env var names) must not become italics
        env_spans = gui.parse_markdown_inline("Active: OPENROUTER_API_KEY, GEMINI_API_KEY")
        self.assertEqual(env_spans, [("Active: OPENROUTER_API_KEY, GEMINI_API_KEY", ())])

    def test_split_markdown_tables_extracts_headers_and_rows(self):
        md = (
            "Summary:\n"
            "| Area | Details |\n"
            "|------|---------|\n"
            "| Models | Kilo, Ollama |\n"
            "| GUI | Tkinter |\n"
            "Done.\n"
        )
        parts = gui.split_markdown_tables(md)
        self.assertEqual(parts[0], ("text", "Summary:\n"))
        self.assertEqual(parts[1], ("table", ["Area", "Details"], [["Models", "Kilo, Ollama"], ["GUI", "Tkinter"]]))
        self.assertEqual(parts[2], ("text", "Done.\n"))

    def test_queue_text_stream_routes_carriage_return_spinner_to_progress(self):
        q = queue.Queue()
        stream = gui.QueueTextStream(q, tag="system")
        stream.write("\rShai is thinking | Prompt estimate: 100 tokens |")
        stream.write("\rShai is thinking | Prompt estimate: 100 tokens /")
        stream.write("\r" + (" " * 40) + "\r")
        stream.write("Hi! How can I help you today?\n")

        events = []
        while not q.empty():
            events.append(q.get_nowait())

        self.assertEqual(events, [
            ("progress", "Shai is thinking | Prompt estimate: 100 tokens |", None),
            ("progress", "Shai is thinking | Prompt estimate: 100 tokens /", None),
            ("progress", "", None),
            ("output", "Hi! How can I help you today?\n", "system"),
        ])

    def test_gui_interaction_handler_confirm_action_and_all(self):
        handler = gui.GuiInteractionHandler(lambda fn: "yes")
        with patch.object(gui, "_ChoiceDialog", create=True):
            self.assertTrue(handler.confirm_action("Proceed?"))

        fake_settings = {"all": False}
        handler_all = gui.GuiInteractionHandler(lambda fn: "all")
        with patch.object(gui.engine, "load_approval_settings", return_value=fake_settings), \
             patch.object(gui.engine, "save_approval_settings") as save_mock:
            self.assertTrue(handler_all.confirm_action("Proceed?"))
            self.assertTrue(fake_settings["all"])
            save_mock.assert_called_once_with(fake_settings)

    def test_gui_interaction_handler_os_command_permission(self):
        handler = gui.GuiInteractionHandler(lambda fn: "subcommand")
        self.assertEqual(handler.request_os_command_permission("git status", "status"), "subcommand")

        handler_deny = gui.GuiInteractionHandler(lambda fn: None)
        self.assertEqual(handler_deny.request_os_command_permission("git status", "status"), "deny")

    def test_gui_launchers_compile(self):
        for filename in ("gui.py", "gui.pyw"):
            launcher = ROOT / filename
            self.assertTrue(launcher.is_file(), f"Missing {filename}")
            source = launcher.read_text(encoding="utf-8")
            compile(source, str(launcher), "exec")

    def test_token_store_save_and_load_into_env(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = pathlib.Path(tmp) / "tokens.json"
            gui.save_token_store({
                "KILO_API_KEY": "  kilo-secret  ",
                "OPENAI_API_KEY": "",
            }, path=store_path)
            self.assertTrue(store_path.is_file())

            # load_saved_tokens_into_env lives in gui_tokens and looks up
            # load_windows_user_env_vars there, so patch it in that module
            # (patching gui.load_windows_user_env_vars has no effect and lets
            # real Windows user env vars leak into this test)
            with patch.dict(os.environ, {}, clear=True), \
                 patch("modules.ui.gui_tokens.load_windows_user_env_vars", return_value=[]):
                loaded = gui.load_saved_tokens_into_env(path=store_path)
                self.assertEqual(loaded, ["KILO_API_KEY"])
                self.assertEqual(os.environ.get("KILO_API_KEY"), "kilo-secret")
                self.assertNotIn("OPENAI_API_KEY", os.environ)

    def test_token_env_specs_and_apply_token_env_vars(self):
        specs = dict(gui.get_token_env_specs())
        self.assertIn("OPENAI_API_KEY", specs)
        self.assertIn("GEMINI_API_KEY", specs)
        self.assertIn("ANTHROPIC_API_KEY", specs)
        self.assertIn("OPENROUTER_API_KEY", specs)
        self.assertIn("KILO_API_KEY", specs)

        with patch.dict(os.environ, {"OPENAI_API_KEY": "old-key"}, clear=False):
            active = gui.apply_token_env_vars({
                "OPENAI_API_KEY": "  new-openai-key  ",
                "GEMINI_API_KEY": "",
            })
            self.assertEqual(os.environ.get("OPENAI_API_KEY"), "new-openai-key")
            self.assertNotIn("GEMINI_API_KEY", os.environ)
            self.assertEqual(active, ["OPENAI_API_KEY"])

            active_cleared = gui.apply_token_env_vars({"OPENAI_API_KEY": "   "})
            self.assertNotIn("OPENAI_API_KEY", os.environ)
            self.assertEqual(active_cleared, [])


class ShaiGuiAppTests(unittest.TestCase):
    def setUp(self):
        try:
            self.tk_root = tk.Tk()
            self.tk_root.withdraw()
        except tk.TclError as exc:
            self.skipTest(f"Tk display not available: {exc}")
        # These tests exercise real dialogs/tooltips, so opt back in even
        # when the runner was invoked with --no-popups (SHAI_NO_POPUPS=1).
        self._popups_env_patch = patch.dict(os.environ)
        self._popups_env_patch.start()
        os.environ.pop(NO_POPUPS_ENV_VAR, None)
        self.temp_dir = tempfile.TemporaryDirectory()
        self.orig_root = gui.engine.ROOT
        self.orig_provider = gui.engine.PROVIDER
        self.orig_model = gui.engine.MODEL
        gui.engine.set_project_root(self.temp_dir.name)
        self.state_patch = patch.object(gui, "APP_STATE_ROOT", pathlib.Path(self.temp_dir.name))
        self.state_patch.start()
        self.wake_patch = patch.object(gui, "WakeWordSession")
        self.wake_patch.start()
        self.sound_patch = patch.object(gui, "play_speech_cue")
        self.sound_patch.start()

    def tearDown(self):
        self._popups_env_patch.stop()
        self.sound_patch.stop()
        self.wake_patch.stop()
        self.state_patch.stop()
        gui.engine.set_project_root(self.orig_root)
        gui.engine.PROVIDER = self.orig_provider
        gui.engine.MODEL = self.orig_model
        try:
            self.temp_dir.cleanup()
        except OSError:
            # Windows can briefly lock temp log files (AV/indexer scans);
            # a leaked temp dir in a test is preferable to a flaky failure.
            pass
        if hasattr(self, "tk_root"):
            try:
                self.tk_root.destroy()
            except tk.TclError:
                pass

    def test_mode_switching_and_ask_vs_agent_turns(self):
        self.tk_root.deiconify()
        self.tk_root.update()
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                self.tk_root.update_idletasks()
                # Fresh state restores the sidebar visible, so the total
                # minimum width is 450 (main) + 320 (sidebar) = 770.
                expected_w = max(770, int(self.tk_root.winfo_screenwidth() * 0.30))
                expected_h = max(420, int(self.tk_root.winfo_screenheight() * 0.80))
                expected_x = max(0, self.tk_root.winfo_screenwidth() - expected_w)
                expected_y = max(0, self.tk_root.winfo_screenheight() - expected_h)
                self.assertEqual(
                    self.tk_root.geometry(),
                    f"{expected_w}x{expected_h}+{expected_x}+{expected_y}",
                )
                self.assertEqual(app._mode, "agent")
                self.assertEqual(app.transcript_scrollbar.cget("style"), "ShAI.Vertical.TScrollbar")
                self.assertFalse(hasattr(app, "model_btn"))
                self.assertEqual(app.provider_var.get(), "openai")
                self.assertEqual(app.model_var.get(), "gpt-4o")
                app.provider_var.set("gemini")
                app.model_var.set("gemini-2.5-pro")
                with patch.object(gui, "save_provider_config"), \
                     patch.object(gui, "get_selected_model_details", return_value={}):
                    app._on_model_combo()
                self.assertEqual(gui.engine.PROVIDER, "gemini")
                self.assertEqual(gui.engine.MODEL, "gemini-2.5-pro")
                resolved_project = pathlib.Path(self.temp_dir.name).resolve()
                self.assertEqual(self.tk_root.title(), f"ShAI - {resolved_project}")
                self.assertIn(resolved_project.name, app.project_btn.cget("text"))
                self.assertIn(str(resolved_project), app._project_tooltip.text)
                self.assertFalse(hasattr(app, "header_info"))

                app._set_busy(True, "Working...")
                self.assertEqual(str(app.send_btn.cget("text")), "Stop")
                self.assertEqual(app._send_tooltip.text, "Stop current request")
                self.assertEqual(str(app.send_btn.cget("state")), "normal")
                self.assertEqual(
                    [str(button.cget("state")) for button in app._action_buttons],
                    ["normal", "disabled", "normal", "disabled", "disabled"],
                )
                app._on_stop_clicked()
                self.assertTrue(app._cancel_event.is_set())
                self.assertEqual(str(app.send_btn.cget("state")), "disabled")
                app._set_busy(False, "Idle")
                self.assertEqual(str(app.send_btn.cget("text")), "Send")
                self.assertEqual(str(app.send_btn.cget("state")), "normal")
                self.assertFalse(app._cancel_event.is_set())
                self.assertTrue(all(str(b.cget("state")) == "normal" for b in app._action_buttons))

                app._submit_text("/ask")
                self.assertEqual(app._mode, "ask")

                with patch.object(gui.messagebox, "askyesno", return_value=False):
                    app._submit_text("/reset")
                self.assertIn("ShAI GUI ready.", app.transcript.get("1.0", "end-1c"))

                with patch.object(gui.messagebox, "askyesno", return_value=True):
                    app._submit_text("/reset")
                self.assertIn("Conversation history cleared.", app.transcript.get("1.0", "end-1c"))

                with patch.object(gui.engine, "api_request_for_role", return_value={"choices": [{"message": {"content": "Hello from ask"}}]}) as api_mock, \
                     patch.object(gui, "response_text", return_value="Hello from ask"), \
                     patch.object(gui, "log_and_display_usage"), \
                     patch.object(gui, "display_reasoning_summary"):
                    app._run_ask_turn("hi")
                    api_mock.assert_called_once()
                    self.assertEqual(api_mock.call_args[0][1], "chat")
                    self.assertEqual(app.history[-1], {"role": "assistant", "content": "Hello from ask"})

                # Short user bubble should be 1 line tall, not stretched by unmapped displaylines
                app._append_output("You: check last 3 commits\n", "user")
                canvases = [w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Canvas)]
                self.assertTrue(canvases)
                last_inner = canvases[-1].winfo_children()[0]
                last_body = None
                for child in last_inner.winfo_children():
                    if isinstance(child, gui.tk.Text):
                        last_body = child
                        break
                    for sub in child.winfo_children():
                        if isinstance(sub, gui.tk.Text):
                            last_body = sub
                            break
                self.assertIsNotNone(last_body)
                self.assertEqual(int(last_body.cget("height")), 1)

                # Precision touchpad / small delta mousewheel events over bubbles still scroll transcript smoothly
                ev = MagicMock()
                ev.delta = -30
                with patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertEqual(app._on_child_mousewheel(ev), "break")
                    scroll_mock.assert_called_once_with(15, "pixels")

                # Middle-mouse drag scrolls vertically only
                ev_drag1 = MagicMock()
                ev_drag1.y_root = 200
                ev_drag2 = MagicMock()
                ev_drag2.y_root = 175
                with patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertEqual(app._on_transcript_drag_start(ev_drag1), "break")
                    self.assertEqual(app._on_transcript_drag_move(ev_drag2), "break")
                    scroll_mock.assert_called_once_with(25, "pixels")

                # Global mousewheel routes any widget inside transcript_frame to transcript scroll
                ev_global = MagicMock()
                ev_global.delta = 120
                ev_global.x_root = 10
                ev_global.y_root = 10
                with patch.object(app.root, "winfo_containing", return_value=last_body), \
                     patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertEqual(app._on_global_mousewheel(ev_global), "break")
                    scroll_mock.assert_called_once_with(-60, "pixels")
                with patch.object(app.root, "winfo_containing", return_value=app.input_box), \
                     patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertIsNone(app._on_global_mousewheel(ev_global))
                    scroll_mock.assert_not_called()

                # winfo_containing raises KeyError('popdown') over Tk-internal
                # popdown widgets (posted tk.Menu / ttk.Combobox dropdowns);
                # handler must fall back to event.widget instead of propagating
                ev_popdown = MagicMock()
                ev_popdown.delta = 120
                ev_popdown.x_root = 10
                ev_popdown.y_root = 10
                ev_popdown.widget = app.input_box
                with patch.object(app.root, "winfo_containing", side_effect=KeyError("popdown")), \
                     patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertIsNone(app._on_global_mousewheel(ev_popdown))
                    scroll_mock.assert_not_called()
                # Fallback still scrolls when event.widget is inside transcript
                ev_popdown.widget = last_body
                with patch.object(app.root, "winfo_containing", side_effect=KeyError("popdown")), \
                     patch.object(app.transcript, "yview_scroll") as scroll_mock:
                    self.assertEqual(app._on_global_mousewheel(ev_popdown), "break")
                    scroll_mock.assert_called_once_with(-60, "pixels")

                app._submit_text("/code")
                self.assertEqual(app._mode, "agent")
                self.assertEqual(app.transcript_scrollbar.cget("style"), "ShAI.Vertical.TScrollbar")
                resolved_project = pathlib.Path(self.temp_dir.name).resolve()
                self.assertEqual(self.tk_root.title(), f"ShAI - {resolved_project}")
                self.assertIn(resolved_project.name, app.project_btn.cget("text"))
                self.assertIn(str(resolved_project), app._project_tooltip.text)
                self.assertFalse(hasattr(app, "header_info"))

                app._set_busy(True, "Working...")
                self.assertEqual(str(app.send_btn.cget("text")), "Stop")
                self.assertEqual(app._send_tooltip.text, "Stop current request")
                self.assertEqual(str(app.send_btn.cget("state")), "normal")
                self.assertEqual(
                    [str(button.cget("state")) for button in app._action_buttons],
                    ["normal", "disabled", "normal", "disabled", "disabled"],
                )
                app._on_stop_clicked()
                self.assertTrue(app._cancel_event.is_set())
                self.assertEqual(str(app.send_btn.cget("state")), "disabled")
                app._set_busy(False, "Idle")
                self.assertEqual(str(app.send_btn.cget("text")), "Send")
                self.assertEqual(str(app.send_btn.cget("state")), "normal")
                self.assertFalse(app._cancel_event.is_set())
                self.assertTrue(all(str(b.cget("state")) == "normal" for b in app._action_buttons))

                with patch.object(gui.engine, "ask_model") as ask_mock:
                    app._run_worker_turn("list files")
                    ask_mock.assert_called_once_with(app.history, "list files")

                gui.engine.STATUS.tool_started("read_file", "path='README.md'")
                gui.engine.STATUS.tool_finished("read_file", error=False)
                queued = []
                while not app._event_queue.empty():
                    queued.append(app._event_queue.get_nowait())
                self.assertIn(("tool", "read_file (path='README.md')", False), queued)

                # Consecutive tool calls start expanded while running, then auto-collapse on completion.
                app._append_tool_event("list_files", False)
                app._append_tool_event("read_file (path='README.md')", False)
                self.assertEqual(len(app._tool_batches), 1)
                batch = app._tool_batches[1]
                self.assertEqual(batch["count"], 2)
                self.assertFalse(batch["collapsed"])
                self.assertEqual(str(app.transcript.tag_cget(batch["body_tag"], "elide")), "0")

                app._append_output("Done.\n", "assistant")
                self.assertTrue(batch["collapsed"])
                self.assertEqual(str(app.transcript.tag_cget(batch["body_tag"], "elide")), "1")

                app._toggle_tool_batch(1)
                self.assertFalse(batch["collapsed"])
                self.assertEqual(str(app.transcript.tag_cget(batch["body_tag"], "elide")), "0")

                app._append_tool_event("git_status", False)
                self.assertEqual(len(app._tool_batches), 2)

                # Context meter and task list update above the prompt input box.
                app._refresh_context_meter(force=True)
                self.assertIn("Context:", app.context_var.get())

                orig_plan = list(gui.engine.TASK_PLAN)
                try:
                    gui.engine.TASK_PLAN = [
                        {"title": "Inspect code", "status": "completed"},
                        {"title": "Write tests", "status": "in_progress"},
                    ]
                    app._refresh_task_panel(force=True)
                    self.assertEqual(app.task_header_var.get(), "Tasks (1/2):")
                    self.assertEqual(len(app.task_items_frame.winfo_children()), 2)

                    gui.engine.TASK_PLAN = []
                    app._refresh_task_panel(force=True)
                    self.assertEqual(app.task_panel.winfo_manager(), "")
                finally:
                    gui.engine.TASK_PLAN = orig_plan

                # Busy-turn system stdout output renders inside a ShAI rounded bubble with ANSI colors + markdown
                app._set_busy(True, "Working...")
                before_canvases = len([w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Canvas)])
                app._append_output("\033[1;36mAgent **reply** from stdout.\033[0m\n", "system")
                canvases = [w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Canvas)]
                self.assertEqual(len(canvases), before_canvases + 1)
                b_inner = canvases[-1].winfo_children()[0]
                b_body = None
                for child in b_inner.winfo_children():
                    for sub in child.winfo_children():
                        if isinstance(sub, gui.tk.Text):
                            b_body = sub
                            break
                self.assertIsNotNone(b_body)
                self.assertEqual(b_body.get("1.0", "end-1c").strip(), "Agent reply from stdout.")
                # Consecutive assistant bubbles omit the repeated ShAI + timestamp header
                app._append_output("Second part of reply.\n", "assistant")
                canvases2 = [w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Canvas)]
                second_inner = canvases2[-1].winfo_children()[0]
                self.assertFalse(any(isinstance(c, gui.tk.Label) for c in second_inner.winfo_children()))
                app._set_busy(False, "Idle")

                # Markdown tables render as bordered grid frames inside the transcript
                before_frames = len([w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Frame)])
                app._append_output(
                    "| Area | Details |\n|---|---|\n| **Models** | Supports multiple providers: Kilo Gateway (free/paid), Ollama (local), with model routing/fallback |\n",
                    "assistant",
                )
                self.tk_root.update()
                after_frames = len([w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Frame)])
                self.assertGreater(after_frames, before_frames)
                self.assertTrue(app._table_blocks)
                self.assertLessEqual(
                    app._table_blocks[-1]["outer"].winfo_reqwidth(),
                    max(360, app.transcript.winfo_width()),
                )

                # Code blocks > 4 lines start collapsed in an inline boxed container and toggle cleanly.
                code_sample = "Here is code:\n```python\n" + "\n".join(f"line_{i}" for i in range(8)) + "\n```\n"
                app._append_output(code_sample, "assistant")
                self.assertEqual(len(app._code_blocks), 1)
                block = app._code_blocks[1]
                self.assertTrue(block["collapsed"])
                self.assertIsInstance(block["box_frame"], gui.tk.Frame)
                self.assertIsInstance(block["body_text"], gui.tk.Text)
                self.assertIsInstance(block["h_scroll"], gui.ttk.Scrollbar)
                self.assertIsInstance(block["popout_btn"], gui.tk.Button)
                pop_win = app._open_code_popout(block)
                try:
                    self.assertTrue(pop_win.winfo_exists())
                finally:
                    pop_win.destroy()
                self.assertEqual(str(app.transcript.tag_cget(block["body_tag"], "elide")), "1")
                app._toggle_code_block(1)
                self.assertFalse(block["collapsed"])
                self.assertEqual(str(app.transcript.tag_cget(block["body_tag"], "elide")), "0")

                # Long prose via stdout (e.g. agent assistant output) stays normal text; explicit collapse_long collapses.
                app._append_output("\n".join(f"prose line {i}" for i in range(10)) + "\n", "system")
                self.assertEqual(len(app._code_blocks), 1)
                app._append_output("\n".join(f"file_{i}.py" for i in range(10)) + "\n", "system", collapse_long=True)
                self.assertEqual(len(app._code_blocks), 2)
                self.assertTrue(app._code_blocks[2]["collapsed"])

                # Inline diff styling tags are applied to diff lines.
                self.assertEqual(app._diff_line_tag("+added"), "diff_add")
                self.assertEqual(app._diff_line_tag("-removed"), "diff_del")
                self.assertEqual(app._diff_line_tag("@@ -1 +1 @@"), "diff_hunk")
                self.assertEqual(app._diff_line_tag("diff --git a/a.py b/a.py"), "diff_file")
            finally:
                app._on_close()

        saved_state = gui.load_gui_state(self.temp_dir.name)
        self.assertEqual(saved_state.get("mode"), "agent")
        self.assertFalse(saved_state.get("listening"))
        self.assertGreaterEqual(saved_state.get("x", -1), 0)
        self.assertEqual(saved_state.get("last_project"), str(pathlib.Path(self.temp_dir.name).resolve()))
        self.assertGreaterEqual(saved_state.get("width", 0), 420)
        self.assertGreaterEqual(saved_state.get("height", 0), 420)
        self.assertEqual(
            gui.resolve_startup_gui_project([], state_root=self.temp_dir.name),
            str(pathlib.Path(self.temp_dir.name).resolve()),
        )

    def test_app_icon_and_tray_menu_constants(self):
        from modules.ui import tray

        ico_path, png_path = tray.ensure_app_icons()
        self.assertEqual(ico_path.parent.name, "icons")
        self.assertTrue(ico_path.is_file())
        self.assertTrue(png_path.is_file())
        self.assertEqual(ico_path.read_bytes()[:4], b"\x00\x00\x01\x00")
        self.assertEqual(png_path.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

        mic_ico, mic_png = tray.ensure_listening_icons()
        self.assertTrue(mic_ico.is_file())
        self.assertTrue(mic_png.is_file())
        self.assertEqual(mic_ico.read_bytes()[:4], b"\x00\x00\x01\x00")
        self.assertEqual(mic_png.read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertNotEqual(mic_png.read_bytes(), png_path.read_bytes())

        trimmed = tray.format_tray_notification("  hello   world\n  " + ("x" * 150), max_len=40)
        self.assertLessEqual(len(trimmed), 40)
        self.assertTrue(trimmed.endswith("..."))

        icon = tray.WindowsTrayIcon(ico_path)
        self.assertEqual(icon.MENU_RESTART, 1002)
        self.assertEqual(icon.MENU_EXIT, 1003)
        self.assertEqual(icon.MENU_TOGGLE_LISTENING, 1004)
        self.assertEqual(icon.MENU_SETTINGS, 1005)
        self.assertFalse(icon._listening)
        icon.set_icon(mic_ico, listening=True)
        self.assertTrue(icon._listening)

    def test_close_and_minimize_hide_to_tray_when_tray_active(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            tray_mock = MagicMock()
            app._tray = tray_mock
            try:
                app._on_close()
                self.assertEqual(self.tk_root.state(), "withdrawn")
                tray_mock.stop.assert_not_called()

                event = MagicMock()
                event.widget = self.tk_root
                with patch.object(self.tk_root, "state", return_value="iconic"), \
                     patch.object(self.tk_root, "withdraw") as withdraw_mock:
                    app._on_window_unmap(event)
                    withdraw_mock.assert_called_once()

                app._minimize_on_focus_loss = True
                with patch.object(self.tk_root, "state", return_value="normal"), \
                     patch.object(self.tk_root, "focus_displayof", return_value=None), \
                     patch.object(app, "_hide_to_tray") as hide_mock:
                    app._check_focus_loss_hide()
                    hide_mock.assert_called_once()
            finally:
                app._exit_app()
                tray_mock.stop.assert_called_once()

    def test_restart_app_relaunches_and_closes(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}), \
             patch.object(gui.subprocess, "Popen") as popen_mock, \
             patch.object(gui.WorktreeSidebarPanel, "_refresh_branch_label"), \
             patch.object(gui.WorktreeSidebarPanel, "_refresh_commits"), \
             patch.object(gui.WorktreeSidebarPanel, "_refresh_status"):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            app.restart_app()
            popen_mock.assert_called_once()
            cmd = popen_mock.call_args[0][0]
            self.assertEqual(cmd[0], sys.executable)

    def test_restores_old_messages_and_uses_persisted_input_history(self):
        from modules.conversation_history import ConversationHistory

        store = ConversationHistory(self.temp_dir.name, "agent", gui.engine.SYSTEM_PROMPT)
        store.save([
            {"role": "system", "content": gui.engine.SYSTEM_PROMPT},
            {"role": "user", "content": "previous question"},
            {"role": "assistant", "content": "previous answer"},
        ], provider="openai", model="gpt-4o")
        store.add_input("previous question")

        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                transcript_text = app.transcript.get("1.0", "end-1c")
                self.assertIn("You: previous question", transcript_text)
                self.assertIn("previous answer", transcript_text)
                self.assertIn("--- Current Session ---", transcript_text)
                canvases = [w for w in app.transcript.winfo_children() if isinstance(w, gui.tk.Canvas)]
                self.assertEqual(len(canvases), 2)
                self.assertEqual(canvases[0].winfo_children()[0].cget("bg"), "#1c332b")
                self.assertEqual(canvases[1].winfo_children()[0].cget("bg"), "#1e2238")
                self.assertEqual(app._input_history, ["previous question"])

                app.input_box.insert("1.0", "new prompt")
                with patch.object(app, "_submit_text"):
                    app._on_send_clicked()
                self.assertEqual(app._input_history, ["previous question", "new prompt"])
                self.assertEqual(store.input_history(), ["previous question", "new prompt"])
            finally:
                app._on_close()

    def test_settings_dialog_is_centered(self):
        self.tk_root.deiconify()
        self.tk_root.geometry("420x600+1400+400")
        self.tk_root.update()
        dialog = gui.SettingsDialog(self.tk_root)
        try:
            expected_x = max(0, (dialog.winfo_screenwidth() - 600) // 2)
            expected_y = max(0, (dialog.winfo_screenheight() - 380) // 2)
            self.assertTrue(dialog.geometry().endswith(f"+{expected_x}+{expected_y}"))
            self.assertEqual(set(dialog._tab_frames), {"gui", "tokens", "ollama"})
            self.assertEqual(dialog._active_tab, "gui")
            dialog._select_tab("tokens")
            self.assertEqual(dialog._active_tab, "tokens")
            dialog._select_tab("gui")
            dialog._always_on_top_var.set(True)
            dialog._start_minimized_var.set(True)
            dialog._minimize_to_tray_var.set(False)
            dialog._close_to_tray_var.set(False)
            dialog._minimize_on_focus_loss_var.set(True)
            dialog._sound_cues_var.set(False)
            dialog._wake_words_entry.delete(0, "end")
            dialog._wake_words_entry.insert(0, "Jarvis, Hey Jarvis, jarvis")
            with patch.object(gui, "save_token_store"), \
                 patch.object(gui, "persist_windows_user_env_vars"):
                dialog._save()
            self.assertEqual(dialog.saved_gui_settings, {
                "always_on_top": True,
                "start_minimized": True,
                "minimize_to_tray": False,
                "close_to_tray": False,
                "minimize_on_focus_loss": True,
                "sound_cues": False,
                "sound_cue_success": True,
                "sound_cue_error": True,
                "disable_listening": False,
                "wake_words": ["Jarvis", "Hey Jarvis"],
                "ollama_auto_start": True,
                "ollama_models_dir": "",
            })
            # Saving GUI-only changes must not report token updates
            self.assertIsNone(dialog.saved_vars)
            self.assertIsNotNone(dialog.saved_geometry)
            self.assertGreaterEqual(dialog.saved_geometry["width"], 600)
            self.assertGreaterEqual(dialog.saved_geometry["height"], 380)

            # Closing the settings window with its title-bar X must save changes,
            # just like pressing Save; Cancel remains the explicit discard path.
            dialog2 = gui.SettingsDialog(self.tk_root)
            dialog2._disable_listening_var.set(True)
            close_command = dialog2.protocol("WM_DELETE_WINDOW")
            dialog2.tk.call(close_command)
            self.assertIsNotNone(dialog2.saved_gui_settings)
            self.assertTrue(dialog2.saved_gui_settings["disable_listening"])

            custom_geo = {"width": 660, "height": 420, "x": 120, "y": 90}
            dialog2 = gui.SettingsDialog(self.tk_root, geometry_state=custom_geo)
            try:
                dialog2.update_idletasks()
                self.assertEqual(dialog2.geometry(), "660x420+120+90")
            finally:
                dialog2.destroy()
        finally:
            if dialog.winfo_exists():
                dialog.destroy()

    def test_settings_ollama_tab_shares_manager_and_download_banner(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                fake_mgr = MagicMock()
                fake_mgr.is_running.return_value = False
                fake_mgr.list_models.return_value = []
                app._ollama_manager = fake_mgr

                dialog = gui.SettingsDialog(self.tk_root, app=app)
                try:
                    self.assertIs(dialog._ollama_get_manager(), fake_mgr)
                    dialog._ollama_show_download_binary()
                    self.assertIsNotNone(dialog._ollama_download_banner)
                    self.assertIs(
                        dialog._ollama_download_banner.master,
                        dialog._tab_frames["ollama"],
                    )
                    # Simulate two concurrent active model downloads and verify
                    # closing Settings does not cancel them and reopening renders both in the model list.
                    fake_thread1 = MagicMock()
                    fake_thread1.is_alive.return_value = True
                    fake_thread2 = MagicMock()
                    fake_thread2.is_alive.return_value = True
                    ev1 = gui.threading.Event()
                    ev2 = gui.threading.Event()
                    app._ollama_dl_state["models"] = {
                        "qwen3.5:4b": {
                            "thread": fake_thread1,
                            "cancel_event": ev1,
                            "pct": 42.0,
                            "text": "downloading  (42.0 / 100.0 MB)",
                        },
                        "llama3.2:3b": {
                            "thread": fake_thread2,
                            "cancel_event": ev2,
                            "pct": 15.0,
                            "text": "downloading  (15.0 / 100.0 MB)",
                        },
                    }
                    dialog._on_cancel()
                    self.assertFalse(ev1.is_set())
                    self.assertFalse(ev2.is_set())
                    self.assertIsNone(app._ollama_dl_state["dialog"])

                    dialog2 = gui.SettingsDialog(self.tk_root, app=app)
                    try:
                        self.assertIs(app._ollama_dl_state["dialog"], dialog2)
                        dialog2._ollama_refresh_done(True, [])
                        self.assertEqual(
                            set(dialog2._ollama_dl_row_widgets.keys()),
                            {"qwen3.5:4b", "llama3.2:3b"},
                        )
                        pbar1, status_var1 = dialog2._ollama_dl_row_widgets["qwen3.5:4b"]
                        self.assertEqual(float(pbar1["value"]), 42.0)
                        self.assertEqual(status_var1.get(), "downloading  (42.0 / 100.0 MB)")
                        self.assertEqual(dialog2._ollama_dl_btn.cget("text"), "Download")
                    finally:
                        if dialog2.winfo_exists():
                            dialog2.destroy()
                finally:
                    if dialog.winfo_exists():
                        dialog.destroy()

                app._exit_app()
                self.assertTrue(ev1.is_set())
                self.assertTrue(ev2.is_set())
                fake_mgr.stop.assert_called_once_with()
            except Exception:
                try:
                    if app.root.winfo_exists():
                        app._on_close()
                except tk.TclError:
                    pass
                raise

    def test_tooltip_flips_above_widget_near_bottom_work_area(self):
        btn = tk.Button(self.tk_root, text="Mic")
        tip = gui.ToolTip(btn, "Continuous listening — auto-sends on pause (Ctrl+M)")
        try:
            with patch.object(btn, "winfo_rootx", return_value=1800), \
                 patch.object(btn, "winfo_rooty", return_value=990), \
                 patch.object(btn, "winfo_height", return_value=36), \
                 patch.object(gui.ToolTip, "_work_area", return_value=(0, 0, 1920, 1032)):
                tip.show()
            self.assertIsNotNone(tip._tip_window)
            tip._tip_window.update_idletasks()
            self.assertLess(tip._tip_window.winfo_y(), 990)
            self.assertLessEqual(
                tip._tip_window.winfo_x() + tip._tip_window.winfo_reqwidth(),
                1920,
            )
        finally:
            tip._hide()

    def test_speech_module_script_parsing_and_session(self):
        import io
        import json
        import struct
        from modules.ui import speech

        single_ps = speech.build_powershell_speech_script(continuous=False, timeout_seconds=12)
        self.assertIn("Recognize([TimeSpan]::FromSeconds(12))", single_ps)
        cont_ps = speech.build_powershell_speech_script(continuous=True)
        self.assertIn("RecognizeMode]::Multiple", cont_ps)

        encoded = speech.encode_powershell_command("Write-Output 'hi'")
        self.assertTrue(len(encoded) > 0)

        self.assertEqual(speech.parse_speech_event('{"type":"text","text":"hello"}'), {"type": "text", "text": "hello"})
        self.assertIsNone(speech.parse_speech_event("not-json"))
        self.assertTrue(speech.is_speech_cancel_command("Cancel."))
        self.assertTrue(speech.is_speech_cancel_command("  stop now! "))
        self.assertFalse(speech.is_speech_cancel_command("cancel the timer and write tests"))
        self.assertTrue(speech.is_speech_stop_listening_command("Stop listening."))
        self.assertTrue(speech.is_speech_stop_listening_command("mute mic"))
        self.assertFalse(speech.is_speech_stop_listening_command("stop"))

        wake_ps = speech.build_powershell_wake_word_script(("Shai", "Hey Shai"))
        self.assertIn("'Shai', 'Hey Shai'", wake_ps)
        self.assertIn("RecognizeMode]::Multiple", wake_ps)

        # Configurable wake words: normalization falls back to defaults,
        # trims/dedupes case-insensitively, and caps the phrase count.
        self.assertEqual(speech.normalize_wake_words(None), speech.DEFAULT_WAKE_WORDS)
        self.assertEqual(speech.normalize_wake_words(""), speech.DEFAULT_WAKE_WORDS)
        self.assertEqual(speech.normalize_wake_words([]), speech.DEFAULT_WAKE_WORDS)
        self.assertEqual(speech.normalize_wake_words(42), speech.DEFAULT_WAKE_WORDS)
        self.assertEqual(
            speech.normalize_wake_words("Jarvis, Hey Jarvis, jarvis, , Computer"),
            ("Jarvis", "Hey Jarvis", "Computer"),
        )
        self.assertEqual(
            speech.normalize_wake_words(["  Hey   Shai ", "Shai"]),
            ("Hey Shai", "Shai"),
        )
        self.assertEqual(len(speech.normalize_wake_words([f"word{i}" for i in range(25)])), 10)
        self.assertEqual(speech.format_wake_words(["Jarvis"]), "Jarvis")
        self.assertEqual(
            speech.format_wake_words(None),
            ", ".join(speech.DEFAULT_WAKE_WORDS),
        )
        custom_ps = speech.build_powershell_wake_word_script(("O'Brien",))
        self.assertIn("'O''Brien'", custom_ps)
        self.assertNotIn("'Shai'", custom_ps)
        custom_ws = speech.WakeWordSession(wake_words=("Jarvis",), on_wake=lambda text: None)
        self.assertEqual(custom_ws.wake_words, ("Jarvis",))

        wakes = []
        wake_proc = MagicMock()
        wake_proc.stdout = iter(['{"type":"wake","text":"Shai"}\n'])
        wake_proc.poll.return_value = 0
        with patch.object(speech.sys, "platform", "win32"), \
             patch.object(speech.subprocess, "Popen", return_value=wake_proc):
            ws = speech.WakeWordSession(on_wake=wakes.append)
            ws.start()
            import time
            for _ in range(50):
                if wakes:
                    break
                time.sleep(0.01)
        self.assertEqual(wakes, ["Shai"])

        # PCM RMS & WAV packaging
        pcm = struct.pack("<4h", 1000, -1000, 1000, -1000)
        self.assertAlmostEqual(speech.pcm_rms(pcm), 1000.0, places=2)
        wav = speech.pcm_to_wav_bytes(pcm)
        self.assertTrue(wav.startswith(b"RIFF"))
        chime_wav = speech.build_chime_wav_bytes(((880, 40),))
        self.assertTrue(chime_wav.startswith(b"RIFF"))
        fake_winsound = MagicMock()
        fake_winsound.SND_MEMORY = 4
        with patch.object(speech.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"winsound": fake_winsound}), \
             patch.dict(os.environ, {"SHAI_NO_SOUND": ""}):
            speech.play_speech_cue("start")
            play_mock = fake_winsound.PlaySound
            import time
            for _ in range(50):
                if play_mock.called:
                    break
                time.sleep(0.01)
            play_mock.assert_called_once()

        # Backend selection, model_routing.json STT config & Gemini transcription
        stt_cfg = speech.load_stt_models(self.temp_dir.name)
        self.assertIn("whisper-1", stt_cfg["openai"])
        self.assertIn("gemini-3.5-flash-lite", stt_cfg["gemini"])

        custom_routing = pathlib.Path(self.temp_dir.name) / ".shai" / "model_routing.json"
        custom_routing.parent.mkdir(parents=True, exist_ok=True)
        custom_routing.write_text(json.dumps({
            "version": 1,
            "speech_to_text": {"gemini": ["gemini-custom-stt"]},
        }), encoding="utf-8")
        self.assertEqual(
            speech.load_stt_models(self.temp_dir.name)["gemini"],
            ["gemini-custom-stt"],
        )

        with patch.object(speech, "_sounddevice_available", return_value=True), \
             patch.dict(os.environ, {"GEMINI_API_KEY": "gem-key"}, clear=True):
            self.assertEqual(speech.select_speech_backend(), "cloud")
            fake_payload = json.dumps({
                "candidates": [{"content": {"parts": [{"text": "hello gemini"}]}}]
            }).encode("utf-8")
            with patch.object(speech, "_post_gemini_json", return_value=(200, fake_payload)) as post_mock:
                self.assertEqual(speech.transcribe_wav_bytes(wav, project_root=self.temp_dir.name), "hello gemini")
                self.assertIn("gemini-custom-stt", post_mock.call_args[0][0])

        with patch.object(speech, "_sounddevice_available", return_value=False), \
             patch.object(speech.sys, "platform", "win32"):
            self.assertEqual(speech.select_speech_backend(), "windows_sapi")

        texts = []
        errors = []
        done = []
        fake_proc = MagicMock()
        fake_proc.stdout = iter([
            '{"type":"text","text":"hello world"}\n',
            '{"type":"done"}\n',
        ])
        fake_proc.stderr = MagicMock()
        fake_proc.stderr.read.return_value = ""
        fake_proc.poll.return_value = 0
        fake_proc.wait.return_value = 0

        with patch.object(speech, "select_speech_backend", return_value="windows_sapi"), \
             patch.object(speech.subprocess, "Popen", return_value=fake_proc):
            session = speech.SpeechToTextSession(
                continuous=False,
                on_text=texts.append,
                on_error=errors.append,
                on_done=lambda: done.append(True),
            )
            session.start()
            # Wait briefly for reader thread to consume the 2 mocked lines
            import time
            for _ in range(50):
                if done:
                    break
                time.sleep(0.01)

        self.assertEqual(texts, ["hello world"])
        self.assertEqual(errors, [])
        self.assertEqual(done, [True])

    def test_mic_button_single_use_and_continuous_listening(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                fake_sessions = []

                def _make_session(continuous=False, on_text=None, on_error=None, on_done=None):
                    sess = MagicMock()
                    sess.continuous = continuous
                    sess.is_running = True
                    fake_sessions.append(sess)
                    return sess

                with patch.object(gui, "SpeechToTextSession", side_effect=_make_session), \
                     patch.object(gui, "play_speech_cue") as cue_mock:
                    tray_mock = MagicMock()
                    app._tray = tray_mock
                    self.assertFalse(hasattr(app, "mic_single_btn"))
                    self.assertIn("Ctrl+M", app._mic_cont_tooltip.text)

                    # Shortcut starts continuous listening & updates tray/taskbar icon
                    self.assertEqual(app._on_mic_cont_shortcut(), "break")
                    cue_mock.assert_called_with("start", enabled=True)
                    self.assertEqual(len(fake_sessions), 1)
                    self.assertTrue(fake_sessions[0].continuous)
                    self.assertEqual(app._speech_mode, "continuous")
                    self.assertEqual(app.mic_cont_btn.cget("bg"), gui.THEME["error"])
                    self.assertIsNotNone(app._speech_anim_after_id)
                    app._tick_speech_animation()
                    self.assertEqual(app.mic_cont_btn.cget("bg"), gui.SPEECH_PULSE_COLORS[1])
                    self.assertIn("Ctrl+M", app._mic_cont_tooltip.text)
                    tray_mock.set_icon.assert_called()
                    self.assertIn("shai_mic.ico", str(tray_mock.set_icon.call_args[0][0]))

                    # While in taskbar/withdrawn, speech_text triggers a trimmed tray notification
                    tray_mock.show_notification.reset_mock()
                    app._event_queue.put(("speech_text", "  heard   in taskbar  ", None))
                    with patch.object(app, "_is_in_taskbar", return_value=True), \
                         patch.object(app, "_refresh_task_panel"), \
                         patch.object(app, "_refresh_context_meter"):
                        app._poll_events()
                    tray_mock.show_notification.assert_called_once_with(
                        "ShAI — Heard", "heard in taskbar"
                    )
                    app.input_box.delete("1.0", tk.END)
                    app._cancel_continuous_auto_send()

                    # Clicking again stops the active session & restores normal icon
                    app._on_mic_cont_clicked()
                    fake_sessions[0].stop.assert_called_once()
                    self.assertIsNone(app._speech_mode)
                    self.assertIsNone(app._speech_anim_after_id)
                    self.assertEqual(app.mic_cont_btn.cget("bg"), gui.THEME["surface_alt"])
                    self.assertIn("shai.ico", str(tray_mock.set_icon.call_args[0][0]))
                    app._tray = None

                    # Start continuous listening again for auto-send checks
                    app._on_mic_cont_clicked()
                    self.assertEqual(len(fake_sessions), 2)
                    self.assertTrue(fake_sessions[1].continuous)

                    # Continuous mode auto-sends on pause
                    app._event_queue.put(("speech_text", "hello", None))
                    app._event_queue.put(("speech_text", "world", None))
                    with patch.object(app, "_submit_text") as submit_mock:
                        # Process queued speech_text events without waiting for full timer
                        for _ in range(2):
                            kind, payload, _tag = app._event_queue.get_nowait()
                            self.assertEqual(kind, "speech_text")
                            app._insert_transcribed_text(payload)
                        self.assertEqual(app.input_box.get("1.0", "end-1c"), "hello world")
                        app._auto_send_continuous_speech()
                        submit_mock.assert_called_once_with("hello world")
                        self.assertEqual(app.input_box.get("1.0", "end-1c"), "")

                    # While busy, voice "stop"/"cancel" triggers _on_stop_clicked without queuing input
                    app._set_busy(True, "Working...")
                    app._event_queue.put(("speech_text", "Cancel.", None))
                    with patch.object(app, "_refresh_task_panel"), \
                         patch.object(app, "_refresh_context_meter"):
                        app._poll_events()
                    self.assertTrue(app._cancel_event.is_set())
                    self.assertEqual(app.input_box.get("1.0", "end-1c"), "")
                    self.assertEqual(app._speech_mode, "continuous")
                    app._set_busy(False, "Idle")

                    # "stop listening" stops continuous listening without queuing input
                    app._event_queue.put(("speech_text", "Stop listening.", None))
                    with patch.object(app, "_refresh_task_panel"), \
                         patch.object(app, "_refresh_context_meter"):
                        app._poll_events()
                    self.assertIsNone(app._speech_mode)
                    self.assertEqual(app.input_box.get("1.0", "end-1c"), "")

                    # Wake word starts continuous listening
                    app._event_queue.put(("wake_word", "Shai", None))
                    with patch.object(app, "_refresh_task_panel"), \
                         patch.object(app, "_refresh_context_meter"):
                        app._poll_events()
                    self.assertEqual(app._speech_mode, "continuous")

                    # While busy, continuous mode keeps listening and defers auto-send until idle
                    app._set_busy(True, "Working...")
                    app._insert_transcribed_text("follow up")
                    with patch.object(app, "_submit_text") as submit_mock:
                        app._auto_send_continuous_speech()
                        submit_mock.assert_not_called()
                        self.assertTrue(app._speech_pending_auto_send)
                        self.assertEqual(app._speech_mode, "continuous")
                        self.assertEqual(app.input_box.get("1.0", "end-1c"), "follow up")

                        app._event_queue.put(("done", None, None))
                        with patch.object(app, "_refresh_task_panel"), \
                             patch.object(app, "_refresh_context_meter"):
                            app._poll_events()
                        submit_mock.assert_called_once_with("follow up")
                        self.assertFalse(app._speech_pending_auto_send)
                        self.assertEqual(app._speech_mode, "continuous")
            finally:
                app._on_close()
                if fake_sessions:
                    fake_sessions[1].stop.assert_called_once()

    def test_restores_listening_state_from_last_launch(self):
        gui.save_gui_state(self.temp_dir.name, {"listening": True})
        fake_sess = MagicMock()
        fake_sess.is_running = True
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}), \
             patch.object(gui, "SpeechToTextSession", return_value=fake_sess) as sess_cls:
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                self.tk_root.update()
                sess_cls.assert_called_once()
                self.assertEqual(app._speech_mode, "continuous")
            finally:
                app._on_close()
        saved = gui.load_gui_state(self.temp_dir.name)
        self.assertTrue(saved.get("listening"))

    def test_remembers_window_open_vs_tray_hidden_state(self):
        gui.save_gui_state(self.temp_dir.name, {"window_open": False})
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            self.tk_root.deiconify()
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                self.assertEqual(self.tk_root.state(), "withdrawn")
                app._show_window()
                self.assertNotEqual(self.tk_root.state(), "withdrawn")
                self.assertTrue(gui.load_gui_state(self.temp_dir.name).get("window_open"))
                app._hide_to_tray()
                self.assertEqual(self.tk_root.state(), "withdrawn")
                self.assertFalse(gui.load_gui_state(self.temp_dir.name).get("window_open"))
                app._toggle_window()
                self.assertNotEqual(self.tk_root.state(), "withdrawn")
                app._toggle_window()
                self.assertEqual(self.tk_root.state(), "withdrawn")
            finally:
                app._exit_app()

    def test_manual_message_while_busy_is_queued_and_sent_on_done(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                app._set_busy(True, "Working...")
                app.input_box.insert("1.0", "queued follow up")
                app._on_send_clicked()
                self.assertEqual(app._queued_messages, ["queued follow up"])
                self.assertIn("Queued (1): queued follow up", app.transcript.get("1.0", "end-1c"))

                app._event_queue.put(("done", None, None))
                with patch.object(app, "_submit_text") as submit_mock, \
                     patch.object(app, "_refresh_task_panel"), \
                     patch.object(app, "_refresh_context_meter"):
                    app._poll_events()
                submit_mock.assert_called_once_with("queued follow up")
                self.assertEqual(app._queued_messages, [])
            finally:
                app._exit_app()

    def test_send_button_not_trimmed_on_narrow_window(self):
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                self.tk_root.deiconify()
                app._toggle_left_panel()
                self.tk_root.geometry("420x600+0+0")
                self.tk_root.update()
                frame_w = app.input_frame.winfo_width()
                btn_x = app.send_btn.winfo_x()
                btn_w = app.send_btn.winfo_width()
                self.assertGreaterEqual(btn_w, app.send_btn.winfo_reqwidth())
                self.assertLessEqual(btn_x + btn_w, frame_w)
                self.assertEqual(app.send_btn.cget("cursor"), "hand2")
                self.assertEqual(app.mic_cont_btn.cget("cursor"), "hand2")
                self.assertGreater(app.context_progress.winfo_width(), 120)
                # Xvfb/headless X11 may not grant focus on deiconify alone;
                # force it before asserting (no-op effect on real desktops).
                app.input_box.focus_force()
                self.tk_root.update()
                focused = self.tk_root.focus_get()
                # Headless/Xvfb CI may not transfer focus to a widget even after
                # focus_force(); only assert focus when the desktop grants it.
                if focused is not self.tk_root:
                    self.assertIs(focused, app.input_box)

                # Long diff box stays within narrow transcript width without clipping Copy button
                long_diff = (
                    "diff --git a/very/long/path/to/some/module_file.py b/very/long/path/to/some/module_file.py\n"
                    "--- a/very/long/path/to/some/module_file.py\n"
                    "+++ b/very/long/path/to/some/module_file.py\n"
                    "@@ -1,4 +1,4 @@\n"
                    "+some_very_long_line_of_code_that_exceeds_narrow_window_width_easily = 1234567890\n"
                )
                app._append_output(long_diff, "system")
                self.tk_root.update()
                diff_block = app._code_blocks[max(app._code_blocks)]
                self.assertLessEqual(
                    diff_block["box_frame"].winfo_width(),
                    app.transcript.winfo_width(),
                )
            finally:
                app._on_close()

    def test_file_explorer_auto_refresh_timer(self):
        """Test that FileExplorer starts and stops auto-refresh timer correctly."""
        from modules.ui.gui import FileExplorer

        # Mock engine
        engine = MagicMock()
        explorer = FileExplorer(self.tk_root, engine, on_close=None)
        try:
            # Timer should be started after initialization
            self.assertIsNotNone(explorer._refresh_timer)

            # Stop auto-refresh
            explorer._stop_auto_refresh()
            self.assertIsNone(explorer._refresh_timer)

            # Start auto-refresh again
            explorer._start_auto_refresh()
            self.assertIsNotNone(explorer._refresh_timer)

            # Close should stop the timer
            explorer.close()
            self.assertIsNone(explorer._refresh_timer)
        finally:
            if explorer.winfo_exists():
                explorer.destroy()

    def test_worktree_sidebar_auto_refresh_timer(self):
        """Test that WorktreeSidebarPanel starts and stops auto-refresh timer correctly."""
        from modules.ui.gui import WorktreeSidebarPanel

        # Mock engine with handle_command
        engine = MagicMock()
        engine.handle_command = MagicMock()

        # Mock _refresh_branch_label to prevent background threads from accessing temp dir
        with patch.object(WorktreeSidebarPanel, "_refresh_branch_label"), \
             patch.object(WorktreeSidebarPanel, "_refresh_commits"), \
             patch.object(WorktreeSidebarPanel, "_refresh_status"):
            panel = WorktreeSidebarPanel(self.tk_root, engine)
            try:
                # Timer should be started after initialization
                self.assertIsNotNone(panel._refresh_timer)

                # Stop auto-refresh
                panel._stop_auto_refresh()
                self.assertIsNone(panel._refresh_timer)

                # Start auto-refresh again
                panel._start_auto_refresh()
                self.assertIsNotNone(panel._refresh_timer)

                # Close should stop the timer
                panel.close()
                self.assertIsNone(panel._refresh_timer)
            finally:
                if panel.winfo_exists():
                    panel.destroy()

    def test_worktree_sidebar_commit_push_buttons(self):
        """Test that WorktreeSidebarPanel has Commit and Push buttons."""
        from modules.ui.gui import WorktreeSidebarPanel

        engine = MagicMock()
        engine.handle_command = MagicMock()

        # Mock _refresh_branch_label to prevent background threads from accessing temp dir
        with patch.object(WorktreeSidebarPanel, "_refresh_branch_label"), \
             patch.object(WorktreeSidebarPanel, "_refresh_commits"), \
             patch.object(WorktreeSidebarPanel, "_refresh_status"):
            panel = WorktreeSidebarPanel(self.tk_root, engine)
            try:
                # Find the Commit and Push buttons in the toolbar
                toolbar = panel.winfo_children()[0]  # main frame
                toolbar = toolbar.winfo_children()[0]  # toolbar frame

                # Check for Commit and Push buttons
                buttons = []
                def collect_buttons(widget):
                    for child in widget.winfo_children():
                        if isinstance(child, tk.Button):
                            buttons.append(child)
                        collect_buttons(child)
                collect_buttons(toolbar)
                button_texts = [button.cget("text") for button in buttons]

                self.assertIn("Commit", button_texts)
                self.assertIn("Push", button_texts)

                # Verify tooltips are set (ToolTip binds <Enter> and <Leave> events)
                for child in buttons:
                    if child.cget("text") in ("Commit", "Push"):
                        bindings = child.bind()
                        self.assertIn("<Enter>", bindings)
                        self.assertIn("<Leave>", bindings)
            finally:
                if panel.winfo_exists():
                    panel.destroy()

    def test_bubble_resize_and_wraplength(self):
        """Test that bubble canvases resize and wraplength updates on transcript resize."""
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                # Add a user message (bubble)
                app._append_output("Hello world", "user")
                self.tk_root.update()

                # Should have at least one bubble canvas
                self.assertGreater(len(app._bubble_canvases), 0)

                # Get initial canvas width
                canvas = app._bubble_canvases[0]
                initial_width = canvas.winfo_width()

                # Resize transcript to be narrower
                app.transcript.config(width=200)
                # Create a mock event with width attribute
                class MockEvent:
                    width = 200
                app._on_transcript_configure(MockEvent())  # Trigger resize handler
                self.tk_root.update()

                # Canvas should have been resized
                new_width = canvas.winfo_width()
                self.assertLessEqual(new_width, 200)

                # Check that wraplength was updated on text widgets
                inner = canvas.winfo_children()[0]
                text_widgets = []
                def find_text_widgets(widget):
                    for child in widget.winfo_children():
                        if isinstance(child, tk.Text):
                            text_widgets.append(child)
                        if isinstance(child, (tk.Frame, tk.LabelFrame)):
                            find_text_widgets(child)
                find_text_widgets(inner)

                for text_widget in text_widgets:
                    # Text widgets use 'wrap' option, not 'wraplength'
                    self.assertEqual(text_widget.cget("wrap"), "word")
            finally:
                app._on_close()

    def test_window_geometry_minimum_width_with_sidebar(self):
        """Test that window minimum width is 450 when sidebar is shown."""
        self.tk_root.deiconify()
        self.tk_root.update()
        with patch.object(gui, "initialize_provider", return_value=("openai", "gpt-4o")), \
             patch.object(gui, "load_provider_config", return_value={"provider": "openai", "model": "gpt-4o"}):
            app = gui.ShaiGuiApp(self.tk_root, enable_tray=False)
            try:
                # Show left panel sidebar
                app._toggle_left_panel()
                self.tk_root.update()

                # Get current geometry
                geo = app.root.geometry()
                match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo)
                self.assertIsNotNone(match)
                w, h, x, y = map(int, match.groups())

                # Width should be at least 450 (was 420 before)
                self.assertGreaterEqual(w, 450)

                # Hide left panel sidebar
                app._toggle_left_panel()
                self.tk_root.update()

                # Show left panel sidebar again
                app._toggle_left_panel()
                self.tk_root.update()

                # Get current geometry
                geo = app.root.geometry()
                match = re.match(r"(\d+)x(\d+)\+(-?\d+)\+(-?\d+)", geo)
                self.assertIsNotNone(match)
                w, h, x, y = map(int, match.groups())

                # Width should be at least 450
                self.assertGreaterEqual(w, 450)
            finally:
                app._on_close()

class GuiRegressionTests(unittest.TestCase):
    def test_start_speech_listening_respects_disable_setting(self):
        app = object.__new__(gui.ShaiGuiApp)
        app._disable_listening = True
        with patch.object(app, "_stop_wake_word_listening") as stop_wake, \
             patch.object(app, "stop_speech_listening") as stop_speech, \
             patch.object(app, "_set_speech_state") as set_state:
            app.start_speech_listening(continuous=True)
        stop_wake.assert_called_once_with()
        stop_speech.assert_not_called()
        set_state.assert_not_called()

    def test_disabling_listening_stops_both_listener_types(self):
        app = object.__new__(gui.ShaiGuiApp)
        app._disable_listening = False
        app._wake_word_enabled = True
        app._speech_mode = "continuous"
        app.root = MagicMock()
        with patch.object(app, "_stop_wake_word_listening") as stop_wake, \
             patch.object(app, "stop_speech_listening") as stop_speech, \
             patch.object(app, "_set_speech_state") as set_state:
            app._apply_listening_disabled(True)
        self.assertTrue(app._disable_listening)
        stop_wake.assert_called_once_with()
        stop_speech.assert_called_once_with(resume_wake_word=False)
        set_state.assert_called_once_with("continuous")
        app.root.reset_mock()
        with patch.object(app, "_start_wake_word_listening") as start_wake, \
             patch.object(app, "_set_speech_state"):
            app._apply_listening_disabled(False)
        self.assertFalse(app._disable_listening)
        app.root.after_idle.assert_called_once_with(start_wake)

    def test_wake_words_persist_in_gui_state(self):
        app = object.__new__(gui.ShaiGuiApp)
        app._state_root = "state-root"
        app._mode = "chat"
        app._speech_mode = "off"
        app._always_on_top = False
        app._start_minimized = False
        app._minimize_to_tray = True
        app._close_to_tray = True
        app._minimize_on_focus_loss = False
        app._sound_cues = True
        app._sound_cue_success = True
        app._sound_cue_error = True
        app._disable_listening = False
        app._wake_words = ("Jarvis", "Hey Jarvis")
        app._settings_geometry = None
        app._sidebar_visible = True
        app._sidebar_mode = "worktree"
        app.root = MagicMock()
        app.root.winfo_width.return_value = 800
        app.root.winfo_height.return_value = 600
        app.root.winfo_x.return_value = 10
        app.root.winfo_y.return_value = 20
        app.root.state.return_value = "normal"
        with patch.object(gui, "save_gui_state") as save_state:
            app._save_current_gui_state()
        saved = save_state.call_args.args[1]
        self.assertEqual(saved["wake_words"], ["Jarvis", "Hey Jarvis"])

        # Restoring applies the saved phrases (normalized).
        app.root.winfo_screenwidth.return_value = 1920
        app.root.winfo_screenheight.return_value = 1080
        with patch.object(gui, "load_gui_state", return_value={
            "wake_words": ["  Computer ", "computer", "Hey Computer"],
        }), patch.object(app, "_apply_always_on_top"):
            app._restore_gui_state()
        self.assertEqual(app._wake_words, ("Computer", "Hey Computer"))

        # Missing/empty saved value falls back to the defaults.
        with patch.object(gui, "load_gui_state", return_value={}), \
             patch.object(app, "_apply_always_on_top"):
            app._restore_gui_state()
        self.assertEqual(app._wake_words, gui.DEFAULT_WAKE_WORDS)

    def test_worktree_status_populates_action_cells(self):
        class FakeTree:
            def __init__(self):
                self.items = []
            def winfo_exists(self):
                return True
            def get_children(self):
                return tuple(range(len(self.items)))
            def delete(self, *_items):
                self.items.clear()
            def insert(self, _parent, _where, **kwargs):
                self.items.append(kwargs.get("values", ()))
            def bind(self, *_args):
                pass

        panel = object.__new__(gui.WorktreePanel)
        panel.staged_tree = FakeTree()
        panel.unstaged_tree = FakeTree()
        panel._update_status_trees("M  staged.py\n M unstaged.py\n?? new file.py")
        self.assertEqual(panel.staged_tree.items, [(" M  staged.py", "−")])
        self.assertEqual(panel.unstaged_tree.items, [
            (" M  unstaged.py", "+", "X"),
            (" ?  new file.py", "+", "X"),
        ])

    def test_worktree_action_columns_invoke_stage_discard_and_unstage(self):
        class FakeTree:
            def __init__(self, column, values):
                self.column = column
                self.values = values
            def identify(self, kind, *_coords):
                return "cell" if kind == "region" else "row-1"
            def identify_column(self, _x):
                return self.column
            def identify_row(self, _y):
                return "row-1"
            def item(self, _item, _option):
                return self.values

        panel = object.__new__(gui.WorktreePanel)
        panel.unstaged_tree = FakeTree("#2", (" M  folder/file with spaces.py", "+", "X"))
        with patch.object(panel, "_stage_file") as stage, patch.object(panel, "_discard_file") as discard:
            panel._on_unstaged_click(MagicMock(x=10, y=10))
        stage.assert_called_once_with("folder/file with spaces.py")
        discard.assert_not_called()

        panel.unstaged_tree.column = "#3"
        with patch.object(panel, "_stage_file") as stage, patch.object(panel, "_discard_file") as discard:
            panel._on_unstaged_click(MagicMock(x=10, y=10))
        discard.assert_called_once_with("folder/file with spaces.py")
        stage.assert_not_called()

        panel.staged_tree = FakeTree("#2", (" A  staged.py", "−"))
        with patch.object(panel, "_unstage_file") as unstage:
            panel._on_staged_click(MagicMock(x=10, y=10))
        unstage.assert_called_once_with("staged.py")

    def test_sound_cues_use_memory_playback_without_async_flag(self):
        import modules.ui.speech as speech
        fake_winsound = MagicMock()
        fake_winsound.SND_MEMORY = 4
        fake_winsound.SND_ASYNC = 1

        class ImmediateThread:
            def __init__(self, target, **_kwargs):
                self.target = target
            def start(self):
                self.target()

        with patch.object(speech.sys, "platform", "win32"), \
             patch.dict(sys.modules, {"winsound": fake_winsound}), \
             patch.dict(os.environ, {"SHAI_NO_SOUND": ""}), \
             patch.object(speech.threading, "Thread", ImmediateThread):
            speech.play_speech_cue("start")
            speech.play_completion_sound("success")

        self.assertEqual(fake_winsound.PlaySound.call_count, 2)
        for call in fake_winsound.PlaySound.call_args_list:
            self.assertEqual(call.args[1], fake_winsound.SND_MEMORY)
            self.assertFalse(call.args[1] & fake_winsound.SND_ASYNC)


if __name__ == "__main__":
    unittest.main()

if __name__ == "__main__":
    unittest.main()
