"""After a merge, a blocked ticket moves to its next label once the issues its Blocked by line and GitHub's own
blocked-by links name have all closed. GitHub is the fake of support.FakeTools: blocked_rows holds the blocked
tickets, links their blocked-by links and issue_states what is open."""

import time
import unittest
from unittest.mock import patch

from support import ProjectTest, link_nodes

from deck import parents, tasks, tools

OURS, SITE = "acme/widgets", "acme/site"


class UnblockTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.widgets()
        self.fake.issue_states = {40: "CLOSED", 41: "CLOSED", 50: "OPEN"}

    def ticket(self, number, body, *links, kind="implementation"):
        """A blocked ticket with the lines `body`, whose links on GitHub name `links`, as support.link_nodes has them."""
        self.fake.blocked_rows.append({"number": number, "body": body, "author_association": "OWNER",
                                       "labels": [{"name": "blocked"}, {"name": f"kind:{kind}"}]})
        self.fake.links[f"I_{number}"] = link_nodes(*links)

    def merged(self):
        """A task of issue #40, whose pull request just merged."""
        task = tasks.add(self.cfg, "widgets", "dev", "Build it", "Work the issue", issue=40)
        task.update(state="merged", unblock="pending", unblock_since=time.time(), pr="https://github.com/o/r/pull/7")
        return task

    def moved(self):
        """The label each ticket moved to after the merge, by its number."""
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual(task["unblock"], "done", task.get("unblock_error"))
        found = {int(issue.split("#")[1]): names[0] for issue, change, names in self.edits() if change == "+labels"}
        self.assertEqual(task["unblocked"], sorted(found))
        return found

    def edits(self):
        return self.fake.edits()

    def test_an_open_link_keeps_a_ticket_blocked_whose_line_is_clear(self):
        self.ticket(42, "**Blocked by:** #40\n", (OURS, 50, "OPEN"))
        self.ticket(43, "**Blocked by:** #40\n", (SITE, 6, "OPEN"))
        self.ticket(44, "**Blocked by:** #40\n", (OURS, 41, "CLOSED"), None)  # one GitHub counts and does not show
        self.ticket(45, "**Blocked by:** #50\n", (OURS, 40, "CLOSED"))  # the other way round
        self.assertEqual(self.moved(), {})

    def test_a_ticket_moves_once_its_line_and_its_links_are_both_clear(self):
        self.ticket(42, "**Blocked by:** #40\n", (OURS, 40, "CLOSED"), (OURS, 41, "CLOSED"))
        self.ticket(43, "**Blocked by:** nothing\n", (OURS, 40, "CLOSED"))
        self.ticket(44, "No such line\n", (OURS, 41, "CLOSED"))
        self.assertEqual(self.moved(), dict.fromkeys((42, 43, 44), "ready-for-agent"))

    def test_a_link_still_open_on_a_closed_issue_holds_its_ticket_until_github_shows_the_close(self):
        self.ticket(42, "**Blocked by:** #40\n", ("Acme/Widgets", 40, "OPEN"))
        self.ticket(43, "**Blocked by:** #40\n")
        task = self.merged()
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], task["unblocked"]), ("pending", [43]))
        self.assertIn("#42", task["unblock_error"])
        del self.fake.blocked_rows[1]  # it has the ready label now
        self.fake.links["I_42"] = link_nodes((OURS, 40, "CLOSED"))
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], task["unblocked"]), ("done", [42, 43]))

    def test_deck_parents_says_what_it_unblocked_before_it_reports_a_link_behind(self):
        self.ticket(42, "**Blocked by:** #40\n", (OURS, 40, "OPEN"))
        self.ticket(43, "**Blocked by:** #40\n")
        said = []
        with patch.object(parents, "finished", lambda _: []), self.assertRaisesRegex(tools.Hold, "#42"):
            for line, _ in parents.sweep(self.cfg["labels"], OURS, {}, True):
                said.append(line)
        self.assertEqual(said, [f"{OURS}: unblocked #43"])

    def test_a_closed_link_in_another_repository_counts_and_a_line_alone_there_does_not(self):
        self.ticket(42, "**Blocked by:** nothing\n", (SITE, 5, "CLOSED"))
        self.ticket(43, "**Blocked by:** #40; Publish it, acme/site#5\n", (SITE, 5, "CLOSED"))
        self.ticket(44, "**Blocked by:** #40; Publish it, acme/site#5\n")
        self.assertEqual(self.moved(), dict.fromkeys((42, 43), "ready-for-agent"))
        self.assertNotIn("site", " ".join(call[1] for call in self.fake.api))  # no issue there is asked for by number

    def test_without_links_the_line_alone_decides(self):
        self.ticket(42, "**Blocked by:** #40; #41\n")
        self.ticket(43, "**Blocked by:** acme/widgets#40\n")  # the ticket's own repository, named in full
        self.ticket(44, "**Blocked by:** #40; #50\n")
        self.ticket(45, "**Blocked by:** #40; Work with no ticket yet\n")
        self.ticket(46, "**Blocked by:** nothing\n")
        self.ticket(47, "No such line\n")
        self.ticket(48, f"**Blocked by:** #{'9' * 5000}\n")  # no number the deck can read, which holds no other ticket back
        self.assertEqual(self.moved(), dict.fromkeys((42, 43), "ready-for-agent"))

    def test_a_decision_still_needs_its_fed_by_line_and_waits_for_an_open_link(self):
        self.ticket(42, "**Fed by:** #40\n", kind="decision")
        self.ticket(43, "**Fed by:** #40\n", (OURS, 41, "CLOSED"), kind="decision")
        self.ticket(44, "**Fed by:** #40\n", (OURS, 50, "OPEN"), kind="decision")
        self.ticket(45, "No such line\n", (OURS, 40, "CLOSED"), kind="decision")
        self.ticket(46, "**Fed by:** acme/site#5\n", (SITE, 5, "CLOSED"), kind="decision")
        self.assertEqual(self.moved(), dict.fromkeys((42, 43), self.cfg["labels"]["owner"]))

    def test_links_github_refuses_move_nothing_and_are_read_again(self):
        self.ticket(42, "**Blocked by:** #40\n")
        task = self.merged()
        for answer, said in (({"errors": [{"message": "Something went wrong"}]}, "Something went wrong"),
                             ({"data": {"nodes": [None]}}, "GitHub did not show the blocked-by links")):
            with self.subTest(said), patch.object(self.fake, "IssueLinks", lambda _, answer=answer: answer):
                tasks.unblock(self.cfg, task)
                self.assertEqual((task["unblock"], self.edits()), ("pending", []))
                self.assertIn(said, task["unblock_error"])
        tasks.unblock(self.cfg, task)
        self.assertEqual((task["unblock"], task["unblocked"]), ("done", [42]))

    def test_the_links_of_many_tickets_are_read_a_hundred_at_a_time(self):
        for number in range(100, 220):
            self.ticket(number, "**Blocked by:** #40\n", *([(OURS, 50, "OPEN")] if number % 2 else []))
        self.assertEqual(tools.unblock(self.cfg["labels"], OURS), list(range(100, 220, 2)))
        asked = [body["variables"]["ids"] for _, path, body in self.fake.api if path == "/graphql"]
        self.assertEqual([len(ids) for ids in asked], [100, 20])


if __name__ == "__main__":
    unittest.main()
