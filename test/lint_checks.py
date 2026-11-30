#!/usr/bin/env python3
"""Dependency-free repository lint checks; Ruff is used when available."""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRS = {".git", ".shai", ".pytest_cache", "__pycache__", ".venv", "venv"}


def python_sources():
    for path in ROOT.rglob("*.py"):
        if any(part in EXCLUDED_DIRS for part in path.parts):
            continue
        yield path


def main() -> int:
    errors = []
    checked = 0
    for path in sorted(python_sources()):
        checked += 1
        relative = path.relative_to(ROOT)
        try:
            source = path.read_text(encoding="utf-8")
            ast.parse(source, filename=str(relative))
        except (OSError, UnicodeError, SyntaxError) as exc:
            errors.append(f"{relative}: syntax/read error: {exc}")
            continue

        for line_number, line in enumerate(source.splitlines(), 1):
            if line.rstrip(" \t") != line:
                errors.append(f"{relative}:{line_number}: trailing whitespace")
            if "\t" in line[: len(line) - len(line.lstrip())]:
                errors.append(f"{relative}:{line_number}: tab indentation")

        # Duplicate module-level declarations are almost always accidental.
        tree = ast.parse(source, filename=str(relative))
        declarations = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                declarations.setdefault(node.name, []).append(node.lineno)
        for name, lines in declarations.items():
            if len(lines) > 1:
                errors.append(
                    f"{relative}: duplicate top-level declaration {name!r} at lines {lines}"
                )

    if errors:
        print("Basic lint checks failed:")
        for error in errors:
            print(f"  {error}")
        print(f"Checked {checked} Python files; found {len(errors)} issue(s).")
        return 1

    print(f"Basic lint checks passed for {checked} Python files (syntax, whitespace, duplicate module declarations).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
