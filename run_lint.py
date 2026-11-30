#!/usr/bin/env python3
"""Run repository-wide lint checks with Ruff or the stdlib fallback."""
from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent


def main() -> int:
    if importlib.util.find_spec("ruff"):
        command = [
            sys.executable, "-m", "ruff", "check", ".",
            "--exclude", ".git,.shai,.pytest_cache,__pycache__,.venv,venv",
        ]
        return subprocess.run(command, cwd=ROOT).returncode
    print("Ruff is not installed; running dependency-free repository lint checks.", flush=True)
    return subprocess.run(
        [sys.executable, "test/lint_checks.py"], cwd=ROOT
    ).returncode


if __name__ == "__main__":
    raise SystemExit(main())
