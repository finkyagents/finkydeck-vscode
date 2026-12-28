""".github/workflows/release.yml: a release is built once, attested, held as a draft until the release
environment approves it, published to the Marketplace with no stored token, and only then made public."""

import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from pathlib import Path

from test_ci import PINNED, ROOT, WORKFLOWS, jobs, needs

from deck import config
from scripts import check_docs

RELEASE = WORKFLOWS / "release.yml"
SHA = "c0ffee" * 6 + "abcd"
PACKAGE = "finkydeck-1.0.0.vsix"
ENTRY = """## 1.0.0 (preview)

It runs on "macOS" and `Windows`; $HOME stays as written.

**Windows**

```markdown
## Not the next version
```

- No sandbox."""
CHANGELOG = f"# Changelog\n\nNewest first.\n\n## Unreleased\n\n{ENTRY}\n\n## 0.9.0 (preview)\n\n- Old.\n"


def package(changelog):
    """A built .vsix, as bytes, that holds `changelog`, or no changelog when it is None."""
    held = io.BytesIO()
    with zipfile.ZipFile(held, "w") as archive:
        archive.writestr(zipfile.ZipInfo("extension/package.json"), "{}")
        if changelog is not None:
            archive.writestr(zipfile.ZipInfo("extension/CHANGELOG.md"), changelog)
    return held.getvalue()


DIGEST = "sha256:" + hashlib.sha256(package(CHANGELOG)).hexdigest()
GOOD = f"true|v1.0.0|{PACKAGE} {DIGEST}"
# Answers what a step asks GitHub, as gh would after its --jq: the draft $DRAFT, and the tag's commit $TAG_AT,
# or $TAG_AFTER once the draft is published. gh run with the App's token logs "app: ", npx run with a token "npx<it>".
# `gh release verify` finds no attestation on its first $VERIFY_FAILS calls; sleep logs its wait instead of waiting.
GH = """#!/bin/sh
if [ "$GH_TOKEN" = app ]; then printf 'app: ' >> "$GH_LOG"; fi
printf '%s\\n' "$*" >> "$GH_LOG"
case "$*" in
  "release verify "*) [ "$(grep -c '^release verify ' "$GH_LOG")" -gt "$VERIFY_FAILS" ] || exit 1 ;;
  *matching-refs*) if grep -q draft=false "$GH_LOG"; then echo "$TAG_AFTER"; else echo "$TAG_AT"; fi ;;
  *"/releases -f "*) echo 42 ;;
  *"/releases/42 --jq"*) echo "$DRAFT" ;;
esac
"""
NPX = '#!/bin/sh\nprintf "npx${APP_TOKEN}${GH_TOKEN} %s\\n" "$*" >> "$GH_LOG"\n'
SLEEP = '#!/bin/sh\nprintf "sleep %s\\n" "$*" >> "$GH_LOG"\n'


def after_publishing(calls):
    """The indexes of the tag lookups made after the draft was published."""
    published = next(index for index, call in enumerate(calls) if "draft=false" in call)
    return [index for index, call in enumerate(calls) if index > published and "matching-refs" in call]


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


def run(script, changelog: str | None = CHANGELOG, **env):
    """Runs a step's script as Actions would, with gh and npx stubbed and a package that holds `changelog`;
    returns (exit code, calls, outputs)."""
    if sys.platform == "win32":
        raise unittest.SkipTest("the release runs its steps on macOS and Linux runners")
    with tempfile.TemporaryDirectory() as temp:
        bin_dir, out = Path(temp, "bin"), Path(temp, "output")
        bin_dir.mkdir()
        for name, stub in (("gh", GH), ("npx", NPX), ("sleep", SLEEP)):
            Path(bin_dir, name).write_text(stub, encoding="utf-8")
            Path(bin_dir, name).chmod(0o755)
        Path(bin_dir, "python").symlink_to(sys.executable)
        Path(temp, "dist").mkdir()
        Path(temp, "finkydeck").mkdir()
        for folder in ("dist", "finkydeck"):  # where a job downloads the package, and where the build job makes it
            Path(temp, folder, env.get("PACKAGE", PACKAGE)).write_bytes(package(changelog))
        out.touch()
        base = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}", "GH_LOG": str(Path(temp, "gh.log")),
                "GITHUB_REPOSITORY": "o/r", "GITHUB_SHA": SHA, "GITHUB_OUTPUT": str(out), "GITHUB_RUN_NUMBER": "7",
                "RUNNER_TEMP": temp, "TAG": "v1.0.0", "PACKAGE": PACKAGE, "TAG_AT": "", "TAG_AFTER": SHA,
                "GH_TOKEN": "actions", "APP_TOKEN": "app", "RELEASE": "42", "DRAFT": GOOD, "DRY_RUN": "false",
                "VERIFY_FAILS": "0", "NOTES": ENTRY}
        cwd = ROOT if "vscode/package.json" in script or "scripts/" in script else temp
        done = subprocess.run(["bash", "--noprofile", "--norc", "-e", "-c", script], cwd=cwd, env=base | env,
                              capture_output=True, text=True, check=False)
        log = Path(temp, "gh.log")
        calls = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        outputs, lines = {}, iter(out.read_text(encoding="utf-8").splitlines())
        for line in lines:
            if block := re.fullmatch(r"(\w+)<<(\w+)", line):
                outputs[block[1]] = "\n".join(iter(lines.__next__, block[2]))
            else:
                name, value = line.split("=", 1)
                outputs[name] = value
        return done.returncode, calls, outputs


class ReleaseWorkflow(unittest.TestCase):
    def setUp(self):
        self.text = RELEASE.read_text(encoding="utf-8")
        self.jobs = jobs(self.text)
        self.build = job_with(self.jobs, "python -m deck vscode --package-only")
        self.draft = job_with(self.jobs, "-F draft=true")
        self.release = job_with(self.jobs, "@vscode/vsce")
        self.script = step(self.jobs[self.release], "@vscode/vsce")

    def test_only_a_person_starts_it_never_a_tag_and_it_dry_runs_by_default(self):
        # A tag push could start a release nobody approved; the release creates its tag itself.
        on = self.text.split("\non:\n  workflow_dispatch:\n", 1)[1].split("\npermissions:", 1)[0]
        self.assertNotRegex(on, r"\n  (push|pull_request|release|schedule|workflow_run):")
        self.assertRegex(on, r"\n      dry_run:\n(        .*\n)*        type: boolean\n        default: true\n")
        self.assertIn("if: github.ref == 'refs/heads/main'", self.jobs[self.build])
        self.assertRegex(self.text, r"\nconcurrency:\n  group: release\n  cancel-in-progress: false\n")

    def test_the_steps_run_in_order(self):
        # Built and attested, then a draft, then the approved publish of that draft by its ID.
        self.assertIn(self.build, needs(self.jobs[self.draft]))
        self.assertIn(self.draft, needs(self.jobs[self.release]))
        self.assertIn("RELEASE: ${{ needs." + self.draft + ".outputs.release }}", self.jobs[self.release])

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
        for name in (name for name in self.jobs if name != self.build):
            with self.subTest(name):
                self.assertNotIn("deck vscode", self.jobs[name], "no other job builds the package")
                self.assertNotIn("actions/checkout@", self.jobs[name], "no other job runs the repository's code")

    def test_the_package_built_is_checked_before_it_goes_anywhere(self):
        # A dry run and a release alike: the step has no condition, and a failed check ends the job.
        steps = self.jobs[self.build].split("\n      - ")
        order = [next(index for index, text in enumerate(steps) if words in text) for words in (
            "vscode --package-only", "scripts/check_docs.py", "attest-build-provenance@", "upload-artifact@")]
        self.assertEqual(order, sorted(order))
        check = steps[order[1]]
        self.assertIn('--vsix "$RUNNER_TEMP/finkydeck/$PACKAGE" --tag "$TAG"', check)
        for output in ("PACKAGE: ${{ steps.tag.outputs.package }}", "TAG: ${{ steps.tag.outputs.tag }}"):
            self.assertIn(output, check)
        self.assertNotRegex(check, r"(?m)^ *(if|continue-on-error):")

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
        self.assertIn("PACKAGE: ${{ needs." + self.build + ".outputs.package }}", body)
        self.assertEqual(permissions(body), {"contents": "write"})
        code, calls, outputs = run(step(body, "-F draft=true"), DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertIn(f"-f target_commitish={SHA} -f name=v1.0.0 -F draft=true -F prerelease=true", calls[1])
        self.assertIn(f"releases/42/assets?name={PACKAGE} -H Content-Type: application/octet-stream --input dist/{PACKAGE}",
                      calls[-1])
        self.assertEqual(outputs, {"release": "42"})
        # GitHub keeps a tag that exists and ignores the draft's target, so the release would name another commit.
        code, calls, _ = run(step(body, "-F draft=true"), TAG_AT="beef")
        self.assertNotEqual(code, 0)
        self.assertEqual(len(calls), 1, "it creates no draft")

    def draft_from(self, changelog, **env):
        """The step that reads the notes from the package built, then the draft step if it passed, as the jobs run."""
        read = 'exec 3>&1 >> "$GH_LOG"\n' + step(self.jobs[self.build], "--notes")
        code, calls, outputs = run(read, changelog, **env)
        if code:
            return code, calls, outputs
        return run(step(self.jobs[self.draft], "-F draft=true"), changelog, NOTES=outputs["notes"], **env)

    def test_the_drafts_notes_start_with_the_versions_changelog_entry(self):
        self.assertIn("notes: ${{ steps.notes.outputs.notes }}", self.jobs[self.build])
        self.assertIn(f"NOTES: ${{{{ needs.{self.build}.outputs.notes }}}}", self.jobs[self.draft])
        # GitHub puts the body it is given before the list of pull requests it generates.
        for dry_run in ("true", "false"):
            with self.subTest(dry_run=dry_run):
                code, calls, _ = self.draft_from(CHANGELOG, DRY_RUN=dry_run)
                self.assertEqual(code, 0)
                self.assertIn(f"-F generate_release_notes=true -f body={ENTRY} --jq .id\n", "\n".join(calls))
        # The entry this repository would release now, and none of the one before it. An example of a heading in
        # that entry is no release.
        version = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))["version"]
        changelog = (ROOT / "vscode" / "CHANGELOG.md").read_text(encoding="utf-8")
        with_example = re.sub(rf"(?m)^## {re.escape(version)}\b.*$", "\\g<0>\n\n```\n## 2.0.0\n```", changelog, count=1)
        self.assertNotEqual(with_example, changelog)
        for name, said in (("as it is", changelog), ("with an example heading", with_example)):
            with self.subTest(name):
                code, calls, _ = self.draft_from(said, PACKAGE=f"finkydeck-{version}.vsix")
                self.assertEqual(code, 0)
                body = "\n".join(calls).split(" -f body=")[1].split(" --jq .id")[0]
                self.assertTrue(body.startswith(f"## {version}"), body)
                released = [heading for heading, _ in check_docs.sections(said) if re.match(r"\d+\.\d+\.\d+", heading)]
                after = [heading for heading, _ in check_docs.sections(body)]
                self.assertEqual(after, released[:1])
                self.assertTrue(said[said.index(body) + len(body):].lstrip().startswith(
                    f"## {released[1]}" if released[1:] else ""), "the entry is whole")

    def test_only_a_real_closing_fence_and_a_real_heading_bound_the_entry(self):
        for name, said in (
                ("backticks indented as code", "```\n    ```\n## Still the example\n```"),
                ("quoted backticks in a fence", "```\n> ```\n## Still the example\n```"),
                ("a fence marker in a comment", "<!--\n```\n-->\n\n- New."),
                ("a comment opened after text", "- New. <!-- not yet:\n~~~\n-->"),
                ("an indented closing fence", "```\nx\n   ```"),
                ("a fence in a list", "- ```\n  x\n  ```"),
                ("a fence in a quote", "> ```\n> x\n> ```"),
                ("a fence under a list item", "- New.\n\n  ```\n  x\n     ```"),
                ("backticks four spaces in, below an indented fence", "   ```\n    ```\n## Still the example\n   ```"),
                ("a comment's end between backticks", "<!-- ` --> `\n\n```\n## Still the example\n```\n\n<!-- on -->")):
            entry = f"## 1.0.0 (preview)\n\n{said}"
            with self.subTest(name):
                code, calls, _ = self.draft_from(f"# Changelog\n\n{entry}\n\n## 0.9.0 (preview)\n\n- Old.\n")
                self.assertEqual(code, 0)
                self.assertIn(f" -f body={entry} --jq .id\n", "\n".join(calls))

    def test_a_package_without_the_versions_changelog_entry_gets_no_draft(self):
        for name, changelog in (("no changelog", None), ("an empty one", ""),
                                ("other versions", CHANGELOG.replace("## 1.0.0 ", "## 1.0.01 ")),
                                ("a smaller heading", CHANGELOG.replace("## 1.0.0 ", "### 1.0.0 ")),
                                ("only an example", f"# Changelog\n\n```\n{CHANGELOG.replace('```', '')}```\n")):
            for dry_run in ("true", "false"):
                with self.subTest(name, dry_run=dry_run):
                    code, calls, outputs = self.draft_from(changelog, DRY_RUN=dry_run)
                    self.assertNotEqual(code, 0)
                    self.assertFalse([call for call in calls if "/releases" in call], "it creates no draft")
                    self.assertTrue([call for call in calls if call.startswith("::error::") and "1.0.0" in call])
                    self.assertEqual(outputs, {})
        # The draft step refuses too, so that no draft holds GitHub's list alone.
        code, calls, outputs = run(step(self.jobs[self.draft], "-F draft=true"), NOTES="")
        self.assertNotEqual(code, 0)
        self.assertFalse([call for call in calls if "/releases" in call])
        self.assertEqual(outputs, {})

    def test_only_the_approved_job_holds_the_app_key_and_no_job_writes_more_than_it_needs(self):
        body = self.jobs[self.release]
        self.assertRegex(body, r"\n    environment: release\n")
        self.assertEqual(re.findall(r"secrets\.\w+", self.text), ["secrets.RELEASE_APP_KEY"])
        self.assertIn("secrets.RELEASE_APP_KEY", body)
        app = body.split("actions/create-github-app-token@", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("client-id: ${{ vars.RELEASE_APP_CLIENT_ID }}", app)
        self.assertIn("permission-contents: write", app)
        self.assertIn("\npermissions: {}\n", self.text)
        self.assertEqual(permissions(body), {"contents": "read", "id-token": "write", "attestations": "read"})
        writers = {name for name, job in self.jobs.items() if "write" in permissions(job).values()}
        self.assertEqual(writers, {self.build, self.draft, self.release})

    def test_a_release_sends_and_publishes_only_the_attested_package_at_the_commit_built(self):
        code, calls, _ = run(self.script)
        self.assertEqual(code, 0)
        order = [next(index for index, call in enumerate(calls) if call.startswith(start)) for start in (
            "attestation verify dist/", "app: api repos/o/r/releases/42 --jq", "npx --yes @vscode/vsce@",
            "app: api --method PATCH", "release verify v1.0.0 ", "release verify-asset v1.0.0 ")]
        self.assertEqual(order, sorted(order))
        self.assertRegex(calls[order[2]], r"publish --oidc --packagePath dist/" + re.escape(PACKAGE) + "$")
        # Every field a draft's editor could move is set again as it is published.
        self.assertEqual(calls[order[3]], "app: api --method PATCH repos/o/r/releases/42 -F draft=false -f tag_name=v1.0.0 "
                         f"-f target_commitish={SHA} -F prerelease=false -f make_latest=true --silent")
        self.assertNotRegex(self.script, r"--pat|VSCE_PAT|--azure-credential")
        self.assertNotEqual(run(self.script, TAG_AFTER="beef")[0], 0, "the published tag names another commit")

    def test_it_waits_a_bounded_time_for_the_release_attestation(self):
        # GitHub makes an immutable release's attestation a moment after it publishes the release, so the first
        # verify can find none. The step's own output goes to the log, beside the calls, to read its error.
        script = 'exec >> "$GH_LOG"\n' + self.script
        code, calls, _ = run(script, VERIFY_FAILS="3")
        self.assertEqual(code, 0)
        verifies = [index for index, call in enumerate(calls) if call.startswith("release verify v1.0.0 ")]
        self.assertEqual(len(verifies), 4)
        self.assertEqual([call for call in calls if call.startswith("sleep")], ["sleep 5"] * 3)
        asset = [index for index, call in enumerate(calls) if call.startswith("release verify-asset ")]
        self.assertEqual(len(asset), 1)
        self.assertGreater(asset[0], verifies[-1], "it checks the asset once the release verifies")
        tag_checks = after_publishing(calls)
        self.assertEqual(len(tag_checks), 1)
        self.assertGreater(tag_checks[0], verifies[-1], "it checks the tag's commit once the release verifies")
        self.assertLess(tag_checks[0], asset[0])
        # An attestation that never comes still fails the run, after about a minute, naming the release.
        code, calls, _ = run(script, VERIFY_FAILS="1000")
        self.assertNotEqual(code, 0)
        tries = [call for call in calls if call.startswith("release verify v1.0.0 ")]
        waits = [int(call.split()[1]) for call in calls if call.startswith("sleep")]
        self.assertGreater(len(tries), 1)
        self.assertLessEqual(len(tries), 15)
        self.assertEqual(len(waits), len(tries) - 1)
        self.assertLessEqual(sum(waits), 90)
        self.assertFalse([call for call in calls if call.startswith("release verify-asset")])
        self.assertFalse(after_publishing(calls), "it checks no tag when the release never verifies")
        self.assertTrue([call for call in calls if call.startswith("::error::") and "v1.0.0" in call])

    def test_a_dry_run_publishes_a_prerelease_and_nothing_to_the_marketplace(self):
        code, calls, _ = run(self.script, DRY_RUN="true")
        self.assertEqual(code, 0)
        self.assertFalse([call for call in calls if call.startswith("npx")])
        self.assertIn("-F prerelease=true -f make_latest=false --silent", next(c for c in calls if "PATCH" in c))
        setup = self.jobs[self.release].split("actions/setup-node@", 1)[1].split("\n      - ", 1)[0]
        self.assertIn("if: ${{ !inputs.dry_run }}", setup)

    def test_a_changed_draft_or_a_tag_already_there_stops_it_before_the_marketplace(self):
        changed = {
            "published": {"DRAFT": f"false|v1.0.0|{PACKAGE} {DIGEST}"},
            "another tag": {"DRAFT": f"true|v2.0.0|{PACKAGE} {DIGEST}"},
            "another file": {"DRAFT": f"true|v1.0.0|{PACKAGE} sha256:{'0' * 64}"},
            "a file added": {"DRAFT": f"{GOOD},notes.txt sha256:{'0' * 64}"},
            "a tag pushed": {"TAG_AT": "beef"},
        }
        for name, env in changed.items():
            with self.subTest(name):
                code, calls, _ = run(self.script, **env)
                self.assertNotEqual(code, 0)
                self.assertFalse([call for call in calls if call.startswith("npx") or "draft=false" in call])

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
                        "Restrict creations", "RELEASE_APP_KEY", "RELEASE_APP_CLIENT_ID"):
            self.assertIn(setting, guide.replace("\n", " "))


class ReleasedVersion(unittest.TestCase):
    """The version a release tags is the one package.json names: the lockfile and the changelog's newest entry
    must say it too, since the Marketplace shows that changelog beside the package."""

    def setUp(self):
        self.package = json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))
        changelog = (ROOT / "vscode" / "CHANGELOG.md").read_text(encoding="utf-8")
        self.entries = re.findall(r"^## (\d+)\.(\d+)\.(\d+)( \(preview\))?$", changelog, re.MULTILINE)

    def test_the_lockfile_names_the_version_of_package_json(self):
        lock = json.loads((ROOT / "vscode" / "package-lock.json").read_text(encoding="utf-8"))
        self.assertEqual((lock["version"], lock["packages"][""]["version"]), (self.package["version"],) * 2)

    def test_the_changelog_opens_with_the_version_released(self):
        self.assertTrue(self.entries, "the changelog has no version entry")
        newest = ".".join(self.entries[0][:3])
        self.assertEqual(newest, self.package["version"])
        # A 0.x release is a preview, and the Marketplace marks it one from package.json.
        self.assertEqual(bool(self.entries[0][3]), self.package.get("preview", False))
        self.assertEqual(self.package.get("preview", False), newest.startswith("0."))

    def test_the_changelog_lists_its_versions_newest_first(self):
        versions = [tuple(int(part) for part in entry[:3]) for entry in self.entries]
        self.assertEqual(versions, sorted(set(versions), reverse=True))

    def test_the_first_release_names_settings_the_deck_has(self):
        # A setting the release notes name must be one the Settings tab shows. Which agent works and which
        # reviews is a setting a first run picks from the agents it finds, so the notes name both roles' settings,
        # and the usage limit with its night rule.
        keys = {item.key for item in config.SCHEMA}
        named = set(re.findall(r"`([a-z_]+(?:\.[a-z_]+)*)(?: = [^`]*)?`", self.first()))
        settings = {"worker.agent", "reviewer.agent", "stop_at_percent", "night"}
        self.assertLessEqual(settings, named)
        self.assertLessEqual(settings, keys)

    def test_the_first_release_says_the_worker_reviews_when_no_other_agent_can(self):
        # A first run picks a worker only from the agents that can work, and with no other reviewer found the
        # worker reviews too; Codex alone, which only reviews, leaves the defaults in place.
        self.assertEqual(config.first_roles({"codex"}), {})
        self.assertEqual(config.first_roles({"copilot"})["reviewer"], {"agent": "copilot"})
        sentences = [sentence for sentence in self.sentences() if "first run" in sentence]
        self.assertEqual(len(sentences), 1)
        self.assertIn("the worker reviews", sentences[0])

    def test_the_first_release_states_the_usage_limit_with_its_night_rule(self):
        # stop_at_percent holds only the agent whose window is that full, and at night a Claude Code window that
        # resets before morning may be used up: the bullet that names one names the other. Only Claude Code's
        # windows follow the night rule, so the sentence that states it names Claude Code.
        bullets = [bullet for bullet in self.first().split("\n- ") if "`stop_at_percent`" in bullet]
        self.assertEqual(len(bullets), 1)
        nights = [sentence for sentence in self.sentences() if "`night`" in sentence]
        self.assertEqual(len(nights), 1)
        self.assertIn(nights[0], " ".join(bullets[0].split()))
        self.assertIn("Claude Code window", nights[0])

    def first(self):
        """The changelog's entry for the first public release, its heading left out."""
        changelog = (ROOT / "vscode" / "CHANGELOG.md").read_text(encoding="utf-8")
        return re.split(r"^## 0\.3\.0.*$", changelog, flags=re.MULTILINE)[1].split("\n## ", 1)[0]

    def sentences(self):
        """The first release's entry as sentences, each on one line."""
        return re.split(r"(?<=\.) ", " ".join(self.first().split()))


if __name__ == "__main__":
    unittest.main()
