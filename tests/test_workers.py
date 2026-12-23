"""A stand-in worker runs tasks through the loop, which leaves out what its capabilities say it cannot do."""

import time
import unittest
from unittest.mock import patch

from support import ProjectTest
from windows_gaps import skip_gaps

from deck import tasks, tools, web, workers

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists


class Double(workers.Worker):
    """Detached sessions, no live questions, no quota reading; each session is in the State its test sets."""

    name = "double"
    capabilities = workers.Capabilities(detached=True, live_questions=False, quota=False)

    def __init__(self):
        self.started, self.stopped, self.asked, self.answered = [], [], [], []
        self.now = {}  # session id -> State

    def start(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=(), budget=None,
              skills=()):
        self.started.append({"cwd": cwd, "name": name, "prompt": prompt, "model": model, "effort": effort})
        session_id = f"d{len(self.started)}"
        self.now[session_id] = workers.State("running", busy=True)
        return session_id

    def sessions(self, pass_env=()):
        return [{"id": session_id, "sessionId": f"words-{session_id}"} for session_id in self.now]

    def state(self, session):
        return self.now[session["id"]]

    def question(self, session_id, previews=True):
        self.asked.append(session_id)
        return "Which way?"

    def conversation(self, session_uuid):
        return f"Last words of {session_uuid}", {}

    def heard(self, session_uuid):
        return [], 0.0

    def answer(self, cwd, session_uuid, session_id, words=None, pass_env=()):
        self.answered.append(session_id)

    def attach(self, session_id):
        return ["double", "open", session_id]

    def stop(self, session_id, pass_env=()):
        self.stopped.append(session_id)
        self.now[session_id] = workers.State("stopped")

    def logs(self, session_id, pass_env=()):
        return f"log of {session_id}"

    def has_room(self, since):
        return True  # so only the missing capability keeps a limited session from being woken

    def usage(self, session_uuid):
        return {"double-1": {"input": 3, "cache_write": 0, "cache_read": 0, "output": 5}}


class Twin(Double):
    """Another worker whose sessions have the same ids as Double's."""

    name = "twin"

    def sessions(self, pass_env=()):
        return [{"id": session_id, "sessionId": f"twin-{session_id}"} for session_id in self.now]


class WorkerTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.double = Double()
        registry = patch.dict(workers.WORKERS, {"double": self.double})
        registry.start()
        self.addCleanup(registry.stop)
        self.cfg["projects"]["demo"] = self.cfg["projects"]["demo"] | {"worker": {"agent": "double", "model": "d-large", "effort": ""},
                                                                     "repo": "o/r"}

    def pass_with(self, word, detail=""):
        """One pass of the loop, in which every session of the double reports `word`."""
        for session_id in self.double.now:
            self.double.now[session_id] = workers.State(word, detail, busy=word in ("running", "waiting"))
        # The deck reads a listing taken at the moment a session was launched as one taken before it, and the clock of
        # Python before 3.13 on Windows moves every 15.6 ms: this pass's listing comes once it has moved.
        began = time.time()
        while time.time() <= began:
            time.sleep(0.001)
        tasks.tick(self.cfg, workers.sessions(self.cfg), None)
        return tasks.load_all()

    def started_task(self):
        added = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.pass_with("running")
        return tasks.get(added["id"])

    def test_a_task_runs_through_the_loop_on_another_worker(self):
        task = self.started_task()
        self.assertEqual((task["state"], task["worker"], task["session_id"], task["model"]), ("working", "double", "d1", "d-large"))
        self.assertEqual(self.fake.launched, [])  # Claude started nothing
        self.assertIn("Create a.txt", self.double.started[0]["prompt"])
        self.assertEqual(self.double.started[0]["cwd"], tasks.work(task))
        self.edit(task, "done\n")
        for state in ("testing", "reviewing", "ready"):
            task, = self.pass_with("done")
            self.assertEqual(task["state"], state)
        self.assertEqual(task["usage"], {"words-d1": {"double-1": {"input": 3, "cache_write": 0, "cache_read": 0, "output": 5}}})
        tasks.accept(self.cfg, task)
        tasks.merge(self.cfg, task)
        self.assertEqual(tasks.get(task["id"])["state"], "merged")

    def test_a_worker_is_not_asked_for_questions_or_woken_without_the_capability(self):
        self.started_task()
        task, = self.pass_with("waiting", "approval")
        self.assertEqual((task["waiting"], task["asked"], self.double.asked), ("approval", "Last words of words-d1", []))
        # Nothing would wake it once its limit resets, so its task is held for Retry.
        task, = self.pass_with("limited", "Out of credit")
        self.assertEqual((task["state"], task["held_from"], self.double.answered), ("held", "working", []))
        self.assertIn("Out of credit", task["reason"])

    def test_a_failed_session_holds_and_reject_stops_through_the_worker(self):
        task = self.started_task()
        tasks.reject(self.cfg, task)
        self.assertEqual(self.double.stopped, ["d1"])
        task = self.started_task()
        self.pass_with("failed")
        self.assertEqual((task["session_id"], tasks.get(task["id"])["state"], tasks.get(task["id"])["reason"]),
                         ("d2", "held", "The background session failed"))

    def test_the_task_view_and_log_go_through_the_task_s_worker(self):
        task = self.started_task()
        self.assertTrue(web.task_view(task, self.cfg)["attachable"])
        with patch("deck.system.program", return_value="/bin/claude"):
            self.assertEqual(web.task_read(self.cfg, task, "log", {}), {"text": "log of d1"})
        with patch.object(Double, "capabilities", workers.Capabilities(False, False, False)):
            self.assertFalse(web.task_view(task, self.cfg)["attachable"])

    def test_a_session_claude_lists_as_stopped_or_failed_has_ended_whatever_its_status(self):
        def stop(session, pass_env=()):
            raise tools.Hold(f"`claude stop {session}` failed")
        for state in ("stopped", "failed"):
            with patch("deck.tools.stop", stop), patch("deck.tools.sessions", lambda *_, s=state: [{"id": "c1", "state": s, "status": "waiting"}]):
                tasks.halt(self.cfg, {"session_id": "c1"})
        working = [{"id": "c1", "state": "idle", "status": "waiting"}]
        with patch("deck.tools.stop", stop), patch("deck.tools.sessions", lambda *_: working), \
                self.assertRaisesRegex(tools.Hold, "Could not stop the session c1"):
            tasks.halt(self.cfg, {"session_id": "c1"})


class ChoiceTest(unittest.TestCase):
    def test_the_listing_asks_each_detached_worker_once_and_an_agent_with_no_worker_runs_as_claude(self):
        double, claude_only = Double(), {"projects": {"a": {"worker": {"agent": "gemini"}}, "b": {}}}
        self.assertEqual({workers.of(claude_only, "a"), workers.of(claude_only, "b"), workers.named("")}, {workers.WORKERS["claude"]})
        double.now = {"d1": workers.State("running")}
        cfg = {"projects": {"a": {"worker": {"agent": "double"}}, "b": {"worker": {"agent": "double"}}}}
        with patch.dict(workers.WORKERS, {"double": double}), patch("deck.tools.sessions", return_value=[{"id": "c1"}]) as claude:
            self.assertEqual(workers.sessions(cfg), [{"id": "d1", "sessionId": "words-d1", "worker": "double"}])
            self.assertEqual(workers.sessions({"projects": {}}, ["X"]), [{"id": "c1", "worker": "claude"}])
            claude.assert_called_once_with(["X"])
            double.capabilities = workers.Capabilities(False, False, False)
            self.assertEqual(workers.sessions(cfg), [])

    def test_a_task_saved_before_tasks_named_their_worker_is_followed_as_claude_s(self):
        found = [{"state": "working"}, {"state": "answered", "worker": "double"}, {"state": "ready", "worker": "twin"}]
        with patch.dict(workers.WORKERS, {"double": Double(), "twin": Twin()}):
            self.assertEqual(tasks.followed(found), ["claude", "double"])

    def test_two_workers_listing_the_same_session_id_each_follow_their_own(self):
        double, twin = Double(), Twin()
        double.now = twin.now = {"d1": workers.State("running")}
        cfg = {"projects": {"a": {"worker": {"agent": "double"}}, "b": {"worker": {"agent": "twin"}}}}
        with patch.dict(workers.WORKERS, {"double": double, "twin": twin}), patch("deck.tools.sessions", return_value=[{"id": "d1"}]):
            listing = workers.sessions(cfg) + workers.sessions({"projects": {}})
            for name, words in (("double", "words-d1"), ("twin", "twin-d1"), ("", None)):
                self.assertEqual(tasks.listed({"worker": name, "session_id": "d1"}, listing).get("sessionId"), words)

    def test_claude_reads_a_blocked_session_as_limited_or_waiting(self):
        claude = workers.WORKERS["claude"]
        with patch("deck.tools.rate_limited", return_value="You've hit your limit"):
            self.assertEqual(claude.state({"id": "c", "state": "blocked"}), ("limited", "You've hit your limit", True, False))
        with patch("deck.tools.rate_limited", return_value=""):
            self.assertEqual(claude.state({"id": "c", "state": "blocked", "waitingFor": "dialog"}), ("waiting", "dialog", True, False))
        self.assertEqual(claude.state({"id": "c", "state": "done", "status": "busy"}), ("done", "", True, False))
        self.assertEqual(claude.state({"id": "c", "state": "idle"}), ("running", "", False, False))
        self.assertEqual(claude.state({"id": "c", "state": "stopped", "status": "waiting"}), ("waiting", "", True, True))
        self.assertEqual(claude.attach("c"), ["claude", "attach", "c"])


if __name__ == "__main__":
    unittest.main()
