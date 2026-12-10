"""Creating the account's own GitHub App from a manifest, against a local double of GitHub and a Keychain kept in
memory: the manifest and the page that posts it, a wrong state, a lapsed code, a created App's key and settings, the
one-shot listener's page, `POST /api/app` and `deck app create`, an App set or a sign-in kept while one is created,
and no secret in state, logs, answers or files."""

import contextlib
import html
import io
import json
import os
import re
import shutil
import socket
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from support import ROOT, DeckTest, command_line
from test_github import BASE, Double
from test_rs256 import keys
from test_signin import BASE as LOGIN
from test_signin import SIGNED, Keychain, waiting
from test_web import ApiTest

from deck import config, events, github, onboard, web

cli = command_line()

PORT = 50123
CODE = "c0de" * 5
# Fake secrets, joined at run time so that a secret scanner does not take the source for real ones.
SECRET, HOOK = "".join(("client", "s3cret" * 6)), "".join(("hook", "s3cret" * 6))


def created(pem, **extra):
    return 201, {"id": 4242, "slug": "acme-finkydeck", "client_id": "Iv23newclient", "name": "FinkyDeck acme",
                 "owner": {"login": "acme"}, "client_secret": SECRET, "webhook_secret": HOOK, "pem": pem} | extra, {}


def manifest_of(page):
    return json.loads(html.unescape(re.search(r'name="manifest" value="([^"]*)"', page)[1]))


def fetch(server, path, host):
    """The status, headers and body of the listener's answer to a GET, on the other end of a socket pair."""
    ours, theirs = socket.socketpair()
    with ours:
        def answer():
            with theirs:
                onboard.Page(theirs, ("127.0.0.1", 50000), server)
        threading.Thread(target=answer, daemon=True).start()
        ours.sendall(f"GET {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode())
        head, _, body = ours.makefile("rb").read().decode(errors="replace").partition("\r\n\r\n")
    lines = head.split("\r\n")
    return int(lines[0].split()[1]), dict(line.split(": ", 1) for line in lines[1:]), body


def texts(value):
    """Every string a decoded JSON answer holds, its keys too."""
    if isinstance(value, dict):
        return [text for pair in value.items() for item in pair for text in texts(item)]
    if isinstance(value, (list, tuple)):
        return [text for item in value for text in texts(item)]
    return [value] if isinstance(value, str) else []


def named():
    cfg = config.load()
    return cfg["github_app_client_id"], cfg["github_app_slug"]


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
        # One App signs in and opens pull requests: what both need, and no Workflows, Administration or Members.
        # Issue fields is read only: a board reads the organization's Priority field with it, and setting an issue's
        # value is a write to the issue, which issues: write covers.
        self.assertEqual(manifest["default_permissions"], {
            "contents": "write", "issues": "write", "pull_requests": "write", "organization_projects": "write",
            "issue_fields": "read", "actions": "read", "checks": "read", "statuses": "read", "metadata": "read"})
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
        self.write_config('github_app_client_id = "Iv23oldclient"\n')
        github.sign_in(github.Pair("old", None, None, None))  # the App it replaces signed in
        mine, _ = self.creation(created(pem), previous=("Iv23oldclient", ""), org="acme")
        status, page = mine.answer(f"/callback?code={CODE}&state={mine.state}")
        self.assertEqual(status, 200, page)
        self.assertIn("https://github.com/organizations/acme/settings/apps/acme-finkydeck", page)  # tick Device Flow
        self.assertIn("https://github.com/apps/acme-finkydeck/installations/new", page)
        self.assertEqual(self.keychain, {(github.APP_KEYCHAIN, "4242"): pem})  # the old sign-in was the other App's
        cfg = config.load()
        self.assertEqual((cfg["github_app_client_id"], cfg["github_app_slug"]), ("Iv23newclient", "acme-finkydeck"))
        self.assertEqual(cfg["github_app_id"], "4242")  # whose bot opens pull requests, with the key the Keychain keeps
        self.assertEqual(mine.app, {"id": 4242, "slug": "acme-finkydeck", "client_id": "Iv23newclient", "owner": "acme"})
        seen = [page, repr(vars(mine)), *self.files()]
        for secret in (SECRET, HOOK, pem, CODE):
            self.assertFalse(any(secret in text for text in seen), secret[:8])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_an_app_set_elsewhere_while_github_creates_another_stays_set(self):
        pem, _ = keys()
        # Its client id, or its id alone, whose bot opens pull requests, set in Settings while the page waited.
        for key, value in (("github_app_client_id", "Iv23other"), ("github_app_id", "123456")):
            with self.subTest(key=key):
                self.write_config("")
                mine, _ = self.creation(created(pem))
                config.set_value("deck", key, value)
                status, page = mine.answer(f"/callback?code={CODE}&state={mine.state}")
                self.assertEqual(status, 502, page)
                cfg = config.load()
                self.assertEqual((cfg[key], cfg["github_app_slug"]), (value, ""))
                self.assertIn("acme-finkydeck", mine.error)  # the App made on GitHub, which the user deletes or sets by hand

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_a_write_of_the_settings_that_fails_leaves_them_naming_one_app(self):
        pem, _ = keys()
        write = config.write_private

        def flaky(failing, writes):
            def writing(path, text, replace=False):
                writes.extend([path.name] if replace else [])  # not the first-run write, which finds the file there
                if writes.count("config.toml") >= failing and path.name == "config.toml" and replace:
                    raise OSError("disk full")
                return write(path, text, replace)
            return writing
        for failing in (1, 2):  # the first write of config.toml fails, or each one after it
            self.write_config("")
            mine, _ = self.creation(created(pem))
            with patch("deck.config.write_private", flaky(failing, [])):
                status, _ = mine.answer(f"/callback?code={CODE}&state={mine.state}")
            self.assertEqual((status, named()), (502, ("", "")) if failing == 1 else (200, ("Iv23newclient", "acme-finkydeck")))

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_a_created_app_ends_a_kept_sign_in_though_no_app_was_set_and_keeps_none_of_the_app_before(self):
        pem, _ = keys()
        github.sign_in(github.Pair("old", None, None, None))  # kept from an App whose client id was cleared since
        mine, _ = self.creation(created(pem))
        self.assertEqual(mine.answer(f"/callback?code={CODE}&state={mine.state}")[0], 200)
        self.assertEqual(self.keychain, {(github.APP_KEYCHAIN, "4242"): pem})
        # A sign-in of the App before that finishes now, as in another process, is not kept.
        with self.assertRaisesRegex(github.tools.Hold, "sign in again"):
            github.sign_in(github.Pair("old", None, None, None), "Iv23oldclient")
        github.sign_in(github.Pair("new", None, None, None), "Iv23newclient")
        self.assertTrue(github.status()["signed_in"])

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_a_sign_in_the_keychain_does_not_drop_leaves_the_settings_naming_the_app_before(self):
        pem, _ = keys()
        self.write_config('github_app_client_id = "Iv23oldclient"\n')
        github.sign_in(github.Pair("old", None, None, None))
        mine, _ = self.creation(created(pem), previous=("Iv23oldclient", ""))

        def refusing(service, account):
            if service == github.KEYCHAIN:
                raise OSError("`security delete-generic-password` failed: locked")
            self.keychain.pop((service, account), None)
        with patch("deck.system.keychain_delete", refusing):
            status, page = mine.answer(f"/callback?code={CODE}&state={mine.state}")
        self.assertEqual(status, 502, page)
        self.assertEqual(named(), ("Iv23oldclient", ""))  # the old sign-in still pairs with the App it came from
        self.assertIn("acme-finkydeck", mine.error)

    def test_an_answer_without_a_usable_app_is_refused(self):
        mine, _ = self.creation(created("not a key", slug="Not A Slug"))
        self.assertEqual(mine.answer(f"/callback?code={CODE}&state={mine.state}")[0], 502)
        self.assertEqual((self.keychain, config.load()["github_app_client_id"]), ({}, ""))

    def test_the_listener_answers_only_its_own_host_and_logs_no_request(self):
        mine, _ = self.creation()
        server = type("Server", (), {"creation": mine, "server_port": PORT})()
        logged = []
        with patch.object(onboard.Page, "log_message", lambda page, *args: logged.append(args)):
            answers = [fetch(server, "/", f"127.0.0.1:{PORT}"), fetch(server, "/", "evil.test")]
        self.assertEqual([code for code, _, _ in answers], [200, 400])
        headers = answers[0][1]
        self.assertEqual(headers["Referrer-Policy"], "no-referrer")
        self.assertIn("form-action https://github.com", headers["Content-Security-Policy"])
        self.assertEqual(logged, [])

    def files(self):
        for folder in (self.temp.name, ROOT):
            for where, folders, names in os.walk(folder):
                folders[:] = [name for name in folders if name not in (".git", "node_modules", ".venv", "__pycache__")]
                yield from (Path(where, name).read_bytes().decode(errors="replace") for name in names)


class OnboardApiTest(Keychain, ApiTest):
    def setUp(self):
        super().setUp()
        self.fake_keychain()
        for name, fresh in (("ONBOARDING", web.Onboarding()), ("SIGNIN", web.SignIn())):  # the process's own
            patcher = patch.object(web, name, fresh)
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
        self.assertEqual((code, answer["url"], self.started), (200, f"http://127.0.0.1:{PORT}/", [("acme", "", ("", ""))]))
        self.assertNotIn(web.ONBOARDING.creation.state, json.dumps(answer))
        first = web.ONBOARDING.creation
        call.server.cfg["github_app_client_id"] = "Iv23set"
        code, refused = call("/api/app", "POST", {})
        self.assertEqual((code, len(self.started)), (409, 1))
        self.assertIn("replace", refused["error"])
        self.assertEqual(call("/api/app", "POST", {"replace": True})[0], 200)
        self.assertEqual((self.started[-1], first.done.is_set()), (("", "", ("Iv23set", "")), True))  # the first page stops
        self.assertNotIn("Iv23set", json.dumps(call("/api/signin")))

    def test_the_api_replaces_an_app_set_by_its_id_alone_only_when_asked(self):
        call = self.api()
        call.server.cfg["github_app_id"] = "123456"  # its bot opens pull requests, though no sign-in is set
        code, refused = call("/api/app", "POST", {})
        self.assertEqual((code, self.started), (409, []))
        self.assertIn("replace", refused["error"])
        self.assertEqual(call("/api/app", "POST", {"replace": True})[0], 200)
        self.assertEqual(self.started, [("", "", ("", "123456"))])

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

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_an_app_created_through_the_api_ends_the_old_apps_sign_in_and_no_secret_reaches_a_log_or_an_answer(self):
        pem, _ = keys()
        double = Double(created(pem))
        self.write_config('github_app_client_id = "Iv23oldclient"\n')
        call = self.api()
        call.server.cfg["github_app_client_id"] = "Iv23oldclient"
        with patch("deck.onboard.start", lambda org, name, previous: (
                onboard.Creation(PORT, org, name, previous, base=BASE, handlers=(double,)), None)):
            code, opened = call("/api/app", "POST", {"replace": True})
        self.assertEqual(code, 200, opened)
        creation, device = web.ONBOARDING.creation, waiting()
        web.SIGNIN.device = device  # the old App's sign-in waits for its code
        listener = type("Server", (), {"creation": creation, "server_port": PORT})()
        logged = io.StringIO()
        with contextlib.redirect_stderr(logged):
            status, _, page = fetch(listener, f"/callback?code={CODE}&state={creation.state}", f"127.0.0.1:{PORT}")
            for _ in range(50):
                if call.server.cfg["github_app_client_id"] == "Iv23newclient":
                    break
                threading.Event().wait(0.1)
        self.assertEqual((status, double.seen[0]["path"]), (200, f"/app-manifests/{CODE}/conversions"))
        self.assertEqual((call.server.cfg["github_app_client_id"], web.SIGNIN.device), ("Iv23newclient", None))
        # The old App's code, entered now, signs nobody in.
        web.finish_signin(github.DeviceFlow("Iv23oldclient", LOGIN, handlers=(Double(SIGNED),)), device)
        self.assertEqual(self.keychain, {(github.APP_KEYCHAIN, "4242"): pem})
        answers = [call("/api/signin"), call("/api/state"), call("/api/signin/access"), call("/api/app", "POST", {})]
        seen = [page, logged.getvalue(), *self.logged, *texts(answers), repr(vars(creation))]
        for secret in (SECRET, HOOK, pem, CODE):
            self.assertFalse(any(secret in text for text in seen), secret[:8])

    def test_a_sign_in_started_while_a_created_app_is_taken_uses_the_new_app(self):
        call = self.api()
        call("/api/app", "POST", {})
        web.SIGNIN.device = waiting()  # the old App's sign-in waits for its code
        started = []

        class Flow:
            def __init__(self, client_id):
                started.append(client_id)

            def start(self):
                return waiting()
        config.set_value("deck", "github_app_client_id", "Iv23newclient")  # what a creation writes
        with (patch.object(web.github, "DeviceFlow", Flow), patch.object(web, "finish_signin", lambda flow, device: None)):
            with web.tasks.LOCK:  # the deck's loop holds it, so the new App is not taken yet
                web.ONBOARDING.creation.app = {"client_id": "Iv23newclient"}
                web.ONBOARDING.creation.done.set()
                for _ in range(50):
                    if web.SIGNIN.device is None:
                        break
                    threading.Event().wait(0.1)
                signing = threading.Thread(target=web.start_signin, args=(call.server.cfg, {}))
                signing.start()
                signing.join(0.5)
            signing.join(5)
        self.assertEqual(started, ["Iv23newclient"])


class AppCommandTest(Keychain, DeckTest):
    def test_deck_app_create_refuses_to_replace_a_set_app_without_replace(self):
        for written in ('github_app_client_id = "Iv23set"\n', 'github_app_id = "123456"\n'):
            self.write_config(written)
            with (self.subTest(written=written), patch("sys.argv", ["deck", "app", "create"]),
                  patch("deck.onboard.start") as start, self.assertRaisesRegex(ValueError, "--replace")):
                cli.main()
            start.assert_not_called()
