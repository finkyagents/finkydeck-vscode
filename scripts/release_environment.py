"""Make or check the GitHub environment `release` that the Marketplace release job runs in.

The Marketplace's Trusted Publishing policy names this environment, so a job may publish only once the
maintainer has approved its run here. The maintainer must be its only reviewer, since any one listed reviewer
can approve. Admins cannot skip that approval, and self-review stays allowed: the maintainer both starts a
release and is its only reviewer.

    uv run --locked python scripts/release_environment.py create   make or update it, then check it
    uv run --locked python scripts/release_environment.py check    exit 1, naming each setting that differs

The repository comes from vscode/package.json and the reviewer from the `*` line of .github/CODEOWNERS;
--repo OWNER/NAME and --reviewer LOGIN override them. It calls `gh api`, signed in as a repository admin.
"""

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENVIRONMENT = "release"


class GhError(Exception):
    pass


def repository(root=ROOT):
    """OWNER/NAME of the repository the extension's manifest names."""
    package = json.loads((root / "vscode" / "package.json").read_text(encoding="utf-8"))
    found = re.fullmatch(r"https://github\.com/([^/]+/[^/]+?)(?:\.git)?", package["repository"]["url"])
    if not found:
        raise SystemExit(f"release_environment: vscode/package.json has no GitHub repository URL: {package['repository']['url']}")
    return found.group(1)


def maintainer(root=ROOT):
    """The login .github/CODEOWNERS gives every path."""
    for line in (root / ".github" / "CODEOWNERS").read_text(encoding="utf-8").splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[0] == "*":
            return fields[1].lstrip("@")
    raise SystemExit("release_environment: .github/CODEOWNERS has no owner for *")


def settings(user_id):
    """The body of `PUT /repos/{owner}/{repo}/environments/release`."""
    return {
        "wait_timer": 0,
        "prevent_self_review": False,
        "reviewers": [{"type": "User", "id": user_id}],
        "can_admins_bypass": False,
    }


def reviewer_name(entry):
    """A user's login, or `team ` and a team's slug, for one entry of a required_reviewers rule."""
    reviewer = entry.get("reviewer") or {}
    if entry.get("type") == "User":
        return reviewer.get("login", "?")
    return f"team {reviewer.get('slug') or reviewer.get('name', '?')}"


def problems(environment, login):
    """Each way the environment GitHub returned differs from what the release needs."""
    found = []
    if environment.get("can_admins_bypass") is not False:
        found.append("admins can bypass its protection rules: turn off admin bypass")
    rules = [rule for rule in environment.get("protection_rules") or [] if rule.get("type") == "required_reviewers"]
    listed = [reviewer_name(entry) for rule in rules for entry in rule.get("reviewers") or []]
    # Any one listed reviewer can approve a run, so the maintainer must be the only one.
    if [name.lower() for name in listed] != [login.lower()]:
        found.append(f"{login} must be the only required reviewer; it lists {', '.join(listed) or 'none'}")
    if any(rule.get("prevent_self_review") for rule in rules):
        found.append("self-review is prevented, so the maintainer could not approve a release they started")
    return found


def gh(path, method="GET", body=None, run=subprocess.run):
    """The JSON `gh api` returns for one call; GhError with gh's message when it fails."""
    args = ["gh", "api", "--method", method, path]
    if body is not None:
        args += ["--input", "-"]
    result = run(args, input=None if body is None else json.dumps(body), capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise GhError(result.stderr.strip() or f"gh api {method} {path} exited {result.returncode}")
    return json.loads(result.stdout) if result.stdout.strip() else {}


def main(argv=None, gh=gh):
    parser = argparse.ArgumentParser(prog="release_environment.py", description="Make or check the release environment.")
    parser.add_argument("command", choices=("create", "check"))
    parser.add_argument("--repo", help="OWNER/NAME; default: the repository vscode/package.json names")
    parser.add_argument("--reviewer", help="the required reviewer's login; default: the owner of * in CODEOWNERS")
    options = parser.parse_args(argv)
    repo = options.repo or repository()
    login = options.reviewer or maintainer()
    path = f"repos/{repo}/environments/{ENVIRONMENT}"
    try:
        if options.command == "create":
            gh(path, "PUT", settings(gh(f"users/{login}")["id"]))
        found = problems(gh(path), login)
    except GhError as error:
        print(f"release_environment: {error}", file=sys.stderr)
        return 1
    for problem in found:
        print(f"release_environment: {repo} {ENVIRONMENT}: {problem}", file=sys.stderr)
    if found:
        return 1
    print(f"{repo}: environment {ENVIRONMENT} has {login} as its only required reviewer and no admin bypass")
    return 0


if __name__ == "__main__":
    sys.exit(main())
