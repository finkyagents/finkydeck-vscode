"""scripts/board_probe.py: the run that tries a personal account's board with the tokens its owner signs in with."""

import contextlib
import io
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_github import Double

from deck import board, github, tools
from scripts import board_probe as probe

BASE = "https://login.example.test"
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
OAUTH, SECOND, REFRESH, CLASSIC = ("".join((kind, "_", word * 6)) for kind, word in
                                   (("gho", "Access"), ("gho", "Second"), ("ghr", "Refresh"), ("ghp", "Classic")))
DEVICE = {"device_code": "code" * 8, "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
          "expires_in": 900, "interval": 1}
NO_SCOPE = "Your token has not been granted the required scopes"
ARGS = ["Ann/3", "https://github.com/ann/open/issues/1",
        "https://github.com/ann/shut/issues/2", "Ov23client"]


def single(name, *options):
    return {"id": f"F_{name}", "name": name, "options": [{"id": f"O_{one}", "name": one} for one in options]}


class GitHub:
    """A personal account's board with two issues from a public and one from a private repository."""

    def __init__(self):
        self.made, self.revoked = 3, False
        self.items = {"PVTI_1": self.item("I_open"), "PVTI_2": self.item("I_shut"), "PVTI_3": self.item("I_more")}

    def item(self, issue):
        return {"issue": issue, "Status": "Todo", "Priority": None}

    def client(self, auth):
        token = auth.token().value
        return Caller(self, {OAUTH: "project", SECOND: "project", CLASSIC: "read:project"}[token])


class Caller:
    """The board as a token with `scope` reaches it; the App's, with no scope, reads the issues and not the board."""

    def __init__(self, server, scope=None):
        self.server, self.scope = server, scope

    def rest(self, method, path, body=None):
        if self.scope and self.server.revoked:
            raise github.Refused("GitHub refused GET /user (401): Bad credentials", 401, None)
        if path == "/user":
            return github.Reply(200, {"login": "ann"}, github.rate_of({}), {"x-oauth-scopes": self.scope or ""})
        data, errors = self.answer(body["query"], body["variables"])
        return github.Reply(200, {"data": data} | ({"errors": [{"type": "REFUSED", "message": errors}]} if errors else {}),
                            github.rate_of({}), {})

    def answer(self, query, sent):
        if query == probe.ISSUE:
            if sent["name"] == "shut" and self.scope:
                return {"repository": None}, "Could not resolve to a Repository"
            return {"repository": {"issue": {"id": f"I_{sent['name']}"}}}, None
        if not self.scope:
            return {"user": None, "node": None}, "Resource not accessible by integration"
        if "mutation" in query:
            return self.write(query, sent["input"]) if self.scope == "project" else (None, NO_SCOPE)
        if query == probe.BOARD:
            return {"user": {"projectV2": {"id": "PVT_1", "fields": {"nodes": [
                {}, single("Status", "Todo", "Done"), single("Priority", "P1", "P2")]}}}}, None
        if query == probe.ITEMS:
            return {"node": {"updatedAt": "2026-01-01", "items": {"nodes": [
                self.node(*one) for one in self.server.items.items()]}}}, None
        return ({"viewer": {"projectsV2": {"nodes": [{"number": 3, "title": "Lantern"}]}}}, None) if query == probe.LIST else (None, NO_SCOPE)

    def node(self, key, item):
        shown = item["issue"] != "I_shut"
        return {"id": key, "type": "ISSUE" if shown else "REDACTED", "title": {"text": "One"} if shown else None,
                "content": {"title": "One", "number": 1, "state": "OPEN", "url": ARGS[1] + "0" * (item["issue"] == "I_more")} if shown else None} | {
                    name.lower(): item[name] and {"name": item[name]} for name in ("Status", "Priority")}

    def write(self, query, sent):
        items = self.server.items
        if query == board.MOVE:
            items[sent["itemId"]][sent["fieldId"][2:]] = sent["value"]["singleSelectOptionId"][2:]
            return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": sent["itemId"]}}}, None
        if query == probe.REMOVE:
            del items[sent["itemId"]]
            return {"deleteProjectV2Item": {"deletedItemId": sent["itemId"]}}, None
        there = next((key for key, item in items.items() if item["issue"] == sent["contentId"]), None)
        if there is None:
            self.server.made += 1
            there = f"PVTI_{self.server.made}"
            items[there] = self.server.item(sent["contentId"])
        return {"addProjectV2ItemById": {"item": {"id": there}}}, None


class CallsTest(unittest.TestCase):
    def setUp(self):
        self.server, self.known = GitHub(), probe.Known()
        self.spot = probe.places(ARGS[:3])
        self.known.issues = {"public": "I_open", "private": "I_shut"}

    def calls(self, scope):
        return probe.calls(Caller(self.server, scope), self.spot, self.known)

    def test_a_project_token_writes_the_board_and_a_private_issue_is_said_to_be_blank(self):
        cells = self.calls("project")
        for which in ("public", "private"):
            for call in (f"set Status of the {which} item", f"set Priority of the {which} item", f"add the {which} issue"):
                self.assertEqual(cells[call], "yes", call)
            self.assertEqual(cells[f"add the {which} issue when it is there"], "yes: the same item")
        self.assertEqual(cells["what the public item holds"], "type ISSUE; title, number, state; Title field")
        self.assertEqual(cells["what the private item holds"], "type REDACTED; no title, number, state; no Title field")
        self.assertEqual(cells["read the private issue itself"], "no: REFUSED: Could not resolve to a Repository")
        self.assertEqual(cells["the deck's own item query"], f"no: REFUSED: {NO_SCOPE}")
        self.assertEqual(self.known.items, {"public": "PVTI_4", "private": "PVTI_5"})
        self.assertEqual(self.server.items["PVTI_3"], self.server.item("I_more"))  # the board's other item is left alone

    def test_a_read_token_leaves_the_board_as_it_was_with_the_error_of_each_write(self):
        cells = self.calls("read:project")
        self.assertEqual(cells["read the items"], "yes: 3 items, updatedAt 2026-01-01")
        for call in ("set Status of the private item", "add the public issue"):
            self.assertEqual(cells[call], f"no: REFUSED: {NO_SCOPE}")
        self.assertEqual(set(self.server.items), {"PVTI_1", "PVTI_2", "PVTI_3"})

    def test_the_app_is_asked_for_the_board_another_token_found(self):
        self.calls("project")
        cells = self.calls(None)
        self.assertEqual(cells["read the private issue itself"], "yes")
        self.assertEqual(cells["read the items"], "no: REFUSED: Resource not accessible by integration")
        self.assertNotIn("what the private item holds", cells)

    def test_a_write_github_took_but_did_not_make_is_not_a_yes(self):
        def deaf(caller, query, sent):
            return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": sent["itemId"]}}}, None
        self.known.issues = {}
        with patch.object(Caller, "write", deaf):
            cells = self.calls("project")
        self.assertEqual(cells["set Status of the public item"], "no error, but Status reads back as Todo")
        self.assertEqual(cells["add the public issue"], "not asked: no id for the issue")

    def test_a_board_number_the_account_does_not_have_stops_the_run(self):
        with self.assertRaisesRegex(tools.Hold, "no board 1: it has 3 Lantern"):
            probe.calls(Caller(self.server, "project"), self.spot._replace(number=1), self.known)

    def test_an_id_the_app_may_not_read_comes_from_gh(self):
        done = subprocess.CompletedProcess([], 0, "I_shut\n", "")
        with patch.object(Caller, "answer", lambda *args: ({"repository": None}, "NOT_FOUND")), \
                patch("subprocess.run", return_value=done) as run:
            self.assertEqual(probe.issue_id(Caller(self.server), self.spot.issues["private"]), "I_shut")
        self.assertEqual(run.call_args[0][0], ["gh", "issue", "view", ARGS[2], "--json", "id", "--jq", ".id"])
        with patch("subprocess.run", side_effect=OSError("no gh")), self.assertRaisesRegex(tools.Hold, ARGS[2]):
            probe.issue_id(Caller(self.server, "project"), self.spot.issues["private"])

    def test_part_of_an_answer_is_told_from_none(self):
        self.assertEqual(probe.cell({"node": {"items": [{"id": "1"}]}}, "FORBIDDEN: no"), "partly: FORBIDDEN: no")
        self.assertEqual(probe.cell({"node": {"items": [None]}}, "FORBIDDEN: no"), "no: FORBIDDEN: no")
        self.assertEqual(probe.cell({"node": None}, ""), "no: an empty answer")


class RunTest(unittest.TestCase):
    def setUp(self):
        self.server = GitHub()
        self.out = Path(self.enterContext(tempfile.TemporaryDirectory())) / "results.md"
        self.said = io.StringIO()

    def run_probe(self, pasted, *answers):
        double = Double(*[(200, answer, {}) for answer in answers])
        flow = probe.Flow(ARGS[3], BASE, handlers=(double,))

        def entered(prompt):
            self.server.revoked = True
        with (patch.object(github, "client", lambda: Caller(self.server)), patch.object(github, "Client", self.server.client),
              patch.object(probe, "Flow", lambda client_id: flow), patch("getpass.getpass", side_effect=pasted),
              patch("builtins.input", entered), patch.object(tools.STOPPING, "wait", lambda seconds: False),
              contextlib.redirect_stdout(self.said), contextlib.redirect_stderr(self.said)):
            return probe.main([str(self.out), *ARGS]), double.seen

    def test_the_sign_in_asks_for_project_alone_and_no_token_is_written_or_shown(self):
        code, seen = self.run_probe(["", CLASSIC], DEVICE,
                                    {"access_token": OAUTH, "expires_in": 28800, "refresh_token": REFRESH},
                                    {"access_token": SECOND, "expires_in": 28800, "refresh_token": REFRESH})
        self.assertEqual(code, 0)
        self.assertEqual(seen[0]["body"], {"client_id": ARGS[3], "scope": "project"})
        self.assertNotIn("client_secret", seen[2]["body"])
        text = self.out.read_text(encoding="utf-8")
        self.assertIn("| call | OAuth App `project` | classic `read:project` | GitHub App |", text)  # an empty paste is left out
        self.assertIn("| token prefix | gho_ | ghp_ | - |", text)
        self.assertIn("| lifetime GitHub gives | 8.0 hours, with a refresh token |", text)
        self.assertIn("| refresh with the client id alone | yes |", text)
        self.assertIn("| after the grant is revoked | no: GitHub refused GET /user (401): Bad credentials |", text)
        for token in (OAUTH, SECOND, REFRESH, CLASSIC):
            self.assertNotIn(token, text + self.said.getvalue())

    def test_a_token_with_another_scope_than_its_column_is_not_tried(self):
        code, _ = self.run_probe([CLASSIC], DEVICE, {"access_token": OAUTH})
        self.assertEqual(code, 1)
        self.assertIn("this token has read:project, not project", self.said.getvalue())
        self.assertIn("| lifetime GitHub gives | none given, no refresh token |", self.out.read_text(encoding="utf-8"))

    def test_an_argument_that_is_not_a_board_or_an_issue_is_refused(self):
        for at, wrong in ((0, "https://github.com/orgs/acme/projects/3"), (1, "https://github.com/ann/open/pull/1")):
            with contextlib.redirect_stderr(self.said):
                self.assertEqual(probe.main([str(self.out), *ARGS[:at], wrong, *ARGS[at + 1:]]), 2)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
