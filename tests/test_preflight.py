"""A project's setup before its first task: Claude Code trusts its folders, and its issues repository has the
deck's labels. doctor lists each gap with one fix, and a task's first start holds on it with the same sentence."""

import json
import unittest
from unittest.mock import patch

from support import ProjectTest

from deck import preflight, tasks, tools


class PreflightTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.widgets()
        self.shared = self.repo.parent / "shared"
        self.shared.mkdir()

    def failing(self):
        return [item for item in preflight.checks(self.cfg, "widgets") if not item["ok"]]

    def test_an_untrusted_add_dirs_folder_and_a_missing_label_each_give_one_failed_check_naming_its_fix(self):
        self.cfg["projects"]["widgets"]["add_dirs"] = [str(self.shared)]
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

    def test_create_labels_creates_only_the_missing_ones(self):
        for name in ("parked", "kind:spike"):
            self.fake.repo_labels.remove(name)
        self.assertEqual(preflight.create_labels(self.cfg, "widgets"), ("acme/widgets", ["parked", "kind:spike"]))
        created = [call[-1] for call in self.fake.gh if call[:2] == ["label", "create"]]
        self.assertEqual(created, ["parked", "kind:spike"])
        self.assertEqual(preflight.create_labels(self.cfg, "widgets"), ("acme/widgets", []))
        with self.assertRaisesRegex(ValueError, "has no GitHub repository"):
            preflight.create_labels(self.cfg, "demo")

    def test_the_first_start_holds_on_each_gap_and_starts_once_both_are_fixed(self):
        self.trust(self.shared)
        self.fake.repo_labels.remove("ready-for-agent")
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        task = self.tick()[0]
        self.assertEqual(task["state"], "held")
        self.assertTrue(task["reason"].startswith(preflight.untrusted(self.repo) + " Fix it with Trust folder"))
        self.assertNotIn("worktree", task)
        self.assertEqual(self.fake.launched, [])
        self.trust(self.repo)
        tasks.retry(self.cfg, task)
        self.assertIn("lacks the label ready-for-agent", self.tick()[0]["reason"])
        preflight.create_labels(self.cfg, "widgets")
        self.assertEqual(self.failing(), [])
        tasks.retry(self.cfg, tasks.get(task["id"]))
        self.assertEqual((self.tick()[0]["state"], len(self.fake.launched)), ("working", 1))

    def test_an_unreadable_trust_record_passes_the_check_and_a_refused_start_names_the_folder(self):
        self.trust_record.write_text("not json", encoding="utf-8")
        trust = preflight.checks(self.cfg, "widgets")[0]
        self.assertTrue(trust["ok"])
        self.assertIn("could not be read", trust["detail"])
        tasks.add(self.cfg, "widgets", "dev", "Make a.txt", "Create a.txt")
        with patch("deck.tools.launch", side_effect=tools.Hold("`claude --bg` failed: trust this folder first")):
            reason = self.tick()[0]["reason"]
        self.assertIn(f"could not read whether it trusts {self.repo}", reason)
        self.assertTrue(reason.endswith("trust this folder first"))

    def test_trust_in_a_folder_covers_the_folders_inside_it(self):
        self.assertTrue(preflight.trusted(self.shared / "deeper", {self.repo.parent}))
        self.assertFalse(preflight.trusted(self.repo.parent, {self.repo}))
        self.trust_record.write_text(json.dumps({"projects": {str(self.repo): {"hasTrustDialogAccepted": False}}}),
                                     encoding="utf-8")
        self.assertEqual(preflight.accepted(), set())


if __name__ == "__main__":
    unittest.main()
