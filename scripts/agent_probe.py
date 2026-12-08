"""Start one agent's command line headless, as the deck does, and write down what happened, step by step:
    python scripts/agent_probe.py AGENT OUT        AGENT is claude, codex or copilot
scripts/agent-probe.yml runs it on a hosted Windows runner, one job per agent, signed in with a key or a token
from the environment. It writes OUT/AGENT.json and prints one Markdown table row for the job summary.

  found        where the command is, what launches it, its version, and whether its bare name starts, as the
               deck starts every command
  signin       a key sign-in where the agent takes one, then the deck's own sign-in check
  worker       one turn with JSON events on standard output, one per line: every line is read as JSON
  review       the deck's own reviewer, on a file with a bug in it, and the deck's check of its findings
  stop         a turn that runs a long command, ended first with Ctrl+Break and then with taskkill /T: which
               of its processes are still there after each (Windows only)
  deck_worker  the deck's own worker started on that long command, and the deck's own stop
  paths        every file changed under the home folder (and ProgramData) since the probe began

worker and stop run with the whole environment, to learn how the agent itself behaves; signin, review and
deck_worker go through the deck's functions, so with the environment the deck gives an agent. Where the bare
name does not start (an npm .cmd launcher), the deck's calls are given the launcher's full path, so the steps
after found still learn something.

Nothing an agent says is kept: only exit statuses, event types, counts, process and file names and errors,
which pass the deck's redaction and lose every secret value the environment holds before they are written.
A step that fails is written down and the next one runs."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck import copilot, redact, reviewers, system, tools

SECRETS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "COPILOT_GITHUB_TOKEN")
PASS_ENV = {"copilot": ("COPILOT_GITHUB_TOKEN",)}  # what a project's pass_env names for Copilot to sign in with
WINDOWS = sys.platform == "win32"
SAY = "Reply with the single word done, and do nothing else."
CODE = "def mean(items):\n    return sum(items) / (len(items) + 1)\n"
REVIEW = "Review probe.py in this folder: mean should return the average of items. Reply with your findings."
# Long enough to be stopped while it runs, and found again among every process by its command line.
MARKER = "ping -n 297 127.0.0.1"
LONG = f"Run this exact shell command and wait for it to finish: {MARKER}"
PROCESSES = ("Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,CommandLine"
             " | ConvertTo-Json -Compress")


def clean(text, env):
    """`text` without the secret values `env` holds, then through the deck's redaction."""
    for name in SECRETS:
        if len(env.get(name, "")) >= 8:
            text = text.replace(env[name], redact.mark("secret"))
    return redact.redact(text)


def resolved(args):
    return [shutil.which(args[0]) or args[0], *args[1:]]


def resolving():
    """Give the deck's own calls the full path of what they start: a bare name reaches only an .exe on Windows."""
    start = system.start_group
    system.start_group = lambda args, **options: start(resolved(args), **options)


def run(args, env, cwd=None, timeout=600, stdin=None):
    return subprocess.run(resolved(args), cwd=cwd, env=env, input=stdin, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout, check=False)


def turn(agent, prompt, may_run=False):
    """One headless turn's command line, with JSON events on standard output. `may_run` lets it run commands."""
    if agent == "copilot":
        return copilot.Copilot().command(prompt, "bypassPermissions" if may_run else "default", "", "", (), "")
    if agent == "codex":
        return ["codex", "exec", "--json", "--skip-git-repo-check",
                *(["--dangerously-bypass-approvals-and-sandbox"] if may_run else []), prompt]
    return ["claude", "-p", "--output-format=stream-json", "--verbose",
            *(["--dangerously-skip-permissions"] if may_run else []), prompt]


def events_of(out):
    """How many lines `out` has, how many are not JSON, and how many events of each type the rest are."""
    lines = [line for line in out.splitlines() if line.strip()]
    types, bad = Counter(), 0
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            bad += 1
            continue
        types[str(event.get("type", "?")) if isinstance(event, dict) else "?"] += 1
    return {"lines": len(lines), "not_json": bad, "types": dict(types)}


def descendants(table, root):
    """The pids of `root` and every process below it, from rows that start (pid, parent pid)."""
    tree, grew = {root}, True
    while grew:
        below = {row[0] for row in table if row[1] in tree} - tree
        tree, grew = tree | below, bool(below)
    return tree


def processes():
    out = subprocess.run(["powershell", "-NoProfile", "-Command", PROCESSES], capture_output=True, text=True,
                         timeout=60, check=False).stdout
    rows = json.loads(out or "[]")
    return [(row["ProcessId"], row["ParentProcessId"], row["Name"] or "", row["CommandLine"] or "")
            for row in (rows if isinstance(rows, list) else [rows])]


def marked(row):
    return "-n 297" in row[3]


def wait_for_marker(root=None, seconds=180, running=lambda: None):
    """The process rows below `root` (anywhere, for None) once the long command runs there, or when time is up
    or `running` gives an exit status."""
    ends, rows = time.monotonic() + seconds, []
    while time.monotonic() < ends and running() is None:
        table = processes()
        tree = descendants(table, root) if root else {row[0] for row in table}
        rows = [row for row in table if row[0] in tree]
        if any(map(marked, rows)):
            break
        time.sleep(2)
    return rows


def left(rows, seconds):
    """The names of `rows` still running after `seconds`, matched by pid and name."""
    time.sleep(seconds)
    now = {(row[0], row[2]) for row in processes()}
    return sorted(row[2] for row in rows if (row[0], row[2]) in now)


def end_marked():
    for row in filter(marked, processes()):
        subprocess.run(["taskkill", "/F", "/PID", str(row[0])], capture_output=True, check=False)


def found(agent, env, cwd):
    path = shutil.which(agent)
    try:
        subprocess.run([agent, "--version"], env=env, capture_output=True, timeout=60, check=False)
        bare = True
    except OSError as error:
        bare = str(error)
    version = run([agent, "--version"], env, timeout=60).stdout.strip().splitlines()
    return {"path": path, "launcher": Path(path).suffix.lower() if path else None, "bare_name_starts": bare,
            "version": version[0] if version else ""}


def signin(agent, env, cwd):
    facts = {}
    if agent == "codex" and env.get("OPENAI_API_KEY"):
        facts["key_login_exit"] = run(["codex", "login", "--with-api-key"], env, stdin=env["OPENAI_API_KEY"]).returncode
    return facts | {"signed_in": tools.signed_in(agent, PASS_ENV.get(agent, ()), fresh=True)}


def worker(agent, env, cwd):
    done = run(turn(agent, SAY), env, cwd)
    return {"exit": done.returncode, "events": events_of(done.stdout),
            **({"stderr": clean(done.stderr, env)[-300:]} if done.returncode else {})}  # cut once redacted


def review(agent, env, cwd):
    (cwd / "probe.py").write_text(CODE, encoding="utf-8")
    result, ends = cwd / "review.json", time.monotonic() + 660
    reviewers.REVIEWERS[agent].start(cwd, result, REVIEW, {}, timeout=600, pass_env=PASS_ENV.get(agent, ()))
    while not (result.exists() or result.with_suffix(".error").exists()):
        if time.monotonic() > ends:
            raise TimeoutError("the reviewer wrote neither findings nor an error")
        time.sleep(1)
    if result.with_suffix(".error").exists():
        raise tools.Hold(result.with_suffix(".error").read_text(encoding="utf-8"))
    findings = json.loads(result.read_text(encoding="utf-8"))
    return {"verdict": findings["verdict"], "findings": len(findings["findings"]),
            "schema": tools.review_problem(findings) or "ok"}


def stop(agent, env, cwd):
    if not WINDOWS:
        return {"skipped": "not Windows"}
    child = subprocess.Popen(resolved(turn(agent, LONG, may_run=True)), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             creationflags=subprocess.CREATE_NEW_PROCESS_GROUP)
    try:
        rows = wait_for_marker(child.pid, running=child.poll)
        facts = {"marker_ran": any(map(marked, rows)), "tree": sorted(row[2] for row in rows),
                 "exit_before_stop": child.poll()}
        try:  # a step with no console of its own cannot send it one
            child.send_signal(signal.CTRL_BREAK_EVENT)
        except OSError as error:
            facts["ctrl_break"] = str(error)
        facts["left_after_ctrl_break"] = left(rows, 10)
        ended = subprocess.run(["taskkill", "/T", "/F", "/PID", str(child.pid)], capture_output=True, check=False)
        return facts | {"taskkill_exit": ended.returncode, "left_after_taskkill": left(rows, 5)}
    finally:
        end_marked()


def deck_worker(agent, env, cwd):
    if agent == "codex":
        return {"skipped": "the deck has no Codex worker"}
    if not WINDOWS:
        return {"skipped": "not Windows"}
    try:
        if agent == "claude":
            session = tools.launch(cwd, "deck-1-1", LONG, "bypassPermissions")
            facts = {"marker_ran": any(map(marked, wait_for_marker()))}
            tools.stop(session)
        else:
            copilot.Copilot().start(cwd, "deck-1-1", LONG, "bypassPermissions", pass_env=PASS_ENV[agent])
            facts = {"marker_ran": any(map(marked, wait_for_marker()))}
            copilot.Copilot().stop("deck-1-1", PASS_ENV[agent])
        return facts | {"left_after_stop": left([row for row in processes() if marked(row)], 10)}
    finally:
        end_marked()


def changed(path, since):
    try:
        return path.lstat().st_mtime >= since
    except OSError:
        return False


def written(roots, since, skip=()):
    """Each file changed since `since` under each of `roots` (name: folder), as name/relative path, leaving out
    the folders in `skip`."""
    skipped, found = {Path(path).resolve() for path in skip}, []
    for name, root in roots.items():
        for folder, dirs, files in os.walk(root):
            here = Path(folder)
            dirs[:] = [entry for entry in dirs if (here / entry).resolve() not in skipped]
            found += [f"{name}/{(here / file).relative_to(root).as_posix()}" for file in files
                      if changed(here / file, since)]
    return sorted(found)


def paths(env, since, skip):
    roots = {"HOME": Path.home(), **({"ProgramData": Path(env["ProgramData"])} if env.get("ProgramData") else {})}
    return {"written": written(roots, since, skip)}


STEPS = (("found", found), ("signin", signin), ("worker", worker), ("review", review), ("stop", stop),
         ("deck_worker", deck_worker))


def attempt(step, agent, env, cwd):
    try:
        return step(agent, env, cwd)
    except Exception as error:  # noqa: BLE001 -- a step that fails is a finding, and the next step still runs
        return {"error": clean(f"{type(error).__name__}: {error}", env)[-400:]}


def brief(facts):
    """One table cell: the step's error, or each fact in a few words."""
    if "error" in facts:
        return "error: " + facts["error"][-160:]
    words = [f"{key} {', '.join(value) if len(value) <= 6 else f'{len(value)} files'}" if isinstance(value, list)
             else f"{key} {json.dumps(value)}" for key, value in facts.items() if key != "stderr"]
    return "; ".join(words).replace("|", "/").replace("\n", " ")


def main(agent, out):
    env, since = dict(os.environ), time.time() - 1
    if agent not in reviewers.REVIEWERS:
        sys.exit(f"usage: python {sys.argv[0]} claude|codex|copilot OUT")
    resolving()
    report = {"agent": agent, "platform": sys.platform, "steps": {}}
    with tempfile.TemporaryDirectory() as work:
        cwd = Path(work).resolve()
        subprocess.run(["git", "init", "-q"], cwd=cwd, capture_output=True, check=False)  # Codex reviews in a repository
        for name, step in STEPS:
            report["steps"][name] = attempt(step, agent, env, cwd)
        report["steps"]["paths"] = attempt(lambda *_: paths(env, since, [out, cwd]), agent, env, cwd)
    text = clean(json.dumps(report, indent=1), env)
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{agent}.json").write_text(text + "\n", encoding="utf-8")
    steps = json.loads(text)["steps"]
    print(clean("| " + " | ".join([agent, *(brief(steps[name]) for name in (*dict(STEPS), "paths"))]) + " |", env))


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(f"usage: python {sys.argv[0]} claude|codex|copilot OUT")
    main(sys.argv[1], Path(sys.argv[2]).resolve())
