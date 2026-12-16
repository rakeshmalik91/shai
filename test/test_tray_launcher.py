"""Regression tests for the standalone tray launcher (``tray.pyw``).

The original ``tray.pyw`` imported a Qt binding (PySide6/PyQt) and
crashed with ``ImportError: No Qt binding found`` on machines without
any Qt package installed. The launcher is now stdlib-only: it uses the
native Win32 tray icon in ``modules.ui.tray`` and spawns ``gui.pyw``
as a child process, so it must work with no Qt binding present.
"""

import os
import pathlib
import py_compile
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.ui import tray  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
QT_BINDINGS = ("PySide6", "PyQt6", "PyQt5", "PySide2")
QT_IMPORT_RE = re.compile(
    r"^\s*(?:import|from)\s+(?:PySide6|PyQt6|PyQt5|PySide2)\b", re.MULTILINE
)


class TrayLauncherNoQtTests(unittest.TestCase):
    def test_tray_module_source_has_no_qt_import(self):
        source = (ROOT / "modules" / "ui" / "tray.py").read_text(encoding="utf-8")
        self.assertIsNone(
            QT_IMPORT_RE.search(source),
            "modules/ui/tray.py must not import any Qt binding",
        )

    def test_tray_pyw_source_has_no_qt_import(self):
        source = (ROOT / "tray.pyw").read_text(encoding="utf-8")
        self.assertIsNone(
            QT_IMPORT_RE.search(source),
            "tray.pyw must not import any Qt binding",
        )
        self.assertIn("from modules.ui.tray import main", source)

    def test_tray_pyw_compiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            py_compile.compile(
                str(ROOT / "tray.pyw"),
                cfile=str(pathlib.Path(tmp) / "tray.pyc"),
                doraise=True,
            )

    def test_tray_pyw_imports_with_no_qt_binding_available(self):
        """Simulate the reported environment (no Qt installed) in a
        subprocess: block every Qt binding, then load tray.pyw."""
        code = (
            "import sys\n"
            f"for _name in {QT_BINDINGS!r}:\n"
            "    sys.modules[_name] = None\n"
            "import importlib.machinery, importlib.util\n"
            f"_loader = importlib.machinery.SourceFileLoader('tray_entry', {str(ROOT / 'tray.pyw')!r})\n"
            "_spec = importlib.util.spec_from_loader('tray_entry', _loader)\n"
            "_mod = importlib.util.module_from_spec(_spec)\n"
            "_loader.exec_module(_mod)\n"
            "assert callable(_mod.main), 'tray.pyw must expose main()'\n"
            "print('OK')\n"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            timeout=60,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("OK", result.stdout)


class LaunchGuiProcessTests(unittest.TestCase):
    def test_missing_gui_script_returns_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = pathlib.Path(tmp) / "gui.pyw"
            self.assertIsNone(tray.launch_gui_process(missing))

    def test_existing_gui_script_is_spawned_with_sys_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            script = pathlib.Path(tmp) / "gui.pyw"
            script.write_text("# stub\n", encoding="utf-8")
            with patch.object(tray.subprocess, "Popen") as popen:
                popen.return_value = MagicMock(name="proc")
                proc = tray.launch_gui_process(script)
            self.assertIs(proc, popen.return_value)
            popen.assert_called_once_with(
                [sys.executable, str(script)], cwd=str(script.parent)
            )


class TrayMainTests(unittest.TestCase):
    def _fake_tray_icon_class(self, on_start=None):
        instance = MagicMock(name="tray_icon")
        instance.start.return_value = True
        if on_start is not None:
            instance.start.side_effect = on_start
        cls = MagicMock(name="WindowsTrayIcon")
        cls.return_value = instance
        return cls, instance

    def test_main_returns_1_on_non_windows(self):
        with patch.object(os, "name", "posix"), patch.object(
            tray, "WindowsTrayIcon"
        ) as icon_cls:
            self.assertEqual(tray.main(), 1)
        icon_cls.assert_not_called()

    @unittest.skipUnless(
        sys.platform == "win32",
        "simulates the nt platform (pathlib.Path under a patched os.name "
        "cannot instantiate WindowsPath on POSIX hosts)",
    )
    def test_main_returns_1_when_tray_fails_to_start(self):
        icon_cls, instance = self._fake_tray_icon_class()
        instance.start.return_value = False
        with patch.object(os, "name", "nt"), patch.object(
            tray, "set_windows_app_id"
        ), patch.object(
            tray, "ensure_app_icons", return_value=(pathlib.Path("x.ico"), pathlib.Path("x.png"))
        ), patch.object(
            tray, "WindowsTrayIcon", icon_cls
        ):
            self.assertEqual(tray.main(), 1)
        instance.start.assert_called_once_with()
        instance.stop.assert_not_called()

    @unittest.skipUnless(sys.platform == "win32", "simulates the nt platform; see above")
    def test_main_click_launches_gui_once_and_exit_cleans_up(self):
        proc = MagicMock(name="gui_proc")
        proc.poll.return_value = None
        captured = {}

        def _start():
            kwargs = captured["kwargs"]
            # First click launches the GUI; a second click while it is
            # running must not spawn another process.
            kwargs["on_toggle_window"]()
            kwargs["on_toggle_window"]()
            # After the GUI exits, clicking again relaunches it.
            proc.poll.return_value = 0
            kwargs["on_toggle_window"]()
            kwargs["on_exit"]()
            return True

        icon_cls, instance = self._fake_tray_icon_class(on_start=_start)

        def _capture_icon(*args, **kwargs):
            captured["args"] = args
            captured["kwargs"] = kwargs
            return instance

        icon_cls.side_effect = _capture_icon

        with patch.object(os, "name", "nt"), patch.object(
            tray, "set_windows_app_id"
        ), patch.object(
            tray, "ensure_app_icons", return_value=(pathlib.Path("x.ico"), pathlib.Path("x.png"))
        ), patch.object(
            tray, "WindowsTrayIcon", icon_cls
        ), patch.object(
            tray, "launch_gui_process", return_value=proc
        ) as launch, patch.object(
            tray, "_terminate_process"
        ) as terminate:
            self.assertEqual(tray.main(), 0)

        self.assertEqual(launch.call_count, 2)
        instance.stop.assert_called_once_with()
        terminate.assert_called_once_with(proc)


if __name__ == "__main__":
    unittest.main()
