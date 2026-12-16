# Bundling Ollama with ShAI & Managing Model Downloads

This document outlines the architecture, packaging, and UI design for bundling a local **Ollama** runtime with ShAI and managing local model downloads from a dedicated tab in **Settings**.

---

## 1. Goals

- **Zero-setup local AI**: Users can run ShAI completely offline/locally without manually installing Ollama or running `ollama pull` in a terminal.
- **Coexist cleanly with existing Ollama**: If a user already has Ollama running on `127.0.0.1:11434`, reuse it instead of conflicting on the port.
- **Non-blocking GUI management**: Start/stop the runtime, inspect installed models, stream download progress, cancel downloads, and delete models directly from **Settings → Ollama**.
- **Strict layer separation** (per `.agent/AGENT.md`): Runtime process management and HTTP API calls live in a UI-agnostic module; Tkinter only renders state and forwards user actions.

---

## 2. Packaging & Binary Layout

### Bundle Directory Structure

```text
shai/
├── gui.py / gui.pyw
├── runtime/
│   └── ollama/
│       ├── ollama.exe          # Windows binary (or `ollama` on macOS/Linux)
│       └── lib/                # Optional CUDA/ROCm/Vulkan runtime libs
└── THIRD_PARTY_NOTICES.md      # Include Ollama MIT license notice
```

### Build / Release Steps

1. **Fetch official Ollama release** during CI / release packaging (never commit binaries to Git; keep `runtime/` in `.gitignore`):
   - **Windows**: Extract `ollama-windows-amd64.zip` into `runtime/ollama/`.
   - **Linux / macOS**: Extract the platform archive and `chmod +x runtime/ollama/ollama`.
2. **Model storage location**:
   - Default to `~/.shai/ollama/models` (via `OLLAMA_MODELS` env var) when launching the bundled runtime, or allow overriding in Settings so models are preserved across ShAI upgrades.
   - If reusing an existing system Ollama daemon, models live in the system Ollama's configured store.
3. **Size considerations**:
   - Ship the core binary without pre-bundled `.gguf` weights so the installer stays compact; users pull models on demand from Settings.

---

## 3. Runtime Manager (`modules/ollama_manager.py`)

A pure-stdlib module (using `subprocess`, `pathlib`, `urllib.request`, `http.client`, `json`, `threading`) responsible for:

### Binary Discovery & Lifecycle

- `resolve_ollama_binary(mode="auto")`:
  - `"auto"`: Check `runtime/ollama/ollama(.exe)` first, then `shutil.which("ollama")`.
  - `"bundled"`: Require `runtime/ollama/ollama(.exe)`.
  - `"system"`: Require `shutil.which("ollama")`.
- `download_ollama_binary(on_progress)`:
  - Fetches the latest Ollama release asset from GitHub (`api.github.com/repos/ollama/ollama/releases/latest`) for the current platform (windows-amd64, darwin-arm64/amd64, linux-amd64/arm64), extracts it into `runtime/ollama/`, and returns the binary path. Progress reported via `on_progress(bytes_downloaded, total_bytes)`.
- `is_ollama_running(base_url="http://127.0.0.1:11434") -> bool`:
  - Quick `GET /api/tags` probe with a short timeout (`1.5s`).
- `start_ollama_server(...)`:
  - If `is_ollama_running()` is already `True`, attach without spawning a duplicate process (`owned_by_shai = False`).
  - Otherwise spawn `[binary, "serve"]` with:
    - `OLLAMA_HOST=127.0.0.1:11434`
    - `OLLAMA_MODELS=<configured_models_dir>`
    - `CREATE_NO_WINDOW` on Windows so no console window flashes.
  - Poll `/api/tags` up to ~10s until ready.
- `stop_ollama_server()`:
  - Only terminates the subprocess if `owned_by_shai` is `True` (also called on ShAI `_exit_app()` when configured).

### Startup behavior

The Ollama server is **never** started automatically on app launch or when entering the Settings → Ollama tab. It is only started when (a) the user explicitly clicks **Start** in the Ollama tab, (b) the user clicks **Download** for a model and the server is not running, or (c) `ollama_auto_start` is enabled and Ollama is the active chat provider. Opening Settings or the Ollama tab only probes status (async, off the UI thread) and never spawns a server.


### Model Management APIs

| Action | Ollama Endpoint | Behavior |
|--------|-----------------|----------|
| List installed | `GET /api/tags` | Returns `name`, `size`, `modified_at`, `details` (`parameter_size`, `quantization_level`, `family`). |
| Inspect model | `POST /api/show` | Reads `context_length` and capabilities (`tools`, `vision`, `thinking`). |
| Download / Pull | `POST /api/pull` (`stream: true`) | Reads NDJSON stream (`status`, `digest`, `completed`, `total`) and invokes progress callback; closing the HTTP response / setting `cancel_event` aborts the download. |
| Delete model | `DELETE /api/delete` | Removes `{"name": model_tag}` from disk. |

---

## 4. Settings UI: New `Ollama` Tab (`modules/ui/gui.py`)

Add a third tab on the left-hand sidebar of `SettingsDialog` (`GUI`, `Tokens`, `Ollama`):

```text
+---------------+---------------------------------------------------+
| GUI           | Ollama Runtime: ● Running (bundled)  [Start/Stop] |
| Tokens        | Models folder:  ~/.shai/ollama/models    [Browse] |
| > Ollama      |---------------------------------------------------|
|               | Installed Models                        [Refresh] |
|               |  qwen3.5:4b          2.7 GB   [Use] [Delete]      |
|               |  qwen2.5-coder:7b    4.7 GB   [Use] [Delete]      |
|               |---------------------------------------------------|
|               | Download Model                                    |
|               |  [ qwen2.5-coder:7b          v ]  [Download]      |
|               |  [████████████░░░░░░░░] 62%  1.7 / 2.7 GB         |
|               |  Status: pulling manifest / downloading layer...  |
+---------------+---------------------------------------------------+
```

### Key UI Details

1. **Runtime bar** (probed asynchronously off the UI thread, so opening Settings never freezes):
   - Status indicator (`Running (bundled)`, `Running (system)`, `Stopped`, or `Not found`), **Start** / **Stop** toggle button, and **Auto-start bundled Ollama on launch** checkbox.
   - When no Ollama binary is found and runtime mode is not `"system"`, a download banner appears and the bundled binary is **automatically fetched** from GitHub releases into `runtime/ollama/` on a background thread, with a progress bar. On failure, a warning dialog shows the expected binary path for manual placement.
2. **Installed models list**:
   - Displays each local model's name, formatted size, and quantization/parameter badge.
   - **Use** selects `ollama` + `<model>` as the active provider/model in the main window immediately.
   - **Delete** prompts for confirmation (`messagebox.askyesno`) and calls `DELETE /api/delete`.
3. **Model download controls**:
   - Editable `ttk.Combobox` with curated starter recommendations (e.g., `qwen3.5:4b`, `qwen2.5-coder:7b`, `llama3.2:3b`, `deepseek-r1:8b`, `gemma4:12b`) so users can either pick a preset or type any Ollama library tag.
   - **Download** switches to **Cancel** while pulling. All network/pull operations run on a background thread with UI updates posted via `after()` — no UI freezing.

### Redirect to Ollama settings

When the user switches the chat provider/model to **ollama** and either the Ollama binary is unavailable or the server has no installed models, ShAI automatically opens **Settings → Ollama** so the user can download the runtime binary and/or pull a model before chatting. The server is not started merely by switching to ollama; it is started only when the user explicitly starts it or initiates a model download.

---

## 5. Configuration Persistence

Add optional fields to `~/.shai/app_state.json` (GUI state) or `assets/shai_config.json`:

```json
{
  "ollama_runtime_mode": "auto",
  "ollama_auto_start": true,
  "ollama_models_dir": ""
}
```

- `ollama_runtime_mode`: `"auto"` (prefer bundled, fall back to system), `"bundled"`, or `"system"`.
- `ollama_auto_start`: Whether ShAI starts the bundled server automatically when `ollama` is the active provider (or on app startup).
- `ollama_models_dir`: Empty string uses `~/.shai/ollama/models`.

---

## 6. Testing Plan

1. **Unit tests (`test/test_ollama_manager.py`)**:
   - Binary resolution across `"auto"`, `"bundled"`, `"system"`.
   - Start/stop lifecycle with mocked `subprocess.Popen` and `/api/tags` probe (including reusing an already-running system instance without spawning).
   - Streaming NDJSON `/api/pull` progress parsing, cancellation, and `/api/delete` error handling.
2. **GUI tests (`test/test_gui.py`)**:
   - Verify `SettingsDialog` renders `{"gui", "tokens", "ollama"}` tabs.
   - Verify download progress updates, cancel button state, and model list refresh with mocked `ollama_manager` calls.
