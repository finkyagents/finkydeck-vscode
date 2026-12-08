#!/bin/sh
# Pushes the branch agent-probe to another repository on GitHub, a private one: this repository's run logs are
# public, and the run needs an agent key or token for each job. The branch is one commit with no history, holding
# HEAD's files with scripts/agent-probe.yml as its only workflow, so no other workflow of this repository runs
# there. That workflow runs scripts/agent_probe.py for Claude Code, Codex and Copilot on windows-latest, with
# the secrets of that repository's environment windows-agent-probe. Delete the branch once the results are
# saved, and the environment with them.
#   sh scripts/agent-probe.sh push OWNER/NAME     from a clean checkout: push the branch, made from HEAD
#   sh scripts/agent-probe.sh delete OWNER/NAME   delete the branch there
set -eu
cd "$(dirname "$0")/.."

BRANCH=agent-probe
ENVIRONMENT=windows-agent-probe
SECRETS="ANTHROPIC_API_KEY OPENAI_API_KEY COPILOT_GITHUB_TOKEN"

# A name the environment lacks would be filled, unseen, from a secret of the same name the repository or its
# organisation holds, so the run starts only once the environment holds all three.
check() {
  held=$(gh secret list --repo "github.com/$1" --env "$ENVIRONMENT" --json name --jq '.[].name') ||
    { echo "agent-probe: cannot list the secrets of the environment $ENVIRONMENT of $1" >&2; exit 1; }
  missing=""
  for name in $SECRETS; do
    printf '%s\n' "$held" | grep -qx "$name" || missing="$missing $name"
  done
  [ -z "$missing" ] || { echo "agent-probe: the environment $ENVIRONMENT of $1 lacks$missing" >&2; exit 1; }
}

# Built in a temporary index and pushed by its id, so the checkout, its branch and its index are never touched.
push() {
  [ -z "$(git status --porcelain)" ] || { echo "agent-probe: commit or set aside your changes first" >&2; exit 1; }
  check "$1"
  work=$(mktemp -d "${TMPDIR:-/tmp}/agent-probe.XXXXXX")
  trap 'rm -rf "$work"' EXIT
  GIT_INDEX_FILE="$work/index"
  export GIT_INDEX_FILE
  git read-tree HEAD
  git rm -r -q --cached --ignore-unmatch .github/workflows
  git update-index --add --cacheinfo "100644,$(git hash-object -w scripts/agent-probe.yml),.github/workflows/agent-probe.yml"
  commit=$(git commit-tree "$(git write-tree)" -m "Run each agent's command line on Windows as the deck does")
  git push -q "https://github.com/$1.git" "$commit:refs/heads/$BRANCH"
}

delete() {
  git push -q "https://github.com/$1.git" --delete "$BRANCH"
}

usage() {
  echo "usage: sh scripts/agent-probe.sh push|delete OWNER/NAME" >&2
  exit 2
}

# OWNER/NAME on github.com alone: the secrets are read where the branch is pushed, whatever host gh defaults to.
[ $# = 2 ] || usage
printf '%s\n' "$2" | grep -Eqx '[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9_.-]+' || usage
case $2 in */.|*/..) usage ;; esac
case $1 in
  push) push "$2" ;;
  delete) delete "$2" ;;
  *) usage ;;
esac
