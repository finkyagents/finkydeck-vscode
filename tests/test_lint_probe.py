"""scripts/lint_probe.py: the run that puts this repository's pinned linters through the deck's own test run."""

import functools
import io
import json
import shlex
import subprocess
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from deck import system, tools
from scripts import lint_probe as probe

TOKEN = "ghp_" + "a1B2" * 9



def result(uri, rule="unused-import", region=None, **more):
    place = {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": region or {"startLine": 1}}}
    return {"ruleId": rule, "level": "error", "locations": [place], "message": {"text": "unused"}} | more


def sarif(*results, rules=()):
    return {"version": "2.1.0", "runs": [{"results": list(results), "tool": {"driver": {
        "name": "ruff", "rules": [{"id": rule, "fullDescription": {"text": "long " * 200}} for rule in rules]}}}]}


class OutputTest(unittest.TestCase):
    def test_each_result_of_a_tool_is_described_by_the_fields_it_has(self):
        two = result("deck/a.py", "two", {"startLine": 3, "endLine": 4})
        two["locations"] *= 2
        rows = probe.fields("sarif", sarif(result("file:///work/a%20b.py"), two, result("", "none", locations=[])))
        self.assertEqual(rows, [
            "`unused-import` error, absolute percent-encoded URI, region startLine",
            "`two` error, relative URI, region startLine endLine, 2 locations",
            "`none` error, no location"])
        found = [{"messages": [{"ruleId": None, "severity": 2, "line": 1, "column": 2}]}, {"messages": []}]
        self.assertEqual(probe.fields("eslint", found), ["`None` severity 2, fields ruleId severity line column"])
        self.assertEqual(probe.fields("text", "a.js(3,6): error TS2339: no\nb\n"), ["2 lines"])

    def test_a_sample_names_no_folder_of_this_machine_and_keeps_only_what_its_results_need(self):
        output = sarif(result("file:///some%20one/tree/a.py", message={"text": f"in /some one/tree, not /some one/b {TOKEN}"}),
                       rules=("unused-import", "other"))
        folders = [("/some one/tree", "/work/tree"), ("/some one", "/work/home")]
        kept = probe.sample("sarif", output, folders)
        self.assertNotIn(TOKEN, kept)
        run = json.loads(kept)["runs"][0]
        self.assertIn("in /work/tree, not /work/home/b", run["results"][0]["message"]["text"])
        self.assertEqual([rule["id"] for rule in run["tool"]["driver"]["rules"]], ["unused-import"])
        self.assertLess(len(run["tool"]["driver"]["rules"][0]["fullDescription"]["text"]), 250)
        self.assertIn('"uri": "file:///work/tree/a.py"', kept)
        found = [{"filePath": "/some one/a.js", "messages": [{"line": 1}]}, {"filePath": "/b.js", "messages": []}]
        self.assertEqual([file["filePath"] for file in json.loads(probe.sample("eslint", found, folders))], ["/work/home/a.js"])


@unittest.skipUnless(system.SANDBOX, "Windows has no test sandbox")
class RunTest(unittest.TestCase):
    """The run through the deck's start_tests. macOS starts no sandbox inside another, so the sandbox's command
    line is left out here: only whether the deck asked for the network is written down."""

    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.repo, self.asked = self.folder / "repo", []
        self.repo.mkdir()
        (self.repo / ".gitignore").write_text(".claude/\n.venv/\n", encoding="utf-8")
        for args in (["init", "-q"], ["add", "-A"], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "one"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)

        def sandboxed(profile, args):
            rules = profile if isinstance(profile, str) else profile.read_text(encoding="utf-8")  # the text, or its file
            self.asked.append("(deny network*)" not in rules)
            return args
        self.enterContext(mock.patch.object(system, "sandboxed", sandboxed))
        self.enterContext(mock.patch.object(probe, "ROOT", self.repo))

    def case(self, command, prepare="", kind="text"):
        return probe.Case("one", f"sh -c {shlex.quote(command)}", prepare and f"sh -c {shlex.quote(prepare)}", kind)

    def test_prepare_and_the_command_are_timed_apart_and_the_command_s_stdout_kept_apart(self):
        case = self.case("echo '[]'; echo warned >&2", "sleep 0.2; echo fetched", "eslint")
        run = probe.run(case, self.repo)
        self.assertEqual(self.asked, [True, False], "only prepare gets the network")
        self.assertGreater(run.prepare, 0.2)
        self.assertLess(run.seconds, run.prepare)
        self.assertEqual((run.code, run.stdout, run.stderr), (0, "[]\n", "warned\n"))
        self.assertEqual(run.kept, "mixed", "the deck's result has prepare's words and stderr around the JSON")

    def test_the_deck_s_hold_on_the_output_is_called_cut_only_when_some_of_it_is_gone(self):
        long = "head -c 60000 /dev/zero | tr '\\0' 1"
        for prepare, command, kept in (
                ("", "echo 1", "alone"), ("", long, "cut"), (long, "echo 2", "mixed"),
                ("", "echo 1; yes 1 | head -n 30000 >&2", "cut"),  # the 1 that is kept is standard error's
                ("", f"echo {TOKEN}", "alone, redacted"), ("", f"echo {TOKEN}; echo 1 >&2", "mixed, redacted"),
                # The deck redacts all the output as one text, so a secret can begin in one part and end in the next.
                (f"{long}; printf ' token='", "echo a1b2c3d4", "mixed, redacted"),
                ("printf token=a1b2c3", "echo d4", "mixed, redacted"),
                ("", "printf token=a1b; printf 2c3d4 >&2", "mixed, redacted"),
                ("printf token=a1b", "printf 2c3d4 >&2", "mixed")):
            with self.subTest(prepare=prepare, command=command):
                self.assertEqual(probe.run(self.case(command, prepare), self.repo).kept, kept)

    def test_a_command_that_runs_out_of_time_keeps_its_seconds_and_prepare_is_not_blamed(self):
        case = self.case("echo begun; sleep 30", "true")
        with mock.patch.object(tools, "start_tests", functools.partial(tools.start_tests, timeout=1)):
            run = probe.run(case, self.repo)
        self.assertEqual((run.code, run.stdout), (None, "begun\n"))
        self.assertGreater(run.seconds or 0, 0.9)
        self.assertIn("ran out of time", probe.row(case, run))

    def test_from_a_linked_worktree_a_command_may_read_the_main_checkout_whose_git_folder_it_needs(self):
        linked = self.folder / "linked"
        subprocess.run(["git", "worktree", "add", "-q", linked], cwd=self.repo, check=True, capture_output=True)
        with mock.patch.object(probe, "ROOT", linked), mock.patch.object(tools, "sandbox_profile", return_value="") as made:
            probe.run(self.case("true"), linked)
        self.assertEqual(made.call_args.args[1], [self.repo])

    def test_a_prepare_that_fails_leaves_the_command_unrun_and_says_why(self):
        run = probe.run(self.case("echo never", "echo no cache >&2; exit 3"), self.repo)
        self.assertEqual((run.code, run.seconds, run.stdout), (3, None, ""))
        self.assertIn("no cache", run.stderr)
        self.assertIn("prepare failed", probe.row(self.case("x", "y"), run))

    def test_a_prepare_that_passes_the_second_time_is_not_taken_for_the_command(self):
        flaky = f"test -e {self.folder}/tried || {{ echo no cache; touch {self.folder}/tried; exit 3; }}; echo fetched"
        run = probe.run(self.case("echo ran", flaky), self.repo)
        self.assertEqual((run.code, run.stdout, run.kept), (0, "ran\n", "mixed"))

    def test_a_command_that_cannot_start_after_a_second_prepare_is_not_reported_as_run(self):
        flaky = f"test -e {self.folder}/tried || {{ echo no cache; touch {self.folder}/tried; exit 3; }}; echo fetched"
        case = probe.Case("one", "echo 'unclosed", f"sh -c {shlex.quote(flaky)}")
        run = probe.run(case, self.repo)
        self.assertEqual((run.code, run.seconds, run.stdout), (None, None, ""))
        self.assertIn("Could not run", run.stderr)
        self.assertIn("the command did not start", probe.row(case, run))

    def test_a_command_written_as_prepare_is_that_cannot_start_is_not_reported_as_run(self):
        spawn, asked = probe.tools.spawn, []

        def once(*args, **options):
            asked.append(args)
            if len(asked) > 1:
                raise OSError("no more processes")
            return spawn(*args, **options)

        case = self.case("echo ran", "echo ran")
        with mock.patch.object(probe.tools, "spawn", once):
            run = probe.run(case, self.repo)
        self.assertEqual((len(asked), run.code, run.seconds, run.stdout), (2, None, None, ""))
        self.assertIn("the command did not start", probe.row(case, run))

    def test_a_run_writes_the_table_the_samples_and_what_was_left_then_removes_its_worktree(self):
        clean = [self.case("mkdir .venv; touch .venv/x left.txt")]
        planted = [probe.Case("planted", "cat planted.py", "", "text"), self.case("pwd; echo $TMPDIR $HOME")]
        out = self.folder / "out"
        with mock.patch.multiple(probe, CLEAN=clean, PLANTED=planted, PLANTS={"planted.py": "import os\n"}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main([str(out)]), 0)
            with redirect_stderr(io.StringIO()):
                self.assertEqual(probe.main([str(out)]), 2, "a second run would leave the first one's samples in place")
        report = (out / "results.md").read_text(encoding="utf-8")
        for line in ("| one |", "?? left.txt", "!! .venv/"):
            self.assertIn(line, report)
        self.assertEqual((out / "planted.txt").read_text(encoding="utf-8"), "import os\n")
        self.assertRegex((out / "one.txt").read_text(encoding="utf-8"), r"^/work/tree\n/work/tmp/\S+ /work/home\n$")
        listed = subprocess.run(["git", "worktree", "list"], cwd=self.repo, capture_output=True, text=True, check=True).stdout
        self.assertEqual(len(listed.splitlines()), 1)
        self.assertFalse((self.repo / probe.TREE).exists())

    def test_a_command_that_swaps_the_worktree_s_git_entry_gets_no_program_run_outside_the_sandbox(self):
        ran, other = self.folder / "ran", self.folder / "other"
        case = self.case(f"git init -q {other} && git -C {other} config core.fsmonitor 'touch {ran}; false' "
                         f"&& echo 'gitdir: {other}/.git' > .git && touch left.txt")
        with mock.patch.multiple(probe, CLEAN=[case], PLANTED=[], PLANTS={}), redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main([str(self.folder / "out")]), 0)
        self.assertFalse(ran.exists())
        self.assertIn("?? left.txt", (self.folder / "out/results.md").read_text(encoding="utf-8"))

    def test_a_link_left_in_place_of_a_folder_stops_the_probe_before_it_writes_or_runs_through_it(self):
        (other := self.folder / "other").mkdir()
        for out, command in enumerate((f"ln -s {other} sub", f"mv $PWD {self.folder}/moved && ln -s {other} $PWD")):
            with self.subTest(command), redirect_stdout(io.StringIO()), self.assertRaises((SystemExit, OSError)), \
                    mock.patch.multiple(probe, CLEAN=[self.case(command)], PLANTED=[], PLANTS={"sub/planted.py": "x"}):
                probe.main([str(self.folder / str(out))])
            self.assertEqual(list(other.iterdir()), [])

    def test_where_the_sandbox_does_not_start_nothing_is_measured(self):
        with mock.patch.object(system, "sandboxed", lambda profile, args: ["sh", "-c", "echo refused >&2; exit 71"]), \
                redirect_stderr(io.StringIO()) as said:
            self.assertEqual(probe.main([str(self.folder / "out")]), 1)
        self.assertIn("refused", said.getvalue())
        self.assertFalse((self.folder / "out").exists())
