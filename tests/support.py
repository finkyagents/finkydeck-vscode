"""What the deck's tests share: a throwaway deck home, a git checkout, the fake sign-in token, and the
redaction cases that the extension's tests read too."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from deck import config

ROOT = Path(__file__).resolve().parent.parent
TOKEN = "test-token-" + "0" * 32  # a fake sign-in token, of the shape the extension makes: 43 characters


def redact_cases():
    """vscode/test/redact-cases.json, each case's text joined from the parts it is written in there."""
    cases = json.loads((ROOT / "vscode" / "test" / "redact-cases.json").read_text(encoding="utf-8"))
    for case in cases["cases"]:
        case["text"] = "".join(case["text"])
    return cases


REDACT_CASES = redact_cases()


def git_checkout(path):
    """An empty git repository at `path`, on main."""
    subprocess.run(["git", "init", "-q", "-b", "main", path], check=True)
    return path


class DeckTest(unittest.TestCase):
    """A test whose deck home is a throwaway folder: config.HOME is <temp>/home while it runs."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        patcher = patch("deck.config.HOME", Path(self.temp.name).resolve() / "home")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(config.remote_repo.cache_clear)  # it caches by path, and each test's paths are new

    def write_config(self, text):
        config.HOME.mkdir(parents=True, exist_ok=True)
        (config.HOME / "config.toml").write_text(text, encoding="utf-8")
