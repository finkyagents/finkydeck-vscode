"""The board: a GitHub Projects board read whole, then by stamp and delta, kept in memory and on disk; its
writes (Status, Priority, a new issue), each checked against the rows and fields the deck has read; where
a ticket stands for Run ready; and the Status syncs the task state machine asks for. The GitHub client's
double answers for the fake board acme/1."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.board") is None:
    raise unittest.SkipTest("deck/board.py is not here yet")

import contextlib
import errno
import io
import json
import os
import re
import threading
import time
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, patch

from support import NOW, WINDOWS, FakeGitHub, ProjectTest, private
from windows_gaps import skip_gaps

from deck import board, config, events, github, tasks, tools, web

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists


class BoardTest(ProjectTest):
    def setUp(self):
        super().setUp()
        # The board's copies and what the deck last saw, such as the agents a reload found missing, are the process's own.
        for kept in (board.CACHE, board.WATCHED, board.GONE, board.LISTED, board.VIEWER, web.STATUS):
            patcher = patch.dict(kept)
            patcher.start()
            self.addCleanup(patcher.stop)

    def rows(self):
        """Board acme/1 as a client reads it: its rows by issue number."""
        return {row["number"]: row for row in board.view(self.cfg, "acme/1")["items"]}

    def run_card(self, number, kind):
        """Run on a card, as the deck's API does it: the item read again, then its task queued."""
        key, entry, _ = board.locate(f"PVTI_{number}")
        row = board.decorate(self.cfg, board.refresh(key, f"PVTI_{number}"), entry)
        target = {"key": key, "project_id": entry["project"]["id"], "item_id": f"PVTI_{number}"}
        return tasks.run_issue(self.cfg, row, kind, (), board.viewer(), target)

    def over_http(self):
        """The GraphQL operations sent through the deck's GitHub client, in order."""
        return [re.search(r"(?:query|mutation) (\w+)", body["query"])[1] for _, path, body in self.fake.api if path == "/graphql"]

    def test_a_board_that_left_the_list_loses_its_saved_copy(self):
        folder = config.HOME / "boards"
        folder.mkdir(parents=True)
        for name in ("acme-1.json", "acme-2.json"):
            (folder / name).write_text("{}", encoding="utf-8")
        row = {"item": "PVTI_1", "title": "Kept"}
        fields = {"project": {"id": "PVT_2"}, "fields": {}, "names": {}, "stamp": {}, "synced": 1, "full_at": 1, "checked": 1, "error": ""}
        board.land("acme/2", time.time(), fields, {"PVTI_1": row}, replace=True)
        board.watch("acme/2")
        began = time.time() - 1  # a sync of acme/2 already under way when it leaves the list
        board.forget_gone({"acme/1"}, time.time())
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["acme-1.json"])
        self.assertNotIn("acme/2", board.CACHE)
        self.assertNotIn("acme/2", board.watched())
        # That sync lands: it is answered, but neither cached nor saved, so the board does not come back.
        landed = board.land("acme/2", began, {"checked": began, "error": ""}, {"PVTI_1": row}, replace=True)
        self.assertEqual(landed["items"], {"PVTI_1": row})
        board.land("acme/2", began, {"checked": began, "error": "gone"})  # as sync records a failure
        board.merge_row("acme/2", row)  # a write's answer after it left
        self.assertEqual((sorted(path.name for path in folder.iterdir()), "acme/2" in board.CACHE), (["acme-1.json"], False))
        # A read that begins after it left (the board is back, or opened again) keeps it as any read does.
        board.land("acme/2", time.time() + 1, fields, {"PVTI_1": row}, replace=True)
        self.assertIn("acme/2", board.CACHE)
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["acme-1.json", "acme-2.json"])
        self.assertNotIn("acme/2", board.GONE)

    def loop_once(self):
        """One pass of the board loop, run here: it stops where it would wait for the next."""
        stop = threading.Event()
        with patch.object(board.WAKE, "wait", lambda timeout=None: stop.set()):
            board.board_loop(self.cfg, stop)

    def test_a_watched_board_whose_owner_leaves_the_configuration_is_forgotten_unread(self):
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        board.view(self.cfg, "acme/1")  # read, saved and watched
        saved = config.HOME / "boards" / "acme-1.json"
        self.assertTrue(saved.exists())
        board.CACHE["acme/1"]["checked"] = 0  # due a stamp check on the loop's next pass
        del self.cfg["projects"]["widgets"]  # no deck project has a repository of acme's any more
        self.github.calls.clear()
        self.loop_once()
        self.assertEqual(self.github.ops(), [])
        self.assertNotIn("acme/1", board.CACHE)
        self.assertNotIn("acme/1", board.WATCHED)
        self.assertFalse(saved.exists())
        self.assertIn("acme/1", board.GONE)

    def test_a_read_under_way_when_its_owner_leaves_keeps_nothing(self):
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        board.view(self.cfg, "acme/1")
        saved = config.HOME / "boards" / "acme-1.json"
        real_pages = board.pages

        def leave_during(*args, **kwargs):
            del self.cfg["projects"]["widgets"]
            loop = threading.Thread(target=self.loop_once, daemon=True)
            loop.start()
            loop.join(2)
            return real_pages(*args, **kwargs)
        with patch("deck.board.pages", leave_during):
            answered = board.sync("acme/1", full=True)  # a read begun before the owner left
        self.assertEqual(sorted(answered["items"]), ["PVTI_1"])  # it is answered, but neither cached nor saved
        self.assertNotIn("acme/1", board.CACHE)
        self.assertNotIn("acme/1", board.WATCHED)
        self.assertFalse(saved.exists())

    def test_reads_writes_and_drops_keep_their_order_while_the_clock_stands_still(self):
        """As it does on Windows, for up to 16 ms at a time."""
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        real_pages = board.pages

        def forget_during(*args):
            board.forget(["acme/1"])
            return real_pages(*args)
        with patch("deck.board.time", Mock(time=Mock(return_value=time.time()))):
            board.view(self.cfg, "acme/1")
            board.forget(["acme/1"])
            board.view(self.cfg, "acme/1")  # begun after the board was dropped, so kept
            self.assertIn("acme/1", board.CACHE)
            with patch("deck.board.pages", forget_during):
                board.sync("acme/1", full=True)  # begun before it was dropped again
            self.assertNotIn("acme/1", board.CACHE)
            board.view(self.cfg, "acme/1")
            board.move(self.cfg, "PVTI_1", "s_ready")
            self.github.issue(1, "Area A", "kind:research", status="Done")
            board.sync("acme/1", full=True)  # begun after the write, so what it finds is newer
            self.assertEqual(board.CACHE["acme/1"]["items"]["PVTI_1"]["status"], "Done")

    def test_an_owner_that_leaves_while_the_loop_waits_its_turn_to_read_is_not_read(self):
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        board.view(self.cfg, "acme/1")
        saved = config.HOME / "boards" / "acme-1.json"
        board.CACHE["acme/1"]["checked"] = 0
        self.github.calls.clear()
        real = board.FETCH_LOCK
        cfg = self.cfg

        class ReloadWhileWaiting:
            """FETCH_LOCK, taken only after a reload removed acme's project while the loop waited for it."""
            def __enter__(self):
                cfg["projects"].pop("widgets", None)
                return real.__enter__()

            def __exit__(self, *raised):
                return real.__exit__(*raised)
        with patch.object(board, "FETCH_LOCK", ReloadWhileWaiting()):
            self.loop_once()
        self.assertEqual(self.github.ops(), [])
        self.assertNotIn("acme/1", board.CACHE)
        self.assertNotIn("acme/1", board.WATCHED)
        self.assertFalse(saved.exists())

    def test_a_list_begun_before_the_owner_left_does_not_let_a_read_under_way_keep_the_board(self):
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        board.view(self.cfg, "acme/1")
        saved = config.HOME / "boards" / "acme-1.json"
        real_graphql, real_pages = board.graphql, board.pages

        def leave_during_list(query, **variables):
            if query == board.BOARDS_QUERY:  # the list has read the owners already: acme is among them
                del self.cfg["projects"]["widgets"]
                self.loop_once()  # forgets acme/1
            return real_graphql(query, **variables)

        def list_during(*args, **kwargs):
            with patch("deck.board.graphql", leave_during_list):
                listed = board.boards(self.cfg, max_age=0)  # answered after acme/1 was forgotten, still naming it
            self.assertIn("acme/1", [found["key"] for found in listed["boards"]])
            return real_pages(*args, **kwargs)
        with patch("deck.board.pages", list_during):
            board.sync("acme/1", full=True)  # a read begun before the owner left, landing after the list
        self.assertNotIn("acme/1", board.CACHE)
        self.assertNotIn("acme/1", board.WATCHED)
        self.assertFalse(saved.exists())

    def test_a_saved_board_opened_as_its_owner_leaves_is_not_cached(self):
        self.widgets()
        self.github.issue(1, "Area A", "kind:research")
        board.view(self.cfg, "acme/1")
        saved = config.HOME / "boards" / "acme-1.json"
        board.CACHE.clear()  # as after a restart: only the saved copy is left
        real_load = board.load_disk

        def leave_after_reading(key):
            entry = real_load(key)
            del self.cfg["projects"]["widgets"]
            self.loop_once()  # forgets acme/1 before the open puts the rows it read in the cache
            return entry
        with patch("deck.board.load_disk", leave_after_reading):
            answered = board.view(self.cfg, "acme/1")  # begun while acme still had a project
        self.assertEqual([row["number"] for row in answered["items"]], [1])
        self.assertNotIn("acme/1", board.CACHE)
        self.assertNotIn("acme/1", board.WATCHED)
        self.assertFalse(saved.exists())

    def test_a_link_at_the_boards_folder_prunes_nothing(self):
        self.widgets()
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        for name in ("a.json", "other-1.json"):
            (elsewhere / name).write_text("{}", encoding="utf-8")
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "boards").symlink_to(elsewhere, target_is_directory=True)
        with patch("sys.stderr", new_callable=io.StringIO) as said:
            self.assertEqual(board.boards(self.cfg)["problems"], [])
        self.assertEqual(sorted(path.name for path in elsewhere.iterdir()), ["a.json", "other-1.json"])
        self.assertIn("is a link", said.getvalue())

    def test_a_sign_in_or_out_reads_the_board_list_again(self):
        self.widgets()
        self.github.fail.add("Boards")  # as GitHub answers a deck not yet signed in
        self.assertEqual(board.boards(self.cfg)["boards"], [])
        self.github.fail.clear()
        self.assertEqual(board.boards(self.cfg)["boards"], [])  # kept for board_list_minutes
        device, flow = github.Device("a-code", "ABCD-1234", "https://github.com/login/device", 0, 0), Mock(client_id="Iv1.app")
        flow.poll.return_value = github.Pair("a-token", None, None, None)
        with patch.object(web, "SIGNIN", web.SignIn()), patch("deck.github.sign_in"), patch("deck.events.bump"):
            web.SIGNIN.device = device
            web.finish_signin(flow, device)
        self.assertEqual([entry["key"] for entry in board.boards(self.cfg)["boards"]], ["acme/1"])
        self.github.fail.add("Boards")
        with patch("deck.github.sign_out"), patch("deck.web.signin_view"), patch("deck.events.bump"):
            web.signout(self.cfg, {})
        self.assertEqual(board.boards(self.cfg)["boards"], [])

    def test_a_list_read_across_a_sign_in_is_not_kept(self):
        self.widgets()
        self.github.fail.add("Boards")
        reading = board.graphql

        def signed_in_meanwhile(*args, **variables):
            try:
                return reading(*args, **variables)
            finally:
                board.relist()
        with patch("deck.board.graphql", signed_in_meanwhile):
            self.assertEqual(board.boards(self.cfg)["boards"], [])
        self.github.fail.clear()
        self.assertEqual([entry["key"] for entry in board.boards(self.cfg)["boards"]], ["acme/1"])

    def test_a_list_read_across_a_sign_in_forgets_no_board(self):
        self.widgets()
        board.watch("acme/2")  # a board the new sign-in may list, which the earlier one's list lacks
        reading = board.graphql

        def signed_in_meanwhile(*args, **variables):
            try:
                return reading(*args, **variables)
            finally:
                board.relist()
        with patch("deck.board.graphql", signed_in_meanwhile):
            board.boards(self.cfg)
        self.assertEqual(board.watched(), ["acme/2"])

    def test_a_boards_folder_that_cannot_be_read_still_lists_the_boards(self):
        self.widgets()
        folder = config.HOME / "boards"
        folder.mkdir(parents=True)
        (folder / "acme-2.json").write_text("{}", encoding="utf-8")
        opened = []
        real_open, real_scandir = board.system.open_folder, os.scandir

        def recorded(*args, **kwargs):
            opened.append(real_open(*args, **kwargs))
            return opened[-1]

        def refused(path):
            if isinstance(path, int) or (WINDOWS and Path(path).name == folder.name):  # listed there by its path
                raise OSError(errno.EMFILE, "Too many open files")
            return real_scandir(path)
        with (patch.object(board.system, "open_folder", recorded), patch.object(os, "scandir", refused),
              patch.object(os, "close", wraps=os.close) as closed,
              patch("sys.stderr", new_callable=io.StringIO) as said):
            listed = board.boards(self.cfg)
        self.assertEqual((listed["problems"], [entry["key"] for entry in listed["boards"]]), ([], ["acme/1"]))
        self.assertEqual(sorted(path.name for path in folder.iterdir()), ["acme-2.json"])
        self.assertIn("Too many open files", said.getvalue())
        self.assertIn(opened[0], [call.args[0] for call in closed.call_args_list])

    def test_a_link_put_in_place_of_the_boards_folder_while_pruning_prunes_only_the_folder_opened(self):
        self.widgets()
        folder = config.HOME / "boards"
        folder.mkdir(parents=True)
        (folder / "acme-2.json").write_text("{}", encoding="utf-8")
        elsewhere = Path(self.temp.name) / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "acme-2.json").write_text("{}", encoding="utf-8")
        moved = folder.with_name("boards-moved")
        real_scandir, refused = os.scandir, []

        def swapped(path):
            listing = real_scandir(path)
            if WINDOWS and Path(path).name == folder.name:  # the folder is open: Windows lets no one move it
                self.assertRaises(PermissionError, folder.rename, moved)
                refused.append(path)
            if isinstance(path, int) and not moved.exists():  # the folder is open: swap a link in for it
                folder.rename(moved)
                folder.symlink_to(elsewhere, target_is_directory=True)
            return listing
        with patch.object(os, "scandir", swapped), patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(board.boards(self.cfg)["problems"], [])
        if WINDOWS:
            self.assertTrue(refused)
            moved = folder
        self.assertEqual(([path.name for path in elsewhere.iterdir()], list(moved.iterdir())), (["acme-2.json"], []))

    def test_only_saved_board_copies_are_pruned(self):
        self.widgets()
        folder = config.HOME / "boards"
        folder.mkdir(parents=True)
        for name in ("acme-1.json", "acme-2.json", "notes.json", "acme-1.json.7.tmp", "-x-1.json"):
            (folder / name).write_text("{}", encoding="utf-8")
        (folder / "acme-3.json").mkdir()  # a folder with a saved copy's name is not one
        with patch("sys.stderr", new_callable=io.StringIO):
            self.assertEqual(board.boards(self.cfg)["problems"], [])
        self.assertEqual(sorted(path.name for path in folder.iterdir()),
                         ["-x-1.json", "acme-1.json", "acme-1.json.7.tmp", "acme-3.json", "notes.json"])

    def test_status_names_come_from_board_status_then_the_defaults(self):
        self.write_config('[board_status]\nmerged = "Shipped"\n[board_status."Acme/1"]\naccepted = "Review"\n')
        loaded = config.load()
        self.assertEqual([board.status_name(loaded, "acme/1", name) for name in config.TRANSITIONS],
                         ["In progress", "Review", "Shipped"])
        self.assertEqual(board.status_name(loaded, "acme/2", "accepted"), "In review")
        self.assertEqual(tomllib.loads(config.TEMPLATE), {})

    def test_board_rows_come_whole_then_by_stamp_delta_and_full_refresh(self):
        self.widgets()
        github = self.github
        github.issue(5, "A <b>question</b>", "kind:research", "area:C", parent=2, assignees=("me",))
        github.issue(2, "Area C epic", "kind:research", "area:C", sub=(4, 1), status="Ready", priority="Urgent")
        github.issue(7, "Fix it", kind="PullRequest", status="In review", priority=None, state="MERGED")
        github.draft("PVTI_d1", "Just an idea")
        github.items["PVTI_5"]["content"]["closedByPullRequestsReferences"]["nodes"] = [
            {"number": 7, "state": "MERGED", "url": "https://github.com/acme/widgets/pull/7"}]
        github.items["PVTI_5"]["content"]["body"] = "x" * 5000
        github.page = 2
        self.assertEqual(board.boards(self.cfg), {"boards": [{
            "key": "acme/1", "id": "PVT_acme1", "owner": "acme", "number": 1, "title": "Widgets",
            "url": "https://github.com/orgs/acme/projects/1", "closed": False, "updated": NOW, "repos": ["acme/widgets"]}],
            "problems": []})
        board.boards(self.cfg)  # read at most every 10 minutes
        self.assertEqual(github.ops(), ["Boards"])

        shown = board.view(self.cfg, "acme/1")
        # The schema, the stamp, then the items 2 to a page.
        self.assertEqual(github.ops()[1:], ["BoardSchema", "BoardStamp", "BoardItems", "BoardItems"])
        self.assertEqual(github.calls[-1][1], {"id": "PVT_acme1", "after": "2", "query": None})
        fields = shown["fields"]
        self.assertEqual([option["name"] for option in fields["status"]["options"]],
                         ["Backlog", "Ready", "In progress", "In review", "Done"])
        self.assertEqual((fields["priority"]["id"], fields["priority"]["project_field"], fields["priority"]["options"][0]),
                         ("IFSS_prio", "PVTSSF_prio", {"id": "IFSSO_urgent", "name": "Urgent"}))
        self.assertEqual((fields["size"]["options"], fields["iteration"]["options"], fields["workflows"]),
                         ([{"id": "z_s", "name": "S"}, {"id": "z_l", "name": "L"}], [], ["Item closed"]))
        rows = {row["item"]: row for row in shown["items"]}
        self.assertEqual(list(rows), ["PVTI_5", "PVTI_2", "PVTI_7", "PVTI_d1"])  # board order
        question = rows["PVTI_5"]
        self.assertEqual(question | {"body": None}, {
            "item": "PVTI_5", "type": "ISSUE", "issue_type": None, "issue_id": "I_5", "number": 5, "repo": "acme/widgets",
            "project": "widgets", "board": "acme/1", "kind": "research", "title": "A <b>question</b>", "state": "OPEN",
            "status": "Backlog", "status_id": "s_backlog", "priority": "High", "priority_id": "IFSSO_high", "size": None,
            "iteration": None, "assignees": ["me"], "labels": ["kind:research", "area:C"], "milestone": "M1",
            "parent": {"number": 2, "title": "Parent", "repo": "acme/widgets"}, "sub": {"total": 0, "completed": 0},
            "prs": [{"number": 7, "state": "MERGED", "url": "https://github.com/acme/widgets/pull/7"}],
            "updated": NOW, "trusted": True, "url": "https://github.com/acme/widgets/issues/5", "body": None,
            "blocked_by": [], "selects": {"Status": {"id": "s_backlog", "name": "Backlog"}}, "area": None, "area_id": None, "task": None,
            "actions": ["research", "dev", "move", "priority"],
            "flow": {"state": "", "guarded": False, "needs_owner": False, "blockers": [], "untracked": [], "batch": False,
                     "why": "Issue #5 is not an implementation ticket; run it from its card"}})
        self.assertEqual(len(question["body"]), 4096)
        self.assertEqual((rows["PVTI_7"]["type"], rows["PVTI_7"]["state"], rows["PVTI_7"]["actions"]),
                         ("PULL_REQUEST", "MERGED", ["move"]))
        self.assertEqual((rows["PVTI_d1"]["type"], rows["PVTI_d1"]["number"], rows["PVTI_d1"]["state"], rows["PVTI_d1"]["project"],
                          rows["PVTI_d1"]["actions"]), ("DRAFT_ISSUE", None, "DRAFT", None, ["move"]))
        self.assertEqual(rows["PVTI_2"]["actions"], ["move", "priority"])  # an epic: its sub-issues are the work
        self.assertFalse(shown["stale"])
        saved = config.HOME / "boards" / "acme-1.json"
        self.assertTrue(private(saved))
        self.assertEqual(len(json.loads(saved.read_text(encoding="utf-8"))["items"]), 4)
        self.assertEqual(events.revisions().get("board:acme/1"), 1)
        self.assertIn("acme/1", board.watched())
        github.page = 100

        # Nothing changed: one stamp check, 1 point.
        github.calls.clear()
        board.sync("acme/1")
        self.assertEqual((github.ops(), events.revisions()["board:acme/1"]), (["BoardStamp"], 1))
        # An issue edited today: a delta from the day before the last sync, merged by item id.
        github.items["PVTI_2"]["content"]["updatedAt"] = github.items["PVTI_7"]["content"]["updatedAt"] = "2026-11-23T08:00:00Z"
        github.items["PVTI_2"]["content"]["title"] = "Area C, renamed"
        github.items["PVTI_5"]["content"]["updatedAt"] = "2026-01-01T00:00:00Z"
        board.CACHE["acme/1"]["synced"] = datetime(2026, 11, 23, 0, 30, tzinfo=UTC).timestamp()
        github.calls.clear()
        rows = {row["item"]: row for row in board.sync("acme/1")["items"].values()}
        self.assertEqual(github.ops(), ["BoardStamp", "BoardItems"])
        self.assertEqual(github.calls[1][1]["query"], "updated:>=2026-11-22")
        self.assertEqual((list(rows), rows["PVTI_2"]["title"]), (["PVTI_5", "PVTI_2", "PVTI_7", "PVTI_d1"], "Area C, renamed"))
        self.assertEqual(events.revisions()["board:acme/1"], 2)
        # A new item changes the count: the whole board is read again.
        github.issue(8, "New one", "kind:implementation")
        github.calls.clear()
        self.assertEqual(len(board.sync("acme/1")["items"]), 5)
        self.assertEqual(github.ops(), ["BoardStamp", "BoardSchema", "BoardStamp", "BoardItems"])
        # So is a board last read whole 15 minutes ago, even with no change.
        board.CACHE["acme/1"]["full_at"] -= board.FULL_EVERY
        github.calls.clear()
        board.sync("acme/1")
        self.assertEqual(github.ops()[0], "BoardSchema")
        # GitHub failing keeps the rows and shows the board as stale, once.
        github.fail.add("BoardStamp")
        before = events.revisions()["board:acme/1"]
        board.sync("acme/1")
        board.sync("acme/1")
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((len(shown["items"]), shown["stale"]), (5, True))
        self.assertIn("BoardStamp refused", shown["error"])
        self.assertEqual(events.revisions()["board:acme/1"], before + 1)
        github.fail.clear()
        board.sync("acme/1")
        self.assertFalse(board.view(self.cfg, "acme/1")["stale"])

        # A card written while a read is in flight keeps what the write left, whichever read it is.
        github.calls.clear()
        real_stamp, real_pages = board.stamp_of, board.pages

        def write_during(read, item, status):
            def wrapped(*args, **kwargs):
                answer = read(*args, **kwargs)
                board.merge_row("acme/1", board.CACHE["acme/1"]["items"][item] | {"status": status})
                return answer
            return wrapped
        with patch("deck.board.stamp_of", write_during(real_stamp, "PVTI_5", "Done")):
            self.assertEqual(board.sync("acme/1")["items"]["PVTI_5"]["status"], "Done")  # the stamp matches
        github.items["PVTI_7"]["content"]["updatedAt"] = "2026-11-24T08:00:00Z"
        with patch("deck.board.pages", write_during(real_pages, "PVTI_7", "Ready")):
            self.assertEqual(board.sync("acme/1")["items"]["PVTI_7"]["status"], "Ready")  # a delta that read it before
        board.CACHE["acme/1"]["full_at"] -= board.FULL_EVERY
        with patch("deck.board.pages", write_during(real_pages, "PVTI_8", "Ready")):
            self.assertEqual(board.sync("acme/1")["items"]["PVTI_8"]["status"], "Ready")  # a full read
        with patch("deck.board.pages", lambda *args, **kwargs: (board.merge_row("acme/1", drop="PVTI_d1"), real_pages(*args, **kwargs))[1]):
            self.assertNotIn("PVTI_d1", board.sync("acme/1", full=True)["items"])  # a card dropped meanwhile stays dropped
        board.sync("acme/1", full=True)  # the next read, begun after them all, takes GitHub's word again
        self.assertEqual(board.CACHE["acme/1"]["items"]["PVTI_5"]["status"], "Backlog")
        self.assertEqual(board.CACHE["acme/1"]["written"], {})

        # After a restart the board opens from its copy on disk, with no call to GitHub, and the loop
        # checks it on its next pass.
        board.CACHE.clear()
        board.WAKE.clear()
        github.calls.clear()
        self.assertEqual(len(board.view(self.cfg, "acme/1")["items"]), 5)
        self.assertEqual((github.calls, board.WAKE.is_set()), ([], True))
        stop = threading.Event()
        loop = threading.Thread(target=board.board_loop, args=(self.cfg, stop), daemon=True)
        loop.start()
        for _ in range(100):
            if "BoardStamp" in github.ops():
                break
            time.sleep(0.05)
        stop.set()
        board.WAKE.set()
        loop.join(5)
        self.assertIn("BoardStamp", github.ops())
        self.assertFalse(loop.is_alive())

    def test_every_id_is_checked_and_a_move_can_be_undone(self):
        self.widgets()
        github = self.github
        github.issue(5, "Question", "kind:research")
        github.issue(6, "Other repo's", "kind:research")
        github.items["PVTI_6"]["content"]["repository"]["nameWithOwner"] = "acme/elsewhere"
        self.assertEqual(board.boards(self.cfg)["boards"][0]["key"], "acme/1")
        for owner, number in (("acme", None), ("acme", 0), ("-x", 1), ("acme", "1x")):
            with self.assertRaises(tools.Hold, msg=(owner, number)):
                board.board_key(owner, number)
        for key in ("other/1", "acme/2"):
            with self.assertRaises(tools.Hold, msg=key):
                board.view(self.cfg, key)
        self.assertEqual(board.board_key("ACME", "1"), "acme/1")  # GitHub logins ignore case
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((shown["project"]["key"], board.viewer()), ("acme/1", "me"))
        self.assertEqual(shown["done_status"], "Done")  # where a closed issue's card belongs: the merged Status
        self.assertEqual(shown["queued_status"], "In progress")  # where a Run moves a card
        self.cfg["board_status"] = {"merged": "Released", "queued": "Doing", "acme/1": {"merged": "Shipped"}}
        self.assertEqual([board.view(self.cfg, "acme/1")[name] for name in ("done_status", "queued_status")], ["Shipped", "Doing"])
        self.cfg["board_status"]["acme/1"]["queued"] = "Building"
        self.assertEqual(board.view(self.cfg, "acme/1")["queued_status"], "Building")
        self.cfg["board_status"] = {}
        other = next(row for row in shown["items"] if row["number"] == 6)
        self.assertEqual((other["project"], other["actions"]), (None, ["move", "priority"]))  # no deck project works there

        # Moves: only a known item, only to one of the board's Status options; Undo goes back where it was.
        for item, status_id in (("PVTI_99", "s_ready"), ("nope", "s_ready"), (5, "s_ready"), ("PVTI_5", "s_nope"),
                                ("PVTI_5", 3)):
            with self.assertRaises(tools.Hold, msg=(item, status_id)):
                board.move(self.cfg, item, status_id)
        self.assertEqual(github.status(5), "Backlog")
        row, was = board.move(self.cfg, "PVTI_5", "s_ready")
        self.assertEqual((row["status"], was, github.status(5)), ("Ready", "s_backlog", "Ready"))
        self.assertEqual(self.rows()[5]["status"], "Ready")
        row, was = board.move(self.cfg, "PVTI_5", was)
        self.assertEqual((row["status"], was), ("Backlog", "s_ready"))
        row, _ = board.move(self.cfg, "PVTI_5", None)
        self.assertEqual((row["status"], github.status(5)), (None, None))
        self.assertIn("BoardClear", github.ops())
        # A write the re-read cannot confirm still shows on the card.
        github.fail.add("BoardItem")
        row, _ = board.move(self.cfg, "PVTI_5", "s_done")
        self.assertEqual((row["status"], row["status_id"]), ("Done", "s_done"))
        github.fail.clear()

        # Priority: an issue field, set with setIssueFieldValue; only the board's options.
        for option in ("IFSSO_none", "s_ready", ["IFSSO_low"]):
            with self.assertRaises(tools.Hold, msg=option):
                board.set_priority(self.cfg, "PVTI_5", option)
        self.fake.api.clear()
        row = board.set_priority(self.cfg, "PVTI_5", "IFSSO_low")
        self.assertEqual((row["priority"], row["priority_id"]), ("Low", "IFSSO_low"))
        self.assertEqual(self.over_http(), ["BoardItem", "BoardPriority", "BoardItem"])  # an issue field, read again after
        self.assertEqual(github.calls[-2][1]["input"], {"issueId": "I_5", "issueFields": [
            {"fieldId": "IFSS_prio", "singleSelectOptionId": "IFSSO_low"}]})
        self.assertIsNone(board.set_priority(self.cfg, "PVTI_5", None)["priority"])
        # Priority belongs to the issue, so a card archived since the board was read is refused before the write.
        github.issue(4, "Archived since", "kind:research")
        board.sync("acme/1", full=True)
        github.items["PVTI_4"]["isArchived"] = True
        github.calls.clear()
        with self.assertRaisesRegex(board.Gone, "^That item is no longer on the board$"):
            board.set_priority(self.cfg, "PVTI_4", "IFSSO_low")
        self.assertEqual(github.ops(), ["BoardItem"])
        del github.items["PVTI_4"]
        # An item that left the board: GitHub refuses the write, and reading it again drops it.
        del github.items["PVTI_6"]
        with self.assertRaisesRegex(tools.Hold, "^GitHub refused POST /graphql: Could not resolve to a node with the global id of 'PVTI_6'$"):
            board.move(self.cfg, "PVTI_6", "s_ready")
        with self.assertRaisesRegex(board.Gone, "^That item is no longer on the board$"):
            board.refresh("acme/1", "PVTI_6")
        self.assertNotIn(6, self.rows())
        with self.assertRaisesRegex(tools.Hold, "on no board the deck has read"):
            board.locate("PVTI_6")

    def test_a_new_issue_is_made_only_in_a_configured_repository_and_always_answered(self):
        self.widgets()
        github = self.github
        github.issue(5, "Question", "kind:research")
        board.view(self.cfg, "acme/1")
        good = {"key": "acme/1", "repo": "acme/widgets", "title": "Find out", "body": "Why?", "kind": "research",
                "priority": "IFSSO_high", "parent": "PVTI_5", "status": "s_ready"}
        for bad in ({"repo": "acme/elsewhere"}, {"repo": "other/widgets"}, {"repo": 5}, {"title": " "}, {"title": "x" * 300},
                    {"kind": "spec"}, {"priority": "s_ready"}, {"parent": "PVTI_99"}, {"parent": "PVTI_x;"},
                    {"status": "IFSSO_high"}, {"key": "other/1"}, {"body": 5}):
            with self.assertRaises(tools.Hold, msg=bad):
                board.create(self.cfg, **(good | bad))
        github.labels.discard("kind:decision")
        with self.assertRaisesRegex(tools.Hold, "^acme/widgets has no kind:decision label$"):
            board.create(self.cfg, **(good | {"kind": "decision"}))
        self.assertNotIn("BoardCreate", github.ops())
        self.fake.api.clear()
        made = board.create(self.cfg, **good)
        # The repository's label, then the new issue, its Status and the card read again.
        self.assertEqual(self.over_http(), ["RepoLabel", "BoardCreate", "BoardMove", "BoardItem"])
        sent = next(variables for operation, variables in github.calls if operation == "BoardCreate")["input"]
        self.assertEqual(sent, {"repositoryId": "R_widgets", "title": "Find out", "body": "Why?", "projectV2Ids": ["PVT_acme1"],
                                "labelIds": ["LA_kind:research"], "parentIssueId": "I_5",
                                "issueFields": [{"fieldId": "IFSS_prio", "singleSelectOptionId": "IFSSO_high"}]})
        row = made["row"]
        self.assertEqual((row["number"], row["status"], row["priority"], row["labels"], row["parent"]["number"], made["problems"]),
                         (6, "Ready", "High", ["kind:research"], 5, []))
        self.assertEqual(made["issue"], {"id": "I_6", "number": 6, "url": "https://github.com/acme/widgets/issues/6",
                                         "repo": "acme/widgets", "item": "PVTI_6"})
        self.assertEqual(github.status(6), "Ready")
        made = board.create(self.cfg, **(good | {"title": "Decide", "kind": "", "parent": None}))
        self.assertEqual(made["row"]["labels"], [])
        # Once GitHub has made the issue, it is answered even when its Status or card fails, so a client
        # never makes it again.
        github.fail.update({"BoardItem", "BoardMove"})
        made = board.create(self.cfg, **(good | {"title": "Card unread", "parent": None}))
        self.assertEqual((made["issue"]["number"], made["issue"]["url"], made["row"]),
                         (8, "https://github.com/acme/widgets/issues/8", None))
        self.assertEqual([problem.split(":")[0] for problem in made["problems"]],
                         ["Its Status was not set", "Its card could not be read"])
        github.fail.clear()
        # An answer GitHub should never give is reported, and the issue it made is still named.
        with patch.object(FakeGitHub, "BoardItem", lambda github, variables: {"node": {"id": "PVTI_9", "project": {"id": "PVT_acme1"}, "fieldValues": {"nodes": 5}}}):
            made = board.create(self.cfg, **(good | {"title": "Odd answer", "parent": None, "status": None}))
        self.assertEqual((made["issue"]["number"], made["row"]), (9, None))
        self.assertIn("GitHub's answer was not what the deck expected", made["problems"][0])

    def test_a_new_issue_is_answered_when_the_deck_stops_or_the_disk_fails_while_its_card_is_placed(self):
        self.widgets()
        github = self.github
        board.view(self.cfg, "acme/1")
        good = {"key": "acme/1", "repo": "acme/widgets", "title": "Find out", "body": "Why?", "kind": "research",
                "status": "s_ready"}

        def stopping(github, variables):
            raise tools.Stopping

        def disk_full(github, variables):
            raise OSError(errno.ENOSPC, "No space left on device")

        # A stop, or GitHub out of reach, before GitHub makes the issue raises, and nothing is made.
        for operation, failure, raised in (("RepoLabel", stopping, tools.Stopping), ("RepoLabel", disk_full, tools.Hold)):
            with patch.object(FakeGitHub, operation, failure), self.assertRaises(raised):
                board.create(self.cfg, **good)
        self.assertNotIn("BoardCreate", github.ops())
        # After it, the issue is still answered with its number and URL, and the failure is named.
        with patch.object(FakeGitHub, "BoardMove", stopping):
            made = board.create(self.cfg, **(good | {"title": "Stopped"}))
        self.assertEqual((made["issue"]["number"], made["issue"]["url"], made["issue"]["item"], made["row"]),
                         (1, "https://github.com/acme/widgets/issues/1", "PVTI_1", None))
        self.assertEqual(len(made["problems"]), 1)
        self.assertIn("deck stopped", made["problems"][0])
        with patch.object(FakeGitHub, "BoardItem", disk_full):
            made = board.create(self.cfg, **(good | {"title": "Disk full"}))
        self.assertEqual((made["issue"]["number"], made["issue"]["url"], made["row"]),
                         (2, "https://github.com/acme/widgets/issues/2", None))
        self.assertEqual(github.status(2), "Ready")
        self.assertEqual(len(made["problems"]), 1)
        self.assertIn("No space left on device", made["problems"][0])

    def filled(self, count):
        """Open board acme/1 with `count` made-up issues in place of what it held."""
        self.github.items.clear()
        for number in range(1, count + 1):
            self.github.issue(number, f"Ticket {number}", ("Docs", "Engine", "Art")[number % 3], "kind:implementation",
                              "ready-for-agent", parent=9000, state="CLOSED" if number % 5 == 0 else "OPEN")
        board.CACHE.clear()
        board.sync("acme/1", full=True)

    def test_a_board_read_builds_its_lookups_once_however_many_rows_it_has(self):
        self.widgets()
        board.viewer()
        for number in range(1, 51):  # 40 open tasks and 10 finished ones
            tasks.add(self.cfg, "widgets", "dev", f"Task {number}", "Do it", issue=number,
                      state="merged" if number % 5 == 0 else "queued")

        def read(count):
            """A board of `count` rows and how often reading it built or walked each lookup."""
            self.filled(count)
            with contextlib.ExitStack() as stack:
                spies = {name: stack.enter_context(patch.object(module, name, wraps=getattr(module, name)))
                         for module, name in ((board, "repos"), (board, "open_tasks"), (board, "states_of"),
                                              (tasks, "load_all"), (tasks, "issue_repo"))}
                rows = self.rows()
                return rows, {name: spy.call_count for name, spy in spies.items()}
        few, small = read(20)
        many, large = read(2000)
        self.assertEqual((len(few), len(many)), (20, 2000))
        self.assertEqual(large, small)  # the cost of the lookups does not grow with the board
        self.assertEqual({name: large[name] for name in ("open_tasks", "states_of", "load_all")},
                         {"open_tasks": 1, "states_of": 1, "load_all": 1})
        self.assertEqual({number for number, row in many.items() if row["task"]}, {n for n in range(1, 51) if n % 5})
        # A row of the board is the row that a client gets for one card alone, whose lookups are its own.
        _, entry, _ = board.locate("PVTI_1")
        for number in (1, 5, 51, 2000):
            self.assertEqual(many[number], board.decorate(self.cfg, entry["items"][f"PVTI_{number}"], entry))

    def test_a_ticket_shows_where_it_stands_and_why_run_ready_leaves_it_out(self):
        self.widgets()
        github = self.github
        github.issue(30, "Area A, phase 0", "kind:implementation", sub=(8, 0))

        def ticket(number, body, *labels, **extra):
            node = github.issue(number, f"Ticket {number}", *labels, parent=extra.pop("parent", 30), **extra)
            node["content"]["body"] = f"**Epic:** #30\n**Blocked by:** {body}\n\n## What to build\n"
        ticket(31, "nothing", "kind:implementation", "ready-for-agent")
        ticket(32, "nothing", "kind:implementation", "ready-for-agent", "guarded")
        ticket(33, "Build it, #31; Area D, phase 1 work; The owner's sessions (owner-run, no ticket)", "kind:implementation",
               "blocked")
        ticket(34, "nothing", "kind:spike", "ready-for-agent")
        ticket(35, "nothing", "kind:implementation", "ready-for-agent", assignees=("alice",))
        ticket(36, "Build it, #31", "kind:implementation", "ready-for-agent")  # labelled ready, but #31 is open
        ticket(37, "Done before, #29", "kind:implementation", "ready-for-agent", assignees=("me",))
        ticket(38, "nothing", "kind:implementation", "parked")
        ticket(40, "Elsewhere, #12", "kind:implementation", "ready-for-agent")  # #12 is not on this board: it may be open
        ticket(41, "Site work, acme/site#29", "kind:implementation", "ready-for-agent")  # not acme/widgets#29, which is closed
        ticket(42, "Done before, ACME/Widgets#29", "kind:implementation", "ready-for-agent")  # its own repository, spelt out
        ticket(43, "Area D, phase 1 work", "kind:implementation", "ready-for-agent")  # labelled ready, but waits on no ticket
        github.issue(29, "Done before", "kind:implementation", state="CLOSED", status="Done", parent=30)
        board.viewer()  # read first: a ticket assigned to you can still be one Run ready starts
        rows = self.rows()
        flows = {number: row["flow"] for number, row in rows.items()}
        self.assertIsNone(flows[30])  # an epic is not a ticket
        self.assertEqual(flows[29], {"needs_owner": False})  # nor is a closed issue, which waits for nobody
        self.assertEqual(flows[31], {"state": "ready", "guarded": False, "needs_owner": False, "blockers": [], "untracked": [],
                                     "batch": True, "why": None})
        self.assertEqual(flows[32], {"state": "ready", "guarded": True, "needs_owner": False, "blockers": [], "untracked": [],
                                     "batch": False, "why": "Issue #32 is guarded; run it from its card"})
        self.assertEqual(flows[33], {"state": "blocked", "guarded": False, "needs_owner": False,
                                     "blockers": [{"repo": None, "number": 31, "state": "OPEN"}],
                                     "untracked": ["Area D, phase 1 work", "The owner's sessions (owner-run, no ticket)"],
                                     "batch": False, "why": "Issue #33 is blocked or parked"})
        self.assertEqual(flows[37]["blockers"], [{"repo": None, "number": 29, "state": "CLOSED"}])
        self.assertEqual(flows[40]["blockers"], [{"repo": None, "number": 12, "state": None}])
        self.assertEqual(flows[41]["blockers"], [{"repo": "acme/site", "number": 29, "state": None}])
        self.assertEqual(flows[42]["blockers"], [{"repo": None, "number": 29, "state": "CLOSED"}])
        self.assertEqual({number for number, flow in flows.items() if flow and flow.get("batch")}, {31, 37, 42})
        self.assertEqual(flows[38]["state"], "parked")
        reasons = {number: board.refusal(self.cfg, row, None, row["flow"]) for number, row in rows.items()}
        self.assertEqual(reasons, {
            29: "Issue #29 is not an open ticket", 30: "Issue #30 is not an open ticket", 31: None,
            32: "Issue #32 is guarded; run it from its card",
            33: "Issue #33 is blocked or parked",
            34: "Issue #34 is not an implementation ticket; run it from its card",
            35: "Issue #35 is assigned to alice; run it from its card",
            36: "Issue #36 still waits on #31",
            37: None,
            38: "Issue #38 is blocked or parked",
            40: "Issue #40 still waits on #12",
            41: "Issue #41 still waits on acme/site#29",
            42: None,
            43: "Issue #43 still waits on work with no ticket"})
        # A client shows these words, so it never works the reasons out by itself.
        self.assertEqual({number: flow["why"] for number, flow in flows.items() if flow and "why" in flow},
                         {number: reason for number, reason in reasons.items() if number not in (29, 30)})
        # A ticket with an open pull request is worked already, in or outside the deck.
        github.items["PVTI_31"]["content"]["closedByPullRequestsReferences"]["nodes"] = [
            {"number": 88, "state": "OPEN", "url": "https://github.com/acme/widgets/pull/88"}]
        board.sync("acme/1", full=True)
        row = self.rows()[31]
        self.assertEqual((row["flow"]["batch"], board.refusal(self.cfg, row, None, row["flow"])),
                         (False, "Issue #31 has an open pull request (#88); run it from its card"))

    def test_a_ticket_with_the_owner_label_says_it_waits_for_the_owner_beside_its_state(self):
        self.widgets()
        github, owner = self.github, "needs-owner-decision"
        github.issue(30, "Engine", "kind:implementation", owner, sub=(5, 0))
        github.issue(31, "Choose the format", owner, parent=30)
        github.issue(32, "Choose the colours", "kind:decision", "blocked", owner, parent=30)
        github.issue(33, "Chosen before", "kind:decision", owner, state="CLOSED", status="Done", parent=30)
        ready = ("kind:implementation", "ready-for-agent")
        for number, labels in ((34, (*ready, owner)), (35, ready), (36, (*ready, "ask-me"))):
            github.issue(number, f"Ticket {number}", *labels, parent=30)["content"]["body"] = "**Blocked by:** nothing\n"
        board.viewer()

        def waiting(rows):
            return {number: row["flow"] and row["flow"]["needs_owner"] for number, row in rows.items()}
        rows = self.rows()
        self.assertEqual(waiting(rows), {30: None, 31: True, 32: True, 33: False, 34: True, 35: False, 36: False})
        # It is no state of its own, and Run ready starts the same tickets with it as without it.
        self.assertEqual({number: row["flow"]["state"] for number, row in rows.items() if row["state"] == "OPEN" and row["flow"]},
                         {31: "", 32: "blocked", 34: "ready", 35: "ready", 36: "ready"})
        self.assertEqual({number for number, row in rows.items() if row["flow"] and row["flow"].get("batch")}, {34, 35, 36})

        # The label is the one the settings name, with no new read of GitHub.
        self.cfg["labels"] = self.cfg["labels"] | {"owner": "ask-me"}
        self.assertEqual(waiting(self.rows()), {30: None, 31: False, 32: False, 33: False, 34: False, 35: False, 36: True})

    def test_a_blocked_by_line_past_the_body_preview_still_holds_the_ticket_back(self):
        self.widgets()
        github = self.github
        github.issue(30, "Area A, phase 0", "kind:implementation", sub=(2, 0))
        github.issue(32, "Build it", "kind:implementation", "ready-for-agent", parent=30)
        late = github.issue(37, "Then this", "kind:implementation", "ready-for-agent", parent=30)
        late["content"]["body"] = "x" * board.BODY_LIMIT + "\n**Blocked by:** Build it, #32; " + "y" * 500 + "\n"
        board.viewer()
        row = self.rows()[37]
        self.assertEqual(len(row["body"]), board.BODY_LIMIT)  # the preview the owner sees is still cut
        self.assertNotIn("Blocked by", row["body"])
        self.assertEqual(row["blocked_by"], [{"text": "Build it, #32", "refs": [{"repo": None, "number": 32}]},
                                             {"text": "y" * 200, "refs": []}])  # an entry's text is kept short
        self.assertEqual(row["flow"]["blockers"], [{"repo": None, "number": 32, "state": "OPEN"}])
        self.assertFalse(row["flow"]["batch"])
        self.assertEqual(board.refusal(self.cfg, row, None, row["flow"]), "Issue #37 still waits on #32")

        # A copy saved before rows kept their blockers: Run ready refuses its tickets, never reading the
        # preview instead, and the next sync reads the board whole again.
        late["content"]["body"] = "**Blocked by:** nothing\n"
        saved = json.loads(board.disk("acme/1").read_text(encoding="utf-8"))
        for item in saved["items"]:
            item.pop("blocked_by")
        board.disk("acme/1").write_text(json.dumps(saved), encoding="utf-8")
        board.CACHE.clear()
        row = self.rows()[37]
        self.assertFalse(row["flow"]["batch"])
        self.assertEqual(board.refusal(self.cfg, row, None, row["flow"]),
                         "Issue #37 has a Blocked by line the deck has not read yet; refresh the board")
        github.calls.clear()
        board.sync("acme/1")
        self.assertIn("BoardSchema", github.ops())  # read whole, not by stamp and delta
        row = self.rows()[37]
        self.assertEqual((row["blocked_by"], row["flow"]["batch"]), ([], True))

    def test_a_blocked_by_line_the_deck_cannot_read_holds_only_its_own_ticket_back(self):
        self.widgets()
        github = self.github
        github.issue(30, "Area A, phase 0", "kind:implementation", sub=(2, 0))
        github.issue(31, "Build it", "kind:implementation", "ready-for-agent", parent=30)
        odd = github.issue(37, "Then this", "kind:implementation", "ready-for-agent", parent=30)
        # A number longer than Python turns into an int by default.
        odd["content"]["body"] = "x" * board.BODY_LIMIT + "\n**Blocked by:** #" + "9" * 5000 + "\n"
        board.viewer()
        rows = self.rows()  # the board still loads
        self.assertEqual((rows[31]["blocked_by"], rows[31]["flow"]["batch"]), ([], True))
        self.assertEqual((rows[37]["blocked_by"], rows[37]["flow"]["batch"]), (None, False))
        self.assertEqual(board.refusal(self.cfg, rows[37], None, rows[37]["flow"]),
                         "Issue #37 has a Blocked by line the deck cannot read; fix the line")
        # Saved so, the row is not taken for one saved before rows kept their blockers.
        board.CACHE.clear()
        github.calls.clear()
        board.sync("acme/1")
        self.assertNotIn("BoardSchema", github.ops())

    def ticket(self, number, line="nothing", *blockers):
        """A ready ticket of the epic #30 whose Blocked by line is `line` and whose links on GitHub name `blockers` (FakeGitHub.link)."""
        node = self.github.issue(number, f"Ticket {number}", "kind:implementation", "ready-for-agent", parent=30)
        node["content"]["body"] = f"**Blocked by:** {line}\n"
        self.github.link(f"I_{number}", *blockers)

    def test_a_ticket_waits_on_its_blocked_by_line_and_its_links_on_github_together(self):
        self.widgets()
        ours, site, both, linked = "acme/widgets", "acme/site", ["line", "github"], ["github"]
        self.ticket(5)
        self.github.issue(6, "Closed", state="CLOSED", status="Done")
        self.github.issue(7, "Merged", kind="PullRequest", state="MERGED")
        self.ticket(11, "Build it, #5")
        self.ticket(12, "nothing", (ours, 5, "OPEN"))
        self.ticket(13, "ACME/Widgets#5", ("Acme/Widgets", 5, "OPEN"))
        self.ticket(14, "nothing", (site, 5, "CLOSED"))
        self.ticket(15, "#90", (ours, 90, "CLOSED"))  # on no board: the link alone knows its state
        self.ticket(16, "nothing", (ours, 91, "OPEN"))
        self.ticket(17, "#7")  # a pull request has no state as a blocker, and GitHub links none
        self.ticket(18, "nothing", (ours, 6, "OPEN"))  # closed since the link was read: its own card is newer
        self.github.links["I_18"][0]["updatedAt"] = "2026-11-21T12:00:00Z"
        self.ticket(19, "#5", (site, 8, "OPEN"))
        self.ticket(20, "nothing", (site, 8, "CLOSED"), None)
        self.ticket(21, "Work with no ticket yet", (site, 8, "CLOSED"))
        board.viewer()
        rows = self.rows()
        self.assertEqual({number: [tuple(blocker.values()) for blocker in rows[number]["flow"]["blockers"]] for number in range(11, 22)}, {
            11: [(None, 5, "OPEN")], 12: [(None, 5, "OPEN", linked)], 13: [(None, 5, "OPEN", both)], 14: [(site, 5, "CLOSED", linked)],
            15: [(None, 90, "CLOSED", both)], 16: [(None, 91, "OPEN", linked)], 17: [(None, 7, None)], 18: [(None, 6, "CLOSED", linked)],
            19: [(None, 5, "OPEN", ["line"]), (site, 8, "OPEN", linked)], 20: [(site, 8, "CLOSED", linked)], 21: [(site, 8, "CLOSED", linked)]})
        self.assertEqual({number: rows[number]["flow"]["why"] for number in range(11, 22)}, {
            11: "Issue #11 still waits on #5", 12: "Issue #12 still waits on #5", 13: "Issue #13 still waits on #5", 14: None, 15: None,
            16: "Issue #16 still waits on #91", 17: "Issue #17 still waits on #7", 18: None, 19: "Issue #19 still waits on #5, acme/site#8",
            20: "Issue #20 is blocked on GitHub by an issue the deck cannot read", 21: "Issue #21 still waits on work with no ticket"})
        self.assertEqual({number for number, row in rows.items() if (row["flow"] or {}).get("batch")}, {5, 14, 15, 18})
        self.assertEqual((rows[14]["links"], "links" in rows[11]), ([{"repo": site, "number": 5, "state": "CLOSED", "updated": NOW}], False))
        self.assertEqual({number: (rows[number]["flow"]["untracked"], rows[number]["flow"].get("unreadable")) for number in (14, 20, 21)},
                         {14: ([], None), 20: ([], 1), 21: (["Work with no ticket yet"], None)})

    def test_a_merge_marks_ready_only_what_the_boards_own_check_then_starts(self):
        self.widgets()
        ours, site = "acme/widgets", "acme/site"
        self.github.issue(40, "Merged", state="CLOSED", status="Done")
        self.github.issue(50, "Open")
        self.ticket(11, "#40")
        self.ticket(12, "#40", (ours, 50, "OPEN"))
        self.ticket(13, "nothing", (site, 5, "CLOSED"))
        self.ticket(14, "#40", (site, 6, "OPEN"))
        self.ticket(15, "#40", None)
        self.ticket(16, "acme/site#5")
        self.ticket(17, "nothing", (ours, 41, "OPEN"))  # closed, on no board, and the link not yet showing it
        self.fake.issue_states = {40: "CLOSED", 41: "CLOSED", 50: "OPEN"}
        tickets = {number: self.github.items[f"PVTI_{number}"]["content"] for number in range(11, 18)}
        for number, content in tickets.items():
            content["labels"]["nodes"][1] = {"name": "blocked"}
            self.fake.blocked_rows.append({"number": number, "body": content["body"], "labels": content["labels"]["nodes"], "author_association": "OWNER"})
        task = tasks.add(self.cfg, "widgets", "dev", "Build it", "Work the issue", issue=40)
        task.update(state="merged", unblock="pending", unblock_since=time.time())
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], task["unblocked"]), ("pending", [11, 13]))
        for number in task["unblocked"]:
            tickets[number]["labels"]["nodes"][1] = {"name": "ready-for-agent"}
        board.viewer()
        flows = {number: self.rows()[number]["flow"] for number in tickets}
        self.assertEqual([number for number, flow in flows.items() if flow["batch"]], [11, 13])
        # The card of each one left blocked names what holds it.
        self.assertEqual({number: [(b["number"], b["state"]) for b in flow["blockers"] if b["state"] != "CLOSED"] or flow.get("unreadable")
                          for number, flow in flows.items() if not flow["batch"]},
                         {12: [(50, "OPEN")], 14: [(6, "OPEN")], 15: 1, 16: [(5, None)], 17: [(41, "OPEN")]})

    def test_a_blocker_reopened_since_its_card_was_read_holds_back_a_ticket_read_again(self):
        self.widgets()
        self.github.issue(5, "Closed", state="CLOSED", status="Done")
        self.ticket(12, "#5", ("acme/widgets", 5, "CLOSED"))
        self.assertTrue(self.rows()[12]["flow"]["batch"])
        self.github.items["PVTI_5"]["content"] |= {"state": "OPEN", "updatedAt": "2099-01-01T00:00:00Z"}
        self.github.link("I_12", ("acme/widgets", 5, "OPEN"))
        board.refresh("acme/1", "PVTI_12")  # the ticket alone: the blocker's card still says closed
        flow = self.rows()[12]["flow"]
        self.assertEqual((flow["blockers"][0]["state"], flow["why"]), ("OPEN", "Issue #12 still waits on #5"))

    def test_a_card_and_a_link_of_one_moment_that_disagree_hold_the_ticket_back(self):
        # GitHub's times are in whole seconds: a close and a reopen within one leave two states with one time.
        self.widgets()
        self.github.issue(5, "Closed", state="CLOSED", status="Done")
        self.github.issue(6, "Open")
        self.ticket(12, "#5", ("acme/widgets", 5, "CLOSED"))
        self.ticket(13, "#6", ("acme/widgets", 6, "OPEN"))
        self.rows()
        for issue, number, state in (("I_12", 5, "OPEN"), ("I_13", 6, "CLOSED")):
            self.github.link(issue, ("acme/widgets", number, state))
            board.refresh("acme/1", f"PVTI_{issue[2:]}")  # the ticket alone: the blocker's card is as it was
            flow = self.rows()[int(issue[2:])]["flow"]
            self.assertEqual((flow["blockers"][0]["state"], flow["batch"]), ("OPEN", False))

    def test_a_blocker_github_links_that_closes_lets_its_ticket_start(self):
        self.widgets()
        self.ticket(5)
        self.ticket(12, "nothing", ("acme/widgets", 5, "OPEN"))
        self.assertFalse(self.rows()[12]["flow"]["batch"])
        self.github.items["PVTI_5"]["content"] |= {"state": "CLOSED", "updatedAt": "2099-01-01T00:00:00Z"}
        board.sync("acme/1")
        self.assertTrue(self.rows()[12]["flow"]["batch"])

    def test_a_copy_saved_before_rows_kept_their_links_starts_nothing_and_is_read_whole(self):
        self.widgets()
        self.ticket(12)
        board.viewer()
        self.assertTrue(self.rows()[12]["flow"]["batch"])
        self.github.link("I_12", ("acme/site", 8, "OPEN"))
        saved = board.disk("acme/1")
        old = json.loads(saved.read_text(encoding="utf-8"))
        del old["links"]
        saved.write_text(json.dumps(old), encoding="utf-8")
        board.CACHE.clear()
        unread = "Issue #12 has links on GitHub the deck has not read yet; refresh the board"
        self.assertEqual(self.rows()[12]["flow"]["why"], unread)
        self.github.fail = {"BoardSchema"}
        board.sync("acme/1")  # refused, and saved again with its error
        board.CACHE.clear()
        self.assertEqual(self.rows()[12]["flow"]["why"], unread)
        self.github.fail = set()
        board.sync("acme/1")  # the stamp has not changed
        self.assertEqual(self.rows()[12]["flow"]["why"], "Issue #12 still waits on acme/site#8")
        board.CACHE.clear()
        self.github.calls.clear()
        board.sync("acme/1")
        self.assertEqual(self.github.ops(), ["BoardStamp"])  # the new copy needs no full read

    def test_a_card_an_old_copy_left_with_unread_links_keeps_the_full_read_due(self):
        self.widgets()
        self.ticket(12)
        self.rows()
        row = board.CACHE["acme/1"]["items"]["PVTI_12"]
        board.merge_row("acme/1", row | {"links": None})
        self.assertEqual(board.CACHE["acme/1"]["full_at"], 0)

    def test_every_single_select_field_is_in_the_schema_and_its_chosen_option_on_each_row(self):
        self.widgets()
        github = self.github
        github.selects = {"Area": ["Docs", "Engine", "Art"], "Platform": ["Desktop"]}
        github.issue(5, "Five", "kind:implementation")
        github.issue(6, "Six", status=None)
        github.pick(5, "Area", "Engine")
        shown = board.view(self.cfg, "acme/1")
        fields = shown["fields"]
        self.assertEqual([field["name"] for field in fields["selects"]], ["Status", "Size", "Area", "Platform"])  # the board's order
        self.assertEqual(fields["selects"][:2], [fields["status"], fields["size"]])
        self.assertEqual(fields["selects"][2], {"id": "F_Area", "name": "Area", "options": [
            {"id": "o_Docs", "name": "Docs"}, {"id": "o_Engine", "name": "Engine"}, {"id": "o_Art", "name": "Art"}]})
        rows = {row["number"]: row for row in shown["items"]}
        self.assertEqual(rows[5]["selects"], {"Status": {"id": "s_backlog", "name": "Backlog"}, "Area": {"id": "o_Engine", "name": "Engine"}})
        self.assertEqual(rows[6]["selects"], {})

    def area_board(self):
        """Board acme/1 with two further fields, "Part" and "Platform": one card with a part, one with none."""
        self.widgets()
        self.github.selects = {"Part": ["Docs", "Engine", "Art"], "Platform": ["Desktop"]}
        self.github.issue(5, "Five", "kind:implementation")
        self.github.issue(6, "Six", "kind:implementation")
        self.github.pick(5, "Part", "Engine")

    def areas(self, key="acme/1"):
        """The name of the board's area field, each card's area and its option's id, and what the board says above its cards."""
        shown = board.view(self.cfg, key)
        area = shown["fields"]["area"]
        return area and area["name"], {row["number"]: (row["area"], row["area_id"]) for row in shown["items"]}, shown["notice"]

    def test_a_boards_area_comes_from_the_field_its_setting_names(self):
        self.area_board()
        none = {5: (None, None), 6: (None, None)}
        self.assertEqual(self.areas(), (None, none, ""))
        for unset in ({}, {"acme/1": {}}, {"acme/1": {"field": ""}}, {"acme/2": {"field": "Part"}}):
            self.cfg["board_area"] = unset
            self.assertEqual(self.areas(), (None, none, ""), unset)
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}}
        self.assertEqual(self.areas(), ("Part", {5: ("Engine", "o_Engine"), 6: (None, None)}, ""))
        self.assertEqual(board.view(self.cfg, "acme/1")["fields"]["area"], {"id": "F_Part", "name": "Part", "options": [
            {"id": "o_Docs", "name": "Docs"}, {"id": "o_Engine", "name": "Engine"}, {"id": "o_Art", "name": "Art"}]})
        # A card a write answers with has it too, and the saved copy keeps the board as GitHub has it.
        row, _ = board.move(self.cfg, "PVTI_5", "s_ready")
        self.assertEqual(board.decorate(self.cfg, row, board.CACHE["acme/1"])["area"], "Engine")
        self.assertNotIn("area", json.loads(board.disk("acme/1").read_text(encoding="utf-8"))["fields"])

    def test_an_area_field_the_board_lacks_reads_as_unset_and_says_what_it_could_be(self):
        self.area_board()
        self.cfg["board_area"] = {"acme/1": {"field": "Topic"}}
        name, cards, notice = self.areas()
        self.assertEqual((name, cards), (None, {5: (None, None), 6: (None, None)}))
        self.assertEqual(notice, 'No area is shown: [board_area."acme/1"] in config.toml names the field "Topic", and this board '
                                 'has no single-select field of that name. It could be "Status", "Size", "Part" or "Platform".')
        self.assertEqual(self.rows()[5]["priority"], "High")  # the notice is not the one for a board read without its Priority
        with patch.object(board, "MAX_PAGES", 1):  # beside what else the board says
            self.github.page = 1
            board.sync("acme/1", full=True)
        self.assertRegex(self.areas()[2], r"^The deck read only .* No area is shown: ")
        self.github.selects = {}  # a field that holds the Status or the Size can be named too
        self.github.page = 100
        board.sync("acme/1", full=True)
        self.assertTrue(self.areas()[2].endswith('It could be "Status" or "Size".'), self.areas()[2])
        self.cfg["board_area"] = {"acme/1": {"field": "Size"}}
        self.assertEqual(self.areas()[0], "Size")

    def test_an_area_field_renamed_on_github_is_named_in_the_notice_until_the_setting_follows(self):
        self.area_board()
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}}
        self.assertEqual(self.areas()[0], "Part")
        github = self.github
        github.selects = {"Track": ["Docs", "Engine", "Art"]}
        github.items["PVTI_5"]["fieldValues"]["nodes"].pop()
        github.pick(5, "Track", "Engine")
        github.updated = "2099-01-01T00:01:00Z"  # a rename moves the board's update time and no card's
        github.calls.clear()
        board.sync("acme/1", cfg=self.cfg)
        self.assertEqual(github.ops(), ["BoardStamp", "BoardSchema", "BoardSchema", "BoardStamp", "BoardItems"])
        name, cards, notice = self.areas()
        self.assertEqual((name, cards[5]), (None, (None, None)))
        self.assertIn('It could be "Status", "Size" or "Track".', notice)
        self.cfg["board_area"] = {"acme/1": {"field": "Track"}}
        self.assertEqual(self.areas(), ("Track", {5: ("Engine", "o_Engine"), 6: (None, None)}, ""))
        # With the fields as they were, a new update time costs one read of them, and only the changed cards are read.
        github.updated = "2099-01-01T00:02:00Z"
        github.calls.clear()
        board.sync("acme/1", cfg=self.cfg)
        self.assertEqual(github.ops(), ["BoardStamp", "BoardSchema", "BoardItems"])
        # A board that names no area field reads the items alone.
        self.cfg["board_area"] = {}
        github.updated = "2099-01-01T00:03:00Z"
        github.calls.clear()
        board.sync("acme/1", cfg=self.cfg)
        self.assertEqual(github.ops(), ["BoardStamp", "BoardItems"])

    def named_area_board(self):
        """area_board, its field "Part" named as the area field and the board read once."""
        self.area_board()
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}}
        self.rows()
        self.github.calls.clear()

    def set_area(self, number, option, seen, key="acme/1"):
        return board.set_area(self.cfg, key, f"PVTI_{number}", option, seen)

    def writes(self):
        """What was sent to GitHub other than reads."""
        return [(operation, sent["input"]) for operation, sent in self.github.calls if "input" in sent]

    def test_an_area_is_set_changed_and_cleared_and_nothing_else_of_the_card_changes(self):
        self.named_area_board()
        github, before = self.github, self.rows()
        card = {"projectId": "PVT_acme1", "itemId": "PVTI_6", "fieldId": "F_Part"}
        for option, seen, name, sent in (
                ("o_Docs", None, "Docs", ("BoardMove", card | {"value": {"singleSelectOptionId": "o_Docs"}})),
                ("o_Art", "o_Docs", "Art", ("BoardMove", card | {"value": {"singleSelectOptionId": "o_Art"}})),
                (None, "o_Art", None, ("BoardClear", card))):
            with self.subTest(option=option):
                github.calls.clear()
                row = self.set_area(6, option, seen)
                self.assertEqual(self.writes(), [sent])
                self.assertEqual(github.ops()[-1], "BoardItem")  # the card read again after the write
                self.assertEqual((github.chosen(6, "Part"), (row["selects"].get("Part") or {}).get("name")), (name, name))
                shown = self.rows()
                self.assertEqual((shown[6]["area"], shown[6]["area_id"]), (name, option))
                kept = {"area": None, "area_id": None, "selects": before[6]["selects"]}
                self.assertEqual((shown[6] | kept, shown[5]), (before[6], before[5]))

    def test_a_move_and_an_area_written_one_after_the_other_are_both_kept(self):
        for broken in (False, True):  # the card read again after each write, or not
            for area_first in (False, True):
                with self.subTest(broken=broken, area_first=area_first):
                    self.named_area_board()
                    board.sync("acme/1", full=True)
                    real = board.refreshed

                    def refreshed(*given, broken=broken, real=real):
                        """The read after a write fails, and the one before it does not."""
                        self.github.fail.update({"BoardItem"} if broken else ())
                        try:
                            return real(*given)
                        finally:
                            self.github.fail.clear()

                    steps = [lambda: board.move(self.cfg, "PVTI_5", "s_ready"), lambda: self.set_area(5, "o_Docs", "o_Engine")]
                    with patch("deck.board.refreshed", refreshed):
                        for step in reversed(steps) if area_first else steps:
                            step()
                    self.assertEqual((self.github.status(5), self.github.chosen(5, "Part")), ("Ready", "Docs"))
                    row = self.rows()[5]
                    self.assertEqual((row["status"], row["status_id"], row["area"], row["area_id"]), ("Ready", "s_ready", "Docs", "o_Docs"))

    def test_an_area_write_is_refused_in_words_and_sends_nothing(self):
        self.named_area_board()
        part = self.cfg["board_area"]
        for name, areas, given, words in (
                ("no field named", {}, (5, "o_Docs", "o_Engine"), r'^Board acme/1 has no area field: \[board_area\."acme/1"\] in config.toml names none$'),
                ("no such field", {"acme/1": {"field": "Topic"}}, (5, "o_Docs", "o_Engine"), '"Topic".* has no single-select field of that name'),
                ("another field's option", part, (5, "o_Desktop", "o_Engine"), "^That is not one of the board's Part options$"),
                ("a Status", part, (5, "s_ready", "o_Engine"), "^That is not one of the board's Part options$"),
                ("an item never read", part, (99, "o_Docs", None), "on no board the deck has read"),
                ("another area since", part, (5, "o_Docs", "o_Art"), "^The card's Part is now Engine, not what it was when you chose; nothing was changed$"),
                ("an area since", part, (5, "o_Docs", None), "is now Engine"),
                ("none since", part, (6, "o_Docs", "o_Art"), "is now empty"),
                ("a clear of another area", part, (5, None, "o_Art"), "is now Engine")):
            with self.subTest(name):
                self.cfg["board_area"] = areas
                with self.assertRaisesRegex(tools.Hold, words):
                    self.set_area(*given)
        self.cfg["board_area"] = part
        for key in ("other/1", "acme/2"):  # an owner the deck does not read, and a board that does not have the card
            self.cfg["board_area"] = {key: {"field": "Part"}}
            with self.subTest(key), self.assertRaises(tools.Hold):
                self.set_area(5, "o_Docs", "o_Engine", key)
        self.assertEqual((self.writes(), self.github.chosen(5, "Part")), ([], "Engine"))

    def new_issue(self, **more):
        return board.create(self.cfg, **({"key": "acme/1", "repo": "acme/widgets", "title": "Find out", "kind": "research",
                                          "status": "s_ready"} | more))

    def area_fails(self, failure):
        """GitHub's double, with each write of the area field failing and every other one as it is."""
        real = FakeGitHub.BoardMove

        def move(github, variables):
            if variables["input"]["fieldId"] == "F_Part":
                raise failure
            return real(github, variables)
        return patch.object(FakeGitHub, "BoardMove", move)

    def test_a_new_issue_gets_the_area_chosen_for_it_once_it_is_on_the_board(self):
        self.named_area_board()
        for option, name in (("o_Docs", "Docs"), (None, None)):
            with self.subTest(option=option):
                self.github.calls.clear()
                made = self.new_issue(area=option)
                number = made["issue"]["number"]
                self.assertEqual((made["problems"], self.github.status(number), self.github.chosen(number, "Part")), ([], "Ready", name))
                shown = self.rows()[number]
                self.assertEqual((shown["area"], shown["area_id"]), (name, option))
                written = [sent["fieldId"] for operation, sent in self.writes() if operation == "BoardMove"]
                self.assertEqual(written, ["PVTSSF_status", *(["F_Part"] if option else [])])
                self.assertEqual("BoardSchema" in self.github.ops(), bool(option))  # the fields are asked for only to write an area

    def test_a_new_issue_with_an_area_the_board_lacks_is_refused_before_it_is_made(self):
        self.named_area_board()
        part = self.cfg["board_area"]
        for name, areas, option, words in (
                ("another field's option", part, "o_Desktop", "^That is not one of the board's Part options$"),
                ("a Status", part, "s_ready", "^That is not one of the board's Part options$"),
                ("no field named", {}, "o_Docs", "^Board acme/1 has no area field"),
                ("no such field", {"acme/1": {"field": "Topic"}}, "o_Docs", '"Topic".* has no single-select field of that name'),
                ("the Status field", {"acme/1": {"field": "Status"}}, "s_ready", "holds the board's Status")):
            with self.subTest(name):
                self.cfg["board_area"] = areas
                with self.assertRaisesRegex(tools.Hold, words):
                    self.new_issue(area=option)
        self.cfg["board_area"] = part
        self.github.selects["Part"] = ["Engine", "Art"]  # its option deleted on GitHub since the board was read
        with self.assertRaisesRegex(tools.Hold, "^That is not one of the board's Part options$"):
            self.new_issue(area="o_Docs")
        self.assertEqual((self.writes(), list(self.rows())), ([], [5, 6]))

    def test_a_new_issue_stays_and_says_so_when_its_area_could_not_be_set(self):
        self.named_area_board()
        with self.area_fails(tools.Hold("GitHub did not answer")):
            made = self.new_issue(area="o_Docs")
        self.assertEqual(made["problems"], ["Its area was not set: GitHub refused POST /graphql: GitHub did not answer"])
        self.assertEqual((made["row"]["number"], made["row"]["status"], self.rows()[7]["area"]), (7, "Ready", None))
        # Its Status failing leaves the area to be set, and a deck that stops on the way names the area it did not reach.
        for failure, problems, area in ((tools.Hold("no"), ["Its Status was not set: no"], "Docs"),
                                        (tools.Stopping("stop"), ["The deck stopped before its card was placed; refresh the board", "Its area was not set"], None)):
            with self.subTest(failure=failure):
                real = board.write_field

                def write(target, name, *given, failure=failure, real=real):
                    if name == "status":
                        raise failure
                    real(target, name, *given)
                with patch("deck.board.write_field", write):
                    made = self.new_issue(area="o_Docs")
                self.assertEqual((made["problems"], self.github.chosen(made["issue"]["number"], "Part")), (problems, area))
        with self.area_fails(tools.Stopping("stop")):
            self.assertEqual(self.new_issue(area="o_Docs")["problems"][-1], "Its area was not set")
        # An issue GitHub does not show on the board yet has no card to set it on.
        with patch("deck.board.card_of", lambda *_: None):
            made = self.new_issue(area="o_Docs")
        self.assertEqual((made["row"], made["problems"]), (None, ["The issue is not on the board yet; refresh the board", "Its area was not set"]))

    def test_an_area_changed_or_a_card_gone_on_github_since_the_board_was_read_is_refused_and_shown(self):
        self.named_area_board()
        self.github.choose(self.github.items["PVTI_5"], "F_Part", "o_Art")
        with self.assertRaisesRegex(tools.Hold, "is now Art"):
            self.set_area(5, "o_Docs", "o_Engine")
        self.assertEqual(self.rows()[5]["area"], "Art")  # what the card has now, for another try
        self.github.items["PVTI_5"]["isArchived"] = True
        with self.assertRaisesRegex(board.Gone, "no longer on the board"):
            self.set_area(5, "o_Docs", "o_Art")
        self.assertEqual((self.writes(), list(self.rows())), ([], [6]))

    def test_an_area_field_renamed_or_removed_since_the_board_was_read_is_refused(self):
        for selects in ({"Track": ["Docs", "Engine", "Art"], "Platform": ["Desktop"]}, {"Platform": ["Desktop"]}):
            with self.subTest(selects=selects):
                self.named_area_board()
                board.sync("acme/1", full=True)
                self.github.selects = selects
                with self.assertRaisesRegex(tools.Hold, '"Part".* has no single-select field of that name'):
                    self.set_area(6, "o_Docs", None)  # a card with no area, which says nothing of the field's name
                self.assertEqual(self.writes(), [])
                self.assertIn('names the field "Part"', self.areas()[2])  # the board has been read again
        # While the board cannot be read again, nothing is written by its old fields.
        self.named_area_board()
        board.sync("acme/1", full=True)
        self.github.selects = {"Track": ["Docs"]}
        self.github.fail.add("BoardItems")
        with self.assertRaisesRegex(tools.Hold, "^Board acme/1 could not be read again after its Part field changed: "):
            self.set_area(6, "o_Docs", None)
        self.assertEqual(self.writes(), [])

    def test_an_area_option_added_or_a_setting_changed_since_the_board_was_read_can_be_used_at_once(self):
        self.named_area_board()
        self.github.selects["Part"] = ["Docs", "Engine", "Art", "Sound"]
        self.assertEqual(self.set_area(6, "o_Sound", None)["selects"]["Part"]["name"], "Sound")
        # Another field's change reads no items: the area field is as it was.
        self.github.selects["Platform"] = ["Desktop", "Phone"]
        self.github.calls.clear()
        self.set_area(6, "o_Docs", "o_Sound")
        self.assertEqual(self.github.ops(), ["BoardSchema", "BoardItem", "BoardMove", "BoardItem"])
        self.cfg["board_area"] = {"acme/1": {"field": "Platform"}}
        self.set_area(6, "o_Phone", None)
        self.assertEqual((self.github.chosen(6, "Platform"), self.github.chosen(6, "Part")), ("Phone", "Docs"))

    def test_an_area_field_that_also_holds_the_size_keeps_the_card_whole_when_it_cannot_be_read_again(self):
        self.named_area_board()
        self.cfg["board_area"] = {"acme/1": {"field": "Size"}}
        before = board.CACHE["acme/1"]["items"]["PVTI_5"]
        row = board.as_picked("acme/1", before, "Size", {"id": "z_l", "name": "L"})
        self.assertEqual((row["size"], row["selects"]["Size"], set(row)), ("L", {"id": "z_l", "name": "L"}, set(before)))
        self.assertEqual(self.set_area(5, "z_l", None)["size"], "L")

    def test_the_status_field_named_as_the_area_field_is_not_written(self):
        self.named_area_board()
        self.cfg["board_area"] = {"acme/1": {"field": "Status"}}
        for option in ("s_ready", None):
            with self.subTest(option=option), self.assertRaisesRegex(tools.Hold, "holds the board's Status"):
                self.set_area(5, option, "s_backlog")
        self.assertEqual((self.writes(), self.github.status(5), self.rows()[5]["status"]), ([], "Backlog", "Backlog"))

    def test_of_two_overlapping_area_writes_that_saw_the_same_area_one_is_refused(self):
        self.named_area_board()
        both, answers = threading.Barrier(2), []
        real = board.write_field

        def write_field(*given):
            """Holds a write until the other request is at its own, which it reaches only if it was let past the check."""
            with contextlib.suppress(threading.BrokenBarrierError):
                both.wait(1)
            real(*given)

        def request(option):
            try:
                self.set_area(5, option, "o_Engine")
                answers.append("written")
            except tools.Hold as refused:
                answers.append(str(refused))

        with patch("deck.board.write_field", write_field):
            threads = [threading.Thread(target=request, args=(option,)) for option in ("o_Docs", "o_Art")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        self.assertEqual(len(self.writes()), 1, answers)
        self.assertEqual(sorted(answer == "written" for answer in answers), [False, True], answers)

    def test_a_move_made_while_an_area_is_written_stays_when_the_card_cannot_be_read_again(self):
        self.named_area_board()
        board.sync("acme/1", full=True)
        real = board.write_field

        def write_field(target, name, field, chosen):
            real(target, name, field, chosen)
            if name == "area":  # after the area request read the card, and before its read of it again
                board.move(self.cfg, "PVTI_5", "s_ready")
                self.github.fail.add("BoardItem")

        with patch("deck.board.write_field", write_field):
            answered = self.set_area(5, "o_Docs", "o_Engine")
        shown = self.rows()[5]
        for row in (answered, shown):
            self.assertEqual((row["status"], row["status_id"], row["selects"]["Part"]["name"], row["selects"]["Status"]["name"]),
                             ("Ready", "s_ready", "Docs", "Ready"))
        self.assertEqual(shown["area"], "Docs")

    def test_two_boards_of_one_deck_name_different_area_fields(self):
        self.area_board()
        self.github.pick(5, "Platform", "Desktop")
        self.rows()
        first = board.CACHE["acme/1"]
        board.CACHE["acme/2"] = first | {"project": first["project"] | {"key": "acme/2", "number": 2}}
        self.cfg["board_area"] = {"acme/1": {"field": "Part"}, "acme/2": {"field": "Platform"}}
        self.assertEqual([self.areas(key)[:2] for key in ("acme/1", "acme/2")],
                         [("Part", {5: ("Engine", "o_Engine"), 6: (None, None)}),
                          ("Platform", {5: ("Desktop", "o_Desktop"), 6: (None, None)})])

    def test_the_settings_tab_is_given_each_boards_single_select_fields_as_the_deck_last_read_them(self):
        self.area_board()
        self.rows()
        def fields():
            return [(found["key"], found["selects"]) for found in config.get()["boards"]]
        self.assertEqual(fields(), [("acme/1", ["Status", "Size", "Part", "Platform"])])
        saved = board.disk("acme/1")
        entry = json.loads(saved.read_text(encoding="utf-8"))
        del entry["fields"]["selects"]  # a copy an earlier version saved: its Status options are known, its fields are not
        saved.write_text(json.dumps(entry), encoding="utf-8")
        self.assertEqual(fields(), [("acme/1", None)])
        self.assertIn("Ready", config.cached_boards()[0]["statuses"])
        for damaged in ([{"id": "F_Part"}], [{"name": 7}], "Part", None):
            entry["fields"]["selects"] = damaged
            saved.write_text(json.dumps(entry), encoding="utf-8")
            self.assertEqual(fields(), [("acme/1", None)], damaged)
            self.assertIn("Ready", config.cached_boards()[0]["statuses"], damaged)

    def test_a_reload_applies_an_area_field_with_no_read_of_github(self):
        self.area_board()
        self.addCleanup(board.configure, config.DEFAULTS)
        self.write_config('[projects.widgets]\npath = "~/widgets"\n')
        self.areas()
        for text, area in (('[board_area."Acme/1"]\nfield = "Part"\n', "Part"), ("", None)):
            self.write_config('[projects.widgets]\npath = "~/widgets"\n' + text)
            self.github.calls.clear()
            heard = events.revisions()
            with patch("deck.config.remote_repo", return_value="acme/widgets"):
                answer = web.reload(self.cfg)
            self.assertIn({"scope": "board_area", "key": "*"}, answer["applied"])
            self.assertEqual(events.REVS["board:acme/1"], heard["board:acme/1"] + 1)  # an open tab reads its board again
            self.assertEqual(self.areas()[0], area)
            board.sync("acme/1")
            self.assertEqual(self.github.ops(), ["BoardStamp"])  # the check every sync makes, and no more

    def test_a_row_keeps_every_field_value_however_many_pages_they_take(self):
        self.widgets()
        github = self.github
        for number, count in ((5, 26), (6, 230)):
            github.issue(number, "Many fields", "kind:implementation")
            for index in range(count):
                github.pick(number, f"Field {index}", "Docs")
        rows = self.rows()
        self.assertEqual([len(rows[number]["selects"]) for number in (5, 6)], [27, 231])  # the Status too
        self.assertEqual(rows[6]["selects"]["Field 229"], {"id": "o_Docs", "name": "Docs"})
        # Only what one page cannot hold takes further calls, and a card read again on its own keeps them all too.
        self.assertEqual([sent for name, sent in github.calls if name == "BoardItemValues"],
                         [{"id": "PVTI_6", "after": "100"}, {"id": "PVTI_6", "after": "200"}])
        self.assertEqual(len(board.refresh("acme/1", "PVTI_6")["selects"]), 231)

    def test_an_item_gone_while_its_field_values_are_read_is_a_hold(self):
        self.widgets()
        self.github.issue(5, "Many fields", "kind:implementation")
        for index in range(120):
            self.github.pick(5, f"Field {index}", "Docs")
        with patch.object(FakeGitHub, "BoardItemValues", lambda github, variables: {"node": None}), \
                self.assertRaisesRegex(tools.Hold, "no longer shows"):
            self.rows()

    def test_a_copy_saved_without_the_single_select_fields_is_read_whole_once(self):
        self.widgets()
        github = self.github
        github.selects = {"Area": ["Docs"]}
        github.issue(5, "Five", "kind:implementation")
        github.pick(5, "Area", "Docs")
        self.rows()
        whole = json.loads(board.disk("acme/1").read_text(encoding="utf-8"))
        bare_rows = [{key: kept for key, kept in row.items() if key != "selects"} for row in whole["items"]]
        bare_fields = {key: kept for key, kept in whole["fields"].items() if key != "selects"}
        for name, old in (("both", {"items": bare_rows, "fields": bare_fields}), ("rows", {"items": bare_rows}),
                          ("an empty board", {"items": [], "fields": bare_fields})):
            with self.subTest(without=name):
                board.disk("acme/1").write_text(json.dumps(whole | old), encoding="utf-8")
                reads = []
                for _ in range(2):  # a restart each: the first reads the board whole, the next by its stamp
                    board.CACHE.clear()
                    github.calls.clear()
                    board.sync("acme/1")
                    reads.append(github.ops())
                self.assertEqual(reads, [["BoardSchema", "BoardStamp", "BoardItems"], ["BoardStamp"]])
                self.assertEqual(self.rows()[5]["selects"]["Area"], {"id": "o_Docs", "name": "Docs"})
                self.assertIn("Area", [field["name"] for field in board.CACHE["acme/1"]["fields"]["selects"]])

    def test_a_field_or_option_renamed_between_full_reads_reads_the_schema_and_rows_together(self):
        self.widgets()
        github = self.github
        github.selects = {"Area": ["Docs"]}
        for number in (5, 6):
            github.issue(number, "Card", "kind:implementation")
            github.pick(number, "Area", "Docs")
        self.rows()
        for minute, (field, option) in enumerate((("Track", "Docs"), ("Track", "Guides")), 1):
            with self.subTest(field=field, option=option):
                github.selects = {field: [option]}
                for number in (5, 6):
                    values = github.items[f"PVTI_{number}"]["fieldValues"]["nodes"]
                    values[:] = [value for value in values if (value.get("field") or {}).get("name") in (None, "Status")]
                    github.pick(number, field, option)
                github.updated = f"2099-01-01T00:0{minute}:00Z"
                github.items["PVTI_5"]["content"]["updatedAt"] = github.updated  # only this card is in the delta
                entry = board.sync("acme/1")
                self.assertEqual(entry["fields"]["selects"][-1]["name"], field)
                self.assertEqual(entry["fields"]["selects"][-1]["options"], [{"id": f"o_{option}", "name": option}])
                for row in entry["items"].values():
                    self.assertEqual(row["selects"][field], {"id": f"o_{option}", "name": option})

    def test_a_renamed_field_on_a_card_read_again_during_a_delta_reads_the_board_whole(self):
        self.widgets()
        github = self.github
        github.selects = {"Area": ["Docs"]}
        for number in (5, 6):
            github.issue(number, "Card", "kind:implementation")
        github.pick(5, "Area", "Docs")
        self.rows()
        github.selects = {"Track": ["Docs"]}
        values = github.items["PVTI_5"]["fieldValues"]["nodes"]
        values[:] = [value for value in values if (value.get("field") or {}).get("name") != "Area"]
        github.pick(5, "Track", "Docs")
        github.updated = "2099-01-01T00:01:00Z"
        github.items["PVTI_6"]["content"]["updatedAt"] = github.updated  # the delta has this card only, with no such field
        real_pages = board.pages

        def read_a_card_during_the_delta(key, project_id, since=None):
            found = real_pages(key, project_id, since)
            if since:
                board.refresh(key, "PVTI_5")
            return found

        with patch("deck.board.pages", read_a_card_during_the_delta):
            entry = board.sync("acme/1")
        self.assertEqual(entry["fields"]["selects"][-1]["name"], "Track")
        self.assertEqual(entry["items"]["PVTI_5"]["selects"]["Track"], {"id": "o_Docs", "name": "Docs"})
        self.assertEqual(json.loads(board.disk("acme/1").read_text(encoding="utf-8"))["fields"], entry["fields"])

    def test_a_board_forgotten_and_listed_again_during_a_delta_is_read_whole(self):
        self.widgets()
        github = self.github
        github.issue(5, "Five", "kind:implementation")
        self.rows()
        github.updated = "2099-01-01T00:01:00Z"
        github.items["PVTI_5"]["content"]["updatedAt"] = github.updated
        real_pages = board.pages

        def forget_and_list_again_during_the_delta(key, project_id, since=None):
            found = real_pages(key, project_id, since)
            if since:
                board.forget([key])
                board.forget_gone({key}, board.moment())  # listed again, after the drop
            return found

        github.calls.clear()
        with patch("deck.board.pages", forget_and_list_again_during_the_delta):
            entry = board.sync("acme/1")
        self.assertEqual(github.ops(), ["BoardStamp", "BoardItems", "BoardSchema", "BoardStamp", "BoardItems"])
        self.assertEqual((entry["error"], list(entry["items"])), ("", ["PVTI_5"]))
        saved = json.loads(board.disk("acme/1").read_text(encoding="utf-8"))
        self.assertEqual((saved["project"], saved["fields"]), (entry["project"], entry["fields"]))

    def test_a_card_moved_while_an_old_copy_is_read_again_keeps_the_full_read_due(self):
        self.widgets()
        github = self.github
        github.selects = {"Area": ["Docs"]}
        github.issue(5, "Five", "kind:implementation")
        github.pick(5, "Area", "Docs")
        self.rows()
        whole = json.loads(board.disk("acme/1").read_text(encoding="utf-8"))
        old = whole | {"items": [{key: kept for key, kept in row.items() if key != "selects"} for row in whole["items"]],
                       "fields": {key: kept for key, kept in whole["fields"].items() if key != "selects"}}
        real_pages, real_write = board.pages, board.write_field

        def move_during_the_read(*args):
            board.move(self.cfg, "PVTI_5", "s_ready")
            return real_pages(*args)

        def read_during_the_move(*args):
            real_write(*args)
            board.sync("acme/1")

        def overlap_the_read():
            with patch("deck.board.pages", move_during_the_read):
                board.sync("acme/1")

        def overlap_the_move():
            with patch("deck.board.write_field", read_during_the_move):
                board.move(self.cfg, "PVTI_5", "s_ready")

        for name, overlap in (("the move within the read", overlap_the_read), ("the read within the move", overlap_the_move)):
            with self.subTest(name):
                board.disk("acme/1").write_text(json.dumps(old), encoding="utf-8")
                board.CACHE.clear()
                board.CACHE["acme/1"] = board.load_disk("acme/1")
                github.fail.add("BoardItem")
                overlap()
                github.fail.clear()
                self.assertEqual(board.sync("acme/1")["items"]["PVTI_5"]["selects"]["Area"], {"id": "o_Docs", "name": "Docs"})

    def test_a_status_written_shows_among_the_chosen_options_when_the_card_cannot_be_read_again(self):
        self.widgets()
        self.github.selects = {"Area": ["Docs"]}
        self.github.issue(5, "Five", "kind:implementation")
        self.github.pick(5, "Area", "Docs")
        before = self.rows()[5]
        self.github.fail.add("BoardItem")
        area = {"Area": {"id": "o_Docs", "name": "Docs"}}
        row, _ = board.move(self.cfg, "PVTI_5", "s_ready")
        self.assertEqual((row["status"], row["selects"]), ("Ready", area | {"Status": {"id": "s_ready", "name": "Ready"}}))
        row, _ = board.move(self.cfg, "PVTI_5", None)
        self.assertEqual((row["status"], row["selects"]), (None, area))
        self.assertEqual(before["selects"]["Status"]["name"], "Backlog")  # a row already answered is left as it was
        # Priority is the organization's issue field here, not one of the board's own.
        written = board.as_written("acme/1", row, "priority", {"id": "IFSSO_low", "name": "Low"})
        self.assertEqual((written["priority"], written["selects"]), ("Low", area))

    def test_a_public_projects_card_belongs_to_the_repositorys_own_project_and_finds_its_task(self):
        self.public()
        self.github.issue(5, "Build the ledger", "kind:implementation")
        self.assertEqual(self.rows()[5]["project"], "widgets")  # the repository's own project, for the card
        task = self.run_card(5, "dev")
        self.assertEqual((task["project"], task["issue"]), ("demo", 5))
        self.assertEqual(self.rows()[5]["task"]["id"], task["id"])  # the card finds the task in the code project
        del self.cfg["projects"]["widgets"]
        self.assertEqual(board.repos(self.cfg), {"acme/widgets": "demo"})
        self.assertEqual(board.owners(self.cfg), ["acme"])

    def test_a_cards_task_says_whether_it_waits_on_a_usage_limit_or_for_its_reviewer(self):
        self.widgets()
        self.github.issue(5, "Build it", "kind:implementation")
        self.rows()
        task = self.run_card(5, "dev")

        def paused():
            return [self.rows()[5]["task"][key] for key in ("rate_limited", "review_hold")]

        self.assertEqual(paused(), [False, False])
        for state, key, expected in (("working", "rate_limited", [True, False]), ("reviewing", "review_hold", [False, True])):
            tasks.save(tasks.get(task["id"]) | {"state": state, "rate_limited": None, key: "usage limit"})
            self.assertEqual(paused(), expected)

    def test_status_follows_queue_accept_and_merge_and_a_failure_never_blocks_the_task(self):
        self.widgets()
        self.cfg["board_status"] = {"merged": "Shipped", "acme/1": {"accepted": "Review"}}
        self.github.STATUS = [*FakeGitHub.STATUS[:3], ("s_review", "Review"), ("s_done", "Done")]
        self.github.issue(5, "Build it", "kind:implementation")
        self.github.issue(6, "Typed in by hand", "kind:implementation", status="Ready")
        self.rows()
        run = self.run_card(5, "dev")
        board.drain(self.cfg)
        task = tasks.get(run["id"])
        self.assertEqual((self.github.status(5), task.get("board_sync")), ("In progress", None))
        self.assertEqual([item["text"] for item in task["history"]], ["Board acme/1: Status set to In progress"])
        self.assertEqual(self.rows()[5]["status"], "In progress")
        # Merged names an option the board lacks: recorded, and the task goes on.
        task = self.to_merged(next(item for item in self.tick() if item["id"] == run["id"]))
        self.assertEqual(task["state"], "merged")
        self.assertEqual(task["board_sync"]["to"], "merged")
        board.drain(self.cfg)
        task = tasks.get(run["id"])
        self.assertEqual(task["history"][-1]["text"], "Board Status not set for merged: Board acme/1 has no Status option 'Shipped'")
        self.assertNotIn("board_sync", task)
        self.assertEqual(self.github.status(5), "In progress")  # accept's Review was replaced by merge before a drain

        # A task queued by hand for an issue finds its card through issue.projectItems, then keeps it. Its
        # items on boards of other owners, or on one of ours that does not list the repository, come after.
        self.github.other_boards = [
            {"id": "PVTI_theirs", "project": {"id": "PVT_other", "number": 4, "closed": False, "owner": {"login": "someone"},
                                             "repositories": {"nodes": [{"nameWithOwner": "acme/widgets"}]}}},
            {"id": "PVTI_side", "project": {"id": "PVT_acme9", "number": 9, "closed": False, "owner": {"login": "Acme"},
                                           "repositories": {"nodes": []}}}]
        del self.cfg["board_status"]["merged"]
        made = tasks.add(self.cfg, "widgets", "dev", "By hand", "Work issue 6", issue=6)
        self.tick()
        board.drain(self.cfg)
        task = tasks.get(made["id"])
        self.assertEqual((task["board"], self.github.status(6)),
                         ({"key": "acme/1", "project_id": "PVT_acme1", "item_id": "PVTI_6"}, "In progress"))
        self.assertIn("IssueItems", self.github.ops())
        self.assertNotIn("PVT_other", json.dumps(self.github.calls))
        # Only a board of another owner: no Status is written, and nothing is recorded.
        self.github.other_boards = self.github.other_boards[:1]
        alone = tasks.add(self.cfg, "widgets", "dev", "Theirs", "Work issue 99", issue=99)
        self.github.issue(99, "On their board only", "kind:implementation")
        with patch.object(FakeGitHub, "IssueItems", lambda github, variables: {"repository": {"issue": {
                "id": "I_99", "projectItems": {"nodes": github.other_boards}}}}):
            board.drain(self.cfg)
        self.assertEqual((tasks.get(alone["id"]).get("board"), tasks.get(alone["id"]).get("history")), (None, None))
        self.assertNotIn("PVTI_theirs", json.dumps(self.github.calls))
        # A stored target outside the configured owners is refused before any write.
        stray = tasks.get(alone["id"]) | {"board": {"key": "someone/4", "project_id": "PVT_other", "item_id": "PVTI_theirs"},
                                          "board_sync": {"to": "queued", "at": 2}}
        tasks.save(stray)
        board.drain(self.cfg)
        self.assertEqual(tasks.get(alone["id"])["history"][-1]["text"],
                         "Board Status not set for queued: someone owns no repository of a deck project")
        self.edit(task, "done\n")
        for _state in ("testing", "reviewing", "ready"):
            task = next(item for item in self.tick("done") if item["id"] == made["id"])
        tasks.accept(self.cfg, task)
        board.drain(self.cfg)
        self.assertEqual(self.github.status(6), "Review")  # [board_status."acme/1"]
        # GitHub refusing the write is recorded in the history; the task is not held.
        self.github.fail.add("BoardMove")
        tasks.merge(self.cfg, tasks.get(made["id"]))
        board.drain(self.cfg)
        task = tasks.get(made["id"])
        self.assertEqual((task["state"], self.github.status(6)), ("merged", "Review"))
        self.assertIn("Board Status not set for merged: GitHub refused POST /graphql: BoardMove refused", task["history"][-1]["text"])
        # A task with no issue, or in a project without a GitHub repository, has no card to move.
        self.assertNotIn("board_sync", tasks.add(self.cfg, "widgets", "dev", "No issue", "Do it"))
        self.assertNotIn("board_sync", tasks.add(self.cfg, "demo", "dev", "Local", "Do it", issue=3))
        # A sync superseded while it ran leaves the newer request alone.
        newer = tasks.add(self.cfg, "widgets", "dev", "Superseded", "Work issue 5", issue=5)
        real_set = board.set_status

        def set_status(cfg, task, transition):
            moved = tasks.get(task["id"]) | {"board_sync": {"to": "accepted", "at": 1}}
            tasks.save(moved)
            return real_set(cfg, task, transition)
        with patch("deck.board.set_status", set_status):
            board.drain(self.cfg)
        self.assertEqual(tasks.get(newer["id"])["board_sync"], {"to": "accepted", "at": 1})

    def test_board_fields_and_timings_are_read_from_config(self):
        self.addCleanup(board.configure, config.DEFAULTS)
        board.configure(config.DEFAULTS | {"board_fields": {"status": "Stage", "priority": "Urgency", "size": "Effort"},
                                           "board_watch_seconds": 300, "board_check_seconds": 15, "board_full_minutes": 5,
                                           "board_list_minutes": 2})
        self.assertEqual((board.WATCH, board.STAMP_EVERY, board.FULL_EVERY, board.BOARDS_AGE), (300, 15, 300, 120))
        fields = board.schema_of({"fields": {"nodes": [
            {"__typename": "ProjectV2SingleSelectField", "id": "f1", "name": "Status", "options": [{"id": "a", "name": "A"}]},
            {"__typename": "ProjectV2SingleSelectField", "id": "f2", "name": "Stage", "options": [{"id": "b", "name": "B"}]},
            {"__typename": "ProjectV2SingleSelectField", "id": "f3", "name": "Effort", "options": []},
            {"__typename": "ProjectV2SingleSelectField", "id": "f4", "name": "Urgency", "isIssueField": True,
             "issueField": {"id": "i1", "name": "Urgency", "options": [{"id": "u", "name": "U"}]}}]}})
        self.assertEqual((fields["status"]["id"], fields["size"]["id"], fields["priority"]["id"]), ("f2", "f3", "i1"))
        node = self.github.issue(5, "Five", "kind:implementation", priority=None)
        node["fieldValues"]["nodes"].append({"__typename": "ProjectV2ItemFieldSingleSelectValue", "name": "B", "optionId": "b",
                                             "field": {"id": "f2", "name": "Stage"}})
        self.assertEqual(board.row_of(node)["status"], "B")
        before = board.WATCH
        board.watch("acme/1")
        self.assertGreater(board.WATCHED["acme/1"], time.time() + before - 5)

    def test_board_writes_wait_for_fields_read_with_the_names_config_has_now(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation")
        self.rows()
        self.assertEqual(board.CACHE["acme/1"].get("names"), config.DEFAULTS["board_fields"])
        self.addCleanup(board.configure, config.DEFAULTS)
        board.configure(config.DEFAULTS | {"board_fields": {"status": "Stage", "priority": "Priority", "size": "Size"}})
        old = board.CACHE["acme/1"]["fields"]["status"]["id"]
        self.assertIsNone(board.schema_for("acme/1")["status"])  # the Status sync reads the schema again
        self.github.calls.clear()
        with self.assertRaises(tools.Hold):  # this board has no field named Stage
            board.move(self.cfg, "PVTI_5", "s_ready")
        self.assertIn("BoardSchema", self.github.ops())  # read whole first
        self.assertNotIn("BoardMove", self.github.ops())  # and nothing written through the old field id
        entry = board.CACHE["acme/1"]
        self.assertEqual((entry["names"]["status"], entry["fields"]["status"]), ("Stage", None))  # re-read under the new names
        self.assertEqual(old, "PVTSSF_status")

    def test_every_board_call_goes_through_the_deck_github_client_and_none_runs_gh(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation")
        self.fake.api.clear()
        board.boards(self.cfg)
        board.view(self.cfg, "acme/1")
        board.CACHE["acme/1"]["checked"] = 0
        board.sync("acme/1")
        board.move(self.cfg, "PVTI_5", "s_ready")
        board.move(self.cfg, "PVTI_5", None)
        board.set_priority(self.cfg, "PVTI_5", "IFSSO_low")
        board.create(self.cfg, key="acme/1", repo="acme/widgets", title="New", body="", kind="research",
                     priority=None, parent=None, status=None)
        board.viewer()
        task = tasks.add(self.cfg, "widgets", "dev", "Five", "Work issue 5", issue=5)
        board.set_status(self.cfg, task, "queued")
        self.assertEqual(self.fake.gh, [])
        self.assertEqual(set(self.over_http()), {"Boards", "BoardSchema", "BoardStamp", "BoardItems", "BoardItem", "BoardMove",
                                                 "BoardClear", "BoardPriority", "RepoLabel", "BoardCreate", "Viewer", "IssueItems"})
        self.assertEqual(self.over_http(), self.github.ops())  # the fake board answered nothing that came another way
        self.assertEqual(set(self.fake.tokens), {"fake-token"})

    def test_a_board_whose_app_lacks_issue_fields_reads_without_priority_and_names_the_permission_and_its_fix(self):
        """GitHub refuses an issue field's definition to an App with no Issue fields permission, and with it the
        whole schema query: the board is read again without it, Priority is off, and the board says why."""
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation")
        self.github.issue_fields = False
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((shown["stale"], shown["error"]), (False, ""))
        self.assertEqual(self.github.ops()[:2], ["BoardSchema", "BoardSchema"])
        self.assertEqual((shown["fields"]["status"]["id"], shown["fields"]["priority"]), ("PVTSSF_status", None))
        self.assertEqual(sorted(row["number"] for row in shown["items"]), [5])
        # The issue has a Priority, which the item query still answers; with Priority off its card shows none.
        self.assertEqual([(row["priority"], row["priority_id"]) for row in shown["items"]], [(None, None)])
        for said in ("Issue fields", "https://github.com/organizations/acme/settings/installations", "the App's settings"):
            self.assertIn(said, shown["notice"])
        self.assertNotIn("Resource not accessible", json.dumps(shown))
        self.github.calls.clear()
        with self.assertRaisesRegex(tools.Hold, "Issue fields permission"):
            board.set_priority(self.cfg, "PVTI_5", "IFSSO_low")
        self.assertNotIn("BoardPriority", self.github.ops())
        # A card read again on its own still shows no Priority while the board reads without it.
        entry = board.CACHE["acme/1"]
        card = board.decorate(self.cfg, board.refresh("acme/1", "PVTI_5"), entry)
        self.assertEqual((card["priority"], card["priority_id"]), (None, None))
        # Once the installation has it, the next full read shows Priority again, and it can be set.
        self.github.issue_fields = True
        board.sync("acme/1", full=True)
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((shown["fields"]["priority"]["id"], shown["notice"]), ("IFSS_prio", ""))
        board.set_priority(self.cfg, "PVTI_5", "IFSSO_low")
        self.assertEqual(self.rows()[5]["priority"], "Low")

    def test_a_board_past_the_page_limit_says_how_many_of_its_items_were_read(self):
        self.widgets()
        self.github.page = 1  # so the limit is as many items as pages
        for number in range(1, board.MAX_PAGES + 1):
            self.github.issue(number, f"Docs {number}", "kind:implementation")
        self.github.items["PVTI_3"]["isArchived"] = True  # read, though no card shows it
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((shown["notice"], shown["partial"]), ("", False))  # at the limit exactly
        self.github.issue(51, "Engine", "kind:implementation")
        board.sync("acme/1")
        shown = board.view(self.cfg, "acme/1")
        self.assertIn("first 50 of this board's 51 items", shown["notice"])
        self.assertTrue(shown["partial"])
        self.assertEqual((len(shown["items"]), shown["items"][0]["priority"]), (49, "High"))  # its Priority is not off
        self.assertIn("priority", shown["items"][0]["actions"])
        # After a restart the saved copy says it too, and so does the stamp check that follows.
        board.CACHE.clear()
        self.github.calls.clear()
        self.assertEqual((board.view(self.cfg, "acme/1")["notice"], self.github.ops()), (shown["notice"], []))
        board.sync("acme/1")
        self.assertEqual((board.view(self.cfg, "acme/1")["notice"], self.github.ops()), (shown["notice"], ["BoardStamp"]))
        del self.github.items["PVTI_51"]
        board.sync("acme/1")
        self.assertEqual(board.view(self.cfg, "acme/1")["notice"], "")  # read whole again

    def test_a_delta_keeps_the_notice_and_takes_no_item_past_the_limit(self):
        self.widgets()
        for number in (1, 2, 3):
            self.github.issue(number, f"Art {number}")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync("acme/1", full=True)
        notice = board.view(self.cfg, "acme/1")["notice"]
        self.assertIn("left out of Run ready unless GitHub's own Blocked by link says that one is closed", notice)
        self.github.page = 100
        for number in (2, 3):
            self.github.items[f"PVTI_{number}"]["content"] |= {"title": "Renamed", "updatedAt": "2099-01-01T00:00:00Z"}
        self.github.calls.clear()
        board.sync("acme/1")
        self.assertEqual(self.github.ops(), ["BoardStamp", "BoardItems"])
        self.assertEqual({number: row["title"] for number, row in self.rows().items()}, {1: "Art 1", 2: "Renamed"})
        self.assertIn("first 2 of this board's 3 items", notice)
        self.assertEqual(board.view(self.cfg, "acme/1")["notice"], notice)

    def test_a_delta_of_a_board_past_the_limit_brings_back_an_item_unarchived_within_it(self):
        self.widgets()
        for number in (1, 2, 3):
            self.github.issue(number, f"Art {number}")
        self.github.items["PVTI_1"]["isArchived"] = True
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync("acme/1", full=True)
        board.CACHE.clear()  # the saved copy keeps which items were read
        self.github.page = 100
        del self.github.items["PVTI_1"]["isArchived"]
        for number in (1, 3):
            self.github.items[f"PVTI_{number}"]["content"] |= {"title": "Renamed", "updatedAt": "2099-01-01T00:00:00Z"}
        board.view(self.cfg, "acme/1")
        self.github.calls.clear()
        board.sync("acme/1")
        self.assertEqual(self.github.ops(), ["BoardStamp", "BoardItems"])
        self.assertEqual({number: row["title"] for number, row in self.rows().items()}, {1: "Renamed", 2: "Art 2"})

    def test_a_delta_of_a_board_past_the_limit_brings_back_a_card_archived_and_dropped_since_the_full_read(self):
        self.widgets()
        for number in (1, 2, 3):
            self.github.issue(number, f"Art {number}")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync("acme/1", full=True)
        self.github.page = 100
        self.github.items["PVTI_1"]["isArchived"] = True
        with self.assertRaises(board.Gone):
            board.refresh("acme/1", "PVTI_1")
        self.assertEqual(set(self.rows()), {2})
        board.CACHE.clear()  # the saved copy keeps which items were read, the dropped one too
        del self.github.items["PVTI_1"]["isArchived"]
        self.github.items["PVTI_1"]["content"] |= {"title": "Back", "updatedAt": "2099-01-01T00:00:00Z"}
        board.view(self.cfg, "acme/1")
        self.github.calls.clear()
        board.sync("acme/1")
        self.assertEqual(self.github.ops(), ["BoardStamp", "BoardItems"])
        self.assertEqual({number: row["title"] for number, row in self.rows().items()}, {1: "Back", 2: "Art 2"})

    def test_a_saved_copy_that_does_not_say_what_was_read_is_read_whole_on_its_first_sync(self):
        self.widgets()
        for number in (1, 2, 3):
            self.github.issue(number, f"Art {number}")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync("acme/1", full=True)
            saved = config.HOME / "boards" / "acme-1.json"
            old = json.loads(saved.read_text(encoding="utf-8"))
            old.pop("seen", None)
            old["fields"].pop("cut")  # as saved when a Projects board was cut without a word
            saved.write_text(json.dumps(old), encoding="utf-8")
            board.CACHE.clear()
            self.assertFalse(board.view(self.cfg, "acme/1")["partial"])
            board.sync("acme/1")  # the stamp has not changed
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((shown["partial"], "first 2 of this board's 3 items" in shown["notice"]), (True, True))

    def test_a_board_read_without_its_priority_and_past_the_limit_says_both(self):
        self.widgets()
        for number in (1, 2, 3):
            self.github.issue(number, f"Art {number}")
        self.github.page, self.github.issue_fields = 2, False
        with patch("deck.board.MAX_PAGES", 1):
            notice = board.view(self.cfg, "acme/1")["notice"]
        self.assertIn("Issue fields permission", notice)
        self.assertIn("first 2 of this board's 3 items", notice)

    def test_an_item_the_app_may_not_read_is_a_card_as_before_and_offers_no_other_sign_in(self):
        """The sign-in for a personal account's boards is never used for an organization's, so it could show no more."""
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation")
        self.github.items["PVTI_6"] = {"id": "PVTI_6", "type": "REDACTED", "updatedAt": NOW, "isArchived": False,
                                       "project": {"id": "PVT_acme1"}, "fieldValues": {"nodes": []}, "content": {}}
        shown = board.view(self.cfg, "acme/1")
        self.assertEqual((sorted(row["item"] for row in shown["items"]), shown["hidden"]), (["PVTI_5", "PVTI_6"], None))
        self.assertEqual(board.refresh("acme/1", "PVTI_6")["type"], "REDACTED")
        # Nor does a saved copy that counts such items, as one made before only a personal account's board did.
        saved = config.HOME / "boards" / "acme-1.json"
        copy = json.loads(saved.read_text(encoding="utf-8"))
        copy.pop("own", None)
        saved.write_text(json.dumps(copy | {"blank": ["PVTI_6"]}), encoding="utf-8")
        board.CACHE.clear()
        self.assertIsNone(board.view(self.cfg, "acme/1")["hidden"])
        self.assertEqual(board.CACHE["acme/1"]["blank"], ["PVTI_6"])

    def test_a_board_with_no_issue_field_reads_as_before_with_or_without_issue_fields(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation", priority=None)
        self.github.issue_field = False
        for granted in (True, False):
            with self.subTest(granted=granted):
                board.CACHE.clear()
                (config.HOME / "boards" / "acme-1.json").unlink(missing_ok=True)
                self.github.issue_fields, self.github.calls[:] = granted, []
                shown = board.view(self.cfg, "acme/1")
                self.assertEqual((shown["stale"], shown["error"], shown["notice"], shown["fields"]["priority"]), (False, "", "", None))
                self.assertEqual(self.github.ops().count("BoardSchema"), 1)

    def test_a_board_call_github_refuses_is_a_hold_saying_what_github_said(self):
        self.widgets()
        self.github.issue(5, "Five", "kind:implementation")
        board.view(self.cfg, "acme/1")
        del self.github.items["PVTI_5"]
        with self.assertRaisesRegex(tools.Hold, "^GitHub refused POST /graphql: Could not resolve to a node with the global "
                                                 "id of 'PVTI_5'$"):
            board.move(self.cfg, "PVTI_5", "s_ready")
        self.assertEqual(self.fake.gh, [])

if __name__ == "__main__":
    unittest.main()
