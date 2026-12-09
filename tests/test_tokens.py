"""The API's sign-in: only hashes on disk, pairing over standard input, revoking, and the bearer check."""

import argparse
import contextlib
import hashlib
import io
import json
import threading
import time
from pathlib import Path
from unittest.mock import patch

from support import TOKEN, WINDOWS, DeckTest, private

from deck import config, tokens


def sha256(token):
    return hashlib.sha256(token.encode()).hexdigest()


class TokensTest(DeckTest):
    def test_sign_in_keeps_only_hashes_and_pairs_over_standard_input(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.assertEqual(tokens.pair(TOKEN, "vscode-default"), {"label": "vscode-default", "pairs": 1})
        saved = config.HOME / "token.hash"
        self.assertTrue(private(saved))
        self.assertNotIn(TOKEN, saved.read_text(encoding="utf-8"))
        [entry] = json.loads(saved.read_text(encoding="utf-8"))["pairs"]
        self.assertEqual((set(entry), entry["label"]), ({"label", "scrypt", "paired"}, "vscode-default"))
        self.assertEqual({key: entry["scrypt"][key] for key in ("n", "r", "p")}, {"n": 2 ** 14, "r": 8, "p": 1})
        self.assertRegex(entry["scrypt"]["salt"], "^[0-9a-f]{32}$")
        self.assertRegex(entry["scrypt"]["hash"], "^[0-9a-f]{64}$")
        self.assertNotIn(sha256(TOKEN), saved.read_text(encoding="utf-8"))
        check = tokens.Checker()
        self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        for refused in ("", TOKEN, f"Bearer {TOKEN} ", f"bearer {TOKEN}", f"Bearer {TOKEN[:-1]}x", "Bearer short"):
            self.assertFalse(check.allowed(refused), refused)
        # Pairing a label again replaces it; a running deck sees each change without a restart.
        other = "other-token-" + "1" * 31
        tokens.pair(other, "vscode-default")
        self.assertEqual((check.allowed(f"Bearer {other}"), check.allowed(f"Bearer {TOKEN}")), (True, False))
        for number in range(3):
            tokens.pair(f"profile-{number}-" + "2" * 33, f"vscode-{number}")
        with self.assertRaisesRegex(ValueError, "4 clients are paired already"):
            tokens.pair(TOKEN, "vscode-fifth")
        self.assertEqual([entry["label"] for entry in tokens.listing()], ["vscode-default", "vscode-0", "vscode-1", "vscode-2"])
        self.assertNotIn("scrypt", json.dumps(tokens.listing()))
        tokens.revoke("vscode-default")
        self.assertFalse(check.allowed(f"Bearer {other}"))
        with self.assertRaisesRegex(ValueError, "No client is paired as vscode-default"):
            tokens.revoke("vscode-default")
        for label, token in (("-x", TOKEN), ("a b", TOKEN), ("ok", "short"), ("ok", TOKEN + " "), ("ok", None)):
            with self.assertRaises(ValueError):
                tokens.pair(token, label)
        if WINDOWS:
            return  # there its access list says who may write it: test_windows refuses one others may reach
        # A token.hash anyone else could write lets no one in.
        saved.chmod(0o666)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertFalse(check.allowed(f"Bearer profile-0-{'2' * 33}"))
        self.assertIn("only you can write", said.getvalue())
        saved.chmod(0o600)

    def legacy(self, *pairs, revoked=()):
        """A token.hash as an older deck wrote it: the sha256 of each (label, token)."""
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.write([{"label": label, "sha256": sha256(token), "paired": 1} for label, token in pairs], revoked)

    def test_a_paired_token_signs_in_again_after_a_restart_and_a_wrong_one_never(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "vscode-default")
        self.assertTrue(tokens.Checker().allowed(f"Bearer {TOKEN}"))
        restarted = tokens.Checker()  # a new process: nothing remembered
        self.assertFalse(restarted.allowed(f"Bearer {TOKEN[:-1]}x"))
        self.assertTrue(restarted.allowed(f"Bearer {TOKEN}"))
        self.assertFalse(restarted.allowed(f"Bearer {TOKEN[:-1]}x"))  # remembering one token lets no other in

    def test_an_older_sha256_entry_is_rewritten_as_scrypt_on_first_use(self):
        other = "other-token-" + "1" * 31
        self.legacy(("vscode-default", TOKEN), ("vscode-other", other), revoked=["vscode-gone"])
        check = tokens.Checker()
        self.assertFalse(check.allowed(f"Bearer {TOKEN[:-1]}x"))
        self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        saved = json.loads((config.HOME / "token.hash").read_text(encoding="utf-8"))
        self.assertEqual([sorted(entry) for entry in saved["pairs"]],
                         [["label", "paired", "scrypt"], ["label", "paired", "sha256"]])
        self.assertEqual((saved["pairs"][0]["label"], saved["pairs"][0]["paired"], saved["revoked"]),
                         ("vscode-default", 1, ["vscode-gone"]))
        self.assertNotIn(sha256(TOKEN), json.dumps(saved))
        self.assertNotIn(TOKEN, json.dumps(saved))
        # The rewritten entry still lets it in, in this process and the next.
        self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        self.assertTrue(tokens.Checker().allowed(f"Bearer {TOKEN}"))
        # Revoked before it was used, an older entry lets no one in, and is not written back.
        tokens.revoke("vscode-other")
        self.assertFalse(check.allowed(f"Bearer {other}"))
        self.assertFalse(tokens.Checker().allowed(f"Bearer {other}"))
        saved = json.loads((config.HOME / "token.hash").read_text(encoding="utf-8"))
        self.assertEqual(([entry["label"] for entry in saved["pairs"]], saved["revoked"]),
                         (["vscode-default"], ["vscode-gone", "vscode-other"]))
        # Revoked after it was upgraded and remembered, it is refused too.
        tokens.revoke("vscode-default")
        self.assertFalse(check.allowed(f"Bearer {TOKEN}"))
        self.assertFalse(check.known(TOKEN))

    def test_every_older_entry_of_one_token_is_rewritten_each_under_its_own_salt(self):
        self.legacy(("vscode-default", TOKEN), ("vscode-copy", TOKEN))
        check = tokens.Checker()
        self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        text = (config.HOME / "token.hash").read_text(encoding="utf-8")
        saved = json.loads(text)["pairs"]
        self.assertEqual([sorted(entry) for entry in saved], [["label", "paired", "scrypt"]] * 2)
        self.assertNotIn(sha256(TOKEN), text)
        self.assertNotEqual(saved[0]["scrypt"]["salt"], saved[1]["scrypt"]["salt"])
        # Both stay remembered: revoking one label leaves the other letting the token in without scrypt.
        tokens.revoke("vscode-default")
        with patch("deck.tokens.hashlib.scrypt", wraps=hashlib.scrypt) as scrypt:
            self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        self.assertEqual(scrypt.call_count, 0)

    def test_an_older_entry_that_could_not_be_rewritten_is_rewritten_on_the_next_request(self):
        self.legacy(("vscode-default", TOKEN))
        check = tokens.Checker()
        with patch("deck.tokens.write", side_effect=OSError("No space left on device")), \
                contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertTrue(check.allowed(f"Bearer {TOKEN}"))  # its sha256 passed: it is let in all the same
        self.assertIn("could not be rewritten as scrypt", said.getvalue())
        self.assertIn(sha256(TOKEN), (config.HOME / "token.hash").read_text(encoding="utf-8"))
        self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
        text = (config.HOME / "token.hash").read_text(encoding="utf-8")
        self.assertNotIn(sha256(TOKEN), text)
        self.assertEqual(sorted(json.loads(text)["pairs"][0]), ["label", "paired", "scrypt"])

    def test_two_first_requests_at_once_with_one_token_both_sign_in_on_one_scrypt(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "vscode-default")
        check = tokens.Checker()
        both, asked, lock, real = threading.Barrier(2, timeout=10), [0], threading.Lock(), tokens.Checker.recalled

        def recalled(self, entries, mac):
            with lock:
                asked[0] += 1
                first = asked[0] <= 2
            if first:  # each request looks in what is remembered before either has run scrypt
                both.wait()
            return real(self, entries, mac)
        answers = []
        with patch.object(tokens.Checker, "recalled", recalled), \
                patch("deck.tokens.hashlib.scrypt", wraps=hashlib.scrypt) as scrypt:
            threads = [threading.Thread(target=lambda: answers.append(check.allowed(f"Bearer {TOKEN}"))) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((answers, scrypt.call_count), ([True, True], 1))

    def test_a_thousand_signed_in_requests_run_scrypt_once(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "vscode-default")
        check = tokens.Checker()
        with patch("deck.tokens.hashlib.scrypt", wraps=hashlib.scrypt) as scrypt:
            self.assertFalse(check.known(TOKEN))  # not sent yet, so it cannot be in the deck's output
            for _ in range(1000):
                self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
            self.assertTrue(check.known(TOKEN))
            self.assertFalse(check.known("x" * 43))
        self.assertEqual(scrypt.call_count, 1)

    def test_wrong_bearers_run_scrypt_one_at_a_time(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "vscode-default")
        check = tokens.Checker()
        running, most, done, lock, real = [0], [0], [0], threading.Lock(), hashlib.scrypt

        def scrypt(*args, **kwargs):
            with lock:
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.01)
            answer = real(*args, **kwargs)
            with lock:
                running[0] -= 1
                done[0] += 1
            return answer
        with patch("deck.tokens.hashlib.scrypt", scrypt):
            threads = [threading.Thread(target=check.allowed, args=(f"Bearer wrong-{number}-" + "3" * 40,))
                       for number in range(8)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual((done[0], most[0]), (8, 1))  # each wrong bearer ran its scrypt, and never two at once

    def test_scrypt_settings_out_of_bounds_are_refused(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "vscode-default")
        saved = config.HOME / "token.hash"
        good = json.loads(saved.read_text(encoding="utf-8"))
        for change in ({"n": 3000}, {"n": 2 ** 30}, {"r": 0}, {"p": 99}, {"r": True}, {"salt": "00"}, {"hash": "zz"},
                       {"extra": 1}):
            entry = good["pairs"][0] | {"scrypt": good["pairs"][0]["scrypt"] | change}
            saved.write_text(json.dumps({"pairs": [entry]}), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "not the deck's list"):
                tokens.read()
        both = good["pairs"][0] | {"sha256": sha256(TOKEN)}
        saved.write_text(json.dumps({"pairs": [both]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "not the deck's list"):
            tokens.read()

    def test_a_token_hash_that_is_a_link_is_refused(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        target = Path(self.temp.name) / "elsewhere.json"
        target.write_text('{"pairs": []}\n', encoding="utf-8")
        (config.HOME / "token.hash").symlink_to(target)
        with self.assertRaisesRegex(ValueError, "could not be read"):
            tokens.read()

    def deck_pair(self, *args, given=""):
        """`deck pair <args> --json`, with `given` on standard input: its exit code and its JSON answer."""
        parser = argparse.ArgumentParser()
        parser.add_argument("--label")
        parser.add_argument("--revoke")
        parser.add_argument("--list", action="store_true")
        parser.add_argument("--unless-revoked", action="store_true")
        parser.add_argument("--json", action="store_true")
        printed = io.StringIO()
        code = 0
        with patch("sys.stdin", io.StringIO(given)), contextlib.redirect_stdout(printed):
            try:
                tokens.command(parser.parse_args([*args, "--json"]))
            except SystemExit as stop:
                code = stop.code
        return code, json.loads(printed.getvalue())

    def test_deck_pair_reads_the_token_on_standard_input(self):
        home = config.HOME
        self.assertEqual(self.deck_pair("--label", "vscode-default", given=TOKEN + "\n"),
                         (0, {"ok": True, "label": "vscode-default", "pairs": 1}))
        self.assertEqual(self.deck_pair("--list")[1]["pairs"][0]["label"], "vscode-default")
        code, said = self.deck_pair("--label", "vscode-default", given="not a token")
        self.assertEqual((code, said["ok"]), (1, False))
        self.assertEqual(self.deck_pair("--revoke", "vscode-default"), (0, {"ok": True, "revoked": "vscode-default"}))
        self.assertEqual(json.loads((home / "token.hash").read_text(encoding="utf-8")), {"pairs": [], "revoked": ["vscode-default"]})
        # The extension pairing by itself (Start, or after a 401) is refused for a revoked label; the owner's
        # explicit pairing (Reset sign-in, or a terminal) clears the mark.
        code, said = self.deck_pair("--label", "vscode-default", "--unless-revoked", given=TOKEN + "\n")
        self.assertEqual((code, said["ok"]), (1, False))
        self.assertIn("Reset sign-in", said["error"])
        self.assertEqual(self.deck_pair("--list")[1], {"ok": True, "pairs": [], "revoked": ["vscode-default"]})
        self.assertEqual(self.deck_pair("--label", "vscode-default", given=TOKEN + "\n")[0], 0)
        self.assertEqual(json.loads((home / "token.hash").read_text(encoding="utf-8"))["pairs"][0]["label"], "vscode-default")
        self.assertNotIn("revoked", json.loads((home / "token.hash").read_text(encoding="utf-8")))
        self.assertEqual(self.deck_pair("--label", "vscode-default", "--unless-revoked", given=TOKEN + "\n")[0], 0)
        # A label never revoked pairs with --unless-revoked like any other.
        self.assertEqual(self.deck_pair("--label", "vscode-other", "--unless-revoked", given="other-token-" + "1" * 31 + "\n")[0], 0)
        # Asked for nothing it can do, it says what it takes.
        code, said = self.deck_pair()
        self.assertEqual((code, said["ok"]), (1, False))
        self.assertIn("--label <name>", said["error"])

    def test_deck_pair_in_a_terminal_answers_in_words(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        printed = io.StringIO()
        with patch("sys.stdin", io.StringIO(TOKEN)), contextlib.redirect_stdout(printed):
            tokens.command(argparse.Namespace(label="vscode-default", revoke=None, list=False, unless_revoked=False, json=False))
            tokens.command(argparse.Namespace(label=None, revoke="vscode-default", list=False, unless_revoked=False, json=False))
            tokens.command(argparse.Namespace(label=None, revoke=None, list=True, unless_revoked=False, json=False))
        self.assertEqual(printed.getvalue().splitlines(), [
            f"Paired vscode-default; 1 of {tokens.MOST} clients can sign in", "vscode-default can no longer sign in",
            "vscode-default  revoked: Reset sign-in in that profile pairs it again"])
        with self.assertRaisesRegex(ValueError, "No client is paired as ghost"):
            tokens.command(argparse.Namespace(label=None, revoke="ghost", list=False, unless_revoked=False, json=False))
