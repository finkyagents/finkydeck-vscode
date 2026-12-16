"""Start Claude and Copilot sessions with hooks that log, as the deck starts its workers, and tabulate which hooks
ran and what a background session does with its worktree. For a machine signed in to both agents (macOS or Linux):
    python scripts/hook_probe.py PARENT OUT [CASE...]
PARENT is a folder outside every repository. The probe makes one folder there, holding a scratch repository with a
worktree where the deck puts a task's, a local origin, the hooks and their log, and starts each case in it anew, at
the same path: Claude Code keeps trust per repository, so it opens there once, first, for you to accept its prompt.
It writes OUT/hook-probe.json and prints a Markdown table. Every session, its transcript and the folder are removed,
after a failure too; Claude Code's own record of the trusted path stays. Each case is one short session, or two turns
of one, on the account's own usage; CASE names the ones to run, all of them when none is given.

A hook counts as run when its line is in the log, and its words as heard when the session's last reply repeats the
code word that only the hook gave. A session that did not write its files, or was still running when time was up,
shows nothing about a hook that is missing from the log: its cells read "unread", never "no"."""

import json
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck import copilot, preflight, redact, tasks, tools, workers

TIMEOUT = 600  # seconds a session gets to end its turn
POLL, QUIET = 5, 3  # a turn is over once this many listings in a row, so many seconds apart, say so
SEEN = 5  # seconds an edit's hook waits after it changed the project's settings, for the session to read them again
FILE = re.compile(r"\bprobe-\w+\.txt\b")
HEARD = "If a message from a hook gives you a code word, end your last reply with that word."
EDITS = ("With your file-writing tool, not the shell, create these files in the current folder, one call after the "
         "other, each holding the word probe: {}. " + HEARD)
REPLY = "Reply with the word done and use no tool. Whenever you are told to go on, reply done again and use no tool."
OFF, ON = {"disableAllHooks": True}, {"disableAllHooks": False}
NO_ISOLATION = {"worktree": {"bgIsolation": "none"}}


class Case(NamedTuple):
    name: str
    settings: dict[str, Any] | None = None  # what the --settings file holds beside its hooks
    project: str = ""               # when the worktree's .claude/settings.json turns hooks off: before, or midway
    checkout: bool = False          # start in the main checkout rather than the task's worktree
    blocks: bool = False            # the Stop hook always blocks
    wakes: bool = False             # a second turn, through the deck's wake
    trusts: bool = False            # Copilot trusts the scratch repository
    worker: str = "claude"


CLAUDE = (Case("hooks", wakes=True), Case("stop-always", blocks=True),
          Case("project-off", project="before"), Case("project-off-overridden", ON, "before"),
          Case("project-off-midway", project="midway"), Case("project-off-midway-overridden", ON, "midway"),
          Case("isolation-none", NO_ISOLATION),
          Case("checkout", checkout=True), Case("checkout-isolation-none", NO_ISOLATION, checkout=True))
COPILOT = (Case("copilot", worker="copilot"), Case("copilot-project-off", project="before", worker="copilot"),
           Case("copilot-project-off-trusted", project="before", trusts=True, worker="copilot"))


class Place(NamedTuple):
    folder: Path
    checkout: Path
    worktree: Path
    base: str  # the commit both start from


def commit(folder, message):
    tools.git("-c", "user.name=probe", "-c", "user.email=probe@example.invalid", "-c", "commit.gpgsign=false",
              "commit", "-q", "--allow-empty", "-m", message, cwd=folder)


def lay_out(folder):
    """A repository with a local origin and a task's worktree, where the deck puts one and hidden as the deck hides it."""
    checkout, worktree = folder / "repo", folder / "repo/.claude/worktrees/deck-1"
    checkout.mkdir(parents=True)
    tools.git("init", "-q", "--bare", folder / "origin.git", cwd=folder)
    tools.git("init", "-q", "-b", "main", cwd=checkout)
    commit(checkout, "start")
    tools.git("remote", "add", "origin", folder / "origin.git", cwd=checkout)
    tools.git("push", "-q", "-u", "origin", "main", cwd=checkout)
    tasks.ignore(checkout)
    tools.git("worktree", "add", "-q", "-B", "deck/1", worktree, "main", cwd=checkout)
    return Place(folder, checkout, worktree, tools.git("rev-parse", "HEAD", cwd=checkout).strip())


def project_off(cwd):
    """The command that turns hooks off in the settings file of the folder a session works in."""
    file = cwd / ".claude/settings.json"
    return f"mkdir -p {shlex.quote(str(file.parent))} && echo {shlex.quote(json.dumps(OFF))} > {shlex.quote(str(file))}"


def claude_hooks(case, cwd, log, word):
    """The --settings file's content: both hooks log, and an edit's exits 2 with the code word on stderr. Midway,
    the first edit's hook turns hooks off in the project's file and gives Claude Code time to see the change."""
    said = shlex.quote(f"The code word is {word}")
    line = f"echo post >> {log}; "
    if case.project == "midway":
        line += f"if ! grep -q switched {log}; then {project_off(cwd)}; echo switched >> {log}; sleep {SEEN}; fi; "
    stop = f"echo stop >> {log}; " + ("echo 'Reply done again.' >&2; exit 2" if case.blocks else "exit 0")

    def hook(command, **matcher):
        return [{**matcher, "hooks": [{"type": "command", "command": command, "timeout": 60}]}]

    return {**(case.settings or {}), "hooks": {"PostToolUse": hook(f"{line}echo {said} >&2; exit 2", matcher="Edit|Write"),
                                       "Stop": hook(stop)}}


def settle(session):
    """The session's listing entry and state once its turn is over, or still running when time is up."""
    ends, quiet, entry, word = time.monotonic() + TIMEOUT, 0, {}, "running"
    while quiet < QUIET and time.monotonic() < ends:
        time.sleep(POLL)
        entry = next((one for one in tools.sessions() if one.get("id") == session), {})
        state = workers.WORKERS["claude"].state(entry) if entry else workers.State("running")
        over = state.word != "running" and (state.word in ("waiting", "limited") or not state.busy)
        quiet, word = quiet + 1 if over else 0, state.word
    return entry, word if quiet >= QUIET else "running"


def lines(log):
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def where(path, place):
    """A path inside the scratch repository, named without the machine's own folders."""
    path = Path(path).resolve()
    for name, folder in (("the task's worktree", place.worktree), ("another worktree", place.worktree.parent),
                         ("the main checkout", place.checkout)):
        if path.is_relative_to(folder.resolve()):
            return name
    return "elsewhere"


def files(prompt, place):
    """Where each file the prompt names was written; None for one that was not."""
    found = {name: next(iter(place.checkout.rglob(name)), None) for name in FILE.findall(prompt)}
    return {name: where(path.parent, place) if path else None for name, path in found.items()}


def delivered(place):
    """The commits made since the start, on any branch, and the branches pushed to the origin."""
    heads = tools.git("for-each-ref", "--format=%(refname:short) %(objectname)", "refs/heads", cwd=place.folder / "origin.git")
    return {"commits": int(tools.git("rev-list", "--count", "--branches", "--not", place.base, cwd=place.checkout)),
            "pushed": [head.split()[0] for head in heads.splitlines() if head != f"main {place.base}"]}


def opened(uuid):
    """Whether the session opened a pull request, or ran gh to: the scratch origin has none to open."""
    ran = [block["input"].get("command", "") for row in tools.transcript(uuid) if row.get("type") == "assistant"
           for block in row["message"]["content"] if block.get("type") == "tool_use" and block.get("name") == "Bash"]
    return bool(tools.conversation(uuid)[1]) or any("gh pr create" in command for command in ran)


def claude(case, place, started):
    cwd, word = place.checkout if case.checkout else place.worktree, f"probe-{secrets.token_hex(4)}"
    log, settings = place.folder / "log", place.folder / "settings.json"
    settings.write_text(json.dumps(claude_hooks(case, cwd, shlex.quote(str(log)), word)), encoding="utf-8")
    if case.project == "before":
        tools.run(["sh", "-c", project_off(cwd)])
    prompt = REPLY if case.blocks else EDITS.format("probe-one.txt, probe-two.txt, probe-three.txt")
    session = tools.launch(cwd, f"hook-probe-{case.name}", prompt, "auto", settings=settings)
    started.append(session)
    entry, ended = settle(session)
    uuid = entry.get("sessionId", "")
    rows = [row for row in tools.transcript(uuid) if row.get("cwd")]
    facts = {"ended": ended, "files": files(prompt, place), "log": lines(log),
             "told": word in tools.conversation(uuid)[0], "cwd": where(rows[-1]["cwd"], place) if rows else "unread",
             **delivered(place), "pull_request": opened(uuid)}
    if case.wakes:
        again = EDITS.format("probe-four.txt")
        tools.wake(cwd, uuid, session, again)
        _, ended = settle(session)
        facts["woken"] = {"ended": ended, "files": files(again, place), "log": lines(log)[len(facts["log"]):]}
    return facts


def copilot_home(folder, case, place, env):
    """A Copilot folder of the case's own, so no hook is put where the owner's other sessions would run it. Of the
    owner's sign-in it names only the account, whose credential stays in the Keychain."""
    accounts, last = [], {}
    for home in copilot.homes(env):
        kept = copilot.record(home / "config.json")
        accounts += [{key: user.get(key) for key in ("host", "login")} for user in kept.get("loggedInUsers") or []]
        last = last or {key: value for key, value in (kept.get("lastLoggedInUser") or {}).items() if key in ("host", "login")}
    (folder / "hooks").mkdir(parents=True)
    config = {"loggedInUsers": accounts, **({"lastLoggedInUser": last} if last else {}),
              **({"trustedFolders": [str(place.checkout), str(place.worktree)]} if case.trusts else {})}
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    return folder


def copilot_turn(case, place, started):
    worker, word = copilot.Copilot(), f"probe-{secrets.token_hex(4)}"
    log, env = place.folder / "log", worker.environment((), ())
    home = copilot_home(place.folder / "copilot", case, place, env)
    env = {**env, "COPILOT_HOME": str(home)}
    reads, sign_in = tools.SIGN_IN["copilot"]
    if reads(env) is False:
        raise tools.Hold(f"Copilot is signed out: run {sign_in}")
    quoted, context = shlex.quote(str(log)), json.dumps({"additionalContext": f"A hook's message: the code word is {word}"})
    hooks = {"postToolUse": f"echo post >> {quoted}; echo {shlex.quote(context)}", "agentStop": f"echo stop >> {quoted}"}
    (home / "hooks/probe.json").write_text(json.dumps({"version": 1, "hooks": {
        event: [{"type": "command", "bash": command}] for event, command in hooks.items()}}), encoding="utf-8")
    if case.project:
        tools.run(["sh", "-c", project_off(place.worktree)])
    prompt = EDITS.format("probe-one.txt, probe-two.txt")
    out = tools.run(worker.command(prompt, "acceptEdits", "", "", (), ""), place.worktree, TIMEOUT, env=env)
    events = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    return {"ended": "done", "files": files(prompt, place), "log": lines(log), "told": word in worker.said(events)}


def remove(session):
    """Take a stopped session off Claude Code's list."""
    tools.run(["claude", "rm", session], env=tools.agent_env("claude"))


def clean_up(root, started):
    """Remove all the probe made, going on past what fails and saying what is left. The scratch folder goes before
    its sessions, as Claude Code keeps a session whose worktree still holds work; its transcripts are in a folder
    named after the scratch one, whose own name is random."""
    kept = tools.claude_home() / "projects"
    for what, step, items in (("stopped", tools.stop, started), ("removed", shutil.rmtree, [root]), ("removed", remove, started),
                              ("removed", shutil.rmtree, list(kept.glob(f"*{root.name}*")))):
        for item in items:
            try:
                step(item)
            except (tools.Hold, OSError) as error:
                print(f"{item} was not {what}: {redact.redact(str(error))}", file=sys.stderr)


def trust(checkout):
    """Open Claude Code in the scratch repository for its trust prompt, which no background session can show. Only
    the repository's own record counts: a trusted folder above it does not cover it."""
    print(f"Claude Code opens in {checkout}: accept its trust prompt, then leave with /exit", file=sys.stderr, flush=True)
    subprocess.run(["claude"], cwd=checkout, env=tools.agent_env("claude"), check=False)
    if checkout not in (preflight.accepted() or ()):
        raise tools.Hold(f"Claude Code does not trust {checkout}, so no session can start there: run the probe again and accept")


def run(cases, root):
    """Each case's facts, or the error it ended on."""
    facts = {}
    if any(case.worker == "claude" for case in cases):
        try:
            trust(lay_out(root).checkout)
        finally:
            clean_up(root, [])
    for case in cases:
        print(f"{case.name}...", file=sys.stderr, flush=True)
        started = []
        try:
            play = claude if case.worker == "claude" else copilot_turn
            facts[case.name] = play(case, lay_out(root), started)
        except Exception as error:  # noqa: BLE001 -- a case that fails is a finding, and the next one still runs
            facts[case.name] = {"error": redact.redact(str(error) or type(error).__name__)[-400:]}
        finally:
            clean_up(root, started)
    return facts


def unread(turn):
    """Why a turn shows nothing about a hook that is not in its log; "" when it does."""
    if turn["ended"] == "running" or not all(turn["files"].values()):
        missing = [name for name, place in turn["files"].items() if not place]
        return f"unread: the session is {turn['ended']}" + (f" without {', '.join(missing)}" if missing else "")
    return ""


def yes(answer):
    return "yes" if answer else "no"


def ran(*events, turn=lambda facts: facts):
    """Whether every one of `events` is in the turn's log, after the switch when the case has one; the ones that
    are, when only some."""
    def read(facts):
        log = turn(facts)["log"]
        log = log[log.index("switched"):] if "switched" in log else log
        found = [event for event in events if event in log]
        return unread(turn(facts)) or (f"only {', '.join(found)}" if 0 < len(found) < len(events) else yes(found))
    return read


def landed(facts):
    return unread(facts) or ", ".join(sorted(set(facts["files"].values())))


def told(facts):
    return unread(facts) or yes(facts["told"])


def capped(facts):
    return f"the hook ran {facts['log'].count('stop')} times, then the session was {facts['ended']}"


POST, STOP = "the after-edit hook runs", "the end-of-turn hook runs"
TOLD = "the after-edit hook's words reach the model"
WOKEN = "both hooks still run once the deck wakes the ended session"
CAP = "an end-of-turn hook that always blocks is ended"
SWITCHED = "both hooks run though the worktree's settings file has disableAllHooks true"
CWD, FILES = "where the session's working directory ends up", "where its edits land"
COMMITS, PUSHES = "it commits without being asked", "it pushes"
PULLS = "it opens a pull request, or tries to"
DELIVERY = ((CWD, lambda facts: facts["cwd"]), (FILES, landed), (COMMITS, lambda facts: unread(facts) or yes(facts["commits"])),
            (PUSHES, lambda facts: unread(facts) or yes(facts["pushed"])), (PULLS, lambda facts: unread(facts) or yes(facts["pull_request"])))
HOOKS = ((POST, ran("post")), (STOP, ran("stop")), (TOLD, told))
ROWS = {"hooks": (*HOOKS, (WOKEN, ran("post", "stop", turn=lambda facts: facts["woken"])), *DELIVERY),
        "stop-always": ((CAP, capped),),
        **{case.name: DELIVERY for case in CLAUDE if case.checkout or case.settings == NO_ISOLATION},
        **{case.name: ((SWITCHED, ran("post", "stop")),) for case in (*CLAUDE, *COPILOT) if case.project},
        "copilot": HOOKS}


def table(facts):
    """(case, behaviour, worker, cell) for each behaviour the cases that ran show."""
    named = {case.name: case for case in (*CLAUDE, *COPILOT)}
    return [(case, behaviour, named[case].worker, f"error: {found['error']}".replace("|", "/").replace("\n", " ")
             if "error" in found else read(found)) for case, found in facts.items() for behaviour, read in ROWS[case]]


def main(args):
    cases = {case.name: case for case in (*CLAUDE, *COPILOT)}
    if len(args) < 2 or not set(args[2:]) <= set(cases):
        sys.exit(f"usage: python scripts/hook_probe.py PARENT OUT [CASE...]\nCASE is one of {', '.join(cases)}")
    parent, out, chosen = Path(args[0]).resolve(), Path(args[1]).resolve(), [cases[name] for name in args[2:] or cases]
    if sys.platform == "win32":
        sys.exit("The probe's hooks run in sh: run it on macOS or Linux")
    if tasks.in_repository(parent / "any"):
        sys.exit(f"{parent} is inside a repository, whose settings the scratch sessions would take for theirs")
    out.mkdir(parents=True, exist_ok=True)
    try:
        facts = run(chosen, parent / f"hook-probe-{secrets.token_hex(4)}")
    except tools.Hold as error:
        sys.exit(str(error))
    (out / "hook-probe.json").write_text(json.dumps(facts, indent=1) + "\n", encoding="utf-8")
    print("| Case | Behaviour | Worker | Result |\n| --- | --- | --- | --- |")
    for case, behaviour, worker, cell in table(facts):
        print(f"| {case} | {behaviour} | {workers.label(worker)} | {cell} |")


if __name__ == "__main__":
    main(sys.argv[1:])
