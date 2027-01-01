"""The board of a project whose issues repository belongs to a personal account: the repository's issues, in the
rows a Projects board gives, with labels for their columns, Priority and Size. The GitHub client's double answers for
solo/notes, a personal account's repository."""

import json
import unittest
from unittest.mock import patch

from support import NOW, ProjectTest
from windows_gaps import skip_gaps

from deck import board, config, events, issue_board, keep, tasks, tools, web

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

KEY = "solo/repo:notes"


class IssueBoardTest(ProjectTest):
    def setUp(self):
        super().setUp()
        for kept in (board.CACHE, board.WATCHED, board.GONE, board.LISTED, board.VIEWER, board.PERSONAL, keep.FAILED, web.STATUS):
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
        self.assertEqual((shown["fields"]["selects"], [row["selects"] for row in shown["items"]]), ([], [{}] * 4))  # labels, not fields
        self.assertEqual({key: rows[5][key] for key in ("item", "type", "issue_type", "kind", "repo", "project", "board", "status",
                                                        "priority", "size", "iteration", "parent", "actions")}, {
            "item": "I_note5", "type": "ISSUE", "issue_type": "Bug", "kind": "implementation", "repo": "solo/notes", "project": "notes",
            "board": KEY, "status": "In progress", "priority": "High", "size": "S", "iteration": None,
            "parent": {"number": 2, "title": "Parent", "repo": "solo/notes"}, "actions": ["research", "dev", "move", "priority"]})
        self.assertEqual(rows[5]["status_id"], self.option("status", "In progress"))
        self.assertEqual(web.option_id({"status_id": rows[5]["status_id"]}, "status_id"), rows[5]["status_id"])
        self.assertEqual((rows[2]["status"], rows[2]["issue_type"], rows[2]["priority"], rows[2]["sub"]["total"]), ("Backlog", None, None, 3))
        self.assertEqual((rows[7]["status"], rows[8]["status"]), ("Done", "In review"))

    def test_an_issues_board_ignores_an_area_field(self):
        self.github.note(5, "Fix it", "Part", "Docs")
        self.cfg["board_area"] = {KEY: {"field": "Part"}}
        shown = board.view(self.cfg, KEY)
        self.assertEqual((shown["fields"]["area"], shown["notice"]), (None, ""))
        self.assertEqual([(row["area"], row["area_id"]) for row in shown["items"]], [(None, None)])
        with self.assertRaisesRegex(tools.Hold, "^The board of solo/notes is its issues, which have no area field$"):
            board.set_area(self.cfg, KEY, "I_note5", self.option("status", "Ready"), None)
        with self.assertRaisesRegex(tools.Hold, "^The board of solo/notes is its issues, which have no area field$"):
            board.create(self.cfg, KEY, "solo/notes", "New", area=self.option("status", "Ready"))
        self.assertNotIn("IssueCreate", self.github.ops())
        self.assertEqual(self.github.note_labels(5), ["Part", "Docs"])

    def test_a_move_swaps_the_column_label_and_can_be_undone(self):
        self.github.note(5, "Fix it", "backlog", "bug", "High")
        self.rows()
        self.github.relabel(5, ["In review"], [])  # labelled on GitHub since the board was read
        self.fake.repo_labels.remove("Done")
        row, was = board.move(self.cfg, "I_note5", self.option("status", "Done"))
        self.assertEqual((row["status"], was, row["selects"]), ("Done", self.option("status", "Backlog"), {}))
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

    def test_undo_of_a_move_takes_the_label_off_an_issue_that_had_none(self):
        self.github.note(5, "Fix it", "bug")
        self.rows()
        _, was = board.move(self.cfg, "I_note5", self.option("status", "Ready"))
        self.assertIsNone(was)
        row, _ = board.move(self.cfg, "I_note5", was)
        self.assertEqual((row["status"], self.github.note_labels(5)), ("Backlog", ["bug"]))
        self.github.notes[5]["state"] = "CLOSED"
        self.assertEqual(board.refresh(KEY, "I_note5")["status"], "Done")

    def test_a_card_moved_but_not_read_again_still_has_no_single_select_fields(self):
        self.github.note(5, "Fix it", "bug")
        written = board.as_written(KEY, self.rows()[5], "status", {"id": self.option("status", "Ready"), "name": "Ready"})
        self.assertEqual((written["status"], written["selects"]), ("Ready", {}))

    def test_undo_shows_the_column_of_an_unlabelled_issue_when_the_card_cannot_be_read_again(self):
        for state, column in (("OPEN", "Backlog"), ("CLOSED", "Done")):
            with self.subTest(state=state):
                self.github.note(5, "Fix it", "bug", state=state)
                board.sync(KEY, full=True)
                _, was = board.move(self.cfg, "I_note5", self.option("status", "Ready"))
                with patch("deck.board.refresh", side_effect=tools.Hold("GitHub did not answer")):
                    row, _ = board.move(self.cfg, "I_note5", was)
                self.assertEqual(self.github.note_labels(5), ["bug"])
                self.assertEqual((row["status"], row["status_id"], row["labels"]), (column, self.option("status", column), ["bug"]))
                self.assertEqual(self.rows()[5]["status"], column)

    def test_undo_goes_back_to_a_label_the_deck_wrote_without_reading_the_card_again(self):
        self.github.note(5, "Fix it")
        self.rows()
        board.set_status(self.cfg, tasks.add(self.cfg, "notes", "dev", "By hand", "Work issue 5", issue=5), "queued")
        self.github.fail.add("IssueCard")
        with patch("deck.issue_board.relabel", return_value=True):  # written, then the card could not be read
            _, was = board.move(self.cfg, "I_note5", self.option("status", "Ready"))
            self.assertEqual(was, self.option("status", "In progress"))
            _, was = board.move(self.cfg, "I_note5", None)
        self.assertEqual(was, self.option("status", "Ready"))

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

    def test_a_ticket_waits_on_the_issues_github_links_as_its_blockers(self):
        self.github.note(5, "Fix it", "kind:implementation", "ready-for-agent", parent=2)
        self.github.note(6, "Then this", "kind:implementation", "ready-for-agent", parent=2)
        self.github.link("I_note6", ("solo/notes", 5, "OPEN"), ("solo/tools", 1, "CLOSED"))
        flow = self.rows()[6]["flow"]
        self.assertEqual((flow["batch"], flow["why"]), (False, "Issue #6 still waits on #5"))
        self.assertEqual(flow["blockers"], [{"repo": None, "number": 5, "state": "OPEN", "sources": ["github"]},
                                            {"repo": "solo/tools", "number": 1, "state": "CLOSED", "sources": ["github"]}])
        self.assertEqual(board.refresh(KEY, "I_note6")["links"][0]["number"], 5)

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
        self.assertEqual(config.cached_boards(), [{"key": KEY, "title": "notes", "selects": [],
                                                   "statuses": ["Backlog", "Ready", "In progress", "In review", "Done"]}])

    def test_a_board_whose_project_is_gone_loses_its_saved_copy(self):
        self.rows()
        saved = config.HOME / "boards" / "solo.repo.notes.json"
        self.assertTrue(saved.exists())
        self.cfg["projects"]["notes"]["repo"] = "solo/other"  # refused and forgotten, though its owner has another
        with self.assertRaisesRegex(tools.Hold, "solo/notes"):
            board.view(self.cfg, KEY)
        board.sync(KEY, cfg=self.cfg)
        self.assertEqual((saved.exists(), KEY in board.CACHE), (False, False))

    def test_a_repository_added_to_or_taken_from_the_projects_changes_the_board_list_at_once(self):
        def listed():
            return [one["key"] for one in board.boards(self.cfg)["boards"]]
        self.assertEqual(listed(), [KEY])
        self.cfg["projects"]["more"] = self.cfg["projects"]["notes"] | {"repo": "solo/more"}
        self.assertEqual(listed(), ["solo/repo:more", KEY])
        del self.cfg["projects"]["notes"]
        self.assertEqual(listed(), ["solo/repo:more"])
        self.github.calls.clear()
        self.assertEqual((listed(), self.github.ops()), (["solo/repo:more"], []))  # kept while they stay the same

    def test_a_list_read_across_a_new_repository_keeps_the_board_opened_meanwhile(self):
        more, reading, opened = "solo/repo:more", issue_board.graphql, []

        def added_meanwhile(*args, **variables):
            found = reading(*args, **variables)
            if not opened:
                opened.append(more)
                self.cfg["projects"] = self.cfg["projects"] | {"more": self.cfg["projects"]["notes"] | {"repo": "solo/more"}}
                board.view(self.cfg, more)
            return found
        with patch("deck.issue_board.graphql", added_meanwhile):
            board.boards(self.cfg)
        self.assertEqual((more in board.CACHE, board.watched(), board.disk(more).exists()), (True, [more], True))
        self.assertIsNone(board.LISTED["boards"])  # the earlier list is not kept for the repositories there are now
        self.assertEqual([one["key"] for one in board.boards(self.cfg)["boards"]], [more, KEY])

    def test_a_reload_that_changes_the_issue_repositories_announces_the_board_list(self):
        def reloaded(repo):
            self.write_config(f'[projects.notes]\npath = {config.toml_string(str(self.repo))}\nissues_repo = "{repo}"\n')
            before = events.REVS.get("boards", 0)
            web.reload(self.cfg)
            return events.REVS.get("boards", 0) - before
        self.assertEqual([reloaded("solo/more"), reloaded("solo/more")], [1, 0])

    def test_a_saved_board_read_with_other_labels_is_read_whole_after_a_restart(self):
        self.github.note(5, "Fix it", "Inbox")
        self.assertEqual(self.rows()[5]["status"], "Backlog")
        board.CACHE.clear()
        board.configure(config.DEFAULTS | {"board_labels": config.DEFAULTS["board_labels"] | {"columns": ["Triage", "Inbox"]}})
        self.rows()  # from its saved copy, for the loop to check
        board.sync(KEY)  # GitHub's stamp is the saved one
        self.assertEqual((self.rows()[5]["status"], board.CACHE[KEY]["fields"]["status"]["options"][0]["name"]), ("Inbox", "Triage"))

    def test_an_issue_with_more_labels_than_a_page_shows_and_moves_by_all_of_them(self):
        many = [f"area:{number}" for number in range(230)]
        self.github.note(5, "Fix it", *many, "In review", "High", "S")
        row = self.rows()[5]
        self.assertEqual((row["status"], row["priority"], row["size"], len(row["labels"])), ("In review", "High", "S", 233))
        row, _ = board.move(self.cfg, "I_note5", self.option("status", "Done"))
        self.assertEqual((row["status"], self.github.note_labels(5)), ("Done", [*many, "High", "S", "Done"]))

    def test_a_board_cut_at_its_last_page_says_so(self):
        for number in (3, 2, 1):  # newest first, as GitHub gives them
            self.github.note(number, f"Issue {number}", "High")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync(KEY, full=True)
            shown = board.view(self.cfg, KEY)
        self.assertEqual([(row["number"], row["priority"]) for row in shown["items"]], [(3, "High"), (2, "High")])
        self.assertIn("2 newest of the repository's 3 issues", shown["notice"])
        self.assertIn("left out of Run ready unless GitHub's own Blocked by link says that one is closed", shown["notice"])
        board.sync(KEY)
        self.assertEqual(board.view(self.cfg, KEY)["notice"], shown["notice"])  # kept until the board is read whole
        board.sync(KEY, full=True)
        self.assertEqual((len(self.rows()), board.view(self.cfg, KEY)["notice"]), (3, ""))

    def test_a_cut_board_takes_no_older_issue_that_changed(self):
        for number in (3, 2, 1):  # newest first, as GitHub gives them
            self.github.note(number, f"Issue {number}")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync(KEY, full=True)
        self.github.page = 100
        for number in (2, 1):
            self.github.notes[number] |= {"title": "Renamed", "updatedAt": "2099-01-01T00:00:00Z"}
        board.sync(KEY)
        self.assertEqual(self.github.ops()[-2:], ["IssueStamp", "IssuePage"])
        shown = board.view(self.cfg, KEY)
        self.assertEqual({row["number"]: row["title"] for row in shown["items"]}, {3: "Issue 3", 2: "Renamed"})
        self.assertIn("2 newest of the repository's 3 issues", shown["notice"])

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
