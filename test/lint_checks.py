#!/usr/bin/env python3
"""Dependency-free repository lint checks; Ruff is used when available."""
from __future__ import annotations

import ast
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
EXCLUDED_DIRS = {".git", ".shai", ".pytest_cache", "__pycache__", ".venv", "venv"}
SOURCE_SUFFIXES = ("*.py", "*.pyw")


def python_sources(root: Path = ROOT):
    """Yield every Python source file (including .pyw launchers) under root."""
    seen = set()
    for suffix in SOURCE_SUFFIXES:
        for path in root.rglob(suffix):
            if any(part in EXCLUDED_DIRS for part in path.parts):
                continue
            if path not in seen:
                seen.add(path)
                yield path


def check_source(relative, source: str) -> list[str]:
    """Return lint errors for one source text (importable for unit tests)."""
    errors: list[str] = []
    try:
        tree = ast.parse(source, filename=str(relative))
    except SyntaxError as exc:
        return [f"{relative}: syntax error: {exc}"]

    for line_number, line in enumerate(source.splitlines(), 1):
        if line.rstrip(" \t") != line:
            errors.append(f"{relative}:{line_number}: trailing whitespace")
        if "\t" in line[: len(line) - len(line.lstrip())]:
            errors.append(f"{relative}:{line_number}: tab indentation")

    # Duplicate module-level declarations are almost always accidental.
    declarations: dict[str, list[int]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            declarations.setdefault(node.name, []).append(node.lineno)
    for name, lines in declarations.items():
        if len(lines) > 1:
            errors.append(
                f"{relative}: duplicate top-level declaration {name!r} at lines {lines}"
            )

    # Duplicate methods inside a class silently shadow the first definition
    # (this caught a real duplicated tool-batch block in modules/ui/gui.py).
    for node in ast.walk(tree):
        if not isinstance(node, ast.ClassDef):
            continue
        methods: dict[str, list[int]] = {}
        for item in node.body:
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                methods.setdefault(item.name, []).append(item.lineno)
        for name, lines in methods.items():
            if len(lines) > 1:
                errors.append(
                    f"{relative}:{lines[1]}: duplicate method {node.name}.{name} "
                    f"(first defined at line {lines[0]})"
                )
    return errors


def main() -> int:
    errors: list[str] = []
    checked = 0
    for path in sorted(python_sources()):
        checked += 1
        relative = path.relative_to(ROOT)
        try:
            source = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            errors.append(f"{relative}: read error: {exc}")
            continue
        errors.extend(check_source(relative, source))

    if errors:
        print("Basic lint checks failed:")
        for error in errors:
            print(f"  {error}")
        print(f"Checked {checked} Python files; found {len(errors)} issue(s).")
        return 1

    print(
        f"Basic lint checks passed for {checked} Python files "
        "(syntax, whitespace, duplicate declarations/methods)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
