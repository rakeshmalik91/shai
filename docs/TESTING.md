# Testing

Run all automated checks from the repository root:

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

Run `python run_lint.py` to lint Python sources across the repository. Install `requirements-dev.txt` to enable Ruff (`ruff check`); otherwise the command runs the dependency-free syntax, whitespace, indentation, and duplicate top-level declaration checks. The complete `python test/run_tests.py` workflow also runs this lint step and records its result in the generated reports.
