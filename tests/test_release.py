""".github/workflows/release.yml: a release is built once, attested, held as a draft until the release
environment approves it, published to the Marketplace with no stored token, and only then made public."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from test_ci import PINNED, ROOT, WORKFLOWS, jobs, needs

RELEASE = WORKFLOWS / "release.yml"
SHA = "c0ffee" * 6 + "abcd"
PACKAGE = "finkydeck-1.0.0.vsix"
DIGEST = "sha256:" + hashlib.sha256(b"package").hexdigest()
# Answers what each step asks GitHub, as gh would after its --jq: the commit $TAG_AT, the draft $DRAFT.
GH = """#!/bin/sh
printf '%s\\n' "$*" >> "$GH_LOG"
case "$*" in
  *matching-refs*) echo "$TAG_AT" ;;
  *"/releases -f "*) echo 42 ;;
  *"/releases/42 --jq"*) echo "$DRAFT" ;;
esac
"""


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
    """The script of every run: step, a block scalar's lines included."""
    blocks, lines = [], body.splitlines()
    for index, line in enumerate(lines):
        if match := re.match(r"^( *)(- )?run: ?(.*)$", line):
            if match[3] != "|":
                blocks.append(match[3])
                continue
            indent, block = len(match[1]) + len(match[2] or ""), []
            for rest in lines[index + 1:]:
                if rest.strip() and len(rest) - len(rest.lstrip()) <= indent:
                    break
                block.append(rest)
            blocks.append(textwrap.dedent("\n".join(block)))
    return blocks


def step(body, text):
    """The one run: script of a job that holds `text`."""
    found = [block for block in run_blocks(body) if text in block]
    if len(found) != 1:
        raise AssertionError(f"expected one run: step with {text!r}, found {len(found)}")
    return found[0]


def run(script, **env):
    """Runs a step's script as Actions would, with gh answered by GH; returns (exit code, gh calls, outputs)."""
    with tempfile.TemporaryDirectory() as temp:
        bin_dir, out = Path(temp, "bin"), Path(temp, "output")
        bin_dir.mkdir()
        Path(bin_dir, "gh").write_text(GH, encoding="utf-8")
        Path(bin_dir, "gh").chmod(0o755)
        Path(bin_dir, "python").symlink_to(sys.executable)
        Path(temp, "dist").mkdir()
        Path(temp, "dist", PACKAGE).write_bytes(b"package")
        out.touch()
        base = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(Path(temp, "gh.log")),
                "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": SHA, "GITHUB_OUTPUT": str(out), "GITHUB_RUN_NUMBER": "7",
                "RUNNER_TEMP": temp, "TAG": "v1.0.0", "PACKAGE": PACKAGE, "TAG_AT": ""}
        cwd = ROOT if "vscode/package.json" in script else temp
        done = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", script], cwd=cwd, env=base | env,
                              capture_output=True, text=True, check=False)
        log = Path(temp, "gh.log")
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        outputs = dict(line.split("=", 1) for line in out.read_text(encoding="utf-8").splitlines())
        return done.returncode, calls, outputs


class ReleaseWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = RELEASE.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)
        self.build = job_with(self.jobs, "python -m deck vscode --package-only")
        self.draft = job_with(self.jobs, "-F draft=true")
        self.marketplace = job_with(self.jobs, "@vscode/vsce")
        self.publish = job_with(self.jobs, "-F draft=false")

    def test_only_a_person_starts_it_and_never_a_tag(self):
        # A tag push could start a release nobody approved; the release creates its tag itself.
        self.assertRegex(self.text, r"\non:\n  workflow_dispatch:\n")
        on = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertNotRegex(on, r"\n  (push|pull_request|release|schedule|workflow_run):")

    def test_a_dispatch_is_a_dry_run_unless_it_is_turned_off(self):
        on = self.text.split("\non:\n", 1)[1].split("\npermissions:", 1)[0]
        dry_run = re.search(r"\n      dry_run:\n((?:        .*\n)*)", on)
        if dry_run is None:
            self.fail("the workflow takes no dry_run input")
        self.assertIn("        type: boolean\n", dry_run[1])
        self.assertIn("        default: true\n", dry_run[1])

    def test_it_releases_only_from_main(self):
        self.assertIn("if: github.ref == 'refs/heads/main'", self.jobs[self.build])

    def test_the_steps_run_in_order(self):
        # Built and attested, then a draft, then the approved Marketplace publish, then the public release.
        self.assertIn(self.build, needs(self.jobs[self.draft]))
        self.assertIn(self.draft, needs(self.jobs[self.marketplace]))
        self.assertIn(self.marketplace, needs(self.jobs[self.publish]))
        self.assertIn(self.draft, needs(self.jobs[self.publish]), "it publishes the draft by its ID")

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

    def test_a_dry_run_and_a_release_get_their_own_tags(self):
        script = step(self.jobs[self.build], "vscode/package.json")
        version = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))["version"]
        for dry_run, tag in (("true", f"v{version}-dry-run.7"), ("false", f"v{version}")):
            with self.subTest(dry_run=dry_run):
                code, _, outputs = run(script, DRY_RUN=dry_run)
                self.assertEqual(code, 0)
                self.assertEqual(outputs, {"tag": tag, "package": f"finkydeck-{version}.vsix"})

    def test_the_draft_holds_the_built_package_at_the_commit_built(self):
        body = self.jobs[self.draft]
        self.assertIn("actions/download-artifact@", body)
        self.assertIn("PACKAGE: ${{ needs." + self.build + ".outputs.package }}", body)
        self.assertEqual(permissions(body), {"contents": "write"})
        for dry_run, kind in (("true", "-F prerelease=true -f make_latest=false"),
                              ("false", "-F prerelease=false -f make_latest=true")):
            with self.subTest(dry_run=dry_run):
                code, calls, outputs = run(step(body, "-F draft=true"), DRY_RUN=dry_run)
                self.assertEqual(code, 0)
                create = next(call for call in calls if "/releases -f " in call)
                self.assertIn(f"-f target_commitish={SHA} ", create)
                self.assertIn("-F draft=true", create)
                self.assertIn(kind, create)
                self.assertIn(f"releases/42/assets?name={PACKAGE} ", calls[-1])
                self.assertIn(f"--input dist/{PACKAGE}", calls[-1])
                self.assertEqual(outputs, {"release": "42"})

    def test_a_tag_that_is_already_there_stops_the_release_before_the_marketplace(self):
        # GitHub keeps a tag that exists and ignores the draft's target, so the release would name another commit.
        draft = run(step(self.jobs[self.draft], "-F draft=true"), DRY_RUN="false", TAG_AT="beef")
        self.assertNotEqual(draft[0], 0)
        self.assertEqual(len(draft[1]), 1, "it creates no draft")
        body = self.jobs[self.marketplace]
        check = step(body, "matching-refs")
        self.assertLess(body.index("matching-refs"), body.index("@vscode/vsce"))
        self.assertNotEqual(run(check, TAG_AT="beef")[0], 0)
        self.assertEqual(run(check)[0], 0)

    def test_the_marketplace_publish_waits_for_the_release_environment_and_uses_no_token(self):
        body = self.jobs[self.marketplace]
        self.assertRegex(body, r"\n    environment: release\n")
        self.assertEqual(permissions(body), {"contents": "read", "id-token": "write", "attestations": "read"})
        command = step(body, "@vscode/vsce")
        self.assertRegex(command, r"npx --yes @vscode/vsce@\d+\.\d+\.\d+ publish --oidc --packagePath ")
        self.assertNotRegex(command, r"--pat|VSCE_PAT|--azure-credential")
        # The bytes it sends are the ones the build job attested.
        verify = body.index("gh attestation verify")
        self.assertLess(verify, body.index("@vscode/vsce"))

    def test_a_dry_run_publishes_nothing_to_the_marketplace(self):
        body = self.jobs[self.marketplace]
        publish = body[body.rindex("\n      - ", 0, body.index("@vscode/vsce")):]
        self.assertIn("if: ${{ !inputs.dry_run }}", publish)

    def test_only_the_draft_this_run_made_is_published_and_only_as_it_was_made(self):
        body = self.jobs[self.publish]
        self.assertIn("RELEASE: ${{ needs." + self.draft + ".outputs.release }}", body)
        script = step(body, "-F draft=false")
        good = f"true|v1.0.0|{PACKAGE} {DIGEST}"
        code, calls, _ = run(script, RELEASE="42", DRAFT=good)
        self.assertEqual(code, 0)
        self.assertEqual(calls[-1], "api --method PATCH repos/o/r/releases/42 -F draft=false --silent")
        changed = {
            "published": f"false|v1.0.0|{PACKAGE} {DIGEST}",
            "another tag": f"true|v2.0.0|{PACKAGE} {DIGEST}",
            "another file": f"true|v1.0.0|{PACKAGE} sha256:{'0' * 64}",
            "a file added": f"true|v1.0.0|{PACKAGE} {DIGEST},notes.txt sha256:{'0' * 64}",
        }
        for name, draft in changed.items():
            with self.subTest(name):
                code, calls, _ = run(script, RELEASE="42", DRAFT=draft)
                self.assertNotEqual(code, 0)
                self.assertFalse([call for call in calls if "draft=false" in call])
        code, calls, _ = run(script, RELEASE="42", DRAFT=good, TAG_AT="beef")
        self.assertNotEqual(code, 0, "a tag pushed while the run waited stops it")
        self.assertFalse([call for call in calls if "draft=false" in call])

    def test_the_published_release_is_checked_at_the_commit_built(self):
        body = self.jobs[self.publish]
        self.assertEqual(permissions(body), {"contents": "write", "attestations": "read"})
        script = step(body, "gh release verify ")
        self.assertLess(body.index("-F draft=false"), body.index("gh release verify "))
        code, calls, _ = run(script, TAG_AT=SHA)
        self.assertEqual(code, 0)
        # The run checks what the owner would: the release is immutable, and its package is the attested one.
        for check in ("release verify v1.0.0 ", "release verify-asset v1.0.0 ", "attestation verify "):
            self.assertTrue([call for call in calls if call.startswith(check)], check)
        self.assertNotEqual(run(script, TAG_AT="beef")[0], 0)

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

    def test_the_guide_names_the_settings_the_workflow_cannot_read(self):
        guide = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8").split("## Releases\n", 1)[1]
        for setting in ("a required reviewer", "Enable release immutability", "Trusted Publishing policy",
                        "restrict creations"):
            self.assertIn(setting, guide.replace("\n", " "))

    def test_two_releases_never_run_at_once(self):
        self.assertRegex(self.text, r"\nconcurrency:\n  group: release\n  cancel-in-progress: false\n")


if __name__ == "__main__":
    unittest.main()
