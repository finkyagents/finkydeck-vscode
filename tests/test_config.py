"""config.toml: the schema and its template, checks, writes under the lock, and projects."""

import contextlib
import io
import json
import os
import subprocess
import threading
import time
import tomllib
from datetime import date
from pathlib import Path
from unittest.mock import patch

from support import REDACT_CASES, DeckTest, git_checkout, private

from deck import config


class ConfigTest(DeckTest):
    def setUp(self):
        super().setUp()
        self.repo = git_checkout(Path(self.temp.name).resolve() / "repo")

    def test_config_keeps_no_secrets(self):
        fake = REDACT_CASES["cases"][19]["text"]  # GITHUB_TOKEN=…
        config.init()
        with self.assertRaisesRegex(ValueError, "looks like a secret"):
            config.set_value("deck", "reviewer.model", "sk-proj-" + "FAKE" * 10)
        config.add_project(self.repo, "demo")
        with self.assertRaisesRegex(ValueError, r"test holds what looks like a secret \(assignment\)"):
            config.set_value("project", "test", f"{fake} make test", "demo")
        self.assertNotIn("FAKEFAKE", (config.HOME / "config.toml").read_text(encoding="utf-8"))
        # A hand edit: load refuses it; a key named like a secret is refused too.
        for raw in ({"projects": {"demo": {"path": str(self.repo), "test": fake}}}, {"github_token": "x"},
                    {"tool": {"deep": {"api_key": "x"}}}):
            problems = config.problems_of(raw)
            self.assertTrue(any("secret" in problem for problem in problems), problems)
        self.assertEqual(config.problems_of({"projects": {"demo": {"path": str(self.repo), "test": "make test"}}}), [])
        self.assertFalse([item.key for item in config.SCHEMA if config.SECRET_KEY.fullmatch(item.key)])

    def test_pass_env_takes_environment_variable_names(self):
        project = {"path": str(self.repo)}
        # A GitHub name is taken here; the deck drops it when it starts a session.
        names = ["NODE_OPTIONS", "_private", "GITHUB_TOKEN"]
        self.assertEqual(config.problems_of({"projects": {"demo": project | {"pass_env": names}}}), [])
        self.assertEqual(config.load({"projects": {"demo": project}})["projects"]["demo"]["pass_env"], [])
        for bad in (["A=B"], ["1ABC"], ["A B"], "NODE_OPTIONS"):
            self.assertEqual(config.problems_of({"projects": {"demo": project | {"pass_env": bad}}}),
                             ["[projects.demo]: pass_env is a list of up to 50 environment variable names"], bad)

    def test_a_project_names_its_bot_app_by_two_numbers(self):
        project = {"path": str(self.repo)}
        bot = {"app_id": "123456", "installation_id": "7654321"}
        self.assertEqual(config.problems_of({"projects": {"demo": project | {"bot": bot}}}), [])
        self.assertEqual(config.load({"projects": {"demo": project | {"bot": bot}}})["projects"]["demo"]["bot"], bot)
        self.assertEqual(config.load({"projects": {"demo": project}})["projects"]["demo"]["bot"], {})
        for bad, said in ((bot | {"app_id": "12a"}, "bot.app_id is a number, or empty"),
                          (bot | {"installation_id": 7}, "bot.installation_id is a number, or empty"),
                          (bot | {"private_key": "x"}, "bot.private_key is named like a secret; config.toml keeps no secrets")):
            self.assertEqual(config.problems_of({"projects": {"demo": project | {"bot": bad}}}), [f"[projects.demo]: {said}"], bad)

    def test_a_project_names_a_lint_command_and_the_deck_bounds_its_time_and_rounds(self):
        settings = {key: config.SETTINGS[scope, key] for scope, key in
                    (("project", "lint"), ("deck", "lint_timeout_minutes"), ("deck", "lint_rounds"))}
        self.assertEqual({key: (item.group, item.default) for key, item in settings.items()},
                         {"lint": ("Project", ""), "lint_timeout_minutes": ("Timing", 5), "lint_rounds": ("Work", 2)})
        self.assertEqual((config.PROJECT["lint"], config.DEFAULTS["lint_timeout_minutes"], config.DEFAULTS["lint_rounds"]), ("", 5, 2))
        raw = {"lint_timeout_minutes": 60, "lint_rounds": 0, "projects": {"demo": {"path": str(self.repo), "lint": "ruff check ."}}}
        self.assertEqual(config.problems_of(raw), [])
        rendered = config.render(raw)
        self.assertEqual(tomllib.loads(rendered), raw)
        loaded = config.load(tomllib.loads(rendered))
        self.assertEqual((loaded["lint_timeout_minutes"], loaded["lint_rounds"], loaded["projects"]["demo"]["lint"]),
                         (60, 0, "ruff check ."))
        self.assertIn('\n# lint_timeout_minutes = 5 ', config.render({}))
        for key, bad, said in (("lint_timeout_minutes", 0, "a whole number from 1 to 60"),
                               ("lint_timeout_minutes", 61, "a whole number from 1 to 60"),
                               ("lint_timeout_minutes", "5\x00", "a whole number from 1 to 60"),
                               ("lint_rounds", -1, "a whole number from 0 to 10"), ("lint_rounds", 11, "a whole number from 0 to 10"),
                               ("lint_rounds", "\x00", "a whole number from 0 to 10")):
            self.assertEqual(config.problems_of({key: bad}), [f"config.toml: {key} is {said}"], (key, bad))
        for bad in ("ruff\x00check", "x" * 2001):
            self.assertEqual(config.problems_of({"projects": {"demo": {"path": str(self.repo), "lint": bad}}}),
                             ["[projects.demo]: lint is a command line, or empty"], bad)

    def test_the_accounts_own_app_is_named_by_its_number(self):
        self.assertEqual(config.load({})["github_app_id"], "")
        self.assertEqual(config.load({"github_app_id": "4242"})["github_app_id"], "4242")
        for bad in ("12a", 4242, "0"):
            self.assertEqual(config.problems_of({"github_app_id": bad}), ["config.toml: github_app_id is a number, or empty"], bad)

    def test_settings_turn_the_bot_on_and_off_one_id_at_a_time_and_the_deck_loads_every_step(self):
        # The Settings tab saves one setting at a time, so each step in between is a config.toml the deck must load.
        config.HOME.mkdir(parents=True, exist_ok=True)
        self.write_config(f'[projects.demo]\npath = {config.toml_value(str(self.repo))}\n')
        steps = (("bot.app_id", "123456", {"app_id": "123456"}),
                 ("bot.installation_id", "7654321", {"app_id": "123456", "installation_id": "7654321"}),
                 ("bot.app_id", None, {"installation_id": "7654321"}), ("bot.installation_id", None, {}))
        for key, value, bot in steps:
            with self.subTest(key=key, value=value):
                config.set_value("project", key, value, project="demo")
                self.assertEqual(config.get()["problems"], [])
                self.assertEqual(config.load()["projects"]["demo"]["bot"], bot)

    def test_add_project_keeps_every_project_two_windows_add_at_once_and_any_folder_name(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        rocket = git_checkout(Path(self.temp.name) / "team-🚀")
        self.assertEqual(config.add_project(rocket)["name"], "team")
        saved = tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(saved["projects"]["team"]["path"], str(rocket.resolve()))
        # The first add is held just before it replaces config.toml; the second, started then, must wait for it
        # rather than read the file the first is about to replace.
        about_to_write, real_write = threading.Event(), config.write_private

        def slow_write(path, text, replace=False):
            if replace and threading.current_thread().name == "first":
                about_to_write.set()
                time.sleep(0.5)
            real_write(path, text, replace)
        second = git_checkout(Path(self.temp.name) / "second")
        problems = []

        def add(folder):
            try:
                config.add_project(folder)
            except Exception as problem:  # noqa: BLE001 -- reported below
                problems.append(problem)
        with patch("deck.config.write_private", slow_write):
            first = threading.Thread(target=add, args=(self.repo,), name="first")
            first.start()
            self.assertTrue(about_to_write.wait(10))
            then = threading.Thread(target=add, args=(second,), name="then")
            then.start()
            first.join(10)
            then.join(10)
        self.assertEqual(problems, [])
        saved = tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(sorted(saved["projects"]), ["repo", "second", "team"])
        self.assertTrue(private(config.HOME / "config.toml"))

    def test_a_projects_github_repository_comes_from_its_origin_remote(self):
        for url, repo in (("https://github.com/acme/widgets.git", "acme/widgets"),
                          ("https://github.com/o/r", "o/r"), ("git@github.com:o/r.git", "o/r"),
                          ("ssh://git@github.com/o/r.git", "o/r"), ("https://token@github.com/o/r.git\n", "o/r"),
                          ("https://gitlab.com/o/r.git", ""), ("https://github.com/o/r/pulls", ""),
                          ("https://github.com.evil.example/o/r", ""), ("/srv/git/r.git", ""), ("", "")):
            self.assertEqual(config.github_repo(url), repo, url)
        self.assertEqual(config.remote_repo(str(self.repo)), "")
        self.assertEqual(config.remote_repo(self.temp.name), "")
        subprocess.run(["git", "-C", self.repo, "remote", "add", "origin", "git@github.com:acme/widgets.git"], check=True)
        config.remote_repo.cache_clear()
        self.assertEqual(config.remote_repo(str(self.repo)), "acme/widgets")

    def test_public_routing_follows_the_issues_repository_and_where_git_pushes(self):
        # A remote that fetches the issues repository but pushes elsewhere is public.
        self.assertTrue(config.public({"repo": "o/private", "push_repo": "o/public", "issues_repo": "o/private"}))
        self.assertFalse(config.public({"repo": "o/private", "push_repo": "o/private", "issues_repo": "o/private"}))
        self.assertFalse(config.public({"repo": "o/r", "issues_repo": ""}))

    def test_config_checks_workflows(self):
        good = ('codex_effort = "high"\n[projects.f]\npath = "~/f"\nissues = true\nprepare = "uv sync --locked"\n'
                'workflows = { research = "research-section", spec = "to-spec", tickets = "to-tickets" }\n')
        self.write_config(good)
        with contextlib.redirect_stderr(io.StringIO()):
            loaded = config.load()
        self.assertEqual((loaded["reviewer"]["effort"], loaded["projects"]["f"]["workflows"], loaded["projects"]["f"]["prepare"]),
                         ("high", {"research": "research-section", "spec": "to-spec", "tickets": "to-tickets"}, "uv sync --locked"))
        self.assertNotIn("issues", loaded["projects"]["f"])  # retired: the board lists issues
        for bad in ('workflows = { command = "x" }', 'workflows = { dev = "Bad Name; rm" }'):
            self.write_config(f'[projects.f]\npath = "~/f"\n{bad}\n')
            with self.assertRaises(ValueError):
                config.load()

    def test_a_project_takes_the_decks_skills_path_unless_it_names_its_own(self):
        self.write_config('skills_path = "~/dev-skills"\n[projects.a]\npath = "~/a"\n[projects.b]\npath = "~/b"\n'
                          'skills_path = "/srv/skills"\n[projects.c]\npath = "~/c"\nskills_path = ""\n')
        loaded = config.load()
        self.assertEqual((loaded["skills_path"], *(loaded["projects"][name]["skills_path"] for name in "abc")),
                         ("~/dev-skills", "~/dev-skills", "/srv/skills", ""))
        self.assertEqual((config.DEFAULTS["skills_path"], config.PROJECT["skills_path"]), ("", ""))
        self.write_config('[projects.a]\npath = "~/a"\nskills_path = 3\n')
        with self.assertRaisesRegex(ValueError, "skills_path is a folder, or empty"):
            config.load()

    def test_config_retires_issues_and_checks_board_status(self):
        self.write_config('[board_status]\nmerged = "Shipped"\n[board_status."Acme/1"]\naccepted = "Review"\n'
                          '[projects.f]\npath = "~/f"\nissues = true\n')
        warned = io.StringIO()
        with contextlib.redirect_stderr(warned):
            loaded = config.load()
        self.assertIn("Project f: 'issues' is ignored", warned.getvalue())
        self.assertEqual(loaded["board_status"], {"merged": "Shipped", "acme/1": {"accepted": "Review"}})
        for bad in ('board_status = { opened = "X" }', 'board_status = { merged = "" }', 'board_status = { merged = 3 }',
                    '[board_status."acme"]\nmerged = "X"', '[board_status."acme/1"]\nshipped = "X"', 'board_status = "Done"'):
            self.write_config(bad + "\n")
            with self.assertRaises(ValueError, msg=bad):
                config.load()
        self.assertEqual(config.DEFAULTS["board_status"], {})
        self.assertIn("# [board_status]", config.TEMPLATE)
        self.assertEqual(tomllib.loads(config.TEMPLATE), {})

    def test_each_board_may_name_the_field_that_holds_a_tickets_area(self):
        self.assertEqual((config.load({})["board_area"], config.get()["values"]["board_area"]), ({}, {}))
        self.assertIn('\n# [board_area."<owner>/<n>"]\n# field = "" ', config.TEMPLATE)
        self.write_config('[board_area."Acme/1"]\nfield = "Part"\n[board_area."solo/repo:notes"]\nfield = ""\n')
        self.assertEqual(config.load()["board_area"], {"acme/1": {"field": "Part"}, "solo/repo:notes": {"field": ""}})
        for bad, why in (('board_area = "Part"', "board_area is a table"),
                         ('[board_area]\nfield = "Part"', r'\[board_area\] has one table per board'),
                         ('[board_area."acme"]\nfield = "Part"', "names a board as"),
                         ('[board_area."acme/1"]\nname = "Part"', "unknown setting name"),
                         ('[board_area."acme/1"]\nfield = 3', "field is a field's name, or empty")):
            self.write_config(bad + "\n")
            with self.assertRaisesRegex(ValueError, why, msg=bad):
                config.load()

    def test_config_set_writes_a_boards_area_field_and_keeps_the_other_boards(self):
        self.write_config('[board_status."acme/1"]\nqueued = "Doing"\n')
        config.set_value("board_area", "field", "Part", board="Acme/1")
        config.set_value("board_area", "field", 'A "b"', board="acme/2")
        config.set_value("deck", "max_parallel", 5)  # a write of another setting keeps them
        found = config.get()
        self.assertEqual((found["problems"], found["values"]["board_area"], found["values"]["board_status"]),
                         ([], {"acme/1": {"field": "Part"}, "acme/2": {"field": 'A "b"'}}, {"": {}, "acme/1": {"queued": "Doing"}}))
        self.assertIn(("board_area", "field"), {(item["scope"], item["key"]) for item in found["schema"]})
        config.set_value("board_area", "field", None, board="acme/1")
        self.assertEqual(config.read()["board_area"], {"acme/2": {"field": 'A "b"'}})
        for value, where in (("Part", {}), ("Part", {"board": "acme"}), ("a\nb", {"board": "acme/1"})):
            with self.assertRaises(ValueError, msg=(value, where)):
                config.set_value("board_area", "field", value, **where)
        for scope in ("board_area", "board_status"):
            self.write_config(f'{scope} = "Part"\n')
            with self.assertRaisesRegex(ValueError, f"{scope} is a table.*fix it by hand first"):
                config.set_value("deck", "max_parallel", 4)

    def test_one_board_has_one_area_table_whatever_the_case_of_its_name(self):
        twice = '[board_area."Acme/1"]\nfield = "Part"\n[board_area."acme/1"]\nfield = "Topic"\n'
        self.write_config(twice)
        why = r'\[board_area."Acme/1"\] and \[board_area."acme/1"\] name one board'
        with self.assertRaisesRegex(ValueError, why):
            config.load()
        for value in ("Track", None):
            with self.assertRaisesRegex(ValueError, why, msg=value):
                config.set_value("board_area", "field", value, board="acme/1")
        self.assertEqual((config.HOME / "config.toml").read_text(encoding="utf-8"), twice)

    def test_two_projects_may_not_take_their_issues_from_one_repository(self):
        raw = {"projects": {"a": {"path": "~/a", "issues_repo": "o/Plans"}, "b": {"path": "~/b", "issues_repo": "o/plans"}}}
        self.assertEqual(config.problems_of(raw), ["[projects.a] and [projects.b] both take their issues from o/plans; "
                                                   "a dev ticket would not know where to run"])
        self.assertEqual(config.problems_of({"projects": {"bad name": {}}}),
                         ["[projects.bad name]: a project name is letters, digits, - and _", "[projects.bad name] needs a path"])

    def test_the_schema_renders_the_template_and_it_parses_back_to_the_defaults(self):
        self.assertEqual(tomllib.loads(config.TEMPLATE), {})  # every setting commented out
        self.assertEqual(config.load({}), config.DEFAULTS | {"projects": {}})
        for item in config.SCHEMA:  # each default is written once, passes its own check and is in the template
            if item.key == "path":
                continue
            self.assertEqual(config.check(item, item.default), item.default, item.key)
            self.assertIn(f"{item.key} = {config.toml_value(item.default)}", config.TEMPLATE if item.scope != "project" else config.EXAMPLE)
        self.assertEqual((config.DEFAULTS["labels"]["blocked"], config.DEFAULTS["board_fields"]["status"], config.PROJECT["workflows"]),
                         ("blocked", "Status", {}))
        self.assertEqual(config.STATUS, {"queued": "In progress", "accepted": "In review", "merged": "Done"})
        self.assertEqual(config.RESTART, ("port",))
        example = config.load(tomllib.loads(config.EXAMPLE))["projects"]["example"]
        self.assertEqual({key: value for key, value in example.items() if key not in ("path", "repo", "push_repo", "push_address", "reached")}, config.PROJECT)
        # Every setting set to something other than its default round-trips through render.
        raw = {"max_parallel": 5, "night": "", "port": 8781, "labels": {"blocked": "waits", "section": "area:"},
               "board_fields": {"status": "Stage"}, "worker": {"agent": "copilot"}, "agents": {"copilot": {"command": "/opt/bin/copilot"}},
               "projects": {"p": {"path": "~/p", "reviewer": {"agent": "", "model": ""}, "agents": {"codex": {"command": "/opt/codex"}},
                                  "sandbox_read": ["~/x", "~/y"], "merge_method": "rebase",
                                  "workflows": {"research": "research-section"}, "branch_prefix": ""}},
               "board_status": {"merged": "Shipped", "acme/1": {"queued": "Doing"}},
               "board_area": {"acme/1": {"field": "Part"}, "solo/repo:notes": {"field": "Topic"}}}
        rendered = config.render(raw)
        self.assertEqual(tomllib.loads(rendered), raw)
        self.assertIn('\nlabels.blocked = "waits"', rendered)
        self.assertIn('\n# labels.parked = "parked"', rendered)  # unset: its commented default
        loaded = config.load(tomllib.loads(rendered))
        self.assertEqual((loaded["labels"]["blocked"], loaded["labels"]["parked"], loaded["projects"]["p"]["workflows"]),
                         ("waits", "parked", {"research": "research-section"}))

    def test_a_projects_max_parallel_is_its_own_and_unset_is_no_cap(self):
        raw = {"max_parallel": 5, "projects": {"a": {"path": "~/a", "max_parallel": 2}, "b": {"path": "~/b"}}}
        loaded = config.load(tomllib.loads(config.render(raw)))
        self.assertEqual((loaded["max_parallel"], [loaded["projects"][name]["max_parallel"] for name in "ab"]), (5, [2, 0]))

    def test_the_settings_tabs_fixture_holds_the_decks_own_schema(self):
        fixture = Path(__file__).resolve().parents[1] / "vscode/test/fixtures/settings.json"
        self.assertEqual(json.loads(fixture.read_text(encoding="utf-8"))["schema"], config.schema_json())

    def test_a_value_a_setting_warns_of_is_in_its_help_its_schema_and_a_projects_risks(self):
        for item in config.SCHEMA:  # config.toml and the Settings tab's help carry each warning
            for _, sentence in item.warn:
                self.assertIn(sentence, item.help, item.key)
        sentence = dict(config.SETTINGS["project", "permission_mode"].warn)["bypassPermissions"]
        self.assertRegex(config.EXAMPLE, rf'\n# permission_mode = "auto" +# .*{sentence}\n')
        schema = {(item["scope"], item["key"]): item for item in config.schema_json()}
        self.assertEqual(schema["project", "permission_mode"]["warn"], {"bypassPermissions": sentence})
        self.assertNotIn("warn", schema["project", "merge_method"])
        self.assertEqual(config.risks(config.PROJECT | {"permission_mode": "bypassPermissions"}),
                         [("permission_mode", sentence)])
        for mode in ("auto", "acceptEdits", "default", "plan", "dontAsk"):
            self.assertEqual(config.risks(config.PROJECT | {"permission_mode": mode}), [], mode)

    def test_config_set_checks_every_value_against_the_schema_and_get_reads_it_back(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        empty = config.get()  # no config.toml yet: not a problem, the deck runs on the defaults
        self.assertEqual((empty["exists"], empty["problems"], empty["values"]["deck"]), (False, [], {}))
        self.write_config('[projects.demo]\npath = "~/demo"\n')
        config.set_value("deck", "max_parallel", 5)
        config.set_value("deck", "labels.blocked", "waits")
        config.set_value("project", "merge_method", "rebase", project="demo")
        config.set_value("project", "workflows.research", "research-section", project="demo")
        config.set_value("board_status", "merged", "Shipped")
        config.set_value("board_status", "queued", "Doing", board="Acme/1")
        found = config.get()
        self.assertEqual((found["problems"], found["exists"]), ([], True))
        self.assertEqual(found["values"], {
            "deck": {"max_parallel": 5, "labels.blocked": "waits"},
            "projects": {"demo": {"path": "~/demo", "merge_method": "rebase", "workflows.research": "research-section"}},
            "board_status": {"": {"merged": "Shipped"}, "acme/1": {"queued": "Doing"}}, "board_area": {}})
        self.assertEqual(found["path"], str(config.HOME / "config.toml"))
        schema = {(item["scope"], item["key"]): item for item in found["schema"]}
        self.assertEqual(schema["deck", "port"] | {"help": ""}, {"key": "port", "scope": "deck", "type": "int", "default": 8770, "help": "",
                                                                  "group": "Work", "apply": "restart", "min": 1024, "max": 65535})
        self.assertEqual(schema["project", "merge_method"]["choices"], ["squash", "merge", "rebase"])
        loaded = config.load()
        self.assertEqual((loaded["max_parallel"], loaded["labels"]["blocked"], loaded["projects"]["demo"]["merge_method"]),
                         (5, "waits", "rebase"))
        # null goes back to the default, which is written commented out again.
        config.set_value("deck", "max_parallel", None)
        self.assertIn("\n# max_parallel = 3 ", (config.HOME / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(config.load()["max_parallel"], 3)
        refused = [("deck", "max_parallel", "3", {}), ("deck", "max_parallel", True, {}), ("deck", "max_parallel", 0, {}),
                   ("deck", "max_parallel", 21, {}), ("deck", "port", 80, {}), ("deck", "nope", 1, {}),
                   ("deck", "night", "25:00-08:00", {}), ("deck", "night", "08:00-08:00", {}),
                   ("deck", "labels.blocked", "a,b", {}), ("deck", "labels.blocked", "", {}),
                   ("project", "merge_method", "fast-forward", {"project": "demo"}),
                   ("project", "branch_prefix", "../up", {"project": "demo"}), ("project", "branch_prefix", "-x", {"project": "demo"}),
                   ("project", "remote", "a b", {"project": "demo"}), ("project", "reviewer.agent", "gemini", {"project": "demo"}),
                   ("project", "worker.agent", "codex", {"project": "demo"}), ("deck", "agents.claude.command", "-x", {}),
                   ("deck", "agents.gemini.command", "gemini", {}),
                   ("project", "sandbox_read", "~/x", {"project": "demo"}), ("project", "workflows.dev", "Bad; rm", {"project": "demo"}),
                   ("project", "test", "make", {"project": "ghost"}), ("project", "path", None, {"project": "demo"}),
                   ("project", "stage_minutes", 3, {"project": "demo"}), ("project", "max_parallel", 21, {"project": "demo"}),
                   ("project", "max_parallel", -1, {"project": "demo"}), ("board_status", "merged", "X", {"board": "acme"}),
                   ("board_status", "shipped", "X", {}), ("everything", "port", 8771, {})]
        before = (config.HOME / "config.toml").read_text(encoding="utf-8")
        for scope, key, value, where in refused:
            with self.assertRaises(ValueError, msg=(scope, key, value)):
                config.set_value(scope, key, value, **where)
        self.assertEqual((config.HOME / "config.toml").read_text(encoding="utf-8"), before)  # a refusal writes nothing
        with self.assertRaisesRegex(ValueError, "max_parallel is a whole number from 1 to 20"):
            config.set_value("deck", "max_parallel", 99)
        # A file with a bad value still reads, and get names the problem.
        self.write_config('max_parallel = "many"\nshiny = true\n')
        self.assertEqual(config.get()["problems"],
                         ["config.toml: unknown setting shiny", "config.toml: max_parallel is a whole number from 1 to 20"])
        with self.assertRaises(ValueError):
            config.load()

    def test_a_project_picks_its_own_roles_and_config_get_shows_them(self):
        self.write_config('reviewer.model = "gpt-6.2-sol"\nreviewer.effort = "high"\n[projects.a]\npath = "~/a"\n'
                          '[projects.b]\npath = "~/b"\nreviewer = { agent = "copilot" }\n[projects.c]\npath = "~/c"\n')
        config.set_value("project", "reviewer.model", "gpt-6.2-sol-mini", project="a")
        config.set_value("project", "reviewer.agent", "claude", project="c")
        config.set_value("project", "reviewer.model", "opus", project="c")
        config.set_value("project", "worker.model", "sonnet", project="c")
        config.set_value("project", "agents.codex.command", "/opt/codex", project="c")
        config.set_value("project", "reviewer.effort", "", project="a")  # empty: the model's default, not the deck's
        self.assertEqual(config.get()["values"]["projects"]["c"], {"path": "~/c", "reviewer.agent": "claude", "reviewer.model": "opus",
                                                                   "worker.model": "sonnet", "agents.codex.command": "/opt/codex"})
        loaded = config.load()
        self.assertEqual((loaded["worker"], loaded["reviewer"]), ({"agent": "claude", "model": "", "effort": ""},
                         {"agent": "codex", "model": "gpt-6.2-sol", "effort": "high", "recheck_effort": ""}))
        reviewers = {name: project["reviewer"] for name, project in loaded["projects"].items()}
        # A project on the deck's agent takes the deck's model; one on another agent does not.
        self.assertEqual(reviewers, {"a": {"agent": "codex", "model": "gpt-6.2-sol-mini", "effort": "", "recheck_effort": ""},
                                     "b": {"agent": "copilot", "model": "", "effort": "high", "recheck_effort": ""},
                                     "c": {"agent": "claude", "model": "opus", "effort": "high", "recheck_effort": ""}})
        self.assertEqual(loaded["projects"]["c"]["worker"], {"agent": "claude", "model": "sonnet", "effort": ""})
        self.assertEqual(loaded["agents"], {"claude": {"command": "claude"}, "codex": {"command": "codex"},
                                            "copilot": {"command": "copilot", "cap": 0}})
        self.assertEqual((loaded["projects"]["a"]["agents"], loaded["projects"]["c"]["agents"]),
                         (loaded["agents"], loaded["agents"] | {"codex": {"command": "/opt/codex"}}))
        # Model ids are free text, as each agent names them; only a leading "-", a space or a control character is refused.
        config.set_value("deck", "worker.model", "vendor/model:free")
        self.assertEqual(config.load()["projects"]["a"]["worker"]["model"], "vendor/model:free")
        # An empty reviewer agent is no review, for the deck or one project.
        config.set_value("project", "reviewer.agent", "", project="a")
        self.assertEqual(config.load()["projects"]["a"]["reviewer"]["agent"], "")
        for bad in ('agents = { gemini = { command = "gemini" } }', 'agents.claude = "claude"', 'worker = { agent = "codex" }',
                    'reviewer = { model = "-x" }', 'agents.claude.command = ""'):
            self.write_config(bad + "\n")
            with self.assertRaises(ValueError, msg=bad):
                config.load()

    def test_changing_a_roles_agent_clears_the_models_it_named(self):
        self.write_config('reviewer = { model = "gpt-6.2-sol", effort = "high" }\n[projects.a]\npath = "~/a"\n'
                          'reviewer = { model = "gpt-6.2-sol-mini" }\n[projects.b]\npath = "~/b"\n'
                          'reviewer = { agent = "claude", model = "opus" }\n')
        config.set_value("deck", "reviewer.agent", "codex")  # the same agent: every model stays
        self.assertEqual(config.get()["values"]["projects"]["a"]["reviewer.model"], "gpt-6.2-sol-mini")
        config.set_value("deck", "reviewer.agent", "copilot")
        values = config.get()["values"]
        # The deck's and project a's models named Codex models; project b keeps its own agent and model.
        self.assertEqual((values["deck"], values["projects"]["a"], values["projects"]["b"]),
                         ({"reviewer.agent": "copilot", "reviewer.effort": "high"}, {"path": "~/a"},
                          {"path": "~/b", "reviewer.agent": "claude", "reviewer.model": "opus"}))
        config.set_value("project", "reviewer.agent", None, project="b")  # back to the deck's agent
        self.assertEqual(config.get()["values"]["projects"]["b"], {"path": "~/b"})
        config.set_value("project", "worker.model", "opus", project="a")
        config.set_value("project", "worker.agent", "copilot", project="a")
        self.assertEqual(config.get()["values"]["projects"]["a"], {"path": "~/a", "worker.agent": "copilot"})

    def test_an_old_config_reads_as_the_claude_worker_and_codex_reviewer(self):
        old = ('codex_model = "gpt-6.2-sol"\ncodex_effort = "high"\ncodex_recheck_effort = "medium"\n'
               '[projects.a]\npath = "~/a"\nreview = false\n[projects.b]\npath = "~/b"\nreview = true\n')
        self.write_config(old)
        loaded = config.load()
        self.assertEqual((loaded["worker"]["agent"], loaded["reviewer"]),
                         ("claude", {"agent": "codex", "model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "medium"}))
        self.assertEqual((loaded["projects"]["a"]["reviewer"]["agent"], loaded["projects"]["b"]["reviewer"]),
                         ("", loaded["reviewer"]))
        found = config.get()
        self.assertEqual((found["problems"], found["values"]["deck"], found["values"]["projects"]["a"]),
                         ([], {"reviewer.model": "gpt-6.2-sol", "reviewer.effort": "high", "reviewer.recheck_effort": "medium"},
                          {"path": "~/a", "reviewer.agent": ""}))
        # The next write moves the old keys to the roles, and the file means what it did.
        config.set_value("deck", "max_parallel", 4)
        parsed = tomllib.loads((config.HOME / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual((parsed["reviewer"], parsed["projects"]["a"], parsed["projects"]["b"]),
                         ({"model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "medium"},
                          {"path": "~/a", "reviewer": {"agent": ""}}, {"path": "~/b"}))
        self.assertNotIn("codex_model", parsed)
        self.assertEqual(config.load()["projects"], loaded["projects"])
        # A role set already wins, and Codex's model is no other reviewer's.
        self.assertEqual(config.load({"codex_model": "gpt-6.2-sol", "reviewer": {"model": "gpt-7"}})["reviewer"]["model"], "gpt-7")
        self.assertEqual(config.load({"codex_model": "gpt-6.2-sol", "reviewer": {"agent": "claude"}})["reviewer"]["model"], "")
        self.assertEqual(config.problems_of({"codex_effort": "high!"}), ["config.toml: reviewer.effort is an effort such as high, or empty"])
        # Every value the old keys took that a model or effort could be still loads.
        old = config.load({"codex_model": ".local-model", "codex_effort": "_fast", "codex_recheck_effort": "9"})["reviewer"]
        self.assertEqual((old["model"], old["effort"], old["recheck_effort"]), (".local-model", "_fast", "9"))

    def test_the_first_run_picks_the_roles_from_the_agents_found(self):
        def picked(*found):
            chosen = config.first_roles(found)
            return chosen and (chosen["worker"]["agent"], chosen["reviewer"]["agent"])
        # Two agents: one works, the other reviews; Claude and Codex keep the pairing the deck has always had.
        self.assertEqual(picked("claude", "codex"), ("claude", "codex"))
        self.assertEqual(picked("claude", "copilot"), ("claude", "copilot"))
        self.assertEqual(picked("codex", "copilot"), ("copilot", "codex"))
        # Three: the same pairing as Claude and Codex.
        self.assertEqual(picked("copilot", "codex", "claude"), ("claude", "codex"))
        # One agent that can work takes both roles; Codex alone cannot work, so nothing is chosen, nor with none.
        self.assertEqual(picked("claude"), ("claude", "claude"))
        self.assertEqual(picked("copilot"), ("copilot", "copilot"))
        self.assertEqual((picked("codex"), picked()), ({}, {}))

    def test_init_writes_the_roles_it_is_given_and_one_agent_reviews_on_the_workers_model(self):
        path, written = config.init(roles=config.first_roles(["copilot"]))
        self.assertTrue(written)
        parsed = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((parsed["worker"], parsed["reviewer"]), ({"agent": "copilot"}, {"agent": "copilot"}))
        loaded = config.load()
        # The reviewer runs the model and effort the worker runs, so it is at least as capable.
        self.assertEqual(({key: loaded["reviewer"][key] for key in ("agent", "model", "effort")}, loaded["worker"]["model"]),
                         (loaded["worker"], ""))
        # A file that is there already is left as it is.
        self.assertEqual(config.init(roles=config.first_roles(["claude", "codex"])), (path, False))
        self.assertEqual(config.load()["worker"]["agent"], "copilot")

    def test_init_waits_for_a_first_config_set_rather_than_report_a_file_the_set_replaces(self):
        # An init that starts while the first config set holds config.lock, about to write config.toml, waits
        # for it: it then finds the file there, rather than write one the set replaces with its own.
        racing = []

        def change(raw):
            racing.append(threading.Thread(target=lambda: racing.append(config.init(port=9123))))
            racing[0].start()
            racing[0].join(0.5)
            raw["max_parallel"] = 2
        config.rewrite(change)
        racing[0].join(10)
        path, written = racing[1]
        saved = tomllib.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((written, saved.get("max_parallel"), saved.get("port")), (False, 2, None))

    def test_config_set_keeps_unknown_tables_and_the_file_it_replaces(self):
        original = ('# my notes\nmax_parallel = 4\nshiny = { a = 1 }\n\n[projects.demo]\npath = "~/demo"\nissues = true\n'
                    'workflows = { research = "research-section" }\n\n[tool.mine]\n# keep this comment\nx = [1, 2]\n'
                    'when = 2026-11-23\n\n[[servers]]\nname = "a"\n')
        self.write_config(original)
        config.set_value("deck", "stage_minutes", 45)
        written = (config.HOME / "config.toml").read_text(encoding="utf-8")
        self.assertEqual((config.HOME / "config.toml.bak").read_text(encoding="utf-8"), original)
        self.assertTrue(private(config.HOME / "config.toml"))
        self.assertTrue(private(config.HOME / "config.toml.bak"))
        self.assertIn("[tool.mine]\n# keep this comment\nx = [1, 2]\nwhen = 2026-11-23", written)  # its own table: as written
        self.assertIn("[[servers]]", written)
        self.assertNotIn("# my notes", written)  # free comments are not kept
        parsed = tomllib.loads(written)
        self.assertEqual((parsed["shiny"], parsed["max_parallel"], parsed["stage_minutes"], parsed["tool"], parsed["servers"]),
                         ({"a": 1}, 4, 45, {"mine": {"x": [1, 2], "when": date(2026, 11, 23)}}, [{"name": "a"}]))
        self.assertNotIn("issues", parsed["projects"]["demo"])  # retired, and dropped on the next write
        self.assertEqual(parsed["projects"]["demo"]["workflows"], {"research": "research-section"})
        # A file that is not TOML is never rewritten.
        self.write_config("max_parallel = = 3\n")
        with self.assertRaisesRegex(ValueError, "not valid TOML"):
            config.set_value("deck", "stage_minutes", 45)
        self.assertEqual((config.HOME / "config.toml").read_text(encoding="utf-8"), "max_parallel = = 3\n")
        # Nor one whose foreign table could not be kept as it was: here a [section] inside a multi-line string.
        self.write_config('[tool]\nnote = """\n[projects.x]\n"""\n')
        with self.assertRaisesRegex(ValueError, "without changing what it says"):
            config.set_value("deck", "stage_minutes", 45)

    def write_task(self, number, **fields):
        """A task the deck keeps, as its task.json: only the fields config reads."""
        folder = config.HOME / "tasks" / str(number)
        folder.mkdir(parents=True, exist_ok=True)
        task = {"id": number, "project": "demo", "state": "queued"} | fields
        (folder / "task.json").write_text(json.dumps(task), encoding="utf-8")

    def test_remove_project_drops_its_block_unless_a_task_still_works_in_it(self):
        self.write_config('[projects.demo]\npath = "~/demo"\n\n[projects.other]\npath = "~/other"\ntest = "make"\n')
        self.write_task(1)
        with self.assertRaisesRegex(ValueError, "Project demo has unfinished task #1; finish or reject it first"):
            config.remove_project("demo")
        config.remove_project("other")
        self.assertEqual(list(config.load()["projects"]), ["demo"])
        self.write_task(1, state="rejected")
        config.remove_project("demo")
        self.assertEqual(config.load()["projects"], {})
        for name in ("demo", "../x", None):
            with self.assertRaisesRegex(ValueError, "There is no project named"):
                config.remove_project(name)

    def test_a_merged_task_whose_tickets_wait_to_be_unblocked_keeps_its_project_and_checkout(self):
        self.write_config(f'[projects.demo]\npath = {config.toml_string(str(self.repo))}\n')
        self.write_task(1, state="merged", unblock="pending")
        with self.assertRaisesRegex(ValueError, "Project demo has unfinished task #1"):
            config.remove_project("demo")  # its tickets still wait to be unblocked
        # Moving the checkout is refused while a task works in the old one.
        with self.assertRaisesRegex(ValueError, "before moving its checkout"):
            config.set_value("project", "path", "/elsewhere", project="demo")
        self.write_task(1, state="merged", unblock="done")
        config.set_value("project", "path", "/elsewhere", project="demo")
        self.assertEqual(config.read()["projects"]["demo"]["path"], "/elsewhere")

    def test_a_config_of_the_wrong_shape_is_refused_with_its_reason(self):
        self.write_config('projects = ["demo"]\n')
        with self.assertRaisesRegex(ValueError, r"projects is a table of \[projects.<name>\] blocks"):
            config.load()
        with self.assertRaisesRegex(ValueError, "fix it by hand first"):
            config.set_value("deck", "max_parallel", 4)
        self.assertEqual(config.get()["problems"], ["projects is a table of [projects.<name>] blocks"])
        self.write_config('board_status = "Done"\n')
        self.assertEqual(config.get()["problems"], ["board_status is a table"])

    def test_the_lock_makes_a_second_writer_wait(self):
        held, order = threading.Event(), []

        def first():
            with config.locked():
                held.set()
                time.sleep(0.3)
                order.append("first")
        thread = threading.Thread(target=first)
        thread.start()
        self.assertTrue(held.wait(10))
        with config.locked():
            order.append("second")
        thread.join(10)
        self.assertEqual(order, ["first", "second"])
        self.assertTrue(private(config.HOME / "config.lock"))

    def test_a_private_file_is_never_written_through_a_link(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        target = Path(self.temp.name) / "elsewhere"
        target.write_text("keep me", encoding="utf-8")
        link = config.HOME / "config.toml"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            config.write_private(link, "x = 1\n")
        config.write_private(link, "x = 1\n", replace=True)  # replaces the link itself, in one step
        self.assertEqual((target.read_text(encoding="utf-8"), link.is_symlink()), ("keep me", False))
        self.assertTrue(private(link))

    def test_a_replacement_is_written_to_a_file_made_now_never_to_a_temporary_one_there_before(self):
        config.HOME.mkdir(parents=True, exist_ok=True)
        path = config.HOME / "token.hash"
        stale = config.HOME / f"token.hash.{os.getpid()}.tmp"
        stale.write_text("old", encoding="utf-8")
        stale.chmod(0o644)
        os.link(stale, config.HOME / "held")  # as one who has it open would go on reading it
        config.write_private(path, "secret", replace=True)
        self.assertEqual((config.HOME / "held").read_text(encoding="utf-8"), "old")
        self.assertEqual(path.read_text(encoding="utf-8"), "secret")
        self.assertTrue(private(path))
