"""The history of a task's attempts: what each launch asked for, kept as it was, beside what evidence shows it ran on.
Claude, Codex and Copilot are faked and every transcript is made up; git runs for real."""

import json
import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from support import ProjectTest, inline_threads

from deck import attempts, copilot, reviewers, tasks, tools, web

OPUS, OLD, SONNET = "claude-opus-5-5", "claude-opus-5-4", "claude-sonnet-5-5"


def reply(model, effort=None, side=False):
    return {"type": "assistant", "isSidechain": side, "message": {"model": model, "content": "private words"},
            **({"effort": effort} if effort else {})}


def ran(model, effort=""):
    return {"model": model, "effort": effort}


class AttemptsTest(ProjectTest):
    def setUp(self):
        super().setUp()
        self.claude = Path(self.temp.name) / "claude-home"
        os.environ["CLAUDE_CONFIG_DIR"] = str(self.claude)
        self.project = self.cfg["projects"]["demo"]
        self.project |= {"models": {"dev": "opus", "revise": "sonnet"}, "efforts": {"revise": "medium"},
                         "worker": {"agent": "claude", "effort": "high"},
                         "reviewer": {"agent": "codex", "model": "gpt-6.2-sol", "effort": "high", "recheck_effort": "low"}}

    def transcript(self, number, *rows, helpers=()):
        """The transcript of the session launched `number`th, and one file per helper: (role, its rows)."""
        folder = self.claude / "projects" / "-x"
        inner = folder / f"uuid-{number}" / "subagents"
        inner.mkdir(parents=True, exist_ok=True)
        (folder / f"uuid-{number}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        for index, (role, said) in enumerate(helpers):
            (inner / f"agent-{index}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in said), encoding="utf-8")
            (inner / f"agent-{index}.meta.json").write_text(json.dumps({"agentType": role}), encoding="utf-8")

    def begin(self):
        tasks.add(self.cfg, "demo", "dev", "Add a file", "Create a.txt")
        return self.tick()[0]

    def until(self, state, text=None):
        task, = tasks.load_all()
        if text:
            self.edit(task, text)
        for _ in range(5):
            task, = self.tick("done")
            if task["state"] == state:
                return task
        self.fail(f"still {task['state']}: {task.get('reason')}")

    def facts(self, task, index=0):
        return dict(attempts.view(task)[index]["facts"])

    def test_a_revised_task_keeps_each_attempt_s_request_and_evidence_apart(self):
        self.fake.verdicts, self.cfg["review_rounds"] = ["REVISE"], 3
        task = self.begin()
        self.assertEqual(self.facts(task)["Observed"], "not known until it ends")
        self.transcript(0, reply("<synthetic>"), reply(OPUS, "high"), reply(OPUS, "high"), reply(OLD, "low", side=True),
                        helpers=[("Explore", [reply(OLD, "high", side=True)])] * 3)
        self.until("working", "one\n")  # the review sends it back
        self.project["models"] = {"dev": "haiku"}  # a later setting leaves the history as it was
        self.project["reviewer"] = {"agent": "codex"}
        self.transcript(1, reply(SONNET, "medium"), reply(OPUS))  # the model changed within the session
        task = self.until("ready", "two\n")
        first, review, second, recheck = task["attempts"]
        self.assertEqual([(item["stage"], item["agent"], item["model"], item["effort"], item["round"]) for item in task["attempts"]],
                         [("dev", "claude", "opus", "high", 1), ("review", "codex", "gpt-6.2-sol", "high", 1),
                          ("revise", "claude", "sonnet", "medium", 2), ("recheck", "codex", "", "", 2)])
        self.assertEqual([first["source"], second["source"], review["source"], recheck["source"]], [
            {"model": "models.dev", "effort": "worker.effort"}, {"model": "models.revise", "effort": "efforts.revise"},
            {"model": "reviewer.model", "effort": "reviewer.effort"}, {"model": "", "effort": ""}])
        self.assertEqual(first["observed"], {"main": [ran(OPUS, "high")], "helpers": [
            {"role": "", "ran": [ran(OLD, "low")], "sessions": 1}, {"role": "Explore", "ran": [ran(OLD, "high")], "sessions": 3}]})
        self.assertEqual(second["observed"]["main"], [ran(SONNET, "medium"), ran(OPUS)])
        self.assertNotIn("private words", json.dumps(task["attempts"]))
        shown = web.task_detail(self.cfg, task)["attempts"]
        self.assertEqual([item["title"] for item in shown],
                         ["Recheck, round 2, Codex", "Revision, round 2, Claude", "Review, round 1, Codex", "Development, round 1, Claude"])
        # An approval is no evidence of the model that gave it, and an agent's default is not an unknown request.
        self.assertEqual(self.facts(task), {"Requested": "Codex's default model at its default effort", "Observed": "unknown"})
        self.assertEqual(self.facts(task, 1)["Observed"], f"{SONNET} at medium effort, then {OPUS} (effort unknown)")
        self.assertEqual(self.facts(task, 3)["Helpers"], f"helper: {OLD} at low effort; Explore (3 sessions): {OLD} at high effort")
        notes = web.task_view(task)["notes"]
        self.assertIn(f"Revision, round 2, Claude: requested sonnet at medium effort; observed {SONNET} at medium effort, "
                      f"then {OPUS} (effort unknown)", notes)
        run = web.task_detail(self.cfg, task)["run_notes"]
        self.assertEqual(run, [note for note in notes if note in run])  # each is one of the notes, in their order
        self.assertEqual([note.split(":")[0] for note in run], [
            "Lines against the base after round 1", "Lines against the base after round 2", "Revision, round 2, Claude",
            "Recheck, round 2, Codex"])
        self.assertNotIn("run_notes", web.task_view(task))
        self.assertNotIn("attempts", web.task_view(task))  # every task's list stays small: the task's own page has them

    def test_a_retry_after_a_settings_change_is_an_attempt_of_its_own(self):
        task = self.begin()
        self.transcript(0, reply(OPUS, "high"))
        task, = self.tick("failed")
        self.assertEqual(task["attempts"][0]["observed"]["main"], [ran(OPUS, "high")])  # an aborted one keeps its evidence
        self.project["models"] = {"dev": "haiku"}
        tasks.retry(self.cfg, task)
        self.tick()
        task, = self.tick("failed")  # with no transcript
        self.assertEqual([item["model"] for item in task["attempts"]], ["opus", "haiku"])
        self.assertEqual((self.facts(task)["Observed"], "observed" in task["attempts"][1]), ("unknown", False))

    def test_a_check_fix_asks_for_the_development_model_and_its_skipped_review_says_so(self):
        task = self.begin()
        self.until("ready", "one\n")
        task, = tasks.load_all()
        tasks.save(task | {"state": "queued", "round": 2, "pr": "https://github.com/o/r/pull/1", "fixing": {"checks": [{"name": "ci"}], "head": task["head"]}})
        self.tick()
        task = self.until("ready", "two\n")
        _, _, fix, skipped = task["attempts"]
        self.assertEqual((fix["stage"], fix["model"], fix["source"]["model"]), ("fix", "opus", "models.dev"))
        self.assertEqual(self.facts(task), {"Skipped": skipped["skipped"]})
        # A review the round did not get bears on accepting it, so it is no routine note of the run.
        detail, said = web.task_detail(self.cfg, task), f"Review, round 2: skipped, {skipped['skipped']}"
        self.assertEqual((said in detail["notes"], said in detail["run_notes"]), (True, False))
        self.project["reviewer"] = {"agent": ""}
        self.assertIn("off", tasks.skipped_review(self.project))

    def test_a_same_agent_review_names_the_worker_s_model_as_its_source(self):
        self.project["reviewer"] = {"agent": "claude"}
        counted = {"subtype": "success", "structured_output": {"verdict": "APPROVED", "summary": "Fine.", "findings": []},
                   "modelUsage": {OPUS: {"outputTokens": 5}}}
        real = tools.run
        with inline_threads(), patch("deck.tools.run", lambda args, *rest, **more: json.dumps(counted) if args[0] == "claude"
                                     else real(args, *rest, **more)), patch.object(reviewers.Claude, "hold", lambda *_: None):
            self.begin()
            task = self.until("ready", "one\n")
        review = task["attempts"][-1]
        self.assertEqual((review["model"], review["source"]["model"], review["observed"]["main"]), ("opus", "the worker's model", [ran(OPUS)]))
        # Two models counted: which of them reviewed is not said.
        self.assertEqual(reviewers.counted(json.dumps({"modelUsage": {OPUS: {}, OLD: {}}}))["main"], [])
        self.assertEqual([reviewers.counted(out)["main"] for out in ("no JSON", "[]", '{"modelUsage": null}')], [[], [], []])

    def test_copilot_s_events_name_the_main_agent_s_model_and_its_helpers_apart(self):
        events = [{"type": "session.start", "data": {"selectedModel": "gpt-asked", "reasoningEffort": "max"}},
                  {"type": "assistant.usage", "data": {"model": "gpt-ran", "reasoningEffort": "high"}},
                  {"type": "assistant.message", "data": {"model": "gpt-ran", "content": "x"}},
                  {"type": "assistant.message", "agentId": "a1", "data": {"model": "gpt-small", "content": "x"}},
                  {"type": "subagent.completed", "agentId": "a1", "data": {"agentName": "explore", "model": "gpt-small"}},
                  {"type": "assistant.message", "data": "odd"}]
        self.assertEqual(copilot.ran_in(events), {"main": [ran("gpt-ran", "high")], "helpers": [
            {"role": "explore", "ran": [ran("gpt-small")], "sessions": 1}]})
        self.assertEqual(copilot.ran_in(events[:1])["main"], [])  # what was selected is not what ran

    def test_copilot_s_usage_events_alone_name_each_call_s_model_and_effort(self):
        def usage(model, effort, **more):
            return {"type": "assistant.usage", "data": {"model": model, "reasoningEffort": effort} | more.pop("data", {})} | more
        events = [usage("gpt-ran", "high"), {"type": "assistant.message", "data": {"content": "x"}},
                  usage("gpt-small", "low", agentId="a1"), usage("gpt-small", "low", data={"initiator": "sub-agent"}),
                  usage("gpt-ran", "low"), {"type": "assistant.message", "data": {"model": "gpt-ran", "content": "x"}},
                  {"type": "assistant.message", "data": {"model": "gpt-other", "content": "x"}}]
        # A model only a message names is still evidence, with no effort.
        self.assertEqual(copilot.ran_in(events)["main"], [ran("gpt-ran", "high"), ran("gpt-ran", "low"), ran("gpt-other")])

    def test_a_failed_review_keeps_its_own_evidence_across_a_retry(self):
        outputs = {"claude": json.dumps({"is_error": True, "modelUsage": {OPUS: {}}}),
                   "copilot": json.dumps({"type": "assistant.message", "data": {"model": OPUS, "content": "x"}})}
        for number, (agent, output) in enumerate(outputs.items()):
            with self.subTest(agent):
                result = Path(self.temp.name) / f"review-{number}.json"
                failed = [sys.executable, "-c", f"print({output!r}); raise SystemExit(1)"]
                real = tools.run
                with inline_threads(), patch("deck.tools.run", lambda args, *rest, failed=failed, real=real, **more: real(failed, *rest, **more)), \
                        patch.object(reviewers, "trusted_folder", lambda *_: None):
                    reviewers.REVIEWERS[agent].start(self.repo, result, "Review it", {})
                self.assertIn("failed", result.with_suffix(".error").read_text(encoding="utf-8"))
                self.assertEqual(json.loads(result.with_suffix(".ran").read_text(encoding="utf-8"))["main"], [ran(OPUS)])
        # A command that ran out of time gives what it had printed, and its message never holds it.
        slow = [sys.executable, "-c", "import time; print('so far', flush=True); time.sleep(60)"]
        with self.assertRaises(tools.Hold) as held:
            tools.run(slow, timeout=5)
        self.assertEqual((held.exception.printed.strip(), "so far" in str(held.exception).split("`")[-1]), ("so far", False))

    def test_copilot_s_message_is_counted_unless_the_usage_event_beside_it_is_of_the_same_call(self):
        def usage(model, effort, **data):
            return {"type": "assistant.usage", "data": {"model": model, "reasoningEffort": effort} | data}

        def message(model):
            return {"type": "assistant.message", "data": {"model": model, "content": "x"}}

        # A later turn goes back to an earlier model, and only its message names it.
        events = [usage("gpt-ran", "high"), message("gpt-ran"), usage("gpt-small", "low"), message("gpt-small"),
                  message("gpt-ran")]
        self.assertEqual(copilot.ran_in(events)["main"], [ran("gpt-ran", "high"), ran("gpt-small", "low"), ran("gpt-ran")])
        # A call's message may come before its usage event: one call, not two.
        events = [message("gpt-ran"), usage("gpt-ran", "high"), message("gpt-small"), usage("gpt-small", "low")]
        self.assertEqual(copilot.ran_in(events)["main"], [ran("gpt-ran", "high"), ran("gpt-small", "low")])

    def test_copilot_s_helper_named_only_by_its_parent_call_is_not_the_main_agent(self):
        helper = {"model": "gpt-small", "parentToolCallId": "call-1"}
        events = [{"type": "assistant.usage", "data": {"model": "gpt-ran", "reasoningEffort": "high"}},
                  {"type": "assistant.usage", "data": helper | {"reasoningEffort": "low"}},
                  {"type": "assistant.message", "data": helper | {"content": "x"}}]
        self.assertEqual(copilot.ran_in(events)["main"], [ran("gpt-ran", "high")])

    @unittest.skipIf(sys.platform == "win32", "a POSIX session and SIGKILL; Windows gives no output of a cut-off read")
    def test_a_command_that_timed_out_keeps_what_it_printed_while_another_still_holds_its_output(self):
        with tempfile.TemporaryDirectory() as temp:
            escaped = Path(temp) / "escaped"
            script = ("import subprocess, time; print('so far \\u017c', flush=True); "
                      "child = subprocess.Popen(['sleep', '60'], start_new_session=True); "
                      f"open({str(escaped)!r}, 'w').write(str(child.pid)); time.sleep(60)")
            try:
                with self.assertRaises(tools.Hold) as held:
                    tools.run([sys.executable, "-X", "utf8", "-c", script], timeout=3)
                self.assertEqual(held.exception.printed, "so far \u017c\n")
            finally:
                if escaped.exists():
                    os.kill(int(escaped.read_text(encoding="utf-8")), signal.SIGKILL)

    def test_a_review_names_the_setting_its_borrowed_model_came_from(self):
        task = {"project": "demo", "kind": "dev", "round": 2, "worker": "claude"}
        self.project |= {"models": {}, "worker": {"agent": "claude"}, "reviewer": {"agent": "claude"}}

        def source():
            return tasks.worker_model(self.cfg, task, "claude", self.project["reviewer"])[1]
        with patch("deck.tools.claude_model", lambda *_: "fable"):
            self.assertEqual(source(), "Claude's user settings")
            self.project["worker"] = {"agent": "claude", "model": "haiku"}
            self.assertEqual(source(), "worker.model")
            self.project["models"] = {"dev": "opus"}
            self.assertEqual(source(), "models.dev")
        task["worker_ran"] = {"agent": "claude", "model": OPUS}
        self.assertEqual(source(), "the worker's model")
        self.project["reviewer"] = {"agent": "claude", "model": "sonnet"}
        self.assertEqual(source(), "reviewer.model")

    def test_an_older_task_keeps_its_worker_s_request_until_a_worker_attempt_replaces_it(self):
        old = {"state": "ready", "round": 1, "model": "opus", "effort": "high", "launched": 5.0, "worker": "claude"}
        attempts.begin(old, "reviewer", "codex", "review", ("", ""), ("", ""))
        old["usage"] = {"uuid-0": {OPUS: {"input": 9, "cache_read": 0, "cache_write": 0, "output": 1}}}
        self.assertIn(f"Recorded tokens, from the worker transcripts available, helpers included: {OPUS} 9 in (0 cached), 1 out",
                      web.notes(old | {"kind": "dev", "project": "demo"}))
        self.assertIn("Requested opus at high effort; what it ran on was not recorded", attempts.glance(old))
        self.assertEqual([note.split(",")[0] for note in web.run_notes(old)],
                         ["Requested opus at high effort; what it ran on was not recorded", "Review", "Recorded tokens"])
        _, legacy = attempts.view(old)
        self.assertEqual((legacy["at"], legacy["title"], legacy["facts"]), (5.0, "Session from before attempts were kept, Claude", [
            ["Requested", "opus at high effort"], ["Observed", "unknown"]]))
        attempts.begin(old, "worker", "claude", "revise", ("sonnet", "models.revise"), ("", ""))
        self.assertEqual((len(attempts.view(old)), attempts.glance(old)[0][:8]), (2, "Revision"))

    def test_a_transcript_s_odd_names_are_left_out(self):
        self.transcript(0, reply("sk-ant-" + "api03-" + "a" * 40), reply(["x"]), reply("--flag"), reply(OPUS, "Say hi"))
        self.assertEqual(tools.session_ran("uuid-0"), {"main": [ran(OPUS)], "helpers": []})
        self.assertIsNone(tools.session_ran("uuid-9"))

    def test_an_older_record_and_the_details_a_later_attempt_may_carry_are_shown(self):
        old = {"id": 1, "state": "ready", "round": 1, "model": "opus", "review": {"verdict": "APPROVED", "summary": "Fine.", "round": 1}}
        self.assertEqual(attempts.glance(old), ["Requested opus at its default effort; what it ran on was not recorded"])
        details = {"profile": "Critical", "override": "set on this task", "escalation": {
            "by": "automatic", "reason": "two failed test runs", "usage": "1.2M tokens",
            "previous": {"model": "sonnet", "effort": "medium"}, "requested": {"model": "opus", "effort": "high"}}}
        attempts.begin(old, "worker", "claude", "dev", ("opus", "profile Critical"), ("", ""), **details)
        shown = self.facts(old)
        self.assertEqual((shown["Source"], shown["Profile"], shown["Task override"]), ("model from profile Critical", "Critical", "set on this task"))
        self.assertEqual(shown["Escalation"], "automatic, from sonnet at medium effort to opus at high effort; two failed test runs; usage 1.2M tokens")


if __name__ == "__main__":
    unittest.main()
