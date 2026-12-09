"""Redaction: the patterns against the cases the extension shares, the deck's own token, and deck.log."""

import contextlib
import http.client
import io
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from support import REDACT_CASES, ROOT, TOKEN, DeckTest, private
from windows_gaps import skip_gaps

from deck import config, redact, system, tokens

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

FAKE = REDACT_CASES["cases"][2]  # a fake GitHub token, in a line
BODY = ["MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7", "FAKEFAKEFAKEbodyline2xyzFAKEFAKEFAKE"]  # lines of a fake key's body
BEGIN = "".join(("-----BEGIN PRIV", "ATE KEY-----\n"))  # joined at run time, so that a secret scanner does not take
# the test, or its bytecode, for a key: Python joins added literals when it compiles them


def strings_in(values):
    """Every string among compiled constants, those of nested functions, classes and tuples too."""
    for value in values:
        if isinstance(value, str):
            yield value
        elif isinstance(value, types.CodeType):
            yield from strings_in(value.co_consts)
        elif isinstance(value, (tuple, frozenset)):
            yield from strings_in(value)


class RedactTest(DeckTest):
    def test_no_fake_key_header_comes_out_whole_once_the_tests_are_compiled(self):
        # Python joins string literals that are added or written side by side when it compiles them, so a header
        # split in the source can still be whole in the bytecode a secret scanner reads.
        for path in sorted((ROOT / "tests").glob("*.py")):
            code = compile(path.read_text(encoding="utf-8"), str(path), "exec")
            whole = [text for text in strings_in([code]) if redact.BEGIN_KEY.search(text)]
            self.assertEqual(whole, [], path.name)

    def test_redaction_matches_the_cases_the_extension_shares(self):
        self.assertEqual({case["kind"] for case in REDACT_CASES["cases"]}, set(redact.KINDS))
        for case in REDACT_CASES["cases"]:
            self.assertEqual(redact.redact(case["text"]), case["redacted"], case["kind"])
            self.assertIn(case["kind"], redact.found(case["text"]))
            self.assertEqual(redact.found(case["redacted"]), [], case["kind"])
        for text in REDACT_CASES["clean"]:
            self.assertEqual((redact.redact(text), redact.found(text)), (text, []), text)

    def test_the_decks_own_token_is_redacted_once_serve_points_redact_at_its_sign_in(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        tokens.pair(TOKEN, "test")
        self.assertEqual(redact.redact(f"GET /api/{TOKEN} 404"), f"GET /api/{TOKEN} 404")  # nothing known yet
        check = tokens.Checker()
        with patch("deck.redact.KNOWN", check.known):
            self.assertEqual(redact.redact(f"GET /api/{TOKEN} 404"), f"GET /api/{TOKEN} 404")  # not sent to this deck yet
            self.assertTrue(check.allowed(f"Bearer {TOKEN}"))
            self.assertEqual(redact.redact(f"GET /api/{TOKEN} 404"), "GET /api/«redacted:deck-token» 404")
            self.assertEqual(redact.redact("x" * 43), "x" * 43)  # of its shape, but not paired

    def log(self, max_bytes=1_000_000):
        """A deck.log writer in the test's home, closed when the test ends; its path."""
        config.HOME.mkdir(parents=True, exist_ok=True)
        path = config.HOME / "deck.log"
        log = redact.Log(path, max_bytes=max_bytes, keep=2, fds=())
        self.addCleanup(log.close)
        return log, path

    def test_deck_log_is_private_redacted_and_rotates(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        path = config.HOME / "deck.log"
        path.write_text("from before\n", encoding="utf-8")
        path.chmod(0o644)
        log, _ = self.log(max_bytes=200)
        self.assertTrue(private(path))
        for number in range(12):
            log.write(f"line {number:02} {FAKE['text']}\n")
        names = sorted(item.name for item in config.HOME.iterdir())
        self.assertEqual(names, ["deck.log", "deck.log.1", "deck.log.2"])
        for name in names:
            text = (config.HOME / name).read_text(encoding="utf-8")
            self.assertLessEqual(len(text.encode()), 200)
            self.assertNotIn("ghp_FAKE", text)
            self.assertTrue(private(config.HOME / name))
        self.assertIn("line 11", path.read_text(encoding="utf-8"))
        self.assertNotIn("from before", "".join((config.HOME / name).read_text(encoding="utf-8") for name in names))  # rotated out

    def test_a_secret_split_across_writes_is_redacted_whole(self):
        # print() writes its text and newline apart, and a private key can come a line at a time, its BEGIN and
        # END lines split too. Its body never reaches the log.
        log, path = self.log()
        for piece in ("before ", "-----BEGIN RSA PRI", "VATE KEY-----\n", BODY[0], "\n", BODY[1] + "\n-----END RSA ",
                      "PRIVATE KEY-----", "\nafter ", FAKE["text"][:9], FAKE["text"][9:], "\n", "unfinished"):
            log.write(piece)
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text, f"before «redacted:private-key»\nafter {FAKE['redacted']}\n")
        log.close()
        self.assertEqual(path.read_text(encoding="utf-8"), text + "unfinished")  # a last line that never ended, at close

    def test_a_key_whose_end_never_comes_leaves_nothing_of_itself(self):
        log, path = self.log()
        log.write(BEGIN)
        for _ in range(3000):
            log.write(BODY[1] + "\n")
        log.close()
        self.assertNotIn("FAKEFAKE", path.read_text(encoding="utf-8"))
        self.assertEqual(path.read_text(encoding="utf-8"), "«redacted:private-key»")

    def test_nothing_after_a_begin_is_written_until_its_end(self):
        # Up to KEY_MOST, whatever it looks like: a body quoted in pretty-printed JSON, PEM headers, blank lines,
        # \n escapes, even lines that look like log records.
        log, path = self.log()
        for piece in ("".join(("-----BEGIN RSA PRIV", "ATE KEY-----\n")), "Proc-Type: 4,ENCRYPTED\n", "DEK-Info: AES-128-CBC,FAKE\n",
                      "\n", f'  "{BODY[0]}",\n', "  " + BODY[1] + "\\n" + BODY[1] + "\n", "[deck] not a key line\n",
                      "-----END RSA PRIVATE KEY-----\n", f"after {FAKE['text']}\n"):
            log.write(piece)
        log.close()
        self.assertEqual(path.read_text(encoding="utf-8"), f"«redacted:private-key»\nafter {FAKE['redacted']}\n")

    def test_a_begin_with_no_end_hides_at_most_key_most_of_the_log(self):
        # Past KEY_MOST, the first line that can't be a key's body ends the key. That line goes too; every line
        # after it is logged, its own secrets redacted.
        log, path = self.log()
        log.write(BEGIN)
        for number in range(redact.KEY_MOST // len("[deck] hidden record 00000\n") + 10):
            log.write(f"[deck] hidden record {number:05}\n")
        for piece in ("GET /api/state 200\n", f"later {FAKE['text']}\n"):
            log.write(piece)
        log.close()
        text = path.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("«redacted:private-key»[deck] hidden record"), text[:80])
        self.assertNotIn("hidden record 00000", text)
        self.assertLess(text.count("hidden record"), 20)
        self.assertTrue(text.endswith(f"GET /api/state 200\nlater {FAKE['redacted']}\n"))

    def test_a_key_shaped_line_cut_at_line_most_leaves_nothing_of_itself(self):
        # Even when the line then turns out not to be a key.
        log, path = self.log()
        log.write(BEGIN)
        log.write("QUJD" * (redact.LINE_MOST // 4 + 100))
        for piece in ("QUJDQUJD then: not a key\n", "after\n"):
            log.write(piece)
        log.close()
        self.assertEqual(path.read_text(encoding="utf-8"), "«redacted:private-key»after\n")

    def test_serve_writes_deck_log_itself_only_when_its_standard_error_is_that_file(self):
        written = io.StringIO()
        stream = redact.Redacting(written)
        for piece in ("".join(("-----BEGIN EC PRIV", "ATE KEY-----")), "\n" + BODY[0] + "\n", "-----END EC PRIVATE KEY-----\n"):
            stream.write(piece)
        self.assertEqual(written.getvalue(), "«redacted:private-key»\n")
        # Otherwise it wraps each stream as it is.
        config.HOME.mkdir(parents=True, exist_ok=True)
        with (config.HOME / "deck.log").open("a", encoding="utf-8") as stderr:
            _out, err = redact.install(config.HOME, stdout=stderr, stderr=stderr)
            self.addCleanup(err.close)
            self.assertIsInstance(err, redact.Log)
        _out, err = redact.install(config.HOME, stdout=io.StringIO(), stderr=io.StringIO())
        self.assertIsInstance(err, redact.Redacting)

    def as_if_on_windows(self, alone):
        """Windows's private-file calls, faked: user_alone answers `alone` in turn, held opens the path it is given,
        keep_to_user notes what it was given, and the log opens as os.open opens it; os has no fchmod. What
        keep_to_user was given."""
        kept, answers = [], iter(alone)

        @contextlib.contextmanager
        def held(path):
            yield f"held {Path(path).name}"

        stack = contextlib.ExitStack()
        for name, value in (("WINDOWS", True), ("user_alone", lambda _target: next(answers)), ("held", held),
                            ("keep_to_user", kept.append), ("open_movable", lambda path, flags, mode, dir_fd=None: os.open(path, flags, mode))):
            stack.enter_context(patch.object(system, name, value))
        stack.enter_context(patch.object(os, "fchmod", side_effect=AttributeError("Windows has no os.fchmod"), create=True))
        self.addCleanup(stack.close)
        return kept, stack

    def test_on_windows_deck_log_is_made_the_users_alone_through_its_access_list(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "deck.log").write_text("from before\n", encoding="utf-8")
        kept, stack = self.as_if_on_windows([False, True])
        log, path = self.log()
        self.assertEqual(kept, ["held deck.log"])
        log.write(f"now {FAKE['text']}\n")
        log.close()
        stack.close()
        self.assertEqual(path.read_text(encoding="utf-8"), f"from before\nnow {FAKE['redacted']}\n")
        # One already the user's alone is left as it is.
        kept, _ = self.as_if_on_windows([True])
        self.log()
        self.assertEqual(kept, [])

    def test_on_windows_a_deck_log_replaced_while_it_was_made_private_is_refused(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        kept, _ = self.as_if_on_windows([False, False])
        with self.assertRaisesRegex(OSError, "was replaced while the deck made it yours alone"):
            redact.Log(config.HOME / "deck.log", fds=())
        self.assertEqual(kept, ["held deck.log"])


def loopback_refused():
    """Whether this machine refuses a port on 127.0.0.1, as a sandbox may that runs the tests."""
    try:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
    except PermissionError:
        return True
    return False


class StartTest(DeckTest):
    @unittest.skipIf(loopback_refused(), "this machine refuses a port on 127.0.0.1, which the deck serves on")
    def test_the_deck_started_as_the_extension_starts_it_answers_and_writes_its_own_private_log(self):
        # The extension's Start sends the deck's output to deck.log, so serve writes that file itself. git alone is
        # on the deck's PATH, with the Python it runs on: no agent's command line is found, and none is run.
        home = config.HOME
        folders = {str(Path(shutil.which("git")).parent), str(Path(sys.executable).parent)}
        env = {**os.environ, "FINKYDECK_HOME": str(home), "PATH": os.pathsep.join(sorted(folders)),
               "CLAUDE_CONFIG_DIR": self.temp.name, "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run([sys.executable, "-m", "deck", "init"], cwd=ROOT, env=env, check=True, capture_output=True, timeout=60)
        log = home / "deck.log"
        with log.open("ab") as output:
            deck = subprocess.Popen([sys.executable, "-m", "deck", "serve", "--port", "0"], cwd=ROOT, env=env,
                                    stdin=subprocess.DEVNULL, stdout=output, stderr=output)
        self.addCleanup(deck.wait, 30)
        self.addCleanup(deck.terminate)
        port, waited = None, time.monotonic()
        while port is None and time.monotonic() - waited < 60:
            self.assertIsNone(deck.poll(), log.read_text(encoding="utf-8", errors="replace"))
            found = re.search(r"FinkyDeck API at http://127\.0\.0\.1:(\d+)/api/", log.read_text(encoding="utf-8", errors="replace"))
            port = int(found[1]) if found else time.sleep(0.1)
        self.assertIsNotNone(port, log.read_text(encoding="utf-8", errors="replace"))
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self.addCleanup(connection.close)
        connection.request("GET", "/")
        response = connection.getresponse()
        self.assertEqual((response.status, response.read()), (200, b"FinkyDeck API. Use the VS Code extension.\n"))
        self.assertTrue(private(log))

