"""Which model and effort each role runs at, layer by layer, and who reviews a task: the worker and the reviewer
take their settings apart from each other, and the deck's reviewer is the only one, whatever a skill says. The
agents are faked; the settings are read as config.toml gives them."""

import unittest

from support import ProjectTest

from deck import config, reviewers, tasks

STAGES = ("research", "dev", "spec", "decision")


class RoleDefaultsTest(ProjectTest):
    """A default changed in one layer reaches the roles and stages that inherit it, and no other."""

    def setUp(self):
        super().setUp()
        self.raw = {"worker": {"model": "opus", "effort": "high"},
                    "reviewer": {"model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "medium"}}
        self.project = {"path": str(self.repo)}

    def worker(self, kind="dev", **task):
        cfg = config.load(self.raw | {"projects": {"demo": self.project}})
        return tasks.profile(cfg, {"kind": kind, "project": "demo", "prompt": "p"} | task)

    def reviewer(self):
        """The reviewer's model, and its effort for a full review and for a recheck."""
        project = config.load(self.raw | {"projects": {"demo": self.project}})["projects"]["demo"]
        _, settings = reviewers.chosen(project)
        return settings["model"], reviewers.effort_of(settings, False), reviewers.effort_of(settings, True)

    def test_a_changed_deck_default_reaches_every_stage_and_revision_that_names_none(self):
        for model, effort in (("opus", "high"), ("sonnet", "low"), ("", "")):
            self.raw["worker"] = {"model": model, "effort": effort}
            for kind in STAGES:
                with self.subTest(model=model, kind=kind):
                    self.assertEqual((self.worker(kind), self.worker(kind, round=2)), ((model, effort),) * 2)

    def test_the_nearest_layer_wins_and_model_and_effort_fall_back_apart(self):
        self.project["worker"] = {"model": "sonnet"}  # the project names a model alone: the deck's effort stays
        self.assertEqual(self.worker(), ("sonnet", "high"))
        self.project |= {"models": {"dev": "claude-opus-5-5"}, "efforts": {"dev": "max"}}
        self.assertEqual((self.worker(), self.worker("research")), (("claude-opus-5-5", "max"), ("sonnet", "high")))
        self.assertEqual(self.worker(round=2), ("claude-opus-5-5", "max"))  # a revision takes its stage's
        self.project["models"]["revise"] = "haiku"
        self.assertEqual((self.worker(), self.worker(round=2)), (("claude-opus-5-5", "max"), ("haiku", "max")))
        self.assertEqual(self.worker("research", round=2), ("haiku", "high"))
        self.project["efforts"]["revise"] = "low"  # a revision's own effort wins over its stage's and the deck's
        self.assertEqual((self.worker(), self.worker(round=2)), (("claude-opus-5-5", "max"), ("haiku", "low")))
        self.assertEqual((self.worker("research"), self.worker("research", round=2)), (("sonnet", "high"), ("haiku", "low")))
        # A later round that merges the base or fixes a check is no revision, so it runs as its stage does.
        for special in ("resolving", "fixing"):
            self.assertEqual(self.worker(round=3, **{special: {"ref": "origin/main"}}), ("claude-opus-5-5", "max"), special)
        # The deck's default moves under all of it: only what still falls back to it follows.
        self.raw["worker"] = {"model": "fable", "effort": "low"}
        self.assertEqual((self.worker(), self.worker("research")), (("claude-opus-5-5", "max"), ("sonnet", "low")))

    def test_an_empty_role_is_the_agent_s_default_and_an_empty_stage_is_the_worker_s(self):
        self.project |= {"models": {"dev": "", "revise": ""}, "efforts": {"dev": "", "revise": ""}}
        self.assertEqual((self.worker(), self.worker(round=2)), (("opus", "high"),) * 2)
        self.project["worker"] = {"model": "", "effort": ""}  # set and empty, where unset would be the deck's
        self.assertEqual(self.worker(), ("", ""))

    def test_the_worker_and_the_reviewer_never_take_each_other_s_settings(self):
        worked, reviewed = ("opus", "high"), ("gpt-6.2-sol", "high", "medium")
        self.assertEqual((self.worker(), self.reviewer()), (worked, reviewed))
        self.raw["worker"] = {"model": "sonnet", "effort": "low"}
        self.project |= {"models": {"dev": "fable", "revise": "haiku"}, "efforts": {"dev": "max", "revise": "low"}}
        self.assertEqual(self.reviewer(), reviewed)
        worked = self.worker()
        self.raw["reviewer"] = {"model": "gpt-6.2-sol-mini", "effort": "low"}
        self.assertEqual((self.worker(), self.reviewer()), (worked, ("gpt-6.2-sol-mini", "low", "low")))
        self.project["reviewer"] = {"effort": "xhigh", "recheck_effort": "high"}
        self.assertEqual((self.worker(), self.reviewer()), (worked, ("gpt-6.2-sol-mini", "xhigh", "high")))


class ReviewOwnerTest(ProjectTest):
    """Each round of a task is reviewed once, by the reviewer the project names."""

    def reviewed_twice(self, task):
        """Take a queued dev task through a review that asks for a change and the recheck that passes it."""
        self.cfg["review_rounds"] = 2
        demo = self.cfg["projects"]["demo"]
        demo["reviewer"] = demo["reviewer"] | {"model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "low"}
        self.fake.verdicts = ["REVISE"]
        for text in ("one\n", "two\n"):
            task, = self.tick()
            self.edit(task, text)
            for _ in range(3):  # the session ends, its tests end, its review ends
                task, = self.tick("done")
        self.assertEqual((task["state"], task["round"], task["review"]["verdict"]), ("ready", 2, "APPROVED"))
        self.assertEqual((len(self.fake.launched), len(self.fake.reviews)), (2, 2))
        self.assertEqual(self.fake.review_args, [("gpt-6.2-sol", "high"), ("gpt-6.2-sol", "low")])
        return [" ".join(launch["prompt"].split()) for launch in self.fake.launched]

    def test_the_deck_s_own_brief_leaves_the_review_to_the_project_s_reviewer(self):
        first, again = self.reviewed_twice(tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt"))
        self.assertIn("Start no reviewer, neither a review subagent nor a review command: Codex reviews the branch", first)
        self.assertIn("Do only what the note at the end of this brief asks, and change nothing else", again)

    def test_a_skill_that_runs_a_reviewer_of_its_own_is_told_to_leave_it_out_in_each_round(self):
        self.skill(self.claude_skills, "build-it", "Then run `codex exec -m gpt-6.2-sol` and a review subagent on opus.\n")
        self.cfg["projects"]["demo"]["workflows"] = {"dev": "build-it"}
        first, again = self.reviewed_twice(tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt"))
        self.assertIn("the rules below replace the skill's steps for claiming or assigning the issue, writing to GitHub, "
                      "running a reviewer and landing the work. Apply them to every subagent you start.", first)
        self.assertIn("no review step and no reviewer subagents", again)
        self.assertIn("do not assign the issue, write to GitHub or run a reviewer", again)

    def test_a_guarded_ticket_run_from_its_card_is_reviewed_like_any_other(self):
        self.public()
        self.github.issue(5, "Add a file", "kind:implementation", "ready-for-agent", "guarded")
        content = self.github.items["PVTI_5"]["content"]
        card = {"type": "ISSUE", "number": 5, "title": content["title"], "state": "OPEN", "repo": "acme/widgets", "trusted": True,
                "labels": [label["name"] for label in content["labels"]["nodes"]], "assignees": [],
                "sub": {"total": 0, "completed": 0}}
        chosen = tasks.destinations(self.cfg, "acme/widgets", "dev")[0]
        first, _ = self.reviewed_twice(tasks.run_issue(self.cfg, card, "dev", me="me", destination=chosen))
        self.assertIn("Start no reviewer", first)


if __name__ == "__main__":
    unittest.main()
