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

from support import fake_command
from windows_gaps import skip_gaps

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("agent_probe", ROOT / "scripts/agent_probe.py")
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
SECRETS = {"ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COPILOT_GITHUB_TOKEN"}
GH_ASKED = "secret list --repo github.com/acme/private --env windows-agent-probe --json name --jq .[].name"
KEY = "probe-secret-value-1234567890"  # no known secret shape: only its value in the environment gives it away

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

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


def tables(*seen):
    """A process listing that gives each of `seen` in turn, then the last one again."""
    calls = iter(seen)
    last = []

    def listing():
        nonlocal last
        last = next(calls, last)
        return last
    return listing


LAUNCHER = (10, 1, "copilot.exe", f'copilot.exe "--prompt={probe.LONG}" --output-format=json')
PING = (12, 11, "PING.EXE", '"C:\\Windows\\System32\\PING.EXE" -n 297  127.0.0.1')


class MarkerTest(unittest.TestCase):
    def test_the_long_command_runs_only_once_ping_does_not_when_a_prompt_names_it(self):
        self.assertFalse(probe.marked(LAUNCHER))
        self.assertTrue(probe.marked(PING))

    def test_ping_started_by_its_full_quoted_path_with_other_arguments_is_not_the_long_command(self):
        self.assertFalse(probe.marked((12, 11, "PING.EXE", '"C:\\Windows\\System32\\PING.EXE" -n 2 127.0.0.1')))


@mock.patch.object(probe, "WINDOWS", True)
@mock.patch.object(probe, "end_marked")
@mock.patch.object(probe.time, "sleep")
@mock.patch.object(probe.signal, "CTRL_BREAK_EVENT", 1, create=True)
@mock.patch.object(probe.subprocess, "CREATE_NEW_PROCESS_GROUP", 512, create=True)
class StopTest(unittest.TestCase):
    """The stop of a turn the probe starts itself, against a process listing made up for each test."""

    def stop(self, listing, exits):
        child = mock.Mock(pid=10)
        child.poll.side_effect = [*exits, *[0] * 20]
        with mock.patch.object(probe.subprocess, "Popen", return_value=child), \
                mock.patch.object(probe.subprocess, "run", return_value=mock.Mock(returncode=0)), \
                mock.patch.object(probe, "processes", side_effect=listing):
            return probe.stop("copilot", {}, Path())

    def test_an_agent_whose_prompt_names_the_long_command_has_not_started_it(self, *_):
        facts = self.stop(tables([LAUNCHER]), [None, None])
        self.assertFalse(facts["marker_ran"])

    def test_a_process_the_session_starts_after_the_long_command_is_checked_after_the_stop(self, *_):
        node = (11, 10, "node.exe", "node index.js")
        later = (13, 11, "cmd.exe", "cmd /c echo later")
        facts = self.stop(tables([LAUNCHER, node, PING], [LAUNCHER, node, PING, later], [later]), [None] * 3)
        self.assertTrue(facts["marker_ran"])
        self.assertEqual(facts["left_after_taskkill"], ["cmd.exe"])

    def test_a_child_left_by_a_process_that_began_and_ended_while_a_stop_was_awaited_is_found(self, sleep, *_):
        clock = [0.0]
        sleep.side_effect = lambda seconds: clock.__setitem__(0, clock[0] + seconds)
        node = (11, 10, "node.exe", "node index.js")
        between = (14, 11, "cmd.exe", "cmd /c start bash")
        orphan = (15, 14, "bash.exe", "bash")

        def listing():  # what is running at the time the clock shows
            return [LAUNCHER, node, PING] if clock[0] < 3 else [node, between] if clock[0] < 5 else [orphan]
        facts = self.stop(listing, [None] * 3)
        self.assertTrue(facts["marker_ran"])
        self.assertEqual(facts["left_after_ctrl_break"], ["bash.exe"])
        self.assertEqual(facts["left_after_taskkill"], ["bash.exe"])


@mock.patch.object(probe, "WINDOWS", True)
@mock.patch.object(probe, "end_marked")
@mock.patch.object(probe.time, "sleep")
class DeckWorkerTest(unittest.TestCase):
    def test_a_process_of_the_session_that_outlives_the_stop_is_found_without_the_command_in_its_line(self, *_):
        node = (11, 10, "node.exe", "node index.js")
        with mock.patch.object(probe.copilot, "Copilot"), \
                mock.patch.object(probe, "processes", side_effect=tables([LAUNCHER, node, PING], [node])):
            facts = probe.deck_worker("copilot", {}, Path())
        self.assertTrue(facts["marker_ran"])
        self.assertEqual(facts["left_after_stop"], ["node.exe"])


class SigninTest(unittest.TestCase):
    def test_a_copilot_token_is_written_down_as_found_not_as_a_sign_in(self):
        env = {**os.environ, "COPILOT_GITHUB_TOKEN": KEY}
        with mock.patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": KEY}):
            facts = probe.signin("copilot", env, Path())
        self.assertEqual(facts["reading"], "credential found")

    def test_a_status_command_that_gives_no_answer_is_written_down_apart_from_the_deck_letting_it_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            codex = Path(tmp) / "codex"
            ran = Path(tmp) / "ran"
            fake_command(codex, f"#!/bin/sh\ntouch '{ran}'\nexit 2\n")
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}):
                facts = probe.signin("codex", dict(os.environ), Path(tmp))
            # A status command that never started reads as unread too: this one ran and gave no answer.
            self.assertTrue(ran.exists())
        self.assertEqual(facts["reading"], "unread")
        self.assertTrue(facts["deck_gate"])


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
            fake_command(codex, f"#!/bin/sh\necho \"x{KEY}$(printf '%0290d' 0)\" >&2\nexit 1\n")
            with mock.patch.dict(os.environ, {"PATH": f"{tmp}{os.pathsep}{os.environ['PATH']}"}):
                facts = probe.worker("codex", {**os.environ, "OPENAI_API_KEY": KEY}, Path(tmp))
        self.assertEqual(facts["exit"], 1)
        self.assertNotIn(KEY[-8:], facts["stderr"])
        self.assertFalse(facts["sign_in_shown"])


class RunTest(unittest.TestCase):
    """The whole probe against a fake Codex: what it writes down, and that no secret is in it."""

    def probe(self, install):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "bin").mkdir()
            fake_command(tmp / "bin/codex", FAKE_CODEX)
            (tmp / "home").mkdir()
            # Windows' Python finds the home folder in USERPROFILE, and much of Windows needs SYSTEMROOT.
            windows = {name: os.environ[name] for name in ("SYSTEMROOT",) if name in os.environ}
            env = {**windows, "PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp / "home"),
                   "USERPROFILE": str(tmp / "home"),
                   "OPENAI_API_KEY": KEY, "FINKYDECK_HOME": str(tmp / "deck"), "PROBE_INSTALL": install,
                   "TMPDIR": os.environ.get("TMPDIR", tempfile.gettempdir())}
            done = subprocess.run([sys.executable, str(ROOT / "scripts/agent_probe.py"), "codex", str(tmp / "out")],
                                  env=env, capture_output=True, text=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            written = (tmp / "out/codex.json").read_text(encoding="utf-8")
        for text in (written, done.stdout, done.stderr):
            self.assertNotIn(KEY, text)
        return json.loads(written)["steps"], done.stdout

    @unittest.skipIf(sys.platform == "win32", "on Windows the stop step waits minutes for a command the fake never runs")
    def test_codex_steps_are_written_down_without_its_key(self):
        steps, row = self.probe("success")
        self.assertEqual(steps["install"], {"outcome": "success"})
        self.assertTrue(steps["found"]["path"].endswith("codex"))
        self.assertEqual(steps["found"]["version"], "codex-cli 9.9.9")
        self.assertEqual(steps["signin"]["reading"], "signed in")
        self.assertTrue(steps["worker"]["sign_in_shown"])
        self.assertEqual(steps["worker"]["events"], {"lines": 3, "not_json": 1,
                                                     "types": {"thread.started": 1, "turn.completed": 1}})
        self.assertEqual(steps["review"], {"verdict": "REVISE", "findings": 1, "schema": "ok"})
        self.assertIn("HOME/.codex/auth.json", steps["paths"]["written"])
        self.assertIn("the deck has no Codex worker", steps["deck_worker"]["skipped"])
        self.assertTrue(row.startswith("| codex | outcome \"success\" |"), row)

    def test_a_failed_install_still_gives_the_row_with_the_checks_after_it_skipped(self):
        steps, row = self.probe("failure")
        self.assertEqual(steps["install"], {"outcome": "failure"})
        for name in ("found", "signin", "worker", "review", "stop", "deck_worker"):
            self.assertEqual(steps[name], {"skipped": "the install failed"})
        self.assertEqual(row.count(" | "), 8, row)


class PushRepo(unittest.TestCase):
    """A throwaway repository on main holding the probe, with a workflow of its own and a bare repository to push to."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.repo, self.origin = Path(tmp.name) / "repo", Path(tmp.name) / "other.git"
        fakes = self.fakes = Path(tmp.name) / "bin"
        fakes.mkdir()
        # gh as the push script asks it: the names of the secrets the environment of acme/private holds.
        (fakes / "gh").write_text(f'#!/bin/sh\n[ "$*" = "{GH_ASKED}" ] || exit 1\n'
                                'for name in $FAKE_SECRETS; do echo "$name"; done\n', encoding="utf-8")
        (fakes / "gh").chmod(0o755)
        # the repository on GitHub is the bare one here
        self.env = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
                    "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.origin}.insteadOf",
                    "GIT_CONFIG_VALUE_0": "https://github.com/acme/private.git",
                    "PATH": f"{fakes}{os.pathsep}{os.environ['PATH']}", "FAKE_SECRETS": " ".join(sorted(SECRETS)),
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
        result = self.push("push", "acme/private")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-list", "--parents", "-n", "1", "agent-probe", cwd=self.origin).split()[1:], [])
        files = self.git("ls-tree", "-r", "--name-only", "agent-probe", cwd=self.origin).split()
        self.assertIn("scripts/agent_probe.py", files)
        self.assertEqual([name for name in files if name.startswith(".github/")], [".github/workflows/agent-probe.yml"])
        self.assertEqual(self.git("show", "agent-probe:.github/workflows/agent-probe.yml", cwd=self.origin),
                         (self.repo / "scripts/agent-probe.yml").read_text(encoding="utf-8"))
        self.assertEqual(self.git("status", "--porcelain", "--untracked-files=all"), "")
        self.assertEqual(self.git("branch", "--list", "agent-probe"), "")

    def test_the_scripts_sh_runs_here_are_written_with_the_line_ends_sh_reads(self):
        for script in (self.repo / "scripts/agent-probe.sh", self.fakes / "gh"):
            self.assertNotIn(b"\r", script.read_bytes(), script)
        self.assertEqual((self.repo / "scripts/agent-probe.sh").read_bytes(),
                         (ROOT / "scripts/agent-probe.sh").read_bytes())

    def test_push_needs_the_repository_to_push_to(self):
        self.assertEqual(self.push("push").returncode, 2)

    def test_push_refuses_a_repository_named_with_a_host_or_a_path(self):
        for name in ("example.com/acme/private", "acme/private/x", "acme/../private", "-acme/private"):
            self.assertEqual(self.push("push", name).returncode, 2, name)
        self.assertEqual(self.git("branch", "--list", "agent-probe", cwd=self.origin), "")

    def test_push_refuses_uncommitted_changes(self):
        (self.repo / "scripts/agent_probe.py").write_text("# changed\n", encoding="utf-8")
        self.assertEqual(self.push("push", "acme/private").returncode, 1)
        self.assertEqual(self.git("branch", "--list", "agent-probe", cwd=self.origin), "")

    def test_push_refuses_an_environment_missing_a_secret_one_of_another_scope_would_stand_in_for(self):
        self.env["FAKE_SECRETS"] = "ANTHROPIC_API_KEY OPENAI_API_KEY"
        result = self.push("push", "acme/private")
        self.assertEqual(result.returncode, 1)
        self.assertIn("COPILOT_GITHUB_TOKEN", result.stderr)
        self.assertEqual(self.git("branch", "--list", "agent-probe", cwd=self.origin), "")

    def test_delete_removes_the_branch(self):
        self.assertEqual(self.push("push", "acme/private").returncode, 0)
        result = self.push("delete", "acme/private")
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

    def test_a_failed_install_lets_the_probe_run_and_tells_it_so(self):
        install = re.search(r"      - name: install.*\n((?:        .*\n)+)", self.workflow)
        assert install
        self.assertIn("        id: install\n", install[1])
        self.assertIn("        continue-on-error: true\n", install[1])
        self.assertIn("PROBE_INSTALL: ${{ steps.install.outcome }}", self.workflow)
        self.assertIn('echo "| agent | install | found |', self.workflow)


if __name__ == "__main__":
    unittest.main()
