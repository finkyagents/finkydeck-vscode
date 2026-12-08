"""scripts/agent-probe.sh, scripts/agent-probe.yml and scripts/agent_probe.py: the run that starts each agent's
command line the way the deck does, on a hosted Windows runner, in a repository other than this one."""

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("agent_probe", ROOT / "scripts/agent_probe.py")
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
SECRETS = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COPILOT_GITHUB_TOKEN"}
KEY = "probe-secret-value-1234567890"  # no known secret shape: only its value in the environment gives it away

# Codex as far as the probe uses it: a key sign-in that writes a file under the home folder, a JSONL turn and
# a review written where -o says. It prints the key on every channel it has.
FAKE_CODEX = """#!/bin/sh
case "$1" in
  --version) echo "codex-cli 9.9.9" ;;
  login)
    if [ "$2" = status ]; then echo "Logged in using an API key"; exit 0; fi
    mkdir -p "$HOME/.codex"; cat > "$HOME/.codex/auth.json" ;;
  exec)
    echo "using $OPENAI_API_KEY" >&2
    out=""; previous=""
    for arg; do [ "$previous" = "-o" ] && out=$arg; previous=$arg; done
    if [ -n "$out" ]; then
      printf '{"verdict":"REVISE","summary":"%s","findings":[{"severity":"warning","file":"probe.txt","line":1,"claim":"c","why_it_matters":"w","fix":null}]}' "$OPENAI_API_KEY" > "$out"
    else
      echo '{"type":"thread.started"}'; echo "{\\"type\\":\\"turn.completed\\",\\"said\\":\\"$OPENAI_API_KEY\\"}"; echo "not json"
    fi ;;
esac
"""


class CleanTest(unittest.TestCase):
    def test_the_secret_values_of_the_environment_and_known_shapes_are_redacted(self):
        env = {"OPENAI_API_KEY": KEY, "ANTHROPIC_API_KEY": ""}
        text = probe.clean(f"key {KEY} and ghp_{'a' * 36}", env)
        self.assertNotIn(KEY, text)
        self.assertNotIn("ghp_", text)
        self.assertIn("key «redacted:", text)


class EventsTest(unittest.TestCase):
    def test_counts_each_event_type_and_the_lines_that_are_not_json(self):
        out = '{"type":"a"}\n{"type":"b","x":1}\n\n{"type":"a"}\nplain words\n[1]\n'
        self.assertEqual(probe.events_of(out), {"lines": 5, "not_json": 1, "types": {"a": 2, "b": 1, "?": 1}})


class TreeTest(unittest.TestCase):
    def test_descendants_follow_parents_and_leave_out_the_rest(self):
        table = [(1, 0, "root"), (10, 1, "copilot"), (11, 10, "node"), (12, 11, "ping"), (20, 0, "other")]
        self.assertEqual(probe.descendants(table, 10), {10, 11, 12})

    def test_a_parent_id_reused_by_its_own_child_does_not_loop(self):
        self.assertEqual(probe.descendants([(5, 6, "a"), (6, 5, "b")], 5), {5, 6})


class WrittenTest(unittest.TestCase):
    def test_lists_files_changed_since_a_time_under_each_root_skipping_folders_named(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            old = home / "old.txt"
            old.write_text("x", encoding="utf-8")
            os.utime(old, (time.time() - 100, time.time() - 100))
            since = time.time() - 10
            for name in (".codex/auth.json", "work/out.json"):
                (home / name).parent.mkdir(parents=True, exist_ok=True)
                (home / name).write_text("x", encoding="utf-8")
            found = probe.written({"HOME": home}, since, skip=[home / "work"])
        self.assertEqual(found, ["HOME/.codex/auth.json"])


class WorkerTest(unittest.TestCase):
    def test_a_failed_turn_keeps_no_part_of_a_key_its_error_is_cut_through(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex = Path(tmp) / "codex"
            codex.write_text(f"#!/bin/sh\necho \"x{KEY}$(printf '%0290d' 0)\" >&2\nexit 1\n", encoding="utf-8")
            codex.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}):
                facts = probe.worker("codex", {**os.environ, "OPENAI_API_KEY": KEY}, Path(tmp))
        self.assertEqual(facts["exit"], 1)
        self.assertNotIn(KEY[-8:], facts["stderr"])


class RunTest(unittest.TestCase):
    """The whole probe against a fake Codex: what it writes down, and that no secret is in it."""

    def test_codex_steps_are_written_down_without_its_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            (tmp / "bin/codex").write_text(FAKE_CODEX, encoding="utf-8")
            (tmp / "bin/codex").chmod(0o755)
            (tmp / "home").mkdir()
            env = {"PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp / "home"),
                   "OPENAI_API_KEY": KEY, "FINKYDECK_HOME": str(tmp / "deck"),
                   "TMPDIR": os.environ.get("TMPDIR", tempfile.gettempdir())}
            done = subprocess.run([sys.executable, str(ROOT / "scripts/agent_probe.py"), "codex", str(tmp / "out")],
                                  env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            written = (tmp / "out/codex.json").read_text(encoding="utf-8")
        for text in (written, done.stdout, done.stderr):
            self.assertNotIn(KEY, text)
        steps = json.loads(written)["steps"]
        self.assertTrue(steps["found"]["path"].endswith("codex"))
        self.assertEqual(steps["found"]["version"], "codex-cli 9.9.9")
        self.assertTrue(steps["signin"]["signed_in"])
        self.assertEqual(steps["worker"]["events"], {"lines": 3, "not_json": 1,
                                                     "types": {"thread.started": 1, "turn.completed": 1}})
        self.assertEqual(steps["review"], {"verdict": "REVISE", "findings": 1, "schema": "ok"})
        self.assertIn("HOME/.codex/auth.json", steps["paths"]["written"])
        self.assertIn("the deck has no Codex worker", steps["deck_worker"]["skipped"])
        self.assertTrue(done.stdout.startswith("| codex |"), done.stdout)


class PushRepo(unittest.TestCase):
    """A throwaway repository on main holding the probe, with a workflow of its own and a bare repository to push to."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.origin = Path(tmp.name) / "repo", Path(tmp.name) / "other.git"
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_AUTHOR_NAME": "Test", "GIT_AUTHOR_EMAIL": "test@example.com",
                    "GIT_COMMITTER_NAME": "Test", "GIT_COMMITTER_EMAIL": "test@example.com"}
        for name in ("scripts/agent-probe.sh", "scripts/agent-probe.yml", "scripts/agent_probe.py"):
            (self.repo / name).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / name).write_text((ROOT / name).read_text(encoding="utf-8"), encoding="utf-8")
        (self.repo / ".github/workflows").mkdir(parents=True)
        (self.repo / ".github/workflows/ci.yml").write_text("on: push\n", encoding="utf-8")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "Start")
        subprocess.run(["git", "init", "-q", "--bare", str(self.origin)], env=self.env, check=True)

    def git(self, *args, cwd=None):
        return subprocess.run(["git", *args], cwd=cwd or self.repo, env=self.env, check=True, capture_output=True,
                              text=True).stdout

    def push(self, *args):
        return subprocess.run(["sh", "scripts/agent-probe.sh", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True)

    def test_push_makes_a_branch_with_no_history_whose_one_workflow_is_the_probe(self):
        result = self.push("push", str(self.origin))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-list", "--parents", "-n", "1", "agent-probe", cwd=self.origin).split()[1:], [])
        files = self.git("ls-tree", "-r", "--name-only", "agent-probe", cwd=self.origin).split()
        self.assertIn("scripts/agent_probe.py", files)
        self.assertEqual([name for name in files if name.startswith(".github/")], [".github/workflows/agent-probe.yml"])
        self.assertEqual(self.git("show", "agent-probe:.github/workflows/agent-probe.yml", cwd=self.origin),
                         (self.repo / "scripts/agent-probe.yml").read_text(encoding="utf-8"))
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git("branch", "--list", "agent-probe"), "")

    def test_push_needs_the_repository_to_push_to(self):
        self.assertEqual(self.push("push").returncode, 2)

    def test_push_refuses_uncommitted_changes(self):
        (self.repo / "scripts/agent_probe.py").write_text("# changed\n", encoding="utf-8")
        self.assertEqual(self.push("push", str(self.origin)).returncode, 1)
        self.assertEqual(self.git("branch", "--list", "agent-probe", cwd=self.origin), "")

    def test_delete_removes_the_branch(self):
        self.assertEqual(self.push("push", str(self.origin)).returncode, 0)
        result = self.push("delete", str(self.origin))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("branch", "--list", "agent-probe", cwd=self.origin), "")


class WorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflow = (ROOT / "scripts/agent-probe.yml").read_text(encoding="utf-8")

    def test_it_runs_only_on_a_push_to_its_own_branch_and_only_on_windows(self):
        self.assertIn("on:\n  push:\n    branches: [agent-probe]\n\n", self.workflow)
        for trigger in ("pull_request", "workflow_dispatch", "schedule"):
            self.assertNotIn(trigger, self.workflow)
        self.assertEqual(set(re.findall(r"runs-on: (\S+)", self.workflow)), {"windows-latest"})
        self.assertIn("\npermissions: {}\n", self.workflow)

    def test_the_three_secrets_come_from_its_environment_and_reach_the_probe_step_alone(self):
        self.assertIn("    environment: windows-agent-probe\n", self.workflow)
        self.assertEqual(set(re.findall(r"secrets\.(\w+)", self.workflow)), SECRETS)
        step = re.search(r"      - name: probe\n((?:        .*\n)+)", self.workflow)
        self.assertIsNotNone(step)
        assert step
        self.assertEqual(step[1].count("secrets."), self.workflow.count("secrets."))
        self.assertNotRegex(self.workflow, r"echo[^\n]*(secrets\.|_KEY|_TOKEN)")


if __name__ == "__main__":
    unittest.main()
