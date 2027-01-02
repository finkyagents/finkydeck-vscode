"""Where work on an issue may run when the issues live apart from the code: what the board shows, the private checkout
a Run may choose, and what the deck checks again before it queues, starts, pushes or merges."""

import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from test_web import ApiTest

from deck import board, config, github, keep, tasks, tools, web

CODE, PRIVATE = "acme/code", "acme/widgets"


class DestinationTest(ApiTest):
    def setUp(self):
        super().setUp()
        self.public()  # demo is the public code; widgets the private checkout its issues live in
        self.fake.login = "me"
        self.github.issue(5, "Sort the plan files", "kind:implementation")
        self.clone = self.another_checkout("private")  # the private checkout is not the code's
        self.cfg["projects"]["widgets"]["path"] = self.clone
        self.code, self.private = (self.place(name, repo) for name, repo in (("demo", CODE), ("widgets", PRIVATE)))

    def another_checkout(self, name):
        """A second clone of the test's origin, pushing where the first does."""
        origin, clone = self.cfg["projects"]["demo"]["push_address"], Path(self.temp.name).resolve() / name
        tools.git("clone", "-q", origin, clone, cwd=self.repo)
        for key, value in (("user.email", "deck@example.invalid"), ("user.name", "Deck test"), ("core.autocrlf", "false")):
            tools.git("config", key, value, cwd=clone)
        self.trust_also(clone)
        return clone

    def read_from_github(self, url):
        """widgets as config.load reads it, its remote at `url` as the deck starts."""
        tools.git("remote", "set-url", "origin", url, cwd=self.clone)
        loaded = config.load({"projects": {"widgets": {"path": str(self.clone)}}})["projects"]["widgets"]
        self.cfg["projects"]["widgets"] |= {key: value for key, value in loaded.items() if key not in config.PROJECT and key != "path"}

    def api(self):
        call = super().api()
        board.view(self.cfg, "acme/1")  # a card runs only from a board the deck has read
        return call

    def place(self, name, repo):
        return {"project": name, "path": str(self.cfg["projects"].get(name, {}).get("path", self.clone)), "repo": repo}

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
                ("a remote with two push URLs", {"demo": demo, "widgets": widgets | {"push_address": ""}}, [self.code]),
                ("no project", {}, [])):
            with self.subTest(case):
                self.assertEqual(tasks.destinations({"projects": configured}, "Acme/Widgets", "dev"), wanted)
        single = {"projects": {"one": demo | {"issues_repo": ""}}}
        self.assertEqual(tasks.destinations(single, CODE, "dev"), [self.place("demo", CODE) | {"project": "one"}])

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
        self.assertEqual(self.fake.launched[0]["cwd"].parents[2], self.clone)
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

    def test_settings_that_change_while_the_issue_is_assigned_leave_a_task_held_for_the_confirmed_place(self):
        other = self.another_checkout("other")
        call = self.api()
        widgets = self.cfg["projects"]["widgets"]
        def edit(*args, **kwargs):
            self.cfg["projects"]["widgets"] = widgets | {"path": other, "repo": CODE}
        with patch.object(github, "edit_issue", edit):
            code, run = self.run_card(call, destination=self.private)
        self.assertEqual((code, tasks.STARTING), (200, set()), run)
        task, = self.tick()
        self.assertEqual((task["id"], task["state"], self.fake.launched), (run["id"], "held", []))
        self.assertIn(f"was queued in {self.clone}", task["reason"])

    def test_a_run_keeps_whether_the_issue_was_guarded_for_its_brief(self):
        call = self.api()
        for labels, destination, guarded in (((), self.code, False), (("guarded",), self.code, True), ((), self.private, True),
                                            (("Guarded",), self.code, True)):  # GitHub matches a label whatever its case

            with self.subTest(labels=labels, destination=destination["project"]):
                self.github.issue(5, "Sort the plan files", "kind:implementation", *labels)
                code, run = self.run_card(call, destination=destination)
                self.assertEqual(code, 200, run)
                task = tasks.get(run["id"])
                self.assertEqual("## Decisions" in tasks.brief(self.cfg, task | {"branch": "deck/1"}), not guarded)
                tasks.save(task | {"state": "rejected"})

    def test_a_guarded_label_in_another_case_still_guards_the_issue(self):
        call = self.api()
        self.github.issue(5, "Sort the plan files", "kind:implementation", "ready-for-agent", "Guarded", parent=1)
        self.refused(call, "is guarded and may run in")  # a client that chose no place
        row = self.card(call, 5)
        self.assertEqual((row["flow"]["guarded"], row["flow"]["why"]), (True, "Issue #5 is guarded; run it from its card"))

    def test_a_task_queued_with_an_issue_number_reads_that_issues_labels(self):
        call = self.api()
        read = github.issue_labels

        def unlocked(*args):  # GitHub is asked without the lock the loop needs
            free = []
            other = threading.Thread(target=lambda: free.append(tasks.LOCK.acquire(blocking=False)) or
                                     (free[0] and tasks.LOCK.release()))
            other.start()
            other.join()
            self.assertEqual(free, [True])
            return read(*args)

        for number, labels, decides in ((5, ("kind:implementation",), True), (6, ("Guarded",), False), (99, None, False)):
            with self.subTest(number=number):
                if labels is not None:
                    self.github.issue(number, "Sort the plan files", *labels)
                with patch.object(github, "issue_labels", unlocked):
                    code, made = call("/api/task", "POST", {"project": "demo", "kind": "dev", "title": "T", "prompt": "P",
                                                            "issue": number})
                self.assertEqual(code, 200, made)
                brief = tasks.brief(self.cfg, tasks.get(made["id"]) | {"branch": "deck/1"})
                self.assertEqual("## Decisions" in brief, decides)

    def test_labels_read_before_a_config_change_do_not_unguard_the_task(self):
        call = self.api()
        read = github.issue_labels
        self.github.issue(5, "Sort the plan files", "kind:implementation")
        project, labels = self.cfg["projects"]["demo"], self.cfg["labels"]
        for table, key, value in ((project, "issues_repo", "acme/elsewhere"), (labels, "guarded", "hands-off")):
            def reloaded(*args, table=table, key=key, value=value):
                got = read(*args)
                table[key] = value  # what a reload does while GitHub answers
                return got

            with self.subTest(key=key), patch.dict(table), patch.object(github, "issue_labels", reloaded):
                code, made = call("/api/task", "POST", {"project": "demo", "kind": "dev", "title": "T", "prompt": "P",
                                                        "issue": 5})
                self.assertEqual(code, 200, made)
                self.assertNotIn("## Decisions", tasks.brief(self.cfg, tasks.get(made["id"]) | {"branch": "deck/1"}))

    def test_a_guarded_label_changed_and_changed_back_during_a_lookup_does_not_unguard_the_task(self):
        call = self.api()
        read, classify = github.issue_labels, web.issue_guard
        self.github.issue(5, "Sort the plan files", "kind:implementation", "guarded")
        labels = self.cfg["labels"]

        def reloaded(*args):
            got = read(*args)
            labels["guarded"] = "hands-off"  # one reload while GitHub answers
            return got

        def reloaded_back(*args):
            try:
                return classify(*args)
            finally:
                labels["guarded"] = "guarded"  # another, before the task is queued

        with patch.dict(labels), patch.object(github, "issue_labels", reloaded), patch.object(web, "issue_guard", reloaded_back):
            code, made = call("/api/task", "POST", {"project": "demo", "kind": "dev", "title": "T", "prompt": "P", "issue": 5})
        self.assertEqual(code, 200, made)
        self.assertNotIn("## Decisions", tasks.brief(self.cfg, tasks.get(made["id"]) | {"branch": "deck/1"}))

    def test_a_project_removed_while_the_issue_is_assigned_still_leaves_its_task(self):
        call = self.api()
        def edit(*args, **kwargs):
            del self.cfg["projects"]["widgets"]
        with patch.object(github, "edit_issue", edit):
            code, answer = self.run_card(call, destination=self.private)
        self.assertEqual(([task["project"] for task in tasks.load_all()], tasks.STARTING), (["widgets"], set()), (code, answer))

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

    def test_a_task_neither_starts_nor_is_pushed_from_another_clone_of_its_repository(self):
        other = self.another_checkout("other")
        self.run_card(self.api(), destination=self.private)
        project = self.cfg["projects"]["widgets"]
        project["path"] = other
        task, = self.tick()
        self.assertEqual((task["state"], self.fake.launched), ("held", []))
        self.assertIn(f"was queued in {self.clone}", task["reason"])
        project["path"] = self.clone
        tasks.retry(self.cfg, task)
        self.tick()
        self.assertEqual(self.fake.launched[0]["cwd"].parents[2], self.clone)
        self.edit(tasks.get(1), "done\n")
        for _ in range(3):
            task, = self.tick("done")
        project["path"] = other
        with self.assertRaisesRegex(tools.Hold, "was queued in"):
            tasks.accept(self.cfg, task)

    def test_a_remote_changed_while_the_deck_runs_is_refused_at_run(self):
        self.read_from_github("git@github.com:acme/widgets.git")
        call = self.api()
        tools.git("remote", "set-url", "origin", "git@github.com:acme/other.git", cwd=self.clone)
        self.refused(call, "was changed since the deck read it", destination=self.private)

    def add_push_urls(self, *names):
        for name in names:
            tools.git("remote", "set-url", "--add", "--push", "origin", f"git@github.com:acme/{name}.git", cwd=self.clone)

    def test_a_push_url_added_while_the_deck_runs_takes_the_choice_away(self):
        self.read_from_github("git@github.com:acme/widgets.git")
        call = self.api()
        self.add_push_urls("widgets", "code")
        self.assertEqual(call("/api/board?owner=acme&number=1")[1]["destinations"][PRIVATE]["dev"], [self.code])
        self.refused(call, "Refresh the board and choose again", destination=self.private)

    def test_a_guarded_issue_is_not_sent_to_the_code_because_the_private_checkout_gained_a_push_url(self):
        self.github.issue(5, "Sort the plan files", "kind:implementation", "guarded")
        self.read_from_github("git@github.com:acme/widgets.git")
        call = self.api()
        self.add_push_urls("widgets", "code")
        self.refused(call, "Issue #5 is guarded")  # a client that knows no destinations

    def test_a_guarded_issue_is_not_sent_to_the_code_after_a_restart_with_a_second_push_url(self):
        self.github.issue(5, "Sort the plan files", "kind:implementation", "guarded")
        url = "git@github.com:acme/widgets.git"
        for first, second in (("widgets", "code"), ("code", "widgets")):
            with self.subTest(first=first):
                tools.git("config", "--replace-all", "remote.origin.pushurl", f"git@github.com:acme/{first}.git", cwd=self.clone)
                self.add_push_urls(second)
                for cached in (config.remote_repo, config.push_address, config.reached):
                    cached.cache_clear()
                self.read_from_github(url)
                call = self.api()
                self.assertEqual(call("/api/board?owner=acme&number=1")[1]["destinations"][PRIVATE]["dev"], [self.code])
                self.refused(call, "Issue #5 is guarded")  # a client that knows no destinations

    def test_a_push_url_added_before_a_restart_holds_the_private_task_before_its_first_start(self):
        url = "git@github.com:acme/widgets.git"
        self.read_from_github(url)
        self.run_card(self.api(), destination=self.private)
        self.add_push_urls("widgets", "code")  # the first still the repository the task was queued for
        for cached in (config.remote_repo, config.push_address, config.reached):
            cached.cache_clear()
        self.read_from_github(url)
        with patch.object(tasks, "fetch") as fetch:
            task, = self.tick()
        self.assertEqual((task["state"], self.fake.launched, fetch.call_count), ("held", [], 0))
        self.assertIn("does not push to exactly one URL", task["reason"])

    def test_a_github_remote_changed_to_a_path_of_the_same_text_is_refused(self):
        self.read_from_github("git@github.com:acme/widgets.git")
        call = self.api()
        tools.git("remote", "set-url", "origin", PRIVATE, cwd=self.clone)  # a folder, not the repository
        self.refused(call, "was changed since the deck read it", destination=self.private)

    def test_a_queued_task_is_held_when_its_github_remote_becomes_a_path_of_the_same_text(self):
        self.read_from_github("git@github.com:acme/widgets.git")
        self.run_card(self.api(), destination=self.private)
        tools.git("remote", "set-url", "origin", PRIVATE, cwd=self.clone)
        with patch.object(tasks, "fetch") as fetch:
            task, = self.tick()
        self.assertEqual((task["state"], self.fake.launched, fetch.call_count), ("held", [], 0))
        self.assertIn("was changed since the deck read it", task["reason"])

    def test_a_remote_changed_after_a_task_queued_holds_it_before_anything_is_fetched(self):
        self.read_from_github("git@github.com:acme/widgets.git")
        self.run_card(self.api(), destination=self.private)
        tools.git("remote", "set-url", "origin", "git@github.com:acme/other.git", cwd=self.clone)
        with patch.object(tasks, "fetch") as fetch:
            task, = self.tick()
        self.assertEqual((task["state"], self.fake.launched, fetch.call_count), ("held", [], 0))
        self.assertIn("was changed since the deck read it", task["reason"])


if __name__ == "__main__":
    unittest.main()
