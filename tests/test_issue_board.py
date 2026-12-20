"""The board of a project whose issues repository belongs to a personal account: the repository's issues, in the
rows a Projects board gives, with labels for their columns, Priority and Size. The GitHub client's double answers for
solo/notes, a personal account's repository."""

import json
import unittest
from unittest.mock import patch

from support import NOW, ProjectTest

from deck import board, config, keep, tasks, tools, web

KEY = "solo/repo:notes"


class IssueBoardTest(ProjectTest):
    def setUp(self):
        super().setUp()
        for kept in (board.CACHE, board.WATCHED, board.GONE, board.LISTED, board.VIEWER, board.PERSONAL, keep.FAILED):
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(board.configure, config.DEFAULTS)
        self.widgets()
        self.cfg["projects"] = {"notes": self.cfg["projects"]["widgets"] | {"repo": "solo/notes"}}
        self.github.personal.add("solo")
        self.fake.repo_labels += ["Backlog", "Ready", "In progress", "In review", "Done"]

    def rows(self):
        return {row["number"]: row for row in board.view(self.cfg, KEY)["items"]}

    def option(self, field, name):
        return next(option["id"] for option in board.CACHE[KEY]["fields"][field]["options"] if option["name"] == name)

    def test_the_board_list_names_the_repositorys_issues_and_asks_for_no_projects_board(self):
        self.cfg["projects"]["widgets"] = self.cfg["projects"]["notes"] | {"repo": "acme/widgets"}
        listed = board.boards(self.cfg)
        self.assertEqual([one["key"] for one in listed["boards"]], ["acme/1", KEY])
        self.assertEqual(listed["boards"][1], {
            "key": KEY, "id": "R_notes", "owner": "solo", "number": "repo:notes", "title": "notes", "closed": False,
            "url": "https://github.com/solo/notes/issues", "updated": NOW, "repos": ["solo/notes"]})
        self.assertEqual(listed["problems"], [])
        self.github.fail.add("IssueBoard")
        self.assertIn("solo/notes: ", board.boards(self.cfg, max_age=0)["problems"][0])

    def test_issues_come_in_the_rows_of_a_projects_board_with_their_type_and_labels(self):
        self.github.issue(1, "On a Projects board")
        self.github.note(5, "Fix it", "in progress", "High", "S", "kind:implementation", issue_type="Bug", parent=2)
        self.github.note(2, "No column label", sub=(3, 1), issue_type=None)
        self.github.note(7, "Closed, no column label", state="CLOSED")
        self.github.note(8, "Closed as it was worked", "In review", state="CLOSED")
        self.github.page = 3
        shown = board.view(self.cfg, KEY)
        self.assertEqual([one["name"] for one in shown["fields"]["status"]["options"]],
                         ["Backlog", "Ready", "In progress", "In review", "Done"])
        self.assertEqual((shown["fields"]["iteration"], shown["stale"], shown["notice"], shown["done_status"]), (None, False, "", "Done"))
        rows = {row["number"]: row for row in shown["items"]}
        self.assertEqual(set(board.CACHE[KEY]["items"]["I_note5"]), set(board.row_of(self.github.items["PVTI_1"])))
        self.assertEqual({key: rows[5][key] for key in ("item", "type", "issue_type", "kind", "repo", "project", "board", "status",
                                                        "priority", "size", "iteration", "parent", "actions")}, {
            "item": "I_note5", "type": "ISSUE", "issue_type": "Bug", "kind": "implementation", "repo": "solo/notes", "project": "notes",
            "board": KEY, "status": "In progress", "priority": "High", "size": "S", "iteration": None,
            "parent": {"number": 2, "title": "Parent", "repo": "solo/notes"}, "actions": ["research", "dev", "move", "priority"]})
        self.assertEqual(rows[5]["status_id"], self.option("status", "In progress"))
        self.assertEqual(web.option_id({"status_id": rows[5]["status_id"]}, "status_id"), rows[5]["status_id"])
        self.assertEqual((rows[2]["status"], rows[2]["issue_type"], rows[2]["priority"], rows[2]["sub"]["total"]), ("Backlog", None, None, 3))
        self.assertEqual((rows[7]["status"], rows[8]["status"]), ("Done", "In review"))

    def test_a_move_swaps_the_column_label_and_can_be_undone(self):
        self.github.note(5, "Fix it", "backlog", "bug", "High")
        self.rows()
        self.github.relabel(5, ["In review"], [])  # labelled on GitHub since the board was read
        self.fake.repo_labels.remove("Done")
        row, was = board.move(self.cfg, "I_note5", self.option("status", "Done"))
        self.assertEqual((row["status"], was), ("Done", self.option("status", "Backlog")))
        self.assertEqual(self.github.note_labels(5), ["bug", "High", "Done"])
        self.assertIn("Done", self.fake.repo_labels)  # created, as the repository had none
        board.move(self.cfg, "I_note5", was)
        self.assertEqual((self.rows()[5]["status"], self.github.note_labels(5)), ("Backlog", ["bug", "High", "Backlog"]))
        row, _ = board.move(self.cfg, "I_note5", None)
        self.assertEqual((row["status"], self.github.note_labels(5)), ("Backlog", ["bug", "High"]))
        row = board.set_priority(self.cfg, "I_note5", self.option("priority", "Low"))
        self.assertEqual((row["priority"], self.github.note_labels(5)), ("Low", ["bug", "Low"]))
        self.assertIsNone(board.set_priority(self.cfg, "I_note5", None)["priority"])
        with self.assertRaises(tools.Hold):
            board.move(self.cfg, "I_note5", "label-other")
        self.github.notes[5]["repository"]["id"] = "R_elsewhere"  # transferred to another repository
        with self.assertRaises(board.Gone):
            board.move(self.cfg, "I_note5", self.option("status", "Done"))
        self.assertEqual(self.github.note_labels(5), ["bug"])

    def test_queue_accept_and_merge_move_the_card(self):
        self.github.note(5, "Fix it", "Ready", "kind:implementation")
        self.github.note(6, "Queued by hand", "kind:implementation")
        self.rows()
        self.fake.issue_states[5] = "OPEN"
        task = web.run_card(self.cfg, "I_note5", "dev", None)
        board.drain(self.cfg)
        self.assertEqual((self.rows()[5]["status"], self.github.note_labels(5)), ("In progress", ["kind:implementation", "In progress"]))
        self.edit(self.tick()[0], "done\n")
        for _state in ("testing", "reviewing", "ready"):
            task = self.tick("done")[0]
        tasks.accept(self.cfg, task)
        board.drain(self.cfg)
        self.assertEqual(self.rows()[5]["status"], "In review")
        tasks.merge(self.cfg, tasks.get(task["id"]))
        board.drain(self.cfg)
        self.assertEqual(self.rows()[5]["status"], "Done")
        self.assertEqual(tasks.get(task["id"])["history"][-1]["text"], f"Board {KEY}: Status set to Done")
        # A task queued by hand for an issue finds its card through the repository.
        made = tasks.add(self.cfg, "notes", "dev", "By hand", "Work issue 6", issue=6)
        board.drain(self.cfg)
        self.assertEqual(tasks.get(made["id"])["board"], {"key": KEY, "project_id": "R_notes", "item_id": "I_note6"})
        self.assertEqual(self.rows()[6]["status"], "In progress")
        self.assertNotIn("IssueItems", self.github.ops())  # whose Projects boards the App cannot read

    def test_keep_going_starts_an_epics_ready_ticket(self):
        self.github.note(2, "Epic", sub=(1, 0))
        self.github.note(5, "Fix it", "kind:implementation", "ready-for-agent", parent=2)
        self.fake.issue_states[5] = "OPEN"
        self.assertTrue(self.rows()[5]["flow"]["batch"])
        keep.switch(self.cfg, "I_note2", True)
        keep.tick(self.cfg, web.SHUTTING)
        self.assertEqual([task["issue"] for task in tasks.load_all()], [5])
        self.assertIn("Started #5", keep.on_board(KEY)["I_note2"]["log"][-1]["text"])

    def test_the_cache_the_stamp_and_the_watch_treat_it_as_a_projects_board(self):
        self.github.note(5, "Fix it")
        self.rows()
        saved = config.HOME / "boards" / "solo.repo.notes.json"
        self.assertEqual(len(json.loads(saved.read_text(encoding="utf-8"))["items"]), 1)
        self.assertEqual(self.github.ops()[-3:], ["IssueBoard", "IssueStamp", "IssuePage"])
        self.github.calls.clear()
        board.sync(KEY)
        self.assertEqual(self.github.ops(), ["IssueStamp"])
        # A change reads the issues updated since the day before; a new issue reads them all.
        self.github.notes[5] |= {"title": "Renamed", "updatedAt": "2026-11-24T08:00:00Z"}
        board.CACHE[KEY]["synced"] = 1795478400  # 2026-11-24
        board.sync(KEY)
        self.assertEqual(self.github.calls[-1], ("IssuePage", {"owner": "solo", "name": "notes", "after": None, "since": "2026-11-23T00:00:00Z"}))
        self.github.note(6, "New")
        board.sync(KEY)
        self.assertEqual([self.rows()[number]["title"] for number in (5, 6)], ["Renamed", "New"])
        # After a restart it opens from its saved copy, which stays while the board is listed.
        board.CACHE.clear()
        self.github.calls.clear()
        board.boards(self.cfg)
        self.assertEqual((len(self.rows()), self.github.ops()), (2, ["Boards", "IssueBoard"]))
        self.assertIn(KEY, board.watched())
        self.assertEqual(config.cached_boards(), [{"key": KEY, "title": "notes", "statuses": ["Backlog", "Ready", "In progress", "In review", "Done"]}])
        # Its project gone, the board is refused and forgotten, though its owner has another.
        self.cfg["projects"]["notes"]["repo"] = "solo/other"
        with self.assertRaisesRegex(tools.Hold, "solo/notes"):
            board.view(self.cfg, KEY)
        board.sync(KEY, cfg=self.cfg)
        self.assertEqual((saved.exists(), KEY in board.CACHE), (False, False))

    def test_the_columns_and_labels_come_from_the_settings(self):
        self.write_config('[board_labels]\ncolumns = ["Inbox"]\npriority = ["P1", "P2"]\n[board_status]\nmerged = "Shipped"\n'
                          f'[board_status."{KEY}"]\naccepted = "Review"\n')
        self.github.note(5, "Fix it", "Ready", "P2")
        self.assertEqual(self.rows()[5]["status"], "Ready")
        loaded = config.load()
        board.configure(self.cfg | {key: loaded[key] for key in ("board_labels", "board_status")})
        self.assertEqual([one["name"] for one in board.schema_for(KEY)["status"]["options"]], ["Inbox", "In progress", "Review", "Shipped"])
        board.sync(KEY)  # the rows read with the earlier names are read whole again
        self.assertEqual((self.rows()[5]["status"], self.rows()[5]["priority"]), ("Inbox", "P2"))

    def test_a_new_issue_gets_its_labels_and_only_in_the_boards_repository(self):
        self.github.note(2, "Epic")
        self.rows()
        made = board.create(self.cfg, KEY, "solo/notes", "New", "Why", "dev", priority=self.option("priority", "High"),
                            parent="I_note2", status=self.option("status", "Ready"))
        self.assertEqual((made["problems"], made["issue"]["number"]), ([], 3))
        self.assertEqual((made["row"]["status"], made["row"]["priority"]), ("Ready", "High"))
        self.assertEqual(self.github.note_labels(3), ["kind:implementation", "Ready", "High"])
        sent = self.github.calls[[name for name, _ in self.github.calls].index("IssueCreate")][1]["input"]
        self.assertEqual((sent["parentIssueId"], "projectV2Ids" in sent, "issueFields" in sent), ("I_note2", False, False))
        self.cfg["projects"]["widgets"] = self.cfg["projects"]["notes"] | {"repo": "acme/widgets"}
        with self.assertRaisesRegex(tools.Hold, "solo/notes"):
            board.create(self.cfg, KEY, "acme/widgets", "Elsewhere")

    def test_a_board_is_named_by_its_repository_and_an_organizations_has_none(self):
        self.assertEqual(board.board_key("Solo", "repo:Notes"), KEY)
        for number in ("repo:", "repo:a/b", "repo:a b", "notes", "0"):
            with self.subTest(number=number), self.assertRaises(tools.Hold):
                board.board_key("solo", number)
        self.assertTrue(config.BOARD.fullmatch(KEY))
        for item, good in (("I_kwDOA1b2", True), ("MDU6SXNzdWUxMjM0NQ==", True), ("R_notes", False), ("5", False)):
            self.assertEqual(bool(board.ITEM.fullmatch(item)), good)
        self.cfg["projects"]["widgets"] = self.cfg["projects"]["notes"] | {"repo": "acme/widgets"}
        with self.assertRaisesRegex(tools.Hold, "organization"):
            board.view(self.cfg, "acme/repo:widgets")


if __name__ == "__main__":
    unittest.main()
