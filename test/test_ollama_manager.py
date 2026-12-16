"""Unit tests for modules/ollama_manager.py."""
import io
import json
import pathlib
import sys
import threading
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from modules import ollama_manager  # noqa: E402


class FakePopen:
    def __init__(self, returncode=None):
        self.returncode = returncode
        self.terminated = False
        self.killed = False
        self.waited = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True

    def wait(self, timeout=None):
        self.waited = True
        return self.returncode

    def kill(self):
        self.killed = True


class FakeHttpResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        return json.dumps(self._payload).encode("utf-8") if self._payload is not None else b""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakePullResponse:
    def __init__(self, lines):
        self._lines = [line.encode("utf-8") + b"\n" for line in lines]
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        self.closed = True


class BinaryResolutionTests(unittest.TestCase):
    def setUp(self):
        self._bundled_patch = mock.patch.object(ollama_manager, "_bundled_binary")
        self._which_patch = mock.patch.object(ollama_manager.shutil, "which")
        self.mock_bundled = self._bundled_patch.start()
        self.mock_which = self._which_patch.start()
        self.mock_which.return_value = None

    def tearDown(self):
        self._bundled_patch.stop()
        self._which_patch.stop()

    def test_auto_prefers_bundled(self):
        self.mock_bundled.return_value = pathlib.Path("runtime/ollama/ollama.exe")
        self.assertEqual(
            ollama_manager.resolve_ollama_binary("auto"),
            pathlib.Path("runtime/ollama/ollama.exe"),
        )
        self.mock_which.assert_not_called()

    def test_auto_falls_back_to_system(self):
        self.mock_bundled.return_value = None
        self.mock_which.return_value = "/usr/bin/ollama"
        self.assertEqual(
            ollama_manager.resolve_ollama_binary("auto"), pathlib.Path("/usr/bin/ollama")
        )

    def test_auto_none_when_missing(self):
        self.mock_bundled.return_value = None
        self.mock_which.return_value = None
        self.assertIsNone(ollama_manager.resolve_ollama_binary("auto"))

    def test_bundled_requires_bundled(self):
        self.mock_bundled.return_value = pathlib.Path("runtime/ollama/ollama")
        self.assertEqual(ollama_manager.resolve_ollama_binary("bundled"), pathlib.Path("runtime/ollama/ollama"))

    def test_bundled_none_when_missing(self):
        self.mock_bundled.return_value = None
        self.assertIsNone(ollama_manager.resolve_ollama_binary("bundled"))

    def test_system_requires_system(self):
        self.mock_which.return_value = "/usr/local/bin/ollama"
        self.assertEqual(ollama_manager.resolve_ollama_binary("system"), pathlib.Path("/usr/local/bin/ollama"))

    def test_system_none_when_missing(self):
        self.mock_which.return_value = None
        self.assertIsNone(ollama_manager.resolve_ollama_binary("system"))


class IsRunningTests(unittest.TestCase):
    def test_is_running_probes_api_tags(self):
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["url"] = request.full_url
            captured["timeout"] = timeout
            return FakeHttpResponse({})

        with mock.patch.object(ollama_manager.urllib.request, "urlopen", side_effect=fake_urlopen):
            self.assertTrue(ollama_manager.is_ollama_running("http://127.0.0.1:11434"))
        self.assertEqual(captured["url"], "http://127.0.0.1:11434/api_tags".replace("_tags", "/tags"))
        self.assertEqual(captured["timeout"], 1.5)

    def test_is_running_false_on_connection_error(self):
        with mock.patch.object(
            ollama_manager.urllib.request, "urlopen", side_effect=OSError("refused")
        ):
            self.assertFalse(ollama_manager.is_ollama_running())


class StartStopTests(unittest.TestCase):
    def _make_manager(self, running_values):
        mgr = ollama_manager.OllamaManager()
        running_iter = iter(running_values)
        self.running_patch = mock.patch.object(
            ollama_manager, "is_ollama_running", side_effect=lambda base_url: next(running_iter)
        )
        self.running_patch.start()
        self.binary_patch = mock.patch.object(
            ollama_manager, "resolve_ollama_binary", return_value=pathlib.Path("fake/ollama.exe")
        )
        self.binary_patch.start()
        return mgr

    def tearDown(self):
        for attr in ("running_patch", "binary_patch", "popen_patch"):
            patch = getattr(self, attr, None)
            if patch is not None:
                patch.stop()

    def test_start_spawns_serve_and_waits_until_ready(self):
        popen = FakePopen(returncode=None)
        self.popen_patch = mock.patch.object(
            ollama_manager.subprocess, "Popen", return_value=popen
        )
        self.popen_patch.start()
        # Not running, then ready on first poll.
        mgr = self._make_manager([False, True])
        started, message = mgr.start()
        self.assertTrue(started)
        self.assertEqual(message, "started")
        self.assertTrue(mgr._owned_by_shai)
        popen_args = ollama_manager.subprocess.Popen.call_args.args[0]
        self.assertEqual(popen_args, [str(pathlib.Path("fake/ollama.exe")), "serve"])
        env = ollama_manager.subprocess.Popen.call_args.kwargs["env"]
        self.assertEqual(env["OLLAMA_HOST"], "127.0.0.1:11434")
        self.assertEqual(
            env["OLLAMA_MODELS"], str(pathlib.Path.home() / ".shai" / "ollama" / "models")
        )

    def test_start_reuses_already_running_without_spawning(self):
        self.popen_patch = mock.patch.object(ollama_manager.subprocess, "Popen")
        self.popen_patch.start()
        mgr = self._make_manager([True])
        started, message = mgr.start()
        self.assertFalse(started)
        self.assertEqual(message, "already running")
        self.assertFalse(mgr._owned_by_shai)
        ollama_manager.subprocess.Popen.assert_not_called()

    def test_start_binary_not_found(self):
        mgr = self._make_manager([False])
        self.binary_patch.stop()
        self.binary_patch = mock.patch.object(
            ollama_manager, "resolve_ollama_binary", return_value=None
        )
        self.binary_patch.start()
        started, message = mgr.start()
        self.assertFalse(started)
        self.assertEqual(message, "ollama binary not found")

    def test_stop_terminates_owned_process(self):
        popen = FakePopen(returncode=None)
        mgr = ollama_manager.OllamaManager()
        mgr._process = popen
        mgr._owned_by_shai = True
        self.assertTrue(mgr.stop())
        self.assertTrue(popen.terminated)
        self.assertTrue(popen.waited)
        self.assertFalse(mgr._owned_by_shai)

    def test_stop_does_not_terminate_unowned_process(self):
        popen = FakePopen(returncode=None)
        mgr = ollama_manager.OllamaManager()
        mgr._process = popen
        mgr._owned_by_shai = False
        self.assertFalse(mgr.stop())
        self.assertFalse(popen.terminated)
        self.assertFalse(mgr._owned_by_shai)


class ModelApiTests(unittest.TestCase):
    def setUp(self):
        self.mgr = ollama_manager.OllamaManager()
        self.urlopen_patch = mock.patch.object(ollama_manager.urllib.request, "urlopen")
        self.mock_urlopen = self.urlopen_patch.start()

    def tearDown(self):
        self.urlopen_patch.stop()

    def test_list_models_parses_tags(self):
        payload = {
            "models": [
                {
                    "name": "qwen3.5:4b",
                    "size": 2792420000,
                    "modified_at": "2024-01-01",
                    "details": {
                        "parameter_size": "4B",
                        "quantization_level": "q4_K_M",
                        "family": "qwen",
                    },
                },
                {"name": "qwen2.5-coder:7b", "size": 4700000000},
            ]
        }
        self.mock_urlopen.return_value = FakeHttpResponse(payload)
        models = self.mgr.list_models()
        self.assertEqual(len(models), 2)
        self.assertEqual(models[0]["name"], "qwen3.5:4b")
        self.assertEqual(models[0]["size"], 2792420000)
        self.assertEqual(models[0]["parameter_size"], "4B")
        self.assertEqual(models[0]["quantization_level"], "q4_K_M")
        self.assertEqual(models[0]["family"], "qwen")
        self.assertEqual(models[1]["name"], "qwen2.5-coder:7b")
        request = self.mock_urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api_tags".replace("_tags", "/tags"))

    def test_list_models_empty_on_error(self):
        self.mock_urlopen.side_effect = OSError("refused")
        self.assertEqual(self.mgr.list_models(), [])

    def test_show_model_returns_details(self):
        payload = {"model_info": {"qwen35.context_length": 262144}}
        self.mock_urlopen.return_value = FakeHttpResponse(payload)
        info = self.mgr.show_model("qwen3.5:4b")
        self.assertEqual(info, payload)
        request = self.mock_urlopen.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data), {"model": "qwen3.5:4b"})

    def test_pull_streams_ndjson_and_invokes_progress(self):
        lines = [
            json.dumps({"status": "pulling manifest"}),
            json.dumps({"status": "downloading", "digest": "sha256:abc", "completed": 500, "total": 1000}),
            json.dumps({"status": "success"}),
        ]
        self.mock_urlopen.return_value = FakePullResponse(lines)
        events = []
        cancel = threading.Event()
        ok = self.mgr.pull_model("qwen3.5:4b", on_progress=lambda *a: events.append(a), cancel_event=cancel)
        self.assertTrue(ok)
        self.assertEqual(events[0], ("pulling manifest", "", 0, 0))
        self.assertEqual(events[1], ("downloading", "sha256:abc", 500, 1000))
        self.assertEqual(events[2], ("success", "", 0, 0))
        request = self.mock_urlopen.call_args.args[0]
        self.assertEqual(request.method, "POST")
        self.assertEqual(json.loads(request.data), {"model": "qwen3.5:4b", "stream": True})

    def test_pull_cancellation_aborts(self):
        lines = [
            json.dumps({"status": "downloading", "completed": 100, "total": 1000}),
            json.dumps({"status": "downloading", "completed": 200, "total": 1000}),
        ]
        self.mock_urlopen.return_value = FakePullResponse(lines)
        events = []
        cancel = threading.Event()
        # Cancel after the first progress event.
        original = None

        def on_progress(status, digest, completed, total):
            events.append((status, completed))
            if len(events) == 1:
                cancel.set()

        ok = self.mgr.pull_model("qwen3.5:4b", on_progress=on_progress, cancel_event=cancel)
        self.assertFalse(ok)
        self.assertEqual(len(events), 1)
        self.assertTrue(self.mock_urlopen.return_value.closed)

    def test_delete_model_sends_delete_request(self):
        self.mock_urlopen.return_value = FakeHttpResponse({}, status=200)
        self.assertTrue(self.mgr.delete_model("qwen3.5:4b"))
        request = self.mock_urlopen.call_args.args[0]
        self.assertEqual(request.method, "DELETE")
        self.assertEqual(json.loads(request.data), {"name": "qwen3.5:4b"})

    def test_delete_model_returns_false_on_error(self):
        self.mock_urlopen.side_effect = OSError("refused")
        self.assertFalse(self.mgr.delete_model("qwen3.5:4b"))

    def test_start_and_stop_module_wrappers_share_manager(self):
        fake = FakePopen(returncode=None)
        with (
            mock.patch("modules.ollama_manager.resolve_ollama_binary", return_value=pathlib.Path("/usr/bin/ollama")),
            mock.patch("modules.ollama_manager.subprocess.Popen", return_value=fake),
            mock.patch("modules.ollama_manager.OllamaManager.is_running", side_effect=[False, True]),
            mock.patch("modules.ollama_manager.OllamaManager._kill_process_tree"),
            mock.patch("modules.ollama_manager._DEFAULT_MANAGER", None),
        ):
            ok, msg = ollama_manager.start_ollama_server()
            self.assertTrue(ok)
            self.assertEqual(msg, "started")
            self.assertTrue(ollama_manager.stop_ollama_server())
            self.assertTrue(fake.terminated)

    def test_start_timeout_cleans_up_spawned_process(self):
        fake = FakePopen(returncode=None)
        with (
            mock.patch("modules.ollama_manager.resolve_ollama_binary", return_value=pathlib.Path("/usr/bin/ollama")),
            mock.patch("modules.ollama_manager.subprocess.Popen", return_value=fake),
            mock.patch("modules.ollama_manager.OllamaManager.is_running", return_value=False),
            mock.patch("modules.ollama_manager.READY_POLL_TIMEOUT", 0.05),
            mock.patch("modules.ollama_manager.time.sleep"),
        ):
            ok, msg = self.mgr.start()
            self.assertFalse(ok)
            self.assertIn("timed out", msg)
            self.assertTrue(fake.terminated)
            self.assertIsNone(self.mgr._process)

    def test_stop_force_kills_external_when_unowned(self):
        with mock.patch.object(self.mgr, "_force_stop_external", return_value=True) as mock_force:
            self.assertFalse(self.mgr.stop())
            mock_force.assert_not_called()
            self.assertTrue(self.mgr.stop(force=True))
            mock_force.assert_called_once()


if __name__ == "__main__":
    unittest.main()
