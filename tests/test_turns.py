"""A fake turn-based agent runs turns through the base: detached from the deck, its JSON lines in the task's
folder, and followed from those files alone after the deck restarts."""

import json
import os
import signal
import subprocess
import sys
import textwrap
import time

from support import ROOT, DeckTest

from deck import config, system, tools, turns, workers

# The fake agent: prints a first event, waits until its gate file appears, then prints a result naming the
# prompt and the gate's text, and exits with the status the gate's text names.
AGENT = textwrap.dedent("""\
    import json, pathlib, sys, time
    gate, prompt = pathlib.Path(sys.argv[1]), sys.argv[2]
    print(json.dumps({"type": "started"}), flush=True)
    print("not json", flush=True)
    while not gate.exists():
        time.sleep(0.02)
    said = gate.read_text(encoding="utf-8")
    print("starting the agent's own words", file=sys.stderr, flush=True)
    print(json.dumps({"type": "result", "text": f"{prompt}: {said}", "ok": said != "bad"}), flush=True)
    sys.exit(int(said) if said.isdigit() else 0)
    """)
# A deck of its own that starts a turn with Fake below and exits, as a deck stopped mid-turn would.
DECK = textwrap.dedent("""\
    import sys
    from pathlib import Path
    sys.path.insert(0, "tests")
    from deck import config
    from test_turns import Fake
    config.HOME = Path(sys.argv[1])
    print(Fake(Path(sys.argv[2]), Path(sys.argv[3])).start(sys.argv[4], "deck-7-1700000000", "Add a file", "dontAsk"))
    """)


class Fake(turns.Turns):
    """A turn-based agent: the fake agent above, done when its result event says ok."""

    name = "fake"

    def __init__(self, script, gate):
        self.script, self.gate = script, gate

    def command(self, prompt, mode, model, effort, add_dirs, settings):
        return [sys.executable, "-I", str(self.script), str(self.gate), prompt]

    def outcome(self, events):
        results = [event for event in events if event.get("type") == "result"]
        return "" if results and results[-1]["ok"] else "The agent reported no result"

    def said(self, events):
        return next((event["text"] for event in reversed(events) if event.get("type") == "result"), "")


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
        """End every turn a failed test left running."""
        for record in config.HOME.glob("tasks/*/turns/*/*.json"):
            system.end_group(json.loads(record.read_text(encoding="utf-8"))["pid"], signal.SIGKILL)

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
        pid = json.loads((config.HOME / "tasks/7/turns" / session_id / "1.json").read_text(encoding="utf-8"))["pid"]
        self.assertEqual((os.getsid(pid), os.getpgid(pid)), (pid, pid))  # its own session, which the deck's stop leaves alone
        self.assertNotIn(pid, [child.pid for child in tools.CHILDREN])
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
        turn = config.HOME / "tasks/7/turns" / session_id / "1.json"
        record = json.loads(turn.read_text(encoding="utf-8"))
        system.end_group(record["pid"], signal.SIGKILL)  # the waiter and the agent, before either can write a status
        _, now = self.settle(worker, "failed")
        self.assertTrue(now.ended)
        self.assertIn("ended without an exit status", worker.logs(session_id))

    def test_a_later_turn_of_the_session_is_the_one_followed(self):
        session_id = self.start()
        self.gate.write_text("fine", encoding="utf-8")
        worker = Fake(self.script, self.gate)
        self.settle(worker, "done")
        self.gate.unlink()
        self.assertEqual(turns.start_turn(config.HOME / "tasks/7/turns" / session_id, worker.command("Go on", "", "", "", (), ""), self.work, {}, "fake"), 2)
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
        path.write_bytes(b'{"type": "a"}\n[1]\nnope\n{"type": "b"}\n{"type": "c"')
        self.assertEqual(turns.events(path), [{"type": "a"}, {"type": "b"}])
        self.assertEqual(turns.events(config.HOME / "none.jsonl"), [])


class ExitStatusTest(DeckTest):
    def test_the_waiter_writes_how_the_command_ended_and_holds_the_lock_while_it_runs(self):
        config.HOME.mkdir(parents=True)
        for args, code in (([sys.executable, "-c", "import time; time.sleep(0.3); raise SystemExit(4)"], "4"),
                           (["/nonexistent/agent"], "127"),
                           ([sys.executable, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"], "-9")):
            with self.subTest(code=code):
                status, lock = config.HOME / f"{code}.exit", config.HOME / f"{code}.lock"
                self.assertFalse(system.lock_held(lock))  # no such file
                with lock.open("xb") as record:
                    system.lock_now(record.fileno())
                    child = system.start_detached(args, status, record.fileno(), stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                self.assertTrue(system.lock_held(lock) or status.exists())
                self.assertEqual(child.wait(10), 0)
                self.assertEqual((status.read_text(encoding="utf-8"), system.lock_held(lock)), (code, False))
