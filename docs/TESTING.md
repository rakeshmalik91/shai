# Testing

## GitHub Actions CI

`.github/workflows/tests.yml` runs on every push and pull request:

- **Lint job** (Ubuntu, Python 3.12): `python run_lint.py` (Ruff correctness
  gate from `pyproject.toml`) plus `compileall` including `gui.pyw`/`tray.pyw`.
- **Test matrix**: Ubuntu, Windows and macOS × Python 3.10, 3.11 and 3.12,
  running `python -m pytest -q` with `SHAI_NO_SOUND=1` and
  `SHAI_NO_POPUPS=1`. Linux GUI tests run under `xvfb-run` with Tk installed;
  GUI test modules are skipped when no Tk display is available, and always
  on macOS CI (headless runners have no reliable Aqua/Tk session and GUI
  tests can hang there; GUI coverage runs on Windows and Linux+Xvfb). A
  per-test timeout (`--timeout=120`, via `pytest-timeout`) turns any
  remaining hang into a failure with a stack trace instead of a stalled job. The test harness also normalizes `TMP`/`TEMP`/`TMPDIR` to
  the resolved long form (GitHub's Windows runners use the 8.3 short form,
  which otherwise never compares equal to resolved product paths).
  Multi-platform CLI
  behavior (scripted REPL input, platform-specific terminal clearing,
  entrypoint import smoke test) is covered by `test/test_cli_platform.py`
  on every OS in the matrix.

Run all automated checks locally from the repository root:

```sh
sh ./run_all_tests.sh
```
`run_all_tests.sh` delegates to `test/run_tests.py` and passes any arguments
through to it.

To run without sound (GUI sound cues and completion sounds stay silent):

```sh
python test/run_tests.py --no-sound
# or: sh ./run_all_tests.sh --no-sound
```

`--no-sound` sets `SHAI_NO_SOUND=1` for the test process and its pytest
subprocess. The same gate can be set directly in any environment:
`SHAI_NO_SOUND=1` (also `true`/`yes`/`on`) disables sound playback in
`modules/ui/speech.py`.

The runner:

1. Discovers and runs every `test/test_*.py` unittest suite.
2. Runs the same test directory with pytest when pytest is installed.
3. Compiles `agent.py`, `chat.py`, `modules/`, and `test/` with `compileall`.
4. Returns a non-zero exit code if unittest, pytest (when available), or
   compilation fails.

## Generated reports

Reports are written to `test/` and overwritten on each run:

| File | Purpose |
|---|---|
| `test_report.txt` | Human-readable run summary and detailed test output |
| `test_report.json` | Machine-readable status, timestamps, counts, and per-test outcomes |
| `test_report_pytest.xml` | JUnit-compatible pytest report; generated only when pytest is installed |

The runner uses only the Python standard library. Pytest is an optional
additional test pass.


## Repository-wide lint

Run `python run_lint.py` to lint Python sources across the repository. Install `requirements-dev.txt` to enable Ruff; its correctness-only configuration lives in `pyproject.toml` (`E9/F63/F7/F82/F811`, with a documented ignore for the exec-installed names in `modules/engine/agent_runtime.py`). Without Ruff the command runs the dependency-free syntax, whitespace, indentation, duplicate-declaration and duplicate-method checks in `test/lint_checks.py` (which also covers `.pyw` launchers). The complete `python test/run_tests.py` workflow also runs this lint step and records its result in the generated reports. See `docs/CODE_REVIEW.md` for the review findings behind these gates.

`run_all_tests.sh` (POSIX) and `run_all_tests.bat` (Windows) both locate a Python interpreter (`python3`/`python`/`py -3`) and delegate to the same cross-platform `test/run_tests.py`.
