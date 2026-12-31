"""A personal account's own Projects board, which no GitHub App's token reaches: the sign-in or pasted token that
reaches it, which scopes are taken, its cards, moves, Priority and new issues, the items GitHub leaves blank, and what
is left once GitHub refuses the token. The GitHub client's double answers for the board solo/4, and only to its token."""

import io
import json
import os
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from support import NOW, ROOT, FakeGitHub, command_line
from test_github import Double
from test_signin import BASE, DEVICE, STARTED, Keychain
from test_web import ApiTest
from windows_gaps import skip_gaps

from deck import board, board_signin, config, events, github, tasks, tools, web

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

cli = command_line()
KEY, LABELS, CLIENT = "solo/4", "solo/repo:notes", "Ov23testclient"
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
TOKEN, RENEWED, REFRESH, NEWER, CLASSIC = ("".join(("gh", kind, "_", word * 6)) for kind, word in (
    ("o", "Boards"), ("o", "Later1"), ("r", "Spend1"), ("r", "Spend2"), ("p", "Pasted")))
SECRETS = (TOKEN, RENEWED, REFRESH, NEWER, CLASSIC, DEVICE)
PRIORITY = (("p_high", "High"), ("p_low", "Low"))
BOARD_CALLS = {"OwnBoards", "BoardSchema", "BoardItems", "BoardItem", "BoardItemValues", "BoardStamp",
               "BoardMove", "BoardClear", "BoardAdd", "IssueItems"}
MISSING = {"errors": [{"type": "NOT_FOUND", "message": "Could not resolve to a Repository with the name 'solo/notes'."}]}


class PersonalGitHub(FakeGitHub):
    """The board solo/4 of a personal account, with issues of solo/open, which is public, and solo/notes, which is
    private. Its calls are the board sign-in's alone; GitHub refuses the App's token them."""

    def __init__(self):
        super().__init__()
        self.personal.add("solo")
        self.scopes = {}  # the board sign-in's tokens -> their scopes, as GitHub reports them
        self.written = []  # (operation, item) of each write to the board

    def answer(self, body):
        operation = json.loads(body)["query"].split("(")[0].split()[-1]
        if operation in BOARD_CALLS and self.token not in self.scopes:
            return json.dumps({"errors": [{"type": "FORBIDDEN", "message": "Resource not accessible by integration"}]})
        return super().answer(body)

    def sees(self, node):
        return "repo" in self.scopes[self.token] or node["content"]["repository"]["nameWithOwner"] != "solo/notes"

    def shown(self, node):
        """An item as this token sees it: one of a private repository is blank without the repo scope."""
        return node if node is None or self.sees(node) else {
            "id": node["id"], "type": "REDACTED", "updatedAt": NOW, "isArchived": False, "project": node["project"],
            "fieldValues": {"nodes": []}, "content": None}

    def card(self, number, title, repo="solo/open", **kept):
        node = self.issue(number, title, "kind:implementation", priority=None, **kept)
        node["project"] = {"id": "PVT_solo4"}
        node["content"]["repository"] = {"nameWithOwner": repo}
        return node

    def field(self, number, name):
        return next((value["name"] for value in self.items[f"PVTI_{number}"]["fieldValues"]["nodes"]
                     if (value.get("field") or {}).get("name") == name), None)

    def project(self):
        return super().project() | {"id": "PVT_solo4", "number": 4, "title": "Lantern", "url": "https://github.com/solo/projects/4",
                                    "repositories": {"nodes": [{"nameWithOwner": "solo/open"}, None]}}

    def OwnBoards(self, variables):
        return {"user": {"login": "solo", "projectsV2": {"nodes": [self.project()]}}}

    def BoardSchema(self, variables):
        fields = [{"__typename": "ProjectV2SingleSelectField", "id": f"F_{name}", "name": name, "isIssueField": False, "issueField": None,
                   "options": [{"id": one, "name": shown} for one, shown in options]}
                  for name, options in (("Status", self.STATUS), ("Priority", PRIORITY))]
        return {"repositoryOwner": {"login": "solo", "projectV2": self.project() | {"fields": {"nodes": fields}}}}

    def BoardItems(self, variables):
        found = super().BoardItems(variables)
        found["node"]["items"]["nodes"] = [self.shown(node) for node in found["node"]["items"]["nodes"]]
        return found

    def BoardItem(self, variables):
        return {"node": self.shown(self.items.get(variables["id"]))}

    def IssueItems(self, variables):
        repo = f"{variables['owner']}/{variables['name']}"
        if repo == "solo/notes" and "repo" not in self.scopes[self.token]:
            return MISSING
        found = [node for node in self.items.values() if node["content"]["repository"]["nameWithOwner"] == repo
                 and node["content"]["number"] == variables["number"]]
        return {"repository": {"issue": {"id": "I", "projectItems": {"nodes": [None, *(
            {"id": node["id"], "project": {"id": "PVT_solo4", "number": 4, "closed": False, "owner": {"login": "solo"}}} for node in found)]}}}}

    def RepoLabel(self, variables):
        found = super().RepoLabel(variables)
        found["repository"]["isPrivate"] = variables["name"] == "notes"
        return found

    def IssueCreate(self, variables):
        if variables["input"]["repositoryId"] != "R_widgets":
            raise AssertionError(variables)
        node = self.card(40, variables["input"]["title"], status=None)
        self.waiting = self.items.pop(node["id"])  # an issue, and on no board yet
        return {"createIssue": {"issue": {"id": "I_40", "number": 40, "url": node["content"]["url"]}}}

    def BoardAdd(self, variables):
        if variables["input"] != {"projectId": "PVT_solo4", "contentId": "I_40"}:
            raise AssertionError(variables)
        self.items["PVTI_40"] = self.waiting
        return {"addProjectV2ItemById": {"item": {"id": "PVTI_40"}}}

    def set_field(self, sent, value):
        name = sent["fieldId"].removeprefix("F_")
        options = dict(self.STATUS if name == "Status" else PRIORITY)
        self.written.append((name, sent["itemId"]))
        values = self.items[sent["itemId"]]["fieldValues"]["nodes"]
        values[:] = [one for one in values if (one.get("field") or {}).get("name") != name] + ([] if value is None else [{
            "__typename": "ProjectV2ItemFieldSingleSelectValue", "optionId": value, "name": options[value], "field": {"name": name}}])

    def BoardMove(self, variables):
        self.set_field(variables["input"], variables["input"]["value"]["singleSelectOptionId"])
        return {"updateProjectV2ItemFieldValue": {"projectV2Item": {"id": variables["input"]["itemId"]}}}

    def BoardClear(self, variables):
        self.set_field(variables["input"], None)
        return {"clearProjectV2ItemFieldValue": {"projectV2Item": {"id": variables["input"]["itemId"]}}}


class PersonalTest(Keychain, ApiTest):
    def setUp(self):
        super().setUp()
        patcher = patch.dict(board.PERSONAL)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(setattr, board_signin.TOKEN, "ended", "")
        for name in ("SIGNIN", "BOARD_SIGNIN"):  # the sign-ins under way are the process's own
            patcher = patch.object(web, name, type(getattr(web, name))())
            patcher.start()
            self.addCleanup(patcher.stop)
        self.fake.github = self.github = PersonalGitHub()
        answers = self.fake.api_answer
        self.fake.api_answer = lambda method, path, *rest: (
            (200, {"login": "solo"}, {"X-OAuth-Scopes": ", ".join(self.github.scopes[self.fake.tokens[-1]])})
            if path == "/user" and self.fake.tokens[-1] in self.github.scopes else answers(method, path, *rest))
        self.widgets()
        widgets = self.cfg["projects"].pop("widgets")
        self.cfg["projects"] = {name: widgets | {"repo": f"solo/{name}"} for name in ("open", "notes")}
        self.fake.repo_labels += ["Backlog", "Ready", "In progress", "In review", "Done"]
        self.fake.issue_states = {7: "OPEN", 8: "OPEN"}
        self.github.card(7, "In the open")
        self.github.card(8, "Behind a door", repo="solo/notes")
        self.github.note(8, "Behind a door", "Backlog")

    def signed(self, *scopes, token=TOKEN, expires=3600.0, refresh: str | None = REFRESH):
        """A board sign-in kept in the Keychain, its token with `scopes`."""
        self.github.scopes[token] = scopes
        board_signin.keep(board_signin.Kept(token, time.time() + expires, refresh, time.time() + 86400, list(scopes), CLIENT))

    def rows(self):
        return {row["number"]: row for row in board.view(self.cfg, KEY)["items"]}

    def listed(self):
        return [one["key"] for one in board.boards(self.cfg, max_age=0)["boards"]]


class TokenTest(PersonalTest):
    def flow(self, *answers):
        double = Double(*answers)
        return github.DeviceFlow(CLIENT, BASE, handlers=(double,), again=board_signin.SIGN_IN), double

    def grant(self, *scopes):
        self.github.scopes[TOKEN] = scopes
        return 200, {"access_token": TOKEN, "expires_in": 28800, "refresh_token": REFRESH, "refresh_token_expires_in": 15897600}, {}

    def test_the_sign_in_asks_for_the_scopes_chosen_and_keeps_what_it_got_under_a_name_of_its_own(self):
        for private, scopes in ((False, ["project"]), (True, ["project", "repo"])):
            flow, double = self.flow(STARTED, self.grant(*scopes))
            device = flow.start(board_signin.scope(private))
            self.assertEqual(double.seen[0]["body"], {"client_id": CLIENT, "scope": " ".join(scopes)})
            board_signin.keep(board_signin.approved(flow.poll(device, lambda seconds: False), CLIENT, private))
            self.assertNotIn("client_secret", double.seen[1]["body"])
            self.assertEqual(board_signin.status(), {"signed_in": True, "private": private})
        self.assertEqual([service for service, _ in self.keychain], ["finkydeck.github-board"])
        self.assertFalse(github.status()["signed_in"])  # the App's sign-in is another
        board_signin.sign_out()
        self.assertEqual((self.keychain, board_signin.status()["signed_in"]), ({}, False))

    def test_a_sign_in_that_got_more_or_less_than_was_chosen_is_not_kept(self):
        for private, scopes in ((False, ("project", "repo")), (True, ("project",)), (False, ())):
            flow, _ = self.flow(STARTED, self.grant(*scopes))
            with self.subTest(scopes=scopes), self.assertRaises(tools.Hold):
                board_signin.approved(flow.poll(flow.start(), lambda seconds: False), CLIENT, private)
        self.assertEqual(self.keychain, {})

    def test_a_pasted_token_is_taken_with_project_alone_or_with_repo_and_no_other_scope(self):
        for scopes, private in ((("project",), False), (("repo", "project"), True)):
            self.github.scopes[CLASSIC] = scopes
            board_signin.keep(board_signin.pasted(f" {CLASSIC}\n"))
            self.assertEqual(board_signin.status(), {"signed_in": True, "private": private})
        board_signin.sign_out()
        for scopes, named in ((("read:project",), "read:project"), (("gist", "project", "workflow"), "gist, workflow"),
                              (("repo",), "project"), ((), "project")):
            self.github.scopes[CLASSIC] = scopes
            with self.subTest(scopes=scopes), self.assertRaisesRegex(tools.Hold, named) as refused:
                board_signin.pasted(CLASSIC)
            self.assertNotIn(CLASSIC, str(refused.exception))
        for text in ("", "two words", "line\nbreak"):
            with self.assertRaises(tools.Hold):
                board_signin.pasted(text)
        self.assertEqual(self.keychain, {})

    def test_a_lapsed_token_is_refreshed_with_the_client_id_alone_and_keeps_its_scopes(self):
        self.signed("project", "repo", expires=-1)
        self.github.scopes[RENEWED] = ("project", "repo")
        double = Double((200, {"access_token": RENEWED, "expires_in": 28800, "refresh_token": NEWER}, {}))
        with patch.object(board_signin.TOKEN, "flow", github.DeviceFlow(CLIENT, BASE, handlers=(double,))):
            self.assertEqual(self.rows()[8]["title"], "Behind a door")
        self.assertEqual([seen["body"] for seen in double.seen],
                         [{"client_id": CLIENT, "grant_type": "refresh_token", "refresh_token": REFRESH}])
        kept = board_signin.TOKEN.kept()
        self.assertEqual((kept.access, kept.refresh, kept.scopes, kept.client), (RENEWED, NEWER, ["project", "repo"], CLIENT))

    def test_the_client_id_is_a_setting_the_sign_in_needs(self):
        with self.assertRaisesRegex(tools.Hold, "set github_oauth_client_id in config.toml"):
            board_signin.flow("")
        self.write_config('github_oauth_client_id = "Ov23li.x"\n')
        self.assertEqual(config.load()["github_oauth_client_id"], "Ov23li.x")


class BoardTest(PersonalTest):
    def option(self, field, name):
        return next(option["id"] for option in board.CACHE[KEY]["fields"][field]["options"] if option["name"] == name)

    def test_the_board_joins_the_issues_boards_only_while_signed_in(self):
        self.assertEqual(self.listed(), ["solo/repo:notes", "solo/repo:open"])
        self.assertNotIn("OwnBoards", self.github.ops())
        self.signed("project")
        self.assertEqual(self.listed(), ["solo/repo:notes", "solo/repo:open", KEY])
        self.rows()
        self.assertTrue((config.HOME / "boards" / "solo-4.json").exists())
        board_signin.sign_out()
        board.signin_changed()
        self.assertEqual(self.listed(), ["solo/repo:notes", "solo/repo:open"])
        self.assertNotIn(KEY, board.CACHE)
        self.assertFalse((config.HOME / "boards" / "solo-4.json").exists())
        with self.assertRaisesRegex(tools.Hold, "board signin"):
            board.view(self.cfg, KEY)

    def test_the_boards_calls_carry_its_token_and_every_other_call_the_apps(self):
        self.signed("project", "repo")
        self.listed()
        self.rows()
        board.move(self.cfg, "PVTI_7", "s_ready")
        board.create(self.cfg, KEY, "solo/open", "Found it", status="s_ready")
        for token, (method, path, body) in zip(self.fake.tokens, self.fake.api, strict=True):
            operation = body["query"].split("(")[0].split()[-1] if path == "/graphql" else path
            self.assertEqual(token, TOKEN if operation in BOARD_CALLS else "fake-token", (method, operation))

    def test_a_move_and_a_priority_change_write_the_boards_own_fields(self):
        self.signed("project", "repo")
        self.assertEqual({number: (row["status"], row["priority"], "priority" in row["actions"]) for number, row in self.rows().items()},
                         {7: ("Backlog", None, True), 8: ("Backlog", None, True)})
        for number in (7, 8):
            row, was = board.move(self.cfg, f"PVTI_{number}", self.option("status", "Ready"))
            self.assertEqual((row["status"], was, self.github.field(number, "Status")), ("Ready", "s_backlog", "Ready"))
            row = board.set_priority(self.cfg, f"PVTI_{number}", self.option("priority", "High"))
            self.assertEqual((row["priority"], row["priority_id"], self.github.field(number, "Priority")), ("High", "p_high", "High"))
            self.assertIsNone(board.set_priority(self.cfg, f"PVTI_{number}", None)["priority"])
            self.assertIsNone(self.github.field(number, "Priority"))
        self.assertNotIn("BoardPriority", self.github.ops())  # which writes an organization's issue field

    def test_the_boards_own_priority_is_one_of_its_single_select_fields(self):
        self.signed("project", "repo")
        for index in range(120):
            self.github.pick(7, f"Field {index}", "Docs")
        self.assertEqual(len(self.rows()[7]["selects"]), 121)  # the pages past the first are asked for with its token too
        self.assertEqual([field["name"] for field in board.CACHE[KEY]["fields"]["selects"]], ["Status", "Priority"])
        high = {"id": "p_high", "name": "High"}
        self.assertEqual(board.set_priority(self.cfg, "PVTI_7", "p_high")["selects"]["Priority"], high)
        written = board.as_written(KEY, self.rows()[8], "priority", high)  # when the card cannot be read again
        self.assertEqual(written["selects"], {"Status": {"id": "s_backlog", "name": "Backlog"}, "Priority": high})

    def test_a_blank_item_is_counted_and_neither_shown_nor_written_to(self):
        self.signed("project")
        shown = board.view(self.cfg, KEY)
        self.assertEqual(([row["number"] for row in shown["items"]], shown["hidden"], shown["error"]), ([7], {"count": 1, "widen": True}, ""))
        for write in (board.move, board.set_priority):
            with self.assertRaisesRegex(tools.Hold, "on no board the deck has read"):
                write(self.cfg, "PVTI_8", None)
        board.CACHE.clear()  # as after a restart: the count is in the saved copy
        self.assertEqual(board.view(self.cfg, KEY)["hidden"]["count"], 1)
        self.github.card(9, "Behind a door too", repo="solo/notes")
        board.sync(KEY)
        self.assertEqual(board.view(self.cfg, KEY)["hidden"]["count"], 2)
        # Its repository made private: the card goes on the next delta, though the number of items is the same.
        self.github.items["PVTI_7"]["content"] |= {"repository": {"nameWithOwner": "solo/notes"}, "updatedAt": "2099-01-01T00:00:00Z"}
        self.github.updated = "2026-09-01T00:00:00Z"
        board.sync(KEY)
        self.assertEqual((self.rows(), board.view(self.cfg, KEY)["hidden"]["count"]), ({}, 3))
        self.assertEqual(self.github.written, [])

    def test_a_delta_of_a_board_past_the_page_limit_counts_no_blank_item_past_it(self):
        self.signed("project")
        self.github.card(9, "Behind a door too", repo="solo/notes")
        self.github.page = 2
        with patch("deck.board.MAX_PAGES", 1):
            board.sync(KEY, full=True)
        self.github.page = 100
        for number in (8, 9):
            self.github.items[f"PVTI_{number}"]["content"]["updatedAt"] = "2099-01-01T00:00:00Z"
        self.github.items["PVTI_8"]["content"]["repository"] = {"nameWithOwner": "solo/open"}  # made public
        self.github.calls.clear()
        board.sync(KEY)
        self.assertEqual(self.github.ops(), ["BoardStamp", "BoardItems"])
        shown = board.view(self.cfg, KEY)
        self.assertEqual(({row["number"] for row in shown["items"]}, shown["hidden"]), ({7, 8}, None))
        self.assertIn("first 2 of this board's 3 items", shown["notice"])

    def test_the_wider_sign_in_shows_what_was_blank(self):
        self.signed("project")
        self.assertEqual(set(self.rows()), {7})
        self.signed("project", "repo", token=RENEWED)
        board.signin_changed()
        shown = board.view(self.cfg, KEY)
        self.assertEqual(({row["number"] for row in shown["items"]}, shown["hidden"]), ({7, 8}, None))

    def test_the_first_read_after_another_sign_in_or_none_answers_nothing_the_one_before_read(self):
        """No saved copy is deleted here, as on Windows, and no signin_changed is called, as when `deck board` changed
        the sign-in in a process of its own, while this deck ran or before it started."""
        saved = config.HOME / "boards" / "solo-4.json"
        for restarted in (False, True):
            for narrower in (False, True):
                with self.subTest(restarted=restarted, narrower=narrower), patch("deck.board.prune"):
                    self.signed("project", "repo")
                    self.assertEqual(set(self.rows()), {7, 8})
                    self.assertIn("Behind a door", saved.read_text(encoding="utf-8"))
                    board_signin.sign_out()
                    if narrower:
                        self.signed("project")
                    if restarted:
                        board.CACHE.clear()
                        board.PERSONAL.clear()
                    with self.assertRaisesRegex(tools.Hold, "on no board the deck has read"):
                        board.locate("PVTI_8")
                    if narrower:
                        shown = board.view(self.cfg, KEY)
                        self.assertEqual(([row["number"] for row in shown["items"]], shown["hidden"]["count"]), ([7], 1))
                        self.assertNotIn("Behind a door", saved.read_text(encoding="utf-8"))
                    else:
                        with self.assertRaisesRegex(tools.Hold, "board signin"):
                            board.view(self.cfg, KEY)

    def test_a_copy_that_names_no_sign_in_is_read_again_before_anything_of_it_is_answered(self):
        """As a deck saved one before copies said which sign-in read them."""
        saved = config.HOME / "boards" / "solo-4.json"
        for narrower in (False, True):
            with self.subTest(narrower=narrower), patch("deck.board.prune"):
                self.signed("project", "repo")
                self.assertEqual(set(self.rows()), {7, 8})
                copy = json.loads(saved.read_text(encoding="utf-8"))
                copy["names"] = {name: field for name, field in copy["names"].items() if name != "signin"} | {"private": True}
                copy.pop("own", None)
                saved.write_text(json.dumps(copy), encoding="utf-8")
                board.CACHE.clear()
                board.PERSONAL.clear()
                board_signin.sign_out()
                if narrower:
                    self.signed("project")
                    shown = board.view(self.cfg, KEY)
                    self.assertEqual(([row["number"] for row in shown["items"]], shown["hidden"]["count"]), ([7], 1))
                else:
                    with self.assertRaisesRegex(tools.Hold, "board signin"):
                        board.view(self.cfg, KEY)

    def overtaken(self, operation, number, *scopes, broken=False):
        """Have GitHub's next answer to `operation` about a card come after the sign-in has become one with `scopes`, or
        none, and the board has been read again with it. `broken`: that answer is an error."""
        real = getattr(self.github, operation)

        def answer(variables):
            found = real(variables)
            if (variables.get("id") or variables["input"]["itemId"]) == f"PVTI_{number}":
                delattr(self.github, operation)
                if scopes:
                    self.signed(*scopes, token=RENEWED)
                else:
                    board_signin.sign_out()
                board.signin_changed()
                if scopes:
                    board.view(self.cfg, KEY)
                if broken:
                    self.github.fail.add("BoardItem")
            return found
        setattr(self.github, operation, answer)

    def test_an_area_is_written_with_the_boards_sign_in_and_never_to_a_card_it_may_not_read(self):
        self.cfg["board_area"] = {KEY: {"field": "Priority"}}  # a single-select field of this board as any other
        self.signed("project", "repo")
        self.rows()
        self.assertEqual(board.set_area(self.cfg, KEY, "PVTI_8", "p_low", None)["priority"], "Low")
        self.assertEqual((self.rows()[8]["area"], self.github.written), ("Low", [("Priority", "PVTI_8")]))
        card = board.as_picked(KEY, board.CACHE[KEY]["items"]["PVTI_8"], "Priority", None)
        self.assertEqual((card["priority"], card["priority_id"], "Priority" in card["selects"]), (None, None, False))
        self.github.scopes[TOKEN] = ("project",)  # the issue's repository closed to the sign-in since
        with self.assertRaises(board.Gone):
            board.set_area(self.cfg, KEY, "PVTI_8", "p_high", "p_low")
        self.assertEqual(len(self.github.written), 1)

    def test_a_card_read_with_a_sign_in_that_changed_meanwhile_is_neither_kept_nor_answered(self):
        for scopes in (("project",), ()):
            for operation, broken in (("BoardItem", False), ("BoardMove", True)):  # read before the write, and its answer after it
                with self.subTest(scopes=scopes, operation=operation):
                    self.github.fail.discard("BoardItem")
                    self.signed("project", "repo")
                    board.signin_changed()
                    self.assertEqual(set(self.rows()), {7, 8})
                    self.overtaken(operation, 8, *scopes, broken=broken)
                    self.github.written.clear()
                    with self.assertRaisesRegex(board.Gone, "sign-in for board solo/4 changed"):
                        board.move(self.cfg, "PVTI_8", "s_ready")
                    self.assertEqual(len(self.github.written), int(broken))
                    self.assertEqual(set((board.CACHE.get(KEY) or {"items": {}})["items"]), {"PVTI_7"} if scopes else set())

    def test_a_tasks_status_puts_no_card_of_an_earlier_sign_in_back_on_the_board(self):
        task = tasks.add(self.cfg, "notes", "dev", "A task", "Do it", issue=8)
        self.signed("project", "repo")
        self.rows()
        real = board.as_written

        def as_written(*given):
            self.signed("project", token=RENEWED)
            board.signin_changed()
            self.rows()
            return real(*given)
        with patch("deck.board.as_written", as_written):
            board.set_status(self.cfg, task, "queued")
        self.assertEqual(set(board.CACHE[KEY]["items"]), {"PVTI_7"})

    def test_the_answer_tells_one_sign_in_from_another_and_names_none_on_other_boards(self):
        self.signed("project")
        first = board.view(self.cfg, KEY)["signin"]
        self.assertTrue(first)
        self.assertEqual(board.view(self.cfg, KEY)["signin"], first)
        self.signed("project", token=RENEWED)
        self.assertNotIn(board.view(self.cfg, KEY)["signin"], (first, None))
        self.assertIsNone(board.view(self.cfg, LABELS)["signin"])

    def test_an_item_that_turned_blank_since_it_was_read_is_not_written_to(self):
        self.signed("project")
        for write, option in ((board.move, "s_ready"), (board.set_priority, "p_high")):
            self.github.items["PVTI_7"]["content"]["repository"] = {"nameWithOwner": "solo/open"}
            board.sync(KEY, full=True)
            self.github.items["PVTI_7"]["content"]["repository"] = {"nameWithOwner": "solo/notes"}
            with self.subTest(write=write.__name__), self.assertRaises(board.Gone):
                write(self.cfg, "PVTI_7", option)
            self.assertEqual(self.github.written, [])

    def test_a_new_issue_is_made_by_the_app_and_added_with_the_boards_token(self):
        self.signed("project")
        self.rows()
        made = board.create(self.cfg, KEY, "solo/open", "Found it", kind="dev", priority="p_low", status="s_ready")
        self.assertEqual((made["problems"], made["row"]["number"], made["row"]["status"], made["row"]["priority"]), ([], 40, "Ready", "Low"))
        sent = next(sent for operation, sent in self.github.calls if operation == "IssueCreate")["input"]
        self.assertFalse({"projectV2Ids", "issueFields"} & set(sent))
        with self.assertRaisesRegex(tools.Hold, "public repositories only"):  # before an issue no board would show is made
            board.create(self.cfg, KEY, "solo/notes", "Found it")
        self.assertEqual(self.github.ops().count("IssueCreate"), 1)

    def test_a_new_issues_area_is_written_with_the_boards_token_and_agrees_with_a_priority_in_the_same_field(self):
        self.cfg["board_area"] = {KEY: {"field": "Priority"}}
        self.signed("project")
        self.rows()
        with self.assertRaisesRegex(tools.Hold, "^The board's area field is its Priority field; choose the same option in both, or in one$"):
            board.create(self.cfg, KEY, "solo/open", "Found it", priority="p_low", area="p_high")
        self.assertNotIn("IssueCreate", self.github.ops())
        made = board.create(self.cfg, KEY, "solo/open", "Found it", area="p_high")
        self.assertEqual((made["problems"], made["row"]["priority"], self.rows()[40]["area"]), ([], "High", "High"))

    def test_a_new_issue_writes_a_field_that_is_both_its_priority_and_its_area_once(self):
        self.cfg["board_area"] = {KEY: {"field": "Priority"}}
        self.signed("project")
        self.rows()
        before = self.github.ops().count("BoardMove")
        made = board.create(self.cfg, KEY, "solo/open", "Found it", priority="p_high", area="p_high")
        self.assertEqual(self.github.ops().count("BoardMove") - before, 1)
        self.assertEqual((made["problems"], made["row"]["priority"], self.rows()[40]["area"]), ([], "High", "High"))

    def test_an_issue_that_could_not_be_added_is_still_named(self):
        self.signed("project")
        self.rows()
        self.github.fail.add("BoardAdd")
        made = board.create(self.cfg, KEY, "solo/open", "Found it", status="s_ready")
        self.assertEqual((made["issue"]["number"], made["row"]), (40, None))
        self.assertIn("not added to the board", made["problems"][0])

    def test_a_tasks_status_goes_to_its_card_on_the_board_else_to_the_issues_label(self):
        cards = {"open": 7, "notes": 8}
        added = {name: tasks.add(self.cfg, name, "dev", "A task", "Do it", issue=number) for name, number in cards.items()}
        for name in added:  # as a Run on the issues board leaves it
            added[name]["board"] = {"key": f"solo/repo:{name}", "project_id": f"R_{name}", "item_id": f"I_note{cards[name]}"}
        self.signed("project")
        target, said = board.set_status(self.cfg, added["open"], "queued")
        self.assertEqual((target["key"], said, self.github.field(7, "Status")), (KEY, "Board solo/4: Status set to In progress", "In progress"))
        target, _ = board.set_status(self.cfg, added["notes"], "queued")  # a private repository's card is blank to this token
        self.assertEqual((target["key"], self.github.note_labels(8), self.github.field(8, "Status")), (LABELS, ["In progress"], "Backlog"))
        self.signed("project", "repo")
        target, _ = board.set_status(self.cfg, added["notes"] | {"board": target}, "accepted")
        self.assertEqual((target["key"], self.github.field(8, "Status"), self.github.note_labels(8)), (KEY, "In review", ["In progress"]))
        board_signin.sign_out()
        board.signin_changed()
        target, _ = board.set_status(self.cfg, added["notes"] | {"board": target}, "merged")
        self.assertEqual((target["key"], self.github.note_labels(8), self.github.field(8, "Status")), (LABELS, ["Done"], "In review"))

    def test_a_task_run_from_the_card_of_another_owners_issue_keeps_to_that_card(self):
        self.cfg["projects"]["widgets"] = self.cfg["projects"]["open"] | {"repo": "acme/widgets"}
        self.github.card(9, "From elsewhere", repo="acme/widgets")
        task = tasks.add(self.cfg, "widgets", "dev", "A task", "Do it", issue=9)
        task["board"] = card = {"key": KEY, "project_id": "PVT_solo4", "item_id": "PVTI_9"}
        self.signed("project")
        for transition, column in (("queued", "In progress"), ("accepted", "In review")):
            target, _ = board.set_status(self.cfg, task, transition)
            self.assertEqual((target, self.github.field(9, "Status")), (card, column))
        # A task run from no board of the account's stays off it, though the board's token sees the card there.
        with self.assertRaisesRegex(tools.Hold, "not accessible by integration"):  # asked of the App, as before
            board.set_status(self.cfg, task | {"board": None}, "merged")
        self.assertEqual(self.github.field(9, "Status"), "In review")

    def test_a_refused_token_that_cannot_be_replaced_ends_the_sign_in_once_and_leaves_the_issues_board(self):
        for refresh in (None, REFRESH):  # a pasted token, and a sign-in revoked on GitHub
            self.signed("project", refresh=refresh)
            board.signin_changed()
            self.assertIn(KEY, self.listed())
            self.rows()
            self.fake.refused_tokens = {TOKEN}
            revision = events.REVS.get("signin", 0)
            double = Double((200, {"error": "bad_refresh_token"}, {}))
            with patch.object(board_signin.TOKEN, "flow", github.DeviceFlow(CLIENT, BASE, handlers=(double,))):
                board.sync(KEY, full=True)
            self.assertEqual(self.keychain, {})
            self.assertGreater(events.REVS["signin"], revision)
            asked = len(self.fake.tokens)
            listed = board.boards(self.cfg, max_age=0)
            self.assertEqual(([one["key"] for one in listed["boards"]], listed["problems"]), (["solo/repo:notes", "solo/repo:open"], []))
            self.assertNotIn(TOKEN, self.fake.tokens[asked:])
            self.assertTrue(web.board_signin_view(self.cfg)["expired"])
            self.fake.refused_tokens = set()

    def test_a_first_401_is_answered_by_the_refreshed_token(self):
        self.signed("project")
        self.github.scopes[RENEWED] = ("project",)
        self.fake.refused_tokens = {TOKEN}
        double = Double((200, {"access_token": RENEWED, "expires_in": 28800, "refresh_token": NEWER}, {}))
        with patch.object(board_signin.TOKEN, "flow", github.DeviceFlow(CLIENT, BASE, handlers=(double,))):
            self.assertEqual(set(self.rows()), {7})
        self.assertFalse(web.board_signin_view(self.cfg)["expired"])


class SignInTest(PersonalTest):
    def test_the_api_signs_in_for_the_scopes_chosen_and_no_token_is_in_any_answer_log_setting_or_file(self):
        call = self.api()
        refused = call("/api/signin/board", "POST", {})
        self.assertEqual((refused[0], "github_oauth_client_id" in refused[1]["error"]), (409, True))
        self.write_config(f'github_oauth_client_id = "{CLIENT}"\n')
        call.server.cfg["github_oauth_client_id"] = CLIENT
        self.assertEqual(call("/api/signin/board", "POST", {"private": "yes"})[0], 409)
        self.github.scopes[TOKEN] = ("project",)
        double = Double(STARTED, (200, {"access_token": TOKEN, "expires_in": 28800, "refresh_token": REFRESH}, {}))
        flow = github.DeviceFlow(CLIENT, BASE, handlers=(double,))
        revision = events.REVS.get("signin", 0)
        with patch("deck.board_signin.flow", lambda client_id: client_id == CLIENT and flow):
            answers = [call("/api/signin/board", "POST", {"private": False})]
            self.assertEqual(answers[0][1]["pending"]["user_code"], "ABCD-1234")
            for _ in range(100):
                answers.append(call("/api/signin/board"))
                if answers[-1][1]["signed_in"]:
                    break
                time.sleep(0.1)
        self.assertEqual(answers[-1], (200, {"signed_in": True, "private": False, "app": True, "expired": False, "error": "", "pending": None}))
        self.assertEqual(double.seen[0]["body"]["scope"], "project")
        self.assertGreater(events.REVS["signin"], revision)
        answers += [call("/api/state"), call("/api/signin"), call("/api/boards"), call("/api/board?owner=solo&number=4"),
                    call("/api/signout/board", "POST", {})]
        self.assertEqual({code for code, _ in answers}, {200})
        self.assertEqual((answers[-1][1]["signed_in"], self.keychain), (False, {}))
        self.assertNotIn(CLIENT, json.dumps(answers))
        self.assert_unseen(json.dumps(answers), *self.logged)

    def test_a_board_its_sign_in_no_longer_reads_tells_the_client_to_drop_what_it_shows(self):
        call = self.api()
        self.signed("project", "repo")
        self.assertEqual(call("/api/board?owner=solo&number=4")[0], 200)
        call("/api/signout/board", "POST", {})
        code, body = call("/api/board?owner=solo&number=4")
        self.assertEqual((code, body["unreadable"], "Behind" in json.dumps(body)), (409, True, False))
        self.github.fail.add("IssueBoard")  # a board read with the App: what a tab shows of it stays
        code, body = call("/api/board?owner=solo&number=repo:notes")
        self.assertEqual((code, "unreadable" in body), (409, False))

    def assert_unseen(self, *seen):
        texts = list(seen)
        for folder in (self.temp.name, ROOT):
            for where, folders, files in os.walk(folder):
                folders[:] = [name for name in folders if name not in (".git", "node_modules", ".venv", "__pycache__")]
                texts += [Path(where, name).read_bytes().decode(errors="replace") for name in files]
        for secret in SECRETS:
            self.assertFalse(any(secret in text for text in texts), secret)

    def test_another_choice_replaces_the_code_that_waits(self):
        self.cfg["github_oauth_client_id"] = CLIENT
        flows = []

        def flow(client_id):
            flows.append(Double(STARTED))
            return github.DeviceFlow(client_id, BASE, handlers=(flows[-1],))
        with patch("deck.board_signin.flow", flow), patch("deck.web.finish_signin"):
            for private in (False, False, True):
                web.start_board_signin(self.cfg, {"private": private})
        self.assertEqual([double.seen[0]["body"]["scope"] for double in flows], ["project", "project repo"])

    def test_why_a_sign_in_was_not_kept_outlives_a_restart_until_another_starts_or_a_token_is_kept(self):
        call = self.api()
        call.server.cfg["github_oauth_client_id"] = CLIENT
        self.github.scopes[TOKEN] = ("project", "repo")
        granted = (200, {"access_token": TOKEN, "expires_in": 28800, "refresh_token": REFRESH}, {})
        flows = [github.DeviceFlow(CLIENT, BASE, handlers=(Double(*answers),)) for answers in ((STARTED, granted), (STARTED,))]
        with patch("deck.board_signin.flow", lambda _: flows.pop(0)):
            call("/api/signin/board", "POST", {"private": False})
            for _ in range(100):
                if call("/api/signin/board")[1]["error"]:
                    break
                time.sleep(0.1)
            web.BOARD_SIGNIN = web.BoardSignIn()  # a restart
            answer = call("/api/signin/board")[1]
            self.assertRegex(answer["error"], "^GitHub gave a token with project and repo, not project as you chose")
            self.assertEqual((answer["signed_in"], answer["expired"], call("/api/signin")[1]["error"]), (False, False, ""))
            self.assert_unseen(json.dumps(answer), *self.logged)
            with patch("deck.web.finish_signin"):
                self.assertEqual(call("/api/signin/board", "POST", {"private": False})[1]["error"], "")
        web.BOARD_SIGNIN = web.BoardSignIn()
        self.assertEqual(call("/api/signin/board")[1]["error"], "")
        web.BOARD_SIGNIN.error = "GitHub's sign-in refused it"
        self.signed("project")  # by `deck board token`, say
        self.assertEqual(call("/api/signin/board")[1]["error"], "")

    def test_the_command_line_takes_a_token_on_standard_input_and_says_nothing_of_it(self):
        self.github.scopes[CLASSIC] = ("project",)
        said = io.StringIO()
        with patch("sys.stdout", said), patch("sys.stdin", io.StringIO(CLASSIC + "\n")):
            cli.board_command(cli.parser().parse_args(["board", "token", "--json"]))
        self.assertEqual(json.loads(said.getvalue()), {"ok": True, "private": False})
        self.assertIn(CLASSIC, next(iter(self.keychain.values())))
        # The running deck is told, as another process kept the token.
        board.LISTED.update(at=time.time(), boards=[], repos=sorted(board.repos(self.cfg)))
        revision = events.REVS.get("signin", 0)
        call = self.api()
        self.assertTrue(call("/api/signin/board", "POST", {"changed": True})[1]["signed_in"])
        self.assertGreater(events.REVS["signin"], revision)
        self.assertIsNone(board.LISTED["boards"])
        with patch("sys.stdout", said), patch("sys.stdin", io.StringIO("")):
            cli.board_command(cli.parser().parse_args(["board", "signout", "--json"]))
        self.assertEqual(self.keychain, {})
        self.assert_unseen(said.getvalue(), *self.logged)

    def test_only_a_personal_account_has_the_setup_row_and_doctor_says_whether_it_is_signed_in(self):
        rows = [{"project": "notes, open", "repo": "solo/notes, solo/open", "owner": "solo", "account": "User", "problem": "user_board", "url": ""},
                {"project": "widgets", "repo": "acme/widgets", "owner": "acme", "account": "Organization", "problem": "", "url": ""}]
        answer = {"signed_in": True, "expired": False, "error": "", "install": "", "projects": rows}
        self.cfg["github_app_client_id"] = "Iv23"
        with patch("deck.github.status", return_value={"signed_in": True}), patch("deck.web.access_view", return_value=answer):
            found = [check for check in cli.github_signin(self.cfg) if "user_board" in check["id"]]
            self.assertEqual([(check["id"], check["ok"], check["warn"]) for check in found], [("github-user_board-solo", True, True)])
            self.assertIn("solo is a personal account", found[0]["label"])
            self.assertIn("board signin", found[0]["fix"])
            self.signed("project")
            found = [check for check in cli.github_signin(self.cfg) if "user_board" in check["id"]]
            self.assertEqual([(check["ok"], check.get("warn", False), check["fix"]) for check in found], [(True, False, "")])


if __name__ == "__main__":
    unittest.main()
