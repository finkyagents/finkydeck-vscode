"""The documentation against the code: each deck setting, VS Code setting and API call is described, the
links between the documents resolve, docs/ can be read on its own, and both READMEs state the platforms the
same way."""

import json
import posixpath
import re
import shlex
import struct
import tempfile
import tomllib
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

from support import command_line

from deck import config, preflight, reviewers, system, tasks, tools, vsix, web
from scripts.check_docs import NOTICE, anchors, links, prose

ROOT = Path(__file__).resolve().parent.parent
DOCS = ["README.md", "vscode/README.md", "SECURITY.md", "CONTRIBUTING.md",
        *sorted(path.relative_to(ROOT).as_posix() for path in (ROOT / "docs").glob("**/*.md"))]
PLATFORM = "macOS and Windows (public preview)"
# An inline link or image: its destination, which spaces and one line ending may precede, then a title in quotes
# or parentheses, or none. A backslash escapes a character of the title, its closing mark included.
LINK = re.compile(r"""\[[^\]]*\]\([ \t]*(?:\n[ \t]*)?([^)\s]+)(?:\s+(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|\((?:\\.|[^()\\])*\)))?\s*\)""")
IMAGE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
PNG = b"\x89PNG\r\n\x1a\n"
MARK = "docs/images/finkydeck-mark.svg"
# The latest release that has its tag, which the README and the development notice link. package.json names the next version
# before the release creates its tag, so this moves only once that release is published.
PUBLISHED = "v0.4.0"
# Where a new user starts in a published release's own files, when that is not docs/getting-started.md.
STARTS = {"v0.3.0": "vscode/README.md#get-started"}
# Where a published release says which systems it runs on, when that is not docs/getting-started.md.
REQUIREMENTS = {"v0.3.0": "vscode/README.md#requirements"}


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class DocumentsTest(unittest.TestCase):
    def test_each_document_is_there(self):
        for path in (*DOCS[:4], "docs/settings.md", "docs/board.md", "docs/api.md", "docs/public-private.md",
                     "docs/workflows.md", "docs/index.md", "docs/getting-started.md", "docs/first-task.md"):
            with self.subTest(path=path):
                self.assertTrue((ROOT / path).is_file())

    def test_relative_links_resolve(self):
        for path in DOCS:
            for target in LINK.findall(prose(read(path))):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(path=path, target=target):
                    file, _, anchor = target.partition("#")
                    where = (ROOT / path).parent / file if file else ROOT / path
                    self.assertTrue(where.exists(), f"{path} links to {target}, which is not there")
                    if anchor and where.suffix == ".md":
                        self.assertIn(anchor, anchors(where.read_text(encoding="utf-8")))

    def test_the_extension_readme_states_the_platforms(self):
        text = read("vscode/README.md")
        self.assertIn(PLATFORM, text)
        self.assertRegex(text, r"Linux and WSL are not supported")


def targets(text):
    """Every address a page points at, as the documents' own check reads them."""
    return [link.target for link in links(text)]


def there(root, path):
    """Whether a file or folder is under root with exactly this spelling, on a disk that ignores case too."""
    for name in path.split("/"):
        if not root.is_dir() or name not in {entry.name for entry in root.iterdir()}:
            return False
        root /= name
    return True


def within(page, path):
    """Where a relative destination on `page`, a path in docs/, leads, or None when it leaves the folder."""
    inside = posixpath.normpath(posixpath.join(posixpath.dirname(page), path)) if path else page
    return None if path.startswith("/") or inside.split("/")[0] == ".." else inside


class GuidesTest(unittest.TestCase):
    """docs/ is published on its own as well as read on GitHub: its pages reach each other inside the folder,
    and the rest of the repository at the tag of the version package.json names."""

    def setUp(self):
        self.package = json.loads(read("vscode/package.json"))
        self.tag = f"v{self.package['version']}"
        self.pages = sorted((ROOT / "docs").glob("**/*.md"))

    def assert_anchor(self, file, anchor):
        if anchor:
            self.assertIn(anchor, anchors(file.read_text(encoding="utf-8")))

    def test_the_index_links_each_guide(self):
        linked = {target.partition("#")[0] for target in targets(read("docs/index.md"))}
        guides = {page.relative_to(ROOT / "docs").as_posix() for page in self.pages} - {"index.md"}
        self.assertLessEqual({"getting-started.md", "board.md", "workflows.md", "public-private.md", "settings.md", "api.md"}, guides)
        self.assertLessEqual(guides, linked)

    def test_a_relative_link_stays_in_the_folder(self):
        docs = ROOT / "docs"
        for page in self.pages:
            for target in targets(page.read_text(encoding="utf-8")):
                if re.match(r"[a-z]+:", target):
                    continue
                with self.subTest(page=page.name, target=target):
                    path, _, anchor = target.partition("#")
                    inside = within(page.relative_to(docs).as_posix(), path)
                    self.assertIsNotNone(inside, "it leaves docs/")
                    self.assertTrue(there(docs, inside), "docs/ holds no file of that name")
                    self.assert_anchor(docs / inside, anchor)

    def test_a_link_with_a_title_cannot_leave_the_folder(self):
        for title in ('"Policy"', "'Policy'", "(Policy)"):
            with self.subTest(title=title):
                found = targets(f"[Security](../SECURITY.md {title})")
                self.assertEqual(found, ["../SECURITY.md"])
                self.assertIsNone(within("index.md", found[0]))

    def test_an_escaped_title_or_a_space_before_the_destination_cannot_hide_a_link(self):
        for inside in (r'''../SECURITY.md "Security \"policy\""''', "../SECURITY.md 'The deck\\'s policy'",
                       r"../SECURITY.md (Security \(policy\))", " ../SECURITY.md", "\n  ../SECURITY.md",
                       "\n    ../SECURITY.md", "\n\t../SECURITY.md"):
            with self.subTest(inside=inside):
                found = targets(f"[Security]({inside})")
                self.assertEqual(found, ["../SECURITY.md"])
                self.assertIsNone(within("index.md", found[0]))

    def test_a_blank_line_ends_the_paragraph_and_the_link_with_it(self):
        for inside in ("\n\n../SECURITY.md", "\n \n../SECURITY.md", "\n\n    ../SECURITY.md"):
            with self.subTest(inside=inside):
                self.assertEqual(targets(f"[Security]({inside})"), [])

    def test_a_link_in_an_indented_code_block_is_an_example(self):
        block = "    [Security](../SECURITY.md)\n    [Security](../SECURITY.md)\n"
        for before in ("", "Text.\n\n", "## Heading\n"):
            with self.subTest(before=before):
                self.assertEqual(targets(before + block), [])

    def test_the_quickstart_states_the_platforms_and_that_a_release_may_have_fewer(self):
        start = " ".join(section(read("docs/index.md"), "New to FinkyDeck").split())
        self.assertIn("macOS or Windows", start)
        self.assertIn(f"what release {PUBLISHED.removeprefix('v')} does not have", start)

    def test_a_version_bump_leaves_the_notice_on_the_published_release(self):
        self.tag = "v999.0.0"
        self.test_the_index_opens_with_a_notice_a_site_can_leave_out()

    def test_a_link_to_the_repository_names_this_version_s_tag(self):
        # Read against this checkout, so an address whose tag is not published yet is checked before it is.
        repository = f"{vsix.links(self.package)['github']}/"
        found = set()
        for page in self.pages:
            for target in targets(NOTICE.sub("", page.read_text(encoding="utf-8"))):
                if not target.startswith(repository) or target == f"{repository}releases":  # the list of them all
                    continue
                with self.subTest(page=page.name, target=target):
                    address, _, anchor = target.removeprefix(repository).partition("#")
                    kind, tag, path = address.split("/", 2)
                    self.assertEqual(tag, self.tag)
                    self.assertTrue(there(ROOT, path), "the repository holds no such file")
                    self.assertEqual(kind == "tree", (ROOT / path).is_dir(), "a folder is under tree/, a file is not")
                    self.assert_anchor(ROOT / path, anchor)
                    found.add(path)
        self.assertLessEqual({"SECURITY.md", "config.example.toml"}, found)

    def test_file_names_are_safe_in_an_address(self):
        for file in (ROOT / "docs").glob("**/*"):
            with self.subTest(file=file.name):
                self.assertRegex(file.name, r"\A[a-z0-9-]+(\.[a-z]+)?\Z")

    def test_the_index_opens_with_a_notice_a_site_can_leave_out(self):
        text = read("docs/index.md")
        blocks = NOTICE.findall(text)
        self.assertEqual((len(blocks), text.count("development-notice:")), (1, 2))
        self.assertRegex(text, r"\A# [^\n]+\n\n<!-- development-notice:start -->\n")
        lines = blocks[0].strip().splitlines()
        self.assertTrue(all(line.startswith(">") for line in lines), "the notice is one block quote")
        said = " ".join(line.removeprefix(">").strip() for line in lines)
        self.assertIn("If you are reading this on the `main` branch", said)  # true at a release tag as well
        self.assertIn(f"{vsix.links(self.package)['github']}/tree/{PUBLISHED}/docs", LINK.findall(said))
        rest = NOTICE.sub("", text)
        self.assertNotIn("`main`", rest)
        self.assertRegex(rest, r"\A# [^\n]+\n\n+\w")


class SettingsDocTest(unittest.TestCase):
    def test_each_deck_setting_is_described(self):
        text = read("docs/settings.md")
        for item in config.SCHEMA:
            with self.subTest(key=item.key):
                self.assertIn(f"`{item.key}`", text)

    def test_each_agent_s_least_version_is_the_one_the_deck_checks(self):
        from deck import tools, workers

        rows = re.findall(r"^\| ([^|`]+) \| `(\d+\.\d+\.\d+)` \|", read("docs/settings.md"), re.MULTILINE)
        self.assertEqual(dict(rows), {workers.label(name): least for name, least in tools.LEAST.items()})

    def test_a_windows_path_written_by_hand_is_shown_in_a_form_toml_reads(self):
        text = " ".join(section(read("docs/settings.md"), "Changing `config.toml`").split())
        self.assertIn("single quotes", text)
        self.assertIn("forward slashes", text)
        shown = re.findall(r"`(path = [^`]+)`", text)
        self.assertEqual([tomllib.loads(line)["path"] for line in shown], ["D:\\work\\demo", "D:/work/demo"])
        with self.assertRaises(tomllib.TOMLDecodeError):  # the form that does not load, as the text says
            tomllib.loads('path = "D:\\work\\demo"')

    def test_each_vscode_setting_is_described(self):
        package = json.loads(read("vscode/package.json"))
        text = read("docs/settings.md")
        for key in package["contributes"]["configuration"]["properties"]:
            with self.subTest(key=key):
                self.assertIn(f"`{key}`", text)


def api_calls():
    """Each call the deck answers, as "METHOD /api/path", with a task's id written <id>."""
    calls = {f"{method} {path}" for method, path in web.DECK_CALLS}
    calls |= {f"{method} {path}" for method, paths in web.BOARD_ROUTES.items() for path in paths}
    calls |= {f"{method} {path}" for method, path in web.UNLOCKED_CALLS}
    calls |= {"GET /api/events", "GET /api/task/<id>"}
    actions = re.search(r"\(\?:/\(([^)]+)\)\)", web.TASK_PATH.pattern)
    assert actions is not None
    for action in actions[1].split("|"):
        calls.add(f"{'GET' if action in web.TASK_READS else 'POST'} /api/task/<id>/{action}")
    return calls


def documented(text, call):
    """Whether a code span names the call whole: its method and path, then the span's end or a query."""
    return re.search(rf"`{re.escape(call)}[`?]", text) is not None


class ApiDocTest(unittest.TestCase):
    def test_each_call_is_described(self):
        text = read("docs/api.md")
        calls = api_calls()
        self.assertIn("POST /api/task/<id>/accept", calls)
        for call in sorted(calls):
            with self.subTest(call=call):
                self.assertTrue(documented(text, call), f"docs/api.md does not describe {call}")

    def test_a_longer_route_does_not_describe_a_shorter_one(self):
        text = "| `POST /api/task/<id>/accept` | Accept |\n| `GET /api/board?owner=&number=` | A board |"
        self.assertTrue(documented(text, "POST /api/task/<id>/accept"))
        self.assertTrue(documented(text, "GET /api/board"))
        self.assertFalse(documented(text, "POST /api/task"))
        self.assertFalse(documented(text, "GET /api/task/<id>"))


class CommandsDocTest(unittest.TestCase):
    def test_each_command_is_listed(self):
        cli = command_line()

        text = read("docs/api.md")
        actions = next(action for action in cli.parser()._actions if action.dest == "action").choices
        self.assertIn("workflows", actions)
        for name in actions:
            with self.subTest(name=name):
                self.assertIn(f"`python3 -m deck {name}", text)


def section(text, heading):
    """A document's text under one heading, up to the next heading of any level."""
    found = re.search(rf"^#+ {re.escape(heading)}\n(.*?)(?=^#|\Z)", text, re.MULTILINE | re.DOTALL)
    assert found is not None, heading
    return found[1]


def node_floor():
    """The oldest Node.js 22 that every package in the extension's lockfile accepts, as "22.<minor>"."""
    engines = re.findall(r'"node": "([^"]+)"', read("vscode/package-lock.json"))
    minors = [int(minor) for engine in engines for minor in re.findall(r"\^22\.([0-9]+)", engine)]
    return f"22.{max(minors)}"


class ClaimsTest(unittest.TestCase):
    """What the documents promise matches what the deck does."""

    def test_sessions_get_only_the_environment_the_security_policy_names(self):
        text = section(read("SECURITY.md"), "Secrets")
        self.assertNotIn("inherit the deck's environment", text)
        for key in {*tools.TEST_ENV, *tools.AGENT_BASE, *tools.WINDOWS_BASE, "pass_env"}:
            self.assertIn(f"`{key}`", text)
        for prefix in (*tools.GITHUB_ENV, *(prefix for own in tools.AGENT_OWN.values() for prefix in own)):
            self.assertIn(f"`{prefix}*`", text)
        self.assertIn(f"`{tools.SUPERVISOR_RESTART}`", text)

    def test_redaction_names_what_keeps_its_text(self):
        redaction = section(read("SECURITY.md"), "Redaction")
        for kept in ("Board content", "Source files", "transcript"):
            self.assertIn(kept, redaction)
        self.assertNotIn("No secret is stored in plain text", read("SECURITY.md"))
        self.assertNotIn("redacted from everything", read("README.md"))
        self.assertNotIn("never carry a secret", read("docs/api.md"))

    def test_the_deny_list_is_not_a_promise_about_the_issue_text(self):
        self.assertNotIn("text never reach", read("docs/public-private.md"))
        self.assertIn("does not compare the change with the private issue's text", read("docs/public-private.md"))
        self.assertNotIn("title and text out of everything", read("README.md"))

    def test_the_extension_readme_has_key_settings_and_troubleshooting(self):
        text = read("vscode/README.md")
        own = json.loads(read("vscode/package.json"))["contributes"]["configuration"]["properties"]
        keys = re.findall(r"^\| `(finkydeck\.[\w.]+)`", section(text, "Settings"), re.MULTILINE)
        self.assertGreaterEqual(len(keys), 4)
        self.assertLessEqual(set(keys), set(own))
        trouble = section(text, "Troubleshooting")
        self.assertIn("Show the deck's log", trouble)
        self.assertIn("python3 -m deck doctor", trouble)

    def test_a_new_folder_s_trust_is_explained_before_the_step_that_needs_it(self):
        # VS Code turns the extension off in a folder that is not trusted, so nothing of FinkyDeck's can say so there.
        package = json.loads(read("vscode/package.json"))
        self.assertIs(package["capabilities"]["untrustedWorkspaces"]["supported"], False)
        for page, title, step in (("docs/getting-started.md", "2. Start the deck", "Open **FinkyDeck** in the Activity Bar"),
                                  ("docs/first-task.md", "2. Add it to FinkyDeck", "run **FinkyDeck: Add workspace folder")):
            with self.subTest(page=page):
                before, found, _ = " ".join(section(read(page), title).split()).partition(step)
                self.assertTrue(found)
                self.assertRegex(before, r"may open in Restricted Mode with no question")
                self.assertRegex(before, r"FinkyDeck is not in the Activity Bar until")
                self.assertRegex(before, r"\*\*Manage\*\*[^.]*, then \*\*Trust\*\*")
                self.assertNotIn("when VS Code asks", read(page))

    def test_a_dismissed_banner_does_not_leave_a_setup_step_without_a_way_to_trust(self):
        add = "FinkyDeck: Add workspace folder"
        for page, title, step in (("docs/getting-started.md", "2. Start the deck", "Open **FinkyDeck**"),
                                  ("docs/getting-started.md", "3. Add your project", add),
                                  ("docs/first-task.md", "2. Add it to FinkyDeck", add)):
            with self.subTest(page=page, title=title):
                before, found, _ = " ".join(section(read(page), title).split()).partition(step)
                self.assertTrue(found)
                self.assertRegex(before, r"\*\*Restricted Mode\*\* in the Status Bar, then \*\*Trust\*\*")

    def test_both_troubleshooting_tables_have_the_same_row_for_restricted_mode(self):
        rows = [[line for line in section(read(page), title).splitlines() if line.startswith("|") and "Restricted Mode" in line]
                for page, title in (("docs/getting-started.md", "When something is missing"),
                                    ("vscode/README.md", "Troubleshooting"))]
        self.assertEqual(len(rows[0]), 1)
        self.assertEqual(rows[0], rows[1])
        self.assertRegex(rows[0][0], r"not in the Activity Bar.*\*\*Manage\*\*[^.]*, then \*\*Trust\*\*")
        # A task's worktree opens the same way, and there the answer is to leave it restricted.
        self.assertRegex(rows[0][0], r"your own project's checkout.*\*\*Trust\*\*")
        self.assertRegex(rows[0][0], r"Do not trust a task's worktree.*task page and its diffs")

    def test_both_guides_say_claude_code_s_trust_is_per_repository_where_they_name_trust_folder(self):
        for page, title in (("docs/getting-started.md", "5. Finish Setup"),
                            ("docs/getting-started/agent-assisted-setup.md", "Check")):
            with self.subTest(page=page):
                _, found, after = " ".join(section(read(page), title).split()).partition("**Trust folder**")
                self.assertTrue(found)
                self.assertRegex(after, r"Claude Code keeps trust for each repository")
                self.assertRegex(after, r"trusted folder above[^.]* does not cover[^.]* clone inside it")
                self.assertRegex(after, r"each repository in the project.s \[`add_dirs`\]\(\S+\) needs its own")
                # An add_dirs folder that trust already covers passes the check, so no row is promised for each.
                self.assertRegex(after, r"each folder that \*\*Setup\*\*( or `doctor`)? reports as untrusted")
                self.assertNotRegex(after, r"(row|line) of its own")

    def test_the_row_for_an_untrusted_folder_covers_a_project_inside_a_trusted_one(self):
        row, = (line for line in section(read("docs/getting-started.md"), "When something is missing").splitlines()
                if line.startswith("| *Claude Code does not trust"))
        self.assertRegex(row, r"\*\*Trust folder\*\* under \*\*Setup\*\*")
        self.assertRegex(row, r"project is inside a folder you already trust[^.]*each repository")

    def test_the_test_sandbox_reaches_loopback(self):
        self.assertNotIn("cannot reach the network", read("vscode/README.md"))
        self.assertIn("loopback", read("vscode/README.md"))

    def test_only_the_settings_tab_reloads_a_running_deck(self):
        text = section(read("docs/settings.md"), "Changing `config.toml`")
        self.assertNotIn("then ask a running deck", text)
        self.assertIn("`deck config` and an\nedit by hand only write the file", text)

    def test_add_dirs_names_the_settings_it_needs(self):
        text = section(read("docs/settings.md"), "Extra folders for the worker")
        gaps = tasks.read_only_gaps({}, ROOT)
        names = {name for gap in gaps for name in re.findall(r"(?:sandbox|permissions)\.[\w.]+", gap)}
        self.assertIn("sandbox.filesystem.denyWrite", names)
        for name in names:
            self.assertIn(f"`{name}", text)
        self.assertIn("Needs `settings`", read("docs/settings.md"))

    def test_review_rounds_counts_the_first_round(self):
        row = re.search(r"^\| `review_rounds` .*$", read("docs/settings.md"), re.MULTILINE)
        assert row is not None
        self.assertIn("including the first", row[0])
        self.assertIn(f"`{config.DEFAULTS['review_rounds']}` allows two revisions", row[0])

    def test_each_agents_windows_gate_its_own_stage(self):
        text = section(read("docs/settings.md"), "Usage limits and slots")
        self.assertIn("gate new worker sessions", text)
        self.assertIn("gate new reviews", text)
        self.assertNotIn("nothing new starts", text)

    def test_run_ready_names_its_batch_and_time_limits(self):
        text = section(read("docs/board.md"), "Run ready and Keep going")
        self.assertIn(f"at most {web.READY_MOST} tickets", text)
        self.assertIn(f"{web.READY_SECONDS} seconds", text)
        self.assertNotIn("starts every unblocked ticket", read("README.md"))

    def test_undo_and_from_guard_no_concurrent_change(self):
        self.assertNotIn("nobody moved the card", read("docs/board.md"))
        self.assertIn("Undo can overwrite it", read("docs/board.md"))
        self.assertIn("guards no write", read("docs/api.md"))

    def test_merge_names_what_waiting_for_the_checks_needs(self):
        for path, text in (("docs/api.md", read("docs/api.md")), ("vscode/README.md", read("vscode/README.md"))):
            self.assertIn("auto-merge", text, path)
            self.assertIn("plain merge", text, path)

    def test_contributing_names_the_node_the_lockfile_needs(self):
        self.assertIn(f"Node.js {node_floor()} or newer", read("CONTRIBUTING.md"))
        self.assertRegex(read(".github/workflows/ci.yml"), r"node-version: 22\b")


def stage_brief(stage, skill="pack-skill", project=None, **task):
    """What a session that runs `stage` with the skill `skill` is sent, in a project that names it for every stage,
    with `project`'s settings and the task's own `task` fields over a task queued with deck add."""
    cfg = config.DEFAULTS | {"projects": {"demo": config.PROJECT | {
        "path": ROOT, "test": "make test", "workflows": dict.fromkeys(config.WORKFLOWS, skill)} | (project or {})}}
    spec = "specs/section-b-phase-1.md"
    task = {"id": 1, "project": "demo", "kind": stage, "title": "A title", "prompt": "Section B, Phase 1",
            "branch": "deck/1", "round": 1, "spec_path": spec} | task
    if stage == "tickets":  # Cut tickets queues a command that types the skill and the merged spec's path
        task |= {"kind": "command", "prompt": f"/{skill} {spec}", "stage": "tickets"}
    return tasks.brief(cfg, task, skill=skill)


SENDS = "docs/privacy.md"
HOST = re.compile(r"https?://([a-z0-9-]+(?:\.[a-z0-9-]+)+)", re.IGNORECASE)
NAMESPACES = {"schemas.microsoft.com", "schemas.openxmlformats.org"}  # XML names in the .vsix manifest, never fetched


def sends_rows():
    """The page's table, as (from, to, what) for each row below its heading."""
    rows = [line.strip("|").split("|") for line in read(SENDS).splitlines() if line.startswith("| ")]
    return [tuple(cell.strip() for cell in row) for row in rows[1:] if len(row) == 3]


def shipped_sources():
    """The deck's modules and the extension's scripts, the code a user runs; tests and node_modules aside."""
    return [*sorted((ROOT / "deck").glob("*.py")), *sorted((ROOT / "vscode").glob("*.js")),
            *sorted((ROOT / "vscode" / "media").glob("*.js"))]


class SendsWhereTest(unittest.TestCase):
    """docs/privacy.md states what FinkyDeck sends where, and names each host the shipped code has an address for, so
    a new one cannot be added without the statement saying so."""

    def test_the_security_policy_and_the_extension_readme_lead_to_the_statement(self):
        self.assertIn("(docs/privacy.md)", read("SECURITY.md"))
        listing = section(read("vscode/README.md"), "Privacy and security")
        for page in ("SECURITY.md", SENDS):
            self.assertIn(f"(../{page})", listing)

    def test_each_host_in_the_code_is_named(self):
        page = read(SENDS)
        for path in shipped_sources():
            text = path.read_text(encoding="utf-8").replace("\\", "")  # a regular expression's escaped dots
            for host in sorted({host.lower() for host in HOST.findall(text)} - NAMESPACES):
                with self.subTest(path=path.relative_to(ROOT).as_posix(), host=host):
                    self.assertIn(f"`{host}`", page)

    def test_it_says_there_is_no_telemetry(self):
        self.assertRegex(read(SENDS), r"no telemetry")

    def test_it_names_the_destinations_not_on_github(self):
        """A log GitHub redirects to another host, and a push to a remote not on GitHub, leave the machine for a
        host neither GitHub's API nor an agent's service: the opening says so, and each has its own row."""
        opening = read(SENDS).split("\n|", 1)[0]
        self.assertRegex(opening, r"redirect")
        self.assertRegex(opening, r"not on GitHub")
        self.assertTrue(any("redirect" in to and "log" in what for _, to, what in sends_rows()))
        self.assertTrue(any("not on GitHub" in to and "push" in what for _, to, what in sends_rows()))

    def test_it_names_the_webhook_and_what_a_notice_leaves_out(self):
        """Notices go to an address the owner gives, which is not GitHub's: the opening says so, and a row says what goes."""
        self.assertRegex(read(SENDS).split("\n|", 1)[0], r"webhook")
        what, = (what for _, to, what in sends_rows() if "webhook" in to)
        self.assertRegex(what, r"title")
        self.assertRegex(what, r"[Nn]o issue text")

    def test_it_says_when_the_deck_reads_a_push_address_not_on_github(self):
        """The deck keeps the push address it first reads for a checkout and remote for the rest of its run, and reads
        a project added while it runs when it loads it then, after it started."""
        self.assertTrue(hasattr(config.push_address, "cache_info"), "the page says the deck keeps the first read")
        push = " ".join(what for _, to, what in sends_rows() if "not on GitHub" in to)
        self.assertRegex(push, r"first read[^.]*checkout and remote")
        self.assertNotIn("when the deck started", push)

    def test_it_says_which_credential_each_github_call_carries(self):
        """The App's manifest code goes with no sign-in; a JWT the App's key signs mints its installation tokens."""
        github = " ".join(what for _, to, what in sends_rows() if "`api.github.com`" in to)
        self.assertRegex(github, r"one-time code[^.]*no sign-in")
        self.assertRegex(github, r"JWT[^.]*private key[^.]*installation token")

    def test_it_names_what_reaches_an_agent(self):
        """A failed check's log goes into a Fix checks brief, and Claude Code reads a project's add_dirs folders."""
        agents = " ".join(what for source, _, what in sends_rows() if "worker" in source)
        self.assertRegex(agents, r"log[^.]*\*\*Fix checks\*\*")
        self.assertRegex(agents, r"Claude Code[^.]*`add_dirs`")

    def test_the_extension_ships_no_npm_package(self):
        package = json.loads(read("vscode/package.json"))
        self.assertFalse(package.get("dependencies"), "the page says the .vsix carries no npm package")
        self.assertIn("no npm package", read(SENDS))


class WorkflowsDocTest(unittest.TestCase):
    """docs/workflows.md, the contract a stage skill keeps, against the briefs the deck sends and the checker."""

    def test_each_stage_has_its_section(self):
        text = section(read("docs/workflows.md"), "What each stage receives")
        self.assertEqual(re.findall(r"^### `(\w+)`$", read("docs/workflows.md"), re.MULTILINE), list(config.WORKFLOWS))
        self.assertTrue(text.strip())

    def test_a_stage_falls_back_to_the_deck_brief_where_its_setting_says_so(self):
        for stage in config.WORKFLOWS:
            with self.subTest(stage=stage):
                said = "the deck's brief" in config.SETTINGS[("project", f"workflows.{stage}")].help
                self.assertEqual("deck's own brief" in section(read("docs/workflows.md"), f"`{stage}`"), said)

    def test_each_brief_carries_the_contract_the_document_states(self):
        contract = section(read("docs/workflows.md"), "The contract")
        for promise in (tasks.REPORT, "Do not push", "AskUserQuestion", "--no-ask-user"):
            self.assertIn(promise, contract)
        for stage in ("research", "dev", "spec", "decision"):
            with self.subTest(stage=stage):
                brief = stage_brief(stage)
                self.assertIn("Commit your work on this branch. Do not push, open a pull request or switch branches.", brief)
                self.assertIn(f"write {tasks.REPORT} at the top of the worktree and leave it uncommitted", brief)
        for stage in ("spec", "decision"):
            self.assertIn("AskUserQuestion", stage_brief(stage))

    def test_a_spec_skill_is_typed_and_a_tickets_skill_gets_the_spec_path_alone(self):
        self.assertTrue(stage_brief("spec").startswith("/pack-skill Section B, Phase 1\n"))
        self.assertIn("`/<skill> <task>`", section(read("docs/workflows.md"), "`spec`"))
        self.assertEqual(stage_brief("tickets"), "/pack-skill specs/section-b-phase-1.md")
        self.assertIn("`/<skill> <spec path>`", section(read("docs/workflows.md"), "`tickets`"))

    def test_the_document_names_each_check_the_checker_makes(self):
        cli = command_line()

        text = section(read("docs/workflows.md"), "Checking a folder")
        self.assertIn("python3 -m deck workflows check", text)
        for words, _ in cli.LANDING:
            with self.subTest(words=words):
                self.assertIn(f"`{words}`", text)
        self.assertIn("(workflows.md)", read("docs/index.md"))
        self.assertIn("(workflows.md)", read("docs/settings.md"))


    def test_a_brief_carries_the_issue_and_earlier_answers_only_when_the_task_has_them(self):
        direct = stage_brief("dev")
        backed = stage_brief("dev", issue=7, issue_text="> The issue's body", messages=[{"text": "Keep it small"}])
        for words in ("GitHub issue", "The issue's body", "What the owner told earlier sessions"):
            with self.subTest(words=words):
                self.assertNotIn(words, direct)
                self.assertIn(words, backed)
        text = " ".join(section(read("docs/workflows.md"), "What each stage receives").split())
        self.assertIn("a task queued with `python3 -m deck add` has none", text)
        # The brief quotes only the comments of the authors the deck trusts, as the document names them.
        self.assertEqual(tools.TRUSTED, ("OWNER", "MEMBER", "COLLABORATOR"))
        self.assertIn("its body and the comments of its repository's owner, members and collaborators", text)

    def test_each_deck_add_the_document_shows_is_a_whole_command(self):
        cli = command_line()

        commands = re.findall(r"`python3 -m deck (add [^`]*)`", read("docs/workflows.md"))
        self.assertGreaterEqual(len(commands), 2)
        for command in commands:
            with self.subTest(command=command):
                self.assertEqual(cli.parser().parse_args(shlex.split(command)).action, "add")

    def test_a_public_projects_brief_keeps_the_issue_out_as_the_document_says(self):
        for stage in ("research", "dev", "spec", "decision"):
            with self.subTest(stage=stage):
                brief = stage_brief(stage, project={"issues_repo": "octo/planning"}, issue=7)
                self.assertIn("Never write an issue number", brief)
                self.assertIn("Its first line is `# ` and the pull request's title", brief)
                for words in ("that repository's name or paths", "text from the issue or its spec"):
                    self.assertIn(words, " ".join(brief.split()))
        contract = " ".join(section(read("docs/workflows.md"), "The contract").split())
        self.assertIn("never writes the issue's number, its repository's name or paths, a research or spec ID, "
                      "or text from the issue or its spec", contract)
        # The scan holds only what a pattern on the project's deny list matches.
        self.assertIn("(public-private.md#the-deny-list)", contract)
        self.assertIn("only what a pattern names", contract)
        self.assertNotIn("holds the task when one names something private", contract)
        self.assertIn("## The deny list", read("docs/public-private.md"))

    def test_a_skill_outside_skills_path_is_found_where_the_worker_looks(self):
        intro = " ".join(read("docs/workflows.md").partition("\n## ")[0].split())
        self.assertIn("A Claude Code worker then looks", intro)
        self.assertIn("a Copilot worker where Copilot loads skills", intro)
        self.assertIn("(settings.md#skills-from-outside-the-repository)", intro)

    def test_only_a_decision_brief_and_a_command_reply_wait_for_the_owner_when_a_turn_ends(self):
        from deck import copilot

        self.assertEqual(copilot.Copilot().ended([], 0), ("done", ""))  # a Copilot turn never reads as waiting
        for kind, changed, outcome in (("dev", False, "collected"), ("research", True, "collected"),
                                       ("decision", False, "answered"), ("decision", True, "collected"),
                                       ("command", False, "answered")):
            with self.subTest(kind=kind, changed=changed):
                task = {"kind": kind}
                with (patch.object(tasks, "count_usage"), patch.object(tasks, "hear", return_value=([], 0)),
                      patch.object(tasks, "changed", return_value=changed), patch.object(tasks, "collect") as collect):
                    tasks.finish_turn({}, task)
                self.assertEqual("collected" if collect.called else task["state"], outcome)
        contract = " ".join(section(read("docs/workflows.md"), "The contract").split())
        for words in ("collects a finished turn as finished work", "has no live question tool",
                      "a question it cannot settle goes in `DECK_REPORT.md`", "a `decision` session's first turn",
                      "a `tickets` command's reply"):
            with self.subTest(words=words):
                self.assertIn(words, contract)
        self.assertNotIn("Copilot's turns never wait", contract)  # its decision and tickets turns do
        # The two turns that wait come before the report is named as the place for a question, so a decision
        # skill on Copilot does not write a file before its brief.
        self.assertLess(contract.index("a `tickets` command's reply"),
                        contract.index("a question it cannot settle goes in `DECK_REPORT.md`"))

    def test_a_revision_round_starts_as_review_rounds_revise_on_and_send_back_say(self):
        self.assertTrue(tasks.revises({"review_rounds": 2}, {"round": 1}))
        self.assertFalse(tasks.revises({"review_rounds": 2}, {"round": 2}))
        self.assertFalse(tasks.revises({"review_rounds": 2}, {"round": 1, "sent_back": {"round": 1}}))
        rounds = " ".join(section(read("docs/workflows.md"), "Revision rounds").split())
        self.assertNotIn("is tested, when the project has a `test` command, then reviewed", rounds)
        for agent, reviewed in (("codex", True), ("", False)):
            with self.subTest(agent=agent), patch.object(tasks, "begin_review") as review:
                task = {"project": "demo", "round": 1}
                tasks.after_tests({"projects": {"demo": {"reviewer": {"agent": agent}}}}, task)
                self.assertEqual(review.called, reviewed)
                self.assertEqual(task.get("state"), None if reviewed else "ready")
        with tempfile.TemporaryDirectory() as temp:  # a failed run goes to Ready or a revision, never to review
            run = Path(temp) / "tests-2.json"
            run.write_text(json.dumps({"passed": False, "seconds": 1}), encoding="utf-8")
            task = {"project": "demo", "round": 2}
            with (patch.object(tasks, "tests_file", return_value=run), patch.object(tasks.tools, "running", return_value=False),
                  patch.object(tasks, "begin_review") as review):
                tasks.step_testing({"review_rounds": 2, "projects": {"demo": {"reviewer": {"agent": "codex"}}}}, task)
            self.assertFalse(review.called)
            self.assertEqual(task["state"], "ready")
        for words in ("`review_rounds`", "`revise_on`", "**Send back**", "comes to you as Ready",
                      "when the project has a reviewer, `reviewer.agent`", "A failed run is not reviewed"):
            with self.subTest(words=words):
                self.assertIn(words, rounds)
        self.assertTrue(tasks.revises({"review_rounds": 2}, {"round": 3, "lint_fixes": 2}))
        self.assertTrue(tasks.lint_revises({"lint_rounds": 2}, {"round": 9, "lint_fixes": 1}))
        self.assertFalse(tasks.lint_revises({"lint_rounds": 2}, {"round": 3, "lint_fixes": 2}))
        self.assertFalse(tasks.lint_revises({"lint_rounds": 2}, {"round": 1, "sent_back": {"round": 1}}))
        for words in ("`lint_rounds`", "uses up none of the `review_rounds`"):
            with self.subTest(words=words):
                self.assertIn(words, rounds)
        spec = " ".join(section(read("docs/workflows.md"), "`spec`").split())
        self.assertIn("between the task's base and the branch", spec)

    def test_the_guide_gives_the_severities_in_the_words_every_reviewer_gets(self):
        findings = json.loads(tools.SCHEMA.read_text(encoding="utf-8"))["properties"]["findings"]
        meaning = findings["items"]["properties"]["severity"]["description"].splitlines()
        self.assertEqual(tuple(line.split(":")[0] for line in reversed(meaning)), tasks.SEVERITIES)
        guide = " ".join(section(read("docs/workflows.md"), "What a finding's severity means").split())
        for line in meaning:
            name, _, words = line.partition(": ")
            with self.subTest(severity=name):
                self.assertIn(f"- **{name}**: {words}", guide)
        for choice in config.SETTINGS["deck", "revise_on"].choices:
            self.assertIn(f"`{choice}`", guide)
    def test_revise_on_is_described_the_same_everywhere_and_only_while_a_round_is_left(self):
        said = ("While the deck has an automatic revision round left, a finding at least this serious starts one: warning "
                "lets only suggestions through to you, critical lets warnings through too. With no round left, as with "
                "review_rounds = 1 or after a round you sent back, every finding comes to you")
        places = {"Settings": config.SETTINGS["deck", "revise_on"].help, "sample config": read("config.example.toml"),
                  "settings guide": read("docs/settings.md"),
                  "workflows guide": section(read("docs/workflows.md"), "What a finding's severity means")}
        for place, text in places.items():
            with self.subTest(place=place):
                self.assertIn(said, " ".join(text.replace("`", "").split()))



class LifecycleTest(unittest.TestCase):
    """How a task moves, in docs/workflows.md, against the deck's states and what each allows."""

    def test_each_state_has_its_row_with_what_the_deck_allows_in_it(self):
        table = section(read("docs/workflows.md"), "How a task moves")
        found = {name: does for name, does in re.findall(r"^\| ([^|]+?) \| [^|]+ \| ([^|]+?) \|$", table, re.MULTILINE)
                 if name != "State" and set(name) != {"-"}}
        agents = {"worker": "*Worker*", "reviewer": "*Reviewer*"}
        self.assertEqual(set(found), {label.format(**agents) for label in tasks.LABELS.values()})
        buttons = {"accept": "**Accept**", "revise": "**Send back**", "reject": "**Reject**", "retry": "**Retry**", "merge": "**Merge**",
                   "fix": "**Fix checks**", "resolve": "**Resolve**", "close": "**Close task**", "cut": "**Cut tickets**"}
        cfg = {"projects": {"demo": {"workflows": {"tickets": "cut-it"}}}}
        for state, label in tasks.LABELS.items():
            task = {"state": state, "kind": "spec", "project": "demo", "checks": "failing", "conflicts": True}
            with self.subTest(state=state):
                offered = {button for button in buttons.values() if button in found[label.format(**agents)]}
                self.assertEqual(offered, {buttons[name] for name in web.allowed(task, cfg)})

    def test_a_windows_project_is_held_for_either_command_the_sandbox_runs(self):
        rows_ = section(read("docs/workflows.md"), "How a task moves")
        row, = [line for line in rows_.splitlines() if line.startswith("| Running tests ")]
        with patch.object(system, "SANDBOX", False):
            for key in ("test", "prepare"):
                with self.subTest(key=key):
                    self.assertIsNotNone(preflight.sandbox_check("widget", config.PROJECT | {key: "make it"}))
                    self.assertIn(f"`{key}`", row)
        self.assertIn("`test` or `prepare` is held before it starts", row)

    def test_an_open_pull_request_is_read_as_often_as_it_says(self):
        after = " ".join(section(read("docs/workflows.md"), "Once the pull request is open").split())
        self.assertEqual((tasks.pr_wait({"checks": "running"}), tasks.pr_wait({"checks": "failing"})), (60, 300))
        self.assertIn("each minute", after)
        self.assertIn("every five minutes", after)
        self.assertIn("`fix_checks_rounds`", after)


class ReadmeTest(unittest.TestCase):
    """The README is a first visit's page: what FinkyDeck is, how to install it and where to go next. It says nothing
    that holds for one release only, and leads to the guides of the published one, not to those on main."""

    REPOSITORY = "https://github.com/finkyagents/finkydeck-vscode"
    MARKETPLACE = "https://marketplace.visualstudio.com/items?itemName=finkyagents.finkydeck"

    def setUp(self):
        whole = read("README.md")
        self.marks = re.findall(r"<img\b[^>]*>", whole)
        self.text = re.sub(r"<img\b[^>]*> ?", "", whole, count=1)
        self.links = targets(self.text)

    def test_its_one_picture_is_the_mark_in_the_title(self):
        self.assertEqual(self.marks, [f'<img src="{MARK}" alt="" width="36" align="top">'])
        self.assertTrue(read("README.md").startswith(f"# {self.marks[0]} FinkyDeck\n"))
        self.assertTrue((ROOT / MARK).is_file())

    def test_it_is_short_prose_and_links(self):
        self.assertLess(len(LINK.sub("", self.text).split()), 200)
        for mark, what in (("\n|", "a table"), ("```", "a code block"), ("<!--", "a placeholder"), ("![", "a picture or badge"),
                           ("<img", "a picture or badge")):
            with self.subTest(what=what):
                self.assertNotIn(mark, self.text)

    def test_installing_is_one_marketplace_link_with_the_release_as_the_fallback(self):
        install = LINK.findall(section(self.text, "Install"))
        self.assertEqual(install, [self.MARKETPLACE, f"{self.REPOSITORY}/releases/latest"])
        self.assertEqual(self.links.count(self.MARKETPLACE), 1)

    def test_it_sends_a_reader_to_the_published_platforms_before_either_download(self):
        """The release on offer may run on fewer systems than main does, so this page names none that it may not."""
        before = self.text[:self.text.index("\n## Install")]
        self.assertNotRegex(before, r"macOS|Windows")
        self.assertIn("desktop VS Code", before)
        self.assertRegex(before, r"Linux and WSL are not supported")
        requirements = REQUIREMENTS.get(PUBLISHED, "docs/getting-started.md#before-you-start")
        self.assertEqual(LINK.findall(before), [f"{self.REPOSITORY}/blob/{PUBLISHED}/{requirements}"])
        self.assertRegex(" ".join(before.split()), r"Marketplace or (from )?a `\.vsix`")

    def test_getting_started_is_in_the_published_release(self):
        start = STARTS.get(PUBLISHED, "docs/getting-started.md")
        self.assertEqual(LINK.findall(section(self.text, "Get started")),
                         [f"{self.REPOSITORY}/blob/{PUBLISHED}/{start}", f"{self.REPOSITORY}/tree/{PUBLISHED}/docs"])

    def test_no_link_leads_to_the_guides_in_development(self):
        for target in self.links:
            with self.subTest(target=target):
                self.assertNotRegex(target, r"\A(\./)?(docs|vscode)\b|/(blob|tree|raw)/(?!v\d)")
                pinned = re.search(r"/(?:blob|tree|raw)/([^/]+)", target)
                self.assertIn(pinned and pinned[1], (None, PUBLISHED))

    def test_no_release_is_named_outside_an_address(self):
        said = re.sub(r"\]\([^)]*\)", "]", self.text).replace("Apache-2.0", "")
        self.assertNotRegex(said, r"\bv?\d+\.\d+")

    def test_it_leads_to_help_security_contributing_and_the_license(self):
        self.assertLessEqual({f"{self.REPOSITORY}/issues", "SECURITY.md", "CONTRIBUTING.md", "LICENSE"}, set(self.links))

    def test_contributing_says_what_each_folder_holds(self):
        text = section(read("CONTRIBUTING.md"), "What is in this repository")
        for folder in ("deck", "vscode", "docs"):
            self.assertIn(f"(`{folder}/`)", text)

    def test_the_deck_from_a_checkout_is_run_with_whole_commands(self):
        cli = command_line()

        commands = re.findall(r"^python3 -m deck (.+?)(?: +#.*)?$", section(read("CONTRIBUTING.md"), "Working on the deck"), re.MULTILINE)
        self.assertLessEqual({"init", "add-project", "app", "signin", "doctor", "serve", "add", "list"},
                             {command.split()[0] for command in commands})
        for command in commands:
            with self.subTest(command=command):
                cli.parser().parse_args(shlex.split(command))
        self.assertNotIn("python3 -m deck add-project", read("README.md"))  # in one place

    def test_the_extension_readme_does_not_turn_the_review_off_with_the_key_the_role_replaced(self):
        self.assertNotIn("review = false", read("vscode/README.md"))
        self.assertIn("`reviewer.agent`", read("vscode/README.md"))


class DocumentationRuleTest(unittest.TestCase):
    """A change's documents come in its own pull request. The rule reaches everyone who writes or reviews one: a person
    through CONTRIBUTING.md, an agent through AGENTS.md, and both through the pull request template."""

    HOME = "What a change updates"
    TEMPLATE = ".github/PULL_REQUEST_TEMPLATE.md"

    def setUp(self):
        self.rule = section(read("CONTRIBUTING.md"), self.HOME)

    def test_the_template_keeps_its_headings_and_asks_for_the_documents_under_the_checks(self):
        text = read(self.TEMPLATE)
        self.assertEqual(re.findall(r"^## (.+)$", text, re.MULTILINE),
                         ["Why the change", "Special things to note", "Change outline", "Acceptance checks", "Findings not built"])
        checks = section(text, "Acceptance checks")
        self.assertRegex(checks, r"(?m)^Documentation: <!-- ")  # outside the comment, so that a blank answer shows
        self.assertRegex(checks, r"docs/settings\.md")  # an answer that names pages
        self.assertRegex(checks, r"(?m)^ *none: ")  # and one that says why there are none

    def test_agents_and_contributors_are_sent_to_the_same_rule(self):
        address = f"CONTRIBUTING.md#{next(iter(anchors(f'## {self.HOME}')))}"
        self.assertIn(address, targets(section(read("AGENTS.md"), "Documentation")))
        self.assertIn(address, read(self.TEMPLATE))
        for text in (section(read("AGENTS.md"), "Documentation"), self.rule):
            self.assertIn("same pull request", " ".join(text.split()))
            self.assertIn("`Documentation:`", text)

    def test_the_rule_names_every_guide_and_the_files_that_go_with_them(self):
        named = {target.partition("#")[0] for target in targets(self.rule)}
        guides = {path for path in DOCS if path.startswith("docs/")}
        self.assertLessEqual(guides | {"README.md", "vscode/README.md", "vscode/CHANGELOG.md", "SECURITY.md",
                                       "config.example.toml", "vscode/test/fixtures/settings.json"}, named)

    def test_a_change_to_an_agents_role_is_sent_to_the_pages_that_say_which_agent_to_install(self):
        row = next(line for line in self.rule.splitlines() if line.startswith("| What an agent can do"))
        self.assertLessEqual({"docs/getting-started.md#before-you-start", "docs/first-task.md#accounts-and-agents"},
                             set(targets(row)))

    def test_between_releases_only_the_readmes_links_to_a_version_are_fixed(self):
        policy = " ".join(section(read("CONTRIBUTING.md"), "One branch").split())
        self.assertIn("links that select a published version stay as they are between releases", policy)
        self.assertIn("essential entry information", policy)

    def test_the_guides_have_one_branch_and_a_site_gets_only_a_published_tag_with_its_commit(self):
        policy = " ".join(section(read("CONTRIBUTING.md"), "One branch").split())
        for said in ("`main`", "**Unreleased**", "no documentation branch"):
            self.assertIn(said, policy)
        after = " ".join(section(read("CONTRIBUTING.md"), "After a release").split())
        handoff = after[after.index("5. Hand a site"):]
        for said in ("the published tag and the full commit from step 1, always as a pair", "only once steps 1 to 3 hold"):
            self.assertIn(said, handoff)
        refused = re.search(r"Never hand it [^.]*\.", handoff)
        self.assertIsNotNone(refused)
        for said in ("a dry run's tag", "a tag or commit alone"):  # in the refusal itself, not anywhere in the step
            self.assertIn(said, refused[0])

    def test_the_check_before_the_tag_exists_is_shown_with_the_tag_it_will_have(self):
        self.assertRegex(section(read("CONTRIBUTING.md"), "Before a release"),
                         r"(?m)^    python3 scripts/check_docs\.py --vsix \S+finkydeck-<version>\.vsix --tag v<version>$")


class ListingTest(unittest.TestCase):
    """The extension's README and description as the Marketplace shows them, against the version they describe."""

    def setUp(self):
        self.package = json.loads(read("vscode/package.json"))
        self.text = read("vscode/README.md")
        self.listing = vsix.readme(self.text, self.package)

    def test_each_link_to_the_repository_is_to_a_file_of_this_version(self):
        # Read against this checkout: the tag is made only when the release is published.
        repository = f"{vsix.links(self.package)['github']}/"
        found = set()
        for target in targets(self.listing):
            if not target.startswith(repository) or target in (f"{repository}issues", f"{repository}releases"):
                self.assertRegex(target, r"\A(https://|http://127\.0\.0\.1:|#)")
                continue
            with self.subTest(target=target):
                address, _, anchor = target.removeprefix(repository).partition("#")
                kind, tag, path = address.split("/", 2)
                self.assertEqual((kind, tag), ("raw" if path.endswith(".png") else "blob", f"v{self.package['version']}"))
                self.assertTrue(there(ROOT, path) and (ROOT / path).is_file(), "the repository holds no such file")
                if anchor:
                    self.assertIn(anchor, anchors(read(path)))
                found.add(path)
        self.assertLessEqual({"SECURITY.md", "docs/index.md", "docs/getting-started.md", "docs/settings.md", SENDS}, found)

    def test_the_source_links_the_repository_s_files_by_relative_path(self):
        self.assertNotRegex(self.text, r"finkydeck-vscode/(blob|tree|raw)/")

    def test_the_first_screen_leads_to_setup_limits_and_help(self):
        opening = self.text[:self.text.index("![")]
        for heading in ("Requirements", "Get started", "Limitations", "Help"):
            with self.subTest(heading=heading):
                self.assertIn(f"(#{heading.lower().replace(' ', '-')})", opening)
                self.assertTrue(section(self.text, heading).strip())
        self.assertIn(f"{vsix.links(self.package)['github']}/issues", section(self.text, "Help"))

    def test_the_agents_table_gives_each_role_the_agents_it_can_have_and_its_default(self):
        names = {"claude": "Claude Code", "codex": "Codex", "copilot": "Copilot CLI"}
        table = {cells[0]: cells[1:] for cells in re.findall(r"^\| (\w+) \| ([^|]+) \| ([^|]+) \|", section(self.text, "Agents"), re.MULTILINE)}
        for role, agents in (("Worker", config.WORKERS), ("Reviewer", tuple(reviewers.REVIEWERS))):
            with self.subTest(role=role):
                able, default = table[role]
                self.assertEqual({key for key, name in names.items() if name in able}, set(agents))
                self.assertEqual(default, names[config.DEFAULTS[role.lower()]["agent"]])

    def test_the_first_start_passes_over_an_agent_it_cannot_use(self):
        said = " ".join(section(self.text, "Agents").split())
        self.assertRegex(said, r"first \*\*Start the deck\*\*[^.]*passing over[^.]*Claude Code or Codex that is signed out")
        self.assertRegex(said, r"first \*\*Start the deck\*\*[^.]*installed[^.]*can send a prompt to")
        self.assertRegex(said, r"Copilot's sign-in is not read")
        self.assertRegex(said, r"no worker[^.]*defaults stay")
        for agent in ("claude", "codex"):
            self.assertIn(agent, tools.AGENT_LOGIN)
        self.assertNotIn("copilot", tools.AGENT_LOGIN)
        self.assertEqual(config.first_roles({"codex"}), {})

    def test_the_description_names_each_agent_that_works_or_reviews(self):
        for agent in {*config.WORKERS, *reviewers.REVIEWERS}:
            self.assertIn(agent, self.package["description"].lower())

    def test_what_windows_does_with_a_project_s_commands_is_among_the_limitations(self):
        limits = " ".join(section(self.text, "Limitations").split())
        self.assertRegex(limits, r"Windows[^|]*`test` or `prepare`[^.]*held before it starts")
        self.assertRegex(limits, r"`lint`[^.]*skipped")
        with patch.object(system, "SANDBOX", False):
            for key, held in (("test", True), ("prepare", True), ("lint", False)):
                self.assertEqual(preflight.sandbox_check("widget", config.PROJECT | {key: "make it"}) is not None, held)

    def test_the_limitations_say_a_copilot_task_is_held_for_add_dirs(self):
        limits = " ".join(section(self.text, "Limitations").split())
        self.assertRegex(limits, r"Copilot task[^.]*sets `add_dirs` is held[^.]*[.;][^.]*[Ee]mpty")

    def test_the_package_check_is_for_the_builder_s_home_folder_on_any_system(self):
        package = " ".join(section(read("SECURITY.md"), "The package").split())
        self.assertIn("builder's home folder", package)
        self.assertIn("`--checkout`", package)
        self.assertNotRegex(package, r"\bMac\b")

    def test_nothing_is_said_of_a_mac_that_holds_on_windows_too(self):
        for path in ("vscode/README.md", "SECURITY.md"):
            self.assertNotRegex(read(path), r"\b(your|slow) Mac\b", path)


class ScreenshotsTest(unittest.TestCase):
    """The pictures of the UI: real PNGs in docs/images, none left as a placeholder, and in the extension's
    README one of each view, at addresses the Marketplace can load from the version's tag."""

    def images(self, path):
        return [(alt, target) for alt, target in IMAGE.findall(prose(read(path))) if not re.match(r"[a-z]+:", target)]

    def test_the_extension_readme_keeps_no_screenshot_placeholder(self):
        self.assertFalse(vsix.PLACEHOLDER in read("vscode/README.md"), "the .vsix is not built while one is left")

    def test_each_screenshot_is_a_described_png_under_half_a_megabyte(self):
        for path in DOCS:
            for alt, target in self.images(path):
                with self.subTest(path=path, target=target):
                    file = ((ROOT / path).parent / target).resolve()
                    self.assertEqual(file.parent, ROOT / "docs" / "images")
                    self.assertEqual(file.suffix, ".png")
                    self.assertTrue(file.read_bytes().startswith(PNG))
                    self.assertLess(file.stat().st_size, 500_000)
                    self.assertGreater(len(alt.split()), 3, "the alt text says what the picture shows")

    def test_each_picture_in_docs_images_is_shown_or_named(self):
        named = "\n".join(read(path) for path in DOCS)
        for file in sorted((ROOT / "docs" / "images").glob("*.png")):
            with self.subTest(file=file.name):
                self.assertRegex(named, rf"(?:docs/|\]\()images/{re.escape(file.name)}")  # from a page in docs/, images/ alone

    def test_the_task_page_screenshot_shows_a_review_the_deck_takes(self):
        # The task page's picture is taken from this data in the browser harness, so what the listing shows is a
        # verdict and findings the deck would accept from a reviewer, with the status it gives them.
        detail = json.loads(read("docs/images/task-page.json"))
        review = {key: detail["review"][key] for key in ("verdict", "summary")} | {"findings": detail["findings"]}
        self.assertEqual(tools.review_problem(review), "")
        task = {"worker": detail["agents"]["worker"].lower(), "review": detail["review"], "tests": detail["tests"]}
        self.assertEqual(web.ready_status(task), (detail["tone"], detail["status"]))
        self.assertEqual(detail["agents"]["reviewed_by"], detail["findings_by"])

    def test_the_extension_readme_shows_each_view(self):
        shown = {Path(target).name for _, target in self.images("vscode/README.md")}
        self.assertLessEqual({"overview.png", "board-grouped.png", "task-page.png", "settings.png"}, shown)

    def test_the_board_screenshot_says_it_shows_areas(self):
        # The picture is taken from the harness board whose cards have areas, and its alt text tells a reader so.
        alts = [alt for alt, target in self.images("vscode/README.md") if Path(target).name == "board-grouped.png"]
        self.assertEqual(len(alts), 1)
        self.assertIn("area", alts[0])

    def test_the_listing_loads_each_image_from_the_version_tag(self):
        package = json.loads(read("vscode/package.json"))
        tag = f"{vsix.links(package)['github']}/raw/v{package['version']}/"
        listing = vsix.readme(read("vscode/README.md"), package)
        urls = [target for _, target in IMAGE.findall(listing)]
        self.assertTrue(urls)
        for url in urls:
            with self.subTest(url=url):
                self.assertTrue(url.startswith(tag), url)
                self.assertTrue((ROOT / url.removeprefix(tag)).is_file())

    def test_contributing_names_the_social_preview(self):
        text = read("CONTRIBUTING.md")
        self.assertTrue("docs/images/social-preview.png" in text and "Social preview" in text,
                        "CONTRIBUTING.md says where the social preview is and where to upload it")
        data = (ROOT / "docs" / "images" / "social-preview.png").read_bytes()
        self.assertTrue(data.startswith(PNG))
        self.assertEqual(struct.unpack(">II", data[16:24]), (1280, 640))
        self.assertLess(len(data), 1_000_000)


def pixels(data):
    """A PNG's size and a reader of its pixels, for the only kind used here: 8-bit RGBA, not interlaced."""
    width, height, *kind = struct.unpack(">IIBBBBB", data[16:33 - 4])
    if kind != [8, 6, 0, 0, 0]:
        raise ValueError(f"not an 8-bit RGBA PNG: {kind}")
    packed, at = b"", 8
    while at < len(data):
        size = int.from_bytes(data[at:at + 4])
        if data[at + 4:at + 8] == b"IDAT":
            packed += data[at + 8:at + 8 + size]
        at += size + 12
    raw, stride, rows = zlib.decompress(packed), width * 4, [bytes(width * 4)]
    for y in range(height):
        start = y * (stride + 1)
        rows.append(unfiltered(raw[start], raw[start + 1:start + 1 + stride], rows[-1]))
    return (width, height), lambda x, y: tuple(rows[y + 1][x * 4:x * 4 + 4])


def unfiltered(kind, line, above):
    """One row of a PNG as pixels: each byte was stored as its difference from its neighbours."""
    out = bytearray()
    for i, byte in enumerate(line):
        left, up, corner = (out[i - 4], above[i], above[i - 4]) if i >= 4 else (0, above[i], 0)
        nearest = min((left, up, corner), key=lambda near: abs(left + up - corner - near))
        out.append((byte + (0, left, up, (left + up) // 2, nearest)[kind]) & 255)
    return bytes(out)


class MarkTest(unittest.TestCase):
    """The product's mark: the colour drawing it is kept as, and the Marketplace icon exported from it."""

    COBALT, LIGHT, WHITE = "#002FFC", "#72A8FF", "#FFFFFF"

    def test_the_drawing_has_two_cards_and_the_connection_in_its_three_colours(self):
        self.assertEqual(re.findall(r'<path fill="([^"]+)"', read(MARK)), [self.COBALT, self.LIGHT, self.WHITE])
        self.assertNotRegex(read(MARK), r"<(text|rect|circle|image)\b")

    def test_it_is_the_activity_bar_s_silhouette(self):
        # That one is a single colour, so the connection is a hole in its top card.
        top, lower, connection = re.findall(r' d="([^"]+)"', read(MARK))
        self.assertEqual(re.findall(r' d="([^"]+)"', read("vscode/media/deck.svg")), [top + connection, lower])

    def test_the_marketplace_icon_is_exported_from_it(self):
        size, pixel = pixels((ROOT / "vscode/media/icon.png").read_bytes())
        self.assertEqual(size, (256, 256))
        left, top, side, _ = (float(n) for n in re.search(r'viewBox="([^"]+)"', read(MARK))[1].split())
        clear = None
        for what, x, y, colour in (("top card", 4, 8.5, self.COBALT), ("lower card", 12, 19.5, self.LIGHT),
                                   ("top node", 12, 6.6, self.WHITE), ("left node", 8.3, 10, self.WHITE),
                                   ("right node", 15.7, 10, self.WHITE), ("between the cards", 12, 16, clear),
                                   ("corner", left, top, clear), ("other corner", left + side - 0.1, top + side - 0.1, clear)):
            with self.subTest(what=what):
                red, green, blue, alpha = pixel(int((x - left) * 256 / side), int((y - top) * 256 / side))
                self.assertEqual(f"#{red:02X}{green:02X}{blue:02X}" if alpha == 255 else clear if alpha == 0 else alpha, colour)

    def test_contributing_says_how_to_export_the_icon(self):
        text = section(read("CONTRIBUTING.md"), "The mark")
        self.assertIn(f"({MARK})", text)
        self.assertRegex(text, r"(?m)^    .*finkydeck-mark\.svg.*vscode/media/icon\.png")


if __name__ == "__main__":
    unittest.main()
