"""Ollama runtime lifecycle and local model management for ShAI.

Pure-stdlib module (subprocess, pathlib, urllib.request, json, threading)
responsible for discovering the Ollama binary, starting/stopping the server,
and talking to its HTTP API (tags, show, pull, delete).

Runtime process management and HTTP API calls live here; the Tkinter GUI only
renders state and forwards user actions. This module never imports tkinter.
"""
from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_MODELS_DIR = Path.home() / ".shai" / "ollama" / "models"

PROBE_TIMEOUT = 1.5
READY_POLL_TIMEOUT = 10.0
PULL_TIMEOUT = 300.0
DELETE_TIMEOUT = 30.0

OLLAMA_EXE = "ollama.exe" if os.name == "nt" else "ollama"

_LOGGER = None  # set lazily to avoid a hard dependency on logging_config at import


def _logger():
    global _LOGGER
    if _LOGGER is None:
        from modules.logging_config import get_logger

        _LOGGER = get_logger("shai.ollama_manager")
    return _LOGGER


def _project_root() -> Path:
    """Return the shai project root (parent of the ``modules`` package)."""
    return Path(__file__).resolve().parents[1]


def _bundled_binary() -> Path | None:
    """Return the bundled Ollama binary path when present, else ``None``."""
    candidate = _project_root() / "runtime" / "ollama" / OLLAMA_EXE
    return candidate if candidate.is_file() else None


def ollama_release_asset() -> str:
    """Return the Ollama release asset filename for the current platform."""
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows" and machine in ("amd64", "x86_64"):
        return "ollama-windows-amd64.zip"
    if system == "darwin":
        if machine in ("arm64", "aarch64"):
            return "ollama-darwin-arm64.zip"
        return "ollama-darwin-amd64.zip"
    if system == "linux":
        if machine in ("aarch64", "arm64"):
            return "ollama-linux-arm64.zip"
        return "ollama-linux-amd64.zip"
    raise RuntimeError(f"Unsupported platform for ollama binary: {system} {machine}")


def download_ollama_binary(on_progress=None) -> Path | None:
    """Download the Ollama release binary into ``runtime/ollama/``.

    Fetches the latest release asset from the Ollama GitHub repository,
    extracts it, and returns the path to the bundled binary. Progress is
    reported via ``on_progress(bytes_downloaded, total_bytes)``. Returns
    ``None`` on failure.
    """
    dest_dir = _project_root() / "runtime" / "ollama"
    dest_dir.mkdir(parents=True, exist_ok=True)

    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/ollama/ollama/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "ShAI"},
        )
        with urllib.request.urlopen(req, timeout=30.0) as response:
            release = json.loads(response.read().decode("utf-8"))
    except Exception:
        _logger().exception("Could not fetch ollama latest release")
        return None

    asset_name = ollama_release_asset()
    asset = None
    for item in release.get("assets") or []:
        if item.get("name") == asset_name:
            asset = item
            break
    if asset is None:
        _logger().error("Ollama asset %s not found in latest release", asset_name)
        return None

    download_url = asset["browser_download_url"]
    tmp_zip = dest_dir / (asset_name + ".part")

    try:
        with urllib.request.urlopen(download_url, timeout=300.0) as response:
            total = int(response.headers.get("Content-Length", 0) or 0)
            downloaded = 0
            with tmp_zip.open("wb") as out:
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)
                    if callable(on_progress):
                        try:
                            on_progress(downloaded, total)
                        except Exception:
                            _logger().exception("ollama download progress callback raised")
    except Exception:
        _logger().exception("Could not download ollama binary")
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    try:
        if asset_name.endswith(".zip"):
            with zipfile.ZipFile(tmp_zip) as zf:
                zf.extractall(dest_dir)
        else:  # .tar.gz
            with tarfile.open(tmp_zip, "r:gz") as tf:
                tf.extractall(dest_dir)
        tmp_zip.unlink(missing_ok=True)
    except Exception:
        _logger().exception("Could not extract ollama binary")
        try:
            tmp_zip.unlink(missing_ok=True)
        except OSError:
            pass
        return None

    binary = dest_dir / OLLAMA_EXE
    if not binary.is_file():
        # Some archives place the binary in a subdirectory.
        for candidate in dest_dir.rglob(OLLAMA_EXE):
            binary = candidate
            break

    if os.name != "nt":
        try:
            binary.chmod(0o755)
        except OSError:
            pass

    return binary if binary.is_file() else None


def resolve_ollama_binary(mode: str = "auto") -> Path | None:
    """Resolve the Ollama binary path.

    ``"auto"``: bundled ``runtime/ollama/ollama(.exe)`` first, then
    ``shutil.which("ollama")``.
    ``"bundled"``: require the bundled binary.
    ``"system"``: require ``shutil.which("ollama")``.

    Returns ``None`` when the requested binary cannot be found.
    """
    if mode == "bundled":
        return _bundled_binary()
    if mode == "system":
        found = shutil.which("ollama")
        return Path(found) if found else None
    # "auto": prefer bundled, fall back to system.
    bundled = _bundled_binary()
    if bundled is not None:
        return bundled
    found = shutil.which("ollama")
    return Path(found) if found else None


def is_ollama_running(base_url: str = DEFAULT_BASE_URL) -> bool:
    """Quick ``GET /api/tags`` probe with a short timeout."""
    try:
        req = urllib.request.Request(base_url.rstrip("/") + "/api/tags", method="GET")
        with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as response:
            return response.status == 200
    except Exception:
        return False


class OllamaManager:
    """Manages an Ollama server subprocess and its HTTP API.

    Attributes track whether ShAI owns the server subprocess so that only
    processes we spawned are terminated; an already-running system instance is
    reused without spawning a duplicate.
    """

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        models_dir: Path | str | None = None,
        runtime_mode: str = "auto",
    ):
        self.base_url = str(base_url).rstrip("/")
        self.models_dir = Path(models_dir) if models_dir else DEFAULT_MODELS_DIR
        self.runtime_mode = runtime_mode
        self._process: subprocess.Popen | None = None
        self._owned_by_shai = False
        self._lock = threading.Lock()

    # ------------------------------------------------------------------ #
    # Lifecycle
    # ------------------------------------------------------------------ #

    def is_running(self) -> bool:
        """Probe ``GET /api/tags`` with a short timeout."""
        return is_ollama_running(self.base_url)

    def start(self) -> tuple[bool, str]:
        """Start the Ollama server if it is not already running.

        Reuses an already-running system instance (``owned_by_shai = False``)
        instead of spawning a duplicate. Otherwise spawns
        ``[binary, "serve"]`` with ``OLLAMA_HOST`` and ``OLLAMA_MODELS`` set
        (and ``CREATE_NO_WINDOW`` on Windows), then polls ``/api/tags`` for up
        to ``READY_POLL_TIMEOUT`` seconds.

        Returns ``(started, message)``.
        """
        with self._lock:
            if self.is_running():
                self._owned_by_shai = False
                self._process = None
                return False, "already running"

            binary = resolve_ollama_binary(self.runtime_mode)
            if binary is None:
                return False, "ollama binary not found"

            env = dict(os.environ)
            parsed_url = urllib.parse.urlparse(self.base_url)
            env["OLLAMA_HOST"] = parsed_url.netloc or "127.0.0.1:11434"
            env["OLLAMA_MODELS"] = str(self.models_dir)

            startupinfo = None
            creationflags = 0
            if os.name == "nt":
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                creationflags |= subprocess.CREATE_NO_WINDOW

            try:
                self.models_dir.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                return False, f"could not create models dir: {exc}"

            try:
                self._process = subprocess.Popen(
                    [str(binary), "serve"],
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    startupinfo=startupinfo,
                    creationflags=creationflags,
                )
            except OSError as exc:
                self._process = None
                return False, f"could not start ollama: {exc}"

            self._owned_by_shai = True

            deadline = time.time() + READY_POLL_TIMEOUT
            last_error = ""
            while time.time() < deadline:
                if self._process.poll() is not None:
                    last_error = f"process exited with code {self._process.returncode}"
                    break
                if self.is_running():
                    return True, "started"
                time.sleep(0.25)

            self._owned_by_shai = False
            # Clean up timed-out process so it is not left orphaned in background.
            if self._process is not None and self._process.poll() is None:
                try:
                    self._process.terminate()
                    self._process.wait(timeout=2)
                except Exception:
                    try:
                        self._process.kill()
                    except Exception:
                        pass
            self._process = None
            return False, last_error or "timed out waiting for server"

    def _kill_process_tree(self, pid: int) -> None:
        """Best-effort termination of a process and its children on Windows."""
        if os.name != "nt":
            return
        try:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
                timeout=5,
            )
        except Exception:
            pass

    def _force_stop_external(self) -> bool:
        """Best-effort stop of any running Ollama server processes."""
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        try:
            if os.name == "nt":
                for exe in ("ollama_llama_server.exe", "ollama.exe"):
                    subprocess.run(
                        ["taskkill", "/IM", exe, "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=creationflags,
                        timeout=5,
                    )
            else:
                subprocess.run(
                    ["pkill", "-f", "ollama serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=5,
                )
        except Exception:
            return False
        deadline = time.time() + 3.0
        while time.time() < deadline:
            if not self.is_running():
                return True
            time.sleep(0.2)
        return not self.is_running()

    def stop(self, force: bool = False) -> bool:
        """Terminate the subprocess if ShAI owns it (or any Ollama server when ``force=True``).

        Also called on ShAI ``_exit_app()`` when configured. Returns True when
        the server was terminated.
        """
        with self._lock:
            if self._process is None or not self._owned_by_shai:
                self._process = None
                self._owned_by_shai = False
                if force:
                    return self._force_stop_external()
                return False
            terminated = False
            pid = getattr(self._process, "pid", None)
            try:
                if os.name == "nt" and isinstance(pid, int) and pid > 0:
                    self._kill_process_tree(pid)
                self._process.terminate()
                try:
                    self._process.wait(timeout=5)
                    terminated = True
                except subprocess.TimeoutExpired:
                    try:
                        self._process.kill()
                        self._process.wait(timeout=5)
                        terminated = True
                    except Exception:
                        pass
            except Exception:
                pass
            self._process = None
            self._owned_by_shai = False
            if not terminated and force:
                return self._force_stop_external()
            return terminated

    # ------------------------------------------------------------------ #
    # Model management APIs
    # ------------------------------------------------------------------ #

    def list_models(self) -> list[dict]:
        """``GET /api/tags`` -> list of installed model dicts.

        Each dict: ``name``, ``size``, ``modified_at``, ``parameter_size``,
        ``quantization_level``, ``family``.
        """
        try:
            req = urllib.request.Request(self.base_url + "/api/tags", method="GET")
            with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as response:
                data = json.loads(response.read().decode("utf-8") or "{}")
        except Exception:
            return []
        if not isinstance(data, dict):
            return []
        models = []
        for item in data.get("models") or []:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("model")
            if not isinstance(name, str) or not name.strip():
                continue
            details = item.get("details") or {}
            if not isinstance(details, dict):
                details = {}
            models.append(
                {
                    "name": name.strip(),
                    "size": item.get("size", 0),
                    "modified_at": item.get("modified_at", ""),
                    "parameter_size": details.get("parameter_size"),
                    "quantization_level": details.get("quantization_level"),
                    "family": details.get("family"),
                }
            )
        return models

    def show_model(self, model: str) -> dict:
        """``POST /api/show`` -> model detail dict (context_length, etc.)."""
        try:
            payload = json.dumps({"model": model}).encode("utf-8")
            req = urllib.request.Request(
                self.base_url + "/api/show",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=PROBE_TIMEOUT) as response:
                info = json.loads(response.read().decode("utf-8") or "{}")
            return info if isinstance(info, dict) else {}
        except Exception:
            return {}

    def pull_model(
        self,
        model: str,
        on_progress=None,
        cancel_event: threading.Event | None = None,
    ) -> bool:
        """``POST /api/pull`` with ``stream: true``.

        Streams NDJSON events (``status``, ``digest``, ``completed``,
        ``total``) and invokes ``on_progress(status, digest, completed,
        total)`` for each. Setting ``cancel_event`` aborts the download by
        closing the HTTP response. Returns True when the pull reports
        ``success``.
        """
        payload = json.dumps({"model": model, "stream": True}).encode("utf-8")
        req = urllib.request.Request(
            self.base_url + "/api/pull",
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            response = urllib.request.urlopen(req, timeout=PULL_TIMEOUT)
        except Exception:
            return False

        try:
            with response:
                for raw_line in response:
                    if cancel_event is not None and cancel_event.is_set():
                        return False
                    line = raw_line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line.decode("utf-8"))
                    except (ValueError, UnicodeDecodeError):
                        continue
                    if not isinstance(event, dict):
                        continue
                    status = event.get("status", "")
                    digest = event.get("digest", "")
                    completed = event.get("completed", 0)
                    total = event.get("total", 0)
                    if callable(on_progress):
                        try:
                            on_progress(status, digest, completed, total)
                        except Exception:
                            _logger().exception("ollama progress callback raised")
                    if status == "success":
                        return True
            return True
        finally:
            try:
                response.close()
            except Exception:
                pass

    def delete_model(self, model: str) -> bool:
        """``DELETE /api/delete`` -> removes the model from disk."""
        try:
            payload = json.dumps({"name": model}).encode("utf-8")
            req = urllib.request.Request(
                self.base_url + "/api/delete",
                data=payload,
                headers={"Content-Type": "application/json"},
                method="DELETE",
            )
            with urllib.request.urlopen(req, timeout=DELETE_TIMEOUT) as response:
                return response.status in (200, 204)
        except Exception:
            return False


# Module-level convenience wrappers over a default manager instance. These
# mirror the named functions described in the bundling plan while keeping
# stateful operations (start/stop/pull) on the OllamaManager class so they
# can be instantiated and mocked independently in tests.
_DEFAULT_MANAGER: OllamaManager | None = None


def _default_manager() -> OllamaManager:
    global _DEFAULT_MANAGER
    if _DEFAULT_MANAGER is None:
        _DEFAULT_MANAGER = OllamaManager()
    return _DEFAULT_MANAGER


def start_ollama_server(
    base_url: str = DEFAULT_BASE_URL,
    models_dir: Path | str | None = None,
    runtime_mode: str = "auto",
) -> tuple[bool, str]:
    """Start the Ollama server using the shared default manager instance."""
    mgr = _default_manager()
    mgr.base_url = base_url.rstrip("/")
    mgr.models_dir = Path(models_dir).expanduser() if models_dir else DEFAULT_MODELS_DIR
    mgr.runtime_mode = runtime_mode
    return mgr.start()


def stop_ollama_server(force: bool = False) -> bool:
    """Stop the default manager's server if ShAI owns it (or any when ``force=True``)."""
    return _default_manager().stop(force=force)


def list_ollama_models(base_url: str = DEFAULT_BASE_URL) -> list[dict]:
    """List installed models on the default base URL."""
    return OllamaManager(base_url=base_url).list_models()


def pull_ollama_model(
    model: str,
    on_progress=None,
    cancel_event: threading.Event | None = None,
    base_url: str = DEFAULT_BASE_URL,
) -> bool:
    """Pull a model on the default base URL."""
    return OllamaManager(base_url=base_url).pull_model(model, on_progress=on_progress, cancel_event=cancel_event)


def delete_ollama_model(model: str, base_url: str = DEFAULT_BASE_URL) -> bool:
    """Delete a model on the default base URL."""
    return OllamaManager(base_url=base_url).delete_model(model)


__all__ = [
    "DEFAULT_BASE_URL",
    "DEFAULT_MODELS_DIR",
    "OllamaManager",
    "download_ollama_binary",
    "ollama_release_asset",
    "resolve_ollama_binary",
    "is_ollama_running",
    "start_ollama_server",
    "stop_ollama_server",
    "list_ollama_models",
    "pull_ollama_model",
    "delete_ollama_model",
]
