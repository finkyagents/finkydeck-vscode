"""Claude Code can go on listing a session as working and idle once its turn is over. The loop then goes by the
session's transcript and job state: these tests write both, and list the session as Claude Code does."""

import json
import os
import time
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from support import ProjectTest

from deck import tasks, tools, workers

PASSES = 6  # more than the loop needs to be sure that a turn is over


class IdleSessionTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.claude = Path(self.temp.name) / "claude-config"
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude)  # ProjectTest puts the environment back
        self.began = time.time()
        self.rows = [self.typed(-600, "the brief")]
        self.job()

    def stamp(self, seconds):
        return datetime.fromtimestamp(self.began + seconds, UTC).isoformat()

    def typed(self, seconds, text):
        return {"type": "user", "isSidechain": False, "origin": {"kind": "human"}, "timestamp": self.stamp(seconds),
                "message": {"role": "user", "content": text}}

    def said(self, seconds, text, stop="end_turn", **message):
        return {"type": "assistant", "isSidechain": False, "timestamp": self.stamp(seconds),
                "message": {"model": "claude-opus-5-5", "stop_reason": stop, "content": [{"type": "text", "text": text}]} | message}

    def talk(self, *rows):
        """Add rows to the session's transcript, and write it."""
        self.rows += rows
        path = self.claude / "projects" / "-x" / "uuid-0.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in self.rows), encoding="utf-8")

    def job(self, **state):
        """Write the session's job state: idle with nothing in flight, but for what `state` says."""
        path = self.claude / "jobs" / "id0" / "state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"state": "working", "tempo": "idle", "inFlight": {"tasks": 0, "queued": 0}} | state),
                        encoding="utf-8")

    def started(self, kind="dev"):
        tasks.add(self.cfg, "demo", kind, "Add a file", "Create a.txt")
        return self.tick()[0]

    def idle(self, passes=1):
        """The task after `passes` passes that list its session as working and idle."""
        for _ in range(passes):
            task, = self.tick("working", status="idle")
        return task


class LoopTest(IdleSessionTest):
    def test_a_finished_turn_still_listed_as_working_is_collected_within_a_few_passes(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file."))
        self.assertEqual(self.idle()["state"], "working")  # one idle reading is not enough
        task = self.idle(tasks.IDLE_PASSES - 1)
        self.assertEqual((task["state"], tasks.report(task)), ("testing", "Did the work.\n"))
        self.assertEqual(self.fake.stopped, [])
        self.assertNotIn("rested", task)

    def test_the_turn_an_answer_started_is_collected_when_the_listing_stays_on_working(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Shall I fix the other one too?"))
        self.job(state="blocked", tempo="blocked", needs="whether to fix the other one")
        task, = self.tick("blocked")
        self.assertEqual((tasks.waiting(task), task["asked"]), ("your input", "whether to fix the other one"))
        self.job()
        self.talk(self.typed(30, "Fix it here"))
        task, = self.tick("working", status="busy")
        self.assertEqual(tasks.waiting(task), "")
        self.talk(self.said(60, "Fixed it."))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_an_answer_and_its_turn_that_land_before_the_blocked_listing_is_handled_are_collected(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Shall I fix the other one too?"))
        listed_at = time.time()
        while time.time() <= listed_at:  # the clock of Python before 3.13 on Windows moves every 15.6 ms
            time.sleep(0.001)
        answered = time.time() - self.began
        self.talk(self.typed(answered, "No"), self.said(answered, "Then it is done."))
        task, = self.tick("blocked", listed_at=listed_at)  # as the session was before the answer
        self.assertEqual(tasks.waiting(task), "your input")
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_finished_turn_is_collected_while_a_background_helper_still_runs(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file."))
        self.job(tempo="active", inFlight={"tasks": 1, "queued": 0, "kinds": ["local_agent"]})
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def overdue(self, by):
        """Move the task's launch back, so that its stage_minutes ran out `by` seconds ago."""
        task, = tasks.load_all()
        tasks.save(task | {"launched": time.time() - self.cfg["stage_minutes"] * 60 - by})

    def test_a_turn_seen_over_before_the_stage_deadline_is_not_stopped_while_it_is_confirmed(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file."))
        self.idle()
        self.overdue(1)
        task = self.idle(tasks.IDLE_PASSES - 1)
        self.assertEqual((task["state"], self.fake.stopped, task.get("overran")), ("testing", [], None))

    def test_words_after_the_stage_deadline_do_not_put_it_off(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file."))
        self.overdue(120)
        task = self.idle()
        self.assertEqual((self.fake.stopped, task["overran"]), (["id0"], self.cfg["stage_minutes"]))

    def test_a_session_idle_before_its_first_request_is_not_collected(self):
        self.edit(self.started(), "one\n")
        self.assertEqual(self.idle(PASSES)["state"], "working")  # no transcript yet
        self.talk()
        self.assertEqual(self.idle(PASSES)["state"], "working")  # the brief alone

    def test_a_session_idle_between_an_answer_and_its_turn_is_not_collected(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Tell me which one to fix."))
        self.job(state="blocked", tempo="blocked", needs="which one to fix")
        self.tick("blocked")
        self.job()
        task = self.idle(PASSES)  # the answer is not in the transcript yet: its last words are those it waits on
        self.assertEqual((task["state"], tasks.waiting(task), task["asked"]), ("working", "your input", "which one to fix"))
        self.talk(self.typed(30, "The first"))
        task = self.idle(PASSES)
        self.assertEqual((task["state"], tasks.waiting(task)), ("working", ""))

    def test_a_turn_that_ended_on_a_question_waits_on_the_owner(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file.\n\n**Shall I add a second one?**"))
        self.job(needs="an answer it was given before")
        task = self.idle(PASSES)
        self.assertEqual((task["state"], tasks.waiting(task)), ("working", "your input"))
        self.assertEqual(task["asked"], "Added the file.\n\n**Shall I add a second one?**")
        self.assertIn("waiting_since", task)
        self.talk(self.typed(30, "No"))
        self.assertEqual(tasks.waiting(self.idle()), "")
        self.talk(self.said(60, "Then it is done."))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_turn_that_ended_on_a_quoted_question_is_collected(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Updated the FAQ entry:\n\n> How do I reset my password?"))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_turn_that_ended_on_a_wrapped_quoted_question_is_collected(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Updated the FAQ entry:\n\n> How do I reset\nmy password?"))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_question_under_a_quoted_heading_waits_on_the_owner(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "> The old entry\n> ===\nShall I keep it?"))
        task = self.idle(PASSES)
        self.assertEqual((task["state"], tasks.waiting(task)), ("working", "your input"))

    def test_a_quoted_underline_is_a_heading_only_under_quoted_text(self):
        for words in ("> The old entry\n> =\nShall I keep it?", "> The old entry\n> -\nShall I keep it?",
                      "> The old\nentry\n> --\nShall I keep it?", "> The old entry\n> ===\nof May\nShall I keep it?"):
            with self.subTest(words=words):
                self.assertTrue(tools.asks(words))
        for words in ("> ===\nshall I?", "Sums:\n> ===\nshall I?", "> The old entry\n>\n> ===\nshall I?",
                      "> The old entry\n===\nshall I?"):
            with self.subTest(words=words):
                self.assertFalse(tools.asks(words))

    def test_a_turn_that_ended_under_a_nested_quote_of_equals_signs_is_collected(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "> Notes from the FAQ\n> > ===\nHow do I reset my password?"))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_quoted_underline_is_a_heading_only_at_the_depth_of_the_quoted_paragraph(self):
        for words in ("> > The old entry\n> > ===\nShall I keep it?", "> > The old\n> entry\n> > ===\nShall I keep it?"):
            with self.subTest(words=words):
                self.assertTrue(tools.asks(words))
        for words in ("> Notes\n> > ===\nshall I?", "> > The old entry\n> ===\nshall I?"):
            with self.subTest(words=words):
                self.assertFalse(tools.asks(words))

    def test_only_a_line_that_carries_a_quoted_paragraph_on_is_quoted(self):
        for words in ("> **How do I reset**\n  my password?", "> one\ntwo\nthree?", "> - How do I reset\nmy password?"):
            with self.subTest(words=words):
                self.assertFalse(tools.asks(words))
        for words in ("> The old entry.\n\nShall I keep it?", "> The old entry.\n>\nShall I keep it?",
                      "> The old entry.\n- Shall I keep it?", "> The old entry.\n1. Shall I keep it?",
                      "> # The old entry\nShall I keep it?", "> The old entry.\n## Next\nShall I keep it?",
                      "> ```\n> code\n> ```\nShall I keep it?", "> The old entry.\n---\nShall I keep it?"):
            with self.subTest(words=words):
                self.assertTrue(tools.asks(words))

    def test_only_idle_passes_in_a_row_on_the_same_words_count(self):
        self.edit(self.started(), "one\n")
        self.talk(self.said(-60, "Added the file."))
        self.idle(tasks.IDLE_PASSES - 1)
        self.tick("working", status="busy")
        self.assertEqual(self.idle(tasks.IDLE_PASSES - 1)["state"], "working")
        self.talk(self.typed(-50, "And a test"), self.said(-40, "Added the test."))
        self.assertEqual(self.idle(tasks.IDLE_PASSES - 1)["state"], "working")
        self.assertEqual(self.idle()["state"], "testing")

    def test_words_from_before_a_wake_do_not_end_the_turn_it_starts(self):
        task = self.started()
        self.edit(task, "one\n")
        self.talk(self.said(-60, "Added the file."))
        tasks.save(task | {"woken": self.began, "wakes": 1})
        self.assertEqual(self.idle(PASSES)["state"], "working")
        self.talk(self.said(60, "Went on, and finished."))
        self.assertEqual(self.idle(tasks.IDLE_PASSES)["state"], "testing")

    def test_a_commands_finished_turn_is_its_reply(self):
        self.started("command")
        self.talk(self.said(-60, "Next is the parser."))
        task = self.idle(tasks.IDLE_PASSES)
        self.assertEqual((task["state"], task["last"]), ("answered", "Next is the parser."))


class RestedTest(IdleSessionTest):
    """What Claude's worker reads as the last words of a turn that is over."""

    def rested(self, state="working", status="idle"):
        return workers.WORKERS["claude"].rested({"id": "id0", "sessionId": "uuid-0", "state": state, "status": status})

    def test_the_last_reply_of_an_idle_session_ends_its_turn(self):
        self.talk(self.said(-60, "Added the file."), {"type": "system", "subtype": "turn_duration"},
                  self.said(-30, "a helper's words", stop="tool_use") | {"isSidechain": True})
        self.assertEqual(self.rested(), (tools.when({"timestamp": self.stamp(-60)}), False))
        for listed in ({"state": "running"}, {"status": "busy"}, {"status": "waiting"}, {"status": None}):
            with self.subTest(listed=listed):
                self.assertIsNone(self.rested(**listed))

    def test_a_job_with_work_in_flight_or_no_state_to_read_has_not_ended_its_turn(self):
        self.talk(self.said(-60, "I will wait for the run."))
        for state in ({"tempo": "active"}, {"inFlight": {"tasks": 1, "queued": 0}}, {"inFlight": {"tasks": 0, "queued": 1}},
                      {"inFlight": "unknown"}):
            with self.subTest(state=state):
                self.job(**state)
                self.assertIsNone(self.rested())
        for kinds, queued in ((["local_bash"], 0), (["local_agent", "local_bash"], 0), (["local_agent"], 1), ([], 0)):
            with self.subTest(kinds=kinds, queued=queued):
                self.job(inFlight={"tasks": 1, "queued": queued, "kinds": kinds})
                self.assertIsNone(self.rested())
        (self.claude / "jobs" / "id0" / "state.json").unlink()
        self.assertIsNone(self.rested())

    def test_a_reply_cut_short_or_followed_by_more_has_not_ended_its_turn(self):
        result = {"type": "user", "timestamp": self.stamp(-50), "message": {"content": [{"type": "tool_result", "content": "ok"}]}}
        for name, rows in {
                "a tool call": [self.said(-60, "Running it.", stop="tool_use")],
                "a tool's result": [self.said(-60, "Running it.", stop="tool_use"), result],
                "a reply still written": [self.said(-60, "Running", stop=None)],
                "Claude Code's own words": [self.said(-60, "You've hit your limit", model="<synthetic>")],
                "the owner's next words": [self.said(-60, "Done."), self.typed(-50, "Go on")]}.items():
            with self.subTest(name), patch.object(self, "rows", self.rows[:1]):
                self.talk(*rows)
                self.assertIsNone(self.rested())

    def test_last_words_that_end_on_a_question_mark_ask_the_owner(self):
        for text, asks in {"Done.\n\nShall I go on?": True, "**Shall I go on?** ": True, "(Shall I go on?)": True,
                           "Was it slow? It is fast now.": False,
                           'Added the FAQ entry "How do I reset it?"': False, "Renamed it to `empty?`": False, "I have no questions.": False,
                           "The entry:\n\n> How do I reset it?": False, "The entry:\n\n  > **How do I reset it?**": False,
                           "> How do I reset it?\n\nShall I add it?": True, "Is the count now > 0?": True}.items():
            with self.subTest(text), patch.object(self, "rows", self.rows[:1]):
                self.talk(self.said(-60, text))
                self.assertEqual(self.rested()[1], asks)


if __name__ == "__main__":
    unittest.main()
