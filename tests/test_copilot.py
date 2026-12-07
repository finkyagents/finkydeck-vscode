"""The Copilot CLI as a turn-based worker: a fake `copilot` on PATH prints the events `copilot -p --output-format
json` prints, and the deck runs it through the turn-based base, then through a whole dev task."""

import contextlib
import json
import os
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

from support import DeckTest, ProjectTest

from deck import config, copilot, tasks, tools, turns, web, workers

OWN = "3c688d3c-5087-4907-abb4-5954d325c53e"
# The fake copilot: names its arguments, the DECK_PASS_ variables it was given and the home it keeps its sessions in, starts a session (or resumes the one --session-id names), calls a
# tool, waits for its gate file, then ends as the gate's text says: "" done, "limit" at a rate limit, "fail"
# on a model that is not there. Its AI credits so far are counted across the session's turns, as Copilot's are.
FAKE = textwrap.dedent("""\
    import json, os, pathlib, sys, time
    gate = pathlib.Path(GATE)
    args = sys.argv[1:]
    resumed = next((arg.partition("=")[2] for arg in args if arg.startswith("--session-id=")), "")
    prompt = next(arg.partition("=")[2] for arg in args if arg.startswith("--prompt="))
    own = resumed or OWN
    def say(kind, **event):
        print(json.dumps({"type": kind, **event}), flush=True)
    say("fake.args", args=args, env=sorted(key for key in os.environ if key.startswith("DECK_PASS_")),
        home=os.environ.get("COPILOT_HOME") or os.path.join(os.environ["HOME"], ".copilot"))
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
    def args(task_id, session_id, number, key="args"):
        """The arguments the fake copilot was given for a turn, once it has said them; key="env" for the
        DECK_PASS_ variables it was started with, key="home" for the home it keeps its sessions in."""
        path = turns.session_folder(session_id)
        assert path.parent.parent.name == str(task_id)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if said := [event[key] for event in turns.events(path / f"{number}.jsonl") if event["type"] == "fake.args"]:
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
                          "--assisted-approval", "--model=gpt-6-luna", "--reasoning-effort=high",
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

    def test_attach_resumes_copilot_s_own_session_once_its_turn_is_over(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "auto")
        settle(self.worker, session_id, "running")
        with self.assertRaisesRegex(tools.Hold, "still running"):
            self.worker.attach(session_id)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        # The session as the deck ran it: without Copilot's built-in MCP servers.
        self.assertEqual(self.worker.attach(session_id), ["copilot", "--disable-builtin-mcps", "--resume", OWN])


class CopilotSignInTest(DeckTest):
    """Copilot has no status command: the deck looks for a sign-in where Copilot looks for one, in its order."""

    TOKEN = "gho_" + "Q" * 36

    def setUp(self):
        super().setUp()
        root = Path(self.temp.name)
        self.home, self.bin = root / "user", root / "bin"
        self.bin.mkdir()
        self.gh(1)
        environment = patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
                                              "HOME": str(self.home)}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        cached = patch.dict(tools._signed_in, clear=True)
        cached.start()
        self.addCleanup(cached.stop)

    def gh(self, code):
        """A fake gh whose `auth token` prints a token and exits with `code`, noting each run."""
        program = self.bin / "gh"
        program.write_text(f"#!/bin/sh\necho \"$*\" >> {self.bin / 'gh.log'}\necho {self.TOKEN}\nexit {code}\n",
                           encoding="utf-8")
        program.chmod(0o755)

    def ran_gh(self):
        log = self.bin / "gh.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def account(self, home, users):
        home.mkdir(parents=True, exist_ok=True)
        record = {"firstLaunchAt": "2026-12-01T00:00:00.000Z", "loggedInUsers": users}
        (home / "config.json").write_text(f"// Copilot's own comment\n// another\n{json.dumps(record)}\n", encoding="utf-8")

    def test_copilot_is_signed_out_with_no_token_no_stored_account_and_gh_signed_out(self):
        self.assertFalse(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), ["auth token"])
        self.assertEqual(tools.sign_in_fix("copilot"), "`copilot` is not signed in. Sign in with `copilot login`, then Retry.")
        (self.bin / "gh").unlink()
        self.assertFalse(tools.signed_in("copilot"))  # with no gh, nothing else can sign Copilot in

    def test_an_account_copilot_login_stored_signs_it_in_without_asking_gh(self):
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}])
        self.assertTrue(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), [])
        tools._signed_in.clear()
        self.account(self.home / ".copilot", [])  # signed out of every account it had
        self.assertFalse(tools.signed_in("copilot"))

    def test_copilot_s_home_is_the_one_its_sessions_are_given(self):
        self.account(Path(self.temp.name) / "elsewhere", [{"host": "https://github.com", "login": "someone"}])
        with patch.dict(os.environ, {"COPILOT_HOME": str(Path(self.temp.name) / "elsewhere")}):
            self.assertFalse(tools.signed_in("copilot"))  # not passed on: Copilot would not read it
            self.assertTrue(tools.signed_in("copilot", ("COPILOT_HOME",)))

    def test_gh_s_sign_in_counts_by_its_exit_code_alone(self):
        self.gh(0)
        with patch("deck.tools.spawn", side_effect=AssertionError("gh's token is never read")):
            self.assertTrue(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), ["auth token"])

    def test_a_token_in_copilot_s_environment_signs_it_in_and_github_s_own_variables_are_never_given(self):
        with patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": self.TOKEN, "GH_TOKEN": self.TOKEN}):
            self.assertFalse(tools.signed_in("copilot"))  # not passed on unless pass_env names it
            self.assertFalse(tools.signed_in("copilot", ("GH_TOKEN",)))  # gh's and GitHub's never are
            self.assertTrue(tools.signed_in("copilot", ("COPILOT_GITHUB_TOKEN",)))

    def test_a_record_the_deck_cannot_read_counts_as_signed_in(self):
        (self.home / ".copilot").mkdir(parents=True)
        (self.home / ".copilot" / "config.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(tools.signed_in("copilot"))


class CopilotCommandTest(DeckTest):
    def test_each_permission_mode_lets_a_turn_do_what_the_mode_allows_and_no_more(self):
        worker = copilot.Copilot()
        flags = {mode: worker.command("Go", mode, "", "", (), "")[5:]
                 for mode in ("auto", "acceptEdits", "default", "plan", "dontAsk", "bypassPermissions")}
        # auto asks the judge alone: with --allow-all-tools too, a policy that turns the judge off would leave
        # every tool allowed.
        self.assertEqual(flags, {"auto": ["--assisted-approval"], "acceptEdits": ["--allow-tool=write"],
                                 "default": [], "plan": [], "dontAsk": [], "bypassPermissions": ["--allow-all"]})

    def test_a_budget_under_copilot_s_least_holds_naming_what_to_raise_and_none_passes_no_limit(self):
        worker = copilot.Copilot()
        self.assertEqual(worker.command("Go", "plan", "", "", (), "", 30.5)[-1], "--max-ai-credits=30")
        for budget, short in ((10, 20), (0, 30), (29.5, 0.5)):
            with self.subTest(budget=budget), self.assertRaisesRegex(
                    tools.Hold, rf"Only {budget:g} AI credits are left .* at least 30 .* raise agents\.copilot\.cap by {short:g}"):
                worker.command("Go", "plan", "", "", (), "", budget)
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

    def loop_until(self, number, check, missing=(), failing=False):
        """Passes of the deck's own loop until the task passes `check`, with the agents in `missing` off the deck's
        PATH. Without Claude its session list cannot be read, and neither can its usage, which then holds work.
        With `failing`, Claude is on PATH but its session list fails, as the sidebar is told."""
        class Done(Exception):
            pass

        def sleep(seconds):
            raise Done

        def absent(*args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", "claude")

        def broken(*args, **kwargs):
            raise tools.Hold("`claude agents --json --all` failed: the supervisor closed the socket")
        reading = tools._admission | {"at": time.time(), "hold": "Claude usage report unavailable" if "claude" in missing else None}
        nap = time.sleep  # the loop's own sleep, patched below, is time.sleep itself
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("deck.web.shutil.which", lambda name: None if name in missing else f"/bin/{name}"))
            stack.enter_context(patch("deck.tools.sessions", absent if "claude" in missing else broken if failing else lambda *_: []))
            stack.enter_context(patch("deck.tools.admission", lambda *_: reading))
            stack.enter_context(patch("deck.web.time.sleep", sleep))
            stack.enter_context(patch.dict(web.STATUS))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with self.assertRaises(Done):
                    web.loop(self.cfg)
                if failing:
                    self.assertIn("claude: Hold: `claude agents --json --all` failed: the supervisor closed the socket",
                                  web.STATUS["error"])
                else:
                    self.assertEqual(web.STATUS["error"], "")
                if check(task := tasks.get(number)):
                    return task
                nap(0.05)
        self.fail(f"the task never got there: {tasks.get(number)}")

    def test_the_deck_s_loop_runs_a_copilot_task_with_no_claude_neither_trusting_its_folder_nor_reading_its_usage(self):
        self.trust()  # Claude Code's trust record names no folder: Copilot does not read it
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] != "queued", missing=("claude",))
        self.assertEqual((task["state"], task["worker"]), ("working", "copilot"))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"), missing=("claude",))
        self.assertEqual((task["state"], len(self.fake.reviews), self.fake.launched), ("ready", 1, []))

    def test_a_claude_session_list_that_fails_stops_neither_copilot_s_tasks_nor_holds_claude_s(self):
        self.cfg["projects"]["plain"] = self.cfg["projects"]["demo"] | {"worker": {"agent": "claude"}}
        claude = tasks.add(self.cfg, "plain", "dev", "Add b", "Create b.txt")["id"]
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] == "working" and tasks.get(claude)["state"] == "working",
                               failing=True)
        self.assertEqual((task["worker"], tasks.get(claude)["worker"]), ("copilot", "claude"))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"), failing=True)
        self.assertEqual((task["state"], len(self.fake.reviews)), ("ready", 1))
        # Claude's own task is left working, not held as gone, while its sessions cannot be read.
        self.assertEqual((tasks.get(claude)["state"], tasks.get(claude).get("reason")), ("working", None))

    def test_a_turn_is_still_followed_after_its_project_moves_its_worker_to_claude(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] != "queued")
        self.cfg["projects"]["demo"]["worker"] = {"agent": "claude"}
        task["launched"] -= 300  # long past the wait for a session to show up in the listing
        tasks.save(task)
        task = self.loop_until(number, lambda task: True)
        self.assertEqual((task["state"], task.get("reason")), ("working", None))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"))
        self.assertEqual((task["state"], self.fake.launched), ("ready", []))

    def test_a_turn_stopped_at_copilot_s_rate_limit_holds_its_task_with_retry_since_nothing_would_wake_it(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        self.pass_until(number, lambda task: task["state"] == "working")
        self.copilot.gate.write_text("limit", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] != "working")
        self.assertEqual((task["state"], task["held_from"]), ("held", "working"))
        self.assertIn("You've hit your session rate limit", task["reason"])
        self.assertIn("Retry", task["reason"])
        self.assertIn("retry", web.allowed(task))
        self.assertFalse(tasks.uses_slot(task))

    def test_a_copilot_turn_gets_only_its_own_project_s_pass_env_as_it_starts_and_as_it_is_answered(self):
        self.cfg["projects"]["demo"]["pass_env"] = ["DECK_PASS_DEMO"]
        self.cfg["projects"]["other"] = self.cfg["projects"]["demo"] | {"pass_env": ["DECK_PASS_OTHER"]}
        os.environ.update(DECK_PASS_DEMO="mine", DECK_PASS_OTHER="theirs")
        number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        self.copilot.gate.unlink()
        tasks.answer(self.cfg, task, "Say it again")
        self.assertEqual([FakeCopilot.args(number, task["session_id"], turn, "env") for turn in (1, 2)],
                         [["DECK_PASS_DEMO"], ["DECK_PASS_DEMO"]])
        self.copilot.gate.write_text("", encoding="utf-8")
        self.pass_until(number, lambda task: task["state"] == "answered")

    def test_copilot_s_sign_in_is_read_with_its_own_project_s_pass_env_before_it_starts(self):
        self.cfg["projects"]["other"] = self.cfg["projects"]["demo"] | {"pass_env": ["COPILOT_GITHUB_TOKEN"],
                                                                        "worker": {"agent": "claude"}}

        def signed_in(agent, pass_env=(), fresh=False):  # Copilot has a token only where pass_env gives it one
            return agent != "copilot" or "COPILOT_GITHUB_TOKEN" in pass_env
        with patch("deck.tools.signed_in", signed_in):
            number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
            task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual((task["state"], task["held_from"]), ("held", "queued"))
        self.assertIn("Sign in with `copilot login`", task["reason"])

    def test_attach_opens_its_terminal_on_the_copilot_home_the_turns_ran_with(self):
        elsewhere = str(Path(self.temp.name) / "elsewhere")
        for pass_env, home in (([], str(Path(os.environ["HOME"]) / ".copilot")), (["COPILOT_HOME"], elsewhere)):
            self.cfg["projects"]["demo"]["pass_env"] = pass_env
            with patch.dict(os.environ, {"COPILOT_HOME": elsewhere}):
                number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
                task = self.pass_until(number, lambda task: task["state"] == "working")
                self.copilot.gate.write_text("", encoding="utf-8")
                task = self.pass_until(number, lambda task: task["state"] == "answered")
                shown = web.task_view(task, self.cfg)
            self.assertEqual(FakeCopilot.args(number, task["session_id"], 1, "home"), home)
            self.assertEqual((shown["attach"][-1], shown["attach_env"]), (OWN, {"COPILOT_HOME": home}))
            self.copilot.gate.unlink()

    def test_a_cap_with_less_left_than_copilot_s_least_holds_the_task_before_copilot_starts(self):
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 20
        self.trust_record.unlink()  # unread, Claude's trust record does not speak for a hold of Copilot's
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual((task["state"], task["held_from"]), ("held", "queued"))
        self.assertIn("Only 20 AI credits are left of this task's cap", task["reason"])
        self.assertIn("raise agents.copilot.cap by 10", task["reason"])
        self.assertEqual(list(config.HOME.glob(f"tasks/{number}/turns/*")), [])

    def test_a_revision_short_of_copilot_s_least_holds_before_its_round_and_retry_starts_it_once_the_cap_is_raised(self):
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 30.1  # the first turn's 0.19 credits leave under 30
        self.fake.verdicts = ["REVISE"]
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "held")
        # Held before the round moved on: Retry reads this round's review again rather than reviewing anew.
        self.assertEqual((task["held_from"], task["round"], len(self.fake.reviews)), ("reviewing", 1, 1))
        self.assertIn("raise agents.copilot.cap by", task["reason"])
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 100
        self.copilot.gate.unlink()
        tasks.retry(self.cfg, task)
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.assertEqual((task["round"], len(self.fake.reviews)), (2, 1))
        prompt = next(arg for arg in FakeCopilot.args(number, task["session_id"], 1) if arg.startswith("--prompt="))
        self.assertIn("Wrong", prompt)  # the review's finding, for Copilot to fix
