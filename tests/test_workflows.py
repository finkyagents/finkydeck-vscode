"""deck workflows check: a folder of skills against the stage contract in docs/workflows.md. Each stage's skill
must be there, as <name>/SKILL.md with a frontmatter that describes it; a skill that lands work itself is warned of."""

import contextlib
import io
from pathlib import Path
from unittest.mock import patch

from support import DeckTest, command_line

from deck import config

cli = command_line()

SKILL = "---\nname: {name}\ndescription: Runs the {name} stage.\n---\n\nDo the work and commit it.\n"


class WorkflowsCheckTest(DeckTest):
    def setUp(self):
        super().setUp()
        self.pack = Path(self.temp.name) / "pack"
        for stage in config.WORKFLOWS:
            self.skill(stage)

    def skill(self, name, text=None):
        (self.pack / name).mkdir(parents=True, exist_ok=True)
        (self.pack / name / "SKILL.md").write_text(SKILL.format(name=name) if text is None else text, encoding="utf-8")

    def check(self, *args):
        """What `deck workflows check` prints, and its exit code."""
        out = io.StringIO()
        with (patch("sys.argv", ["deck", "workflows", "check", *args]), contextlib.redirect_stdout(out),
              self.assertRaises(SystemExit) as done):
            cli.main()
        return out.getvalue(), done.exception.code

    def lines(self, printed):
        """The printed rows by stage: the mark that opens each, the rest of it and the indented lines under it."""
        rows, stage = {}, ""
        for line in printed.splitlines():
            if line[:1] != " ":
                stage = line.split()[1].rstrip(":")
                rows[stage] = line
            else:
                rows[stage] += "\n" + line
        return rows

    def test_a_complete_folder_passes_with_a_row_per_stage(self):
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 0)
        rows = self.lines(printed)
        self.assertEqual(set(rows), set(config.WORKFLOWS))
        for stage in config.WORKFLOWS:
            self.assertTrue(rows[stage].startswith("ok   "), rows[stage])
            self.assertIn(f"{stage}/SKILL.md", rows[stage])
        self.assertFalse(config.HOME.exists())  # it reads the folder alone: no deck home is made for it

    def test_a_folder_with_a_missing_stage_fails_and_names_it(self):
        (self.pack / "spec" / "SKILL.md").unlink()
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 1)
        rows = self.lines(printed)
        self.assertTrue(rows["spec"].startswith("FIX  "), rows["spec"])
        self.assertIn(f"no spec/SKILL.md in {self.pack}", rows["spec"])
        self.assertTrue(rows["dev"].startswith("ok   "))

    def test_skill_names_a_stage_skill_by_another_name_or_leaves_the_stage_out(self):
        (self.pack / "dev").rename(self.pack / "build-it")
        self.skill("build-it")
        self.assertEqual(self.check(str(self.pack))[1], 1)
        printed, code = self.check(str(self.pack), "--skill", "dev=build-it", "--skill", "research=")
        self.assertEqual(code, 0, printed)
        rows = self.lines(printed)
        self.assertIn("build-it/SKILL.md", rows["dev"])
        self.assertTrue(rows["research"].startswith("-    "), rows["research"])
        self.assertIn("not checked", rows["research"])

    def test_a_skill_option_must_name_a_stage_and_a_skill_name_a_workflow_takes(self):
        for item in ("deploy=x", "dev", "dev=Build_It", "dev=../dev"):
            with self.subTest(item=item), self.assertRaises(ValueError):
                cli.stage_skills([item])

    def test_a_skill_needs_frontmatter_with_a_description_and_its_own_name(self):
        self.skill("research", "Research it.\n")
        self.skill("dev", "---\nname: dev\n---\nBuild it.\n")
        self.skill("spec", "---\nname: write-spec\ndescription: Writes a spec.\n---\nWrite it.\n")
        self.skill("decision", "---\ndescription: Brings the owner a brief.\n---\nAsk.\n")  # no name: the folder's
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 1)
        rows = self.lines(printed)
        self.assertIn("no frontmatter", rows["research"])
        self.assertIn("no description", rows["dev"])
        self.assertIn("names it write-spec", rows["spec"])
        self.assertTrue(rows["decision"].startswith("ok   "), rows["decision"])

    def test_a_description_needs_a_value_and_the_frontmatter_a_closing_line_of_its_own(self):
        self.skill("research", "---\nname: research\ndescription:\n---\nResearch it.\n")
        self.skill("dev", "---\nname: dev\ndescription: ''\n---\nBuild it.\n")
        self.skill("spec", "---\nname: spec\ndescription: Writes a spec.\n----\nWrite it.\n")
        self.skill("tickets", "---\nname: tickets\ndescription: Cuts tickets.\n---more\nCut them.\n")
        self.skill("decision", "---\nname: decision\ndescription: >\n  Brings the owner a brief.\n---\r\nAsk.\n")
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 1)
        rows = self.lines(printed)
        self.assertIn("no description", rows["research"])
        self.assertIn("no description", rows["dev"])
        self.assertIn("no frontmatter", rows["spec"])
        self.assertIn("no frontmatter", rows["tickets"])
        self.assertTrue(rows["decision"].startswith("ok   "), rows["decision"])  # a folded value is a description

    def test_a_comment_alone_or_a_plain_null_is_no_description(self):
        self.skill("research", "---\nname: research\ndescription: # TODO\n---\nResearch it.\n")
        self.skill("dev", "---\nname: dev\ndescription: null\n---\nBuild it.\n")
        self.skill("spec", "---\nname: spec\ndescription: ~ # unset\n---\nWrite it.\n")
        self.skill("tickets", "---\nname: tickets\ndescription: \"null\"\n---\nCut them.\n")
        self.skill("decision", "---\nname: decision\ndescription: |\n  # Brings the owner a brief\n---\nAsk.\n")
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 1)
        rows = self.lines(printed)
        for stage in ("research", "dev", "spec"):
            with self.subTest(stage=stage):
                self.assertIn("no description", rows[stage])
        self.assertTrue(rows["tickets"].startswith("ok   "), rows["tickets"])  # quoted, it is the word null
        self.assertTrue(rows["decision"].startswith("ok   "), rows["decision"])  # in a block, # is text

    def test_a_skill_that_lands_its_own_work_is_warned_of_and_passes(self):
        self.skill("dev", SKILL.format(name="dev") + "When done, run `git push -u origin HEAD` and `gh pr create`.\n")
        self.skill("tickets", SKILL.format(name="tickets") + "Create each ticket with `gh issue create`.\n")
        printed, code = self.check(str(self.pack))
        self.assertEqual(code, 0)
        rows = self.lines(printed)
        self.assertTrue(rows["dev"].startswith("WARN "), rows["dev"])
        self.assertIn("git push", rows["dev"])
        self.assertIn("gh pr create", rows["dev"])
        self.assertTrue(rows["tickets"].startswith("ok   "), rows["tickets"])  # it is sent no brief, and writes issues

    def test_an_unreadable_skill_fails(self):
        self.skill("tickets")
        (self.pack / "tickets" / "SKILL.md").write_bytes(b"---\xff\xfe\n")
        rows = self.lines(self.check(str(self.pack))[0])
        self.assertTrue(rows["tickets"].startswith("FIX  "), rows["tickets"])
        self.assertIn("cannot be read", rows["tickets"])

    def test_a_path_that_is_not_a_folder_is_refused(self):
        with self.assertRaisesRegex(ValueError, "is not a folder"):
            cli.check_workflows(self.pack / "nowhere", cli.stage_skills([]))
