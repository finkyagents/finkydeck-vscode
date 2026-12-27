"""The guide for setting up with an agent's help, against the code: what its prompt names, each example configuration
tried on throwaway checkouts, the commands it lists, what Check setup leaves out, and what a backup gives back."""

import contextlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from support import ProjectTest, command_line, git_checkout
from test_docs import ROOT, read, section
from test_guide import code, rows

from deck import config, github, system, tasks, tools

cli = command_line()
GUIDE = "docs/getting-started/agent-assisted-setup.md"
ONE, SPLIT, CUSTOM = "One repository", "Public code with private issues", "A configuration you already have"
CLIENT = github.client  # the deck's own, which finds no sign-in in a test's empty Keychain


def fenced(heading, language):
    """The one block of `language` under a heading."""
    block, = re.findall(rf"^```{language}\n(.*?)^```", section(read(GUIDE), heading), re.MULTILINE | re.DOTALL)
    return block


def sides(diff):
    """config.toml before and after an example's diff, which shows the whole file."""
    lines = diff.splitlines()
    return tuple("".join(f"{line[1:]}\n" for line in lines if line[:1] != other) for other in "+-")


def flat(text):
    return " ".join(text.split())


class PromptTest(unittest.TestCase):
    def setUp(self):
        self.prompt = fenced("The prompt", "text")
        self.look, _, self.change = self.prompt.partition("PART 2")

    def test_it_is_short_and_looks_before_it_changes(self):
        self.assertLessEqual(len(self.prompt.splitlines()), 60)
        self.assertIn("PART 1", self.look)
        self.assertIn("CHANGE NOTHING", self.look)
        self.assertRegex(self.change, r"\A[^\n]*ONLY AFTER I SAY YES")

    def test_each_step_that_needs_consent_or_stays_yours_is_named(self):
        asks, _, yours = flat(self.change).partition("Leave to me")
        for words in ("trust", "permission", "command of this repository", "agent", "task"):
            self.assertIn(words, asks)
        for words in ("sign-ins", "device codes", "GitHub App", "labels", "token", "commit", "push"):
            self.assertIn(words, yours)

    def test_it_reads_the_installed_version_s_own_docs(self):
        package = json.loads(read("vscode/package.json"))
        self.assertIn(f"{package['publisher']}.{package['name']}@<version>", self.look)
        self.assertIn(f"{package['repository']['url'].removesuffix('.git')}/tree/v<version>", self.look)
        files = re.findall(r"\b(?:docs/)?[a-z.-]+\.(?:md|example\.toml)\b", self.look.partition("v<version>")[0])
        self.assertLessEqual({"docs/settings.md", "docs/public-private.md", "config.example.toml"}, set(files))
        for file in files:
            self.assertTrue((ROOT / file).is_file(), file)

    @unittest.skipUnless(shutil.which("sed"), "the filter is a sed script")
    def test_the_filter_for_remotes_reads_the_deck_s_github_forms_and_nothing_else(self):
        found = re.search(r"sed -nE '([^']+)'", self.look)
        assert found is not None
        fake = "x" * 12
        github_urls = (f"https://me:{fake}@github.com/octo-org/widget.git", "https://github.com/octo-org/widget/",
                       "git@github.com:octo-org/widget.git", "ssh://git@github.com/octo-org/widget.git",
                       "ssh://git@github.com:22/octo-org/widget.git")
        others = (f"https://me:{fake}@git.example.com/octo-org/widget", f"https://github.com/octo-org/widget?key={fake}",
                  "https://git.example.com/github.com/octo-org/widget", "git@git.example.com:github.com/octo-org/widget",
                  "https://notgithub.com/octo-org/widget", "ssh://git@github.com:2222/octo-org/widget",
                  "https://github.com/octo-org/.", "https://github.com/octo-org/../", "git@github.com:octo-org/..",
                  "https://github.com/octo-org/..git", "git@github.com:octo-org/...git")
        for url in (*github_urls, *others):
            with self.subTest(url=url):
                said = subprocess.run(["sed", "-nE", found[1]], input=f"origin\t{url} (push)\n", capture_output=True,
                                      text=True, encoding="utf-8", check=True).stdout.strip()
                repo = config.github_repo(url)
                self.assertEqual(bool(repo), url in github_urls)
                self.assertEqual(said.removesuffix(" push").rstrip("/").removesuffix(".git"), f"origin {repo}" if repo else "")

    def test_discovery_starts_without_the_tools_that_write(self):
        before = flat(section(read(GUIDE), "Before you start"))
        for command in ('claude --safe-mode --tools "Read,Glob,Grep,WebFetch" --disallowedTools "mcp__*" --strict-mcp-config',
                        'copilot --available-tools="view,grep,glob,web_fetch"',
                        "codex --disable hooks --sandbox read-only --ask-for-approval never"):
            self.assertIn(f"`{command}`", before)
        self.assertNotRegex(before, r"`(claude --permission-mode plan|copilot --plan)`")
        for words in ("Plan mode is not enough", "MCP", "placeholders", "make the change yourself"):
            self.assertIn(words, before)
        self.assertIn("If you have no shell", flat(self.look))

    def test_no_startup_hook_runs_before_you_agree(self):
        before = flat(section(read(GUIDE), "Before you start"))
        self.assertNotIn("still run.", before)
        self.assertIn("Hooks your organization manages still run", before)
        self.assertIn("if you, the project or a plugin has any hook, take the manual path", before)
        for command in ("claude --continue --safe-mode --permission-mode manual", "codex resume --last --disable hooks"):
            self.assertIn(f"`{command}`", before)

    def test_copilot_s_hooks_are_looked_for_in_the_folder_it_uses(self):
        with patch.dict(os.environ, {"COPILOT_HOME": str(ROOT / "elsewhere")}):
            self.assertEqual(tools.copilot_home(), ROOT / "elsewhere")
        before = flat(section(read(GUIDE), "Before you start"))
        self.assertIn("`COPILOT_HOME` where that is set, else `~/.copilot`", before)
        self.assertIn("If you cannot check every one of these, take the manual path too", before)

    def test_a_relative_project_path_is_read_from_the_deck_s_code_folder(self):
        self.assertEqual(Path(config.anchored("widget")), config.CODE / "widget")
        self.assertIn('path.join(home, "runtime", "current")', read("vscode/daemon.js"))
        look = flat(self.look)
        for words in ("A relative `path` starts at the code folder of the deck that runs, not this one",
                      "Before you choose that folder, ask me how the running deck was started",
                      "VS Code can attach to a deck that a `deck` command or a login agent started elsewhere",
                      "finkydeck.deckDirectory, if it was set for that start",
                      "else runtime/current in that home for the installed extension",
                      "the opened checkout for an extension development host",
                      "that is unclear, ask me which checkout is in use"):
            self.assertIn(words, look)
        self.assertLess(look.index("how the running deck was started"), look.index("finkydeck.deckDirectory, if"))
        self.assertLess(look.index("A relative `path`"), look.index("git -C"))

    def test_it_uses_the_home_the_extension_uses(self):
        self.assertIn('cfg.get("home") || process.env.FINKYDECK_HOME', read("vscode/extension.js"))
        look = flat(self.look)
        self.assertLess(look.index("finkydeck.home"), look.index("read config.toml there"))
        self.assertIn("comes before FINKYDECK_HOME", look)
        self.assertIn("that file is the one to back up, change and restore", look)

    def test_only_a_project_s_own_remote_registers_it(self):
        look = flat(self.look)
        for words in ("its `remote`, else origin", "No other remote counts", "fetches from one repository and pushes to another"):
            self.assertIn(words, look)

    def test_the_deck_restarts_only_once_its_settings_load(self):
        for text in (self.change, section(read(GUIDE), "Check, then reload")):
            text = flat(text)
            self.assertIn("cannot be loaded", text)
            self.assertLess(text.index("cannot be loaded"), text.index("Restart the deck"))
            self.assertIn("check again", text.partition("Restart the deck")[0])

    def test_it_looks_for_the_project_before_it_adds_one(self):
        look = flat(self.look)
        for words in ("git rev-parse --show-toplevel", "[projects.*]", "not a second project"):
            self.assertIn(words, look)
        step = section(read("docs/getting-started.md"), "3. Add your project")
        self.assertLess(step.index("agent-assisted-setup.md"), step.index("Add workspace folder as project"))

    def test_on_windows_it_proposes_no_command_of_the_project(self):
        self.assertIn("On Windows, add no `test` or `prepare`", flat(self.prompt))

    def test_app_access_is_checked_after_the_restart_not_by_check_setup(self):
        self.assertIn('"--no-access"', read("vscode/daemon.js"))
        change = flat(self.change)
        self.assertLess(change.index("Restart the deck"), change.index("Check GitHub access"))
        row, = [row for row in rows(section(read(GUIDE), "What the check leaves out")) if row[0] == "What the GitHub App reaches"]
        self.assertIn("Always", row[1])
        self.assertIn("**FinkyDeck: Check GitHub access**", row[2])
        self.assertNotIn("does not ask GitHub", row[1])
        self.assertIn("can still ask for labels", row[1])

    def test_setup_never_has_you_publish(self):
        for heading in ("Make the change", "What the check leaves out", "The closing summary"):
            self.assertNotIn("Accept", " ".join(row[-1] for row in rows(section(read(GUIDE), heading))))

    def test_it_asks_for_the_deny_list_public_code_needs(self):
        with patch("deck.config.HOME", ROOT / "no-such-home"), self.assertRaisesRegex(tools.Hold, "has no deny list"):
            tasks.deny_patterns({"projects": {"widget": config.PROJECT | {"repo": "o/r", "issues_repo": "o/plans"}}}, {"project": "widget"})
        self.assertIn("Accept refuses public code without one", self.look)

    def test_each_command_of_the_extension_is_one_it_has(self):
        titles = {command["title"] for command in json.loads(read("vscode/package.json"))["contributes"]["commands"]}
        named = re.findall(r"\*\*FinkyDeck: ([^*]+)\*\*", read(GUIDE)) + re.findall(r"FinkyDeck: ([A-Z][A-Za-z]*(?: [A-Za-z]+)*)", self.prompt)
        self.assertLessEqual({"Check setup", "Restart the deck", "Add workspace folder as project", "Settings"}, set(named))
        for name in named:
            self.assertIn(name, titles)

    def test_each_command_of_a_source_checkout_is_whole(self):
        table = rows(section(read(GUIDE), "With the extension alone, or a source checkout"))
        lines = [line for row in table for line in code(row[2]) if " -m deck " in line]
        self.assertFalse([row for row in table if "-m deck" in row[1]])  # the extension alone has no command line
        self.assertGreater(len(lines), 4)
        for line in lines:
            with self.subTest(line=line):
                args = cli.parser().parse_args(shlex.split(line)[3:])
                if getattr(args, "change", ""):
                    change = json.loads(args.change)
                    config.check(config.setting(change["scope"], change["key"]), change["value"])

    def test_the_guides_lead_to_it(self):
        self.assertIn("(getting-started/agent-assisted-setup.md)", section(read("docs/index.md"), "Guides"))
        self.assertIn("(getting-started/agent-assisted-setup.md)", read("docs/getting-started.md"))


class ExampleTest(ProjectTest):
    """Each example's config.toml, over throwaway checkouts at the paths it names."""

    def setUp(self):
        super().setUp()
        self.user = Path(self.temp.name).resolve() / "user"
        home = patch.dict(os.environ, {"HOME": str(self.user), "USERPROFILE": str(self.user)})
        home.start()
        self.addCleanup(home.stop)
        self.file = config.HOME / "config.toml"
        # Which agents there are and who is signed in is the fixture's, never read from whoever runs the test. Git runs
        # for real, and Windows starts it by the file system.program finds, so git's own file is still the one looked up.
        look = system.program
        for name, stand_in in (("system.program", lambda name: look(name) if name == "git" else str(self.user / "bin" / name)),
                               ("tools.exit_says", lambda *_: True), ("copilot.signed_in", lambda *_: True)):
            patcher = patch(f"deck.{name}", stand_in)
            patcher.start()
            self.addCleanup(patcher.stop)

    def example(self, name):
        """The example's file before and after its diff, with each checkout it names made."""
        before, after = sides(fenced(name, "diff"))
        for project in tomllib.loads(after)["projects"].values():
            path = Path(project["path"]).expanduser()
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                tools.git("remote", "add", "origin", f"https://github.com/octo-org/{path.name}.git", cwd=git_checkout(path))
                self.trust_also(path)
        return before, after

    def loaded(self, text):
        self.write_config(text)
        return config.load()

    def checks(self, text):
        self.write_config(text)
        return {item["id"]: item for item in cli.doctor()["checks"]}

    def test_check_setup_asks_no_agent_of_this_machine_whether_it_is_signed_in(self):
        after = self.example(ONE)[1] + 'worker.agent = "copilot"\n'
        ran, run = [], system.run

        def watched(args, **passed):
            ran.append(Path(str(args[0])).stem)
            return run(args, **passed)

        with patch("deck.system.run", watched):
            self.assertIn("copilot-signin-widget", self.checks(after))
        self.assertFalse({"claude", "codex", "copilot", "gh"} & set(ran))

    def test_on_windows_an_example_passes_without_its_test_command(self):
        for name in (ONE, SPLIT):
            with self.subTest(name=name), patch.object(system, "SANDBOX", False):
                after = self.example(name)[1]
                self.assertFalse(self.checks(after)["sandbox-widget"]["ok"])
                without = self.checks(re.sub(r"(?m)^(test|prepare) = .*\n", "", after))
                self.assertFalse([item["label"] for item in without.values() if not item["ok"]])
                self.assertIn("On Windows, leave `test` out", section(read(GUIDE), name))

    def test_a_task_s_worktree_is_where_the_guide_says(self):
        task = tasks.add(self.cfg, "demo", "dev", "Add a line", "Add a line to the README.")
        tasks.start(self.cfg, task)
        inside = Path(task["worktree"]).relative_to(self.repo).as_posix()
        self.assertEqual(inside, f".claude/worktrees/deck-{task['id']}")
        where = flat(section(read(GUIDE), "What the plan must tell you"))
        self.assertIn("`.claude/worktrees/deck-<task>`", where)
        self.assertNotIn("~/.finkydeck/tasks", where)

    def test_each_example_only_adds_and_passes_check_setup(self):
        for name in (ONE, SPLIT, CUSTOM):
            with self.subTest(name=name):
                self.assertFalse([line for line in fenced(name, "diff").splitlines() if line.startswith("-")])
                before, after = map(self.loaded, self.example(name))
                kept = {key: after["projects"][key] for key in before["projects"]}
                self.assertEqual(after | {"projects": kept}, before)
                self.assertGreater(len(after["projects"]), len(kept))
                self.assertEqual([item["label"] for item in cli.doctor()["checks"] if not item["ok"]], [])

    def test_the_deck_s_own_commands_give_the_same_settings_and_keep_no_first_copy(self):
        for name in (ONE, SPLIT, CUSTOM):
            with self.subTest(name=name):
                before, after = self.example(name)
                self.write_config(before)
                old = tomllib.loads(before).get("projects", {})
                for project, table in tomllib.loads(after)["projects"].items():
                    if project in old:
                        continue
                    self.file.with_name("config.toml.bak").unlink(missing_ok=True)
                    config.add_project(table.pop("path"), project)
                    self.assertFalse(self.file.with_name("config.toml.bak").exists())  # why the guide has you copy it
                    for key, value in config.flatten("project", table, project).items():
                        config.set_value("project", key, value, project)
                self.assertEqual(config.load(), self.loaded(after))

    def test_each_run_goes_where_the_guide_says(self):
        for name, issues in ((ONE, "octo-org/widget"), (SPLIT, "octo-org/widget-planning")):
            cfg = self.loaded(self.example(name)[1])
            for kinds, checkout, pull in rows(section(read(GUIDE), name)):
                for kind in kinds.lower().split(", "):
                    with self.subTest(name=name, kind=kind):
                        project = cfg["projects"][tasks.runs_in(cfg, issues, {"development": "dev"}.get(kind, kind)) or ""]
                        self.assertEqual((project["path"], project["repo"]), (Path(code(checkout)[0]).expanduser(), code(pull)[0]))

    def test_a_new_project_takes_the_deck_s_roles_and_nothing_of_another_project(self):
        cfg = self.loaded(self.example(CUSTOM)[1])
        api, widget = cfg["projects"]["api"], cfg["projects"]["widget"]
        self.assertEqual((widget["worker"]["agent"], widget["worker"]["model"]), ("claude", "opus"))
        self.assertEqual((widget["reviewer"]["agent"], cfg["reviewer"]["agent"]), ("", "codex"))
        self.assertEqual((api["permission_mode"], widget["permission_mode"]), ("acceptEdits", config.PROJECT["permission_mode"]))
        text = flat(section(read(GUIDE), "What the plan must tell you"))
        self.assertIn(f"`{config.PROJECT['permission_mode']}` unless you set another", text)
        self.assertIn("a new project takes none of them from another", text)
        self.assertEqual(tasks.passed_env({"projects": {"api": {"pass_env": ["API"]}, "widget": {"pass_env": []}}}), ["API"])
        self.assertIn("get the variables every project names", text)

    def test_the_backup_gives_back_the_file_byte_for_byte(self):
        before, after = self.example(CUSTOM)
        self.write_config(f"# a note of mine\n{before}")
        kept, earlier = self.file.read_bytes(), self.file.with_name("config.toml.before-setup")
        earlier.write_text("max_parallel = 9\n", encoding="utf-8")  # an earlier setup's
        backup = self.file.with_name("config.toml.before-setup-2")
        shutil.copy2(self.file, backup)
        config.set_value("deck", "max_parallel", 4)
        self.assertNotIn(b"a note of mine", self.file.read_bytes())  # why the guide wants a copy of its own
        shutil.copy2(backup, self.file)
        self.assertEqual(self.file.read_bytes(), kept)
        self.assertNotEqual(config.load(), self.loaded(after))
        self.assertIn(backup.name, flat(fenced("The prompt", "text")))
        for heading in ("Back up", "Undo", "The closing summary"):
            self.assertIn(backup.name, section(read(GUIDE), heading))
        self.assertIn("may be from an earlier setup", flat(section(read(GUIDE), "Undo")))

    @unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "the block is for a POSIX shell")
    def test_the_backup_commands_never_write_over_a_backup(self):
        script = fenced("Back up", "sh")
        file = self.user / ".finkydeck" / "config.toml"
        file.parent.mkdir(parents=True)
        for number, name in enumerate(("before-setup", "before-setup-2", "before-setup-3")):
            file.write_text(f"max_parallel = {number + 1}\n", encoding="utf-8")
            said = subprocess.run(["sh", "-c", script], capture_output=True, text=True, encoding="utf-8", check=True).stdout
            self.assertIn(f"{file}.{name}", said)
        kept = [file.with_name(f"config.toml.before-setup{end}").read_text(encoding="utf-8") for end in ("", "-2", "-3")]
        self.assertEqual(kept, [f"max_parallel = {number}\n" for number in (1, 2, 3)])
        self.assertFalse(file.with_name("config.toml.before-setup-3").stat().st_mode & 0o077)
        self.assertEqual(len(list(file.parent.iterdir())), 4)  # nothing is left of the copying
        windows = fenced("Back up", "powershell")
        self.assertIn("[IO.File]::Copy($config, $backup)", windows)  # it throws where Copy-Item writes over

    @unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "the block is for a POSIX shell")
    @unittest.skipIf(os.name == "nt" or not shutil.which("sh"), "the block is for a POSIX shell")
    def test_a_backup_name_taken_meanwhile_is_neither_written_to_nor_reported(self):
        file = self.user / ".finkydeck" / "config.toml"
        file.parent.mkdir(parents=True)
        file.write_text("max_parallel = 2\n", encoding="utf-8")
        backup = file.with_name("config.toml.before-setup")
        earlier, pipe = file.with_name("earlier"), file.with_name("pipe")
        earlier.write_text("earlier\n", encoding="utf-8")
        os.mkfifo(pipe)
        reader = os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)  # so a write to the pipe ends rather than waits
        self.addCleanup(os.close, reader)
        lines = fenced("Back up", "sh").splitlines()
        after_the_look, = [at + 1 for at, line in enumerate(lines) if line.startswith("while ")]
        for taken in (earlier, pipe):
            with self.subTest(taken=taken.name):
                backup.unlink(missing_ok=True)
                script = "\n".join([*lines[:after_the_look], f'mv {shlex.quote(str(taken))} "$backup"', *lines[after_the_look:]])
                done = subprocess.run(["sh", "-c", script], capture_output=True, text=True, encoding="utf-8", check=False)
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn("Backup of", done.stdout)
                self.assertEqual(sorted(path.name for path in file.parent.iterdir() if path not in (earlier, pipe)),
                                 ["config.toml", backup.name])
        self.assertEqual(os.read(reader, 100), b"")

    @unittest.skipUnless(shutil.which("pwsh") or shutil.which("powershell"), "the block is for PowerShell")
    def test_the_powershell_backup_takes_a_path_as_it_is(self):
        file = self.user / "Deck [work]'s" / "config.toml"
        file.parent.mkdir(parents=True)
        file.write_text("max_parallel = 2\n", encoding="utf-8")
        earlier = file.with_name("config.toml.before-setup")
        earlier.write_text("max_parallel = 9\n", encoding="utf-8")
        first, rest = fenced("Back up", "powershell").split("\n", 1)
        self.assertTrue(first.startswith("$config = "))
        script = f"$config = $env:SETUP_CONFIG\n{rest}"  # as data: no character of the path is read as script
        shell = shutil.which("pwsh") or shutil.which("powershell")
        subprocess.run([shell, "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True, check=True,
                       env=os.environ | {"SETUP_CONFIG": str(file)})
        self.assertEqual(earlier.read_text(encoding="utf-8"), "max_parallel = 9\n")
        self.assertEqual(file.with_name("config.toml.before-setup-2").read_bytes(), file.read_bytes())

    def test_doctor_s_output_before_the_sign_in_is_what_doctor_prints(self):
        self.write_config(self.example(ONE)[1])
        self.trust()
        said = io.StringIO()
        with patch("deck.github.client", CLIENT), contextlib.redirect_stdout(said), self.assertRaises(SystemExit) as ended:
            cli.doctor_command(cli.parser().parse_args(["doctor", "--no-access"]))
        self.assertEqual(ended.exception.code, 1)
        printed = said.getvalue().replace(str(config.HOME), "~/.finkydeck").replace(str(self.user), "~")
        printed = printed.replace("\\", "/").replace("'", "").replace(system.deck_line(""), "python3 -m deck ")
        shown = fenced("Check", "text").replace("'", "").splitlines()
        self.assertEqual({line[:4] for line in shown}, {"ok  ", "WARN", "FIX "})
        for line in shown:
            self.assertIn(line, printed.splitlines())

    def test_what_check_setup_leaves_out_is_what_the_guide_lists(self):
        ids = {"remote": "project-widget", "trust": "trust-widget-0", "labels": "labels-widget"}
        after = self.example(ONE)[1]
        self.assertLessEqual(set(ids.values()), set(self.checks(after)))
        self.assertFalse(set(ids.values()) & set(self.checks(f"{after}unknown = 1\n")))
        gone = self.checks(after.replace("projects/widget", "projects/gone"))
        self.assertFalse(gone["project-widget"]["ok"])
        self.assertFalse({"trust-widget-0", "labels-widget"} & set(gone))
        by_copilot = self.checks(f'{after}worker.agent = "copilot"\nworkflows.dev = "no-such-skill"\n')
        self.assertFalse({"trust-widget-0", "skill-widget-dev"} & set(by_copilot))
        self.trust_record.unlink()
        self.assertTrue(self.checks(after)["trust-widget-0"]["ok"])  # a record it cannot read passes
        # A command that fails, a model no agent has and a missing deny list all pass.
        never = f'{after.replace("make test", "false")}worker.model = "no-such-model"\nissues_repo = "octo-org/plans"\n'
        self.assertFalse([item for item in self.checks(never).values() if not item["ok"]])
        text = flat(section(read(GUIDE), "What the check leaves out"))
        for words in ("cannot be loaded", "is not there", "Another agent than Claude Code", "cannot be read", "model names", "deny list",
                      "`test`, `lint` and `prepare`"):
            self.assertIn(words, text)

    def test_the_summary_names_nothing_private(self):
        summary = fenced("The closing summary", "text")
        for words in ("Passed", "To fix", "Not checked", "Undo"):
            self.assertIn(words, summary)
        for private in ("octo-org", "widget", "~/projects", "@", "/Users/"):
            self.assertNotIn(private, summary)
        undo, = [line for line in summary.splitlines() if line.startswith("Undo")]
        self.assertIn("Restart the deck only once", undo)


if __name__ == "__main__":
    unittest.main()
