#!/bin/sh
# Pushes the branch agent-probe to another repository, a private one: this repository's run logs are public,
# and the run needs an agent key or token for each job. The branch is one commit with no history, holding
# HEAD's files with scripts/agent-probe.yml as its only workflow, so no other workflow of this repository runs
# there. That workflow runs scripts/agent_probe.py for Claude Code, Codex and Copilot on windows-latest, with
# the secrets of that repository's environment windows-agent-probe. Delete the branch once the results are
# saved, and the environment with them.
#   sh scripts/agent-probe.sh push REMOTE     from a clean checkout: push the branch, made from HEAD
#   sh scripts/agent-probe.sh delete REMOTE   delete the branch there
set -eu
cd "$(dirname "$0")/.."

BRANCH=agent-probe

# Built in a temporary index and pushed by its id, so the checkout, its branch and its index are never touched.
push() {
  [ -z "$(git status --porcelain)" ] || { echo "agent-probe: commit or set aside your changes first" >&2; exit 1; }
  work=$(mktemp -d "${TMPDIR:-/tmp}/agent-probe.XXXXXX")
  trap 'rm -rf "$work"' EXIT
  GIT_INDEX_FILE="$work/index"
  export GIT_INDEX_FILE
  git read-tree HEAD
  git rm -r -q --cached --ignore-unmatch .github/workflows
  git update-index --add --cacheinfo "100644,$(git hash-object -w scripts/agent-probe.yml),.github/workflows/agent-probe.yml"
  commit=$(git commit-tree "$(git write-tree)" -m "Run each agent's command line on Windows as the deck does")
  git push -q "$1" "$commit:refs/heads/$BRANCH"
}

delete() {
  git push -q "$1" --delete "$BRANCH"
}

usage() {
  echo "usage: sh scripts/agent-probe.sh push|delete REMOTE" >&2
  exit 2
}

[ $# = 2 ] || usage
case $1 in
  push) push "$2" ;;
  delete) delete "$2" ;;
  *) usage ;;
esac
