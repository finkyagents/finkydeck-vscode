"""scripts/release_environment.py: the GitHub environment the Marketplace release runs in, made and checked
through a stand-in for `gh api`."""

import importlib.util
import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("release_environment", ROOT / "scripts" / "release_environment.py")
assert SPEC and SPEC.loader
release = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release)


def environment(login="octocat", bypass=False, self_review=False, reviewers=None):
    """An environment as `GET /repos/{owner}/{repo}/environments/{name}` returns it."""
    reviewers = [{"type": "User", "reviewer": {"login": login, "id": 1}}] if reviewers is None else reviewers
    return {
        "name": "release",
        "can_admins_bypass": bypass,
        "protection_rules": [
            {"id": 7, "type": "wait_timer", "wait_timer": 0},
            {"id": 8, "type": "required_reviewers", "prevent_self_review": self_review, "reviewers": reviewers},
        ],
        "deployment_branch_policy": None,
    }


class FakeGh:
    """Answers the script's `gh api` calls from a dictionary and records each one."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, path, method="GET", body=None):
        self.calls.append((method, path, body))
        answer = self.answers.get((method, path))
        if answer is None:
            raise release.GhError(f"gh: Not Found (HTTP 404) for {method} {path}")
        return answer


class FromTheRepositoryTest(unittest.TestCase):
    def test_the_repository_comes_from_the_extension_manifest(self):
        url = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))["repository"]["url"]
        owner, name = release.repository(ROOT).split("/")
        self.assertEqual(url, f"https://github.com/{owner}/{name}.git")

    def test_the_reviewer_is_the_owner_of_every_path(self):
        first = (ROOT / ".github" / "CODEOWNERS").read_text(encoding="utf-8").split()
        self.assertEqual(first[0], "*")
        self.assertEqual("@" + release.maintainer(ROOT), first[1])


class SettingsTest(unittest.TestCase):
    def test_the_maintainer_reviews_and_admins_cannot_bypass(self):
        body = release.settings(42)
        self.assertEqual(body["reviewers"], [{"type": "User", "id": 42}])
        self.assertIs(body["can_admins_bypass"], False)
        self.assertIs(body["prevent_self_review"], False)


class ProblemsTest(unittest.TestCase):
    def test_the_environment_as_made_has_none(self):
        self.assertEqual(release.problems(environment(), "octocat"), [])

    def test_the_login_is_compared_without_case(self):
        self.assertEqual(release.problems(environment(login="OctoCat"), "octocat"), [])

    def test_admin_bypass_is_one(self):
        found = release.problems(environment(bypass=True), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("bypass", found[0])

    def test_a_missing_reviewer_is_one(self):
        found = release.problems(environment(reviewers=[]), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("octocat", found[0])

    def test_another_reviewer_alone_is_one(self):
        found = release.problems(environment(login="someone"), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("octocat", found[0])
        self.assertIn("someone", found[0])

    def test_another_user_beside_the_maintainer_is_one(self):
        # Any one listed reviewer can approve a run, so a second reviewer could release without the maintainer.
        reviewers = [
            {"type": "User", "reviewer": {"login": "octocat", "id": 1}},
            {"type": "User", "reviewer": {"login": "someone", "id": 2}},
        ]
        found = release.problems(environment(reviewers=reviewers), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("someone", found[0])

    def test_a_team_beside_the_maintainer_is_one(self):
        reviewers = [
            {"type": "User", "reviewer": {"login": "octocat", "id": 1}},
            {"type": "Team", "reviewer": {"slug": "releasers", "name": "Releasers", "id": 3}},
        ]
        found = release.problems(environment(reviewers=reviewers), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("releasers", found[0])

    def test_a_team_alone_is_one(self):
        reviewers = [{"type": "Team", "reviewer": {"slug": "releasers", "name": "Releasers", "id": 3}}]
        found = release.problems(environment(reviewers=reviewers), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("octocat", found[0])
        self.assertIn("releasers", found[0])

    def test_no_reviewer_rule_at_all_is_one(self):
        env = environment()
        env["protection_rules"] = []
        found = release.problems(env, "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("octocat", found[0])

    def test_self_review_prevented_is_one(self):
        # The maintainer starts the release and is its only reviewer, so a run they started could not be approved.
        found = release.problems(environment(self_review=True), "octocat")
        self.assertEqual(len(found), 1)
        self.assertIn("self", found[0])


class MainTest(unittest.TestCase):
    PATH = "repos/octo-org/widget/environments/release"

    def run_main(self, fake, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = release.main([*args, "--repo", "octo-org/widget", "--reviewer", "octocat"], gh=fake)
        return code, out.getvalue(), err.getvalue()

    def test_check_passes_on_a_good_environment(self):
        fake = FakeGh({("GET", self.PATH): environment()})
        code, out, err = self.run_main(fake, "check")
        self.assertEqual(code, 0, err)
        self.assertIn("release", out)
        self.assertEqual([call[0] for call in fake.calls], ["GET"])

    def test_check_fails_and_names_each_problem(self):
        fake = FakeGh({("GET", self.PATH): environment(bypass=True, self_review=True)})
        code, _, err = self.run_main(fake, "check")
        self.assertEqual(code, 1)
        self.assertIn("bypass", err)
        self.assertIn("self", err)

    def test_check_fails_when_there_is_no_environment(self):
        code, _, err = self.run_main(FakeGh({}), "check")
        self.assertEqual(code, 1)
        self.assertIn("404", err)

    def test_create_puts_the_settings_then_checks_them(self):
        fake = FakeGh({
            ("GET", "users/octocat"): {"login": "octocat", "id": 42},
            ("PUT", self.PATH): environment(),
            ("GET", self.PATH): environment(),
        })
        code, _, err = self.run_main(fake, "create")
        self.assertEqual(code, 0, err)
        self.assertEqual([call[:2] for call in fake.calls],
                         [("GET", "users/octocat"), ("PUT", self.PATH), ("GET", self.PATH)])
        self.assertEqual(fake.calls[1][2], release.settings(42))

    def test_create_reports_what_github_kept_different(self):
        fake = FakeGh({
            ("GET", "users/octocat"): {"login": "octocat", "id": 42},
            ("PUT", self.PATH): environment(),
            ("GET", self.PATH): environment(bypass=True),
        })
        code, _, err = self.run_main(fake, "create")
        self.assertEqual(code, 1)
        self.assertIn("bypass", err)

    def test_an_unknown_command_is_a_usage_error(self):
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(SystemExit) as stop:
            release.main(["delete"], gh=FakeGh({}))
        self.assertEqual(stop.exception.code, 2)


class GhTest(unittest.TestCase):
    def test_gh_sends_the_body_on_stdin_and_reads_json(self):
        seen = {}

        def run(args, **kwargs):
            seen["args"], seen["input"] = args, kwargs.get("input")
            return release.subprocess.CompletedProcess(args, 0, stdout='{"ok": true}', stderr="")

        answer = release.gh("repos/o/r/environments/release", "PUT", {"a": 1}, run=run)
        self.assertEqual(answer, {"ok": True})
        self.assertEqual(seen["args"],
                         ["gh", "api", "--method", "PUT", "repos/o/r/environments/release", "--input", "-"])
        self.assertEqual(json.loads(seen["input"]), {"a": 1})

    def test_a_failed_call_raises_with_its_message(self):
        def run(args, **kwargs):
            return release.subprocess.CompletedProcess(args, 1, stdout="", stderr="gh: Not Found (HTTP 404)\n")

        with self.assertRaises(release.GhError) as raised:
            release.gh("repos/o/r/environments/release", run=run)
        self.assertIn("404", str(raised.exception))


if __name__ == "__main__":
    unittest.main()
