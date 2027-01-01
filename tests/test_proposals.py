"""The tickets a research session proposes: what its brief asks for, how the deck checks the file it hands back, keeps
it out of the branch and the pull request, and keeps the owner's choice of them with the task."""

import json
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

from support import REDACT_CASES, ROOT, ProjectTest, fake_command
from test_web import ApiTest

from deck import proposals, tasks, tools, web

SECRET = next(case for case in REDACT_CASES["cases"] if case["kind"] == "private-key")


def proposal(title="Cache the index", **fields):
    return {"title": title, "why": "Each read takes 2 s.", "change": "Keep it in memory.", "acceptance": ["A second read is fast."],
            "files": ["src/index.py"], "size": "S", "needs_owner": False, "security_review": False, "blocked_by": []} | fields


def listed(*items):
    return json.dumps({"proposals": list(items)})


class ListTest(ProjectTest):
    def problem(self, data):
        with self.assertRaises(tools.Hold) as refused:
            proposals.read(data if isinstance(data, bytes) else data.encode())
        return str(refused.exception)

    def test_a_valid_list_is_taken_as_written_and_an_empty_one_is_valid(self):
        items = [proposal(), proposal("Warm it up", size="L", needs_owner=True, files=[], blocked_by=["Cache the index", 12])]
        self.assertEqual(proposals.read(listed(*items).encode()), items)
        self.assertEqual(proposals.read(b'{"proposals": []}'), [])
        example = re.search(r'```json\n(\{"proposals".*?)```', (ROOT / "docs" / "workflows.md").read_text(encoding="utf-8"), re.DOTALL)
        self.assertTrue(example and proposals.read(example[1].encode()), "the guide's example is a valid list")

    def test_a_list_that_is_not_of_the_schema_is_refused(self):
        self.assertIn("not valid JSON", self.problem("{not json"))
        self.assertIn("not valid JSON", self.problem(b"\xff\xfe\xfa"))
        self.assertIn("not valid JSON", self.problem("[" * 100_000))
        self.assertIn("not valid JSON", self.problem(listed(proposal(why="\ud800"))))  # half a character
        short = proposal()
        del short["why"]
        for data in ("[]", "null", "{}", '{"proposals": null}', '{"proposals": [], "more": 1}', listed("text"), listed(short),
                     listed(proposal(extra="x")), listed(proposal(size="XL")), listed(proposal(needs_owner="no")), listed(proposal(needs_owner=1)),
                     listed(proposal(" ")), listed(proposal("One\ntwo")), listed(proposal(acceptance=[])), listed(proposal(blocked_by=[0])),
                     listed(proposal(blocked_by=[True])), listed(proposal(blocked_by=[1.5]))):
            self.assertRegex(self.problem(data), "fields and limits", data)

    def test_a_list_over_a_limit_is_refused(self):
        self.assertIn("larger than 200,000 bytes", self.problem(" " * 200_000 + listed()))
        for data in (listed(*(proposal(f"Ticket {n}") for n in range(31))), listed(proposal("x" * 121)), listed(proposal(why="x" * 4001)),
                     listed(proposal(acceptance=["x"] * 31)), listed(proposal(files=["x" * 501])), listed(proposal(blocked_by=[10 ** 9]))):
            self.assertRegex(self.problem(data), "fields and limits")
        self.assertEqual(len(proposals.read(listed(*(proposal(f"Ticket {n}") for n in range(30))).encode())), 30)

    def test_blockers_name_one_proposal_each_and_go_round_in_no_circle(self):
        self.assertIn("names no proposal", self.problem(listed(proposal(blocked_by=["Another"]))))
        self.assertIn("same title", self.problem(listed(proposal(), proposal())))
        for items in ([proposal("A", blocked_by=["A"])],
                      [proposal("A", blocked_by=["B"]), proposal("B", blocked_by=["C"]), proposal("C", blocked_by=["A"]), proposal("D")]):
            self.assertIn("circle", self.problem(listed(*items)))


class ResearchTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.cfg["projects"]["demo"] |= {"repo": "o/r", "test": ""}

    def started(self):
        tasks.add(self.cfg, "demo", "research", "Pick a library", "Compare them")
        task, = self.tick()
        return task

    def hand_back(self, task, text=None, note="Findings.\n"):
        """The session ends its turn: a note, a report and, unless it is None, `text` as its list of proposals."""
        tree = tasks.work(task)
        (tree / "note.md").write_text(note, encoding="utf-8")
        (tree / tasks.REPORT).write_text("Compared two.\n", encoding="utf-8")
        if text is not None:
            (tree / proposals.FILE).write_text(text, encoding="utf-8")
        task, = self.tick("done")
        return task

    def shown(self, task):
        return web.task_detail(self.cfg, task)["proposals"]

    def committed(self, task):
        return tools.git("ls-tree", "-r", "--name-only", task["head"], cwd=self.repo).splitlines()

    def test_the_brief_gives_the_schemas_limits(self):
        every = json.loads(proposals.SCHEMA.read_text(encoding="utf-8"))["properties"]["proposals"]
        fields = every["items"]["properties"]
        lists = {(spec["maxItems"], spec["items"]["maxLength"]) for name, spec in fields.items() if name in ("acceptance", "files")}
        self.assertEqual((lists, fields["why"], fields["blocked_by"]["maxItems"]), ({(30, 500)}, fields["change"], 30))
        said = " ".join(proposals.ASKED.split())
        self.assertIn(f"At most {every['maxItems']} proposals; {fields['title']['maxLength']} characters in a title, "
                      f"{fields['why']['maxLength']:,} in `why` and in `change`; 30 entries in a list, each at most 500.", said)

    def test_every_research_brief_asks_for_the_file_and_no_other_brief_does(self):
        self.cfg["projects"]["demo"]["workflows"] = {"spec": "pack", "decision": "pack"}
        base = {"id": 1, "project": "demo", "title": "T", "prompt": "P", "branch": "deck/1", "round": 1, "spec_path": "specs/a.md"}
        for more in ({}, {"round": 2}):
            for skill in ("", "pack"):
                brief = tasks.brief(self.cfg, base | more | {"kind": "research"}, skill=skill)
                self.assertIn(f"{proposals.FILE} beside", brief)
                self.assertIn("Create no issue", brief)
                shape = re.search(r'\{"proposals".*\}', brief)
                self.assertTrue(shape and proposals.read(shape[0].encode()), "the example in the brief is a valid list")
            for kind in ("dev", "spec", "decision"):
                self.assertNotIn(proposals.FILE, tasks.brief(self.cfg, base | more | {"kind": kind}, skill="pack"), kind)
        for more in ({"fixing": {"checks": [], "head": "0" * 40}}, {"resolving": {"ref": "origin/main", "sha": "0" * 40}}):
            self.assertNotIn(proposals.FILE, tasks.brief(self.cfg, base | more | {"kind": "research", "round": 2, "pr": "https://github.com/o/r/pull/7"}))

    def test_the_list_is_kept_with_the_round_and_reaches_neither_the_branch_nor_the_pull_request(self):
        task = self.hand_back(self.started(), listed(proposal(why="".join(SECRET["text"])), proposal("Warm it up", blocked_by=["Cache the index"])))
        self.assertEqual(task["state"], "reviewing")
        shown = self.shown(task)
        self.assertEqual((shown["round"], shown["problem"], [item["title"] for item in shown["items"]]), (1, "", ["Cache the index", "Warm it up"]))
        self.assertEqual(([item["ticked"] for item in shown["items"]], shown["items"][0]["why"]), ([True, True], SECRET["redacted"]))
        self.assertNotIn("FAKEFAKE", "".join(path.read_text(encoding="utf-8") for path in tasks.folder(task).glob("*.json")))
        self.assertFalse((tasks.work(task) / proposals.FILE).exists())
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        pushed = tools.git("ls-tree", "-r", "--name-only", f"origin/{task['branch']}", cwd=self.repo).splitlines()
        self.assertEqual((self.committed(task), pushed), (["README.md", "note.md"],) * 2)
        self.assertNotIn("Cache the index", json.dumps(self.fake.sent("CreatePull")))

    def test_accept_pushes_no_commit_that_holds_the_list(self):
        task = self.started()
        (tasks.work(task) / proposals.FILE).write_text(listed(proposal()), encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-qm", "All of it"]):
            subprocess.run(["git", *args], cwd=tasks.work(task), check=True)
        task = self.hand_back(task)
        self.assertEqual((self.committed(task), len(self.shown(task)["items"])), (["README.md", "note.md"], 1))
        task, = self.tick("done")
        with self.assertRaisesRegex(tools.Hold, f"commit.*{proposals.FILE}.*Nothing was pushed"):
            tasks.accept(self.cfg, task)
        self.assertEqual((task["state"], tools.git("ls-remote", "origin", task["branch"], cwd=self.repo)), ("held", ""))
        tasks.retry(self.cfg, task)
        task, = self.tick()
        subprocess.run(["git", "reset", "-q", "--soft", task["base"]], cwd=tasks.work(task), check=True)
        subprocess.run(["git", "commit", "-qm", "The note"], cwd=tasks.work(task), check=True)
        task = self.hand_back(task, note="Findings, again.\n")
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        self.assertEqual(tools.git("log", "--format=%h", f"origin/{task['branch']}", "--", proposals.FILE, cwd=self.repo), "")

    def test_accept_pushes_no_commit_that_holds_the_list_under_another_letter_case(self):
        task = self.started()
        tree = tasks.work(task)
        (tree / proposals.FILE.lower()).write_text(listed(proposal()), encoding="utf-8")
        for args in (["add", "-A"], ["commit", "-qm", "All of it"], ["rm", "-q", proposals.FILE.lower()], ["commit", "-qm", "Gone"]):
            subprocess.run(["git", *args], cwd=tree, check=True)
        task = self.hand_back(task)
        task, = self.tick("done")
        with self.assertRaisesRegex(tools.Hold, "Nothing was pushed"):
            tasks.accept(self.cfg, task)
        self.assertEqual(tools.git("ls-remote", "origin", task["branch"], cwd=self.repo), "")

    def test_a_list_left_under_another_letter_case_is_shown_and_not_committed(self):
        task = self.started()
        (tasks.work(task) / proposals.FILE.lower()).write_text(listed(proposal()), encoding="utf-8")
        opening = tasks.system.open_no_follow

        def exact(name, *args, **kwargs):
            """Open as a checkout that tells letter cases apart does, which the one these tests run in may not."""
            if proposals.named(str(name)) and name not in tasks.system.names_in(kwargs["dir_fd"]):
                raise FileNotFoundError(name)
            return opening(name, *args, **kwargs)
        with patch.object(tasks.system, "open_no_follow", exact):
            task = self.hand_back(task)
        self.assertEqual([item["title"] for item in self.shown(task)["items"]], ["Cache the index"])
        self.assertEqual((task["state"], self.committed(task)), ("reviewing", ["README.md", "note.md"]))
        self.assertNotIn(proposals.FILE.lower(), [path.name for path in tasks.work(task).iterdir()])

    def test_two_files_of_that_name_give_no_list(self):
        task = self.started()
        (tasks.work(task) / proposals.FILE).write_text(listed(proposal()), encoding="utf-8")
        names = tasks.system.names_in

        def both(folder):
            # As a checkout that tells letter cases apart lists them; this one may hold only one of the two.
            found = names(folder)
            return [*found, proposals.FILE.lower()] if proposals.FILE in found else found
        with patch.object(tasks.system, "names_in", both):
            task = self.hand_back(task)
        self.assertEqual((task["state"], self.shown(task)["items"]), ("reviewing", []))
        self.assertIn("more than one", self.shown(task)["problem"])
        self.assertEqual(self.committed(task), ["README.md", "note.md"])

    @unittest.skipIf(sys.platform == "win32", "Windows moves no folder that is held open")
    def test_what_is_left_out_of_the_commit_is_listed_in_the_folder_held_open(self):
        task = self.started()
        tree = tasks.work(task)
        (tree / proposals.FILE).mkdir()
        unlink = tasks.system.unlink_in

        def moved(name, folder):
            if name == proposals.FILE:  # the path now leads to another folder, which holds nothing
                tree.rename(tree.with_name("aside"))
                tree.mkdir()
            unlink(name, folder)
        with patch.object(tasks.system, "unlink_in", moved):
            self.assertEqual(tasks.take_report(self.cfg, task), [proposals.FILE])

    @unittest.skipIf(sys.platform == "win32", "Windows takes no line break in a file's name")
    def test_accept_pushes_a_file_whose_name_only_ends_as_the_lists_does(self):
        other = f"\n{proposals.FILE}"
        task = self.started()
        (tasks.work(task) / other).write_text("Not the list.\n", encoding="utf-8")
        task = self.hand_back(task)
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        self.assertEqual(task["state"], "pr_open")

    def test_a_staged_folder_of_that_name_is_not_committed(self):
        task = self.started()
        tree = tasks.work(task)
        (tree / proposals.FILE).mkdir()
        (tree / proposals.FILE / "inside.txt").write_text("x", encoding="utf-8")
        subprocess.run(["git", "add", "-A"], cwd=tree, check=True)
        task = self.hand_back(task)
        self.assertEqual((task["state"], self.committed(task)), ("reviewing", ["README.md", "note.md"]))
        self.assertTrue((tree / proposals.FILE / "inside.txt").is_file())
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        self.assertEqual(task["state"], "pr_open")

    def test_a_file_of_that_name_a_resolved_base_brings_stays_and_is_pushed(self):
        task = self.hand_back(self.started())
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        (self.repo / "note.md").write_text("The base's.\n", encoding="utf-8")
        self.tracked(proposals.FILE)
        self.fake.pr_view["mergeable"] = "CONFLICTING"
        task["pr_checked"] = 0
        tasks.save(task)
        task, = self.tick()
        tasks.resolve(self.cfg, task)
        task, = self.tick()
        tree = tasks.work(task)
        subprocess.run(["git", "merge", "origin/main"], cwd=tree, capture_output=True, check=False)
        (tree / "note.md").write_text("Both.\n", encoding="utf-8")
        for args in (["add", "note.md"], ["commit", "-q", "--no-edit"]):
            subprocess.run(["git", *args], cwd=tree, check=True)
        (tree / tasks.REPORT).write_text("Kept both.\n", encoding="utf-8")
        task, = self.tick("done")
        self.assertIn(proposals.FILE, self.committed(task))
        self.assertTrue((tree / proposals.FILE).is_file())
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        self.assertEqual(task["state"], "pr_open")

    def test_accept_runs_no_program_the_repositorys_config_names_for_signatures(self):
        task = self.hand_back(self.started(), listed(proposal()))
        task, = self.tick("done")

        def git(*args, data=None):
            return subprocess.run(["git", *args], cwd=tasks.work(task), input=data, capture_output=True, check=True).stdout
        ran = self.repo.parent / "ran"
        program = self.repo.parent / "verify"
        fake_command(program, f"#!/bin/sh\necho ran > '{ran.as_posix()}'\n")
        program.chmod(0o755)
        # A commit that holds the list, so that Accept's look through the history shows it, and says it is signed, which
        # git hands to the program to check.
        (tasks.work(task) / proposals.FILE).write_text(listed(), encoding="utf-8")
        git("add", "-A")
        git("commit", "-qm", "The list")
        headers, _, message = git("cat-file", "commit", "HEAD").partition(b"\n\n")
        signed = headers + b"\ngpgsig -----BEGIN PGP SIGNATURE-----\n \n AAAA\n -----END PGP SIGNATURE-----\n\n" + message
        git("reset", "-q", "--soft", git("hash-object", "-t", "commit", "-w", "--stdin", data=signed).decode().strip())
        git("config", "log.showSignature", "true")
        git("config", "gpg.program", str(program.with_suffix(".cmd") if sys.platform == "win32" else program))
        with self.assertRaisesRegex(tools.Hold, "Nothing was pushed"):
            tasks.accept(self.cfg, task)
        self.assertFalse(ran.exists())

    def tracked(self, path):
        """The project tracks `path` before the task starts."""
        (self.repo / path).parent.mkdir(exist_ok=True)
        (self.repo / path).write_text("the project's own\n", encoding="utf-8", newline="")
        for args in (["add", "-A"], ["commit", "-qm", "Own file"], ["push", "-q", "origin", "main"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True)

    def assert_left_alone(self, path):
        self.tracked(path)
        task = self.hand_back(self.started())
        self.assertEqual((task["state"], self.committed(task)), ("reviewing", sorted([path, "README.md", "note.md"])))
        self.assertEqual((tasks.work(task) / path).read_text(encoding="utf-8"), "the project's own\n")
        self.assertEqual(self.shown(task)["items"], [])
        self.assertIn("tracks", self.shown(task)["problem"])
        task, = self.tick("done")
        tasks.accept(self.cfg, task)
        self.assertEqual(task["state"], "pr_open")

    def test_a_file_of_that_name_the_project_tracks_stays(self):
        self.assert_left_alone(proposals.FILE)

    def test_a_file_of_that_name_in_another_letter_case_the_project_tracks_stays(self):
        self.assert_left_alone(proposals.FILE.lower())

    def test_a_folder_of_that_name_the_project_tracks_stays(self):
        self.assert_left_alone(f"{proposals.FILE}/keep.txt")

    def test_a_list_the_deck_cannot_remove_holds_nothing_and_is_not_committed(self):
        task = self.started()
        unlink = tasks.system.unlink_in

        def refuse(name, folder):
            if name == proposals.FILE:
                raise PermissionError("refused")
            unlink(name, folder)
        with patch.object(tasks.system, "unlink_in", refuse):
            task = self.hand_back(task, "{")
        self.assertEqual((task["state"], self.committed(task)), ("reviewing", ["README.md", "note.md"]))

    def test_a_retry_that_writes_no_list_does_not_show_the_earlier_sessions(self):
        task = self.started()
        tree = tasks.work(task)
        (tree / proposals.FILE).write_text(listed(proposal()), encoding="utf-8")
        (tree / tasks.REPORT).write_text("Compared two.\n", encoding="utf-8")
        task, = self.tick("done")
        self.assertEqual((task["state"], len(self.shown(task)["items"])), ("held", 1))  # no file changed
        tasks.retry(self.cfg, task)
        task, = self.tick()
        task = self.hand_back(task)
        self.assertEqual((task["round"], self.shown(task)["items"]), (1, []))
        self.assertIn("left no", self.shown(task)["problem"])

    def test_a_missing_or_malformed_list_holds_nothing_and_says_why_there_is_none(self):
        def link(path):
            path.symlink_to(self.repo / "README.md")

        def folder(path):
            path.mkdir()
            (path / "inside.txt").write_text("x", encoding="utf-8")
        for plant, problem in ((lambda path: None, "left no"), (lambda path: path.write_text("{", encoding="utf-8"), "not valid JSON"),
                               (lambda path: path.write_bytes(b" " * 200_001), "larger than 200,000 bytes"),
                               (link, "is a link"), (folder, proposals.FILE)):
            with self.subTest(problem=problem):
                tasks.add(self.cfg, "demo", "research", "Pick a library", "Compare them")
                task = self.tick()[-1]
                tree = tasks.work(task)
                (tree / "note.md").write_text("Findings.\n", encoding="utf-8")
                (tree / tasks.REPORT).write_text("Compared two.\n", encoding="utf-8")
                plant(tree / proposals.FILE)
                task = self.tick("done")[-1]
                self.assertEqual((task["state"], tasks.report(task)), ("reviewing", "Compared two.\n"))
                self.assertEqual((self.committed(task), self.shown(task)["items"]), (["README.md", "note.md"], []))
                self.assertIn(problem, self.shown(task)["problem"])
                if plant is folder:
                    self.assertTrue((tree / proposals.FILE / "inside.txt").is_file())
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "start\n")

    def test_a_revision_rounds_list_replaces_the_earlier_one_and_its_choice(self):
        task = self.hand_back(self.started(), listed(proposal(), proposal("Warm it up")))
        tasks.choose_proposal(task, 1, 0, False)
        for number, (text, titles) in enumerate(((listed(proposal("Use a database")), ["Use a database"]), (None, [])), 2):
            task, = self.tick("done")  # reviewed: ready
            tasks.revise(self.cfg, task, "Look again")
            task, = self.tick()
            self.assertEqual((task["round"], self.shown(task)["round"]), (number, number - 1))  # the earlier list until this round's comes
            task = self.hand_back(task, text, f"Round {number}.\n")
            shown = self.shown(task)
            self.assertEqual((shown["round"], [item["title"] for item in shown["items"]]), (number, titles))
            self.assertTrue(all(item["ticked"] for item in shown["items"]))

    def test_a_round_that_is_not_asked_for_a_list_keeps_the_one_there_is(self):
        task = self.hand_back(self.started(), listed(proposal()))
        (tasks.work(task) / proposals.FILE).write_text("{}", encoding="utf-8")
        tasks.take_report(self.cfg, task | {"round": 2, "fixing": {"checks": []}})
        self.assertFalse((tasks.work(task) / proposals.FILE).exists())
        self.assertEqual(self.shown(task)["round"], 1)
        again = {key: value for key, value in task.items() if key != "proposals"}  # the deck ended before it saved the task
        tasks.take_report(self.cfg, again)
        self.assertEqual(self.shown(again), self.shown(task))

    def test_only_research_has_a_list_and_one_gone_from_the_disk_says_so(self):
        self.assertIsNone(self.shown({"id": 1, "kind": "dev", "project": "demo", "state": "queued", "round": 1, "prompt": "", "title": ""}))
        task = self.started()
        self.assertIsNone(self.shown(task))  # not finished yet
        task = self.hand_back(task, listed(proposal()))
        tasks.proposals_file(task, 1).unlink()
        self.assertEqual(self.shown(task)["items"], [])
        self.assertIn("no longer", self.shown(task)["problem"])


class ChoiceTest(ApiTest):
    def test_the_choice_of_proposals_is_kept_with_the_task(self):
        call = self.api()
        self.cfg["projects"]["demo"]["test"] = ""
        tasks.add(self.cfg, "demo", "research", "Pick a library", "Compare them")
        task, = self.tick()
        for name, text in (("note.md", "Findings.\n"), (tasks.REPORT, "Compared.\n"), (proposals.FILE, listed(proposal(), proposal("B")))):
            (tasks.work(task) / name).write_text(text, encoding="utf-8")
        self.tick("done")

        def ticked():
            return [item["ticked"] for item in call("/api/task/1")[1]["proposals"]["items"]]
        path, choice = "/api/task/1/proposals", {"round": 1, "index": 1, "ticked": False}
        self.assertEqual(ticked(), [True, True])
        for sent, after in ((choice, [True, False]), (choice, [True, False]), (choice | {"index": 0}, [False, False]),
                            (choice | {"ticked": True}, [False, True])):
            self.assertEqual(call(path, "POST", sent)[0], 200)
            self.assertEqual(ticked(), after)
        for wrong in ({"round": 2}, {"index": 2}, {"index": -1}, {"index": True}, {"index": "1"}, {"ticked": 1}, {"ticked": None}):
            self.assertEqual(call(path, "POST", choice | wrong)[0], 409, wrong)
        self.assertEqual(ticked(), [False, True])
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        self.assertEqual(call("/api/task/2/proposals", "POST", choice)[0], 409)  # it has no list
