"""The Copilot CLI as a turn-based worker: a fake `copilot` on PATH prints the events `copilot -p --output-format
json` prints, and the deck runs it through the turn-based base, then through a whole dev task."""

import json
import os
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

from support import DeckTest, ProjectTest

from deck import copilot, tasks, tools, turns, web, workers

OWN = "3c688d3c-5087-4907-abb4-5954d325c53e"
# The fake copilot: names its arguments, starts a session (or resumes the one --session-id names), calls a
# tool, waits for its gate file, then ends as the gate's text says: "" done, "limit" at a rate limit, "fail"
# on a model that is not there. Its AI credits so far are counted across the session's turns, as Copilot's are.
FAKE = textwrap.dedent("""\
    import json, pathlib, sys, time
    gate = pathlib.Path(GATE)
    args = sys.argv[1:]
    resumed = next((arg.partition("=")[2] for arg in args if arg.startswith("--session-id=")), "")
    prompt = next(arg.partition("=")[2] for arg in args if arg.startswith("--prompt="))
    own = resumed or OWN
    def say(kind, **event):
        print(json.dumps({"type": kind, **event}), flush=True)
    say("fake.args", args=args)
    say("session.resume" if resumed else "session.start", data={} if resumed else {"sessionId": own})
    say("assistant.message", data={"content": "", "toolRequests": [{"name": "view"}]})
    deadline = time.monotonic() + 60
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    said = gate.read_text(encoding="utf-8")
    if said == "limit":
        say("session.error", data={"errorType": "rate_limit", "message": "You've hit your session rate limit."})
    elif said == "fail":
        say("session.error", data={"errorType": "query", "message": 'Execution failed: Model "gpt-0" is not available.'})
    else:
        say("assistant.message", data={"content": f"{prompt}: done", "phase": "final_answer"})
        say("session.usage_checkpoint", data={"totalNanoAiu": 370572000 if resumed else 185742000, "totalPremiumRequests": 1})
    code = 1 if said in ("limit", "fail") else 0
    say("result", sessionId=own, exitCode=code, usage={"premiumRequests": 1})
    sys.exit(code)
    """)


class FakeCopilot:
    """A test's fake `copilot`, first on PATH, and the gate its turns wait for."""

    def __init__(self, test, home):
        bin_dir, self.gate = home / "bin", home / "gate"
        bin_dir.mkdir(parents=True, exist_ok=True)
        program = bin_dir / "copilot"
        program.write_text(f"#!{sys.executable} -I\nGATE, OWN = {str(self.gate)!r}, {OWN!r}\n{FAKE}", encoding="utf-8")
        program.chmod(0o755)
        environment = patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
        environment.start()
        test.addCleanup(environment.stop)

    @staticmethod
    def args(task_id, session_id, number):
        """The arguments the fake copilot was given for a turn, once it has said them."""
        path = turns.session_folder(session_id)
        assert path.parent.parent.name == str(task_id)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if said := [event["args"] for event in turns.events(path / f"{number}.jsonl") if event["type"] == "fake.args"]:
                return said[0]
            time.sleep(0.02)
        raise AssertionError(f"turn {number} of {session_id} named no arguments")


def settle(worker, session_id, word):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (now := worker.reading(session_id))[0] == word:
            return now
        time.sleep(0.05)
    raise AssertionError(f"the turn never read {word}: {worker.reading(session_id)}")


class CopilotTurnTest(DeckTest):
    def setUp(self):
        super().setUp()
        self.work = Path(self.temp.name) / "work"
        self.work.mkdir()
        self.fake = FakeCopilot(self, Path(self.temp.name))
        self.worker = workers.named("copilot")
        self.addCleanup(lambda: [self.worker.stop(path.name) for path in turns.config.HOME.glob("tasks/*/turns/*")])

    def test_the_deck_s_copilot_worker_is_copilot(self):
        self.assertIsInstance(self.worker, copilot.Copilot)
        self.assertEqual((self.worker.name, self.worker.capabilities.detached), ("copilot", True))
        self.assertIs(workers.of({"projects": {"a": {"worker": {"agent": "copilot"}}}}, "a"), self.worker)

    def test_a_first_turn_runs_copilot_p_on_the_role_s_model_effort_and_what_is_left_of_the_cap(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "-Add a file", "auto", "gpt-6-luna", "high",
                                       budget=47.6)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.assertEqual(self.fake.args(7, session_id, 1),
                         ["--prompt=-Add a file", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                          "--allow-all-tools", "--assisted-approval", "--model=gpt-6-luna", "--reasoning-effort=high",
                          "--max-ai-credits=47"])
        self.assertEqual(self.worker.conversation(session_id), ("-Add a file: done", {}))
        self.assertAlmostEqual(self.worker.spent(session_id), 0.185742)

    def test_an_answer_resumes_copilot_s_own_session_as_the_first_turn_ran_and_its_credits_count_once(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "acceptEdits", budget=100)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.fake.gate.unlink()
        self.worker.answer(self.work, session_id, session_id, "Use blue")
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.assertEqual(self.fake.args(7, session_id, 2),
                         ["--prompt=Use blue", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                          "--allow-tool=write", "--max-ai-credits=100", f"--session-id={OWN}"])
        self.assertEqual(self.worker.conversation(session_id), ("Use blue: done", {}))
        # Copilot counts a session's credits across its turns: the second turn's total holds the first's.
        self.assertAlmostEqual(self.worker.spent(session_id), 0.370572)
        self.assertEqual([item["text"] for item in self.worker.heard(session_id)[0]], ["Use blue"])

    def test_a_turn_fails_with_copilot_s_error_or_stops_at_a_rate_limit(self):
        for task, said, reading in (("7", "fail", ("failed", 'Execution failed: Model "gpt-0" is not available.')),
                                    ("8", "limit", ("limited", "You've hit your session rate limit."))):
            with self.subTest(said=said):
                self.fake.gate.write_text(said, encoding="utf-8")
                self.assertEqual(settle(self.worker, self.worker.start(self.work, f"deck-{task}-1700000000", "Go", "auto"),
                                        reading[0]), reading)

    def test_copilot_is_not_attached_to_yet(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "auto")
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        with self.assertRaisesRegex(tools.Hold, "attach"):
            self.worker.attach(session_id)


class CopilotCommandTest(DeckTest):
    def test_each_permission_mode_lets_a_turn_do_what_the_mode_allows_and_no_more(self):
        worker = copilot.Copilot()
        flags = {mode: worker.command("Go", mode, "", "", (), "")[5:]
                 for mode in ("auto", "acceptEdits", "default", "plan", "dontAsk", "bypassPermissions")}
        self.assertEqual(flags, {"auto": ["--allow-all-tools", "--assisted-approval"], "acceptEdits": ["--allow-tool=write"],
                                 "default": [], "plan": [], "dontAsk": [], "bypassPermissions": ["--allow-all"]})

    def test_a_budget_under_copilot_s_least_is_raised_to_it_and_none_passes_no_limit(self):
        worker = copilot.Copilot()
        self.assertEqual(worker.command("Go", "plan", "", "", (), "", 10)[-1], "--max-ai-credits=30")
        self.assertEqual(worker.command("Go", "plan", "", "", (), "", 0)[-1], "--max-ai-credits=30")
        self.assertNotIn("--max-ai-credits", " ".join(worker.command("Go", "plan", "", "", (), "", None)))

    def test_extra_folders_are_refused_since_copilot_cannot_keep_them_read_only(self):
        with self.assertRaisesRegex(tools.Hold, "add_dirs"):
            copilot.Copilot().command("Go", "auto", "", "", ("/srv/docs",), "/srv/deck/settings.json")

    def test_the_events_copilot_prints_are_read_for_its_session_its_words_and_its_credits(self):
        events = [{"type": "session.start", "data": {"sessionId": OWN}},
                  {"type": "assistant.message", "data": {"content": "Reading."}},
                  {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 53866000}},
                  {"type": "assistant.message", "data": {"content": "", "toolRequests": []}},
                  {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": "a lot"}},
                  {"type": "result", "sessionId": OWN, "exitCode": 0}]
        worker = copilot.Copilot()
        self.assertEqual((worker.own_session(events), worker.said(events), worker.used(events), worker.ended(events, 0)),
                         (OWN, "Reading.", 0.053866, ("done", "")))
        resumed = [{"type": "session.resume", "data": {}}, {"type": "result", "sessionId": OWN, "exitCode": 1}]
        self.assertEqual((worker.own_session(resumed), worker.used(resumed), worker.ended(resumed, 1)),
                         (OWN, 0, ("failed", "Copilot ended with exit status 1")))
        self.assertEqual(worker.own_session([]), "")


class CopilotTaskTest(ProjectTest):
    """A dev task whose project's worker is Copilot, run by the deck's own loop to a reviewed pull request."""

    def setUp(self):
        super().setUp()
        self.copilot = FakeCopilot(self, Path(self.temp.name))
        project = self.cfg["projects"]["demo"]
        project |= {"worker": {"agent": "copilot", "model": "gpt-6-luna", "effort": "high"},
                    "models": project["models"] | {"dev": "fable"}, "efforts": project["efforts"] | {"dev": "max"},
                    "agents": project["agents"] | {"copilot": {"command": "copilot", "cap": 100}}}
        self.addCleanup(lambda: [workers.named("copilot").stop(path.name) for path in turns.config.HOME.glob("tasks/*/turns/*")])

    def pass_until(self, number, check):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            tasks.tick(self.cfg, workers.sessions(self.cfg), None)
            if check(task := tasks.get(number)):
                return task
            time.sleep(0.05)
        self.fail(f"the task never got there: {tasks.get(number)}")

    def test_a_dev_task_runs_on_copilot_to_a_reviewed_pull_request_with_its_credits_capped(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.assertEqual((task["worker"], task["model"], task["effort"]), ("copilot", "gpt-6-luna", "high"))
        args = FakeCopilot.args(number, task["session_id"], 1)
        # The role's model and effort: a stage's own under models and efforts name Claude's.
        self.assertEqual([arg for arg in args if arg.startswith(("--model", "--reasoning", "--max-ai"))],
                         ["--model=gpt-6-luna", "--reasoning-effort=high", "--max-ai-credits=100"])
        self.assertIsNone(web.task_view(task)["attach"])
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"))
        self.assertEqual((task["state"], len(self.fake.reviews), self.fake.launched), ("ready", 1, []))
        self.assertEqual(json.loads(tasks.review_file(task).read_text(encoding="utf-8"))["verdict"], "APPROVED")

    def test_a_later_session_is_given_what_earlier_sessions_left_of_the_cap(self):
        task = {"id": "7", "project": "demo", "earlier": ["deck-7-1"], "session_uuid": "deck-7-2"}
        worker = workers.named("copilot")
        with patch.object(type(worker), "spent", lambda self, uuid: {"deck-7-1": 30.5, "deck-7-2": 9}[uuid]):
            self.assertEqual(tasks.budget(self.cfg, task, worker), 60.5)
            self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 0
            self.assertIsNone(tasks.budget(self.cfg, task, worker))
