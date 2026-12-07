"""Creating the account's own GitHub App from a manifest, against a local double of GitHub and a Keychain kept in
memory: the manifest and the page that posts it, a wrong state, a lapsed code, a created App's key and settings, the
one-shot listener's page, `POST /api/app` and `deck app create`, and no secret in state, logs, answers or files."""

import html
import json
import os
import re
import shutil
import socket
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from support import ROOT, DeckTest
from test_github import BASE, Double
from test_rs256 import keys
from test_signin import Keychain
from test_web import ApiTest

from deck import __main__ as cli
from deck import config, events, github, onboard, web

PORT = 50123
CODE = "c0de" * 5
# Fake secrets, joined at run time so that a secret scanner does not take the source for real ones.
SECRET, HOOK = "".join(("client", "s3cret" * 6)), "".join(("hook", "s3cret" * 6))


def created(pem, **extra):
    return 201, {"id": 4242, "slug": "acme-finkydeck", "client_id": "Iv23newclient", "name": "FinkyDeck acme",
                 "owner": {"login": "acme"}, "client_secret": SECRET, "webhook_secret": HOOK, "pem": pem} | extra, {}


def manifest_of(page):
    return json.loads(html.unescape(re.search(r'name="manifest" value="([^"]*)"', page)[1]))


class OnboardTest(Keychain, DeckTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()
        self.write_config("")

    def creation(self, *answers, **options):
        double = Double(*answers)
        return onboard.Creation(PORT, base=BASE, handlers=(double,), **options), double

    def test_the_page_posts_a_private_manifest_with_no_webhook_and_a_loopback_redirect_to_the_owners_new_app_page(self):
        mine, _ = self.creation()
        status, page = mine.answer("/")
        self.assertEqual(status, 200)
        self.assertIn(f'action="https://github.com/settings/apps/new?state={mine.state}"', page)
        manifest = manifest_of(page)
        self.assertEqual((manifest["public"], manifest["redirect_url"], manifest["default_permissions"]),
                         (False, f"http://127.0.0.1:{PORT}/callback", onboard.PERMISSIONS))
        self.assertFalse(manifest.get("hook_attributes", {}).get("active", False))
        self.assertLessEqual(len(manifest["name"]), 34)
        theirs, _ = self.creation(org="acme")
        self.assertIn('action="https://github.com/organizations/acme/settings/apps/new?state=', theirs.answer("/")[1])
        with self.assertRaisesRegex(github.tools.Hold, "organization"):
            onboard.Creation(PORT, org="acme/../x")
        self.assertEqual(mine.answer("/elsewhere")[0], 404)

    def test_a_wrong_state_is_refused_before_github_is_asked(self):
        mine, double = self.creation()
        for target in ("/callback?code=" + CODE, f"/callback?code={CODE}&state={'x' * len(mine.state)}"):
            self.assertEqual(mine.answer(target)[0], 400)
        self.assertEqual((double.seen, mine.done.is_set(), self.keychain), ([], False, {}))

    def test_a_lapsed_code_is_reported_and_ends_the_creation(self):
        mine, double = self.creation((404, {"message": "Not Found"}, {}))
        status, page = mine.answer(f"/callback?code={CODE}&state={mine.state}")
        self.assertEqual((status, double.seen[0]["method"], double.seen[0]["path"]),
                         (502, "POST", f"/app-manifests/{CODE}/conversions"))
        self.assertIn("lapsed", page)
        self.assertIn("lapsed", mine.error)
        self.assertNotIn(CODE, page + mine.error)
        self.assertTrue(mine.done.is_set())
        self.assertEqual(mine.answer(f"/callback?code={CODE}&state={mine.state}")[0], 410)

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_a_created_app_keeps_its_key_in_the_keychain_and_its_id_and_name_in_settings_and_drops_its_secrets(self):
        pem, _ = keys()
        github.sign_in(github.Pair("old", None, None, None))  # the App it replaces signed in
        mine, _ = self.creation(created(pem), previous="Iv23oldclient", org="acme")
        status, page = mine.answer(f"/callback?code={CODE}&state={mine.state}")
        self.assertEqual(status, 200, page)
        self.assertIn("https://github.com/organizations/acme/settings/apps/acme-finkydeck", page)  # tick Device Flow
        self.assertIn("https://github.com/apps/acme-finkydeck/installations/new", page)
        self.assertEqual(self.keychain, {(github.APP_KEYCHAIN, "4242"): pem})  # the old sign-in was the other App's
        cfg = config.load()
        self.assertEqual((cfg["github_app_client_id"], cfg["github_app_slug"]), ("Iv23newclient", "acme-finkydeck"))
        self.assertEqual(mine.app, {"id": 4242, "slug": "acme-finkydeck", "client_id": "Iv23newclient", "owner": "acme"})
        seen = [page, repr(vars(mine)), *self.files()]
        for secret in (SECRET, HOOK, pem, CODE):
            self.assertFalse(any(secret in text for text in seen), secret[:8])

    def test_an_answer_without_a_usable_app_is_refused(self):
        mine, _ = self.creation(created("not a key", slug="Not A Slug"))
        self.assertEqual(mine.answer(f"/callback?code={CODE}&state={mine.state}")[0], 502)
        self.assertEqual((self.keychain, config.load()["github_app_client_id"]), ({}, ""))

    def test_the_listener_answers_only_its_own_host_and_logs_no_request(self):
        mine, _ = self.creation()
        server = type("Server", (), {"creation": mine, "server_port": PORT})()
        logged = []
        with patch.object(onboard.Page, "log_message", lambda page, *args: logged.append(args)):
            answers = [self.get(server, "/", f"127.0.0.1:{PORT}"), self.get(server, "/", "evil.test")]
        self.assertEqual([code for code, _ in answers], [200, 400])
        headers = answers[0][1]
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("form-action https://github.com", headers["Content-Security-Policy"])
        self.assertEqual(logged, [])

    def get(self, server, path, host):
        ours, theirs = socket.socketpair()
        with ours:
            def answer():
                with theirs:
                    onboard.Page(theirs, ("127.0.0.1", 50000), server)
            threading.Thread(target=answer, daemon=True).start()
            ours.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
            head = ours.makefile("rb").read().decode(errors="replace").partition("\r\n\r\n")[0].split("\r\n")
        return int(head[0].split()[1]), dict(line.split(": ", 1) for line in head[1:])

    def files(self):
        for folder in (self.temp.name, ROOT):
            for where, folders, names in os.walk(folder):
                folders[:] = [name for name in folders if name not in (".git", "node_modules", ".venv", "__pycache__")]
                yield from (Path(where, name).read_bytes().decode(errors="replace") for name in names)


class OnboardApiTest(Keychain, ApiTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()
        patcher = patch.object(web, "ONBOARDING", web.Onboarding())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.started = []
        patcher = patch("deck.onboard.start", lambda org, name, previous: self.started.append((org, name, previous)) or (
            onboard.Creation(PORT, org, name, previous), None))
        patcher.start()
        self.addCleanup(patcher.stop)
        patcher = patch("deck.onboard.serve", lambda creation, server, stopping: creation.done.wait(5))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_api_opens_a_listener_and_replaces_a_set_app_only_when_asked(self):
        call = self.api()
        code, answer = call("/api/app", "POST", {"org": "acme"})
        self.assertEqual((code, answer["url"], self.started), (200, f"http://127.0.0.1:{PORT}/", [("acme", "", "")]))
        self.assertNotIn(web.ONBOARDING.creation.state, json.dumps(answer))
        first = web.ONBOARDING.creation
        call.server.cfg["github_app_client_id"] = "Iv23set"
        code, refused = call("/api/app", "POST", {})
        self.assertEqual((code, len(self.started)), (409, 1))
        self.assertIn("replace", refused["error"])
        self.assertEqual(call("/api/app", "POST", {"replace": True})[0], 200)
        self.assertEqual((self.started[-1], first.done.is_set()), (("", "", "Iv23set"), True))  # the first page stops
        self.assertNotIn("Iv23set", json.dumps(call("/api/signin")))

    def test_a_created_app_is_taken_at_once_and_raises_signin(self):
        call = self.api()
        call("/api/app", "POST", {})
        revision = events.REVS.get("signin", 0)
        config.set_value("deck", "github_app_client_id", "Iv23newclient")  # what a creation writes
        web.ONBOARDING.creation.app = {"client_id": "Iv23newclient"}
        web.ONBOARDING.creation.done.set()
        for _ in range(50):
            if call.server.cfg["github_app_client_id"]:
                break
            threading.Event().wait(0.1)
        self.assertEqual(call.server.cfg["github_app_client_id"], "Iv23newclient")
        self.assertGreater(events.REVS.get("signin", 0), revision)


class AppCommandTest(Keychain, DeckTest):
    def test_deck_app_create_refuses_to_replace_a_set_app_without_replace(self):
        self.write_config('github_app_client_id = "Iv23set"\n')
        with (patch("sys.argv", ["deck", "app", "create"]), patch("deck.onboard.start") as start,
              self.assertRaisesRegex(ValueError, "--replace")):
            cli.main()
        start.assert_not_called()
