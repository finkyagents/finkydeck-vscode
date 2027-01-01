"""Keep going: an epic's switch, kept in a private file, and the passes that start its ready tickets by
themselves, within its room, never twice, and never after the switch, a pause or a stop. gh answers for
the fake board acme/1."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.keep") is None:
    raise unittest.SkipTest("deck/keep.py is not here yet")

import threading
import time
from pathlib import Path
from unittest.mock import patch

from support import ProjectTest, private, unreadable

from deck import board, config, keep, tasks, tools, web


class KeepTest(ProjectTest):
    def setUp(self):
        super().setUp()
        for kept in (board.CACHE, board.WATCHED, board.GONE, board.LISTED, board.VIEWER):  # the board's copies are the process's own
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        patcher = patch.dict(keep.FAILED)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.widgets()
        self.github.issue(30, "Area A, phase 0", "kind:implementation", sub=(8, 0))
        self.stop = threading.Event()

    def ticket(self, number, body="nothing", *labels, parent=30, **extra):
        """A ready implementation ticket under the epic #30 (or `parent`), whose Blocked by line is `body`."""
        node = self.github.issue(number, f"Ticket {number}", "kind:implementation", "ready-for-agent", *labels, parent=parent,
                                 **extra)
        node["content"]["body"] = f"**Blocked by:** {body}\n"
        return node

    def issues(self):
        return sorted(task["issue"] for task in tasks.load_all())

    def test_keep_going_starts_an_epics_ready_tickets_by_itself_within_its_room(self):
        self.cfg["max_parallel"] = 2
        github = self.github
        for number in (31, 32, 33, 34):
            self.ticket(number)
        self.ticket(35, "nothing", "guarded")
        self.ticket(36, parent=29)  # another epic's
        board.view(self.cfg, "acme/1")
        self.assertEqual(keep.on_board("acme/1"), {})
        for item, on in (("PVTI_31", True), ("PVTI_30", "yes"), ("PVTI_30", None), ("x", True), (None, True), ("PVTI_99", True)):
            with self.assertRaises(tools.Hold, msg=(item, on)):
                keep.switch(self.cfg, item, on)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(tasks.load_all(), [])  # nothing is switched on
        self.assertEqual(list(keep.switch(self.cfg, "PVTI_30", True)), ["PVTI_30"])
        self.assertTrue(private(keep.path()))

        (config.HOME / "paused").touch()
        keep.tick(self.cfg, self.stop)
        self.assertEqual(tasks.load_all(), [])  # paused: nothing starts
        (config.HOME / "paused").unlink()
        keep.tick(self.cfg, self.stop)
        started = {task["issue"]: task for task in tasks.load_all()}
        self.assertEqual(sorted(started), [31, 32])  # lowest numbers first, max_parallel of them
        self.assertEqual(started[31]["history"][-1]["text"], "Started by Keep going on #30")
        keep.tick(self.cfg, self.stop)
        self.assertEqual(len(tasks.load_all()), 2)  # no room until one of them reaches you

        # #31 waits for your review: it no longer holds the epic's room. #33 was taken meanwhile; #34 starts.
        task = tasks.get(started[31]["id"])
        task["state"] = "ready"
        tasks.save(task)
        github.items["PVTI_33"]["content"]["assignees"]["nodes"] = [{"login": "bob"}]
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31, 32, 34])
        log = [line["text"] for line in keep.on_board("acme/1")["PVTI_30"]["log"]]
        self.assertEqual(log[-2:], ["#33 did not start: Issue #33 is assigned to bob; run it from its card",
                                    f"Started #34 as task #{next(t['id'] for t in tasks.load_all() if t['issue'] == 34)}"])
        # A ticket that did not start waits before another try, so GitHub is not asked again on every pass.
        github.calls.clear()
        for number in (32, 34):
            task = tasks.get(next(t["id"] for t in tasks.load_all() if t["issue"] == number))
            task["state"] = "pr_open"
            tasks.save(task)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(github.ops(), [])  # #33 waits RETRY_AFTER; #35 is guarded and #36 is another epic's
        self.assertEqual(len(tasks.load_all()), 3)

        self.assertEqual(keep.switch(self.cfg, "PVTI_30", False), {})
        keep.FAILED.clear()
        github.items["PVTI_33"]["content"]["assignees"]["nodes"] = []
        board.sync("acme/1", full=True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(len(tasks.load_all()), 3)  # switched off
        keep.path().write_text("not json", encoding="utf-8")
        self.assertEqual(keep.load(), {})

    def test_a_ticket_whose_task_lints_holds_the_epics_room(self):
        self.cfg["max_parallel"] = 1
        for number in (31, 32):
            self.ticket(number)
        board.view(self.cfg, "acme/1")
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        task, = tasks.load_all()
        task["state"] = "linting"
        tasks.save(task)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31])  # its lint run still checks it
        task["state"] = "ready"
        tasks.save(task)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31, 32])

    def test_keep_going_stops_when_told_rechecks_blockers_and_never_starts_a_ticket_twice(self):
        self.cfg["max_parallel"] = 5
        github = self.github
        for number in (31, 32, 33):
            self.ticket(number)
        self.ticket(34, "Done before, #29")
        self.ticket(35, assignees=("me",))
        self.ticket(36)["content"]["closedByPullRequestsReferences"]["nodes"] = [
            {"number": 88, "state": "OPEN", "url": "https://github.com/acme/widgets/pull/88"}]
        github.issue(29, "Done before", "kind:implementation", state="CLOSED", status="Done", parent=30)
        board.sync("acme/1", full=True)
        shown = {row["number"]: row for row in board.view(self.cfg, "acme/1")["items"]}
        self.assertEqual(shown[36]["flow"]["batch"], False)  # an open pull request: someone works it
        board.VIEWER["login"] = None  # as after a restart, with your login not read yet
        with self.assertRaisesRegex(tools.Hold, "^Keep going is not on for that epic$"):
            keep.switch(self.cfg, "PVTI_30", False)
        keep.switch(self.cfg, "PVTI_30", True)
        # An epic whose board cannot be read is noted on its band and never stops the others.
        with keep.LOCK:
            epics = keep.load()
            keep.save({"PVTI_00": {"board": "acme/9", "epic": "acme/widgets#1", "log": []}, **epics})

        # Switched off just before #32 was assigned (here, while it was read again): #32 and #33 never start.
        real_refresh = board.refresh

        def refresh(key, item):
            if item == "PVTI_32":
                keep.switch(self.cfg, "PVTI_30", False)
            return real_refresh(key, item)
        with patch("deck.board.refresh", refresh):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31])
        self.assertNotIn("acme/widgets#32", [edit[0] for edit in self.fake.edits()])
        self.assertIn("Keep going could not read this epic", keep.load()["PVTI_00"]["log"][-1]["text"])

        # Paused just before #32: the same.
        keep.switch(self.cfg, "PVTI_30", True)

        def pause(key, item):
            if item == "PVTI_32":
                (config.HOME / "paused").touch()
            return real_refresh(key, item)
        with patch("deck.board.refresh", pause):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31])
        (config.HOME / "paused").unlink()

        # #29 was reopened since the board was read: #34 waits. #35, assigned to you, starts once your login is
        # read. #36 has an open pull request. #31 was rejected: Keep going never starts it again.
        task = tasks.get(tasks.load_all()[0]["id"])
        task["state"] = "rejected"
        tasks.save(task)
        github.items["PVTI_29"]["content"]["state"] = "OPEN"
        board.VIEWER["login"] = None
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31, 32, 33, 35])
        log = [line["text"] for line in keep.load()["PVTI_30"]["log"]]
        self.assertIn("#34 did not start: Issue #34 still waits on #29", log)
        # What this switch-on started; #31 is kept out by its own (rejected) task.
        self.assertEqual(sorted(keep.load()["PVTI_30"]["started"]), ["PVTI_32", "PVTI_33", "PVTI_35"])

        # Switched off after its epic left the board: the switch still goes.
        board.merge_row("acme/1", drop="PVTI_30")
        self.assertEqual(keep.switch(self.cfg, "PVTI_30", False), {})
        # Saved as the board's copy is: a link in its place is replaced, never written through.
        victim = Path(self.temp.name) / "victim"
        victim.write_text("keep me", encoding="utf-8")
        keep.path().unlink()
        keep.path().symlink_to(victim)
        keep.save({})
        self.assertEqual((victim.read_text(encoding="utf-8"), keep.path().is_symlink()), ("keep me", False))

    def test_a_ticket_whose_rejected_task_was_retired_is_not_started(self):
        self.cfg["max_parallel"] = 5
        for number in (31, 32):
            self.ticket(number)
        # You ran #31 by hand and rejected its task; the ticket stays open and ready. Long after, its record
        # is retired.
        task = tasks.add(self.cfg, "widgets", "dev", "Ticket 31", "Fix", issue=31)
        task["state"] = "rejected"
        tasks.save(task)
        with tasks.LOCK:
            self.assertEqual(tasks.retire(self.cfg, time.time() + 31 * 86400), [task["id"]])
        self.assertEqual(tasks.load_all(), [])
        board.view(self.cfg, "acme/1")
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [32])
        self.assertEqual(keep.load()["PVTI_30"]["started"], ["PVTI_32"])
        # The board says which tickets the switch leaves out, one with a task now or one whose record is gone, so the
        # question before it is switched on does not name them. Run ready still takes #31.
        shown = web.board_call(self.cfg, "GET", "/api/board", {"owner": "acme", "number": "1"}, {})
        self.assertEqual(sorted(shown["keep_skips"]), ["PVTI_31", "PVTI_32"])
        self.assertTrue(next(row for row in shown["items"] if row["number"] == 31)["flow"]["batch"])
        # Only that record keeps #31 out: without it, the next pass starts #31.
        (config.HOME / "tasks" / tasks.RETIRED_ISSUES).unlink()
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31, 32])

    def test_a_retirement_history_that_cannot_be_read_starts_nothing(self):
        self.ticket(31)
        board.view(self.cfg, "acme/1")
        keep.switch(self.cfg, "PVTI_30", True)
        kept = config.HOME / "tasks" / tasks.RETIRED_ISSUES
        kept.parent.mkdir(parents=True, exist_ok=True)
        # It might name #31; until it can be read, the pass starts nothing and says why on the band.
        kept.write_text("not json", encoding="utf-8")
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [])
        self.assertIn("Keep going could not read this epic", keep.load()["PVTI_30"]["log"][-1]["text"])
        # Which tickets had a task is then unknown, which is not that each had one, and the board still opens.
        shown = web.board_call(self.cfg, "GET", "/api/board", {"owner": "acme", "number": "1"}, {})
        self.assertIsNone(shown["keep_skips"])
        kept.write_text('{"issues": []}', encoding="utf-8")
        with unreadable(kept):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [])
        # Read again, it lets the ticket start.
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31])

    def test_keep_going_reads_a_blocked_by_line_past_the_body_preview(self):
        self.cfg["max_parallel"] = 5
        self.ticket(32)
        self.ticket(37)["content"]["body"] = "x" * board.BODY_LIMIT + "\n**Blocked by:** Build it, #32\n"
        board.view(self.cfg, "acme/1")
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [32])  # #37 waits on #32, which is still open
        _, _, head = keep.epic_of("PVTI_30")
        with self.assertRaisesRegex(tools.Hold, "^Issue #37 still waits on #32$"):
            keep.start(self.cfg, "acme/1", head, "PVTI_37", "me", None)

    def test_neither_keep_going_nor_run_ready_starts_a_ticket_github_links_to_an_open_blocker(self):
        self.cfg["max_parallel"] = 5
        for number in (31, 32, 33):
            self.ticket(number)
        self.github.link("I_31", ("acme/site", 8, "OPEN"))
        self.github.link("I_32", ("acme/site", 8, "CLOSED"))
        board.view(self.cfg, "acme/1")
        self.github.link("I_33", ("acme/site", 9, "OPEN"))  # linked since the board was read
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [32])
        self.assertIn("#33 did not start: Issue #33 still waits on acme/site#9",
                      [line["text"] for line in keep.on_board("acme/1")["PVTI_30"]["log"]])
        answer = web.run_ready(self.cfg, "PVTI_30", ["PVTI_31", "PVTI_33"])
        self.assertEqual((answer["started"], [one["reason"] for one in answer["skipped"]]),
                         ([], ["Issue #31 still waits on acme/site#8", "Issue #33 still waits on acme/site#9"]))

    def test_a_blocker_github_links_is_read_again_before_its_ticket_starts(self):
        self.ticket(31)
        self.github.issue(29, "Done before", "kind:implementation", state="CLOSED", status="Done")
        self.github.link("I_31", ("acme/widgets", 29, "CLOSED"))
        board.view(self.cfg, "acme/1")
        self.github.items["PVTI_29"]["content"]["state"] = "OPEN"  # reopened since the board was read
        _, _, head = keep.epic_of("PVTI_30")
        with self.assertRaisesRegex(tools.Hold, "^Issue #31 still waits on #29$"):
            keep.start(self.cfg, "acme/1", head, "PVTI_31", "me", None)

    def test_a_pass_builds_the_boards_lookups_once_for_all_of_an_epics_tickets(self):
        for number in range(31, 37):
            self.ticket(number, "nothing", "guarded")  # looked at in each pass, and never started by it
        board.view(self.cfg, "acme/1")
        keep.switch(self.cfg, "PVTI_30", True)
        with patch.object(board, "open_tasks", wraps=board.open_tasks) as working, \
                patch.object(board, "states_of", wraps=board.states_of) as states:
            keep.tick(self.cfg, self.stop)
        self.assertEqual((working.call_count, states.call_count, self.issues()), (1, 1, []))

    def test_a_ticket_no_longer_under_the_epic_is_not_started(self):
        self.ticket(31)
        self.ticket(39, parent=None)  # under no epic
        board.view(self.cfg, "acme/1")
        board.viewer()
        _, _, head = keep.epic_of("PVTI_30")
        with self.assertRaisesRegex(tools.Hold, "^Issue #39 is not a sub-issue of #30 any more$"):
            keep.start(self.cfg, "acme/1", head, "PVTI_39", "me", None)
        with self.assertRaisesRegex(tools.Hold, "^That item is on another board$"):
            keep.start(self.cfg, "acme/2", head, "PVTI_31", "me", None)
        self.assertEqual(keep.start(self.cfg, "acme/1", head, "PVTI_31", "me", None)["board"]["item_id"], "PVTI_31")


if __name__ == "__main__":
    unittest.main()
