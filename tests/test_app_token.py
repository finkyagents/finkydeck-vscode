"""A bot App's installation tokens: minted against the local double of GitHub's API with a JWT signed by a throwaway
key that the Keychain is faked to hold, kept until near their expiry, and the token a project's new pull request is opened with."""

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

    def provider(self, *answers):
        double = Double(*answers)
        return github.InstallationToken(APP, INSTALLATION, "widgets", BASE, handlers=(double,)), double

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
        for pem, said in ((None, "holds no private key"), ("not a key", "not an RSA private key"),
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

    def test_a_pull_request_is_opened_as_the_bot_only_for_a_project_that_names_its_app(self):
        held = Mock(token=Mock(return_value=github.Token(MINTED, None)))
        with patch("deck.github.installation", return_value=held) as made:
            self.assertIsNone(github.bot_installation({}))
            self.assertIsNone(github.bot_installation({"bot": {"app_id": "", "installation_id": ""}, "repo": REPO}))
            for half in ({"app_id": APP}, {"installation_id": INSTALLATION}):  # Settings saves one at a time
                with self.assertRaisesRegex(tools.Hold, "both bot.app_id and bot.installation_id"):
                    github.bot_installation({"bot": half, "repo": REPO})
            bot = {"bot": {"app_id": APP, "installation_id": INSTALLATION}}
            self.assertIs(github.bot_installation(bot | {"repo": REPO}), held)
            with self.assertRaisesRegex(tools.Hold, "no GitHub repository"):
                github.bot_installation(bot | {"repo": ""})
        made.assert_called_once_with(APP, INSTALLATION, "widgets")
        github.installation.cache_clear()
        self.assertIs(github.installation(APP, INSTALLATION, "widgets"), github.installation(APP, INSTALLATION, "widgets"))

    def test_the_key_is_stored_only_once_it_signs(self):
        with patch("deck.system.keychain_write") as write:
            github.store_app_key(int(APP), self.pem)
            with self.assertRaisesRegex(tools.Hold, "not an RSA private key"):
                github.store_app_key(int(APP), "not a key")
        write.assert_called_once_with(github.APP_KEYCHAIN, APP, self.pem)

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

    def test_the_keychain_hex_that_security_prints_for_a_secret_with_lines_is_read_back(self):
        printed = Mock(returncode=0, stdout=self.pem.encode().hex() + "\n")
        with patch("deck.system.security", return_value=printed):
            self.assertEqual(system.keychain_read("service", "account", lines=True), self.pem)
            self.assertEqual(system.keychain_read("service", "account"), self.pem.encode().hex())
        with patch("deck.system.security", return_value=Mock(returncode=0, stdout="one line\n")):
            self.assertEqual(system.keychain_read("service", "account", lines=True), "one line")
