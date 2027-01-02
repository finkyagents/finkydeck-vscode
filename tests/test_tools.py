"""The command-line wrappers: commands and their process groups, Claude sessions and transcripts, Codex
reviews, the test sandbox, GitHub tickets, and the Claude and Codex usage windows. Nothing reaches Claude,
Codex or GitHub: their command lines are faked, and the test sandbox runs for real where macOS allows it."""

import contextlib
import ctypes
import io
import itertools
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from support import REDACT_CASES, ROOT, WINDOWS, DeckTest, fake_command, inline_threads, private
from windows_gaps import skip_gaps

from deck import config, github, system, tools

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

# macOS will not start a sandbox inside another; that is the case when the deck runs this suite. Windows has no
# sandbox-exec at all.
NESTED = not shutil.which("sandbox-exec") or subprocess.run(["sandbox-exec", "-p", "(version 1)(allow default)", "true"],
                                                            capture_output=True).returncode != 0


def ps_runs():
    """Whether ps runs here. It is setuid root, and macOS's sandbox runs no setuid program, so inside the
    deck's own test sandbox the start times reap reads are missing and it finds nothing to end."""
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(os.getpid())], capture_output=True).returncode == 0
    except OSError:
        return False


NO_PS = not ps_runs()
LATIN1 = "en_US.ISO8859-1"  # a locale whose text is not UTF-8, so a decode that follows the locale shows
# Python on Windows reads no LC_ALL: its text follows the console's code page.
NO_LATIN1 = sys.platform == "win32" or not shutil.which("locale") or subprocess.run(["locale"], env={**os.environ, "LC_ALL": LATIN1},
                                                          capture_output=True, text=True).stderr.strip() != ""


def subpath(path):
    """A sandbox profile's rule for the folder `path`, a string in which a backslash, as Windows' paths have, is
    escaped."""
    return '(subpath "' + str(path).replace("\\", "\\\\") + '")'


def finished(result, tries=200):
    """Wait for the review or test run that writes `result`, and return what it wrote."""
    for _ in range(tries):
        if not tools.running(result):
            break
        time.sleep(.05)
    return json.loads(result.read_text(encoding="utf-8"))


class ToolsTest(DeckTest):
    def setUp(self):
        super().setUp()
        self.repo = Path(self.temp.name).resolve() / "repo"
        self.repo.mkdir()
        environment = patch.dict(os.environ)  # Claude's and Copilot's folders are in ~ unless a test moves them
        environment.start()
        self.addCleanup(environment.stop)
        for moved in ("CLAUDE_CONFIG_DIR", "COPILOT_HOME"):
            os.environ.pop(moved, None)
        self.addCleanup(tools.STOPPING.clear)
        # The usage readings are the process's own; each test starts from none.
        for kept in (tools._admission, tools._codex):
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        tools._codex["at"] = 1  # a first Codex read was tried and found nothing, so reviews may start

    def fake_home(self):
        return Path(self.temp.name) / "fake-home"

    def transcript(self, uuid, *rows):
        """Write a session's transcript under a fake home; returns that home, for Path.home."""
        projects = self.fake_home() / ".claude" / "projects" / "-x"
        projects.mkdir(parents=True, exist_ok=True)
        (projects / f"{uuid}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        return self.fake_home()

    @staticmethod
    def said(at, *content):
        return {"type": "assistant", "isSidechain": False, "timestamp": at, "message": {"content": list(content)}}

    @staticmethod
    def typed(at, text):
        return {"type": "user", "isSidechain": False, "origin": {"kind": "human"}, "timestamp": at,
                "message": {"role": "user", "content": text}}


class MissingCommandTest(ToolsTest):
    def test_a_command_that_is_not_on_the_path_is_a_hold_naming_it_and_the_log_names_the_folders_searched(self):
        folders = os.pathsep.join([str(self.repo / "one"), str(self.repo / "two")])
        for env in (None, {"PATH": folders}):  # the deck's own PATH, and one a command is given
            with self.subTest(env=env), patch.dict(os.environ, {"PATH": folders if env is None else str(self.repo)}), \
                    patch("deck.tools.SEARCHED", set()), contextlib.redirect_stderr(io.StringIO()) as log, \
                    self.assertRaises(tools.Hold) as held:
                tools.run(["no-such-agent", "stop", "id0"], env=env)
            self.assertIn("`no-such-agent` is not on the deck's PATH", str(held.exception))
            self.assertNotIn(folders, str(held.exception))
            self.assertIn(folders, log.getvalue())

    @unittest.skipIf(WINDOWS, "a first line starts no program on Windows")
    def test_a_command_whose_interpreter_is_gone_is_not_said_to_be_off_the_path(self):
        fake_command(self.repo / "agent", "#!/no/such/node\n")
        with patch.dict(os.environ, {"PATH": str(self.repo)}), self.assertRaises(tools.Hold) as held:
            tools.run(["agent", "stop"])
        self.assertIn("`agent` cannot start", str(held.exception))
        self.assertNotIn("is not on the deck's PATH", str(held.exception))

    @unittest.skipIf(WINDOWS, "Windows looks for a command from the deck's own folder")
    def test_a_relative_folder_on_the_path_is_searched_from_the_folder_the_command_runs_in(self):
        deck, project = self.repo / "deck", self.repo / "project"
        for folder in (deck / "bin", project):
            folder.mkdir(parents=True)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(deck)
        off, broken = "`agent` is not on the deck's PATH", "`agent` cannot start"
        for path, where, said in (("bin", deck / "bin", off), ("/none:", deck, off), ("", deck, off),
                                  ("bin", project / "bin", broken), ("/none:", project, broken), ("", project, broken)):
            with self.subTest(path=path, where=where.name, said=said), patch.dict(os.environ, {"PATH": path}):
                where.mkdir(exist_ok=True)
                fake_command(where / "agent", "#!/no/such/node\n")
                with self.assertRaises(tools.Hold) as held:
                    tools.run(["agent", "stop"], cwd=project)
                (where / "agent").unlink()
                self.assertIn(said, str(held.exception))

    @unittest.skipIf(WINDOWS, "a folder's name holds no colon on Windows")
    def test_a_colon_in_the_folder_a_command_runs_in_does_not_hide_a_relative_folder_on_the_path(self):
        project = self.repo / "project:copy"
        (project / "bin").mkdir(parents=True)
        fake_command(project / "bin" / "agent", "#!/no/such/node\n")
        with patch.dict(os.environ, {"PATH": "bin"}), self.assertRaises(tools.Hold) as held:
            tools.run(["agent", "stop"], cwd=project)
        self.assertIn("`agent` cannot start", str(held.exception))

    def test_a_folder_that_is_gone_is_not_a_missing_command(self):
        with self.assertRaises(OSError):
            tools.run([sys.executable, "-c", ""], cwd=self.repo / "gone")


class SessionTest(ToolsTest):
    def test_launch_names_a_model_and_effort_only_when_given_them(self):
        seen = []
        with patch("deck.tools.run", lambda args, cwd=None, **kw: seen.append(args) or "backgrounded · ab12 · deck-1\n"), \
                patch("deck.tools.check_supervisor"):
            self.assertEqual(tools.launch(self.repo, "deck-1", "Do it", "auto"), "ab12")
            tools.launch(self.repo, "deck-1", "Do it", "auto", "fable", "high")
            tools.launch(self.repo, "deck-1", "Do it", "auto", "", "", ["/m", "/n"], "/h/s.json")
        self.assertEqual(seen, [["claude", "--bg", "--name", "deck-1", "--permission-mode", "auto", "Do it"],
                                ["claude", "--bg", "--name", "deck-1", "--permission-mode", "auto",
                                 "--model", "fable", "--effort", "high", "Do it"],
                                # --add-dir takes several values: each comes before --name, never next to the prompt.
                                ["claude", "--bg", "--add-dir", "/m", "--add-dir", "/n", "--settings", "/h/s.json",
                                 "--name", "deck-1", "--permission-mode", "auto", "Do it"]])
        found = config.problems_of({"projects": {"p": {"path": "~/p", "models": {"dev": "-p", "spec": "opus[1m]"},
                                                       "efforts": {"dev": "huge", "spec": "xhigh"}}}})
        self.assertEqual(found, ["[projects.p]: models.dev is a model's alias (opus, fable, sonnet, haiku) or full id, or empty",
                                 "[projects.p]: efforts.dev is low, medium, high, xhigh or max, or empty"])

    def test_session_id_comes_from_what_claude_bg_printed(self):
        printed = ("note: session fde22965 is already running in the background, so this started a copy as "
                   "a56363c6.\nbackgrounded · a56363c6 · deck-probe\n  claude agents             list sessions\n")
        self.assertEqual(tools.started(printed), "a56363c6")
        with self.assertRaises(tools.Hold):
            tools.started("Workspace not trusted.")

    def test_wake_resumes_the_same_session_with_no_flags(self):
        fake = self.fake_tools()
        calls = []

        def run(args, cwd=None, *rest, **passed):
            calls.append((list(args), cwd))
            return printed
        printed = ("note: woke session 6ad1a447 with its saved options (--name, --permission-mode, --model).\n"
                   "backgrounded · 6ad1a447 · deck-5-1795874554\n")
        with patch("deck.tools.run", run):
            tools.wake(Path("/w"), "6ad1a447-uuid", "6ad1a447")
            self.assertEqual(fake.stopped, ["6ad1a447"])
            self.assertEqual(calls, [(["claude", "daemon", "status"], None),
                                     (["claude", "--bg", "--resume", "6ad1a447-uuid", "continue"], Path("/w"))])
            printed = ("note: session 6ad1a447 is already running in the background, so this started a copy as "
                       "a56363c6.\nbackgrounded · a56363c6 · deck-5\n")
            with self.assertRaisesRegex(tools.Hold, "started a copy, a56363c6, which the deck stopped") as caught:
                tools.wake(Path("/w"), "6ad1a447-uuid", "6ad1a447")
            self.assertNotIsInstance(caught.exception, tools.Copied)
            self.assertEqual(fake.stopped, ["6ad1a447", "6ad1a447", "a56363c6"])  # the copy, at once

            def stop(session, pass_env=()):
                if session == "a56363c6":
                    raise tools.Hold("`claude stop a56363c6` failed")
            with patch("deck.tools.stop", stop), self.assertRaises(tools.Copied) as caught:
                tools.wake(Path("/w"), "6ad1a447-uuid", "6ad1a447")
            self.assertEqual(caught.exception.copy, "a56363c6")

    def test_a_blocked_session_with_a_question_is_not_rate_limited(self):
        job = self.fake_home() / ".claude" / "jobs" / "id0"
        job.mkdir(parents=True)
        with patch.object(Path, "home", self.fake_home):
            for state in ({"state": "blocked", "detail": "You've hit your 5-hour limit", "needs": "answer the open question"},
                          {"state": "blocked", "detail": "awaiting your decisions"},
                          {"state": "working", "detail": "You've hit your 5-hour limit"}):
                (job / "state.json").write_text(json.dumps(state), encoding="utf-8")
                self.assertEqual(tools.rate_limited("id0"), "")
            limit = "You've hit your weekly Opus limit · resets Mon 9am"
            (job / "state.json").write_text(json.dumps({"state": "blocked", "detail": limit}), encoding="utf-8")
            self.assertEqual(tools.rate_limited("id0"), limit)
            self.assertEqual(tools.rate_limited("missing"), "")

    def test_a_waiting_session_shows_the_question_its_job_holds(self):
        job = self.fake_home() / ".claude" / "jobs" / "id0"
        job.mkdir(parents=True)
        asked = [{"question": "Accept the risk?", "options": [{"label": "Yes", "description": "Record it", "preview": "a\nb"}]}]
        with patch.object(Path, "home", self.fake_home):
            (job / "state.json").write_text(json.dumps({"needs": "answer: Accept…", "block": {"questions": asked}}),
                                            encoding="utf-8")
            self.assertEqual(tools.waiting_on("id0"), "Accept the risk?\n\n  - Yes: Record it\n      a\n      b")
            self.assertEqual(tools.waiting_on("id0", previews=False), "Accept the risk?\n  - Yes: Record it")
            del asked[0]["options"][0]["preview"]
            asked[0]["options"][0]["description"] = "Record it\na\nb"  # where the brief asks for the shape
            (job / "state.json").write_text(json.dumps({"block": {"questions": asked}}), encoding="utf-8")
            self.assertEqual(tools.waiting_on("id0"), "Accept the risk?\n\n  - Yes: Record it\n      a\n      b")
            self.assertEqual(tools.waiting_on("id0", previews=False), "Accept the risk?\n  - Yes: Record it")
            (job / "state.json").write_text(json.dumps({"needs": "a decision on the schema"}), encoding="utf-8")
            self.assertEqual(tools.waiting_on("id0"), "a decision on the schema")
            self.assertEqual(tools.waiting_on("missing"), "")

    def test_a_question_shows_each_options_preview_under_it(self):
        # A session shows the shape behind each choice in the option's preview; the dashboard shows it as
        # text under the option, and an option with none looks as before.
        shown = tools.questions([{"question": "Where does the check go?\n\nsubmit\n  validate\n  save", "options": [
            {"label": "Before save", "description": "One place", "preview": " submit\n   validate\n+  check\n   save"},
            {"label": "In save", "description": "Every caller"}]}])
        self.assertEqual(shown, "Where does the check go?\n\nsubmit\n  validate\n  save"
                                "\n\n  - Before save: One place\n       submit\n         validate\n      +  check\n         save"
                                "\n\n  - In save: Every caller")
        # A one-line question with plain options reads as before: no blank lines.
        self.assertEqual(tools.questions([{"question": "Which way?", "options": [
            {"label": "First", "description": "Quick"}, {"label": "Second", "description": "Thorough"}]}]),
            "Which way?\n  - First: Quick\n  - Second: Thorough")


class TranscriptTest(ToolsTest):
    def test_tokens_are_counted_per_model_once_per_reply_with_subagents(self):
        def reply(model, message_id, output, cached=0, sidechain=False):
            return {"type": "assistant", "isSidechain": sidechain, "message": {"id": message_id, "model": model, "usage": {
                "input_tokens": 10, "cache_creation_input_tokens": 100, "cache_read_input_tokens": cached, "output_tokens": output}}}
        # A reply's rows repeat its id; an early one may hold a partial count, so the fullest row counts, once.
        home = self.transcript("uuid-1", reply("claude-fable-5-2", "m1", 16, 2000), reply("claude-fable-5-2", "m1", 500, 2000),
                               reply("claude-fable-5-2", "m1", 500, 2000),
                               reply("<synthetic>", "m2", 9), {"type": "user", "message": {"content": "hi"}},
                               reply("claude-fable-5-2", "m3", 1500))
        subagents = home / ".claude/projects/-x/uuid-1/subagents"
        subagents.mkdir(parents=True)
        (subagents / "agent-a1.jsonl").write_text(
            "not json\n" + json.dumps(reply("claude-opus-5-5", "s1", 40_000, 1_200_000, True)) + "\n", encoding="utf-8")
        with patch.object(Path, "home", lambda: home):
            self.assertEqual(tools.usage("uuid-1"), {
                "claude-fable-5-2": {"input": 20, "cache_write": 200, "cache_read": 2000, "output": 2000},
                "claude-opus-5-5": {"input": 10, "cache_write": 100, "cache_read": 1_200_000, "output": 40_000}})
            self.assertIsNone(tools.usage("uuid-gone"))
        # With CLAUDE_CONFIG_DIR set, Claude Code keeps its transcripts and jobs there, and the test sandbox hides it.
        moved = Path(self.temp.name) / "claude-config"
        (moved / "projects/-y").mkdir(parents=True)
        (moved / "projects/-y/uuid-9.jsonl").write_text(json.dumps(reply("claude-haiku-5-5", "h1", 7)) + "\n", encoding="utf-8")
        (moved / "jobs/s9").mkdir(parents=True)
        (moved / "jobs/s9/state.json").write_text('{"state": "blocked"}', encoding="utf-8")
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(moved)}), patch.object(Path, "home", lambda: home):
            self.assertEqual(tools.usage("uuid-9")["claude-haiku-5-5"]["output"], 7)
            self.assertIsNone(tools.usage("uuid-1"))  # ~/.claude is no longer where Claude Code writes
            self.assertEqual(tools.job_state("s9"), {"state": "blocked"})
            denied = next(line for line in tools.sandbox_profile([self.repo]).splitlines() if line.startswith("(deny file-read* "))
            self.assertIn(subpath(moved.resolve()), denied)

    def test_answers_to_its_questions_count_as_your_words(self):
        home = self.transcript("uuid-9",
            self.typed("2026-11-22T10:00:00Z", "the brief"),
            self.said("2026-11-22T10:00:05Z", {"type": "tool_use", "id": "ask1", "name": "AskUserQuestion", "input": {}}),
            {"type": "user", "isSidechain": False, "timestamp": "2026-11-22T10:01:00Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "ask1", "content": "Your questions have been answered: B"}]}},
            {"type": "user", "isSidechain": False, "timestamp": "2026-11-22T10:01:01Z", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "other", "content": "a file's contents"}]}},
            {"type": "user", "isMeta": True, "message": {"content": "<system-reminder>x</system-reminder>"}},
            self.typed("2026-11-22T10:02:00Z", [{"type": "text", "text": "and keep it short"}]),
            self.said("2026-11-22T10:03:00Z", {"type": "text", "text": "ok"}),
            {"type": "assistant", "timestamp": "2026-11-22T10:04:00Z", "message": {"model": "<synthetic>", "content": [
                {"type": "text", "text": "No response requested."}]}})
        with patch.object(Path, "home", lambda: home):
            words, spoke = tools.heard("uuid-9")
        self.assertEqual([item["text"] for item in words], ["Your questions have been answered: B", "and keep it short"])
        self.assertEqual(spoke, tools.when({"timestamp": "2026-11-22T10:03:00Z"}))

    def test_a_refused_question_is_no_answer_and_the_repeated_one_is_answered_once(self):
        def ask(at, number):
            return self.said(at, {"type": "tool_use", "id": number, "name": "AskUserQuestion", "input": {}})

        def result(at, number, text, **more):
            return {"type": "user", "isSidechain": False, "timestamp": at, "message": {"content": [
                {"type": "tool_result", "tool_use_id": number, "content": text} | more]}}
        home = self.transcript("uuid-8", self.typed("2026-11-22T10:00:00Z", "the brief"),
            ask("2026-11-22T10:00:05Z", "ask1"),
            result("2026-11-22T10:00:06Z", "ask1", "Only an option's label and description are shown here", is_error=True),
            ask("2026-11-22T10:00:10Z", "ask2"),
            result("2026-11-22T10:05:00Z", "ask2", "Your questions have been answered: B", is_error=False))
        with patch.object(Path, "home", lambda: home):
            self.assertEqual([item["text"] for item in tools.heard("uuid-8")[0]], ["Your questions have been answered: B"])

    def test_pasted_text_counts_and_a_transcript_that_cannot_be_read_is_none(self):
        home = self.transcript("uuid-7", self.typed("2026-11-22T10:00:00Z", "brief"),
                               self.typed("2026-11-22T10:05:00Z", '<pasted_content id="p1">\nPick A\n</pasted_content id="p1">'))
        with patch.object(Path, "home", lambda: home):
            self.assertEqual([item["text"] for item in tools.heard("uuid-7")[0]], ["Pick A"])
            with patch.object(Path, "open", side_effect=FileNotFoundError("removed")):  # found, then gone
                self.assertEqual(tools.heard("uuid-7"), (None, 0.0))
            self.assertEqual(tools.heard("uuid-gone"), (None, 0.0))

    def test_the_last_words_and_the_pull_requests_come_from_the_transcript(self):
        home = self.transcript("uuid-3",
            self.said("2026-11-22T10:00:00Z", {"type": "text", "text": "Working on it"}),
            {"type": "pr-link", "prUrl": "https://github.com/o/r/pull/7", "prNumber": 7},
            self.said("2026-11-22T10:01:00Z", {"type": "text", "text": "Done."}, {"type": "tool_use", "name": "AskUserQuestion",
                      "input": {"questions": [{"question": "Merge it?", "options": [{"label": "Yes", "description": "Now"}]}]}}),
            {"type": "assistant", "message": {"model": "<synthetic>", "content": [{"type": "text", "text": "No response requested."}]}})
        with patch.object(Path, "home", lambda: home):
            self.assertEqual(tools.conversation("uuid-3"),
                             ("Done.\n\nMerge it?\n  - Yes: Now", {"https://github.com/o/r/pull/7": 7}))
            self.assertEqual(tools.conversation("uuid-gone"), ("", {}))


class TicketTest(ToolsTest):
    def test_a_blocked_by_line_names_its_tickets(self):
        self.assertEqual(tools.blockers("**Blocked by:** None."), [])
        self.assertIsNone(tools.blockers("No such line"))
        self.assertEqual(tools.blockers("**Blocked by:** A, org/app#3 and #3; B in x/y#2z"), [
            {"text": "A, org/app#3 and #3", "refs": [{"repo": None, "number": 3}, {"repo": "org/app", "number": 3}]},
            {"text": "B in x/y#2z", "refs": []}])
        self.assertIsNone(tools.blocked_by("**Blocked by:** A, #3; B, org/app#4"))  # unblock cannot look that one up
        for body in ("**Blocked by:** nothing", "**Blocked by:** Work with no ticket yet", "**Blocked by:**", ""):
            self.assertIsNone(tools.blocked_by(body), body)
        self.assertEqual(tools.blocked_by("**Blocked by:** A, #3 and #1; B, #2"), [1, 2, 3])

    def test_unblock_moves_trusted_tickets_whose_blockers_all_closed(self):
        fake = self.fake_tools()

        def row(number, body, *labels, author="OWNER"):
            return {"number": number, "body": body, "labels": [{"name": label} for label in ("blocked", *labels)],
                    "author_association": author}
        fake.issue_states = {40: "CLOSED", 41: "CLOSED", 50: "OPEN"}
        fake.blocked_rows = [
            row(42, "**Blocked by:** Build the ledger, #40; Add settings, #41\n", "kind:implementation"),
            row(43, "**Blocked by:** Build the ledger, #40; Work with no ticket yet\n", "kind:implementation"),
            row(44, "**Blocked by:** #40; #50\n", "kind:implementation"),
            row(45, "**Blocked by:** #40\n", "kind:decision"),
            row(46, "**Blocked by:** #40\n", "kind:spike", "parked"),
            row(47, "No blocked-by line at all\n", "kind:implementation"),
            row(48, "**Blocked by:** #40\n", "kind:spike"),
            row(49, "**Blocked by:** #40\n", "kind:implementation", author="NONE"),  # written outside the collaborators
            {"number": 51, "body": "**Blocked by:** #40\n", "labels": [{"name": "kind:spike"}], "author_association": "OWNER",
             "pull_request": {}},  # a pull request, which GitHub lists with the issues
        ]
        self.assertEqual(tools.unblock(config.DEFAULTS["labels"], "acme/widgets"), [42, 48])
        self.assertEqual(fake.api[0][:2], ["GET", "/repos/acme/widgets/issues?state=open&labels=blocked&per_page=100&page=1"])
        edits = [call for call in fake.api if call[0] in ("POST", "DELETE") and call[1] != "/graphql"]  # which reads the links
        self.assertEqual([call[:2] for call in edits], [[method, f"/repos/acme/widgets/issues/{number}/labels{name}"]
                                 for number in (42, 48) for method, name in (("POST", ""), ("DELETE", "/blocked"))])
        self.assertEqual([call[2] for call in edits if call[0] == "POST"], [{"labels": ["ready-for-agent"]}] * 2)
        self.assertEqual(sorted({call[1] for call in fake.api if call[0] == "GET"} - {fake.api[0][1]}),
                         [f"/repos/acme/widgets/issues/{number}" for number in (40, 41, 50)])
        self.assertEqual(fake.gh, [])

    def test_unblock_moves_research_to_ready_and_a_decision_to_its_owner(self):
        fake = self.fake_tools()

        def row(number, body, *labels, author="OWNER"):
            return {"number": number, "body": body, "labels": [{"name": label} for label in ("blocked", *labels)],
                    "author_association": author}
        fake.issue_states = {40: "CLOSED", 41: "CLOSED", 50: "OPEN"}
        fake.blocked_rows = [
            row(60, "**Blocked by:** Read the format, #40; Pick a corpus, #41\n", "kind:research", "guarded"),
            row(61, "**Blocked by:** #40; #50\n", "kind:research"),
            row(62, "**Blocked by:** #40\n", "kind:research", "parked"),
            row(63, "**Fed by:** Read the format, #40; Pick a corpus, #41\n", "kind:decision"),
            row(64, "**Fed by:** #40; #50\n", "kind:decision"),
            row(65, "**Fed by:** #40\n", "kind:decision", "parked"),
            row(66, "**Fed by:** #40\n", "kind:decision", author="NONE"),
            row(67, "**Fed by:** #40\n", "kind:research"),  # only a decision is fed
            row(68, "**Blocked by:** #50\n**Fed by:** #40\n", "kind:decision"),  # fed, and still waiting on #50
            row(69, "**Blocked by:** nothing\n**Fed by:** #40\n", "kind:decision"),
        ]
        labels = config.DEFAULTS["labels"] | {"owner": "for-the-owner"}
        self.assertEqual(tools.unblock(labels, "acme/widgets"), [60, 63, 69])
        self.assertEqual([(call[1].split("/")[5], call[2]["labels"]) for call in fake.api if call[0] == "POST" and call[1] != "/graphql"],
                         [("60", ["ready-for-agent"]), ("63", ["for-the-owner"]), ("69", ["for-the-owner"])])

    def test_unblock_reads_past_pull_requests_to_200_issues_and_no_further(self):
        fake = self.fake_tools()
        fake.issue_states = {40: "CLOSED"}
        pull = {"body": "**Blocked by:** #40\n", "labels": [{"name": "kind:spike"}], "author_association": "OWNER", "pull_request": {}}
        ticket = {"body": "**Blocked by:** #40\n", "labels": [{"name": "kind:spike"}], "author_association": "OWNER"}
        fake.blocked_rows = [pull | {"number": 100 + n} for n in range(200)] + [ticket | {"number": 400}]
        self.assertEqual(tools.unblock(config.DEFAULTS["labels"], "acme/widgets"), [400])  # on the third page
        fake.blocked_rows = [ticket | {"number": 100 + n, "body": ""} for n in range(200)] + [ticket | {"number": 400}]
        fake.api.clear()
        self.assertEqual(tools.unblock(config.DEFAULTS["labels"], "acme/widgets"), [])  # the 201st issue waits
        self.assertEqual([call[1].rsplit("=", 1)[1] for call in fake.api if "labels=blocked" in call[1]], ["1", "2"])

    def test_closing_an_issue_comments_and_closes_only_one_still_open(self):
        fake = self.fake_tools()
        fake.issue_states = {5: "OPEN", 6: "CLOSED"}
        github.close_issue("acme/widgets", 5, "Merged in its pull request.")
        github.close_issue("acme/widgets", 6, "Merged in its pull request.")  # closed by hand, or by a close whose answer was lost
        self.assertEqual([call for call in fake.api if call[0] != "GET"], [
            ["POST", "/repos/acme/widgets/issues/5/comments", {"body": "Merged in its pull request."}],
            ["PATCH", "/repos/acme/widgets/issues/5", {"state": "closed", "state_reason": "completed"}]])

    def test_issue_calls_quote_a_label_and_refuse_what_is_not_an_issue(self):
        fake = self.fake_tools()
        github.edit_issue("acme/widgets", 5, remove_labels=["needs: a/b"])
        self.assertEqual(fake.api, [["DELETE", "/repos/acme/widgets/issues/5/labels/needs%3A%20a%2Fb", None]])
        with patch.object(fake, "api_answer", return_value=(404, {"message": "Label does not exist"})):
            github.edit_issue("acme/widgets", 5, remove_labels=["gone"])  # taken off already
        with patch.object(fake, "api_answer", return_value=(200, {"state": "open", "pull_request": {}})), \
                self.assertRaisesRegex(tools.Hold, "^acme/widgets#7 is not an issue$"):
            github.issue_state("acme/widgets", 7)
        for repo in ("", "acme", "acme/widgets/issues"):
            with self.assertRaises(tools.Hold):
                github.issue_state(repo, 7)
        self.assertEqual(len(fake.api), 3)  # nothing sent for a repository that is not owner/name

    def test_the_fakes_record_what_the_deck_would_start(self):
        fake = self.fake_tools()
        self.assertEqual(tools.launch(self.repo, "deck-1", "Do it", "auto", "opus"), "id0")
        self.assertEqual(fake.launched[0]["model"], "opus")
        fake.verdicts, fake.test_runs = ["REVISE"], [1]
        tools.start_review(self.repo, self.repo / "review.json", "Review", "", "high", timeout=60)
        tools.start_tests(self.repo, "make test", self.repo / "tests.json", prepare="make deps")
        self.assertEqual(json.loads((self.repo / "review.json").read_text(encoding="utf-8"))["verdict"], "REVISE")
        self.assertFalse(json.loads((self.repo / "tests.json").read_text(encoding="utf-8"))["passed"])
        self.assertEqual((fake.review_args, fake.prepares, fake.timeouts),
                         ([("", "high")], ["make deps"], [("review", 60), ("tests", None)]))
        self.assertEqual(tools.run(["printf", "real"]), "real")  # only gh is faked
        with self.assertRaisesRegex(tools.Hold, r"GitHub refused GET /repos/acme/widgets/issues/9 \(404\): Not Found"):
            github.issue_state("acme/widgets", 9)


class CommandTest(ToolsTest):
    def test_a_command_given_no_folder_runs_in_the_deck_s_home(self):
        where = [sys.executable, "-c", "import os; print(os.getcwd())"]
        config.make_home()
        self.assertEqual(Path(tools.run(where).strip()).resolve(), config.HOME)
        self.assertEqual(Path(tools.spawn(where, text=True).stdout.strip()).resolve(), config.HOME)
        self.assertEqual(Path(tools.run(where, self.repo).strip()).resolve(), self.repo)

    def assert_stops(self, command):
        try:
            command()
        except tools.Stopping:
            return True
        return False

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell's pid; test_windows checks Windows' Job Objects")
    def test_stopping_the_deck_ends_its_commands(self):
        marker = Path(self.temp.name) / "grandchild"
        ended = []
        runner = threading.Thread(target=lambda: ended.append(self.assert_stops(lambda: tools.run(
            ["sh", "-c", f"sleep 30 & echo $! > {marker}; wait"], timeout=60))))
        runner.start()
        deadline = time.time() + 5
        while not (marker.exists() and marker.read_text(encoding="utf-8").strip()) and time.time() < deadline:
            time.sleep(0.02)
        began = time.monotonic()
        tools.stop_children(grace=2)
        runner.join(5)
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(ended, [True])
        with self.assertRaises(ProcessLookupError):  # what the command started is gone too
            os.kill(int(marker.read_text(encoding="utf-8")), 0)

    def test_a_stopping_deck_starts_no_command_and_writes_no_result(self):
        self.addCleanup(tools.STOPPING.clear)
        tools.stop_children()
        self.assertTrue(self.assert_stops(lambda: tools.run(["true"])))
        # A review or a test run cut short writes nothing, so the deck runs it again after a start.
        review = Path(self.temp.name) / "review-1.json"
        with inline_threads(), patch("deck.tools.run", lambda *args, **kw: (_ for _ in ()).throw(tools.Stopping("stopped"))):
            tools.start_review(self.repo, review, "Review", "", "")
        self.assertEqual((review.exists(), review.with_suffix(".error").exists()), (False, False))
        result = Path(self.temp.name) / "tests-1.json"
        with inline_threads():
            tools.start_tests(self.repo, "true", result)
        self.assertFalse(result.exists())

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell's pid; test_windows checks Windows' Job Objects")
    def test_stopping_one_test_run_ends_what_it_started_and_no_other_command(self):
        folder = Path(self.temp.name)
        script = 'sleep 30 & echo $! > "$0"; wait'  # what the command starts is in its process group
        with patch.object(system, "sandboxed", lambda rules, args: args):  # macOS nests no sandbox
            for name in ("one", "two"):
                tools.start_tests(self.repo, shlex.join(["sh", "-c", script, str(folder / name)]), folder / f"{name}.json", timeout=60)
            self.addCleanup(tools.stop_run, folder / "two.json")
            deadline = time.time() + 5
            while not all((folder / name).exists() and (folder / name).read_text(encoding="utf-8").strip()
                          for name in ("one", "two")) and time.time() < deadline:
                time.sleep(0.02)
            began = time.monotonic()
            self.assertEqual(tools.stop_run(folder / "one.json"), [])
            self.assertLess(time.monotonic() - began, 5)
        with self.assertRaises(ProcessLookupError):  # a killed process is listed until the system has reaped it
            while time.time() < deadline + 5:
                os.kill(int((folder / "one").read_text(encoding="utf-8")), 0)
                time.sleep(0.02)
        while tools.running(folder / "one.json") and time.time() < deadline + 5:
            time.sleep(0.02)
        self.assertEqual((tools.running(folder / "one.json"), (folder / "one.json").exists()), (False, False))
        os.kill(int((folder / "two").read_text(encoding="utf-8")), 0)  # the other run goes on
        self.assertTrue(tools.running(folder / "two.json"))

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell's pid; test_windows checks Windows' Job Objects")
    def test_stopping_a_test_run_ends_what_its_earlier_prepare_command_left_running(self):
        folder = Path(self.temp.name)
        result, helper, ran = folder / "tests-1.json", folder / "helper", folder / "ran"
        # The prepare command ends, and the helper it started goes on in its process group.
        prepare = shlex.join(["sh", "-c", 'sleep 30 >/dev/null 2>&1 & echo $! > "$0"', str(helper)])
        command = shlex.join(["sh", "-c", 'echo > "$0"; sleep 30', str(ran)])
        with patch.object(system, "sandboxed", lambda rules, args: args):  # macOS nests no sandbox
            tools.start_tests(self.repo, command, result, prepare=prepare, timeout=60)
            self.addCleanup(tools.stop_run, result)
            deadline = time.time() + 5
            while not ran.exists() and time.time() < deadline:
                time.sleep(0.02)
            pid = int(helper.read_text(encoding="utf-8"))
            self.addCleanup(subprocess.run, ["kill", "-9", str(pid)], capture_output=True, check=False)
            self.assertEqual(tools.stop_run(result), [])
        with self.assertRaises(ProcessLookupError):  # a killed process is listed until the system has reaped it
            while time.time() < deadline + 5:
                os.kill(pid, 0)
                time.sleep(0.02)

    @unittest.skipIf(sys.platform == "win32", "a POSIX process group; a Windows job is found by a handle the deck holds")
    def test_a_finished_commands_group_id_is_no_other_processs_while_the_run_lasts(self):
        folder = Path(self.temp.name)
        result, group, ran = folder / "tests-1.json", folder / "group", folder / "ran"
        prepare = shlex.join(["sh", "-c", 'echo $$ > "$0"', str(group)])  # leaves nothing running of its own
        command = shlex.join(["sh", "-c", 'echo > "$0"; sleep 30', str(ran)])
        with patch.object(system, "sandboxed", lambda rules, args: args):  # macOS nests no sandbox
            tools.start_tests(self.repo, command, result, prepare=prepare, timeout=60)
            self.addCleanup(tools.stop_run, result)
            deadline = time.time() + 5
            while not ran.exists() and time.time() < deadline:
                time.sleep(0.02)
            pgid = int(group.read_text(encoding="utf-8"))
            os.killpg(pgid, 0)  # an empty group's id can be given to a stranger, whom the stop would then kill
            self.assertEqual(tools.stop_run(result), [])
        self.assert_group_goes(pgid)

    @unittest.skipIf(sys.platform == "win32", "a POSIX process group; a Windows job is found by a handle the deck holds")
    def test_a_run_that_ends_lets_go_of_its_commands_group_ids(self):
        result, group = Path(self.temp.name) / "tests-1.json", Path(self.temp.name) / "group"
        command = shlex.join(["sh", "-c", 'echo $$ > "$0"', str(group)])
        with inline_threads(), patch.object(system, "sandboxed", lambda rules, args: args):
            tools.start_tests(self.repo, command, result)
        self.assertTrue(json.loads(result.read_text(encoding="utf-8"))["passed"])
        self.assert_group_goes(int(group.read_text(encoding="utf-8")))

    def assert_group_goes(self, pgid):
        deadline = time.time() + 5
        while system.group_alive(pgid) and time.time() < deadline:
            time.sleep(0.02)
        self.assertFalse(system.group_alive(pgid))

    @unittest.skipIf(sys.platform == "win32", "a POSIX process group; a Windows job is found by a handle the deck holds")
    def test_a_stop_after_a_commands_timeout_signals_no_group_that_the_timeout_ended(self):
        result = Path(self.temp.name) / "tests-1.json"
        redact, stopped, signalled = tools.redact, [], []

        def stop_after_teardown(text):
            if not stopped and str(result) in tools.RUNS:  # the command is reaped, so its id can be a stranger's now
                with patch.object(system, "group_alive", lambda pid: True), \
                        patch.object(system, "end_group", lambda pid, sig: signalled.append(pid)):
                    stopped.append(tools.stop_run(result, wait=0))
            return redact(text)
        with inline_threads(), patch.object(system, "sandboxed", lambda rules, args: args), \
                patch.object(tools, "redact", stop_after_teardown):
            tools.start_tests(self.repo, "sleep 30", result, timeout=1)
        self.assertEqual((stopped, signalled, result.exists()), ([[]], [], False))

    @unittest.skipIf(sys.platform == "win32", "a POSIX process group; a Windows job is found by a handle the deck holds")
    def test_a_stop_as_a_timed_out_command_is_reaped_signals_no_group_that_took_its_id(self):
        result, began = Path(self.temp.name) / "tests-1.json", tools.Run()
        communicate, stopped, signalled = subprocess.Popen.communicate, [], []

        def stop_as_reaped(child, input=None, timeout=None):
            read = communicate(child, input, timeout)  # raises at the run's own timeout
            if timeout == 5:  # reaped, and spawn has not looked at the group since: its id can be a stranger's
                later = time.time() + 60
                with patch.object(system, "group_alive", lambda pid: True), \
                        patch.object(system, "began_at", lambda pid: later), \
                        patch.object(system, "end_group", lambda pid, sig: signalled.append(pid)):
                    stopped.append(tools.stop_run(result, wait=0))
            return read

        def command():
            with contextlib.suppress(subprocess.TimeoutExpired, tools.Stopping):
                tools.spawn(["sleep", "30"], timeout=0.2, during=began)
        with inline_threads(), patch.object(subprocess.Popen, "communicate", stop_as_reaped), \
                patch.object(system, "began_at", lambda pid: time.time()):  # its start is read, also where ps cannot run
            tools.run_in_thread(result, began, command)
        self.assertEqual((stopped, signalled), ([[]], []))

    @unittest.skipIf(sys.platform == "win32", "a POSIX shell holds the id; on Windows the command's job does")
    def test_a_review_command_found_by_a_relative_path_entry_keeps_its_groups_id(self):
        result, noted = Path(self.temp.name) / "review-1.json", Path(self.temp.name).resolve() / "first"
        (self.repo / "bin").mkdir()
        fake_command(self.repo / "bin" / "reviewer", '#!/bin/sh\necho $$ >> "$1"\n')
        env = os.environ | {"PATH": f"bin{os.pathsep}{os.environ['PATH']}"}
        held = []

        def work():
            tools.run(["reviewer", str(noted)], self.repo, env=env)
            first = int(noted.read_text(encoding="utf-8"))
            tools.run(["reviewer", str(noted)], self.repo, env=env)  # the second turn: the first one's id is still its own
            held.append(system.group_alive(first))
        with inline_threads():
            tools.review_in_thread(result, work)
        self.assertEqual(held, [True])

    def test_a_stop_during_a_commands_timeout_names_the_group_that_outlived_the_kill(self):
        result, ran, killed, began = Path(self.temp.name) / "tests-1.json", [], threading.Event(), tools.Run()
        start_group = system.start_group

        def noted(args, **options):
            ran.append(start_group(args, **options))
            return ran[-1]

        def command():
            with contextlib.suppress(subprocess.TimeoutExpired, tools.Stopping):
                tools.spawn([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.2, during=began)
        with patch.object(system, "start_group", noted), patch.object(system, "end_group", lambda pid, sig: killed.set()):
            tools.run_in_thread(result, began, command)
            self.assertTrue(killed.wait(10))  # the timeout's kill, which this command outlives
            self.addCleanup(system.end_group, ran[0].pid, system.KILL)
            left = tools.stop_run(result, wait=0.1)
        self.assertEqual([command["pid"] for command in left], [ran[0].pid])

    def outlived_the_kill_and_stays_known(self, began_at):
        """A command that outlives its timeout's kill, noted ten seconds late, whose start `began_at` gives from its
        `born`: the stop names it, and it goes on counting as running."""
        result, killed, began = Path(self.temp.name) / "tests-1.json", threading.Event(), tools.Run()
        ran, born, start_group, clock = [], {}, system.start_group, time.time

        def noted(args, **options):
            ran.append(start_group(args, **options))
            born[ran[-1].pid] = clock()
            return ran[-1]

        def command():
            with contextlib.suppress(subprocess.TimeoutExpired, tools.Stopping):
                tools.spawn([sys.executable, "-c", "import time; time.sleep(60)"], timeout=0.2, during=began)
        with patch.object(system, "start_group", noted), patch.object(system, "end_group", lambda pid, sig: killed.set()), \
                patch.object(system, "began_at", lambda pid: began_at(born, pid)), \
                patch.object(tools.time, "time", lambda: clock() + 10):  # as when the deck pauses just after the launch
            tools.run_in_thread(result, began, command)
            self.assertTrue(killed.wait(10))
            self.addCleanup(system.end_group, ran[0].pid, system.KILL)
            left = tools.stop_run(result, wait=0.1)
            self.assertEqual([command["pid"] for command in left], [ran[0].pid])
            self.assertTrue(tools.still_runs(left[0]))  # so its task goes on holding the slot

    def test_a_command_the_deck_was_slow_to_note_stays_known_while_it_outlives_the_kill(self):
        self.outlived_the_kill_and_stays_known(lambda born, pid: born.get(pid))

    def test_a_command_whose_start_could_not_be_read_at_launch_stays_known_while_it_outlives_the_kill(self):
        asked = []

        def late(born, pid):  # the first lookup gets no answer, and every later one does
            asked.append(pid)
            return born.get(pid) if len(asked) > 1 else None
        self.outlived_the_kill_and_stays_known(late)

    def test_a_command_whose_start_was_never_read_counts_while_its_group_runs(self):
        for alive in (True, False):
            with self.subTest(alive=alive), patch.object(system, "group_alive", lambda pid, alive=alive: alive), \
                    patch.object(system, "began_at", lambda pid: 5000.0):
                self.assertIs(tools.still_runs({"pid": 4242, "began": None}), alive)

    def test_a_test_run_stopped_between_its_commands_starts_no_other_and_leaves_no_result(self):
        result, started = Path(self.temp.name) / "tests-1.json", []

        def sandboxed(rules, args):
            started.append(args)
            self.assertEqual(tools.stop_run(result), [])
            return args
        with inline_threads(), patch.object(system, "sandboxed", sandboxed):
            tools.start_tests(self.repo, "true", result, prepare="true")
        self.assertEqual((started, result.exists()), ([["true"]], False))

    def test_a_test_run_that_has_ended_keeps_its_result_when_it_is_stopped(self):
        result = Path(self.temp.name) / "tests-1.json"
        with inline_threads(), patch.object(system, "sandboxed", lambda rules, args: [sys.executable, "-c", "pass"]):
            tools.start_tests(self.repo, "true", result)
        self.assertIsNone(tools.stop_run(result))
        self.assertTrue(result.exists())

    def test_a_review_stopped_between_its_commands_starts_no_other_and_leaves_neither_findings_nor_an_error(self):
        result, done = Path(self.temp.name) / "review-1.json", []

        def work():
            tools.run([sys.executable, "-c", "pass"])
            self.assertEqual(tools.stop_run(result), [])  # its command has ended, so nothing is left running
            self.assertIsNone(tools.stop_run(result))
            done.append("first")
            tools.run([sys.executable, "-c", "pass"])
            done.append("second")
        with inline_threads():
            tools.review_in_thread(result, work)
        self.assertEqual((done, [path.name for path in result.parent.glob("review-1*")]), (["first"], []))
        tools.run([sys.executable, "-c", "pass"])  # the stop was that review's alone

    def test_a_process_group_id_used_again_since_is_not_what_a_stop_left_running(self):
        left = {"pid": 4242, "began": 1000.0}
        for alive, start, runs in ((True, 999.0, True), (True, None, True), (True, 5000.0, False), (False, 999.0, False)):
            with self.subTest(alive=alive, start=start), patch.object(system, "group_alive", lambda pid, alive=alive: alive), \
                    patch.object(system, "began_at", lambda pid, start=start: start):
                self.assertIs(tools.still_runs(left), runs)

    @unittest.skipIf(sys.platform == "win32", "a POSIX session and SIGKILL; test_windows checks Windows' Job Objects")
    def test_a_timeout_holds_even_when_the_command_leaves_its_process_group(self):
        escaped = Path(self.temp.name) / "escaped"
        script = ("import subprocess, time; "
                  f"child = subprocess.Popen(['sleep', '60'], start_new_session=True); "
                  f"open({str(escaped)!r}, 'w').write(str(child.pid)); time.sleep(60)")
        began = time.monotonic()
        try:
            with self.assertRaises(tools.Hold) as refused:
                tools.run([sys.executable, "-c", script], timeout=1)
            self.assertIn("gave no answer in 1 seconds", str(refused.exception))
            self.assertLess(time.monotonic() - began, 15)  # not the 60 s the escaped sleep holds the pipe for
        finally:
            if escaped.exists():
                os.kill(int(escaped.read_text(encoding="utf-8")), signal.SIGKILL)

    @unittest.skipIf(NO_PS, "ps cannot run in this sandbox; reap reads start times with it")
    def test_reap_ends_what_a_killed_deck_left_running_and_nothing_else(self):
        listed = Path(self.temp.name) / "children.json"
        self.addCleanup(setattr, tools, "CHILDREN_FILE", None)
        tools.CHILDREN_FILE = listed
        # While a command runs, the deck lists it with when it began.
        seen = json.loads(tools.run(["sh", "-c", f"sleep 0.5; cat {shlex.quote(str(listed))}"]))
        self.assertEqual(seen["deck"], os.getpid())
        self.assertEqual(len(seen["children"]), 1)
        self.assertEqual(json.loads(listed.read_text(encoding="utf-8"))["children"], [])  # and drops it once it ends
        tools.CHILDREN_FILE = None

        def group():
            child = subprocess.Popen(["sh", "-c", "sleep 60 & wait"], start_new_session=True)
            self.addCleanup(lambda: (tools.end_group(child, signal.SIGKILL), child.wait()))
            return child
        left, other = group(), group()
        gone = subprocess.Popen(["true"])
        gone.wait()
        rows = [{"pid": left.pid, "began": time.time()}, {"pid": other.pid, "began": time.time() - 3600}]  # other: pid reused
        listed.write_text(json.dumps({"deck": os.getppid(), "children": rows}), encoding="utf-8")
        self.assertEqual(tools.reap(listed), [])  # that deck still runs
        listed.write_text(json.dumps({"deck": gone.pid, "children": rows}), encoding="utf-8")
        self.assertEqual(tools.reap(listed, grace=2), [left.pid])
        self.assertEqual(left.wait(5), -signal.SIGTERM)
        self.assertIsNone(other.poll())
        self.assertFalse(listed.exists())
        self.assertEqual(tools.reap(listed), [])  # nothing listed

    def test_a_failing_command_is_a_hold_that_keeps_secrets_out(self):
        fake = REDACT_CASES["cases"][2]  # a fake GitHub token, in a line
        with self.assertRaises(tools.Hold) as failed:
            tools.run(["sh", "-c", f"echo '{fake['text']}' >&2; exit 1"])
        self.assertIn(fake["redacted"], str(failed.exception))
        self.assertNotIn(fake["text"], str(failed.exception))


class CredentialTest(ToolsTest):
    """The credential helper a push or fetch to GitHub runs with: the token in that one git process's environment."""

    def test_git_gets_the_token_for_github_alone_and_no_helper_it_was_set_up_with_keeps_it(self):
        root = Path(self.temp.name)
        repo = root / "repo"
        subprocess.run(["git", "init", "-q", repo], check=True)
        stores = [root / "stored", root / "stored-github"]
        for key, store in zip(("credential.helper", "credential.https://github.com.helper"), stores, strict=True):
            tools.git("config", key, f"store --file={store}", cwd=repo)
        url, token = tools.github_url("o/r"), "test-git-token"
        self.assertEqual(url, "https://github.com/o/r.git")
        env = tools.credential_env(token)

        def credential(action, text):
            return subprocess.run(["git", *tools.credentials(url), "credential", action], cwd=repo, input=text,
                                  env=env, capture_output=True, text=True, encoding="utf-8")

        filled = credential("fill", f"url={url}\n\n")
        self.assertIn("username=x-access-token\n", filled.stdout)
        self.assertIn(f"password={token}\n", filled.stdout)
        # A URL the repository's config rewrites to another host is given nothing, and no one is asked instead.
        other = credential("fill", "url=https://example.invalid/o/r.git\n\n")
        self.assertNotEqual(other.returncode, 0)
        self.assertNotIn(token, other.stdout)
        # Git hands a token that worked to its helpers to store: none it was set up with is asked.
        self.assertEqual(credential("approve", filled.stdout + "\n").returncode, 0)
        self.assertEqual([store for store in stores if store.exists()], [])
        self.assertNotIn(token, (repo / ".git" / "config").read_text(encoding="utf-8"))
        self.assertNotIn(tools.CREDENTIAL_VARIABLE, os.environ)
        # TLS is checked for that URL, whatever the repository's config says.
        for key in ("http.sslVerify", "http.https://github.com/o.sslVerify"):
            tools.git("config", key, "false", cwd=repo)
        checked = tools.git(*tools.credentials(url), "config", "--type=bool", "--get-urlmatch", "http.sslVerify", url, cwd=repo)
        self.assertEqual(checked.strip(), "true")
        # Git takes no other protocol, whatever the repository allows, and asks no askpass program it names.
        tools.git("config", "protocol.file.allow", "always", cwd=repo)
        tools.git("config", "core.askPass", "false", cwd=repo)
        refused = subprocess.run(["git", *tools.credentials(url), "ls-remote", repo.as_uri()], cwd=repo,
                                 env=env, capture_output=True, text=True, encoding="utf-8")
        self.assertIn("transport 'file' not allowed", refused.stderr)
        self.assertEqual(tools.git(*tools.credentials(url), "config", "core.askPass", cwd=repo).strip(), "")
        dropped = tools.credential_env(token, {"GIT_ASKPASS": "/bin/echo", "GIT_SSL_NO_VERIFY": "1", "PATH": "/bin"})
        self.assertEqual(set(dropped) - {tools.CREDENTIAL_VARIABLE, "GIT_TERMINAL_PROMPT"}, {"PATH"})


    def test_a_github_https_url_names_its_repository_with_a_user_name_or_without(self):
        for url in ("https://github.com/o/r.git", "https://alice@github.com/o/r.git", "https://github.com/o/r/"):
            with self.subTest(url=url):
                self.assertEqual(tools.github_https_repo(url), "o/r")
        for url in ("git@github.com:o/r.git", "https://gitlab.com/o/r.git", "https://a@b@github.com/o/r.git",
                    "https://github.com.example/o/r.git", "https://github.com/o/.."):
            with self.subTest(url=url):
                self.assertEqual(tools.github_https_repo(url), "")


class AgentEnvironmentTest(ToolsTest):
    """What a session or review is given of the deck's environment."""

    def deck_environment(self, **more):
        """The deck's environment for one test: a fake claude first on PATH, which writes the environment it
        was started with to env.txt in its folder, and a GitHub token among the rest. Asked for the
        supervisor's status, it says none runs."""
        bin_dir = Path(self.temp.name) / "bin"
        bin_dir.mkdir(exist_ok=True)
        fake = bin_dir / "claude"
        fake_command(fake, "#!/bin/sh\n[ \"$1\" = daemon ] && echo 'not running' && exit\n"
                           "env > env.txt\necho 'backgrounded · ab12 · deck-1'\n")
        return {"PATH": f"{bin_dir}:{os.environ['PATH']}", "HOME": str(Path.home()), "LANG": "en_US.UTF-8",
                "GH_TOKEN": "gho_" + "F" * 36, "GITHUB_TOKEN": "ghp_" + "F" * 36, "GH_HOST": "example.invalid",
                "AWS_SECRET_ACCESS_KEY": "aws-fake", "CLAUDE_CONFIG_DIR": "/claude-home",
                "ANTHROPIC_BASE_URL": "https://proxy.invalid", "CODEX_HOME": "/codex-home", **more}

    def session_environment(self):
        names = {}
        for line in (self.repo / "env.txt").read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            names[name] = value
        return names

    def test_a_launched_session_gets_no_github_token_from_the_deck(self):
        with patch.dict(os.environ, self.deck_environment(), clear=True):
            self.assertEqual(tools.launch(self.repo, "deck-1", "Do it", "auto"), "ab12")
        seen = self.session_environment()
        for name in ("GH_TOKEN", "GITHUB_TOKEN", "GH_HOST", "AWS_SECRET_ACCESS_KEY", "CODEX_HOME"):
            self.assertNotIn(name, seen)
        self.assertEqual((seen["LANG"], seen["CLAUDE_CONFIG_DIR"], seen["ANTHROPIC_BASE_URL"]),
                         ("en_US.UTF-8", "/claude-home", "https://proxy.invalid"))
        self.assertTrue(seen["PATH"].startswith(str(Path(self.temp.name) / "bin")))

    def test_a_project_passes_more_names_but_never_a_github_one(self):
        deck = self.deck_environment(NODE_OPTIONS="--max-old-space-size=4096", gh_token="lower", GITHUB_ENTERPRISE_TOKEN="x")
        with patch.dict(os.environ, deck, clear=True):
            tools.launch(self.repo, "deck-1", "Do it", "auto",
                         pass_env=["NODE_OPTIONS", "GITHUB_TOKEN", "GH_TOKEN", "gh_token", "GITHUB_ENTERPRISE_TOKEN", "UNSET"])
        seen = self.session_environment()
        self.assertEqual(seen["NODE_OPTIONS"], "--max-old-space-size=4096")
        for name in ("GITHUB_TOKEN", "GH_TOKEN", "gh_token", "GITHUB_ENTERPRISE_TOKEN", "UNSET"):
            self.assertNotIn(name, seen)

    def test_on_windows_an_agent_gets_what_a_windows_program_needs_whatever_the_case_of_its_names(self):
        """Bun and Node stop at start-up without SystemRoot, and an agent finds its settings and sign-in through the
        user's folders. Windows reads a variable's name without regard to case, and Python gives every name in upper
        case, a project's pass_env written in mixed case included. A GitHub variable is still never passed."""
        windows = ("SystemRoot", "windir", "SystemDrive", "ComSpec", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
                   "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)",
                   "NUMBER_OF_PROCESSORS")
        deck = {name.upper(): f"value of {name}" for name in windows} | {
            "PATH": r"C:\bin", "NODE_OPTIONS": "--max-old-space-size=4096", "CODEX_HOME": r"C:\codex",
            "GH_TOKEN": "gho_" + "F" * 36, "GITHUB_TOKEN": "ghp_" + "F" * 36, "GH_HOST": "example.invalid", "OTHER": "x"}
        with patch.object(system, "WINDOWS", True):
            given = tools.agent_env("codex", ["Node_Options", "GitHub_Token", "gh_host"], environ=deck)
        self.assertEqual(given, {name.upper(): f"value of {name}" for name in windows} | {
            "PATH": r"C:\bin", "NODE_OPTIONS": "--max-old-space-size=4096", "CODEX_HOME": r"C:\codex"})
        with patch.object(system, "WINDOWS", False):  # elsewhere a name is matched as it is written, and none of these is needed
            self.assertEqual(set(tools.agent_env("codex", ["Node_Options"], environ=deck)), {"PATH", "CODEX_HOME"})

    def test_each_agent_gets_its_own_settings_and_not_the_others(self):
        deck = self.deck_environment(OPENAI_BASE_URL="https://openai.invalid", PROJECT_FLAG="1")
        with patch.dict(os.environ, deck, clear=True):
            claude, codex = tools.agent_env("claude", ["PROJECT_FLAG"]), tools.agent_env("codex")
        self.assertEqual((claude["CLAUDE_CONFIG_DIR"], claude["PROJECT_FLAG"]), ("/claude-home", "1"))
        self.assertFalse({"CODEX_HOME", "OPENAI_BASE_URL"} & set(claude))
        self.assertEqual((codex["CODEX_HOME"], codex["OPENAI_BASE_URL"]), ("/codex-home", "https://openai.invalid"))
        self.assertFalse({"CLAUDE_CONFIG_DIR", "ANTHROPIC_BASE_URL", "PROJECT_FLAG", "GH_TOKEN"} & set(codex))

    def started_commands(self, supervisor="", started=None, status_code=0):
        """Patches spawn and system.start_group to note each command and the environment it got, in
        `started`. `claude daemon status` prints `supervisor` and exits with `status_code` (printing
        `supervisor` on standard error too when it is not 0), and `claude agents` an empty list."""
        started = [] if started is None else started

        def spawn(args, cwd=None, timeout=60, env=None, **output):
            started.append((args[:3] if args[:2] == ["claude", "daemon"] else args[:2], env))
            if args[1] == "daemon" and status_code:
                return subprocess.CompletedProcess(args, status_code, supervisor, supervisor)
            printed = {"daemon": supervisor, "agents": "[]"}.get(args[1], "backgrounded · ab12 · deck-1\n")
            return subprocess.CompletedProcess(args, 0, printed, "")

        def start_group(args, env=None, **options):
            started.append((args[:2], env))
            raise OSError("not started")
        return spawn, start_group

    def test_every_claude_command_a_review_and_the_usage_readers_get_the_allowed_environment(self):
        started, deck = [], self.deck_environment(PROJECT_FLAG="1")
        spawn, start_group = self.started_commands(started=started)
        result, codex_read = Path(self.temp.name) / "review.json", []
        with patch.dict(os.environ, deck, clear=True), patch("deck.tools.spawn", spawn), \
                patch("deck.system.start_group", start_group), inline_threads(), patch.dict(tools._admission, {"at": 0}):
            tools.wake(self.repo, "ab12-uuid", "ab12", pass_env=["PROJECT_FLAG", "GH_TOKEN"])
            tools.sessions(["PROJECT_FLAG"])
            tools.logs("ab12", ["PROJECT_FLAG"])
            tools.start_review(self.repo, result, "Review", "", "", pass_env=["PROJECT_FLAG"])
            tools.admission(90, 0, None, ["PROJECT_FLAG"])
            with self.assertRaises(OSError):
                tools.app_server_limits(pass_env=["PROJECT_FLAG"])
            with patch.dict(tools._codex, {"at": 0}), \
                    patch("deck.tools.app_server_limits", lambda **passed: codex_read.append(passed) or {}):
                tools.codex_limits(0, Path(self.temp.name) / "no-codex", pass_env=["PROJECT_FLAG"])
        commands = [command for command, _ in started]
        self.assertEqual(commands, [["claude", "daemon", "status"], ["claude", "stop"], ["claude", "--bg"], ["claude", "agents"],
                                    ["claude", "logs"], ["codex", "exec"], ["claude", "-p"], ["codex", "app-server"]])
        claude, codex = (tools.agent_env(agent, ["PROJECT_FLAG"], environ=deck) for agent in ("claude", "codex"))
        for command, env in started:
            self.assertEqual(env, claude if command[0] == "claude" else codex, command)
        self.assertNotIn("GH_TOKEN", claude)
        self.assertEqual((claude["PROJECT_FLAG"], codex["PROJECT_FLAG"], codex_read), ("1", "1", [{"pass_env": ["PROJECT_FLAG"]}]))

    def test_the_usage_probe_reaches_claude_through_a_proxy_a_project_passes(self):
        started = []
        spawn, _ = self.started_commands(started=started)
        deck = self.deck_environment(HTTPS_PROXY="http://proxy.invalid:3128")
        with patch.dict(os.environ, deck, clear=True), patch("deck.tools.spawn", spawn), patch.dict(tools._admission, {"at": 0}):
            tools.admission(90, 0, None, ["HTTPS_PROXY"])
        (command, env), = started
        self.assertEqual((command, env["HTTPS_PROXY"]), (["claude", "-p"], "http://proxy.invalid:3128"))
        self.assertFalse({"GH_TOKEN", "GITHUB_TOKEN", "GH_HOST"} & set(env))


class BypassTest(ToolsTest):
    """Claude Code starts no background session in bypassPermissions until its disclaimer has been accepted once, which
    its user settings record."""

    def test_a_refusal_for_the_disclaimer_holds_the_task_naming_the_one_command_that_accepts_it(self):
        said = ("`claude --bg --name` failed: --bg with bypassPermissions requires accepting the disclaimer first. "
                "Run `claude --dangerously-skip-permissions` once interactively.")
        with patch("deck.tools.check_supervisor"), patch("deck.tools.run", side_effect=tools.Hold(said)), \
                self.assertRaisesRegex(tools.Hold, r"^Claude Code starts no background session in bypassPermissions .*"
                                                   r"`claude --dangerously-skip-permissions`.*then Retry$"):
            tools.launch(self.repo, "deck-1", "Do it", "bypassPermissions")
        with patch("deck.tools.check_supervisor"), patch("deck.tools.run", side_effect=tools.Hold("`claude --bg` failed: other")), \
                self.assertRaisesRegex(tools.Hold, "^`claude --bg` failed: other$"):
            tools.launch(self.repo, "deck-1", "Do it", "bypassPermissions")

    def test_claude_s_user_settings_say_whether_the_disclaimer_was_accepted(self):
        home = Path(self.temp.name) / "claude-home"
        home.mkdir()
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}):
            self.assertFalse(tools.bypass_accepted())  # no settings file
            for text, accepted in (('{"skipDangerousModePermissionPrompt": true}', True),
                                   ('{"skipDangerousModePermissionPrompt": "true"}', False),
                                   ('{"model": "opus"}', False), ("[true]", False), ("{", False)):
                (home / "settings.json").write_text(text, encoding="utf-8")
                self.assertEqual(tools.bypass_accepted(), accepted, text)


class SupervisorTest(AgentEnvironmentTest):
    """Claude Code's supervisor, not the claude --bg that asks it, gives a background session its environment."""

    def launch(self, supervisor, running="pid:      4242\nuptime:   3m\n", pass_env=(), status_code=0, **deck):
        """Launch with Claude Code's supervisor running with the environment `supervisor`: a dict, or an
        OSError raised reading it. `claude daemon status` prints `running` and exits with `status_code`.
        Returns the commands run and the Hold, or None when it launched."""
        started, read = [], []
        spawn, _ = self.started_commands(running, started, status_code)

        def environment(pid):
            read.append(pid)
            if isinstance(supervisor, OSError):
                raise supervisor
            return supervisor
        held = None
        with patch.dict(os.environ, self.deck_environment(**deck), clear=True), patch("deck.tools.spawn", spawn), \
                patch("deck.system.environment", environment):
            try:
                tools.launch(self.repo, "deck-1", "Do it", "auto", pass_env=pass_env)
            except tools.Hold as error:
                held = str(error)
        self.assertEqual(read, [4242] if "pid:" in running else [])
        return [command for command, _ in started], held

    def test_a_supervisor_with_a_github_variable_holds_the_launch_and_names_only_the_variable(self):
        commands, held = self.launch({"PATH": "/bin", "GH_TOKEN": "gho_secret", "github_pat": "pat_secret", "HOME": "/h"})
        self.assertEqual(commands, [["claude", "daemon", "status"]])  # no claude --bg
        self.assertIn("carries GH_TOKEN, github_pat", held)
        self.assertIn(f"Run `{tools.SUPERVISOR_RESTART}`", held)
        self.assertNotIn("secret", held)

    def test_a_supervisor_without_the_decks_pass_env_value_holds_the_launch(self):
        deck = {"NODE_OPTIONS": "--max-old-space-size=4096", "HTTPS_PROXY": "http://proxy.invalid:3128"}
        names = ["NODE_OPTIONS", "HTTPS_PROXY", "UNSET", "GITHUB_TOKEN"]
        commands, held = self.launch({"PATH": "/bin", "HTTPS_PROXY": "http://other.invalid"}, pass_env=names, **deck)
        self.assertEqual(commands, [["claude", "daemon", "status"]])
        self.assertIn("lacks the deck's HTTPS_PROXY, NODE_OPTIONS", held)
        self.assertNotIn("UNSET", held)
        self.assertNotIn("other.invalid", held)
        commands, held = self.launch({"PATH": "/bin", **deck}, pass_env=names, **deck)  # one the deck started
        self.assertEqual((commands, held), ([["claude", "daemon", "status"], ["claude", "--bg"]], None))

    def test_with_no_supervisor_running_the_launch_goes_ahead_and_its_claude_bg_starts_one(self):
        commands, held = self.launch({}, running="not running\n")
        self.assertEqual((commands, held), ([["claude", "daemon", "status"], ["claude", "--bg"]], None))

    def test_a_daemon_status_that_says_not_running_and_exits_1_lets_the_launch_go_ahead(self):
        # Claude Code runs its supervisor on demand and ends it once idle; `claude daemon status` then
        # says so and exits 1, which is the usual state before a deck's first launch.
        printed = ("not running\n\nbg sessions:\n  sock dir:     /tmp/cc-daemon-501/x\n"
                   "  control.sock: unreachable (connect ENOENT /tmp/cc-daemon-501/x/control.sock)\n")
        commands, held = self.launch({}, running=printed, status_code=1)
        self.assertEqual((commands, held), ([["claude", "daemon", "status"], ["claude", "--bg"]], None))

    def test_any_other_daemon_status_failure_still_holds_the_launch(self):
        commands, held = self.launch({}, running="error: unknown command 'daemon'\n", status_code=1)
        self.assertEqual(commands, [["claude", "daemon", "status"]])
        self.assertIn("`claude daemon status` failed: error: unknown command 'daemon'", held)

    def test_a_supervisor_whose_environment_cannot_be_read_holds_the_launch(self):
        for supervisor, said in ((PermissionError(1, "Operation not permitted"), "[Errno 1] Operation not permitted"),
                                 ({}, "the system showed none")):
            commands, held = self.launch(supervisor)
            self.assertEqual(commands, [["claude", "daemon", "status"]])
            self.assertIn(f"supervisor (pid 4242), which every background session gets: {said}", held)

    def test_a_wake_checks_the_supervisor_before_it_stops_the_session(self):
        started = []
        spawn, _ = self.started_commands("pid: 4242\n", started)
        with patch.dict(os.environ, self.deck_environment(), clear=True), patch("deck.tools.spawn", spawn), \
                patch("deck.system.environment", lambda pid: {"PATH": "/bin", "GITHUB_TOKEN": "x"}), \
                self.assertRaisesRegex(tools.Hold, "carries GITHUB_TOKEN"):
            tools.wake(self.repo, "ab12-uuid", "ab12")
        self.assertEqual([command for command, _ in started], [["claude", "daemon", "status"]])

    def test_a_second_launch_and_a_wake_go_ahead_while_the_supervisor_the_deck_started_still_runs(self):
        """Claude Code keeps its supervisor until it is idle, so every launch after the first, and each answer, finds it
        running and reads its environment from the system."""
        script = "import time; print('up', flush=True); time.sleep(30)"
        with patch.dict(os.environ, {"PROJECT_FLAG": "1"}):
            supervisor = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True,
                                          env=tools.agent_env("claude", ["PROJECT_FLAG"]))
            try:
                supervisor.stdout.readline()
                started = []
                spawn, _ = self.started_commands(f"pid:      {supervisor.pid}\nuptime:   3m\n", started)
                with patch("deck.tools.spawn", spawn):
                    for name in ("deck-1", "deck-2"):
                        tools.launch(self.repo, name, "Do it", "auto", pass_env=["PROJECT_FLAG"])
                    tools.wake(self.repo, "ab12-uuid", "ab12", pass_env=["PROJECT_FLAG"])
            finally:
                supervisor.kill()
                supervisor.wait()
                supervisor.stdout.close()
        self.assertEqual([command for command, _ in started].count(["claude", "--bg"]), 3)

    def test_the_environment_of_a_process_of_ours_is_read_from_the_system(self):
        script = "import sys, time; print('up', flush=True); time.sleep(10)"
        # Windows's own variable, which Python there needs to start
        windows = {"SYSTEMROOT": os.environ["SYSTEMROOT"]} if WINDOWS else {}
        child = subprocess.Popen([sys.executable, "-c", script, "", "A=not-env"], stdout=subprocess.PIPE, text=True,
                                 env={"PATH": "/bin", "GH_TOKEN": "t", "EMPTY": "", "SPACED": "a b=c", **windows})
        try:
            child.stdout.readline()
            found = system.environment(child.pid)
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.assertEqual({name: found.get(name) for name in ("PATH", "GH_TOKEN", "EMPTY", "SPACED", "A")},
                         {"PATH": "/bin", "GH_TOKEN": "t", "EMPTY": "", "SPACED": "a b=c", "A": None})

    def test_a_32_bit_deck_reads_the_environment_of_a_64_bit_process(self):
        """A deck that runs under WOW64, a 32-bit Python on 64-bit Windows, reaches neither a 64-bit process's PEB
        nor memory past 4 GB with the calls for its own width: it reads them with ntdll's 64-bit calls."""
        peb, parameters, block = 0x7FF6_0000_1000, 0x7FF6_0000_2000, 0x7FF6_0000_3000
        text = "Path=C:\\bin\0SystemRoot=C:\\Windows\0=C:=C:\\x\0\0".encode("utf-16-le")
        memory = {peb + 0x20: parameters.to_bytes(8, sys.byteorder), parameters + 0x80: block.to_bytes(8, sys.byteorder),
                  parameters + 0x3F0: len(text).to_bytes(8, sys.byteorder), block: text}

        def query64(process, kind, buffer, size, done):
            ctypes.memmove(buffer, bytes(8) + peb.to_bytes(8, sys.byteorder), 16)
            return 0

        def read64(process, address, buffer, size, done):
            ctypes.memmove(buffer, memory[address][:size], size)
            return 0

        def wow64(process, found):
            found.contents.value = process == "deck"
            return 1
        windows = SimpleNamespace(OpenProcess=lambda *_: 42, CloseHandle=lambda _: 1, GetCurrentProcess=lambda: "deck",
                                  IsWow64Process=wow64, NtQueryInformationProcess=lambda *_: -1073741820,
                                  ReadProcessMemory=lambda *_: 0, NtWow64QueryInformationProcess64=query64,
                                  NtWow64ReadVirtualMemory64=read64)
        with patch("deck.system.kernel32", lambda: windows):
            self.assertEqual(system.windows_environment(1234), {"PATH": "C:\\bin", "SYSTEMROOT": "C:\\Windows"})


class SignInTest(ToolsTest):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(tools._signed_in, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def answers(self, *replies):
        """A spawn that answers each status command with the next (exit code, output), noting what it ran."""
        asked, replies = [], list(replies)

        def spawn(args, cwd=None, timeout=60, env=None, **output):
            asked.append((args, env))
            code, printed = replies.pop(0)
            if isinstance(code, BaseException):
                raise code
            return subprocess.CompletedProcess(args, code, printed, "")
        return asked, spawn

    def test_each_agent_says_it_is_signed_out_as_its_status_command_prints_it(self):
        signed_out = {"claude": (1, json.dumps({"loggedIn": False, "authMethod": "none"})), "codex": (1, "Not logged in\n")}
        for name, reply in signed_out.items():
            asked, spawn = self.answers(reply)
            deck = {"PATH": "/bin", "PROXY": "http://proxy", "CODEX_HOME": "/c", "GH_TOKEN": "gho_x"}
            with patch("deck.tools.spawn", spawn), patch.dict(os.environ, deck, clear=True):
                self.assertFalse(tools.signed_in(name, ("PROXY",)))
            # The environment a session of the agent gets: its own settings and pass_env, never GitHub's.
            own = {"CODEX_HOME": "/c"} if name == "codex" else {}
            self.assertEqual(asked, [(tools.AGENT_LOGIN[name][0], {"PATH": "/bin", "PROXY": "http://proxy", **own})])
        self.assertEqual(tools.AGENT_LOGIN["claude"][1], "claude auth login")
        self.assertEqual(tools.AGENT_LOGIN["codex"][1], "codex login")

    def test_a_status_the_deck_cannot_read_counts_as_signed_in_and_the_start_says_what_failed(self):
        for reply in ((0, json.dumps({"loggedIn": True})), (0, "Logged in using ChatGPT\n"), (1, "error: unknown command"),
                      (2, "not json"), (subprocess.TimeoutExpired("claude", 20), ""), (OSError("no such file"), "")):
            asked, spawn = self.answers(reply)
            with patch("deck.tools.spawn", spawn):
                self.assertTrue(tools.signed_in("claude"), reply)
            tools._signed_in.clear()
        asked, spawn = self.answers()
        with patch("deck.tools.spawn", spawn):
            self.assertTrue(tools.signed_in("aider"))  # no way known to read its sign-in
        self.assertEqual(asked, [])

    def test_a_sign_in_is_read_again_only_after_a_while_and_a_sign_out_every_time(self):
        asked, spawn = self.answers((1, "Not logged in"), (1, "Not logged in"), (0, "Logged in"))
        with patch("deck.tools.spawn", spawn), patch("deck.tools.time.time", lambda: 1000.0):
            self.assertFalse(tools.signed_in("codex"))
            self.assertFalse(tools.signed_in("codex"))  # the owner may have signed in since: asked again
            self.assertTrue(tools.signed_in("codex"))
            self.assertTrue(tools.signed_in("codex"))  # remembered
        self.assertEqual(len(asked), 3)
        asked, spawn = self.answers((1, "Not logged in"))
        with patch("deck.tools.spawn", spawn), patch("deck.tools.time.time", lambda: 1000.0 + tools.LOGIN_SECONDS + 1):
            self.assertFalse(tools.signed_in("codex"))
        self.assertEqual(len(asked), 1)


    def test_a_fresh_read_asks_again_and_sees_a_sign_out_since_a_sign_in(self):
        asked, spawn = self.answers((0, "Logged in"), (1, "Not logged in"))
        with patch("deck.tools.spawn", spawn), patch("deck.tools.time.time", lambda: 1000.0):
            self.assertTrue(tools.signed_in("codex"))
            self.assertFalse(tools.signed_in("codex", fresh=True))  # signed out since: a start reads it again
        self.assertEqual(len(asked), 2)


class VersionTest(ToolsTest):
    def setUp(self):
        super().setUp()
        for patcher in (patch.dict(tools._versions, clear=True), patch("deck.system.program", lambda name: f"/bin/{name}")):
            patcher.start()
            self.addCleanup(patcher.stop)

    def says(self, *replies):
        """A spawn that answers each `--version` with the next (exit code, output), noting what it ran."""
        asked, replies = [], list(replies)

        def spawn(args, cwd=None, timeout=60, env=None, **output):
            asked.append((args, env))
            code, printed = replies.pop(0)
            if isinstance(code, BaseException):
                raise code
            return subprocess.CompletedProcess(args, code, printed, "")
        return asked, patch("deck.tools.spawn", spawn)

    def test_each_agent_s_version_is_read_from_its_own_words_in_its_own_environment(self):
        for name, printed, version in (("claude", "2.1.355 (Claude Code)\n", "2.1.355"), ("codex", "codex-cli 0.171.0\n", "0.171.0"),
                                       ("copilot", "GitHub Copilot CLI 1.0.120.\nRun 'copilot update' to check for updates.\n", "1.0.120"),
                                       ("codex", "codex-cli 0.122.0-alpha.1\n", "0.122.0-alpha.1"),
                                       ("copilot", "GitHub Copilot CLI 1.0.104-0.\n", "1.0.104-0")):
            asked, spawn = self.says((0, printed))
            with spawn, patch.dict(os.environ, {"PATH": "/bin", "PROXY": "p", "GH_TOKEN": "gho_x"}, clear=True), \
                    patch("deck.system.startable", list):
                self.assertEqual(tools.version(name, ("PROXY",)), version)
            self.assertEqual(asked, [([name, "--version"], {"PATH": "/bin", "PROXY": "p"})])

    def test_a_version_that_cannot_be_read_is_empty_and_holds_nothing(self):
        for reply in ((0, ""), (0, "a token, no version"), (1, "1.0.1"), (OSError("no such file"), ""),
                      (subprocess.TimeoutExpired("copilot", 10), "")):
            tools._versions.clear()
            asked, spawn = self.says(reply)
            with self.subTest(reply), spawn:
                self.assertEqual(tools.outdated("copilot"), "")
                self.assertEqual(tools.outdated("copilot"), "")  # read once: a slow agent does not slow each pass
            self.assertEqual(len(asked), 1)

    def test_an_old_version_is_read_again_each_time_and_one_new_enough_once(self):
        least = tools.LEAST["copilot"]
        asked, spawn = self.says((0, "1.0.90"), (0, "1.0.90"), (0, least))
        with spawn, patch("deck.system.update_command", lambda name, path: f"update {name} at {path}"):
            for _ in range(2):
                self.assertEqual(tools.outdated("copilot"), f"`copilot` is 1.0.90, older than {least}, the least the deck needs. "
                                                            "Update it with `update copilot at /bin/copilot`, then Retry.")
            self.assertEqual([tools.outdated("copilot") for _ in range(3)], ["", "", ""])
        self.assertEqual(len(asked), 3)
        asked, spawn = self.says()
        with spawn:
            self.assertEqual(tools.outdated("aider"), "")  # the deck passes it nothing
        self.assertEqual(asked, [])

    def test_another_copy_put_at_the_agent_s_path_is_read_again(self):
        folder = Path(self.temp.name) / "agent"
        folder.mkdir()
        real, link = folder / "real", folder / "copilot"
        real.write_text("new", encoding="utf-8")
        try:
            link.symlink_to(real)
        except OSError:  # Windows without the right to make one
            link = real
        asked, spawn = self.says((0, tools.LEAST["copilot"]), (0, "1.0.90"))
        with spawn, patch("deck.system.program", lambda name: str(link)):
            self.assertEqual([tools.outdated("copilot") for _ in range(2)], ["", ""])
            self.assertEqual(len(asked), 1)
            other = folder / "other"
            other.write_text("old", encoding="utf-8")  # of the same size
            kept = real.stat()
            os.utime(other, ns=(kept.st_atime_ns, kept.st_mtime_ns))  # and time, as npm gives every file
            other.replace(real)
            self.assertIn("`copilot` is 1.0.90, older than", tools.outdated("copilot"))

    def test_another_native_program_behind_an_npm_package_s_script_is_read_again(self):
        # npm puts the package for the system inside the agent's own or beside it, and older ones held the program themselves.
        for place in ("@openai/codex/node_modules/@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin/bin/codex",
                      "@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/codex/codex.exe",
                      "@openai/codex/vendor/aarch64-apple-darwin/codex/codex"):
            with self.subTest(place), tempfile.TemporaryDirectory() as npm:
                tools._versions.clear()
                modules, link = Path(npm) / "lib" / "node_modules", Path(npm) / "codex"
                script, native = modules / "@openai/codex/bin/codex.js", modules / place
                for file in (script, native):
                    file.parent.mkdir(parents=True, exist_ok=True)
                    file.write_text("new", encoding="utf-8")
                try:
                    link.symlink_to(script)
                except OSError:  # Windows without the right to make one
                    link = script
                asked, spawn = self.says((0, tools.LEAST["codex"]), (0, "0.100.0"))
                with spawn, patch("deck.system.program", lambda name, link=link: str(link)):
                    self.assertEqual([tools.outdated("codex") for _ in range(2)], ["", ""])
                    self.assertEqual(len(asked), 1)
                    native.write_text("older", encoding="utf-8")
                    self.assertIn("`codex` is 0.100.0, older than", tools.outdated("codex"))

    def test_a_version_that_could_not_be_read_is_asked_for_again_after_a_while(self):
        asked, spawn = self.says((subprocess.TimeoutExpired("copilot", 10), ""), (0, "1.0.90"))
        with spawn:
            self.assertEqual([tools.outdated("copilot") for _ in range(2)], ["", ""])
            self.assertEqual(len(asked), 1)
            later = time.time() + tools.UNREAD_SECONDS + 1
            with patch("deck.tools.time.time", lambda: later):
                self.assertIn("`copilot` is 1.0.90, older than", tools.outdated("copilot"))

    def test_a_prerelease_of_the_least_version_is_older_than_it(self):
        for agent, least in tools.LEAST.items():
            release = [int(part) for part in least.split(".")]
            above = f"{release[0]}.{release[1]}.{release[2] + 1}-alpha.1"
            with self.subTest(agent):
                self.assertEqual([tools.older(agent, said) for said in (f"{least}-alpha.1", f"{least}-0", least, above)],
                                 [True, True, False, False])

    def test_versions_compare_as_numbers(self):
        self.assertTrue(tools.older("copilot", "1.0.90"))
        self.assertFalse(tools.older("copilot", "1.0.1000"))
        self.assertFalse(tools.older("copilot", ""))

    # Absolute folders with what PowerShell reads as syntax: a variable, an escape, and each quote it takes for ' or ".
    # And what cmd.exe fills in, even inside double quotes: %NAME%, and !NAME! where it was started with /v:on.
    ODD_HOME = str(Path(Path.cwd().anchor, "agents", "$HOME `n 100% !NAME! o'neil \u2018a\u2019 \u201cb\u201d"))
    ODD_BIN = str(Path(Path.cwd().anchor, "agents", "$(1+1) `t !PATH! bin"))

    def test_an_agent_is_updated_by_what_installed_it(self):
        links = r"C:\Users\me\AppData\Local\Microsoft\WinGet\Links"
        for name, path, command in (
                ("claude", "/opt/homebrew/Caskroom/claude-code@latest/2.1.9/claude", "brew upgrade claude-code@latest"),
                ("codex", "/opt/homebrew/Caskroom/codex/0.100.0/bin/codex", "brew upgrade codex"),
                ("copilot", "/opt/homebrew/Cellar/copilot-cli/1.0.9/bin/copilot", "brew upgrade copilot-cli"),
                ("copilot", rf"{links}\copilot.exe", "winget upgrade GitHub.Copilot"),
                ("claude", rf"{links}\claude.exe", "winget upgrade Anthropic.ClaudeCode"),
                ("claude", "/opt/agents/bin/claude", "claude update"),
                ("copilot", "/opt/homebrew/lib/node_modules/@github/copilot/npm-loader.js", "copilot update"),
                ("codex", "/opt/homebrew/lib/node_modules/@openai/codex/bin/codex.js", "npm install -g @openai/codex@latest"),
                # Codex's own installer keeps it under CODEX_HOME, wherever that is
                ("codex", "/opt/agents/.codex/packages/standalone/releases/0.100.0-aarch64-apple-darwin/bin/codex",
                 """powershell -ExecutionPolicy ByPass -c "Set-Item Env:CODEX_HOME '/opt/agents/.codex'; irm https://chatgpt.com/codex/install.ps1 | iex\""""
                 if system.WINDOWS else "curl -fsSL https://chatgpt.com/codex/install.sh | CODEX_HOME=/opt/agents/.codex sh"),
                ("codex", "/opt/agents/bin/codex", system.INSTALL["codex"]), ("copilot", None, "copilot update")):
            with self.subTest(name=name, path=path), patch("deck.system.os.path.realpath", lambda path: path):
                self.assertEqual(system.update_command(name, path), command)

    def test_codex_s_installer_is_told_the_home_and_the_folder_it_installed_to_where_they_are_not_its_defaults(self):
        root = Path(os.path.realpath(self.temp.name))
        plain, odd = root / ".codex", root / "agent's codex"
        release = "packages/standalone/releases/0.100.0/bin/codex"
        sh, ps = "curl -fsSL https://chatgpt.com/codex/install.sh | ", "irm https://chatgpt.com/codex/install.ps1 | iex"
        unix, windows = root / ".local/bin", root / "Local/Programs/OpenAI/Codex/bin"
        for on_windows, bin_, home, extra, command in (
                (False, unix, plain, {}, f"{sh}sh"),
                (False, unix, odd, {}, f"{sh}CODEX_HOME={shlex.quote(str(odd))} sh"),
                (False, root / "tools", odd, {}, f"{sh}CODEX_HOME={shlex.quote(str(odd))} CODEX_INSTALL_DIR={shlex.quote(str(root / 'tools'))} sh"),
                # A variable set for good would send the installer elsewhere than the default the copy is in.
                (False, unix, plain, {"CODEX_HOME": str(odd)}, f"{sh}CODEX_HOME={shlex.quote(str(plain))} sh"),
                # Started from the installer's own folder: where its link is cannot be told.
                (False, odd / "packages/standalone/current/bin", odd, {}, f"{sh}CODEX_HOME={shlex.quote(str(odd))} sh"),
                (True, windows, plain, {}, f'powershell -ExecutionPolicy ByPass -c "{ps}"'),
                (True, root / "tools", odd, {}, f"powershell -ExecutionPolicy ByPass -c \"Set-Item Env:CODEX_HOME ('{root}{os.sep}agent'+[char]39+'s codex'); "
                                                f"Set-Item Env:CODEX_INSTALL_DIR '{root / 'tools'}'; {ps}\"")):
            real = os.path.realpath
            leads = {str(bin_ / "codex"): str(home / release)}
            environment = {"HOME": str(root), "USERPROFILE": str(root), "LOCALAPPDATA": str(root / "Local"), **extra}
            with self.subTest(windows=on_windows, bin=bin_, home=home), patch.dict(os.environ, environment, clear=True), \
                    patch.object(system, "WINDOWS", on_windows), \
                    patch("deck.system.os.path.realpath", lambda path, leads=leads, real=real: leads.get(str(path)) or real(path)):
                self.assertEqual(system.update_command("codex", str(bin_ / "codex")), command)

    def test_codex_s_installer_is_told_the_whole_folder_of_a_command_found_through_a_relative_path_entry(self):
        root = Path(os.path.realpath(self.temp.name))
        home = root / "home"
        program = home / "packages/standalone/releases/0.100.0/bin/codex"
        program.parent.mkdir(parents=True)
        program.write_text("", encoding="utf-8")
        (root / "real").mkdir()
        try:
            (root / "tools").symlink_to(root / "real", target_is_directory=True)
            (root / "real/codex").symlink_to(program)
        except OSError as error:
            self.skipTest(f"no symbolic links here: {error}")
        with patch.object(system, "WINDOWS", False):
            with contextlib.chdir(root):
                command = system.update_command("codex", str(Path("tools/codex")))
            # The folder as PATH has it, not the one it leads to.
            self.assertIn(f"CODEX_INSTALL_DIR={shlex.quote(str(root / 'tools'))} ", command)
            # Found inside the installer's own folder, from that folder: where its link is cannot be told.
            with contextlib.chdir(home):
                command = system.update_command("codex", str(program.relative_to(home)))
        self.assertNotIn("CODEX_INSTALL_DIR", command)

    def test_codex_s_installer_is_told_the_whole_folder_of_a_command_on_another_windows_drive(self):
        root = Path(os.path.realpath(self.temp.name))
        # D:tools is a folder of the one the deck last had on D:, which only Windows knows. Path.absolute() leaves
        # such a path as it is on Python 3.11, so what Windows answers is given here for every Python.
        named, real = str(Path("D:tools/codex.exe")), os.path.abspath
        with patch.object(system, "WINDOWS", True), \
                patch("deck.system.os.path.abspath",
                      lambda path: str(root / "work/tools/codex.exe") if str(path) == named else real(path)):
            command = system.codex_installer(str(root / "home"), named)
        self.assertIn(f"Set-Item Env:CODEX_INSTALL_DIR {system.powershell_text(str(root / 'work/tools'))}; ", command)

    def test_the_windows_command_keeps_a_path_out_of_reach_of_the_shell_it_is_pasted_into(self):
        with patch.object(system, "WINDOWS", True):
            command = system.codex_installer(self.ODD_HOME, str(Path(self.ODD_BIN, "codex")))
        said = command.split('"')
        self.assertEqual(len(said), 3)
        self.assertNotRegex(said[1], "[$`%!\u2018-\u201e]")

    @unittest.skipUnless(shutil.which("powershell") or shutil.which("pwsh"), "needs PowerShell")
    def test_powershell_hands_codex_s_installer_a_path_with_its_own_syntax_unchanged(self):
        shell = "powershell" if shutil.which("powershell") else "pwsh"
        with patch.object(system, "WINDOWS", True):
            command = system.codex_installer(self.ODD_HOME, str(Path(self.ODD_BIN, "codex")))
        for name, path in (("CODEX_HOME", self.ODD_HOME), ("CODEX_INSTALL_DIR", self.ODD_BIN)):
            # In place of the installer, what prints the variable it would read, as bytes no console's encoding changes.
            shown = command.replace("irm https://chatgpt.com/codex/install.ps1 | iex",
                                    f"[Text.Encoding]::UTF8.GetBytes((Get-Item Env:{name}).Value) -join ','")
            self.assertNotEqual(shown, command)
            ran = subprocess.run([shell, "-NoProfile", "-Command", shown.replace("powershell", f"{shell} -NoProfile", 1)],
                                 capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
            with self.subTest(name):
                self.assertRegex(ran.stdout.strip(), r"^\d+(,\d+)*$", ran.stderr)
                self.assertEqual(bytes(map(int, ran.stdout.strip().split(","))).decode("utf-8"), path)

    def test_a_command_that_ends_on_an_option_the_deck_passed_says_to_update_the_agent(self):
        failed = "error: unknown option '--effort'"
        for args, said, held in (
                (["claude", "--bg", "--effort=high", "hello"], failed, r"^Claude does not know --effort: update it with `claude update`$"),
                (["codex", "exec", "--ephemeral", "x"], "error: unexpected argument '--ephemeral' found\n\nUsage: codex exec",
                 r"^Codex does not know --ephemeral: update it with `.+`$"),
                # An option the deck did not pass is one a command of the agent's own refused, and gh is no agent.
                (["codex", "exec", "x"], failed, r"^`codex exec x` failed: error: unknown option"),
                (["gh", "api", "--effort"], failed, r"^`gh api --effort` failed: error: unknown option")):
            _, spawn = self.says((1, said))
            with self.subTest(args), spawn, self.assertRaisesRegex(tools.Hold, held):
                tools.run(args)


def pairs(args):
    """Each argument of a command line with the one after it."""
    return [list(pair) for pair in itertools.pairwise(args)]


class ReviewTest(ToolsTest):
    def test_codex_gets_model_and_effort_on_the_command_line(self):
        captured = []
        with patch("deck.tools.run", lambda args, cwd=None, timeout=60, env=None: captured.append(args)), inline_threads():
            result = Path(self.temp.name) / "review.json"
            result.write_text("{}", encoding="utf-8")
            tools.start_review(self.repo, result, "Review", "gpt-6.2-sol", "high")
            tools.start_review(self.repo, result, "Review", "", "")
        with_effort, plain = captured
        self.assertEqual(with_effort[with_effort.index("-m") + 1], "gpt-6.2-sol")
        self.assertIn(["-c", 'model_reasoning_effort="high"'], pairs(with_effort))
        self.assertNotIn("-m", plain)
        self.assertNotIn("model_reasoning_effort", " ".join(map(str, plain)))

    def test_a_codex_review_waits_for_no_approval_no_one_can_give_and_stays_read_only(self):
        captured = []
        with patch("deck.tools.run", lambda args, cwd=None, timeout=60, env=None: captured.append(args)), inline_threads():
            tools.start_review(self.repo, Path(self.temp.name) / "review.json", "Review", "", "")
        args, = captured
        self.assertIn(["-c", 'approval_policy="never"'], pairs(args))
        self.assertIn(["-s", "read-only"], pairs(args))

    def test_a_line_break_a_windows_batch_launcher_cannot_take_holds_the_review_and_keeps_the_prompt_out(self):
        """cmd.exe cannot pass a line break on to a .cmd launcher that is not npm's own: the review holds with the
        reason in its error file, so it is not started again as one cut short, and the prompt is not quoted there."""
        bin_ = Path(self.temp.name) / "bin"
        bin_.mkdir()
        (bin_ / "codex.cmd").write_text('@"%~dp0codex.exe" %*\n', encoding="utf-8")
        result, spawned = Path(self.temp.name) / "review.json", []
        with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"PATH": str(bin_), "PATHEXT": ".exe;.cmd"}), \
                patch("deck.tools.spawn", lambda *args, **kwargs: spawned.append(args)), inline_threads():
            tools.start_review(self.repo, result, "Review\nthe secret plan", "", "")
        self.assertEqual((spawned, result.exists()), ([], False))
        error = result.with_suffix(".error").read_text(encoding="utf-8")
        self.assertIn("line break", error)
        self.assertIn(str(bin_ / "codex.cmd"), error)
        self.assertNotIn("secret plan", error)

    def test_a_review_that_wrote_nothing_leaves_an_error_and_no_result(self):
        result = Path(self.temp.name) / "review-1.json"

        def codex(writes):
            def run(args, cwd=None, timeout=60, env=None):
                partial = Path(args[args.index("-o") + 1])
                self.assertNotEqual(partial, result)  # Codex never writes the result file itself
                partial.write_text(writes, encoding="utf-8")  # Codex creates its output file when it starts
            return run
        with inline_threads(), patch("deck.tools.run", codex("")):
            tools.start_review(self.repo, result, "Review", "", "")  # finished, but wrote nothing
        self.assertFalse(result.exists())
        self.assertIn("without writing its findings", result.with_suffix(".error").read_text(encoding="utf-8"))
        approved = {"verdict": "APPROVED", "summary": "Fine.", "findings": []}
        with inline_threads(), patch("deck.tools.run", codex(json.dumps(approved))):
            tools.start_review(self.repo, result, "Review", "", "")
        self.assertEqual(json.loads(result.read_text(encoding="utf-8")), approved)
        self.assertFalse(result.with_suffix(".partial").exists())

    def test_review_errors_and_findings_keep_secrets_out(self):
        fake = REDACT_CASES["cases"][2]
        secret, shown = fake["text"], fake["redacted"]
        result = Path(self.temp.name) / "review-1.json"

        def refuse(*args, **kwargs):
            raise tools.Hold(f"codex said {secret}")
        with patch("deck.tools.run", refuse):
            tools.start_review(self.repo, result, "Review", "")
            for _ in range(100):
                if not tools.running(result):
                    break
                time.sleep(0.02)
        self.assertEqual(result.with_suffix(".error").read_text(encoding="utf-8"), f"codex said {shown}")
        # Findings that quote a secret: only the checked, redacted copy reaches disk, never Codex's own file.
        result.with_suffix(".error").unlink()
        quoted = {"verdict": "REVISE", "summary": f"It logs {secret}", "findings": [
            {"severity": "critical", "file": "a.py", "line": 3, "claim": f"Hardcodes {secret}", "why_it_matters": "Leaks", "fix": None}]}
        seen = []

        def codex(args, cwd=None, timeout=60, env=None):
            partial = Path(args[args.index("-o") + 1])
            seen.append(partial)
            partial.write_text(json.dumps(quoted), encoding="utf-8")
        with inline_threads(), patch("deck.tools.run", codex):
            tools.start_review(self.repo, result, "Review", "")
        self.assertNotIn(secret, result.read_text(encoding="utf-8"))
        self.assertTrue(private(result))
        self.assertEqual(tools.read_review(result)["findings"][0]["claim"], f"Hardcodes {shown}")
        self.assertFalse(seen[0].exists())
        # Findings that do not match the schema are not kept either: an .error says why, with no quote.
        result.unlink()
        quoted["extra"] = secret
        with inline_threads(), patch("deck.tools.run", codex):
            tools.start_review(self.repo, result, "Review", "")
        self.assertFalse(result.exists() or seen[1].exists())
        self.assertEqual(result.with_suffix(".error").read_text(encoding="utf-8"), "The review's findings do not match the schema")

    def test_findings_must_agree_with_their_verdict(self):
        result = Path(self.temp.name) / "review.json"
        warning = {"severity": "warning", "file": None, "line": None, "claim": "Wrong", "why_it_matters": "Breaks", "fix": None}
        for review, problem in (({"verdict": "APPROVED", "summary": "x", "findings": [warning]}, "disagree with its verdict"),
                                ({"verdict": "REVISE", "summary": "x", "findings": []}, "disagree with its verdict"),
                                ({"verdict": "MAYBE", "summary": "x", "findings": []}, "do not match the schema")):
            result.write_text(json.dumps(review), encoding="utf-8")
            with self.assertRaisesRegex(tools.Hold, problem):
                tools.read_review(result)
        result.write_text("{", encoding="utf-8")
        with self.assertRaisesRegex(tools.Hold, "not valid JSON"):
            tools.read_review(result)


class SandboxTest(ToolsTest):
    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_test_runner_records_exit_code_and_output(self):
        folder = Path(self.temp.name)
        for name, command, passed in (("ok", "python3 -c \"print('fine')\"", True),
                                      ("bad", "python3 -c 'import sys; sys.exit(3)'", False),
                                      ("missing", "no-such-command-xyz", False)):
            result = folder / f"{name}.json"
            tools.start_tests(folder, command, result)
            self.assertEqual(finished(result, 100)["passed"], passed, name)
        self.assertEqual(json.loads((folder / "ok.json").read_text(encoding="utf-8"))["output"], "fine\n")
        self.assertEqual(json.loads((folder / "bad.json").read_text(encoding="utf-8"))["code"], 3)

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_sandbox_reads_only_allowed_folders_under_home(self):
        home = Path(tempfile.mkdtemp(dir=self.temp.name))  # short path, so unix sockets fit
        for path, text in (("notes/private.txt", "private"), (".gitconfig", "[user]"), ("extra/data.txt", "data"),
                           (".ssh/id", "key"), (".cargo/registry/index", "crates"), (".cargo/credentials.toml", "token"),
                           (".config/git/credentials", "https://user:token@github.com"), ("tree/own.txt", "own")):
            (home / path).parent.mkdir(parents=True, exist_ok=True)
            (home / path).write_text(text, encoding="utf-8")
        tree = home / "tree"
        outside_socket = home / "s"
        probe = ("import os, socket, sys\n"
                 "home = sys.argv[1]\n"
                 "got = {}\n"
                 "for name, path in (('private', 'notes/private.txt'), ('gitconfig', '.gitconfig'), ('extra', 'extra/data.txt'),"
                 " ('ssh', '.ssh/id'), ('own', 'tree/own.txt'), ('cargo_registry', '.cargo/registry/index'),"
                 " ('cargo_token', '.cargo/credentials.toml'), ('git_credentials', '.config/git/credentials')):\n"
                 "    try: open(os.path.join(home, path)).read(); got[name] = True\n"
                 "    except OSError: got[name] = False\n"
                 "for name, path in (('socket_tree', 'tree/k'), ('socket_home', 's')):\n"
                 "    try:\n"
                 "        a = socket.socket(socket.AF_UNIX); a.bind(os.path.join(home, path)); a.listen()\n"
                 "        socket.socket(socket.AF_UNIX).connect(os.path.join(home, path)); got[name] = True\n"
                 "    except OSError: got[name] = False\n"
                 "print(sorted(k for k, v in got.items() if v))")
        result = home / "result.json"
        with patch.object(Path, "home", lambda: home):
            tools.start_tests(tree, f"python3 -c \"{probe}\" {home}", result, [home / "extra"])
            outcome = finished(result)
        self.assertEqual(outcome["output"].strip(), "['cargo_registry', 'extra', 'gitconfig', 'own', 'socket_tree']", outcome["output"])
        self.assertFalse(outside_socket.exists())

    def copilot_homes(self):
        """~/.copilot under a fake home, and a COPILOT_HOME outside it, each holding a config and a token."""
        home = Path(tempfile.mkdtemp(dir=self.temp.name)).resolve()
        moved = Path(self.temp.name).resolve() / "copilot-config"
        for folder in (home / ".copilot", moved):
            folder.mkdir(parents=True)
            (folder / "config.json").write_text('{"trusted_folders": []}', encoding="utf-8")
            (folder / "token").write_text("gho_secret", encoding="utf-8")
        (home / "notes.txt").write_text("notes", encoding="utf-8")
        return home, moved

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_test_code_cannot_read_copilots_config_or_credentials(self):
        # Even with the whole home folder and Copilot's moved folder opened to it, the test command reads
        # neither Copilot folder: they hold its sign-in and the folders it trusts.
        home, moved = self.copilot_homes()
        probe = ("import os, sys\n"
                 "got = []\n"
                 "for path in sys.argv[1:]:\n"
                 "    try: open(path).read(); got.append(os.path.basename(os.path.dirname(path)) + '/' + os.path.basename(path))\n"
                 "    except OSError: pass\n"
                 "print(got)")
        paths = [home / ".copilot/config.json", home / ".copilot/token", moved / "config.json", moved / "token",
                 home / "notes.txt"]
        result = home / "result.json"
        with patch.object(Path, "home", lambda: home), patch.dict(os.environ, {"COPILOT_HOME": str(moved)}):
            tools.start_tests(home, f"python3 -c \"{probe}\" " + " ".join(map(str, paths)), result, [moved])
            outcome = finished(result)
        self.assertEqual(outcome["output"].strip(), f"['{home.name}/notes.txt']", outcome["output"])

    def test_the_sandbox_profile_hides_copilots_folder_wherever_it_is(self):
        home, moved = self.copilot_homes()

        def hidden():
            """The two rules that deny the hidden folders; the first file-read rule denies the whole home."""
            denied = [line for line in tools.sandbox_profile([self.repo]).splitlines() if line.startswith("(deny file-read")]
            self.assertEqual(len(denied), 3, denied)
            return denied[1:]
        with patch.object(Path, "home", lambda: home):
            for line in hidden():
                self.assertIn(subpath(home / ".copilot"), line)
            with patch.dict(os.environ, {"COPILOT_HOME": str(moved)}):
                for line in hidden():
                    self.assertIn(subpath(moved), line)
                    self.assertIn(subpath(home / ".copilot"), line)  # an older login may still be there

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_test_runner_is_sandboxed(self):
        tree = Path(self.temp.name) / "tree"
        tree.mkdir()
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "token").write_text("secret", encoding="utf-8")
        outside = Path(self.temp.name) / "outside.txt"
        probe = ("import os, socket, sys, tempfile; "
                 "open('inside.txt', 'w').write('ok'); "
                 "open(os.path.join(tempfile.gettempdir(), 't'), 'w').write('ok'); "
                 "socket.socket().bind(('127.0.0.1', 0)); "
                 "failed = []\n"
                 "for name, act in (('write', lambda: open(sys.argv[1], 'w')), ('read', lambda: open(sys.argv[2]).read()),"
                 " ('net', lambda: socket.create_connection(('1.1.1.1', 53), timeout=3))):\n"
                 "    try: act(); failed.append(name)\n"
                 "    except OSError: pass\n"
                 "sys.exit(len(failed))")
        result = tree / "result.json"
        tools.start_tests(tree, f"python3 -c \"{probe}\" {outside} {config.HOME / 'token'}", result)
        outcome = finished(result)
        self.assertTrue(outcome["passed"], outcome["output"])
        self.assertEqual((tree / "inside.txt").read_text(encoding="utf-8"), "ok")
        self.assertFalse(outside.exists())

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_test_output_is_redacted_before_it_is_kept(self):
        tree = Path(self.temp.name) / "tree"
        tree.mkdir()
        fake = REDACT_CASES["cases"][2]
        result = tree / "result.json"
        tools.start_tests(tree, f"echo '{fake['text']}'", result)
        self.assertEqual(finished(result)["output"].strip(), fake["redacted"])

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_prepare_step_runs_in_the_sandbox_first(self):
        tree = Path(self.temp.name) / "tree"
        tree.mkdir()
        prepare = ("python3 -c \"import os; os.makedirs(os.environ['XDG_CACHE_HOME']); "
                   "open(os.environ['XDG_CACHE_HOME'] + '/pkg', 'w').write('fetched')\"")
        test = "python3 -c \"import os; print(open(os.environ['XDG_CACHE_HOME'] + '/pkg').read())\""
        for name, first, passed in (("ok", prepare, True), ("bad", "python3 -c 'import sys; sys.exit(4)'", False)):
            result = tree / f"{name}.json"
            tools.start_tests(tree, test, result, prepare=first)
            outcome = finished(result)
            self.assertEqual(outcome["passed"], passed, outcome["output"])
        self.assertEqual(json.loads((tree / "ok.json").read_text(encoding="utf-8"))["output"].strip(), "fetched")
        bad = json.loads((tree / "bad.json").read_text(encoding="utf-8"))
        self.assertEqual(bad["code"], 4)
        self.assertIn("failed before the tests ran", bad["output"])  # and the tests did not run
        self.assertNotIn("fetched", bad["output"])

    def test_a_prepare_step_lifts_only_the_network_rules(self):
        profile = tools.sandbox_profile(["/tmp/x"], network=True)
        self.assertNotIn("(deny network*)", profile)
        self.assertIn("(deny file-write*)", profile)  # only the network rules lift
        self.assertIn("(deny network*)", tools.sandbox_profile(["/tmp/x"]))
        self.assertIn('(literal "/usr/bin/osascript")', profile)  # what deck.system lists as ways out stays denied


class OutputFolderTest(ToolsTest):
    """What a run takes beside its command, and what it hands back from its output folder. The command here is a fake one
    that runs without the sandbox, which macOS does not nest and Windows does not have; the last test has it."""

    def run_probe(self, body, **options):
        """The result of a run whose command is the Python in `body`."""
        probe = fake_command(Path(self.temp.name) / "probe", f"#!{sys.executable}\nimport os, sys\nfrom pathlib import Path\n{body}")
        starts = f"{probe}.cmd" if WINDOWS else str(probe)
        result = Path(self.temp.name) / "result.json"
        result.unlink(missing_ok=True)
        # Windows starts no command without these, and a run there has no environment of its own yet.
        needed = {name: os.environ[name] for name in ("SYSTEMROOT", "COMSPEC", "PATHEXT") if WINDOWS and name in os.environ}
        self.rules = []  # the sandbox profile of each command the run started

        def sandboxed(profile, args):
            self.rules.append(profile)
            return system.startable([starts, *args[1:]])
        with patch.object(system, "sandboxed", sandboxed), \
                patch.object(tools, "TEST_ENV", tools.TEST_ENV | needed), inline_threads():
            tools.start_tests(self.repo, "probe", result, **options)
        return json.loads(result.read_text(encoding="utf-8")) if result.exists() else None

    @staticmethod
    def sizes(folder):
        return {path.name: path.stat().st_size for path in folder.iterdir()}

    def test_a_run_gets_an_extra_variable_and_hands_back_what_the_command_wrote(self):
        seen = {}

        def gather(folder):
            out = Path((self.repo / "where").read_text(encoding="utf-8"))
            seen.update(out=out, there=(out / "note.txt").is_file(), apart=not folder.is_relative_to(out.parent))
            return {"note": (folder / "note.txt").read_text(encoding="utf-8")}
        outcome = self.run_probe("out = os.environ['DECK_OUT']\n"
                                 "Path('where').write_text(out, encoding='utf-8')\n"
                                 "Path(out, 'note.txt').write_text(os.environ['EXTRA'], encoding='utf-8')\n"
                                 "sys.exit(3)", env={"EXTRA": "more"}, gather=gather)
        self.assertEqual(outcome["gathered"], {"note": "more"}, outcome["output"])
        self.assertEqual(outcome["left_out"], {"count": 0, "names": []})
        self.assertEqual((outcome["code"], outcome["passed"]), (3, False))  # a command that found something still hands it back
        self.assertTrue(seen["there"])  # the scratch folder was still there
        self.assertTrue(seen["apart"])  # what is read is a copy that nothing the command left running can change
        self.assertFalse(seen["out"].parent.exists())

    def test_without_gather_a_run_has_no_output_folder_and_its_result_is_as_it_was(self):
        outcome = self.run_probe("print(os.environ.get('DECK_OUT'), os.environ.get('EXTRA'))")
        self.assertEqual(outcome["output"].strip(), "None None")
        self.assertEqual(set(outcome), {"command", "passed", "code", "failed", "prepare", "attempts", "network",
                                        "seconds", "output"})

    def test_a_link_or_anything_but_a_plain_file_in_the_output_folder_is_named_and_not_read(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("not yours", encoding="utf-8")
        outcome = self.run_probe("out, outside = Path(os.environ['DECK_OUT']), Path(os.environ['OUTSIDE'])\n"
                                 "(out / 'plain').write_text('mine', encoding='utf-8')\n"
                                 "(out / 'folder').mkdir()\n"
                                 "(out / 'folder' / 'deeper').write_text('deeper', encoding='utf-8')\n"
                                 "(out / 'link').symlink_to(outside / 'secret.txt')\n"
                                 "(out / 'linked-folder').symlink_to(outside, target_is_directory=True)\n"
                                 "(out / 'hard').hardlink_to(outside / 'secret.txt')\n"
                                 "getattr(os, 'mkfifo', Path.touch)(out / 'pipe')\n",
                                 env={"OUTSIDE": str(outside)},
                                 gather=lambda folder: {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir()})
        left = ["folder", "hard", "link", "linked-folder"]
        if hasattr(os, "mkfifo"):
            left.append("pipe")
        else:
            self.assertEqual(outcome["gathered"].pop("pipe"), "")  # an empty file where there are no pipes
        self.assertEqual(outcome["gathered"], {"plain": "mine"}, outcome["output"])
        self.assertEqual(outcome["left_out"], {"count": len(left), "names": left})

    def test_an_output_folder_that_is_itself_a_link_is_not_read(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("not yours", encoding="utf-8")
        outcome = self.run_probe("out = Path(os.environ['DECK_OUT'])\nout.rmdir()\n"
                                 "out.symlink_to(os.environ['OUTSIDE'], target_is_directory=True)",
                                 env={"OUTSIDE": str(outside)}, gather=self.sizes)
        self.assertNotIn("gathered", outcome)
        self.assertEqual((outcome["code"], outcome["passed"]), (None, False))
        self.assertIn("Could not read what the command wrote to its output folder", outcome["output"])

    def test_files_past_the_count_or_the_size_are_named_and_not_read(self):
        outcome = self.run_probe("for number in range(21):\n"
                                 "    Path(os.environ['DECK_OUT'], f'{number:02}').write_bytes(b'x')", gather=self.sizes)
        self.assertEqual(outcome["gathered"], {f"{number:02}": 1 for number in range(20)}, outcome["output"])
        self.assertEqual(outcome["left_out"], {"count": 1, "names": ["20"]})
        # A file that does not fit is left out whole, as half of one says nothing; a smaller one after it is read.
        outcome = self.run_probe("for name, size in (('a', 3_000_000), ('b', 2_000_001), ('c', 2_000_000), ('d', 1)):\n"
                                 "    Path(os.environ['DECK_OUT'], name).write_bytes(b'x' * size)", gather=self.sizes)
        self.assertEqual(outcome["gathered"], {"a": 3_000_000, "c": 2_000_000}, outcome["output"])
        self.assertEqual(outcome["left_out"], {"count": 2, "names": ["b", "d"]})

    def test_every_entry_left_out_is_named_however_many_there_are(self):
        outcome = self.run_probe("for number in range(150):\n"
                                 "    Path(os.environ['DECK_OUT'], f'{number:03}').write_bytes(b'')", gather=self.sizes)
        self.assertEqual(outcome["left_out"], {"count": 130, "names": [f"{number:03}" for number in range(20, 150)]})

    def test_a_prepare_step_that_swaps_the_scratch_folder_for_a_link_moves_neither_the_rules_nor_what_is_read(self):
        # macOS's sandbox lets a command rename the very folder it may write to, and put a link in its place.
        outside = Path(self.temp.name) / "outside"
        (outside / "out").mkdir(parents=True)
        (outside / "out" / "secret.txt").write_text("not yours", encoding="utf-8")
        outcome = self.run_probe("scratch = Path(os.environ['TMPDIR'])\n"
                                 "if sys.argv[1:]:\n"
                                 "    scratch.rename('moved')\n"
                                 "    scratch.symlink_to(os.environ['OUTSIDE'], target_is_directory=True)\n"
                                 "    Path('link').write_text(str(scratch), encoding='utf-8')\n"
                                 "else:\n"
                                 "    Path('moved', 'out', 'a').write_text('mine', encoding='utf-8')",
                                 prepare="probe deps", env={"OUTSIDE": str(outside)}, gather=self.sizes)
        if WINDOWS:  # which lets no one rename a folder the deck holds open
            self.assertIn("`probe deps` failed before the tests ran", outcome["output"])
            self.assertIn("PermissionError", outcome["output"])
            self.assertEqual([path.name for path in outside.rglob("*")], ["out", "secret.txt"])
            return
        Path((self.repo / "link").read_text(encoding="utf-8")).unlink()
        first, second = self.rules
        self.assertIn("(deny network*)", second)
        self.assertNotIn(subpath(outside.resolve()), second)
        writes = [[line for line in rules.splitlines() if line.startswith("(allow file-write* ")] for rules in (first, second)]
        self.assertEqual(writes[0], writes[1])
        self.assertEqual([path.name for path in outside.rglob("*")], ["out", "secret.txt"])  # nor did the deck write there
        self.assertEqual(outcome["gathered"], {"a": 4}, outcome["output"])

    def test_a_command_finds_no_sandbox_rules_in_its_scratch_folder(self):
        outcome = self.run_probe("print(sorted(os.listdir(os.environ['TMPDIR'])))", gather=self.sizes)
        self.assertEqual(outcome["output"].strip(), "['out']")

    def test_a_run_that_gathers_is_refused_where_the_command_could_write_to_the_copy(self):
        within = self.repo / "kept"
        within.mkdir()
        link = Path(self.temp.name) / "link"
        link.symlink_to(within, target_is_directory=True)
        for folder in (self.repo, within, link):
            with self.subTest(folder.name), patch.object(tools, "spawn") as spawn:
                with self.assertRaisesRegex(tools.Hold, "could write to"):
                    tools.start_tests(self.repo, "probe", folder / "result.json", gather=self.sizes)
                spawn.assert_not_called()

    def test_a_run_that_gathers_is_refused_where_the_temporary_folder_is_in_the_worktree(self):
        inside = self.repo / "tmp"
        inside.mkdir()
        with patch.object(tempfile, "tempdir", str(inside)):
            with self.assertRaisesRegex(tools.Hold, "could write to"):
                self.run_probe("Path('ran').touch()", gather=self.sizes)
            self.assertEqual(self.run_probe("print('ran')")["output"].strip(), "ran")  # one that gathers nothing runs as before
        self.assertEqual(list(inside.iterdir()), [])

    def test_what_is_gathered_is_redacted_before_it_is_kept(self):
        fake = REDACT_CASES["cases"][2]
        outcome = self.run_probe("Path(os.environ['DECK_OUT'], 'a').write_text(os.environ['EXTRA'], encoding='utf-8')",
                                 env={"EXTRA": fake["text"]},
                                 gather=lambda folder: ({"text": (folder / "a").read_text(encoding="utf-8")},))
        self.assertEqual(outcome["gathered"], [{"text": fake["redacted"]}])

    def test_a_name_gathered_as_a_key_is_redacted_and_none_is_lost(self):
        fake = REDACT_CASES["cases"][3]
        outcome = self.run_probe("for end in 'AB':\n"
                                 "    Path(os.environ['DECK_OUT'], os.environ['EXTRA'] + end).write_bytes(b'x')",
                                 env={"EXTRA": fake["text"]}, gather=lambda folder: {"files": self.sizes(folder)})
        self.assertEqual(outcome["gathered"], {"files": {fake["redacted"]: 1, f"{fake['redacted']} (2)": 1}}, outcome["output"])

    def test_a_gather_that_fails_leaves_a_result_that_says_so(self):
        # With no result the deck would take the run for one cut short, and start it again without end.
        def refuses(folder):
            raise KeyError("runs")
        for gather in (refuses, lambda folder: object()):
            outcome = self.run_probe("print('ran')", gather=gather)
            self.assertNotIn("gathered", outcome)
            self.assertEqual((outcome["code"], outcome["passed"]), (None, False))
            self.assertRegex(outcome["output"], r"(?s)ran.*Could not read what the command wrote to its output folder: (Key|Type)Error")

    def test_a_variable_the_deck_sets_is_refused_and_nothing_runs(self):
        for name in ("PATH", "HOME", "USER", "LANG", "TMPDIR", "XDG_CACHE_HOME", "DECK_OUT", "Path"):
            with self.subTest(name), self.assertRaisesRegex(tools.Hold, f"sets {name} itself"):
                self.run_probe("Path('ran').touch()", env={"EXTRA": "fine", name: "/elsewhere"})
        self.assertEqual(list(self.repo.iterdir()), [])

    def test_a_deck_that_is_stopping_gathers_nothing_and_writes_no_result(self):
        gathered = []
        tools.STOPPING.set()
        self.assertIsNone(self.run_probe("print('ran')", gather=gathered.append))
        self.assertEqual(gathered, [])
        tools.STOPPING.clear()
        self.assertIsNone(self.run_probe("print('ran')", gather=lambda folder: tools.STOPPING.set()))  # stopped as it reads

    def test_a_prepare_step_that_fails_names_what_did_not_run_and_gathers_nothing(self):
        gathered = []
        outcome = self.run_probe("sys.exit(4 if sys.argv[1:] else 0)", prepare="probe deps", what="the lint command",
                                 gather=gathered.append)
        self.assertTrue(outcome["output"].startswith("`probe deps` failed before the lint command ran (exit code 4)."), outcome)
        self.assertEqual((gathered, "gathered" in outcome), ([], False))
        self.assertIn("failed before the tests ran", self.run_probe("sys.exit(4)", prepare="probe deps")["output"])

    # A prepare step, `probe deps`, that fails its first runs, as many as the file `fails` says; then the tests, `probe`.
    FLAKY = ("tries = Path(__file__).with_name('tries')\n"
             "if sys.argv[1:]:\n"
             "    tries.write_text(tries.read_text() + 'x' if tries.exists() else 'x')\n"
             "    print('prepare', len(tries.read_text()), 'getaddrinfo ENOTFOUND registry.example')\n"
             "    sys.exit(4 if len(tries.read_text()) <= int(Path(__file__).with_name('fails').read_text()) else 0)\n")

    def flaky(self, fails, body="print('ran')"):
        for name in ("tries", "fails"):
            (Path(self.temp.name) / name).unlink(missing_ok=True)
        (Path(self.temp.name) / "fails").write_text(str(fails), encoding="utf-8")
        outcome = self.run_probe(self.FLAKY + body, prepare="probe deps")
        return outcome, len((Path(self.temp.name) / "tries").read_text(encoding="utf-8"))

    def test_a_prepare_step_that_fails_runs_once_more_and_the_result_names_it_when_it_fails_again(self):
        outcome, tries = self.flaky(fails=9)
        self.assertEqual((tries, outcome["passed"], outcome["code"], outcome.get("failed"), outcome.get("prepare")),
                         (2, False, 4, "prepare", "probe deps"))
        self.assertIn("prepare 2 getaddrinfo", outcome["output"])
        self.assertEqual(outcome.get("attempts"), 2)
        self.assertNotIn("\nran", outcome["output"])  # the tests did not run
        outcome, tries = self.flaky(fails=1)
        self.assertEqual((tries, outcome["passed"], outcome.get("failed")), (2, True, ""))
        self.assertIn("\nran", outcome["output"])
        outcome, tries = self.flaky(fails=0)
        self.assertEqual((tries, outcome["passed"], outcome.get("failed")), (1, True, ""))

    def test_a_prepare_step_stopped_for_its_time_has_none_left_to_run_again(self):
        ran = []
        with patch.object(tools, "run_sandboxed", lambda *args: ran.append(args[0]) or (None, "Stopped after 1 seconds.")):
            outcome = self.run_probe("", prepare="probe deps", timeout=0)  # no time is left
        self.assertEqual((ran, outcome["passed"], outcome.get("failed"), outcome.get("attempts")),
                         (["probe deps"], False, "prepare", 1))

    def test_a_prepare_step_that_could_not_start_runs_once_more(self):
        spawn, started = tools.spawn, []

        def once_refused(*args, **options):
            started.append(args[0])
            if len(started) == 1:
                raise OSError("Resource temporarily unavailable")
            return spawn(*args, **options)

        with patch.object(tools, "spawn", once_refused):
            outcome = self.run_probe("print('ran', *sys.argv[1:])", prepare="probe deps")
        self.assertEqual((len(started), outcome["passed"], outcome.get("failed")), (3, True, ""))
        self.assertIn("Resource temporarily unavailable", outcome["output"])
        self.assertIn("\nran\n", outcome["output"])  # the tests ran

    def test_a_failed_command_s_output_is_searched_for_each_known_network_failure(self):
        for text, known in (("npm error getaddrinfo ENOTFOUND registry.npmjs.org", "ENOTFOUND"),
                            ("npm error getaddrinfo EAI_AGAIN registry.npmjs.org", "EAI_AGAIN"),
                            ("fatal: unable to access: Could not resolve host: github.com", "Could not resolve host"),
                            ("  Caused by: Failed to fetch: `https://pypi.org/simple/ruff/`", "Failed to fetch"),
                            ("TypeError: Failed to fetch", ""),  # a browser's words for any request that fails
                            ("AssertionError: 1 != 2", "")):
            with self.subTest(text=text):
                outcome = self.run_probe(f"print({text!r})\nsys.exit(1)")
                self.assertEqual((outcome["passed"], outcome.get("failed"), outcome.get("network")), (False, "command", known))
        outcome = self.run_probe("print('ENOTFOUND')")  # a run that passed did not need what it could not find
        self.assertEqual((outcome["passed"], outcome.get("failed"), outcome.get("network")), (True, "", ""))
        outcome = self.run_probe("print('ENOTFOUND')\nprint('x' * 60_000)\nsys.exit(1)")  # past what the result keeps
        self.assertEqual(outcome.get("network"), "ENOTFOUND")

    def test_what_a_prepare_step_printed_is_not_taken_for_the_command_s_own_failure(self):
        outcome, _ = self.flaky(fails=1, body="print('AssertionError')\nsys.exit(1)")
        self.assertIn("ENOTFOUND", outcome["output"])
        self.assertEqual((outcome.get("failed"), outcome.get("network")), ("command", ""))

    def test_whether_there_is_a_sandbox_is_what_decides_if_a_command_is_wrapped_in_one(self):
        for there in (True, False):
            with patch.object(system, "SANDBOX", there):
                self.assertIs(system.has_sandbox(), there)
        self.assertIs(system.has_sandbox(), not WINDOWS)

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_a_sandboxed_command_can_write_to_its_output_folder(self):
        result = Path(self.temp.name) / "result.json"
        probe = "import os; open(os.environ['DECK_OUT'] + '/a', 'w').write(os.environ['EXTRA'])"
        tools.start_tests(self.repo, f'python3 -c "{probe}"', result, env={"EXTRA": "more"},
                          gather=lambda folder: (folder / "a").read_text(encoding="utf-8"))
        outcome = finished(result)
        self.assertEqual(outcome.get("gathered"), "more", outcome["output"])

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_the_sandbox_refuses_a_write_through_a_link_put_in_place_of_the_scratch_folder(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        (self.repo / "first.py").write_text("import os, sys\nfrom pathlib import Path\n"
                                            "scratch = Path(os.environ['TMPDIR'])\nscratch.rename('moved')\n"
                                            "scratch.symlink_to(sys.argv[1])\n"
                                            "Path('link').write_text(str(scratch))\n", encoding="utf-8")
        (self.repo / "second.py").write_text("import os\nfrom pathlib import Path\n"
                                             "Path('moved', 'out', 'a').write_text('mine')\n"
                                             "try:\n    Path(os.environ['TMPDIR'], 'planted').write_text('mine')\n"
                                             "except PermissionError:\n    print('refused')\n", encoding="utf-8")
        result = Path(self.temp.name) / "result.json"
        tools.start_tests(self.repo, "python3 second.py", result, prepare=f"python3 first.py {outside}", gather=self.sizes)
        outcome = finished(result)
        Path((self.repo / "link").read_text(encoding="utf-8")).unlink()
        self.assertEqual((outcome["output"].strip(), outcome.get("gathered")), ("refused", {"a": 4}))
        self.assertEqual(list(outside.iterdir()), [])


class ClaudeQuotaTest(ToolsTest):
    @staticmethod
    def windows(five_hour, resets, read_at, weekly=20):
        """A Claude usage reading, as tools._admission keeps it, with the 5-hour and weekly windows."""
        return {"limits": [{"kind": "five_hour", "used": five_hour, "resets": resets},
                           {"kind": "seven_day", "used": weekly, "resets": read_at + 86400}],
                "read_at": read_at, "stale": False}

    def test_quota_reserve(self):
        def limits(used, end_hour):
            end = datetime(2026, 11, 21, end_hour, tzinfo=UTC).isoformat()
            return {"extra_usage": {"is_enabled": False}, "limits": [
                {"kind": kind, "percent": used, "resets_at": end} for kind in ("session", "weekly_all")]}
        now = datetime(2026, 11, 21, 12, tzinfo=UTC)
        for hour, end_hour, used, admitted in [(12, 16, 74, True), (12, 16, 75, False), (2, 7, 99, True),
                                                (5, 10, 75, False), (5, 7, 100, False)]:
            now = datetime(2026, 11, 21, hour, tzinfo=UTC)
            windows, hold = tools.quota(now, limits(used, end_hour), 75)
            self.assertEqual(hold is None, admitted, (hour, end_hour, used))
            self.assertEqual(len(windows), 2)
        noon = datetime(2026, 11, 21, 12, tzinfo=UTC)
        _, tonight = tools.quota(noon, limits(76, 23), 75)  # resets before 08:00: usable from 20:00
        self.assertEqual(tonight, "session window at 76% used; new work waits at 75% until it resets Sat 23:00, "
                                  "or from 20:00, because it resets before 08:00 and may then be used up")
        later = limits(76, 23)
        for row in later["limits"]:
            row["resets_at"] = datetime(2026, 11, 24, 9, tzinfo=UTC).isoformat()
        self.assertEqual(tools.quota(noon, later, 75)[1],
                         "session window at 76% used; new work waits at 75% until it resets Tue 09:00")
        with self.assertRaises(tools.Hold):
            tools.quota(now, limits(10, 4), 75)  # a window that already ended is a stale report
        with self.assertRaises(tools.Hold):
            tools.quota(now, limits(10, 16) | {"extra_usage": {"is_enabled": True}}, 75)

    def test_a_usage_report_without_a_session_window_holds_nothing(self):
        noon = datetime(2026, 12, 3, 12, tzinfo=UTC)
        weekly = {"kind": "weekly_all", "percent": 16, "resets_at": "2026-12-06T00:00:00+00:00", "is_active": False}
        scoped = {"kind": "weekly_scoped", "percent": 17, "resets_at": "2026-12-06T00:00:00+00:00",
                  "scope": {"model": {"display_name": "Fable"}}}
        limits = {"extra_usage": {"is_enabled": False}, "limits": [weekly, scoped]}
        rows, hold = tools.quota(noon, limits, 100)
        self.assertEqual(([row["kind"] for row in rows], hold), (["weekly_all", "weekly_scoped"], None))
        _, hold = tools.quota(noon, limits | {"limits": [weekly | {"percent": 100}, scoped]}, 100)
        self.assertIn("weekly_all window at 100% used", hold)  # the weekly window still holds work without it
        with self.assertRaises(tools.Hold) as refused:
            tools.quota(noon, limits | {"limits": [scoped]}, 100)
        self.assertIn("lacks its weekly window", str(refused.exception))

    def test_a_fresh_reading_with_room_in_every_window_wakes_a_limited_session(self):
        now = time.time()
        reading = self.windows(3, None, now)
        self.assertTrue(tools.has_room(reading, now - 60, now))
        self.assertFalse(tools.has_room(reading | {"read_at": now - 120}, now - 60, now))
        self.assertFalse(tools.has_room(reading | {"stale": True}, now - 60, now))
        self.assertFalse(tools.has_room(self.windows(100, now + 60, now), now - 60, now))
        self.assertTrue(tools.has_room(self.windows(100, now - 1, now), now - 60, now))

    def test_a_reading_without_a_five_hour_window_wakes_on_the_windows_it_has(self):
        now = time.time()

        def weekly(used, resets):
            return {"limits": [{"kind": "seven_day", "used": used, "resets": resets}], "read_at": now, "stale": False}
        self.assertTrue(tools.has_room(weekly(20, now + 86400), now - 60, now))
        self.assertFalse(tools.has_room(weekly(100, now + 86400), now - 60, now))
        self.assertTrue(tools.has_room(weekly(100, now - 1), now - 60, now))
        scoped = {"kind": "seven_day_fable", "used": 100, "resets": now + 86400}
        reading = weekly(20, now + 86400)
        self.assertFalse(tools.has_room(reading | {"limits": [*reading["limits"], scoped]}, now - 60, now))
        self.assertFalse(tools.has_room(reading | {"limits": []}, now - 60, now))  # no window read says nothing

    def test_claude_windows_are_normalized_and_kept_when_stale(self):
        noon = datetime(2026, 11, 21, 12, tzinfo=UTC)
        report = {"rate_limits": {"extra_usage": {"is_enabled": False}, "limits": [
            {"kind": "session", "percent": 5, "resets_at": "2026-11-21T15:00:00+00:00", "scope": None},
            {"kind": "weekly_all", "percent": 9, "resets_at": "2026-11-27T00:00:00+00:00", "scope": None},
            {"kind": "weekly_scoped", "percent": 0, "resets_at": None, "is_active": False,
             "scope": {"model": {"display_name": "Fable"}, "surface": None}},
            {"kind": "weekly_opus", "percent": 30, "resets_at": "2026-11-27T00:00:00+00:00"},
            {"kind": "weekly_scoped", "percent": 1, "scope": None},  # scoped to nothing it names: left out
            {"kind": "session", "percent": "lots"}]}}
        self.assertEqual(tools.claude_limits(report, 75, noon), [
            {"source": "claude", "kind": "five_hour", "model": None, "name": "5h", "used": 5, "limit": 75,
             "resets": datetime(2026, 11, 21, 15, tzinfo=UTC).timestamp()},
            {"source": "claude", "kind": "seven_day", "model": None, "name": "7d", "used": 9, "limit": 75,
             "resets": datetime(2026, 11, 27, tzinfo=UTC).timestamp()},
            {"source": "claude", "kind": "seven_day_fable", "model": "Fable", "name": "7d Fable", "used": 0, "limit": 75,
             "resets": None},
            {"source": "claude", "kind": "seven_day_opus", "model": "Opus", "name": "7d Opus", "used": 30, "limit": 75,
             "resets": datetime(2026, 11, 27, tzinfo=UTC).timestamp()}])
        # Read through /usage: a fresh report, then one Claude marks last-known, which keeps the windows, stale. A max_age
        # of -1 reads again each time: Windows' clock can give two calls the same time, which 0 would take as fresh.
        future = {"rate_limits": {"extra_usage": {"is_enabled": False}, "limits": [
            {"kind": kind, "percent": 20, "resets_at": "2099-01-01T00:00:00+00:00"} for kind in ("session", "weekly_all")]}}
        said = [json.dumps({"type": "system"}), json.dumps({"usage_report": future}),
                json.dumps({"type": "result", "is_error": False})]
        with patch("deck.tools.run", lambda args, *rest, **kw: "\n".join(said)):
            reading = tools.admission(75, -1)
            self.assertEqual(([row["kind"] for row in reading["limits"]], reading["stale"], reading["hold"]),
                             (["five_hour", "seven_day"], False, None))
            read_at = reading["read_at"]
            said[1] = json.dumps({"usage_report": future, "note": "last-known usage"})
            reading = tools.admission(75, -1)
            self.assertEqual((len(reading["limits"]), reading["stale"], reading["read_at"], reading["hold"]),
                             (2, True, read_at, "Fresh Claude usage unavailable"))

    def test_a_claude_reset_time_without_a_zone_is_left_out_and_reads_go_on(self):
        night = datetime(2026, 11, 21, 23, tzinfo=UTC)
        report = {"rate_limits": {"extra_usage": {"is_enabled": False}, "limits": [
            {"kind": "session", "percent": 5, "resets_at": "2026-11-22T03:00:00"},
            {"kind": "weekly_all", "percent": 9, "resets_at": "2026-11-27T00:00:00+00:00"}]}}
        self.assertEqual([row["kind"] for row in tools.claude_limits(report, 75, night)], ["seven_day"])
        said = "\n".join([json.dumps({"usage_report": report}), json.dumps({"type": "result", "is_error": False})])
        with patch("deck.tools.run", lambda args, *rest, **kw: said):
            reading = tools.admission(75, -1)  # no exception, at any hour
        self.assertEqual(([row["kind"] for row in reading["limits"]], reading["hold"]), (["seven_day"], "Claude usage report unavailable"))

    def test_a_changed_quota_policy_applies_to_a_reading_still_fresh(self):
        now = datetime.now().astimezone()
        report = {"rate_limits": {"extra_usage": {"is_enabled": False}, "limits": [
            {"kind": "session", "percent": 60, "resets_at": (now + timedelta(days=3)).isoformat()},
            {"kind": "weekly_all", "percent": 10, "resets_at": (now + timedelta(days=5)).isoformat()}]}}
        said = "\n".join([json.dumps({"usage_report": report}), json.dumps({"type": "result", "is_error": False})])
        probes = []

        def run(args, *rest, **kw):
            probes.append(args)
            return said
        with patch("deck.tools.run", run):
            self.assertIsNone(tools.admission(75, 300, None)["hold"])
            reading = tools.admission(50, 300, None)  # stop_at_percent lowered below what is used
        self.assertEqual(len(probes), 1)  # judged again from the same reading, not read again
        self.assertIn("session window at 60% used; new work waits at 50%", reading["hold"])
        self.assertEqual([row["limit"] for row in reading["limits"]], [50, 50])

    @unittest.skipIf(sys.platform == "win32", "POSIX process groups; test_windows checks Windows' Job Objects")
    def test_commands_start_in_a_process_group_of_their_own_through_deck_system(self):
        child = system.start_group(["sleep", "5"])
        self.addCleanup(lambda: (system.end_group(child.pid, signal.SIGKILL), child.wait()))
        self.assertEqual(os.getpgid(child.pid), child.pid)
        started, real = [], system.start_group

        def start_group(args, **options):
            started.append(args)
            return real(args, **options)
        with patch("deck.system.start_group", start_group):
            self.assertEqual(tools.run(["echo", "hi"]), "hi\n")
        self.assertEqual(started, [["echo", "hi"]])
        with patch("deck.system.start_group", side_effect=OSError("no codex")) as refused, self.assertRaises(OSError):
            tools.app_server_limits()  # refused before Codex starts
        self.assertEqual(refused.call_args.args[0], ["codex", "app-server"])

    @unittest.skipIf(NO_LATIN1, f"no {LATIN1} locale here")
    def test_commands_and_test_runs_read_utf8_whatever_the_locale(self):
        writes = f"{sys.executable} -c \"import sys; sys.stdout.buffer.write('\\u017c\\u00f3\\u0142w'.encode())\""
        script = textwrap.dedent(f"""
            import json, shlex, time
            from pathlib import Path
            from deck import system, tools
            system.sandboxed = lambda profile, args: args  # the decoding is under test here, not the sandbox
            result = Path({self.temp.name!r}) / "tests.json"
            tools.start_tests({str(self.repo)!r}, {writes!r}, result)
            while tools.running(result):
                time.sleep(.05)
            print(json.dumps([tools.run(shlex.split({writes!r})), json.loads(result.read_text(encoding="utf-8"))["output"]]))
            """)
        locale = {"LC_ALL": LATIN1, "LANG": LATIN1, "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0", "PYTHONPATH": str(ROOT)}
        printed = subprocess.run([sys.executable, "-c", script], env={**os.environ, **locale}, capture_output=True,
                                 check=True).stdout
        self.assertEqual(json.loads(printed), ["\u017c\u00f3\u0142w", "\u017c\u00f3\u0142w"])


class CodexQuotaTest(ToolsTest):
    def rollout(self, home, when, *rows, name="a"):
        day = datetime.fromtimestamp(when).astimezone()
        folder = home / "sessions" / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"rollout-{name}.jsonl"
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        os.utime(path, (when, when))
        return path

    @staticmethod
    def token_count(when, primary, secondary, limit_id="codex"):
        stamp = datetime.fromtimestamp(when, UTC).isoformat().replace("+00:00", "Z")
        return {"timestamp": stamp, "type": "event_msg", "payload": {"type": "token_count", "info": None, "rate_limits": {
            "limit_id": limit_id, "primary": primary, "secondary": secondary}}}

    def test_codex_limits_read_rollouts_in_both_forms_and_ask_the_app_server_when_stale(self):
        home, now = Path(self.temp.name) / "codex", time.time()
        resets = int(now) + 3600  # each read below has a max_age of -1, which reads again whatever the clock says
        # Today's Codex: resets_at. Padding past the tail read, a later bucket of another limit, a cut-off last line.
        newer = self.rollout(home, now - 60, {"type": "session_meta", "payload": {"pad": "x" * (tools.ROLLOUT_TAIL + 10)}},
                             self.token_count(now - 70, {"used_percent": 82.0, "window_minutes": 300, "resets_at": resets},
                                              {"used_percent": 21.0, "window_minutes": 10080, "resets_at": resets + 86400 * 5}),
                             self.token_count(now - 65, {"used_percent": 1.0, "window_minutes": 300, "resets_at": resets},
                                              None, limit_id="codex_other"))
        with newer.open("a", encoding="utf-8") as file:
            file.write('{"timestamp": "cut')
        # An older Codex: resets_in_seconds, counted from the event's own time.
        older = self.rollout(home, now - 600, self.token_count(now - 900, {"used_percent": 40, "window_minutes": 300,
                                                                          "resets_in_seconds": 1200},
                                                               {"used_percent": 10, "resets_in_seconds": 7200}), name="b")
        read_at, windows = tools.rollout_reading(older)
        self.assertAlmostEqual(read_at, now - 900, places=0)
        self.assertEqual([(row["kind"], row["used"], round(row["resets"] - read_at)) for row in windows],
                         [("five_hour", 40, 1200), ("seven_day", 10, 7200)])
        asked = []

        def probe():
            asked.append(True)
            raise tools.Hold("`codex app-server` sent no rate limits in 15 seconds")
        reading = tools.codex_limits(-1, home, probe)
        self.assertEqual(([(row["kind"], row["used"], row["resets"]) for row in reading["windows"]], reading["via"],
                          reading["stale"], asked),
                         ([("five_hour", 82.0, resets), ("seven_day", 21.0, resets + 86400 * 5)], "rollout", False, []))
        self.assertEqual(tools.codex_hold(75, now), f"Codex 5h window 82%, resets {datetime.fromtimestamp(resets).astimezone():%H:%M}")
        self.assertIsNone(tools.codex_hold(90, now))
        self.assertIsNone(tools.codex_hold(75, resets + 1))  # it has reset since
        # Older than 30 minutes: the app server is asked. A failed probe keeps the reading and marks it stale.
        os.utime(older, (now - 7200, now - 7200))
        newer.unlink()
        older.write_text(json.dumps(self.token_count(now - 7200, {"used_percent": 40, "window_minutes": 300,
                                                                   "resets_in_seconds": 100}, None)) + "\n", encoding="utf-8")
        with patch.dict(tools._codex, at=0, read_at=None, windows=[]):
            reading = tools.codex_limits(-1, home, probe)
            self.assertEqual((reading["via"], reading["stale"], reading["windows"][0]["used"], reading["error"], len(asked)),
                             ("rollout", True, 40, "`codex app-server` sent no rate limits in 15 seconds", 1))
            answer = {"rateLimits": {"limitId": "codex", "primary": {"usedPercent": 9, "windowDurationMins": 300, "resetsAt": resets},
                                     "secondary": {"usedPercent": 30, "windowDurationMins": 10080, "resetsAt": resets + 9}},
                      "rateLimitsByLimitId": None}
            reading = tools.codex_limits(-1, home, lambda: answer)
            self.assertEqual(([(row["kind"], row["used"]) for row in reading["windows"]], reading["via"], reading["stale"],
                              reading["error"]),
                             ([("five_hour", 9), ("seven_day", 30)], "app-server", False, ""))
            # The app server's reading is newer than any rollout, so the next pass keeps it.
            reading = tools.codex_limits(-1, home, probe)
            self.assertEqual((reading["via"], reading["windows"][0]["used"], reading["stale"]), ("app-server", 9, False))
        # Nothing at all: no windows, stale, and no hold.
        with patch.dict(tools._codex, at=0, read_at=None, windows=[]):
            reading = tools.codex_limits(-1, Path(self.temp.name) / "none", probe)
            self.assertEqual((reading["windows"], reading["stale"], tools.codex_hold(75)), ([], True, None))

    def test_reviews_wait_for_the_first_codex_reading(self):
        tools._codex["at"] = 0  # a deck that just started: nothing has read Codex yet
        self.assertEqual(tools.codex_hold(75), "Codex usage not read yet")

        def probe():
            raise tools.Hold("no answer")
        # The first read is tried and fails: the fallback is to hold nothing.
        with patch("deck.tools.rollout_limits", lambda *args: None):
            reading = tools.codex_limits(0, probe=probe)
        self.assertEqual((reading["windows"], reading["error"], tools.codex_hold(75)), ([], "no answer", None))

    def test_the_app_server_probe_speaks_its_json_rpc(self):
        bin_dir = Path(self.temp.name) / "bin"
        bin_dir.mkdir()
        log = Path(self.temp.name) / "said.jsonl"
        fake = bin_dir / "codex"
        fake_command(fake, f"""#!{sys.executable}
import json, sys, time
if sys.argv[1:] != ["app-server"]:
    sys.exit(2)
mode = open({str(log)!r} + ".mode").read()
for line in sys.stdin:
    message = json.loads(line)
    open({str(log)!r}, "a").write(line)
    if mode == "silent":
        continue
    if message.get("method") == "initialize":
        print(json.dumps({{"method": "remoteControl/status/changed", "params": {{}}}}))
        print(json.dumps({{"id": message["id"], "result": {{"userAgent": "fake", "codexHome": "/x", "platformFamily": "unix", "platformOs": "macos"}}}}), flush=True)
    elif message.get("method") == "account/rateLimits/read":
        print(json.dumps({{"id": message["id"], "result": {{"rateLimits": {{"primary": {{"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1}}}}}}}}), flush=True)
""")
        Path(f"{log}.mode").write_text("answer", encoding="utf-8")
        with patch.dict(os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}"):
            result = tools.app_server_limits(timeout=10)
            self.assertEqual(result, {"rateLimits": {"primary": {"usedPercent": 7, "windowDurationMins": 300, "resetsAt": 1}}})
            said = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]
            self.assertEqual([(row.get("id"), row["method"]) for row in said],
                             [(1, "initialize"), (None, "initialized"), (2, "account/rateLimits/read")])
            self.assertEqual(said[0]["params"]["clientInfo"]["name"], "finkydeck")
            self.assertEqual(tools.CHILDREN, {})
            Path(f"{log}.mode").write_text("silent", encoding="utf-8")
            began = time.monotonic()
            with self.assertRaises(tools.Hold) as silent:
                tools.app_server_limits(timeout=1)
            self.assertLess(time.monotonic() - began, 8)
            self.assertIn("sent no rate limits in 1 seconds", str(silent.exception))
            self.assertEqual(tools.CHILDREN, {})

    def test_the_newest_codex_reading_wins_over_the_newest_file(self):
        home, now = Path(self.temp.name) / "codex", time.time()
        resets = int(now) + 3600
        # Written to five seconds ago, but its last reading is ten minutes old.
        self.rollout(home, now - 5, self.token_count(now - 600, {"used_percent": 25, "window_minutes": 300, "resets_at": resets},
                                                     None), name="busy")
        self.rollout(home, now - 60, self.token_count(now - 60, {"used_percent": 90, "window_minutes": 300, "resets_at": resets},
                                                      None), name="fresh")
        # Written before either reading: never read.
        stale = self.rollout(home, now - 3000, self.token_count(now - 3000, {"used_percent": 1, "window_minutes": 300}, None),
                             name="old")
        stale.chmod(0)
        self.addCleanup(stale.chmod, 0o600)
        read_at, windows = tools.rollout_limits(home, now)
        self.assertEqual((round(read_at), windows[0]["used"]), (round(now - 60), 90))
