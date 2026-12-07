"""The reviewer interface: which reviewer a project's role picks, and a stand-in reviewer driving the review
and revision rounds through it the way Codex does. Claude and gh are faked; git runs for real."""

import importlib.util
import unittest

if importlib.util.find_spec("deck.reviewers") is None:
    raise unittest.SkipTest("deck/reviewers.py is not here yet")

import json
from pathlib import Path
from unittest.mock import patch

from support import ProjectTest

from deck import config, reviewers, tasks


class Double:
    """A reviewer that writes its findings at once, one verdict per review, and records what it was asked."""

    name = "double"

    def __init__(self, *verdicts):
        self.verdicts, self.started, self.held = list(verdicts), [], None

    def hold(self, cap):
        return self.held

    def start(self, cwd, result, prompt, settings, recheck=False, timeout=None, pass_env=()):
        self.started.append({"cwd": cwd, "prompt": prompt, "settings": settings, "recheck": recheck,
                             "timeout": timeout, "pass_env": list(pass_env)})
        verdict = self.verdicts.pop(0) if self.verdicts else "APPROVED"
        findings = [] if verdict == "APPROVED" else [{
            "severity": "critical", "file": "a.txt", "line": 1, "claim": "Off by one", "why_it_matters": "Breaks",
            "fix": "Count from zero"}]
        result.write_text(json.dumps({"verdict": verdict, "summary": "Read it.", "findings": findings}),
                          encoding="utf-8")


class ReviewersTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.double = Double()
        patcher = patch.dict(reviewers.REVIEWERS, {"double": self.double})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.cfg["projects"]["demo"]["reviewer"] = {"agent": "double", "model": "m1", "effort": "high",
                                                    "recheck_effort": "low"}

    def to_review(self):
        """A dev task whose first round has run its tests and started its review."""
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        task, = self.tick()
        self.edit(task, "one\n")
        return self.tick_until(task, "reviewing")

    def tick_until(self, task, state, ticks=5):
        """Tick until the task reaches `state`, failing with where it stopped, and why it waits, after `ticks`
        passes: a task that skips `state`, or is held short of it, never reaches it."""
        for _ in range(ticks):
            if task["state"] == state:
                return task
            task, = self.tick("done")
        said = {key: task[key] for key in tasks.SAID if task.get(key)}
        self.assertEqual(task["state"], state, f"still {task['state']} after {ticks} ticks: {said}")
        return task

    def test_a_role_picks_its_reviewer_and_codex_reviews_for_an_agent_with_none_yet(self):
        project = config.PROJECT | {"reviewer": {"agent": "codex", "model": "gpt-6.2-sol"}}
        self.assertEqual(reviewers.chosen(project), (reviewers.REVIEWERS["codex"], project["reviewer"]))
        self.assertEqual(reviewers.chosen(self.cfg["projects"]["demo"]),
                         (self.double, self.cfg["projects"]["demo"]["reviewer"]))
        # The deck has no reviewer on Copilot yet: Codex reviews, on its own defaults, since gpt-6.2-sol names
        # no Copilot model the owner meant for Codex.
        project["reviewer"]["agent"] = "copilot"
        self.assertEqual(reviewers.chosen(project), (reviewers.REVIEWERS["codex"], {}))

    def test_a_stand_in_reviewer_drives_a_revision_round(self):
        self.cfg["review_rounds"] = 3
        self.cfg["projects"]["demo"]["pass_env"] = ["NODE_OPTIONS"]
        self.double.verdicts = ["REVISE"]
        task = self.to_review()
        first, = self.double.started
        self.assertEqual((first["recheck"], first["settings"]["model"], first["cwd"], first["pass_env"], first["timeout"]),
                         (False, "m1", tasks.work(task), ["NODE_OPTIONS"], self.cfg["codex_timeout_minutes"] * 60))
        self.assertIn("Goal: give an independent review", first["prompt"])
        task, = self.tick("done")  # REVISE: round 2 starts on the findings
        self.assertEqual((task["state"], task["round"], task["review"]["verdict"]), ("working", 2, "REVISE"))
        self.assertIn("Off by one", self.fake.launched[1]["prompt"])
        reviewed = task["reviewed"]["head"]
        self.edit(task, "two\n")
        task = self.tick_until(task, "ready")
        _, again = self.double.started
        self.assertEqual(again["recheck"], True)  # it checks the fix against its own findings
        for words in ("Goal: check a revision", f"git diff {reviewed} {task['head']}", "Off by one"):
            self.assertIn(words, again["prompt"], words)
        self.assertEqual((task["round"], task["review"]["verdict"], self.fake.review_args), (2, "APPROVED", []))

    def test_a_review_waits_while_its_reviewer_holds_it(self):
        self.double.held = "double window 90%"
        task = self.to_review()
        self.assertEqual((task["review_hold"], self.double.started), ("double window 90%", []))
        self.double.held = None
        task, = self.tick("done")
        self.assertEqual((task["state"], "review_hold" in task, len(self.double.started)), ("reviewing", False, 1))
        task, = self.tick("done")
        self.assertEqual(task["state"], "ready")

    def test_codex_reviews_with_its_model_and_its_recheck_effort(self):
        codex, settings = reviewers.REVIEWERS["codex"], {"model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "low"}
        result = Path(self.temp.name) / "review.json"
        codex.start(self.repo, result, "Review", settings, timeout=60, pass_env=["NODE_OPTIONS"])
        codex.start(self.repo, result, "Check", settings, recheck=True, timeout=60)
        codex.start(self.repo, result, "Check", {"effort": "high"}, recheck=True, timeout=60)
        self.assertEqual(self.fake.review_args, [("gpt-6.2-sol", "high"), ("gpt-6.2-sol", "low"), ("", "high")])
        self.assertEqual((self.fake.review_env, self.fake.reviews), ([["NODE_OPTIONS"], [], []], ["Review", "Check", "Check"]))
        self.assertEqual(codex.hold(75), None)


if __name__ == "__main__":
    unittest.main()
