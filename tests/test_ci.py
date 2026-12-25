""".github/workflows/ci.yml: every pull request, a fork's too, runs the whole gate without secrets and gets the .vsix."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
CI = WORKFLOWS / "ci.yml"
PINNED = re.compile(r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\d")


def jobs(text):
    """Each job of a workflow as {id: its lines}, read from the two-space keys under `jobs:`."""
    found, current = {}, None
    for line in text.split("jobs:\n", 1)[1].splitlines():
        if match := re.fullmatch(r"  ([\w-]+):", line):
            current = found.setdefault(match[1], [])
        elif current is not None:
            current.append(line)
    return {name: "\n".join(lines) for name, lines in found.items()}


def needs(body):
    match = re.search(r"^    needs: \[(.*)\]$", body, re.MULTILINE)
    return [name.strip() for name in match[1].split(",")] if match else []


class CiWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = CI.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)

    def test_every_pull_request_runs_it(self):
        # No branch or path filter under pull_request: a pull request from any fork, to any branch, runs it.
        self.assertRegex(self.text, r"\non:\n  pull_request:\n  push:\n")

    def test_no_workflow_reads_a_secret_or_runs_with_the_base_repository_rights(self):
        # A fork's pull request gets no secrets, so a job that needs one would fail there; pull_request_target
        # would run a fork's code with the base repository's token.
        for path in sorted(WORKFLOWS.glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            # A workflow that only a person can start never runs for a fork; the release reads its App's key.
            by_hand = re.search(r"\non:\n  workflow_dispatch:\n(    .*\n)*\n", text)
            with self.subTest(path.name):
                self.assertTrue(by_hand or "secrets." not in text)
                self.assertNotIn("pull_request_target", text)
                self.assertNotIn("workflow_run", text)

    def test_the_required_check_waits_for_every_other_job(self):
        # The branch ruleset requires the ci job alone, so a job left out of its needs could fail unnoticed.
        others = sorted(name for name in self.jobs if name != "ci")
        self.assertEqual(sorted(needs(self.jobs["ci"])), others)
        self.assertIn("if: always()", self.jobs["ci"])

    def test_each_job_runs_with_read_only_permissions(self):
        for name, body in self.jobs.items():
            with self.subTest(name):
                self.assertRegex(body, r"\n    permissions:( \{\}|\n      contents: read)\n")

    def test_every_action_is_pinned_to_a_commit(self):
        for line in self.text.splitlines():
            if "uses:" in line:
                with self.subTest(line.strip()):
                    self.assertRegex(line, PINNED)

    def test_the_tests_run_on_macos_and_windows_and_the_extension_on_linux_and_windows(self):
        # Windows keeps working only while every pull request runs the tests there.
        for name, systems, command in (("test", "macos-15, windows-latest", "sh scripts/check.sh test"),
                                       ("extension", "ubuntu-24.04, windows-latest", "sh scripts/check.sh vscode")):
            with self.subTest(name):
                body = self.jobs[name]
                self.assertIn("    runs-on: ${{ matrix.os }}\n", body)
                self.assertIn(f"\n        os: [{systems}]\n", body)
                self.assertIn("fail-fast: false", body)  # one system's failure still lets the other finish
                self.assertIn("\n        shell: bash\n", body)  # check.sh is a POSIX script; on Windows Git's bash runs it
                self.assertIn(f"run: {command}\n", body + "\n")

    def test_the_tests_run_in_utf8_mode(self):
        # Python 3.11 on Windows reads and writes text in the console's code page, which has no emoji.
        script = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
        self.assertRegex(script, r'\n  "\$\(uv python find [^\n]*\)" -X utf8 -m unittest discover -s tests')

    def test_the_type_check_reads_the_deck_as_each_system_runs_it(self):
        # ty checks for the system it runs on unless told otherwise, and the lint job runs on Linux alone: each
        # system's run names it, so every machine gives the same answer and Linux finds what fails on Windows.
        script = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
        runs = re.findall(r"uv run --locked ty check --error-on-warning --python-platform (\w+)", script)
        self.assertEqual(sorted(runs), ["darwin", "linux", "win32"])
        self.assertNotIn("python-platform", (ROOT / "pyproject.toml").read_text(encoding="utf-8"))

    def test_the_lint_checks_the_documents_as_they_are_with_no_release_in_mind(self):
        script = (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
        self.assertRegex(script, r"\n  uv run --locked python scripts/check_docs\.py\n")
        self.assertNotIn("check_docs", self.text)  # no pull request's package has to be ready for release

    def test_a_job_builds_the_vsix_and_attaches_it(self):
        built = [name for name, body in self.jobs.items() if "python -m deck vscode --package-only" in body]
        self.assertEqual(len(built), 1, "one job builds the .vsix")
        body = self.jobs[built[0]]
        # The deck refuses to start anywhere but macOS, and it writes the package into FINKYDECK_HOME.
        self.assertIn("runs-on: macos-", body)
        home = re.search(r"FINKYDECK_HOME: (.+)$", body, re.MULTILINE)
        self.assertIsNotNone(home)
        upload = body.split("actions/upload-artifact@", 1)
        self.assertEqual(len(upload), 2, "the job uploads an artifact")
        self.assertIn(f"path: {home[1]}/*.vsix", upload[1])
        self.assertIn("if-no-files-found: error", upload[1])


if __name__ == "__main__":
    unittest.main()
