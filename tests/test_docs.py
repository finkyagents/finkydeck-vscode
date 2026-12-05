"""The documentation against the code: each deck setting, VS Code setting and API call is described, the
links between the documents resolve, and both READMEs state the platforms the same way."""

import json
import re
import unittest
from pathlib import Path

from deck import config, web

ROOT = Path(__file__).resolve().parent.parent
DOCS = ["README.md", "vscode/README.md", "SECURITY.md", "CONTRIBUTING.md",
        *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "docs").glob("*.md"))]
PLATFORM = "macOS only (public preview); Windows next"
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


def prose(text):
    """The text outside code blocks and code spans, where a link is a link rather than an example of one."""
    text = re.sub(r"^```.*?^```", "", text, flags=re.MULTILINE | re.DOTALL)
    text = re.sub(r"^(?: {4}|\t).*$", "", text, flags=re.MULTILINE)
    return re.sub(r"`[^`\n]*`", "", text)


def anchors(text):
    """The anchors GitHub gives a document's headings: lower case, punctuation dropped, spaces as dashes."""
    found = set()
    for heading in re.findall(r"^#{1,6} +(.+?) *$", text, re.MULTILINE):
        found.add(re.sub(r"[^\w\- ]", "", heading.lower()).replace(" ", "-"))
    return found


class DocumentsTest(unittest.TestCase):
    def test_each_document_is_there(self):
        for path in (*DOCS[:4], "docs/settings.md", "docs/board.md", "docs/api.md", "docs/public-private.md"):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())

    def test_relative_links_resolve(self):
        for path in DOCS:
            for target in LINK.findall(prose(read(path))):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(path=path, target=target):
                    file, _, anchor = target.partition("#")
                    where = (ROOT / path).parent / file if file else ROOT / path
                    self.assertTrue(where.exists(), f"{path} links to {target}, which is not there")
                    if anchor and where.suffix == ".md":
                        self.assertIn(anchor, anchors(where.read_text(encoding="utf-8")))

    def test_both_readmes_state_the_platforms(self):
        for path in ("README.md", "vscode/README.md"):
            with self.subTest(path=path):
                text = read(path)
                self.assertIn(PLATFORM, text)
                self.assertRegex(text, r"Linux and WSL are not supported")


class SettingsDocTest(unittest.TestCase):
    def test_each_deck_setting_is_described(self):
        text = read("docs/settings.md")
        for item in config.SCHEMA:
            with self.subTest(key=item.key):
                self.assertIn(f"`{item.key}`", text)

    def test_each_vscode_setting_is_described(self):
        package = json.loads(read("vscode/package.json"))
        text = read("docs/settings.md")
        for key in package["contributes"]["configuration"]["properties"]:
            with self.subTest(key=key):
                self.assertIn(f"`{key}`", text)


def api_calls():
    """Each call the deck answers, as "METHOD /api/path", with a task's id written <id>."""
    calls = {f"{method} {path}" for method, path in web.DECK_CALLS}
    calls |= {f"{method} {path}" for method, paths in web.BOARD_ROUTES.items() for path in paths}
    calls |= {"GET /api/events", "GET /api/task/<id>"}
    actions = re.search(r"\(\?:/\(([^)]+)\)\)", web.TASK_PATH.pattern)
    assert actions is not None
    for action in actions[1].split("|"):
        calls.add(f"{'GET' if action in web.TASK_READS else 'POST'} /api/task/<id>/{action}")
    return calls


class ApiDocTest(unittest.TestCase):
    def test_each_call_is_described(self):
        text = read("docs/api.md")
        calls = api_calls()
        self.assertIn("POST /api/task/<id>/accept", calls)
        for call in sorted(calls):
            with self.subTest(call=call):
                self.assertIn(f"`{call}", text)


if __name__ == "__main__":
    unittest.main()
