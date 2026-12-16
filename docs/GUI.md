# ShAI Desktop GUI

ShAI includes a standard-library Tkinter desktop GUI (`modules/ui/gui.py` and `modules/ui/tray.py`) with no third-party runtime dependencies.

## Launching

Run with a console attached:

```sh
python3 gui.py
```

Or launch on Windows without a console window (by double-clicking `gui.pyw` or running `pythonw`):

```sh
pythonw gui.pyw
```

You can also pass initial project folders on the command line:

```sh
pythonw gui.pyw /path/to/project
# Multiple folders seed one workspace with a chat tab per folder:
pythonw gui.pyw /path/to/project-a /path/to/project-b
```

If no project path is passed, Shai restores the last opened project from `~/.shai/app_state.json` and the open tabs/workspaces from `~/.shai/workspaces.json` (see below).

## Chat Tabs & Workspaces

Under the top toolbar, one workspace row holds, left to right: the **`Chats:` dropdown** (wide — it expands to fill the row — listing the open chat tabs; selecting an entry switches to that tab; `●` marks a busy chat), a **`+`** new-chat button, a `✕` button that closes the selected chat, and on the **right edge** a **☰ hamburger button** (labelled with the active workspace name) whose menu switches workspaces and offers "Add folder to this workspace…". The Files and Worktree sidebar panels (whichever is showing, plus the separate Worktree window if open) re-root to the active tab's folder on every tab switch and on `/project` switches. The window minimum width is 450px for the main area — 770px total while a 320px sidebar is showing — so the chat area is never squeezed below its usable width. Together they manage **workspaces** (named groups of project folders) and **open chat tabs**, so several chats can be triggered in parallel — on the same folder or on different repositories. A tab opened on a folder adopts that folder's default provider/model from its `.shai/model_routing.json`; per-folder configuration (approvals, routing, task plan, backups, access grants, command config overlay, logs and history) follows the active tab's folder — see [Configuration](CONFIGURATION.md#per-folder-configuration-in-multi-folder-workspaces).

- **☰ hamburger (right edge)**: switch the active workspace via its menu (the active workspace is ticked; "Add folder to this workspace…" is also in the menu). Each workspace holds multiple folders; switching activates that workspace's first open tab (creating one if needed).
- **`+`** (or `Ctrl+T`): open a new chat tab in the active workspace for the current folder. Right-clicking the same button opens a folder picker instead: the chosen folder is added to the active workspace and a tab is opened for it. (There is intentionally only one button — left-click for this folder, right-click for another folder.)
- **`Chats:` dropdown + `✕`**: the dropdown lists every open tab (labelled by folder title and mode, with `●` while busy and a queued-count suffix); selecting one switches to it. The `✕` button closes the selected chat (`Ctrl+W` / `/closetab` do the same; closing a busy tab cancels its request). The last remaining tab cannot be closed.
- **Per-tab state**: every tab keeps its own conversation history (loaded from that folder's `.shai/history.json`), mode (Ask/Read-Only/Agent), provider/model selection, message queue, input draft, transcript, and Stop/cancel button. Switching tabs swaps all of these; output produced by a background tab is rendered into that tab's own transcript.
- **Parallel triggering**: sending a message in one tab never blocks sending in another — each tab's worker starts immediately and shows its own busy state. Because the shared engine (`modules/engine/agent_runtime.py`) keeps process-global project/provider/task state, actual engine turns are serialized through an engine lock in trigger order: a worker syncs the engine to its tab's folder/provider/model/cancel event only after acquiring the lock, so tabs on different repositories can never race on global state. Messages sent to a tab that is already busy queue within that tab only, exactly as before.
- **Slash commands**: `/newtab`, `/closetab`, `/tabs`, and `/workspace` (`list`, `add <path>`, `create <name>`) work in the GUI input as well as in the agent CLI (where they operate on the same store).

### Persistence (`~/.shai/workspaces.json`)

Workspaces and the list of open tabs (workspace, folder, title, mode and provider/model snapshot per tab, plus the active tab/workspace) are stored in **`<user-home>/.shai/workspaces.json`** — never inside a project repository. See [Configuration](CONFIGURATION.md#user-home-workspaces-and-open-tabs) for the file format. On startup, tabs whose folders no longer exist are skipped; if no state exists yet, a `Default` workspace is seeded with the initial project (or the legacy `last_project`).

## Modes

Switch modes anytime from the **Mode** dropdown in the top toolbar or via slash commands:

| Mode | Command | Behavior |
|------|---------|----------|
| **Ask (Chat Only)** | `/ask` | Regular conversation without project tools. |
| **Read-Only (Inspect)** | `/read-only`, `/ro` | Chat with read-only project inspection tools. |
| **Agent (Code & Tools)** | `/code` | Full coding agent with file editing, Git, and command tools. |

## Interface Overview

- **Top Toolbar**:
  - **Mode dropdown**: Switch between Ask, Read-Only, and Agent modes.
  - **Project button (`📁 <name>`)**: Shows the active project folder name (full path in tooltip and window title `ShAI - <project path>`) and opens a folder picker.
  - **Settings button (`⚙`)**: Opens the centered API token settings dialog (`/settings`).
- **Quick Action Bar**:
  - `Status` (`/status`), `Files` (`/files`), `Diff` (`/diff`), `Commit` (`/commit`), `Push` (`/push`), `?` (`/help`), and `Reset` (`/reset`, with confirmation prompt).
  - **🔒/🔓 Auto-approve** (beside `?`): toggles YES_TO_ALL — when ON, every tool action runs without a per-action approval prompt; when OFF, each action asks. Persisted per project in `.shai/approval_config.json` (`approve.all`). Disabled while a turn is running.
  - **📎 Attach** (beside auto-approve): opens a file picker and inserts the chosen file paths into the prompt input. Disabled when the current model's `supported_input_types` is text-only, with a tooltip explaining why. Shortcut: `Ctrl+Shift+A`.
  - Reset and model/mode controls are disabled while Shai is processing; settings, help, auto-approve, attach, and sidebar navigation remain available when idle.
- **Approval sound**: a short alert chime plays whenever Shai asks for approval of a tool action, file change, or OS command (confirmation dialogs). Controlled by the **Play sound on listen start/stop/send** setting in `⚙` Settings (can be silenced with `SHAI_NO_SOUND=1`).
- **Chatbox**:
  - Renders user and ShAI messages in separate rounded WhatsApp-style bubbles with timestamps and spacing (user messages right-aligned in green; ShAI responses left-aligned in slate; restored history messages use muted colors separated from the current session by a `Current Session` divider), and renders Markdown tables as bordered grid tables.
  - Renders POSIX/ANSI SGR colors (`30–37`, `90–97`, bold, dim, underline) and routes `\r` spinner/progress updates to the bottom status bar.
  - **Collapsible tool-call batches**: Consecutive tool calls stay expanded while running and auto-collapse (`▶ N tool calls`) once complete. Tool parameters are formatted cleanly as `key=value` pairs.
  - **Inline boxed code, file, and diff containers**: Fenced code blocks (` ```lang `), unified diffs, and `/files` / file outputs render in horizontally scrollable bordered inline containers with **Copy**, **Popout (`↗`)**, and 4-line collapsible preview (click the header to expand or collapse). Diffs use inline syntax highlighting (`diff_file`, `diff_hunk`, `diff_add`, `diff_del`).
- **Above the Prompt Input**:
  - **Current Task List**: Appears automatically when `engine.TASK_PLAN` has active steps.
  - **Context Window Meter**: Shows estimated prompt tokens, model context limit, and a progress bar.
  - **Provider & Model Dropdowns**: Preloads available models for the active provider at startup; switching providers fetches models in the background.
- **Prompt Input, Mic & Send/Stop**:
  - `Enter` sends the message (if ShAI is busy, it queues the message and sends it automatically once the current turn finishes); `Shift+Enter` inserts a newline.
  - `Up` / `Down` arrows navigate persisted prompt history (`ConversationHistory.input_history()`).
  - **Mic button (`🎤`)**: Click `🎤`, press `Ctrl+M`, or say `"Shai"` / `"Hey Shai"` (local wake word) for **continuous listening** (automatically sends after a brief pause, or once ShAI finishes if busy, with subtle audio chimes on start, stop, and auto-send; saying `"stop"` or `"cancel"` while ShAI is busy cancels the active request, and saying `"stop listening"` or `"mute"` stops listening). While listening, the taskbar and system tray icons display a mic badge, and if ShAI is in the taskbar/background, heard speech is shown as a trimmed tray notification. Uses `sounddevice` + OpenAI (`OPENAI_API_KEY`) or Gemini (`GEMINI_API_KEY`) models configured under `speech_to_text` in `assets/model_routing.json` (with Windows `System.Speech` as fallback). Click or press `Ctrl+M` again to stop.
  - While a turn is running, **Send** becomes a red **Stop** button that cancels the active request (`IterationInterrupted`).

## Settings & API Tokens

Clicking `⚙` (or running `/settings`, or choosing **Settings** from the tray menu) opens the settings dialog with two tabs on the left:

- **GUI**: Toggle **Always on top**, **Start minimized**, **Minimize to system tray**, **Close to system tray**, **Minimize to system tray when out of focus**, **Play sound on listen start/stop/send**, separate success/error completion sounds, and **Disable listening (speech input)** (persisted in `~/.shai/app_state.json`).
- **Tokens**:
  - Configures `OPENROUTER_API_KEY`, `GEMINI_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, and `KILO_API_KEY`.
  - Tokens are applied immediately to `os.environ`, saved to `~/.shai/tokens.json`, and (on Windows when checked) persisted to `HKEY_CURRENT_USER\Environment`.
  - On startup, the GUI loads unset tokens from `~/.shai/tokens.json` and Windows `HKEY_CURRENT_USER\Environment`.

## System Tray & Persistence

- **Windows System Tray** (`modules/ui/tray.py`):
  - Uses `assets/icons/shai.ico` / `assets/icons/shai.png` (and `shai_mic.*` while listening) for the taskbar, window, and system tray icon.
  - Closing (`X`) or minimizing the window hides it to the system tray.
  - Left-clicking the tray icon toggles (shows/hides) the window; right-clicking opens **Open ShAI**, **Start listening** / **Stop listening**, **Settings**, **Restart app**, and **Exit**.
- **State Persistence**:
  - Window size, position, maximized state, active mode, listening state, window open/tray state, GUI settings, Settings dialog geometry, and `last_project` are saved in `~/.shai/app_state.json`.
  - Workspaces and open chat tabs are saved in `~/.shai/workspaces.json` and restored on the next launch.
  - Default geometry is 30% of screen width × 80% of screen height, anchored at the bottom-right corner.
  - Conversation messages and prompt input history are restored per project from `<project>/.shai/history.json`.


The Settings dialog saves changes when **Save** is clicked or when the title-bar close button is used. Use **Cancel** to discard edits.
