"""The named views of a board: kept in a private file in the deck's home, each board's apart, within bounds,
served over the API, and never sent to GitHub."""

import contextlib
import json
import threading
from decimal import Decimal
from unittest.mock import patch

from support import private, unreadable
from test_web import TOKEN, ApiTest

from deck import board, config, events, views, web

STATE = {"version": 1, "area": ["Docs", "Engine"], "group": "epic", "showDone": False, "q": None}


def nested(depth):
    """A state whose lists and objects go `depth` deep, the state itself the first."""
    value = []
    for _ in range(depth - 2):
        value = [value]
    return {"version": 1, "deep": value}


class ViewsTest(ApiTest):
    def setUp(self):
        super().setUp()
        self.widgets()
        self.call = self.api()
        self.file = config.HOME / "views.json"

    def post(self, action, number=1, **sent):
        return self.call("/api/board/views", "POST", {"owner": "acme", "number": number, "action": action, **sent})

    def saved(self, name, number=1, **sent):
        """Save a view, and return its id."""
        code, answer = self.post("save", number, name=name, **{"state": STATE} | sent)
        self.assertEqual(code, 200, answer)
        return answer["id"]

    def listed(self, number=1):
        code, answer = self.call(f"/api/board/views?owner=ACME&number={number}")
        self.assertEqual((code, list(answer)), (200, ["views"]), answer)
        return answer["views"]

    def names(self, number=1):
        return [view["name"] for view in self.listed(number)]

    def refused(self, reason, action, **sent):
        """The call is a 409 that gives `reason`, and the file stays as it was."""
        before = self.file.read_bytes() if self.file.exists() else None
        code, answer = self.post(action, **sent)
        self.assertEqual(code, 409, answer)
        self.assertRegex(answer["error"], reason)
        self.assertEqual(self.file.read_bytes() if self.file.exists() else None, before)

    def test_a_view_is_saved_replaced_renamed_and_deleted(self):
        self.assertEqual(self.listed(), [])
        self.assertFalse(self.file.exists())  # a read writes nothing
        with patch("deck.views.time.time", lambda: 100.0):
            code, answer = self.post("save", name="  Docs work ", state=STATE)
        first = answer["id"]
        self.assertEqual((code, answer), (200, {"id": first, "views": [{"id": first, "name": "Docs work", "state": STATE, "updated": 100.0}]}))
        self.assertEqual(list(answer["views"][0]["state"]), list(STATE))  # its keys in the order they came in
        self.assertTrue(private(self.file))
        second = self.saved("Art")  # a second save in a row keeps the first
        self.assertNotEqual(first, second)
        self.assertEqual(self.names(), ["Docs work", "Art"])
        # Replaced by id, in its place: with its name when none is sent, and with a new one when it is.
        with patch("deck.views.time.time", lambda: 200.0):
            self.assertEqual(self.post("save", id=first, state={"version": 2})[1]["id"], first)
        self.assertEqual(self.listed()[0], {"id": first, "name": "Docs work", "state": {"version": 2}, "updated": 200.0})
        self.post("save", id=first, name="Docs", state={"version": 3})
        self.assertEqual([(view["name"], view["state"]) for view in self.listed()], [("Docs", {"version": 3}), ("Art", STATE)])
        with patch("deck.views.time.time", lambda: 300.0):
            self.assertEqual(self.post("rename", id=first, name="Guides")[1]["id"], first)
        self.assertEqual(self.listed()[0], {"id": first, "name": "Guides", "state": {"version": 3}, "updated": 300.0})
        code, answer = self.post("delete", id=first)
        self.assertEqual((code, answer["id"], [view["id"] for view in answer["views"]]), (200, first, [second]))
        self.post("delete", id=second)
        self.assertEqual((self.listed(), json.loads(self.file.read_text(encoding="utf-8"))), ([], {}))
        # A deleted view does not come back from a window that still shows it.
        for action, sent in (("save", {"state": STATE}), ("rename", {"name": "Back"}), ("delete", {})):
            self.refused("no longer has that view", action, id=first, **sent)

    def test_each_board_has_its_own_views_and_names(self):
        here, there = self.saved("Docs"), self.saved("Docs", number="repo:widgets")
        self.assertEqual((self.names(), self.names("repo:widgets"), self.names(2)), (["Docs"], ["Docs"], []))
        for action, sent in (("save", {"state": STATE}), ("rename", {"name": "Art"}), ("delete", {})):
            self.refused("no longer has that view", action, id=there, **sent)
        self.assertEqual(self.post("delete", id=here)[1]["views"], [])
        self.assertEqual(self.names("repo:widgets"), ["Docs"])

    def test_a_name_another_view_of_the_board_has_is_refused_in_any_case(self):
        self.saved("Docs")
        art = self.saved("Art")
        self.refused("Another view of this board has that name", "save", name="dOCS ", state=STATE)
        self.refused("Another view of this board has that name", "save", id=art, name="docs", state=STATE)
        self.refused("Another view of this board has that name", "rename", id=art, name="DOCS")
        self.assertEqual(self.post("rename", id=art, name="ART")[0], 200)  # its own name is no clash
        self.assertEqual(self.names(), ["Docs", "ART"])

    def test_every_bound_is_kept_at_its_edge(self):
        longest, room = "n" * views.NAME_MOST, views.STATE_MOST - len('{"version":1,"q":""}')
        kept = self.saved(longest, state={"version": 1, "q": "x" * room})
        self.assertEqual(self.post("save", id=kept, state=nested(views.DEPTH_MOST))[0], 200)
        for name in (None, 5, "", "  ", longest + "n", "two\nlines", "a\x00b", "a\u2028b", "\ud800"):
            self.refused("name is one line", "rename", id=kept, name=name)
            self.refused("name is one line", "save", name=name, state=STATE)
        self.refused("name is one line", "save", state=STATE)
        self.refused("bytes of JSON", "save", name="Big", state={"version": 1, "q": "x" * (room + 1)})
        self.refused("objects deep", "save", name="Deep", state=nested(views.DEPTH_MOST + 1))
        for state in (None, [], "text", {}, {"version": "1"}, {"version": True}, {"version": 0}, {"version": 1.5}):
            self.refused("state is an object whose version", "save", name="Odd", state=state)
        for view in (5, "", "../x", ["a"]):
            self.refused("no longer has that view", "delete", id=view)
        self.refused("no longer has that view", "delete")
        for action in (None, "drop", ["save"]):
            self.refused("action is save, rename or delete", action, id=kept)
        for index in range(views.VIEWS_MOST - 1):
            self.saved(f"View {index}")
        self.refused(f"at most {views.VIEWS_MOST} views", "save", name="One more", state=STATE)
        self.assertEqual(self.post("save", id=kept, state=STATE)[0], 200)  # a full board still takes a replacement
        self.saved("Elsewhere", number=2)  # and another board has its own room

    def test_a_state_that_is_not_plain_json_is_refused(self):
        for value in ("NaN", "Infinity", "-Infinity", "1e999"):
            raw = f'{{"owner": "acme", "number": 1, "action": "save", "name": "Odd", "state": {{"version": 1, "x": {value}}}}}'
            code, answer = self.call("/api/board/views", "POST", raw=raw.encode())
            self.assertEqual((code, answer), (409, {"error": "A view's state is plain JSON: NaN and Infinity are not"}), value)
        # Nesting too deep for Python to read at all gets an answer too, not a closed connection.
        code, answer = self.call("/api/board/views", "POST", raw=b'{"state": ' + b"[" * 400_000)
        self.assertEqual((code, answer), (400, {"error": "Send a JSON object"}))
        self.assertFalse(self.file.exists())

    def exact(self, method="GET", body=None):
        """A views call whose answer is read with its numbers as they are written, no float in between."""
        connection = self.connect(self.call.server)
        connection.request(method, "/api/board/views" + ("" if body else "?owner=acme&number=1"),
                           body=body and body.encode(), headers={"Authorization": f"Bearer {TOKEN}"})
        response = connection.getresponse()
        return response.status, json.loads(response.read(), parse_float=Decimal)

    def test_a_number_a_float_cannot_hold_comes_back_as_it_was_sent(self):
        numbers = ["9007199254740993.0", "0.1000000000000000000001", "-1.5e-400", "2.5"]
        sent = [Decimal(number) for number in numbers]
        code, answer = self.exact("POST", '{"owner": "acme", "number": 1, "action": "save", "name": "Docs", '
                                          f'"state": {{"version": 1, "x": [{", ".join(numbers)}]}}}}')
        self.assertEqual((code, answer["views"][0]["state"]["x"]), (200, sent), answer)
        self.assertEqual(self.exact()[1]["views"][0]["state"]["x"], sent)
        self.saved("Art")  # writing the file again keeps them
        self.assertEqual(self.exact()[1]["views"][0]["state"]["x"], sent)

    def test_a_number_too_far_out_to_hold_at_all_is_refused(self):
        code, _ = self.exact("POST", '{"owner": "acme", "number": 1, "action": "save", "name": "Docs", '
                                     '"state": {"version": 1, "x": 1e-99999999999999999999}}')
        self.assertEqual(code, 400)
        self.assertFalse(self.file.exists())

    def test_only_a_board_the_deck_may_read_has_views(self):
        for query in ("", "owner=acme", "owner=acme&number=0", "owner=other&number=1", "owner=acme&number=repo:elsewhere"):
            self.assertEqual(self.call(f"/api/board/views?{query}")[0], 409, query)
        for sent in ({"owner": "other"}, {"owner": None}, {"number": "x"}, {"number": "repo:elsewhere"}):
            self.assertEqual(self.post("save", **{"name": "Docs", "state": STATE} | sent)[0], 409, sent)
        self.assertFalse(self.file.exists())

    def test_a_damaged_file_is_reported_and_never_written_over(self):
        kept = self.saved("Docs")
        good = json.loads(self.file.read_text(encoding="utf-8"))
        view = good["acme/1"][0]
        for damaged in ("", "{", "[]", '{"acme/1": {}}', '{"acme/1": [5]}', "[" * 400_000,
                        json.dumps({"acme/1": [view | {"id": 5}]}), json.dumps({"acme/1": [view | {"name": None}]}),
                        json.dumps({"acme/1": [view | {"state": []}]}), json.dumps({"acme/1": [view | {"updated": "now"}]}),
                        json.dumps({"acme/1": [{"id": kept}]}), json.dumps({"acme/1": [view | {"state": {"version": float("inf")}}]}),
                        json.dumps(good | {"acme/2": None}),  # damage at one board holds every board's views
                        # A key given twice, as a mending by hand can leave it: reading keeps the last alone.
                        f'{{"acme/1": {json.dumps([view])}, "acme/1": []}}',
                        json.dumps(good).replace('"name":', '"name": "Art", "name":')):
            self.file.write_text(damaged, encoding="utf-8")
            code, answer = self.call("/api/board/views?owner=acme&number=1")
            self.assertEqual(code, 409, damaged[:80])
            self.assertIn("views.json could not be read", answer["error"])
            for action, sent in (("save", {"name": "New", "state": STATE}), ("save", {"id": kept, "state": STATE}),
                                 ("rename", {"id": kept, "name": "New"}), ("delete", {"id": kept})):
                self.refused("views.json could not be read", action, **sent)
        self.file.write_bytes(b"\xff\xfe")
        self.refused("views.json could not be read", "save", name="New", state=STATE)
        self.file.write_text(json.dumps(good), encoding="utf-8")
        with unreadable(self.file):
            self.assertIn("views.json could not be read", self.post("save", name="New", state=STATE)[1]["error"])
        self.assertEqual(self.names(), ["Docs"])  # mended, all of it is there

    def test_a_link_that_leads_nowhere_is_not_taken_for_no_file(self):
        # A link to a copy that is away for now: a save must not put a new file in its place.
        config.make_home()
        away = config.HOME / "away.json"
        try:
            self.file.symlink_to(away)
        except OSError as error:  # Windows without the right to make links
            self.skipTest(f"no symbolic link here: {error}")
        for action, sent in ((None, None), ("save", {"name": "Docs", "state": STATE})):
            code, answer = self.post(action, **sent) if action else self.call("/api/board/views?owner=acme&number=1")
            self.assertEqual(code, 409, answer)
            self.assertIn("views.json could not be read", answer["error"])
        self.assertTrue(self.file.is_symlink())
        self.assertFalse(away.exists())

    def test_a_save_the_disk_refuses_says_so_and_keeps_what_was_there(self):
        self.saved("Docs")
        revision = events.REVS["board:acme/1"]
        with patch("deck.config.write_private", side_effect=OSError(28, "No space left on device")):
            self.refused("views.json could not be written: .*No space left", "save", name="Art", state=STATE)
        self.assertEqual((self.names(), events.REVS["board:acme/1"]), (["Docs"], revision))

    def test_views_saved_at_the_same_time_are_all_kept(self):
        start = threading.Barrier(8)

        def save(index):
            start.wait()
            views.save("acme/1", f"View {index}", STATE)
        threads = [threading.Thread(target=save, args=(index,)) for index in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(self.names()), [f"View {index}" for index in range(8)])

    def test_two_decks_on_one_home_keep_each_others_views(self):
        # Two processes share no LOCK: only what both take in the home keeps the second from reading the file before
        # the first has written it.
        read, second_saved = threading.Event(), threading.Event()
        load = views.load

        def slow_load():
            found = load()
            if threading.current_thread() is first:
                read.set()
                second_saved.wait(0.5)  # it never gets there while the first holds the file
            return found

        def save_second():
            views.save("acme/1", "Art", STATE)
            second_saved.set()
        first = threading.Thread(target=views.save, args=("acme/1", "Docs", STATE))
        second = threading.Thread(target=save_second)
        with patch("deck.views.LOCK", contextlib.nullcontext()), patch("deck.views.load", slow_load):
            first.start()
            self.assertTrue(read.wait(10))
            second.start()
            first.join()
            second.join()
        self.assertEqual(self.names(), ["Docs", "Art"])

    def test_a_change_is_an_event_of_its_own_board_alone(self):
        view = self.saved("Docs")
        for action, sent in (("save", {"id": view, "state": STATE}), ("rename", {"id": view, "name": "Art"}), ("delete", {"id": view})):
            before = events.revisions()
            self.assertEqual(self.post(action, **sent)[0], 200)
            self.assertEqual(events.wait(before, 0), {"board:acme/1": before["board:acme/1"] + 1})
        before = events.revisions()
        self.refused("no longer has that view", "delete", id=view)
        self.listed()
        self.assertEqual(events.wait(before, 0), {})

    def test_views_outlive_a_board_that_leaves_the_list_and_a_removed_project(self):
        self.saved("Docs")
        self.assertEqual(self.call("/api/board?owner=acme&number=1")[0], 200)
        self.assertTrue(board.disk("acme/1").exists())
        before = self.file.read_bytes()
        board.forget_gone(set(), board.moment())
        board.forget(["acme/1"])
        self.assertFalse(board.disk("acme/1").exists())  # the rows go, the views do not
        self.assertEqual(self.names(), ["Docs"])
        project = self.cfg["projects"].pop("widgets")
        self.assertEqual(self.call("/api/board/views?owner=acme&number=1")[0], 409)
        self.assertEqual(self.file.read_bytes(), before)
        self.cfg["projects"]["widgets"] = project
        self.assertEqual(self.names(), ["Docs"])

    def test_nothing_of_a_view_goes_to_github_or_the_log(self):
        view = self.saved("Secret plan", state={"version": 1, "q": "Secret words"})
        self.post("save", id=view, name="Secret plan", state={"version": 1, "q": "Secret words"})
        self.refused("has that name", "save", name="Secret plan", state=STATE)
        self.post("rename", id=view, name="Secret name")
        self.listed()
        self.assertEqual((self.github.calls, self.fake.gh, self.fake.api), ([], [], []))  # no request at all
        self.assertEqual(self.call("/api/board?owner=acme&number=1")[0], 200)
        self.post("delete", id=view)
        self.assertTrue(self.github.calls)
        self.assertNotIn("Secret", repr((self.github.calls, self.fake.gh, self.fake.api, self.logged)))

    def test_a_stopping_deck_saves_nothing(self):
        web.SHUTTING.set()
        self.refused("The deck is stopping", "save", name="Docs", state=STATE)
