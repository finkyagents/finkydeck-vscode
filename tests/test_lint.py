"""The repository lints in scripts/: each runs against a throwaway git repository holding the case under test.

Names the public lint rejects are built from fragments, so this file passes that lint itself.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# A private name, lines crediting a tool and a sign-off, each split so no line here holds the whole text.
PRIVATE_NAME = "finky" + "-models"
TOOL_TRAILER = "Co-Authored-" + "By: Claude <noreply@example.com>"
SIGN_OFF = "Signed-off-" + "by: Test <test@example.com>"


class LintRepo(unittest.TestCase):
    """A fresh git repository with the lint scripts copied in, ignoring the user's git config."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo = Path(tmp.name)
        self.env = {
            **os.environ,
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Test",
            "GIT_AUTHOR_EMAIL": "test@example.com",
            "GIT_COMMITTER_NAME": "Test",
            "GIT_COMMITTER_EMAIL": "test@example.com",
        }
        self.git("init", "-q")
        (self.repo / "scripts").mkdir()
        for script in ("lint-public.sh", "lint-platform.sh", "lint-commits.sh"):
            shutil.copy(ROOT / "scripts" / script, self.repo / "scripts" / script)

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True)

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")

    def run_script(self, script, *args):
        return subprocess.run(
            ["sh", f"scripts/{script}", *args], cwd=self.repo, env=self.env, capture_output=True, text=True
        )


class PublicLintTest(LintRepo):
    def test_private_name_fails(self):
        self.write("README.md", f"Copied from {PRIVATE_NAME}.\n")
        result = self.run_script("lint-public.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("private names", result.stderr)

    def test_public_repository_name_passes(self):
        self.write("README.md", "See https://github.com/finkyagents/finkydeck-vscode.\n")
        result = self.run_script("lint-public.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_organization_name_alone_fails(self):
        self.write("README.md", "Made by finky" + "agents.\n")
        result = self.run_script("lint-public.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("organization name", result.stderr)


class PlatformLintTest(LintRepo):
    def test_platform_call_outside_system_module_fails(self):
        self.write("deck/locks.py", "import fcntl\n")
        result = self.run_script("lint-platform.sh")
        self.assertEqual(result.returncode, 1)
        self.assertIn("deck/locks.py", result.stdout)

    def test_each_platform_word_is_caught(self):
        for word in ("fcntl", "os.killpg", "os.setsid", "launchctl", "sandbox-exec", "os.fchdir", "os.O_NOFOLLOW"):
            with self.subTest(word=word):
                self.write("deck/run.py", f"x = {word!r}\n")
                self.assertEqual(self.run_script("lint-platform.sh").returncode, 1)

    def test_platform_calls_in_system_module_pass(self):
        self.write("deck/system.py", "import fcntl\nimport os\n\nos.killpg(0, 0)\n")
        self.write("deck/tasks.py", "from deck import system\nsetsid_like = 1\n")
        result = self.run_script("lint-platform.sh")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class CommitLintTest(LintRepo):
    def commit(self, message):
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def test_tool_co_author_fails(self):
        self.commit("Start")
        self.commit(f"Add a module\n\n{TOOL_TRAILER}")
        result = self.run_script("lint-commits.sh", "HEAD~1..HEAD")
        self.assertEqual(result.returncode, 1)
        self.assertIn("Add a module", result.stdout)

    def test_sign_off_passes(self):
        self.commit("Start")
        self.commit(f"Add a module\n\n{SIGN_OFF}")
        result = self.run_script("lint-commits.sh", "HEAD~1..HEAD")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_bad_range_fails(self):
        self.commit("Start")
        self.assertNotEqual(self.run_script("lint-commits.sh", "nosuchref..HEAD").returncode, 0)


class IgnoreTest(unittest.TestCase):
    def test_private_and_build_paths_are_ignored(self):
        paths = [
            ".claude/skills/x", ".agents/skills/x", "research_notes/x", "reports/x", "specs/x",
            ".claude/worktrees/x", ".venv/x", "deck/__pycache__/x.pyc", "vscode/node_modules/x",
        ]  # fmt: skip
        for path in paths:
            with self.subTest(path=path):
                result = subprocess.run(["git", "check-ignore", "-q", path], cwd=ROOT, check=False)
                self.assertEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
