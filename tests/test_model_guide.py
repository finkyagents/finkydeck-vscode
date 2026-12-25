"""What the guides say about models and effort, against what the deck asks an agent for: the worked example in
docs/settings.md is loaded as config.toml and read by the deck, line by line and row by row."""

import json
import re
import tomllib
import unittest

from support import ProjectTest
from test_docs import read, section
from test_guide import rows

from deck import attempts, config, copilot, reviewers, tasks, workers

EXAMPLE = "A worked example"
EMPTY = "Empty is not unset"
SWITCH = "When a role's agent changes"
REVIEW = "What the reviewer runs on"
NAMES = "An alias or a full ID"
EVIDENCE = "Asked for is not what ran"
KINDS = {"development": "dev", "research": "research"}


def said(heading, path="docs/settings.md"):
    """The text under a heading, its line breaks as spaces."""
    return " ".join(section(read(path), heading).split())


def table(heading):
    return rows(section(read("docs/settings.md"), heading))


def bare(cell):
    return cell.replace("`", "")


class ModelGuideTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.example, = re.findall(r"```toml\n(.*?)```", section(read("docs/settings.md"), EXAMPLE), re.DOTALL)

    def asked(self, text, kind="dev", **task):
        """What the deck asks the worker for, with where from, under a config.toml of `text`."""
        raw = tomllib.loads(text)
        raw["projects"]["widget"]["path"] = str(self.repo)
        self.cfg = config.load(raw)
        return tasks.asked_for(self.cfg, {"kind": kind, "project": "widget", "prompt": "p", "worker": "claude"} | task)

    def changed(self, *lines):
        """The example with `lines` in its project, each in place of the line that sets the same key."""
        kept = [line for line in self.example.splitlines() if "[projects" in line or "path" in line]
        top = self.example.partition("[projects")[0]
        return "\n".join([top, *kept, *lines])

    def test_each_session_of_the_example_runs_on_what_its_table_says(self):
        found = [row for row in table(EXAMPLE) if len(row) == 3]
        self.assertGreaterEqual(len(found), 4)
        for session, model, effort in found:
            kind = next(name for word, name in KINDS.items() if word in session.lower())
            round_ = 2 if "revision" in session.lower() else 1
            with self.subTest(session=session):
                got = self.asked(self.example, kind, round=round_)
                self.assertEqual([f"{value} from {source}" for value, source in got], [bare(model), bare(effort)])

    def test_each_line_taken_out_of_the_example_leaves_the_next_one(self):
        """Claude revision override, stage override, project worker, deck worker, then the CLI's own default."""
        steps, text = [row for row in table(EXAMPLE) if len(row) == 2], self.example
        self.assertEqual([bare(row[0]) for row in steps],
                         ["nothing", "models.revise", "models.dev", "the project's worker.model", "the deck's worker.model"])
        project = text.index("[projects")
        for taken, model in steps:
            key = bare(taken).split()[-1]
            if key != "nothing":
                at = text.index(f"{key} =", project if "deck's" not in taken else 0)
                text = text[:at] + text[text.index("\n", at) + 1:]
                project = text.index("[projects")
            with self.subTest(taken=taken):
                (value, _), _ = self.asked(text, round=2)
                self.assertEqual(value or "Claude Code's own default", bare(model))

    def test_empty_and_unset_do_what_the_table_says(self):
        found = table(EMPTY)
        self.assertGreaterEqual(len(found), 5)
        for lines, model, _ in found:
            with self.subTest(lines=lines):
                (value, _), _ = self.asked(self.changed(*re.findall(r"`([^`]+)`", lines)))
                self.assertEqual(value or "the agent's own default", bare(model))

    def test_a_changed_agent_drops_the_model_and_keeps_the_effort_as_the_guide_says(self):
        self.write_config('worker.model = "opus"\nworker.effort = "high"\n[projects.widget]\n'
                          f"path = {json.dumps(str(self.repo))}\nmodels.dev = \"haiku\"\n")
        config.set_value("deck", "worker.agent", "copilot")
        raw = config.read()
        self.assertEqual(raw["worker"], {"agent": "copilot", "effort": "high"})
        self.assertEqual(raw["projects"]["widget"]["models"], {"dev": "haiku"})  # kept, and not used on Copilot
        self.assertEqual(tasks.profile(config.load(), {"kind": "dev", "project": "widget", "prompt": "p"}), ("", "high"))
        text = said(SWITCH)
        for words in ("clears that role's model", "The effort stays", "An edit by hand clears nothing",
                      "`models.*` and `efforts.*` name Claude's"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_a_recheck_takes_its_own_effort_and_the_review_s_model(self):
        settings = {"model": "m", "effort": "high", "recheck_effort": "medium"}
        self.assertEqual((reviewers.effort_of(settings, False), reviewers.effort_of(settings, True)), ("high", "medium"))
        self.assertEqual(reviewers.effort_of(settings | {"recheck_effort": ""}, True), "high")
        # A project that raises its effort alone still rechecks at the deck's recheck_effort.
        got = config.load({"reviewer": settings, "projects": {"widget": {"path": str(self.repo), "reviewer": {"effort": "max"}}}})
        self.assertEqual(got["projects"]["widget"]["reviewer"]["recheck_effort"], "medium")
        text = said(REVIEW)
        for words in ("`reviewer.recheck_effort`", "There is no recheck model", "still rechecks at the deck's", "the worker's model",
                      "`models.*` never reach a reviewer that names its own model or runs on another agent"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_deck_takes_an_alias_a_full_id_and_a_name_no_agent_has(self):
        text = said(NAMES)
        for name in ("opus", "claude-opus-5-5", "opsu"):
            with self.subTest(name=name):
                self.assertIn(f"`{name}`", text)
                config.check(config.setting("project", "models.dev"), name)
                config.check(config.setting("project", "worker.model"), name)
        for words in ("https://code.claude.com/docs/en/model-config", "`/model`", "does not check"):
            self.assertIn(words, text)

    def test_the_guide_says_when_what_ran_stays_unknown(self):
        text = said(EVIDENCE)
        for words in ("**Attempts**", "`Requested`", "`Source`", "`Observed`", "`Helpers`", "`unknown`", "Every Codex review",
                      "(api.md#attempts)"):
            with self.subTest(words=words):
                self.assertIn(words, text)
        self.asked(self.example)
        task = {"project": "widget", "round": 1, "state": "ready"}
        attempts.begin(task, "worker", "claude", "dev", ("opus", "models.dev"), ("", ""))
        attempts.note(task["attempts"][0], {"main": [{"model": "claude-opus-5-5", "effort": ""}],
                                            "helpers": [{"role": "Explore", "ran": [{"model": "claude-haiku-5-5", "effort": ""}], "sessions": 1}]})
        for label, _ in attempts.facts(task, task["attempts"][0]):
            with self.subTest(label=label):
                self.assertIn(f"`{label}`", text)

    def test_an_empty_reviewer_value_does_what_its_table_says(self):
        found = [row for row in table(REVIEW) if len(row) == 4]
        self.assertGreaterEqual(len(found), 6)
        deck = ('worker.model = "opus"\nreviewer.agent = "claude"\nreviewer.model = "sonnet"\nreviewer.effort = "high"\n'
                'reviewer.recheck_effort = "medium"\n[projects.widget]\npath = "p"')
        for lines, *told in found:
            with self.subTest(lines=lines):
                self.asked("\n".join([deck, *re.findall(r"`([^`]+)`", lines)]))
                role = self.cfg["projects"]["widget"]["reviewer"]
                got = ["no review"] * 3
                if role["agent"]:
                    task = {"kind": "dev", "project": "widget", "prompt": "p", "worker": "claude"}
                    settings, _ = tasks.worker_model(self.cfg, task, role["agent"], role)
                    got = [settings.get("model") or "the agent's own default",
                           *(reviewers.effort_of(settings, recheck) or "the model's default" for recheck in (False, True))]
                self.assertEqual(got, [bare(cell) for cell in told])
        self.assertIn("(#what-the-reviewer-runs-on)", said(EMPTY))
        self.assertIn('`reviewer.agent = "codex"`', [lines for lines, *_ in found])  # the agent alone, no model line
        self.assertIn("does not take the deck's `reviewer.model`", said(REVIEW))
        row, = [row for row in table("Roles") if row[0] == "`reviewer.model`"]
        for words in ("on the worker's own agent", "the worker's model", "(#what-the-reviewer-runs-on)"):
            with self.subTest(words=words):
                self.assertIn(words, row[2])
        start = " ".join(section(read("docs/getting-started.md"), "Before you start").split())
        self.assertIn("a reviewer on the worker's agent takes the worker's model", start)

    def stage_task(self, stage, **task):
        cfg = self.cfg | {"projects": {"demo": self.cfg["projects"]["demo"] | {"workflows": dict.fromkeys(config.WORKFLOWS, "pack")}}}
        task = {"id": 1, "project": "demo", "kind": stage, "title": "T", "prompt": "p", "branch": "deck/1", "round": 1,
                "spec_path": "s.md"} | task
        return tasks.brief(cfg, task, skill="pack")

    def test_only_the_sessions_the_guide_names_have_their_skill_typed(self):
        """Claude Code takes a skill's own model only when the skill is typed, so the guide says for which sessions it is."""
        text = said("Models in skills and subagents", "docs/workflows.md")
        typed = [stage for stage in ("research", "dev", "spec", "decision") if self.stage_task(stage).startswith("/pack")]
        self.assertEqual(typed, ["spec"])
        self.assertFalse(self.stage_task("spec", round=2).startswith("/"))
        for round_ in (1, 2):
            self.assertEqual(self.stage_task("command", prompt="/build-it now", round=round_), "/pack now")  # tickets
        own = {"id": 1, "project": "demo", "kind": "command", "prompt": "/build-it now", "round": 1}
        self.assertEqual(tasks.brief(self.cfg, own), "/build-it now")
        for words in ("a spec's first round", "a `tickets` command", "a command of your own that starts with a slash",
                      "A spec's revision round does not type it", "When Claude runs the skill, the session keeps its model",
                      "`efforts.dev`", ".claude/agents/", "(settings.md#which-model-and-effort-runs)"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_the_guide_says_what_else_can_change_a_skill_s_or_a_subagent_s_model(self):
        text = said("Models in skills and subagents", "docs/workflows.md")
        self.assertEqual(config.PROJECT["permission_mode"], "auto")
        for words in ("in plan mode, in auto mode", "the deck's default `permission_mode`", "model restrictions",
                      "`CLAUDE_CODE_EFFORT_LEVEL`", "`CLAUDE_CODE_SUBAGENT_MODEL`", "`CLAUDE_CODE_SUBAGENT_MODEL_FORCE`",
                      "`availableModels`", "For a custom Claude Code subagent",
                      "does not change the model of the built-in Explore and Plan"):
            with self.subTest(words=words):
                self.assertIn(words, text)

    def test_a_copilot_worker_takes_its_role_alone(self):
        self.assertIsInstance(workers.named("copilot"), copilot.Copilot)
        got = self.asked(self.changed('worker.agent = "copilot"', 'worker.model = "m"', 'models.dev = "opus"', 'efforts.dev = "max"'))
        self.assertEqual(got, (("m", "worker.model"), ("high", "worker.effort")))


if __name__ == "__main__":
    unittest.main()
