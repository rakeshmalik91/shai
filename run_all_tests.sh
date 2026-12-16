#!/bin/sh
# Run all Shai tests and write reports under test/.
# Works on POSIX shells where the interpreter may be python3, python or py.
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
cd "$SCRIPT_DIR"
if command -v python3 >/dev/null 2>&1; then
  exec python3 test/run_tests.py "$@"
elif command -v python >/dev/null 2>&1; then
  exec python test/run_tests.py "$@"
elif command -v py >/dev/null 2>&1; then
  exec py -3 test/run_tests.py "$@"
else
  echo "error: no Python interpreter found (looked for python3, python, py)" >&2
  exit 127
fi
