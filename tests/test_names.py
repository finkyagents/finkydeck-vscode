"""UI text and prompts name an agent only through the label its backend gives it, so a role that runs on
another agent is named for that agent: no agent's name is written into the task loop's or the web
interface's strings, and what they show is the task's own worker and reviewer."""

import ast
import re
import unittest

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
        approved, revise = {"verdict": "APPROVED"}, {"verdict": "REVISE"}
        self.assertEqual(web.status(on | {"state": "ready", "review": approved}), ("good", "Ready to accept, Copilot approved"))
        self.assertEqual(web.status(on | {"state": "ready", "review": revise}),
                         ("warn", "Yours to judge: Copilot still asks for changes"))
        self.assertEqual(tasks.state_label(on | {"state": "answered"}), "Copilot replied")
        # A task saved before tasks named their reviewer was reviewed by the deck's first reviewer.
        self.assertEqual(tasks.state_label({"state": "reviewing"}), "Codex reviewing")
        self.assertIn("Runs on Copilot's default model at high effort", web.notes(on | {"state": "working", "effort": "high"}))

    def test_the_brief_and_a_revision_note_name_the_projects_reviewer(self):
        self.assertIn("a review command: Copilot reviews the branch once you finish", tasks.built_in({"reviewer": {"agent": "copilot"}}))
        self.assertNotIn("reviews the branch", tasks.built_in({"reviewer": {"agent": ""}}))
        note = tasks.findings_note([], {"reviewer": "claude"})
        self.assertIn("Claude reviewed your earlier work", note)
        self.assertIn(f"end it with `{tasks.ANSWERS}`", note)
        self.assertIsNone(NAMES.search(tasks.ANSWERS))

    def test_limits_name_their_sources_and_the_agents_whose_usage_is_not_reported(self):
        cfg = config.DEFAULTS | {"projects": {"a": {"worker": {"agent": "copilot"}, "reviewer": {"agent": "codex"}},
                                              "b": {"worker": {"agent": "claude"}, "reviewer": {"agent": ""}}}}
        view = web.limits_view(cfg)
        self.assertEqual(view["labels"], {"claude": "Claude", "codex": "Codex"})
        self.assertEqual(view["unreported"], {"copilot": "Copilot"})


if __name__ == "__main__":
    unittest.main()
