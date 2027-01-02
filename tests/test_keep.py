"""Keep going: the switch of an epic or of a whole project, kept in a private file, and the passes that start
its ready tickets by themselves, within its room, never twice, and never after the switch, a pause or a stop.
gh answers for the fake board acme/1."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.keep") is None:
    raise unittest.SkipTest("deck/keep.py is not here yet")

import copy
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

    # The switch of a whole project

    def two_epics(self):
        """The epics #30 and #40 of the project widgets, whose tickets have Priorities that cross both."""
        self.github.issue(40, "Area B, phase 0", "kind:implementation", sub=(3, 0))
        for number, parent, priority in ((31, 30, "Low"), (32, 30, None), (33, 30, "High"), (41, 40, "Urgent"), (42, 40, "High")):
            self.ticket(number, parent=parent, priority=priority)

    def project_on(self):
        board.view(self.cfg, "acme/1")
        return keep.switch_project(self.cfg, "widgets", True)["widgets"]

    def in_order(self):
        """The issues of the deck's tasks, in the order they were queued."""
        return [task["issue"] for task in sorted(tasks.load_all(), key=lambda task: task["id"])]

    def finish(self, *numbers, state="ready"):
        for task in tasks.load_all():
            if task["issue"] in numbers:
                tasks.save(task | {"state": state})

    def project_log(self):
        return [line["text"] for line in keep.load("projects")["widgets"]["log"]]

    def test_a_projects_switch_starts_the_tickets_of_all_its_epics_in_priority_order_within_its_cap(self):
        self.cfg["max_parallel"] = 5
        self.cfg["projects"]["widgets"]["max_parallel"] = 2
        self.two_epics()
        shown = self.project_on()
        self.assertEqual((shown["boards"], shown["notice"], shown["log"]), (["acme/1"], "", []))
        self.assertTrue(private(keep.path()))
        tasks.add(self.cfg, "demo", "research", "Another project's", "Find out")  # it holds no room of this project
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [None, 41, 33])  # Urgent first, then the lower number of the two High
        self.assertEqual(tasks.load_all()[-1]["history"][-1]["text"], "Started by Keep going on the project widgets")
        keep.tick(self.cfg, self.stop)
        self.assertEqual(len(tasks.load_all()), 3)  # the cap: no room until one of them reaches you
        self.finish(41, 33)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order()[3:], [42, 31])
        self.finish(42, 31, state="pr_open")
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order()[5:], [32])  # the one with no Priority comes last
        self.assertEqual(self.project_log()[0][:11], "Started #41")
        # Off: nothing more starts, and an epic's switch was never on.
        self.assertEqual(keep.switch_project(self.cfg, "widgets", False), {})
        self.assertEqual(keep.load(), {})

    def test_the_decks_max_parallel_still_bounds_a_projects_switch(self):
        self.two_epics()
        for deck, cap, room in ((1, 0, 1), (2, 5, 2), (3, 0, 3)):  # 0: the project sets no cap of its own
            self.cfg["max_parallel"], self.cfg["projects"]["widgets"]["max_parallel"] = deck, cap
            self.project_on()
            keep.tick(self.cfg, self.stop)
            self.assertEqual(len(tasks.load_all()), room, (deck, cap))

    def test_a_task_you_started_yourself_counts_against_the_projects_cap(self):
        self.cfg["projects"]["widgets"]["max_parallel"] = 1
        self.two_epics()
        mine = tasks.add(self.cfg, "widgets", "research", "Yours", "Find out")
        self.project_on()
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [None])  # neither switch goes past the cap
        tasks.save(mine | {"state": "ready"})
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [None, 31])  # the epic's switch goes first, lowest number first

    def test_a_projects_switch_leaves_out_what_had_a_task_is_guarded_or_has_no_open_epic(self):
        self.cfg["max_parallel"] = 9
        self.github.issue(50, "Closed epic", "kind:implementation", sub=(1, 0), state="CLOSED")
        self.ticket(31, priority="Low")
        self.ticket(32, "nothing", "guarded", priority="Urgent")
        self.ticket(33, parent=None, priority="Urgent")
        self.ticket(34, parent=29, priority="Urgent")  # its epic is not on the board
        self.ticket(35, parent=50, priority="Urgent")
        self.ticket(36, "Build it, #31", priority="Urgent")
        for number in (37, 38):
            self.ticket(number, priority="Urgent")
            task = tasks.add(self.cfg, "widgets", "dev", f"Ticket {number}", "Fix", issue=number)
            tasks.save(task | {"state": "rejected"})
            if number == 37:  # its record is gone by now; the other's is still there
                with tasks.LOCK:
                    self.assertEqual(tasks.retire(self.cfg, time.time() + 31 * 86400), [task["id"]])
        self.project_on()
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [38, 31])
        self.assertEqual(self.project_log(), ["Started #31 as task #3"])  # the others were never tried

    def test_a_projects_switch_starts_nothing_while_the_deck_is_paused_or_stopping(self):
        self.two_epics()
        self.project_on()
        (config.HOME / "paused").touch()
        keep.tick(self.cfg, self.stop)
        self.assertEqual(tasks.load_all(), [])
        (config.HOME / "paused").unlink()
        real_refresh = board.refresh

        def then(act):
            def refresh(key, item):
                if item == "PVTI_33":  # the second in order: just before it is assigned
                    act()
                return real_refresh(key, item)
            return patch("deck.board.refresh", refresh)
        with then((config.HOME / "paused").touch):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [41])
        (config.HOME / "paused").unlink()
        with then(lambda: keep.switch_project(self.cfg, "widgets", False)):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [41])
        self.project_on()
        with then(self.stop.set):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [41])
        self.assertNotIn("acme/widgets#33", [edit[0] for edit in self.fake.edits()])

    def switched_off_at(self, owner, name, call, switch, key):
        """One pass with the switch `key` turned off, on another thread, during the `call`th call of `owner.name`. Whether
        the ticket was reserved by the time the switch-off returned, and whether it returned during that call."""
        switch(self.cfg, key, True)
        real, calls, reserved, during = getattr(owner, name), [], [], []

        def off():
            switch(self.cfg, key, False)
            reserved.append(bool(tasks.STARTING) or bool(tasks.load_all()))
        other = threading.Thread(target=off)

        def patched(*args):
            calls.append(None)
            if len(calls) == call:
                other.start()
                other.join(1)
                during.append(not other.is_alive())
            return real(*args)
        with patch.object(owner, name, patched):
            keep.tick(self.cfg, self.stop)
        other.join(30)
        return reserved, during

    def test_a_ticket_is_never_reserved_after_its_switch_off_returns(self):
        self.ticket(31)
        board.view(self.cfg, "acme/1")
        for kind, switch, key in (("epic", keep.switch, "PVTI_30"), ("project", keep.switch_project, "widgets")):
            with self.subTest(kind):
                # During the last scan of the task history (the pass's own came first): off at once, nothing starts.
                self.assertEqual(self.switched_off_at(keep, "had_task", 2, switch, key), ([False], [True]))
                self.assertEqual(tasks.load_all(), [])
        # After the last look at the switch: the switch-off returns only once the ticket is reserved.
        self.assertEqual(self.switched_off_at(tasks, "settled", 1, keep.switch_project, "widgets"), ([True], [False]))
        self.assertEqual(self.issues(), [31])

    def test_a_switch_goes_off_while_other_work_holds_the_task_lock(self):
        self.project_on()
        keep.switch(self.cfg, "PVTI_30", True)
        for kind, switch, key in (("epic", keep.switch, "PVTI_30"), ("project", keep.switch_project, "widgets")):
            with self.subTest(kind):
                other = threading.Thread(target=switch, args=(self.cfg, key, False))
                with tasks.LOCK:  # as the task loop holds it while it asks GitHub about open pull requests
                    other.start()
                    other.join(10)
                    returned = not other.is_alive()
                other.join(30)
                self.assertTrue(returned)

    def test_an_epics_switch_and_its_projects_never_start_one_ticket_twice(self):
        self.cfg["max_parallel"] = 9
        self.two_epics()
        self.project_on()
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, self.stop)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [31, 32, 33, 41, 42])  # #30's by its own switch, the rest by the project's
        self.assertEqual(sorted(keep.load("projects")["widgets"]["started"]), ["PVTI_41", "PVTI_42"])
        # With every record of its task gone, what one switch started still keeps the other from it.
        with patch.object(keep, "had_task", lambda cfg, all_tasks: set()), patch.object(tasks, "load_all", list):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(len(tasks.load_all()), 5)

    def test_a_ticket_on_two_boards_starts_once(self):
        self.cfg["max_parallel"] = 9
        self.ticket(31)
        self.project_on()
        entry = copy.deepcopy(board.CACHE["acme/1"])
        entry["project"]["key"] = "acme/2"
        entry["items"] = {f"{item}b": row | {"item": f"{item}b"} for item, row in entry["items"].items()}
        board.CACHE["acme/2"] = entry
        keep.tick(self.cfg, self.stop)
        self.assertEqual((self.issues(), len(self.project_log())), ([31], 1))
        self.assertEqual(keep.load("projects")["widgets"]["boards"], ["acme/1", "acme/2"])  # a board opened since counts too

    def test_a_board_read_without_priority_starts_by_number_and_the_switch_says_so(self):
        self.cfg["max_parallel"] = 2
        self.github.issue_fields = False  # the App may not read the organization's issue fields
        self.two_epics()
        said = "The deck reads no Priority on acme/1, so tickets there start by issue number"
        self.assertEqual(self.project_on()["notice"], said)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [31, 32])
        self.assertEqual(keep.projects_on("acme/1")["widgets"]["notice"], said)
        self.github.issue_fields = True  # granted since: the order is Priority's from the next full read
        board.sync("acme/1", full=True)
        self.finish(31, 32)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [31, 32, 41, 33])
        self.assertEqual(keep.projects_on("acme/1")["widgets"]["notice"], "")

    def test_a_projects_switch_is_checked_kept_and_still_goes_when_its_project_has(self):
        self.two_epics()
        with self.assertRaisesRegex(tools.Hold, "^No board the deck has read has an open epic of the project widgets; open its board first$"):
            keep.switch_project(self.cfg, "widgets", True)
        board.view(self.cfg, "acme/1")
        for name, on, said in (("ghost", True, "no project named ghost"), ("widgets", "yes", "true or false"),
                               ("widgets", False, "not on for that project"), ("demo", True, "No board the deck has read")):
            with self.assertRaisesRegex(tools.Hold, said, msg=(name, on)):
                keep.switch_project(self.cfg, name, on)
        keep.switch(self.cfg, "PVTI_30", True)
        self.project_on()
        self.assertEqual(list(keep.load()), ["PVTI_30"])  # each kind of switch is kept beside the other
        keep.switch(self.cfg, "PVTI_30", False)
        self.assertEqual(list(keep.load("projects")), ["widgets"])
        self.assertEqual((keep.projects_on("acme/2"), list(keep.projects_on())), ({}, ["widgets"]))

        # After a restart the pass reads the board from its saved copy.
        board.CACHE.clear()
        self.cfg["max_parallel"] = 1
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [41])

        # The name means another repository since: nothing starts there until you switch it on again.
        self.finish(41)
        self.cfg["projects"]["widgets"]["repo"] = "acme/other"
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.in_order(), [41])
        self.assertIn("was switched on for acme/widgets", self.project_log()[-1])

        # Its project left config.toml: nothing starts, and the switch still goes.
        del self.cfg["projects"]["widgets"]
        keep.tick(self.cfg, self.stop)
        self.assertEqual(keep.switch_project(self.cfg, "widgets", False), {})
        keep.path().write_text('{"projects": {"../x": {"boards": []}, "a": {"repo": "a/b", "boards": [5]}, "b": []}}', encoding="utf-8")
        self.assertEqual(keep.load("projects"), {})

    def test_a_board_that_cannot_be_read_is_named_and_the_others_still_start(self):
        self.ticket(31)
        self.project_on()
        with keep.LOCK:
            found = keep.load("projects")
            found["widgets"]["boards"] = ["acme/1", "acme/9"]
            keep.save(found, "projects")
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [31])
        self.assertIn("Board acme/9 could not be read", self.project_log()[0])

    def meanwhile(self, item, act):
        """Do `act` while the ticket `item` is read again: after a pass chose it, before it is assigned."""
        real_refresh = board.refresh

        def refresh(key, read):
            if read == item:
                act()
            return real_refresh(key, read)
        return patch("deck.board.refresh", refresh)

    def test_a_task_queued_while_a_ticket_is_read_again_counts_against_the_cap(self):
        self.two_epics()
        self.project_on()
        for deck, cap in ((5, 1), (1, 0)):  # the project's own cap, then the deck's
            self.cfg["max_parallel"], self.cfg["projects"]["widgets"]["max_parallel"] = deck, cap
            mine = []
            with self.meanwhile("PVTI_41", lambda mine=mine: mine.append(tasks.add(self.cfg, "widgets", "research", "Yours", "Find out"))):
                keep.tick(self.cfg, self.stop)
            self.assertEqual([task["id"] for task in tasks.load_all() if task["state"] == "queued"], [mine[0]["id"]], (deck, cap))
            tasks.save(mine[0] | {"state": "ready"})
        # An epic's switch is under its project's cap too.
        keep.switch_project(self.cfg, "widgets", False)
        keep.switch(self.cfg, "PVTI_30", True)
        self.cfg["max_parallel"], self.cfg["projects"]["widgets"]["max_parallel"] = 5, 1
        with self.meanwhile("PVTI_31", lambda: tasks.add(self.cfg, "widgets", "research", "Yours", "Find out")):
            keep.tick(self.cfg, self.stop)
        self.assertEqual([issue for issue in self.in_order() if issue], [])
        self.assertNotIn("acme/widgets#31", [edit[0] for edit in self.fake.edits()])

    def test_a_ticket_you_rejected_while_it_was_read_again_is_not_started(self):
        self.cfg["max_parallel"] = 1
        self.ticket(31)
        self.project_on()

        def reject():
            task = tasks.add(self.cfg, "widgets", "dev", "Ticket 31", "Fix", issue=31)
            tasks.save(task | {"state": "rejected"})
        with self.meanwhile("PVTI_31", reject):
            keep.tick(self.cfg, self.stop)
        self.assertEqual([task["state"] for task in tasks.load_all()], ["rejected"])
        self.assertNotIn("acme/widgets#31", [edit[0] for edit in self.fake.edits()])

    def test_a_projects_switch_starts_nothing_when_its_issues_repository_changes_under_it(self):
        self.public()
        self.ticket(31)
        board.view(self.cfg, "acme/1")
        keep.switch_project(self.cfg, "demo", True)

        def reload():  # the old repository's tickets now run in its own checkout, widgets
            self.cfg["projects"]["demo"] = self.cfg["projects"]["demo"] | {"issues_repo": "acme/other"}
            self.cfg["projects"]["widgets"]["workflows"] = {"dev": "implement-issue"}
        with self.meanwhile("PVTI_31", reload):
            keep.tick(self.cfg, self.stop)
        self.assertEqual(tasks.load_all(), [])

    def test_a_projects_board_stays_watched_while_it_has_no_open_epic(self):
        self.project_on()
        self.github.items["PVTI_30"]["content"]["state"] = "CLOSED"
        board.sync("acme/1", full=True)
        keep.tick(self.cfg, self.stop)
        board.WATCHED.clear()  # the watch a client's read began has run out
        keep.tick(self.cfg, self.stop)
        self.assertEqual(board.watched(), ["acme/1"])
        self.github.issue(40, "Area B, phase 0", "kind:implementation", sub=(1, 0))
        self.ticket(41, parent=40)
        for key in board.watched():  # what the board's loop reads again
            board.sync(key, full=True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual(self.issues(), [41])

    def test_a_public_projects_switch_starts_the_tickets_of_its_issues_repository(self):
        self.public()
        self.ticket(31)
        board.view(self.cfg, "acme/1")
        with self.assertRaises(tools.Hold):
            keep.switch_project(self.cfg, "widgets", True)  # it runs that repository's research, not its dev tickets
        keep.switch_project(self.cfg, "demo", True)
        keep.tick(self.cfg, self.stop)
        self.assertEqual([(task["project"], task["issue"]) for task in tasks.load_all()], [("demo", 31)])


if __name__ == "__main__":
    unittest.main()
