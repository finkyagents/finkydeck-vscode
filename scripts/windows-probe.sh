#!/bin/sh
# CI runs on Linux and macOS only, and the deck and the extension both stop at once on anything but macOS.
# This makes the branch windows-probe, which is never merged: both guards admit Windows there, and
# scripts/windows-probe.yml becomes its workflow. That runs the Python and extension tests and the deck's own
# commands on windows-latest, keeps going past each failure and uploads every log. Delete the branch once
# its logs are saved. On that branch the tests that check each guard refuses Windows fail, as they should.
#   sh scripts/windows-probe.sh          from a clean checkout: make the branch from HEAD, push it, come back
#   sh scripts/windows-probe.sh edit     only the edits, in this tree, with no git
#   sh scripts/windows-probe.sh delete   delete the branch here and on origin
set -eu
cd "$(dirname "$0")/.."

BRANCH=windows-probe
DECK_GUARD='if sys.platform != "darwin":'
DECK_OPEN='if sys.platform not in ("darwin", "win32"):'
EXTENSION_GUARD='  return platform === "darwin";'
EXTENSION_OPEN='  return platform === "darwin" || platform === "win32";'

# A guard that moved or changed would leave a run that stops at the guard and lists nothing: refuse instead.
check() {
  [ "$(grep -cxF -- "$2" "$1")" = 1 ] || { echo "windows-probe: $1 no longer has this line once: $2" >&2; exit 1; }
}

swap() {
  awk -v old="$2" -v new="$3" '$0 == old { print new; next } { print }' "$1" > "$1.tmp"
  mv "$1.tmp" "$1"
}

edit() {
  check deck/__main__.py "$DECK_GUARD"
  check vscode/model.js "$EXTENSION_GUARD"
  swap deck/__main__.py "$DECK_GUARD" "$DECK_OPEN"
  swap vscode/model.js "$EXTENSION_GUARD" "$EXTENSION_OPEN"
  mkdir -p .github/workflows
  cp scripts/windows-probe.yml .github/workflows/windows-probe.yml
}

# From HEAD, not origin/main: switching to another commit would rewrite this script while sh still reads it.
push() {
  [ -z "$(git status --porcelain)" ] || { echo "windows-probe: commit or set aside your changes first" >&2; exit 1; }
  git switch -q -c "$BRANCH"
  edit
  git add deck/__main__.py vscode/model.js .github/workflows/windows-probe.yml
  git commit -q -m "Run the tests on Windows with the platform guards off"
  git push -q -u origin "$BRANCH"
  git switch -q -
}

delete() {
  git push -q origin --delete "$BRANCH"
  git branch -q -D "$BRANCH"
}

case ${1:-push} in
  push) push ;;
  edit) edit ;;
  delete) delete ;;
  *) echo "usage: sh scripts/windows-probe.sh [edit|delete]" >&2; exit 2 ;;
esac
