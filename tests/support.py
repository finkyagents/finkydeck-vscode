"""What the deck's tests share: a throwaway deck home, a git checkout, the fake sign-in token, the
redaction cases that the extension's tests read too, fakes for the commands deck.tools starts and for the
issue, label, pull request and Actions log calls of GitHub's API, and a fake of GitHub's GraphQL API for one board."""

import contextlib
import http.client
import importlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
import urllib.request
import urllib.response
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from deck import config, system

ROOT = Path(__file__).resolve().parent.parent
WINDOWS = sys.platform == "win32"
TOKEN = "test-token-" + "0" * 32  # a fake sign-in token, of the shape the extension makes: 43 characters
NOW = "2026-11-22T12:00:00Z"  # when the fake board's items were last updated


def redact_cases():
    """vscode/test/redact-cases.json, each case's text joined from the parts it is written in there."""
    cases = json.loads((ROOT / "vscode" / "test" / "redact-cases.json").read_text(encoding="utf-8"))
    for case in cases["cases"]:
        case["text"] = "".join(case["text"])
    return cases


REDACT_CASES = redact_cases()


def command_line():
    """deck.__main__, the deck's command line, which ends the deck as it is imported on any system but macOS and
    Windows."""
    return importlib.import_module("deck.__main__")


def inline_threads():
    """Run the work deck.tools hands a thread at once, in the test's own thread. Only deck.tools's own name for the
    threading module is replaced: subprocess on Windows reads a command's output on threads of its own."""
    fake = SimpleNamespace(**vars(threading))
    fake.Thread = lambda target, **_: SimpleNamespace(start=target)
    return patch("deck.tools.threading", fake)


FAKES = set()  # the .cmd files fake_command wrote on Windows


def takes_fakes(refuses_prompt):
    """deck.system.refuses_prompt, but for the fakes: on Windows each is a .cmd launcher, which the deck would pass
    over for a real agent later on PATH and hold a task for. The tests of that write their launchers themselves."""
    return lambda path: "" if os.path.normcase(path) in FAKES else refuses_prompt(path)


if WINDOWS:
    system.refuses_prompt = takes_fakes(system.refuses_prompt)


def fake_command(path, text):
    """Write the fake command `path`, a script run by the interpreter its first line (#!) names. Windows reads no such
    line and starts a script on PATH by its extension: there a .cmd file beside it runs it with that interpreter.
    Line ends are written as given, LF, on every system: sh reads a carriage return as part of the line."""
    path.write_text(text, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    if WINDOWS:
        interpreter = text.split("\n", 1)[0].removeprefix("#!")
        interpreter = "sh" if interpreter == "/bin/sh" else interpreter
        launcher = path.with_name(f"{path.name}.cmd")
        launcher.write_text(f'@{interpreter} "%~dp0{path.name}" %*\n', encoding="utf-8", newline="\r\n")
        FAKES.add(os.path.normcase(launcher))
    return path


def private(path):
    """Whether only this user may reach the file at `path`: its mode is 0600, or on Windows, where who may reach a
    file is in its access list, that list lets no one else reach it."""
    return system.user_alone(path) if WINDOWS else path.stat().st_mode & 0o777 == 0o600


@contextlib.contextmanager
def unreadable(path):
    """The file at `path` made unreadable while the block runs: mode 0, or on Windows, where a mode keeps only
    whether a file is read-only, an entry in its access list that denies everyone reading it."""
    if WINDOWS:
        subprocess.run(["icacls", str(path), "/deny", "*S-1-1-0:(R)"], check=True, capture_output=True)
    else:
        path.chmod(0)
    try:
        yield path
    finally:
        if WINDOWS:
            subprocess.run(["icacls", str(path), "/remove:d", "*S-1-1-0"], check=True, capture_output=True)
        else:
            path.chmod(0o600)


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
        self.addCleanup(config.push_address.cache_clear)
        self.addCleanup(config.reached.cache_clear)

    def write_config(self, text):
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "config.toml").write_text(text, encoding="utf-8")

    def sign_in(self):
        """Pair the fake token with the deck's home, as the extension's Start does."""
        from deck import tokens  # here, not at the top, as in fake_tools

        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "test")

    def fake_tools(self):
        """Stand FakeTools in for deck.tools' launch, run, stop, start_review, start_tests, stop_run, running, signed_in
        and version, and for the GitHub client of the deck's issue and label calls, while the test runs."""
        from deck import github, tools  # here, not at the top: the config, redaction and token tests need none of it

        fake = FakeTools(tools)
        client = github.Client(Mock(cached=True, token=Mock(return_value=github.Token("fake-token", None))), handlers=(FakeAPI(fake),))
        for name, stand_in in (("tools.launch", fake.launch), ("tools.run", fake.run), ("tools.stop", fake.stop),
                               ("tools.start_review", fake.start_review), ("tools.start_tests", fake.start_tests),
                               ("tools.stop_run", fake.stop_run), ("tools.running", fake.running),
                               ("tools.signed_in", fake.signed_in), ("tools.version", fake.version),
                               ("github.client", lambda: client)):
            patcher = patch(f"deck.{name}", stand_in, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        read = patch.dict(tools._versions, clear=True)  # the versions an earlier test's agents said
        read.start()
        self.addCleanup(read.stop)
        return fake


class ProjectTest(DeckTest):
    """A test with the project demo: a git checkout whose origin is a bare repository, with the commands
    deck.tools starts faked and the GitHub client's double answering for the fake board acme/1. git runs for real."""

    def setUp(self):
        from deck import events, tools  # here, not at the top, as in fake_tools

        super().setUp()
        root = Path(self.temp.name).resolve()
        origin, self.repo = root / "origin.git", root / "repo"
        for args in (["git", "init", "-q", "--bare", "-b", "main", origin], ["git", "init", "-q", "-b", "main", self.repo]):
            subprocess.run(args, check=True)
        (self.repo / "README.md").write_text("start\n", encoding="utf-8", newline="")  # LF, on Windows too
        # core.autocrlf: a CI runner's git on Windows sets it, and would commit a file's CRLF line ends as LF.
        for args in (["config", "user.email", "deck@example.invalid"], ["config", "user.name", "Deck test"],
                     ["config", "core.autocrlf", "false"],
                     ["add", "-A"], ["commit", "-qm", "start"], ["remote", "add", "origin", origin],
                     ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)
        # The remote pushes to a folder, an address not on GitHub, as the deck read it when it started.
        self.cfg = config.DEFAULTS | {"projects": {"demo": config.PROJECT | {"path": self.repo, "test": "make test",
                                                                             "push_address": str(origin)}}}
        self.fake = self.fake_tools()
        # The fake runs a project's commands in no sandbox, so a task is not held on Windows for having none.
        patcher = patch.object(system, "SANDBOX", True)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fake.github = self.github = FakeGitHub()  # the board acme/1, of the repository acme/widgets
        self.keychain = {}  # (service, account) -> secret: no test reads or writes the login Keychain of whoever runs it
        for name, stand_in in (("keychain_read", lambda *key, **_: self.keychain.get(key)),
                               ("keychain_write", lambda service, account, secret: self.keychain.update({(service, account): secret})),
                               ("keychain_delete", lambda *key: self.keychain.pop(key, None))):
            patcher = patch(f"deck.system.{name}", stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        environment = patch.dict(os.environ)  # Claude's folder is ~/.claude unless a test moves it
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)
        # Claude's own skills and commands are the test's, never those of whoever runs it.
        self.claude_own = root / "claude-own"
        self.claude_skills = self.claude_own / "skills"
        self.claude_managed = root / "claude-managed" / ".claude" / "skills"  # the skills managed settings deploy
        for name, folder in (("own_claude", self.claude_own), ("managed_skills", self.claude_managed)):
            patcher = patch(f"deck.tasks.{name}", lambda folder=folder: folder, create=True)
            patcher.start()
            self.addCleanup(patcher.stop)
        # Claude Code trusts the test's repository itself, as a trusted folder above it would not do, so a task starts.
        # A test with another repository trusts that too (trust_also), and a test of trust writes its own record.
        self.trust_record = root / "claude.json"
        self.trust(self.repo)
        patcher = patch("deck.preflight.trust_file", lambda: self.trust_record)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(tools.STOPPING.clear)
        # The usage readings and event revisions are the process's own; each test starts from none.
        for kept in (tools._admission, tools._codex, events.REVS, events.STATE):
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        tools._codex["at"] = 1  # a first Codex read was tried and found nothing, so reviews may start

    def trust(self, *folders):
        """Claude Code's trust record, trusting `folders` and no other."""
        record = {"projects": {str(folder): {"hasTrustDialogAccepted": True} for folder in folders}}
        self.trust_record.write_text(json.dumps(record), encoding="utf-8")

    def trust_also(self, folder):
        """Add `folder` to the folders Claude Code's trust record trusts."""
        self.trust(*json.loads(self.trust_record.read_text(encoding="utf-8"))["projects"], folder)

    def skill(self, folder, name, text="Do the work.\n"):
        """A skill `name` in a folder of skills, such as Claude's own (claude_skills) or a skills_path."""
        path = Path(folder) / name / "SKILL.md"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"---\nname: {name}\ndescription: A test skill.\n---\n{text}", encoding="utf-8")
        return path

    def widgets(self):
        """A second project that runs its own skills, from Claude's own folder, in the repository on the fake board."""
        for name in ("research-topic", "implement-issue"):
            self.skill(self.claude_skills, name)
        self.cfg["projects"]["widgets"] = self.cfg["projects"]["demo"] | {
            "workflows": {"research": "research-topic", "dev": "implement-issue"}, "repo": "acme/widgets"}

    def tick(self, state=None, hold=None, listed_at=None, **session):
        """One pass in which every launched session reports `state`."""
        from deck import tasks

        listing = [{"id": f"id{index}", "sessionId": f"uuid-{index}", "name": item["name"], "kind": "background",
                    "state": state, **session} for index, item in enumerate(self.fake.launched)] if state else []
        # The deck reads a listing taken at the moment a session was launched as one taken before it, and the clock of
        # Python before 3.13 on Windows moves every 15.6 ms: this pass's listing comes once it has moved.
        began = time.time()
        while time.time() <= began:
            time.sleep(0.001)
        tasks.tick(self.cfg, listing, hold, listed_at)
        return tasks.load_all()

    def to_merged(self, task, path="a.txt"):
        """Run a started task through tests, Codex, Accept and Merge, in o/r when its project names no repository."""
        from deck import tasks

        project = self.cfg["projects"][task["project"]]
        project["repo"] = project.get("repo") or "o/r"
        tree = tasks.work(task)
        (tree / path).parent.mkdir(parents=True, exist_ok=True)
        (tree / path).write_text("done\n", encoding="utf-8")
        (tree / tasks.REPORT).write_text("Did the work.\n", encoding="utf-8")
        for state in ("testing", "reviewing", "ready"):
            task = next(item for item in self.tick("done") if item["id"] == task["id"])
            self.assertEqual(task["state"], state)
        tasks.accept(self.cfg, task)
        tasks.merge(self.cfg, task)
        return task

    def edit(self, task, text):
        from deck import tasks

        tree = tasks.work(task)
        (tree / "a.txt").write_text(text, encoding="utf-8", newline="")  # as given, on Windows too
        (tree / tasks.REPORT).write_text("Did the work.\n", encoding="utf-8")

    def public(self):
        """demo becomes a public code repository, acme/code, whose dev tickets are acme/widgets' issues on
        the fake board; widgets still runs that repository's research."""
        self.widgets()
        self.cfg["projects"]["demo"] |= {"repo": "acme/code", "issues_repo": "acme/widgets"}


class FakeTools:
    """Claude, Codex, the test sandbox and gh, as deck.tools reaches them, with nothing started: each fake
    records what it was asked and answers from the fields below, which a test sets. Commands other than gh
    run for real."""

    def __init__(self, tools):
        self.real_run, self.hold = tools.run, tools.Hold  # the fake run hands every command but gh to real_run
        self.real_running, self.real_stop_run = tools.running, tools.stop_run
        self.goes_on = set()  # "tests", "review": such a run does not end as it starts, but once a test calls `end`
        self.pending = {}  # result file -> what it will hold, for each run that goes on; a deck that restarts has none
        self.cut = []  # the name of the result file of each run that goes on and that the deck stopped
        self.launched, self.reviews, self.gh, self.stopped = [], [], [], []
        self.signed_out = set()  # the agents whose status command says they are not signed in
        self.signed_out_since = set()  # the agents signed out after a read the deck still trusts: only a fresh read sees it
        self.asked_signin = []  # the agent of each sign-in check
        self.gh_env = []  # the environment each gh command was given, None for the deck's own
        self.verdicts = []  # one per Codex round; APPROVED once the list is empty
        self.review_args = []  # (model, effort) per Codex round
        self.review_env = []  # the project's pass_env per Codex round
        self.test_runs = []  # one exit code per test run; 0 once the list is empty
        self.lint_runs = []  # one exit code per lint run; 0 once the list is empty
        self.lints = []  # what each lint run was started with
        self.issue_states = {}  # issue number -> OPEN or CLOSED, as GitHub's REST API reads an issue
        self.close_reasons = {}  # issue number -> the reason it was closed for, as GraphQL names it; COMPLETED when not here
        self.issue_labels = {}  # issue number -> its labels, as an issue's family has them
        self.parents = {}  # issue number -> its parent's number, or (repository, number) for one in another repository
        self.sub_repos = {}  # sub-issue number -> its repository, when not acme/widgets
        self.unclosable = set()  # the numbers of the issues GitHub refuses to close
        self.issue_comments = {}  # issue number -> its comments, as GitHub's REST API lists them
        self.api = []  # [method, path with its query, JSON body] per REST call to GitHub
        self.open_prs = []  # the open pull requests GitHub lists for a branch
        self.pulls = []  # (operation, what was sent) per pull request call: GraphQL variables, or a REST body
        self.tokens = []  # the token of each call in api
        self.refused_tokens = set()  # the tokens GitHub answers 401 for
        self.job_logs = {}  # Actions job id -> its log, as the host GitHub redirects a log download to serves it
        self.log_reads = []  # (URL, whether it carried a token) per call to that host
        self.blocked_rows = []  # the open issues GitHub lists by the blocked label
        self.links = {}  # issue id -> the nodes of its blocked-by links, beside those of the fake board; link_nodes makes them
        self.prepares = []  # the prepare command of each test run
        self.timeouts = []  # ("tests" or "review", seconds) per run started
        self.github = None  # a fake board with answer(body), for the GraphQL calls the client sends it
        # The pull request, in the fields of GitHub's GraphQL PullRequest; statusCheckRollup is its head's checks.
        self.pr_view = {"state": "OPEN", "statusCheckRollup": [], "mergeable": "MERGEABLE", "baseRefName": "main"}
        self.merge_error = ""  # GitHub's refusal of any merge, if anything
        self.checks_pending = False  # required checks still run: auto-merge waits for them, a merge is refused
        self.auto_merge_allowed = True  # whether the repository allows auto-merge
        self.may_bypass = False  # the account may merge past the base branch's rules, as an administrator may
        self.passes_before_auto = False  # the last required check passes after the deck read the pull request, before auto-merge
        self.login = "me"  # whom the token GitHub is called with belongs to
        self.versions = {}  # agent -> the version its command line says; unread when not here
        self.repo_labels = [value for key, value in config.DEFAULTS["labels"].items() if key not in ("section", "keep_open")]  # the repository's

    def launch(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=()):
        self.launched.append({"cwd": cwd, "name": name, "prompt": prompt, "mode": mode, "model": model,
                              "effort": effort, "add_dirs": list(add_dirs), "settings": settings,
                              "pass_env": list(pass_env)})
        return f"id{len(self.launched) - 1}"

    def stop(self, session_id, pass_env=()):
        self.stopped.append(session_id)

    def signed_in(self, agent, pass_env=(), fresh=False):
        self.asked_signin.append(agent)
        return agent not in self.signed_out and not (fresh and agent in self.signed_out_since)

    def version(self, agent, pass_env=()):
        return self.versions.get(agent, "")

    def start_review(self, cwd, result, prompt, model, effort="", timeout=None, pass_env=()):
        self.review_args.append((model, effort))
        self.review_env.append(list(pass_env))
        self.timeouts.append(("review", timeout))
        verdict = self.verdicts.pop(0) if self.verdicts else "APPROVED"
        findings = [] if verdict == "APPROVED" else [{
            "severity": "warning", "file": "a.txt", "line": 1, "claim": "Wrong", "why_it_matters": "Breaks", "fix": None}]
        self.leave("review", result, {"verdict": verdict, "summary": "Reviewed the change.", "findings": findings})
        self.reviews.append(prompt)

    def leave(self, kind, result, outcome):
        """Write what a run of `kind` leaves in its `result` file: at once, or for a kind in goes_on when it is ended."""
        self.pending[result] = json.dumps(outcome)
        if kind not in self.goes_on:
            self.end(result)

    def end(self, result):
        """A run that went on ends, and leaves its result."""
        result.write_text(self.pending.pop(result), encoding="utf-8")

    def running(self, result):
        return result in self.pending or self.real_running(result)

    def stop_run(self, result, wait=5):
        if self.pending.pop(result, None) is None:
            return self.real_stop_run(result, wait)
        self.cut.append(result.name)
        return []

    def start_tests(self, cwd, command, result, readable=(), timeout=None, prepare="", env=None, gather=None, what="the tests"):
        if what == "lint":
            self.lints.append({"cwd": cwd, "command": command, "result": result, "readable": list(readable),
                               "timeout": timeout, "prepare": prepare, "env": env})
            code = self.lint_runs.pop(0) if self.lint_runs else 0
            result.write_text(json.dumps({"command": command, "passed": code == 0, "code": code, "seconds": 2,
                                          "output": "All checks passed!" if code == 0 else "a.txt:1: E501"}), encoding="utf-8")
            return
        self.prepares.append(prepare)
        self.timeouts.append(("tests", timeout))
        code = self.test_runs.pop(0) if self.test_runs else 0
        self.leave("tests", result, {"command": command, "passed": code == 0, "code": code, "seconds": 1,
                                     "output": "ran 3 tests\n" + ("OK" if code == 0 else "FAILED: test_a")})

    def run(self, args, cwd=None, timeout=60, raw=False, **passed):
        if args[0] != "gh":
            return self.real_run(args, cwd, timeout, raw, **passed)
        self.gh.append([str(arg) for arg in args[1:]])
        self.gh_env.append(passed.get("env"))
        return self.gh_answer([str(arg) for arg in args])

    def gh_answer(self, args):
        """The Hold the deck's run raises when gh fails: the deck's GitHub calls go through its client."""
        raise self.hold(f"`gh {' '.join(args[1:3])}` failed: the deck's GitHub calls go through its client, not gh")

    def sent(self, operation):
        """What each pull request call of `operation` sent, in order: CreatePull and EditPull a REST body,
        the others their GraphQL variables."""
        return [sent for done, sent in self.pulls if done == operation]

    def edits(self):
        """The issue edits asked of GitHub, one per call: [issue, change, names], such as
        ["acme/widgets#5", "+labels", ["kind:research"]] or ["acme/widgets#6", "-assignees", ["alice"]]."""
        found = []
        for method, path, body in self.api:
            parts = path.split("?")[0].split("/")  # "", repos, owner, name, issues, number, labels or assignees
            if method in ("POST", "DELETE") and parts[4:5] == ["issues"] and parts[6:7] in (["labels"], ["assignees"]):
                names = body[parts[6]] if body else [urllib.parse.unquote(parts[7])]
                found.append([f"{parts[2]}/{parts[3]}#{parts[5]}", ("+" if method == "POST" else "-") + parts[6], names])
        return found

    def api_answer(self, method, path, body, query=""):
        """GitHub's answer, (status, JSON), to an issue or label call on /repos/<owner>/<name>/..., or to a
        GraphQL call, which the fake board answers."""
        if path == "/user":
            return 200, {"login": self.login}
        if path == "/graphql":
            operation = re.search(r"(?:query|mutation) (\w+)", body["query"])[1]
            return self.pull_answer(operation, body["variables"]) if operation in PULL_CALLS else self.graphql_answer(body)
        rest = path.split("/")[4:]
        if rest[:1] == ["pulls"]:
            return self.pulls_answer(method, body)
        if rest[:2] == ["actions", "jobs"] and rest[3:] == ["logs"]:
            return 302, None, {"Location": f"https://results.example.invalid/logs/{rest[2]}?sig=signed"}
        if rest == ["labels"]:
            return self.labels_answer(method, body)
        if rest == ["issues"]:
            return (201, {"number": 12, "html_url": "https://github.com/o/r/issues/12"}) if method == "POST" else (200, self.page_of(query))
        if rest[:1] == ["issues"] and rest[2:] == ["comments"] and method == "GET":
            return 200, self.issue_comments.get(int(rest[1]), []) if dict(urllib.parse.parse_qsl(query)).get("page") == "1" else []
        if path.startswith("/repos/solo/notes/issues/") and rest[2:3] == ["labels"]:
            self.github.relabel(int(rest[1]), (body or {}).get("labels", []), [urllib.parse.unquote(name) for name in rest[3:]])
        if rest[:1] == ["issues"] and (len(rest) == 2 or (method, rest[2:]) == ("POST", ["comments"])):
            return self.issue_answer(method, int(rest[1]), body)
        return 200, {}

    def issue_answer(self, method, number, body):
        """One issue: its state as issue_states has it, else its body as the fake board's item has it."""
        state = self.issue_states.get(number)
        if method == "POST":  # a comment, which the list of the issue's comments then has
            self.issue_comments.setdefault(number, []).append({"body": (body or {}).get("body")})
        if method == "PATCH" and number in self.unclosable:
            return 403, {"message": "Resource not accessible by integration"}
        if method == "PATCH" and state:
            self.issue_states[number] = state = body.get("state", state.lower()).upper()
        item = (self.github.items if self.github else {}).get(f"PVTI_{number}")
        if state is None and method == "GET" and item:
            content = item["content"]
            return 200, {"number": number, "state": content["state"].lower(), "body": content.get("body"),
                         "labels": content["labels"]["nodes"]}
        return (200, {"number": number, "state": state.lower()}) if state else (404, {"message": "Not Found"})

    def family_node(self, repo, number):
        """An issue with its labels and sub-issues, which are those self.parents puts under it."""
        def node(repo, number):
            state = self.issue_states.get(number, "OPEN")
            return {"number": number, "state": state, "repository": {"nameWithOwner": repo},
                    "stateReason": self.close_reasons.get(number, "COMPLETED") if state == "CLOSED" else None}
        subs = [node(self.sub_repos.get(sub, "acme/widgets"), sub) for sub, parent in self.parents.items() if parent in (number, (repo, number))]
        return node(repo, number) | {"labels": {"nodes": [{"name": name} for name in self.issue_labels.get(number, ())]},
                                     "subIssues": {"totalCount": len(subs), "nodes": subs}}

    def IssueFamily(self, variables):
        repo, number = f"{variables['owner']}/{variables['name']}", variables["number"]
        parent = self.parents.get(number)
        above = parent if isinstance(parent, tuple) else (repo, parent)
        return {"issue": self.family_node(repo, number) | {"parent": self.family_node(*above) if parent else None}}

    def OpenIssues(self, variables):
        """The repository's open issues, one to a page, with how many of their sub-issues are closed for any reason."""
        repo, found = f"{variables['owner']}/{variables['name']}", []
        for number in sorted({*self.issue_states, *(one for one in self.parents.values() if isinstance(one, int))}):
            subs = self.family_node(repo, number)["subIssues"]["nodes"]
            if self.issue_states.get(number, "OPEN") == "OPEN":
                found.append({"number": number, "subIssuesSummary": {
                    "total": len(subs), "completed": sum(sub["state"] == "CLOSED" for sub in subs)}})
        at = int(variables["after"] or 0)
        return {"issues": {"nodes": found[at:at + 1], "pageInfo": {"hasNextPage": at + 1 < len(found), "endCursor": str(at + 1)}}}

    def labels_answer(self, method, body):
        """GitHub lists the repository's labels, and creates one only with a six-digit hexadecimal color."""
        if method != "POST":
            return 200, [{"name": name} for name in self.repo_labels]
        if not re.fullmatch(r"[0-9a-fA-F]{6}", str(body.get("color", ""))):
            return 422, {"message": "Validation Failed", "errors": [{"resource": "Label", "field": "color", "code": "missing_field"}]}
        self.repo_labels.append(body["name"])
        return 201, body

    def page_of(self, query):
        """The page of the open issues by the blocked label that `query` asks for, 100 or per_page to a page."""
        asked = dict(urllib.parse.parse_qsl(query))
        size, page = int(asked.get("per_page", 30)), int(asked.get("page", 1))
        return [{"node_id": f"I_{row['number']}"} | row for row in self.blocked_rows[(page - 1) * size:page * size]]

    def IssueLinks(self, variables):
        """The blocked-by links of the issues asked for by id, 100 at most as GitHub takes them."""
        if len(variables["ids"]) > 100:
            return {"errors": [{"message": "You may not provide more than 100 node ids"}]}
        links = self.links | (self.github.links if self.github else {})
        return {"data": {"nodes": [{"blockedBy": {"totalCount": len(found), "nodes": [node and {"updatedAt": NOW} | node for node in found]}}
                                   for found in (links.get(issue, []) for issue in variables["ids"])]}}

    def graphql_answer(self, body):
        """The fake board's answer to a GraphQL call over HTTP: an operation it fails answers with GitHub's errors.
        What it asks of parents and sub-issues is answered from this fake's own fields."""
        operation = re.search(r"(?:query|mutation) (\w+)", body["query"])[1]
        if operation in FAMILY_CALLS:
            return 200, {"data": {"repository": getattr(self, operation)(body["variables"])}}
        if operation == "IssueLinks":
            return 200, self.IssueLinks(body["variables"])
        if self.github is None:
            return 200, {"errors": [{"message": "this test has no fake board"}]}
        self.github.token = self.tokens[-1]  # whose call it is: the App's, or a personal account's board sign-in
        try:
            return 200, json.loads(self.github.answer(json.dumps(body)))
        except self.hold as refused:
            return 200, {"errors": [{"message": str(refused)}]}

    def pulls_answer(self, method, body):
        """A pull request opened (POST), whose URL is always that of #7, or one's body edited (PATCH)."""
        self.pulls.append(("CreatePull" if method == "POST" else "EditPull", body))
        if method == "POST":
            self.pr_view["state"] = "OPEN"
            self.pr_view.pop("autoMergeRequest", None)
            return 201, {"number": 7, "html_url": "https://github.com/o/r/pull/7"}
        self.pr_view["body"] = body["body"]
        return 200, {}

    def pull_answer(self, operation, variables):
        """GitHub's GraphQL answer about the pull request: it, the open ones for a branch, or a merge."""
        self.pulls.append((operation, variables))
        if operation == "OpenPulls":
            return 200, {"data": {"repository": {"pullRequests": {"nodes": self.open_prs}}}}
        if operation == "PullRequest":
            node = {"id": "PR_7", "url": "https://github.com/o/r/pull/7", "title": "", "body": "", "autoMergeRequest": None,
                    "isMergeQueueEnabled": False} | self.pr_view | {"mergeStateStatus": self.merge_state()}
            node["commits"] = {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": node.pop("statusCheckRollup")}}}}]}
            return 200, {"data": {"repository": {"pullRequest": node}}}
        refused = self.merge_refusal(operation == "AutoMergePull")
        return 200, {"errors": [{"type": "UNPROCESSABLE", "message": refused}]} if refused else {"data": {"done": {"clientMutationId": None}}}

    def merge_state(self):
        """The pull request's mergeStateStatus: pr_view's, else BLOCKED while required checks run and CLEAN after."""
        return self.pr_view.get("mergeStateStatus") or ("BLOCKED" if self.checks_pending else "CLEAN")

    def merge_refusal(self, auto):
        """What GitHub refuses a merge with, or None: auto-merge waits for required checks that still run, and is
        refused for a pull request that can merge now unless a merge queue takes it; a merge is refused while they
        run, unless the account may bypass the base branch's rules."""
        if self.merge_error:
            return self.merge_error
        if auto and not self.auto_merge_allowed:
            return "Pull request Auto merge is not allowed for this repository"
        if auto and self.passes_before_auto:
            self.checks_pending = False
        state = self.merge_state()
        if auto and state in ("CLEAN", "HAS_HOOKS", "UNSTABLE") and not self.pr_view.get("isMergeQueueEnabled"):
            return f"Pull request Pull request is in {state.lower()} status"
        if auto:
            self.pr_view["autoMergeRequest"] = {"mergeMethod": "SQUASH"}
        elif self.checks_pending and not self.may_bypass:
            return 'Pull request Required status check "unit" is expected.'
        else:
            self.pr_view["state"] = "MERGED"
        return None


FAMILY_CALLS = {"IssueFamily", "OpenIssues"}  # the GraphQL operations about parents and sub-issues, which FakeTools answers itself
PULL_CALLS = {"PullRequest", "OpenPulls", "MergePull", "AutoMergePull"}  # the GraphQL operations FakeTools answers itself


def link_nodes(*blockers):
    """The nodes of an issue's blocked-by links, each blocker (repository, number, state), or None for one GitHub does not show."""
    return [blocker and {"number": blocker[1], "state": blocker[2], "repository": {"nameWithOwner": blocker[0]}} for blocker in blockers]


class FakeAPI(urllib.request.HTTPSHandler):
    """GitHub's API answered in this process from a FakeTools' fields, which records each call, and the host GitHub
    redirects a log download to: no request leaves the machine."""

    def __init__(self, fake):
        super().__init__()
        self.fake = fake

    def https_open(self, req):
        url = urllib.parse.urlsplit(req.full_url)
        token = req.unredirected_hdrs.get("Authorization", "").removeprefix("Bearer ")
        if url.hostname != "api.github.com":
            self.fake.log_reads.append((req.full_url, bool(token) or req.has_header("Authorization")))
            return self.answer(req, 200, self.fake.job_logs[url.path.rsplit("/", 1)[-1]].encode(), {})
        body = json.loads(req.data) if req.data else None
        self.fake.api.append([req.get_method(), url.path + (f"?{url.query}" if url.query else ""), body])
        self.fake.tokens.append(token)
        if token in self.fake.refused_tokens:
            return self.answer(req, 401, b'{"message": "Bad credentials"}', {})
        status, payload, *headers = self.fake.api_answer(req.get_method(), url.path, body, url.query)
        return self.answer(req, status, b"" if payload is None else json.dumps(payload).encode(), *headers)

    @staticmethod
    def answer(req, status, raw, headers=None):
        message = http.client.HTTPMessage()
        for name, value in (headers or {}).items():
            message[name] = value
        answer = urllib.response.addinfourl(io.BytesIO(raw), message, req.full_url, status)
        answer.msg = http.client.responses[status]
        return answer


class FakeGitHub:
    """GitHub's GraphQL API as the deck's client reaches it, for one synthetic board:
    acme/1, holding issues, a pull request and a draft of the repository acme/widgets. Nothing here
    comes from a real project."""
    STATUS = (("s_backlog", "Backlog"), ("s_ready", "Ready"), ("s_progress", "In progress"), ("s_review", "In review"),
              ("s_done", "Done"))
    PRIORITY = (("IFSSO_urgent", "Urgent"), ("IFSSO_high", "High"), ("IFSSO_low", "Low"))
    SIZE = (("z_s", "S"), ("z_l", "L"))

    def __init__(self):
        self.calls = []  # (operation, variables) per call
        self.items = {}  # item id -> the node GitHub returns
        self.page = 100
        self.updated = NOW  # the project's updatedAt
        self.fail = set()  # operations that answer with an error
        self.labels = {"kind:research", "kind:implementation", "kind:decision"}
        self.other_boards = []  # the issue's items on boards before the acme/1 one, for IssueItems
        self.personal = set()  # logins of personal accounts, whose Projects boards an App's token cannot reach
        self.query = ""  # the document of the last call
        self.token = ""  # the token of the last call
        self.issue_field = True  # the board shows the organization's Priority, an issue field
        self.issue_fields = True  # the App's installation has the organization's Issue fields permission
        self.notes = {}  # issue number -> the issue GitHub returns, in solo/notes, a personal account's repository
        self.selects = {}  # a further single-select field of the board -> its options' names; pick() sets one
        self.links = {}  # issue id -> the nodes of its blocked-by links; link() sets them

    def project(self):
        return {"id": "PVT_acme1", "number": 1, "title": "Widgets", "url": "https://github.com/orgs/acme/projects/1",
                "closed": False, "updatedAt": self.updated, "repositories": {"nodes": [{"nameWithOwner": "acme/widgets"}]}}

    def issue(self, number, title, *labels, status="Backlog", priority="High", sub=(0, 0), assignees=(), author="OWNER",
              state="OPEN", parent=None, kind="Issue", updated=NOW):
        """Put an issue (or a pull request) on the board, as GitHub returns its item."""
        content = {"__typename": kind, "id": f"I_{number}", "number": number, "title": title, "state": state,
                   "url": f"https://github.com/acme/widgets/issues/{number}", "body": "Body of " + title,
                   "updatedAt": updated, "authorAssociation": author, "repository": {"nameWithOwner": "acme/widgets"},
                   "labels": {"nodes": [{"name": label} for label in labels]},
                   "assignees": {"nodes": [{"login": login} for login in assignees]}, "milestone": {"title": "M1"}}
        if kind == "Issue":
            content |= {"parent": parent and {"number": parent, "title": "Parent", "repository": {"nameWithOwner": "acme/widgets"}},
                        "subIssuesSummary": {"total": sub[0], "completed": sub[1]},
                        "issueFieldValues": {"nodes": [{"__typename": "IssueFieldSingleSelectValue", "name": priority,
                                                        "optionId": dict((name, id_) for id_, name in self.PRIORITY)[priority],
                                                        "field": {"id": "IFSS_prio", "name": "Priority"}}] if priority else []},
                        "closedByPullRequestsReferences": {"nodes": []}}
        node = {"id": f"PVTI_{number}", "type": "PULL_REQUEST" if kind == "PullRequest" else "ISSUE", "updatedAt": updated,
                "isArchived": False, "project": {"id": "PVT_acme1"}, "content": content,
                "fieldValues": {"nodes": [{"__typename": "ProjectV2ItemFieldRepositoryValue"}]}}
        self.items[node["id"]] = node
        if status:
            self.choose(node, "PVTSSF_status", dict((name, id_) for id_, name in self.STATUS)[status])
        return node

    def note(self, number, title, *labels, state="OPEN", issue_type="Task", parent=None, sub=(0, 0), updated=NOW):
        """Open an issue in solo/notes, which is on no Projects board the App can reach."""
        self.notes[number] = {
            "id": f"I_note{number}", "number": number, "title": title, "state": state, "body": "Body of " + title,
            "url": f"https://github.com/solo/notes/issues/{number}", "updatedAt": updated, "authorAssociation": "OWNER",
            "repository": {"id": "R_notes", "nameWithOwner": "solo/notes"}, "issueType": issue_type and {"name": issue_type},
            "labels": {"nodes": [{"name": label} for label in labels]}, "assignees": {"nodes": []}, "milestone": None,
            "parent": parent and {"number": parent, "title": "Parent", "repository": {"nameWithOwner": "solo/notes"}},
            "subIssuesSummary": {"total": sub[0], "completed": sub[1]}, "closedByPullRequestsReferences": {"nodes": []}}
        return self.notes[number]

    def link(self, issue, *blockers):
        """Have GitHub's own blocked-by links of an issue, by its id, name `blockers`, each (repository, number, state),
        or None for one GitHub counts and does not show."""
        self.links[issue] = link_nodes(*blockers)

    def linked(self, issue):
        """An issue with its blocked-by links, where the query asks for them."""
        asked = re.search(r"blockedBy\(first: (\d+)", self.query)
        if not asked or not (issue or {}).get("id") or issue.get("__typename") == "PullRequest":
            return issue
        updated = {(content["repository"]["nameWithOwner"].lower(), content["number"]): content["updatedAt"]
                   for content in (item["content"] for item in self.items.values()) if "repository" in content}
        nodes = [node and {"updatedAt": updated.get((node["repository"]["nameWithOwner"].lower(), node["number"]), NOW)} | node
                 for node in self.links.get(issue["id"], [])]
        return issue | {"blockedBy": {"totalCount": len(nodes), "nodes": nodes[:int(asked[1])]}}

    def note_labels(self, number):
        return [label["name"] for label in self.notes[number]["labels"]["nodes"]]

    def labelled(self, issue, after=0):
        """An issue with the page of its labels after `after`, as many as the query asks for."""
        size, nodes = int(re.search(r"labels\(first: (\d+)", self.query)[1]), issue["labels"]["nodes"]
        return self.linked(issue) | {"labels": {"nodes": nodes[after:after + size],
                                   "pageInfo": {"hasNextPage": after + size < len(nodes), "endCursor": str(after + size)}}}

    def relabel(self, number, added, removed):
        kept = [name for name in self.note_labels(number) if name not in removed]
        self.notes[number]["labels"]["nodes"] = [{"name": name} for name in dict.fromkeys([*kept, *added])]

    def draft(self, item, title):
        self.items[item] = {"id": item, "type": "DRAFT_ISSUE", "updatedAt": NOW, "isArchived": False, "project": {"id": "PVT_acme1"},
                            "content": {"__typename": "DraftIssue", "title": title, "body": "", "updatedAt": NOW},
                            "fieldValues": {"nodes": []}}

    def options(self):
        """The board's own single-select fields by id: each one's name, and its options' names by id."""
        return {"PVTSSF_status": ("Status", dict(self.STATUS)), "PVTSSF_size": ("Size", dict(self.SIZE)),
                **{f"F_{field}": (field, {f"o_{name}": name for name in names}) for field, names in self.selects.items()}}

    def choose(self, node, field_id, option):
        """Set the single-select field `field_id` of a card to `option`, None to clear it, and leave its other fields."""
        field, names = self.options()[field_id]
        values = [value for value in node["fieldValues"]["nodes"] if (value.get("field") or {}).get("name") != field]
        if option:
            values.append({"__typename": "ProjectV2ItemFieldSingleSelectValue", "optionId": option, "name": names[option],
                           "field": {"id": field_id, "name": field}})
        node["fieldValues"]["nodes"] = values

    def pick(self, number, field, name):
        """Set the single-select field `field` of an issue's card to its option `name`."""
        self.items[f"PVTI_{number}"]["fieldValues"]["nodes"].append({
            "__typename": "ProjectV2ItemFieldSingleSelectValue", "optionId": f"o_{name}", "name": name,
            "field": {"id": f"F_{field}", "name": field}})

    def valued(self, node, after=0):
        """An item with the page of its field values after `after`, as many as the query asks for."""
        values = node and node["fieldValues"]["nodes"]
        if not isinstance(values, list):
            return node
        size = int(re.search(r"fieldValues\(first: (\d+)", self.query)[1])
        return node | {"content": self.linked(node["content"]), "fieldValues": {"nodes": values[after:after + size], "pageInfo": {
            "hasNextPage": after + size < len(values), "endCursor": str(after + size)}}}

    def chosen(self, number, field):
        """The name of the option an issue's card has in the single-select field `field`, or None."""
        return next((value["name"] for value in self.items[f"PVTI_{number}"]["fieldValues"]["nodes"]
                     if (value.get("field") or {}).get("name") == field), None)

    def status(self, number):
        return self.chosen(number, "Status")

    def ops(self):
        return [operation for operation, _ in self.calls]

    def answer(self, body):
        sent = json.loads(body)
        operation = re.search(r"(?:query|mutation) (\w+)", sent["query"])[1]
        variables = sent["variables"]
        self.calls.append((operation, variables))
        self.query = sent["query"]
        if operation in self.fail:
            from deck import tools  # here, not at the top, as in fake_tools

            raise tools.Hold(f"{operation} refused")
        data = getattr(self, operation)(variables)
        return json.dumps({"data": data} if "errors" not in data else data)

    def Boards(self, variables):
        login = variables["login"]
        if login in self.personal:
            if "... on ProjectV2Owner" in self.query or "... on User {" in self.query:  # a user's Projects asked for
                return {"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}]}
            return {"repositoryOwner": {"__typename": "User", "login": login}}
        return {"repositoryOwner": {"__typename": "Organization", "login": "acme", "projectsV2": {"nodes": [self.project()]}}}

    def Owner(self, variables):
        return {"repositoryOwner": {"__typename": "User" if variables["login"] in self.personal else "Organization"}}

    def IssueBoard(self, variables):
        owner, name = variables["owner"], variables["name"]
        return {"repository": {"id": f"R_{name}", "nameWithOwner": f"{owner}/{name}", "url": f"https://github.com/{owner}/{name}",
                               "updatedAt": NOW, "isArchived": False,
                               "owner": {"__typename": "User" if owner in self.personal else "Organization", "login": owner}}}

    def IssueStamp(self, variables):
        newest = max((issue["updatedAt"] for issue in self.notes.values()), default="")
        return {"repository": {"issues": {"totalCount": len(self.notes), "nodes": [{"updatedAt": newest}]}, "pullRequests": {"nodes": []}}}

    def IssuePage(self, variables):
        found = [issue for issue in self.notes.values() if issue["updatedAt"] >= (variables["since"] or "")]
        start = int(variables["after"] or 0)
        return {"repository": {"issues": {"totalCount": len(found), "nodes": [self.labelled(issue) for issue in found[start:start + self.page]], "pageInfo": {
            "hasNextPage": start + self.page < len(found), "endCursor": str(start + self.page)}}}}

    def IssueCard(self, variables):
        return {"node": next((self.labelled(issue, int(variables.get("after") or 0)) for issue in self.notes.values()
                              if issue["id"] == variables["id"]), None)}

    IssueLabels = IssueCard

    def IssueId(self, variables):
        return {"repository": {"id": "R_notes", "issue": self.notes.get(variables["number"])}}

    def IssueCreate(self, variables):
        sent = variables["input"]
        issue = self.note(max(self.notes, default=0) + 1, sent["title"], *[label.removeprefix("LA_") for label in sent.get("labelIds", [])])
        return {"createIssue": {"issue": {key: issue[key] for key in ("id", "number", "url")}}}

    def BoardSchema(self, variables):
        if (variables["login"].lower(), variables["number"]) != ("acme", 1):
            return {"repositoryOwner": None}
        fields = [{"__typename": "ProjectV2Field", "id": "PVTF_title", "name": "Title", "dataType": "TITLE"},
                  {"__typename": "ProjectV2SingleSelectField", "id": "PVTSSF_status", "name": "Status", "dataType": "SINGLE_SELECT",
                   "isIssueField": False, "options": [{"id": id_, "name": name} for id_, name in self.STATUS], "issueField": None},
                  {"__typename": "ProjectV2SingleSelectField", "id": "PVTSSF_size", "name": "Size", "dataType": "SINGLE_SELECT",
                   "isIssueField": False, "options": [{"id": id_, "name": name} for id_, name in self.SIZE], "issueField": None},
                  {"__typename": "ProjectV2SingleSelectField", "id": "PVTSSF_prio", "name": "Priority", "dataType": "SINGLE_SELECT",
                   "isIssueField": True, "options": [],
                   "issueField": {"id": "IFSS_prio", "name": "Priority", "options": [{"id": id_, "name": name} for id_, name in self.PRIORITY]}},
                  {"__typename": "ProjectV2IterationField", "id": "PVTIF_iter", "name": "Iteration", "dataType": "ITERATION",
                   "configuration": {"iterations": []}},
                  *({"__typename": "ProjectV2SingleSelectField", "id": f"F_{field}", "name": field, "dataType": "SINGLE_SELECT",
                     "isIssueField": False, "options": [{"id": f"o_{name}", "name": name} for name in names], "issueField": None}
                    for field, names in self.selects.items())]
        if not self.issue_field:
            fields = [field for field in fields if not field.get("isIssueField")]
        if "issueField {" in self.query:
            if self.issue_field and not self.issue_fields:  # GitHub refuses an issue field's definition to such an App
                return {"errors": [{"type": "FORBIDDEN", "path": ["repositoryOwner", "projectV2", "fields", "nodes", 3, "issueField"],
                                    "message": "Resource not accessible by integration"}]}
        else:
            fields = [{key: value for key, value in field.items() if key != "issueField"} for field in fields]
        return {"repositoryOwner": {"login": "acme", "projectV2": self.project() | {
            "workflows": {"nodes": [{"name": "Item closed", "number": 1, "enabled": True},
                                    {"name": "Pull request merged", "number": 2, "enabled": False}]},
            "fields": {"nodes": fields}}}}

    def BoardStamp(self, variables):
        newest = max((node["content"]["updatedAt"] for node in self.items.values() if node["content"].get("number")), default="")
        return {"node": {"updatedAt": self.updated, "closed": False, "items": {"totalCount": len(self.items)},
                         "repositories": {"nodes": [{"nameWithOwner": "acme/widgets", "issues": {"nodes": [{"updatedAt": newest}]},
                                                     "pullRequests": {"nodes": []}}]}}}

    def BoardItems(self, variables):
        nodes = list(self.items.values())
        if variables.get("query"):
            since = re.fullmatch(r"updated:>=([0-9-]{10})", variables["query"])[1]
            nodes = [node for node in nodes if node["content"]["updatedAt"][:10] >= since]
        start = int(variables.get("after") or 0)
        shown = [self.valued(node) for node in nodes[start:start + self.page]]
        return {"node": {"items": {"totalCount": len(nodes), "nodes": shown,
                                   "pageInfo": {"hasNextPage": start + self.page < len(nodes), "endCursor": str(start + self.page)}}}}

    def BoardItem(self, variables):
        return {"node": self.valued(self.items.get(variables["id"]))}

    def BoardItemValues(self, variables):
        return {"node": self.valued(self.items.get(variables["id"]), int(variables["after"]))}

    def IssueItems(self, variables):
        found = [node for node in self.items.values() if node["content"].get("number") == variables["number"]]
        if not found:
            return {"repository": {"issue": None}}
        ours = {"id": found[0]["id"], "project": {"id": "PVT_acme1", "number": 1, "closed": False, "owner": {"login": "acme"},
                                                   "repositories": {"nodes": [{"nameWithOwner": "acme/widgets"}]}}}
        return {"repository": {"issue": {"id": found[0]["content"]["id"], "projectItems": {"nodes": [*self.other_boards, ours]}}}}

    def RepoLabel(self, variables):
        return {"repository": {"id": "R_widgets", "label": {"id": f"LA_{variables['label']}"} if variables["label"] in self.labels else None}}

    def Viewer(self, variables):
        return {"viewer": {"login": "me"}}

    def write(self, sent, option):
        """Write `option` to the card and the field that `sent` names: GitHub's error when the board lacks either, else None."""
        for id_, known in ((sent["itemId"], self.items), (sent["fieldId"], self.options())):
            if id_ not in known:
                return {"errors": [{"message": f"Could not resolve to a node with the global id of '{id_}'"}]}
        self.choose(self.items[sent["itemId"]], sent["fieldId"], option)
        return None

    def BoardMove(self, variables):
        sent = variables["input"]
        return self.write(sent, sent["value"]["singleSelectOptionId"]) or {
            "updateProjectV2ItemFieldValue": {"projectV2Item": {"id": sent["itemId"]}}}

    def BoardClear(self, variables):
        sent = variables["input"]
        return self.write(sent, None) or {"clearProjectV2ItemFieldValue": {"projectV2Item": {"id": sent["itemId"]}}}

    def BoardPriority(self, variables):
        sent = variables["input"]
        node = next(node for node in self.items.values() if node["content"].get("id") == sent["issueId"])
        value, = sent["issueFields"]
        names = dict(self.PRIORITY)
        node["content"]["issueFieldValues"]["nodes"] = [] if value.get("delete") else [
            {"__typename": "IssueFieldSingleSelectValue", "name": names[value["singleSelectOptionId"]],
             "optionId": value["singleSelectOptionId"], "field": {"id": value["fieldId"], "name": "Priority"}}]
        return {"setIssueFieldValue": {"issue": {"id": sent["issueId"]}}}

    def BoardCreate(self, variables):
        sent = variables["input"]
        number = max((node["content"].get("number") or 0 for node in self.items.values()), default=0) + 1
        labels = [label.removeprefix("LA_") for label in sent.get("labelIds", [])]
        priority = dict(self.PRIORITY)[sent["issueFields"][0]["singleSelectOptionId"]] if sent.get("issueFields") else None
        node = self.issue(number, sent["title"], *labels, status=None, priority=priority,
                          parent=int(sent["parentIssueId"].removeprefix("I_")) if sent.get("parentIssueId") else None)
        return {"createIssue": {"issue": {"id": node["content"]["id"], "number": number, "url": node["content"]["url"],
                                          "projectItems": {"nodes": [{"id": node["id"], "project": {"id": "PVT_acme1"}}]}}}}
