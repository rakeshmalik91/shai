"""Per-folder project configuration must follow the active project root.

Guards the multi-folder workspace audit: ``set_project_root`` reloads the
task plan and legacy YES_TO_ALL flag, approval/backup/routing/access and
os-command overlays are read per project from ``<folder>/.shai``, and a
project-local ``command_config.json`` overlays the shipped assets config.
"""

import json
import pathlib
import sys
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules.engine import agent_runtime as engine  # noqa: E402
from modules.tools import common as tools_common  # noqa: E402


def _write_json(path: pathlib.Path, payload: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


class ProjectConfigSwitchingTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self._tmp.cleanup)
        base = pathlib.Path(self._tmp.name)
        self.proj_a = base / "proj-a"
        self.proj_b = base / "proj-b"
        self.proj_b.mkdir()
        self.proj_c = base / "proj-c"  # no .shai state at all
        self.proj_c.mkdir()
        self._orig_root = engine.ROOT
        self._orig_plan = list(engine.TASK_PLAN)

        _write_json(self.proj_a / ".shai" / "task.json",
                    {"tasks": [{"title": "A task", "status": "pending"}]})
        _write_json(self.proj_a / ".shai" / "approval_config.json", {"all": True})
        _write_json(self.proj_a / ".shai" / "backup_config.json",
                    {"enabled": True, "retention_days": 11})
        _write_json(self.proj_a / ".shai" / "project_access.json",
                    {"version": 1, "grants": [{"path": "a-only.txt", "view": True}]})
        _write_json(self.proj_a / ".shai" / "command_config.json",
                    {"marker_a": 1, "os_command": {"marker_a": "alpha"}})

        _write_json(self.proj_b / ".shai" / "task.json",
                    {"tasks": [{"title": "B task", "status": "in_progress"}]})
        _write_json(self.proj_b / ".shai" / "backup_config.json",
                    {"enabled": True, "retention_days": 22})
        _write_json(self.proj_b / ".shai" / "command_config.json",
                    {"marker_b": 2, "os_command": {"marker_b": "beta"}})

    def tearDown(self):
        engine.set_project_root(self._orig_root)
        engine.TASK_PLAN = self._orig_plan
        try:
            engine._load_task_plan()
        except Exception:
            pass

    def test_task_plan_reloads_per_project_and_clears_when_absent(self):
        engine.set_project_root(self.proj_a)
        self.assertEqual([t["title"] for t in engine.TASK_PLAN], ["A task"])
        engine.set_project_root(self.proj_b)
        self.assertEqual([t["title"] for t in engine.TASK_PLAN], ["B task"])
        # A folder with no task.json must not inherit the previous plan.
        engine.set_project_root(self.proj_c)
        self.assertEqual(engine.TASK_PLAN, [])

    def test_yes_to_all_and_approval_granted_follow_project_overlay(self):
        engine.set_project_root(self.proj_a)
        self.assertIs(engine.YES_TO_ALL, True)
        self.assertTrue(engine.approval_granted(include_all=True))
        engine.set_project_root(self.proj_b)
        self.assertEqual(engine.YES_TO_ALL, engine.load_yes_to_all())
        self.assertFalse(bool(engine.YES_TO_ALL) and engine.load_yes_to_all() is False
                         and engine.approval_granted(include_all=True))

    def test_backup_config_is_per_project(self):
        engine.set_project_root(self.proj_a)
        self.assertEqual(engine.load_backup_config()["retention_days"], 11)
        engine.set_project_root(self.proj_b)
        self.assertEqual(engine.load_backup_config()["retention_days"], 22)

    def test_project_access_grants_follow_tools_root(self):
        engine.set_project_root(self.proj_a)
        policy_a = tools_common.load_access_policy()
        self.assertTrue(any(g.get("path") == "a-only.txt" for g in policy_a["grants"]))
        engine.set_project_root(self.proj_b)
        policy_b = tools_common.load_access_policy()
        self.assertFalse(any(g.get("path") == "a-only.txt" for g in policy_b["grants"]))

    def test_project_command_config_overlays_assets_in_load_config(self):
        engine.set_project_root(self.proj_a)
        config_a = engine.load_config()
        self.assertEqual(config_a.get("marker_a"), 1)
        self.assertNotIn("marker_b", config_a)
        engine.set_project_root(self.proj_b)
        config_b = engine.load_config()
        self.assertEqual(config_b.get("marker_b"), 2)
        self.assertNotIn("marker_a", config_b)

    def test_project_command_config_overlays_os_command_settings(self):
        engine.set_project_root(self.proj_a)
        settings_a = engine._load_os_command_settings()
        self.assertEqual(settings_a.get("marker_a"), "alpha")
        self.assertNotIn("marker_b", settings_a)
        engine.set_project_root(self.proj_b)
        settings_b = engine._load_os_command_settings()
        self.assertEqual(settings_b.get("marker_b"), "beta")
        self.assertNotIn("marker_a", settings_b)

    def test_model_routing_default_is_per_project(self):
        from modules.model_routing import load_default_model

        _write_json(self.proj_a / ".shai" / "model_routing.json",
                    {"version": 1, "default": {"provider": "ollama", "model": "a-model"}})
        _write_json(self.proj_b / ".shai" / "model_routing.json",
                    {"version": 1, "default": {"provider": "gemini", "model": "b-model"}})
        self.assertEqual(load_default_model(self.proj_a)["model"], "a-model")
        self.assertEqual(load_default_model(self.proj_b)["model"], "b-model")


if __name__ == "__main__":
    unittest.main()
