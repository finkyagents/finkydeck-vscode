"""docs/first-task.md, run as a reader runs it: its commands make the starting repository it names, the baseline and the
example change pass as it says, and the names it gives to buttons, tabs and states are the ones the deck shows."""

import ast
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import WINDOWS
from test_docs import read
from test_tools import NESTED, finished

from deck import config, preflight, system, tasks, tools, web

PAGE = "docs/first-task.md"
TEST = "python3 -m unittest -v"
FILES = [".gitignore", "README.md", "slug.py", "test_slug.py"]


def blocks(heading):
    """The fenced blocks under a heading of level two, as (language, text). A line in a block may start with #."""
    found = re.search(rf"^## {re.escape(heading)}\n(.*?)(?=^## |\Z)", read(PAGE), re.MULTILINE | re.DOTALL)
    assert found is not None, heading
    return re.findall(r"^```(\w+)\n(.*?)^```$", found[1], re.MULTILINE | re.DOTALL)


def block(heading, language, number=0):
    return [text for kind, text in blocks(heading) if kind == language][number]


def prose():
    return " ".join(read(PAGE).split())


class FirstTaskTest(unittest.TestCase):
    def setUp(self):
        self.repo = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve() / "first-task"
        self.repo.mkdir()
        # The reader's own git settings decide none of this: no signing, no line-ending rule, a made-up name.
        own = {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}
        own |= {f"GIT_{who}_{what}": value for who in ("AUTHOR", "COMMITTER")
                for what, value in (("NAME", "first-task"), ("EMAIL", "first-task@example.invalid"))}
        self.enterContext(patch.dict(os.environ, own))

    def run_in(self, *command):
        done = subprocess.run(command, cwd=self.repo, capture_output=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout + done.stderr

    def start(self):
        """The starting repository, from the page's own files. They are read here and not by sh, which Windows lacks."""
        files = re.findall(r"^cat > (\S+) <<'EOF'\n(.*?)^EOF$", block("1. Make the starting repository", "sh", 1),
                           re.MULTILINE | re.DOTALL)
        self.assertEqual([name for name, _ in files], FILES)
        for name, text in files:
            (self.repo / name).write_text(text, encoding="utf-8", newline="\n")
        self.run_in("git", "init", "-q", "-b", "main")
        self.run_in("git", "add", *FILES)
        self.run_in("git", "commit", "-q", "-m", "Start")

    def change(self):
        """The page's example change, committed on the branch the deck would give the task."""
        self.start()
        self.run_in("git", "update-ref", "refs/remotes/origin/main", "main")
        self.run_in("git", "checkout", "-q", "-b", self.branch())
        patch_file = self.repo.parent / "example.diff"
        patch_file.write_text(block("5. Read the change", "diff"), encoding="utf-8", newline="\n")
        self.run_in("git", "apply", str(patch_file))
        self.run_in("git", "commit", "-q", "-a", "-m", "Example")

    def branch(self):
        title = re.search(r"\*\*Title\*\*: `([^`]+)`", read(PAGE))
        assert title is not None
        return f"{config.PROJECT['branch_prefix']}1-{tasks.slug(title[1])}"

    def unittest_run(self):
        return self.run_in(sys.executable, *shlex.split(TEST)[1:])

    def test_the_starting_files_have_the_tree_id_and_the_baseline_the_page_gives(self):
        self.start()
        shown = block("1. Make the starting repository", "text")
        self.assertIn(self.run_in("git", "rev-parse", "HEAD^{tree}").strip(), shown.splitlines())
        ran = re.sub(r"in \d+\.\d+s", "in 0.000s", self.unittest_run())
        self.assertIn("Ran 1 test in", ran)
        self.assertTrue(shown.endswith(ran), f"{shown}\n---\n{ran}")

    @unittest.skipIf(WINDOWS, "the page gives these commands for sh, and python3 is py there")
    def test_the_setup_commands_run_as_they_are_written(self):
        enter, make = (block("1. Make the starting repository", "sh", number) for number in (0, 1))
        self.assertEqual(enter, "mkdir first-task && cd first-task\n")
        shown = self.run_in("sh", "-ec", make)
        self.assertEqual(shown.splitlines()[0], block("1. Make the starting repository", "text").splitlines()[0])
        self.assertEqual(self.run_in("git", "ls-files").split(), FILES)

    def test_the_example_change_passes_and_leaves_slug_py_alone(self):
        self.change()
        self.assertRegex(self.unittest_run(), r"Ran 4 tests in .*\n\nOK\n")
        self.assertEqual(self.run_in("git", "diff", "--name-only", "main", "HEAD").split(), ["test_slug.py"])

    @unittest.skipIf(WINDOWS, "the page gives these commands for sh")
    def test_the_check_of_the_push_prints_one_commit_twice_only_once_the_push_arrived(self):
        make, push, verify = (block("1. Make the starting repository", "sh", number) for number in (1, 2, 3))
        self.run_in("sh", "-ec", make)
        remote = self.repo.parent / "remote.git"
        self.run_in("git", "init", "-q", "--bare", str(remote))
        address = "https://github.com/YOUR-ACCOUNT/first-task.git"
        self.assertIn(address, push)
        add, send = push.replace(address, shlex.quote(str(remote))).splitlines()
        self.run_in("sh", "-ec", add)
        commit = self.run_in("git", "rev-parse", "main").strip()
        self.assertEqual(self.run_in("sh", "-ec", verify).split(), [commit])
        self.run_in("sh", "-ec", send)
        self.assertEqual(self.run_in("sh", "-ec", verify).split(), [commit, commit, "refs/heads/main"])

    @unittest.skipIf(WINDOWS, "the page gives these commands for sh")
    def test_the_commands_that_inspect_the_branch_run_as_they_are_written(self):
        self.change()
        commands = block("5. Read the change", "sh")
        self.assertIn(f"branch={self.branch()}\n", commands)
        shown = self.run_in("sh", "-ec", commands)
        self.assertIn("test_slug.py", shown)
        said = "slug.py has no net committed changes since the merge base"
        self.assertTrue(shown.endswith(f"{said}\n"), shown)
        self.assertIn(f"The last line prints `{said}`", prose())

    @unittest.skipIf(WINDOWS, "the page gives these commands for sh")
    def test_an_edit_not_committed_is_left_to_changes_by_the_branch_commands(self):
        self.change()
        with (self.repo / "slug.py").open("a", encoding="utf-8") as file:
            file.write("# not committed\n")
        shown = self.run_in("sh", "-ec", block("5. Read the change", "sh"))
        self.assertNotIn("slug.py is unchanged", shown)
        self.assertIn("see only what is committed on the branch", prose())
        self.assertIn("**Changes** compares the worktree, with anything not committed", prose())

    def test_each_case_gives_what_the_page_says_and_the_example_asserts_it(self):
        self.start()
        scope = {}
        exec((self.repo / "slug.py").read_text(encoding="utf-8"), scope)
        cases = re.findall(r"^\| [^|]+ \| `slugify\((\"[^`]*\")\)` \| `(\"[^`]*\")` \|$", read(PAGE), re.MULTILINE)
        self.assertEqual(len(cases), 3)
        example = block("5. Read the change", "diff")
        for given, gives in cases:
            with self.subTest(given=given):
                self.assertEqual(scope["slugify"](ast.literal_eval(given)), ast.literal_eval(gives))
                self.assertIn(f"+        self.assertEqual(slugify({given}), {gives})\n", example)

    def test_the_prompt_names_the_three_cases_the_file_to_leave_and_the_command(self):
        prompt = block("3. Queue the task", "text")
        for words in ("an empty string", "leading and trailing spaces", "repeated separators",
                      "Do not change slug.py", f"`{TEST}`"):
            with self.subTest(words=words):
                self.assertIn(words, prompt)

    @unittest.skipIf(NESTED, "no sandbox-exec here, or already inside a sandbox")
    def test_the_deck_s_own_run_of_the_example_passes_in_its_sandbox(self):
        self.change()
        result = self.repo.parent / "tests-1.json"
        tools.start_tests(self.repo, TEST, result, [self.repo])
        run = finished(result)
        self.assertEqual((run["passed"], run["code"], run["command"]), (True, 0, TEST), run["output"])


class FirstTaskWordsTest(unittest.TestCase):
    """What the page says the reader sees is what the deck and the extension show."""

    def test_each_button_and_tab_it_names_is_there(self):
        text, shown = prose(), read("vscode/model.js") + read("vscode/form.js") + read("vscode/media/panel.js")
        for label in ("Accept: open pull request", "Merge pull request", "Send back for another round",
                      "Reject, keep branch", "Retry", "Open worktree in new window…", "Changes", "Tests", "Attempts",
                      "Report", "Workflow", "Title", "What should the agent do?", "Add to queue",
                      "Create ticket and queue development"):
            with self.subTest(label=label):
                self.assertIn(f"**{label}**", text)
                self.assertIn(label, shown)
        self.assertIn("The deck kept no output of this run.", text)
        self.assertIn("The deck kept no output of this run.", shown)
        for state in ("queued", "working", "testing", "reviewing"):
            self.assertIn(f"*{tasks.LABELS[state].format(reviewer='Codex')}*", text)
        reviewer = config.SETTINGS[("project", "reviewer.agent")]
        self.assertIn(f"**{reviewer.empty}**", text)

    def test_ready_reads_the_same_with_no_test_run_as_the_page_warns(self):
        task = {"round": 1, "project": "first-task", "state": "ready"}
        passed = {"tests": {"passed": True, "round": 1, "seconds": 1}}
        self.assertEqual(web.ready_status(task), web.ready_status(task | passed))
        failed = {"tests": {"passed": False, "round": 1, "seconds": 1}}
        for line in (web.ready_status(task)[1], web.ready_status(task | failed)[1]):
            self.assertIn(f"*{line}*", prose())

    def test_it_marks_what_windows_and_linux_do_not_run(self):
        project = config.PROJECT | {"test": TEST}
        with patch.object(system, "SANDBOX", False):
            self.assertIsNotNone(preflight.sandbox_check("first-task", project))
            self.assertIsNone(preflight.sandbox_check("first-task", config.PROJECT))
        text = prose()
        self.assertRegex(text, r"\| Windows \| \*\*Not supported\*\*: [^|]*no test sandbox")
        self.assertRegex(text, r"\| Linux and WSL \| \*\*Not supported\*\*")

    def test_git_is_set_up_before_the_starting_commands(self):
        before = read(PAGE).split("cat > .gitignore")[0]
        for words in ("git config --global user.name", "git config --global user.email", "gh auth setup-git"):
            with self.subTest(words=words):
                self.assertIn(words, before)
        self.assertIn("Do not add the project until", prose())

    def test_it_does_not_send_the_reader_into_a_trusted_worktree(self):
        text = prose()
        self.assertNotIn("Keep that window in Restricted Mode", text)
        self.assertIn("VS Code trusts a folder inside a trusted one too", text)
        self.assertIn("do not use it in this walkthrough", text)

    def test_windows_has_its_own_rule_for_being_done(self):
        done = " ".join(read(PAGE).split("\n## 6. Stop here\n")[1].split("\n## ")[0].split())
        self.assertRegex(done, r"On Windows[^.]*`py -m unittest -v`[^.]*`OK`")
        self.assertIn("in place of the **Tests** line", done)

    def test_it_stops_before_a_pull_request(self):
        text = read(PAGE)
        self.assertLess(text.index("\n## 6. Stop here\n"), text.index("\n## What each button does\n"))
        self.assertNotIn("/blob/main/", text)
        self.assertNotIn("/tree/main/", text)


if __name__ == "__main__":
    unittest.main()
