#!/bin/sh
# Text that must not appear in this repository. Exits 1 and prints each hit.
# Searches tracked and untracked files; ignored files are skipped.
# With --history it searches every commit on every ref instead: the lines each commit adds or
# removes, the paths it touches and its message. Text removed since, or left on a branch nobody
# merged, is still published with the history.
set -eu
cd "$(git rev-parse --show-toplevel)"

case "$#:${1-}" in
  0:) mode=tree ;;
  1:--history) mode=history ;;
  *) echo "usage: sh scripts/lint-public.sh [--history]" >&2; exit 2 ;;
esac

fail=0
self=':!scripts/lint-public.sh'
# The documents a reader of the public repository sees.
set -- README.md vscode/README.md docs SECURITY.md CONTRIBUTING.md

# check <label> <extended regex> <pathspec>...
check() {
  label=$1
  pattern=$2
  shift 2
  status=0
  git grep --untracked -nIiE "$pattern" -- "$@" "$self" || status=$?
  case $status in
    0) echo "lint-public: $label" >&2; fail=1 ;;
    1) ;;
    *) echo "lint-public: git grep failed for $label" >&2; fail=1 ;;
  esac
}

# history <label> <git log argument>...: prints each commit the arguments select.
history() {
  label=$1
  shift
  hits=$(git log --all "$@")
  if [ -n "$hits" ]; then
    printf '%s\n' "$hits"
    echo "lint-public: $label" >&2
    fail=1
  fi
}

if [ "$mode" = history ]; then
  # A check reads what each commit adds or removes, and each commit message, instead of the files.
  check() {
    label=$1
    pattern=$2
    shift 2
    history "$label in commits" -i -E -G "$pattern" --format='%h %s' --name-only -- "$@" "$self"
    history "$label in commit messages" -i -E --grep="$pattern" --format='%h %s'
  }
fi

check "private names" \
  'finky[-_ ]?(fund|models|ops)|agent[-_ ]?deck|finkydeck-vscode-planning' .
check "home paths" \
  '/Users/[a-z][a-z0-9._-]+/|/home/[a-z][a-z0-9._-]+/' . ':!vscode/package-lock.json'

if [ "$mode" = history ]; then
  # The folders .gitignore keeps on the contributor's machine.
  history "private folders in commits" \
    --format='%h %s' --name-only -- .claude/skills .agents/skills research_notes reports specs
  exit "$fail"
fi

# The organization name is allowed only as the repository, the extension id and the publisher,
# plus the conduct contact address in CODE_OF_CONDUCT.md.
hits=$(git grep --untracked -nIi 'finkyagents' -- . "$self" | awk '{
  l = tolower($0)
  if (index($0, "CODE_OF_CONDUCT.md:") == 1) gsub(/adam\.kielar@finkyagents\.ai/, "", l)
  gsub(/finkyagents\/finkydeck-vscode/, "", l)
  gsub(/finkyagents\.finkydeck/, "", l)
  gsub(/"publisher": *"finkyagents"/, "", l)
  if (l ~ /finkyagents/) print
}' || true)
if [ -n "$hits" ]; then
  printf '%s\n' "$hits"
  echo "lint-public: organization name outside the allowed forms" >&2
  fail=1
fi

check "history narration" \
  'predates the gate|(from )?before 0\.[0-9]+|seen on [0-9]+\.[0-9]|Measured:' \
  deck 'vscode/*.js' vscode/media scripts "$@"
check "private plan references" \
  'Phase 1[0-9]|research_notes/|reports/|ADR-[0-9]+' \
  deck 'vscode/*.js' vscode/media scripts "$@"
check "review-process residue" \
  'as requested|per (the )?review|Codex (found|flagged)|review finding|addressed (the )?feedback' \
  deck 'vscode/*.js' vscode/media scripts "$@"
check "assistant trailers" \
  'Co-Authored-By: Claude|Generated with \[Claude' .
check "gendered owner" \
  '(^|[^[:alnum:]_])(he|his|him)([^[:alnum:]_]|$)' deck

exit "$fail"
