"""Run this repository's pinned linters through the deck's own test run, and write down how each one does there:
    python3 scripts/lint_probe.py OUT        from a checkout on macOS, in a terminal of your own
Nothing in the deck's configuration is read or changed. The probe makes a worktree of HEAD inside the checkout,
gives every command to deck.tools.start_tests as a task's test command, its prepare step with it, and removes the
worktree at the end. It needs a terminal because macOS starts no sandbox inside another, such as an agent's.

OUT/results.md has a table row per command: its seconds and its prepare step's, its exit code, what its output
holds, and how the deck's own result, the last 50,000 characters redacted, keeps it: alone, mixed with prepare's
output or standard error, or cut.
Below the table is what git reports in the worktree after each command. OUT/NAME.json or OUT/NAME.txt is a short
sample of each command's output, with this machine's folders replaced by /work."""

import json
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple
from unittest import mock
from urllib.parse import quote, unquote

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck import system, tasks, tools

ROOT = Path(__file__).resolve().parent.parent
TREE = ".claude/worktrees/lint-probe"  # where the deck's own worktrees are, which git ignores


class Case(NamedTuple):
    name: str
    command: str
    prepare: str = ""
    kind: str = "text"  # what the command prints: sarif, eslint (its JSON) or text


class Run(NamedTuple):
    prepare: float | None  # seconds; None when there is no prepare step
    seconds: float | None  # None when the command did not run
    code: int | None
    stdout: str
    stderr: str
    kept: str


UV = "uv sync --locked"
RUFF = "uv run --locked ruff check --output-format sarif"
TY = "uv run --locked ty check --output-format sarif"
NPM = "npm --prefix vscode ci --ignore-scripts"
# npm keeps its cache in ~/.npm and reads no XDG_CACHE_HOME. The sandbox does not let it write there, so NPM alone
# works only while that cache holds every locked package.
NPM_CACHE = f"sh -c '{NPM} --cache \"$XDG_CACHE_HOME/npm\"'"
CHECK = "npm --prefix vscode run check"
CLEAN = [
    Case("network", "curl -sS -m 10 -o /dev/null https://pypi.org/simple/ruff/"),  # must fail: the rest runs offline
    Case("ruff", RUFF, UV, "sarif"),
    Case("ty", TY, UV, "sarif"),
    Case("ruff, no prepare", RUFF, "", "sarif"),
    Case("ruff from .venv, no prepare", ".venv/bin/ruff check --output-format sarif", "", "sarif"),
    Case("ty from .venv, no prepare", ".venv/bin/ty check --output-format sarif", "", "sarif"),
    Case("npm check", CHECK, NPM),
    Case("npm check, cache in scratch", CHECK, NPM_CACHE),
    Case("npm check, second prepare", CHECK, NPM_CACHE),
    Case("npm check, no prepare", CHECK),
    Case("lint-public", "sh scripts/lint-public.sh"),
    Case("lint-platform", "sh scripts/lint-platform.sh"),
]
# A name with a space and an accent shows how each tool writes a path.
PLANTS = {
    "deck/lint probe é.py": 'import json\nimport os\nvalue: int = "text"\nos.killpg(0, 0)\nreveal_type(value)\n',
    "vscode/lint probe é.js": "const unused = 1;\nconst text = 'a';\ntext.missing();\n",
    "docs/lint probe é.md": "A path on the next line.\n/Users/" + "probe/notes\n",
}
PLANTED = [
    Case("ruff, planted", RUFF, UV, "sarif"),
    Case("ty, planted", TY, UV, "sarif"),
    Case("ty, planted, unknown rule", f"""{TY} --config 'rules.nope="warn"'""", UV, "sarif"),
    Case("eslint, planted", "sh -c 'cd vscode && exec node_modules/.bin/eslint . -f json'", "", "eslint"),
    Case("tsc, planted", "vscode/node_modules/.bin/tsc -p vscode/jsconfig.json --pretty false"),
    Case("lint-public, planted", "sh scripts/lint-public.sh"),
    Case("lint-platform, planted", "sh scripts/lint-platform.sh"),
]


def run(case, tree):
    """The case as the deck runs a task's tests in `tree`. Each command is timed here: the deck's result has whole
    seconds for prepare and the command together, and their outputs in one text."""
    steps, spawn = [], tools.spawn

    def timed(*args, **options):
        began = time.monotonic()
        done = spawn(*args, **options)
        steps.append((time.monotonic() - began, done))
        return done

    with tempfile.TemporaryDirectory(prefix="lint-probe-") as folder, mock.patch.object(tools, "spawn", timed):
        path = Path(folder) / "tests.json"
        # The deck opens the project's main checkout: a worktree's git folder is there, also when ROOT is a worktree.
        project = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir").strip()).parent
        tools.start_tests(tree, case.command, path, [project], prepare=case.prepare)
        while tools.running(path):
            time.sleep(0.02)
        result = json.loads(path.read_text(encoding="utf-8"))
    prepare = steps[0][0] if case.prepare and steps else None
    if len(steps) < (2 if case.prepare else 1):  # prepare failed, or a step ran out of time or did not start
        return Run(prepare, None, result["code"], "", result["output"], "")
    seconds, done = steps[-1]
    kept = "cut" if done.stdout not in result["output"] else "alone" if done.stdout == result["output"] else "mixed"
    return Run(prepare, seconds, done.returncode, done.stdout, done.stderr, kept)


def parsed(kind, text):
    """The command's output as its kind has it; None when it is not that."""
    if kind == "text":
        return text
    try:
        return json.loads(text)
    except ValueError:
        return None


def place(found):
    """Where one SARIF result points."""
    locations = found.get("locations") or []
    if not locations:
        return "no location"
    physical = locations[0].get("physicalLocation", {})
    uri = physical.get("artifactLocation", {}).get("uri", "")
    form = "absolute" if re.match(r"/|[a-z]+:", uri) else "relative"
    form += " percent-encoded" if unquote(uri) != uri else ""
    region = " ".join(physical["region"]) if "region" in physical else "none"
    return f"{form} URI, region {region}" + (f", {len(locations)} locations" if len(locations) > 1 else "")


def fields(kind, output):
    """What the output holds, one line for each result."""
    if kind == "sarif":
        return [f"`{found.get('ruleId')}` {found.get('level')}, {place(found)}"
                for part in output["runs"] for found in part["results"]]
    if kind == "eslint":
        return [f"`{found.get('ruleId')}` severity {found.get('severity')}, fields {' '.join(found)}"
                for file in output for found in file["messages"]]
    return [f"{len(output.splitlines())} lines"]


def shortened(value):
    if isinstance(value, str) and len(value) > 200:
        return value[:200] + "…"
    if isinstance(value, list):
        return [shortened(item) for item in value]
    return {key: shortened(item) for key, item in value.items()} if isinstance(value, dict) else value


def sample(kind, output, tree):
    """A short copy of the output that names no folder of this machine."""
    if kind == "sarif":
        for part in output["runs"]:
            used, driver = {found.get("ruleId") for found in part["results"]}, part["tool"]["driver"]
            driver["rules"] = [rule for rule in driver.get("rules", []) if rule["id"] in used]
    elif kind == "eslint":
        output = [file for file in output if file["messages"]]
    output = tools.scrubbed(output)  # before any of it is cut, which could leave part of a secret
    text = output if kind == "text" else json.dumps(shortened(output), indent=1, ensure_ascii=False) + "\n"
    scratch = Path(tempfile.gettempdir())
    for path, word in ((tree, "tree"), (ROOT, "checkout"), (scratch, "tmp"), (Path.home(), "home")):  # the innermost first
        for form in (str(path.resolve()), str(path)):
            text = text.replace(form, f"/work/{word}").replace(quote(form), f"/work/{word}")
    return text


def slug(name):
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def row(case, done):
    """The case's line in the table."""
    output = parsed(case.kind, done.stdout)
    held = f"no {case.kind} in it" if output is None else "; ".join(fields(case.kind, output)) or "nothing found"
    if done.seconds is None:
        held = "did not run" + (": prepare failed" if case.prepare else "")
    times = ["-" if seconds is None else f"{seconds:.2f}" for seconds in (done.prepare, done.seconds)]
    return f"| {' | '.join([case.name, *times, str(done.code), held, done.kept or '-'])} |"


def git(*args, cwd=None):
    return subprocess.run(["git", *args], cwd=cwd or ROOT, check=True, capture_output=True, text=True, encoding="utf-8").stdout


def unlinked(folder):
    """`folder`, once no link was put there or above it: a command may leave one that leads out of the worktree."""
    if folder.resolve() != folder:
        raise SystemExit(f"lint-probe: a command left a link at {folder}")
    return folder


def measure(cases, tree, repo, out):
    """Run the cases in turn. Returns the table's rows, and a section for each on what it printed and left.
    `repo` is the worktree's git folder, named so that git reads no .git entry a command may have changed."""
    rows, notes = [], []
    for case in cases:
        print(case.name, flush=True)
        done = run(case, tree)
        output = parsed(case.kind, done.stdout)
        if output:
            (out / f"{slug(case.name)}.{'txt' if case.kind == 'text' else 'json'}").write_text(
                sample(case.kind, output, tree), encoding="utf-8")
        rows.append(row(case, done))
        said = sample("text", done.stderr, tree).strip()[-600:]
        left = git(f"--git-dir={repo}", "--work-tree=.", *tasks.SAFE, "status", "--porcelain", "--ignored", cwd=unlinked(tree)).rstrip()
        notes.append(f"### {case.name}\n\n    " + "\n".join(
            [f"prepare: {case.prepare or 'none'}", f"command: {case.command}", "standard error:", said or "(none)",
             "left in the worktree:", left or "(nothing)"]).replace("\n", "\n    "))
    return rows, notes


def main(args):
    if len(args) != 1:
        print("usage: python3 scripts/lint_probe.py OUT", file=sys.stderr)
        return 2
    out, tree = Path(args[0]).resolve(), ROOT / TREE
    started = run(Case("start", "true"), ROOT)
    if started.code != 0:
        print(f"lint-probe: the deck's sandbox does not start here: {started.stderr.strip()}", file=sys.stderr)
        return 1
    git("worktree", "add", "--detach", str(tree), "HEAD")
    try:
        tree = tree.resolve()
        repo = git("rev-parse", "--absolute-git-dir", cwd=tree).strip()
        out.mkdir(parents=True, exist_ok=True)
        rows, notes = measure(CLEAN, tree, repo, out)
        for name, text in PLANTS.items():
            with (unlinked((tree / name).parent) / Path(name).name).open("x", encoding="utf-8") as file:
                file.write(text)
        planted = measure(PLANTED, tree, repo, out)
    finally:
        system.remove_tree(tree)
        git("worktree", "remove", "--force", str(tree))  # only its entry in the repository is left
    (out / "results.md").write_text("\n".join(
        ["| run | prepare (s) | command (s) | exit code | output | kept by the deck |", "|---|---|---|---|---|---|",
         *rows, *planted[0], "", "\n\n".join(notes + planted[1]), ""]), encoding="utf-8")
    print(out / "results.md")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
