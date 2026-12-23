"""The Copilot CLI as a turn-based worker: a fake `copilot` on PATH prints the events `copilot -p --output-format
json` prints, and the deck runs it through the turn-based base, then through a whole dev task."""

import contextlib
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from unittest.mock import Mock, patch

from support import WINDOWS, DeckTest, ProjectTest, fake_command
from windows_gaps import skip_gaps

from deck import config, copilot, system, tasks, tools, turns, web, workers

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

OWN = "3c688d3c-5087-4907-abb4-5954d325c53e"
# The fake copilot: names its arguments, the DECK_PASS_ variables it was given, the home it keeps its sessions in and the
# folders it looks for added skills in (COPILOT_SKILLS_DIRS, a comma-separated list), starts a session (or resumes the one --session-id names), calls a
# tool, waits for its gate file, then ends as the gate's text says: "" done, "limit" at a rate limit, "fail"
# on a model that is not there. With a file "refused" beside the gate it knows no option of the name in it, and
# --version prints what the file "version" there holds. With a file "usage" there it says
# the model call that file holds before it waits for the gate. Its AI credits so far are counted across the session's turns, as Copilot's are.
FAKE = textwrap.dedent("""\
    import json, os, pathlib, sys, time
    gate = pathlib.Path(GATE)
    args = sys.argv[1:]
    if args == ["--version"]:
        print(f"GitHub Copilot CLI {gate.with_name('version').read_text(encoding='utf-8')}.")
        sys.exit()
    if (refused := gate.with_name("refused")).exists():
        sys.exit(f"error: unknown option '{refused.read_text(encoding='utf-8')}'")
    resumed = next((arg.partition("=")[2] for arg in args if arg.startswith("--session-id=")), "")
    prompt = next(arg.partition("=")[2] for arg in args if arg.startswith("--prompt="))
    own = resumed or OWN
    def say(kind, **event):
        print(json.dumps({"type": kind, **event}), flush=True)
    say("fake.args", args=args, env=sorted(key for key in os.environ if key.startswith("DECK_PASS_")),
        home=os.environ.get("COPILOT_HOME") or os.path.join(os.environ["HOME"], ".copilot"),
        skills=[part for part in os.environ.get("COPILOT_SKILLS_DIRS", "").split(",") if part])
    say("session.resume" if resumed else "session.start", data={} if resumed else {"sessionId": own})
    say("assistant.message", data={"content": "", "toolRequests": [{"name": "view"}]})
    if (usage := gate.with_name("usage")).exists():
        say("assistant.usage", data=json.loads(usage.read_text(encoding="utf-8")))
    deadline = time.monotonic() + 60
    while not gate.exists() and time.monotonic() < deadline:
        time.sleep(0.02)
    said = gate.read_text(encoding="utf-8")
    if said == "limit":
        say("session.error", data={"errorType": "rate_limit", "message": "You've hit your session rate limit."})
    elif said == "fail":
        say("session.error", data={"errorType": "query", "message": 'Execution failed: Model "gpt-0" is not available.'})
    else:
        say("assistant.message", data={"content": f"{prompt}: done", "phase": "final_answer"})
        say("session.usage_checkpoint", data={"totalNanoAiu": 370572000 if resumed else 185742000, "totalPremiumRequests": 1})
    code = 1 if said in ("limit", "fail") else 0
    say("result", sessionId=own, exitCode=code, usage={"premiumRequests": 1})
    sys.exit(code)
    """)

READ_VERSION = tools.version  # the deck's own, which FakeTools stands in for


def as_kept(mode):
    """The mode os.stat gives a file that chmod gave `mode`: on Windows only whether it is read-only."""
    return (0o666 if mode & 0o200 else 0o444) if WINDOWS else mode


class FakeCopilot:
    """A test's fake `copilot`, first on PATH, and the gate its turns wait for."""

    def __init__(self, test, home):
        bin_dir, self.gate = home / "bin", home / "gate"
        bin_dir.mkdir(parents=True, exist_ok=True)
        program = bin_dir / "copilot"
        fake_command(program, f"#!{sys.executable} -I\nGATE, OWN = {str(self.gate)!r}, {OWN!r}\n{FAKE}")
        environment = patch.dict(os.environ, {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}"})
        environment.start()
        test.addCleanup(environment.stop)

    @staticmethod
    def args(task_id, session_id, number, key="args"):
        """The arguments the fake copilot was given for a turn, once it has said them; key="env" for the
        DECK_PASS_ variables it was started with, key="home" for the home it keeps its sessions in, key="skills" for
        the folders it looks for added skills in."""
        path = turns.session_folder(session_id)
        assert path.parent.parent.name == str(task_id)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if said := [event[key] for event in turns.events(path / f"{number}.jsonl") if event["type"] == "fake.args"]:
                return said[0]
            time.sleep(0.02)
        raise AssertionError(f"turn {number} of {session_id} named no arguments")


def settle(worker, session_id, word):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if (now := worker.reading(session_id))[0] == word:
            return now
        time.sleep(0.05)
    raise AssertionError(f"the turn never read {word}: {worker.reading(session_id)}")


class CopilotTurnTest(DeckTest):
    def setUp(self):
        super().setUp()
        self.work = Path(self.temp.name) / "work"
        self.work.mkdir()
        self.fake = FakeCopilot(self, Path(self.temp.name))
        self.worker = workers.named("copilot")
        self.addCleanup(lambda: [self.worker.stop(path.name) for path in turns.config.HOME.glob("tasks/*/turns/*")])

    def test_the_deck_s_copilot_worker_is_copilot(self):
        self.assertIsInstance(self.worker, copilot.Copilot)
        self.assertEqual((self.worker.name, self.worker.capabilities.detached), ("copilot", True))
        self.assertIs(workers.of({"projects": {"a": {"worker": {"agent": "copilot"}}}}, "a"), self.worker)

    def test_a_first_turn_runs_copilot_p_on_the_role_s_model_effort_and_what_is_left_of_the_cap(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "-Add a file", "auto", "gpt-6-luna", "high",
                                       budget=47.6)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.assertEqual(self.fake.args(7, session_id, 1),
                         ["--prompt=-Add a file", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                          "--assisted-approval", "--model=gpt-6-luna", "--reasoning-effort=high",
                          "--max-ai-credits=47"])
        self.assertEqual(self.worker.conversation(session_id), ("-Add a file: done", {}))
        self.assertAlmostEqual(self.worker.spent(session_id), 0.185742)

    def test_an_answer_resumes_copilot_s_own_session_as_the_first_turn_ran_and_its_credits_count_once(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "acceptEdits", budget=100)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.fake.gate.unlink()
        self.worker.answer(self.work, session_id, session_id, "Use blue")
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.assertEqual(self.fake.args(7, session_id, 2),
                         ["--prompt=Use blue", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                          "--allow-tool=write", "--max-ai-credits=100", f"--session-id={OWN}"])
        self.assertEqual(self.worker.conversation(session_id), ("Use blue: done", {}))
        # Copilot counts a session's credits across its turns: the second turn's total holds the first's.
        self.assertAlmostEqual(self.worker.spent(session_id), 0.370572)
        self.assertEqual([item["text"] for item in self.worker.heard(session_id)[0]], ["Use blue"])

    def test_every_turn_finds_the_skills_the_deck_delivered_ahead_of_the_owners_own_added_folders(self):
        delivered = Path(self.temp.name) / "deck-skills"
        with patch.dict(os.environ, {"COPILOT_SKILLS_DIRS": "~/mine"}):
            session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "auto",
                                           pass_env=["COPILOT_SKILLS_DIRS"], skills=[delivered])
            self.fake.gate.write_text("", encoding="utf-8")
            settle(self.worker, session_id, "done")
            self.fake.gate.unlink()
            self.worker.answer(self.work, session_id, session_id, "Use blue", pass_env=["COPILOT_SKILLS_DIRS"])
            self.fake.gate.write_text("", encoding="utf-8")
            settle(self.worker, session_id, "done")
        # Of two added skills with one name, Copilot runs the one in the folder it finds first.
        self.assertEqual([self.fake.args(7, session_id, number, "skills") for number in (1, 2)],
                         [[str(delivered / ".claude" / "skills"), "~/mine"]] * 2)
        self.fake.gate.unlink()
        session_id = self.worker.start(self.work, "deck-8-1700000000", "Add a file", "auto")
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        self.assertEqual(self.fake.args(8, session_id, 1, "skills"), [])

    def test_a_turn_fails_with_copilot_s_error_or_stops_at_a_rate_limit(self):
        for task, said, reading in (("7", "fail", ("failed", 'Execution failed: Model "gpt-0" is not available.')),
                                    ("8", "limit", ("limited", "You've hit your session rate limit."))):
            with self.subTest(said=said):
                self.fake.gate.write_text(said, encoding="utf-8")
                self.assertEqual(settle(self.worker, self.worker.start(self.work, f"deck-{task}-1700000000", "Go", "auto"),
                                        reading[0]), reading)

    def test_attach_resumes_copilot_s_own_session_once_its_turn_is_over(self):
        session_id = self.worker.start(self.work, "deck-7-1700000000", "Add a file", "auto")
        settle(self.worker, session_id, "running")
        with self.assertRaisesRegex(tools.Hold, "still running"):
            self.worker.attach(session_id)
        self.fake.gate.write_text("", encoding="utf-8")
        settle(self.worker, session_id, "done")
        # The session as the deck ran it: without Copilot's built-in MCP servers.
        self.assertEqual(self.worker.attach(session_id), ["copilot", "--disable-builtin-mcps", "--resume", OWN])


class CopilotSignInTest(DeckTest):
    """Copilot has no status command: the deck looks for a sign-in where Copilot looks for one, in its order."""

    TOKEN = "gho_" + "Q" * 36

    def setUp(self):
        super().setUp()
        root = Path(self.temp.name)
        self.home, self.bin = root / "user", root / "bin"
        self.bin.mkdir()
        self.gh(1)
        environment = patch.dict(os.environ, {"PATH": f"{self.bin}{os.pathsep}/usr/bin{os.pathsep}/bin",
                                              "HOME": str(self.home)}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        cached = patch.dict(tools._signed_in, clear=True)
        cached.start()
        self.addCleanup(cached.stop)
        # The login Keychain, faked: what each lookup finds by (service, account), and every lookup made.
        self.keychain, self.looked_up = {}, []

        def keychain_has(service, account, timeout):
            self.looked_up.append((service, account))
            return self.keychain.get((service, account), False)
        keychain = patch("deck.system.keychain_has", side_effect=keychain_has)
        keychain.start()
        self.addCleanup(keychain.stop)

    def gh(self, code):
        """A fake gh whose `auth token` prints a token and exits with `code`, noting each run."""
        program = self.bin / "gh"
        # The log's path in forward slashes, which sh on Windows takes too: it reads a backslash as an escape.
        fake_command(program, f"#!/bin/sh\necho \"$*\" >> {(self.bin / 'gh.log').as_posix()}\necho {self.TOKEN}\nexit {code}\n")

    def ran_gh(self):
        log = self.bin / "gh.log"
        return log.read_text(encoding="utf-8").splitlines() if log.exists() else []

    def account(self, home, users, kept=True, **record):
        """A config.json in `home` that lists `users`, each with its credential in the Keychain when `kept`."""
        home.mkdir(parents=True, exist_ok=True)
        record = {"firstLaunchAt": "2026-12-01T00:00:00.000Z", "loggedInUsers": users} | record
        (home / "config.json").write_text(f"// Copilot's own comment\n// another\n{json.dumps(record)}\n", encoding="utf-8")
        self.keychain.update({("copilot-cli", f"{user['host']}:{user['login']}"): kept for user in users})

    def test_copilot_is_signed_out_with_no_token_no_stored_account_and_gh_signed_out(self):
        self.assertFalse(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), ["auth token"])
        self.assertEqual(tools.sign_in_fix("copilot"), "`copilot` is not signed in. Sign in with `copilot login`, then Retry.")
        (self.bin / "gh").unlink()
        self.assertFalse(tools.signed_in("copilot"))  # with no gh, nothing else can sign Copilot in

    def test_an_account_copilot_login_stored_signs_it_in_without_asking_gh(self):
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}])
        self.assertTrue(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), [])
        self.assertEqual(self.looked_up, [("copilot-cli", "https://github.com:someone")])
        tools._signed_in.clear()
        self.account(self.home / ".copilot", [])  # signed out of every account it had
        self.assertFalse(tools.signed_in("copilot"))

    def test_a_stored_account_whose_credential_is_gone_is_not_a_sign_in_and_gh_s_still_counts(self):
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}], kept=False)
        self.assertFalse(copilot.signed_in(tools.agent_env("copilot")))
        self.assertEqual(self.ran_gh(), ["auth token"])
        self.gh(0)
        self.assertTrue(copilot.signed_in(tools.agent_env("copilot")))

    def test_the_credential_looked_for_is_the_account_copilot_last_signed_in_with(self):
        users = [{"host": "https://github.com", "login": "first"}, {"host": "https://github.com", "login": "second"}]
        self.account(self.home / ".copilot", users, lastLoggedInUser={"host": "https://github.com", "login": "second"})
        self.keychain[("copilot-cli", "https://github.com:second")] = False
        self.assertFalse(copilot.signed_in(tools.agent_env("copilot")))
        self.assertEqual(self.looked_up, [("copilot-cli", "https://github.com:second")])

    def test_a_credential_the_deck_cannot_look_up_is_not_called_signed_out(self):
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}], kept=None)
        self.assertIsNone(copilot.signed_in(tools.agent_env("copilot")))
        self.gh(0)
        self.assertTrue(copilot.signed_in(tools.agent_env("copilot")))

    def test_a_credential_copilot_keeps_as_plain_text_is_not_called_signed_out(self):
        # Copilot then keeps the token in config.json instead of the Keychain, under a name it does not document.
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}], kept=False)
        (self.home / ".copilot" / "settings.json").write_text('{"storeTokenPlaintext": true}', encoding="utf-8")
        self.assertIsNone(copilot.signed_in(tools.agent_env("copilot")))

    def test_copilot_s_home_is_the_one_its_sessions_are_given(self):
        self.account(Path(self.temp.name) / "elsewhere", [{"host": "https://github.com", "login": "someone"}])
        with patch.dict(os.environ, {"COPILOT_HOME": str(Path(self.temp.name) / "elsewhere")}):
            self.assertFalse(tools.signed_in("copilot"))  # not passed on: Copilot would not read it
            self.assertTrue(tools.signed_in("copilot", ("COPILOT_HOME",)))

    def test_gh_s_sign_in_counts_by_its_exit_code_alone(self):
        self.gh(0)
        with patch("deck.tools.spawn", side_effect=AssertionError("gh's token is never read")):
            self.assertTrue(tools.signed_in("copilot"))
        self.assertEqual(self.ran_gh(), ["auth token"])

    def test_a_token_in_copilot_s_environment_signs_it_in_and_github_s_own_variables_are_never_given(self):
        with patch.dict(os.environ, {"COPILOT_GITHUB_TOKEN": self.TOKEN, "GH_TOKEN": self.TOKEN}):
            self.assertFalse(tools.signed_in("copilot"))  # not passed on unless pass_env names it
            self.assertFalse(tools.signed_in("copilot", ("GH_TOKEN",)))  # gh's and GitHub's never are
            self.assertTrue(tools.signed_in("copilot", ("COPILOT_GITHUB_TOKEN",)))

    def test_a_record_the_deck_cannot_read_counts_as_signed_in(self):
        (self.home / ".copilot").mkdir(parents=True)
        (self.home / ".copilot" / "config.json").write_text("{not json", encoding="utf-8")
        self.assertTrue(tools.signed_in("copilot"))

    def test_a_record_the_deck_cannot_read_still_leaves_gh_s_sign_in_to_tell(self):
        for broken in ("{not json", '{"loggedInUsers": true}'):
            with self.subTest(broken=broken):
                (self.home / ".copilot").mkdir(parents=True, exist_ok=True)
                (self.home / ".copilot" / "config.json").write_text(broken, encoding="utf-8")
                self.gh(1)
                self.assertIsNone(copilot.signed_in(tools.agent_env("copilot")))
                self.gh(0)
                self.assertTrue(copilot.signed_in(tools.agent_env("copilot")))

    def test_settings_are_read_past_the_comments_copilot_takes_anywhere_in_them(self):
        self.account(self.home / ".copilot", [{"host": "https://github.com", "login": "someone"}], kept=False)
        (self.home / ".copilot" / "settings.json").write_text(
            '{\n  "logLevel": "all", // and the URL below keeps its slashes\n  /* a block\n  comment */'
            '"allowedUrls": ["https://github.com//x"]\n}\n', encoding="utf-8")
        self.assertEqual(copilot.record(self.home / ".copilot" / "settings.json"),
                         {"logLevel": "all", "allowedUrls": ["https://github.com//x"]})
        self.assertFalse(copilot.signed_in(tools.agent_env("copilot")))

    def test_a_look_gives_up_within_its_time_however_many_lookups_stall(self):
        users = [{"host": "https://github.com", "login": login} for login in ("first", "second", "third")]
        self.account(self.home / ".copilot", users)  # no account it last signed in with: each is asked for
        clock, given = [0.0], []

        def stalls(service, account, timeout):  # each lookup takes all the time it is given, and tells nothing
            given.append(timeout)
            clock[0] += timeout
        with patch("deck.copilot.time", Mock(monotonic=lambda: clock[0])), \
                patch("deck.system.keychain_has", side_effect=stalls):
            self.assertIsNone(copilot.signed_in(tools.agent_env("copilot")))
        self.assertEqual((sum(given), self.ran_gh()), (copilot.SECONDS, []))  # nothing left for gh: not run


@patch.object(system, "WINDOWS", False)  # the macOS path, through `security`
class KeychainLookupTest(DeckTest):
    def test_a_keychain_lookup_asks_only_whether_the_item_is_there_and_reads_none_of_it(self):
        for code, found in ((0, True), (44, False), (51, None)):
            with self.subTest(code=code), patch("deck.system.subprocess.run", return_value=Mock(returncode=code)) as run:
                self.assertIs(system.keychain_has("copilot-cli", "https://github.com:someone"), found)
            args, options = run.call_args
            self.assertEqual(args[0], ["security", "find-generic-password", "-s", "copilot-cli", "-a", "https://github.com:someone"])
            # Neither -w nor -g, which print the secret, and nothing it says is kept.
            self.assertEqual({options[name] for name in ("stdin", "stdout", "stderr")}, {subprocess.DEVNULL})
            self.assertIn("timeout", options)
        for error in (OSError("no security"), subprocess.TimeoutExpired("security", 10)):
            with self.subTest(error=error), patch("deck.system.subprocess.run", side_effect=error):
                self.assertIsNone(system.keychain_has("copilot-cli", "https://github.com:someone"))


class CopilotCommandTest(DeckTest):
    def test_each_permission_mode_lets_a_turn_do_what_the_mode_allows_and_no_more(self):
        worker = copilot.Copilot()
        flags = {mode: worker.command("Go", mode, "", "", (), "")[5:]
                 for mode in ("auto", "acceptEdits", "default", "plan", "dontAsk", "bypassPermissions")}
        # auto asks the judge alone: with --allow-all-tools too, a policy that turns the judge off would leave
        # every tool allowed.
        self.assertEqual(flags, {"auto": ["--assisted-approval"], "acceptEdits": ["--allow-tool=write"],
                                 "default": [], "plan": [], "dontAsk": [], "bypassPermissions": ["--allow-all"]})

    def test_a_budget_under_copilot_s_least_holds_naming_what_to_raise_and_none_passes_no_limit(self):
        worker = copilot.Copilot()
        self.assertEqual(worker.command("Go", "plan", "", "", (), "", 30.5)[-1], "--max-ai-credits=30")
        for budget, short in ((10, 20), (0, 30), (29.5, 0.5)):
            with self.subTest(budget=budget), self.assertRaisesRegex(
                    tools.Hold, rf"Only {budget:g} AI credits are left .* at least 30 .* raise agents\.copilot\.cap by {short:g}"):
                worker.command("Go", "plan", "", "", (), "", budget)
        self.assertNotIn("--max-ai-credits", " ".join(worker.command("Go", "plan", "", "", (), "", None)))

    def test_extra_folders_are_refused_since_copilot_cannot_keep_them_read_only(self):
        with self.assertRaisesRegex(tools.Hold, "add_dirs"):
            copilot.Copilot().command("Go", "auto", "", "", ("/srv/docs",), "/srv/deck/settings.json")

    def test_a_skills_folder_whose_path_has_a_comma_holds_since_copilot_splits_its_list_there(self):
        with self.assertRaisesRegex(tools.Hold, "comma"):
            workers.named("copilot").environment((), [Path("/deck,home/tasks/7/deck-skills")])

    def test_a_copy_for_copilot_takes_its_new_name_in_its_folder_and_its_frontmatter_alone(self):
        found = {}
        for head in ("---\nname: build-it\ndescription: A test skill.\n---\n", "---\ndescription: No name.\n---\n", ""):
            source = Path(self.temp.name) / "skills" / "build-it"
            source.mkdir(parents=True, exist_ok=True)
            (source / "SKILL.md").write_text(f"{head}Say name: build-it as you start.\n", encoding="utf-8")
            added, = tasks.deliver({"id": "7"}, source, "deck-skills-build-it")
            copy = Path(added) / ".claude" / "skills" / "deck-skills-build-it" / "SKILL.md"
            found[head] = copy.read_text(encoding="utf-8")
        # A skill named nowhere takes its folder's name.
        self.assertEqual(list(found.values()), [
            "---\nname: deck-skills-build-it\ndescription: A test skill.\n---\nSay name: build-it as you start.\n",
            "---\ndescription: No name.\n---\nSay name: build-it as you start.\n", "Say name: build-it as you start.\n"])

    def copied(self, head, mode=0o644):
        """The SKILL.md that tasks.deliver copies for Copilot as deck-skills-build-it, of a skill build-it whose
        frontmatter is `head`, and the copy's mode."""
        source = Path(self.temp.name) / "skills" / "build-it"
        source.mkdir(parents=True, exist_ok=True)
        (source / "SKILL.md").unlink(missing_ok=True)
        (source / "SKILL.md").write_text(f"{head}Say name: build-it as you start.\n", encoding="utf-8")
        (source / "SKILL.md").chmod(mode)
        added, = tasks.deliver({"id": "7"}, source, "deck-skills-build-it")
        copy = Path(added) / ".claude" / "skills" / "deck-skills-build-it" / "SKILL.md"
        return copy.read_text(encoding="utf-8"), copy.stat().st_mode & 0o777

    def test_a_copy_for_copilot_takes_its_new_name_however_its_yaml_frontmatter_writes_the_old_one(self):
        body = "Say name: build-it as you start.\n"
        for head, renamed in (
                ('---\n"name": build-it\ndescription: A quoted key.\n---\n', "---\nname: deck-skills-build-it\ndescription: A quoted key.\n---\n"),
                ("---\ndescription: A block value.\nname: >-\n  build-it\n\nlicense: MIT\n---\n",
                 "---\ndescription: A block value.\nname: deck-skills-build-it\nlicense: MIT\n---\n"),
                ("---\n'name':\n  build-it\nname: build-it\nmetadata:\n  name: kept\n---\n",
                 "---\nname: deck-skills-build-it\nmetadata:\n  name: kept\n---\n")):
            self.assertEqual(self.copied(head), (renamed + body, as_kept(0o644)), head)

    def test_a_read_only_skill_is_copied_for_copilot_under_its_new_name_and_stays_read_only(self):
        self.assertEqual(self.copied("---\nname: build-it\n---\n", 0o444),
                         ("---\nname: deck-skills-build-it\n---\nSay name: build-it as you start.\n", as_kept(0o444)))

    def test_every_name_a_skill_s_frontmatter_may_give_it_is_taken_from_the_copy(self):
        place = Path(self.temp.name) / "found"
        for folder, head in (("one", "name: first\nname: second\n"), ("two", 'name: "deck\\x2dskills"\n'),
                             ("three", "name: 'it''s'\n")):
            (place / folder).mkdir(parents=True)
            (place / folder / "SKILL.md").write_text(f"---\n{head}---\nWork.\n", encoding="utf-8")
        # YAML reads a repeated key as its last value, and a quoted value with its escapes undone.
        self.assertLessEqual({"one", "first", "second", "two", "deck-skills", "three", "it's"}, tasks.skill_names(place))

    def test_the_events_copilot_prints_are_read_for_its_session_its_words_and_its_credits(self):
        events = [{"type": "session.start", "data": {"sessionId": OWN}},
                  {"type": "assistant.message", "data": {"content": "Reading."}},
                  {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 53866000}},
                  {"type": "assistant.message", "data": {"content": "", "toolRequests": []}},
                  {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": "a lot"}},
                  {"type": "result", "sessionId": OWN, "exitCode": 0}]
        worker = copilot.Copilot()
        self.assertEqual((worker.own_session(events), worker.said(events), worker.used(events), worker.ended(events, 0)),
                         (OWN, "Reading.", 0.053866, ("done", "")))
        resumed = [{"type": "session.resume", "data": {}}, {"type": "result", "sessionId": OWN, "exitCode": 1}]
        self.assertEqual((worker.own_session(resumed), worker.used(resumed), worker.ended(resumed, 1)),
                         (OWN, 0, ("failed", "Copilot ended with exit status 1")))
        self.assertEqual(worker.own_session([]), "")


class CopilotLogTest(DeckTest):
    """The session's log, read from the files of its turns: what Copilot said and ran, a turn at a time."""

    SESSION = "deck-7-1700000000"
    BEGAN = 1700000000

    def setUp(self):
        super().setUp()
        self.worker = copilot.Copilot()

    def turn(self, number, *events, code=0, err="", cut="", **record):
        """A turn's files as the deck and Copilot leave them; code=None for one that has not ended."""
        path = turns.session_folder(self.SESSION)
        path.mkdir(parents=True, exist_ok=True)
        files = {".json": json.dumps({"began": self.BEGAN + number, "agent": "copilot", **record}),
                 ".jsonl": "".join(json.dumps(event) + "\n" for event in events) + cut, ".log": err}
        if code is not None:
            files[".exit"] = str(code)
        for suffix, text in files.items():
            (path / f"{number}{suffix}").write_text(text, encoding="utf-8")

    def heading(self, number, ended):
        began = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.BEGAN + number))
        return f"── Turn {number}, began {began}, {ended} ──"

    @staticmethod
    def said(content, **data):
        return {"type": "assistant.message", "data": {"content": content, "toolRequests": [], **data}}

    @staticmethod
    def ran(tool, arguments):
        return {"type": "tool.execution_start", "data": {"toolCallId": "call_1", "toolName": tool, "arguments": arguments}}

    def test_a_clean_turn_s_messages_and_tool_calls_are_read_in_order_past_events_the_deck_does_not_know(self):
        patch_text = "*** Begin Patch\n*** Update File: a.py\n@@\n-1\n+2\n*** Add File: b.py\n+3\n"
        patch_text += "*** Update File: old name.py\n*** Move to: lib/new.py\n@@\n-4\n+5\n*** Delete File: c.py\n*** End Patch\n"
        self.turn(1, {"type": "session.start", "data": {"sessionId": OWN}}, self.said("I'll look first.\nThen edit."),
                  self.said("", toolRequests=[{"name": "view"}]), self.ran("view", {"path": "src/a.py", "view_range": [1, 8]}),
                  {"type": "tool.execution_complete", "data": {"success": True, "result": {"content": "the file's text"}}},
                  {"type": "assistant.message_delta", "data": {"deltaContent": "Do"}}, {"type": "assistant.message", "data": "odd"},
                  self.ran("rg", {"pattern": "def a", "paths": "src"}), self.ran("apply_patch", patch_text),
                  self.ran("bash", {"command": "python3 -m unittest \\\n  tests.a", "description": "Run the tests"}),
                  self.ran("list_bash", {}), self.ran("other", {"payload": "unread"}), self.said("Done."),
                  {"type": "result", "sessionId": OWN, "exitCode": 0})
        self.assertEqual(self.worker.logs(self.SESSION), "\n".join([
            self.heading(1, "done"), "● I'll look first.", "Then edit.", "● view(src/a.py)", "● rg(def a)",
            "● apply_patch(a.py, b.py, old name.py → lib/new.py, c.py)", "● bash(python3 -m unittest \\↵  tests.a)", "● list_bash", "● other", "● Done."]))

    def test_every_turn_comes_oldest_first_under_its_heading_with_the_owner_s_words_and_its_errors(self):
        self.turn(1, self.said("Which colour?"))
        self.turn(3, self.said("Blue it is."), {"type": "session.error", "data": {"message": "No such model."}},  # 2 could not start
                  code=1, err="a warning\n", told="Use blue")
        self.turn(4, {"type": "session.error", "data": {"message": "You've hit your rate limit."}}, code=1)
        self.turn(5, self.said("On it."), code=None)
        (turns.session_folder(self.SESSION) / "5.stopped").touch()
        headings = [self.heading(number, ended).replace(f"Turn {number}", f"Turn {shown}") for shown, number, ended in
                    ((1, 1, "done"), (2, 3, "failed"), (3, 4, "limited"), (4, 5, "stopped"))]
        self.assertEqual(self.worker.logs(self.SESSION), "\n\n".join([
            f"{headings[0]}\n● Which colour?", f"{headings[1]}\nYou: Use blue\n● Blue it is.\na warning\nNo such model.",
            f"{headings[2]}\nThis turn wrote no output", f"{headings[3]}\n● On it."]))

    def test_a_running_turn_shows_its_whole_lines_so_far_and_says_when_there_are_none(self):
        with patch("deck.system.lock_held", return_value=True):
            self.turn(1, {"type": "session.start", "data": {"sessionId": OWN}}, code=None)
            self.assertEqual(self.worker.logs(self.SESSION),
                             f"{self.heading(1, 'running')}\nThis turn has written no output yet")
            self.turn(1, self.said("Reading."), code=None, cut=json.dumps(self.said("Half")))
            self.assertEqual(self.worker.logs(self.SESSION), f"{self.heading(1, 'running')}\n● Reading.")

    def test_a_command_keeps_its_spaces_and_shows_its_line_breaks_and_tabs(self):
        for command, line in (("printf 'a  b'", "printf 'a  b'"), ("cd /tmp\nrm -r x\n", "cd /tmp↵rm -r x↵"),
                              ("cd a\r\nls", "cd a⟨U+000D⟩↵ls"), ("printf 'a\tb\\n'", "printf 'a⇥b\\n'")):
            with self.subTest(command=command):
                self.assertEqual(copilot.telling({"command": command}), line)

    def test_paths_that_differ_only_in_their_separators_read_differently(self):
        shown = {"notes": "notes", "notes\n": "notes↵", "\nnotes": "↵notes", "notes\r": "notes⟨U+000D⟩",
                 "a\nb": "a↵b", "a\u2028b": "a⟨U+2028⟩b", "a\u2029b": "a⟨U+2029⟩b", "a\x85b": "a⟨U+0085⟩b",
                 "a\x0bb": "a⟨U+000B⟩b", "a\x0cb": "a⟨U+000C⟩b", "a\x1eb": "a⟨U+001E⟩b", "a\u00a0b": "a⟨U+00A0⟩b",
                 "a b": "a b", "a\tb": "a⇥b",
                 # The signs themselves, when a path holds them.
                 "a↵b": "a⟨U+21B5⟩b", "a⇥b": "a⟨U+21E5⟩b", "a⟨U+2028⟩b": "a⟨U+27E8⟩U+2028⟩b"}
        for path, line in shown.items():
            with self.subTest(path=path):
                self.assertEqual(copilot.telling({"path": path}), line)
        self.assertEqual(copilot.telling("*** Begin Patch\n*** Update File: a\u2028b\n*** End Patch\n"), "a⟨U+2028⟩b")

    def test_a_path_of_nothing_but_separators_is_shown_and_an_empty_one_is_passed_over(self):
        for path, line in (("\n", "● view(↵)"), ("\t", "● view(⇥)"), (" ", "● view( )"), ("", "● view")):
            with self.subTest(path=path):
                call = {"type": "tool.execution_start", "data": {"toolName": "view", "arguments": {"path": path}}}
                self.assertEqual(self.worker.shown([call]), [line])
        self.assertEqual(copilot.telling({"command": "", "path": "\n"}), "↵")

    def test_a_patch_with_windows_line_ends_names_its_files(self):
        patch_text = "*** Begin Patch\r\n*** Update File: a.py\r\n*** Move to: b.py\r\n@@\r\n*** Add File: c.py\r\n+1\r\n"
        self.assertEqual(copilot.telling(patch_text), "a.py → b.py, c.py")

    def test_a_long_command_is_cut_only_once_its_secrets_are_out(self):
        token = "ghp_" + "a1B2" * 9
        self.turn(1, self.ran("bash", {"command": "x" * (copilot.LINE_MOST - 12) + " " + token + " y" * 200}))
        line = self.worker.logs(self.SESSION).split("\n")[1]
        self.assertNotIn("ghp_", line)  # its first few characters alone would no longer read as a token
        self.assertTrue(line.endswith("…)"))
        self.assertEqual(len(line), len("● bash()") + copilot.LINE_MOST)

    def test_claude_s_log_is_what_claude_prints(self):
        with patch("deck.system.program", return_value="/bin/claude"), patch("deck.tools.logs", return_value="● Read a.py\n\n"):
            self.assertEqual(workers.named("claude").logs("id0"), "● Read a.py\n\n")


class CopilotTaskTest(ProjectTest):
    """A dev task whose project's worker is Copilot, run by the deck's own loop to a reviewed pull request."""

    def setUp(self):
        super().setUp()
        self.copilot = FakeCopilot(self, Path(self.temp.name))
        project = self.cfg["projects"]["demo"]
        project |= {"worker": {"agent": "copilot", "model": "gpt-6-luna", "effort": "high"},
                    "models": project["models"] | {"dev": "fable"}, "efforts": project["efforts"] | {"dev": "max"},
                    "agents": project["agents"] | {"copilot": {"command": "copilot", "cap": 100}}}
        self.addCleanup(lambda: [workers.named("copilot").stop(path.name) for path in turns.config.HOME.glob("tasks/*/turns/*")])

    def pass_until(self, number, check):
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            tasks.tick(self.cfg, workers.sessions(self.cfg), None)
            if check(task := tasks.get(number)):
                return task
            time.sleep(0.05)
        self.fail(f"the task never got there: {tasks.get(number)}")

    def test_a_dev_task_runs_on_copilot_to_a_reviewed_pull_request_with_its_credits_capped(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.assertEqual((task["worker"], task["model"], task["effort"]), ("copilot", "gpt-6-luna", "high"))
        args = FakeCopilot.args(number, task["session_id"], 1)
        # The role's model and effort: a stage's own under models and efforts name Claude's.
        self.assertEqual([arg for arg in args if arg.startswith(("--model", "--reasoning", "--max-ai"))],
                         ["--model=gpt-6-luna", "--reasoning-effort=high", "--max-ai-credits=100"])
        self.assertIsNone(web.task_view(task)["attach"])
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"))
        self.assertEqual((task["state"], len(self.fake.reviews), self.fake.launched), ("ready", 1, []))
        self.assertEqual(json.loads(tasks.review_file(task).read_text(encoding="utf-8"))["verdict"], "APPROVED")

    def test_a_worker_rejected_before_it_is_listed_keeps_what_its_turn_shows_it_ran_on(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        # The turn says this itself: a line added to its output from here is written over by what comes next, such as
        # the words cmd.exe ends a stopped .cmd launcher with.
        self.copilot.gate.with_name("usage").write_text(json.dumps({"model": "gpt-6-luna", "reasoningEffort": "low"}), encoding="utf-8")
        start = system.start_detached

        def on_one_line(args, *rest, **options):  # on Windows the fake copilot is a .cmd launcher, which takes no line break
            return start([args[0], "--prompt=Add a file", *args[2:]], *rest, **options)
        with patch("deck.system.start_detached", on_one_line):
            tasks.tick(self.cfg, [], None)
        task = tasks.get(number)
        self.assertEqual((task["state"], task.get("session_uuid")), ("working", None), task.get("reason"))
        output = turns.session_folder(task["session_id"]) / "1.jsonl"
        deadline = time.monotonic() + 10
        while not any(event["type"] == "assistant.usage" for event in turns.events(output)):
            self.assertLess(time.monotonic(), deadline, "the turn never said what it ran on")
            time.sleep(0.02)
        tasks.reject(self.cfg, task)
        self.assertEqual(tasks.get(number)["attempts"][-1]["observed"]["main"], [{"model": "gpt-6-luna", "effort": "low"}])

    def third_prompt(self, number, refuse):
        """What Copilot is to be given on the third start of a task whose starts all end in `refuse`, each retried. It is
        read before anything starts: on Windows the fake copilot is a .cmd launcher, which cannot be given a prompt."""
        given = []

        def start(args, *_, **__):
            given.append(args[1])
            refuse(args)
        with patch("deck.system.start_detached", start):
            for _ in range(2):
                tasks.retry(self.cfg, self.pass_until(number, lambda task: task["state"] == "held"))
            self.pass_until(number, lambda task: task["state"] == "held")
        self.assertEqual([prompt.partition("=")[0] for prompt in given], ["--prompt"] * 3)
        return given[2]

    def test_a_task_retried_after_turns_that_could_not_start_is_given_its_prompt_once(self):
        def older(args, *_, **__):  # the words an older deck held such a task with
            raise ValueError(f"cmd.exe cannot pass on an argument with a line break: {args[1]!r}")

        def now(args, *_, **__):
            return system.cmd_argument(args[1])
        for refuse in (now, older):
            with self.subTest(refuse=refuse.__name__):
                number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create one-of-a-kind.txt")["id"]
                prompt = self.third_prompt(number, refuse)
                self.assertEqual((prompt.count("one-of-a-kind.txt"), prompt.count("An earlier attempt")), (1, 1), prompt)
                self.assertIn("The worktree keeps what it did; continue from there.", prompt)

    def test_a_task_an_older_deck_held_or_queued_again_with_its_prompt_in_the_reason_is_read_without_it(self):
        told = "The turn could not start: cmd.exe cannot pass on an argument with a line break"
        ends = " The worktree keeps what it did; continue from there."
        reason = f"{told}: {('--prompt=The plan. ' + chr(10) + told + ': ' + repr('--prompt=The' + chr(10) + 'plan') + ends)!r}"
        task = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        tasks.save(task | {"reason": reason, "note": f"\nAn earlier attempt at this task stopped: {reason}{ends}",
                           "last": f"I saw {reason}", "history": [{"at": 1, "text": f"Fix checks did not start: {reason}"}]})
        task = tasks.get(task["id"])
        self.assertEqual((task["reason"], task["note"], task["history"][0]["text"]),
                         (told, f"\nAn earlier attempt at this task stopped: {told}{ends}", f"Fix checks did not start: {told}"))
        self.assertEqual(task["last"], f"I saw {reason}")  # a session's own words are its own

    def test_a_dev_stage_on_copilot_runs_the_skill_from_the_skills_path_as_a_copy_outside_the_worktree(self):
        skills = Path(self.temp.name).resolve() / "dev-skills"
        source = self.skill(skills, "build-it", "Write the tests first.\n")
        # Copilot runs the worktree's skill over an added one of its name, and has no other name for the added one.
        self.skill(self.repo / ".claude" / "skills", "build-it", "From the repository.\n")
        for args in (["add", "-A"], ["commit", "-qm", "A committed skill"], ["push", "-q", "origin", "main"]):
            tools.git(*args, cwd=self.repo)
        self.cfg["projects"]["demo"] |= {"workflows": {"dev": "build-it"}, "skills_path": str(skills)}
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        copies = tasks.folder(task) / "deck-skills" / ".claude" / "skills"
        self.assertEqual(FakeCopilot.args(number, task["session_id"], 1, "skills"), [str(copies)])
        # The copy is named, in its folder and its SKILL.md, as no skill of the project, Copilot or a plugin is.
        self.assertEqual([path.name for path in copies.iterdir()], ["deck-skills-build-it"])
        self.assertEqual((copies / "deck-skills-build-it" / "SKILL.md").read_text(encoding="utf-8"),
                         source.read_text(encoding="utf-8").replace("name: build-it", "name: deck-skills-build-it"))
        prompt = next(arg for arg in FakeCopilot.args(number, task["session_id"], 1) if arg.startswith("--prompt="))
        self.assertIn("Use the deck-skills-build-it skill", prompt)
        # Attach reopens the session in a terminal of its own, which finds the copy as its turns did.
        self.assertEqual(workers.named("copilot").attach_env(task["session_id"])[copilot.SKILLS_DIRS], str(copies))
        self.assertNotIn("Write the tests first and see them fail", prompt)  # not the deck's brief
        self.assertEqual(tasks.tree_git(self.cfg, task, "status", "--porcelain", "--ignored"), "")

    def started_with_skill(self, name, pass_env=()):
        """A dev task on Copilot whose stage skill `name` is in the skills_path, once it is working: its copies' folder
        and the brief its session was given. What the test put in the repository is committed and pushed first."""
        skills = Path(self.temp.name).resolve() / "dev-skills"
        self.skill(skills, name)
        for args in (["add", "-A"], ["commit", "-qm", "Skills of the project"], ["push", "-q", "origin", "main"]):
            tools.git(*args, cwd=self.repo)
        self.cfg["projects"]["demo"] |= {"workflows": {"dev": name}, "skills_path": str(skills), "pass_env": list(pass_env)}
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        prompt = next(arg for arg in FakeCopilot.args(number, task["session_id"], 1) if arg.startswith("--prompt="))
        return tasks.folder(task) / "deck-skills" / ".claude" / "skills", prompt

    def test_the_copy_for_copilot_takes_a_name_no_skill_copilot_finds_before_it_has(self):
        # Copilot runs a project skill, or one of its own, over an added one of the same name: by its folder's
        # name, or by the name its SKILL.md gives.
        self.skill(self.repo / ".github" / "skills", "deck-skills-build-it")
        own = Path(self.temp.name).resolve() / "copilot-home"
        mine = own / "skills" / "mine" / "SKILL.md"
        mine.parent.mkdir(parents=True)
        mine.write_text("---\nname: 'deck-skills-build-it-2'\ndescription: Mine.\n---\nMine.\n", encoding="utf-8")
        with patch.dict(os.environ, {"COPILOT_HOME": str(own)}):
            copies, prompt = self.started_with_skill("build-it", ["COPILOT_HOME"])
        self.assertEqual([path.name for path in copies.iterdir()], ["deck-skills-build-it-3"])
        self.assertIn("name: deck-skills-build-it-3\n", (copies / "deck-skills-build-it-3" / "SKILL.md").read_text(encoding="utf-8"))
        self.assertIn("Use the deck-skills-build-it-3 skill", prompt)

    def test_the_copy_of_a_skill_with_a_long_name_takes_one_copilot_accepts(self):
        name = "build-" + "x" * 58  # the longest name Copilot takes for a skill: 64 characters
        cut = f"deck-skills-build-{'x' * 46}"
        self.skill(self.repo / ".claude" / "skills", cut)
        copies, prompt = self.started_with_skill(name)
        told = f"deck-skills-build-{'x' * 44}-2"
        self.assertEqual(([path.name for path in copies.iterdir()], len(told)), ([told], 64))
        self.assertIn(f"Use the {told} skill", prompt)

    def test_a_deck_home_relative_to_the_deck_s_folder_gives_copilot_the_copy_s_absolute_folder(self):
        skills = Path(self.temp.name).resolve() / "dev-skills"
        self.skill(skills, "build-it")
        self.cfg["projects"]["demo"] |= {"workflows": {"dev": "build-it"}, "skills_path": str(skills)}
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(config.HOME.parent)
        with patch("deck.config.HOME", Path(config.HOME.name)):
            number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
            task = self.pass_until(number, lambda task: task["state"] == "working")
            folders = FakeCopilot.args(number, task["session_id"], 1, "skills")
            # Copilot runs in the worktree, so a folder relative to the deck's own would lead elsewhere.
            self.assertEqual(folders, [str(tasks.folder(task).absolute() / "deck-skills" / ".claude" / "skills")])

    def test_a_later_session_is_given_what_earlier_sessions_left_of_the_cap(self):
        task = {"id": "7", "project": "demo", "earlier": ["deck-7-1"], "session_uuid": "deck-7-2"}
        worker = workers.named("copilot")
        with patch.object(type(worker), "spent", lambda self, uuid: {"deck-7-1": 30.5, "deck-7-2": 9}[uuid]):
            self.assertEqual(tasks.budget(self.cfg, task, worker), 60.5)
            self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 0
            self.assertIsNone(tasks.budget(self.cfg, task, worker))

    def loop_until(self, number, check, missing=(), failing=False):
        """Passes of the deck's own loop until the task passes `check`, with the agents in `missing` off the deck's
        PATH. Without Claude its session list cannot be read, and neither can its usage, which then holds work.
        With `failing`, Claude is on PATH but its session list fails, as the sidebar is told."""
        class Done(Exception):
            pass

        def sleep(seconds):
            # The patch replaces time.sleep everywhere, and subprocess waits for a child that has closed its
            # pipes but not yet exited by sleeping: only the loop's own wait between passes ends a pass.
            if sys._getframe(1).f_code is not web.loop.__code__:
                return nap(seconds)
            raise Done

        def absent(*args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", "claude")

        def broken(*args, **kwargs):
            raise tools.Hold("`claude agents --json --all` failed: the supervisor closed the socket")
        reading = tools._admission | {"at": time.time(), "hold": "Claude usage report unavailable" if "claude" in missing else None}
        nap = time.sleep  # the loop's own sleep, patched below, is time.sleep itself
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch("deck.system.program", lambda name: None if name in missing else f"/bin/{name}"))
            stack.enter_context(patch("deck.tools.sessions", absent if "claude" in missing else broken if failing else lambda *_: []))
            stack.enter_context(patch("deck.tools.admission", lambda *_: reading))
            stack.enter_context(patch("deck.web.time.sleep", sleep))
            stack.enter_context(patch.dict(web.STATUS))
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                with self.assertRaises(Done):
                    web.loop(self.cfg)
                if failing:
                    self.assertIn("claude: Hold: `claude agents --json --all` failed: the supervisor closed the socket",
                                  web.STATUS["error"])
                else:
                    self.assertEqual(web.STATUS["error"], "")
                if check(task := tasks.get(number)):
                    return task
                nap(0.05)
        self.fail(f"the task never got there: {tasks.get(number)}")

    def test_the_deck_s_loop_runs_a_copilot_task_with_no_claude_neither_trusting_its_folder_nor_reading_its_usage(self):
        self.trust()  # Claude Code's trust record names no folder: Copilot does not read it
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] != "queued", missing=("claude",))
        self.assertEqual((task["state"], task["worker"]), ("working", "copilot"))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"), missing=("claude",))
        self.assertEqual((task["state"], len(self.fake.reviews), self.fake.launched), ("ready", 1, []))

    def test_a_claude_session_list_that_fails_stops_neither_copilot_s_tasks_nor_holds_claude_s(self):
        self.cfg["projects"]["plain"] = self.cfg["projects"]["demo"] | {"worker": {"agent": "claude"}}
        claude = tasks.add(self.cfg, "plain", "dev", "Add b", "Create b.txt")["id"]
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] == "working" and tasks.get(claude)["state"] == "working",
                               failing=True)
        self.assertEqual((task["worker"], tasks.get(claude)["worker"]), ("copilot", "claude"))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"), failing=True)
        self.assertEqual((task["state"], len(self.fake.reviews)), ("ready", 1))
        # Claude's own task is left working, not held as gone, while its sessions cannot be read.
        self.assertEqual((tasks.get(claude)["state"], tasks.get(claude).get("reason")), ("working", None))

    def test_a_turn_is_still_followed_after_its_project_moves_its_worker_to_claude(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.loop_until(number, lambda task: task["state"] != "queued")
        self.cfg["projects"]["demo"]["worker"] = {"agent": "claude"}
        task["launched"] -= 300  # long past the wait for a session to show up in the listing
        tasks.save(task)
        task = self.loop_until(number, lambda task: True)
        self.assertEqual((task["state"], task.get("reason")), ("working", None))
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.loop_until(number, lambda task: task["state"] not in ("working", "testing", "reviewing"))
        self.assertEqual((task["state"], self.fake.launched), ("ready", []))

    def test_a_turn_stopped_at_copilot_s_rate_limit_holds_its_task_with_retry_since_nothing_would_wake_it(self):
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        self.pass_until(number, lambda task: task["state"] == "working")
        self.copilot.gate.write_text("limit", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] != "working")
        self.assertEqual((task["state"], task["held_from"]), ("held", "working"))
        self.assertIn("You've hit your session rate limit", task["reason"])
        self.assertIn("Retry", task["reason"])
        self.assertIn("retry", web.allowed(task))
        self.assertFalse(tasks.uses_slot(task))

    def test_a_copilot_turn_gets_only_its_own_project_s_pass_env_as_it_starts_and_as_it_is_answered(self):
        self.cfg["projects"]["demo"]["pass_env"] = ["DECK_PASS_DEMO"]
        self.cfg["projects"]["other"] = self.cfg["projects"]["demo"] | {"pass_env": ["DECK_PASS_OTHER"]}
        os.environ.update(DECK_PASS_DEMO="mine", DECK_PASS_OTHER="theirs")
        number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        self.copilot.gate.unlink()
        tasks.answer(self.cfg, task, "Say it again")
        self.assertEqual([FakeCopilot.args(number, task["session_id"], turn, "env") for turn in (1, 2)],
                         [["DECK_PASS_DEMO"], ["DECK_PASS_DEMO"]])
        self.copilot.gate.write_text("", encoding="utf-8")
        self.pass_until(number, lambda task: task["state"] == "answered")

    def test_a_copilot_older_than_the_deck_needs_holds_its_task_before_a_worktree_is_made_and_retry_starts_it_once_updated(self):
        version = self.copilot.gate.with_name("version")
        version.write_text("1.0.90", encoding="utf-8")
        with patch("deck.tools.version", READ_VERSION):
            number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
            task = self.pass_until(number, lambda task: task["state"] != "queued")
            self.assertEqual((task["state"], task["held_from"], tasks.work(task).exists()), ("held", "queued", False))
            self.assertEqual(task["reason"], f"`copilot` is 1.0.90, older than {tools.LEAST['copilot']}, the least the deck needs. "
                                             "Update it with `copilot update`, then Retry.")
            version.write_text(tools.LEAST["copilot"], encoding="utf-8")
            tasks.retry(self.cfg, task)
            task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual((task["state"], tasks.work(task).exists()), ("working", True))

    def test_an_answer_is_refused_while_copilot_is_too_old_and_runs_in_the_same_session_once_updated(self):
        version = self.copilot.gate.with_name("version")
        version.write_text(tools.LEAST["copilot"], encoding="utf-8")
        self.copilot.gate.write_text("", encoding="utf-8")
        number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        version.write_text("1.0.90", encoding="utf-8")
        tools._versions.clear()  # as a restart of the deck does
        with patch("deck.tools.version", READ_VERSION):
            with self.assertRaisesRegex(tools.Hold, "`copilot` is 1.0.90, older than .*`copilot update`, then answer again"):
                tasks.answer(self.cfg, task, "Say it again")
            self.assertEqual((tasks.get(number)["state"], turns.last(turns.session_folder(task["session_id"]))), ("answered", 1))
            version.write_text(tools.LEAST["copilot"], encoding="utf-8")
            tasks.answer(self.cfg, task, "Say it again")
        self.assertEqual((tasks.get(number)["session_id"], turns.last(turns.session_folder(task["session_id"]))), (task["session_id"], 2))
        self.pass_until(number, lambda task: task["state"] == "answered")

    def test_a_turn_that_ends_on_an_option_copilot_does_not_know_holds_its_task_naming_it_and_the_update(self):
        refused = self.copilot.gate.with_name("refused")
        refused.write_text("--assisted-approval", encoding="utf-8")
        number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
        task = self.pass_until(number, lambda task: task["state"] not in ("queued", "working"))
        self.assertEqual((task["state"], task["reason"]),
                         ("held", "Copilot does not know --assisted-approval: update it with `copilot update`"))
        # A turn that ran and then failed, whatever its output quotes, is no refused option.
        path = turns.session_folder(task["session_id"])
        (path / "1.jsonl").write_text('{"type": "session.start", "data": {}}\n', encoding="utf-8")
        self.assertEqual(workers.named("copilot").refused(task["session_id"]), "")

    def test_copilot_s_sign_in_is_read_with_its_own_project_s_pass_env_before_it_starts(self):
        self.cfg["projects"]["other"] = self.cfg["projects"]["demo"] | {"pass_env": ["COPILOT_GITHUB_TOKEN"],
                                                                        "worker": {"agent": "claude"}}

        def signed_in(agent, pass_env=(), fresh=False):  # Copilot has a token only where pass_env gives it one
            return agent != "copilot" or "COPILOT_GITHUB_TOKEN" in pass_env
        # The other project's worker is Claude, whose session list is not this machine's to read.
        with patch("deck.tools.signed_in", signed_in), patch("deck.tools.sessions", lambda *_: []):
            number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
            task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual((task["state"], task["held_from"]), ("held", "queued"))
        self.assertIn("Sign in with `copilot login`", task["reason"])

    def test_attach_opens_its_terminal_on_the_copilot_home_the_turns_ran_with(self):
        elsewhere = str(Path(self.temp.name) / "elsewhere")
        for pass_env, home in (([], str(Path(os.environ["HOME"]) / ".copilot")), (["COPILOT_HOME"], elsewhere)):
            self.cfg["projects"]["demo"]["pass_env"] = pass_env
            with patch.dict(os.environ, {"COPILOT_HOME": elsewhere}):
                number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
                task = self.pass_until(number, lambda task: task["state"] == "working")
                self.copilot.gate.write_text("", encoding="utf-8")
                task = self.pass_until(number, lambda task: task["state"] == "answered")
                shown = web.task_view(task, self.cfg)
            self.assertEqual(FakeCopilot.args(number, task["session_id"], 1, "home"), home)
            self.assertEqual((shown["attach"][-1], shown["attach_env"]), (OWN, {"COPILOT_HOME": home}))
            self.copilot.gate.unlink()

    def test_attach_keeps_to_the_copilot_home_the_turns_ran_with_after_the_project_stops_passing_it(self):
        elsewhere = str(Path(self.temp.name) / "elsewhere")
        self.cfg["projects"]["demo"]["pass_env"] = ["COPILOT_HOME"]
        with patch.dict(os.environ, {"COPILOT_HOME": elsewhere}):
            number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
            self.pass_until(number, lambda task: task["state"] == "working")
            self.copilot.gate.write_text("", encoding="utf-8")
            task = self.pass_until(number, lambda task: task["state"] == "answered")
        self.cfg["projects"]["demo"]["pass_env"] = []  # and the deck no longer has the variable either
        self.assertEqual(web.task_view(task, self.cfg)["attach_env"], {"COPILOT_HOME": elsewhere})
        # A turn begun before the deck noted its home: the home its project gives Copilot now.
        record = turns.session_folder(task["session_id"]) / "1.json"
        noted = json.loads(record.read_text(encoding="utf-8"))
        self.assertEqual(noted.pop("home"), elsewhere)
        record.write_text(json.dumps(noted), encoding="utf-8")
        self.assertEqual(web.task_view(task, self.cfg)["attach_env"], {"COPILOT_HOME": str(Path(os.environ["HOME"]) / ".copilot")})

    def test_attach_opens_on_the_home_of_the_turn_that_named_the_session_not_a_later_one_that_named_none(self):
        elsewhere = str(Path(self.temp.name) / "elsewhere")
        number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
        self.pass_until(number, lambda task: task["state"] == "working")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "answered")
        # A later turn, begun on another home after the project changed it, that failed before Copilot named a session.
        path = turns.session_folder(task["session_id"])
        (path / "2.json").write_text(json.dumps({"began": time.time(), "agent": "copilot", "home": elsewhere}), encoding="utf-8")
        (path / "2.jsonl").write_text("", encoding="utf-8")
        (path / "2.exit").write_text("1", encoding="utf-8")
        shown = web.task_view(task, self.cfg)
        self.assertEqual((shown["attach"][-1], shown["attach_env"]), (OWN, {"COPILOT_HOME": str(Path(os.environ["HOME"]) / ".copilot")}))

    def test_a_copilot_home_relative_to_the_turn_s_folder_is_noted_as_the_absolute_folder_copilot_used(self):
        self.cfg["projects"]["demo"]["pass_env"] = ["COPILOT_HOME"]
        with patch.dict(os.environ, {"COPILOT_HOME": "state"}):
            number = tasks.add(self.cfg, "demo", "command", "Say hello", "Say hello")["id"]
            self.pass_until(number, lambda task: task["state"] == "working")
            self.copilot.gate.write_text("", encoding="utf-8")
            task = self.pass_until(number, lambda task: task["state"] == "answered")
            self.assertEqual(web.task_view(task, self.cfg)["attach_env"], {"COPILOT_HOME": str(tasks.work(task) / "state")})

    def test_a_cap_with_less_left_than_copilot_s_least_holds_the_task_before_copilot_starts(self):
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 20
        self.trust_record.unlink()  # unread, Claude's trust record does not speak for a hold of Copilot's
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] != "queued")
        self.assertEqual((task["state"], task["held_from"]), ("held", "queued"))
        self.assertIn("Only 20 AI credits are left of this task's cap", task["reason"])
        self.assertIn("raise agents.copilot.cap by 10", task["reason"])
        self.assertEqual(list(config.HOME.glob(f"tasks/{number}/turns/*")), [])

    def test_a_revision_short_of_copilot_s_least_holds_before_its_round_and_retry_starts_it_once_the_cap_is_raised(self):
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 30.1  # the first turn's 0.19 credits leave under 30
        self.fake.verdicts = ["REVISE"]
        number = tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")["id"]
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.edit(task, "one\n")
        self.copilot.gate.write_text("", encoding="utf-8")
        task = self.pass_until(number, lambda task: task["state"] == "held")
        # Held before the round moved on: Retry reads this round's review again rather than reviewing anew.
        self.assertEqual((task["held_from"], task["round"], len(self.fake.reviews)), ("reviewing", 1, 1))
        self.assertIn("raise agents.copilot.cap by", task["reason"])
        self.cfg["projects"]["demo"]["agents"]["copilot"]["cap"] = 100
        self.copilot.gate.unlink()
        tasks.retry(self.cfg, task)
        task = self.pass_until(number, lambda task: task["state"] == "working")
        self.assertEqual((task["round"], len(self.fake.reviews)), (2, 1))
        prompt = next(arg for arg in FakeCopilot.args(number, task["session_id"], 1) if arg.startswith("--prompt="))
        self.assertIn("Wrong", prompt)  # the review's finding, for Copilot to fix
