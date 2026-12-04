#!/bin/sh
# Commit messages must not credit a coding tool: no co-author or "generated with" lines naming one.
# A human contributor's Signed-off-by stays. Usage: lint-commits.sh <revision range>, e.g. origin/main..HEAD.
# Exits 1 and prints each offending commit.
set -eu
range=$1
tools='claude|anthropic|copilot|codex|openai|gemini|cursor'
coauthor='^co-authored-by'
generated='generated (with|by)'
commits=$(git rev-list "$range")  # an assignment, so a bad range stops the script
fail=0
for commit in $commits; do
  hits=$(git log -1 --format=%B "$commit" | grep -inE "$coauthor:.*($tools)|$generated .*($tools)" || true)
  if [ -n "$hits" ]; then
    printf '%s\n%s\n' "$(git log -1 --format='%h %s' "$commit")" "$hits"
    fail=1
  fi
done
[ "$fail" -eq 0 ] || echo "lint-commits: remove the tool-attribution lines from these commits" >&2
exit "$fail"
