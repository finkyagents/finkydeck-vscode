#!/bin/sh
# CI runs on Linux and macOS only, and the deck and the extension both stop at once on anything but macOS.
# This makes the branch windows-probe, which is never merged: both guards admit Windows there, and
# scripts/windows-probe.yml becomes its workflow. That runs the Python and extension tests and the deck's own
# commands on windows-latest, keeps going past each failure and uploads every log. Delete the branch once
# its logs are saved. On that branch the tests that check each guard refuses Windows fail, as they should.
#   sh scripts/windows-probe.sh          from a clean checkout: push the branch, made from HEAD, to origin
#   sh scripts/windows-probe.sh edit     only the edits, in this tree, with no git
#   sh scripts/windows-probe.sh delete   delete the branch on origin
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

# Print file $1 with the line $2 in place of the line $3.
swap() {
  awk -v old="$2" -v new="$3" '$0 == old { print new; next } { print }' "$1"
}

check_guards() {
  check deck/__main__.py "$DECK_GUARD"
  check vscode/model.js "$EXTENSION_GUARD"
}

edit() {
  check_guards
  swap deck/__main__.py "$DECK_GUARD" "$DECK_OPEN" > deck/__main__.py.tmp
  mv deck/__main__.py.tmp deck/__main__.py
  swap vscode/model.js "$EXTENSION_GUARD" "$EXTENSION_OPEN" > vscode/model.js.tmp
  mv vscode/model.js.tmp vscode/model.js
  mkdir -p .github/workflows
  cp scripts/windows-probe.yml .github/workflows/windows-probe.yml
}

# Stage file $2, whose content is in $1, in the temporary index.
stage() {
  mode=$(git ls-files -s -- "$2" | cut -d" " -f1)
  git update-index --add --cacheinfo "${mode:-100644},$(git hash-object -w -- "$1"),$2"
}

# The commit is built in a temporary index from HEAD and pushed by its id: the checkout, its branch and its
# index are never touched, so a failure anywhere leaves them as they were and the script can simply run again.
# The checkout must be clean so that the guards it checks are the ones HEAD has.
push() {
  [ -z "$(git status --porcelain)" ] || { echo "windows-probe: commit or set aside your changes first" >&2; exit 1; }
  check_guards
  work=$(mktemp -d "${TMPDIR:-/tmp}/windows-probe.XXXXXX")
  trap 'rm -rf "$work"' EXIT
  swap deck/__main__.py "$DECK_GUARD" "$DECK_OPEN" > "$work/deck"
  swap vscode/model.js "$EXTENSION_GUARD" "$EXTENSION_OPEN" > "$work/model"
  GIT_INDEX_FILE="$work/index"
  export GIT_INDEX_FILE
  git read-tree HEAD
  stage "$work/deck" deck/__main__.py
  stage "$work/model" vscode/model.js
  stage scripts/windows-probe.yml .github/workflows/windows-probe.yml
  commit=$(git commit-tree "$(git write-tree)" -p HEAD -m "Run the tests on Windows with the platform guards off")
  git push -q origin "$commit:refs/heads/$BRANCH"
}

delete() {
  git push -q origin --delete "$BRANCH"
}

case ${1:-push} in
  push) push ;;
  edit) edit ;;
  delete) delete ;;
  *) echo "usage: sh scripts/windows-probe.sh [edit|delete]" >&2; exit 2 ;;
esac
