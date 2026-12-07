"""scripts/windows-probe.sh: the branch that runs the tests on Windows, made in a throwaway repository."""

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FILES = ("deck/__main__.py", "vscode/model.js", "scripts/windows-probe.sh", "scripts/windows-probe.yml")
DECK_GUARD = 'if sys.platform != "darwin":\n'
DECK_OPEN = 'if sys.platform not in ("darwin", "win32"):\n'
EXTENSION_GUARD = '  return platform === "darwin";\n'
EXTENSION_OPEN = '  return platform === "darwin" || platform === "win32";\n'


def copy_with_guards(source, dest):
    """Copy the probe's files from source to dest with both guards as main has them.

    On the probe's own branch the guards are already open, and the script refuses a guard it does not find,
    so the copy puts the guards back: the tests then behave the same on main and on that branch.
    """
    for name in FILES:
        text = (source / name).read_text(encoding="utf-8")
        text = text.replace(DECK_OPEN, DECK_GUARD).replace(EXTENSION_OPEN, EXTENSION_GUARD)
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        (dest / name).write_text(text, encoding="utf-8", newline="")


class ProbeRepo(unittest.TestCase):
    """A git repository on main holding the probe and the two guards, with a bare repository as origin."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name) / "repo"
        self.origin = Path(tmp.name) / "origin.git"
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        copy_with_guards(ROOT, self.repo)
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Start")
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], env=self.env, check=True)
        self.git("remote", "add", "origin", str(self.origin))

    def git(self, *args, cwd=None):
        return subprocess.run(
            ["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True, text=True
        ).stdout

    def probe(self, *args):
        return subprocess.run(
            ["sh", "scripts/windows-probe.sh", *args], cwd=self.repo, env=self.env, capture_output=True, text=True
        )

    def text(self, name):
        return (self.repo / name).read_text(encoding="utf-8")


class EditTest(ProbeRepo):
    def test_edit_opens_both_guards_and_adds_the_workflow(self):
        result = self.probe("edit")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DECK_OPEN, self.text("deck/__main__.py"))
        self.assertIn(EXTENSION_OPEN, self.text("vscode/model.js"))
        self.assertEqual(self.text(".github/workflows/windows-probe.yml"), self.text("scripts/windows-probe.yml"))
        changed = self.git("status", "--porcelain", "--untracked-files=all").split("\n")
        self.assertEqual(sorted(line[3:] for line in changed if line),
                         [".github/workflows/windows-probe.yml", "deck/__main__.py", "vscode/model.js"])

    def test_a_guard_that_moved_stops_before_any_edit(self):
        model = self.repo / "vscode/model.js"
        model.write_text(self.text("vscode/model.js").replace('platform === "darwin";', 'platform == "darwin";'),
                         encoding="utf-8")
        result = self.probe("edit")
        self.assertEqual(result.returncode, 1)
        self.assertIn("vscode/model.js", result.stderr)
        self.assertIn(DECK_GUARD, self.text("deck/__main__.py"))
        self.assertNotIn(DECK_OPEN, self.text("deck/__main__.py"))
        self.assertFalse((self.repo / ".github").exists())

    def test_a_copy_of_a_tree_with_the_guards_open_still_edits(self):
        self.assertEqual(self.probe("edit").returncode, 0)
        again = self.repo.parent / "again"
        copy_with_guards(self.repo, again)
        result = subprocess.run(["sh", "scripts/windows-probe.sh", "edit"], cwd=again, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DECK_OPEN, (again / "deck/__main__.py").read_text(encoding="utf-8"))
        self.assertIn(EXTENSION_OPEN, (again / "vscode/model.js").read_text(encoding="utf-8"))


class BranchTest(ProbeRepo):
    def test_push_makes_the_branch_on_origin_and_returns_to_main(self):
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("branch", "--show-current").strip(), "main")
        self.assertEqual(self.git("status", "--porcelain"), "")
        pushed = self.git("show", "windows-probe:deck/__main__.py", cwd=self.origin)
        self.assertIn(DECK_OPEN, pushed)
        self.assertIn(EXTENSION_OPEN, self.git("show", "windows-probe:vscode/model.js", cwd=self.origin))
        self.git("cat-file", "-e", "windows-probe:.github/workflows/windows-probe.yml", cwd=self.origin)

    def test_a_rejected_push_leaves_the_checkout_as_it_was_and_a_retry_works(self):
        hook = self.origin / "hooks/pre-receive"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        head = self.git("rev-parse", "HEAD")
        result = self.probe()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("branch", "--show-current").strip(), "main")
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git("branch", "--list", "windows-probe"), "")
        hook.unlink()
        result = self.probe()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DECK_OPEN, self.git("show", "windows-probe:deck/__main__.py", cwd=self.origin))

    def test_push_refuses_uncommitted_changes(self):
        (self.repo / "deck/__main__.py").write_text("# changed\n", encoding="utf-8")
        result = self.probe()
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.git("branch", "--list", "windows-probe"), "")

    def test_delete_removes_the_branch_here_and_on_origin(self):
        self.assertEqual(self.probe().returncode, 0)
        result = self.probe("delete")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("branch", "--list", "windows-probe"), "")
        self.assertEqual(self.git("branch", "--list", "windows-probe", cwd=self.origin), "")


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / "scripts/windows-probe.yml").read_text(encoding="utf-8")

    def test_it_runs_only_for_its_own_branch_and_on_windows(self):
        self.assertIn("  push:\n    branches: [windows-probe]\n", self.workflow)
        self.assertNotIn("pull_request", self.workflow)
        self.assertEqual(re.findall(r"runs-on: (\S+)", self.workflow), ["windows-latest", "windows-latest"])

    def test_a_failed_npm_install_is_logged_and_the_checks_it_blocked_are_recorded(self):
        extension = self.workflow[self.workflow.index("\n  extension:"):]
        install = re.search(r"- name: npm ci\n((?:        .*\n)+)", extension)
        self.assertIsNotNone(install)
        self.assertIn("id: install", install[1])
        self.assertIn("continue-on-error: true", install[1])
        self.assertIn("> install.log 2>&1", install[1])
        self.assertNotIn("      - run: npm ci", extension)
        skipped = re.search(r"if: steps\.install\.outcome == 'failure'\n        run: (.*)\n", extension)
        self.assertIsNotNone(skipped)
        for check in ("npm run check", "npm test", "npm run test:vscode"):
            self.assertIn(check, skipped[1])
        self.assertEqual(extension.count("if: steps.install.outcome == 'success'"), 3)

    def test_every_action_is_pinned_to_a_commit(self):
        uses = re.findall(r"uses: (\S+)", self.workflow)
        self.assertTrue(uses)
        for use in uses:
            self.assertRegex(use, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
