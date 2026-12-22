"""A bot App's installation tokens: minted against the local double of GitHub's API with a JWT signed by a throwaway
key that the Keychain is faked to hold, kept until near their expiry, the installation of the account's own App looked
up on a project's repository and kept, and the token a project's new pull request is opened with."""

import datetime
import json
import shutil
import time
import unittest
from unittest.mock import Mock, patch

from test_github import BASE, Double, sent
from test_rs256 import keys, unpadded, verified

from deck import github, system, tools

APP, INSTALLATION, REPO = "123456", "7654321", "acme/widgets"
OWN = "4242"  # the account's own App, which onboarding names in github_app_id
# Fake tokens, joined at run time so that a secret scanner does not take the source for real ones.
MINTED, NEXT = ("".join(("gh", "s_", word * 3)) for word in ("Minted01234567", "Second01234567"))


def minted(token, seconds):
    expires = datetime.datetime.fromtimestamp(time.time() + seconds, datetime.UTC)
    return 201, {"token": token, "expires_at": expires.strftime("%Y-%m-%dT%H:%M:%SZ")}, {}


@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class AppTokenTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pem, _ = keys()

    def provider(self, *answers, installation=INSTALLATION):
        double = Double(*answers)
        return github.InstallationToken(APP, installation, REPO, BASE, handlers=(double,)), double

    def test_a_token_is_minted_with_a_jwt_the_apps_key_signed_and_kept_until_five_minutes_before_it_lapses(self):
        provider, double = self.provider(minted(MINTED, 3600), minted(NEXT, 3600), minted(MINTED, 3600))
        with patch("deck.system.keychain_read", return_value=self.pem) as read:
            first = provider.token()
            self.assertEqual(provider.token(), first)
            self.assertEqual(first.value, MINTED)
            self.assertAlmostEqual(first.expires, time.time() + 3600, delta=10)
            seen, = double.seen
            self.assertEqual((seen["method"], seen["path"]), ("POST", f"/app/installations/{INSTALLATION}/access_tokens"))
            self.assertEqual(seen["body"], {"repositories": ["widgets"],  # the token reaches no other repository
                                            "permissions": {"pull_requests": "write", "contents": "read"}})
            head, body, signature = sent(double)[0].split(".")
            claims = json.loads(unpadded(body))
            self.assertEqual(claims["iss"], int(APP))
            self.assertLessEqual(claims["exp"] - time.time(), 600)
            self.assertLess(claims["iat"], time.time())
            self.assertTrue(verified(self.pem, f"{head}.{body}".encode(), unpadded(signature)))
            read.assert_called_once_with(github.APP_KEYCHAIN, APP, lines=True)
            provider.held = first._replace(expires=time.time() + 299)
            self.assertEqual(provider.token().value, NEXT)
            provider.refused(MINTED)  # one replaced already
            self.assertEqual(provider.token().value, NEXT)
            provider.refused(NEXT)
            self.assertEqual(provider.token().value, MINTED)
        self.assertEqual(len(double.seen), 3)
        self.assertEqual(read.call_count, 3)  # the key is read for each signing, and kept by none

    def test_a_missing_or_wrong_key_holds_before_any_call_and_names_no_key(self):
        for pem, said in ((None, "There is no private key"), ("not a key", "not an RSA private key"),
                          (self.pem[:300], "not an RSA private key")):
            provider, double = self.provider(minted(MINTED, 3600))
            with self.subTest(said=said), patch("deck.system.keychain_read", return_value=pem):
                with self.assertRaises(tools.Hold) as caught:
                    provider.token()
                self.assertIn(said, str(caught.exception))
                self.assertIn(f"deck app-key {APP} < key.pem", str(caught.exception))
                self.assertNotIn(self.pem.splitlines()[2], str(caught.exception))
                self.assertEqual(double.seen, [])

    def test_a_refused_jwt_is_hidden_and_an_answer_with_no_token_holds(self):
        for answer, said in (((401, {"message": "A JSON web token could not be decoded"}, {}), "could not be decoded"),
                             ((201, {"token": "", "expires_at": "2099-01-01T00:00:00Z"}, {}), "no usable installation token"),
                             ((201, {"token": MINTED, "expires_at": "soon"}, {}), "no usable installation token")):
            provider, double = self.provider(answer)
            with self.subTest(said=said), patch("deck.system.keychain_read", return_value=self.pem):
                with self.assertRaises(tools.Hold) as caught:
                    provider.token()
                self.assertIn(said, str(caught.exception))
                self.assertNotIn(sent(double)[0], str(caught.exception))
                self.assertIsNone(provider.held)

    def test_the_accounts_own_app_looks_up_its_installation_on_the_repository_once_and_mints_with_it(self):
        provider, double = self.provider((200, {"id": 7654321, "account": {"login": "acme"}}, {}), minted(MINTED, 3600),
                                         minted(NEXT, 3600), installation="")
        with patch("deck.system.keychain_read", return_value=self.pem):
            first = provider.token()
            self.assertEqual(first.value, MINTED)
            provider.held = first._replace(expires=time.time() + 299)
            self.assertEqual(provider.token().value, NEXT)
        self.assertEqual([(seen["method"], seen["path"]) for seen in double.seen],
                         [("GET", "/repos/acme/widgets/installation"),  # asked once, then kept
                          ("POST", "/app/installations/7654321/access_tokens"),
                          ("POST", "/app/installations/7654321/access_tokens")])
        head, body, signature = sent(double)[0].split(".")  # the lookup goes as the App itself
        self.assertEqual(json.loads(unpadded(body))["iss"], int(APP))
        self.assertTrue(verified(self.pem, f"{head}.{body}".encode(), unpadded(signature)))
        self.assertEqual(double.seen[1]["body"]["repositories"], ["widgets"])

    def test_an_installation_gone_since_it_was_looked_up_is_looked_up_again_once(self):
        gone = (404, {"message": "Not Found"}, {})
        provider, double = self.provider((200, {"id": 111}, {}), minted(MINTED, 3600), gone, (200, {"id": 222}, {}),
                                         minted(NEXT, 3600), installation="")
        with patch("deck.system.keychain_read", return_value=self.pem):
            self.assertEqual(provider.token().value, MINTED)
            provider.held = None  # as near its expiry: the App was uninstalled and installed again meanwhile
            self.assertEqual(provider.token().value, NEXT)
        self.assertEqual([seen["path"] for seen in double.seen],
                         ["/repos/acme/widgets/installation", "/app/installations/111/access_tokens",
                          "/app/installations/111/access_tokens", "/repos/acme/widgets/installation",
                          "/app/installations/222/access_tokens"])

    def test_an_app_not_installed_on_the_repository_holds_naming_the_fix_and_a_named_installation_is_never_looked_up(self):
        gone = (404, {"message": "Not Found"}, {})
        for installation, answers, said, paths in (
                ("", (gone,), f"GitHub App {APP} is not installed on {REPO}", ["/repos/acme/widgets/installation"]),
                ("", ((200, {"id": "7654321"}, {}),), "named no installation", ["/repos/acme/widgets/installation"]),
                (INSTALLATION, (gone,), "Not Found", [f"/app/installations/{INSTALLATION}/access_tokens"])):
            provider, double = self.provider(*answers, installation=installation)
            with self.subTest(said=said), patch("deck.system.keychain_read", return_value=self.pem):
                with self.assertRaisesRegex(tools.Hold, said) as caught:
                    provider.token()
                self.assertEqual([seen["path"] for seen in double.seen], paths)
                self.assertNotIn(sent(double)[0], str(caught.exception))
                self.assertIsNone(provider.held)

    def test_a_pull_request_is_opened_as_the_projects_bot_app_else_as_the_accounts_own_app(self):
        held = Mock(token=Mock(return_value=github.Token(MINTED, None)))
        with patch("deck.github.installation", return_value=held) as made:
            self.assertIsNone(github.bot_installation({}))
            self.assertIsNone(github.bot_installation({"bot": {"app_id": "", "installation_id": ""}, "repo": REPO}, ""))
            for half in ({"app_id": APP}, {"installation_id": INSTALLATION}):  # Settings saves one at a time
                with self.assertRaisesRegex(tools.Hold, "both bot.app_id and bot.installation_id"):
                    github.bot_installation({"bot": half, "repo": REPO}, OWN)
            bot = {"bot": {"app_id": APP, "installation_id": INSTALLATION}}
            self.assertIs(github.bot_installation(bot | {"repo": REPO}, OWN), held)  # the project's own bot App first
            self.assertIs(github.bot_installation({"bot": {}, "repo": REPO}, OWN), held)
            for project in (bot | {"repo": ""}, {"repo": ""}):
                with self.assertRaisesRegex(tools.Hold, "no GitHub repository"):
                    github.bot_installation(project, OWN)
        self.assertEqual([one.args for one in made.call_args_list], [(APP, INSTALLATION, REPO), (OWN, "", REPO)])
        github.installation.cache_clear()
        self.assertIs(github.installation(OWN, "", REPO), github.installation(OWN, "", REPO))  # its lookup is kept
        self.assertIsNot(github.installation(OWN, "", REPO), github.installation(OWN, "", "acme/gadgets"))

    def test_the_key_is_stored_only_once_it_signs(self):
        with patch("deck.system.keychain_write") as write:
            github.store_app_key(int(APP), self.pem)
            with self.assertRaisesRegex(tools.Hold, "not an RSA private key"):
                github.store_app_key(int(APP), "not a key")
        write.assert_called_once_with(github.APP_KEYCHAIN, APP, self.pem)

    @patch.object(system, "WINDOWS", False)
    def test_a_key_too_long_for_the_line_security_reads_is_refused_before_anything_is_written(self):
        _, longest = keys(4096)
        with patch("deck.system.subprocess.run") as run:
            with self.assertRaisesRegex(tools.Hold, "at most") as caught:
                github.store_app_key(int(APP), longest)
            self.assertNotIn(longest.encode().hex()[200:240], str(caught.exception))
            run.assert_not_called()
            run.return_value = Mock(returncode=0, stderr="")
            github.store_app_key(int(APP), self.pem)  # a 2048-bit key, as GitHub gives an App
            run.assert_called_once()

    @patch.object(system, "WINDOWS", False)
    def test_the_keychain_hex_that_security_prints_for_a_secret_with_lines_is_read_back(self):
        printed = Mock(returncode=0, stdout=self.pem.encode().hex() + "\n")
        with patch("deck.system.security", return_value=printed):
            self.assertEqual(system.keychain_read("service", "account", lines=True), self.pem)
            self.assertEqual(system.keychain_read("service", "account"), self.pem.encode().hex())
        with patch("deck.system.security", return_value=Mock(returncode=0, stdout="one line\n")):
            self.assertEqual(system.keychain_read("service", "account", lines=True), "one line")
