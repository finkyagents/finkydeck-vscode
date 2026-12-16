"""scripts/lint_probe.py: the run that puts this repository's pinned linters through the deck's own test run."""

import importlib.util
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

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("lint_probe", ROOT / "scripts/lint_probe.py")
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)


def result(uri, rule="unused-import", region=None, **more):
    place = {"physicalLocation": {"artifactLocation": {"uri": uri}, "region": region or {"startLine": 1}}}
    return {"ruleId": rule, "level": "error", "locations": [place], "message": {"text": "unused"}} | more


def sarif(*results, rules=()):
    return {"version": "2.1.0", "runs": [{"results": list(results), "tool": {"driver": {
        "name": "ruff", "rules": [{"id": rule, "fullDescription": {"text": "long " * 200}} for rule in rules]}}}]}


class OutputTest(unittest.TestCase):
    """What the probe says about a tool's output, and the sample of it that it keeps."""

    def test_each_sarif_result_gives_its_rule_level_uri_form_region_and_number_of_locations(self):
        two = result("deck/a.py", "two", {"startLine": 3, "endLine": 4})
        two["locations"] *= 2
        rows = probe.fields("sarif", sarif(result("file:///work/a%20b.py"), two, result("", "none", locations=[])))
        self.assertEqual(rows, [
            "`unused-import` error, absolute percent-encoded URI, region startLine",
            "`two` error, relative URI, region startLine endLine, 2 locations",
            "`none` error, no location"])

    def test_eslint_s_messages_and_a_text_tool_s_lines_are_described_too(self):
        found = [{"filePath": "/work/a.js", "messages": [{"ruleId": None, "severity": 2, "line": 1, "column": 2}]},
                 {"filePath": "/work/b.js", "messages": []}]
        self.assertEqual(probe.fields("eslint", found), ["`None` severity 2, fields ruleId severity line column"])
        self.assertEqual(probe.fields("text", "a.js(3,6): error TS2339: no\nb\n"), ["2 lines"])
        self.assertEqual(probe.fields("text", ""), ["0 lines"], "a lint that could not start prints nothing too")

    def test_a_sample_names_no_folder_of_this_machine_and_keeps_only_the_rules_its_results_name(self):
        tree = Path(tempfile.gettempdir()) / "some one" / "tree"
        token = "ghp_" + "a1B2" * 9
        output = sarif(result(tree.as_uri() + "/a.py", message={"text": f"in {tree} under {Path.home()}/x and {tempfile.gettempdir()}/y {token}"}),
                       rules=("unused-import", "other"))
        kept = probe.sample("sarif", output, tree)
        self.assertNotIn(token, kept)
        self.assertNotIn("some", kept)
        self.assertNotIn(str(Path.home()), kept)
        self.assertNotIn(tempfile.gettempdir(), kept)
        run = json.loads(kept)["runs"][0]
        self.assertEqual([rule["id"] for rule in run["tool"]["driver"]["rules"]], ["unused-import"])
        self.assertLess(len(run["tool"]["driver"]["rules"][0]["fullDescription"]["text"]), 250)
        self.assertEqual(run["results"][0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"],
                         "file:///work/tree/a.py")

    def test_an_eslint_sample_leaves_out_the_files_with_nothing_to_say(self):
        found = [{"filePath": "/some/a.js", "messages": [{"line": 1}]}, {"filePath": "/some/b.js", "messages": []}]
        kept = json.loads(probe.sample("eslint", found, Path("/some")))
        self.assertEqual([row["filePath"] for row in kept], ["/work/tree/a.js"])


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
        whole = tools.spawn
        run = probe.run(case, self.repo)
        self.assertIs(tools.spawn, whole)
        self.assertEqual(self.asked, [True, False], "only prepare gets the network")
        self.assertGreater(run.prepare, 0.2)
        self.assertLess(run.seconds, run.prepare)
        self.assertEqual((run.code, run.stdout, run.stderr), (0, "[]\n", "warned\n"))
        self.assertEqual(run.kept, "mixed", "the deck's result has prepare's words and stderr around the JSON")
        self.assertEqual(probe.run(self.case("echo '[]'", kind="eslint"), self.repo).kept, "alone")
        self.assertEqual(probe.run(self.case("head -c 60000 /dev/zero | tr '\\0' 1"), self.repo).kept, "cut")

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

    def test_a_run_writes_the_table_the_samples_and_what_was_left_then_removes_its_worktree(self):
        clean = [self.case("mkdir .venv; touch .venv/x left.txt")]
        planted = [probe.Case("planted", "cat planted.py", "", "text")]
        out = self.folder / "out"
        with mock.patch.multiple(probe, CLEAN=clean, PLANTED=planted, PLANTS={"planted.py": "import os\n"}), \
                redirect_stdout(io.StringIO()):
            self.assertEqual(probe.main([str(out)]), 0)
        report = (out / "results.md").read_text(encoding="utf-8")
        self.assertIn("| one |", report)
        self.assertIn("?? left.txt", report)
        self.assertIn("!! .venv/", report)
        self.assertEqual((out / "planted.txt").read_text(encoding="utf-8"), "import os\n")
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
        self.assertFalse((self.repo / probe.TREE).exists())

    def test_a_link_left_in_place_of_a_folder_stops_the_probe_before_it_writes_or_runs_through_it(self):
        (other := self.folder / "other").mkdir()
        for command in (f"ln -s {other} sub", f"mv $PWD {self.folder}/moved && ln -s {other} $PWD"):
            with self.subTest(command), redirect_stdout(io.StringIO()), self.assertRaises((SystemExit, OSError)), \
                    mock.patch.multiple(probe, CLEAN=[self.case(command)], PLANTED=[], PLANTS={"sub/planted.py": "x"}):
                probe.main([str(self.folder / "out")])
            self.assertEqual(list(other.iterdir()), [])

    def test_where_the_sandbox_does_not_start_nothing_is_measured(self):
        with mock.patch.object(system, "sandboxed", lambda profile, args: ["sh", "-c", "echo refused >&2; exit 71"]), \
                redirect_stderr(io.StringIO()) as said:
            self.assertEqual(probe.main([str(self.folder / "out")]), 1)
        self.assertIn("refused", said.getvalue())
        self.assertFalse((self.folder / "out").exists())
