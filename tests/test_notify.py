"""Notices to the owner's webhook: what a task that newly needs the owner sends, and how often, the daily digest, and
the address, which is kept with the deck's other secrets and never in config.toml. A local HTTP server answers on the
other end of a socket pair, since a sandbox may refuse to listen on a port, in place of the TLS connection."""

import contextlib
import datetime
import http.client
import io
import json
import queue
import re
import socket
import threading
import time
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler
from types import SimpleNamespace
from unittest.mock import patch

from support import ProjectTest, command_line

from deck import config, notify, system, tasks, tools, web

cli = command_line()

ADDRESS = "https://hooks.example.invalid/in/" + "made-up" * 3
ISSUE_TEXT = "Customers see last week's prices after midnight"
ENTRY = {"project", "task", "title", "state", "reason"}


def at(year, month, day, hour=0, minute=0):
    """A local time, in epoch seconds."""
    return time.mktime((year, month, day, hour, minute, 0, 0, 0, -1))


class Hook(BaseHTTPRequestHandler):
    """The webhook: keeps each body it gets, and answers with the next of `answers`, 204 once there are none."""

    def do_POST(self):
        self.server.got.append((self.path, self.headers["Content-Type"],
                                json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
        self.send_response(self.server.answers.pop(0) if self.server.answers else 204)
        if self.server.trickle:
            return self.trickle()
        self.send_header("Location", "https://elsewhere.example.invalid/")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def trickle(self):
        """Headers that keep coming, each well within a read's own timeout, until the other end gives up."""
        self.flush_headers()
        with contextlib.suppress(OSError):
            for number in range(100):
                self.wfile.write(f"X-{number}: more\r\n".encode())
                time.sleep(0.05)
            self.wfile.write(b"Content-Length: 0\r\n\r\n")

    def log_message(self, format, *args):
        pass


def answered(answer, timeout):
    """One end of a socket pair, for the deck; `answer` has the other, in a thread of its own."""
    ours, theirs = socket.socketpair()
    ours.settimeout(timeout)

    def run():
        with contextlib.suppress(OSError), theirs:
            answer(theirs)
    threading.Thread(target=run, daemon=True).start()
    return ours


def slow_tunnel(theirs):
    """A proxy that takes 3 seconds over its answer to CONNECT, each line well within a read's own timeout."""
    theirs.recv(65536)
    theirs.sendall(b"HTTP/1.1 200 Connection established\r\n")
    for number in range(60):
        theirs.sendall(f"X-{number}: more\r\n".encode())
        time.sleep(0.05)


class Paired(socket.socket):
    """An end of a socket pair where http.client takes a TCP socket, whose options it sets."""

    def setsockopt(self, *args):
        pass


class Wire(notify.Bounded):
    """Carries each HTTPS request to the local server."""

    def __init__(self, server):
        super().__init__()
        self.calls = []

        def dial(address, timeout, source_address=None):
            return answered(lambda theirs: Hook(theirs, ("127.0.0.1", 50000), server), timeout)

        class Line(http.client.HTTPConnection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                self._create_connection = dial

            def connect(self):
                plain = self._create_connection((self.host, self.port), self.timeout)
                self.sock = socket.socket(fileno=plain.detach())  # TLS takes a socket over in the same way
                self.sock.settimeout(self.timeout)
        self.connection = Line

    def https_open(self, req):
        self.calls.append((req.host, req.timeout))
        return super().https_open(req)


class NotifyTest(ProjectTest):
    def setUp(self):
        super().setUp()
        config.make_home()
        self.hook = SimpleNamespace(got=[], answers=[], trickle=False)
        self.wire = Wire(self.hook)
        for name, stand_in in (("Bounded", lambda: self.wire), ("RETRY_AFTER", 0)):
            patcher = patch.object(notify, name, stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch("urllib.request.getproxies", dict)  # a proxy of whoever runs the test would be the host called
        patcher.start()
        self.addCleanup(patcher.stop)
        self.stop, self.said = threading.Event(), io.StringIO()
        notify.keep(ADDRESS)

    def settings(self, **notices):
        self.cfg["notify"] = self.cfg["notify"] | notices

    def poll(self):
        """One look at the tasks, as the loop takes it. Returns the bodies it sent."""
        before = len(self.hook.got)
        with contextlib.redirect_stderr(self.said):
            notify.notices(self.cfg, self.stop, web.notice)
        return [body for _, _, body in self.hook.got[before:]]

    def digest(self, *when):
        before = len(self.hook.got)
        with contextlib.redirect_stderr(self.said):
            notify.digest(self.cfg, self.stop, web.notice, at(*when))
        return [body for _, _, body in self.hook.got[before:]]

    def add(self, title="Add a file", **fields):
        """A task saved as it stands with `fields`, its session and its checks never run."""
        task = tasks.add(self.cfg, "demo", "dev", title, ISSUE_TEXT)
        tasks.save(task | fields)
        return tasks.get(task["id"])


class NoticeTest(NotifyTest):
    def test_a_task_that_starts_to_wait_sends_one_notice_and_none_on_repeat_polls(self):
        self.poll()
        tasks.add(self.cfg, "demo", "dev", "Add a file", ISSUE_TEXT)
        self.tick()
        self.assertEqual(self.poll(), [])  # it works, and needs nobody
        self.tick("blocked", waitingFor="input needed")
        self.assertEqual(self.poll(), [{"event": "waiting", "project": "demo", "task": 1, "title": "Add a file",
                                        "state": "working", "reason": "Claude needs your answer"}])
        for _ in range(3):
            self.tick("blocked", waitingFor="input needed")
            self.assertEqual(self.poll(), [])
        self.assertEqual(self.hook.got[0][:2], ("/in/" + "made-up" * 3, "application/json"))
        self.assertEqual(self.wire.calls, [("hooks.example.invalid", notify.TIMEOUT)])

    def test_a_second_question_is_a_new_notice_even_when_no_poll_saw_the_task_at_work_between(self):
        self.poll()
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.tick()
        self.tick("blocked", waitingFor="input needed")
        self.assertEqual(len(self.poll()), 1)
        self.tick("running")
        self.tick("blocked", waitingFor="permission prompt")
        self.assertEqual([body["reason"] for body in self.poll()], ["Claude needs a permission approved"])

    def test_each_kind_of_need_says_why_in_the_deck_s_own_words(self):
        self.poll()
        for fields, event, reason in (
                ({"state": "held", "held_from": "testing", "reason": "x"}, "held", "Held while it ran the tests"),
                ({"state": "held", "held_from": "odd", "reason": "x"}, "held", "Held"),
                ({"state": "ready", "tests": {"passed": False, "round": 1}}, "ready", "Yours to judge: tests failed"),
                ({"state": "answered"}, "answered", "Claude replied"),
                ({"state": "pr_open", "pr": "https://github.com/acme/widgets/pull/1", "checks": "failing"}, "pr_open",
                 "Pull request open, checks failing")):
            with self.subTest(reason):
                task = self.add(**fields)
                self.assertEqual(self.poll(), [{"event": event, "project": "demo", "task": task["id"], "title": "Add a file",
                                                "state": fields["state"], "reason": reason}])
        for state in ("queued", "working", "reviewing", "merged", "rejected", "closed"):
            self.add(state=state)
        self.assertEqual(self.poll(), [])

    def test_the_events_are_the_ways_a_task_needs_you(self):
        self.assertEqual(sorted(config.NOTICES), sorted(("waiting", *web.NEEDS)))
        self.assertEqual(config.DEFAULTS["notify"], {"events": list(config.NOTICES)})

    def test_a_body_holds_no_issue_text_no_path_under_the_worktree_and_no_secret(self):
        self.poll()
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        secret = "ghp_" + "a1B2" * 9
        tree = self.repo / ".claude" / "worktrees" / "deck-1" / "prices.py"
        text = f"{ISSUE_TEXT}: {tree} {secret}"
        said = {key: text for key in tasks.SAID} | {"waiting": text, "issue": 7, "diff": text, "note": text,
                                                    "branch": "deck/1-prices", "review": {"verdict": "REVISE", "summary": text},
                                                    "merged_at": at(2026, 3, 1, 13),
                                                    "launched": at(2026, 3, 1, 13)}
        for state in tasks.LABELS:
            for waiting in ({}, {"waiting": ""}):
                self.add(f"Sort\n  prices {secret}", state=state, held_from="working", **(said | waiting))
        self.assertGreater(len(self.poll()), 10)
        self.assertEqual(len(self.digest(2026, 3, 1, 19)), 1)
        sent = json.dumps([body for _, _, body in self.hook.got])
        for private in (ISSUE_TEXT, "midnight", "worktrees", "prices.py", str(self.repo), secret, "deck/1-prices"):
            self.assertNotIn(private, sent)
        for _, _, body in self.hook.got:
            entries = [body] if body["event"] != "digest" else [row for key in notify.LISTS for row in body[key]]
            for entry in entries:
                self.assertEqual(entry.keys() - {"event"}, ENTRY)
                self.assertEqual(entry["title"], "Sort prices «redacted:github»")

    def test_a_title_is_cut_at_a_path_into_a_worktree_in_a_notice_and_in_a_digest(self):
        self.poll()
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        trees = self.repo / ".claude" / "worktrees"
        spaced = config.HOME.parent / "My Projects" / "shop"
        self.cfg["projects"]["other"] = self.cfg["projects"]["demo"] | {"path": str(spaced)}
        titles = [f"Fix {trees / 'deck-1' / 'prices.py'} today", f"Fix {trees / 'deck-1' / 'My Files' / 'prices.py'}",
                  f"Fix {spaced / '.claude' / 'worktrees' / 'deck-9' / 'prices.py'}", "Fix .claude/worktrees/deck-1/prices.py",
                  f"Fix ({trees / 'deck-2' / 'prices.py'})", f"Fix {'x' * 190} {trees / 'deck-1' / 'prices.py'}"]
        for title in titles:
            self.add(title, state="held")
        elsewhere = self.add("Fix it", state="held", worktree=str(config.HOME.parent / "own tree"))
        tasks.save(elsewhere | {"title": f"Fix {config.HOME.parent / 'own tree' / 'prices.py'}"})
        self.add("Ignore .claude/worktrees in the search", state="held")
        sent = self.poll()
        body, = self.digest(2026, 3, 1, 19)
        for entries in (sent, body["held"]):
            found = [entry["title"] for entry in entries]
            self.assertEqual(found[:5], ["Fix «path»"] * 4 + ["Fix «path»"])
            self.assertEqual(found[6:], ["Fix «path»", "Ignore .claude/worktrees in the search"])
        for private in ("prices", "deck-1", "deck-9", "Projects", "Files", "own tree", str(trees)):
            self.assertNotIn(private, json.dumps([sent, body], ensure_ascii=False))

    def test_a_path_into_a_worktree_is_cut_however_it_is_spelled(self):
        self.poll()
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        own = config.HOME.parent / "own tree"
        paths = [f"{self.repo}/.claude/./worktrees/deck-1/prices.py", f"{self.repo}/./.claude//worktrees/./deck-1/prices.py",
                 f"{self.repo}/.claude/./././worktrees/deck-2/prices.py", ".claude/./worktrees/./deck-1/prices.py",
                 f"{own.parent}/./own tree/prices.py"]
        for path in paths:
            self.add("Fix it", state="held", worktree=str(own))
            tasks.save(tasks.load_all()[-1] | {"title": f"See a//b/./c then {path}"})
        sent = self.poll()
        body, = self.digest(2026, 3, 1, 19)
        for entries in (sent, body["held"]):
            self.assertEqual([entry["title"] for entry in entries], ["See a//b/./c then «path»"] * len(paths))

    @unittest.skipIf(system.WINDOWS, "a backslash in a folder's name is a POSIX thing")
    def test_a_backslash_in_the_name_of_a_folder_above_a_worktree_hides_no_path(self):
        home = config.HOME.parent / "owner\\." / "deck"
        self.check_cut([(home, f"{home}/tasks/1/work/prices.py"), (home, f"{home}//tasks/./1/work/prices.py")])

    @unittest.skipIf(system.WINDOWS, "shell escapes with a backslash are a POSIX thing")
    def test_a_path_into_a_worktree_is_cut_as_a_shell_escapes_it(self):
        spelled = []
        for name in ("owner\\team", "owner\\\\team", "my (old) shop's & co"):
            home = config.HOME.parent / name / "deck"
            literal = f"{home}/tasks/1/work/prices.py"
            unquoted = re.sub(r"([^\w/.-])", r"\\\1", literal)
            double_quoted = literal.replace("\\", "\\\\")
            spelled += [(home, literal), (home, unquoted), (home, double_quoted)]
        self.check_cut(spelled)

    @unittest.skipIf(system.WINDOWS, "shell escapes with a backslash are a POSIX thing")
    def test_a_path_into_a_worktree_is_cut_with_a_backslash_before_any_mark_of_it(self):
        home = config.HOME.parent / "owner\\team" / "deck"
        literal = f"{home}/tasks/1/work/prices.py"
        doubled = literal.replace("\\", "\\\\")
        every = "".join(f"\\{mark}" for mark in literal)
        self.check_cut([(home, doubled.replace("/deck/", "\\/deck/")), (home, literal.replace("/tasks/", "/\\ta\\sks/")),
                        (home, every), (home, literal.replace("/work/", "\\/\\./work/"))])

    def test_a_title_that_names_a_worktree_of_no_project_of_the_deck_is_left_out_whole(self):
        self.poll()
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        known = f"{self.repo}/.claude/worktrees/deck-1/prices.py"
        titles = ["Fix /elsewhere/.claude/worktrees/deck-2/prices.py", "Fix (/elsewhere/./.claude//worktrees/deck-2/prices.py)",
                  "Fix /tmp/Private Folder/.claude/worktrees/deck-2/prices.py",
                  'Fix "/tmp/Private Folder/.claude/worktrees/deck-2/prices.py"',
                  r"Fix C:\Private Folder\.claude\worktrees\deck-2\prices.py",
                  f"Compare /elsewhere/.claude/worktrees/deck-2/prices.py with {known}"]
        if not system.WINDOWS:  # shell escapes with a backslash are a POSIX thing
            titles += [r"Fix /tmp/Private\ Folder/.c\laude\/w\orktrees/deck-2/prices.py",
                       "Fix /tmp/My\\ Own\\\tFolder/.claude/worktrees/deck-2/prices.py"]
        for title in [*titles, f"Compare {known} with /elsewhere/.claude/worktrees/deck-2/prices.py"]:
            self.add(title, state="held")
        sent = self.poll()
        body, = self.digest(2026, 3, 1, 19)
        for entries in (sent, body["held"]):
            self.assertEqual([entry["title"] for entry in entries], ["«path»"] * len(titles) + ["Compare «path»"])

    def check_cut(self, spelled):
        """A notice and the digest cut a title at its path, for each (deck home, path into a task's worktree there)."""
        self.poll()
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        for home, path in spelled:
            task = self.add("Fix it", state="held", worktree=str(home / "tasks" / "1" / "work"))
            tasks.save(task | {"title": f"Fix {path}"})
        sent = self.poll()
        body, = self.digest(2026, 3, 1, 19)
        for entries in (sent, body["held"]):
            self.assertEqual([entry["title"] for entry in entries], ["Fix «path»"] * len(spelled))

    def test_a_long_title_takes_no_time_to_search_for_a_path(self):
        task = self.add()
        for long in ("x" * 200_000, "/" * 100_000, "/." * 50_000, "x/" * 100_000):
            with self.subTest(long[:2]):
                began = time.monotonic()
                notify.entry(self.cfg, task | {"title": long}, web.notice)
                self.assertLess(time.monotonic() - began, 2)

    def test_only_the_events_the_setting_names_are_sent_and_a_later_change_announces_no_old_one(self):
        self.poll()
        self.settings(events=["held"])
        self.add(state="ready")
        self.add(state="held", held_from="working")
        self.assertEqual([body["event"] for body in self.poll()], ["held"])
        self.settings(events=["held", "ready"])
        self.assertEqual(self.poll(), [])

    def test_what_waited_before_the_first_look_or_with_no_address_is_never_announced(self):
        self.add(state="held")
        self.assertEqual(self.poll(), [])
        notify.drop()
        self.add(state="ready")
        self.assertEqual(self.poll(), [])
        notify.keep(ADDRESS)
        self.assertEqual(self.poll(), [])
        self.add(state="ready")
        self.assertEqual([body["task"] for body in self.poll()], [3])

    def test_a_task_held_again_after_a_retry_is_announced_again(self):
        self.poll()
        task = self.add(state="held", held_from="working", reason="x")
        self.assertEqual(len(self.poll()), 1)
        tasks.save(task | {"state": "queued"})
        self.assertEqual(self.poll(), [])
        tasks.save(task)
        self.assertEqual(len(self.poll()), 1)

    def test_a_hold_is_a_hold_while_the_question_its_session_asked_is_still_kept(self):
        self.poll()
        self.settings(events=["held"], digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        task = self.add(state="working", waiting="input needed", waiting_since=at(2026, 3, 1, 11))
        self.assertEqual(self.poll(), [])
        tasks.save(task | {"state": "held", "held_from": "working"})
        self.assertEqual([(body["event"], body["reason"]) for body in self.poll()], [("held", "Held while it worked")])
        body, = self.digest(2026, 3, 1, 19)
        self.assertEqual((len(body["held"]), body["waiting"]), (1, []))

    def test_a_retry_that_is_held_again_between_two_looks_is_announced(self):
        self.poll()
        task = self.add(state="held", held_from="working", reason="x")
        self.assertEqual(len(self.poll()), 1)
        tasks.retry(self.cfg, task)
        self.assertEqual(task["state"], "queued")
        tasks.save(task | {"state": "held", "held_from": "queued", "reason": "x"})
        self.assertEqual([body["reason"] for body in self.poll()], ["Held while it started"])
        tasks.save(tasks.get(task["id"]) | {"note": "x"})
        self.assertEqual(self.poll(), [])  # the same hold, saved again

    def test_a_retry_refused_at_once_is_a_new_hold(self):
        self.poll()
        task = self.add(state="held", held_from="reviewing", reason="x")
        self.assertEqual(len(self.poll()), 1)
        with patch.object(tasks, "begin_review", lambda _, held: held.update(state="held", held_from="reviewing")):
            tasks.retry(self.cfg, task)
        self.assertEqual(len(self.poll()), 1)

    def test_a_stopping_deck_leaves_what_it_did_not_send_for_its_next_start(self):
        self.poll()
        self.add(state="held")
        self.stop.set()
        self.assertEqual(self.poll(), [])
        self.stop.clear()
        self.assertEqual(len(self.poll()), 1)


class DeliveryTest(NotifyTest):
    def test_a_failed_notice_is_tried_once_more_and_never_again_and_changes_no_task(self):
        self.poll()
        self.hook.answers = [500, 204]
        self.add(state="ready")
        self.assertEqual(len(self.poll()), 2)
        self.assertEqual(self.said.getvalue(), "")
        self.hook.answers = [500, 503, 204]
        task = self.add(state="held")
        self.assertEqual(len(self.poll()), 2)
        self.assertEqual(self.poll(), [])
        self.assertEqual(tasks.get(task["id"]), task)
        self.assertEqual(self.said.getvalue(), "The notice for task #2 was not delivered: HTTP 503\n")

    def test_an_address_removed_or_replaced_before_the_retry_gets_no_second_try(self):
        self.poll()
        for change in (notify.drop, lambda: notify.keep("https://other.example.invalid/in")):
            notify.keep(ADDRESS)
            self.hook.answers = [500]
            self.add(state="ready")
            waited = SimpleNamespace(is_set=lambda: False, wait=lambda _, change=change: change())
            with patch.object(self, "stop", waited):
                self.assertEqual(len(self.poll()), 1)
        self.assertEqual({host for host, _ in self.wire.calls}, {"hooks.example.invalid"})
        self.assertEqual(self.said.getvalue().count("HTTP 500"), 2)

    def test_an_answer_that_trickles_in_past_the_timeout_is_given_up_on(self):
        self.poll()
        self.hook.trickle = True
        self.add(state="ready")
        began = time.monotonic()
        with patch.object(notify, "TIMEOUT", 0.3):
            self.poll()
        self.assertLess(time.monotonic() - began, 3)  # both tries; each answer would take 5 seconds
        self.assertIn("was not delivered: TimeoutError", self.said.getvalue())

    def test_a_proxy_that_is_slow_to_open_the_tunnel_is_given_up_on(self):
        self.poll()
        self.add(state="ready")

        def dial(address, timeout, source_address=None):
            tunnel = Paired(fileno=answered(slow_tunnel, timeout).detach())
            tunnel.settimeout(timeout)
            return tunnel
        began = time.monotonic()
        with patch.object(notify, "TIMEOUT", 0.3), patch.object(notify, "Bounded", Wire.__base__), \
                patch("urllib.request.getproxies", lambda: {"https": "http://proxy.example.invalid:3128"}), \
                patch("urllib.request.proxy_bypass", lambda _: False), \
                patch.object(socket, "create_connection", dial):
            self.poll()
        self.assertLess(time.monotonic() - began, 2.5)  # both tries; each tunnel would take 3 seconds
        self.assertIn("was not delivered: TimeoutError", self.said.getvalue())

    def test_a_name_or_an_address_that_is_slow_to_connect_is_given_up_on_and_sent_nothing(self):
        self.poll()
        reached = queue.Queue()  # the other end of each connection made after the deck had given up on it
        given_up = threading.Event()

        def resolve(*_, **__):
            given_up.wait(10)
            raise socket.gaierror("no such name")

        def dial(address, timeout, source_address=None):
            given_up.wait(10)  # as each address of a name that drops what is sent to it takes the whole of a timeout
            ours, theirs = socket.socketpair()
            reached.put(theirs)
            return ours
        for name, slow in (("getaddrinfo", resolve), ("create_connection", dial)):
            # A second, as a busy machine may take a while to start the thread that dials: past the time it dials nothing.
            with self.subTest(name), patch.object(notify, "TIMEOUT", 1), patch.object(notify, "Bounded", Wire.__base__), \
                    patch.object(socket, name, slow):
                given_up.clear()
                self.add(state="ready")
                began = time.monotonic()
                self.poll()
                took = time.monotonic() - began
                given_up.set()
                self.assertLess(took, 8)  # both tries; each would take 10 seconds
                self.assertIn("was not delivered: TimeoutError", self.said.getvalue())
                self.said.truncate(0)
        for _ in range(2):
            with reached.get(timeout=3) as theirs:
                theirs.settimeout(3)
                self.assertEqual(theirs.recv(1), b"")  # closed, with nothing of the notice on it

    def test_nothing_is_dialled_once_the_time_is_up(self):
        dialled = []
        with self.assertRaises(TimeoutError):
            notify.dialled(dialled.append, ("hooks.example.invalid",), time.monotonic() - 1)
        time.sleep(0.1)  # a dial would be in a thread of its own
        self.assertEqual(dialled, [])

    def test_nothing_is_dialled_by_a_thread_that_starts_after_the_time_is_up(self):
        clock, dialled = [0], []

        class Late:
            """A thread that first runs once the time is up, and is done before `start` returns."""

            def __init__(self, target, **_):
                self.target = target

            def start(self):
                clock[0] = 10
                self.target()

        def dial():
            dialled.append(True)
            return SimpleNamespace(close=lambda: None)
        with patch.object(notify, "time", SimpleNamespace(monotonic=lambda: clock[0])), \
                patch.object(notify, "threading", SimpleNamespace(Thread=Late)), self.assertRaises(TimeoutError):
            notify.dialled(dial, (), 5)
        self.assertEqual(dialled, [])

    def test_a_connection_made_after_the_time_is_up_is_closed_and_not_handed_on(self):
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        clock = [0]

        def dial():
            clock[0] = 10  # the time is up before the thread that waits for the dial goes on
            return ours
        with theirs, patch.object(notify, "time", SimpleNamespace(monotonic=lambda: clock[0])):
            with self.assertRaises(TimeoutError):
                notify.dialled(dial, (), 5)
            theirs.settimeout(3)
            self.assertEqual(theirs.recv(1), b"")

    def test_a_redirect_is_not_followed(self):
        self.poll()
        self.hook.answers = [302, 307]
        self.add(state="ready")
        self.poll()
        self.assertEqual({host for host, _ in self.wire.calls}, {"hooks.example.invalid"})
        self.assertIn("HTTP 307", self.said.getvalue())

    def test_what_is_logged_of_a_failure_never_holds_the_address(self):
        self.poll()
        for error, said in ((OSError(f"no route to {ADDRESS}"), "OSError"), (TimeoutError("timed out"), "TimeoutError"),
                            (http.client.InvalidURL(ADDRESS), "InvalidURL"), (ValueError(ADDRESS), "ValueError")):
            with self.subTest(said), patch.object(self.wire, "https_open", side_effect=error):
                self.add(state="ready")
                self.poll()
                self.assertIn(said, self.said.getvalue())
        self.assertNotIn("made-up", self.said.getvalue())

    def test_an_address_that_is_not_https_is_sent_nothing_however_it_got_there(self):
        self.poll()
        self.keychain[notify.item()] = ADDRESS.replace("https:", "http:")
        self.add(state="ready")
        self.assertEqual((self.poll(), self.wire.calls), ([], []))
        self.assertIn("https://", self.said.getvalue())
        self.assertNotIn("made-up", self.said.getvalue())

    def test_a_store_that_cannot_be_read_loses_the_notice_and_says_so(self):
        self.poll()
        self.add(state="ready")
        with patch("deck.system.keychain_read", side_effect=OSError("The store is locked")):
            self.assertEqual(self.poll(), [])
        self.assertIn("The notice for task #1 was not delivered: The store is locked", self.said.getvalue())
        self.assertEqual(self.poll(), [])

    def test_the_loop_goes_on_after_a_pass_that_fails_and_says_it_once(self):
        passes = []

        def fails(*_):
            passes.append(1)
            if len(passes) == 3:
                self.stop.set()
            raise ValueError("a task's file is not JSON")
        with patch.object(notify, "notices", fails), patch.object(notify, "EVERY", 0), contextlib.redirect_stderr(self.said):
            notify.loop(self.cfg, self.stop, web.notice)
        self.assertEqual((len(passes), self.said.getvalue()), (3, "Notices: ValueError: a task's file is not JSON\n"))

    def test_the_loop_reads_the_tasks_again_only_once_one_was_saved(self):
        looked, steps = [], iter([lambda: None, lambda: self.add(state="held"), self.stop.set])
        with patch.object(notify, "notices", lambda *_: looked.append(1)), patch.object(notify, "EVERY", 0), \
                patch.object(notify, "digest", lambda *_: next(steps)()):
            notify.loop(self.cfg, self.stop, web.notice)
        self.assertEqual(len(looked), 2)


class DigestTest(NotifyTest):
    def test_a_digest_goes_once_a_day_with_what_started_merged_waits_and_is_held(self):
        self.settings(digest_at="18:00")
        self.assertEqual(self.digest(2026, 3, 1, 12), [])  # the first look starts the day it covers
        self.assertEqual(self.digest(2026, 3, 1, 17, 59), [])
        ran = at(2026, 3, 1, 13)
        self.add("Ran before", state="merged", launched=at(2026, 3, 1, 9), merged_at=at(2026, 3, 1, 11))
        self.add("Merged", state="merged", launched=at(2026, 3, 1, 9), merged_at=ran)
        self.add("Ran", state="working", launched=at(2026, 3, 1, 17), attempts=[{"role": "worker", "at": ran}])
        self.add("Second round", state="working", launched=ran, attempts=[{"role": "worker", "at": at(2026, 3, 1, 9)}])
        self.add("Held", state="held", held_from="reviewing", launched=at(2026, 2, 1))
        self.add("Asks", state="working", waiting="input", launched=at(2026, 2, 1))
        self.add("Ready", state="ready", launched=at(2026, 2, 1))
        self.add("Queued")
        body, = self.digest(2026, 3, 1, 18, 1)
        self.assertEqual({key: [row["title"] for row in body[key]] for key in notify.LISTS},
                         {"started": ["Ran"], "held": ["Held"], "waiting": ["Asks", "Ready"], "merged": ["Merged"]})
        self.assertEqual(body["held"], [{"project": "demo", "task": 5, "title": "Held", "state": "held",
                                         "reason": "Held while it was reviewed"}])
        self.assertEqual((body["event"], [self.stamp(body[key]) for key in ("since", "until")]),
                         ("digest", [at(2026, 3, 1, 12), at(2026, 3, 1, 18, 1)]))
        self.assertEqual(body.keys(), {"event", "since", "until", *notify.LISTS})
        self.assertEqual(self.digest(2026, 3, 1, 23), [])
        self.assertEqual(self.digest(2026, 3, 2, 17), [])
        body, = self.digest(2026, 3, 2, 18)
        self.assertEqual((body["started"], body["merged"], self.stamp(body["since"])), ([], [], at(2026, 3, 1, 18, 1)))

    @staticmethod
    def stamp(text):
        return datetime.datetime.fromisoformat(text).timestamp()

    def test_a_time_moved_later_after_the_day_s_digest_sends_no_second_one_that_day(self):
        self.settings(digest_at="09:00")
        self.digest(2026, 3, 1, 8)
        self.assertEqual(len(self.digest(2026, 3, 1, 9)), 1)
        self.settings(digest_at="18:00")
        self.assertEqual(self.digest(2026, 3, 1, 12), [])
        self.assertEqual(self.digest(2026, 3, 1, 18), [])
        self.settings(digest_at="")
        self.digest(2026, 3, 1, 19)
        self.settings(digest_at="20:00")
        self.digest(2026, 3, 1, 19, 30)
        self.assertEqual(self.digest(2026, 3, 1, 20), [])
        self.assertEqual(len(self.digest(2026, 3, 2, 20)), 1)

    def test_a_time_moved_later_keeps_what_the_next_digest_covers(self):
        self.settings(digest_at="09:00")
        self.digest(2026, 3, 1, 8)
        self.digest(2026, 3, 1, 9)
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 18)
        body, = self.digest(2026, 3, 2, 18)
        self.assertEqual(self.stamp(body["since"]), at(2026, 3, 1, 9))

    def test_a_digest_missed_while_the_deck_was_off_goes_once_at_its_next_start(self):
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        self.assertEqual(len(self.digest(2026, 3, 4, 9)), 1)
        self.assertEqual(self.digest(2026, 3, 4, 10), [])

    def test_a_time_still_to_come_today_was_last_due_yesterday_over_a_month_and_a_year_too(self):
        for now, wanted in ((at(2026, 3, 1, 17), at(2026, 2, 28, 18)), (at(2026, 1, 1, 17), at(2025, 12, 31, 18)),
                            (at(2026, 1, 1, 18), at(2026, 1, 1, 18))):
            self.assertEqual(notify.due("18:00", now), wanted)

    def test_no_time_sends_none_and_one_set_later_starts_from_then(self):
        self.assertEqual(self.digest(2026, 3, 1, 19), [])
        self.settings(digest_at="18:00")
        self.assertEqual(self.digest(2026, 3, 1, 19), [])
        self.assertEqual(len(self.digest(2026, 3, 2, 19)), 1)
        self.settings(digest_at="")
        self.assertEqual(self.digest(2026, 3, 3, 19), [])
        self.settings(digest_at="18:00")
        self.assertEqual(self.digest(2026, 3, 4, 19), [])

    def test_a_digest_that_fails_is_not_sent_again(self):
        self.settings(digest_at="18:00")
        self.digest(2026, 3, 1, 12)
        self.hook.answers = [500, 500]
        self.assertEqual(len(self.digest(2026, 3, 1, 18)), 2)
        self.assertEqual(self.digest(2026, 3, 1, 18, 1), [])
        self.assertEqual(self.said.getvalue(), "The daily digest was not delivered: HTTP 500\n")

    def test_a_merge_keeps_when_it_was_for_the_digest(self):
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        tasks.finish(self.cfg, task, "rejected")
        self.assertNotIn("merged_at", task)
        task["branch"] = "deck/1"
        tasks.finish(self.cfg, task, "merged")
        self.assertAlmostEqual(task["merged_at"], time.time(), delta=60)


class AddressTest(NotifyTest):
    def deck(self, *args, sent=""):
        said = io.StringIO()
        with patch("sys.argv", ["deck", *args]), patch("sys.stdin", io.StringIO(sent)), contextlib.redirect_stdout(said):
            cli.main()
        return said.getvalue()

    def test_notify_url_keeps_the_address_from_standard_input_under_a_service_of_its_own(self):
        self.keychain.clear()
        said = self.deck("notify-url", sent=f"{ADDRESS}\n")
        (service, _), = self.keychain
        self.assertEqual((service, list(self.keychain.values())), ("finkydeck.notify", [ADDRESS]))
        self.assertIn("hooks.example.invalid", said)
        self.assertNotIn("made-up", said)
        for path in config.HOME.rglob("*"):
            self.assertFalse(path.is_file() and "made-up" in path.read_text(encoding="utf-8"), path)
        self.assertIn("No notice", self.deck("notify-url", "--remove"))
        self.assertEqual(self.keychain, {})

    def test_each_deck_home_has_an_address_of_its_own(self):
        here = notify.item()
        with patch("deck.config.HOME", config.HOME.parent / "other"):
            self.assertNotEqual(notify.item(), here)

    def test_an_address_that_is_not_plain_https_is_refused_and_not_repeated(self):
        self.keychain.clear()
        for address in ("", "http://hooks.example.invalid/made-up", "hooks.example.invalid/made-up", "https:///made-up",
                        "https://me:made-up@hooks.example.invalid/", "https://hooks.example.invalid/#made-up",
                        "https://hooks.example.invalid/made up", "https://hooks.example.invalid:port/made-up",
                        f"{ADDRESS}\n{ADDRESS}", "file:///made-up"):
            with self.subTest(address), self.assertRaises(tools.Hold) as caught:
                self.deck("notify-url", sent=address)
            self.assertNotIn("made", str(caught.exception))
        self.assertEqual(self.keychain, {})

    def test_an_address_in_config_toml_is_refused_naming_the_command_and_not_the_address(self):
        for text in (f'[notify]\nurl = "{ADDRESS}"\n', f'notify.address = "{ADDRESS}"\n', f'notify_url = "{ADDRESS}"\n',
                     f'[notify]\nevents = ["{ADDRESS}"]\n', f'[notify]\ndigest_at = "{ADDRESS}"\n'):
            with self.subTest(text.split("=")[0]):
                with self.assertRaises(ValueError) as caught:
                    config.load(tomllib.loads(text))
                self.assertIn(system.deck_line("notify-url"), str(caught.exception))
                self.assertNotIn("made-up", str(caught.exception))
        for key, value in (("notify.url", ADDRESS), ("notify.events", [ADDRESS])):
            with self.assertRaises(ValueError) as caught:
                config.set_value("deck", key, value)
            self.assertNotIn("made-up", str(caught.exception))
        self.assertFalse((config.HOME / "config.toml").exists())

    def test_the_settings_take_the_named_events_and_a_time_of_day(self):
        loaded = config.load({"notify": {"events": ["held"], "digest_at": "07:30"}})["notify"]
        self.assertEqual(loaded, {"events": ["held"], "digest_at": "07:30"})
        for bad, said in (({"events": ["done"]}, "waiting, held, ready, answered or pr_open"), ({"digest_at": "24:00"}, '"HH:MM"'),
                          ({"digest_at": "7:30"}, '"HH:MM"')):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, said):
                config.load({"notify": bad})


if __name__ == "__main__":
    unittest.main()
