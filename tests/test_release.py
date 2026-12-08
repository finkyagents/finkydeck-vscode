""".github/workflows/release.yml: a release is built once, attested, held as a draft until the release
environment approves it, published to the Marketplace with no stored token, and only then made public."""

import re
import unittest

from test_ci import PINNED, WORKFLOWS, jobs, needs

RELEASE = WORKFLOWS / "release.yml"


def job_with(found, text):
    """The one job whose body holds `text`."""
    names = [name for name, body in found.items() if text in body]
    if len(names) != 1:
        raise AssertionError(f"expected one job with {text!r}, found {names}")
    return names[0]


def permissions(body):
    """A job's permissions as {scope: access}; {} when it has none."""
    match = re.search(r"^    permissions:( \{\}|\n((?:      [\w-]+: \w+\n)+))", body + "\n", re.MULTILINE)
    if match is None:
        raise AssertionError("the job sets no permissions of its own")
    return dict(re.findall(r"([\w-]+): (\w+)", match[2] or ""))


def run_blocks(body):
    """The text of every run: step, a block scalar's lines included."""
    blocks, lines = [], body.splitlines()
    for index, line in enumerate(lines):
        if match := re.match(r"^( *)(?:- )?run: ?(.*)$", line):
            indent, block = len(match[1]), [match[2]]
            for rest in lines[index + 1:]:
                if rest.strip() and len(rest) - len(rest.lstrip()) <= indent + 2:
                    break
                block.append(rest)
            blocks.append("\n".join(block))
    return blocks


class ReleaseWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = RELEASE.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)
        self.build = job_with(self.jobs, "python -m deck vscode --package-only")
        self.draft = job_with(self.jobs, "gh release create")
        self.marketplace = job_with(self.jobs, "@vscode/vsce")
        self.publish = job_with(self.jobs, "--draft=false")

    def test_only_a_person_starts_it_and_never_a_tag(self):
        # A tag push could start a release nobody approved, and the tag rules refuse a hand-pushed v* tag anyway.
        self.assertRegex(self.text, r"\non:\n  workflow_dispatch:\n")
        on = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertNotRegex(on, r"\n  (push|pull_request|release|schedule|workflow_run):")
        self.assertRegex(on, r"dry_run:\n(?:        .*\n)*        type: boolean\n")

    def test_it_releases_only_from_main(self):
        self.assertIn("if: github.ref == 'refs/heads/main'", self.jobs[self.build])

    def test_the_steps_run_in_order(self):
        # Built and attested, then a draft, then the approved Marketplace publish, then the public release.
        self.assertIn(self.build, needs(self.jobs[self.draft]))
        self.assertIn(self.draft, needs(self.jobs[self.marketplace]))
        self.assertIn(self.marketplace, needs(self.jobs[self.publish]))

    def test_the_vsix_is_built_once_on_macos_and_attested_there(self):
        body = self.jobs[self.build]
        self.assertIn("runs-on: macos-", body)
        home = re.search(r"FINKYDECK_HOME: (.+)$", body, re.MULTILINE)
        if home is None:
            self.fail("the build job sets no FINKYDECK_HOME for the package")
        attest = body.split("actions/attest-build-provenance@", 1)
        self.assertEqual(len(attest), 2, "the build job attests what it built")
        self.assertIn(f"subject-path: {home[1]}/*.vsix", attest[1])
        self.assertIn("actions/upload-artifact@", attest[1], "it uploads the package after attesting it")
        self.assertEqual(permissions(body), {"contents": "read", "id-token": "write", "attestations": "write"})
        others = [name for name in self.jobs if name != self.build]
        for name in others:
            with self.subTest(name):
                self.assertNotIn("deck vscode", self.jobs[name], "no other job builds the package")
                self.assertNotIn("actions/checkout@", self.jobs[name], "no other job runs the repository's code")

    def test_the_draft_holds_the_built_package_at_the_commit_built(self):
        body = self.jobs[self.draft]
        self.assertIn("actions/download-artifact@", body)
        command = next(block for block in run_blocks(body) if "gh release create" in block)
        self.assertIn("--draft", command)
        self.assertIn('--target "$GITHUB_SHA"', command)
        self.assertIn('"dist/$PACKAGE"', command)
        self.assertIn("PACKAGE: ${{ needs." + self.build + ".outputs.package }}", body)
        self.assertRegex(self.jobs[self.build], r'echo "package=finkydeck-\$version\.vsix"')
        self.assertEqual(permissions(body), {"contents": "write"})

    def test_the_marketplace_publish_waits_for_the_release_environment_and_uses_no_token(self):
        body = self.jobs[self.marketplace]
        self.assertRegex(body, r"\n    environment: release\n")
        self.assertEqual(permissions(body), {"id-token": "write", "attestations": "read"})
        command = next(block for block in run_blocks(body) if "@vscode/vsce" in block)
        self.assertRegex(command, r"npx --yes @vscode/vsce@\d+\.\d+\.\d+ publish --oidc --packagePath ")
        self.assertNotRegex(command, r"--pat|VSCE_PAT|--azure-credential")
        # The bytes it sends are the ones the build job attested.
        verify = body.index("gh attestation verify")
        self.assertLess(verify, body.index("@vscode/vsce"))

    def test_a_dry_run_publishes_nothing_to_the_marketplace(self):
        body = self.jobs[self.marketplace]
        step = body[body.rindex("\n      - ", 0, body.index("@vscode/vsce")):]
        self.assertIn("if: ${{ !inputs.dry_run }}", step)

    def test_a_dry_run_release_is_a_prerelease_under_a_tag_no_real_release_takes(self):
        build = self.jobs[self.build]
        self.assertIn("-dry-run.", build)
        self.assertIn("--prerelease", "\n".join(run_blocks(self.jobs[self.draft])))

    def test_the_release_is_made_public_last(self):
        body = self.jobs[self.publish]
        command = next(block for block in run_blocks(body) if "gh release edit" in block)
        self.assertIn("--draft=false", command)
        self.assertEqual(permissions(body), {"contents": "write", "attestations": "read"})
        # The run checks what the owner would: the release is immutable, and its package is the attested one.
        checks = "\n".join(run_blocks(body))
        for check in ("gh release verify ", "gh release verify-asset ", "gh attestation verify "):
            self.assertIn(check, checks[checks.index("--draft=false"):])

    def test_it_holds_no_secret_and_only_the_jobs_that_need_it_may_write(self):
        self.assertRegex(self.text, r"\npermissions: \{\}\n")
        self.assertNotIn("secrets.", self.text)
        writers = {name for name, body in self.jobs.items() if "write" in permissions(body).values()}
        self.assertEqual(writers, {self.build, self.draft, self.marketplace, self.publish})

    def test_no_run_step_expands_an_expression(self):
        # An expression in a run: script is pasted in before the shell reads it; pass values through env: instead.
        for name, body in self.jobs.items():
            for block in run_blocks(body):
                with self.subTest(name, block=block.splitlines()[0]):
                    self.assertNotIn("${{", block)

    def test_every_action_is_pinned_to_a_commit(self):
        for line in self.text.splitlines():
            if "uses:" in line:
                with self.subTest(line.strip()):
                    self.assertRegex(line, PINNED)

    def test_two_releases_never_run_at_once(self):
        self.assertRegex(self.text, r"\nconcurrency:\n  group: release\n  cancel-in-progress: false\n")


if __name__ == "__main__":
    unittest.main()
