#!/bin/sh
# Text that must not appear in this repository. Exits 1 and prints each hit.
# Searches tracked and untracked files; ignored files are skipped.
set -eu
cd "$(git rev-parse --show-toplevel)"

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

check "private names" \
  'finky[-_ ]?(fund|models|ops)|agent[-_ ]?deck|finkydeck-vscode-planning' .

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

check "home paths" \
  '/Users/[a-z][a-z0-9._-]+/|/home/[a-z][a-z0-9._-]+/' . ':!vscode/package-lock.json'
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
