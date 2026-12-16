# Whole-repo code review — findings and hardening

Baseline at review time: 439 tests passed, 4 skipped (`pytest`), dependency-free
lint passed. The findings below were fixed in the hardening commit unless marked
*remaining*.

## Fixed

| # | Finding | Fix |
|---|---------|-----|
| 1 | `pytest.ini` hard-coded one developer's `C:\Users\rakes` profile/temp dirs and required the `pytest-env` plugin (unknown-option warning without it). Broke every other machine and any Linux/macOS CI. | Portable `pytest.ini` (no absolute paths); defaults moved to `conftest.py` (`SHAI_NO_SOUND`/`SHAI_NO_POPUPS` via `setdefault`, headless-Tk skip). `pytest-env` dropped from dev requirements. |
| 2 | `test/test_gui.py` hard-coded `USERPROFILE=C:\Users\rakes` and unconditionally replaced `termios`/`tty` in `sys.modules`, which also hides the real modules on POSIX. | `setdefault` from `Path.home()` (portable); `termios`/`tty` mocks only on Windows. |
| 3 | `run_all_tests.sh` assumed `python3` exists (fails on Windows `py`/`python`-only machines); no Windows runner. | Interpreter fallback `python3 → python → py -3`; added `run_all_tests.bat`. |
| 4 | `modules/ui/gui.py` defined `_format_tool_batch_header`, `_toggle_tool_batch`, `_update_tool_batch_header`, `_append_tool_event` twice (identical shadow copies, ~80 dead lines). | Deleted the duplicate block; dependency-free lint and Ruff `F811` now catch redefinitions. |
| 5 | Root `__init__.py` was a 1,946-line stale copy of the engine (different limits/defaults) that drifted from `modules.engine.agent_runtime`. | Replaced with the same compatibility shim `agent.py` uses; `import __init__` now *is* `agent_runtime`. |
| 6 | `modules/ui/agent_cli.py` used `os.system("cls"/"clear")` (shell invocation). | `clear_terminal()` via `subprocess.run` without a shell, ANSI fallback, no-op when not a TTY. |
| 7 | Fallback lint missed `.pyw` launchers and duplicate *methods* (only top-level names). | `test/lint_checks.py` now checks `.py` + `.pyw`, duplicate methods, and is importable (`check_source`) with unit tests (`test/test_portability_and_lint.py`). |
| 8 | Ruff had no config: a default run reports ~790 style findings, so nobody could gate on it. | `pyproject.toml` enables correctness rules (`E9, F63, F7, F82, F811`) with a documented per-file ignore for the exec-installed names in `agent_runtime.py`. `run_lint.py` uses it. |
| 9 | Generated `test/test_report.*` were tracked and dirtied every test run; `.shai/logs` etc. were not ignored. | Reports and local `.shai` runtime state git-ignored and untracked. |
| 10 | README setup referenced non-existent `setup_keys.sample.sh` / `shai_config.sample.json` and only `python3`. | Corrected to `docs/sample.setup_keys.sh`, `assets/shai_config.json`, and per-OS interpreter names. |

## Remaining risks (documented, not yet restructured)

- **Exec-installed engine modules.** `modules/engine/*` store code as a
  `SOURCE` string and `exec()` it into `agent_runtime`'s namespace. This
  defeats type checkers/coverage and produces Ruff `F821` false positives
  (suppressed for that one file). Splitting them into real functions that
  take an explicit context is the correct long-term fix; it is a large
  refactor and was kept out of the hardening commit.
- **Process-global engine state.** `ROOT`, `PROVIDER`, `MODEL`, `TASK_PLAN`,
  `STATUS`, the interaction handler and the external cancel event are module
  globals in `agent_runtime`. The multi-tab GUI (see `docs/GUI.md`) therefore
  serializes engine turns behind a lock: tabs trigger in parallel, engine
  execution runs one turn at a time in trigger order, so two tabs on
  different projects can never race on global state.
- **`modules/ui/gui.py` size (~3,200 lines).** Rendering, queueing, speech,
  tray and persistence live in one class. New tab/workspace logic was added
  in focused modules (`modules/workspaces.py`, `modules/ui/gui_tabs.py`)
  rather than growing the monolith further, but a full split remains future work.
- **Broad `except Exception` handlers** (~90 sites) intentionally keep the GUI
  alive; they log. Tighten per-call-site as those areas are touched.

## Verification

```sh
python -m pytest -q                      # portable test run
python run_lint.py                       # Ruff (pyproject) or stdlib fallback
python test/run_tests.py --no-sound --no-popups   # full unittest+pytest+compile+lint
```
