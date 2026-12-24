"""Where work on an issue may run when the issues live apart from the code: what the board shows, the private checkout
a Run may choose, and what the deck checks again before it queues, starts, pushes or merges."""

import threading
import unittest
from unittest.mock import patch

from test_web import ApiTest

from deck import board, github, keep, tasks, tools

CODE, PRIVATE = "acme/code", "acme/widgets"


class DestinationTest(ApiTest):
    def setUp(self):
        super().setUp()
        self.public()  # demo is the public code; widgets the private checkout its issues live in
        self.fake.login = "me"
        self.github.issue(5, "Sort the plan files", "kind:implementation")
        self.code, self.private = (self.place(name, repo) for name, repo in (("demo", CODE), ("widgets", PRIVATE)))

    def api(self):
        call = super().api()
        board.view(self.cfg, "acme/1")  # a card runs only from a board the deck has read
        return call

    def place(self, name, repo):
        return {"project": name, "path": str(self.repo), "repo": repo}

    def run_card(self, call, **sent):
        return call("/api/board/run", "POST", {"item": "PVTI_5", "kind": "dev"} | sent)

    def refused(self, call, words, **sent):
        code, answer = self.run_card(call, **sent)
        self.assertEqual(code, 409, answer)
        self.assertIn(words, answer["error"])
        self.assertEqual((self.edits(), tasks.load_all(), tasks.STARTING), ([], [], set()))

    def test_the_board_lists_where_each_kind_may_run_with_the_default_first(self):
        shown = self.api()("/api/board?owner=acme&number=1")[1]["destinations"]
        self.assertEqual(shown, {PRIVATE: {"research": [self.private], "dev": [self.code, self.private], "decision": [self.private]}})
        projects = self.cfg["projects"]
        demo, widgets = projects["demo"], projects["widgets"]
        second = self.place("second", PRIVATE)
        elsewhere = widgets | {"push_repo": "acme/mirror"}
        for case, configured, wanted in (
                ("planning only", {"widgets": widgets}, [self.private]),
                ("no private checkout", {"demo": demo}, [self.code]),
                ("two private checkouts", {"widgets": widgets, "demo": demo, "second": widgets}, [self.code, self.private, second]),
                ("a private checkout that pushes elsewhere", {"demo": demo, "widgets": elsewhere}, [self.code]),
                ("a push address the deck cannot name", {"demo": demo, "widgets": widgets | {"push_repo": ""}}, [self.code]),
                ("no project", {}, [])):
            with self.subTest(case):
                self.assertEqual(tasks.destinations({"projects": configured}, "Acme/Widgets", "dev"), wanted)
        single = {"projects": {"one": demo | {"issues_repo": ""}}}
        self.assertEqual(tasks.destinations(single, CODE, "dev"), [self.place("one", CODE)])

    def test_the_private_checkout_is_chosen_once_and_kept_to_the_merge(self):
        call = self.api()
        code, run = self.run_card(call, destination=self.private)
        self.assertEqual((code, run.get("project")), (200, "widgets"), run)
        self.assertEqual(self.edits(), [[f"{PRIVATE}#5", "+labels", ["guarded"]], [f"{PRIVATE}#5", "+assignees", ["me"]]])
        self.assertEqual(self.card(call, 5)["task"]["id"], run["id"])
        self.assertIn("is already working issue #5", self.run_card(call)[1]["error"])
        self.fake.verdicts = ["REVISE"]  # one more round, which stays where the first was
        self.tick()
        self.assertNotIn("This repository is public", self.fake.launched[0]["prompt"])
        self.edit(tasks.get(run["id"]), "one\n")
        for _ in range(3):
            task, = self.tick("done")
        self.assertEqual((task["round"], task["state"], task["branch"]), (2, "working", "deck/1-5-sort-the-plan-files"))
        self.to_merged(task)
        pull, = [(path, body["body"]) for method, path, body in self.fake.api if method == "POST" and path.endswith("/pulls")]
        self.assertEqual((pull[0], "Closes #5." in pull[1]), (f"/repos/{PRIVATE}/pulls", True))
        self.assertEqual((task["project"], task["public"]), ("widgets", False))

    def test_a_destination_that_is_not_offered_now_is_refused_before_github_is_asked(self):
        call = self.api()
        for sent in (self.private | {"repo": CODE}, self.private | {"path": "/elsewhere"}, self.place("other", PRIVATE), "widgets", {}, False):
            with self.subTest(sent=sent):
                self.refused(call, "Refresh the board and choose again", destination=sent)
        self.refused(call, "Refresh the board and choose again", kind="research", destination=self.code)
        self.cfg["projects"]["widgets"]["repo"] = "acme/other"  # changed since the board was shown
        self.refused(call, "Refresh the board and choose again", destination=self.private)

    def test_a_destination_that_changes_while_the_issue_is_assigned_queues_nothing(self):
        def edit(*args, **kwargs):
            self.cfg["projects"]["widgets"]["repo"] = CODE
        with patch.object(github, "edit_issue", edit):
            code, answer = self.run_card(self.api(), destination=self.private)
        self.assertEqual((code, tasks.load_all(), tasks.STARTING), (409, [], set()), answer)

    def test_a_guarded_issue_with_two_destinations_needs_one_named(self):
        self.github.issue(5, "Sort the plan files", "kind:implementation", "guarded")
        call = self.api()
        self.refused(call, "Issue #5 is guarded and may run in demo or widgets")  # a client that knows no destinations
        code, run = self.run_card(call, destination=self.code)
        self.assertEqual((code, run.get("project")), (200, "demo"), run)
        self.assertEqual(self.edits(), [[f"{PRIVATE}#5", "+assignees", ["me"]]])

    def test_without_a_choice_development_goes_to_the_code_and_research_to_the_private_checkout(self):
        self.github.issue(6, "Which format?", "kind:research")
        call = self.api()
        self.assertEqual(self.run_card(call)[1]["project"], "demo")
        self.assertEqual(self.run_card(call, item="PVTI_6", kind="research", destination=self.private)[1]["project"], "widgets")
        self.assertEqual({names[0] for _, change, names in self.edits() if change == "+labels"}, set())

    def test_bulk_runs_never_take_a_ticket_that_ran_in_the_private_checkout(self):
        self.github.issue(30, "Area A", "kind:implementation", sub=(1, 0))
        self.github.issue(5, "Sort", "kind:implementation", "ready-for-agent", parent=30)["content"]["body"] = "**Blocked by:** nothing\n"
        call = self.api()
        self.assertTrue(self.card(call, 5)["flow"]["batch"])
        _, run = self.run_card(call, destination=self.private)
        added = next(names for _, change, names in self.edits() if change == "+labels")
        self.github.items["PVTI_5"]["content"]["labels"]["nodes"] += [{"name": name} for name in added]
        tasks.reject(self.cfg, tasks.get(run["id"]))
        _, ran = call("/api/board/run-ready", "POST", {"epic": "PVTI_30", "items": ["PVTI_5"]})
        self.assertEqual((ran["started"], ran["skipped"][0]["reason"]), ([], "Issue #5 is guarded; run it from its card"))
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, threading.Event())
        self.assertEqual(len(tasks.load_all()), 1)

    def test_a_ticket_in_the_private_checkout_takes_its_epics_room(self):
        self.github.issue(30, "Area A", "kind:implementation", sub=(2, 0))
        for number in (5, 6):
            node = self.github.issue(number, "Sort", "kind:implementation", "ready-for-agent", parent=30)
            node["content"]["body"] = "**Blocked by:** nothing\n"
        self.run_card(self.api(), destination=self.private)
        self.cfg["max_parallel"] = 1
        keep.switch(self.cfg, "PVTI_30", True)
        keep.tick(self.cfg, threading.Event())
        self.assertEqual([task["issue"] for task in tasks.load_all()], [5])

    def test_a_task_whose_project_became_another_repository_neither_starts_nor_is_pushed(self):
        call = self.api()
        self.run_card(call, destination=self.private)
        project = self.cfg["projects"]["widgets"]
        project["repo"] = CODE
        task, = self.tick()
        self.assertEqual((task["state"], self.fake.launched), ("held", []))
        self.assertIn(f"Project widgets now fetches from {CODE} and pushes to {CODE}, and this task was queued for {PRIVATE}", task["reason"])
        project["repo"] = PRIVATE
        tasks.retry(self.cfg, task)
        self.tick()
        self.edit(tasks.get(1), "done\n")
        for _ in range(3):
            task, = self.tick("done")
        for change in ({"repo": CODE}, {"push_repo": CODE}, {"push_repo": ""}):  # the last an address the deck cannot name
            with patch.dict(project, change), self.assertRaisesRegex(tools.Hold, f"was queued for {PRIVATE}"):
                tasks.accept(self.cfg, task)
        self.assertNotIn(task["branch"], tools.git("ls-remote", "--heads", "origin", cwd=self.repo))


if __name__ == "__main__":
    unittest.main()
