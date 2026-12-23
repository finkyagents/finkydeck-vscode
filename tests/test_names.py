"""UI text and prompts name an agent only through the label its backend gives it, so a role that runs on
another agent is named for that agent: no agent's name is written into the task loop's or the web
interface's strings, and what they show is the task's own worker and reviewer."""

import ast
import re
import unittest
from unittest.mock import patch

from support import ROOT

from deck import config, tasks, web, workers

NAMES = re.compile(r"\b(Claude|Codex|Copilot)\b")


def strings(path):
    """Every string literal in a Python file but its docstrings, with its line: f-string parts included."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    docs = {id(node.body[0].value) for node in ast.walk(tree)
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
            and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    return [(node.lineno, node.value) for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docs]


class AgentNames(unittest.TestCase):
    def test_no_agent_is_named_in_the_strings_of_the_task_loop_or_the_web_interface(self):
        for name in ("tasks.py", "web.py"):
            named = [(line, text) for line, text in strings(ROOT / "deck" / name) if NAMES.search(text)]
            self.assertEqual(named, [], name)

    def test_each_agent_has_its_label_in_the_backend(self):
        self.assertEqual([workers.label(name) for name in ("claude", "codex", "copilot")], ["Claude", "Codex", "Copilot"])
        self.assertEqual((workers.WORKERS["claude"].label, workers.WORKERS["copilot"].label), ("Claude", "Copilot"))

    def test_a_tasks_status_names_its_own_worker_and_reviewer(self):
        on = {"kind": "dev", "worker": "copilot", "reviewer": "copilot", "round": 1}
        self.assertEqual(web.status(on | {"state": "answered"}), ("good", "Copilot replied"))
        self.assertEqual(web.status(on | {"state": "working", "waiting": "a question"}), ("warn", "Copilot needs your answer"))
        self.assertEqual(web.status(on | {"state": "reviewing"}), ("active", "Copilot reviewing"))
        self.assertEqual(web.status(on | {"state": "reviewing", "review_hold": "no free slot"}),
                         ("warn", "Copilot review waits: no free slot"))
        approved, revise = {"verdict": "APPROVED", "reviewer": "copilot"}, {"verdict": "REVISE", "reviewer": "copilot"}
        self.assertEqual(web.status(on | {"state": "ready", "review": approved}), ("good", "Ready to accept, Copilot approved"))
        self.assertEqual(web.status(on | {"state": "ready", "review": revise}),
                         ("warn", "Yours to judge: Copilot still asks for changes"))
        self.assertEqual(tasks.state_label(on | {"state": "answered"}), "Copilot replied")
        self.assertIn("Requested Copilot's default model at high effort; what it ran on was not recorded", web.notes(on | {"state": "working", "effort": "high"}))

    def test_the_brief_and_a_revision_note_name_the_projects_reviewer(self):
        self.assertIn("a review command: Copilot reviews the branch once you finish", tasks.built_in({"reviewer": {"agent": "copilot"}}))
        self.assertNotIn("reviews the branch", tasks.built_in({"reviewer": {"agent": ""}}))
        note = tasks.findings_note([], {"reviewer": "copilot", "review": {"verdict": "REVISE", "reviewer": "claude"}})
        self.assertIn("Claude reviewed your earlier work", note)
        self.assertIn(f"end it with `{tasks.ANSWERS}`", note)
        self.assertIsNone(NAMES.search(tasks.ANSWERS))

    def test_a_revision_note_names_no_agent_for_the_next_review(self):
        # The next review runs on the reviewer the project names then, which may not be the one that gave the findings.
        note = tasks.findings_note([], {"reviewer": "claude", "review": {"verdict": "REVISE", "reviewer": "claude"}})
        self.assertIn("Claude reviewed your earlier work", note)
        self.assertNotIn("Claude then checks", note)
        self.assertIn("The reviewer then checks the revision", note)
        with patch("deck.tasks.reviewed_before", return_value=("abc", [{"claim": "Wrong"}])):
            kept = tasks.kept_answers({}, {"reviewer": "claude", "round": 2})
        self.assertIn("The reviewer then checks this revision", kept)
        self.assertIsNone(NAMES.search(kept))

    def test_a_saved_verdict_names_the_reviewer_that_gave_it(self):
        # A new round may begin its review on another agent while the last round's verdict still shows.
        task = {"kind": "dev", "worker": "copilot", "reviewer": "copilot", "round": 2, "state": "ready",
                "review": {"verdict": "APPROVED", "reviewer": "claude"}}
        self.assertEqual(web.status(task), ("good", "Ready to accept, Claude approved"))
        self.assertEqual(tasks.agents_of(task), {"worker": "Copilot", "reviewer": "Copilot", "reviewed_by": "Claude"})

    def test_a_task_that_never_named_its_reviewer_is_shown_without_one(self):
        saved = {"kind": "dev", "round": 1, "review": {"verdict": "REVISE"}}
        self.assertEqual(tasks.agents_of(saved)["reviewer"], "")
        self.assertEqual(web.status(saved | {"state": "ready"}), ("warn", "Yours to judge: the reviewer still asks for changes"))
        self.assertEqual(web.status(saved | {"state": "ready", "review": {"verdict": "APPROVED"}}),
                         ("good", "Ready to accept, the reviewer approved"))
        self.assertEqual(tasks.state_label(saved | {"state": "reviewing"}), "Reviewing")
        self.assertEqual(web.status(saved | {"state": "reviewing", "review_hold": "no free slot"}), ("warn", "Review waits: no free slot"))
        self.assertIn("The reviewer reviewed your earlier work", tasks.findings_note([], saved))
        self.assertIsNone(NAMES.search(web.status(saved | {"state": "reviewing"})[1]))

    def test_the_settings_help_of_the_shared_review_controls_names_no_agent(self):
        # The Settings tab shows this help as it is; these controls hold for every reviewer.
        exported = {(item["scope"], item["key"]): item["help"] for item in config.schema_json()}
        for key in ("max_parallel", "review_rounds", "revise_on", "codex_timeout_minutes"):
            self.assertIsNone(NAMES.search(exported["deck", key]), key)
        self.assertIn("after a review or failed tests", exported["project", "models.revise"])

    def test_limits_name_their_sources_and_the_agents_whose_usage_is_not_reported(self):
        cfg = config.DEFAULTS | {"projects": {"a": {"worker": {"agent": "copilot"}, "reviewer": {"agent": "codex"}},
                                              "b": {"worker": {"agent": "claude"}, "reviewer": {"agent": ""}},
                                              "c": {"worker": {"agent": "claude"}, "reviewer": {"agent": "copilot"}}}}
        view = web.limits_view(cfg)
        self.assertEqual(view["labels"], {"claude": "Claude", "codex": "Codex"})
        self.assertEqual(view["unreported"], {"copilot": "Copilot"})


if __name__ == "__main__":
    unittest.main()
