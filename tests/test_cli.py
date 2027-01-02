"""The deck's command line: the one line it gives on a system other than macOS and Windows, doctor, init, add-project,
config, list, add, and install with the login service it defines. gh and the agents are faked where a test
needs them; git runs for real."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.__main__") is None:
    raise unittest.SkipTest("deck/__main__.py is not here yet")

import contextlib
import io
import json
import os
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
import time
import tomllib
from pathlib import Path
from unittest.mock import patch

from support import (
    REDACT_CASES,
    ROOT,
    WINDOWS,
    DeckTest,
    ProjectTest,
    command_line,
    fake_command,
    git_checkout,
    private,
)
from windows_gaps import skip_gaps

from deck import config, events, github, keep, system, tasks, tools, web

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

cli = command_line()

ELSEWHERE = "FinkyDeck runs on macOS and Windows in this release. Linux and WSL are not supported."

# Runs the deck as `python -m deck` does, on the system named by argv[2], and prints the deck modules it
# imported, however it ended.
AS_IF_ON = """import json, runpy, sys
sys.path.insert(0, sys.argv[1])
sys.platform = sys.argv[2]
try:
    runpy.run_module("deck", run_name="__main__", alter_sys=True)
finally:
    print(json.dumps(sorted(name for name in sys.modules if name.startswith("deck."))))
"""


def as_if_on(platform):
    return subprocess.run([sys.executable, "-I", "-c", AS_IF_ON, str(ROOT), platform], capture_output=True, text=True,
                          encoding="utf-8", timeout=60, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


class OtherSystemsTest(unittest.TestCase):
    def test_other_systems_get_one_line_and_exit_1_before_any_deck_import(self):
        # WSL is Linux to Python.
        for platform in ("linux", "freebsd", "cygwin"):
            with self.subTest(platform):
                done = as_if_on(platform)
                self.assertEqual((done.returncode, done.stderr), (1, ELSEWHERE + "\n"))
                self.assertEqual(json.loads(done.stdout), [])  # not deck.config, nor deck.system and its fcntl

    @unittest.skipIf(WINDOWS, "a deck that takes this for macOS imports macOS's own modules, which Windows lacks")
    def test_macos_runs_the_command_line(self):
        done = as_if_on("darwin")
        self.assertEqual(done.returncode, 2)  # argparse: no action given
        self.assertIn("deck.config", json.loads(done.stdout))
        self.assertNotIn(ELSEWHERE, done.stderr)

    @unittest.skipUnless(WINDOWS, "a deck that takes this for Windows imports Windows's own modules, which this system lacks")
    def test_windows_runs_the_command_line(self):
        done = as_if_on("win32")
        self.assertEqual(done.returncode, 2)  # argparse: no action given
        self.assertIn("deck.config", json.loads(done.stdout))
        self.assertNotIn(ELSEWHERE, done.stderr)

    @unittest.skipIf(WINDOWS, "test_windows_runs_the_command_line runs the whole command line there")
    def test_windows_passes_the_guard_into_the_deck_s_windows_calls(self):
        done = as_if_on("win32")
        self.assertNotIn(ELSEWHERE, done.stderr)
        # Past the guard, deck.system is imported, and what it imports for Windows this system lacks.
        self.assertIn(str(ROOT / "deck" / "system.py"), done.stderr)
        self.assertIn("ModuleNotFoundError", done.stderr)


class CommandLineTest(DeckTest):
    def deck(self, *args, stdin=""):
        """What `deck <args>` prints, run in this process."""
        out = io.StringIO()
        with patch("sys.argv", ["deck", *args]), patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def test_doctor_names_each_missing_command_and_a_config_it_cannot_load(self):
        fake = REDACT_CASES["cases"][19]["text"]  # GITHUB_TOKEN=…
        repo = git_checkout(Path(self.temp.name) / "repo")
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(repo))}\ntest = "{fake}"\n')
        with patch("deck.__main__.shutil.which", lambda name: None):
            report = cli.doctor()
        failing = {item["id"]: item for item in report["checks"] if not item["ok"]}
        self.assertEqual(set(failing), {"tool-git", "config"})  # gh is not among the commands the deck runs
        self.assertIn("looks like a secret", failing["config"]["detail"])
        # Missing tools are named, never the PATH they were looked for on.
        self.assertEqual((failing["tool-git"]["detail"], failing["tool-git"]["fix"]), ("no git on the deck's PATH", system.INSTALL["git"]))
        self.assertEqual((report["ok"], report["platform"], report["install"]), (False, sys.platform, system.INSTALL))

    def test_each_fix_installs_with_this_system_s_own_tools(self):
        # macOS's fixes are Homebrew's and Apple's; Windows has neither, and its fixes are winget's, or for Codex, which
        # winget does not carry, Codex's own installer: npm's would put a codex.cmd on PATH, which the deck cannot
        # start by its bare name.
        self.assertIs(system.INSTALL, system.WINDOWS_INSTALL if WINDOWS else system.MACOS_INSTALL)
        self.assertEqual(set(system.WINDOWS_INSTALL), set(system.MACOS_INSTALL))
        self.assertEqual([line.split()[0] for line in system.WINDOWS_INSTALL.values()],
                         ["winget", "winget", "powershell", "winget", "winget"])
        self.assertNotIn("npm", system.WINDOWS_INSTALL["codex"])
        # A task held for a missing agent names the same fix as doctor does.
        self.assertEqual(web.AGENTS, {"claude": system.INSTALL["claude"], "codex": system.INSTALL["codex"]})

    def test_doctor_s_fixes_run_the_deck_with_the_python_this_system_installs(self):
        # Windows's Python installs the py launcher, and no python3.
        self.assertEqual(system.deck_line("signin"), f"{'py' if WINDOWS else 'python3'} -m deck signin")
        self.assertEqual(github.SIGN_IN, f"sign in with: {system.deck_line('signin')}")
        for windows, launcher in ((False, "python3"), (True, "py")):
            with self.subTest(windows=windows), patch.object(system, "WINDOWS", windows):
                fixes = {item["id"]: item["fix"] for item in cli.github_signin({"github_app_client_id": ""})}
                self.assertEqual(fixes["github-app"], f"{launcher} -m deck app create [--org ORG]")
                with patch("deck.github.status", return_value={"signed_in": False}):
                    fixes = {item["id"]: item["fix"] for item in cli.github_signin({"github_app_client_id": "Iv1.abc"})}
                self.assertEqual(fixes["github-signin"], f"{launcher} -m deck signin")
                with patch("deck.__main__.shutil.which", lambda name: None):
                    fixes = {item["id"]: item["fix"] for item in cli.doctor()["checks"]}
                self.assertEqual(fixes["config"], f"{launcher} -m deck init")

    def test_doctor_warns_of_an_installation_that_lacks_a_permission_and_links_to_where_it_is_granted(self):
        """Setup shows these from the App's access check itself, so in doctor they warn and pass, as the sign-in does."""
        page = "https://github.com/organizations/acme/settings/installations/7"
        rows = [{"project": "a, b", "repo": "acme/a, acme/b", "owner": "acme", "account": "Organization", "problem": problem, "url": page}
                for problem in ("no_projects", "no_issue_fields")]
        rows.append({"project": "c", "repo": "beta/c", "owner": "beta", "account": "Organization", "problem": "", "url": ""})
        answer = {"signed_in": True, "expired": False, "error": "", "install": "", "projects": rows}
        cfg = {"github_app_client_id": "Iv1.abc"}
        with patch("deck.github.status", return_value={"signed_in": True}), patch("deck.web.access_view", return_value=answer):
            checks = {item["id"]: item for item in cli.github_signin(cfg)}
        fields = checks["github-no_issue_fields-acme"]
        self.assertEqual((fields["ok"], fields["warn"]), (True, True))
        self.assertIn("lacks the organization's Issue fields permission (read)", fields["label"])
        self.assertNotIn(" has ", fields["label"])
        self.assertIn("a, b", fields["label"])
        self.assertIn(page, fields["fix"])
        self.assertIn("the App's settings", fields["fix"])
        self.assertIn("lacks write access to the organization's Projects", checks["github-no_projects-acme"]["label"])
        self.assertEqual(sorted(checks), ["github-app", "github-no_issue_fields-acme", "github-no_projects-acme", "github-signin"])
        # A check that did not finish says so as a warning, and doctor still passes.
        with patch("deck.github.status", return_value={"signed_in": True}), \
                patch("deck.web.access_view", return_value=answer | {"error": "Could not reach GitHub", "projects": []}):
            checks = {item["id"]: item for item in cli.github_signin(cfg)}
        self.assertEqual((checks["github-access"]["ok"], checks["github-access"]["warn"]), (True, True))
        self.assertIn("Could not reach GitHub", checks["github-access"]["detail"])
        with patch("deck.github.status", return_value={"signed_in": False}), patch("deck.web.access_view") as access:
            cli.github_signin(cfg)
        access.assert_not_called()
        # Setup in VS Code checks the App's access through the deck's API, so the doctor it runs does not check it too.
        self.write_config('github_app_client_id = "Iv1.abc"\n')
        for args, calls in ((["--json", "--no-access"], 0), (["--json"], 1)):
            with patch("deck.github.status", return_value={"signed_in": True}), contextlib.redirect_stdout(io.StringIO()) as said, \
                    patch("deck.web.access_view", return_value=answer) as access:
                cli.doctor_command(cli.parser().parse_args(["doctor", *args]))
            self.assertEqual(access.call_count, calls, args)
            self.assertIn("github-signin", [item["id"] for item in json.loads(said.getvalue())["checks"]])

    def test_doctor_checks_copilot_for_a_project_on_it_and_never_shows_a_token(self):
        root = Path(self.temp.name)
        bin_, token = root / "bin", "gho_" + "Q" * 36
        bin_.mkdir()

        def program(name, code):  # prints a token, as `gh auth token` does, and exits with `code`
            fake_command(bin_ / name, f"#!/bin/sh\necho {token}\nexit {code}\n")

        def doctor():
            """doctor run as its own process, so what gh prints to the streams it inherits is seen too."""
            done = subprocess.run([sys.executable, "-m", "deck", "doctor", "--json"], cwd=ROOT, capture_output=True,
                                  text=True, encoding="utf-8", timeout=60,
                                  env=environment | {"FINKYDECK_HOME": str(config.HOME), "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertNotIn(token, done.stdout + done.stderr)
            return {item["id"]: item for item in json.loads(done.stdout)["checks"]}

        program("copilot", 0)
        program("gh", 1)
        demo = f'[projects.demo]\npath = {config.toml_value(str(root / "demo"))}\n'
        self.write_config(demo + '[projects.demo.worker]\nagent = "copilot"\n')
        environment = {"PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(root)}
        checks = doctor()
        # Copilot's install is on its agent row alone; its sign-in on a row for each project that runs it.
        self.assertNotIn("tool-copilot", checks)
        self.assertEqual(checks["agent-copilot"]["label"],
                         "Agent copilot: installed, version unknown, sign-in read for each project that runs it; can work and review")
        signin = checks["copilot-signin-demo"]
        self.assertEqual((signin["ok"], signin["fix"], signin["label"]), (False, "copilot login", "Project demo: Copilot CLI signed in"))
        self.assertIn("gh is not signed in", signin["detail"])
        program("gh", 0)  # Copilot takes gh's sign-in
        self.assertTrue(doctor()["copilot-signin-demo"]["ok"])
        with patch.dict(os.environ, environment, clear=True), patch.dict(tools._signed_in, clear=True):
            # A reviewer on Copilot needs it too; with no copilot on PATH, its install is the fix.
            (bin_ / "copilot").unlink()
            self.write_config(demo + '[projects.demo.reviewer]\nagent = "copilot"\n')
            checks = {item["id"]: item for item in cli.doctor()["checks"]}
            copilot = checks["agent-copilot"]
            self.assertEqual((copilot["ok"], copilot.get("warn"), copilot["fix"]), (True, True, system.INSTALL["copilot"]))
            self.assertNotIn("tool-copilot", checks)
            self.assertNotIn("copilot-signin-demo", checks)
            # A deck with no project on Copilot is not asked about it.
            self.write_config(demo)
            self.assertFalse({"tool-copilot", "copilot-signin-demo"} & {item["id"] for item in cli.doctor()["checks"]})

    def test_on_windows_a_copilot_sign_in_the_deck_cannot_confirm_warns_naming_credential_manager(self):
        """Windows's Credential Manager tells whether it keeps an item only by handing over its secret, so the deck
        cannot confirm the account `copilot login` stored there: the row warns and passes rather than fail."""
        with patch.object(system, "WINDOWS", True):
            unsure, signed_out = cli.copilot_signin("demo", None), cli.copilot_signin("demo", False)
        self.assertEqual((unsure["ok"], unsure.get("warn"), unsure.get("optional"), unsure["fix"]), (True, True, True, "copilot login"))
        self.assertIn("cannot tell", unsure["detail"])
        self.assertIn("config.json cannot be read", unsure["detail"])
        self.assertIn("`gh auth token` did not answer", unsure["detail"])
        self.assertIn("Credential Manager", unsure["detail"])
        self.assertNotIn("Keychain", unsure["label"] + unsure["detail"])
        self.assertFalse(signed_out["ok"])
        with patch.object(system, "WINDOWS", False):
            unsure = cli.copilot_signin("demo", None)
        self.assertEqual((unsure["ok"], unsure.get("warn")), (False, None))
        self.assertIn("Keychain", unsure["detail"])

    def test_on_windows_a_gh_that_does_not_answer_is_a_reason_of_its_own_the_deck_cannot_tell(self):
        """With Copilot's config.json read and no account stored in it, Credential Manager is never asked: a `gh auth
        token` that does not answer is then the only reason the deck cannot tell, and the row says it as one."""
        root = Path(self.temp.name)
        (root / ".copilot").mkdir()
        (root / ".copilot" / "config.json").write_text("{}", encoding="utf-8")
        project = {"pass_env": []}
        with patch.dict(os.environ, {"PATH": os.environ.get("PATH", ""), "HOME": str(root)}, clear=True), \
                patch.object(system, "WINDOWS", True), patch("deck.copilot.gh_signed_in", return_value=None):
            [signin] = cli.copilot_signins([("demo", project)])
        self.assertEqual((signin["ok"], signin.get("warn")), (True, True))
        self.assertRegex(signin["detail"], r"^The deck cannot tell: `gh auth token` did not answer, or ")

    def test_doctor_says_whether_claude_s_bypass_disclaimer_is_accepted_once_a_project_runs_claude_in_bypass(self):
        root = Path(self.temp.name)
        demo = f'[projects.demo]\npath = {config.toml_value(str(root / "demo"))}\n'
        self.write_config(demo)
        self.assertEqual(cli.bypass_checks(config.load()), [])
        self.write_config(demo + 'permission_mode = "bypassPermissions"\n')
        cfg = config.load()
        with patch("deck.tools.bypass_accepted", return_value=False):
            row, = cli.bypass_checks(cfg)
        self.assertEqual((row["ok"], row.get("warn"), row["fix"]), (True, True, "claude --dangerously-skip-permissions"))
        self.assertTrue(row.get("optional"))  # Setup in the sidebar lists it, as an offer
        self.assertIn("demo", row["label"])
        with patch("deck.tools.bypass_accepted", return_value=True):
            row, = cli.bypass_checks(cfg)
        self.assertEqual((row["ok"], row.get("warn"), row["fix"]), (True, None, ""))
        # Copilot takes the mode as a flag of its own, with no disclaimer.
        self.write_config(demo + 'permission_mode = "bypassPermissions"\n[projects.demo.worker]\nagent = "copilot"\n')
        self.assertEqual(cli.bypass_checks(config.load()), [])

    def test_doctor_reports_each_agent_by_its_exit_codes_and_never_shows_a_token(self):
        root = Path(self.temp.name)
        bin_, token = root / "bin", "sk-ant-oat01-" + "Q" * 40
        bin_.mkdir()

        def program(name, code):  # prints a token, as a status command may, and exits with `code`
            fake_command(bin_ / name, f"#!/bin/sh\necho {token}\necho {token} >&2\n[ \"$1\" = --version ] && echo 9.9.9 && exit 0\nexit {code}\n")

        def doctor(*args):
            done = subprocess.run([sys.executable, "-m", "deck", "doctor", *args], cwd=ROOT, capture_output=True,
                                  text=True, encoding="utf-8", timeout=60,
                                  env={"PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(root),
                                       "FINKYDECK_HOME": str(config.HOME), "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertNotIn(token, done.stdout + done.stderr)
            return done.stdout

        program("claude", 1)  # signed out, by its exit code alone: nothing it prints says so
        program("codex", 0)
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(root / "demo"))}\n')
        report = json.loads(doctor("--json"))
        rows = {item["id"]: item for item in report["checks"] if item["id"].startswith("agent-")}
        self.assertEqual(set(rows), {"agent-claude", "agent-codex", "agent-copilot"})
        claude, codex, copilot = rows["agent-claude"], rows["agent-codex"], rows["agent-copilot"]
        # The worker the deck runs is signed out: a warning with its fix, which leaves doctor passing as it was.
        self.assertEqual((claude["ok"], claude.get("warn"), claude["fix"]), (True, True, "claude auth login"))
        self.assertEqual(claude["label"], "Agent claude: installed, 9.9.9, signed out; can work and review")
        self.assertIn("worker", claude["detail"])
        self.assertEqual((codex["ok"], codex.get("warn"), codex["fix"]), (True, None, ""))
        self.assertEqual(codex["label"], "Agent codex: installed, 9.9.9, signed in; can review")
        # An agent no role runs is reported, with nothing to fix.
        self.assertEqual((copilot["ok"], copilot.get("warn"), copilot["fix"]), (True, None, ""))
        self.assertEqual(copilot["label"], "Agent copilot: not installed; can work and review")
        self.assertNotIn("version", copilot)
        self.assertIn("WARN Agent claude: installed, 9.9.9, signed out; can work and review - claude auth login", doctor())
        # A reviewer that is not installed warns with its install command.
        (bin_ / "codex").unlink()
        codex = {item["id"]: item for item in json.loads(doctor("--json"))["checks"]}["agent-codex"]
        self.assertEqual((codex["ok"], codex.get("warn"), codex["fix"]), (True, True, system.INSTALL["codex"]))
        (bin_ / "claude").unlink()  # as does the worker's
        claude = {item["id"]: item for item in json.loads(doctor("--json"))["checks"]}["agent-claude"]
        self.assertEqual((claude["ok"], claude.get("warn"), claude["fix"]), (True, True, system.INSTALL["claude"]))
        self.assertIn("Agent claude: not installed", claude["label"])
        self.assertIn(str(bin_), claude["searched"])
        self.assertNotIn(str(bin_), claude["detail"])  # Setup in the sidebar shows this
        self.assertIn(f"looked in {bin_}", doctor())

    def test_doctor_names_a_quoted_folder_of_path_whole_as_windows_searches_it(self):
        folders = [str(Path(self.temp.name) / name) for name in ("npm;tools", "elsewhere")]
        missing = {"path": None, "signed_in": None, "version": ""}
        with patch.object(system, "WINDOWS", True), patch.dict(os.environ, {"PATH": f'"{folders[0]}";;{folders[1]}'}):
            row = cli.agent_check("claude", missing, ["project demo's worker"])
        self.assertEqual(row["searched"], folders)
        report = {"ok": True, "version": "1", "home": "", "checks": [row]}
        with patch.object(cli, "doctor", return_value=report), contextlib.redirect_stdout(io.StringIO()) as said, \
                self.assertRaises(SystemExit):
            cli.doctor_command(cli.parser().parse_args(["doctor"]))
        self.assertEqual([line.strip() for line in said.getvalue().splitlines() if "looked in" in line],
                         [f"looked in {folder}" for folder in folders])

    def test_doctor_fails_an_agent_too_old_for_a_role_warns_for_one_no_role_uses_and_for_a_version_it_cannot_read(self):
        bin_, least = Path(self.temp.name) / "bin", tools.LEAST["copilot"]
        bin_.mkdir()

        def row(printed, uses=("project demo's worker",)):
            fake_command(bin_ / "copilot", f"#!/bin/sh\necho '{printed}'\n")
            with patch.dict(os.environ, {"PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}):
                return cli.agent_check("copilot", tools.agents(("copilot",))["copilot"], list(uses))

        old = row("GitHub Copilot CLI 1.0.90.")
        self.assertEqual((old["ok"], old.get("warn"), old["fix"]), (False, None, "copilot update"))
        self.assertIn("installed, 1.0.90, ", old["label"])
        self.assertEqual(old["version"], "1.0.90")
        self.assertIn(f"`copilot` is 1.0.90, older than {least}, the least the deck needs", old["detail"])
        self.assertIn("project demo's worker", old["detail"])
        unused = row("GitHub Copilot CLI 1.0.90.", uses=())
        self.assertEqual((unused["ok"], unused.get("warn"), unused["fix"]), (True, True, "copilot update"))
        for version in (least, "1.0.1000", "2.0.0"):
            new = row(f"GitHub Copilot CLI {version}.")
            self.assertEqual((new["ok"], new.get("warn"), new["fix"], new["version"]), (True, None, "", version))
            self.assertIn(f"installed, {version}, ", new["label"])
        unknown = row("")
        self.assertEqual((unknown["ok"], unknown.get("warn"), unknown["version"]), (True, True, ""))
        self.assertIn("version unknown", unknown["label"])
        self.assertIn("copilot --version", unknown["fix"])

    def test_the_fix_of_an_agent_too_old_is_the_update_command_of_what_installed_it_on_macos_and_windows(self):
        for path, fix in (("/opt/homebrew/Caskroom/copilot-cli/1.0.90/copilot", "brew upgrade copilot-cli"),
                          (r"C:\Users\me\AppData\Local\Microsoft\WinGet\Links\copilot.exe", "winget upgrade GitHub.Copilot")):
            with patch("deck.system.os.path.realpath", lambda path: path):
                row = cli.agent_check("copilot", {"path": path, "signed_in": None, "version": "1.0.90"}, ["the deck's worker"])
            self.assertEqual((row["ok"], row["fix"]), (False, fix))

    def test_doctor_reads_each_copilot_project_s_sign_in_with_that_project_s_own_pass_env(self):
        root = Path(self.temp.name)
        bin_ = root / "bin"
        bin_.mkdir()
        for name, code in (("copilot", 0), ("gh", 1)):
            fake_command(bin_ / name, f"#!/bin/sh\nexit {code}\n")
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(root / "demo"))}\n[projects.demo.worker]\nagent = "copilot"\n'
                          f'[projects.other]\npath = {config.toml_value(str(root / "other"))}\npass_env = ["COPILOT_GITHUB_TOKEN"]\n'
                          '[projects.other.reviewer]\nagent = "copilot"\n')
        environment = {"PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(root),
                       "COPILOT_GITHUB_TOKEN": "gho_" + "Q" * 36}
        with patch.dict(os.environ, environment, clear=True), patch.dict(tools._signed_in, clear=True):
            checks = {item["id"]: item for item in cli.doctor()["checks"]}
        # Only the project whose pass_env gives Copilot the token has it.
        self.assertEqual((checks["copilot-signin-demo"]["ok"], checks["copilot-signin-other"]["ok"]), (False, True))

    def test_doctor_reads_copilot_s_sign_in_once_per_environment_and_every_environment_at_once(self):
        root = Path(self.temp.name)
        bin_, ran = root / "bin", root / "ran"
        bin_.mkdir()
        ran.mkdir()
        fake_command(bin_ / "copilot", "#!/bin/sh\nexit 0\n")
        # gh signs Copilot in only once the other environment's gh is running too: one at a time, each gives up. The
        # folder is written with forward slashes, which sh on Windows takes too: it reads a backslash as an escape.
        ran_ = ran.as_posix()
        fake_command(bin_ / "gh", f"#!/bin/sh\n[ \"$*\" = \"auth token\" ] || exit 1\ntouch {ran_}/$$\ni=0\n"
                                  f"while [ $(ls {ran_} | wc -l) -lt 2 ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done\n"
                                  f"[ $(ls {ran_} | wc -l) -ge 2 ]\n")
        self.write_config("".join(f'[projects.{name}]\npath = {config.toml_value(str(root / name))}\npass_env = ["{passed}"]\n'
                                  f'[projects.{name}.worker]\nagent = "copilot"\n'
                                  for name, passed in (("one", "DECK_ONE"), ("two", "DECK_TWO"), ("three", "DECK_ONE"))))
        environment = {"PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(root), "DECK_ONE": "1", "DECK_TWO": "2"}
        with patch.dict(os.environ, environment, clear=True), patch.dict(tools._signed_in, clear=True):
            checks = {item["id"]: item for item in cli.doctor()["checks"]}
        self.assertEqual([checks[f"copilot-signin-{name}"]["ok"] for name in ("one", "two", "three")], [True, True, True])
        self.assertEqual(len(list(ran.iterdir())), 2)  # "three" is given what "one" is: its answer is one's

    def test_doctor_says_it_cannot_tell_when_copilot_s_record_cannot_be_read(self):
        root = Path(self.temp.name)
        bin_ = root / "bin"
        (root / ".copilot").mkdir()
        (root / ".copilot" / "config.json").write_text("{not json", encoding="utf-8")
        bin_.mkdir()
        fake_command(bin_ / "copilot", "#!/bin/sh\nexit 0\n")
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(root / "demo"))}\n[projects.demo.worker]\nagent = "copilot"\n')
        environment = {"PATH": f"{bin_}{os.pathsep}/usr/bin{os.pathsep}/bin", "HOME": str(root)}
        with patch.dict(os.environ, environment, clear=True), patch.dict(tools._signed_in, clear=True):
            signin = {item["id"]: item for item in cli.doctor()["checks"]}["copilot-signin-demo"]
        # Not shown as signed in: Setup lists it, saying the deck cannot tell; on Windows, where the deck cannot ask
        # Credential Manager either, as a warning.
        self.assertEqual((signin["ok"], signin.get("warn"), signin["fix"]), (True, True, "copilot login") if WINDOWS
                         else (False, None, "copilot login"))
        self.assertIn("cannot tell", signin["detail"])

    def test_example_config_matches_init(self):
        """config.example.toml is what `deck init` writes, with the example project's block in place of the
        commented one: both come from the schema, so neither falls behind it."""
        example = (ROOT / "config.example.toml").read_text(encoding="utf-8")
        path, _ = config.init()
        written = path.read_text(encoding="utf-8")
        self.assertEqual(written, config.TEMPLATE)
        self.assertEqual(example, config.EXAMPLE)
        hint, block, status = "\n\n# One block per repository", "\n\n[projects.example]\n", "\n\n# The Status a task sets"
        self.assertEqual(example[:example.index(block)], written[:written.index(hint)])
        self.assertEqual(example[example.index(status):], written[written.index(status):])
        loaded = config.load(tomllib.loads(example))
        self.assertEqual(loaded["projects"]["example"]["path"], Path("~/projects/example").expanduser())
        self.assertEqual({key: value for key, value in loaded.items() if key != "projects"},
                         {key: value for key, value in config.load(tomllib.loads(written)).items() if key != "projects"})

    def test_config_answers_in_json_and_refuses_in_json(self):
        self.assertEqual(json.loads(self.deck("config", "get", "--json"))["path"], str(config.HOME / "config.toml"))
        answer = json.loads(self.deck("config", "set", "--json", '{"scope": "deck", "key": "max_parallel", "value": 5}'))
        self.assertEqual((answer["ok"], answer["scope"], answer["key"]), (True, "deck", "max_parallel"))
        self.assertEqual(tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))["max_parallel"], 5)
        for args in (("set", "--json", "not json"), ("set", "--json", '{"scope": "deck", "key": "max_parallel"}'),
                     ("remove-project", "ghost", "--json")):
            said = io.StringIO()
            with self.subTest(args), self.assertRaises(SystemExit) as ended, patch("sys.argv", ["deck", "config", *args]), \
                 contextlib.redirect_stdout(said):
                cli.main()
            self.assertEqual(ended.exception.code, 1)
            self.assertFalse(json.loads(said.getvalue())["ok"])
        # In words, a refusal is raised for the command line to print.
        with self.assertRaisesRegex(ValueError, "no project named ghost"):
            self.deck("config", "remove-project", "ghost")

    def test_the_deck_starts_from_runtime_current_when_it_runs_from_the_copy_vscode_keeps(self):
        folder = config.HOME / "runtime" / "0.2.0"
        (folder / "deck").mkdir(parents=True)
        (folder / "deck" / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        self.assertEqual(cli.working_directory(folder.resolve()), config.HOME / "runtime" / "current")
        self.assertEqual(cli.working_directory(ROOT), ROOT)

    def test_the_deck_serves_from_its_home_whatever_folder_it_was_started_in(self):
        # On Windows a folder that is a program's working folder cannot be moved: not the copy the deck runs from.
        self.write_config("")
        self.addCleanup(os.chdir, Path.cwd())
        served = []
        with patch("deck.web.serve", lambda cfg, port: served.append(Path.cwd().resolve())):
            self.deck("serve")
        self.assertEqual(served, [config.HOME])

    def test_a_deck_found_by_its_path_passes_that_path_on_to_no_command_it_starts(self):
        mine = os.pathsep.join(["", ".", str(Path(self.temp.name) / "lib")])
        for given, left in (({}, None), ({"FINKYDECK_PYTHONPATH": mine}, mine)):
            with self.subTest(given=given), patch.dict(os.environ, {"PYTHONPATH": str(ROOT), "PYTHONSAFEPATH": "1", **given}):
                self.deck("list")
                self.assertEqual([os.environ.get(name) for name in ("PYTHONPATH", "PYTHONSAFEPATH", "FINKYDECK_PYTHONPATH")],
                                 [left, None, None])
        # A PYTHONPATH that is not this deck's folder is yours, and stays as it is.
        with patch.dict(os.environ, {"PYTHONPATH": mine, "PYTHONSAFEPATH": "1"}):
            self.deck("list")
            self.assertEqual((os.environ["PYTHONPATH"], os.environ["PYTHONSAFEPATH"]), (mine, "1"))

    def test_the_deck_runs_in_its_home_by_the_path_of_its_code_and_loads_nothing_from_that_home(self):
        home = config.HOME.with_name(f"deck{os.pathsep}home")  # a folder's name may hold what separates a PYTHONPATH's
        code = home / "runtime" / "0.6.0"
        shutil.copytree(ROOT / "deck", code / "deck", ignore=shutil.ignore_patterns("__pycache__"))
        (home / "json.py").write_text("raise SystemExit('loaded from the home')\n", encoding="utf-8")
        for yours in ("", os.pathsep, ".", os.pathsep.join(["lib", "", "."])):
            env = {**os.environ, "FINKYDECK_HOME": str(home), "PYTHONPATH": str(Path("runtime", "0.6.0")), "PYTHONSAFEPATH": "1",
                   "FINKYDECK_PYTHONPATH": yours, "PYTHONDONTWRITEBYTECODE": "1"}
            with self.subTest(yours=yours):
                done = subprocess.run([sys.executable, "-m", "deck", "config", "get", "--json"], cwd=home, env=env,
                                      capture_output=True, text=True, encoding="utf-8", timeout=60)
                self.assertEqual((done.returncode, done.stderr), (0, ""))
                self.assertEqual(json.loads(done.stdout)["path"], str(home / "config.toml"))

    def test_a_relative_checkout_is_the_same_one_once_the_deck_serves_from_its_home_and_reads_its_config_again(self):
        code = Path(self.temp.name).resolve() / "code"
        code.mkdir()
        checkout = git_checkout(code.with_name("widgets"))
        subprocess.run(["git", "-C", checkout, "remote", "add", "origin", "https://github.com/acme/widgets.git"], check=True)
        text = '[projects.demo]\npath = "../widgets"\nsandbox_read = ["../kit", "~/kit"]\n'
        text += f'settings = "../{config.HOME.name}/settings/demo.json"\n'
        self.write_config(text)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(code)  # as `python -m deck serve` is started
        seen = []

        def serve(cfg, _port):
            seen.append(dict(cfg["projects"]["demo"]))
            self.write_config(text + 'base = "origin/dev"\n')
            web.reload(cfg)
            seen.append(cfg["projects"]["demo"])
        with patch("deck.config.CODE", code), patch("deck.web.serve", serve), patch.dict(events.REVS), patch.dict(web.STATUS):
            self.deck("serve")
            self.assertEqual(Path.cwd().resolve(), config.HOME)
            worktree = "../widgets/.claude/worktrees/deck-1"  # as a task's record names it
            self.assertEqual(tasks.work({"id": 1, "worktree": worktree}), checkout / ".claude" / "worktrees" / "deck-1")
            with self.assertRaisesRegex(ValueError, "already the project demo"):
                config.add_project(checkout, "again")
        for project in seen:
            self.assertEqual((project["path"], project["repo"]), (checkout, "acme/widgets"))
            self.assertEqual(project["sandbox_read"], [str(code.with_name("kit")), "~/kit"])
            self.assertEqual(project["settings"], str(config.HOME / "settings" / "demo.json"))
        self.assertEqual([project["base"] for project in seen], ["origin/main", "origin/dev"])

    @unittest.skipIf(WINDOWS, "Windows itself takes `..` out of a path before it looks at any link")
    def test_a_relative_checkout_past_a_link_is_the_one_the_system_finds_there(self):
        root = Path(self.temp.name).resolve()
        code, elsewhere = root / "code", root / "elsewhere"
        (elsewhere / "deep").mkdir(parents=True)
        code.mkdir()
        (code / "link").symlink_to(elsewhere / "deep")
        for folder, owner in ((code, "wrong"), (elsewhere, "acme")):
            checkout = git_checkout(folder / "widgets")
            subprocess.run(["git", "-C", checkout, "remote", "add", "origin", f"https://github.com/{owner}/widgets.git"], check=True)
        with patch("deck.config.CODE", code):
            self.write_config('[projects.demo]\npath = "link/../widgets"\nsandbox_read = ["link/../kit", "link/kit"]\n')
            project = config.load()["projects"]["demo"]
            self.assertEqual((project["path"], project["repo"]), (elsewhere / "widgets", "acme/widgets"))
            self.assertEqual(project["sandbox_read"], [str(elsewhere / "kit"), str(code / "link" / "kit")])
            worktree = "link/../widgets/.claude/worktrees/deck-1"
            self.assertEqual(tasks.work({"id": 1, "worktree": worktree}), project["path"] / ".claude" / "worktrees" / "deck-1")


NO_SERVICE = "Windows has no login service: there `deck install` is refused before it looks for any command"


class InstallTest(DeckTest):
    def install(self, found):
        """`deck install` with `found` as what is on PATH; returns what it asked deck.system to install."""
        asked = []
        with patch("deck.__main__.shutil.which", found.get), \
             patch("deck.system.install_service", lambda *args: asked.append(args) or Path("/agents/x.plist")), \
             contextlib.redirect_stdout(io.StringIO()):
            cli.install()
        return asked

    @unittest.skipIf(system.WINDOWS, NO_SERVICE)
    def test_install_names_the_needed_command_it_cannot_find(self):
        with self.assertRaisesRegex(ValueError, "puts the folders of git on the deck's PATH, and cannot find git on this one"):
            self.install({"gh": "/opt/homebrew/bin/gh", "claude": "/opt/claude/bin/claude"})

    @unittest.skipIf(system.WINDOWS, NO_SERVICE)
    def test_install_puts_the_needed_commands_and_each_agent_found_on_the_path(self):
        (label, args, cwd, environment, log), = self.install({
            "gh": "/opt/gh/bin/gh", "git": "/usr/bin/git", "claude": "/opt/claude/bin/claude"})  # no codex; gh is not asked for
        self.assertEqual((label, args, cwd, log), (web.LABEL, [sys.executable, "-m", "deck", "serve"], cli.working_directory(),
                                                   config.HOME / "deck.log"))
        self.assertEqual(environment, {"PATH": "/usr/bin:/opt/claude/bin:/bin:/usr/sbin:/sbin",
                                       "FINKYDECK_HOME": str(config.HOME)})

    @unittest.skipIf(system.WINDOWS, NO_SERVICE)
    def test_install_puts_a_command_found_through_a_relative_folder_on_the_path_as_an_absolute_one(self):
        # launchd starts the deck in another folder, where a relative one names nothing.
        (_, _, _, environment, _), = self.install({"git": "tools/git", "claude": "/opt/claude/bin/claude"})
        self.assertEqual(environment["PATH"], f"{Path.cwd() / 'tools'}:/opt/claude/bin:/usr/bin:/bin:/usr/sbin:/sbin")

    def test_install_is_refused_on_windows_before_it_looks_for_any_command(self):
        # Windows has no launchd: there the extension starts the deck, and starts it again while VS Code is open.
        with patch.object(system, "WINDOWS", True), \
             self.assertRaisesRegex(OSError, "no login service for the deck on Windows.*VS Code"):
            self.install({})  # nothing on PATH, so any other check would fail first

    def test_deck_install_on_windows_is_refused_before_config_toml_is_read(self):
        # A new Windows home has no config.toml: the refusal still says why, not that the config is missing.
        with patch.object(system, "WINDOWS", True), patch("sys.argv", ["deck", "install"]), \
             self.assertRaisesRegex(OSError, "no login service for the deck on Windows.*VS Code"):
            cli.main()
        self.assertFalse((config.HOME / "config.toml").exists())

    def test_the_login_service_is_never_defined_on_windows(self):
        home = Path(self.temp.name)
        with patch("pathlib.Path.home", lambda: home), patch.object(system, "WINDOWS", True), \
             patch("deck.system.subprocess.run", lambda *args, **options: self.fail("nothing runs")), \
             self.assertRaisesRegex(OSError, "no login service for the deck on Windows"):
            system.install_service("local.example", ["python"], Path("/work"), {}, Path("/logs/deck.log"))
        self.assertFalse((home / "Library").exists())

    @unittest.skipUnless(sys.platform == "darwin", "the login service is a launchd job")
    def test_the_login_service_runs_the_deck_at_login_and_keeps_it_running(self):
        home = Path(self.temp.name)  # a home with no Library/LaunchAgents yet, as on a new account
        ran = []

        def run(args, **options):
            ran.append(args)
            return subprocess.CompletedProcess(args, 0 if len(ran) == 1 else 5, "", "Bootstrap failed: 5: Input/output error\n")
        with patch("pathlib.Path.home", lambda: home), patch("deck.system.subprocess.run", run):
            path = system.install_service("local.example", ["python3", "-m", "deck", "serve"], Path("/work"),
                                          {"PATH": "/usr/bin"}, Path("/logs/deck.log"))
            with self.assertRaisesRegex(OSError, "Bootstrap failed: 5"):
                system.install_service("local.example", ["python3"], Path("/work"), {}, Path("/logs/deck.log"))
        self.assertEqual(path, home / "Library" / "LaunchAgents" / "local.example.plist")
        self.assertEqual(plistlib.loads(path.read_bytes()), {
            "Label": "local.example", "ProgramArguments": ["python3"], "WorkingDirectory": "/work", "RunAtLoad": True,
            "KeepAlive": True, "EnvironmentVariables": {}, "StandardOutPath": "/logs/deck.log",
            "StandardErrorPath": "/logs/deck.log"})  # the second, refused install rewrote it
        self.assertEqual(ran[0], ["launchctl", "bootstrap", f"gui/{os.getuid()}", str(path)])


class ReinstallGuideTest(DeckTest):
    @unittest.skipUnless(sys.platform == "darwin", "the login service is a launchd job")
    def test_the_guide_checks_the_services_own_deck_before_it_unloads_it_and_installs_with_the_same(self):
        home = Path(self.temp.name).resolve() / "user home"
        bin_, work, agents = home / "bin", home / "the deck", home / "Library" / "LaunchAgents"
        for folder in (bin_, work, agents):
            folder.mkdir(parents=True)
        ran = home / "ran"
        fake_command(bin_ / "launchctl", f'#!/bin/sh\necho "launchctl $*" >> {shlex.quote(str(ran))}\n')
        python = fake_command(bin_ / "the python", f'#!/bin/sh\necho "$PWD|$FINKYDECK_HOME|$*" >> {shlex.quote(str(ran))}\n')
        done = subprocess.CompletedProcess([], 0, "", "")
        with patch("pathlib.Path.home", lambda: home), patch("deck.system.subprocess.run", lambda *args, **options: done):
            system.install_service(web.LABEL, [python, "-m", "deck", "serve"], work, {"FINKYDECK_HOME": "/deck home"}, ran)
        guide = (ROOT / "docs" / "settings.md").read_text(encoding="utf-8").partition("### The LaunchAgent's PATH")[2]
        blocks = re.findall(r"```sh\n(.*?)```", guide, re.DOTALL)
        self.assertEqual(len(blocks), 2)
        subprocess.run(["/bin/zsh", "-f", "-c", "".join(blocks)], check=True, timeout=30,
                       env={"HOME": str(home), "PATH": f"{bin_}:/usr/bin:/bin"})
        self.assertEqual(ran.read_text(encoding="utf-8").splitlines(), [
            f"{work}|/deck home|-m deck doctor", f"launchctl bootout gui/{os.getuid()}/{web.LABEL}",
            f"{work}|/deck home|-m deck install"])
        # The extension's README leads there, in place of commands that name neither the folder, Python nor home.
        readme = (ROOT / "vscode" / "README.md").read_text(encoding="utf-8")
        self.assertIn("docs/settings.md#the-launchagents-path", readme)
        self.assertNotIn("then `python3 -m deck install`", readme)


class TasksCommandTest(ProjectTest):
    def deck(self, *args, stdin=""):
        out = io.StringIO()
        with patch("sys.argv", ["deck", *args]), patch("sys.stdin", io.StringIO(stdin)), contextlib.redirect_stdout(out):
            cli.main()
        return out.getvalue()

    def test_list_prints_id_state_and_title_per_task(self):
        self.assertEqual(self.deck("list"), "")  # needs no config.toml
        for number in range(10):
            tasks.add(self.cfg, "demo", "dev", f"Task {number}", "Create a.txt")
        tasks.add(self.cfg, "demo", "research", "Two\nlines", "Find out")
        self.tick()  # starts the first three
        task = tasks.get(2)
        task |= {"state": "reviewing", "reviewer": "codex"}  # as a review that began records its reviewer
        tasks.save(task)
        lines = self.deck("list").splitlines()
        self.assertEqual(len(lines), 11)
        self.assertEqual(lines[0], " 1  Working          Task 0")
        self.assertEqual(lines[1], " 2  Codex reviewing  Task 1")
        self.assertEqual(lines[3], " 4  Queued           Task 3")
        self.assertEqual(lines[10], "11  Queued           Two lines")

    def test_pairs_prints_a_pass_list_row_per_worker_and_reviewer(self):
        """Each pair passes on a dev task of its own that merged after its reviewer's verdict on its worker's last change;
        otherwise its latest task says how far it got and why it waits, even one held before either agent started."""
        demo = self.cfg["projects"]["demo"]
        queued_with = {reviewer: self.cfg | {"projects": {"demo": demo | {"reviewer": demo["reviewer"] | {"agent": reviewer}}}}
                       for reviewer in ("", "codex", "copilot")}
        ran = {1: ("claude", "codex", "merged", {"worker": "claude", "reviewer": "codex"}),
               # merged after Claude changed the branch again in a round no one reviewed: task 1 stays the pass
               2: ("claude", "codex", "merged", {"worker": "claude", "reviewer": "codex", "head": "c0"}), 3: ("claude", "claude", "held", {}),
               4: ("copilot", "claude", "rejected", {}), 5: ("copilot", "claude", "merged", {"worker": "copilot", "reviewer": "claude"}),
               6: ("copilot", "copilot", "reviewing", {}),
               # sent back to another worker after Codex reviewed Claude's change, and merged unreviewed
               7: ("copilot", "codex", "merged", {"worker": "claude", "reviewer": "codex"}),
               8: ("", "", "held", {}),  # held before its worker started: the pair it was queued for
               9: ("claude", "", "merged", {}), 10: ("copilot", "codex", "merged", {"worker": "copilot", "reviewer": "codex"})}
        for number, (worker, reviewer, state, review) in ran.items():
            cfg = queued_with["copilot" if number == 8 else "" if number == 9 else "codex"]
            task = tasks.add(cfg, "demo", "research" if number == 10 else "dev", f"Task {number}", "Create a.txt")
            task |= {"state": state, "pr": f"https://github.com/o/r/pull/{number}"}
            task |= {role: agent for role, agent in (("worker", worker), ("reviewer", reviewer)) if agent}
            task |= {"review": {"verdict": "APPROVED", "head": "c1"} | review} if review else {}
            task |= {"work_head": "c1"} if state == "merged" else {}
            task |= {"reason": "Copilot is signed out | sign in"} if number == 3 else {}
            task |= {"reason": "Claude is signed out"} if number == 8 else {}
            task |= {"review_hold": "Copilot is at 95% of its\nweekly limit"} if number == 6 else {}
            tasks.save(task)
        self.assertEqual(self.deck("pairs").splitlines(), [
            "| Worker | Reviewer | Result | Task | Pull request |",
            "| --- | --- | --- | --- | --- |",
            "| Claude | Claude | Held: Copilot is signed out \\| sign in | 3 | https://github.com/o/r/pull/3 |",
            "| Claude | Codex | Pass | 1 | https://github.com/o/r/pull/1 |",
            "| Claude | Copilot | Held: Claude is signed out | 8 | https://github.com/o/r/pull/8 |",
            "| Copilot | Claude | Pass | 5 | https://github.com/o/r/pull/5 |",
            "| Copilot | Codex | Merged without a verdict from Codex on Copilot's change | 7 | https://github.com/o/r/pull/7 |",
            "| Copilot | Copilot | Copilot review waits: Copilot is at 95% of its weekly limit | 6 | https://github.com/o/r/pull/6 |"])

    def test_pairs_needs_no_config(self):
        self.assertEqual(self.deck("pairs").splitlines()[2], "| Claude | Claude | Not run |  |  |")

    def test_keep_lists_both_kinds_of_switch(self):
        self.assertEqual(self.deck("keep"), "Keep going is off everywhere\n")  # needs no config.toml
        since = time.mktime((2027, 1, 5, 10, 30, 0, 0, 0, -1))
        with keep.LOCK:
            keep.save({"PVTI_30": {"board": "acme/1", "epic": "acme/widgets#30", "since": since,
                                   "log": [{"at": since, "text": "Started #31 as task #1"}]}})
            keep.save({"widgets": {"repo": "acme/widgets", "boards": ["acme/1", "acme/2"], "since": since, "log": [],
                                   "notice": "The deck reads no Priority on acme/2"}}, "projects")
        self.assertEqual(self.deck("keep").splitlines(), [
            "Epic acme/widgets#30 on acme/1, since 2027-01-05 10:30. Last: Started #31 as task #1",
            "Project widgets on acme/1, acme/2, since 2027-01-05 10:30. The deck reads no Priority on acme/2"])

    def test_add_queues_a_task_with_its_prompt_from_standard_input(self):
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(self.repo))}\n')
        self.assertEqual(self.deck("add", "demo", "dev", "Make a.txt", "-", stdin="Create a.txt\n"), "Queued task #1\n")
        task = tasks.get(1)
        self.assertEqual((task["project"], task["kind"], task["title"], task["state"]), ("demo", "dev", "Make a.txt", "queued"))


class SkillCheckTest(ProjectTest):
    """doctor, which Setup in the sidebar shows, finds each skill a project names under workflows where a session's
    skill is looked for, before any task starts."""

    def skill_checks(self, workflows, extra=""):
        """doctor's checks of the demo project's skills, by id, with `workflows` set under [projects.demo.workflows]."""
        named = "".join(f'{kind} = "{name}"\n' for kind, name in workflows.items())
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(self.repo))}\n{extra}[projects.demo.workflows]\n{named}')
        with patch("deck.__main__.shutil.which", lambda name: None):
            checks = cli.doctor()["checks"]
        return {item["id"]: item for item in checks if item["id"].startswith(("skill-", "skills-"))}

    def test_doctor_finds_each_workflow_skill_where_a_session_would_and_names_a_misspelt_one(self):
        skills = Path(self.temp.name).resolve() / "dev-skills"
        self.skill(skills, "from-path")
        self.skill(self.repo / ".claude" / "skills", "from-repo")
        self.skill(self.claude_skills, "from-claude")
        self.skill(self.claude_managed, "from-managed")
        self.command(self.claude_own / "commands", "own-command")
        self.command(self.repo / ".claude" / "commands", "repo-command")
        self.commit("Add a command", ".claude/commands", push=True)
        found = {"research": "from-path", "dev": "from-repo", "spec": "from-claude", "tickets": "from-managed",
                 "decision": "repo-command"}
        checks = self.skill_checks(found, f'skills_path = {config.toml_value(str(skills))}\n')
        self.assertEqual({key: item["ok"] for key, item in checks.items()}, {f"skill-demo-{kind}": True for kind in found})
        self.assertTrue(self.skill_checks({"dev": "own-command"})["skill-demo-dev"]["ok"])
        # A skills_path skill is found only while the project has that skills_path.
        misspelt = self.skill_checks({"dev": "implment-issue", "spec": "from-path"})
        self.assertEqual({key: item["ok"] for key, item in misspelt.items()}, {"skill-demo-dev": False, "skill-demo-spec": False})
        failing = misspelt["skill-demo-dev"]
        self.assertIn("workflows.dev", failing["label"])
        self.assertIn("implment-issue", failing["label"])
        self.assertIn(str(config.HOME / "config.toml"), failing["fix"])
        self.assertIn(str(self.repo / ".claude" / "skills"), failing["detail"])

    def command(self, folder, name):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}.md").write_text("Do the work.\n", encoding="utf-8")

    def commit(self, message, where=".", push=False):
        """Commit what the checkout holds at `where` on main, and with `push` send it to origin/main, the base a task
        starts from."""
        for args in (["add", "-A", "--", where], ["commit", "-qm", message], *([["push", "-q", "origin", "main"]] if push else [])):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def test_doctor_finds_a_repository_skill_or_command_only_where_a_task_worktree_has_it_its_base(self):
        commands = self.repo / ".claude" / "commands"
        self.command(commands, "pushed-command")
        self.skill(self.repo / ".claude" / "skills", "pushed-skill")
        self.commit("Add a skill and a command", push=True)
        self.command(commands, "local-command")
        self.commit("Add a command origin has not")
        self.command(commands, "loose-command")
        # The base has .claude/skills, so the worktree has its own and Claude Code reads no other project skill.
        self.skill(self.repo / ".claude" / "skills", "loose-skill")
        named = {"research": "pushed-command", "dev": "pushed-skill", "spec": "local-command", "tickets": "loose-command",
                 "decision": "loose-skill"}
        checks = self.skill_checks(named)
        self.assertEqual({key: item["ok"] for key, item in checks.items()},
                         {"skill-demo-research": True, "skill-demo-dev": True, "skill-demo-spec": False,
                          "skill-demo-tickets": False, "skill-demo-decision": False})
        self.assertIn("origin/main:.claude/commands", checks["skill-demo-spec"]["detail"])
        self.assertIn("origin/main:.claude/skills", checks["skill-demo-decision"]["detail"])
        gone = self.skill_checks({"dev": "pushed-skill"}, 'base = "origin/gone"\n')
        self.assertEqual(set(gone), {"skills-path-demo"})
        self.assertIn("origin/gone", gone["skills-path-demo"]["label"])

    def test_doctor_counts_a_committed_link_only_when_it_leads_to_a_file_on_the_base(self):
        skills, commands = self.repo / ".claude" / "skills", self.repo / ".claude" / "commands"
        self.command(self.repo / "docs", "shared")
        commands.mkdir(parents=True)
        (commands / "linked.md").symlink_to("../../docs/shared.md")
        (commands / "twice.md").symlink_to("linked.md")
        (commands / "dangling.md").symlink_to("../../docs/missing.md")
        (commands / "outside.md").symlink_to("../../../outside.md")
        (skills / "dangling-skill").mkdir(parents=True)
        (skills / "dangling-skill" / "SKILL.md").symlink_to("missing.md")
        self.commit("Add linked commands and a skill", push=True)
        named = {"research": "linked", "dev": "twice", "spec": "dangling", "tickets": "dangling-skill", "decision": "outside"}
        self.assertEqual({key: item["ok"] for key, item in self.skill_checks(named).items()},
                         {"skill-demo-research": True, "skill-demo-dev": True, "skill-demo-spec": False,
                          "skill-demo-tickets": False, "skill-demo-decision": False})

    @unittest.skipIf(WINDOWS, "Windows names files in Unicode: no name there is bytes that are not UTF-8")
    def test_doctor_reads_a_base_that_holds_a_file_name_that_is_no_utf8(self):
        self.skill(self.repo / ".claude" / "skills", "build-it")
        self.commit("Add a skill")
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], input=b"x\n", cwd=self.repo, capture_output=True,
                              check=True).stdout.strip()
        # A file system that takes only UTF-8 names cannot hold this one: git's index can.
        subprocess.run([b"git", b"update-index", b"--add", b"--cacheinfo", b"100644," + blob + b",.claude/skills/caf\xe9.md"],
                       cwd=self.repo, check=True)
        subprocess.run(["git", "commit", "-qm", "Add a file whose name is no UTF-8"], cwd=self.repo, check=True)
        subprocess.run(["git", "push", "-q", "origin", "main"], cwd=self.repo, check=True)
        checks = self.skill_checks({"dev": "build-it", "spec": "implment-issue"})
        self.assertEqual({key: item["ok"] for key, item in checks.items()}, {"skill-demo-dev": True, "skill-demo-spec": False})

    def test_doctor_reports_a_folder_of_skills_it_cannot_read_and_goes_on(self):
        unreadable = str(self.claude_skills / "build-it" / "SKILL.md")
        with patch("deck.tasks.has_skill", side_effect=PermissionError(13, "Permission denied", unreadable)):
            checks = self.skill_checks({"dev": "build-it"})
        self.assertEqual(set(checks), {"skills-read-demo"})
        self.assertFalse(checks["skills-read-demo"]["ok"])
        self.assertIn(unreadable, checks["skills-read-demo"]["label"])
        self.assertIn("Permission denied", checks["skills-read-demo"]["label"])

    def test_plain_doctor_prints_the_folders_it_looked_in_for_a_skill_it_cannot_find(self):
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(self.repo))}\n[projects.demo.workflows]\ndev = "implment-issue"\n')
        out = io.StringIO()
        with patch("deck.__main__.shutil.which", lambda name: None), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as ended:
            cli.doctor_command(cli.parser().parse_args(["doctor"]))
        self.assertEqual(ended.exception.code, 1)
        printed = out.getvalue()
        self.assertIn("FIX  Project demo: workflows.dev names the skill implment-issue, which Claude cannot find", printed)
        self.assertIn(f"Looked for implment-issue/SKILL.md in {self.repo / '.claude' / 'skills'}", printed)

    def test_doctor_names_a_skills_path_that_is_no_folder_and_checks_no_skill_of_another_agent(self):
        gone = Path(self.temp.name).resolve() / "gone"
        checks = self.skill_checks({"dev": "build-it"}, f'skills_path = {config.toml_value(str(gone))}\n')
        self.assertEqual(set(checks), {"skills-path-demo"})
        self.assertFalse(checks["skills-path-demo"]["ok"])
        self.assertIn(str(gone), checks["skills-path-demo"]["label"])
        # Copilot is given the skill's name alone, and looks for it where it looks.
        self.assertEqual(self.skill_checks({"dev": "build-it"}, '[projects.demo.worker]\nagent = "copilot"\n'), {})
        # With no skill named, a start never looks in skills_path, so it holds nothing.
        self.assertEqual(self.skill_checks({}, f'skills_path = {config.toml_value(str(gone))}\n'), {})


class CarriedCommandLineTest(DeckTest):
    """`python -m deck` from this checkout, as the extension runs it, with the real git on its PATH, a `security`
    whose Keychain keeps no sign-in, and neither gh, claude nor codex."""

    def setUp(self):
        super().setUp()
        bin_ = Path(self.temp.name) / "bin"
        bin_.mkdir()
        (bin_ / "security").write_text(f"#!/bin/sh\nexit {system.KEYCHAIN_MISSING}\n", encoding="utf-8")
        (bin_ / "security").chmod(0o755)
        (bin_ / "git").symlink_to(shutil.which("git"))
        # Claude Code trusts the test's folder.
        (Path(self.temp.name) / ".claude.json").write_text(json.dumps(
            {"projects": {str(Path(self.temp.name).resolve()): {"hasTrustDialogAccepted": True}}}), encoding="utf-8")
        self.env = {"PATH": str(bin_), "HOME": os.environ["HOME"], "FINKYDECK_HOME": str(config.HOME),
                    "PYTHONDONTWRITEBYTECODE": "1", "CLAUDE_CONFIG_DIR": self.temp.name}

    def run_deck(self, *args):
        done = subprocess.run([sys.executable, "-m", "deck", *args], cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", timeout=60, env=self.env)
        return done.returncode, done.stdout, done.stderr

    def failing(self):
        code, out, _ = self.run_deck("doctor", "--json")
        self.assertEqual(code, 0)
        return {item["id"]: item for item in json.loads(out)["checks"] if not item["ok"]}

    def test_doctor_init_and_add_project_as_the_extension_runs_them(self):
        home = config.HOME
        code, out, _ = self.run_deck("doctor", "--json")
        report = json.loads(out)
        self.assertEqual((code, report["ok"], report["version"], report["home"]), (0, False, web.VERSION, str(home)))
        self.assertEqual({key: item["fix"] for key, item in self.failing().items()}, {"config": system.deck_line("init")})
        # Setup in VS Code offers what writes config.toml in place of the command line, which doctor still prints.
        self.assertEqual(self.failing()["config"]["action"], {"kind": "init"})
        self.assertIn(f" - {system.deck_line('init')}\n", self.run_deck("doctor")[1])
        self.assertFalse([item for item in report["checks"] if "gh" in item["id"].split("-")])  # gh is not asked for
        self.assertEqual(self.run_deck("doctor")[0], 1)  # in words, a failing check is exit code 1
        # init writes a commented config, only you can read it, and never replaces one.
        self.assertEqual(self.run_deck("init", "--port", "8781")[:2], (0, f"Wrote {home / 'config.toml'}\n"))
        self.assertTrue(private(home / "config.toml"))
        written = (home / "config.toml").read_text(encoding="utf-8")
        self.assertRegex(written, r"\nport = 8781 +# The port")
        self.assertEqual({key: item["fix"] for key, item in self.failing().items()},
                         {"projects": f"FinkyDeck: Add workspace folder as project, or {system.deck_line('add-project <path>')}"})
        # add-project checks the folder, names the project after it, and reads its GitHub repository from origin.
        repo = git_checkout(Path(self.temp.name).resolve() / "repo")
        subprocess.run(["git", "remote", "add", "origin", "git@github.com:someone/demo-repo.git"], cwd=repo, check=True)
        code, out, _ = self.run_deck("add-project", str(repo / "."), "--json")
        self.assertEqual((code, json.loads(out)), (0, {"name": "repo", "path": str(repo), "repo": "someone/demo-repo"}))
        code, _, said = self.run_deck("add-project", str(repo), "--name", "other")
        self.assertEqual((code, said.strip()), (1, f"{repo} is already the project repo"))
        # The labels are read from GitHub as the deck's own sign-in, which the Keychain does not keep: nothing is sent.
        unread = self.failing()["labels-repo"]
        self.assertEqual((unread["fix"], unread["detail"], unread["action"]),
                         (system.deck_line("signin"), "FinkyDeck is not signed in to GitHub", {"kind": "signin"}))
        # A project whose origin is not on GitHub is listed with its fix.
        subprocess.run(["git", "remote", "set-url", "origin", "https://gitlab.com/someone/demo-repo.git"], cwd=repo, check=True)
        problem = self.failing()["project-repo"]
        self.assertEqual(problem["detail"], "its origin remote is not on github.com")
        self.assertEqual(problem["fix"], f"git -C {repo} remote set-url origin https://github.com/OWNER/NAME.git")
        # With no origin at all, the fix adds one.
        subprocess.run(["git", "remote", "remove", "origin"], cwd=repo, check=True)
        problem = self.failing()["project-repo"]
        self.assertEqual(problem["fix"], f"git -C {repo} remote add origin https://github.com/OWNER/NAME.git")

    def test_init_writes_the_roles_of_the_agents_it_finds_installed_and_not_signed_out(self):
        bin_ = Path(self.env["PATH"])

        def agents(**codes):
            for name in ("claude", "codex", "copilot"):
                (bin_ / name).unlink(missing_ok=True)
            for name, code in codes.items():
                (bin_ / name).write_text(f"#!/bin/sh\nexit {code}\n", encoding="utf-8")
                (bin_ / name).chmod(0o755)
            (config.HOME / "config.toml").unlink(missing_ok=True)
            code, out, _ = self.run_deck("init")
            parsed = tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))
            return code, out, parsed.get("worker", {}).get("agent"), parsed.get("reviewer", {}).get("agent")

        home = config.HOME / "config.toml"
        self.assertEqual(agents(claude=0, codex=0), (0, f"Wrote {home}\nThe worker is claude and the reviewer codex, "
                                                         "from the agents found on PATH\n", "claude", "codex"))
        self.assertEqual(agents(claude=0, codex=0, copilot=0)[2:], ("claude", "codex"))
        self.assertEqual(agents(claude=0)[2:], ("claude", "claude"))
        # A signed-out agent is not chosen; Copilot's sign-in is not read here, so it counts once installed.
        self.assertEqual(agents(claude=1, copilot=0)[2:], ("copilot", "copilot"))
        # With no agent that can work, init writes no role and says nothing of them.
        self.assertEqual(agents(codex=0), (0, f"Wrote {home}\n", None, None))

    def test_add_project_or_config_set_before_init_writes_the_roles_of_the_agents_it_finds(self):
        bin_ = Path(self.env["PATH"])
        fake_command(bin_ / "copilot", "#!/bin/sh\nexit 0\n")

        def added(name):
            repo = git_checkout(Path(self.temp.name).resolve() / name)
            self.assertEqual(self.run_deck("add-project", str(repo), "--json")[0], 0)
            return tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))

        # The extension's Add workspace folder as project may run before any start: the config it writes has the
        # roles init would have written, so a Copilot-only deck does not run agents it lacks.
        parsed = added("repo")
        self.assertEqual((parsed["worker"], parsed["reviewer"]), ({"agent": "copilot"}, {"agent": "copilot"}))
        self.assertEqual(set(parsed["projects"]), {"repo"})
        # A config.toml already there keeps its roles: another project adds only its own block.
        (bin_ / "claude").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        (bin_ / "claude").chmod(0o755)
        parsed = added("other")
        self.assertEqual((parsed["worker"], parsed["reviewer"]), ({"agent": "copilot"}, {"agent": "copilot"}))
        self.assertEqual(set(parsed["projects"]), {"repo", "other"})
        # A refused first request writes no config.toml, so the next good one still reads the agents found then.
        (config.HOME / "config.toml").unlink()
        self.assertNotEqual(self.run_deck("add-project", self.temp.name, "--json")[0], 0)  # not a git checkout
        for change in ("not json", '{"scope": "deck", "key": "max_parallel", "value": "two"}'):
            self.assertNotEqual(self.run_deck("config", "set", "--json", change)[0], 0)
        self.assertFalse((config.HOME / "config.toml").exists())
        # The Settings tab's first change may write the first config.toml too.
        self.assertEqual(self.run_deck("config", "set", "--json", '{"scope": "deck", "key": "max_parallel", "value": 2}')[0], 0)
        parsed = tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual((parsed["worker"], parsed["reviewer"], parsed["max_parallel"]),
                         ({"agent": "claude"}, {"agent": "copilot"}, 2))


if __name__ == "__main__":
    unittest.main()
