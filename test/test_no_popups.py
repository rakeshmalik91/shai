"""Covers the ``SHAI_NO_POPUPS`` environment gate in ``modules.ui.popups``,
the ``--no-popups`` parameter of ``test/run_tests.py``, and dialog
self-suppression when popups are disabled."""

import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.ui import popups  # noqa: E402


class PopupsDisabledEnvTests(unittest.TestCase):
    def test_unset_means_popups_enabled(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertFalse(popups.is_popups_disabled())

    def test_truthy_values_disable_popups(self):
        for value in ("1", "true", "TRUE", "yes", "on", " On "):
            with self.subTest(value=value):
                with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: value}):
                    self.assertTrue(popups.is_popups_disabled())

    def test_falsy_values_mean_popups_enabled(self):
        for value in ("", "0", "false", "no", "off", "anything-else"):
            with self.subTest(value=value):
                with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: value}):
                    self.assertFalse(popups.is_popups_disabled())


class DialogSuppressionTests(unittest.TestCase):
    """With SHAI_NO_POPUPS set, dialogs must destroy themselves immediately
    instead of opening a window that would block a test run."""

    @classmethod
    def setUpClass(cls):
        import tempfile
        import tkinter as tk

        # modules.ui.gui_dialogs resolves pathlib.Path.home() at import
        # time; make sure it can resolve in minimal environments
        # (same workaround as test_no_sound.py).
        os.environ.setdefault("USERPROFILE", tempfile.gettempdir())
        os.environ.setdefault("HOME", tempfile.gettempdir())
        try:
            cls.root = tk.Tk()
        except tk.TclError as exc:
            raise unittest.SkipTest(f"Tk unavailable: {exc}")
        cls.root.withdraw()

    @classmethod
    def tearDownClass(cls):
        cls.root.destroy()

    def test_choice_dialog_returns_default_without_blocking(self):
        from modules.ui.gui_dialogs import _ChoiceDialog

        with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: "1"}):
            dialog = _ChoiceDialog("Title", "Message", [("OK", "ok")], default="ok")
        self.assertEqual(dialog.result, "ok")
        self.assertFalse(dialog.winfo_exists())

    def test_help_dialog_self_destructs(self):
        from modules.ui.gui_dialogs import HelpDialog

        with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: "1"}):
            dialog = HelpDialog(self.root)
        self.assertFalse(dialog.winfo_exists())

    def test_model_picker_dialog_self_destructs_with_defaults(self):
        from modules.ui.gui_dialogs import PROVIDERS, ModelPickerDialog

        with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: "1"}):
            dialog = ModelPickerDialog(self.root, next(iter(PROVIDERS)), "model-x")
        self.assertIsNone(dialog.selected)
        self.assertFalse(dialog.winfo_exists())

    def test_settings_dialog_self_destructs_with_defaults(self):
        from modules.ui.gui_dialogs import SettingsDialog

        with patch.dict(os.environ, {popups.NO_POPUPS_ENV_VAR: "1"}):
            dialog = SettingsDialog(self.root)
        self.assertIsNone(dialog.saved_vars)
        self.assertIsNone(dialog.saved_gui_settings)
        self.assertIsNone(dialog.saved_geometry)
        self.assertFalse(dialog.winfo_exists())


class RunTestsParameterTests(unittest.TestCase):
    def setUp(self):
        import importlib.util

        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        spec = importlib.util.spec_from_file_location(
            "run_tests", os.path.join(root, "test", "run_tests.py")
        )
        self.runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.runner)

    def test_parse_args_defaults_to_popups_enabled(self):
        args = self.runner.parse_args([])
        self.assertFalse(args.no_popups)

    def test_parse_args_no_popups_flag(self):
        args = self.runner.parse_args(["--no-popups"])
        self.assertTrue(args.no_popups)

    def test_apply_no_popups_sets_env_var(self):
        with patch.dict(os.environ, {}, clear=True):
            self.runner.apply_no_popups(True)
            self.assertEqual(os.environ.get("SHAI_NO_POPUPS"), "1")

    def test_apply_no_popups_false_leaves_env_alone(self):
        with patch.dict(os.environ, {}, clear=True):
            self.runner.apply_no_popups(False)
            self.assertNotIn("SHAI_NO_POPUPS", os.environ)

    def test_apply_no_popups_false_honours_inherited_env_var(self):
        with patch.dict(os.environ, {"SHAI_NO_POPUPS": "1"}):
            self.runner.apply_no_popups(False)
            self.assertEqual(os.environ.get("SHAI_NO_POPUPS"), "1")

    def test_env_var_name_matches_popups_module(self):
        self.assertEqual(self.runner.NO_POPUPS_ENV_VAR, popups.NO_POPUPS_ENV_VAR)


if __name__ == "__main__":
    unittest.main()
