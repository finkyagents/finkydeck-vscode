"""A parent issue closes once every sub-issue of it is closed as completed, and what waited on it moves on. GitHub
is the fake of support.FakeTools: parents puts an issue under another, issue_states holds what is open."""

import contextlib
import io
import threading
import time
import unittest
from unittest.mock import patch

from support import ProjectTest

from deck import __main__ as cli
from deck import config, github, parents, preflight, tasks, tools, web

REPO = "acme/widgets"


class ParentsTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.widgets()

    def merged(self, project="widgets", issue=40, **changed):
        """A task of `issue` whose pull request just merged."""
        task = tasks.add(self.cfg, project, "dev", "Build it", "Work the issue", issue=issue)
        task.update(state="merged", unblock="pending", unblock_since=time.time(), pr="https://github.com/o/r/pull/7", **changed)
        tasks.save(task)
        return task

    def family(self, tree, **states):
        """Put issues under their parents: {parent: [sub-issue, ...]}. Each is open until a test closes it."""
        self.fake.parents = {sub: parent for parent, subs in tree.items() for sub in subs}
        self.fake.issue_states = {number: "OPEN" for parent, subs in tree.items() for number in (parent, *subs)}

    def shut(self, *numbers):
        self.fake.issue_states |= dict.fromkeys(numbers, "CLOSED")

    def waits(self, number, on):
        """A blocked implementation ticket that waits on the issue `on`."""
        self.fake.blocked_rows.append({"number": number, "body": f"**Blocked by:** #{on}\n", "author_association": "OWNER",
                                       "labels": [{"name": "blocked"}, {"name": "kind:implementation"}]})

    def closed(self):
        """The issues the deck closed, in order."""
        return [int(call[1].rsplit("/", 1)[1]) for call in self.fake.api
                if call[0] == "PATCH" and call[2] == {"state": "closed", "state_reason": "completed"}]

    def said(self, number):
        return [call[2]["body"].split("\n\n<!--")[0] for call in self.fake.api if call[:2] == ["POST", f"/repos/{REPO}/issues/{number}/comments"]]

    def notes(self, task):
        return [note for note in web.notes(task) if "arent" in note or "nblock" in note]


class AfterAMerge(ParentsTest):
    def test_the_last_sub_issues_merge_closes_the_parent_and_unblocks_what_waited_on_it(self):
        self.family({81: [39, 40]})
        self.shut(39, 40)  # GitHub closed #40 through the private project's pull request
        self.waits(82, on=81)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), self.said(81)), ([81], ["Every sub-issue is closed as completed: #39, #40."]))
        self.assertEqual(self.fake.edits(), [[f"{REPO}#82", "+labels", ["ready-for-agent"]], [f"{REPO}#82", "-labels", ["blocked"]]])
        self.assertEqual((task["unblock"], task["unblocked"], task["parents_closed"]), ("done", [82], [81]))
        self.assertEqual(self.notes(task), ["Closed the parent, its sub-issues all done: #81", "Unblocked: #82"])
        self.assertEqual(web.status(task), ("good", "Merged, closed parent #81, unblocked #82"))

    def test_the_comment_names_no_other_repository(self):
        self.family({81: [38, 39, 40]})
        self.shut(38, 39, 40)
        self.fake.sub_repos = {38: "acme/private", 39: "acme/private"}
        tasks.unblock(self.cfg, self.merged())
        self.assertEqual(self.said(81), ["Every sub-issue is closed as completed: #40, and 2 in other repositories."])

    def test_a_public_projects_merge_takes_the_same_path(self):
        self.public()
        self.family({81: [39, 40]})
        self.shut(39)
        self.waits(82, on=81)
        self.fake.pr_view["state"] = "MERGED"
        task = self.merged("demo", public=True, issues_repo=REPO)
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"], task["unblocked"]), ([40, 81], "done", [82]))

    def test_a_parent_stays_open_and_the_card_says_why(self):
        def dropped():
            self.shut(39)
            self.fake.close_reasons[39] = "NOT_PLANNED"

        def copied():
            self.shut(39)
            self.fake.close_reasons[39] = "DUPLICATE"

        def unexplained():
            self.shut(39)
            self.fake.close_reasons[39] = None

        def labelled(*labels):
            self.shut(39)
            self.fake.issue_labels[81] = labels

        def worked():
            self.shut(39)
            tasks.add(self.cfg, "widgets", "dev", "The rest", "Work the issue", issue=81)

        for change, why in (
                (lambda: None, "sub-issue #39 is open"),
                (dropped, "sub-issue #39 was closed as not planned"),
                (copied, "sub-issue #39 was closed as duplicate"),
                (unexplained, "sub-issue #39 was closed with no reason given"),
                (lambda: labelled("bug", "Epic"), "it is labelled Epic"),
                (lambda: labelled("kind:research", "section:C"), "it is labelled section:C"),
                (worked, r"task #\d+ is working on it")):
            with self.subTest(why):
                self.family({81: [39, 40]})
                self.fake.close_reasons, self.fake.issue_labels = {}, {}
                self.shut(40)
                change()
                task = self.merged()
                tasks.unblock(self.cfg, task)
                self.assertEqual((self.closed(), self.said(81), task["unblock"]), ([], [], "done"))
                self.assertRegex(" ".join(self.notes(task)), f"^Left the parent open: #81, {why}$")
                self.assertRegex(web.task_view(task)["status"], f"^Merged, left the parent open: #81, {why}$")

    def test_several_sub_issues_in_the_way_are_counted_and_the_settings_labels_hold(self):
        self.family({81: [37, 38, 39, 40]})
        self.shut(40)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual(task["parent_left"], "#81, sub-issue #37 is open, and 2 more are not completed")
        self.shut(37, 38, 39)
        self.fake.issue_labels[81] = ["epic"]
        self.cfg = self.cfg | {"labels": self.cfg["labels"] | {"keep_open": []}}  # the owner excludes none
        tasks.unblock(self.cfg, self.merged())
        self.assertEqual(self.closed(), [81])

    def test_a_parent_in_another_repository_is_left_in_words(self):
        self.family({})
        self.fake.parents = {40: ("acme/plans", 81)}
        self.shut(40)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"], task["parent_left"]), ([], "done", "acme/plans#81, it is in another repository"))

    def test_two_levels_close_in_one_pass_and_a_closed_parent_is_passed_through(self):
        self.family({30: [81], 81: [40], 20: [30, 31]})
        self.shut(40)
        self.waits(82, on=30)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblocked"], task["parent_left"]), ([81, 30], [82], "#20, sub-issue #31 is open"))
        self.fake.issue_states[30] = "OPEN"  # closed by hand between the two, #81 does not stop the walk
        self.fake.api.clear()
        tasks.unblock(self.cfg, self.merged())
        self.assertEqual(self.closed(), [30])

    def test_the_walk_stops_at_its_limit(self):
        chain = {number + 1: [number] for number in range(40, 40 + parents.LEVELS + 1)}  # one level more than it takes
        self.family(chain)
        self.shut(40)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        top = 40 + parents.LEVELS
        self.assertEqual((self.closed(), task["unblock"]), (list(range(41, top + 1)), "done"))
        self.assertEqual(task["parent_left"], f"#{top + 1}, the deck goes {parents.LEVELS} levels up at most")

    def test_a_closed_ancestor_at_the_limit_is_not_called_open(self):
        top = 40 + parents.LEVELS
        self.family({number + 1: [number] for number in range(40, top + 1)})
        self.shut(40, top + 1)
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"], task["parent_left"]), (list(range(41, top + 1)), "done", ""))

    def test_a_refused_close_is_shown_and_tried_again_and_still_unblocks_the_rest(self):
        self.family({81: [40]})
        self.shut(40)
        self.waits(41, on=40)
        self.waits(82, on=81)
        self.fake.unclosable = {81}
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["state"], task["unblock"], task["unblocked"]), ("merged", "pending", [41]))
        self.assertRegex(task["unblock_error"], r"^Parent #81 is still open: GitHub refused PATCH \S+/81 \(403\)")
        self.assertRegex(" ".join(self.notes(task)), "Unblocked: #41 Unblocking tickets waits: Parent #81 is still open")
        tone, text = web.status(task)
        self.assertEqual(tone, "warn")
        self.assertRegex(text, "^Merged, unblocked #41, unblocking tickets waits: Parent #81 is still open: GitHub refused")
        self.fake.unclosable = set()
        self.fake.blocked_rows.pop(0)  # moved already
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], task["unblocked"], task["parents_closed"]), ("done", [41, 82], [81]))
        self.assertNotIn("unblock_error", task)
        self.assertEqual(len(self.said(81)), 1)

    def test_a_refused_comment_is_tried_again_and_posted_once(self):
        self.family({81: [40]})
        self.shut(40)
        task = self.merged()
        with patch("deck.github.comment_issue", side_effect=tools.Hold("no answer")):
            tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], self.said(81)), ("pending", []))
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"], task["parents_closed"]), ([81], "done", [81]))
        self.assertEqual(self.said(81), ["Every sub-issue is closed as completed: #40."])

    def test_a_sub_issue_that_changes_while_the_comment_is_posted_keeps_the_parent_open(self):
        def reopened():
            self.fake.issue_states[39] = "OPEN"

        def detached():
            self.fake.parents = {}

        comment = github.comment_once
        for change, why in ((reopened, "sub-issue #39 is open"), (detached, "it has no sub-issues now")):
            with self.subTest(why):
                self.family({81: [39, 40]})
                self.fake.issue_comments = {}
                self.shut(39, 40)
                task = self.merged()
                with patch("deck.github.comment_once", side_effect=lambda *said, change=change: (comment(*said), change())):
                    tasks.unblock(self.cfg, task)
                self.assertEqual((self.closed(), task["unblock"], task["parent_left"]), ([], "done", f"#81, {why}"))

    def test_a_parent_that_changed_before_the_lock_is_read_again_before_any_comment(self):
        def closed_without_one_sub_issue():
            self.fake.parents.pop(39)
            list(parents.sweep(self.cfg["labels"], REPO, {}, True))

        def excluded():
            self.fake.issue_labels[81] = ["epic"]

        why_open = parents.why_open
        for change, said, left in ((closed_without_one_sub_issue, 1, ""), (excluded, 0, "#81, it is labelled epic")):
            with self.subTest(change.__name__):
                self.family({81: [39, 40]})
                self.fake.issue_comments, self.fake.issue_labels = {}, {}
                self.fake.api.clear()
                self.shut(39, 40)
                waiting = [change]

                def first_read(*read, waiting=waiting):
                    """The change lands after this attempt judged the parent and before it takes the lock."""
                    why = why_open(*read)
                    if waiting:
                        waiting.pop()()
                    return why

                task = self.merged()
                with patch("deck.parents.why_open", side_effect=first_read):
                    tasks.unblock(self.cfg, task)
                self.assertEqual((len(self.said(81)), task["unblock"], task["parent_left"]), (said, "done", left))

    def test_a_retry_after_the_sub_issues_changed_adds_no_second_comment(self):
        self.family({81: [39, 40]})
        self.shut(39, 40)
        self.fake.unclosable = {81}
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.fake.unclosable = set()
        self.fake.parents.pop(39)
        tasks.unblock(self.cfg, task)
        self.assertEqual((len(self.said(81)), task["unblock"], task["parents_closed"]), (1, "done", [81]))

    def test_a_lock_the_deck_cannot_open_still_unblocks_the_rest_and_is_tried_again(self):
        self.family({81: [40]})
        self.shut(40)
        self.waits(41, on=40)
        config.make_home()
        (config.HOME / parents.LOCK).mkdir()  # no file can be opened here
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["state"], task["unblock"], task["unblocked"], self.said(81)), ("merged", "pending", [41], []))
        self.assertRegex(task["unblock_error"], "^Parent #81 is still open: ")
        (config.HOME / parents.LOCK).rmdir()
        self.fake.blocked_rows.clear()
        tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"]), ([81], "done"))

    def test_two_attempts_that_overlap_comment_once_and_close_once(self):
        self.family({81: [40]})
        self.shut(40)
        post, lines, others = github.comment_issue, [], []

        def meanwhile(*said):
            """Before the first comment is posted, `deck parents --close` starts on the same parent."""
            if not others:
                others.append(threading.Thread(target=lambda: lines.extend(
                    parents.sweep(self.cfg["labels"], REPO, {}, True))))
                others[0].start()
                others[0].join(0.5)  # it waits for this attempt
            post(*said)

        with patch("deck.github.comment_issue", side_effect=meanwhile):
            tasks.unblock(self.cfg, self.merged())
            others[0].join(10)
        self.assertEqual((others[0].is_alive(), len(self.said(81)), self.closed()), (False, 1, [81]))
        self.assertTrue(all(taken for _, taken in lines), lines)

    def test_an_answer_that_lags_behind_the_close_is_asked_again(self):
        self.family({81: [40]})
        task = self.merged()
        with patch("deck.github.issue_state", return_value="CLOSED"):  # one API says so before the other
            tasks.unblock(self.cfg, task)
        self.assertEqual((self.closed(), task["unblock"], task["unblock_error"]),
                         ([], "pending", "GitHub does not list #40 as closed yet"))


class FinishedAlready(ParentsTest):
    def setUp(self):
        super().setUp()
        del self.cfg["projects"]["demo"]
        self.family({81: [39, 40], 30: [81], 90: [91], 100: [101, 102]})
        self.shut(39, 40, 91, 101)
        self.fake.issue_labels[90] = ["section:C"]
        self.waits(82, on=30)

    def command(self, *args):
        """What `deck parents` prints, and its exit status."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = 0
            try:
                cli.parents_command(self.cfg, cli.parser().parse_args(["parents", *args]))
            except SystemExit as ended:
                status = ended.code
        return out.getvalue().splitlines(), status

    def test_the_command_lists_them_and_changes_nothing(self):
        self.assertEqual(self.command(), ([f"{REPO}#81: 2 of 2 sub-issues closed, can close",
                                           f"{REPO}#90: 1 of 1 sub-issues closed, left open: it is labelled section:C"], 0))
        self.assertEqual({call[0] for call in self.fake.api if call[1] != "/graphql"}, set())

    def test_close_closes_the_allowed_ones_upward_and_unblocks(self):
        self.assertEqual(self.command("--close"), ([
            f"{REPO}#81: closed", f"{REPO}#30: closed",
            f"{REPO}#90: 1 of 1 sub-issues closed, left open: it is labelled section:C", f"{REPO}: unblocked #82"], 0))
        self.assertEqual(self.closed(), [81, 30])
        self.fake.blocked_rows.clear()  # GitHub no longer lists what moved
        self.assertEqual(self.command("--close")[0], [f"{REPO}#90: 1 of 1 sub-issues closed, left open: it is labelled section:C"])

    def test_a_refusal_is_said_and_the_rest_goes_on(self):
        self.family({81: [40], 83: [41]})
        self.shut(40, 41)
        self.fake.unclosable, self.fake.blocked_rows = {81}, []
        lines, status = self.command("--close")
        self.assertRegex(lines[0], rf"^{REPO}#81: not closed: Parent #81 is still open: GitHub refused PATCH")
        self.assertEqual((lines[1:], status), ([f"{REPO}#83: closed"], 1))

    def test_a_second_run_unblocks_what_the_first_could_not(self):
        with patch("deck.github.edit_issue", side_effect=tools.Hold("no answer")):
            lines, status = self.command("--close")
        self.assertEqual((lines[-1], status, self.closed()), (f"{REPO}: no answer", 1, [81, 30]))
        lines, status = self.command("--close")
        self.assertEqual((lines[-1], status, self.closed()), (f"{REPO}: unblocked #82", 0, [81, 30]))

    def test_a_sub_issue_reopened_during_the_comment_is_said(self):
        self.family({81: [39, 40]})
        self.shut(39, 40)
        self.fake.blocked_rows.clear()
        with patch("deck.github.comment_once", side_effect=lambda *said: self.fake.issue_states.update({39: "OPEN"})):
            self.assertEqual(self.command("--close"), ([f"{REPO}#81: left open: sub-issue #39 is open"], 0))
        self.assertEqual(self.closed(), [])

    def test_a_parent_that_lost_its_last_sub_issue_is_left_alone(self):
        self.fake.parents = {}  # detached after the open issues were listed
        with patch("deck.parents.finished", return_value=[81]):
            self.assertEqual(self.command("--close"), (["No open issue has all its sub-issues closed"], 0))
        self.assertEqual((self.closed(), self.said(81)), ([], []))

    def test_nothing_finished_is_said(self):
        self.shut(81, 90)
        self.fake.issue_states[39] = "OPEN"
        self.fake.parents.pop(81)
        self.assertEqual(self.command(), (["No open issue has all its sub-issues closed"], 0))


class Labels(ParentsTest):
    def test_the_labels_that_keep_a_parent_open_are_not_ones_the_deck_creates(self):
        self.assertEqual(config.DEFAULTS["labels"]["keep_open"], ["epic"])
        self.assertNotIn("epic", preflight.deck_labels(self.cfg))
        self.assertTrue(all(isinstance(label, str) for label in preflight.deck_labels(self.cfg)))
        self.assertRegex(config.type_problem(config.SETTINGS["deck", "labels.keep_open"], ["a,b"]), "list of up to 50 labels of 1 to 50")


if __name__ == "__main__":
    unittest.main()
