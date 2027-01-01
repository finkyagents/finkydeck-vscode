"""scripts/check_docs.py: the guides' links on any checkout, and a built .vsix against the commit it is released from.
Each test checks a small repository of its own, so none depends on whether this one is ready for a release."""

import hashlib
import io
import json
import socket
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from support import git_checkout

from deck import vsix
from scripts import check_docs

HOME = "https://github.com/octo/widget"
NOTICE = f"""<!-- development-notice:start -->
> On the `main` branch these are development guides. Read [the published guides]({HOME}/tree/v1.1.0/docs).
<!-- development-notice:end -->
"""
PAGES = {
    "README.md": f"# Widget\n\n[Get started]({HOME}/blob/v1.1.0/docs/old-start.md), [policy](SECURITY.md), "
                 f"[latest]({HOME}/releases/latest)\n",
    "SECURITY.md": f"# Security\n\n## Trust\n\n[Report]({HOME}/security/advisories/new)\n",
    "docs/index.md": f"""# Guides

{NOTICE}
[Install](getting-started.md), [with an agent](getting-started/agent-assisted-setup.md), [try it](first-task.md),
[layout](public-private.md#choose-a-layout), [model](settings.md#which-model-and-effort-runs)
""",
    "docs/getting-started.md": f"# Get started\n\n[Trust]({HOME}/blob/v1.2.0/SECURITY.md#trust), [releases]({HOME}/releases)\n",
    "docs/getting-started/agent-assisted-setup.md": "# An agent's help\n\n[By hand](../getting-started.md#get-started)\n",
    "docs/first-task.md": "# First task\n\n![A task](images/task.png)\n",
    "docs/public-private.md": "# Layouts\n\n## Choose a layout\n",
    "docs/settings.md": "# Settings\n\n## Which model and effort runs\n",
    "docs/images/task.png": "a picture",
    "vscode/README.md": f"""# Widget

[Install](#install), [guides](../docs/index.md), [policy](../SECURITY.md#trust), [issues]({HOME}/issues),
[the docs site](https://docs.example.com/widget/)

![A task](../docs/images/task.png)

## Install
""",
    "vscode/CHANGELOG.md": "# Changelog\n\n## 1.2.0\n\n- New.\n\n## 1.1.0\n\n- Old.\n",
    "vscode/package.json": json.dumps({
        "name": "widget", "publisher": "octo", "displayName": "Widget", "description": "A widget", "version": "1.2.0",
        "repository": {"url": f"{HOME}.git"}, "engines": {"vscode": "^1.90.0"}, "icon": "media/icon.png",
        "extensionKind": ["ui"]}),
    "vscode/package-lock.json": json.dumps({"version": "1.2.0", "packages": {"": {"version": "1.2.0"}}}),
    "deck/__main__.py": "print('deck')\n",
    "deck/findings.schema.json": "{}",
    "deck/proposals.schema.json": "{}",
}


class CheckTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root, self.out = Path(temp.name, "repository"), Path(temp.name, "out")
        self.out.mkdir()
        git_checkout(self.root)
        for name in vsix.SHIPPED:
            self.write(f"vscode/{name}", name)
        for name, text in PAGES.items():
            self.write(name, text)

    def write(self, name, text):
        (self.root / name).parent.mkdir(parents=True, exist_ok=True)
        (self.root / name).write_text(text, encoding="utf-8", newline="\n")

    def add(self, name, text):
        self.write(name, (self.root / name).read_text(encoding="utf-8") + text)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, "-c", "user.name=t", "-c", "user.email=t@example.com",
                               "-c", "commit.gpgsign=false", *args], check=True, capture_output=True, text=True).stdout

    def package(self):
        """The .vsix of a commit of what the repository holds now, built by the deck's own packager."""
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", "Release")
        with patch.multiple(vsix, SOURCE=self.root / "vscode", RUNTIME=self.root / "deck"):
            return vsix.build(self.out)

    def check(self, *args):
        """The check's exit code and what it printed; opening a connection fails the test."""
        said = io.StringIO()
        with (patch.object(socket, "socket", side_effect=AssertionError("the network")), redirect_stdout(said),
              redirect_stderr(said)):
            code = check_docs.main([str(arg) for arg in args], root=self.root)
        return code, said.getvalue()

    def assert_fails(self, *words, args=()):
        code, said = self.check(*args)
        self.assertEqual(code, 1, said)
        for word in words:
            self.assertIn(word, said)


class EverydayTest(CheckTest):
    """What every pull request is held to."""

    def test_a_feature_with_no_release_yet_passes(self):
        self.add("docs/settings.md", "\n## A new setting\n\n[Later](first-task.md) `[not a link](nowhere.md)`\n")
        self.write("vscode/CHANGELOG.md", "# Changelog\n\n## Unreleased\n\n- A setting.\n\n## 1.1.0\n\n- Old.\n")
        code, said = self.check()
        self.assertEqual(code, 0, said)

    def test_each_broken_link_names_its_page_its_target_and_a_fix(self):
        for page, link, fix in (
                ("docs/settings.md", "[a](gone.md)", "no such file"),
                ("docs/settings.md", "[a](First-Task.md)", "no such file"),
                ("docs/settings.md", "[a](first-task.md#gone)", "no heading"),
                ("docs/settings.md", "[a](#gone)", "no heading"),
                ("docs/settings.md", "![a](images/gone.png)", "no such file"),
                ("docs/settings.md", '<img alt="a" src="images/gone.png">', "no such file"),
                ("docs/settings.md", "[![a](images/task.png)](gone.md)", "no such file"),
                ("docs/settings.md", "1. Step\n\n    [a](gone.md)", "no such file"),
                ("docs/settings.md", "[a](<gone away.md>)", "no such file"),
                ("docs/settings.md", "[a]: gone.md", "no such file"),
                ("docs/settings.md", "[a][b]\n\n[b]:\n    gone.md", "no such file"),
                ("docs/settings.md", "[a](../SECURITY.md)", f"{HOME}/blob/v1.2.0/SECURITY.md"),
                ("docs/getting-started/agent-assisted-setup.md", "![a](../../vscode/media/icon.png)", "leaves docs/"),
                ("docs/settings.md", f"[a]({HOME}/blob/v1.2.0/GONE.md)", "no such file"),
                ("vscode/README.md", "[a](../docs/gone.md)", "no such file"),
                ("SECURITY.md", "[a](docs/settings.md#gone)", "no heading")):
            with self.subTest(page=page, link=link):
                before = (self.root / page).read_text(encoding="utf-8")
                self.add(page, f"\n{link}\n")
                target = check_docs.links(link)[-1].target
                self.assert_fails(f"{page}:{len((self.root / page).read_text(encoding='utf-8').splitlines())}: {target}: ", fix)
                self.write(page, before)

    def test_an_underlined_heading_has_an_anchor(self):
        self.add("docs/settings.md", "\nFirst steps\n===\n\nThen these\n---\n\n[a](#first-steps), [b](#then-these)\n")
        code, said = self.check()
        self.assertEqual(code, 0, said)
        text = "Same\n===\n\n## Same\n\nSame\n-\n"
        self.assertEqual(check_docs.anchors(text), {"same", "same-1", "same-2"})

    def test_an_underlined_heading_may_start_with_emphasis(self):
        self.add("docs/settings.md", "\n*First steps*\n===\n\n[a](#first-steps)\n")
        code, said = self.check()
        self.assertEqual(code, 0, said)
        text = "**Then** these\n---\n\n***Both*** here\n===\n"
        self.assertEqual(check_docs.anchors(text), {"then-these", "both-here"})

    def test_a_rule_under_anything_but_a_paragraph_makes_no_heading(self):
        for text in ("\n---\n", "- item\n---\n", "- item\nand more\n---\n", "> quoted\n---\n", "| a |\n---\n",
                     "```\ncode\n```\n---\n", "* item\n---\n", "+ item\n---\n", "* * *\n---\n", "___\n---\n", "<!-- note -->\n---\n", "<p>\nwords\n---\n", "[a]: b.md\n---\n"):
            with self.subTest(text=text):
                self.assertEqual(check_docs.anchors(text), set())

    def test_a_guide_the_index_must_lead_to(self):
        (self.root / "docs/first-task.md").unlink()
        self.assert_fails("docs/index.md:", "first-task.md: ", "no such file")
        index = PAGES["docs/index.md"]
        for entry in check_docs.ENTRIES:
            with self.subTest(entry=entry):
                self.write("docs/index.md", index.replace(f"({entry})", "(index.md)"))
                self.assert_fails(f"docs/index.md: {entry}: ", "link it")
        (self.root / "docs/index.md").unlink()
        self.assert_fails("docs/index.md: ", "add it")

    def test_a_picture_or_an_unused_definition_leads_a_reader_nowhere(self):
        index = PAGES["docs/index.md"]
        for text in ("![try it](first-task.md)", '<img alt="try it" src="first-task.md">', "\n\n[try]: first-task.md\n",
                     "![try it][try]\n\n[try]: first-task.md\n", "![try]\n\n[try]: first-task.md\n",
                     "`[try]`\n\n[try]: first-task.md\n",
                     "[try]\n\n[try]: index.md\n[try]: first-task.md\n",
                     '<span title="[try]">Try it</span>\n\n[try]: first-task.md\n',
                     '<span title="[try](first-task.md)">Try it</span>',
                     """<span title='href="first-task.md"'>Try it</span>""",
                     """[Other](index.md '<a href="first-task.md">')""",
                     """[Other](index.md\n'<a href="first-task.md">try</a>')""",
                     """[other]\n\n[other]: index.md '<a href="first-task.md">'\n""",
                     """[other]\n\n[other]: index.md "[try]"\n\n[try]: first-task.md\n""",
                     """\n\n> [Other](index.md\n> '<a href="first-task.md">')\n""",
                     """\n\n> > [Other](\n> > index.md\n> > '<a href="first-task.md">'\n> > )\n""",
                     """\n\n- > [Other](index.md\n  > '<a href="first-task.md">')\n""",
                     # A line with fewer markers carries the quoted paragraph on.
                     """\n\n> [Other\nwords](index.md\n> '<a href="first-task.md">')\n""",
                     """\n\n> > [Other\n> words](index.md\n> > '<a href="first-task.md">')\n""",
                     # A bracket in a tag's attribute neither ends a link's label nor opens one.
                     """[See <span title="]">Other</span>](index.md '<a href="first-task.md">')""",
                     """\n\n> [See <span\n> title="]">Other</span>](index.md '<a href="first-task.md">')\n"""):
            with self.subTest(text=text):
                self.write("docs/index.md", index.replace("[try it](first-task.md)", text))
                self.assert_fails("docs/index.md: first-task.md: ", "link it")

    def test_each_way_of_writing_a_link_leads_a_reader_to_a_guide(self):
        index = PAGES["docs/index.md"]
        for text in ("[try it][Try  It]\n\n[try it]: first-task.md\n", "[try][]\n\n[try]: first-task.md\n",
                     "[try]\n\n[try]:\n  first-task.md\n", "[![go](images/task.png)][try]\n\n[try]: first-task.md\n",
                     "[![go](images/task.png)](first-task.md)", '<a href="first-task.md">try it</a>',
                     "<a title='a > b'\n   href=first-task.md>try it</a>", '<span title="x">[try]</span>\n\n[try]: first-task.md\n',
                     "<br>\n    [try it](first-task.md)",
                     # No link label opens, so what reads as a title is text, and the HTML in it is a real link.
                     """\\[Other](index.md '<a href="first-task.md">try it</a>')""",
                     """Other](index.md '<a href="first-task.md">try it</a>')""",
                     # A quote that starts on the second line ends the paragraph, and the link with it.
                     """[Other](index.md\n> '<a href="first-task.md">try it</a>')""",
                     """\n\n> [Other](index.md\n> > '<a href="first-task.md">try it</a>')\n""",
                     """\n\n> [Other\n> > words](index.md '<a href="first-task.md">try it</a>')\n""",
                     """\n\n> [Other](index.md '<a href="first-task.md">try it</a>'\n> > )\n""",
                     """<span title="[">Other</span>](index.md '<a href="first-task.md">try it</a>')"""):
            with self.subTest(text=text):
                self.write("docs/index.md", index.replace("[try it](first-task.md)", text))
                code, said = self.check()
                self.assertEqual(code, 0, said)

    def test_a_reader_on_main_is_told(self):
        for notice in ("", NOTICE * 2, NOTICE.replace("`main`", "newest"), NOTICE.replace("v1.1.0", "main")):
            with self.subTest(notice=notice):
                self.write("docs/index.md", PAGES["docs/index.md"].replace(NOTICE, notice))
                self.assert_fails("docs/index.md: development-notice: ")

    def test_a_heading_in_code_is_no_heading_and_a_repeated_one_is_numbered(self):
        text = "# Same\n\n```sh\n# comment\n```\n\n## Same\n\n## `deck add` [a link](x.md)\n"
        self.assertEqual(check_docs.anchors(text), {"same", "same-1", "deck-add-a-link"})


class CandidateTest(CheckTest):
    """What a built package is held to before it is released."""

    def test_a_valid_candidate_passes_before_its_tag_exists_and_names_what_it_checked(self):
        package = self.package()
        self.assertEqual(self.git("tag"), "")
        for tag in ((), ("--tag", "v1.2.0"), ("--tag", "v1.2.0-dry-run.7")):
            with self.subTest(tag=tag):
                code, said = self.check("--vsix", package, *tag)
                self.assertEqual(code, 0, said)
                self.assertIn(self.git("rev-parse", "HEAD").strip(), said)
                self.assertIn(hashlib.sha256(package.read_bytes()).hexdigest(), said)

    def test_a_link_of_another_version_stops_it(self):
        for page, link, words in (
                ("docs/settings.md", f"[a]({HOME}/blob/v1.1.0/SECURITY.md)", ("v1.2.0",)),
                ("docs/settings.md", f"[a]({HOME}/blob/main/SECURITY.md)", ("v1.2.0",)),
                ("vscode/README.md", f"[a]({HOME}/blob/main/docs/index.md)", ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", f"<{HOME}/tree/main/docs>", ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", f"![a]({HOME}/raw/main/docs/images/task.png)", ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "![a](https://raw.githubusercontent.com/octo/widget/main/docs/images/task.png)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", f"![a]({HOME}/blob/v1.2.0/docs/images/task.png)", ("extension/README.md:", "/raw/")),
                ("vscode/README.md", "[a](//github.com/octo/widget/blob/main/docs/index.md)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "[a](//raw.githubusercontent.com/octo/widget/main/docs/images/task.png)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "[a](//github.com/octo/widget/blob/v1.2.0/docs/gone.md)",
                 ("extension/README.md:", "no such file")),
                ("vscode/README.md", "[a](//github.com:443/octo/widget/blob/main/docs/index.md)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "[a](https://github.com:443/octo/widget/blob/v1.2.0/docs/gone.md)",
                 ("extension/README.md:", "no such file")),
                ("vscode/README.md", "![a](https://raw.githubusercontent.com:443/octo/widget/main/docs/images/task.png)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "[a](//github.com:0443/octo/widget/blob/main/docs/index.md)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/README.md", "[a](https://github.com:00443/octo/widget/blob/v1.2.0/docs/gone.md)",
                 ("extension/README.md:", "no such file")),
                ("vscode/README.md", "[a](http://github.com:0080/octo/widget/blob/main/docs/index.md)",
                 ("extension/README.md:", "v1.2.0")),
                ("vscode/CHANGELOG.md", "[a](../docs/index.md)", ("extension/CHANGELOG.md:", "full address")),
                ("README.md", f"[a]({HOME}/blob/main/docs/index.md)", ("changelog",)),
                ("README.md", f"[a]({HOME}/tree/v9.0.0/docs)", ("changelog",))):
            with self.subTest(page=page, link=link):
                self.write(page, f"{PAGES[page]}\n{link}\n")
                self.assert_fails(check_docs.links(link)[-1].target, *words, args=("--vsix", self.package()))
                self.write(page, PAGES[page])

    def test_a_missing_page_or_picture_stops_it(self):
        for name in ("docs/first-task.md", "docs/images/task.png"):
            with self.subTest(name=name):
                (self.root / name).unlink()
                self.assert_fails("no such file", args=("--vsix", self.package()))
                self.write(name, PAGES[name])

    def test_the_changelog_opens_with_finished_notes_for_the_version(self):
        for text in ("## Unreleased\n\n- More.\n\n## 1.2.0\n\n- New.\n", "## 1.1.0\n\n- Old.\n", "",
                     "## 1.2.0\n\n<!-- to write -->\n\n## 1.1.0\n\n- Old.\n"):
            with self.subTest(text=text):
                self.write("vscode/CHANGELOG.md", f"# Changelog\n\n{text}")
                self.assert_fails("extension/CHANGELOG.md: ", "## 1.2.0", args=("--vsix", self.package()))

    def test_notes_left_unreleased_anywhere_stop_it(self):
        text = PAGES["vscode/CHANGELOG.md"]
        for heading in ("## Unreleased", "## [unreleased]", " ## Unreleased", "   ##\tUnreleased"):
            with self.subTest(heading=heading):
                self.write("vscode/CHANGELOG.md", text.replace("## 1.1.0", f"{heading}\n\n- More.\n\n## 1.1.0"))
                self.assert_fails("extension/CHANGELOG.md: ", "still has notes", args=("--vsix", self.package()))
        self.write("vscode/CHANGELOG.md", text.replace("## 1.1.0", "## Unreleased\n\n<!-- next -->\n\n## 1.1.0"))
        code, said = self.check("--vsix", self.package())
        self.assertEqual(code, 0, said)

    def test_a_lockfile_of_another_version_in_either_place_stops_it(self):
        for top, root in (("1.1.0", "1.2.0"), ("1.2.0", "1.1.0")):
            with self.subTest(top=top, root=root):
                self.write("vscode/package-lock.json",
                           json.dumps({"version": top, "packages": {"": {"version": root}}}))
                self.assert_fails("vscode/package-lock.json: version: ", "npm install", args=("--vsix", self.package()))

    def test_a_package_of_another_commit_version_or_tag_stops_it(self):
        package = self.package()
        self.assert_fails("v1.3.0", "v1.2.0", args=("--vsix", package, "--tag", "v1.3.0"))
        self.write("deck/late.py", "")
        self.assert_fails("deck/late.py", "commit", args=("--vsix", package))
        self.package()  # the commit moves on; a package of the one before is read below
        for name, text in (("deck/__main__.py", "print('other')\n"), ("vscode/README.md", "# Other\n"),
                           ("vscode/package.json", PAGES["vscode/package.json"].replace("1.2.0", "1.3.0")),
                           ("vscode/package-lock.json", '{"version": "1.3.0"}')):
            with self.subTest(name=name):
                stale = self.package().replace(self.out / "stale.vsix")
                before = (self.root / name).read_text(encoding="utf-8")
                self.write(name, text)
                self.package()
                self.assert_fails(Path(name).name, args=("--vsix", stale.replace(self.out / "widget-1.2.0.vsix")))
                self.write(name, before)

    def test_the_command_line_fails_on_a_file_that_is_no_package(self):
        broken = self.out / "widget-1.2.0.vsix"
        broken.write_bytes(b"not a zip")
        script = Path(check_docs.__file__)
        done = subprocess.run([sys.executable, script, "--vsix", broken], capture_output=True, text=True, check=False)
        self.assertEqual(done.returncode, 1)
        self.assertIn("widget-1.2.0.vsix", done.stderr)


if __name__ == "__main__":
    unittest.main()
