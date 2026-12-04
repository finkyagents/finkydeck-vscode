"""The API's sign-in: only hashes on disk, pairing over standard input, revoking, and the bearer check."""

import argparse
import contextlib
import io
import json
from pathlib import Path
from unittest.mock import patch

from support import TOKEN, DeckTest

from deck import config, tokens


class TokensTest(DeckTest):
    def test_sign_in_keeps_only_hashes_and_pairs_over_standard_input(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.assertEqual(tokens.pair(TOKEN, "vscode-default"), {"label": "vscode-default", "pairs": 1})
        saved = config.HOME / "token.hash"
        self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(TOKEN, saved.read_text(encoding="utf-8"))
        self.assertEqual([entry["sha256"] for entry in json.loads(saved.read_text(encoding="utf-8"))["pairs"]],
                         [tokens.digest(TOKEN)])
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
        self.assertNotIn("sha256", json.dumps(tokens.listing()))
        tokens.revoke("vscode-default")
        self.assertFalse(check.allowed(f"Bearer {other}"))
        with self.assertRaisesRegex(ValueError, "No client is paired as vscode-default"):
            tokens.revoke("vscode-default")
        for label, token in (("-x", TOKEN), ("a b", TOKEN), ("ok", "short"), ("ok", TOKEN + " "), ("ok", None)):
            with self.assertRaises(ValueError):
                tokens.pair(token, label)
        # A token.hash anyone else could write lets no one in.
        saved.chmod(0o666)
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.assertFalse(check.allowed(f"Bearer profile-0-{'2' * 33}"))
        self.assertIn("only you can write", said.getvalue())
        saved.chmod(0o600)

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
