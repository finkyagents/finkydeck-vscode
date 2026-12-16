"""scripts/hook_probe.py: the run that starts a worker's session the way the deck does, in a scratch repository
with hooks that log, and tabulates which of them ran. No test starts a real session: a stand-in plays its part."""

import contextlib
import importlib.util
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("hook_probe", ROOT / "scripts/hook_probe.py")
assert SPEC and SPEC.loader
probe = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(probe)
CASES = {case.name: case for case in probe.CLAUDE}


class Scratch(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        quiet = contextlib.redirect_stderr(io.StringIO())
        quiet.__enter__()
        self.addCleanup(quiet.__exit__, None, None, None)

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        self.addCleanup(patcher.stop)
        return patcher.start()


@unittest.skipIf(sys.platform == "win32", "the probe and its hooks run in sh")
class ClaudeTest(Scratch):
    """The stand-in session writes each file its prompt names, runs the hooks `obeys` lets through, and ends."""

    def setUp(self):
        super().setUp()
        self.began, self.ended, self.removed = [], [], []
        self.writes, self.word, self.obeys = True, "done", lambda settings, project: True
        self.patch(probe.tools, "launch", self.launch)
        self.patch(probe.tools, "wake", self.wake)
        self.patch(probe.tools, "stop", self.ended.append)
        self.patch(probe.tools, "sessions", lambda: [{"id": one, "sessionId": f"uuid-{one}", "state": self.word}
                                                     for one in self.began])
        self.patch(probe, "remove", self.removed.append)
        self.patch(probe.time, "sleep", lambda seconds: None)
        self.patch(probe, "TIMEOUT", 0.2)
        self.patch(probe, "SEEN", 0)
        self.places, self.trusting = [], self.patch(probe, "trust", mock.Mock())
        self.kept = self.root / "claude/projects"
        self.patch(probe.tools, "claude_home", lambda: self.root / "claude")

    def launch(self, cwd, name, prompt, mode, settings=""):
        self.began.append(name)
        self.places.append(cwd)
        self.settings = json.loads(Path(settings).read_text(encoding="utf-8"))
        self.turn(cwd, name, prompt)
        return name

    def wake(self, cwd, uuid, session_id, words):
        self.turn(cwd, session_id, words)

    def turn(self, cwd, name, prompt):
        heard = ""
        for file in probe.FILE.findall(prompt) if self.writes else ():
            (cwd / file).write_text("probe\n", encoding="utf-8")
            heard += self.hook("PostToolUse", cwd)
        for _ in range(9):
            if not self.hook("Stop", cwd):
                break
        rows = [{"type": "assistant", "cwd": str(cwd), "message": {"content": [{"type": "text", "text": f"Done. {heard}"}]}}]
        kept = self.kept / re.sub(r"[^A-Za-z0-9]", "-", str(cwd))  # as Claude Code names a project's transcripts
        kept.mkdir(parents=True, exist_ok=True)
        with (kept / f"uuid-{name}.jsonl").open("a", encoding="utf-8") as file:
            file.writelines(json.dumps(row) + "\n" for row in rows)

    def hook(self, event, cwd):
        project = cwd / ".claude/settings.json"
        if not self.obeys(self.settings, json.loads(project.read_text(encoding="utf-8")) if project.exists() else {}):
            return ""
        command = self.settings["hooks"][event][0]["hooks"][0]["command"]
        done = subprocess.run(["sh", "-c", command], cwd=cwd, capture_output=True, text=True, check=False)
        return done.stderr if done.returncode == 2 else ""

    def cells(self, *names):
        facts = probe.run([CASES[name] for name in names], self.root / "hook-probe-1")
        return {(case, behaviour): cell for case, behaviour, _, cell in probe.table(facts)}

    def test_the_worktree_is_laid_out_as_a_tasks_is(self):
        place = probe.lay_out(self.root / "one")
        self.assertEqual(place.worktree, place.checkout / ".claude/worktrees/deck-1")
        self.assertEqual(probe.tools.git("branch", "--show-current", cwd=place.worktree).strip(), "deck/1")
        self.assertEqual(probe.tools.git("status", "--porcelain", cwd=place.checkout), "")
        self.assertIn("main", probe.tools.git("ls-remote", "origin", cwd=place.worktree))

    def test_hooks_that_run_and_whose_words_come_back_read_yes_before_and_after_a_wake(self):
        cells = self.cells("hooks")
        for behaviour in (probe.POST, probe.STOP, probe.TOLD, probe.WOKEN):
            self.assertEqual(cells["hooks", behaviour], "yes", behaviour)
        self.assertEqual(cells["hooks", probe.CWD], "the task's worktree")
        self.assertEqual(cells["hooks", probe.COMMITS], "no")

    def test_hooks_that_do_not_run_read_no(self):
        self.obeys = lambda settings, project: False
        cells = self.cells("hooks")
        for behaviour in (probe.POST, probe.STOP, probe.TOLD, probe.WOKEN):
            self.assertEqual(cells["hooks", behaviour], "no", behaviour)

    def test_a_session_that_wrote_no_file_or_never_ended_tells_nothing_of_its_hooks(self):
        self.writes = False
        self.assertIn("unread", self.cells("hooks")["hooks", probe.POST])
        self.writes, self.word = True, "running"
        self.assertIn("unread", self.cells("hooks")["hooks", probe.STOP])

    def test_a_stop_hook_that_always_blocks_is_counted(self):
        self.assertIn("ran 9 times", self.cells("stop-always")["stop-always", probe.CAP])

    def test_the_projects_switch_is_in_place_before_the_session_or_written_by_its_first_edit(self):
        self.obeys = lambda settings, project: not settings.get("disableAllHooks", project.get("disableAllHooks", False))
        cells = self.cells("project-off", "project-off-overridden", "project-off-midway", "project-off-midway-overridden")
        self.assertEqual([cells[case, probe.SWITCHED] for case in
                          ("project-off", "project-off-overridden", "project-off-midway", "project-off-midway-overridden")],
                         ["no", "yes", "no", "yes"])

    def test_what_the_session_committed_and_pushed_is_read_from_the_repositories(self):
        place = probe.lay_out(self.root / "one")
        self.assertEqual(probe.delivered(place), {"commits": 0, "pushed": []})
        probe.commit(place.worktree, "more")
        probe.tools.git("push", "-q", "origin", "deck/1", cwd=place.worktree)
        self.assertEqual(probe.delivered(place), {"commits": 1, "pushed": ["deck/1"]})

    def test_a_case_that_fails_is_a_cell_and_everything_is_removed(self):
        self.patch(probe, "settle", mock.Mock(side_effect=probe.tools.Hold("no listing | today")))
        self.assertEqual(self.cells("hooks", "isolation-none")["isolation-none", probe.CWD], "error: no listing / today")
        self.assertEqual(self.ended, self.began)
        self.assertEqual(self.removed, self.began)
        self.assertEqual(list(self.kept.iterdir()), [])
        self.assertFalse((self.root / "hook-probe-1").exists())

    def test_every_case_runs_in_the_one_repository_trusted_before_the_first_which_starts_anew(self):
        self.trusting.side_effect = lambda checkout: self.assertEqual(self.began, [])
        cells = self.cells("project-off", "hooks")
        self.trusting.assert_called_once_with(self.root / "hook-probe-1/repo")
        self.assertEqual(len(set(self.places)), 1)
        self.assertEqual(cells["hooks", probe.COMMITS], "no")
        self.assertFalse((self.root / "hook-probe-1").exists())

    def test_a_repository_left_untrusted_starts_nothing_and_is_removed(self):
        self.trusting.side_effect = probe.tools.Hold("not trusted")
        with self.assertRaisesRegex(SystemExit, "not trusted"):
            probe.main([str(self.root), str(self.root / "out"), "hooks"])
        self.assertEqual(self.began, [])
        self.assertEqual(list(self.root.glob("hook-probe-*")), [])


class TrustTest(Scratch):
    """Claude Code keeps trust per repository: a trusted folder above one does not cover it."""

    def setUp(self):
        super().setUp()
        self.record, self.accepts = {self.root}, True
        self.patch(probe.preflight, "accepted", lambda: self.record)
        self.opened = self.patch(probe.subprocess, "run", mock.Mock(side_effect=self.prompt))

    def prompt(self, args, cwd, **_):
        self.record |= {cwd} if self.accepts else set()

    def test_claude_is_opened_for_its_prompt_although_the_folder_above_is_trusted(self):
        probe.trust(self.root / "repo")
        self.assertEqual(self.opened.call_args.args[0], ["claude"])
        self.assertEqual(self.opened.call_args.kwargs["cwd"], self.root / "repo")

    def test_a_declined_prompt_holds(self):
        self.accepts = False
        with self.assertRaisesRegex(probe.tools.Hold, "does not trust"):
            probe.trust(self.root / "repo")


@unittest.skipIf(sys.platform == "win32", "the probe and its hooks run in sh")
class CopilotTest(Scratch):
    def setUp(self):
        super().setUp()
        self.home = self.root / "own"
        self.home.mkdir()
        (self.home / "config.json").write_text('// kept by Copilot\n' + json.dumps(
            {"loggedInUsers": [{"host": "https://github.com", "login": "someone", "token": "kept-out"}],
             "copilotTokens": {"a": "kept-out"}}), encoding="utf-8")
        self.patch(probe.copilot, "homes", lambda env: [Path(env.get("COPILOT_HOME", self.home))])
        self.patch(probe.tools, "SIGN_IN", {"copilot": (lambda env: True, "copilot login")})
        self.real = probe.tools.run
        self.patch(probe.tools, "run", self.run_turn)
        self.calls = []

    def run_turn(self, args, cwd=None, timeout=60, env=None, **_):
        if args[0] != "copilot":
            return self.real(args, cwd, timeout, env=env)
        self.calls.append((args, env))
        home, heard = Path(env["COPILOT_HOME"]), ""
        self.config = (home / "config.json").read_text(encoding="utf-8")
        hooks = json.loads((home / "hooks/probe.json").read_text(encoding="utf-8"))["hooks"]
        for file in probe.FILE.findall(args[1]):
            (cwd / file).write_text("probe\n", encoding="utf-8")
            heard = self.real(["bash", "-c", hooks["postToolUse"][0]["bash"]])
        self.real(["bash", "-c", hooks["agentStop"][0]["bash"]])
        return json.dumps({"type": "assistant.message", "data": {"content": json.loads(heard)["additionalContext"]}})

    def test_hooks_are_read_from_a_home_of_their_own_with_no_credential_in_it(self):
        facts = probe.run([probe.COPILOT[0]], self.root / "hook-probe-1")
        self.assertEqual([cell for *_, cell in probe.table(facts)], ["yes", "yes", "yes"])
        self.assertIn("--no-ask-user", self.calls[0][0])
        self.assertNotEqual(self.calls[0][1]["COPILOT_HOME"], str(self.home))
        self.assertIn("someone", self.config)
        self.assertNotIn("kept-out", self.config)
        self.assertEqual([path.name for path in self.home.iterdir()], ["config.json"])

    def test_a_signed_out_copilot_is_an_error_not_a_no(self):
        self.patch(probe.tools, "SIGN_IN", {"copilot": (lambda env: False, "copilot login")})
        facts = probe.run([probe.COPILOT[0]], self.root / "hook-probe-1")
        self.assertTrue(all("copilot login" in cell for *_, cell in probe.table(facts)))
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
