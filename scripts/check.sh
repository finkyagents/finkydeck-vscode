#!/bin/sh
# The gate: lint, type check and tests. Run it before every commit; CI runs the same parts.
#   sh scripts/check.sh          everything
#   sh scripts/check.sh lint     ruff, ty, the repository lints and the documents' links (CI runs this on Linux)
#   sh scripts/check.sh test     the Python tests, each module in its own process, TEST_PROCESSES (4) at once
#                                (CI runs this on macOS and Windows)
#   sh scripts/check.sh vscode   the extension's type check, ESLint and tests, once vscode/package.json exists
#                                (CI runs this on Linux and Windows)
# The tests run on a Python 3.11 or newer that uv finds, not on whatever python3 comes first on PATH
# (macOS's own is 3.9). It is a base interpreter, not the project's .venv: tests that start python3 in a
# sandbox of their own can open .venv/bin through PATH but not the venv's lib. They run in UTF-8 mode: Python
# 3.11 on Windows otherwise reads and writes text in the console's code page, which has no emoji.
set -eu
cd "$(dirname "$0")/.."

lint() {
  uv run --locked ruff check
  # ty reads the deck as the system it runs on unless told which: check it as each system runs it, so every
  # machine gives the same answer and the Linux CI job finds what fails on Windows.
  uv run --locked ty check --error-on-warning --python-platform linux
  uv run --locked ty check --error-on-warning --python-platform darwin
  uv run --locked ty check --error-on-warning --python-platform win32
  sh scripts/lint-public.sh
  sh scripts/lint-platform.sh
  uv run --locked python scripts/check_docs.py
}

tests() {
  "$(uv python find --system '>=3.11')" -X utf8 scripts/run_tests.py  # 3.11: the oldest the deck supports
}

vscode() {
  [ -f vscode/package.json ] || return 0  # node_modules comes from `npm ci` in vscode/, run beforehand
  npm --prefix vscode run check
  npm --prefix vscode test
}

case ${1:-all} in
  lint) lint ;;
  test) tests ;;
  vscode) vscode ;;
  all) lint; tests; vscode ;;
  *) echo "usage: sh scripts/check.sh [lint|test|vscode]" >&2; exit 2 ;;
esac
