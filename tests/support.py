"""What the deck's tests share: a throwaway deck home, a git checkout, the fake sign-in token, the
redaction cases that the extension's tests read too, and fakes for the commands deck.tools starts."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deck import config

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "test-token-" + "0" * 32  # a fake sign-in token, of the shape the extension makes: 43 characters


def redact_cases():
    """vscode/test/redact-cases.json, each case's text joined from the parts it is written in there."""
    cases = json.loads((ROOT / "vscode" / "test" / "redact-cases.json").read_text(encoding="utf-8"))
    for case in cases["cases"]:
        case["text"] = "".join(case["text"])
    return cases


REDACT_CASES = redact_cases()


def git_checkout(path):
    """An empty git repository at `path`, on main."""
    subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
    return path


class DeckTest(unittest.TestCase):
    """A test whose deck home is a throwaway folder: config.HOME is <temp>/home while it runs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch("deck.config.HOME", Path(self.temp.name).resolve() / "home")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.remote_repo.cache_clear)  # it caches by path, and each test's paths are new

    def write_config(self, text):
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "config.toml").write_text(text, encoding="utf-8")

    def fake_tools(self):
        """Stand FakeTools in for deck.tools' launch, run, stop, start_review and start_tests while the test runs."""
        from deck import tools  # here, not at the top: the config, redaction and token tests need none of it

        fake = FakeTools(tools)
        for name, stand_in in (("launch", fake.launch), ("run", fake.run), ("stop", fake.stopped.append),
                               ("start_review", fake.start_review), ("start_tests", fake.start_tests)):
            patcher = patch(f"deck.tools.{name}", stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        return fake


class FakeTools:
    """Claude, Codex, the test sandbox and gh, as deck.tools reaches them, with nothing started: each fake
    records what it was asked and answers from the fields below, which a test sets. Commands other than gh
    run for real."""

    def __init__(self, tools):
        self.real_run, self.hold = tools.run, tools.Hold  # the fake run hands every command but gh to real_run
        self.launched, self.reviews, self.gh, self.stopped = [], [], [], []
        self.verdicts = []  # one per Codex round; APPROVED once the list is empty
        self.review_args = []  # (model, effort) per Codex round
        self.issue_nodes = []  # what GitHub's GraphQL API returns for open issues
        self.test_runs = []  # one exit code per test run; 0 once the list is empty
        self.issue_states = {}  # issue number -> OPEN or CLOSED, for gh issue view
        self.open_prs = []  # open pull requests gh pr list reports for a branch
        self.blocked_rows = []  # what gh issue list --label blocked returns
        self.prepares = []  # the prepare command of each test run
        self.timeouts = []  # ("tests" or "review", seconds) per run started
        self.github = None  # a fake board with answer(body), for gh api graphql --input <file>
        self.pr_view = {"state": "OPEN", "statusCheckRollup": [], "mergeable": "MERGEABLE", "baseRefName": "main"}
        self.merge_error = ""  # what gh pr merge fails with, if anything

    def launch(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings=""):
        self.launched.append({"cwd": cwd, "name": name, "prompt": prompt, "mode": mode, "model": model,
                              "effort": effort, "add_dirs": list(add_dirs), "settings": settings})
        return f"id{len(self.launched) - 1}"

    def start_review(self, cwd, result, prompt, model, effort="", timeout=None):
        self.review_args.append((model, effort))
        self.timeouts.append(("review", timeout))
        verdict = self.verdicts.pop(0) if self.verdicts else "APPROVED"
        findings = [] if verdict == "APPROVED" else [{
            "severity": "warning", "file": "a.txt", "line": 1, "claim": "Wrong", "why_it_matters": "Breaks", "fix": None}]
        result.write_text(json.dumps({"verdict": verdict, "summary": "Reviewed the change.", "findings": findings}),
                          encoding="utf-8")
        self.reviews.append(prompt)

    def start_tests(self, cwd, command, result, readable=(), timeout=None, prepare=""):
        self.prepares.append(prepare)
        self.timeouts.append(("tests", timeout))
        code = self.test_runs.pop(0) if self.test_runs else 0
        result.write_text(json.dumps({"command": command, "passed": code == 0, "code": code, "seconds": 1,
                                      "output": "ran 3 tests\n" + ("OK" if code == 0 else "FAILED: test_a")}),
                          encoding="utf-8")

    def run(self, args, cwd=None, timeout=60, raw=False, **passed):
        if args[0] != "gh":
            return self.real_run(args, cwd, timeout, raw, **passed)
        self.gh.append([str(arg) for arg in args[1:]])
        return self.gh_answer([str(arg) for arg in args])

    def gh_answer(self, args):
        """What gh prints for `args`, or the Hold the deck's run raises when gh fails."""
        command = tuple(args[1:3])
        if command == ("api", "graphql") and args[3:4] == ["--input"]:
            if self.github is None:
                raise self.hold("`gh api graphql` failed: this test has no fake board")
            return self.github.answer(Path(args[4]).read_text(encoding="utf-8"))
        if command == ("issue", "view"):
            if int(args[3]) not in self.issue_states:
                raise self.hold(f"no issue {args[3]}")
            return json.dumps({"state": self.issue_states[int(args[3])]})
        if args[1:4] == ["pr", "merge", "https://github.com/o/r/pull/7"]:
            if self.merge_error:
                raise self.hold(f"`gh pr merge` failed: {self.merge_error}")
            return ""
        printed = {("issue", "edit"): "", ("issue", "list"): self.blocked_rows, ("pr", "list"): self.open_prs,
                   ("pr", "view"): self.pr_view}
        if command in printed:
            return printed[command] if isinstance(printed[command], str) else json.dumps(printed[command])
        if args[1] == "api":
            return json.dumps([{"data": {"repository": {"issues": {"nodes": self.issue_nodes}}}}])
        return {"pr": "https://github.com/o/r/pull/7\n", "issue": "https://github.com/o/r/issues/12\n"}[args[1]]
