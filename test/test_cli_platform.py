"""Multi-platform CLI tests for the agent REPL and terminal clearing.

These run unchanged on Windows, Linux and macOS (see the GitHub Actions
matrix in .github/workflows/tests.yml). Platform-specific behavior is
exercised by patching ``os.name``/TTY state, so the Windows branch is
covered even when the suite runs on a POSIX host and vice versa.
"""

import io
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.ui import agent_cli  # noqa: E402
from modules.engine import agent_runtime as engine  # noqa: E402


class _FakeStdout(io.StringIO):
    def __init__(self, tty=True):
        super().__init__()
        self._tty = tty

    def isatty(self):
        return self._tty


class ClearTerminalTests(unittest.TestCase):
    def test_noop_when_stdout_is_not_a_tty(self):
        fake = _FakeStdout(tty=False)
        with mock.patch.object(agent_cli.subprocess, "run") as run, \
                mock.patch.object(sys, "stdout", fake):
            agent_cli.clear_terminal()
        run.assert_not_called()

    def test_windows_uses_cls_without_a_shell(self):
        with mock.patch.object(agent_cli.subprocess, "run") as run, \
                mock.patch.object(agent_cli.os, "name", "nt"), \
                mock.patch.object(sys, "stdout", _FakeStdout(tty=True)):
            agent_cli.clear_terminal()
        run.assert_called_once_with(["cls"], check=False)

    def test_posix_uses_clear_without_a_shell(self):
        with mock.patch.object(agent_cli.subprocess, "run") as run, \
                mock.patch.object(agent_cli.os, "name", "posix"), \
                mock.patch.object(sys, "stdout", _FakeStdout(tty=True)):
            agent_cli.clear_terminal()
        run.assert_called_once_with(["clear"], check=False)

    def test_missing_clear_command_falls_back_to_ansi(self):
        fake = _FakeStdout(tty=True)
        with mock.patch.object(
            agent_cli.subprocess, "run", side_effect=OSError("no clear binary")
        ), mock.patch.object(sys, "stdout", fake):
            agent_cli.clear_terminal()
        self.assertIn("\033[2J", fake.getvalue())


class AgentCliLoopTests(unittest.TestCase):
    """Drive agent_cli.main() with scripted input on any platform."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.project = pathlib.Path(self._tmp.name) / "proj"
        self.project.mkdir()
        self._original_root = engine.ROOT
        engine.set_project_root(self.project)
        self.addCleanup(engine.set_project_root, self._original_root)

    def _run_cli(self, inputs):
        printed = []

        def fake_print(*args, **_kwargs):
            printed.append(" ".join(str(a) for a in args))

        with mock.patch.object(
            agent_cli, "initialize_provider", return_value=("ollama", "test-model")
        ), mock.patch.object(
            agent_cli, "input_with_history", side_effect=list(inputs)
        ), mock.patch.object(agent_cli, "clear_terminal"), \
                mock.patch("builtins.print", side_effect=fake_print):
            result = agent_cli.main()
        return result, "\n".join(printed)

    def test_help_then_exit(self):
        result, output = self._run_cli(["/help", "/exit"])
        self.assertEqual(result, 0)
        self.assertIn("/commit", output)
        self.assertIn("Goodbye", output)

    def test_eof_exits_cleanly(self):
        with mock.patch.object(
            agent_cli, "initialize_provider", return_value=("ollama", "test-model")
        ), mock.patch.object(
            agent_cli, "input_with_history", side_effect=EOFError()
        ), mock.patch.object(agent_cli, "clear_terminal"), \
                mock.patch("builtins.print"):
            self.assertEqual(agent_cli.main(), 0)

    def test_project_switch_to_other_folder(self):
        other = pathlib.Path(self._tmp.name) / "other"
        other.mkdir()
        result, output = self._run_cli([f"/project {other}", "/exit"])
        self.assertEqual(result, 0)
        self.assertIn("Project switched", output)
        self.assertEqual(engine.ROOT, other.resolve())

    def test_empty_input_is_ignored(self):
        result, _output = self._run_cli(["", "   ", "/exit"])
        self.assertEqual(result, 0)

    def test_workspace_commands_manage_user_home_store(self):
        import json
        import os

        other = pathlib.Path(self._tmp.name) / "ws-other"
        other.mkdir()
        home = pathlib.Path(self._tmp.name) / "home"
        with mock.patch.dict(os.environ, {"SHAI_HOME": str(home)}):
            result, output = self._run_cli([
                "/workspace create Mine",
                f"/workspace add {other}",
                "/workspace",
                "/exit",
            ])
        self.assertEqual(result, 0)
        self.assertIn("Created workspace 'Mine'", output)
        self.assertIn("Added", output)
        state_file = home / ".shai" / "workspaces.json"
        self.assertTrue(state_file.is_file())
        data = json.loads(state_file.read_text(encoding="utf-8"))
        folders = [f for ws in data["workspaces"] for f in ws["folders"]]
        self.assertIn(str(other.resolve()), folders)


class EntrypointSmokeTests(unittest.TestCase):
    """Subprocess smoke test: entry modules import on this platform."""

    def test_agent_and_chat_entrypoints_import_in_subprocess(self):
        code = (
            "import agent, chat; "
            "assert callable(agent.main), 'agent.main missing'; "
            "assert callable(chat.main), 'chat.main missing'; "
            "print('entrypoints-ok')"
        )
        proc = subprocess.run(
            [sys.executable, "-c", code],
            cwd=str(ROOT),
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout)
        self.assertIn("entrypoints-ok", proc.stdout)


class CiWorkflowTests(unittest.TestCase):
    def test_workflow_covers_all_desktop_platforms(self):
        text = (ROOT / ".github" / "workflows" / "tests.yml").read_text(encoding="utf-8")
        for needle in ("ubuntu-latest", "windows-latest", "macos-latest",
                       "xvfb-run", "pytest", "run_lint.py"):
            self.assertIn(needle, text)
        self.assertNotIn("rakes", text)
        self.assertNotIn("C:\\Users", text)


if __name__ == "__main__":
    unittest.main()
