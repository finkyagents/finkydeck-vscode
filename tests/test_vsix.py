"""The .vsix builder: what the package carries, the deck inside it, the secrets and home paths it refuses,
and its install into each of your VS Code profiles. `code` is faked."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.vsix") is None:
    raise unittest.SkipTest("deck/vsix.py is not here yet")

import json
import os
import re
import shutil
import struct
import sys
import zipfile
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from support import REDACT_CASES, ROOT, DeckTest, command_line, fake_command

from deck import vsix

cli = command_line()

DECK = Path(vsix.__file__).resolve().parent


class VsixTest(DeckTest):
    def setUp(self):
        """A copy of vscode/ to package, with a stand-in for each shipped file it does not have yet. The changelog
        and the licence get none: the Marketplace shows them as they are, so they must be there."""
        super().setUp()
        self.source = Path(self.temp.name).resolve() / "checkout" / "vscode"
        for name in vsix.SHIPPED:
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            if (vsix.SOURCE / name).is_file():
                shutil.copyfile(vsix.SOURCE / name, self.source / name)
            elif name in ("CHANGELOG.md", "LICENSE"):
                self.fail(f"vscode/{name} is missing")
            else:
                (self.source / name).write_text("# FinkyDeck\n" if name.endswith(".md") else "// stand-in\n", encoding="utf-8")
        patcher = patch("deck.vsix.SOURCE", self.source)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.out = Path(self.temp.name) / "out"
        self.out.mkdir()

    def test_the_package_carries_no_secret_and_no_home_path(self):
        fake = REDACT_CASES["cases"][2]["text"]
        vsix.scan({"extension/ok.js": b"const token = read();\n"})
        for files, said in (({"extension/model.js": fake.encode()}, "looks like a secret (github)"),
                            ({"extension/x.json": b'{"p": "/Volumes/Homes/someone/x"}'}, "this Mac's home folder")):
            with self.assertRaisesRegex(ValueError, re.escape(said)):
                vsix.scan(files, home="/Volumes/Homes/someone")
        vsix.scan({"extension/package.json": b"/Volumes/Homes/someone/checkout"}, allowed={"extension/package.json"}, home="/Volumes/Homes/someone")
        # The package passes, with and without --checkout (which bakes this checkout's path into package.json).
        vsix.build(self.out)
        vsix.build(self.out, checkout=True)
        # A secret in a shipped file stops the build, and no package is written.
        (self.source / "model.js").write_text(fake, encoding="utf-8")
        for stale in self.out.iterdir():
            stale.unlink()
        with self.assertRaisesRegex(ValueError, "The .vsix was not built: extension/model.js holds"):
            vsix.build(self.out)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_the_extension_packages_with_the_deck_inside(self):
        built = vsix.build(self.out)
        with zipfile.ZipFile(built) as archive:
            names = set(archive.namelist())
            package = json.loads(archive.read("extension/package.json"))
            manifest = archive.read("extension.vsixmanifest").decode()
            icon = archive.read(f"extension/{package['icon']}")
            version = archive.read("extension/runtime/deck/VERSION").decode()
            types = archive.read("[Content_Types].xml")
            shipped_package = archive.read("extension/package.json")
            changelog, licence = archive.read("extension/CHANGELOG.md"), archive.read("extension/LICENSE.txt")
        carried = {f"extension/runtime/deck/{name}" for name in (
            "__main__.py", "attempts.py", "board.py", "board_signin.py", "config.py", "copilot.py", "events.py", "github.py", "issue_board.py", "keep.py", "notify.py", "onboard.py",
            "parents.py", "preflight.py", "proposals.py", "redact.py", "reviewers.py", "rs256.py", "system.py",
            "tasks.py", "tokens.py", "tools.py", "turns.py", "views.py", "vsix.py", "web.py", "workers.py", "findings.schema.json",
            "proposals.schema.json", "VERSION")}
        self.assertEqual(names, {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json",
                                 "extension/README.md", "extension/CHANGELOG.md", "extension/LICENSE.txt", "extension/extension.js", "extension/model.js", "extension/daemon.js",
                                 "extension/form.js", "extension/panel.js", "extension/runtime.js", "extension/changes.js",
                                 "extension/live.js", "extension/signin.js", "extension/github.js", "extension/sidebar.js", "extension/board.js",
                                 "extension/settings.js", "extension/webview.js",
                                 "extension/media/deck.svg", "extension/media/deck-light.svg", "extension/media/deck-dark.svg",
                                 "extension/media/icon.png", "extension/media/form.js",
                                 "extension/media/form.css", "extension/media/panel.js", "extension/media/panel.css",
                                 "extension/media/ui.js", "extension/media/ui.css", "extension/media/sidebar.js",
                                 "extension/media/sidebar.css", "extension/media/board.js", "extension/media/board.css",
                                 "extension/media/settings.js", "extension/media/settings.css",
                                 "extension/media/codicon.css", "extension/media/codicon.ttf",
                                 "extension/media/codicon-LICENSE.txt"} | carried)
        # The deck ships whole: every module and both schemas.
        self.assertEqual({p.relative_to(DECK).as_posix() for p in vsix.runtime_files()},
                         {p.name for p in DECK.glob("*.py")} | {"findings.schema.json", "proposals.schema.json"})
        self.assertEqual((changelog, licence), ((ROOT / "vscode/CHANGELOG.md").read_bytes(), (ROOT / "vscode/LICENSE").read_bytes()))
        self.assertTrue(icon.startswith(b"\x89PNG\r\n\x1a\n"))
        self.assertEqual(struct.unpack(">II", icon[16:24]), (256, 256))  # the PNG header's width and height
        self.assertIn(f"<Icon>extension/{package['icon']}</Icon>", manifest)
        self.assertIn(f'Version="{package["version"]}" Publisher="{package["publisher"]}"', manifest)
        self.assertEqual(built, self.out / f"finkydeck-{package['version']}.vsix")
        # The package can be shared: no path of this Mac is baked into it, and it names its own version.
        properties = package["contributes"]["configuration"]["properties"]
        self.assertEqual((properties["finkydeck.deckDirectory"]["default"], properties["finkydeck.python"]["default"]), ("", ""))
        self.assertEqual(version, package["version"] + "\n")
        self.assertIn(b'PartName="/extension/runtime/deck/VERSION"', types)
        self.assertNotIn(str(Path.home()).encode(), shipped_package)
        # With --checkout, Start runs this checkout with the Python that built it, for a developer's own install.
        with zipfile.ZipFile(vsix.build(self.out, checkout=True)) as archive:
            baked = json.loads(archive.read("extension/package.json"))["contributes"]["configuration"]["properties"]
        self.assertEqual((baked["finkydeck.deckDirectory"]["default"], baked["finkydeck.python"]["default"]),
                         (str(self.source.parent), sys.executable))
        source = json.loads((self.source / "package.json").read_text(encoding="utf-8"))["contributes"]["configuration"]["properties"]
        self.assertEqual((source["finkydeck.deckDirectory"]["default"], source["finkydeck.python"]["default"]), ("", ""))

    def test_every_runtime_file_of_the_extension_ships(self):
        """Its top-level scripts, but for the linter's own settings, and everything under media/."""
        real = ROOT / "vscode"
        runtime = ({p.name for p in real.glob("*.js")} - {"eslint.config.js"}) | {f"media/{p.name}" for p in (real / "media").iterdir()}
        self.assertLessEqual(runtime | {"package.json"}, set(vsix.SHIPPED))
        properties = json.loads((self.source / "package.json").read_text(encoding="utf-8"))["contributes"]["configuration"]["properties"]
        # Settings that choose the server, the token or the command run stay out of workspace settings.
        for key in ("finkydeck.url", "finkydeck.home", "finkydeck.claudeCommand", "finkydeck.deckDirectory", "finkydeck.python",
                    "finkydeck.path"):
            self.assertEqual(properties[key]["scope"], "application", key)
        # The extension starts no deck on Linux, so neither text on this setting promises it there.
        guide = (Path(__file__).resolve().parents[1] / "docs" / "settings.md").read_text(encoding="utf-8")
        for text in (properties["finkydeck.path"]["description"], guide.partition("## The extension")[2]):
            self.assertIn("On macOS", text)
            self.assertNotIn("Linux", text)

    def test_it_installs_into_the_default_profile_and_each_of_your_own(self):
        storage = Path(self.temp.name) / "storage.json"
        storage.write_text(json.dumps({"userDataProfiles": [{"location": "16332706", "name": "Praca ąę"},
                                                            {"location": "builtin/agents", "name": "Agents"},
                                                            {"location": "x"}]}, ensure_ascii=False), encoding="utf-8")
        calls = []
        with patch("deck.tools.run", lambda args, cwd=None, timeout=60: calls.append(args)), \
                patch("deck.system.program", {"code": "/opt/vs/bin/code"}.get):
            built, into = vsix.install(self.out, storage)
        self.assertEqual(into, ["Default", "Praca ąę"])
        self.assertEqual(calls, [["/opt/vs/bin/code", "--install-extension", str(built), "--force"],
                                 ["/opt/vs/bin/code", "--install-extension", str(built), "--force", "--profile", "Praca ąę"]])

    def test_without_code_on_path_it_names_the_package_written_and_how_to_install_it_in_vs_code(self):
        with patch("deck.system.program", lambda name: None), patch("deck.tools.run", side_effect=AssertionError("ran")), \
                patch("deck.config.HOME", self.out), self.assertRaises(ValueError) as said:
            cli.vscode_command(Namespace(package_only=False, checkout=False))
        [built] = self.out.glob("*.vsix")
        self.assertIn(str(built), str(said.exception))
        self.assertIn("`code` is not on PATH", str(said.exception))
        self.assertIn("Extensions: Install from VSIX", str(said.exception))

    def test_the_code_found_on_path_gets_each_argument_unchanged_even_through_a_cmd_launcher(self):
        """On Windows `code` is the launcher code.cmd, which fake_command writes there too: cmd.exe reads its line, and
        the launcher's own, for syntax of its own, which a folder or a profile name may hold."""
        root = Path(self.temp.name)
        said, folder = root / "said.jsonl", root / "Tools=Dev" / "%USERNAME%" / "VS Code" / "bin"
        folder.mkdir(parents=True)
        fake_command(folder / "code", f"#!{sys.executable}\nimport json, sys\n"
                                      f"with open({str(said)!r}, 'a', encoding='utf-8') as file:\n"
                                      "    file.write(json.dumps(sys.argv[1:]) + '\\n')\n")
        out = root / "out & 100% ^x! (y), z;"
        out.mkdir()
        name = 'Praca "ąę" & | < > ^ %PATH% %% !x! (a), b; c\\'
        storage = root / "storage.json"
        storage.write_text(json.dumps({"userDataProfiles": [{"location": "1", "name": name}]}), encoding="utf-8")
        with patch.dict(os.environ, {"PATH": f"{folder}{os.pathsep}{os.environ.get('PATH', '')}"}):
            built, into = vsix.install(out, storage)
        self.assertEqual(into, ["Default", name])
        rows = [json.loads(line) for line in said.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(rows, [["--install-extension", str(built), "--force"],
                                ["--install-extension", str(built), "--force", "--profile", name]])

    def test_a_missing_or_unreadable_profile_list_names_no_profile(self):
        storage = Path(self.temp.name) / "storage.json"
        self.assertEqual(vsix.profiles(storage), [])
        storage.write_text("{not json", encoding="utf-8")
        self.assertEqual(vsix.profiles(storage), [])

    def test_the_manifest_escapes_what_package_json_says(self):
        package = {"name": "x", "version": "1.0.0", "publisher": "p", "displayName": "A & <B>", "description": '"quoted"',
                   "icon": "media/icon.png", "engines": {"vscode": "^1.90.0"}, "keywords": ["a&b", "c"], "extensionKind": ["ui"],
                   "repository": {"type": "git", "url": "https://github.com/o/r.git"}}
        manifest = vsix.manifest(package)
        self.assertIn("<DisplayName>A &amp; &lt;B&gt;</DisplayName>", manifest)
        self.assertIn("&quot;quoted&quot;", manifest)
        self.assertIn("<Tags>a&amp;b,c</Tags>", manifest)
        self.assertIn("<GalleryFlags>Public</GalleryFlags>", manifest)

    def test_the_manifest_carries_what_vsce_writes(self):
        built = vsix.build(self.out)
        with zipfile.ZipFile(built) as archive:
            manifest = archive.read("extension.vsixmanifest").decode()
            package = json.loads(archive.read("extension/package.json"))
        github = "https://github.com/finkyagents/finkydeck-vscode"
        self.assertIn(f"<Tags>{','.join(package['keywords'])}</Tags>", manifest)
        self.assertIn("<GalleryFlags>Public Preview</GalleryFlags>", manifest)
        self.assertIn("<License>extension/LICENSE.txt</License>", manifest)
        for key, value in (("Links.Source", f"{github}.git"), ("Links.Getstarted", f"{github}.git"), ("Links.GitHub", github),
                           ("Links.Support", f"{github}/issues"), ("Links.Learn", f"{github}#readme"),
                           ("GitHubFlavoredMarkdown", "true"), ("Content.Pricing", "Free")):
            self.assertIn(f'<Property Id="Microsoft.VisualStudio.Services.{key}" Value="{value}"/>', manifest)
        for kind, path in (("Content.License", "LICENSE.txt"), ("Content.Changelog", "CHANGELOG.md"), ("Content.Details", "README.md")):
            self.assertIn(f'<Asset Type="Microsoft.VisualStudio.Services.{kind}" Path="extension/{path}" Addressable="true"/>', manifest)

    def test_the_manifest_names_the_extension_kinds_of_package_json(self):
        with zipfile.ZipFile(vsix.build(self.out)) as archive:
            manifest = archive.read("extension.vsixmanifest").decode()
        package = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))
        kinds = re.findall(r'<Property Id="Microsoft\.VisualStudio\.Code\.ExtensionKind" Value="([^"]*)"/>', manifest)
        self.assertEqual(kinds, ["ui"])
        self.assertEqual(kinds[0].split(","), package["extensionKind"])
        self.assertIn('ExtensionKind" Value="ui,workspace"/>', vsix.manifest({**package, "extensionKind": ["ui", "workspace"]}))

    def test_package_refuses_screenshot_placeholder(self):
        (self.source / "README.md").write_text("# FinkyDeck\n\n<!-- SCREENSHOT the board -->\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "screenshot placeholder"):
            vsix.build(self.out)
        self.assertEqual(list(self.out.iterdir()), [])
        # `deck vscode --package-only` stops on it too, and the command line prints the reason.
        with patch("deck.config.HOME", self.out), self.assertRaisesRegex(ValueError, "screenshot placeholder"):
            cli.vscode_command(Namespace(package_only=True, checkout=False))

    def test_package_readme_links_absolute(self):
        (self.source / "README.md").write_text(
            "# FinkyDeck\n[Docs](docs/setup.md#start) [root](../SECURITY.md) [top](/CONTRIBUTING.md) [here](#use) "
            "[site](https://example.com/a) [mail](mailto:x@example.com)\n"
            "![Board](media/board.png \"The board\") [![badge](media/b.png)](LICENSE)\n"
            '<img alt="x" src="media/page.png"> <IMG src=media/form.png>\n'
            "[ref]: docs/ref.md\n", encoding="utf-8")
        with zipfile.ZipFile(vsix.build(self.out)) as archive:
            readme = archive.read("extension/README.md").decode()
            version = json.loads(archive.read("extension/package.json"))["version"]
        pages = f"https://github.com/finkyagents/finkydeck-vscode/blob/v{version}/"
        files = f"https://github.com/finkyagents/finkydeck-vscode/raw/v{version}/"
        self.assertEqual(readme, (
            f"# FinkyDeck\n[Docs]({pages}vscode/docs/setup.md#start) [root]({pages}SECURITY.md) [top]({pages}CONTRIBUTING.md) [here](#use) "
            "[site](https://example.com/a) [mail](mailto:x@example.com)\n"
            f'![Board]({files}vscode/media/board.png "The board") [![badge]({files}vscode/media/b.png)]({pages}vscode/LICENSE)\n'
            f'<img alt="x" src="{files}vscode/media/page.png"> <IMG src="{files}vscode/media/form.png">\n'
            f"[ref]: {pages}vscode/docs/ref.md\n"))
        # An image that is not https, an SVG image or an <svg> element, and an image by reference stop the build.
        for text, said in (("![x](http://example.com/a.png)", "https"), ('<img src="//example.com/a.png">', "https"),
                           ("![x](data:image/png;base64,AAAA)", "https"), ("![x](media/deck.svg)", "SVG"),
                           ("![x](https://example.com/a.SVG?v=1)", "SVG"), ("<svg><circle/></svg>", "SVG"),
                           ("![x](https://img.shields.io.example.com/a.svg)", "SVG"), ("![x](https://img.shields.io:8443/a.svg)", "SVG"),
                           ("![x](https://github.com/o/r/raw/main/a.svg)", "SVG"),
                           ("![x][logo]\n\n[logo]: https://example.com/a.png", "inline"),
                           ("![Board](http://example.com/board(dark).png)", "https"),
                           ("![Board](<http://example.com/board (dark).png>)", "https"),
                           ("![Board](<media/Board (dark).svg>)", "SVG"),
                           ("![x](https://example.com/a(((b))).png)", "could not be read"),
                           ("```\nexample\n```\n<svg><circle/></svg>", "SVG")):
            (self.source / "README.md").write_text(f"# FinkyDeck\n{text}\n", encoding="utf-8")
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, said):
                vsix.build(self.out)

    def test_package_rewrites_image_addresses_with_parentheses_or_angle_brackets(self):
        (self.source / "README.md").write_text(
            "# FinkyDeck\n![Board](<media/Board (dark).png>) ![Form](media/form(dark).png \"Dark\") "
            "![Page](media/a\\(b.png) [Setup](<docs/set up.md>)\n", encoding="utf-8")
        with zipfile.ZipFile(vsix.build(self.out)) as archive:
            readme = archive.read("extension/README.md").decode()
            version = json.loads(archive.read("extension/package.json"))["version"]
        pages = f"https://github.com/finkyagents/finkydeck-vscode/blob/v{version}/vscode/"
        files = f"https://github.com/finkyagents/finkydeck-vscode/raw/v{version}/vscode/"
        self.assertEqual(readme, (
            f"# FinkyDeck\n![Board](<{files}media/Board (dark).png>) ![Form]({files}media/form(dark).png \"Dark\") "
            f"![Page]({files}media/a\\(b.png) [Setup](<{pages}docs/set up.md>)\n"))

    def test_package_allows_svg_shown_as_code(self):
        text = ("# FinkyDeck\nWrite `<svg>` or ``a `<svg>` b`` inline.\n\n```html\n<svg><circle/></svg>\n```\n\n"
                "~~~~\n<SVG viewBox=\"0 0 1 1\"/>\n~~~~\n")
        (self.source / "README.md").write_text(text, encoding="utf-8")
        with zipfile.ZipFile(vsix.build(self.out)) as archive:
            self.assertEqual(archive.read("extension/README.md").decode(), text)

    def test_package_allows_svg_badges_from_the_hosts_vsce_trusts(self):
        badges = ("![v](https://img.shields.io/visual-studio-marketplace/v/finkyagents.finkydeck.svg)\n"
                  '<img src="https://IMG.SHIELDS.IO/badge/license-Apache-blue.svg">\n'
                  "![ci](https://github.com/finkyagents/finkydeck-vscode/actions/workflows/check.yml/badge.svg)\n")
        (self.source / "README.md").write_text(f"# FinkyDeck\n{badges}", encoding="utf-8")
        with zipfile.ZipFile(vsix.build(self.out)) as archive:
            readme = archive.read("extension/README.md").decode()
        self.assertEqual(readme, f"# FinkyDeck\n{badges}")


if __name__ == "__main__":
    unittest.main()
