"""A project's setup before its first task: Claude Code trusts its folders, and its issues repository has the
deck's labels. doctor lists each gap with one fix, and a task's first start holds on it with the same sentence."""

import contextlib
import io
import json
import shlex
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_tasks
from support import FakeAPI, ProjectTest, command_line, git_checkout
from windows_gaps import skip_gaps

from deck import config, github, preflight, system, tasks, tools

load_tests = skip_gaps  # on Windows, skip the tests that windows_gaps lists

cli = command_line()


def as_if_on(windows):
    """preflight as it runs on Windows, or elsewhere, whatever this system is."""
    return patch("deck.preflight.system", SimpleNamespace(WINDOWS=windows, SANDBOX=not windows, deck_line=system.deck_line))


class TrustTest(ProjectTest):
    """The project widgets, which sets no test command, and a folder beside its checkout, with its trust checks read."""

    def setUp(self):
        super().setUp()
        self.enterContext(patch.object(system, "SANDBOX", not system.WINDOWS))  # as the deck itself has it
        self.widgets()
        # No test command: Windows has no test sandbox and fails a check for one (sandbox_check), which only the
        # tests of that check want.
        for project in self.cfg["projects"].values():
            project["test"] = ""
        self.shared = self.repo.parent / "shared"
        self.shared.mkdir()

    def trust_check(self, number, **project):
        self.cfg["projects"]["widgets"] |= project
        checks = preflight.trust_checks("widgets", self.cfg["projects"]["widgets"], preflight.accepted())
        return next(item for item in checks if item["id"] == f"trust-widgets-{number}")

    def checkout_check(self, folder):
        """The trust check of `folder` as the project's checkout."""
        return self.trust_check(0, path=folder)

    def added_check(self, folder):
        """The trust check of `folder` as an add_dirs folder of a project at another checkout."""
        return self.trust_check(1, path=self.repo, add_dirs=[str(folder)])

    def assert_untrusted(self, item, named):
        """`item` fails, and its sentence, its fix and its action all name the folder `named`."""
        self.assertEqual((item["ok"], item["label"], item["fix"], item["action"]), (
            False, preflight.untrusted(named), f"cd {shlex.quote(str(named))} && claude", {"kind": "trust", "folder": str(named)}))


class PreflightTest(TrustTest):
    def failing(self):
        return [item for item in preflight.checks(self.cfg, "widgets") if not item["ok"]]

    def read_only_shared(self):
        """widgets reaches the folder shared, kept read-only by a settings file in the deck's home."""
        settings = config.HOME / "settings" / "widgets.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps(test_tasks.TasksTest.read_only(self.shared)), encoding="utf-8")
        self.cfg["projects"]["widgets"] |= {"add_dirs": [str(self.shared)], "settings": str(settings)}

    def doctor(self):
        """doctor's report, with the deck's commands on PATH."""
        self.write_config("")
        with patch("deck.config.load", return_value=self.cfg), patch("deck.__main__.shutil.which", lambda name: f"/bin/{name}"):
            return cli.doctor()

    def test_an_untrusted_add_dirs_folder_and_a_missing_label_each_give_one_failed_check_naming_its_fix(self):
        self.read_only_shared()
        self.trust(self.repo)
        self.fake.repo_labels.remove("parked")
        trust, labels = self.failing()
        self.assertEqual((trust["id"], trust["label"]), ("trust-widgets-1", preflight.untrusted(self.shared)))
        self.assertEqual((trust["action"], trust["fix"]), ({"kind": "trust", "folder": str(self.shared)}, f"cd {self.shared} && claude"))
        self.assertEqual(labels["label"], "acme/widgets lacks the label parked that the deck sets on issues.")
        self.assertEqual((labels["action"], labels["fix"]), ({"kind": "labels", "project": "widgets", "repo": "acme/widgets",
                                                              "labels": ["parked"]}, "python3 -m deck labels widgets"))
        self.trust(self.repo, self.shared)
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        self.assertEqual(self.tick()[0]["reason"],
                         f"{labels['label']} Fix it with Create labels under Setup in the sidebar "
                         "(or `python3 -m deck labels widgets`), then Retry.")

    def test_on_windows_a_project_with_a_test_or_prepare_command_fails_a_check_and_its_task_holds_before_it_starts(self):
        # Windows has no test sandbox, and the deck runs no project command without one.
        del self.cfg["projects"]["demo"]
        self.trust(self.repo)
        self.cfg["projects"]["widgets"]["test"] = "make test"
        with as_if_on(windows=False):
            self.assertEqual(self.failing(), [])  # macOS runs it in its sandbox
        with as_if_on(windows=True):
            sandbox, = self.failing()
            self.assertEqual((sandbox["id"], sandbox["label"], sandbox["fix"]), (
                "sandbox-widgets", "Project widgets: Windows has no test sandbox, so the deck cannot run its test or "
                "prepare command.", f"remove test and prepare under [projects.widgets] in {config.HOME / 'config.toml'}"))
            self.assertIn(sandbox, self.doctor()["checks"])
            tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
            task, = self.tick()
            self.assertEqual((task["state"], task["reason"]), ("held", f"{sandbox['label']} Fix it with `{sandbox['fix']}`, then Retry."))
            self.assertEqual(self.fake.launched, [])
            for test, prepare in (("", "npm ci"), ("", "")):
                self.cfg["projects"]["widgets"] |= {"test": test, "prepare": prepare}
                self.assertEqual([item["id"] for item in self.failing()], ["sandbox-widgets"] if prepare else [])

    def test_on_windows_the_tests_of_a_project_whose_test_command_was_set_since_its_task_started_never_start(self):
        # Refused before the task's worktree is reached, which Windows cannot open yet.
        self.cfg["projects"]["widgets"]["test"] = "make test"
        with as_if_on(windows=True), \
                self.assertRaisesRegex(tools.Hold, "^Project widgets: Windows has no test sandbox"):
            tasks.begin_tests(self.cfg, {"project": "widgets"})
        self.assertEqual(self.fake.prepares, [])

    def test_on_windows_a_test_command_set_after_its_task_started_holds_the_task_rather_than_running_it(self):
        self.trust(self.repo)
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        task, = self.tick()
        self.assertEqual(task["state"], "working")
        (tasks.work(task) / "a.txt").write_text("a\n", encoding="utf-8")
        self.cfg["projects"]["widgets"]["test"] = "make test"
        with as_if_on(windows=True):
            task, = self.tick("done")
        self.assertEqual((task["state"], task["held_from"]), ("held", "working"))
        self.assertTrue(task["reason"].startswith("Project widgets: Windows has no test sandbox"), task["reason"])
        self.assertEqual(self.fake.prepares, [])  # the tests never started

    def test_windows_runs_no_command_under_a_sandbox_it_does_not_have(self):
        with patch.object(system, "SANDBOX", False), self.assertRaisesRegex(OSError, "Windows has no test sandbox"):
            system.sandboxed("(version 1)", ["make", "test"])

    def test_the_deck_has_a_sandbox_everywhere_but_windows(self):
        self.assertIs(system.SANDBOX, not system.WINDOWS)

    def test_the_check_and_the_refusal_read_whether_there_is_a_sandbox_not_which_system_it_is(self):
        # One flag says where the deck runs no project command, so every command it runs keeps the same rule.
        self.cfg["projects"]["widgets"]["test"] = "make test"
        with patch("deck.preflight.system", SimpleNamespace(WINDOWS=False, SANDBOX=False, deck_line=system.deck_line)):
            self.assertEqual(preflight.sandbox_check("widgets", self.cfg["projects"]["widgets"])["id"], "sandbox-widgets")
        with patch("deck.preflight.system", SimpleNamespace(WINDOWS=True, SANDBOX=True, deck_line=system.deck_line)):
            self.assertIsNone(preflight.sandbox_check("widgets", self.cfg["projects"]["widgets"]))
        with patch.object(system, "WINDOWS", False), patch.object(system, "SANDBOX", False), \
                self.assertRaisesRegex(OSError, "Windows has no test sandbox"):
            system.sandboxed("(version 1)", ["make", "test"])
        with patch.object(system, "WINDOWS", True), patch.object(system, "SANDBOX", True):
            self.assertEqual(system.sandboxed("(version 1)", ["make", "test"]), ["sandbox-exec", "-p", "(version 1)", "make", "test"])

    def test_create_labels_creates_only_the_missing_ones(self):
        for name in ("parked", "kind:spike"):
            self.fake.repo_labels.remove(name)
        self.assertEqual(preflight.create_labels(self.cfg, "widgets"), ("acme/widgets", ["parked", "kind:spike"]))
        created = [call for call in self.fake.api if call[0] == "POST"]
        self.assertEqual(created, [["POST", "/repos/acme/widgets/labels", {"name": name, "color": "ededed"}]
                                   for name in ("parked", "kind:spike")])
        self.assertEqual(preflight.create_labels(self.cfg, "widgets"), ("acme/widgets", []))
        self.fake.repo_labels = [name.upper() for name in self.fake.repo_labels]  # GitHub matches a label's name in any case
        self.assertEqual(preflight.missing_labels(self.cfg, "acme/widgets"), [])
        with self.assertRaisesRegex(ValueError, "has no GitHub repository"):
            preflight.create_labels(self.cfg, "demo")

    def test_create_labels_creates_only_what_was_confirmed_in_the_repository_confirmed(self):
        for name in ("parked", "kind:spike"):
            self.fake.repo_labels.remove(name)
        for repo, labels, refusal in (("acme/other", ["parked"], "issues repository is acme/widgets now, not acme/other"),
                                      ("acme/widgets", ["parked", "wontfix"], "wontfix is not a label the deck sets")):
            with self.assertRaisesRegex(ValueError, refusal):
                preflight.create_labels(self.cfg, "widgets", repo, labels)
        self.assertEqual([call for call in self.fake.api if call[0] == "POST"], [])
        # A confirmed label that exists by now is skipped; one missing but not confirmed is left alone.
        self.assertEqual(preflight.create_labels(self.cfg, "widgets", "ACME/widgets", ["parked", "ready-for-agent"]),
                         ("acme/widgets", ["parked"]))
        self.assertEqual(self.failing()[0]["action"]["labels"], ["kind:spike"])
        args = cli.parser().parse_args(["labels", "widgets", "--repo=acme/widgets", "--label=-odd", "--label=parked"])
        self.assertEqual((args.repo, args.label), ("acme/widgets", ["-odd", "parked"]))

    def test_with_an_untrusted_add_dirs_folder_and_a_missing_label_fixed_doctor_passes_and_the_task_starts(self):
        del self.cfg["projects"]["demo"]
        self.read_only_shared()
        self.trust(self.repo)
        self.fake.repo_labels.remove("ready-for-agent")
        report = self.doctor()
        self.assertEqual({item["id"]: item["fix"] for item in report["checks"] if not item["ok"]},
                         {"trust-widgets-1": f"cd {self.shared} && claude", "labels-widgets": "python3 -m deck labels widgets"})
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        task = self.tick()[0]
        self.assertEqual((task["state"], self.fake.launched), ("held", []))
        self.assertEqual(task["reason"], f"{preflight.untrusted(self.shared)} Fix it with Trust folder under Setup in the "
                                         f"sidebar (or `cd {self.shared} && claude`), then Retry.")
        self.assertNotIn("worktree", task)
        self.trust(self.repo, self.shared)
        preflight.create_labels(self.cfg, "widgets", "acme/widgets", ["ready-for-agent"])
        self.assertTrue(self.doctor()["ok"])
        tasks.retry(self.cfg, task)
        task = self.tick()[0]
        self.assertEqual((task["state"], [run["add_dirs"] for run in self.fake.launched]), ("working", [[str(self.shared)]]))

    def test_doctor_warns_of_a_project_that_runs_sessions_with_bypass_permissions_and_still_passes(self):
        del self.cfg["projects"]["demo"]
        self.trust(self.repo)
        def project_warnings(report):  # not the deck's own, such as the GitHub sign-in steps
            return [item for item in report["checks"] if item.get("warn") and item["id"].startswith("warn-")]
        self.assertEqual(project_warnings(self.doctor()), [])  # auto, the default: no warning
        self.cfg["projects"]["widgets"]["permission_mode"] = "bypassPermissions"
        report = self.doctor()
        warned, = project_warnings(report)
        sentence = dict(config.SETTINGS["project", "permission_mode"].warn)["bypassPermissions"]
        self.assertEqual((report["ok"], warned["ok"], warned["id"]), (True, True, "warn-widgets-permission_mode"))
        self.assertEqual(warned["label"], f"Project widgets: {sentence}")
        self.assertIn("permission_mode", warned["fix"])
        out = io.StringIO()
        with patch("deck.__main__.doctor", return_value=report), contextlib.redirect_stdout(out), \
                self.assertRaises(SystemExit) as ended:
            cli.doctor_command(cli.parser().parse_args(["doctor"]))
        self.assertEqual(ended.exception.code, 0)  # a warning is not a failure
        self.assertIn(f"WARN Project widgets: {sentence} - {warned['fix']}\n", out.getvalue())

    def test_doctor_warns_of_bypass_permissions_for_a_project_whose_checkout_is_gone(self):
        del self.cfg["projects"]["demo"]
        self.cfg["projects"]["widgets"] |= {"path": self.shared, "permission_mode": "bypassPermissions"}
        checks = {item["id"]: item for item in self.doctor()["checks"]}
        self.assertFalse(checks["project-widgets"]["ok"])
        self.assertEqual((checks["warn-widgets-permission_mode"]["ok"], checks["warn-widgets-permission_mode"]["warn"]), (True, True))

    def test_an_add_dirs_entry_that_is_no_folder_is_named_as_such_and_not_offered_trust(self):
        gone = self.shared / "gone"
        self.cfg["projects"]["widgets"]["add_dirs"] = [str(gone)]
        self.trust(self.repo)
        item, = self.failing()
        self.assertEqual((item["label"], item["action"]), (f"Project widgets: add_dirs: {gone} is not a folder", {}))
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        self.assertEqual(self.tick()[0]["reason"], f"add_dirs: {gone} is not a folder")

    def test_labels_unread_for_lack_of_a_sign_in_offer_the_sign_in_and_hold_the_start_with_it(self):
        with patch("deck.github.client", lambda: github.Client(github.DeviceToken(""), handlers=(FakeAPI(self.fake),))), \
                patch("deck.system.keychain_read", return_value=None):
            unread, = self.failing()  # the Keychain keeps no sign-in
            tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
            task = self.tick()[0]
        # The command line stays the fix doctor prints in a terminal; the action is what Setup offers instead.
        self.assertEqual((unread["label"], unread["fix"], unread["detail"], unread["action"]),
                         (preflight.unread("acme/widgets"), system.deck_line("signin"), "FinkyDeck is not signed in to GitHub",
                          {"kind": "signin"}))
        self.assertEqual(task["reason"], f"{preflight.unread('acme/widgets')} Fix it with Sign in to GitHub under Setup in the "
                                         f"sidebar (or `{system.deck_line('signin')}`), then Retry.")

    def test_labels_github_refuses_to_a_signed_in_deck_offer_check_setup_again_with_githubs_words(self):
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        with patch.object(self.fake, "api_answer", return_value=(401, {"message": "Bad credentials"})), \
                patch("deck.github.status", return_value={"signed_in": True}):
            unread, = self.failing()
            task = self.tick()[0]
        self.assertEqual((unread["fix"], unread["action"]), (system.deck_line("doctor"), {"kind": "recheck"}))
        self.assertEqual(unread["detail"], "GitHub refused GET /repos/acme/widgets/labels (401): Bad credentials")
        self.assertEqual(task["reason"], f"{preflight.unread('acme/widgets')} Fix it with Check setup under Setup in the "
                                         f"sidebar (or `{system.deck_line('doctor')}`), then Retry.")

    def test_doctor_in_a_terminal_still_prints_the_sign_in_command_line(self):
        with patch("deck.github.client", lambda: github.Client(github.DeviceToken(""), handlers=(FakeAPI(self.fake),))), \
                patch("deck.system.keychain_read", return_value=None):
            failing = self.failing()
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit), \
                patch("deck.__main__.doctor", lambda **_: {"ok": False, "checks": failing}):
            cli.doctor_command(SimpleNamespace(json=False, no_access=False))
        self.assertIn(f"FIX  {preflight.unread('acme/widgets')} - {system.deck_line('signin')}", out.getvalue())

    def test_the_loop_reads_labels_for_the_pass_and_a_start_under_the_lock_reads_none(self):
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        self.assertEqual((tasks.first_starts(self.cfg, "quota"), tasks.first_starts(self.cfg)), ([], ["widgets"]))
        labels = preflight.survey(self.cfg, tasks.first_starts(self.cfg))
        self.fake.api.clear()
        tasks.tick(self.cfg, [], labels=labels)
        self.assertEqual((tasks.load_all()[0]["state"], self.fake.api), ("working", []))
        # A start the reading no longer covers, its project's issues moved since, waits for the next pass.
        tasks.add(self.cfg, "widgets", "dev", "Make b.txt", "Create b.txt")
        self.cfg["projects"]["widgets"]["issues_repo"] = "acme/elsewhere"
        tasks.tick(self.cfg, [], labels=labels)
        self.assertEqual((tasks.load_all()[1]["state"], self.fake.api), ("queued", []))
        tasks.tick(self.cfg, [], labels=preflight.survey(self.cfg, tasks.first_starts(self.cfg)))
        self.assertEqual(tasks.load_all()[1]["state"], "working")

    def test_an_unreadable_trust_record_passes_the_check_and_a_refused_start_names_the_folder(self):
        self.trust_record.write_text("not json", encoding="utf-8")
        trust = preflight.checks(self.cfg, "widgets")[0]
        self.assertTrue(trust["ok"])
        self.assertIn("could not be read", trust["detail"])
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        with patch("deck.tools.launch", side_effect=tools.Hold("`claude --bg` failed: trust this folder first")), \
                contextlib.redirect_stderr(io.StringIO()) as logged:
            reason = self.tick()[0]["reason"]
        self.assertIn(f"could not read whether it trusts {self.repo}", reason)
        self.assertNotIn("claude --bg", reason)
        self.assertIn("trust this folder first", logged.getvalue())  # Claude Code's own words go to deck.log

    def test_a_trust_prompt_that_was_not_accepted_is_no_trust(self):
        self.trust_record.write_text(json.dumps({"projects": {str(self.repo): {"hasTrustDialogAccepted": False}}}),
                                     encoding="utf-8")
        self.assertEqual(preflight.accepted(), set())
        self.assert_untrusted(self.checkout_check(self.repo), self.repo)


class TrustedPlacesTest(TrustTest):
    """Which record covers a folder: Claude Code keeps trust for each repository, so one on a folder above it does not."""

    def setUp(self):
        super().setUp()
        self.root = self.repo.parent
        self.inside = self.repo / "docs" / "notes"
        self.inside.mkdir(parents=True)

    def worktree(self, path, relative=False):
        """A linked worktree of the test's repository at `path`, with both of its links written as relative paths if
        `relative`: the option of git that writes them so is newer than the git the deck needs."""
        tools.git("worktree", "add", "-q", "--detach", path, cwd=self.repo)
        if relative:
            kept = self.git_folder(path)
            up = Path(*[".."] * len(kept.relative_to(self.root).parts))
            (path / ".git").unlink()  # git hides it on Windows, which refuses to open a hidden file to overwrite it
            (path / ".git").write_text(f"gitdir: {(Path('..') / kept.relative_to(self.root)).as_posix()}\n", encoding="utf-8", newline="\n")
            (kept / "gitdir").write_text(f"{(up / path.name / '.git').as_posix()}\n", encoding="utf-8",
                                         newline="\n")
            self.assertEqual(tools.git("status", "--porcelain", cwd=path), "")
        return path

    def git_folder(self, worktree):
        """The folder in the main checkout's .git that git keeps for a linked worktree."""
        return Path(tools.git("rev-parse", "--absolute-git-dir", cwd=worktree).strip()).resolve()

    def test_a_repository_below_a_trusted_folder_or_in_a_trusted_repository_needs_trust_of_its_own(self):
        clone = git_checkout(self.inside / "clone")
        for folder, record in ((self.repo, self.root), (clone, self.repo), (clone, self.inside)):
            with self.subTest(folder=folder, record=record):
                self.trust(record)
                self.assert_untrusted(self.checkout_check(folder), folder)
                self.assert_untrusted(self.added_check(folder), folder)
                self.trust(folder)
                self.assertTrue(self.checkout_check(folder)["ok"])
                self.assertTrue(self.added_check(folder)["ok"])

    def test_trust_in_a_repository_covers_its_subfolders_and_its_worktrees(self):
        self.trust(self.repo)
        for folder in (self.inside, self.worktree(self.repo / "trees" / "within"), self.worktree(self.root / "beside"),
                       self.worktree(self.root / "relative", relative=True)):
            with self.subTest(folder=folder):
                self.assertTrue(self.checkout_check(folder)["ok"])
                self.assertTrue(self.added_check(folder)["ok"])

    def test_trust_in_a_folder_covers_a_folder_below_it_that_is_in_no_repository(self):
        self.shared.joinpath("deeper").mkdir()
        self.trust(self.shared)
        self.assertTrue(self.added_check(self.shared / "deeper")["ok"])
        self.trust(self.shared / "deeper")
        self.assert_untrusted(self.added_check(self.shared), self.shared)

    def test_a_record_on_a_worktree_or_a_subfolder_covers_it_as_an_added_folder_but_not_as_a_project(self):
        # The deck's sessions work in worktrees of their own, which only the main checkout's record covers.
        for folder in (self.worktree(self.root / "beside"), self.inside):
            with self.subTest(folder=folder):
                self.trust(folder)
                self.assert_untrusted(self.checkout_check(folder), self.repo)
                self.assertTrue(self.added_check(folder)["ok"])

    def test_a_record_on_a_link_s_own_path_does_not_count(self):
        link = self.root / "link"
        link.symlink_to(self.repo, target_is_directory=True)
        self.trust(link)
        self.assert_untrusted(self.checkout_check(link), self.repo)
        self.assert_untrusted(self.added_check(link), link)
        self.trust(self.repo)
        self.assertTrue(self.checkout_check(link)["ok"])
        self.assertTrue(self.added_check(link)["ok"])

    def test_a_folder_that_calls_itself_a_worktree_of_a_repository_that_does_not_know_it_is_not_covered(self):
        self.trust(self.repo)
        known = self.worktree(self.root / "beside")
        claims = self.root / "claims"
        claims.mkdir()
        (claims / ".git").write_bytes((known / ".git").read_bytes())  # the repository's path back names the other folder
        self.assert_untrusted(self.added_check(claims), claims)
        self.assert_untrusted(self.checkout_check(claims), claims)
        (claims / ".git").write_text(f"gitdir: {(self.repo / '.git').as_posix()}\n", encoding="utf-8", newline="\n")
        self.assert_untrusted(self.added_check(claims), claims)
        self.assert_untrusted(self.checkout_check(claims), claims)
        # Git's folder for it, outside the repository, names the repository and the folder alike.
        kept = self.root / "kept"
        kept.mkdir()
        for name, text in (("commondir", (self.repo / ".git").as_posix()), ("gitdir", (claims / ".git").as_posix()),
                           ("HEAD", "ref: refs/heads/main")):
            (kept / name).write_text(f"{text}\n", encoding="utf-8", newline="\n")
        (claims / ".git").write_text(f"gitdir: {kept.as_posix()}\n", encoding="utf-8", newline="\n")
        self.assertEqual(Path(tools.git("rev-parse", "--git-common-dir", cwd=claims).strip()).resolve(), self.repo / ".git")
        self.assert_untrusted(self.added_check(claims), claims)
        self.assert_untrusted(self.checkout_check(claims), claims)
        (self.git_folder(known) / "gitdir").unlink()
        self.assert_untrusted(self.added_check(known), known)
        self.assert_untrusted(self.checkout_check(known), known)

    def test_a_worktree_whose_path_back_runs_into_a_loop_of_links_is_not_covered(self):
        self.trust(self.repo)
        tree = self.worktree(self.root / "beside")
        loop = self.root / "loop"
        loop.symlink_to(loop, target_is_directory=True)
        (self.git_folder(tree) / "gitdir").write_text(f"{(loop / '.git').as_posix()}\n", encoding="utf-8", newline="\n")
        self.assert_untrusted(self.added_check(tree), tree)
        self.assert_untrusted(self.checkout_check(tree), tree)

    def test_a_checkout_named_in_another_case_is_still_its_repository_s_own(self):
        tree = self.worktree(self.root / "beside")
        miscased = [folder.with_name(folder.name.upper()) for folder in (self.repo, tree)]
        if not miscased[0].exists():
            self.skipTest("this filesystem tells letter cases apart")
        self.trust(self.repo)
        for folder in miscased:
            with self.subTest(folder=folder):
                self.assertTrue(self.checkout_check(folder)["ok"])

    def test_a_worktree_of_a_bare_repository_is_covered_by_the_repository_s_own_folder(self):
        bare = self.root / "origin.git"
        tree = self.root / "tree"
        tools.git("worktree", "add", "-q", "--detach", tree, "main", cwd=bare)
        self.trust(self.root)
        self.assert_untrusted(self.checkout_check(tree), bare)
        self.trust(bare)
        self.assertTrue(self.checkout_check(tree)["ok"])
        self.assertTrue(self.added_check(tree)["ok"])

    def test_a_folder_pointing_straight_at_a_bare_repository_elsewhere_is_not_covered_by_it(self):
        bare = self.root / "origin.git"
        claims = self.root / "claims"
        claims.mkdir()
        (claims / ".git").write_text(f"gitdir: {bare.as_posix()}\n", encoding="utf-8", newline="\n")
        self.trust(bare)
        self.assert_untrusted(self.checkout_check(claims), claims)
        self.assert_untrusted(self.added_check(claims), claims)

    def test_a_folder_is_covered_by_the_bare_repository_it_holds(self):
        nest = self.root / "nest"
        tools.git("clone", "-q", "--bare", self.root / "origin.git", nest / ".bare", cwd=self.root)
        (nest / ".git").write_text("gitdir: ./.bare\n", encoding="utf-8", newline="\n")
        self.trust(nest / ".bare")
        self.assertTrue(self.checkout_check(nest)["ok"])

    def test_a_checkout_moved_while_it_is_checked_is_covered_by_its_own_record(self):
        clone = git_checkout(self.root / "clone")
        real = preflight.git_folders

        def moved(root):
            found = real(root)
            root.rename(self.root / "moved")
            return found

        self.trust(clone)
        with patch.object(preflight, "git_folders", moved):
            self.assertTrue(self.checkout_check(clone)["ok"])

    def test_a_repository_git_cannot_read_is_covered_by_its_own_record(self):
        broken = self.root / "broken"
        (broken / "sub").mkdir(parents=True)
        (broken / ".git").write_text("gitdir: gone\n", encoding="utf-8")
        self.trust(self.root)
        self.assert_untrusted(self.checkout_check(broken / "sub"), broken)
        self.trust(broken)
        self.assertTrue(self.checkout_check(broken / "sub")["ok"])
        self.assertTrue(self.added_check(broken / "sub")["ok"])

    def test_a_start_refused_with_the_record_unread_names_the_main_checkout(self):
        self.trust_record.unlink()
        beside = self.worktree(self.root / "beside")
        self.assertEqual(self.checkout_check(beside)["label"], f"Project widgets: Claude Code trusts {self.repo}")
        self.assertIn(f"whether it trusts {self.repo}, {self.shared}. ",
                      preflight.unchecked(self.cfg["projects"]["widgets"] | {"add_dirs": [str(self.shared)]}))


if __name__ == "__main__":
    unittest.main()
