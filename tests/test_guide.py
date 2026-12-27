"""The first-run guide and the repository layouts, against the code: the names of the buttons in the order a new user
meets them, the App's permissions, what each platform runs, the words of each problem, and, for each layout, the
checkout a run changes and the repository its pull request opens in, tried on throwaway checkouts."""

import json
import os
import re
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

from support import DeckTest, ProjectTest, git_checkout
from test_docs import PUBLISHED, read, section, shipped_sources

from deck import board, config, onboard, preflight, system, tasks, tools, workers

GUIDE, LAYOUTS = "docs/getting-started.md", "docs/public-private.md"
SPLIT = "Public code with a private planning repository"
KINDS = {"development": "dev", "research": "research", "decision": "decision", "spec": "spec"}
# What each published release lacks. A later one's list is added here once the guide is rewritten for it.
GAPS = {"0.3.0": ("Windows", "personal account", "`lint`", "`finkydeck.path`", "Issue fields")}
# Bold names in the steps that are GitHub's or VS Code's own, not the extension's.
ELSEWHERE = {"Install", "Extensions: Install from VSIX...", "Enable Device Flow", "Install it"}


def rows(text):
    """The cells of each table row below its heading row, over every table of `text`."""
    found = [[cell.strip() for cell in line.strip().strip("|").split("|")] for line in text.splitlines() if line.startswith("|")]
    return [row for number, row in enumerate(found) if not set("".join(row)) <= set("-: ")
            and not (number + 1 < len(found) and set("".join(found[number + 1])) <= set("-: "))]


def between(text, start, end):
    """The text from the heading `start` up to the heading `end`, with the headings below it."""
    return text[text.index(f"\n## {start}\n"):text.index(f"\n## {end}\n")]


def code(cell):
    return re.findall(r"`([^`]+)`", cell)


def configured(layout):
    """The example config.toml under a layout's heading."""
    found = re.search(r"^```toml\n(.*?)^```", section(read(LAYOUTS), layout), re.MULTILINE | re.DOTALL)
    assert found is not None, layout
    return found[1]


class GuideTest(unittest.TestCase):
    def setUp(self):
        self.text = read(GUIDE)
        self.steps = between(self.text, "1. Install the extension", "What GitHub access each thing needs")

    def test_the_steps_come_in_the_order_a_new_user_meets_them(self):
        at = [self.steps.find(words) for words in (
            "marketplace.visualstudio.com/items?itemName=finkyagents.finkydeck", "finkydeck-vscode/releases", "**Start the deck**",
            "**FinkyDeck: Add workspace folder as project**", "**Create GitHub App**", "**Enable Device Flow**", "**Install it**",
            "**Sign in to GitHub**", "**Trust folder**", "**Create labels**", "**FinkyDeck: Check setup**", "**New task**")]
        self.assertNotIn(-1, at)
        self.assertEqual(at, sorted(at))

    def test_each_name_in_bold_is_one_the_extension_shows(self):
        package = json.loads(read("vscode/package.json"))
        titles = {f"FinkyDeck: {command['title']}" for command in package["contributes"]["commands"]}
        shown = "\n".join(path.read_text(encoding="utf-8") for path in shipped_sources()) + read("vscode/package.json")
        for name in set(re.findall(r"\*\*([^*]+)\*\*", self.steps)) - ELSEWHERE:
            with self.subTest(name=name):
                self.assertTrue(name in titles if name.startswith("FinkyDeck: ") else name in shown)

    def test_the_permissions_are_the_ones_the_app_asks_for(self):
        told = {row[0]: row[1].lower() for row in rows(section(self.text, "What the GitHub App asks for"))}
        names = {"contents": "Contents", "issues": "Issues", "pull_requests": "Pull requests", "actions": "Actions",
                 "checks": "Checks", "statuses": "Commit statuses", "metadata": "Metadata",
                 "organization_projects": "Organization Projects", "issue_fields": "Organization Issue fields"}
        self.assertEqual(told, {names[key]: {"write": "read and write", "read": "read"}[value]
                                for key, value in onboard.PERMISSIONS.items()})

    def test_what_windows_does_with_each_project_command_is_what_the_deck_does(self):
        told = {code(row[0])[0]: row[2] for row in rows(section(self.text, "What each system runs")) if code(row[0])}
        self.assertEqual(set(told), {"test", "prepare", "lint"})
        for key, words in told.items():
            with self.subTest(key=key), patch.object(system, "SANDBOX", False):
                held = preflight.sandbox_check("widget", config.PROJECT | {key: "make it"})
                self.assertEqual(held is not None, "held" in words)
        cfg = config.DEFAULTS | {"projects": {"widget": config.PROJECT | {"lint": "make lint"}}}
        with patch.object(system, "SANDBOX", False):
            self.assertIn("the deck cannot run it on this system", tasks.lint_told(cfg, {"kind": "dev", "project": "widget"}))
        self.assertIn("skipped", told["lint"])

    def says_what_a_release_lacks(self, text, version):
        self.assertIn(f"\n## What release {version} does not have\n", text)
        lacks = section(text, f"What release {version} does not have")
        for words in GAPS.get(version, ()):
            self.assertIn(words, lacks)
        self.assertIn(f"(#what-release-{version.replace('.', '')}-does-not-have)", text.partition("\n## 1.")[0])

    def test_it_says_what_the_published_release_lacks(self):
        self.says_what_a_release_lacks(self.text, PUBLISHED.removeprefix("v"))

    def test_what_the_published_release_lacks_links_to_the_development_build(self):
        lacks = section(self.text, f"What release {PUBLISHED.removeprefix('v')} does not have")
        self.assertIn("(#make-a-development-build)", lacks)

    def test_the_next_release_need_not_lack_what_this_one_does(self):
        self.text = ("# Get started\n\n[what it lacks](#what-release-99900-does-not-have)\n\n## 1. Install the extension\n\n"
                     "## What release 999.0.0 does not have\n\n[Make a development build](#make-a-development-build).\n")
        with patch(f"{__name__}.PUBLISHED", "v999.0.0"):
            self.test_it_says_what_the_published_release_lacks()
            self.test_what_the_published_release_lacks_links_to_the_development_build()

    def test_a_development_build_is_made_with_commands_on_this_page(self):
        build = section(self.text, "Make a development build")
        for words in ("git clone https://github.com/finkyagents/finkydeck-vscode", "-m deck vscode", "`py -m deck vscode`",
                      "**Developer: Reload Window**", "**FinkyDeck: Restart the deck**"):
            self.assertIn(words, build)
        self.assertNotIn("CONTRIBUTING.md#working-on-the-deck", self.text)  # the release's copy cannot build it

    def test_codex_is_offered_as_a_reviewer_only(self):
        self.assertNotIn("codex", config.WORKERS)
        needs = " ".join(section(self.text, "Before you start").split())
        self.assertIn("Claude Code or the Copilot CLI does the work", needs)
        self.assertIn("Codex can only review", needs)

    def test_only_the_decks_own_pushes_wait_for_accept(self):
        first = " ".join(section(self.text, "6. Run a first task").split())
        self.assertNotIn("Nothing is pushed", first)
        self.assertIn("The deck pushes nothing before you accept", first)
        self.assertIn("(public-private.md#what-this-does-not-cover)", first)

    def test_a_board_needs_no_issue_fields_permission(self):
        access = rows(section(self.text, "What GitHub access each thing needs"))
        needs = next(row[1] for row in access if "organization's Projects board" in row[0])
        self.assertIn("with the Projects permission", needs)
        self.assertIn("Issue fields permission only adds Priority", needs)
        self.assertIn("Priority is off", board.issue_fields_notice("octo-org"))

    def test_a_changed_path_or_remote_url_needs_a_restart(self):
        fixes = {row[0]: row[1] for row in rows(section(self.text, "When something is missing"))}
        missing = next(fix for what, fix in fixes.items() if "is not installed" in what)
        self.assertIn("on Windows quit VS Code, open it again and run **FinkyDeck: Restart the deck**", missing)
        remote = next(fix for what, fix in fixes.items() if "remote is not on github.com" in what)
        self.assertIn("After changing an existing remote's URL, run **FinkyDeck: Restart the deck**", remote)

    def test_each_problem_is_in_the_words_the_deck_or_extension_uses(self):
        said = "\n".join(path.read_text(encoding="utf-8") for path in shipped_sources())
        said = re.sub(r'"\s*(?:\+\s*)?\n\s*f?"|\$?\{[^{}\n]*\}|`', "", said)  # one string over several lines, and what is filled in
        problems = [text for row in rows(section(self.text, "When something is missing")) for text in re.findall(r"(?<!\*)\*([^*]+)\*(?!\*)", row[0])]
        self.assertGreater(len(problems), 8)
        for problem in problems:
            for part in filter(None, (part.strip() for part in problem.split("…"))):
                with self.subTest(problem=problem, part=part):
                    self.assertIn(part, said)

    def test_the_index_and_the_marketplace_page_start_with_it(self):
        self.assertIn("(getting-started.md)", section(read("docs/index.md"), "New to FinkyDeck"))
        self.assertIn("(../docs/getting-started.md)", section(read("vscode/README.md"), "Get started"))


class LayoutsTest(DeckTest):
    """Each example config.toml of docs/public-private.md, loaded over throwaway checkouts at the paths it names."""

    def setUp(self):
        super().setUp()
        self.user = Path(self.temp.name).resolve() / "user"
        home = patch.dict(os.environ, {"HOME": str(self.user), "USERPROFILE": str(self.user)})
        home.start()
        self.addCleanup(home.stop)

    def layout(self, name):
        text = configured(name)
        for project in tomllib.loads(text)["projects"].values():
            path = Path(project["path"]).expanduser()
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                tools.git("remote", "add", "origin", f"https://github.com/octo-org/{path.name}.git", cwd=git_checkout(path))
        self.write_config(text)
        return config.load()

    def test_each_run_changes_the_checkout_and_opens_the_pull_request_the_table_names(self):
        table = rows(section(read(LAYOUTS), "Where each run goes"))
        self.assertEqual({row[0] for row in table}, {"One repository", SPLIT, "Planning only"})
        for name, issues, kinds, checkout, pull in table:
            cfg = self.layout(name)
            for kind in kinds.split(", "):
                with self.subTest(layout=name, kind=kind):
                    project = cfg["projects"][tasks.runs_in(cfg, code(issues)[0], KINDS[kind])]
                    self.assertEqual((project["path"], project["repo"]), (Path(code(checkout)[0]).expanduser(), code(pull)[0]))
        for name in ("One repository", "Planning only"):
            self.assertFalse(any(map(config.public, self.layout(name)["projects"].values())))

    def test_the_onboarding_table_offers_the_same_layouts(self):
        linked = re.findall(r"\(public-private\.md#([a-z-]+)\)", section(read(GUIDE), "Which checkout to add"))
        self.assertEqual(linked, ["one-repository", "public-code-with-a-private-planning-repository", "planning-only"])

    def test_a_missing_mapping_is_refused_in_the_words_shown(self):
        told = " ".join(section(read(LAYOUTS), "When a mapping is missing").split())
        cfg = self.layout(SPLIT)
        code_only = cfg | {"projects": {"widget": cfg["projects"]["widget"]}}
        planning = "octo-org/widget-planning"
        self.assertIn(f"*{tasks.unmapped(code_only, planning, 'research')}*", told)
        self.assertIsNone(tasks.runs_in(cfg, "octo-org/widget", "dev"))  # the public repository's own issues
        self.assertIn(f"*{tasks.unmapped(cfg, 'octo-org/widget', 'dev')}*", told)
        skilled = cfg["projects"]["widget-planning"]
        self.assertEqual(set(skilled["workflows"]), {"spec", "decision"})  # the two that no brief of the deck's runs
        skilled["workflows"] = {}
        with self.assertRaises(tools.Hold) as refused:
            tasks.add(cfg, "widget-planning", "decision", "Choose", "Choose one")
        self.assertIn(f"*{refused.exception}*", told)
        with self.assertRaises(tools.Hold) as refused:
            tasks.deny_patterns(cfg, {"project": "widget"})
        self.assertIn(f"*{str(refused.exception).partition(';')[0]}*", told)
        # Setup asks what the App reaches of the issues repository alone, so the page says to check the other by hand.
        self.assertEqual(list(board.repos(cfg)), [planning])
        self.assertIn("Setup does not check the App on `octo-org/widget`", told)

    def test_folders_and_skills_register_no_project(self):
        cfg = self.layout(SPLIT)
        planning = str(cfg["projects"].pop("widget-planning")["path"])
        cfg["projects"]["widget"] |= {"add_dirs": [planning], "sandbox_read": [planning], "skills_path": planning}
        self.assertIsNone(tasks.runs_in(cfg, "octo-org/widget-planning", "research"))
        text = " ".join(section(read(LAYOUTS), SPLIT).split())
        for key in ("`add_dirs`", "`sandbox_read`", "`skills_path`"):
            self.assertIn(key, text)
        self.assertIn("registers no project", text)

    def test_add_dirs_is_offered_to_claude_code_alone(self):
        with self.assertRaises(tools.Hold):
            workers.named("copilot").command("Do it.", "auto", "", "", ["/plans"], "")
        text = " ".join(section(read(LAYOUTS), SPLIT).split())
        self.assertIn("lets a Claude Code worker read the plans", text)
        self.assertIn("a Copilot project must leave it empty", text)

    def test_two_checkouts_of_one_repository_load_and_the_last_one_runs_its_cards(self):
        for name in ("first", "second"):
            tools.git("remote", "add", "origin", "https://github.com/octo-org/widget.git", cwd=git_checkout(self.user / name))
        self.write_config("".join(f"[projects.{name}]\npath = '{self.user / name}'\n" for name in ("first", "second")))
        self.assertEqual(tasks.runs_in(config.load(), "octo-org/widget", "dev"), "second")
        shared = "".join(f"[projects.{name}]\npath = '{self.user / name}'\nissues_repo = 'octo-org/plans'\n"
                         for name in ("first", "second"))
        self.write_config(shared)
        with self.assertRaisesRegex(ValueError, "both take their issues from"):
            config.load()
        text = " ".join(section(read(LAYOUTS), "When a mapping is missing").split())
        self.assertIn("two projects set the same `issues_repo`", text)
        self.assertIn("the one listed last in `config.toml`", text)

    def test_private_implementation_work_goes_to_the_code_from_its_card_and_stays_out_of_bulk_runs(self):
        cfg = self.layout(SPLIT)
        row = {"type": "ISSUE", "number": 8, "repo": "octo-org/widget-planning", "state": "OPEN", "trusted": True, "parent": 1,
               "labels": ["kind:implementation", "ready-for-agent"]}
        self.assertEqual(tasks.runs_in(cfg, row["repo"], "dev"), "widget")
        self.assertIsNone(tasks.ready_refusal(cfg, row))
        self.assertIn("is guarded", tasks.ready_refusal(cfg, row | {"labels": [*row["labels"], "guarded"]}) or "")
        self.assertEqual([(place["project"], place["repo"]) for place in tasks.destinations(cfg, row["repo"], "dev")],
                         [("widget", "octo-org/widget"), ("widget-planning", "octo-org/widget-planning")])
        text = " ".join(section(read(LAYOUTS), "Implementation work in the private repository").split())
        for words in ("`guarded`", "*Implement #8 in widget-planning*", "**New task**", "**Run ready**", "**Keep going**",
                      "when it merges into the repository's default branch", "close the issue yourself"):
            self.assertIn(words, text)


class DisposableLayoutTest(ProjectTest):
    """The split layout run to its pull requests, on two checkouts whose remotes are folders, with the agents and
    GitHub's API faked and git real."""

    def test_each_task_changes_its_own_checkout_and_opens_its_own_pull_request(self):
        root = Path(self.temp.name).resolve()
        with patch.dict(os.environ, {"HOME": str(root), "USERPROFILE": str(root)}):
            self.cfg["projects"] = {name: self.project(name, table) for name, table in
                                    tomllib.loads(configured(SPLIT))["projects"].items()}
        (config.HOME / "deny").mkdir(parents=True)
        (config.HOME / "deny" / "widget.txt").write_text("widget-planning\n", encoding="utf-8")
        issues = "octo-org/widget-planning"
        ledger, plan = (tasks.runs_in(self.cfg, issues, kind) for kind in ("dev", "research"))
        self.done(tasks.add(self.cfg, ledger, "dev", "#5 Build the ledger", "Work issue #5.", issue=5))
        self.done(tasks.add(self.cfg, plan, "research", "#6 Compare ledgers", "Which?", issue=6))
        self.done(tasks.add(self.cfg, plan, "dev", "#7 Sort the plan", "Sort it.", issue=7))  # New task, with the private project
        pulls = [(path, body["head"], "Closes #" in body["body"]) for method, path, body in self.fake.api
                 if method == "POST" and path.endswith("/pulls")]
        self.assertEqual(pulls, [("/repos/octo-org/widget/pulls", "deck/1", False),
                                 (f"/repos/{issues}/pulls", "deck/2-6-compare-ledgers", True),
                                 (f"/repos/{issues}/pulls", "deck/3-7-sort-the-plan", True)])
        self.assertEqual([Path(run["cwd"]).relative_to(root / "projects").parts[0] for run in self.fake.launched],
                         ["widget", "widget-planning", "widget-planning"])
        self.assertIn([["POST", f"/repos/{issues}/issues/5/comments"]], [[call[:2]] for call in self.fake.api])

    def project(self, name, table):
        """One project of the example, its checkout pushed to a folder, as the deck reads it at its start."""
        path, origin = Path(table["path"]).expanduser(), Path(self.temp.name).resolve() / f"{name}.git"
        tools.git("clone", "-q", "--bare", self.repo, origin, cwd=self.repo)
        path.parent.mkdir(exist_ok=True)
        tools.git("clone", "-q", origin, path, cwd=self.repo)
        tools.git("remote", "set-url", "origin", origin, cwd=path)  # as written: git clone may respell a Windows path
        for key, value in (("user.email", "deck@example.invalid"), ("user.name", "Deck test"), ("core.autocrlf", "false")):
            tools.git("config", key, value, cwd=path)
        self.trust_also(path)
        return config.PROJECT | {"path": path, "repo": f"octo-org/{path.name}", "push_address": str(origin),
                                 "issues_repo": table.get("issues_repo", ""), "workflows": table.get("workflows", {})}

    def done(self, task):
        """Run one task until it is ready, then accept it."""
        self.tick()
        tree = tasks.work(tasks.get(task["id"]))
        (tree / "a.txt").write_text("done\n", encoding="utf-8")
        (tree / tasks.REPORT).write_text("# Build it\n\n## Why the change\nIt was missing.\n", encoding="utf-8")
        for _ in range(3):
            self.tick("done")
        tasks.accept(self.cfg, tasks.get(task["id"]))


if __name__ == "__main__":
    unittest.main()
