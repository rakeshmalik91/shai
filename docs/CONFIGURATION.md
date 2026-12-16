# Configuration layout

Shared defaults and policies are stored under the Shai installation's `assets/`; project-specific runtime state and preferences are stored under `<selected-project>/.shai/`. The selected project is the CLI's current project (including a project selected or changed with `/project`); switching projects rebinds provider/model state, task state, history, logs, backups, approvals, routing, and access grants to the new root. **No runtime `.shai/` read, write, migration, or cleanup may be rooted in the Shai source/repository directory.**

- `assets/tools_registry.json` stores model-facing tool definitions and chat availability.

- `assets/shai_config.json` — core agent, runtime, retry, and safeguard settings.
- `assets/approval_config.json` — existing application-wide approval defaults and policy.
- `assets/project_access_config.json` — generic project path access defaults and administrator-authored path rules.
- `assets/provider_config.json` — provider endpoint/authentication overrides under `providers`.
- `assets/command_config.json` — Shai slash-command and OS command settings (`shai_command`, `os_command`).
- `.shai/model_config.json` — per-model technical limits and capabilities, including context windows, output limits, supported input/output content types, tool calling, structured output, and reasoning. Model-specific `overrides` take precedence over model metadata, which takes precedence over global `defaults`.


### Model metadata configuration

`.shai/model_config.json` is the project-local model metadata registry. Model keys use
`provider::model` so identifiers remain unambiguous across providers. The file
is divided into three layers:

- `defaults`: fallback values for attributes not advertised or configured.
- `models`: provider-discovered or curated metadata for each model.
- `overrides`: explicit user values, applied last and therefore highest priority.

Example:

```json
{
  "version": 1,
  "defaults": {
    "context_window": null,
    "max_output_tokens": null,
    "supported_input_types": ["text"],
    "supported_output_types": ["text"],
    "supports_tools": null,
    "supports_structured_output": null,
    "supports_reasoning": null
  },
  "models": {
    "provider::model-id": {
      "context_window": 128000,
      "max_output_tokens": 8192,
      "supported_input_types": ["text", "image"],
      "supported_output_types": ["text"],
      "supports_tools": true
    }
  },
  "overrides": {}
}
```

`null` means unknown; it does not mean unsupported. Content type arrays are
extensible, and additional provider/model attributes are preserved. Provider
model discovery updates `models` without replacing explicit `overrides`. The
old `context_window_config.json` format is migrated automatically when the new
file is absent.
- `assets/cli_config.json` — terminal/CLI presentation, tool-call display, reasoning display, and file-change display.
- `assets/logging_config.json` — log level, output location (`.shai/logs/` by default), rotation, retention, and console logging.
- `assets/command_registry.json` — natural-language command registry.

Runtime configuration loaders merge the split files for consumers that need a unified view. The default provider/model is defined by `default.provider` and `default.model` in `assets/model_routing.json`; the selected project's `.shai/model_routing.json` can override those values and also holds task-role routes. On startup, legacy selections from `provider_model.json` or top-level `provider`/`model` keys in `assets/shai_config.json` are migrated into the project's `model_routing.json` default, and the obsolete selection file is removed. Legacy `assets/model_config.json` is still moved to `.shai/model_config.json`. Discovered model capabilities and user overrides remain in `.shai/model_config.json`; provider endpoint and authentication overrides remain in `assets/provider_config.json`.


## Local Ollama context length

Ollama loads models with a small default context (`num_ctx=4096`) no matter how large the model's native window is (for example `qwen3.5:4b` advertises 262,144 tokens), and its OpenAI-compatible endpoint ignores `num_ctx` — prompts then fail with HTTP 400, "the prompt is longer than the context length currently available to the model". To avoid this, Shai talks to Ollama's **native** `/api/chat` endpoint and resolves `num_ctx` in this order (`modules/context_meter.py: resolve_context_limit`):

1. An explicit `context_window` for the model in `.shai/model_config.json` (set via the `/model` dialog's context-limit field) — honored as-is.
2. The model's native maximum from Ollama's `/api/show` (`model_info.*.context_length`), **capped at 32,768** so a 262k-capable model doesn't allocate a huge KV cache by default.
3. Ollama's 4096-token default when the model metadata can't be fetched.

History compaction is additionally **token-budgeted**: the char-based `agent_safeguards.max_history_chars` budget is capped by the resolved context (`history_char_budget`: context minus an output reserve, at 3.2 chars/token) in agent, Ask and Read-Only turns across the GUI, agent CLI and chat CLI, so prompts are compacted to fit *before* the request. If a provider still returns a context-overflow error (estimates can drift from real tokenizers), the turn compacts harder and retries up to 3 times instead of failing. `num_predict` is capped at the resolved `num_ctx` so the old flat `max_tokens=8192` can no longer exceed a small context window by itself.

## Interactive CLI approvals

Existing approval defaults and policy remain in `assets/approval_config.json` and are read as the baseline; Shai does not rewrite this file during interactive use. Only differences introduced through interactive approval prompts are stored in `<project-root>/.shai/approval_config.json`. OS-command permissions granted interactively (permanent executable, subcommand, exact-invocation, or allowlist choices) are saved in `<project-root>/.shai/os_command_approvals.json`. Static command allowlists, block rules, and platform policy remain in the shared `assets/command_config.json`. Legacy `approve` and `yes_to_all` values in `assets/shai_config.json` remain supported as a fallback.

### GUI auto-approve (YES_TO_ALL)

The GUI shows a **🔒/🔓 Auto-approve** button beside the `?` help button on the quick action bar. It toggles the legacy `YES_TO_ALL` flag (`approve.all` in `<project-root>/.shai/approval_config.json`):

- **OFF (default)**: every tool action (file edit, OS command, etc.) that requires approval shows a confirmation dialog before running.
- **ON**: all approval-required actions run without prompting. A short alert chime still plays when an approval would have been asked, so you know an action proceeded.

Clicking the button persists the choice to the active project's `.shai/approval_config.json`, and the flag follows the project root across workspace/tab switches (reloaded by `engine.set_project_root`). The button is disabled while a turn is running so the mode can't be flipped mid-turn.

## User-home workspaces and open tabs

Independent of any project repository, Shai keeps user-level workspace/tab configuration in **`<user-home>/.shai/workspaces.json`** (`~/.shai/workspaces.json`; set `SHAI_HOME` to relocate the base directory, mainly for tests). It is managed by `modules/workspaces.py` (`WorkspaceStore`) and written atomically after every change:

```json
{
  "version": 1,
  "active_workspace_id": "ws-…",
  "active_tab_id": "tab-…",
  "workspaces": [
    {"id": "ws-…", "name": "Default", "folders": ["/path/to/project-a", "/path/to/project-b"]}
  ],
  "tabs": [
    {"id": "tab-…", "workspace_id": "ws-…", "folder": "/path/to/project-a",
     "title": "project-a", "mode": "agent", "provider": "ollama", "model": "…"}
  ]
}
```

- A **workspace** is a named group of project folders. On first run a `Default` workspace is seeded with the initial project (or the legacy `last_project` from `~/.shai/app_state.json`).
- Each open GUI **tab** belongs to one workspace and is bound to one of its folders; that folder is the tab's engine project root. Tabs store only configuration (folder, title, mode, provider/model snapshot) — transcripts stay ephemeral and conversation history remains in each folder's own `.shai/history.json`.
- The GUI tab bar (`+ Folder`, `+ Tab`, workspace dropdown) and the `/workspace` slash commands (GUI and agent CLI) edit this file; `/project <path>` inside a tab also adds the folder to that tab's workspace.
- Corrupt or missing files degrade to an empty state and are recreated on the next save; tabs referencing deleted folders are skipped at restore.
- This file is *not* project state: it must never be written under `<project>/.shai/` or the Shai installation directory. (The GUI's older window/settings state remains in `~/.shai/app_state.json`, and API tokens in `~/.shai/tokens.json`.)

### Per-folder configuration in multi-folder workspaces

Every folder in a workspace (and therefore every tab, which is bound to one folder) has its own `<folder>/.shai/` state. Switching the active tab/folder — or syncing a tab's worker turn — calls `engine.set_project_root(folder)`, which re-points all of the following at that folder:

| Project-local file | How it is scoped |
|---|---|
| `history.json` (+ prompt history) | Per tab: each tab loads/saves its own folder's store. |
| `task.json` | `TASK_FILE` follows the synced root and `set_project_root` now **reloads `TASK_PLAN`** from the new folder (clearing it when the folder has no plan), so one folder's plan is never saved over another's. The task panel follows the engine-synced project. |
| `approval_config.json` (overlay on `assets/approval_config.json`) | Re-read on every approval check (`approval_granted`/`load_approval_settings`); the legacy in-memory `YES_TO_ALL` flag is also refreshed by `set_project_root`. |
| `os_command_approvals.json` | Re-read on every os-command settings load/persist, always under the synced root. |
| `command_config.json` | **New:** a project-local `.shai/command_config.json` now deep-merges over the shipped `assets/command_config.json` in both `load_config()` and the os-command settings loader (previously only the approvals overlay applied). |
| `model_routing.json` | Role routes are resolved per request against the tab's folder; a tab opened on a folder adopts that folder's default provider/model as its snapshot. Within an existing tab, `/project` keeps the tab's current provider/model (use `/model` to change it). Saving a new default via `/model`-style flows writes the active tab's folder — while another tab's turn holds the engine lock, only the tab snapshot is updated and the project default is intentionally not saved. |
| `model_config.json` | Metadata/context-window overrides are read from the active project's `.shai` on demand. |
| `project_access.json` (grants over `assets/project_access_config.json`) | Tools root follows `set_project_root`; grants are re-read per access check. |
| `backup_config.json`, `shai_backups/`, `logs/` | Backup policy/dir are read under the synced root per operation; logging resets to the new folder's `logs/` on switch (one timestamped log per switch). |
| `.shai/.gitignore` | Created/maintained per folder by `ensure_project_state` on switch. |

Shared installation configuration (`assets/shai_config.json`, provider/clI/logging sections, tool safeguards, retry and iteration limits) is intentionally **not** per-project; only the overlays above vary by folder. The agent CLI's `/project` gets the same reload behavior through `engine.set_project_root`; `chat.py` is a single-folder process per launch and switches its own root/history only.

## `.shai` Git ignore rules

Shai creates and maintains `.shai/.gitignore` with exactly these managed exclusions: `logs/`, `shai_backups/`, `task.json`, and `history.json`. It does not ignore the `.shai` directory or use a catch-all rule. Provider/model preferences, model metadata, interactive approval overrides, project access grants, routing configuration, and other files remain eligible for Git tracking. The approval baseline itself remains in `assets/approval_config.json`.

## Project path access policy

Generic project-access defaults and administrator-authored path rules live in
`assets/project_access_config.json`. This is a shared, application-level policy
file; it is separate from both the core `assets/shai_config.json` and each
project's user-approved grants in `.shai/project_access.json`.

Example `assets/project_access_config.json`:

```json
{
  "project_access": {
    "default": {
      "view": true,
      "edit": true,
      "truncate": false,
      "delete": false,
      "execute": true
    },
    "paths": [
      {"path": "src/**", "view": true, "edit": true},
      {"path": "secrets/**", "view": false, "edit": false, "execute": false},
      {"path": "docs/generated/**", "view": true, "edit": false}
    ]
  }
}
```

The project-local grant file is managed by Shai and should not normally be
edited manually. It contains versioned `grants` rules, for example:

```json
{
  "version": 1,
  "grants": [
    {"path": "private/**", "view": true, "edit": false,
     "truncate": false, "delete": false, "execute": false}
  ]
}
```

Permissions:

- `view` (`read` in prompts): read, list, search and inspect.
- `edit` (`write`): ordinary file creation or modification. Modifying an
  existing file also requires `view` because Shai must inspect the original to
  calculate a safe diff and show the change preview; creating a new file does
  not require read access.
- `truncate` (`write`): high-risk content reduction; separately enforced.
- `delete`: reserved for deletion tools; no general delete tool is enabled.
- `execute` (`exec`): controlled command working directories and execution targets.

When a policy blocks an operation in an interactive terminal, Shai displays
the exact path and requested capability, then asks for the grant scope:

1. This file/folder only.
2. Its immediate parent directory (including descendants).
3. Its level-2 parent directory (including descendants).
4. Deny this request.

Shai then asks which capabilities to grant: `read`, `write`, `delete`, `exec`,
`all`, or a comma-separated combination. `write` grants both ordinary edits
and high-risk truncation. `all` grants every supported capability. A denial or
invalid response does not persist anything. Grants are saved in the active
project's `.shai/project_access.json`, not in generic configuration. Existing
grants are merged for the same scope.

Generic rules are evaluated first; explicit project-local user grants are
evaluated afterward and can authorize a path blocked by a generic rule. This
allows a user to resolve a block interactively without weakening the generic
policy for other projects. A denial applies to the current request and is not
persisted. Non-interactive runs never prompt and remain denied.

- Paths are project-relative glob patterns. `**` matches descendants.
- Absolute paths, `..` traversal, and symlink escapes are rejected and cannot
  be approved through the prompt.
- Directory listing and recursive search omit denied paths; denied parent
  directories are pruned so their descendants are not disclosed.
- Access policy is independent of command/file approval settings. An approval
  does not itself grant path access.
- Missing or malformed generic policy falls back to built-in safe defaults.


## Project backup configuration

Automatic file backups are stored under `<project-root>/.shai/shai_backups/`.
Their cleanup policy is project-specific and lives in
`<project-root>/.shai/backup_config.json`:

```json
{
  "enabled": true,
  "retention_days": 1
}
```

If this file is missing or invalid, ShAI uses the safe defaults shown above.
The former `<project-root>/.shai_backups/` directory is migrated into the new
location during backup cleanup. Only the generated backup directory is ignored
by Git; `.shai/backup_config.json` remains available for project-specific policy.

## Logging location

Diagnostic logs are written to `<selected-project>/.shai/logs/` by default.
The legacy `logs/` configuration value is treated as `.shai/logs/`, and
existing files in the old root-level `logs/` directory are moved into the
canonical directory when logging initializes. A custom absolute or relative
`log_dir` remains supported.


## Model routing

`assets/model_routing.json` is the tracked default/template configuration. Its
`default` object supplies the fallback provider/model, while `models` declares
every supported task category with an empty candidate list. The active project's
`.shai/model_routing.json` can override the default and define task-specific
candidate lists. This project file can be committed to share the team's default
model and routing policy. Shai creates `<selected-project>/.shai/.gitignore` with rules for only `logs/`, `shai_backups/`, `task.json`, and `history.json`; other `.shai/` files, including model-routing defaults, approval state, and model metadata, remain eligible for version control.

For a populated example, see `assets/model_routing.sample.json`. Copy its
`default` and `models` entries into `.shai/model_routing.json` and replace every
`YOUR_*_MODEL` placeholder with an exact model identifier returned by that
provider's model discovery. The Ollama examples also require those models to
be installed locally.

Each category accepts an ordered candidate list. Lower `priority` numbers are
tried first:

```json
{
  "version": 1,
  "models": {
    "orchestrator": [
      {"provider": "ollama", "model": "qwen2.5:14b", "priority": 1},
      {"provider": "openrouter", "model": "vendor/model:free", "priority": 2}
    ],
    "planner": [],
    "code": [],
    "debug": [],
    "test": [],
    "chat": [],
    "commit_message": [],
    "review": [],
    "documentation": [],
    "research": []
  }
}
```

Supported categories are `orchestrator`, `planner`, `code`, `debug`, `test`,
`chat`, `commit_message`, `review`, `documentation`, and `research`. The
project file overrides only the categories it defines; unspecified categories
remain unconfigured. A candidate is selected only when its provider is
registered and its model appears in that provider's discovered model list.
Discovery results are cached briefly per project/provider. Invalid candidates
are skipped; missing roles, empty lists, unsupported versions, and exhausted
candidate lists fall back to the normal provider/model selected in Shai.

Chat requests use the `chat` role, Agent requests use `orchestrator`, and
commit-message generation from `/commit` and `/commit --message-only` uses
`commit_message`. The other roles are available for future task-specific call
sites as those workflows are split into independent model requests. Routing
does not change the default model saved by `/model`, provider credentials,
endpoint configuration, or context-window overrides.

Legacy `commit_message.provider` and `commit_message.model` fields are ignored
for model selection; the existing enable/prompt/pattern settings remain
separate.


### Empty model response retries

The `retry` object in `assets/shai_config.json` also controls successful API
responses that contain neither assistant text nor tool calls. This applies to
all registered providers, including Kilo and Kilo Free.

```json
"retry": {
  "empty_response_retry_enabled": true,
  "empty_response_max_retries": 2
}
```

- `empty_response_retry_enabled`: enables or disables retries for empty model
  responses.
- `empty_response_max_retries`: number of additional model requests after the
  initial empty response. `0` disables additional attempts; values are capped
  at `5`.

Each retry adds a temporary recovery instruction to a copy of the request
history. It does not permanently modify saved conversation history. A valid
text response or tool call ends the retry sequence immediately. Truncated
responses are handled by the existing truncation safeguards, not as empty
responses.
