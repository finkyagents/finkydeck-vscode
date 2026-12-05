"""The .vsix builder: what the package carries, the deck inside it, the secrets and home paths it refuses,
and its install into each of your VS Code profiles. `code` is faked."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.vsix") is None:
    raise unittest.SkipTest("deck/vsix.py is not here yet")

import json
import re
import shutil
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

from support import REDACT_CASES, ROOT, DeckTest

from deck import vsix

DECK = Path(vsix.__file__).resolve().parent


class VsixTest(DeckTest):
    def setUp(self):
        """A copy of vscode/ to package, with a stand-in for each shipped file it does not have yet."""
        super().setUp()
        self.source = Path(self.temp.name).resolve() / "checkout" / "vscode"
        for name in vsix.SHIPPED:
            (self.source / name).parent.mkdir(parents=True, exist_ok=True)
            if (vsix.SOURCE / name).is_file():
                shutil.copyfile(vsix.SOURCE / name, self.source / name)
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
        carried = {f"extension/runtime/deck/{name}" for name in (
            "__main__.py", "board.py", "config.py", "events.py", "keep.py", "redact.py", "system.py", "tasks.py", "tokens.py",
            "tools.py", "vsix.py", "web.py", "findings.schema.json", "VERSION")}
        self.assertEqual(names, {"[Content_Types].xml", "extension.vsixmanifest", "extension/package.json",
                                 "extension/README.md", "extension/extension.js", "extension/model.js", "extension/daemon.js",
                                 "extension/form.js", "extension/panel.js", "extension/runtime.js", "extension/changes.js",
                                 "extension/live.js", "extension/signin.js", "extension/sidebar.js", "extension/board.js",
                                 "extension/settings.js", "extension/webview.js",
                                 "extension/media/deck.svg", "extension/media/icon.png", "extension/media/form.js",
                                 "extension/media/form.css", "extension/media/panel.js", "extension/media/panel.css",
                                 "extension/media/ui.js", "extension/media/ui.css", "extension/media/sidebar.js",
                                 "extension/media/sidebar.css", "extension/media/board.js", "extension/media/board.css",
                                 "extension/media/settings.js", "extension/media/settings.css",
                                 "extension/media/codicon.css", "extension/media/codicon.ttf",
                                 "extension/media/codicon-LICENSE.txt"} | carried)
        # The deck ships whole: every module and the findings schema.
        self.assertEqual({p.relative_to(DECK).as_posix() for p in vsix.runtime_files()},
                         {p.name for p in DECK.glob("*.py")} | {"findings.schema.json"})
        self.assertTrue(icon.startswith(b"\x89PNG\r\n\x1a\n"))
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
        for key in ("finkydeck.url", "finkydeck.home", "finkydeck.claudeCommand", "finkydeck.deckDirectory", "finkydeck.python"):
            self.assertEqual(properties[key]["scope"], "application", key)

    def test_it_installs_into_the_default_profile_and_each_of_your_own(self):
        storage = Path(self.temp.name) / "storage.json"
        storage.write_text(json.dumps({"userDataProfiles": [{"location": "16332706", "name": "Praca ąę"},
                                                            {"location": "builtin/agents", "name": "Agents"},
                                                            {"location": "x"}]}, ensure_ascii=False), encoding="utf-8")
        calls = []
        with patch("deck.tools.run", lambda args, cwd=None, timeout=60: calls.append(args)):
            built, into = vsix.install(self.out, storage)
        self.assertEqual(into, ["Default", "Praca ąę"])
        self.assertEqual(calls, [["code", "--install-extension", str(built), "--force"],
                                 ["code", "--install-extension", str(built), "--force", "--profile", "Praca ąę"]])

    def test_a_missing_or_unreadable_profile_list_names_no_profile(self):
        storage = Path(self.temp.name) / "storage.json"
        self.assertEqual(vsix.profiles(storage), [])
        storage.write_text("{not json", encoding="utf-8")
        self.assertEqual(vsix.profiles(storage), [])

    def test_the_manifest_escapes_what_package_json_says(self):
        package = {"name": "x", "version": "1.0.0", "publisher": "p", "displayName": "A & <B>", "description": '"quoted"',
                   "icon": "media/icon.png", "engines": {"vscode": "^1.90.0"}}
        manifest = vsix.manifest(package)
        self.assertIn("<DisplayName>A &amp; &lt;B&gt;</DisplayName>", manifest)
        self.assertIn("&quot;quoted&quot;", manifest)


if __name__ == "__main__":
    unittest.main()
