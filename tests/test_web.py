"""The deck's JSON API on 127.0.0.1: the bearer sign-in, the task, board and runner calls the extension
makes, the loops that keep the tasks moving, serve and stop, and the deck.system calls for the login
service. Each API test serves a throwaway deck home on a free port; Claude, Codex and gh are faked, and
git runs for real."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.web") is None:
    raise unittest.SkipTest("deck/web.py is not here yet")

import contextlib
import errno
import http.client
import io
import json
import os
import re
import shlex
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
from pathlib import Path
from unittest.mock import MagicMock, patch

from support import REDACT_CASES, ROOT, TOKEN, FakeGitHub, ProjectTest, fake_command, private
from windows_gaps import skip_gaps

from deck import board, config, events, reviewers, system, tasks, tokens, tools, web, workers
from deck import github as deck_github

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists


def loop_sleep(done, seen=lambda seconds: None):
    """A `time.sleep` that ends `web.loop` at its wait between passes by raising `done`, after handing the
    seconds to `seen`. The patch replaces time.sleep everywhere, and subprocess waits for a child that has
    closed its pipes but not yet exited by sleeping: any other caller really sleeps."""
    nap = time.sleep

    def sleep(seconds):
        if sys._getframe(1).f_code is not web.loop.__code__:
            return nap(seconds)
        seen(seconds)
        raise done
    return sleep


def binds():
    """Whether this process may listen on a port of 127.0.0.1. A sandbox may refuse it; the API tests then
    reach the handler over a socket pair, and only the test of serve itself is skipped."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
        return True
    except OSError:
        return False


NO_BIND = not binds()
INSTALL_CLAUDE = f"`claude` is not on the deck's PATH. Install it with `{system.INSTALL['claude']}`, then Retry."
SIGN_IN_CLAUDE = "`claude` is not signed in. Sign in with `claude auth login`, then Retry."
SIGN_IN_CODEX = "`codex` is not signed in. Sign in with `codex login`, then Retry."


def absent(name):
    """A stand-in for a call that runs `name`, failing as it does when `name` is not on the PATH."""
    def fail(*args, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", name)
    return fail


def on_path(*missing):
    """Every agent but `missing` found on the deck's PATH, installed on this machine or not. Git runs for real, and
    Windows starts it by the file system.program finds, so git's own file is still the one looked up."""
    look = system.program
    return patch("deck.system.program", lambda name: None if name in missing else look(name) if name == "git" else f"/bin/{name}")


RUN, STOP, SESSIONS = tools.run, tools.stop, tools.sessions  # the deck's own, which each test's stand-ins replace
PORT = 8770  # the port the handler believes it answers on, which a request's Host header must name


class FakeServer:
    """What web.Handler reads of the server it runs in: its port, the settings, and shutdown."""

    def __init__(self, cfg):
        self.cfg, self.server_port, self.stopped = cfg, PORT, threading.Event()

    def shutdown(self):
        self.stopped.set()


class ApiTest(ProjectTest):
    def setUp(self):
        super().setUp()
        for kept in (board.CACHE, board.WATCHED, board.GONE, board.LISTED, board.VIEWER):  # the board's copies are the process's own
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.dict(web.STATUS)  # what the deck last saw is the process's own too
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(web.SHUTTING.clear)
        self.logged = []  # the lines the handler logs, which go to deck.log when the deck serves
        patcher = patch.object(web.Handler, "log_message", lambda handler, form, *args: self.logged.append(form % args))
        patcher.start()
        self.addCleanup(patcher.stop)

    def watch_requests(self):
        """Count the requests the handler is done with, for handled()."""
        finished, handle = threading.Semaphore(0), web.Handler.handle_one_request

        def done(handler):
            try:
                handle(handler)
            finally:
                finished.release()
        patcher = patch.object(web.Handler, "handle_one_request", done)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.finished = finished

    def handled(self, count):
        """Wait until `count` requests are done with: a handler logs some lines, and reads SLOW, after its answer, which
        the client may read first."""
        for _ in range(count):
            self.assertTrue(self.finished.acquire(timeout=5))

    def connect(self, server):
        """An HTTP connection to web.Handler, which answers on the other end of a socket pair in a thread
        of its own, as the server would on a connection to 127.0.0.1."""
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)

        def answer():
            with theirs:
                web.Handler(theirs, ("127.0.0.1", 50000), server)
        threading.Thread(target=answer, daemon=True).start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=30)
        connection.sock = ours
        return connection

    def api(self):
        """A deck serving this test's configuration, and a call to its API with the bearer token."""
        self.sign_in()
        server = FakeServer(self.cfg)

        def call(path, method="GET", sent=None, token=TOKEN, raw=None, headers=None):
            headers = ({"Authorization": f"Bearer {token}"} if token else {}) | (headers or {})
            data = raw if raw is not None else json.dumps(sent).encode() if sent is not None else b""
            connection = self.connect(server)
            connection.request(method, path, body=data if method == "POST" else None, headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read() or b"{}")
        call.server = server
        return call

    def card(self, call, number):
        """A card of the fake board as GET /api/board shows it."""
        code, shown = call("/api/board?owner=acme&number=1")
        self.assertEqual(code, 200, shown)
        return next(row for row in shown["items"] if row["number"] == number)

    def edits(self):
        return self.fake.edits()


class SignInTest(ApiTest):
    def test_an_api_call_without_the_bearer_token_is_refused_and_does_nothing(self):
        call = self.api()
        self.github.issue(5, "Question", "kind:research")
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        # Neither a missing token, a wrong one, nor a cookie holding the token opens the API.
        reads = ("/api/state", "/api/events", "/api/task/1", "/api/task/1/log", "/api/task/1/changes",
                 "/api/task/1/file?side=work&path=a.txt", "/api/boards", "/api/board?owner=acme&number=1",
                 "/api/board/views?owner=acme&number=1", "/api/signin")
        writes = ("/api/task/1/reject", "/api/task", "/api/task/1/ticket", "/api/board/item", "/api/board/move",
                  "/api/board/priority", "/api/board/area", "/api/board/run", "/api/board/run-ready", "/api/board/keep-going", "/api/keep",
                  "/api/board/spec", "/api/board/views", "/api/config/reload", "/api/pause", "/api/shutdown", "/api/signin", "/api/signout")
        sent = {"project": "demo", "kind": "dev", "title": "T", "prompt": "P", "phase": 1, "force": True,
                "item": "PVTI_5", "owner": "acme", "number": 1, "repo": "acme/widgets"}
        for token, cookie in ((None, None), ("wrong", None), (None, TOKEN)):
            headers = {"Cookie": f"deck={cookie}"} if cookie else {}
            for path in reads:
                code, refused = call(path, token=token, headers=headers)
                self.assertEqual(code, 401, path)
                self.assertIn("FinkyDeck: Reset sign-in", refused["error"])
            for path in writes:
                self.assertEqual(call(path, "POST", sent, token=token, headers=headers)[0], 401, path)
        self.assertEqual([(task["id"], task["state"]) for task in tasks.load_all()], [(1, "working")])
        self.assertEqual((self.fake.gh, self.fake.api, self.github.calls, (config.HOME / "paused").exists(),
                          call.server.stopped.is_set()), ([], [], [], False, False))
        self.assertEqual(call("/api/state")[0], 200)  # the same call, signed in

    def test_the_deck_serves_only_its_api(self):
        self.sign_in()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        server = FakeServer(self.cfg)

        def fetch(path, data=None, headers=None):
            connection = self.connect(server)
            connection.request("POST" if data is not None else "GET", path, body=data, headers=headers or {})
            response = connection.getresponse()
            return response.status, response.headers, response.read().decode()

        code, headers, text = fetch("/")  # any program on this machine may ask; it learns only where to go
        self.assertEqual((code, text), (200, "FinkyDeck API. Use the VS Code extension.\n"))
        self.assertEqual(headers["Content-Type"], "text/plain; charset=utf-8")
        self.assertEqual(headers["Content-Security-Policy"], "default-src 'none'; frame-ancestors 'none'")
        self.assertNotIn(TOKEN, text)
        # There are no pages, sign-in links or form posts: nothing sets a cookie.
        for path in (f"/login?key={TOKEN}", f"/task/{task['id']}", f"/task/{task['id']}/log", "/new?project=demo",
                     "/attention", "/sessions", "/history", "/deck.css", "/deck.js"):
            code, headers, _ = fetch(path)
            self.assertEqual(code, 404, path)
            self.assertIsNone(headers["Set-Cookie"], path)
        # Only refusals are logged, each without its query, so a token sent in a link never reaches deck.log.
        self.assertEqual(self.logged[0], '"GET /login" 404 -')
        self.assertEqual(len(self.logged), 9)
        self.assertNotIn(TOKEN, " ".join(self.logged))
        for path in (f"/task/{task['id']}/reject", "/new", "/pause"):
            form = f"token={TOKEN}&project=demo&kind=dev&title=T&prompt=P".encode()
            # The server may close before it reads a form it refuses, and the client then sees the connection
            # reset in place of the 404; either way nothing of it happens, as the lines below check.
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                self.assertEqual(fetch(path, form)[0], 404, path)
        # The handler logs its answer before it sends it: each form was routed and refused, not dropped unread.
        self.assertEqual(self.logged[9:], [f'"POST {path}" 404 -' for path in (f"/task/{task['id']}/reject", "/new", "/pause")])
        self.assertEqual([(item["id"], item["state"]) for item in tasks.load_all()], [(task["id"], "queued")])
        self.assertFalse((config.HOME / "paused").exists())
        self.assertEqual(fetch("/", headers={"Host": "evil.example"})[0], 400)  # DNS rebinding
        self.assertEqual(fetch("/api/state", headers={"Host": "evil.example", "Authorization": f"Bearer {TOKEN}"})[0], 400)

    def test_a_refused_path_never_logs_a_token_even_one_not_yet_signed_in_with(self):
        self.sign_in()
        server = FakeServer(self.cfg)
        with patch.object(web, "SIGN_IN", tokens.Checker()):  # this deck has not let the token in yet
            for path in (f"/{TOKEN}", f"/api/task/{TOKEN}", f"/api/{TOKEN}/log"):
                connection = self.connect(server)
                connection.request("GET", path)
                self.assertIn(connection.getresponse().status, (401, 404), path)
        self.assertEqual(self.logged, ['"GET /«redacted:deck-token»" 404 -', '"GET /api/task/«redacted:deck-token»" 401 -',
                                       '"GET /api/«redacted:deck-token»/log" 401 -'])

    def test_child_processes_inherit_no_sign_in(self):
        """The deck holds no token to pass on: Start gives it none, and the commands it runs get its own
        environment (sessions, Codex) or less (tests)."""
        self.sign_in()
        self.assertTrue(web.SIGN_IN.allowed(f"Bearer {TOKEN}"))
        seen = []
        real_popen = subprocess.Popen

        def popen(args, **kwargs):
            seen.append(kwargs.get("env") or dict(os.environ))
            return real_popen(args, **kwargs)
        with patch("deck.system.subprocess.Popen", popen):
            tools.spawn(["true"])
            tools.spawn(["true"], env=tools.TEST_ENV)
        self.assertEqual(len(seen), 2)
        for env in seen:
            self.assertFalse([key for key, value in env.items() if TOKEN in value or tokens.read()[0]["scrypt"]["hash"] in value])


class TaskCallTest(ApiTest):
    def test_state_shows_the_tasks_the_runner_the_projects_this_deck_and_other_sessions(self):
        call = self.api()
        self.widgets()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        self.tick("blocked", waitingFor="input needed")
        code, state = call("/api/state")
        self.assertEqual(code, 200)
        task, = state["tasks"]
        self.assertEqual((task["id"], task["state"], task["waiting"], task["needs_you"], task["attachable"], task["session_id"]),
                         (1, "working", True, True, True, "id0"))
        self.assertEqual((task["status"], task["tone"], task["actions"], task["kind_label"], task["state_label"]),
                         ("Claude needs your answer", "warn", ["reject"], "Development", "Working"))
        self.assertEqual(state["runner"] | {"windows": None, "hold": None, "limits": None},
                         {"paused": False, "slots": self.cfg["max_parallel"], "in_use": 0, "idle": 1, "hold": None, "missing": [],
                          "queue_reason": "", "error": "", "windows": None, "limits": None})
        self.assertEqual(state["runner"]["limits"],
                         {"claude": [], "codex": [], "read_at": {"claude": None, "codex": None},
                          "stale": {"claude": True, "codex": True}, "hold": {"claude": None, "codex": None},
                          "error": {"claude": "Quota not read yet", "codex": ""},
                          "labels": {"claude": "Claude", "codex": "Codex"}, "unreported": {}})
        self.assertEqual(state["projects"][0], {"name": "demo", "path": str(self.repo), "repo": "", "issues": "", "workflows": {}})
        self.assertEqual([item["name"] for item in state["projects"]], ["demo", "widgets"])
        package = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))
        self.assertEqual(state["deck"] | {"started": None},
                         {"pid": os.getpid(), "started": None, "path": str(ROOT), "version": package["version"],
                          "managed": os.environ.get("XPC_SERVICE_NAME") == "local.finkydeck"})
        self.assertEqual(state["others"], [])
        mine = str(Path("/tmp/a"))  # as this system writes it
        listing = [{"id": "id0", "name": "deck-1-0", "state": "blocked", "cwd": "/w", "kind": "background"},
                   {"id": "x1", "name": "mine", "state": "running", "cwd": mine, "kind": "interactive"},
                   {"id": "x2", "name": "old", "state": "done", "cwd": "/tmp/b", "kind": "background"}]
        with patch.dict(web.STATUS, listing=listing):
            self.assertEqual(call("/api/state")[1]["others"],
                             [{"id": "x1", "name": "mine", "state": "running", "cwd": mine, "kind": "interactive"}])

    def test_a_session_log_is_served_redacted(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.assertEqual(call(f"/api/task/{task['id']}/log"), (409, {"error": f"Task {task['id']} has no session yet"}))
        task["session_id"] = "id0"
        tasks.save(task)
        fake = REDACT_CASES["cases"][2]  # a fake GitHub token, in a line
        # Claude's own transcript is left as it is; what the task page reads is redacted. The log is read
        # only with claude on the PATH, which this test gives it, installed on this machine or not.
        with patch("deck.tools.logs", lambda session, pass_env=(): f"● Read .env\n{fake['text']}\n"), \
                patch("deck.system.program", lambda name: f"/bin/{name}"):
            self.assertEqual(call(f"/api/task/{task['id']}/log"), (200, {"text": f"● Read .env\n{fake['redacted']}\n"}))

    def test_a_turn_s_messages_tool_calls_answers_and_errors_are_served_redacted(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task |= {"session_id": f"deck-{task['id']}-1700000000", "worker": "copilot"}
        tasks.save(task)
        fake = REDACT_CASES["cases"][2]
        events = [{"type": "assistant.message", "data": {"content": fake["text"]}},
                  {"type": "tool.execution_start", "data": {"toolName": "bash", "arguments": {"command": fake["text"]}}}]
        path = config.HOME / "tasks" / str(task["id"]) / "turns" / task["session_id"]
        path.mkdir(parents=True)
        for name, text in (("1.json", json.dumps({"began": 1700000000, "agent": "copilot", "told": fake["text"]})),
                           ("1.jsonl", "".join(json.dumps(event) + "\n" for event in events)), ("1.log", fake["text"]), ("1.exit", "0")):
            (path / name).write_text(text, encoding="utf-8")
        text, safe = call(f"/api/task/{task['id']}/log")[1]["text"], fake["redacted"]
        self.assertEqual(text.split("\n")[1:], [f"You: {safe}", f"● {safe}", f"● bash({safe})", safe])

    def test_a_tasks_findings_are_named_for_the_review_that_wrote_them(self):
        # A new round's review can finish on another agent before the loop records its verdict, while the
        # last round's verdict, by the first agent, still shows on the page.
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        self.edit(tasks.get(1), "one\n")
        for _ in ("testing", "reviewing", "ready"):
            self.tick("done")
        task = tasks.get(1) | {"round": 2, "state": "reviewing", "reviewer": "claude"}
        tasks.save(task)
        finding = {"severity": "warning", "file": "a.txt", "line": 1, "claim": "Wrong", "why_it_matters": "Breaks", "fix": None}
        tasks.review_file(task).write_text(json.dumps({"verdict": "REVISE", "summary": "Checked.", "findings": [finding]}),
                                           encoding="utf-8")
        detail = web.task_detail(self.cfg, task)
        self.assertEqual((detail["agents"]["reviewed_by"], detail["findings_by"], len(detail["findings"])), ("Codex", "Claude", 1))
        tasks.review_file(task).unlink()  # with no findings of this round's own, the page shows the saved verdict's
        self.assertEqual(web.task_detail(self.cfg, task)["findings_by"], "Codex")

    def test_a_tasks_page_its_changes_and_files_and_nothing_outside_its_worktree(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        # The session renames a file, adds one, and plants links and a hard link to files outside the worktree.
        tree, outside = tasks.work(tasks.get(1)), Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret").write_text("not yours\n", encoding="utf-8")
        self.edit(tasks.get(1), "one\n")
        (tree / "docs").mkdir()
        (tree / "README.md").rename(tree / "docs" / "README.md")
        (tree / "link").symlink_to(outside / "secret")
        (tree / "sub").symlink_to(outside)
        os.link(outside / "secret", tree / "hard")
        for _ in ("testing", "reviewing", "ready"):
            self.tick("done")
        code, detail = call("/api/task/1")
        self.assertEqual((code, detail["actions"], detail["report"]), (200, ["accept", "revise", "reject"], "Did the work.\n"))
        self.assertEqual((detail["review"]["verdict"], detail["status"]), ("APPROVED", "Ready to accept, Codex approved"))
        self.assertEqual(detail["tests"], {"passed": True, "round": 1, "seconds": 1, "command": "make test", "code": 0,
                                           "output": "ran 3 tests\nOK"})
        self.assertEqual((detail["tickets"], detail["findings"], detail["prompt"]), ([], [], "Create a.txt"))
        code, changed = call("/api/task/1/changes")
        self.assertEqual((code, changed["base"], changed["tests"]["command"]), (200, tasks.get(1)["base"], "make test"))
        files = {item["path"]: item for item in changed["files"]}
        self.assertEqual(sorted(files), ["a.txt", "docs/README.md", "hard", "link", "sub"])
        self.assertEqual(files["a.txt"], {"status": "A", "path": "a.txt", "old_path": None, "added": 1, "removed": 0})
        self.assertEqual(files["docs/README.md"],
                         {"status": "R", "path": "docs/README.md", "old_path": "README.md", "added": 0, "removed": 0})

        def file(side, path):
            return call("/api/task/1/file?" + urllib.parse.urlencode({"side": side, "path": path}))
        self.assertEqual(file("work", "a.txt"), (200, {"text": "one\n", "missing": False}))
        self.assertEqual(file("base", "a.txt"), (200, {"text": "", "missing": True}))
        self.assertEqual(file("base", "README.md"), (200, {"text": "start\n", "missing": False}))
        self.assertEqual(file("work", "README.md"), (200, {"text": "", "missing": True}))
        self.assertEqual(file("work", "./docs/README.md"), (200, {"text": "start\n", "missing": False}))
        self.assertEqual(file("base", "docs"), (200, {"text": "", "missing": True}))
        for side, path in (("work", "../outside/secret"), ("base", "../x"), ("work", "docs/../../x"),
                           ("work", str(outside / "secret")), ("base", "/etc/hosts"), ("work", ""), ("work", "."),
                           ("work", "link"), ("work", "sub/secret"), ("work", "hard"), ("work", "docs"), ("left", "a.txt")):
            code, refused = file(side, path)
            self.assertEqual(code, 409, (side, path))
            self.assertNotIn("not yours", json.dumps(refused))
        with patch("deck.tasks.FILE_LIMIT", 3):
            self.assertEqual(file("work", "a.txt")[0], 409)
            self.assertEqual(file("base", "README.md")[0], 409)

        self.assertEqual(call("/api/task/1/merge", "POST"), (409, {"error": "Task 1 is ready; this needs pr_open"}))
        before = tasks.get(1)
        self.assertEqual(call("/api/task/1/revise", "POST", {"note": 7}), (409, {"error": "note must be text"}))
        code, sent_back = call("/api/task/1/revise", "POST", {"note": "Add a test."})
        self.assertEqual((code, sent_back["state"], sent_back["actions"]), (200, "queued", ["reject"]))
        self.assertIn("You sent it back: Add a test.", sent_back["notes"])
        tasks.save(before)  # the task as it was, for the calls below
        self.cfg["projects"]["demo"]["repo"] = "o/r"  # where its pull request opens
        self.assertEqual(call("/api/task/1/accept", "POST")[1]["state"], "pr_open")
        self.assertEqual(call("/api/task/1")[1]["status"], "Pull request open, checks not read yet")
        self.assertEqual(call("/api/task/9")[0], 409)
        self.assertEqual(call("/api/task/1/accept"), (404, {"error": "No such call"}))  # an action is a POST
        self.assertEqual(call("/api/task/1/log", "POST")[0], 404)
        self.assertEqual(call("/api/task/1", "POST")[0], 404)
        self.assertEqual(call("/api/nothing")[0], 404)

    def test_new_tasks_tickets_and_pause_and_nothing_starts_while_the_deck_stops(self):
        call = self.api()
        self.widgets()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.to_merged(task)
        # New tasks, checked the way the New task form checks them.
        code, made = call("/api/task", "POST", {"project": "widgets", "kind": "research", "title": "Why", "prompt": "Find out",
                                                "issue": "42"})
        self.assertEqual((code, made["id"], made["state"], made["issue"], made["project"]), (200, 2, "queued", 42, "widgets"))
        self.assertEqual(tasks.get(2)["board_sync"]["to"], "queued")  # its card goes to In progress
        for sent in ({"project": "demo", "kind": "command", "title": "T", "prompt": "/next", "issue": 3},
                     {"project": "demo", "kind": "dev", "title": "T", "prompt": "P", "issue": 0},
                     {"project": "demo", "kind": "dev", "title": "T", "prompt": "P", "issue": True},
                     {"project": "nope", "kind": "dev", "title": "T", "prompt": "P"},
                     {"project": "demo", "kind": "spec", "title": "T", "prompt": "P"},
                     {"project": "demo", "kind": "dev", "title": 5, "prompt": "P"},
                     {"project": "demo", "kind": "dev", "title": "T", "prompt": "-rf"}):
            self.assertEqual(call("/api/task", "POST", sent)[0], 409, sent)
        self.assertEqual(call("/api/task", "POST", raw=b"{not json"), (400, {"error": "Send a JSON object"}))
        self.assertEqual(call("/api/task", "POST", raw=b"[1]")[0], 400)
        self.assertEqual(call("/api/board/area", "POST", raw=b"[1]")[0], 400)
        for path in ("/api/task", "/api/board/area"):
            connection = self.connect(call.server)
            connection.putrequest("POST", path, skip_host=True)
            for header, value in (("Host", f"127.0.0.1:{call.server.server_port}"), ("Authorization", f"Bearer {TOKEN}"),
                                  ("Content-Length", str(web.BODY_LIMIT + 1))):
                connection.putheader(header, value)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 413, path)  # refused before the body is read
            connection.close()
        self.assertEqual(len(tasks.load_all()), 2)

        # A ticket from the report: the title travels as JSON; a task with no report has none to give.
        self.assertEqual(call("/api/task/2/ticket", "POST", {"title": "Use X"}),
                         (409, {"error": "This task has no report to make a ticket from"}))
        self.assertEqual(call("/api/task/1/ticket", "POST", {"title": 7})[0], 409)
        self.cfg["projects"]["demo"]["repo"] = "acme/code"  # an issue opens in the project's GitHub repository
        code, made = call("/api/task/1/ticket", "POST", {"title": "Follow up"})
        self.assertEqual((code, made["id"]), (200, 1))
        self.assertEqual(call("/api/task/1")[1]["tickets"], [{"url": "https://github.com/o/r/issues/12", "task": 3}])
        self.assertEqual((tasks.get(3)["title"], tasks.get(3)["issue"]), ("Follow up", 12))

        revision = events.REVS.get("status", 0)
        self.assertEqual(call("/api/pause", "POST"), (200, {"paused": True}))
        self.assertGreater(events.REVS.get("status", 0), revision)  # the sidebar reads the state again
        self.assertTrue(call("/api/state")[1]["runner"]["paused"])
        self.assertIn("Paused", call("/api/state")[1]["runner"]["queue_reason"])
        self.assertEqual(call("/api/resume", "POST"), (200, {"paused": False}))
        web.SHUTTING.set()  # between an accepted stop and the end: no action starts anything
        for path in ("/api/pause", "/api/task/2/reject", "/api/board/move", "/api/board/area"):
            self.assertEqual(call(path, "POST", {"item": "PVTI_5", "status_id": "s_ready"}),
                             (409, {"error": "The deck is stopping"}), path)
        self.assertEqual(call("/api/state")[0], 200)
        self.assertEqual(tasks.get(2)["state"], "queued")

    def test_shutdown_asks_before_it_cuts_work_short_and_the_loop_starts_nothing_after(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "research", "Why", "Find out")
        reviewing = tasks.get(1)
        reviewing |= {"state": "reviewing", "reviewer": "codex"}  # as a review that began records its reviewer
        tasks.save(reviewing)
        code, refused = call("/api/shutdown", "POST")
        self.assertEqual((code, refused["busy"]), (409, [{"id": 1, "title": "Why", "state": "reviewing",
                                                           "state_label": "Codex reviewing",
                                                           "agents": {"worker": "Claude", "reviewer": "Codex", "reviewed_by": ""}}]))
        self.assertIn("#1 codex reviewing", refused["error"])
        self.assertEqual(call("/api/shutdown", "POST", {"force": "yes"})[0], 409)
        # A review held for Codex's window runs nothing yet, so stopping cuts nothing short.
        reviewing["review_hold"] = "five_hour window at 80% used"
        tasks.save(reviewing)
        asked = threading.Event()
        with patch("deck.web.stop_deck", lambda server: asked.set()):
            self.assertEqual(call("/api/shutdown", "POST")[0], 200)
            # The handler starts the stop in a thread after it answers: wait for it, or the real
            # stop_deck could run once the patch is gone and stop the server this test goes on to use.
            self.assertTrue(asked.wait(5))
        web.SHUTTING.clear()
        del reviewing["review_hold"]
        tasks.save(reviewing)
        self.assertFalse(call.server.stopped.is_set())
        self.assertEqual(call("/api/shutdown", "POST", {"force": True}),
                         (200, {"stopping": True, "pid": os.getpid(), "managed": web.DECK["managed"]}))
        self.assertTrue(call.server.stopped.wait(5))  # the deck stops serving
        # Once a stop is accepted the loop starts nothing more, so it cuts short only what it warned about.
        ticked = []

        def tick(*_):
            ticked.append(True)
            raise SystemExit  # past the loop's own catch, so a wrong pass ends the test, not hangs it
        with patch("deck.tools.sessions", lambda *_: []), patch("deck.tasks.tick", tick):
            web.loop(self.cfg)
        self.assertEqual(ticked, [])

    def test_shutdown_asks_before_it_cuts_short_tests_whose_review_waits(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task = tasks.get(1) | {"state": "reviewing", "beside": 1, "review_hold": "Codex 5h window 82%"}
        tasks.save(task)
        self.fake.pending[tasks.tests_file(task)] = "{}"
        code, refused = call("/api/shutdown", "POST")
        self.assertEqual((code, [(row["id"], row["state"]) for row in refused["busy"]]), (409, [(1, "testing")]))

    def test_a_task_that_lints_is_shown_stops_the_deck_only_when_forced_and_can_be_rejected(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        linting = tasks.get(1) | {"state": "linting"}
        tasks.save(linting)
        self.assertEqual(web.status(linting), ("active", "Linting"))
        self.assertEqual(web.role_for(self.cfg, linting), None)  # no result to start the worker on yet
        code, refused = call("/api/shutdown", "POST")
        self.assertEqual((code, [(task["id"], task["state"], task["state_label"]) for task in refused["busy"]]),
                         (409, [(1, "linting", "Linting")]))
        self.assertIn("#1 linting", refused["error"])
        code, shown = call("/api/task/1")
        self.assertEqual((code, shown["actions"]), (200, ["reject"]))
        self.assertEqual(call("/api/task/1/reject", "POST", {})[0], 200)
        self.assertEqual(tasks.get(1)["state"], "rejected")

    def test_a_lint_result_is_served_in_the_task_list_and_on_its_page(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.assertNotIn("lint", call("/api/state")[1]["tasks"][0])
        self.assertNotIn("lint", call("/api/task/1")[1])
        task |= {"state": "ready", "round": 2, "lint": {"passed": False, "round": 2, "seconds": 3, "head": "abc", "skipped": False}}
        tasks.save(task)
        kept = {"passed": False, "round": 2, "seconds": 3, "skipped": False}
        self.assertEqual(call("/api/state")[1]["tasks"][0]["lint"], kept)
        self.assertEqual(call("/api/task/1")[1]["lint"], kept)  # its run's file is gone: the summary still shows
        run = {"command": "ruff check .", "passed": False, "code": 1, "seconds": 3, "output": "a.py:1:1 F401"}
        tasks.lint_file(task).write_text(json.dumps(run), encoding="utf-8")
        shown = call("/api/task/1")[1]
        self.assertEqual(shown["lint"], kept | {"command": "ruff check .", "code": 1, "output": "a.py:1:1 F401"})
        self.assertEqual((shown["findings"], shown["status"]), ([], "Yours to judge: lint failed"))

    def test_a_lint_run_of_this_round_shows_over_the_last_rounds_summary(self):
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task |= {"state": "linting", "round": 2, "lint": {"passed": False, "round": 1, "seconds": 3, "head": "abc", "skipped": False}}
        run = {"command": "ruff check .", "passed": True, "code": None, "seconds": 0, "output": "", "skipped": "No sandbox."}
        tasks.lint_file(task).write_text(json.dumps(run), encoding="utf-8")
        self.assertEqual(web.task_detail(self.cfg, task)["lint"], {
            "passed": True, "round": 2, "seconds": 0, "skipped": True, "command": "ruff check .", "code": None, "output": ""})

    def test_a_secret_in_a_lint_run_is_served_redacted(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        fake = REDACT_CASES["cases"][2]  # a fake GitHub token, in a line
        run = {"command": f"lint {fake['text']}", "passed": False, "code": 1, "seconds": 3, "output": f"a.py:1\n{fake['text']}\n"}
        tasks.lint_file(task).write_text(json.dumps(run), encoding="utf-8")
        shown = call("/api/task/1")[1]["lint"]
        self.assertEqual((shown["command"], shown["output"]), (f"lint {fake['redacted']}", f"a.py:1\n{fake['redacted']}\n"))

    def test_ready_work_says_whether_its_lint_run_or_its_tests_failed(self):
        def result(passed, number=2, skipped=False):
            return {"passed": passed, "round": number, "seconds": 1, "skipped": skipped}
        approved, revise = ({"verdict": verdict, "reviewer": "codex"} for verdict in ("APPROVED", "REVISE"))
        for said, tone, kept in (
                ("Yours to judge: lint failed", "warn", {"lint": result(False)}),
                ("Yours to judge: tests failed", "warn", {"lint": result(True), "tests": result(False)}),
                ("Yours to judge: lint and tests failed", "warn", {"lint": result(False), "tests": result(False)}),
                # A failed lint run starts no tests and no review, so theirs are an earlier round's.
                ("Yours to judge: lint failed", "warn", {"lint": result(False), "tests": result(False, 1), "review": revise}),
                ("Ready to accept", "good", {"lint": result(False, 1)}),  # the project lints no more
                ("Ready to accept", "good", {"lint": result(True)}),
                ("Ready to accept, lint skipped", "good", {"lint": result(True, skipped=True)}),
                ("Ready to accept, Codex approved, lint skipped", "good", {"lint": result(True, skipped=True), "review": approved}),
                ("Yours to judge: tests failed, lint skipped", "warn", {"lint": result(True, skipped=True), "tests": result(False)}),
                ("Yours to judge: Codex still asks for changes, lint skipped", "warn",
                 {"lint": result(True, skipped=True), "review": revise})):
            with self.subTest(said=said, kept=kept):
                self.assertEqual(web.ready_status({"state": "ready", "round": 2} | kept), (tone, said))

    def test_reload_applies_live_settings_and_names_the_ones_that_wait_for_a_restart(self):
        self.write_config(f'max_parallel = 3\n\n[projects.demo]\npath = {config.toml_string(str(self.repo))}\ntest = "make test"\n')
        self.cfg = config.load()
        call = self.api()
        self.assertEqual(call("/api/state")[1]["runner"]["slots"], 3)
        config.set_value("deck", "max_parallel", 6)
        config.set_value("deck", "port", 8781)
        config.set_value("deck", "board_check_seconds", 45)
        config.set_value("project", "merge_method", "merge", project="demo")
        revision = events.REVS.get("status", 0)
        self.addCleanup(board.configure, config.DEFAULTS)
        code, answer = call("/api/config/reload", "POST", {})
        self.assertEqual(code, 200, answer)
        self.assertEqual(answer["restart"], ["port"])
        self.assertEqual(sorted((item["scope"], item["key"]) for item in answer["applied"]),
                         [("deck", "board_check_seconds"), ("deck", "max_parallel"), ("project", "demo")])
        self.assertEqual(call("/api/state")[1]["runner"]["slots"], 6)  # live, with no restart
        self.assertEqual((self.cfg["port"], self.cfg["projects"]["demo"]["merge_method"], board.STAMP_EVERY), (8770, "merge", 45))
        self.assertGreater(events.REVS.get("status", 0), revision)  # the sidebar reads the state again
        # A bad file is refused, and the deck keeps what it has.
        (config.HOME / "config.toml").write_text("max_parallel = 0\n", encoding="utf-8")
        code, answer = call("/api/config/reload", "POST", {})
        self.assertEqual((code, self.cfg["max_parallel"]), (409, 6))
        self.assertIn("config.toml was not loaded again: ", answer["error"])
        self.assertIn("max_parallel is a whole number", answer["error"])


    def test_a_fix_checks_round_the_deck_started_names_the_failed_checks(self):
        checks = [{"name": "tests"}, {"name": "lint", "run": "1", "job": "2"}]
        started = {"state": "queued", "round": 2, "fixing": {"head": "abc", "checks": checks},
                   "auto_fix": {"round": 2, "checks": ["tests", "lint"]}}
        pressed = {"state": "queued", "round": 2, "fixing": {"head": "abc", "checks": checks}}
        self.assertEqual(web.fix_notes(started), ["Fix checks started: tests, lint failed"])
        self.assertEqual(web.fix_notes(pressed), ["Fixes the pull request's failing checks: tests, lint"])


class BoardCallTest(ApiTest):
    def test_board_routes_check_every_id_and_move_with_undo(self):
        self.widgets()
        github = self.github
        github.issue(5, "Question", "kind:research")
        github.issue(6, "Other repo's", "kind:research")
        github.items["PVTI_6"]["content"]["repository"]["nameWithOwner"] = "acme/elsewhere"
        call = self.api()
        self.assertEqual(call("/api/boards")[1]["boards"][0]["key"], "acme/1")
        for query in ("owner=acme", "owner=acme&number=0", "owner=-x&number=1", "owner=acme&number=1x",
                      "owner=other&number=1", "owner=acme&number=2"):
            code, refused = call(f"/api/board?{query}")
            self.assertEqual(code, 409, (query, refused))
        code, shown = call("/api/board?owner=ACME&number=1")  # GitHub logins ignore case
        self.assertEqual((code, shown["project"]["key"], shown["keep_going"]), (200, "acme/1", {}))
        self.assertEqual(shown["viewer"], "me")  # your login, for the board's "assigned to me" filter
        with patch("deck.board.viewer", lambda: (_ for _ in ()).throw(tools.Hold("gh is not signed in"))):
            self.assertIsNone(call("/api/board?owner=acme&number=1")[1]["viewer"])

        # Moves: only a known item, only to one of the board's Status options; Undo goes back where it was.
        for sent in ({"item": "PVTI_99", "status_id": "s_ready"}, {"item": "nope", "status_id": "s_ready"},
                     {"item": 5, "status_id": "s_ready"}, {"item": "PVTI_5", "status_id": "s_nope"},
                     {"item": "PVTI_5", "status_id": 3}, {"item": "PVTI_5", "status_id": "s_ready", "from": "<x>"},
                     {"item": "PVTI_5"}):
            self.assertEqual(call("/api/board/move", "POST", sent)[0], 409, sent)
        self.assertEqual(github.status(5), "Backlog")
        code, moved = call("/api/board/move", "POST", {"item": "PVTI_5", "status_id": "s_ready", "from": "s_backlog"})
        self.assertEqual((code, moved["row"]["status"], moved["from"], github.status(5)), (200, "Ready", "s_backlog", "Ready"))
        self.assertEqual(self.card(call, 5)["status"], "Ready")
        code, undone = call("/api/board/move", "POST", {"item": "PVTI_5", "status_id": moved["from"], "from": "s_ready"})
        self.assertEqual((code, undone["row"]["status"], undone["from"]), (200, "Backlog", "s_ready"))
        code, cleared = call("/api/board/move", "POST", {"item": "PVTI_5", "status_id": None})
        self.assertEqual((code, cleared["row"]["status"], github.status(5)), (200, None, None))

        # Priority: only the board's options, and an option must be sent, null to clear it.
        for sent in ({"item": "PVTI_5", "option": "IFSSO_none"}, {"item": "PVTI_5", "option": "s_ready"},
                     {"item": "PVTI_5", "option": ["IFSSO_low"]}, {"item": "PVTI_5"}):
            self.assertEqual(call("/api/board/priority", "POST", sent)[0], 409, sent)
        code, set_ = call("/api/board/priority", "POST", {"item": "PVTI_5", "option": "IFSSO_low"})
        self.assertEqual((code, set_["row"]["priority"], set_["row"]["priority_id"]), (200, "Low", "IFSSO_low"))
        code, set_ = call("/api/board/priority", "POST", {"item": "PVTI_5", "option": None})
        self.assertEqual((code, set_["row"]["priority"]), (200, None))
        # An item that left the board: GitHub refuses the write, and the read before a run drops it.
        del github.items["PVTI_6"]
        self.assertEqual(call("/api/board/move", "POST", {"item": "PVTI_6", "status_id": "s_ready"}),
                         (409, {"error": "GitHub refused POST /graphql: Could not resolve to a node with the global id of 'PVTI_6'"}))
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_6", "kind": "research"}),
                         (409, {"error": "That item is no longer on the board"}))
        self.assertNotIn(6, [row["number"] for row in call("/api/board?owner=acme&number=1")[1]["items"]])
        # An answer GitHub should never give is refused, not dropped.
        broken = {"id": "PVTI_5", "project": {"id": "PVT_acme1"}, "fieldValues": {"nodes": 5}}
        with patch.object(FakeGitHub, "BoardItem", lambda github, variables: {"node": broken}):
            code, refused = call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "research"})
        self.assertEqual(code, 409)
        self.assertIn("GitHub's answer was not what the deck expected", refused["error"])
        # A command the deck stops as it goes is refused the same way as a stopping deck.
        with patch("deck.board.move", lambda *_: (_ for _ in ()).throw(tools.Stopping("The deck stopped this command"))):
            self.assertEqual(call("/api/board/move", "POST", {"item": "PVTI_5", "status_id": "s_ready"}),
                             (409, {"error": "The deck is stopping"}))
        # Keep going takes a board item id for its epic.
        for sent in ({"epic": "x;", "on": True}, {"on": True}, {"epic": "PVTI_5", "on": "yes"}):
            self.assertEqual(call("/api/board/keep-going", "POST", sent)[0], 409, sent)

    def test_keep_going_for_a_project_has_its_own_route(self):
        self.widgets()
        self.github.issue(5, "Epic", "kind:research", sub=(1, 0))
        call = self.api()
        self.assertEqual(call("/api/board?owner=acme&number=1")[1]["keep_projects"], {})
        for sent in ({"project": "ghost", "on": True}, {"project": 5, "on": True}, {"project": "widgets"}, {"project": "", "on": True},
                     {"epic": "PVTI_5", "on": True}, {"project": "widgets", "on": False}):
            self.assertEqual(call("/api/keep", "POST", sent)[0], 409, sent)
        code, answer = call("/api/keep", "POST", {"project": "widgets", "on": True})
        self.assertEqual((code, list(answer), answer["keep_projects"]["widgets"]["boards"]), (200, ["keep_projects"], ["acme/1"]))
        shown = call("/api/board?owner=acme&number=1")[1]
        self.assertEqual((shown["keep_going"], shown["keep_projects"]), ({}, answer["keep_projects"]))
        self.assertEqual(set(shown["keep_projects"]["widgets"]), {"since", "log", "boards", "notice"})
        self.assertEqual(call("/api/keep", "POST", {"project": "widgets", "on": False}), (200, {"keep_projects": {}}))

    def test_a_cards_area_is_set_and_cleared_and_only_in_the_boards_own_area_field(self):
        self.widgets()
        github = self.github
        github.selects = {"Part": ["Docs", "Engine", "Art"], "Platform": ["Desktop"]}
        github.issue(5, "Five", "kind:implementation")
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}}
        call = self.api()
        self.card(call, 5)
        good = {"owner": "ACME", "number": 1, "item": "PVTI_5", "option": "o_Docs", "from": None}
        for bad in ({"item": "PVTI_99"}, {"item": 5}, {"owner": None}, {"number": 2}, {"owner": "other"}, {"option": "o_Desktop"},
                    {"option": ["o_Docs"]}, {"option": "<x>"}, {"from": "o_Art"}, {"from": 5}):
            self.assertEqual(call("/api/board/area", "POST", good | bad)[0], 409, bad)
        for left in ("option", "from"):  # neither is taken as none when it is left out
            code, refused = call("/api/board/area", "POST", {key: value for key, value in good.items() if key != left})
            self.assertEqual((code, refused), (409, {"error": f"Send {left}: an option id, or null for none"}))
        self.assertFalse({"BoardMove", "BoardClear"} & set(github.ops()))
        # A field id in the request changes nothing: the setting alone says which field is written.
        code, answer = call("/api/board/area", "POST", good | {"field": "F_Platform", "fieldId": "PVTSSF_status"})
        self.assertEqual((code, answer["row"]["area"], answer["row"]["area_id"], answer["row"]["status"]), (200, "Docs", "o_Docs", "Backlog"))
        self.assertEqual([github.chosen(5, field) for field in ("Part", "Platform", "Status")], ["Docs", None, "Backlog"])
        code, answer = call("/api/board/area", "POST", good | {"option": None, "from": "o_Docs"})
        self.assertEqual((code, answer["row"]["area"], answer["row"]["area_id"], self.card(call, 5)["area"]), (200, None, None, None))
        self.assertEqual((self.edits(), github.status(5)), ([], "Backlog"))

    def test_a_new_issue_is_answered_with_what_github_made_and_can_start_at_once(self):
        self.widgets()
        github = self.github
        github.issue(5, "Question", "kind:research")
        call = self.api()
        good = {"owner": "acme", "number": 1, "repo": "acme/widgets", "title": "Find out", "body": "Why?", "kind": "research",
                "priority": "IFSSO_high", "parent": "PVTI_5", "status": "s_ready"}
        for bad in ({"repo": "acme/elsewhere"}, {"title": " "}, {"kind": "spec"}, {"priority": "s_ready"},
                    {"parent": "PVTI_x;"}, {"parent": 5}, {"status": "IFSSO_high"}, {"owner": "other"}, {"start": "spec"},
                    {"body": 5}, {"repo": None}):
            self.assertEqual(call("/api/board/item", "POST", good | bad)[0], 409, bad)
        self.assertNotIn("BoardCreate", github.ops())
        code, made = call("/api/board/item", "POST", good)
        self.assertEqual(code, 200, made)
        row = made["row"]
        self.assertEqual((row["number"], row["status"], row["priority"], row["labels"], row["parent"]["number"], made["task"]),
                         (6, "Ready", "High", ["kind:research"], 5, None))
        # Start now: the new issue runs at once, assigned to you.
        code, made = call("/api/board/item", "POST", good | {"title": "Go", "start": "dev", "status": None, "parent": None})
        self.assertEqual((code, made["task"]["kind"], made["task"]["issue"], made["row"]["number"]), (200, "dev", 7, 7))
        self.assertEqual(self.edits()[-3:], [["acme/widgets#7", "+labels", ["kind:implementation"]],
                                             ["acme/widgets#7", "-labels", ["kind:research"]], ["acme/widgets#7", "+assignees", ["me"]]])
        code, made = call("/api/board/item", "POST", good | {"title": "Decide", "kind": "", "start": "decision", "parent": None})
        self.assertEqual((code, made["task"], made["start_error"]), (200, None, "Project widgets names no decision skill under workflows"))
        self.assertEqual(made["row"]["labels"], [])
        # Once GitHub has made the issue, it is in the answer even when its card cannot be read, so a
        # client never makes it again.
        github.fail.add("BoardItem")
        code, made = call("/api/board/item", "POST", good | {"title": "Card unread", "start": "research", "parent": None})
        self.assertEqual((code, made["issue"]["number"], made["issue"]["url"], made["row"], made["task"]),
                         (200, 9, "https://github.com/acme/widgets/issues/9", None, None))
        self.assertIn("Its card could not be read", made["problems"][0])
        self.assertEqual(made["start_error"], "Its card could not be read, so it did not start; run it from the board")
        github.fail.clear()

    def test_a_new_issue_takes_an_area_of_the_board_and_is_answered_when_it_is_not_set(self):
        self.widgets()
        github = self.github
        github.selects = {"Part": ["Docs", "Engine", "Art"], "Platform": ["Desktop"]}
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}}
        call = self.api()
        good = {"owner": "acme", "number": 1, "repo": "acme/widgets", "title": "Find out", "status": None, "area": "o_Docs"}
        for bad in ({"area": "o_Desktop"}, {"area": ["o_Docs"]}, {"area": "<x>"}, {"area": ""}):
            self.assertEqual(call("/api/board/item", "POST", good | bad)[0], 409, bad)
        self.assertNotIn("BoardCreate", github.ops())
        code, made = call("/api/board/item", "POST", good)
        self.assertEqual((code, made["row"]["area"], made["row"]["area_id"], made["problems"]), (200, "Docs", "o_Docs", []))
        github.fail.add("BoardMove")
        code, made = call("/api/board/item", "POST", good)
        self.assertEqual((code, made["issue"]["number"], made["row"]["area"], len(made["problems"])), (200, 2, None, 1))
        self.assertRegex(made["problems"][0], "^Its area was not set: ")

    def test_a_new_issue_is_answered_when_a_disk_error_stops_its_card_being_shown(self):
        self.widgets()
        call = self.api()
        good = {"owner": "acme", "number": 1, "repo": "acme/widgets", "title": "Find out", "body": "Why?", "kind": "research",
                "status": "s_ready"}

        def disk_full(*_):
            raise OSError(errno.ENOSPC, "No space left on device")

        # The card is read, but its task files are not: the issue is still answered with its number and URL.
        with patch("deck.board.decorate", disk_full):
            code, made = call("/api/board/item", "POST", good)
            self.assertEqual((code, made["issue"]["number"], made["issue"]["url"], made["row"], made["task"]),
                             (200, 1, "https://github.com/acme/widgets/issues/1", None, None))
            self.assertIn("No space left on device", made["problems"][-1])
            code, made = call("/api/board/item", "POST", good | {"title": "Go", "start": "research"})
            self.assertEqual((code, made["issue"]["number"], made["row"], made["task"]), (200, 2, None, None))
            self.assertIn("No space left on device", made["start_error"])

    def test_a_new_issue_is_answered_when_the_deck_stops_as_it_starts(self):
        self.widgets()
        call = self.api()
        good = {"owner": "acme", "number": 1, "repo": "acme/widgets", "title": "Go", "body": "Why?", "kind": "research",
                "status": "s_ready", "start": "research"}
        with patch("deck.tasks.run_issue", lambda *_, **__: (_ for _ in ()).throw(tools.Stopping("The deck stopped this command"))):
            code, made = call("/api/board/item", "POST", good)
        self.assertEqual((code, made["issue"]["number"], made["issue"]["url"], made["row"]["number"], made["task"],
                          made["start_error"]), (200, 1, "https://github.com/acme/widgets/issues/1", 1, None,
                                                 "The deck stopped this command"))

    def test_a_run_a_moves_notice_offered_is_checked_against_the_card_as_read_again(self):
        self.widgets()
        github = self.github
        call = self.api()

        def card(status="In progress", labels=("kind:implementation",), body="", pulls=(), **more):
            node = github.issue(5, "Five", *labels, status=status, **more)
            node["content"]["body"] = body
            node["content"]["closedByPullRequestsReferences"]["nodes"] = [
                {"number": number, "state": "OPEN", "url": f"https://github.com/acme/widgets/pull/{number}"} for number in pulls]

        card()
        github.issue(6, "Six", "kind:implementation")
        shown = call("/api/board?owner=acme&number=1")[1]
        row = next(row for row in shown["items"] if row["number"] == 5)
        offered = {"board": "acme/1", "signin": shown["signin"], "viewer": shown["viewer"], "status_id": row["status_id"]}
        self.assertEqual((shown["queued_status"], row["status"]), ("In progress", "In progress"))
        run = {"item": "PVTI_5", "kind": "dev", "offered": offered}

        def refused(words, sent=run):
            code, answer = call("/api/board/run", "POST", sent)
            self.assertEqual(code, 409, answer)
            self.assertRegex(answer["error"], words)
            self.assertEqual((self.edits(), tasks.load_all()), ([], []))

        labels = self.cfg["labels"]
        # Each changed on GitHub only: the deck's copy of the board still has the card as it was offered.
        for words, change in (("has moved", {"status": "In review"}), ("has moved", {"status": None}),
                              ("no longer offers", {"labels": ("kind:research",)}), ("no longer offers", {"labels": ()}),
                              ("guarded", {"labels": ("kind:implementation", labels["guarded"])}),
                              ("blocked or parked", {"labels": ("kind:implementation", labels["blocked"])}),
                              ("blocked or parked", {"labels": ("kind:implementation", labels["parked"])}),
                              ("waits", {"body": "**Blocked by:** #6"}), ("waits", {"body": "**Blocked by:** a review"}),
                              ("open pull request", {"pulls": (9,)}), ("closed", {"state": "CLOSED"})):
            with self.subTest(words=words, change=change):
                card(**change)
                refused(words)
        card()
        with patch("deck.board.blockers_read", lambda row: False):
            refused("Blocked by")
        for name, value in (("board", "acme/2"), ("signin", "another"), ("viewer", "kim"), ("status_id", "s_ready")):
            refused("sign-in|another board|has moved", run | {"offered": offered | {name: value}})
        for value in ("x", [], {}, offered | {"status_id": None}):
            refused("offered", run | {"offered": value})
        self.cfg["board_status"] = {"queued": "Ready"}
        refused("has moved")
        del self.cfg["board_status"]
        code, made = call("/api/board/run", "POST", run)
        self.assertEqual((code, made.get("issue")), (200, 5), made)

    def offered_run(self, call):
        """What a client sends for the run a move's notice offers on card #5, from the board as it reads it now."""
        shown = call("/api/board?owner=acme&number=1")[1]
        row = next(row for row in shown["items"] if row["number"] == 5)
        offered = {"board": "acme/1", "signin": shown["signin"], "viewer": shown["viewer"], "status_id": row["status_id"]}
        return {"item": "PVTI_5", "kind": "dev", "offered": offered}

    def test_a_run_a_moves_notice_offered_asks_github_whether_its_blockers_are_still_closed(self):
        self.widgets()
        github = self.github
        github.issue(5, "Five", "kind:implementation", status="In progress")["content"]["body"] = "**Blocked by:** #6"
        github.issue(6, "Six", "kind:implementation", state="CLOSED")
        call = self.api()
        run = self.offered_run(call)

        def refused(words):
            code, answer = call("/api/board/run", "POST", run)
            self.assertEqual(code, 409, answer)
            self.assertRegex(answer["error"], words)
            self.assertEqual((self.edits(), tasks.load_all()), ([], []))

        self.fake.issue_states[6] = "OPEN"  # reopened on GitHub: the deck's copy of the board still has it closed
        refused("Issue #5 still waits")
        del self.fake.issue_states[6]
        blocker = github.items.pop("PVTI_6")  # GitHub no longer answers for it
        refused("Not Found")
        github.items["PVTI_6"] = blocker
        code, made = call("/api/board/run", "POST", run)
        self.assertEqual((code, made.get("issue")), (200, 5), made)

    def test_a_run_a_moves_notice_offered_asks_github_about_the_blockers_it_links_too(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation", status="In progress")
        self.github.link("I_5", ("acme/widgets", 6, "CLOSED"))
        call = self.api()
        run = self.offered_run(call)
        self.fake.issue_states[6] = "OPEN"  # reopened since GitHub gave the link
        code, answer = call("/api/board/run", "POST", run)
        self.assertEqual((code, answer["error"]), (409, "Issue #5 still waits on what it is blocked by"))
        self.fake.issue_states[6] = "CLOSED"
        self.github.link("I_5", None)  # an issue GitHub counts and does not show
        code, answer = call("/api/board/run", "POST", run)
        self.assertEqual((code, answer["error"]), (409, "Issue #5 still waits on what it is blocked by"))
        self.github.link("I_5", ("acme/widgets", 6, "CLOSED"))
        code, made = call("/api/board/run", "POST", run)
        self.assertEqual((code, made.get("issue")), (200, 5), made)

    def test_a_run_a_moves_notice_offered_is_refused_once_another_account_is_signed_in(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation", status="In progress", assignees=("me",))
        call = self.api()
        run = self.offered_run(call)

        def refused(words):
            code, answer = call("/api/board/run", "POST", run)
            self.assertEqual(code, 409, answer)
            self.assertRegex(answer["error"], words)
            self.assertEqual((self.edits(), tasks.load_all()), ([], []))

        self.github.fail = {"Viewer"}  # GitHub does not say who is signed in
        refused("Viewer refused")
        self.github.fail = set()
        self.fake.login = "kim"  # signed out and in again as someone else, with the first login still read
        with patch.object(self.github, "Viewer", lambda variables: {"viewer": {"login": "kim"}}):
            refused("sign-in for board acme/1 changed")
            # Offered again to the new account, the run asks before taking the issue over from the old one.
            run = self.offered_run(call)
            self.assertEqual(run["offered"]["viewer"], "kim")
            self.assertEqual(call("/api/board/run", "POST", run),
                             (409, {"error": "Issue #5 is assigned to me; take it over?", "assignees": ["me"]}))

    def test_a_run_a_moves_notice_offered_edits_nothing_once_the_sign_in_changes_under_it(self):
        self.widgets()
        github = self.github
        github.issue(5, "Five", "kind:implementation", status="In progress")["content"]["body"] = "**Blocked by:** #6"
        github.issue(6, "Six", "kind:implementation", state="CLOSED")
        call = self.api()
        run = self.offered_run(call)
        auth = deck_github.client().auth
        auth.cached = False  # as the deck's own sign-in is: read again before every call
        first = auth.token.return_value
        # Another account signs in while GitHub is asked about the blocker, or as the issue is read for the brief.
        for name in ("issue_state", "issue_text"):
            with self.subTest(during=name):
                auth.token.return_value = first
                asked = getattr(deck_github, name)

                def switched(*args, asked=asked):
                    answer = asked(*args)
                    auth.token.return_value = deck_github.Token("kims-token", None)
                    return answer

                with patch(f"deck.github.{name}", switched):
                    code, answer = call("/api/board/run", "POST", run)
                self.assertEqual(code, 409, answer)
                self.assertRegex(answer["error"], "sign-in changed")
                self.assertEqual((self.edits(), tasks.load_all()), ([], []))
        code, made = call("/api/board/run", "POST", run)  # the sign-in now kept serves the next run
        self.assertEqual((code, made.get("issue")), (200, 5), made)

    def test_run_from_a_card_reads_it_again_relabels_and_asks_before_a_takeover(self):
        self.widgets()
        github = self.github
        github.issue(5, "Research or build", "kind:implementation")
        github.issue(6, "Someone else's", "kind:research", assignees=("alice", "me"))
        github.issue(9, "Parked", "kind:research", "parked")
        github.issue(10, "Written outside", "kind:research", author="NONE")
        github.issue(11, "Closed", "kind:research", state="CLOSED")
        github.issue(12, "A decision", "kind:decision")
        github.issue(28, "Section A", "kind:research", "section:A", sub=(7, 7))
        call = self.api()
        actions = {row["number"]: row["actions"] for row in call("/api/board?owner=acme&number=1")[1]["items"]}
        self.assertEqual(actions, {5: ["research", "dev", "move", "priority"], 6: ["research", "dev", "move", "priority"],
                                   9: ["move", "priority"], 10: ["move", "priority"], 11: ["move", "priority"],
                                   12: ["research", "dev", "move", "priority"], 28: ["move", "priority"]})
        for sent in ({"item": "PVTI_5", "kind": "spec"}, {"item": "PVTI_5", "kind": None},
                     {"item": "PVTI_5", "kind": "dev", "takeover": "yes"}, {"item": "PVTI_5", "kind": "dev", "takeover": True},
                     {"item": "PVTI_5", "kind": "dev", "takeover": ["bad login!"]}, {"item": "PVTI_9", "kind": "research"},
                     {"item": "PVTI_10", "kind": "research"}, {"item": "PVTI_11", "kind": "research"},
                     {"item": "PVTI_28", "kind": "research"}, {"item": "PVTI_77", "kind": "dev"}):
            self.assertEqual(call("/api/board/run", "POST", sent)[0], 409, sent)
        self.assertEqual(self.edits(), [])
        # The card is read again before it runs: parked since the board was read, it is refused.
        github.items["PVTI_5"]["content"]["labels"]["nodes"].append({"name": "parked"})
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "research"}),
                         (409, {"error": "Issue #5 is blocked or parked"}))
        github.items["PVTI_5"]["content"]["labels"]["nodes"].pop()
        code, run = call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "research"})
        self.assertEqual((code, run["kind"], run["issue"], run["project"], run["title"]), (200, "research", 5, "widgets", "#5 Research or build"))
        self.assertEqual(self.edits(), [["acme/widgets#5", "+labels", ["kind:research"]],
                                        ["acme/widgets#5", "-labels", ["kind:implementation"]], ["acme/widgets#5", "+assignees", ["me"]]])
        self.assertEqual(tasks.get(run["id"])["board"], {"key": "acme/1", "project_id": "PVT_acme1", "item_id": "PVTI_5"})
        self.assertEqual(self.card(call, 5)["task"], {"id": run["id"], "state": "queued", "state_label": "Queued", "waiting": False,
                                                      "rate_limited": False, "review_hold": False})
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "research"}),
                         (409, {"error": f"Task #{run['id']} is already working issue #5"}))

        # Someone else is assigned: the client is told who, and asked before it takes the issue over.
        self.fake.api.clear()
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_6", "kind": "research"}),
                         (409, {"error": "Issue #6 is assigned to alice; take it over?", "assignees": ["alice"]}))
        # Bob is assigned before you confirm: taking it over from Alice unassigns nobody, and you are asked again.
        github.items["PVTI_6"]["content"]["assignees"]["nodes"] = [{"login": "Bob"}, {"login": "me"}]
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_6", "kind": "research", "takeover": ["alice"]}),
                         (409, {"error": "Issue #6 is assigned to Bob; take it over?", "assignees": ["Bob"]}))
        self.assertEqual(self.edits(), [])
        code, run = call("/api/board/run", "POST", {"item": "PVTI_6", "kind": "research", "takeover": ["bob"]})
        self.assertEqual(code, 200)
        self.assertEqual(self.edits(), [["acme/widgets#6", "+assignees", ["me"]], ["acme/widgets#6", "-assignees", ["Bob"]]])

        # The GitHub edit runs outside the task lock, and a second Run of the same issue meanwhile is refused.
        entered, release, free = threading.Event(), threading.Event(), []

        def slow_edit(*args, **kwargs):
            probe = threading.Thread(target=lambda: free.append(tasks.LOCK.acquire(timeout=2) and (tasks.LOCK.release() or True)))
            probe.start()
            probe.join()
            entered.set()
            release.wait(5)
        first = []
        with patch("deck.github.edit_issue", slow_edit):
            runner = threading.Thread(target=lambda: first.append(call("/api/board/run", "POST", {"item": "PVTI_12", "kind": "dev"})))
            runner.start()
            self.assertTrue(entered.wait(5))
            self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_12", "kind": "research"}),
                             (409, {"error": "Issue #12 is being started already"}))
            self.assertEqual(call("/api/state")[0], 200)
            release.set()
            runner.join(5)
        self.assertEqual((free, first[0][0], first[0][1]["kind"]), ([True], 200, "dev"))
        self.assertEqual(tasks.STARTING, set())

    def test_a_public_projects_dev_tickets_come_from_its_issues_repo(self):
        self.public()
        self.github.issue(5, "Build the ledger", "kind:implementation")
        call = self.api()
        self.assertEqual(self.card(call, 5)["project"], "widgets")  # the repository's own project, for the card
        code, run = call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "dev"})
        self.assertEqual((code, run.get("project"), run.get("issue")), (200, "demo", 5), run)
        self.assertEqual(tasks.get(run["id"])["issue_text"], "Body:\n> Body of Build the ledger")
        self.assertEqual({edit[0] for edit in self.edits()}, {"acme/widgets#5"})
        # The card finds the task in the code project, and research on the same issue is refused.
        self.assertEqual(self.card(call, 5)["task"]["id"], run["id"])
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "research"}),
                         (409, {"error": f"Task #{run['id']} is already working issue #5"}))

    def test_run_ready_starts_only_the_tickets_still_ready_and_answers_what_it_skipped(self):
        self.widgets()
        github = self.github
        github.issue(30, "Area A, phase 0", "kind:implementation", sub=(8, 0))

        def ticket(number, body, *labels, **extra):
            node = github.issue(number, f"Ticket {number}", *labels, parent=extra.pop("parent", 30), **extra)
            node["content"]["body"] = f"**Epic:** #30\n**Blocked by:** {body}\n\n## What to build\n"
        ticket(31, "nothing", "kind:implementation", "ready-for-agent")
        ticket(32, "nothing", "kind:implementation", "ready-for-agent", "guarded")
        ticket(33, "Build it, #31", "kind:implementation", "blocked")
        ticket(36, "Build it, #31", "kind:implementation", "ready-for-agent")  # labelled ready, but #31 is open
        ticket(37, "nothing", "kind:implementation", "ready-for-agent", assignees=("me",))
        ticket(39, "nothing", "kind:implementation", "ready-for-agent", parent=None)  # under no epic
        ticket(40, "nothing", "kind:implementation", "ready-for-agent")
        ticket(42, "nothing", "kind:implementation", "ready-for-agent")
        call = self.api()
        flows = {row["number"]: row["flow"] for row in call("/api/board?owner=acme&number=1")[1]["items"]}
        self.assertEqual({number for number, flow in flows.items() if flow and flow["batch"]}, {31, 37, 40, 42})
        for bad in ({"epic": "PVTI_30", "items": []}, {"epic": "PVTI_30", "items": "PVTI_31"}, {"epic": "PVTI_30", "items": ["x"]},
                    {"epic": "PVTI_30", "items": ["PVTI_31"] * 51}, {"epic": "PVTI_31", "items": ["PVTI_31"]},
                    {"epic": "PVTI_99", "items": ["PVTI_31"]}, {"items": ["PVTI_31"]}):
            self.assertEqual(call("/api/board/run-ready", "POST", bad)[0], 409, bad)
        self.assertEqual(tasks.load_all(), [])
        # Only what the client showed is started, each checked again as it is now on GitHub.
        github.items["PVTI_37"]["content"]["assignees"]["nodes"] = [{"login": "bob"}]  # taken since the board was read
        code, ran = call("/api/board/run-ready", "POST", {"epic": "PVTI_30", "items": [
            "PVTI_31", "PVTI_31", "PVTI_32", "PVTI_33", "PVTI_36", "PVTI_37", "PVTI_39", "PVTI_99"]})
        self.assertEqual(code, 200, ran)
        self.assertEqual([task["issue"] for task in ran["started"]], [31])
        self.assertEqual({item["number"]: item["reason"] for item in ran["skipped"]}, {
            32: "Issue #32 is guarded; run it from its card",
            33: "Issue #33 is blocked or parked",
            36: "Issue #36 still waits on #31",
            37: "Issue #37 is assigned to bob; run it from its card",
            39: "Issue #39 is not a sub-issue of #30 any more",
            None: "That item is on no board the deck has read; open the board again"})
        self.assertEqual((tasks.get(ran["started"][0]["id"])["kind"], tasks.get(ran["started"][0]["id"])["board"]["item_id"]),
                         ("dev", "PVTI_31"))
        self.assertNotIn("-assignees", {edit[1] for edit in self.edits()})  # nobody was unassigned
        self.assertFalse(self.card(call, 31)["flow"]["batch"])  # a task works it now
        code, again = call("/api/board/run-ready", "POST", {"epic": "PVTI_30", "items": ["PVTI_31"]})
        self.assertEqual((code, again["started"], again["skipped"][0]["reason"]),
                         (200, [], f"Task #{ran['started'][0]['id']} is already working issue #31"))

        # Whatever stops it partway, it answers what it started: out of time, the deck stopping, an error on one ticket.
        def skipped(answer):
            return [(item["number"], item["reason"]) for item in answer["skipped"]]
        self.assertEqual(skipped(web.run_ready(self.cfg, "PVTI_30", ["PVTI_42"], budget=-1)),
                         [(42, "Run ready ran out of time before this one; press it again")])
        web.SHUTTING.set()
        try:
            self.assertEqual(skipped(web.run_ready(self.cfg, "PVTI_30", ["PVTI_42"])), [(42, "The deck is stopping")])
        finally:
            web.SHUTTING.clear()
        real_refresh = board.refresh
        with patch("deck.board.refresh", lambda key, item: (_ for _ in ()).throw(KeyError("content")) if item == "PVTI_40" else real_refresh(key, item)):
            done = web.run_ready(self.cfg, "PVTI_30", ["PVTI_40", "PVTI_42"])
        self.assertEqual(([task["issue"] for task in done["started"]], skipped(done)), ([42], [(40, "'content'")]))

    def test_spec_from_a_finished_research_epic_once_per_phase_then_its_tickets(self):
        self.widgets()
        self.cfg["projects"]["widgets"]["workflows"] |= {"spec": "to-spec", "tickets": "to-tickets"}
        self.github.issue(28, "Section A", "kind:research", "section:A", sub=(7, 7))
        self.github.issue(2, "Section C", "kind:research", "section:C", sub=(4, 3))
        call = self.api()
        actions = {row["number"]: row["actions"] for row in call("/api/board?owner=acme&number=1")[1]["items"]}
        self.assertEqual([number for number, found in actions.items() if "spec" in found], [28])  # research still open on #2
        for phase in (9, "x", None, True):
            self.assertEqual(call("/api/board/spec", "POST", {"item": "PVTI_28", "phase": phase})[0], 409, phase)
        self.assertEqual(call("/api/board/spec", "POST", {"item": "PVTI_2", "phase": 1})[0], 409)
        code, spec = call("/api/board/spec", "POST", {"item": "PVTI_28", "phase": 1})
        self.assertEqual((code, spec["kind"], spec["title"], spec["issue"]), (200, "spec", "Spec: Section A, Phase 1", None))
        self.assertEqual(call("/api/board/spec", "POST", {"item": "PVTI_28", "phase": "1"})[0], 409)  # already being written
        self.assertEqual(self.card(call, 28)["task"]["id"], spec["id"])
        self.assertEqual(self.edits(), [])  # an epic is not assigned
        self.assertEqual(call(f"/api/task/{spec['id']}")[1]["notes"][0], "Writes specs/section-a-phase-1.md from research epic #28")

        task, = self.tick()
        task = self.to_merged(task, "specs/section-a-phase-1.md")
        code, shown = call(f"/api/task/{task['id']}")
        self.assertEqual((code, shown["actions"], shown["status"]), (200, ["cut"], "Merged"))
        self.assertRegex(shown["notes"][1], "^Lines against the base after round 1: .* \\+1/\u22120 other$")  # a spec is prose
        self.assertEqual(call(f"/api/task/{task['id']}/cut", "POST")[0], 200)
        self.assertEqual(call(f"/api/task/{task['id']}/cut", "POST")[0], 409)  # cut once
        shown = call(f"/api/task/{task['id']}")[1]
        self.assertEqual((shown["actions"], shown["tickets_task"]), ([], 2))
        cutting = tasks.get(2)
        self.assertEqual((cutting["kind"], cutting["title"], cutting["prompt"]),
                         ("command", "Tickets: Section A, Phase 1", "/to-tickets specs/section-a-phase-1.md"))
        self.assertEqual(call("/api/board/spec", "POST", {"item": "PVTI_28", "phase": 2})[0], 200)  # another phase

    def test_a_decision_runs_from_its_card_once_its_project_has_the_skill_and_shows_the_brief(self):
        self.widgets()
        self.github.issue(29, "Pick availability", "kind:decision", "ready-for-agent")
        self.github.issue(20, "Owner decisions", "kind:decision", sub=(16, 0))
        self.github.issue(51, "Pick lot matching", "kind:decision", "blocked")
        call = self.api()
        self.assertNotIn("decision", self.card(call, 29)["actions"])  # no decision skill yet
        self.assertEqual(call("/api/board/run", "POST", {"item": "PVTI_29", "kind": "decision"})[0], 409)
        self.cfg["projects"]["widgets"]["workflows"]["decision"] = "decision-brief"
        self.assertIn("decision", self.card(call, 29)["actions"])
        for number in (20, 51):  # the epic; a decision still blocked
            self.assertNotIn("decision", self.card(call, number)["actions"])
        code, run = call("/api/board/run", "POST", {"item": "PVTI_29", "kind": "decision"})
        self.assertEqual((code, run["kind"], run["kind_label"]), (200, "decision", "Decision"))
        self.assertEqual(self.edits(), [["acme/widgets#29", "+assignees", ["me"]]])  # already labelled a decision
        task, = self.tick()
        # The brief is in, and the session waits for the owner's answer.
        task.update(state="answered", last="# Brief\nOption A or B. Recommend A.",
                    messages=[{"at": 1, "text": "A, but revisit", "session": "s"}])
        tasks.save(task)
        shown = call(f"/api/task/{task['id']}")[1]
        self.assertIn("Recommend A.", shown["last"])
        self.assertEqual((shown["attachable"], shown["session_id"], shown["actions"], shown["status"], shown["needs_you"]),
                         (True, "id0", ["close", "reject"], "Claude replied", True))
        self.assertEqual(shown["answers"], [{"at": 1, "text": "A, but revisit"}])  # under Your answers


class LoopTest(ApiTest):
    def test_queued_work_says_why_it_waits(self):
        self.assertEqual(web.queue_reason(self.cfg, tasks.load_all()), "")
        tasks.add(self.cfg, "demo", "dev", "Wait", "Do it")
        with patch.dict(web.STATUS, hold="weekly_all window at 76% used; new work waits at 75%"):
            self.assertEqual(web.queue_reason(self.cfg, tasks.load_all()),
                             "Waiting for Claude usage: weekly_all window at 76% used; new work waits at 75%.")
            self.assertIn("Waiting for Claude usage: weekly_all", web.state_view(self.cfg)["runner"]["queue_reason"])
            self.cfg["max_parallel"] = 0
            self.assertEqual(web.queue_reason(self.cfg, tasks.load_all()), "Waiting for a free slot: 0 of 0 in use.")
            config.HOME.mkdir(parents=True, exist_ok=True)
            (config.HOME / "paused").touch()
            self.assertIn("Paused", web.queue_reason(self.cfg, tasks.load_all()))
        (config.HOME / "paused").unlink()
        self.cfg["max_parallel"] = 3
        with patch.dict(web.STATUS, hold=None):
            self.assertEqual(web.queue_reason(self.cfg, tasks.load_all()), "Starts on the next pass, within 20 seconds.")

    def test_the_loops_read_their_ages_and_pass_from_config(self):
        # The loop's pass and the age of the reading work starts on; the limits loop's two ages.
        self.cfg = self.cfg | {"loop_seconds": 7, "limits_often_seconds": 120, "limits_idle_seconds": 900, "night": "01:00-06:00"}
        self.cfg["projects"]["demo"]["pass_env"] = ["HTTPS_PROXY"]  # the usage probe reaches Claude as a session does
        tasks.add(self.cfg, "demo", "research", "Question", "Find out")
        asked, slept = [], []

        def admission(cap, max_age, night, pass_env=()):
            asked.append((max_age, night, pass_env))
            return tools._admission | {"at": 1, "hold": "wait"}

        class Done(Exception):
            pass

        sleep = loop_sleep(Done, slept.append)
        with patch("deck.tools.admission", admission), patch("deck.tools.sessions", lambda *_: []), \
                patch("deck.system.program", lambda name: f"/bin/{name}"), \
                patch("deck.web.time.sleep", sleep), self.assertRaises(Done):
            web.loop(self.cfg)
        self.assertEqual((asked, slept), ([(120, (60, 360), ["HTTPS_PROXY"])], [7]))
        self.assertEqual((web.STATUS["hold"], tasks.load_all()[0]["state"]), ("wait", "queued"))
        with patch.dict(web.STATUS, {"hold": None}):
            self.assertEqual(web.queue_reason(self.cfg, [{"state": "queued"}]), "Starts on the next pass, within 7 seconds.")
        ages = []

        def codex(cfg, age):
            ages.append(age)
            web.SHUTTING.set()
        with patch("deck.web.codex_quota", codex), patch("deck.web.claude_quota", lambda cfg, age: ages.append(age)), \
                patch("deck.system.program", lambda name: f"/bin/{name}"):
            web.limits_loop(self.cfg)
        self.assertEqual(ages, [120, 120])  # work is queued: often
        self.assertTrue(web.reads_often([{"state": "working", "rate_limited": "resets at 5"}]))
        self.assertFalse(web.reads_often([{"state": "working"}]))
        # A review waiting for its reviewer's usage starts from a reading taken after the window resets.
        self.assertTrue(web.reads_often([{"state": "reviewing", "review_hold": "Claude 5h window 96%"}]))
        self.assertFalse(web.reads_often([{"state": "reviewing"}]))

    def test_the_loop_reads_a_first_starts_labels_before_it_takes_the_task_lock(self):
        self.widgets()
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        held = []

        def free():
            taken = tasks.LOCK.acquire(timeout=0)
            held.append(not taken)
            if taken:
                tasks.LOCK.release()

        def label_list(method, path, body, query=""):
            other = threading.Thread(target=free)
            other.start()
            other.join()
            return 200, [{"name": name} for name in self.fake.repo_labels]

        class Done(Exception):
            pass

        sleep = loop_sleep(Done)
        with patch.object(self.fake, "api_answer", label_list), patch("deck.tools.sessions", lambda *_: []), \
                patch("deck.web.claude_quota", lambda cfg, age: tools._admission | {"hold": None}), \
                on_path(), patch("deck.web.time.sleep", sleep), \
                self.assertRaises(Done):
            web.loop(self.cfg)
        self.assertEqual((held, tasks.load_all()[0]["state"]), ([False], "working"))

    def test_a_failing_pass_keeps_the_loop_alive_and_shows_why(self):
        class Done(Exception):
            pass

        sleep = loop_sleep(Done)
        fake = REDACT_CASES["cases"][2]
        with patch("deck.tools.sessions", lambda *_: (_ for _ in ()).throw(ValueError(fake["text"]))), \
                patch("deck.system.program", lambda name: f"/bin/{name}"), patch("deck.web.time.sleep", sleep), \
                patch.dict(web.STATUS), contextlib.redirect_stderr(io.StringIO()) as printed, self.assertRaises(Done):
            web.loop(self.cfg)
            self.assertEqual(web.STATUS["error"], f"ValueError: {fake['redacted']}")
        self.assertNotIn("ghp_FAKE", printed.getvalue())


class UsageTest(ApiTest):
    """Whose usage limits the deck reads and shows: those of the agents its projects' roles name."""

    def roles(self, worker, reviewer):
        project = self.cfg["projects"]["demo"]
        project.update(worker=project["worker"] | {"agent": worker}, reviewer=project["reviewer"] | {"agent": reviewer})

    def limits_pass(self, *missing):
        """The agents whose usage one pass of the limits loop reads, with `missing` not on the deck's PATH."""
        read = []

        def probe(name, reading):
            def quota(cfg, age):
                read.append(name)
                return reading
            return quota
        web.SHUTTING.clear()
        self.addCleanup(web.SHUTTING.clear)
        with patch("deck.web.codex_quota", probe("codex", tools._codex)), \
                patch("deck.web.claude_quota", probe("claude", tools._admission)), \
                patch("deck.system.program", lambda name: None if name in missing else f"/bin/{name}"), \
                patch.object(web.SHUTTING, "wait", lambda _: web.SHUTTING.set()):
            web.limits_loop(self.cfg)
        web.SHUTTING.clear()
        return read

    def loop_pass(self, path, admission=None):
        """One pass of the loop with only the folder `path` on the deck's PATH, and Claude's usage read by `admission`."""
        class Done(Exception):
            pass
        for patcher in (patch.dict(web.STATUS), patch.dict(os.environ, {"PATH": str(path)})):
            patcher.start()
            self.addCleanup(patcher.stop)
        with patch("deck.tools.sessions", lambda *_: []), patch("deck.tools.admission", admission or tools.admission), \
                patch("deck.web.time.sleep", loop_sleep(Done)), self.assertRaises(Done):
            web.loop(self.cfg)
        self.assertEqual(web.STATUS["error"], "")
        return web.state_view(self.cfg)["runner"]

    def folder(self, *commands):
        path = Path(self.temp.name) / "on-path"
        path.mkdir()
        for name in commands:
            fake_command(path / name, "#!/bin/sh\nexit 0\n")
        return path

    def test_projects_on_copilot_only_read_neither_claudes_nor_codexs_usage_and_hold_nothing(self):
        self.roles("copilot", "copilot")
        self.assertEqual(self.limits_pass(), [])
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with patch("deck.tools.outdated", lambda *_: ""), patch("deck.tools.signed_in", lambda *_, **__: True), \
                patch("deck.tasks.start", lambda *_, **__: None):
            runner = self.loop_pass(self.folder("copilot"), lambda *_: self.fail("Claude's usage was read"))
        self.assertEqual((runner["hold"], runner["missing"]), (None, []))
        self.assertNotIn("usage", runner["queue_reason"])
        limits = runner["limits"]
        self.assertEqual((limits["labels"], limits["unreported"]), ({}, {"copilot": "Copilot"}))
        self.assertEqual(limits["hold"], {"claude": None, "codex": None})

    def test_usage_is_read_only_for_the_agents_the_roles_name(self):
        for worker, reviewer, read in (("claude", "codex", ["codex", "claude"]), ("copilot", "codex", ["codex"]),
                                       ("claude", "", ["claude"]), ("copilot", "claude", ["claude"]),
                                       ("gemini", "gemini", ["codex", "claude"])):  # what the deck runs in place of one it lacks
            with self.subTest(worker=worker, reviewer=reviewer):
                self.roles(worker, reviewer)
                self.assertEqual(self.limits_pass(), read)
        self.assertEqual(self.limits_pass("claude"), ["codex"])
        self.cfg["projects"] = {}
        self.assertEqual(self.limits_pass(), [])

    def test_a_session_stopped_at_claudes_limit_is_held_for_retry_once_no_project_names_claude(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        demo = self.cfg["projects"]["demo"]
        self.cfg["projects"]["other"] = demo | {"worker": demo["worker"] | {"agent": "claude"}}
        with patch("deck.tools.rate_limited", return_value="You've hit your limit"):
            task, = self.tick("blocked")
            self.assertEqual((task["state"], task["rate_limited"]), ("working", "You've hit your limit"))
            self.roles("copilot", "copilot")
            task, = self.tick("blocked")
            self.assertEqual(task["state"], "working")  # another project still has Claude's usage read, which wakes it
            del self.cfg["projects"]["other"]
            self.assertEqual(self.limits_pass(), [])
            task, = self.tick("blocked")
        self.assertEqual((task["state"], task["held_from"]), ("held", "working"))
        self.assertIn("Claude stopped at a usage limit: You've hit your limit.", task["reason"])
        self.assertIn("Retry", task["reason"])
        tasks.retry(self.cfg, task)
        self.assertEqual(tasks.get(1)["state"], "queued")  # for the project's worker now

    def test_a_session_known_to_wait_at_a_limit_is_held_though_its_agent_is_gone_once_no_project_names_it(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        with patch("deck.tools.rate_limited", return_value="You've hit your limit"):
            self.tick("blocked")
        empty = self.folder("copilot")
        self.loop_pass(empty)  # Claude is still the project's worker: followed again once it is back
        self.assertEqual(tasks.get(1)["state"], "working")
        self.roles("copilot", "")
        self.loop_pass(empty)
        task = tasks.get(1)
        self.assertEqual((task["state"], task["held_from"]), ("held", "working"))
        self.assertIn("Claude stopped at a usage limit: You've hit your limit.", task["reason"])
        # Retry starts no second session in the worktree while the first cannot be stopped.
        tasks.retry(self.cfg, task)
        with patch("deck.tools.run", RUN), patch("deck.tools.stop", STOP), patch("deck.tools.sessions", SESSIONS):
            task, = self.tick()
        self.assertEqual((task["state"], len(self.fake.launched)), ("held", 1))
        self.assertIn("`claude` is not on the deck's PATH", task["reason"])

    def test_a_working_session_not_known_to_wait_is_left_alone_while_its_agent_is_gone(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        self.roles("copilot", "")
        self.loop_pass(self.folder("copilot"))
        self.assertEqual(tasks.get(1)["state"], "working")

    def test_a_reload_while_the_loop_looks_for_agents_keeps_its_own_answer(self):
        self.roles("copilot", "")
        demo = self.cfg["projects"]["demo"]
        fresh = self.cfg | {"projects": {"demo": demo | {"worker": demo["worker"] | {"agent": "claude"}}}}
        look, reloads = web.absent_agents, []

        def reload():
            with tasks.LOCK:
                web.reload(self.cfg)

        def looks(cfg):
            absent = look(cfg)
            if not reloads:  # the roles change between the loop's look and what it keeps of it
                reloads.append(threading.Thread(target=reload))
                reloads[0].start()
                reloads[0].join(0.5)
            return absent

        class Done(Exception):
            pass
        with patch.dict(web.STATUS), patch.dict(os.environ, {"PATH": str(self.folder("copilot"))}), \
                patch("deck.config.load", return_value=fresh), patch("deck.web.absent_agents", looks), \
                patch("deck.web.time.sleep", loop_sleep(Done, lambda _: reloads[0].join())), \
                contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(Done):
                web.loop(self.cfg)
            self.assertEqual([row["name"] for row in web.state_view(self.cfg)["runner"]["missing"]], ["claude"])

    def test_the_folders_this_deck_searches_are_served_apart_from_the_state_and_redacted(self):
        call, secret = self.api(), REDACT_CASES["cases"][2]
        folders = [str(Path(self.temp.name) / "one"), secret["text"].replace(os.pathsep, "")]
        with patch.dict(os.environ, {"PATH": os.pathsep.join(folders)}):
            code, said = call("/api/searched")
            self.assertEqual((code, said["folders"][0]), (200, folders[0]))
            self.assertNotIn("ghp_FAKE", json.dumps(said))
            self.assertNotIn(folders[0], json.dumps(call("/api/state")[1]["runner"]))

    def test_the_folders_served_come_with_the_agents_missing_from_them_now(self):
        self.roles("claude", "copilot")
        call, folder = self.api(), self.folder("copilot")
        with patch.dict(os.environ, {"PATH": str(folder)}), patch.dict(web.STATUS, {"missing": []}):  # the loop has not looked yet
            code, said = call("/api/searched")
            self.assertEqual((code, said), (200, {
                "missing": [{"name": "claude", "label": "Claude Code", "install": system.INSTALL["claude"]}], "folders": [str(folder)]}))
            fake_command(folder / "claude", "#!/bin/sh\nexit 0\n")
            web.STATUS["missing"] = ["claude"]  # nor since Claude was installed
            self.assertEqual(call("/api/searched")[1]["missing"], [])

    @unittest.skipIf(system.WINDOWS, "Windows has no folders of its own for a PATH that is not set")
    def test_the_folders_served_and_logged_are_those_searched_when_path_is_unset_or_empty(self):
        self.roles("claude", "")
        call, folder = self.api(), self.folder("claude")
        with patch.dict(os.environ), patch("os.confstr", {"CS_PATH": str(folder)}.get):
            del os.environ["PATH"]
            self.assertEqual(call("/api/searched")[1], {"missing": [], "folders": [str(folder)]})
            for path, folders in ((None, [str(folder)]), ("", [])):
                with self.subTest(path=path), patch.dict(web.STATUS), patch("deck.tools.SEARCHED", set()), \
                        contextlib.redirect_stderr(io.StringIO()) as log:
                    if path is None:
                        (folder / "claude").unlink()
                    else:
                        os.environ["PATH"] = path
                    said = call("/api/searched")[1]
                    self.assertEqual(([row["name"] for row in said["missing"]], said["folders"]), (["claude"], folders))
                    self.assertEqual(web.look_for_agents(self.cfg), ["claude"])
                    self.assertEqual(log.getvalue(), f"`claude` is not on the deck's PATH, which is {os.pathsep.join(folders)}\n")

    def waiting_review(self):
        """A task whose review waits for its reviewer's usage."""
        tools._codex["at"] = 0
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        self.edit(tasks.get(1), "one\n")
        self.tick("done")
        task, = self.tick("done")
        self.assertEqual((task["state"], task["review_hold"]), ("reviewing", "Codex usage not read yet"))
        return task

    def turned_off(self, slots):
        """The task whose review waits, a pass after its project's reviewer is turned off, with `slots` slots."""
        task = self.waiting_review()
        self.roles("claude", "")
        self.cfg["max_parallel"] = slots
        self.assertIsNone(web.agent_for(self.cfg, task))  # no agent to be missing or signed out
        task, = self.tick("done")
        return task["state"], "review_hold" in task, self.fake.reviews

    def test_a_review_that_waits_is_skipped_once_its_project_has_no_reviewer(self):
        self.assertEqual(self.turned_off(3), ("ready", False, []))

    def test_a_review_that_waits_for_its_reviewer_and_a_slot_is_skipped_too(self):
        self.assertEqual(self.turned_off(0), ("ready", False, []))

    def test_retry_of_a_review_that_never_started_is_ready_once_its_project_has_no_reviewer(self):
        task = self.waiting_review()
        tasks.save(task | {"state": "held", "held_from": "reviewing", "reason": "`codex` is not signed in"})
        self.roles("claude", "")
        tasks.retry(self.cfg, tasks.get(1))
        self.assertEqual((tasks.get(1)["state"], self.fake.reviews), ("ready", []))

    def test_the_first_state_names_a_missing_agent_and_so_does_the_one_after_a_reload(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.roles("claude", "")
        seen, server = [], MagicMock(server_port=0)
        server.__enter__.return_value = server
        server.serve_forever.side_effect = lambda: seen.append(web.state_view(self.cfg)["runner"])
        with patch("deck.web.DeckServer", return_value=server), patch("deck.web.shutil.which", lambda name: f"/bin/{name}"), \
                patch("deck.system.program", lambda name: None), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()), patch("deck.web.loop"), patch("deck.web.limits_loop"), \
                patch("deck.board.board_loop"), patch("deck.keep.loop"), patch("deck.notify.loop") as notices, \
                patch("deck.tools.reap", return_value=[]), \
                patch("deck.web.signal.signal"):
            web.serving(self.cfg, 0)
            tools.STOPPING.clear()
            projects = {"demo": self.cfg["projects"]["demo"] | {"worker": self.cfg["projects"]["demo"]["worker"] | {"agent": "copilot"}}}
            with patch("deck.config.load", return_value=self.cfg | {"projects": projects}):
                web.reload(self.cfg)
            seen.append(web.state_view(self.cfg)["runner"])
        self.assertEqual([([row["name"] for row in runner["missing"]], runner["hold"]) for runner in seen],
                         [(["claude"], None), (["copilot"], None)])
        notices.assert_called_once_with(self.cfg, web.SHUTTING, web.notice)  # a deck that serves sends notices

    def test_on_windows_an_agent_in_a_quoted_folder_of_path_is_found_as_its_launcher_finds_it(self):
        folder = Path(self.temp.name) / "npm;tools"
        folder.mkdir()
        (folder / "claude.cmd").write_text("@echo off\n", encoding="utf-8")
        self.roles("claude", "")
        with patch.object(system, "WINDOWS", True), \
                patch.dict(os.environ, {"PATH": f'"{folder}";{Path(self.temp.name) / "elsewhere"}', "PATHEXT": ".exe;.cmd"}):
            self.assertEqual(web.absent_agents(self.cfg), [])
            self.assertEqual(web.reads_usage_of(self.cfg), ["claude"])
            self.assertNotIn("claude", web.missing_agents())

    def test_on_windows_the_log_tells_a_folder_with_a_semicolon_from_two_folders(self):
        self.roles("claude", "")
        said = "`claude` is not on the deck's PATH, which is "
        with patch.object(system, "WINDOWS", True), patch.dict(web.STATUS), patch("deck.tools.SEARCHED", set()), \
                patch.dict(os.environ, {"PATHEXT": ".exe;.cmd"}), contextlib.redirect_stderr(io.StringIO()) as log:
            for path in ('"/no/npm;tools";"/no/bin"', "/no/npm;tools;/no/bin", '/no/"npm;tools";/no/bin'):  # the last is the first again
                os.environ["PATH"] = path
                self.assertEqual(web.look_for_agents(self.cfg), ["claude"])
        self.assertEqual(log.getvalue().splitlines(), [f'{said}"/no/npm;tools";/no/bin', f"{said}/no/npm;tools;/no/bin"])

    def test_claudes_usage_is_the_queues_reason_only_for_work_it_holds_back(self):
        self.roles("copilot", "claude")
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with patch.dict(web.STATUS, hold="session window at 96% used", missing=[]):
            self.assertEqual(web.queue_reason(self.cfg, tasks.load_all()), "Starts on the next pass, within 20 seconds.")
            self.roles("claude", "codex")
            self.assertIn("Waiting for Claude usage", web.queue_reason(self.cfg, tasks.load_all()))
            tasks.save(tasks.get(1) | {"collect": True})  # it goes on with the session it has
            self.assertIn("Starts on the next pass", web.queue_reason(self.cfg, tasks.load_all()))

    def test_each_queued_task_says_why_it_waits_itself(self):
        self.roles("claude", "codex")
        demo = self.cfg["projects"]["demo"]
        self.cfg["projects"]["other"] = demo | {"worker": demo["worker"] | {"agent": "copilot"}}
        tasks.add(self.cfg, "demo", "dev", "On Claude", "Do it")
        tasks.add(self.cfg, "other", "dev", "On Copilot", "Do it")
        with patch.dict(web.STATUS, hold="session window at 96% used", missing=[]):
            said = {task["title"]: task["queue_reason"] for task in web.state_view(self.cfg)["tasks"]}
            self.assertEqual(said, {"On Claude": "Waiting for Claude usage: session window at 96% used.",
                                    "On Copilot": "Queued tasks take free slots in order, at a pass every 20 seconds."})
            self.cfg["max_parallel"] = 0
            said = [task["queue_reason"] for task in web.state_view(self.cfg)["tasks"]]
            self.assertEqual(said, ["Waiting for a free slot: 0 of 0 in use."] * 2)

    def test_a_queued_task_is_not_promised_the_next_pass_while_another_may_take_the_slot(self):
        self.cfg["max_parallel"] = 1
        tasks.add(self.cfg, "demo", "dev", "First", "Do it")
        tasks.add(self.cfg, "demo", "dev", "Second", "Do it")
        with patch.dict(web.STATUS, hold=None, missing=[]):
            view = web.state_view(self.cfg)
        self.assertEqual([task["queue_reason"] for task in view["tasks"]],
                         ["Queued tasks take free slots in order, at a pass every 20 seconds."] * 2)
        self.assertEqual(view["runner"]["queue_reason"], "Starts on the next pass, within 20 seconds.")

    def test_a_task_waits_held_while_the_only_copy_of_its_agent_cannot_be_given_a_prompt(self):
        self.roles("copilot", "")
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with patch("deck.system.refuses_prompt", return_value="it needs cmd.exe"), \
                patch("deck.tasks.start", side_effect=AssertionError("started")):
            runner = self.loop_pass(self.folder("copilot"))
            why = tools.unfit("copilot")
        self.assertEqual(runner["missing"], [])  # it is found: its row in Setup is doctor's
        task, = tasks.load_all()
        self.assertEqual((task["state"], task["held_from"], task["reason"]), ("held", "queued", why))
        self.assertIn("it needs cmd.exe", why)

    def test_the_loop_logs_once_where_it_looked_for_a_missing_agent(self):
        self.roles("claude", "")
        path = self.folder()
        with patch("deck.tools.SEARCHED", set()), contextlib.redirect_stderr(io.StringIO()) as log:
            self.loop_pass(path)
            self.loop_pass(path)
        self.assertEqual(log.getvalue().count(f"`claude` is not on the deck's PATH, which is {path}"), 1)

    def test_a_task_saved_with_the_folders_searched_is_shown_without_them(self):
        call = self.api()
        folders = os.pathsep.join(["/opt/one. Install it", "/opt/two"])
        old = f"`claude` is not on the deck's PATH, which is {folders}. Install it, or restart the deck with its folder on that PATH"
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        for kept in ({"state": "held", "held_from": "queued", "reason": old}, {"state": "reviewing", "review_hold": old},
                     {"state": "held", "reason": "Else", "history": [{"at": 1, "text": f"Fix checks did not start: {old}"}]}):
            tasks.save(tasks.get(1) | kept)
            shown = json.dumps([call("/api/state")[1]["tasks"], call("/api/task/1")[1], tasks.summary()])
            self.assertNotIn("/opt/", shown)
            self.assertIn("`claude` is not on the deck's PATH. Install it, or restart the deck", shown)

    def test_a_missing_claude_is_named_for_setup_with_its_install_command_and_is_no_hold(self):
        self.roles("claude", "")
        self.assertEqual(self.limits_pass("claude"), [])
        path = self.folder()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        runner = self.loop_pass(path)
        self.assertEqual(runner["missing"], [{"name": "claude", "label": "Claude Code", "install": system.INSTALL["claude"]}])
        self.assertEqual((runner["hold"], runner["queue_reason"], runner["limits"]["labels"]), (None, "", {}))
        task, = tasks.load_all()
        self.assertEqual((task["state"], task["reason"]), ("held", INSTALL_CLAUDE))
        self.assertNotIn(str(path), json.dumps(web.state_view(self.cfg)))

    def test_a_full_claude_window_is_a_hold_that_names_claude(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.roles("claude", "codex")
        full = "session window at 96% used; new work waits at 75%"
        with patch("deck.tools.outdated", lambda *_: ""), patch("deck.tools.signed_in", lambda *_, **__: True):
            runner = self.loop_pass(self.folder("claude", "codex"), lambda *_: tools._admission | {"at": 1, "hold": full})
        self.assertEqual((runner["hold"], runner["missing"]), (full, []))
        self.assertEqual(runner["queue_reason"], f"Waiting for Claude usage: {full}.")
        self.assertEqual(runner["limits"]["labels"], {"claude": "Claude", "codex": "Codex"})

    def test_a_pending_first_reading_shows_only_for_an_agent_in_use(self):
        with patch.dict(web.STATUS, hold="Quota not read yet", missing=[]):
            self.assertEqual(web.state_view(self.cfg)["runner"]["hold"], "Quota not read yet")
            self.roles("copilot", "codex")
            tools._codex["at"] = 0
            runner = web.state_view(self.cfg)["runner"]
        self.assertEqual((runner["hold"], runner["limits"]["hold"]), (None, {"claude": None, "codex": "Codex usage not read yet"}))

    def test_no_string_the_state_or_a_card_carries_holds_the_path(self):
        call = self.api()
        path = self.folder()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with contextlib.redirect_stderr(io.StringIO()) as log, patch.dict(os.environ, {"PATH": str(path)}), \
                patch("deck.tools.run", RUN):
            # The command goes between the look for it and its start: each place that keeps what the start said.
            reading = tools.admission(75, -1)
            with self.assertRaises(tools.Hold) as held:
                tools.run(["claude", "--bg"])
            task, = tasks.load_all()
            tasks.save(task | {"state": "held", "held_from": "queued", "reason": str(held.exception)})
            with patch.dict(web.STATUS, hold=reading["hold"], error=str(held.exception)):
                shown = json.dumps([call("/api/state")[1], call("/api/task/1")[1]])
        self.assertIn("`claude` is not on the deck's PATH", shown)
        self.assertNotIn(json.dumps(str(path))[1:-1], shown)
        self.assertEqual(log.getvalue().count(str(path)), 1)  # deck.log says it once, not on every reading


class AgentTest(ApiTest):
    def which(self, *missing):
        return on_path(*missing)

    def pass_(self, *missing, listing=()):
        """One pass of the loop with `missing` not on the deck's PATH, where Claude lists the sessions in
        `listing`. Without Claude, starting or stopping a session fails as it would, and its session list is
        never read."""
        class Done(Exception):
            pass
        errors = []

        sleep = loop_sleep(Done, lambda seconds: errors.append(web.STATUS["error"]))
        with contextlib.ExitStack() as stack:
            if "claude" in missing:
                for name in ("sessions", "launch", "stop"):
                    stack.enter_context(patch(f"deck.tools.{name}", absent("claude")))
            else:
                stack.enter_context(patch("deck.tools.sessions", lambda *_: list(listing)))
            stack.enter_context(patch("deck.tools.admission", lambda *_: tools._admission | {"at": 1, "hold": None}))
            stack.enter_context(patch.dict(web.STATUS))
            with self.which(*missing), patch("deck.web.time.sleep", sleep), self.assertRaises(Done):
                web.loop(self.cfg)
        self.assertEqual(errors, [""])
        return tasks.load_all()

    def test_a_queued_task_is_held_naming_the_missing_claude_and_runs_once_it_is_there(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.pass_("claude", "codex")
        self.assertEqual((task["state"], task["held_from"]), ("held", "queued"))
        self.assertEqual(task["reason"], INSTALL_CLAUDE)
        self.assertEqual(web.status(task), ("warn", f"Held: {task['reason']}"))
        self.assertEqual(self.fake.launched, [])
        tasks.retry(self.cfg, task)
        task, = self.pass_()
        self.assertEqual((task["state"], len(self.fake.launched)), ("working", 1))

    def test_retry_of_a_task_whose_session_cannot_be_stopped_without_claude_says_so_and_keeps_it_held(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")  # with its report, so Retry stops the session and collects it
        task.update(state="held", held_from="working", reason="It ran too long")
        tasks.save(task)
        empty = Path(self.temp.name) / "empty"
        empty.mkdir()
        with patch("deck.tools.run", RUN), patch("deck.tools.stop", STOP), patch("deck.tools.sessions", SESSIONS), \
                patch.dict(os.environ, {"PATH": str(empty)}), contextlib.redirect_stderr(io.StringIO()) as log:
            code, said = call("/api/task/1/retry", "POST")
        self.assertEqual(code, 409)
        self.assertIn("`claude` is not on the deck's PATH", said["error"])
        self.assertNotIn(str(empty), said["error"])
        self.assertIn(str(empty), log.getvalue())  # deck.log says where the deck looked
        task, = tasks.load_all()
        self.assertEqual((task["state"], task["reason"]), ("held", "It ran too long"))

    def test_an_agent_too_old_holds_the_task_or_the_review_that_needs_it_until_it_is_updated(self):
        self.fake.versions["claude"] = "2.0.1"
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.pass_()
        self.assertEqual((task["state"], task["held_from"], self.fake.launched), ("held", "queued", []))
        self.assertIn("`claude` is 2.0.1, older than", task["reason"])
        self.fake.versions["claude"] = tools.LEAST["claude"]
        tasks.retry(self.cfg, task)
        task, = self.pass_()
        self.assertEqual(task["state"], "working")
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        self.fake.versions["codex"] = "0.1.0"
        task, = self.tick("done")  # tests: Codex
        self.assertEqual((task["state"], task["held_from"], self.fake.reviews), ("held", "reviewing", []))
        self.assertIn("`codex` is 0.1.0, older than", task["reason"])

    def test_a_merge_that_waits_for_the_required_checks_says_so_on_the_card_and_the_page(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        for _ in ("testing", "reviewing", "ready"):
            self.tick("done")
        self.cfg["projects"]["demo"]["repo"] = "o/r"  # where its pull request opens
        self.assertEqual(call("/api/task/1/accept", "POST")[1]["state"], "pr_open")
        self.fake.checks_pending = True
        code, shown = call("/api/task/1/merge", "POST")
        self.assertEqual((code, shown["state"]), (200, "pr_open"))
        self.assertEqual(call("/api/task/1")[1]["status"], "Merges when the required checks pass; checks not read yet")
        task, = tasks.load_all()
        task["checks"] = "failing"
        self.assertEqual(web.status(task), ("warn", "Merges when the required checks pass; checks failing"))
        self.assertIn("fix", web.allowed(task))  # a fix pushed to the branch merges once its checks pass
        task["conflicts"] = True
        self.assertEqual(web.status(task), ("warn", "Pull request conflicts with its base"))

    def test_a_review_with_no_codex_is_held_naming_it_and_retry_runs_it(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        self.tick("done")  # tests: Codex
        task, = self.tick("done")  # Codex: ready
        self.assertEqual(task["state"], "ready")
        # A review that has not started yet, or whose start found no Codex, needs it; one done does not.
        task["state"] = "reviewing"
        tasks.save(task)
        task, = self.pass_("codex")
        self.assertEqual(task["state"], "ready")  # its result is read, with no Codex
        task["state"] = "reviewing"
        tasks.save(task)
        result = tasks.review_file(task)
        result.unlink()
        result.with_suffix(".error").write_text("[Errno 2] No such file or directory: 'codex'", encoding="utf-8")
        with self.which("codex"):
            self.assertEqual(web.agent_for(self.cfg, task), "codex")
            self.assertEqual(web.missing_agents(), {"codex": system.INSTALL["codex"]})
        task, = self.pass_("codex")
        self.assertEqual((task["state"], task["held_from"]), ("held", "reviewing"))
        self.assertEqual(task["reason"], f"`codex` is not on the deck's PATH. Install it with `{system.INSTALL['codex']}`, then Retry.")
        self.assertFalse(result.with_suffix(".error").exists())  # its hold says it; Retry never reads it again
        tasks.retry(self.cfg, task)
        task, = self.tick("done")
        self.assertEqual((task["state"], len(self.fake.reviews)), ("ready", 2))
        # Collecting a report runs the tests before Codex, so it waits for neither.
        self.assertIsNone(web.agent_for(self.cfg, {"state": "queued", "collect": True}))
        self.assertIsNone(web.agent_for(self.cfg, {"state": "working"}))

    def test_a_queued_task_is_held_naming_a_signed_out_claude_and_runs_once_it_signs_in(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.fake.signed_out = {"claude"}
        task, = self.pass_()
        self.assertEqual((task["state"], task["held_from"], task["reason"]), ("held", "queued", SIGN_IN_CLAUDE))
        self.assertEqual(self.fake.launched, [])
        self.pass_()  # held, it needs no agent, so nothing asks Claude again
        self.assertEqual(self.fake.asked_signin, ["claude"])
        self.fake.signed_out = set()
        tasks.retry(self.cfg, task)
        task, = self.pass_()
        self.assertEqual((task["state"], len(self.fake.launched)), ("working", 1))

    def test_a_review_by_a_signed_out_codex_is_held_naming_its_sign_in(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        self.tick("done")  # tests: Codex
        task, = self.tick("done")  # Codex: ready
        task["state"] = "reviewing"
        tasks.save(task)
        tasks.review_file(task).unlink()
        self.fake.signed_out = {"codex"}
        task, = self.pass_()
        self.assertEqual((task["state"], task["held_from"], task["reason"]),
                         ("held", "reviewing", "`codex` is not signed in. Sign in with `codex login`, then Retry."))
        self.assertEqual(len(self.fake.reviews), 1)
        self.fake.signed_out = set()
        tasks.retry(self.cfg, task)
        task, = self.tick("done")
        self.assertEqual((task["state"], len(self.fake.reviews)), ("ready", 2))

    def test_a_task_needs_the_agents_its_projects_roles_name(self):
        class Copilot(workers.Worker):
            name = "copilot"

        class Reviewer:
            name = "claude"

            def hold(self, cap):
                return None

        project = self.cfg["projects"]["demo"]
        project |= {"worker": project["worker"] | {"agent": "copilot"}, "reviewer": project["reviewer"] | {"agent": "claude"}}
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with patch.dict(workers.WORKERS, copilot=Copilot()), patch.dict(reviewers.REVIEWERS, claude=Reviewer()):
            queued, = tasks.load_all()
            self.assertEqual(web.agent_for(self.cfg, queued), "copilot")
            self.assertEqual(web.agent_for(self.cfg, queued | {"state": "reviewing", "round": 1}), "claude")
            task, = self.pass_("copilot", "codex")
        self.assertEqual((task["state"], task["held_from"], task["reason"]),
                         ("held", "queued", "`copilot` is not on the deck's PATH. Install it, then Retry."))
        self.assertEqual(self.fake.launched, [])

    def test_a_role_naming_an_agent_the_deck_cannot_run_yet_names_it_in_the_hold(self):
        # The shipped workers and reviewers: Claude works and Codex reviews in place of an agent they lack.
        project = self.cfg["projects"]["demo"]
        project |= {"worker": project["worker"] | {"agent": "gemini"}, "reviewer": project["reviewer"] | {"agent": "gemini"}}
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.pass_("claude")
        self.assertEqual((task["state"], task["reason"]), ("held", INSTALL_CLAUDE + " The deck runs `claude` as this "
                                                           "project's worker in place of `gemini`, which it cannot run yet."))
        self.assertEqual(self.fake.launched, [])
        tasks.retry(self.cfg, task)
        task, = self.tick()
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        self.fake.signed_out = {"codex"}
        task, = self.tick("done")  # tests: the review
        self.assertEqual((task["state"], task["reason"]), ("held", SIGN_IN_CODEX + " The deck runs `codex` as this "
                                                           "project's reviewer in place of `gemini`, which it cannot run yet."))

    def test_a_first_review_and_its_retry_wait_for_a_signed_out_reviewer(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        self.fake.signed_out = {"codex"}
        task, = self.tick("done")  # tests pass: the review would start here
        self.assertEqual((task["state"], task["held_from"], task["reason"]), ("held", "reviewing", SIGN_IN_CODEX))
        tasks.retry(self.cfg, task)  # still signed out
        task, = tasks.load_all()
        self.assertEqual((task["state"], task["held_from"], task["reason"]), ("held", "reviewing", SIGN_IN_CODEX))
        self.assertEqual(self.fake.reviews, [])
        self.fake.signed_out = set()
        tasks.retry(self.cfg, task)
        task, = self.tick("done")
        self.assertEqual((task["state"], len(self.fake.reviews)), ("ready", 1))

    def test_a_sign_out_since_the_last_read_holds_the_start_naming_the_sign_in(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.fake.signed_out_since = {"claude"}  # the pass's survey trusts an earlier sign-in; the start reads again
        task, = self.pass_()
        self.assertEqual((task["state"], task["held_from"], task["reason"]), ("held", "queued", SIGN_IN_CLAUDE))
        self.assertEqual(self.fake.launched, [])

    def test_a_task_whose_project_left_the_config_is_held_and_the_others_move_on(self):
        self.cfg["projects"]["old"] = self.cfg["projects"]["demo"]
        tasks.add(self.cfg, "old", "dev", "Old work", "Create b.txt")
        del self.cfg["projects"]["old"]
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        orphan, task = sorted(self.pass_(), key=lambda each: each["id"])
        self.assertEqual((orphan["state"], orphan["reason"]),
                         ("held", "Project old is no longer in config.toml; add it back to go on with this task"))
        self.assertEqual((task["state"], len(self.fake.launched)), ("working", 1))

    def test_a_failed_test_run_waits_for_claude_before_its_revision_round(self):
        call = self.api()
        self.fake.test_runs = [1]
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        task, = self.tick("done")  # the report: tests, which fail
        self.assertEqual((task["state"], task["round"]), ("testing", 1))
        # Held before the round moves on: the next one, which starts Claude, is not counted yet.
        for _ in range(2):
            task, = self.pass_("claude")
            self.assertEqual((task["state"], task["held_from"], task["round"], task["reason"]),
                             ("held", "testing", 1, INSTALL_CLAUDE))
            code, shown = call(f"/api/task/{task['id']}/retry", "POST", {})
            self.assertEqual((code, shown["state"]), (200, "testing"))
        task, = self.pass_()
        self.assertEqual((task["state"], task["round"], len(self.fake.launched)), ("working", 2, 2))
        self.assertIn("on your commits and it failed", self.fake.launched[-1]["prompt"])

    def test_a_failed_lint_run_waits_for_claude_before_its_lint_round(self):
        call = self.api()
        self.cfg["projects"]["demo"]["lint"] = "ruff check ."
        self.fake.lint_runs = [1]
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        with patch.object(system, "SANDBOX", True):
            task, = self.tick()
            self.edit(task, "one\n")
            task, = self.tick("done")
            self.assertEqual((task["state"], web.role_for(self.cfg, task)), ("linting", "worker"))
            self.assertIsNone(web.role_for(self.cfg | {"lint_rounds": 0}, task))
            with patch.object(tools, "running", return_value=True):
                self.assertIsNone(web.role_for(self.cfg, task))
            task, = self.pass_("claude")
            self.assertEqual((task["state"], task["held_from"], task["round"], task.get("lint_fixes", 0), task["reason"]),
                             ("held", "linting", 1, 0, INSTALL_CLAUDE))
            code, shown = call(f"/api/task/{task['id']}/retry", "POST", {})
            self.assertEqual((code, shown["state"]), (200, "linting"))
            task, = self.pass_()
        self.assertEqual((task["state"], task["round"], task["lint_fixes"], len(self.fake.launched)), ("working", 2, 1, 2))

    def test_a_review_that_asks_for_changes_waits_for_claude_before_its_revision_round(self):
        call = self.api()
        self.fake.verdicts = ["REVISE"]
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        self.tick("done")  # the report: tests
        task, = self.tick("done")  # tests: Codex, which asks for changes
        self.assertEqual((task["state"], task["round"]), ("reviewing", 1))
        for _ in range(2):
            task, = self.pass_("claude")
            self.assertEqual((task["state"], task["held_from"], task["round"], task["reason"]),
                             ("held", "reviewing", 1, INSTALL_CLAUDE))
            code, shown = call(f"/api/task/{task['id']}/retry", "POST", {})
            self.assertEqual((code, shown["state"]), (200, "reviewing"))
        # Retry reads the same findings again and starts Claude on them, rather than a new review.
        task, = self.pass_()
        self.assertEqual((task["state"], task["round"], len(self.fake.reviews), len(self.fake.launched)),
                         ("working", 2, 1, 2))
        self.assertIn("Codex reviewed your earlier work", self.fake.launched[-1]["prompt"])
        # A review at the last round hands the task over, and needs no Claude.
        self.assertIsNone(web.agent_for(self.cfg | {"review_rounds": 1}, task | {"state": "reviewing", "round": 1}))

    def test_a_working_session_is_left_alone_while_claude_is_missing(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        task["launched"] -= 600  # past the two minutes a new session has to show in Claude's list
        tasks.save(task)
        task, = self.pass_("claude")
        self.assertEqual((task["state"], task["session_id"], task.get("reason")), ("working", "id0", None))
        session = {"id": "id0", "sessionId": "uuid-0", "name": self.fake.launched[0]["name"], "kind": "background",
                   "state": "running"}
        task, = self.pass_(listing=[session])  # Claude is back, and the session still runs
        self.assertEqual((task["state"], task["session_uuid"], len(self.fake.launched)), ("working", "uuid-0", 1))
        task, = self.pass_()  # gone from its list: that is still held, as before
        self.assertEqual((task["state"], task["reason"]),
                         ("held", "The background session is missing from Claude's session list"))

    def test_a_session_log_without_claude_says_how_to_install_it(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task["session_id"] = "id0"
        tasks.save(task)
        with self.which("claude"), patch("deck.tools.logs", absent("claude")):
            self.assertEqual(call(f"/api/task/{task['id']}/log"),
                             (409, {"error": "`claude` is not on the deck's PATH, so the session log cannot be read. "
                                             f"Install it with `{system.INSTALL['claude']}`."}))

    def test_a_session_log_of_a_worker_that_needs_no_claude_is_read_without_it(self):
        call = self.api()
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task |= {"session_id": "id0", "worker": "copilot"}
        tasks.save(task)
        with self.which("claude"), patch("deck.tools.logs", absent("claude")), \
                patch.object(workers.WORKERS["copilot"], "logs", lambda session_id, pass_env=(): "Turn 1\n"):
            self.assertEqual(call(f"/api/task/{task['id']}/log"), (200, {"text": "Turn 1\n"}))


class RefusedActionTest(ApiTest):
    """The one line deck.log gets for a refused action: its route, the 409 and the reason, with nothing private in it."""

    def setUp(self):
        super().setUp()
        self.watch_requests()
        call = self.api()

        def done(*args, **kwargs):
            answer = call(*args, **kwargs)
            self.handled(1)  # a refusal's line is written after its answer
            return answer
        done.server = call.server
        self.call = done
        self.task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")

    def deny(self, project, *lines):
        (config.HOME / "deny").mkdir(parents=True, exist_ok=True)
        (config.HOME / "deny" / f"{project}.txt").write_text("".join(f"{line}\n" for line in lines), encoding="utf-8")

    def public(self, **task):
        """The project demo made public, and its task given what `task` holds."""
        self.cfg["projects"]["demo"] |= {"repo": "acme/widgets", "issues_repo": "acme/plans"}
        tasks.save(self.task | task)

    def refused(self, reason, path="/api/task/1/accept", action="deck.tasks.accept"):
        """What the log says after the status when `action` refuses with `reason`, which the client gets as it is."""
        self.logged.clear()
        problem = reason if isinstance(reason, Exception) else tools.Hold(reason)
        with patch(action, side_effect=problem):
            self.assertEqual(self.call(path, "POST", {"status_id": None}), (409, {"error": str(problem)}))
        line, = self.logged
        start = f'"POST {path}" 409 '
        self.assertTrue(line.startswith(start), line)
        return line.removeprefix(start)

    def test_a_refused_accept_logs_its_reason_once(self):
        reason = "Task 1 is queued; this needs ready"
        self.assertEqual(self.call("/api/task/1/accept?key=hunter2", "POST"), (409, {"error": reason}))
        self.assertEqual(self.logged, [f'"POST /api/task/1/accept" 409 {reason}'])

    def test_the_reason_is_one_line_cut_at_300_characters(self):
        self.assertEqual(self.refused("`git push` failed:\n  remote: no\r\n\tremote: rules\u2028end\n"),
                         "`git push` failed: remote: no remote: rules end")
        self.assertEqual(self.refused("one\n" + "x" * 400), "one " + "x" * 296)
        self.assertEqual(self.refused("y" * 300), "y" * 300)

    def test_a_slow_refusal_is_still_one_line(self):
        with patch("deck.web.SLOW", 0):
            self.assertRegex(self.refused("too slow"), r"^too slow \(took [0-9]+\.[0-9] s\)$")

    def test_a_refusal_whose_client_had_gone_is_still_one_line(self):
        with patch.object(web.Handler, "end_headers", side_effect=BrokenPipeError), \
                self.assertRaises(http.client.RemoteDisconnected):
            self.call("/api/task/1/accept", "POST")
        self.handled(1)
        line, = self.logged
        self.assertRegex(line, r'^"POST /api/task/1/accept" 409 Task 1 is queued; this needs ready '
                               r"\(took [0-9]+\.[0-9] s; the client had gone before the answer\)$")

    def test_every_refused_post_says_why_and_a_refused_read_or_unknown_call_stays_as_it_was(self):
        self.assertEqual(self.refused("No such card", "/api/board/move", "deck.board.move"), "No such card")
        taken = tasks.Taken(5, ["sam"])
        with patch("deck.board.move", side_effect=taken):
            self.logged.clear()
            self.assertEqual(self.call("/api/board/move", "POST", {"status_id": None}),
                             (409, {"error": str(taken), "assignees": ["sam"]}))
        self.assertEqual(self.call("/api/task/9/accept", "POST")[0], 409)
        tasks.save(self.task | {"state": "testing"})
        self.assertEqual(self.call("/api/shutdown", "POST")[1]["busy"][0]["id"], 1)  # an answer with a body of its own
        self.assertEqual(self.call("/api/task/9")[0], 409)
        self.assertEqual(self.call("/api/task/1/nothing", "POST")[0], 404)
        self.assertEqual(self.call("/api/task/1/accept", "POST", token=None)[0], 401)
        self.assertEqual(self.logged, [
            f'"POST /api/board/move" 409 {taken}', '"POST /api/task/9/accept" 409 No task 9',
            '"POST /api/shutdown" 409 Stopping the deck cuts short #1 running tests; the deck runs it again after it starts',
            '"GET /api/task/9" 409 -', '"POST /api/task/1/nothing" 404 -', '"POST /api/task/1/accept" 401 -'])

    def test_a_token_in_the_reason_is_not_logged_even_where_the_cut_falls_in_it(self):
        secret = "ghp_" + "a1B2" * 9
        self.assertEqual(self.refused(f"git said {secret} is bad"), "git said «redacted:github» is bad")
        self.assertNotIn("ghp_", self.refused("x" * 290 + " " + secret))
        with patch("deck.redact.KNOWN", lambda token: token == TOKEN):
            self.assertEqual(self.refused(f"sent {TOKEN}"), "sent «redacted:deck-token»")

    def test_a_deny_list_match_in_the_reason_is_logged_as_its_kind_and_file(self):
        self.deny("demo", "# names", "", "secret-(repo|plan)", "^internal/.*$", "two words")
        self.deny("other", "Falcon")  # a list of a project the settings no longer name still counts
        mark, other = "«redacted:deny-list demo.txt»", "«redacted:deny-list other.txt»"
        self.assertEqual(self.refused("could not read acme/secret-repo and secret-plan"), f"could not read acme/{mark} and {mark}")
        self.assertEqual(self.refused("conflicts in:\ninternal/a.py\nREADME.md"), f"conflicts in: {mark} README.md")
        self.assertEqual(self.refused("these two\n  words"), f"these {mark}")  # what joining the lines makes counts too
        self.assertNotIn("secret", self.refused("x" * 290 + " secret-repo"))
        self.assertEqual(self.refused("Falcon has no card", "/api/board/move", "deck.board.move"), f"{other} has no card")

    def test_a_match_that_overlaps_another_is_hidden_whole(self):
        for lines in (("acme", "acme/secret-repo"), ("acme/secret-repo", "acme"), ("acme/secret", "secret-repo")):
            self.deny("demo", *lines)
            self.assertEqual(self.refused("no acme/secret-repo here"), "no «redacted:deny-list demo.txt» here", lines)
        self.deny("demo", "acme", "acme corp plan")  # the longer one matches only once the lines are joined
        self.assertEqual(self.refused("no acme\n  corp plan here"), "no «redacted:deny-list demo.txt» here")
        self.deny("demo", "acme")
        self.deny("other", "acme/secret-repo")
        both = "«redacted:deny-list demo.txt»«redacted:deny-list other.txt»"
        self.assertEqual(self.refused("no acme/secret-repo here"), f"no {both} here")
        self.deny("demo", "acme/secret-repo")
        self.deny("other", "acme")
        self.assertEqual(self.refused("no acme/secret-repo here"), "no «redacted:deny-list demo.txt» here")

    def test_a_deny_list_match_that_overlaps_a_secret_is_hidden_whole(self):
        mark = "«redacted:deny-list demo.txt»"
        self.deny("demo", "acme/secret-repo password=hunter2")
        self.assertEqual(self.refused("no acme/secret-repo password=hunter2 here"), f"no {mark} here")
        self.deny("demo", "secret-repo password=hun")  # it ends inside the secret
        self.assertEqual(self.refused("no acme/secret-repo password=hunter2 here"),
                         f"no acme/{mark}«redacted:assignment» here")
        self.deny("demo", "ter2 at acme")  # it starts inside one
        self.assertEqual(self.refused("password=hunter2 at acme"), f"password=«redacted:assignment»{mark}")
        secret = "ghp_" + "a1B2" * 9
        self.deny("demo", f"secret-repo {secret}")
        self.assertEqual(self.refused(f"no secret-repo {secret}"), f"no {mark}")

    def test_a_pattern_that_cannot_be_compiled_does_not_stop_the_answer(self):
        for broken in ("a{99999999999}", "(" * 100_000 + ")" * 100_000):
            self.deny("demo", "secret-repo", broken)
            self.assertEqual(self.refused("no secret-repo"), "no «redacted:deny-list demo.txt»")

    def test_a_pattern_that_matches_no_text_of_its_own_hides_the_reason(self):
        self.deny("demo", "(?=.*secret-repo)")
        self.assertEqual(self.refused("to secret-repo\nfailed"), "«redacted:deny-list demo.txt»")

    def test_what_the_deck_adds_to_a_public_projects_list_is_hidden_too(self):
        self.public(issue=12, issue_title="Read every config file through the parser")
        mark = "«redacted:deny-list demo.txt»"
        self.assertEqual(self.refused("#12 of Acme/Plans, read every config file through the parser, is closed; see #123"),
                         f"{mark} of {mark}, {mark}, is closed; see #123")

    def test_a_deny_list_with_a_broken_line_still_hides_the_others_and_that_line_is_not_quoted(self):
        self.public()
        self.deny("demo", "secret-repo", "(?P<secret plan>x)")
        self.assertEqual(self.refused("no secret-repo"), "no «redacted:deny-list demo.txt»")
        with self.assertRaises(tools.Hold) as held:
            tasks.deny_patterns(self.cfg, self.task)
        self.assertIn("secret plan", str(held.exception))  # the client is told, as before
        path = config.HOME / "deny" / "demo.txt"
        self.assertEqual(self.refused(held.exception), f"Line 2 of the deny list {path} is not a regular expression"[:300])

    def test_a_reason_that_cannot_be_checked_is_left_out_and_no_path_is_logged(self):
        self.deny("demo", "")
        (config.HOME / "deny" / "demo.txt").write_bytes(b"secret-repo\n\xff\n")
        self.assertEqual(self.refused("no secret-repo"), "Reason left out. The deny lists could not be checked")

    def test_a_public_project_without_a_deny_list_logs_that_it_has_none(self):
        self.public()
        self.assertTrue(self.refused("Public project demo has no deny list; write one").startswith("Public project demo has no deny list"))


class SlowRequestTest(ApiTest):
    """The lines deck.log gets for a request that took long, and for one whose client had gone."""

    def setUp(self):
        super().setUp()
        self.watch_requests()

    def lines(self, count):
        """The lines logged, once there are `count`: each is written after its answer, which the client may read first."""
        deadline = time.time() + 5
        while len(self.logged) < count and time.time() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.logged), count, self.logged)
        return self.logged

    def test_a_slow_request_leaves_one_line_with_its_route_and_duration_alone(self):
        call = self.api()
        with patch("deck.web.SLOW", 0.05), patch("deck.web.state_view", lambda cfg: time.sleep(0.1) or {}):
            self.assertEqual(call("/api/state?key=hunter2", headers={"X-Note": "hunter3"})[0], 200)
            self.assertEqual(call("/api/state?key=hunter2")[0], 200)
            self.handled(2)
        for line in self.lines(2):
            self.assertRegex(line, r'^"GET /api/state" 200 took [0-9]+\.[0-9] s$')

    def test_a_quick_request_and_an_event_stream_leave_no_line(self):
        call = self.api()
        self.assertEqual(call("/api/state")[0], 200)
        self.handled(1)
        with patch("deck.web.SLOW", 0), patch("deck.events.PING", 0.05):
            connection = self.connect(call.server)
            connection.request("GET", "/api/events", headers={"Authorization": f"Bearer {TOKEN}"})
            connection.getresponse().close()
            self.handled(1)
        self.assertEqual(self.logged, [])

    def test_a_slow_line_holds_no_token_or_body(self):
        call = self.api()
        token = "k" * 43
        with patch("deck.web.SLOW", 0):
            self.assertEqual(call(f"/api/task/{token}?key=hunter3", "POST", {"note": "hunter2"})[0], 404)
            self.handled(1)
        refused, slow = self.lines(2)
        self.assertEqual(refused, '"POST /api/task/«redacted:deck-token»" 404 -')  # as every refusal
        self.assertRegex(slow, r'^"POST /api/task/«redacted:deck-token»" 404 took [0-9]+\.[0-9] s$')

    def test_a_client_that_closes_before_the_answer_leaves_one_line_and_no_traceback(self):
        self.sign_in()
        ours, theirs = socket.socketpair()
        # Windows makes the pair of TCP sockets: closed so, the other end hears it before it writes.
        ours.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("HH" if system.WINDOWS else "ii", 1, 0))

        def answer(cfg):
            ours.close()
            return {"tasks": ["x" * 100_000]}
        ours.sendall(f"GET /api/state?key=hunter2 HTTP/1.1\r\nHost: 127.0.0.1:{PORT}\r\n"
                     f"Authorization: Bearer {TOKEN}\r\n\r\n".encode())
        with theirs, patch("deck.web.state_view", answer):
            web.Handler(theirs, ("127.0.0.1", 50000), FakeServer(self.cfg))  # an error here is deck.log's traceback
        self.assertEqual(len(self.logged), 1, self.logged)
        self.assertRegex(self.logged[0], r'^"GET /api/state" 200 took [0-9]+\.[0-9] s; the client had gone before the answer$')

    def test_every_way_a_client_goes_leaves_that_line_and_a_stop_still_stops_the_deck(self):
        call = self.api()
        for gone in (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.logged.clear()
            call.server.stopped.clear()
            web.SHUTTING.clear()
            with patch.dict(web.DECK, managed=False), patch.object(web.Handler, "end_headers", side_effect=gone), \
                    self.assertRaises(http.client.RemoteDisconnected):
                call("/api/shutdown", "POST", {})
            self.assertTrue(call.server.stopped.wait(5), gone)
            self.assertRegex(self.lines(1)[0], r'^"POST /api/shutdown" 200 took [0-9]+\.[0-9] s; the client had gone before the answer$')

    def test_the_state_is_answered_while_a_task_call_or_the_loop_holds_the_lock(self):
        call = self.api()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        held, answered, late = threading.Event(), threading.Event(), []

        def merging():  # as a merge does while it waits for GitHub
            with tasks.LOCK:
                held.set()
                late.append(not answered.wait(5))
        merge = threading.Thread(target=merging, daemon=True)
        merge.start()
        self.assertTrue(held.wait(5))
        code, state = call("/api/state")
        answered.set()
        merge.join(5)
        self.assertEqual((code, [task["id"] for task in state["tasks"]], late), (200, [1], [False]))

    def test_a_state_read_during_a_reload_has_the_settings_of_before_or_of_after_it(self):
        between, read = threading.Event(), threading.Event()

        class Halting(dict):
            def __setitem__(self, key, value):  # the reload stops with one of the two settings written
                super().__setitem__(key, value)
                if key in ("max_parallel", "loop_seconds") and not between.is_set():
                    between.set()
                    read.wait(1)
        self.cfg = Halting(self.cfg)
        call = self.api()
        before = self.cfg["max_parallel"], self.cfg["loop_seconds"]
        after = before[0] + 1, before[1] + 1
        fresh = dict(self.cfg) | {"max_parallel": after[0], "loop_seconds": after[1]}
        with patch("deck.web.state_view", lambda cfg: {"settings": [cfg["max_parallel"], cfg["loop_seconds"]]}), \
                patch("deck.config.load", lambda: fresh):
            reloading = threading.Thread(target=web.reload, args=(self.cfg,), daemon=True)
            reloading.start()
            self.assertTrue(between.wait(5))
            code, state = call("/api/state")
            read.set()
            reloading.join(5)
        self.assertEqual(code, 200)
        self.assertIn(tuple(state["settings"]), (before, after))

    def reviewed_by(self, agent):
        """The settings as they are, with `agent` as the demo project's reviewer."""
        demo = self.cfg["projects"]["demo"]
        return dict(self.cfg) | {"projects": {"demo": demo | {"reviewer": demo["reviewer"] | {"agent": agent}}}}

    def test_a_state_read_during_a_reload_has_the_missing_agents_that_go_with_its_roles(self):
        call, folder = self.api(), Path(self.temp.name) / "on-path"
        folder.mkdir()
        fake_command(folder / "claude", "#!/bin/sh\nexit 0\n")  # Codex is not installed
        with_codex, without = self.reviewed_by("codex"), self.reviewed_by("")
        consistent = {"without Codex": ((), ("claude",)), "with Codex": (("codex",), ("claude",))}
        read, load_all = [], tasks.load_all

        def state():
            runner = call("/api/state")[1]["runner"]
            read.append((tuple(row["name"] for row in runner["missing"]), tuple(sorted(runner["limits"]["labels"]))))

        def reload(fresh):
            with patch("deck.config.load", lambda: fresh):
                web.reload(self.cfg)

        def reloading():  # the reload runs after the read has taken its settings
            if not read:
                read.append(None)
                reload(without)
                read.clear()
            return load_all()
        with patch.dict(os.environ, {"PATH": str(folder)}), patch.dict(web.STATUS, missing=[]):
            self.cfg.update(without)
            # The read comes while the reload is still looking for the agents of the roles it read.
            with patch("deck.tools.log_searched", lambda *args: state()):
                reload(with_codex)
            self.assertEqual(read, [consistent["without Codex"]])
            read.clear()
            with patch("deck.tasks.load_all", reloading):
                state()
            self.assertEqual(read, [consistent["with Codex"]])


class EventStreamTest(ApiTest):
    def stream(self, server, token=TOKEN):
        """GET /api/events, signed in with `token`, read as it arrives."""
        connection = self.connect(server)
        connection.sock.settimeout(10)
        connection.request("GET", "/api/events", headers={"Authorization": f"Bearer {token}"} if token else {})
        return connection.getresponse()

    def frame(self, response):
        """The next SSE frame: its lines up to the blank line that ends it, or [] at the end of the stream."""
        lines = []
        while True:
            line = response.readline()
            if not line:
                return lines
            if line == b"\n":
                if lines:
                    return lines
                continue
            lines.append(line.decode().rstrip("\n"))

    def event(self, response):
        """The next frame that is no ping: on a slow machine the stream may be quiet for PING seconds before the
        change the test makes. Ten seconds of pings alone answer the last ping."""
        deadline = time.time() + 10
        frame = self.frame(response)
        while frame == [": ping"] and time.time() < deadline:
            frame = self.frame(response)
        return frame

    def closed(self):
        """Whether every stream has ended within five seconds."""
        deadline = time.time() + 5
        while events.streams() and time.time() < deadline:
            time.sleep(0.02)
        return events.streams() == 0

    def test_event_stream_pushes_changes_pings_caps_and_ends_with_the_deck(self):
        call = self.api()
        server = call.server
        for token in (None, "wrong"):
            refused = self.stream(server, token)
            self.assertEqual(refused.status, 401)
            refused.read()
        with patch("deck.events.PING", 0.3), patch.dict(web.DECK, managed=False):
            first = self.stream(server)
            self.assertEqual((first.status, first.getheader("Content-Type"), first.getheader("Cache-Control"),
                              first.getheader("Content-Length")),
                             (200, "text/event-stream; charset=utf-8", "no-store", None))
            self.assertEqual(self.frame(first), [": connected"])
            # A saved task is an event, and the stream never waits on tasks.LOCK: it is held here throughout.
            with tasks.LOCK:
                tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
                self.assertEqual(self.event(first), ["event: tasks", 'data: {"rev": 1}'])
                self.assertEqual(self.frame(first), [": ping"])  # quiet for PING seconds
                events.bump("limits")
                events.bump("limits")
                frame = self.event(first)
                if frame == ["event: limits", 'data: {"rev": 1}']:  # the second bump may come as a frame of its own
                    frame = self.event(first)
                self.assertEqual(frame, ["event: limits", 'data: {"rev": 2}'])
            # Eight streams at most; the ninth is refused until one closes.
            more = [self.stream(server) for _ in range(events.MAX_STREAMS - 1)]
            for response in more:
                self.assertEqual((response.status, self.frame(response)), (200, [": connected"]))
            self.assertEqual(events.streams(), events.MAX_STREAMS)
            ninth = self.stream(server)
            self.assertEqual((ninth.status, json.loads(ninth.read())["error"]), (429, "At most 8 event streams may be open"))
            # Pause is an event too; then the deck stops, and every stream ends cleanly.
            self.assertEqual(call("/api/pause", "POST", {})[0], 200)
            self.assertEqual(self.event(first), ["event: status", 'data: {"rev": 1}'])
            code, stopping = call("/api/shutdown", "POST", {})
            self.assertEqual((code, stopping["stopping"]), (200, True))
            for response in [first, *more]:  # what each had not read yet, then the end
                frames = iter(lambda: self.frame(response), [])  # noqa: B023 -- read to the end in this same pass
                self.assertTrue(all(frame in ([": ping"], ["event: status", 'data: {"rev": 1}']) for frame in frames))
            self.assertTrue(server.stopped.wait(5))
            self.assertTrue(self.closed())
            refused = self.stream(server)  # a stopping deck opens no new stream
            self.assertEqual((refused.status, json.loads(refused.read())["error"]), (503, "The deck is stopping"))

    def test_a_change_made_while_a_stream_opens_is_announced_on_it(self):
        call, end_headers = self.api(), web.Handler.end_headers

        def change(handler):
            """The client has the headers, and a task is saved before the stream does anything more."""
            end_headers(handler)
            events.bump("tasks")
        with patch("deck.events.PING", 0.1), patch.object(web.Handler, "end_headers", change):
            stream = self.stream(call.server)
            self.assertEqual(self.frame(stream), [": connected"])
            self.assertEqual(self.frame(stream), ["event: tasks", 'data: {"rev": 1}'])
            stream.close()  # it ends here: the count of streams is the process's own, and the next test reads it
            self.assertTrue(self.closed())

    def test_a_stream_ends_when_its_client_goes(self):
        self.sign_in()
        with patch("deck.events.PING", 0.1):
            response = self.stream(FakeServer(self.cfg))
            self.assertEqual(self.frame(response), [": connected"])
            self.assertEqual(events.streams(), 1)
            response.close()  # the next ping meets a closed socket
            self.assertTrue(self.closed())


class ServeTest(ApiTest):
    def request(self, port, method, path):
        """The status of a signed-in call to the deck on `port`. http.client, unlike urllib, goes straight to
        127.0.0.1 and never through a proxy the environment or the Mac's network settings name."""
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            connection.request(method, path, body=b"{}" if method == "POST" else None,
                               headers={"Authorization": f"Bearer {TOKEN}"})
            return connection.getresponse().status
        finally:
            connection.close()

    def test_serve_refuses_to_start_without_git_and_needs_no_gh(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        with patch("deck.web.shutil.which", lambda name: None if name == "git" else f"/bin/{name}"), \
                self.assertRaises(tools.Hold) as refused:
            web.serve(self.cfg, 0)
        self.assertIn("The deck runs git, and cannot find git on its PATH", str(refused.exception))
        self.assertIn("`which git`", str(refused.exception))
        self.assertIn("finkydeck.path", str(refused.exception))
        self.assertFalse((config.HOME / "deck.pid").exists())
        self.assertEqual(web.NEEDED, ("git",))  # its GitHub calls go as the App's sign-in, so gh is never run
        self.assertEqual(sorted(web.AGENTS), ["claude", "codex"])  # what tasks need, held without; serve starts

    def test_a_deck_the_login_service_starts_without_git_says_to_install_the_service_again(self):
        # A restart loads the same plist, with the same PATH, and never reads finkydeck.path.
        config.HOME.mkdir(parents=True, exist_ok=True)
        home, python = Path(self.temp.name) / "deck home", "/opt/my python/bin/python3"
        home.mkdir()
        with patch("deck.web.shutil.which", lambda name: None), patch.dict(web.DECK, {"managed": True}), \
                patch.object(config, "HOME", home), patch.object(sys, "executable", python), \
                self.assertRaises(tools.Hold) as refused:
            web.serve(self.cfg, 0)
        said = str(refused.exception)
        self.assertIn("cannot find git on its PATH", said)
        self.assertNotIn("finkydeck.path", said)
        # A terminal's own python3 may find no deck, or another home: each command names the service's, and the one
        # that changes nothing comes before the service is unloaded.
        deck = f"FINKYDECK_HOME={shlex.quote(str(home))} {shlex.quote(python)} -m deck"
        self.assertEqual(re.findall("`(.*?)`", said)[-5:], [
            f"cd {shlex.quote(str(web.ROOT))}", f"{deck} doctor", "git on PATH", "launchctl bootout gui/$(id -u)/local.finkydeck",
            f"{deck} install"])

    def test_serve_logs_each_workflows_skill_claude_cannot_find_before_it_listens(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        gone = Path(self.temp.name).resolve() / "gone"
        self.skill(self.claude_skills, "build-it")
        demo = self.cfg["projects"]["demo"] | {"workflows": {"dev": "build-it", "spec": "to-spce"}}
        self.cfg["projects"] |= {"demo": demo, "pathless": demo | {"workflows": {"dev": "build-it"}, "skills_path": str(gone)},
                                 "plain": demo | {"workflows": {}, "skills_path": str(gone)},
                                 "copilot": demo | {"worker": {"agent": "copilot"}, "workflows": {"dev": "nowhere"}}}
        printed = io.StringIO()
        # The port cannot be had, so serve stops once it has read its settings, before it binds.
        with patch("deck.web.shutil.which", lambda name: f"/bin/{name}"), on_path(), \
                patch("deck.web.DeckServer", side_effect=OSError("Address already in use")), \
                contextlib.redirect_stderr(printed), self.assertRaises(OSError):
            web.serve(self.cfg, 0)
        self.assertEqual(printed.getvalue().splitlines(), [
            "Project demo: workflows.spec names the skill to-spce, which Claude cannot find; "
            "`python3 -m deck doctor` names the folders it looked in",
            f"Project pathless: skills_path: {gone} is not a folder"])

    def test_serve_logs_a_folder_of_skills_it_cannot_read_and_goes_on_to_listen(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.cfg["projects"]["demo"] |= {"workflows": {"dev": "build-it"}}
        unreadable = str(self.claude_skills / "build-it" / "SKILL.md")
        printed = io.StringIO()
        with patch("deck.web.shutil.which", lambda name: f"/bin/{name}"), on_path(), \
                patch("deck.tasks.has_skill", side_effect=PermissionError(13, "Permission denied", unreadable)), \
                patch("deck.web.DeckServer", side_effect=OSError("Address already in use")), \
                contextlib.redirect_stderr(printed), self.assertRaises(OSError) as ended:
            web.serve(self.cfg, 0)
        self.assertEqual(str(ended.exception), "Address already in use")  # it got as far as the port
        logged, = printed.getvalue().splitlines()
        self.assertTrue(logged.startswith("Project demo: "), logged)
        self.assertIn(unreadable, logged)
        self.assertIn("Permission denied", logged)

    @unittest.skipIf(NO_BIND, "this sandbox refuses to listen on a port of 127.0.0.1")
    def test_serve_starts_without_claude_or_codex_and_keeps_a_pid_file(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        pid = config.HOME / "deck.pid"
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self.sign_in()
        reaped, looked_up = [], []
        printed = io.StringIO()
        # It starts with neither Claude nor Codex on its PATH: the tasks that need one are held instead. It
        # looks up no host name: a slow lookup between bind and listen leaves the port bound but unanswered.
        with patch("deck.web.shutil.which", lambda name: None if name in ("claude", "codex") else f"/bin/{name}"), \
                patch("deck.system.program", lambda name: None), \
                patch("socket.getfqdn", lambda name="": looked_up.append(name) or name), \
                patch("deck.web.loop", lambda cfg: None), patch("deck.web.limits_loop", lambda cfg: None), \
                patch("deck.board.board_loop", lambda cfg, stop: None), patch("deck.keep.loop", lambda cfg, stop: None), \
                patch("deck.notify.loop", lambda cfg, stop, need: None), \
                patch("deck.tools.reap", lambda path: reaped.append(path) or [4242]), contextlib.redirect_stdout(printed):
            serving = threading.Thread(target=web.serve, args=(self.cfg, port), daemon=True)
            serving.start()
            # deck.pid is written once the port listens, so the test never connects to a port nobody listens
            # on: a Mac that drops those connections, rather than refusing them, leaves the client waiting.
            deadline = time.time() + 5
            while not pid.exists() and time.time() < deadline:
                time.sleep(0.02)
            self.assertTrue(pid.exists(), "serve did not listen on its port within 5 seconds")
            self.assertEqual(looked_up, [])
            # The deck answers once it serves, and it serves only after the pid file, the reaping and the
            # children file, so its first answer is the sign that all three are done.
            self.assertEqual(self.request(port, "GET", "/api/state"), 200)
            self.assertEqual((pid.read_text(encoding="utf-8"), private(pid)), (f"{os.getpid()}\n", True))
            # What the last deck left running is ended before this one starts work of its own.
            self.assertEqual((reaped, tools.CHILDREN_FILE), ([config.HOME / "children.json"], config.HOME / "children.json"))
            self.assertEqual(self.request(port, "POST", "/api/shutdown"), 200)
            serving.join(5)
        self.assertFalse(serving.is_alive())
        self.assertFalse(pid.exists())
        self.assertTrue(tools.STOPPING.is_set())  # and it ended the commands it was running
        self.assertFalse((config.HOME / "children.json").exists())
        self.assertIsNone(tools.CHILDREN_FILE)
        self.assertIn("Ended 1 command(s) the last deck left running: pid 4242", printed.getvalue())
        self.assertIn(f"FinkyDeck API at http://127.0.0.1:{port}/api/", printed.getvalue())
        self.assertNotIn(TOKEN, printed.getvalue())

    def test_a_stopping_deck_answers_a_new_issue_before_it_ends(self):
        self.widgets()
        self.sign_in()
        config.HOME.mkdir(parents=True, exist_ok=True)
        ended, placing, answered = threading.Event(), threading.Event(), {}

        class Paired(FakeServer):
            """serving()'s server, whose requests come over socket pairs, each in a daemon thread as a
            ThreadingHTTPServer's are, so this runs where no port may be bound."""

            def __init__(self, address, handler):
                super().__init__(None)

            def __enter__(self):
                return self

            def __exit__(self, *_):
                pass

            def serve_forever(self):
                self.stopped.wait(10)

        servers = []

        def server(address, handler):
            servers.append(Paired(address, handler))
            return servers[0]

        def status_write(github, variables):
            # The Status write, a command the deck ends as it stops; it gives the deck time to end first.
            placing.set()
            tools.STOPPING.wait(5)
            answered["after_the_deck_ended"] = ended.wait(0.5)
            raise tools.Stopping("The deck stopped this command")

        def serve():
            web.serving(self.cfg, PORT)
            ended.set()

        def create():
            connection = self.connect(servers[0])
            connection.request("POST", "/api/board/item", body=json.dumps(good).encode(),
                               headers={"Authorization": f"Bearer {TOKEN}"})
            response = connection.getresponse()
            answered["code"], answered["body"] = response.status, json.loads(response.read())

        good = {"owner": "acme", "number": 1, "repo": "acme/widgets", "title": "Find out", "body": "Why?", "kind": "research",
                "status": "s_ready"}
        with patch("deck.web.DeckServer", server), patch("deck.web.shutil.which", lambda name: f"/bin/{name}"), on_path(), \
                patch("deck.web.loop", lambda cfg: None), patch("deck.web.limits_loop", lambda cfg: None), \
                patch("deck.board.board_loop", lambda cfg, stop: None), patch("deck.keep.loop", lambda cfg, stop: None), \
                patch("deck.notify.loop", lambda cfg, stop, need: None), \
                patch("deck.tools.reap", lambda path: []), patch.dict(web.DECK, managed=False), \
                patch.object(FakeGitHub, "BoardMove", status_write), contextlib.redirect_stdout(io.StringIO()):
            serving = threading.Thread(target=serve, daemon=True)
            serving.start()
            deadline = time.time() + 5
            while not servers and time.time() < deadline:
                time.sleep(0.02)
            creating = threading.Thread(target=create, daemon=True)
            creating.start()
            self.assertTrue(placing.wait(10), "the new issue's Status was never written")
            stop = self.connect(servers[0])
            stop.request("POST", "/api/shutdown", body=b"{}", headers={"Authorization": f"Bearer {TOKEN}"})
            self.assertEqual(stop.getresponse().status, 200)
            serving.join(15)
            creating.join(15)
        self.assertFalse(serving.is_alive())
        # The deck ended only once it had answered: had it ended first, its process would have taken the
        # request's thread with it, and the client would make the issue again.
        self.assertFalse(answered["after_the_deck_ended"])
        self.assertEqual((answered["code"], answered["body"]["issue"]["number"], answered["body"]["issue"]["url"],
                          answered["body"]["row"]), (200, 1, "https://github.com/acme/widgets/issues/1", None))
        self.assertIn("deck stopped", answered["body"]["problems"][0])

    def test_a_pid_file_another_deck_wrote_is_left_alone(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        path = web.write_pid()
        path.write_text("1\n", encoding="utf-8")
        web.remove_pid(path)
        self.assertTrue(path.exists())
        path.unlink()
        (config.HOME / "elsewhere").write_text("", encoding="utf-8")
        (config.HOME / f"deck.pid.{os.getpid()}.tmp").symlink_to(config.HOME / "elsewhere")
        with self.assertRaises(OSError):  # the temporary file is never written through a link
            web.write_pid()
        self.assertEqual((config.HOME / "elsewhere").read_text(encoding="utf-8"), "")

    def test_a_deck_under_launchd_unloads_its_agent_to_stop(self):
        stopped, unloaded = [], []
        server = type("S", (), {"shutdown": lambda self: stopped.append(True)})()

        def stop_service(code):
            return lambda label: unloaded.append(label) or code
        with patch.dict(web.DECK, managed=True), patch("deck.system.stop_service", stop_service(True)):
            web.stop_deck(server)
        self.assertEqual((unloaded, stopped), (["local.finkydeck"], []))
        with patch.dict(web.DECK, managed=True), patch("deck.system.stop_service", stop_service(False)), \
                contextlib.redirect_stderr(io.StringIO()) as printed:
            web.stop_deck(server)  # it did not unload: stop anyway
        self.assertEqual(stopped, [True])
        self.assertIn("did not unload", printed.getvalue())
        with patch.dict(web.DECK, managed=False), patch("deck.system.stop_service", stop_service(True)):
            web.stop_deck(server)
        self.assertEqual((len(unloaded), stopped), (2, [True, True]))


class ServiceTest(unittest.TestCase):
    def test_on_windows_no_login_service_is_unloaded(self):
        # Windows has no launchd: nothing starts, and the stop says it unloaded nothing.
        with patch.object(sys, "platform", "win32"), \
                patch("deck.system.start_group", lambda *args, **options: self.fail("nothing starts")):
            self.assertFalse(system.stop_service("local.finkydeck"))

    @unittest.skipUnless(sys.platform == "darwin", "the login service is a launchd job")
    def test_the_login_service_is_named_by_launchd_and_unloaded_by_launchctl(self):
        with patch.dict(os.environ, {"XPC_SERVICE_NAME": "local.finkydeck"}):
            self.assertTrue(system.runs_as_service("local.finkydeck"))
            self.assertFalse(system.runs_as_service("local.other"))
        with patch.dict(os.environ):
            os.environ.pop("XPC_SERVICE_NAME", None)
            self.assertFalse(system.runs_as_service("local.finkydeck"))
        started = []

        def start_group(answer):
            def start(args, **options):
                started.append((args, options))
                if isinstance(answer, Exception):
                    raise answer
                return type("P", (), {"wait": lambda self, timeout=None: answer() if callable(answer) else answer})()
            return start
        with patch("deck.system.start_group", start_group(0)):
            self.assertTrue(system.stop_service("local.finkydeck"))
        args, options = started[0]
        self.assertEqual(args, ["launchctl", "bootout", f"gui/{os.getuid()}/local.finkydeck"])
        self.assertEqual(options, {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL})

        def slow():
            raise subprocess.TimeoutExpired("launchctl", 30)
        for answer in (5, OSError("no launchctl"), slow):
            with patch("deck.system.start_group", start_group(answer)):
                self.assertFalse(system.stop_service("local.finkydeck"), answer)


if __name__ == "__main__":
    unittest.main()
