"""Portability regressions: no machine-specific paths, portable runners,
hardened dependency-free lint, and the root ``__init__`` compatibility shim.

These guard the fixes from the whole-repo review (docs/CODE_REVIEW.md) so a
developer-specific ``C:\\Users\\...`` path or a ``python3``-only runner cannot
silently creep back in and break other machines/CI.
"""

import pathlib
import sys
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class PortableConfigTests(unittest.TestCase):
    def test_pytest_ini_has_no_machine_specific_paths(self):
        text = (ROOT / "pytest.ini").read_text(encoding="utf-8")
        self.assertNotIn("C:\\", text)
        self.assertNotIn("rakes", text)
        self.assertNotIn("pytest-env", text)

    def test_gui_tests_have_no_hardcoded_user_profile(self):
        text = (ROOT / "test" / "test_gui.py").read_text(encoding="utf-8")
        self.assertNotIn("rakes", text)
        self.assertNotIn(r"C:\Users", text)

    def test_shell_runner_falls_back_across_interpreter_names(self):
        text = (ROOT / "run_all_tests.sh").read_text(encoding="utf-8")
        for name in ("python3", "python", "py"):
            self.assertIn(name, text)

    def test_windows_batch_runner_exists(self):
        text = (ROOT / "run_all_tests.bat").read_text(encoding="utf-8")
        self.assertIn("run_tests.py", text)

    def test_agent_cli_does_not_use_os_system(self):
        text = (ROOT / "modules" / "ui" / "agent_cli.py").read_text(encoding="utf-8")
        self.assertNotIn("os.system", text)
        self.assertIn("def clear_terminal", text)

    def test_ruff_config_documents_exec_install_false_positives(self):
        text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertIn("F821", text)
        self.assertIn("agent_runtime", text)
        self.assertIn("F82", text)


class LintCheckTests(unittest.TestCase):
    def _load_checker(self):
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "shai_lint_checks_under_test", ROOT / "test" / "lint_checks.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_detects_duplicate_method(self):
        checker = self._load_checker()
        source = (
            "class App:\n"
            "    def _render(self):\n"
            "        return 1\n"
            "    def _render(self):\n"
            "        return 2\n"
        )
        errors = checker.check_source(pathlib.Path("x.py"), source)
        self.assertTrue(any("duplicate method App._render" in e for e in errors), errors)

    def test_detects_duplicate_top_level_and_trailing_whitespace(self):
        checker = self._load_checker()
        source = "def f():\n    return 1\n\ndef f(): \n    return 2\n"
        errors = checker.check_source(pathlib.Path("x.py"), source)
        self.assertTrue(any("duplicate top-level" in e for e in errors), errors)
        self.assertTrue(any("trailing whitespace" in e for e in errors), errors)

    def test_clean_source_passes(self):
        checker = self._load_checker()
        source = "class App:\n    def _render(self):\n        return 1\n"
        self.assertEqual(checker.check_source(pathlib.Path("x.py"), source), [])

    def test_sources_include_pyw_launchers(self):
        checker = self._load_checker()
        names = {path.name for path in checker.python_sources()}
        self.assertIn("gui.pyw", names)
        self.assertIn("tray.pyw", names)


class RootInitShimTests(unittest.TestCase):
    def test_root_init_delegates_to_agent_runtime(self):
        from modules.engine import agent_runtime

        module = __import__("__init__")
        # Lazy PEP 562 delegation: same objects, package semantics preserved.
        self.assertIs(module.load_config, agent_runtime.load_config)
        self.assertIs(module.ask_model, agent_runtime.ask_model)


if __name__ == "__main__":
    unittest.main()
