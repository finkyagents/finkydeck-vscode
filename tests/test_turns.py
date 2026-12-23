"""A fake turn-based agent runs turns through the base: detached from the deck, its JSON lines in the task's
folder, and followed from those files alone after the deck restarts."""

import os
import shutil
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import patch

from support import ROOT, WINDOWS, DeckTest, ProjectTest
from windows_gaps import skip_gaps

from deck import config, system, tasks, tools, turns, web, workers

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

# What Stop asks an agent to end with, as a test's agent names it: a Ctrl+Break on Windows.
ASKED = "getattr(signal, 'SIGBREAK', signal.SIGTERM)"
# The environment of a turn a test starts itself: nothing, but for the one variable much of Windows needs.
ENV = {name: os.environ[name] for name in ("SYSTEMROOT",) if WINDOWS and name in os.environ}

# The fake agent: prints a first event naming its own session, the one --resume names or a new one, the
# arguments after its prompt and one unit of usage, waits until its gate file appears, then prints a result naming the prompt and
# the gate's text, and exits with the status the gate's text names. Gate text "unended" ends the result
# without a newline, "ask" ends the turn on a question, and "limit" stops it at a usage limit, exiting 1.
# It gives up waiting after a minute.
AGENT = textwrap.dedent("""\
    import json, os, pathlib, sys, time
    gate, prompt = pathlib.Path(sys.argv[1]), sys.argv[2]
    own = sys.argv[sys.argv.index("--resume") + 1] if "--resume" in sys.argv else f"own-{os.getpid()}"
    print(json.dumps({"type": "started", "session": own, "args": sys.argv[3:], "used": 1}), flush=True)
    print("not json", flush=True)
    deadline = time.monotonic() + 60  # so that a test that failed leaves no agent waiting for ever
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    said = gate.read_text(encoding="utf-8")
    print("starting the agent's own words", file=sys.stderr, flush=True)
    print(json.dumps({"type": "result", "text": f"{prompt}: {said}", "ok": said != "bad", "asks": said == "ask",
                      "limit": said == "limit"}), end="" if said == "unended" else "\\n", flush=True)
    sys.exit(1 if said == "limit" else int(said) if said.isdigit() else 0)
    """)
# A deck of its own that starts a turn with Fake below, then ends its children and exits, as a deck stopped
# mid-turn does.
DECK = textwrap.dedent("""\
    import sys
    from pathlib import Path
    sys.path.insert(0, "tests")
    from deck import config, tools
    from test_turns import Fake
    config.HOME = Path(sys.argv[1])
    print(Fake(Path(sys.argv[2]), Path(sys.argv[3])).start(sys.argv[4], "deck-7-1700000000", "Add a file", "dontAsk"))
    tools.stop_children()
    """)


class Stopped(BaseException):
    """The deck stopping in the middle of a call."""


class Fake(turns.Turns):
    """A turn-based agent: the fake agent above, done when its result event says ok, waiting when it asks,
    limited when it says so whatever its exit status."""

    name = "fake"

    def __init__(self, script, gate):
        self.script, self.gate = script, gate

    def command(self, prompt, mode, model, effort, add_dirs, settings, budget=None):
        return [sys.executable, "-I", str(self.script), str(self.gate), prompt, "--mode", mode]

    def environment(self, pass_env, skills):
        return super().environment(pass_env, skills) | ENV

    def resume(self, own, prompt, mode, model, effort, add_dirs, settings, budget=None):
        return [*self.command(prompt, mode, model, effort, add_dirs, settings), "--resume", own]

    def reopen(self, own):
        return ["fake-agent", "--resume", own]

    def own_session(self, events):
        return next((event["session"] for event in events if event.get("type") == "started"), "")

    def used(self, events):
        return sum(event.get("used", 0) for event in events)

    def ended(self, events, code):
        result = next((event for event in reversed(events) if event.get("type") == "result"), {})
        if result.get("limit"):
            return "limited", result["text"]
        if code or not result.get("ok"):
            return super().ended(events, code) if code else ("failed", "The agent reported no result")
        return ("waiting", "an answer") if result.get("asks") else ("done", "")

    def said(self, events):
        return next((event["text"] for event in reversed(events) if event.get("type") == "result"), "")


def kill_turn(record, pid):
    """End the turn whose record is at `record` and whose waiter is `pid` at once, with all it started."""
    with system.held_job(record) as job:
        system.end_detached(job, pid, system.KILL)
        deadline = time.monotonic() + 10
        while system.detached_alive(job, pid) and time.monotonic() < deadline:
            time.sleep(0.02)


class TurnTest(DeckTest):
    def setUp(self):
        super().setUp()
        for task in ("7", "8"):
            (config.HOME / "tasks" / task).mkdir(parents=True)
        self.script, self.gate = config.HOME / "agent.py", config.HOME / "gate"
        self.script.write_text(AGENT, encoding="utf-8")
        self.work = config.HOME / "work"
        self.work.mkdir()
        self.addCleanup(self.end_turns)

    def end_turns(self):
        """End every turn a failed test left running. Windows removes no folder a process runs in, nor a file one
        has open, so there the deck's home goes once they have ended."""
        for noted in config.HOME.glob("tasks/*/turns/*/*.pid"):
            kill_turn(noted.with_suffix(".json"), int(noted.read_text(encoding="utf-8")))
        if WINDOWS:
            system.remove_tree(config.HOME)

    def pid(self, number=1, session_id="deck-7-1700000000"):
        """The pid the turn's waiter noted, once it has."""
        noted = config.HOME / "tasks/7/turns" / session_id / f"{number}.pid"
        deadline = time.monotonic() + 10
        while not noted.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return int(noted.read_text(encoding="utf-8"))

    def await_agent(self, session_id="deck-7-1700000000"):
        """Wait for the agent's first event. The waiter notes its pid before it starts the agent, so until then
        a signal to the waiter's group can reach the waiter alone, or miss an agent it is starting."""
        said, deadline = config.HOME / "tasks/7/turns" / session_id / "1.jsonl", time.monotonic() + 10
        while not said.read_bytes() and time.monotonic() < deadline:
            time.sleep(0.02)

    def start(self, name="deck-7-1700000000"):
        return Fake(self.script, self.gate).start(self.work, name, "Add a file", "dontAsk")

    def settle(self, worker, word, session_id="deck-7-1700000000"):
        """The listed session and its State once it reads `word`, from `worker`'s own reading of the files."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            session, = (item for item in worker.sessions() if item["id"] == session_id)
            if (now := worker.state(session)).word == word:
                return session, now
            time.sleep(0.05)
        self.fail(f"the turn never read {word}")

    def test_a_turn_runs_detached_and_the_deck_reads_its_result_after_restarting_mid_turn(self):
        started = subprocess.run([sys.executable, "-c", DECK, config.HOME, self.script, self.gate, self.work], cwd=ROOT,
                                 capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
        session_id = started.stdout.strip()
        session, now = self.settle(Fake(self.script, self.gate), "running")  # the deck after a restart
        self.assertEqual((session["id"], session["sessionId"], now), (session_id, session_id, workers.State("running", busy=True)))
        self.assertLessEqual(abs(session["startedAt"] / 1000 - time.time()), 10)
        pid = self.pid()
        if not WINDOWS:  # which has no sessions: there a job of the turn's own, and a console of its own
            self.assertEqual((os.getsid(pid), os.getpgid(pid)), (pid, pid))  # its own session, which the deck's stop left alone
        worker = Fake(self.script, self.gate)
        self.gate.write_text("fine", encoding="utf-8")
        session, now = self.settle(worker, "done")
        self.assertEqual((now.busy, now.ended), (False, False))
        self.assertEqual(worker.conversation(session["sessionId"]), ("Add a file: fine", {}))
        self.assertIn("starting the agent's own words", worker.logs(session_id))
        self.assertEqual((config.HOME / "tasks/7/turns" / session_id / "1.exit").read_text(encoding="utf-8"), "0")

    def test_a_turn_fails_on_a_non_zero_exit_or_when_its_stream_says_so(self):
        for task, said, reason in (("7", "3", "exit status 3"), ("8", "bad", "The agent reported no result")):
            with self.subTest(said=said):
                self.gate.write_text(said, encoding="utf-8")
                session_id = self.start(f"deck-{task}-1700000000")
                worker = Fake(self.script, self.gate)
                _, now = self.settle(worker, "failed", session_id)
                self.assertEqual((now.busy, now.ended), (False, True))
                self.assertIn(reason, worker.logs(session_id))

    def test_a_turn_whose_process_is_gone_without_an_exit_status_has_failed(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        self.await_agent()
        kill_turn(turns.last_turn(session_id, ".json"), self.pid())  # the waiter and the agent, before either can write a status
        _, now = self.settle(worker, "failed")
        self.assertTrue(now.ended)
        self.assertIn("ended without an exit status", worker.logs(session_id))

    def test_a_turn_whose_waiter_alone_is_gone_runs_until_its_agent_ends(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        waiter = self.pid()
        self.await_agent(session_id)  # so the waiter does not end before the agent runs
        os.kill(waiter, system.KILL)
        deadline = time.monotonic() + 10
        while system.alive(waiter) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(system.alive(waiter))
        self.assertEqual(worker.reading(session_id), ("running", ""))  # the agent still works in the worktree
        self.gate.write_text("fine", encoding="utf-8")
        self.settle(worker, "failed")
        self.assertIn("ended without an exit status", worker.logs(session_id))

    def test_a_turn_is_listed_from_the_moment_it_starts_and_one_that_cannot_start_hides_no_earlier_turn(self):
        started = []

        def spawn_and_stop(*args, **options):
            with self.assertRaises(OSError):  # the agent holds the turn's lock, but cannot write its record
                os.write(args[3], b"{}")
            started.append(real(*args, **options))
            raise Stopped  # the deck stops the moment the turn is started

        real = system.start_detached
        self.gate.write_text("fine", encoding="utf-8")
        with patch("deck.system.start_detached", spawn_and_stop), self.assertRaises(Stopped):
            self.start()
        self.addCleanup(started[0].wait, 10)
        session, _ = self.settle(Fake(self.script, self.gate), "done")
        self.assertEqual(session["id"], "deck-7-1700000000")
        path = config.HOME / "tasks/7/turns/deck-7-1700000000"
        with patch("deck.system.start_detached", side_effect=OSError("no such program")), \
                self.assertRaisesRegex(tools.Hold, "could not start"):
            turns.start_turn(path, ["agent"], self.work, ENV, "fake")
        session, _ = self.settle(Fake(self.script, self.gate), "done")
        self.assertEqual(Fake(self.script, self.gate).conversation(session["sessionId"]), ("Add a file: fine", {}))

    def test_a_turn_that_cannot_start_while_its_record_is_read_still_hides_no_earlier_turn(self):
        self.start()
        self.gate.write_text("fine", encoding="utf-8")
        self.settle(Fake(self.script, self.gate), "done")
        path, reading, pending, unlink = config.HOME / "tasks/7/turns/deck-7-1700000000", [], [], Path.unlink

        def read_and_fail(*args, **options):  # the record held open as the deck reads it, while the start fails
            reading.append(system.open_to_move(path / "2.json", os.O_RDONLY))
            raise OSError("no such program")

        def delete_pending(file, missing_ok=False):  # Windows keeps a removed file's name while a handle holds it open
            held = {os.fstat(handle).st_ino for handle in reading}
            if file.exists() and file.stat().st_ino in held:
                return pending.append(file)
            return unlink(file, missing_ok=missing_ok)
        try:
            with patch("deck.system.start_detached", read_and_fail), patch.object(Path, "unlink", delete_pending), \
                    self.assertRaisesRegex(tools.Hold, "could not start"):
                turns.start_turn(path, ["agent"], self.work, ENV, "fake")
            self.assertFalse((path / "2.json").exists())
            self.assertEqual(Fake(self.script, self.gate).reading(path.name), ("done", ""))
        finally:
            for handle in reading:
                os.close(handle)
            for file in pending:
                unlink(file, missing_ok=True)
        self.assertEqual(Fake(self.script, self.gate).reading(path.name), ("done", ""))

    def test_a_relative_deck_home_still_gets_the_turn_s_exit_status(self):
        here = Path.cwd()
        self.addCleanup(os.chdir, here)
        os.chdir(config.HOME.parent)
        self.gate.write_text("fine", encoding="utf-8")
        with patch("deck.config.HOME", Path(config.HOME.name)):
            session_id = self.start()  # the turn runs in the work folder, not the deck's own
            self.settle(Fake(self.script, self.gate), "done", session_id)
            self.assertEqual(Fake(self.script, self.gate).conversation(session_id), ("Add a file: fine", {}))

    def test_a_last_result_without_a_newline_is_read_once_the_turn_ended(self):
        self.gate.write_text("unended", encoding="utf-8")
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "done")
        self.assertEqual(worker.conversation(session_id), ("Add a file: unended", {}))

    def test_a_later_turn_of_the_session_is_the_one_followed(self):
        session_id = self.start()
        self.gate.write_text("fine", encoding="utf-8")
        worker = Fake(self.script, self.gate)
        self.settle(worker, "done")
        self.gate.unlink()
        self.assertEqual(turns.start_turn(config.HOME / "tasks/7/turns" / session_id, worker.command("Go on", "", "", "", (), ""), self.work, ENV, "fake"), 2)
        self.settle(worker, "running")
        self.gate.write_text("again", encoding="utf-8")
        session, _ = self.settle(worker, "done")
        self.assertEqual(worker.conversation(session["sessionId"]), ("Go on: again", {}))

    def test_only_a_task_s_session_name_starts_a_turn_and_an_agent_lists_only_its_own_turns(self):
        for name in ("deck-7", "../deck-7-1", "deck-7-1/x", "other-7-1"):
            with self.subTest(name=name), self.assertRaisesRegex(tools.Hold, "not a task's session"):
                self.start(name)
        self.gate.write_text("fine", encoding="utf-8")
        session_id = self.start()
        other = Fake(self.script, self.gate)
        other.name = "other"
        self.assertEqual([session["id"] for session in Fake(self.script, self.gate).sessions()], [session_id])
        self.assertEqual(other.sessions(), [])

    def test_an_event_line_still_being_written_is_not_read(self):
        path = config.HOME / "out.jsonl"
        path.write_bytes(b'{"type": "a"}\n[1]\nnope\n{"type": "b"}\n{"type": "c"}')
        self.assertEqual(turns.events(path), [{"type": "a"}, {"type": "b"}])
        self.assertEqual(turns.events(path, ended=True), [{"type": "a"}, {"type": "b"}, {"type": "c"}])
        self.assertEqual(turns.events(config.HOME / "none.jsonl"), [])


    def test_a_turn_that_asks_waits_and_an_answer_resumes_the_agent_s_own_session_with_it(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.gate.write_text("ask", encoding="utf-8")
        _, now = self.settle(worker, "waiting")
        self.assertEqual(now, workers.State("waiting", "an answer"))
        self.assertEqual(worker.conversation(session_id), ("Add a file: ask", {}))
        self.assertNotIn("an answer", worker.logs(session_id))
        self.gate.unlink()
        worker.answer(self.work, session_id, session_id, "Use blue")
        self.settle(worker, "running")
        with self.assertRaisesRegex(tools.Hold, "still running"):
            worker.answer(self.work, session_id, session_id, "Use red")
        self.gate.write_text("fine", encoding="utf-8")
        self.settle(worker, "done")
        self.assertEqual(worker.conversation(session_id), ("Use blue: fine", {}))
        path = config.HOME / "tasks/7/turns" / session_id
        first, second = (turns.events(path / f"{number}.jsonl", True)[0] for number in (1, 2))
        self.assertEqual(second["args"], ["--mode", "dontAsk", "--resume", first["session"]])  # as the first turn ran
        words, spoke = worker.heard(session_id)
        self.assertEqual([item["text"] for item in words], ["Use blue"])
        self.assertGreater(spoke, words[-1]["at"])

    def test_a_turn_stopped_at_a_limit_reads_limited_and_going_on_resumes_it(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.gate.write_text("limit", encoding="utf-8")
        _, now = self.settle(worker, "limited")
        self.assertEqual(now, workers.State("limited", "Add a file: limit"))
        self.gate.unlink()
        worker.answer(self.work, session_id, session_id)  # no words: go on
        self.settle(worker, "running")
        self.gate.write_text("fine", encoding="utf-8")
        self.settle(worker, "done")
        self.assertEqual((worker.conversation(session_id), worker.heard(session_id)[0]), (("continue: fine", {}), []))

    def test_an_answer_that_cannot_be_a_command_argument_is_refused_and_the_question_still_waits(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.gate.write_text("ask", encoding="utf-8")
        self.settle(worker, "waiting")
        with self.assertRaisesRegex(tools.Hold, "could not start"):
            worker.answer(self.work, session_id, session_id, "Use\0blue")
        self.assertEqual(turns.last(config.HOME / "tasks/7/turns" / session_id), 1)
        self.assertEqual(self.settle(worker, "waiting")[1], workers.State("waiting", "an answer"))

    def test_a_turn_whose_prompt_its_launcher_cannot_take_names_the_launcher_and_no_word_of_the_prompt(self):
        path, found = config.HOME / "tasks/7/turns/deck-7-1700000000", r"C:\Code\copilotCli\copilot.bat"

        def refused(args, *_, **__):  # as Windows's one line is written, before anything starts
            return system.cmd_argument(args[1])
        with patch("deck.system.start_detached", refused), patch("deck.system.program", return_value=found), \
                patch("deck.system.refuses_prompt", return_value="cmd.exe cannot pass it on"), \
                self.assertRaises(tools.Hold) as held:
            turns.start_turn(path, ["copilot", "--prompt=The secret\nplan"], self.work, ENV, "copilot")
        for words in ("could not start", found, "cmd.exe cannot pass it on", system.INSTALL["copilot"]):
            self.assertIn(words, str(held.exception))
        self.assertNotRegex(str(held.exception), "secret|plan")

    def test_a_next_turn_runs_as_the_first_turn_that_started_did_after_one_that_could_not(self):
        with patch("deck.system.start_detached", side_effect=OSError("no such program")), \
                self.assertRaisesRegex(tools.Hold, "could not start"):
            self.start()
        session_id = self.start()  # the same session again, its first number taken by the turn that could not start
        worker = Fake(self.script, self.gate)
        self.gate.write_text("ask", encoding="utf-8")
        self.settle(worker, "waiting")
        self.gate.unlink()
        worker.answer(self.work, session_id, session_id, "Use blue")
        self.gate.write_text("fine", encoding="utf-8")
        self.settle(worker, "done")
        path = config.HOME / "tasks/7/turns" / session_id
        first, nxt = (turns.events(path / f"{number}.jsonl", True)[0] for number in (2, 3))
        self.assertEqual(nxt["args"], ["--mode", "dontAsk", "--resume", first["session"]])

    def test_a_session_of_another_agent_is_not_read_as_a_turn_session(self):
        self.assertEqual(Fake(self.script, self.gate).heard("0b9f3c1e-5a7d-4e2b-9c8f-1d2e3f4a5b6c"), (None, 0.0))

    def test_an_answer_needs_a_session_of_the_agent_s_own_to_resume(self):
        path = config.HOME / "tasks/7/turns/deck-7-1700000000"
        turns.start_turn(path, [sys.executable, "-c", "pass"], self.work, ENV, "fake")
        worker = Fake(self.script, self.gate)
        self.settle(worker, "failed")
        with self.assertRaisesRegex(tools.Hold, "no session of its own"):
            worker.answer(self.work, path.name, path.name, "Use blue")
        self.assertEqual(turns.last(path), 1)

    def test_attach_opens_the_agent_s_own_session_once_its_turn_ended(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        with self.assertRaisesRegex(tools.Hold, "still running"):
            worker.attach(session_id)  # the owner and the turn would work in one worktree at once
        self.gate.write_text("ask", encoding="utf-8")
        self.settle(worker, "waiting")
        own = turns.events(config.HOME / "tasks/7/turns" / session_id / "1.jsonl", True)[0]["session"]
        self.assertEqual(worker.attach(session_id), ["fake-agent", "--resume", own])

    def test_attach_takes_only_an_own_session_id_that_is_a_session_id(self):
        path = config.HOME / "tasks/7/turns/deck-7-1700000000"
        worker = Fake(self.script, self.gate)
        for own in ("x; rm -rf ~", "-x", "a" * 65, ""):
            with self.subTest(own=own):
                said = f'print(\'{{"type": "started", "session": "{own}"}}\')'
                turns.start_turn(path, [sys.executable, "-c", said], self.work, ENV, "fake")
                self.settle(worker, "failed")
                with self.assertRaisesRegex(tools.Hold, "no session of its own"):
                    worker.attach(path.name)

    def test_stop_ends_a_running_turn_and_its_agent_and_the_turn_reads_stopped(self):
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        pid = self.pid()
        worker.stop(session_id)
        self.assertFalse(system.lock_held(config.HOME / "tasks/7/turns" / session_id / "1.json"))  # nor waiter nor agent runs
        self.assertEqual(worker.state({"id": session_id}), workers.State("stopped", ended=True))
        self.gate.write_text("fine", encoding="utf-8")  # an agent left running would now end its turn done
        time.sleep(0.3)
        self.assertEqual(worker.reading(session_id), ("stopped", ""))
        self.assertFalse(system.alive(pid))

    def test_a_turn_s_record_is_in_place_while_it_runs(self):
        launch, seen = system.start_detached, []

        def placed_first(args, status, pid, lock, **options):  # the record as it is the moment the waiter starts
            record = Path(status).with_suffix(".json")
            seen.append((turns.read_record(record.parent, 1).get("agent"), system.lock_held(record),
                         list(record.parent.glob("*.tmp"))))
            return launch(args, status, pid, lock, **options)
        with patch("deck.system.start_detached", placed_first):
            session_id = self.start()
        self.assertEqual(seen, [("fake", True, [])])
        record = turns.last_turn(session_id, ".json")
        self.await_agent()
        self.assertEqual((record.name, turns.read_record(record.parent, 1)["agent"]), ("1.json", "fake"))
        self.assertEqual(list(record.parent.glob("*.tmp")), [])
        self.assertTrue(system.lock_held(record))
        self.gate.write_text("7", encoding="utf-8")
        self.settle(Fake(self.script, self.gate), "failed")
        self.assertEqual(turns.exit_status(record.parent, 1), 7)

    def test_stop_asks_the_agent_to_end_before_it_makes_it(self):
        path, asked = config.HOME / "tasks/7/turns/deck-7-1700000000", config.HOME / "asked"
        # Short sleeps: Python on Windows runs a signal's handler only once a sleep is over.
        agent = (f"import pathlib, signal, sys, time; ends = lambda *_: (pathlib.Path({str(asked)!r}).touch(), sys.exit(0)); "
                 f"signal.signal({ASKED}, ends); print('{{}}', flush=True); [time.sleep(0.02) for _ in range(3000)]")
        turns.start_turn(path, [sys.executable, "-c", agent], self.work, ENV, "fake")
        self.await_agent()
        Fake(self.script, self.gate).stop(path.name)
        self.assertTrue(asked.exists())
        self.assertEqual(Fake(self.script, self.gate).reading(path.name), ("stopped", ""))

    def test_stop_forces_a_turn_that_ignores_being_asked_and_leaves_an_ended_turn_alone(self):
        path = config.HOME / "tasks/7/turns/deck-7-1700000000"
        stubborn = f"import signal, time; signal.signal({ASKED}, signal.SIG_IGN); print('{{}}', flush=True); time.sleep(60)"
        turns.start_turn(path, [sys.executable, "-c", stubborn], self.work, ENV, "fake")
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        while not (path / "1.jsonl").read_text(encoding="utf-8"):  # SIGTERM is ignored from here on
            time.sleep(0.02)
        with patch("deck.turns.STOP_SECONDS", 0.5):
            worker.stop(path.name)
        self.assertEqual(worker.reading(path.name), ("stopped", ""))
        self.gate.write_text("fine", encoding="utf-8")
        session_id = self.start("deck-8-1700000000")
        self.settle(worker, "done", session_id)
        worker.stop(session_id)  # nothing runs: nothing to stop
        self.assertEqual(worker.reading(session_id), ("done", ""))

    def test_stop_ends_what_the_turn_started_that_ignores_being_asked_and_holds_no_lock(self):
        path = config.HOME / "tasks/7/turns/deck-7-1700000000"
        # The agent starts a child in its own process group, which ignores SIGTERM and does not inherit the
        # turn's lock, then waits; the agent itself ends when asked.
        child = f"import signal, time; signal.signal({ASKED}, signal.SIG_IGN); print('{{}}', flush=True); time.sleep(60)"
        agent = (f"import json, subprocess, sys, time; child = subprocess.Popen([sys.executable, '-c', {child!r}]); "
                 "print(json.dumps({'child': child.pid}), flush=True); time.sleep(60)")
        turns.start_turn(path, [sys.executable, "-c", agent], self.work, ENV, "fake")
        worker = Fake(self.script, self.gate)
        self.settle(worker, "running")
        deadline = time.monotonic() + 10
        while len((path / "1.jsonl").read_text(encoding="utf-8").splitlines()) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)  # the child ignores SIGTERM from here on
        pid, = (event["child"] for event in turns.events(path / "1.jsonl", True) if "child" in event)
        with patch("deck.turns.STOP_SECONDS", 1):
            worker.stop(path.name)
        deadline = time.monotonic() + 5
        while system.alive(pid) and time.monotonic() < deadline:  # launchd reaps it once it is killed
            time.sleep(0.02)
        self.assertFalse(system.alive(pid))
        self.assertEqual(worker.reading(path.name), ("stopped", ""))

    def test_what_a_session_used_adds_up_its_turns(self):
        self.gate.write_text("ask", encoding="utf-8")
        session_id = self.start()
        worker = Fake(self.script, self.gate)
        self.settle(worker, "waiting")
        self.assertEqual(worker.spent(session_id), 1)
        worker.answer(self.work, session_id, session_id, "Use blue")
        self.settle(worker, "waiting")
        self.assertEqual((worker.spent(session_id), worker.spent("0b9f3c1e-5a7d-4e2b-9c8f-1d2e3f4a5b6c")), (2, 0))
        self.assertEqual(workers.Claude().spent(session_id), 0)


class TurnTaskTest(ProjectTest):
    """A task whose project's worker is the fake turn-based agent, moved by the deck's own loop."""

    def setUp(self):
        super().setUp()
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.script, self.gate = config.HOME / "agent.py", config.HOME / "gate"
        self.script.write_text(AGENT, encoding="utf-8")
        registry = patch.dict(workers.WORKERS, {"fake": Fake(self.script, self.gate)})
        registry.start()
        self.addCleanup(registry.stop)
        self.cfg["projects"]["demo"] = self.cfg["projects"]["demo"] | {"worker": {"agent": "fake", "model": "", "effort": ""},
                                                                        "test": ""}  # Windows holds a task with one at its start
        self.addCleanup(TurnTest.end_turns, self)

    def pass_until(self, number, check):
        """The task once a pass of the loop leaves it as `check` wants."""
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            tasks.tick(self.cfg, workers.sessions(self.cfg), None)
            if check(task := tasks.get(number)):
                return task
            time.sleep(0.05)
        self.fail(f"the task never got there: {tasks.get(number)}")

    def test_the_owner_answers_a_question_the_agent_ended_its_turn_on_and_the_next_turn_sees_it(self):
        number = tasks.add(self.cfg, "demo", "command", "Pick a colour", "Add a file")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        with self.assertRaisesRegex(tools.Hold, "not waiting"):
            tasks.answer(self.cfg, task, "Use blue")
        self.gate.write_text("ask", encoding="utf-8")
        task = self.pass_until(number, lambda task: task.get("waiting"))
        self.assertEqual((task["state"], task["waiting"], task["asked"]), ("working", "an answer", "Add a file: ask"))
        self.assertTrue(web.needs_you(task))
        with self.assertRaisesRegex(tools.Hold, "Say what"):
            tasks.answer(self.cfg, task, "  ")
        self.gate.unlink()
        tasks.answer(self.cfg, task, "Use blue")
        task = tasks.get(number)
        self.assertEqual((task["state"], tasks.waiting(task), "asked" in task), ("working", "", False))
        self.gate.write_text("fine", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        self.assertEqual((task["last"], [item["text"] for item in task["messages"]]), ("Use blue: fine", ["Use blue"]))

        # The agent replied; a further word from the owner, sent through the deck's API, is its next turn too.
        self.gate.unlink()
        self.assertEqual(web.deck_call(self.cfg, "POST", f"/api/task/{number}/answer", {}, {"words": "Now red"})["state"], "working")
        self.gate.write_text("again", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        self.assertEqual((task["last"], task["heard"]), ("Now red: again", 2))

    def test_a_task_whose_turns_reach_their_agent_s_cap_is_held_and_its_turn_stopped(self):
        self.cfg["projects"]["demo"]["agents"] = self.cfg["projects"]["demo"]["agents"] | {"fake": {"cap": 2}}
        number = tasks.add(self.cfg, "demo", "command", "Pick a colour", "Add a file")["id"]
        self.gate.write_text("ask", encoding="utf-8")
        task = self.pass_until(number, lambda task: task.get("waiting"))
        self.assertEqual(web.task_view(task)["attach"], ["fake-agent", "--resume", turns.events(
            config.HOME / "tasks" / str(number) / "turns" / task["session_id"] / "1.jsonl", True)[0]["session"]])
        self.gate.unlink()
        tasks.answer(self.cfg, task, "Use blue")  # the second turn's first event reaches the cap of 2
        task = self.pass_until(number, lambda task: task["state"] == "held")
        self.assertIn("cap of 2", task["reason"])
        self.assertIn("agents.fake.cap", task["reason"])
        self.assertEqual(workers.WORKERS["fake"].reading(task["session_id"]), ("stopped", ""))
        self.assertEqual((web.task_view(task)["attachable"], web.task_view(task)["attach"][:2]), (True, ["fake-agent", "--resume"]))

    def test_retry_with_the_cap_unchanged_holds_the_task_again_and_starts_no_turn(self):
        self.cfg["projects"]["demo"]["agents"] = self.cfg["projects"]["demo"]["agents"] | {"fake": {"cap": 1}}
        number = tasks.add(self.cfg, "demo", "command", "Pick a colour", "Add a file")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "held")  # the first turn's first event reaches it
        sessions = sorted((config.HOME / "tasks" / str(number) / "turns").iterdir())
        tasks.retry(self.cfg, task)
        task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual(task["state"], "held")
        self.assertIn("cap of 1", task["reason"])
        self.assertEqual(sorted((config.HOME / "tasks" / str(number) / "turns").iterdir()), sessions)

    def test_a_running_turn_is_not_attachable_and_a_task_with_no_cap_runs_on(self):
        number = tasks.add(self.cfg, "demo", "command", "Pick a colour", "Add a file")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.assertEqual((web.task_view(task)["attachable"], web.task_view(task)["attach"]), (False, None))
        self.gate.write_text("fine", encoding="utf-8")
        self.pass_until(number, lambda task: task["state"] == "answered")

    def test_what_the_owner_told_an_earlier_round_s_other_agent_is_kept(self):
        earlier = "0b9f3c1e-5a7d-4e2b-9c8f-1d2e3f4a5b6c"
        task = {"id": "7", "worker": "fake", "session_uuid": "deck-7-1700000000", "earlier": [earlier],
                "messages": [{"session": earlier, "at": 1.0, "text": "Use blue"}]}
        self.assertEqual(tasks.hear(task), ([], 0.0))
        self.assertEqual(task["messages"], [{"session": earlier, "at": 1.0, "text": "Use blue"}])

    def test_an_agent_that_asks_mid_turn_is_answered_in_its_own_session(self):
        task = {"id": "1", "state": "answered", "worker": "claude"}
        with self.assertRaisesRegex(tools.Hold, "in its own session"):
            tasks.answer(self.cfg, task, "Use blue")


class ExitStatusTest(DeckTest):
    def test_a_program_of_the_command_s_name_in_the_folder_it_runs_in_is_not_taken_for_it(self):
        # A worktree may hold any file: an agent is started by its name, and found in PATH alone.
        work, status, lock = config.HOME / "work", config.HOME / "1.exit", config.HOME / "1.lock"
        work.mkdir(parents=True)
        if WINDOWS:
            shutil.copy(Path(os.environ["SYSTEMROOT"]) / "System32" / "hostname.exe", work / "deck-decoy.exe")
        else:
            (work / "deck-decoy").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            (work / "deck-decoy").chmod(0o755)
        with lock.open("xb") as record:
            child = system.start_detached(["deck-decoy"], status, config.HOME / "1.pid", record.fileno(), cwd=work,
                                          stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.assertEqual((child.wait(10), status.read_text(encoding="utf-8")), (0, "127"))

    def test_the_waiter_writes_how_the_command_ended_and_holds_the_lock_while_it_runs(self):
        config.HOME.mkdir(parents=True)
        for args, code in (([sys.executable, "-c", "import time; time.sleep(0.3); raise SystemExit(4)"], "4"),
                           (["/nonexistent/agent"], "127"),
                           ([sys.executable, "-c", f"import os; os.kill(os.getpid(), {system.KILL})"], "9" if WINDOWS else "-9")):
            with self.subTest(code=code):
                status, lock = config.HOME / f"{code}.exit", config.HOME / f"{code}.lock"
                self.assertFalse(system.lock_held(lock))  # no such file
                pid = config.HOME / f"{code}.pid"
                with lock.open("xb") as record:
                    system.lock_now(record.fileno())
                    child = system.start_detached(args, status, pid, record.fileno(), stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.assertTrue(system.lock_held(lock) or status.exists())
                self.assertEqual(child.wait(10), 0)
                self.assertEqual((status.read_text(encoding="utf-8"), system.lock_held(lock)), (code, False))
                self.assertEqual(pid.read_text(encoding="utf-8"), str(child.pid))
