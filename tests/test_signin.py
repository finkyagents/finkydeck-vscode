"""Signing in to GitHub with the account's own App's device flow, against a local double of GitHub's sign-in and a
Keychain kept in memory: start and poll, sign in, restart, refresh, two refreshes at once, a failed refresh, a
sign-in per deck home, sign-out reaching a client, `deck signin` and `deck signout`, the API's sign-in calls, and no
token in state, logs, answers or files."""

import ast
import contextlib
import http.client
import io
import json
import os
import re
import subprocess
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from support import ROOT, DeckTest, command_line
from test_github import BASE as API
from test_github import Double
from test_web import ApiTest

from deck import board_signin, config, events, github, system, tools, web

cli = command_line()

BASE = "https://login.example.test"
CLIENT = "Iv23testclient"
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
ACCESS, REFRESH, NEW, NEWER = ("".join(("gh", kind, "_", word * 6)) for kind, word in
                               (("u", "Access"), ("r", "Refresh"), ("u", "Renewed"), ("r", "Renewed")))
DEVICE = "".join(("device", "c0de" * 8))
STARTED = (200, {"device_code": DEVICE, "user_code": "ABCD-1234", "verification_uri": "https://github.com/login/device",
                 "expires_in": 900, "interval": 1}, {})
SIGNED = (200, {"access_token": ACCESS, "expires_in": 28800, "refresh_token": REFRESH,
                "refresh_token_expires_in": 15897600, "token_type": "bearer", "scope": ""}, {})
RENEWED = (200, {"access_token": NEW, "expires_in": 28800, "refresh_token": NEWER,
                 "refresh_token_expires_in": 15897600}, {})


def oauth_error(code):
    return 200, {"error": code, "error_description": f"{code} for {DEVICE}"}, {}


class Cut(urllib.request.HTTPSHandler):
    """GitHub's sign-in answering 400 with a body the connection cuts short."""

    def https_open(self, req):
        class Body(io.BytesIO):
            def read(self, *args):
                raise http.client.IncompleteRead(b"{", 10)
        raise urllib.error.HTTPError(req.full_url, 400, "Bad Request", None, Body())  # type: ignore[arg-type]


def waiting(interval=0):
    return github.Device(DEVICE, "ABCD-1234", "https://github.com/login/device", time.time() + 900, interval)


class Keychain(unittest.TestCase):
    """A test whose login Keychain is a dict, (service, account) -> secret, and whose sign-in is a Double."""

    def fake_keychain(self):
        self.keychain = {}
        for name, stand_in in (("keychain_read", lambda *key, **_: self.keychain.get(key)),
                               ("keychain_write", lambda service, account, secret: self.keychain.update(
                                   {(service, account): secret})),
                               ("keychain_delete", lambda *key: self.keychain.pop(key, None))):
            patcher = patch(f"deck.system.{name}", stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def flow(self, *answers):
        double = Double(*answers)
        return github.DeviceFlow(CLIENT, BASE, handlers=(double,)), double


class SignInTest(Keychain, DeckTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()

    def lapsing(self):
        """Keep a pair whose access token lapses within the margin, as eight hours after a sign-in."""
        github.sign_in(github.Pair(ACCESS, time.time() + 10, REFRESH, time.time() + 3600))

    def test_the_device_flow_polls_through_pending_and_slow_down_and_sends_no_secret(self):
        flow, double = self.flow(STARTED, oauth_error("authorization_pending"), oauth_error("slow_down"), SIGNED)
        device = flow.start()
        self.assertEqual((device.code, device.user_code, device.uri, device.interval),
                         (DEVICE, "ABCD-1234", "https://github.com/login/device", 1))
        waited = []
        pair = flow.poll(device, lambda seconds: waited.append(seconds))
        self.assertEqual((pair.access, pair.refresh, waited), (ACCESS, REFRESH, [1, 1, 6]))
        self.assertAlmostEqual(pair.expires or 0, time.time() + 28800, delta=5)
        self.assertEqual([seen["path"] for seen in double.seen], ["/login/device/code", *["/login/oauth/access_token"] * 3])
        self.assertEqual(double.seen[0]["body"], {"client_id": CLIENT})
        self.assertEqual(double.seen[1]["body"], {"client_id": CLIENT, "device_code": DEVICE, "grant_type": github.DEVICE_GRANT})
        self.assertEqual({seen["headers"]["Accept"] for seen in double.seen}, {"application/json"})

    def test_a_denied_lapsed_or_stopped_sign_in_is_a_hold_without_the_code(self):
        flow, _ = self.flow(STARTED, oauth_error("access_denied"))
        device = flow.start()
        with self.assertRaises(github.Denied) as caught:
            flow.poll(device, lambda seconds: False)
        self.assertEqual(caught.exception.code, "access_denied")
        self.assertNotIn(DEVICE, str(caught.exception))
        with self.assertRaisesRegex(tools.Hold, "lapsed"):
            flow.poll(device._replace(expires=time.time() - 1), lambda seconds: False)
        with self.assertRaises(tools.Stopping):
            flow.poll(device, lambda seconds: True)
        with self.assertRaisesRegex(tools.Hold, "set github_app_client_id in config.toml"):
            github.DeviceFlow("")
        with self.assertRaisesRegex(tools.Hold, "no code to enter"):
            self.flow((200, {"device_code": DEVICE, "user_code": "A", "verification_uri": "http://x"}, {}))[0].start()

    def test_sign_in_then_restart_reads_the_keychain_and_a_lapsing_token_is_refreshed(self):
        flow, double = self.flow(STARTED, SIGNED)
        github.sign_in(flow.poll(flow.start(), lambda seconds: False))
        api = Double((200, {"login": "octocat"}, {}))
        # A restart: a new provider and client, which read the Keychain and call no sign-in endpoint.
        github.Client(github.DeviceToken(CLIENT), "https://api.example.test", handlers=(api,)).rest("GET", "/user")
        self.assertEqual(api.seen[0]["headers"]["Authorization"], f"Bearer {ACCESS}")
        self.assertEqual(github.status()["signed_in"], True)
        self.lapsing()
        renewing, double = self.flow(RENEWED)
        self.assertEqual(github.DeviceToken(CLIENT, renewing).token().value, NEW)
        self.assertEqual(double.seen[0]["body"], {"client_id": CLIENT, "grant_type": "refresh_token", "refresh_token": REFRESH})
        self.assertEqual((github.stored().access, github.stored().refresh), (NEW, NEWER))

    def test_every_failed_refresh_drops_both_tokens(self):
        for failure in ((), ((200, b"<html>", {}),), ((200, {"access_token": ""}, {}),), (oauth_error("bad_refresh_token"),)):
            self.lapsing()
            with self.assertRaisesRegex(tools.Hold, "dropped; sign in with") as caught:
                github.DeviceToken(CLIENT, self.flow(*failure)[0]).token()
            self.assertNotIn(REFRESH, str(caught.exception))
            self.assertEqual((self.keychain, github.status()["signed_in"]), ({}, False))
        self.lapsing()
        with self.assertRaisesRegex(tools.Hold, "Could not reach GitHub to sign in.*dropped"):
            github.DeviceToken(CLIENT, github.DeviceFlow(CLIENT, BASE, handlers=(Cut(),))).token()
        with self.assertRaisesRegex(tools.Hold, "not signed in"):
            github.DeviceToken(CLIENT).token()

    def test_each_deck_home_keeps_its_own_sign_in_so_one_lock_guards_each_refresh_token(self):
        self.lapsing()
        with patch("deck.config.HOME", Path(self.temp.name) / "other"):
            self.assertFalse(github.status()["signed_in"])
            with self.assertRaisesRegex(tools.Hold, "not signed in"):
                github.DeviceToken(CLIENT, self.flow()[0]).token()
            github.sign_in(github.Pair(NEW, None, None, None))
        self.assertEqual((len(self.keychain), github.stored().access), (2, ACCESS))

    def test_a_client_stops_sending_a_token_once_signed_out_and_sends_the_next_sign_in(self):
        github.sign_in(github.Pair(ACCESS, None, None, None))  # a token that does not lapse
        api = Double((200, {}, {}), (200, {}, {}))
        made = github.Client(github.DeviceToken(CLIENT), "https://api.example.test", handlers=(api,))
        made.rest("GET", "/user")
        github.sign_out()
        with self.assertRaisesRegex(tools.Hold, "not signed in"):
            made.rest("GET", "/user")
        github.sign_in(github.Pair(NEW, None, None, None))
        made.rest("GET", "/user")
        self.assertEqual([seen["headers"]["Authorization"] for seen in api.seen], [f"Bearer {ACCESS}", f"Bearer {NEW}"])

    def test_the_sign_in_status_never_shows_a_sign_in_with_the_code_it_was_waiting_for(self):
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')  # tokens are kept for the App config.toml names
        device, flow = waiting(), self.flow(SIGNED)[0]
        worker, status = threading.Thread(target=web.finish_signin, args=(flow, device)), github.status

        def racing():  # the sign-in finishes while the answer is being put together
            worker.start()
            worker.join(0.5)
            return status()
        with patch.object(web, "SIGNIN", web.SignIn()):
            web.SIGNIN.device = device
            with patch("deck.github.status", racing):
                seen = web.signin_view()
            worker.join(10)
            self.assertEqual((web.signin_view()["signed_in"], web.SIGNIN.device), (True, None))
        self.assertFalse(seen["signed_in"] and seen["pending"], seen)

    def test_an_answer_cut_short_ends_the_api_sign_in_with_its_reason_and_no_code(self):
        device = waiting()
        with patch.object(web, "SIGNIN", web.SignIn()):
            web.SIGNIN.device = device
            web.finish_signin(github.DeviceFlow(CLIENT, BASE, handlers=(Cut(),)), device)
            self.assertIsNone(web.SIGNIN.device)
            self.assertRegex(web.SIGNIN.error, "^Could not reach GitHub to sign in")
            self.assertIsNone(web.signin_view()["pending"])

    def test_a_failed_sign_in_s_reason_outlives_a_restart_without_code_or_token_until_one_starts_or_is_kept(self):
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')
        said = f"{DEVICE} for ABCD-1234 gave {ACCESS} and {REFRESH} \ud800"

        def failing(pair, client_id):
            raise tools.Hold(f"{pair.access} {pair.refresh}: {said}")
        for answer, kept in ((SIGNED, failing), ((200, {"error": "access_denied", "error_description": said}, {}), web.keep_signin)):
            with patch.object(web, "SIGNIN", web.SignIn()):
                web.SIGNIN.device = device = waiting()
                web.finish_signin(self.flow(answer)[0], device, kept)
            with patch.object(web, "SIGNIN", web.SignIn()):  # a restart
                self.assertRegex(web.signin_view()["error"], "redacted")
            file, = config.HOME.glob("signin*")
            self.assertTrue(system.user_alone(file) if system.WINDOWS else file.stat().st_mode & 0o777 == 0o600)
            for secret in (DEVICE, "ABCD-1234", ACCESS, REFRESH):
                self.assertNotIn(secret, file.read_text(encoding="utf-8"))
        starting, _ = self.flow(STARTED)
        with patch.object(web, "SIGNIN", web.SignIn()), patch("deck.github.DeviceFlow", lambda _: starting), \
                patch("deck.web.finish_signin"):
            self.assertEqual(web.start_signin({"github_app_client_id": CLIENT}, {})["error"], "")
        with patch.object(web, "SIGNIN", web.SignIn()):
            self.assertEqual(web.signin_view()["error"], "")
            web.SIGNIN.error = "GitHub's sign-in refused it"
            github.sign_in(github.Pair(ACCESS, None, None, None), CLIENT)  # by `deck signin`, say
            self.assertEqual(web.signin_view()["error"], "")

    def test_a_sign_in_the_deck_s_stop_cut_short_says_so_after_the_restart(self):
        with patch.object(web, "SIGNIN", web.SignIn()):
            web.SIGNIN.device = device = waiting()
            with patch.object(tools.STOPPING, "wait", return_value=True):
                web.finish_signin(self.flow()[0], device)
        with patch.object(web, "SIGNIN", web.SignIn()):
            self.assertEqual(web.signin_view()["error"], "The deck stopped before the code was entered")

    def test_a_home_that_takes_no_file_ends_the_sign_in_all_the_same(self):
        with patch.object(web, "SIGNIN", web.SignIn()), patch("deck.config.write_private", side_effect=OSError("disk full")), \
                patch("sys.stderr", io.StringIO()) as said:
            web.SIGNIN.device = device = waiting()
            revision = events.REVS.get("signin", 0)
            web.finish_signin(github.DeviceFlow(CLIENT, BASE, handlers=(Cut(),)), device)
            self.assertEqual((web.SIGNIN.device, events.REVS["signin"]), (None, revision + 1))
            # While the deck runs it still says why, and no longer once the next sign-in starts.
            self.assertRegex(web.signin_view()["error"], "^Could not reach GitHub to sign in")
            starting, _ = self.flow(STARTED)
            with patch("deck.github.DeviceFlow", lambda _: starting), patch("deck.web.finish_signin"):
                self.assertEqual(web.start_signin({"github_app_client_id": CLIENT}, {})["error"], "")
        self.assertIn("disk full", said.getvalue())

    def test_a_sign_in_github_gives_no_code_for_keeps_why_and_still_refuses_the_call(self):
        cfg = {"github_app_client_id": CLIENT, "github_oauth_client_id": CLIENT}
        for name, kind, start, view, flow in (
                ("SIGNIN", web.SignIn, web.start_signin, web.signin_view, "deck.github.DeviceFlow"),
                ("BOARD_SIGNIN", web.BoardSignIn, web.start_board_signin, web.board_signin_view, "deck.board_signin.flow")):
            for made, said in ((self.flow((200, {"error": "device_flow_disabled"}, {}))[0], "device_flow_disabled"),
                               (github.DeviceFlow(CLIENT, BASE, handlers=(Cut(),)), "Could not reach GitHub")):
                with self.subTest(name=name, said=said), patch.object(web, name, kind()), patch(flow, return_value=made):
                    getattr(web, name).error = "an older reason"
                    revision = events.REVS.get("signin", 0)
                    with self.assertRaisesRegex(tools.Hold, said):
                        start(cfg, {})
                    self.assertEqual(events.REVS.get("signin", 0), revision + 1)
                    setattr(web, name, kind())  # a restart
                    self.assertRegex(view(cfg)["error"], said)

    def test_a_denial_that_echoes_the_code_across_the_cut_keeps_no_part_of_it(self):
        for code in ("ABCD-1234", DEVICE):
            for before in range(github.DETAIL_MOST - 80, github.DETAIL_MOST):
                said = "x" * before + code
                answer = (200, {"error": "access_denied", "error_description": said}, {})
                with patch.object(web, "SIGNIN", web.SignIn()):
                    web.SIGNIN.device = device = waiting()
                    web.finish_signin(self.flow(answer)[0], device)
                kept = github.failure(github.FAILED)
                self.assertIn("access_denied", kept)
                self.assertNotIn(code[:4], kept, before)

    def test_a_deck_that_stops_keeps_why_a_sign_in_ended_without_waiting_for_its_thread(self):
        self.addCleanup(tools.STOPPING.clear)
        self.addCleanup(events.reopen)
        config.HOME.mkdir(parents=True, exist_ok=True)
        cfg, server = config.load({}), MagicMock(server_port=0)
        server.__enter__.return_value = server
        said = io.StringIO()
        with patch.object(web, "SIGNIN", web.SignIn()), patch.object(web, "BOARD_SIGNIN", web.BoardSignIn()), \
                patch("deck.web.DeckServer", return_value=server), patch("deck.web.shutil.which", lambda name: f"/bin/{name}"), \
                patch("deck.system.program", lambda name: f"/bin/{name}"), \
                patch("deck.web.loop"), patch("deck.web.limits_loop"), patch("deck.board.board_loop"), patch("deck.keep.loop"), \
                patch("deck.notify.loop"), \
                patch("deck.tools.reap", return_value=[]), patch("deck.web.signal.signal"), contextlib.redirect_stdout(said):
            web.SIGNIN.device = web.BOARD_SIGNIN.device = waiting()  # each one's thread never gets to run again
            web.serving(cfg, 0)
        with patch.object(web, "SIGNIN", web.SignIn()), patch.object(web, "BOARD_SIGNIN", web.BoardSignIn()):  # a restart
            self.assertEqual({view["error"] for view in (web.signin_view(), web.board_signin_view(cfg))},
                             {"The deck stopped before the code was entered"})

    def test_a_stop_while_another_scope_s_request_waits_for_github_keeps_why_the_first_code_ended(self):
        self.addCleanup(tools.STOPPING.clear)
        cfg, asked, answered = {"github_oauth_client_id": CLIENT}, threading.Event(), threading.Event()
        in_time = []  # whether each request still waited while the deck answered and stopped
        self.addCleanup(answered.set)

        def slow(answer):
            asked.set()
            in_time.append(answered.wait(5))
            return answer
        for answer in (STARTED, (200, {"error": "device_flow_disabled"}, {})):
            tools.STOPPING.clear()
            asked.clear()
            answered.clear()
            in_time.clear()
            refused, flow = [], self.flow(lambda said=answer: slow(said))[0]

            def widen(refused=refused):
                try:
                    web.start_board_signin(cfg, {"private": True})
                except tools.Hold as problem:
                    refused.append(str(problem))
            with self.subTest(answer=answer), patch.object(web, "BOARD_SIGNIN", web.BoardSignIn()), \
                    patch("deck.board_signin.flow", return_value=flow):
                web.BOARD_SIGNIN.device = waiting()
                other = threading.Thread(target=widen, daemon=True)
                other.start()
                self.assertTrue(asked.wait(10))
                self.assertEqual(web.board_signin_view(cfg)["pending"]["user_code"], "ABCD-1234")  # still answered
                tools.STOPPING.set()
                web.BOARD_SIGNIN.interrupt()
                self.assertEqual(github.failure(board_signin.FAILED), web.INTERRUPTED)
                answered.set()  # GitHub's answer comes before the process is gone
                other.join(10)
                self.assertEqual((len(refused), web.BOARD_SIGNIN.device, in_time), (1, None, [True]))
                self.assertEqual(github.failure(board_signin.FAILED), web.INTERRUPTED)
            github.keep_failure(board_signin.FAILED, "")

    def test_a_reason_the_home_did_not_take_goes_once_another_process_keeps_a_sign_in(self):
        sign_ins = (("SIGNIN", web.SignIn, web.signin_view, lambda: github.sign_in(github.Pair(ACCESS, None, None, None))),
                    ("BOARD_SIGNIN", web.BoardSignIn, lambda: web.board_signin_view({}),
                     lambda: board_signin.keep(board_signin.Kept(ACCESS, None, None, None, ["project"], CLIENT))))
        for name, kind, view, keep in sign_ins:
            for before in (False, True):  # signed in already, or not
                with self.subTest(name=name, before=before), patch.object(web, name, kind()), patch("sys.stderr", io.StringIO()):
                    self.keychain.clear()
                    if before:
                        github.sign_in(github.Pair(NEW, None, None, None))
                        board_signin.keep(board_signin.Kept(NEW, None, None, None, ["project"], CLIENT))
                    with patch("deck.config.write_private", side_effect=OSError("disk full")):
                        getattr(web, name).error = "GitHub's sign-in refused it"
                    self.assertEqual([view()["error"], view()["error"]], ["GitHub's sign-in refused it"] * 2)
                    keep()
                    self.assertEqual((view()["signed_in"], view()["error"]), (True, ""))

    def test_a_reason_is_said_while_the_keychain_cannot_be_read_as_the_home_takes_no_file(self):
        with patch.object(web, "SIGNIN", web.SignIn()), patch("sys.stderr", io.StringIO()), \
                patch("deck.config.write_private", side_effect=OSError("disk full")), \
                patch("deck.system.keychain_read", side_effect=OSError("locked")):
            web.SIGNIN.device = device = waiting()
            web.finish_signin(github.DeviceFlow(CLIENT, BASE, handlers=(Cut(),)), device)
            self.assertIsNone(web.SIGNIN.device)
            self.assertRegex(web.SIGNIN.error, "^Could not reach GitHub to sign in")

    def test_a_reason_the_home_did_not_take_outlives_a_keychain_that_cannot_be_read_for_a_while(self):
        locked = patch("deck.system.keychain_read", side_effect=OSError("locked"))
        sign_ins = (("SIGNIN", web.SignIn, web.signin_view, lambda token: github.sign_in(github.Pair(token, None, None, None))),
                    ("BOARD_SIGNIN", web.BoardSignIn, lambda: web.board_signin_view({}),
                     lambda token: board_signin.keep(board_signin.Kept(token, None, None, None, ["project"], CLIENT))))
        for name, kind, view, keep in sign_ins:
            for signed in (False, True):
                for unread_at_first in (False, True):  # whether the Keychain could be read as the sign-in failed
                    with self.subTest(name=name, signed=signed, unread_at_first=unread_at_first), \
                            patch.object(web, name, kind()), patch("sys.stderr", io.StringIO()):
                        self.keychain.clear()
                        if signed:
                            keep(NEW)
                        with patch("deck.config.write_private", side_effect=OSError("disk full")), \
                                locked if unread_at_first else contextlib.nullcontext():
                            getattr(web, name).error = "GitHub's sign-in refused it"
                        with locked, self.assertRaisesRegex(tools.Hold, "locked"):
                            view()
                        self.assertEqual([view()["error"], view()["error"]], ["GitHub's sign-in refused it"] * 2)
                        keep(ACCESS)
                        self.assertEqual((view()["signed_in"], view()["error"]), (True, ""))

    def test_a_token_github_refuses_early_is_refreshed_on_the_next_call(self):
        github.sign_in(github.Pair(ACCESS, time.time() + 28800, REFRESH, time.time() + 3600))
        api = Double((401, {"message": "Bad credentials"}, {}), (200, {}, {}))
        renewing, login = self.flow(RENEWED)
        made = github.Client(github.DeviceToken(CLIENT, renewing), "https://api.example.test", handlers=(api,))
        with self.assertRaises(github.Refused):
            made.rest("GET", "/user")
        made.rest("GET", "/user")
        self.assertEqual([seen["headers"]["Authorization"] for seen in api.seen], [f"Bearer {ACCESS}", f"Bearer {NEW}"])
        self.assertEqual((len(login.seen), github.stored().refresh), (1, NEWER))
        github.DeviceToken(CLIENT).refused(ACCESS)  # one another process replaced since: left as it is
        self.assertEqual(github.stored().access, NEW)
        self.assertEqual(github.DeviceToken(CLIENT).token().value, NEW)

    def test_the_deck_client_goes_as_the_sign_in_and_refreshes_it_with_the_app_config_names_then(self):
        github.client.cache_clear()
        self.addCleanup(github.client.cache_clear)
        with self.assertRaisesRegex(tools.Hold, f"not signed in to GitHub; sign in with: {system.deck_line('signin')}"):
            github.client().token()
        github.sign_in(github.Pair(ACCESS, None, None, None))
        self.assertEqual(github.client().token(), ACCESS)
        self.lapsing()
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')  # set after the client was made
        renewing, double = self.flow(RENEWED)
        with patch("deck.github.DeviceFlow", lambda client_id: client_id == CLIENT and renewing):
            self.assertEqual(github.client().token(), NEW)
        self.assertEqual(double.seen[0]["body"], {"client_id": CLIENT, "grant_type": "refresh_token", "refresh_token": REFRESH})

    def test_two_refreshes_at_once_rotate_the_pair_once(self):
        self.lapsing()

        def slow():  # GitHub takes its time, so the second refresh comes while the first waits
            time.sleep(0.3)
            return RENEWED
        flow, double = self.flow(slow)  # one answer: a second refresh would find GitHub out of reach
        got = []
        threads = [threading.Thread(target=lambda: got.append(github.DeviceToken(CLIENT, flow).token().value)) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertEqual((got, len(double.seen)), ([NEW, NEW], 1))

    def test_doctor_lists_the_client_id_then_the_sign_in_as_setup_steps(self):
        def steps():
            with patch("deck.__main__.shutil.which", lambda name: None):
                return {item["id"]: (item["ok"], item.get("warn", False), item["fix"])
                        for item in cli.doctor()["checks"] if item["id"].startswith("github-")}
        self.write_config("")
        # With no App, the client id row says there is none yet, and the sign-in waits for it.
        self.assertEqual(steps(), {"github-app": (True, True, system.deck_line("app create [--org ORG]")),
                                   "github-signin": (True, True, "create the GitHub App first")})
        self.assertTrue(next(item for item in cli.doctor()["checks"] if item["id"] == "github-app")["label"]
                        .startswith("No GitHub App yet: "))
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')
        self.assertEqual(steps(), {"github-app": (True, False, ""), "github-signin": (True, True, system.deck_line("signin"))})
        self.lapsing()
        checked = {"signed_in": True, "expired": False, "error": "", "install": "", "projects": []}
        with patch("deck.web.access_view", return_value=checked):  # signed in, doctor checks the App's access too
            self.assertEqual(steps()["github-signin"], (True, False, ""))

    def test_deck_signin_shows_the_code_keeps_the_tokens_and_signout_drops_them(self):
        flow, _ = self.flow(STARTED, SIGNED)
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')
        said = io.StringIO()
        with patch("deck.github.DeviceFlow", lambda client_id: client_id == CLIENT and flow), contextlib.redirect_stdout(said):
            for args in (["signin"], ["signin", "--status"], ["signout"], ["signin", "--status"]):
                with patch("sys.argv", ["deck", *args]):
                    cli.main()
        lines = said.getvalue().splitlines()
        self.assertEqual(lines[0], "Open https://github.com/login/device and enter the code ABCD-1234. Waiting for GitHub...")
        self.assertRegex(lines[2], r"^Signed in to GitHub, renewed until 20\d\d-")
        self.assertEqual(lines[-1], f"Not signed in to GitHub; {github.SIGN_IN}")
        self.assertEqual(self.keychain, {})
        for secret in (ACCESS, REFRESH, DEVICE):
            self.assertNotIn(secret, said.getvalue())


class StoreNameTest(Keychain, DeckTest):
    """The deck's texts about what it keeps name Credential Manager on Windows and the Keychain on macOS."""

    def setUp(self):
        super().setUp()
        self.fake_keychain()

    def texts(self):
        """What the sign-in's commands, their help and their refusals say."""
        said = io.StringIO()
        with contextlib.redirect_stdout(said):
            for line in (["signin", "-h"], ["board", "-h"], ["app", "-h"], ["-h"]):
                with contextlib.suppress(SystemExit):
                    cli.parser().parse_args(line)
            cli.signout_command(None)
            cli.board_command(cli.parser().parse_args(["board", "signout"]))
            with patch("deck.board_signin.pasted", lambda _: board_signin.Kept(ACCESS, None, None, None, ["project"], "")), \
                    patch("sys.stdin", io.StringIO("")):
                cli.board_command(cli.parser().parse_args(["board", "token"]))
            with patch("deck.github.store_app_key"), patch("sys.stdin", io.StringIO("")):
                cli.app_key_command(cli.parser().parse_args(["app-key", "7"]))
        found = [" ".join(said.getvalue().split())]
        self.keychain[github.item()] = "{}"
        for refused in (github.stored, lambda: github.keychain_key("7")):
            with self.assertRaises(tools.Hold) as caught:
                refused()
            found.append(str(caught.exception))
        return found

    def test_each_text_names_the_store_of_the_platform_it_is_on(self):
        for windows, named, other in ((True, "Credential Manager", "Keychain"), (False, "Keychain", "Credential Manager")):
            with self.subTest(windows=windows), patch.object(system, "WINDOWS", windows), \
                    patch("deck.config.write_private"), patch("deck.github.locked", contextlib.nullcontext):
                for text in self.texts():
                    self.assertIn(named, text)
                    self.assertNotIn(other, text)

    def test_no_text_outside_the_one_place_names_a_store(self):
        for file in Path(ROOT, "deck").glob("*.py"):
            tree = ast.parse(file.read_text(encoding="utf-8"))
            docs = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Expr)}
            named = [node.value for node in ast.walk(tree) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                     and id(node) not in docs and re.search("Keychain|Credential Manager", node.value)]
            if file.name == "system.py":  # the one place, and what `security` or Windows itself refused
                continue
            # Copilot keeps its own sign-in, which this deck only looks for.
            self.assertEqual([text for text in named if "Copilot" not in text and "Library/" not in text], [], file.name)


@patch.object(system, "WINDOWS", False)  # the macOS path, through `security`
class KeychainTest(unittest.TestCase):
    def test_the_keychain_gets_the_secret_on_standard_input_never_on_a_command_line(self):
        def run(args, **options):
            calls.append((args, options.get("input")))
            return subprocess.CompletedProcess(args, codes.pop(0), stdout=f"{ACCESS}\n", stderr="denied")
        calls, codes = [], [0, 0, 44, 0, 44, 1]
        with patch("deck.system.subprocess.run", run):
            system.keychain_write("finkydeck.github", "github.com", ACCESS)
            self.assertEqual(system.keychain_read("finkydeck.github", "github.com"), ACCESS)
            self.assertIsNone(system.keychain_read("finkydeck.github", "github.com"))
            system.keychain_delete("finkydeck.github", "github.com")
            system.keychain_delete("finkydeck.github", "github.com")
            with self.assertRaisesRegex(OSError, "denied"):
                system.keychain_write("finkydeck.github", "github.com", ACCESS)
            with self.assertRaises(ValueError):
                system.keychain_write("two words", "github.com", ACCESS)
        self.assertTrue(all(ACCESS not in " ".join(args) for args, _ in calls))
        self.assertEqual(calls[0], (["security", "-i"], "add-generic-password -U -s finkydeck.github -a github.com "
                                                        f"-X {ACCESS.encode().hex()}\n"))


    def test_a_secret_is_written_only_when_its_line_fits_what_security_reads_and_its_hex_never_shows(self):
        # `security -i` reads each line into 4096 bytes: a longer one is cut, the cut secret stored, and the rest
        # run as a command of its own, whose error repeats it.
        def run(args, **options):
            lines.append(options["input"])
            return subprocess.CompletedProcess(args, 0, stdout="", stderr="")
        lines, refused = [], None
        with patch("deck.system.subprocess.run", run):
            for size in range(1990, 2040):
                try:
                    system.keychain_write("finkydeck.github-app", "123456", "k" * size)
                except OSError as error:
                    self.assertNotIn("6b6b6b6b", str(error))
                    refused = size
                    break
        self.assertIsNotNone(refused)
        self.assertGreater(len(lines), 0)
        self.assertEqual(len(lines), refused - 1990)
        self.assertTrue(all(line.endswith("\n") and len(line.encode()) < 4096 for line in lines))
        self.assertGreaterEqual(len(lines[-1].encode()), 4090)  # no secret refused that would have fit
        hexed = ACCESS.encode().hex()
        said = f'security: unknown command "{hexed[10:50]}"\nadd-generic-password: returned 1'
        with (patch("deck.system.subprocess.run", return_value=subprocess.CompletedProcess([], 1, stdout="", stderr=said)),
              self.assertRaisesRegex(OSError, "returned 1") as caught):
            system.keychain_write("finkydeck.github", "github.com", ACCESS)
        self.assertNotIn(hexed[10:30], str(caught.exception))

class SignInApiTest(Keychain, ApiTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()
        patcher = patch.object(web, "SIGNIN", web.SignIn())  # the sign-in under way is the process's own
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_api_signs_in_and_out_and_no_token_reaches_state_logs_answers_or_files(self):
        call = self.api()
        code, refused = call("/api/signin", "POST", {})
        self.assertEqual((code, refused["error"]), (409, "Name the GitHub App to sign in with: set github_app_client_id in config.toml"))
        call.server.cfg["github_app_client_id"] = CLIENT
        self.write_config(f'github_app_client_id = "{CLIENT}"\n')
        flow, _ = self.flow(STARTED, SIGNED)
        patcher = patch("deck.github.DeviceFlow", lambda client_id: client_id == CLIENT and flow)
        patcher.start()
        self.addCleanup(patcher.stop)
        answers = [call("/api/signin"), call("/api/signin", "POST", {})]
        self.assertEqual(answers[1][1]["pending"]["user_code"], "ABCD-1234")
        for _ in range(50):
            answers.append(call("/api/signin"))
            if answers[-1][1]["signed_in"]:
                break
            time.sleep(0.1)
        self.assertEqual((answers[-1][1]["signed_in"], answers[-1][1]["pending"]), (True, None))
        answers += [call("/api/state"), call("/api/signout", "POST", {})]
        self.assertEqual({code for code, _ in answers}, {200})
        self.assertEqual((answers[-1][1]["signed_in"], self.keychain), (False, {}))
        seen = [json.dumps(answers), *self.logged]
        for folder in (self.temp.name, ROOT):
            for where, folders, files in os.walk(folder):
                folders[:] = [name for name in folders if name not in (".git", "node_modules", ".venv", "__pycache__")]
                seen += [Path(where, name).read_bytes().decode(errors="replace") for name in files]
        for secret in (ACCESS, REFRESH, DEVICE):
            self.assertFalse(any(secret in text for text in seen), secret)

    def test_the_sign_in_says_whether_an_app_is_set_never_its_client_id_and_a_reload_that_sets_one_reads_it_again(self):
        self.write_config("")
        self.cfg = config.load()
        call = self.api()
        self.assertEqual(call("/api/signin"), (200, {"signed_in": False, "expires": None, "refresh_expires": None,
                                                     "app": False, "error": "", "pending": None}))
        config.set_value("deck", "github_app_client_id", CLIENT)
        revision = events.REVS.get("signin", 0)
        self.assertEqual(call("/api/config/reload", "POST", {})[0], 200)
        self.assertGreater(events.REVS.get("signin", 0), revision)  # each window reads the sign-in again
        answers = [call("/api/signin"), call("/api/signout", "POST", {})]
        self.assertEqual([(code, answer["app"]) for code, answer in answers], [(200, True), (200, True)])
        self.assertNotIn(CLIENT, json.dumps(answers))
        revision = events.REVS.get("signin", 0)
        self.assertEqual(call("/api/config/reload", "POST", {})[0], 200)  # nothing about the App changed
        self.assertEqual(events.REVS.get("signin", 0), revision)


def installation(owner, account, selection="all", projects="write", fields="read"):
    return {"id": len(owner), "account": {"login": owner, "type": account}, "repository_selection": selection,
            "permissions": {"issues": "write", **({"organization_projects": projects} if projects else {}),
                            **({"issue_fields": fields} if fields else {})},
            "html_url": f"https://github.com/organizations/{owner}/settings/installations/{len(owner)}"}


def membership(org, role, state="active"):
    return {"state": state, "role": role, "organization": {"login": org}, "user": {"login": "me"}}


def reach(double):
    return github.Client(Mock(token=Mock(return_value=github.Token("t0ken", None))), API, handlers=(double,))


class AccessTest(unittest.TestCase):
    """Whether the App reaches each project's repository and board, as a signed-in user's token sees it."""

    def test_a_repository_the_installation_leaves_out_is_not_selected_though_the_user_can_read_it(self):
        """A user's token reads a public repository outside the installation, so the installation's own list decides."""
        double = Double((200, {"total_count": 1, "installations": [installation("Acme", "Organization", "selected")]}, {}),
                        (200, {"total_count": 1, "repositories": [{"full_name": "Acme/tools"}]}, {}))
        rows = github.access(reach(double), {"acme/widgets": "widgets", "acme/tools": "tools"})
        self.assertEqual([(row["project"], row["repo"], row["problem"]) for row in rows],
                         [("widgets", "acme/widgets", "not_selected"), ("tools", "acme/tools", "")])
        self.assertEqual([seen["path"] for seen in double.seen], ["/user/installations?per_page=100&page=1",
                                                                  "/user/installations/4/repositories?per_page=100&page=1"])
        self.assertEqual(rows[0]["url"], "https://github.com/organizations/Acme/settings/installations/4")

    def test_an_installation_the_user_cannot_see_is_not_installed_only_on_their_own_account_or_an_organization_they_own(self):
        """GitHub lists only the installations the user may see, so elsewhere a missing one may be there, unseen. Who
        owns an organization comes from the user's list of memberships, which a user's token reads with no
        permission of the App's, read once for every organization."""
        memberships = [membership("acme", "member"), membership("Own", "admin"), membership("new", "admin", "pending")]
        double = Double((200, {"total_count": 0, "installations": []}, {}), (200, {"login": "Me"}, {}),
                        (200, {"login": "acme", "type": "Organization"}, {}), (200, memberships, {}),
                        (200, {"login": "me", "type": "User"}, {}),
                        (200, {"login": "new", "type": "Organization"}, {}),
                        (200, {"login": "own", "type": "Organization"}, {}),
                        (200, {"login": "zed", "type": "Organization"}, {}))
        rows = github.access(reach(double), {"acme/a": "a", "me/b": "b", "new/e": "e", "own/c": "c", "zed/d": "d"})
        self.assertEqual([(row["project"], row["account"], row["problem"], row["url"]) for row in rows],
                         [("a", "Organization", "not_visible", ""), ("b", "User", "not_installed", ""), ("b", "User", "user_board", ""),
                          ("e", "Organization", "not_visible", ""), ("c", "Organization", "not_installed", ""),
                          ("d", "Organization", "not_visible", "")])
        self.assertEqual([seen["path"] for seen in double.seen][1:], [
            "/user", "/users/acme", "/user/memberships/orgs?per_page=100&page=1", "/users/me", "/users/new", "/users/own",
            "/users/zed"])

    def test_an_owner_whose_membership_the_app_cannot_read_alone_still_may_install_it(self):
        """One organization's membership needs the App's Members permission, which it lacks before it is installed;
        GitHub refusing the memberships list as well leaves every organization not_visible, not a failed check."""
        double = Double((200, {"total_count": 0, "installations": []}, {}), (200, {"login": "me"}, {}),
                        (200, {"login": "own", "type": "Organization"}, {}), (200, [membership("own", "admin")], {}))
        rows = github.access(reach(double), {"own/c": "c"})
        self.assertEqual([(row["owner"], row["problem"]) for row in rows], [("own", "not_installed")])
        self.assertNotIn("/user/memberships/orgs/own", [seen["path"] for seen in double.seen])
        refused = Double((200, {"total_count": 0, "installations": []}, {}), (200, {"login": "me"}, {}),
                         (200, {"login": "own", "type": "Organization"}, {}), (403, {"message": "Resource not accessible by integration"}, {}))
        rows = github.access(reach(refused), {"own/c": "c"})
        self.assertEqual([(row["owner"], row["problem"]) for row in rows], [("own", "not_visible")])

    def test_an_owner_wide_problem_is_one_row_for_its_projects_and_a_repository_keeps_each_of_its_own(self):
        listed = [installation("acme", "Organization", "selected", projects=None), installation("beta", "Organization", projects="read"),
                  installation("solo", "User")]
        double = Double((200, {"total_count": 3, "installations": listed}, {}),
                        (200, {"total_count": 1, "repositories": [{"full_name": "acme/tools"}]}, {}))
        repos = {"acme/widgets": "widgets", "acme/tools": "tools", "beta/x": "x", "beta/y": "y", "solo/app": "app", "solo/web": "web"}
        rows = github.access(reach(double), repos)
        self.assertEqual([(row["project"], row["repo"], row["problem"]) for row in rows],
                         [("widgets", "acme/widgets", "not_selected"), ("tools, widgets", "acme/tools, acme/widgets", "no_projects"),
                          ("x, y", "beta/x, beta/y", "no_projects"), ("app, web", "solo/app, solo/web", "user_board")])

    def test_an_installation_without_issue_fields_is_a_problem_of_its_own_beside_one_without_projects(self):
        """A board reads the organization's Priority field with the Issue fields permission, read or write; an
        installation that has neither is told apart from one that lacks Projects, and one that lacks both has both."""
        listed = [installation("acme", "Organization", fields=None), installation("beta", "Organization", projects=None, fields=None),
                  installation("gamma", "Organization", fields="write"), installation("solo", "User", fields=None)]
        double = Double((200, {"total_count": 4, "installations": listed}, {}))
        rows = github.access(reach(double), {"acme/a": "a", "beta/b": "b", "gamma/c": "c", "solo/d": "d"})
        self.assertEqual([(row["project"], row["problem"], row["url"]) for row in rows], [
            ("a", "no_issue_fields", "https://github.com/organizations/acme/settings/installations/4"),
            ("b", "no_projects", "https://github.com/organizations/beta/settings/installations/4"),
            ("b", "no_issue_fields", "https://github.com/organizations/beta/settings/installations/4"),
            ("c", "", "https://github.com/organizations/gamma/settings/installations/5"), ("d", "user_board", "https://github.com/organizations/solo/settings/installations/4")])

    def test_a_token_github_refuses_is_a_lapsed_sign_in(self):
        double = Double((401, {"message": "Bad credentials"}, {}))
        with self.assertRaisesRegex(github.Lapsed, f"sign in with: {system.deck_line('signin')}"):
            github.access(reach(double), {"acme/widgets": "widgets"})


class AccessApiTest(Keychain, ApiTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()

    def test_the_api_checks_access_only_when_signed_in_and_says_when_the_sign_in_lapsed(self):
        call = self.api()
        call.server.cfg.update(github_app_client_id=CLIENT, github_app_slug="acme-finkydeck")
        call.server.cfg["projects"]["demo"]["repo"] = "acme/widgets"
        install = "https://github.com/apps/acme-finkydeck/installations/new"
        self.assertEqual(call("/api/signin/access"), (200, {"signed_in": False, "expired": False, "error": "", "projects": [],
                                                           "install": install}))
        github.sign_in(github.Pair(ACCESS, time.time() + 3600, REFRESH, time.time() + 86400))
        row = {"project": "demo", "repo": "acme/widgets", "owner": "acme", "account": "Organization", "problem": "", "url": ""}
        with patch("deck.github.access", return_value=[row]) as checked:
            code, answer = call("/api/signin/access")
        self.assertEqual((code, answer["signed_in"], answer["projects"]), (200, True, [row]))
        self.assertEqual(checked.call_args.args[1], {"acme/widgets": "demo"})
        with patch("deck.github.access", side_effect=github.Lapsed("The GitHub sign-in lapsed")):
            code, answer = call("/api/signin/access")
        self.assertEqual((code, answer["expired"], answer["error"]), (200, True, "The GitHub sign-in lapsed"))
        with patch("deck.github.access", side_effect=tools.Hold("Could not reach GitHub")):
            code, answer = call("/api/signin/access")
        self.assertEqual((answer["signed_in"], answer["expired"], answer["error"]), (True, False, "Could not reach GitHub"))
        self.assertNotIn(ACCESS, json.dumps(answer))
