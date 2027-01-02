"""The deck's JSON API on 127.0.0.1, which the VS Code extension reads, and the loop that keeps the
tasks moving. There is no web page: GET / only says where the deck is used from."""
import contextlib
import json
import os
import re
import shlex
import shutil
import signal
import socketserver
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, cast
from urllib.parse import parse_qs

from . import (
    attempts,
    board,
    board_signin,
    config,
    events,
    github,
    keep,
    notify,
    onboard,
    preflight,
    redact,
    reviewers,
    system,
    tasks,
    tokens,
    tools,
    workers,
)
from .tools import Hold

ROOT = Path(__file__).resolve().parents[1]  # the checkout the deck runs from
LABEL = "local.finkydeck"  # the LaunchAgent `deck install` writes
NEEDED = ("git",)  # the command lines serve cannot start without
# The agent command lines a task's stages run, each with the command that installs it. The deck starts
# without them; a task whose next stage needs one that is missing, too old or signed out is held, naming the fix
# (unavailable, hold_missing).
AGENTS = {name: system.INSTALL[name] for name in ("claude", "codex")}
BODY_LIMIT = 1_000_000  # the largest JSON body the API reads
SLOW = 2  # seconds a request may take before deck.log gets a line for it; the extension gives most reads 8
# Held while a reload writes the settings and the agents missing for them, and while GET /api/state copies both, so
# the copy is never half reloaded.
SETTINGS = threading.Lock()


def version():
    """The deck's version, read once when it starts, so the extension can tell a deck started before an
    update from one that runs the code it ships with. The copy the extension ships has a VERSION file; a
    checkout reads the extension's version from vscode/package.json."""
    try:
        return Path(__file__).with_name("VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        pass
    try:
        return json.loads((ROOT / "vscode" / "package.json").read_text(encoding="utf-8"))["version"]
    except (OSError, ValueError, KeyError):
        return ""


VERSION = version()

# This deck process, as the extension's sidebar shows it.
DECK: dict[str, Any] = {"pid": os.getpid(), "started": time.time(), "path": str(ROOT), "version": VERSION,
        "managed": system.runs_as_service(LABEL)}
SIGN_IN = tokens.Checker()  # the bearer check, against the hashes in token.hash
# Set, under tasks.LOCK, once /api/shutdown is accepted: from then on the loop starts no test run or
# review and the API takes no action, so a stop never cuts short work it did not warn about.
SHUTTING = threading.Event()
CREATE_GRACE = 10  # seconds a stopping deck waits, once its commands have ended, for new issues to be answered


class Creating:
    """The requests creating an issue. A stopping deck waits for them to send their answers before it
    ends: their threads are daemons, and a client that never heard back would make the issue again."""

    def __init__(self):
        self.count, self.changed = 0, threading.Condition()

    def __enter__(self):
        with self.changed:
            self.count += 1

    def __exit__(self, *_):
        with self.changed:
            self.count -= 1
            self.changed.notify_all()

    def wait(self, timeout):
        """Whether every one has answered within `timeout` seconds."""
        with self.changed:
            return self.changed.wait_for(lambda: not self.count, timeout)


CREATING = Creating()
# `hold` is Claude's (usage_hold says when it counts); `missing` the agents the projects' roles name that are not on PATH.
STATUS: dict[str, Any] = {"listing": [], "windows": [], "hold": "Quota not read yet", "error": "", "missing": []}
TONES = {"working": "active", "linting": "active", "testing": "active", "reviewing": "active", "ready": "good", "answered": "good", "merged": "good", "held": "warn",
         "APPROVED": "good", "REVISE": "warn", "passing": "good", "failing": "warn", "busy": "active",
         "blocked": "warn", "waiting": "warn"}
KINDS = {"research": "Research", "dev": "Development", "spec": "Spec", "decision": "Decision", "command": "Command"}
NEEDS = ("ready", "held", "pr_open", "answered")


def claude_quota(cfg, max_age):
    """tools.admission, and an event when it read again."""
    before = tools._admission["at"]
    quota = tools.admission(cfg["stop_at_percent"], max_age, config.night(cfg), tasks.passed_env(cfg))
    if quota["at"] != before:
        events.bump("limits")
    return quota


def missing_agents():
    """The agent command lines not on the deck's PATH, each with the command that installs it."""
    return {name: install for name, install in AGENTS.items() if not system.program(name)}


def absent_agents(cfg):
    """The agents in use that are not on the deck's PATH."""
    return [name for name in tasks.agents_in_use(cfg) if not system.program(name)]


def look_for_agents(cfg, written=None):
    """absent_agents, kept for the state the API serves, with where the deck looked for each in deck.log. `written`,
    the settings a reload read, go into `cfg` together with the answer. Called under tasks.LOCK, so a reload never has
    its answer replaced by a look at the roles from before it."""
    written = written or {}
    absent = absent_agents(cfg | written)
    for name in absent:
        tools.log_searched(name, system.path_said(system.path_folders()))
    with SETTINGS:
        for key, value in written.items():
            cfg[key] = value
        STATUS["missing"] = absent
    return absent


def missing_with(cfg):
    """The missing agents that go with these settings: those GET /api/state copied with them, else the latest."""
    return cfg.get("missing_agents", STATUS["missing"])


def not_installed(name):
    return f"{workers.PRODUCTS[name]} is not installed"


def usage_hold(cfg):
    """Why new work on Claude waits for its usage, as the sidebar shows it: None while no project runs Claude, or
    while Claude is not installed, which Setup says instead."""
    return STATUS["hold"] if "claude" in tasks.agents_in_use(cfg) and "claude" not in missing_with(cfg) else None


def admit(cfg, absent):
    """Claude's usage reading for queued work, at most limits_often_seconds old, and its hold on that work. Without
    Claude in use nothing is read or held; without Claude installed nothing is read, and work on it waits for
    hold_missing to say so."""
    if "claude" not in tasks.agents_in_use(cfg):
        return tools._admission, None
    if "claude" in absent:
        return tools._admission, not_installed("claude")
    quota = claude_quota(cfg, cfg["limits_often_seconds"])
    return quota, quota["hold"]


def role_for(cfg, task):
    """The role whose agent the task's next stage starts, if the loop can tell before it starts it: the worker
    for queued work and for the revision round a finished lint run, test run or review starts, the reviewer for a review
    that is not running and has left no result."""
    if task["state"] == "queued" and not tasks.goes_on(task):  # collecting a report runs tests first, then the review
        return "worker"
    if task["state"] in ("linting", "testing"):  # one that passed starts the tests, or a review that holds itself
        result, again = ((tasks.lint_file, tasks.lint_revises) if task["state"] == "linting"
                         else (tasks.tests_file, tasks.revises))
        outcome = None if tools.running(result(task)) else tasks.run_outcome(result(task))
        failed = isinstance(outcome, dict) and outcome.get("passed") is False
        return "worker" if failed and again(cfg, task) and not tasks.environment(outcome) else None
    if task["state"] != "reviewing" or tools.running(tasks.review_file(task)):
        return None
    if not tasks.review_file(task).is_file():
        if tasks.failed_while_waiting(task):
            return "worker" if tasks.tests_revise(cfg, task) else None
        return "reviewer"
    try:
        review = tools.read_review(tasks.review_file(task))
    except (Hold, OSError, ValueError):  # the pass that reads it holds the task, saying why
        return None
    return "worker" if tasks.sends_back(cfg, review) and tasks.revises(cfg, task) else None


def agent_for(cfg, task, role=None):
    """The agent command line the task's next stage starts (role_for), as the deck runs its project's role.
    A task whose project left config.toml has none: the pass holds it, and it must not stop the pass for the others."""
    role = role or role_for(cfg, task)
    if not role or task["project"] not in cfg["projects"]:
        return None
    project = cfg["projects"][task["project"]]
    if role == "worker":
        return workers.of(cfg, task["project"]).name
    return reviewers.chosen(project)[0].name if role == "reviewer" and reviewers.enabled(project) else None


def unavailable(cfg):
    """Why each agent command line a task's next stage needs cannot start, by its name: it is not on the deck's
    PATH, it is older than the deck needs, or it is signed out. Only the agents some task needs now are looked for, so the deck runs with none
    of them, and a held task needs none."""
    why = {}
    for name in sorted({agent_for(cfg, task) for task in tasks.load_all()} - {None}):
        if not system.program(str(name)):
            install = f" with `{AGENTS[name]}`" if name in AGENTS else ""
            why[name] = f"`{name}` is not on the deck's PATH. Install it{install}, then Retry."
        elif old := tools.outdated(name, tasks.passed_env(cfg)):
            why[name] = old
        elif not tools.signed_in(name, tasks.passed_env(cfg)):
            why[name] = tools.sign_in_fix(name)
    return why


def hold_missing(cfg, why):
    """Hold each task whose next stage needs an agent command line that cannot start, with `why`: the fix
    unavailable() names. The hold comes before the stage moves the task on, so a revision round is not
    yet counted and Retry reads the same test run or review again. Called under tasks.LOCK."""
    for task in tasks.load_all():
        role = role_for(cfg, task)
        name = agent_for(cfg, task, role)
        if name not in why:
            continue
        # A review whose start failed for want of its agent left an .error; this hold says the same, and how to fix it.
        tasks.review_file(task).with_suffix(".error").unlink(missing_ok=True)
        task.update(held_from=task["state"], state="held", reason=why[name] + tasks.stand_in(cfg, task, role, name))
        tasks.save(task)


def loop(cfg):
    while True:
        before = json.dumps(STATUS, sort_keys=True, default=str)
        try:
            missing, why = missing_agents(), unavailable(cfg)
            with tasks.LOCK:
                if SHUTTING.is_set():
                    return
                absent = look_for_agents(cfg)
                hold_missing(cfg, why)
            # With no Claude there is no Claude session list to read: a task working in one is left as it is,
            # not held as gone, and followed again once Claude is back. A turn-based agent's sessions are files.
            # A listing that fails leaves its agent's tasks the same way, and the other agents' tasks move on.
            unread, failed = {"claude"} & missing.keys(), {}
            listed_at, all_tasks = time.time(), tasks.load_all()
            listing = workers.sessions(cfg, tasks.passed_env(cfg), tasks.followed(all_tasks), unread, failed)
            unread |= failed.keys()
            waiting = any(task["state"] == "queued" for task in all_tasks)
            # Work starts only on a reading at most limits_often_seconds old; otherwise the limits loop reads it.
            # Its hold is Claude's, so it holds only work on Claude.
            quota, hold = admit(cfg, absent) if waiting else (tools._admission, None)
            labels = preflight.survey(cfg, tasks.first_starts(cfg, hold))  # GitHub, before the lock
            with tasks.LOCK:
                if SHUTTING.is_set():
                    return
                tasks.tick(cfg, listing, hold, listed_at, labels, unread)
            STATUS.update(listing=listing, windows=quota["windows"], hold=quota["hold"], error=redact.redact(
                "; ".join(f"{name}: {type(fault).__name__}: {fault}" for name, fault in failed.items())))
            retire(cfg)
        except Exception as error:  # noqa: BLE001 -- keep the loop alive; the sidebar shows what went wrong
            STATUS["error"] = redact.redact(f"{type(error).__name__}: {error}")
            print(STATUS["error"], file=sys.stderr, flush=True)
        if json.dumps(STATUS, sort_keys=True, default=str) != before:
            events.bump("status")
        time.sleep(cfg["loop_seconds"])


RETIRE_EVERY = 3600  # how often the loop looks for finished tasks past keep_finished_days
RETIRED = {"at": 0.0}


def retire(cfg):
    """At most once an hour: remove the folders of tasks finished more than keep_finished_days ago."""
    if time.time() - RETIRED["at"] < RETIRE_EVERY:
        return
    RETIRED["at"] = time.time()
    with tasks.LOCK:
        gone = tasks.retire(cfg)
    if gone:
        print(f"Removed {len(gone)} task(s) finished over {cfg['keep_finished_days']} days ago: "
              + ", ".join(f"#{number}" for number in gone), flush=True)


def limits_loop(cfg):
    """Claude's /usage and Codex's windows, each only for a deck that runs the agent (reads_usage_of), on their
    own schedule: every limits_often_seconds while someone watches (an event stream is open), work waits to start
    or a session waits for a usage limit to reset, every limits_idle_seconds otherwise."""
    while not SHUTTING.is_set():
        try:
            often = reads_often(tasks.load_all())
        except Exception:  # noqa: BLE001 -- a task file being replaced: read often this time
            often = True
        age = cfg["limits_often_seconds"] if often else cfg["limits_idle_seconds"]
        # Codex first: reviews wait until its first reading has been tried. Each read on its own, so one
        # that fails never keeps the other from being read.
        wanted = reads_usage_of(cfg)
        for name, read in (("codex", codex_quota), ("claude", claude_quota)):
            if name not in wanted:
                continue
            try:
                read(cfg, age)
            except Exception as error:  # noqa: BLE001 -- the next pass tries again; the limits show as stale meanwhile
                print(f"Reading {workers.label(name)} usage limits: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        SHUTTING.wait(10)


def reads_usage_of(cfg):
    """The agents whose usage the limits loop reads: those in use that report it and are installed."""
    return [name for name in tasks.agents_in_use(cfg) if name in READ and system.program(name)]


def reads_often(all_tasks):
    """Whether the limits loop reads every limits_often_seconds: someone watches, work or a review waits to
    start, or a working session waits at a usage limit, since it is woken from a reading taken after the reset."""
    return events.streams() > 0 or any(task["state"] == "queued" or (task["state"] == "working" and task.get("rate_limited"))
                                       or (task["state"] == "reviewing" and task.get("review_hold")) for task in all_tasks)


def codex_quota(cfg, max_age):
    """tools.codex_limits, and an event when it read again."""
    before = tools._codex["at"]
    reading = tools.codex_limits(max_age, pass_env=tasks.passed_env(cfg))
    if reading["at"] != before:
        events.bump("limits")
    return reading


def current(rows, now):
    """Windows as shown now: one whose reset has passed since it was read starts again from 0%."""
    return [row | {"used": 0, "resets": None, "reset": True} if row["resets"] and row["resets"] <= now else row
            for row in rows]


def limits_view(cfg):
    """Claude's and Codex's usage windows, when each was read, whether that reading is stale, and why
    work waits on each: Claude's holds new tasks, Codex's holds new reviews. `labels` names those in use and
    installed, and `unreported` the ones that report no usage; an agent in neither has no windows and no hold."""
    now, claude, codex = time.time(), tools._admission, tools._codex
    cap = cfg["stop_at_percent"]
    used = [name for name in tasks.agents_in_use(cfg) if name not in missing_with(cfg)]
    if "claude" not in used:
        claude = claude | {"limits": [], "at": 0, "hold": None}
    codex_in_use = "codex" in used
    if not codex_in_use:
        codex = codex | {"windows": [], "error": ""}
    return {"claude": current(claude["limits"], now),
            "codex": [row | {"limit": cap} for row in current(codex["windows"], now)],
            "read_at": {"claude": claude["read_at"], "codex": codex["read_at"]},
            "stale": {"claude": bool(claude["stale"]), "codex": bool(codex["stale"])},
            "hold": {"claude": claude["hold"] if claude["at"] else None, "codex": tools.codex_hold(cap, now) if codex_in_use else None},
            "error": {"claude": "" if not claude["stale"] else claude["hold"] or "", "codex": codex["error"]},
            "labels": {name: workers.label(name) for name in READ if name in used},
            "unreported": {name: workers.label(name) for name in used if name not in READ}}


READ = ("claude", "codex")  # the agents whose usage windows the deck reads


# What a task is and where it stands, in the words the extension shows.


def need(task):
    """What a task needs you for, one of config.NOTICES, or "" for nothing."""
    state = task["state"]
    if state == "held":  # its session may be gone, with the question it asked still kept
        return state
    return "waiting" if tasks.waiting(task) else state if state in NEEDS else ""


def needs_you(task):
    return bool(need(task))


def allowed(task, cfg=None):
    """What you can do to a task right now: the names the extension's task page and sidebar offer."""
    state = task["state"]
    found = []
    if (state == "merged" and task["kind"] == "spec" and not task.get("tickets_task") and cfg
            and cfg["projects"].get(task["project"], {}).get("workflows", {}).get("tickets")):
        found.append("cut")
    sent_back = ("ready", "held") if tasks.held_by_environment(task) else ("ready",)
    found += [name for name, states in (("accept", ("ready",)), ("revise", sent_back), ("merge", ("pr_open",)), ("retry", ("held",)),
                                        ("close", ("answered",)),
                                        ("reject", ("queued", "working", "linting", "testing", "reviewing", "ready", "held",
                                                    "answered")))
              if state in states]
    if state == "pr_open" and task.get("checks") == "failing":
        found.insert(0, "fix")
    if state == "pr_open" and task.get("conflicts"):
        found.insert(0, "resolve")
    return found


def waiting_for(task):
    """What a waiting session needs from you, in the same words wherever the deck shows it."""
    asked, agent = tasks.waiting(task).lower(), tasks.agents_of(task)["worker"]
    return f"{agent} needs a permission approved" if "permission" in asked else f"{agent} needs your answer"


def status(task):
    """The one line that says where a task stands, and its tone."""
    state = task["state"]
    if left := tasks.unstopped(task):
        return "warn", f"{tasks.state_label(task)}, but the deck could not stop {left}; the task keeps its slot until that ends"
    if tasks.waiting(task):
        return "warn", waiting_for(task)
    if state == "working" and task.get("rate_limited"):
        return "warn", f"Rate limited: {task['rate_limited'].rstrip('.')}; the deck wakes it after the reset"
    if state == "held":
        return "warn", f"Held: {task.get('reason') or 'see the task'}"
    if state == "ready":
        return ready_status(task)
    if state == "pr_open":
        return pr_status(task)
    if state == "reviewing" and task.get("review_hold"):
        held = tasks.sentence(f"{tasks.agents_of(task)['reviewer']} review waits: {task['review_hold']}")
        return "warn", f"{held.rstrip('.')}; {beside_tests(task)}" if tasks.with_tests(task) else held
    if state in tasks.ACTIVE:
        again = f", round {task['round']}" if task.get("round", 1) > 1 else ""
        return "active", tasks.state_label(task) + again + (
            f", {beside_tests(task)}" if state == "reviewing" and tasks.with_tests(task) else "")
    if state == "merged":
        return merged_status(task)
    return TONES.get(state, "neutral"), tasks.state_label(task)


# What a task was doing when it was held, by the state it was held from.
HELD_WHILE = {"queued": "it started", "working": "it worked", "linting": "its lint command ran", "testing": "it ran the tests",
              "reviewing": "it was reviewed", "ready": "it was ready", "answered": "its session had replied",
              "pr_open": "its pull request was open"}


def notice(task):
    """What a task needs you for, and why, for a notice that leaves this machine: in the deck's own words alone. status
    also gives a hold's reason and a limit's message, which may quote a command, a path or what a session wrote."""
    event, state = need(task), task["state"]
    if event == "waiting":
        why = waiting_for(task)
    elif state == "held":
        during = HELD_WHILE.get(task.get("held_from"))
        why = f"Held while {during}" if during else "Held"
    elif state in ("ready", "pr_open"):
        why = status(task)[1]
    else:
        why = tasks.state_label(task)
    return event, why


def beside_tests(task):
    """How far the tests are that run beside the task's review."""
    run = tasks.test_run(task)
    return "tests still running" if run is None else "tests passed" if run["passed"] else "tests failed"


def merged_status(task):
    """Where a merged task stands: what its merge closed and unblocked, the parent it left open and why, and what
    of that fails."""
    said = [f"{what} {numbers(task[key])}" for key, what in (("parents_closed", "closed parent"), ("unblocked", "unblocked"))
            if task.get(key)]
    if task.get("parent_left"):
        said.append(f"left the parent open: {task['parent_left']}")
    failed = unblock_failure(task)
    if failed:
        said.append(failed[0].lower() + failed[1:])
    tone = "warn" if failed else "good" if said else TONES["merged"]
    return tone, ", ".join([tasks.state_label(task), *said])


def unblock_failure(task):
    """What still keeps a merge from unblocking tickets, in words, or None."""
    if task.get("unblock") not in ("pending", "gave up") or not task.get("unblock_error"):
        return None
    verb = "Unblocking tickets gave up" if task["unblock"] == "gave up" else "Unblocking tickets waits"
    return f"{verb}: {task['unblock_error']}"


def ready_status(task):
    """Where a task ready for you stands: whether its lint run, its tests and its reviewer passed it."""
    review, tests, reviewer = task.get("review"), task.get("tests"), tasks.agents_of(task)["reviewed_by"] or "the reviewer"
    lint = task.get("lint")
    if lint and lint["round"] != task["round"]:
        lint = None  # the project had a lint command in an earlier round, and has none now
    if lint and not lint["passed"]:
        # A failed lint run hands the task over before the tests and the review, so theirs may be an earlier round's.
        both = tests and not tests["passed"] and tests["round"] == task["round"]
        return "warn", f"Yours to judge: lint {'and tests ' if both else ''}failed"
    skipped = ", lint skipped" if lint and lint["skipped"] else ""
    if tests and not tests["passed"]:
        return "warn", f"Yours to judge: tests failed{skipped}"
    if review and review["verdict"] != "APPROVED":
        return "warn", f"Yours to judge: {reviewer} still asks for changes{skipped}"
    return "good", "Ready to accept" + (f", {reviewer} approved" if review else "") + skipped


def pr_status(task):
    """Where a task with an open pull request stands: its conflicts, or its checks, and whether GitHub merges
    it once they pass."""
    if task.get("conflicts"):
        return "warn", "Pull request conflicts with its base"
    checks = task.get("checks", "not read yet")
    if task.get("auto_merge"):
        return TONES.get(checks, "neutral"), f"Merges when the required checks pass; checks {checks}"
    return TONES.get(checks, "neutral"), f"Pull request open, checks {checks}"


def queue_reason(cfg, all_tasks):
    """Why queued work is not starting right now, or "" with none queued."""
    queued = [task for task in all_tasks if task["state"] == "queued"]
    if not queued:
        return ""
    return waits_for(cfg, queued, all_tasks) or f"Starts on the next pass, within {cfg['loop_seconds']} seconds."


def waits_for(cfg, queued, all_tasks):
    """What keeps the `queued` tasks from starting, in the order the loop checks it, or "" when nothing does."""
    if (config.HOME / "paused").exists():
        return "Paused: queued work starts after you resume the queue."
    in_use = sum(map(tasks.uses_slot, all_tasks))
    if in_use >= cfg["max_parallel"]:
        return f"Waiting for a free slot: {in_use} of {cfg['max_parallel']} in use."
    hold = usage_hold(cfg)
    if any(tasks.held_back(cfg, task, hold) for task in queued
           if not tasks.goes_on(task) and task.get("project") in cfg["projects"]):
        return f"Waiting for {workers.label('claude')} usage: {hold.rstrip('.')}."
    return ""


def ours(all_tasks):
    """The ids and names of the sessions the deck started."""
    return {task.get(key) for task in all_tasks for key in ("session", "session_id")} - {None}


def others(mine):
    """The agents' sessions the deck did not start and that have not finished."""
    found = []
    for item in STATUS["listing"]:
        state = item.get("state") or item.get("status") or "unknown"
        cwd = Path(item.get("cwd") or ".")
        if {item.get("id"), item.get("name")} & mine or state == "done":
            continue
        found.append({"id": item.get("id"), "name": item.get("name") or item.get("id"), "state": state,
                      "cwd": str(cwd), "kind": item.get("kind", "")})
    return found


def fix_notes(task):
    """What you asked for when sending work back, or what a Fix checks round fixes and whether it changed anything.
    A round the deck started when the checks failed, not one you pressed, stays named after it finishes,
    until another Fix checks round starts."""
    found = []
    if task.get("auto_fix"):
        found.append(f"Fix checks started: {', '.join(task['auto_fix']['checks'])} failed")
    elif task.get("fixing"):
        found.append("Fixes the pull request's failing checks: " + ", ".join(check["name"] for check in task["fixing"]["checks"]))
    if task.get("unfixed") == task.get("round") and task.get("state") == "pr_open":
        found.append("The Fix checks session changed nothing on the branch; its report says why")
    if note := tasks.sent_back(task).get("text"):
        found.append(f"You sent it back: {note}")
    return found


def numbers(issues):
    return ", ".join(f"#{number}" for number in issues)


def merge_notes(task):
    """What a merge moved on: the parents it closed, the one it left open and why, the tickets it unblocked, and
    what of that still fails."""
    found = []
    if task.get("parents_closed"):
        found.append(f"Closed the parent, its sub-issues all done: {numbers(task['parents_closed'])}")
    if task.get("parent_left"):
        found.append(f"Left the parent open: {task['parent_left']}")
    if task.get("unblocked"):
        found.append(f"Unblocked: {numbers(task['unblocked'])}")
    failed = unblock_failure(task)
    if failed:
        found.append(failed)
    return found


def notes(task):
    """What else to know about a task, one plain line each: the spec it writes, a session stopped at the
    time limit after its report, and what its merge moved on. Where the page can go (the tickets
    task, linked pull requests) is in fields of their own."""
    found = []
    if task.get("spec_path"):
        source = f" from research epic #{task['epic']}" if task.get("epic") else ""
        found.append(f"Writes {task['spec_path']}{source}")
    if task.get("resolving"):
        found.append(f"Merges {task['resolving']['ref']} into the branch to resolve the pull request's conflicts")
    found += fix_notes(task)
    if task.get("tests_stopped"):
        found.append(f"The tests of round {task['tests_stopped']} were stopped, with no result: its review sent the work back")
    if task.get("collect"):
        found.append("Collects the report its stopped session wrote, once a slot is free")
    if task["state"] == "queued" and task.get("unwoken"):
        found.append("Wakes its session, which stopped at a usage limit, once a slot is free")
    if task.get("overran"):
        found.append(f"Stopped at the {task['overran']}-minute limit after it wrote its report; its work went on")
    found += merge_notes(task)
    found += ledger_notes(task)
    found += pull_request_notes(task)
    found += attempts.glance(task)
    return found + token_notes(task)


def run_notes(task):
    """The notes that only record how the rounds ran: lines changed, what each agent ran on, tokens. The page folds
    these away. A review the round did not get is left out, because it bears on accepting the work."""
    return ledger_notes(task) + attempts.glance(task, skipped=False) + token_notes(task)


def pull_request_notes(task):
    """What went wrong around the pull request: its link on the issue, or a resolve that failed."""
    found = []
    if task.get("link_error"):
        found.append(f"The pull request's link was not commented on issue #{task.get('issue')}: {task['link_error']}")
    if task.get("resolve_error"):
        found.append(f"{task['resolve_error']} {tasks.BY_HAND}")
    return found


def ledger_notes(task):
    """The net-lines ledger, one line per round: what the branch adds and removes against its base."""
    rounds = task.get("lines") or {}
    return [f"Lines against the base after round {number}: {tasks.ledger_line(rounds[number])}"
            for number in sorted(rounds, key=int)]


def token_notes(task):
    """What the task's sessions used, in one line; none when no tokens were recorded."""
    tokens = token_totals(task)
    return ["Recorded tokens, from the worker transcripts available, helpers included: " + "; ".join(
        f"{model} {short(sum(counts.values()) - counts['output'])} in ({short(counts['cache_read'])} cached), "
        f"{short(counts['output'])} out" for model, counts in tokens.items())] if tokens else []


def token_totals(task):
    """The tokens of all the task's sessions, per model, the model that used the most output first."""
    totals = {}
    for by_model in (task.get("usage") or {}).values():
        for model, counts in by_model.items():
            into = totals.setdefault(model, dict.fromkeys(tools.USAGE_KEYS, 0))
            for name in into:
                into[name] += counts.get(name, 0)
    return dict(sorted(totals.items(), key=lambda item: -item[1]["output"]))


def short(number):
    """A token count as people read it: 950, 12k, 1.2M."""
    if number >= 999_500:
        return f"{number / 1_000_000:.1f}M"
    return f"{round(number / 1000)}k" if number >= 1000 else str(number)


# The JSON interface the VS Code extension reads. It signs in with the saved token in an
# Authorization header, which a web page cannot send to this port.

def task_view(task, cfg=None):
    """A task as the extension shows it."""
    tone, text = status(task)
    attach = attach_command(task)
    return {key: task.get(key) for key in ("id", "project", "kind", "title", "state", "session_id", "pr", "issue",
                                           "branch", "reason", "review", "tests", "round", "updated", "created",
                                           "review_hold", "board", "history")} | {
        "kind_label": KINDS[task["kind"]], "state_label": tasks.state_label(task), "agents": tasks.agents_of(task),
        "tone": tone, "status": text,
        "needs_you": needs_you(task), "waiting": bool(tasks.waiting(task)),
        "asked": (task.get("asked_card") or task.get("asked") or "")[-4000:], "last": (task.get("last") or "")[-4000:],
        "attachable": attach is not None, "attach": attach, "attach_env": attach_env(task, cfg) if attach else {},
        "worktree": str(tasks.work(task)) if task.get("worktree") and tasks.work(task).exists() else None,
        "notes": notes(task), "actions": allowed(task, cfg), "tickets_task": task.get("tickets_task"),
        # Pull requests the session linked (a command task opens its own), other than the one Accept opened.
        "pulls": [url for url in task.get("pulls", []) if url != task.get("pr")]} | lint_view(task)


def lint_view(task):
    """The `lint` key of a task the deck has linted: its last run's summary; no key for any other task."""
    lint = task.get("lint")
    return {"lint": {key: lint[key] for key in ("passed", "round", "seconds", "skipped")}} if lint else {}


def lint_detail(task):
    """lint_view, with the command, exit code and output of this round's run once it has ended."""
    try:
        run = json.loads(tasks.lint_file(task).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return lint_view(task)
    return {"lint": {"passed": run["passed"], "round": task["round"], "seconds": run["seconds"], "skipped": bool(run.get("skipped"))}
            | {key: redact.redact(run[key]) for key in ("command", "code", "output")}}


def attach_env(task, cfg):
    """What the attach command's terminal is given of its environment (Worker.attach_env): as the session's turns
    noted it, else from the pass_env its project gives now; none without the settings that name it."""
    agent = tasks.worker(task)
    if cfg is None or task.get("project") not in cfg["projects"]:
        return {}
    return agent.attach_env(task["session_id"], tasks.env_of(cfg, task, agent))


def attach_command(task):
    """The command line that opens the task's session in a terminal for the owner; None when there is none
    to open now, such as while a turn-based agent's turn runs."""
    agent = tasks.worker(task)
    if not task.get("session_id") or task["state"] not in ("working", "answered", "held") or not agent.capabilities.detached:
        return None
    try:
        return agent.attach(task["session_id"])
    except Hold:
        return None


def missing_view(cfg, absent):
    """The agents in use that are among `absent`, each with its product's name and what installs it, for Setup."""
    return [{"name": name, "label": workers.PRODUCTS[name], "install": system.INSTALL[name]}
            for name in tasks.agents_in_use(cfg) if name in absent]


def searched_view(cfg, sent):
    """GET /api/searched: the agents in use this deck does not find now, before its loop has looked too, and the
    folders it looks in, which Check setup shows. The folders are kept out of the state, as the sidebar never shows them."""
    return {"missing": missing_view(cfg, absent_agents(cfg)),
            "folders": [redact.redact(folder) for folder in system.path_folders()]}


def listed_view(cfg, task, all_tasks):
    """task_view as the state lists it: a queued task also says why it, not the queue at large, is not starting.
    With nothing in its way another queued task may still take the slot, so no pass is promised to it."""
    if task["state"] != "queued":
        return task_view(task, cfg)
    turn = f"Queued tasks take free slots in order, at a pass every {cfg['loop_seconds']} seconds."
    return task_view(task, cfg) | {"queue_reason": waits_for(cfg, [task], all_tasks) or turn}


def state_view(cfg):
    """Every task, the runner (slots, pause, usage hold, agents not installed and why queued work waits), the
    projects, this deck process and the Claude sessions the deck did not start."""
    all_tasks = tasks.load_all()
    return {"tasks": [listed_view(cfg, task, all_tasks) for task in all_tasks],
            "projects": [{"name": name, "path": str(item["path"]), "repo": item.get("repo") or "",
                          "issues": config.issues_of(item), "workflows": item["workflows"]}
                         for name, item in cfg["projects"].items()],
            "deck": dict(DECK),
            "others": others(ours(all_tasks)),
            "runner": {"paused": (config.HOME / "paused").exists(), "slots": cfg["max_parallel"],
                       "in_use": sum(map(tasks.uses_slot, all_tasks)),
                       "idle": sum(task["state"] in tasks.ACTIVE and bool(task.get("waiting")) for task in all_tasks),
                       "hold": usage_hold(cfg), "missing": missing_view(cfg, missing_with(cfg)), "queue_reason": queue_reason(cfg, all_tasks), "error": STATUS["error"],
                       "windows": STATUS["windows"], "limits": limits_view(cfg)}}


def task_detail(cfg, task):
    """One task with what its page shows: report, the reviewer's findings, lint and test runs, your answers and the brief."""
    findings, result = [], tasks.review_file(task)
    if result.is_file() and not tools.running(result):
        with contextlib.suppress(Hold):
            findings = tools.read_review(result)["findings"]
    # The summary the task keeps, with the command, exit code and output of this round's run.
    tests, run = task.get("tests"), tasks.test_run(task)
    if run:
        tests = (tests or {}) | {"round": task["round"]} | run
    findings = [{key: redact.redact(value) for key, value in item.items()} if isinstance(item, dict) else item
                for item in findings]  # the reviewer quotes the change it read
    # This round's findings come from the review that last began, which may run on another agent than the one
    # whose verdict the task still keeps from an earlier round; with none of this round's, the verdict's show.
    agents = tasks.agents_of(task)
    return task_view(task, cfg) | {"report": tasks.report(task), "findings": findings, "prompt": task["prompt"],
                                   "findings_by": agents["reviewer"] if findings else agents["reviewed_by"],
                                   "answers": [{"at": item["at"], "text": item["text"]} for item in task.get("messages", [])],
                                   "asked": task.get("asked") or "", "last": task.get("last") or "",
                                   "tests": tests, "run_notes": run_notes(task),
                                   "attempts": attempts.view(task), "tickets": task.get("tickets", []),
                                   "proposals": tasks.proposed(task)} | lint_detail(task)


def changes_view(cfg, task):
    """The files the task changed, against the commit it started from, and its test run."""
    return {"base": task.get("base"), "files": tasks.changes(cfg, task), "tests": tasks.test_run(task)}


def file_view(cfg, task, side, path):
    """One file of a task's change, on its base or worktree side, for the extension's diff."""
    if side not in ("base", "work"):
        raise Hold("Ask for side=base or side=work")
    if not (tasks.work(task).exists() and task.get("base")):
        raise Hold("This task has no worktree to compare")
    text = tasks.read_base(cfg, task, path) if side == "base" else tasks.read_work(cfg, task, path)
    return {"text": text or "", "missing": text is None}


def issue_number(value, kind):
    """The optional GitHub issue a new task names, as the New task form checks it."""
    issue = "" if value is None else str(value).strip()
    if issue and (not re.fullmatch(r"[0-9]{1,10}", issue) or not int(issue) or kind == "command"):
        raise Hold("Enter a positive GitHub issue number for research or development, or leave it blank")
    return int(issue) if issue else None


def text_field(body, key):
    value = body.get(key, "")
    if not isinstance(value, str):
        raise Hold(f"{key} must be text")
    return value


STOPPING = ("linting", "testing", "reviewing")  # threads inside the deck process, cut short when it stops


def reload(cfg):
    """POST /api/config/reload: read config.toml again and take every setting a running deck can change
    at once (all but config.RESTART) into `cfg`, the settings the loops and the API read. Returns which
    changed, and which restart settings changed and wait for the next start. Called under tasks.LOCK."""
    fresh = config.load()

    def flat(settings):
        found = {("deck", item.key): settings.get(item.key.split(".")[0], {}).get(item.key.split(".")[1])
                 if "." in item.key else settings.get(item.key) for item in config.SCHEMA if item.scope == "deck"}
        found[("board_status", "*")] = settings.get("board_status")  # every board's table, compared whole
        found[("board_area", "*")] = settings.get("board_area")
        for name, project in settings["projects"].items():
            found[("project", name)] = {key: str(value) if key == "path" else value for key, value in project.items()}
        return found
    before, after, listed = flat(cfg), flat(fresh), board.repos(cfg).keys()
    areas = [settings.get("board_area") or {} for settings in (cfg, fresh)]
    changed = sorted({key for key in before.keys() | after.keys() if before.get(key) != after.get(key)})
    restart = [key for scope, key in changed if scope == "deck" and key in config.RESTART]
    look_for_agents(cfg, {key: value for key, value in fresh.items() if key not in config.RESTART})
    board.configure(cfg)
    events.bump("status")
    for key in areas[0].keys() | areas[1].keys():
        if areas[0].get(key) != areas[1].get(key):  # an open tab reads its board again, as the deck has it
            events.bump(f"board:{key}")
    if board.repos(cfg).keys() != listed:  # the board list is read for these
        events.bump("boards")
    if {("deck", "github_app_client_id"), ("deck", "github_oauth_client_id")} & set(changed):
        # Setup offers each sign-in once there is an App to sign in with
        events.bump("signin")
    return {"applied": [{"scope": scope, "key": key} for scope, key in changed if key not in restart or scope != "deck"],
            "restart": restart}
BOARD_ROUTES = {"GET": ("/api/boards", "/api/board"),
                "POST": ("/api/board/item", "/api/board/move", "/api/board/priority", "/api/board/area", "/api/board/run",
                         "/api/board/run-ready", "/api/board/keep-going", "/api/board/spec", "/api/keep")}
READY_MOST = 50  # the tickets one Run ready may name
# Run ready starts no ticket after this long. One ticket may still take 120 s (a 60 s re-read, a 60 s GitHub
# edit) once begun, so its answer comes by about 210 s; the extension waits 300 s for it.
READY_SECONDS = 90


def option_id(sent, key, required=False):
    """An option id a client sent: text, or null to clear the field. board checks it against the schema.
    A required one must be sent, so a call that leaves it out never clears the field by accident."""
    if required and key not in sent:
        raise Hold(f"Send {key}: an option id, or null for none")
    value = sent.get(key)
    if value is not None and (not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", value)):
        raise Hold(f"{key} is an option id or null")
    return value


def not_stopping():
    if SHUTTING.is_set():
        raise Hold("The deck is stopping")


def takeover_list(value):
    """The assignees a client confirmed taking an issue over from, as the 409 named them."""
    if value is None:
        return []
    if (not isinstance(value, list) or len(value) > 20
            or not all(isinstance(login, str) and board.LOGIN.fullmatch(login) for login in value)):
        raise Hold("takeover is the list of assignees you confirmed taking the issue over from")
    return value


def me():
    try:
        return board.viewer()
    except Hold:
        return None  # every assignee then counts as someone else, and you are asked first


def seen_of(offered):
    """What a client saw when it offered a run beside a move, checked for shape: {board, signin, viewer, status_id}."""
    names = ("board", "signin", "viewer", "status_id")
    if (not isinstance(offered, dict) or not all(isinstance(offered.get(name), str | None) for name in names)
            or not offered.get("board") or not offered.get("status_id")):
        raise Hold("offered is the board, signin, viewer and status_id the run was offered on")
    return offered


def ticket_refusal(cfg, row):
    """Why a card as just read is no ticket to offer a run on, or None. A drawer's Run still runs some of these."""
    number, found = row.get("number"), row["flow"]
    if not found or "state" not in found:  # a closed issue's says only needs_owner
        return f"Issue #{number} is closed, or is not a ticket"
    if found["guarded"]:
        return f"Issue #{number} is guarded: run it from its card"
    if found["state"] in ("blocked", "parked"):
        return f"Issue #{number} is blocked or parked"
    if not board.blockers_read(row):
        return f"Issue #{number} has a Blocked by line the deck cannot read"
    if found["untracked"] or found.get("unreadable") or any(blocker["state"] != "CLOSED" for blocker in found["blockers"]):
        return f"Issue #{number} still waits on what it is blocked by"
    if any(pull.get("state") == "OPEN" for pull in row.get("prs") or ()):
        return f"Issue #{number} has an open pull request"
    return None


def reopened(row):
    """Why one of a card's blockers still holds it back on GitHub, or None. The card's blockers are resolved against the
    deck's copy of the board, so one reopened since still reads as closed there. One GitHub cannot answer for is a Hold."""
    for blocker in row["flow"]["blockers"]:
        if github.issue_state(blocker["repo"] or row["repo"], blocker["number"]) != "CLOSED":
            return f"Issue #{row.get('number')} still waits on what it is blocked by"
    return None


def offer_refusal(cfg, key, signin, row, kind, seen, login):
    """Why the run a client offered beside a move (`seen`, seen_of) may not start on the card as just read, or None.
    The client can only check the deck's copy of the board, which may be older than GitHub. `login` is who is signed
    in now."""
    number = row.get("number")
    if seen["board"] != key:
        return f"Issue #{number} was offered on another board"
    if (seen.get("signin"), seen.get("viewer")) != (signin, login):
        return f"The sign-in for board {key} changed since the run was offered"
    queued = board.status_name(cfg, key, "queued").lower()
    if row.get("status_id") != seen["status_id"] or (row.get("status") or "").lower() != queued:
        return f"Issue #{number} has moved since the run was offered"
    if tasks.label_kind(cfg, row.get("labels") or ()) != kind:
        return f"Issue #{number} no longer offers that run: its kind changed"
    return ticket_refusal(cfg, row) or reopened(row)


def run_card(cfg, item, kind, takeover, destination=None, offered=None):
    """Run on a card: read the item again (1 point), then queue its task. tasks.run_issue takes the
    task lock itself, and only around its checks and the queue, never around the GitHub edit. `offered`
    (seen_of) comes with a run a move's notice offered, which the card as read again must still allow."""
    if not isinstance(kind, str) or kind not in tasks.RUN_KINDS:
        raise Hold(f"kind is {', '.join(tasks.RUN_KINDS)}")
    takeover = takeover_list(takeover)
    seen = None if offered is None else seen_of(offered)
    key, entry, _ = board.locate(item)
    board.allowed_key(cfg, key)
    row = board.decorate(cfg, board.refresh(key, item), entry)
    # An offered run asks who is signed in and edits the issue as that account, however long its lookups take.
    with github.client().one_sign_in() if seen else contextlib.nullcontext():
        login = board.viewer(fresh=True) if seen else me()
        refusal = seen and offer_refusal(cfg, key, board.read_by(entry), row, kind, seen, login)
        if refusal:
            raise Hold(refusal)
        target = {"key": key, "project_id": entry["project"]["id"], "item_id": item}
        task = tasks.run_issue(cfg, row, kind, takeover, login, target, guard=not_stopping, destination=destination)
    return task_view(task, cfg)


def run_ready(cfg, epic, items, budget=None):
    """Run ready on an epic: start each of the tickets the client showed (`items`) that is still one
    Run ready starts, as development. Each is read again (1 point) and checked as its own Run is, with
    no takeover: one assigned to someone else is skipped, never unassigned. The queue keeps at most
    max_parallel of them running at once.

    It always answers what it did, {started, skipped}: a ticket that cannot start is skipped with the
    reason, and the others still start. Once the deck begins stopping, or `budget` seconds
    (READY_SECONDS) have gone, the tickets not yet reached are skipped with that reason, so the answer
    comes well inside the extension's wait and no ticket is assigned after it has given up."""
    if not isinstance(items, list) or not 0 < len(items) <= READY_MOST or not all(
            isinstance(item, str) and board.ITEM.fullmatch(item) for item in items):
        raise Hold(f"items is the list of 1 to {READY_MOST} board items Run ready showed")
    key, _, head = keep.epic_of(epic)
    board.allowed_key(cfg, key)
    until = time.monotonic() + (READY_SECONDS if budget is None else budget)
    login, started, skipped = me(), [], []
    stop = None
    for item in dict.fromkeys(items):
        number = None
        try:
            _, _, row = board.locate(item)
            number = row.get("number")
            if stop is None and SHUTTING.is_set():
                stop = "The deck is stopping"
            elif stop is None and time.monotonic() > until:
                stop = "Run ready ran out of time before this one; press it again"
            if stop:
                raise Hold(stop)
            started.append(task_view(keep.start(cfg, key, head, item, login, not_stopping), cfg))
        except (Hold, tools.Stopping, OSError, ValueError, KeyError, TypeError, AttributeError) as problem:
            # Whatever went wrong with one ticket, those already started are still answered.
            skipped.append({"item": item, "number": number, "reason": redact.redact(str(problem) or type(problem).__name__)})
    return {"started": started, "skipped": skipped}


def board_call(cfg, method, path, params, sent):
    """The board's routes. Every id is checked: a board's owner against the configured repositories, an
    item against the rows the deck has read, an option against the board's fields."""
    if method == "GET" and path == "/api/boards":
        return board.boards(cfg)
    if method == "GET":
        # `viewer` is your GitHub login, for the board's "assigned to me" filter; null when GitHub cannot say.
        # Read first: a ticket assigned to you can still be one Run ready starts (board.flow).
        login = me()
        key = board.board_key(params.get("owner"), params.get("number"))
        try:
            shown = board.view(cfg, key)
        except Hold as problem:
            if not board.own_board(key, ask=False):
                raise
            # The deck answers such a board from its own copy while the sign-in may read it, so there is none.
            raise Answer(HTTPStatus.CONFLICT, {"error": str(problem), "unreadable": True}) from None
        # keep_going: the epics of this board switched on, with what Keep going last did in each.
        # keep_projects: the projects switched on that start tickets from this board.
        # keep_skips: the items Keep going never starts, an issue that already had a deck task.
        return shown | {"viewer": login, "keep_going": keep.on_board(key), "keep_projects": keep.projects_on(key),
                        "keep_skips": keep.skipped(cfg, shown["items"])}
    return BOARD_WRITES[path](cfg, sent)


def move_card(cfg, sent):
    """/api/board/move: a card to another Status, or to none."""
    item = sent.get("item")
    option_id(sent, "from")  # the column the client showed the card in; checked, not trusted
    row, was = board.move(cfg, item, option_id(sent, "status_id", required=True))
    _, entry, _ = board.locate(item)
    # Undo moves the card back to the Status it had on the deck's copy of the board, its `from`.
    return {"row": board.decorate(cfg, row, entry), "from": was}


def set_priority(cfg, sent):
    """/api/board/priority: an issue's Priority, or none."""
    item = sent.get("item")
    row = board.set_priority(cfg, item, option_id(sent, "option", required=True))
    _, entry, _ = board.locate(item)
    return {"row": board.decorate(cfg, row, entry)}


def set_area(cfg, sent):
    """/api/board/area: the option a card has in the board's area field, or none. The board's setting names the field."""
    key = board.board_key(sent.get("owner"), sent.get("number"))
    item, seen = sent.get("item"), option_id(sent, "from", required=True)
    row = board.set_area(cfg, key, item, option_id(sent, "option", required=True), seen)
    _, entry, _ = board.locate(item)
    return {"row": board.decorate(cfg, row, entry)}


def keep_going(cfg, sent):
    """/api/board/keep-going: switch Keep going on or off for an epic."""
    if not isinstance(sent.get("epic"), str) or not board.ITEM.fullmatch(sent["epic"]):
        raise Hold("epic is a board item id")
    return {"keep_going": keep.switch(cfg, sent["epic"], sent.get("on"))}


def keep_project(cfg, sent):
    """/api/keep: switch Keep going on or off for all the epics of a project."""
    if not isinstance(sent.get("project"), str) or not config.NAME.fullmatch(sent["project"]):
        raise Hold("project is the name of a deck project")
    return {"keep_projects": keep.switch_project(cfg, sent["project"], sent.get("on"))}


def write_spec(cfg, sent):
    """/api/board/spec: queue the spec of a finished research epic, for one phase."""
    item = sent.get("item")
    key, entry, _ = board.locate(item)
    board.allowed_key(cfg, key)
    row = board.decorate(cfg, board.refresh(key, item), entry)
    with tasks.LOCK:
        not_stopping()
        return task_view(tasks.run_spec(cfg, row, sent.get("phase")), cfg)


def new_item(cfg, sent):
    """/api/board/item: a new issue on the board, run at once when `start` names a kind."""
    key = board.board_key(sent.get("owner"), sent.get("number"))
    start = sent.get("start")
    if start not in (None, "", *tasks.RUN_KINDS):
        raise Hold(f"start is empty or {', '.join(tasks.RUN_KINDS)}")
    for name in ("repo", "title", "body", "kind"):
        text_field(sent, name)
    if sent.get("parent") is not None and (not isinstance(sent["parent"], str) or not board.ITEM.fullmatch(sent["parent"])):
        raise Hold("parent is a board item id or null")
    made = board.create(cfg, key, sent.get("repo", ""), sent.get("title", ""), sent.get("body", ""), sent.get("kind", ""),
                        option_id(sent, "priority"), sent.get("parent"), option_id(sent, "status"), option_id(sent, "area"))
    # From here the issue exists: everything is answered with a 200 that names it, never a 409 that
    # would have the client create it again.
    answer = {"issue": made["issue"], "row": None, "task": None, "problems": made["problems"]}
    try:
        if made["row"]:
            _, entry, _ = board.locate(made["row"]["item"])
            answer["row"] = board.decorate(cfg, made["row"], entry)
        if start and not answer["row"]:
            answer["start_error"] = "Its card could not be read, so it did not start; run it from the board"
        elif start:
            answer["task"] = run_card(cfg, made["row"]["item"], start, None, sent.get("destination"))
    # Decorating the card reads the deck's task files, and starting it runs commands a stopping deck ends:
    # neither failure may lose the issue.
    except (Hold, AttributeError, KeyError, TypeError, ValueError, OSError, tools.Stopping) as problem:
        if start:
            answer["start_error"] = str(problem)
        else:
            answer["problems"].append(str(problem))
    return answer


BOARD_WRITES = {"/api/board/item": new_item, "/api/board/move": move_card, "/api/board/priority": set_priority,
                "/api/board/area": set_area,
                "/api/board/run": lambda cfg, sent: run_card(cfg, sent.get("item"), sent.get("kind"), sent.get("takeover"),
                                                           sent.get("destination"), sent.get("offered")),
                "/api/board/run-ready": lambda cfg, sent: run_ready(cfg, sent.get("epic"), sent.get("items")),
                "/api/board/keep-going": keep_going, "/api/board/spec": write_spec, "/api/keep": keep_project}


class Answer(Exception):
    """A call answered with `status` and a JSON `body` of its own, rather than 200 or a Hold's 409."""

    def __init__(self, status, body):
        super().__init__(body.get("error", ""))
        self.status, self.body = status, body


def board_answer(cfg, method, path, params, sent):
    """A board call. GitHub is read and written outside the task lock, so a slow GitHub holds up neither the
    loop nor other calls; only queueing a task takes it."""
    if method == "POST" and SHUTTING.is_set():
        raise Hold("The deck is stopping")
    try:
        return board_call(cfg, method, path, params, sent)
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise Hold(f"GitHub's answer was not what the deck expected: {type(error).__name__}: {error}") from error
    except tools.Stopping as error:
        raise Hold("The deck is stopping") from error


TASK_PATH = re.compile(r"/api/task/([0-9]+)(?:/(accept|merge|reject|retry|revise|resolve|fix|close|cut|answer|ticket|proposals|log|changes|file))?")
TASK_READS = (None, "log", "changes", "file")  # what a GET on a task reads; every other name is a POST
REASON_MOST = 300  # the characters of a refusal's reason that deck.log keeps


def reason_line(cfg, path, problem):
    """Why a POST was refused, as deck.log says it. It never raises: the client still gets its answer."""
    task_path, task = TASK_PATH.fullmatch(path), None
    try:
        if task_path:
            with contextlib.suppress(Hold):  # no such task, which is then the reason itself
                task = tasks.get(task_path[1])
        said = tasks.one_line(cfg, getattr(problem, "logged", "") or str(problem), task)
    except (Hold, OSError, ValueError):  # the error names a path, which nothing has been able to check
        said = "Reason left out. The deny lists could not be checked"
    return said[:REASON_MOST]


def deck_call(cfg, method, path, params, sent):
    """Every call but the board's, the sign-ins' and the state. Called under tasks.LOCK."""
    if method == "POST" and SHUTTING.is_set():
        raise Hold("The deck is stopping")
    task_path = TASK_PATH.fullmatch(path)
    call = DECK_CALLS.get((method, path))
    if task_path and (method == "GET") == (task_path[2] in TASK_READS):
        task = tasks.get(task_path[1])
        return task_read(cfg, task, task_path[2], params) if method == "GET" else task_action(cfg, task, task_path[2], sent)
    if task_path or call is None:
        raise Answer(HTTPStatus.NOT_FOUND, {"error": "No such call"})
    return call(cfg, sent)


def task_read(cfg, task, sub, params):
    """GET /api/task/<id>, and its log, changes and one file of them."""
    if sub is None:
        return task_detail(cfg, task)
    if sub == "log":
        if not task.get("session_id"):
            raise Hold(f"Task {task['id']} has no session yet")
        # The worker reads its own log and says what it lacks to; the agent owns the transcript, so it is
        # left as it is, and what is served is redacted.
        return {"text": redact.redact(tasks.worker(task).logs(task["session_id"], tasks.passed_env(cfg)))}
    if sub == "changes":
        return changes_view(cfg, task)
    return file_view(cfg, task, params.get("side", ""), params.get("path", ""))


def task_action(cfg, task, sub, sent):
    """POST /api/task/<id>/<action>: the action tasks.<action> takes, a ticket from the report, or
    the owner's choice of a proposal."""
    if sub == "ticket":
        tasks.ticket(cfg, task, text_field(sent, "title").strip() or task["title"])
    elif sub == "proposals":
        tasks.choose_proposal(task, sent.get("round"), sent.get("index"), sent.get("ticked"))
    elif sub == "revise":
        tasks.revise(cfg, task, text_field(sent, "note"))
    elif sub == "answer":
        tasks.answer(cfg, task, text_field(sent, "words"))
    else:
        getattr(tasks, sub)(cfg, task)
    return task_view(task, cfg)


def new_task(cfg, sent):
    """POST /api/task: a task from the New task form, checked the way the form checks it. It takes tasks.LOCK
    itself, once GitHub has answered."""
    kind, project = text_field(sent, "kind"), text_field(sent, "project")
    title, prompt = text_field(sent, "title"), text_field(sent, "prompt")
    issue = issue_number(sent.get("issue"), kind)
    asked = guard_source(cfg, project, kind, issue)
    labels = issue_guard(asked, issue)
    with tasks.LOCK:
        not_stopping()
        # Classified here, under one set of settings. After a reload that changed what was asked about, the labels read
        # answer another question, and the task is queued as one whose labels the deck did not read.
        labelled = {}
        if labels is not None and guard_source(cfg, project, kind, issue) == asked:
            labelled = {"guarded": tasks.is_guarded(cfg, labels)}
        return task_view(tasks.add(cfg, project, kind, title, prompt, issue=issue, **labelled), cfg)


def guard_source(cfg, name, kind, issue):
    """What decides whether a new development task's issue is guarded: (its repository, the guarded label), or None
    when there is no issue to ask about."""
    project = cfg["projects"].get(name)
    if kind != "dev" or not issue or not project or not (repo := config.issues_of(project)):
        return None
    return repo, cfg["labels"]["guarded"]


def issue_guard(asked, issue):
    """The labels that tell whether a new development task's issue is guarded, read from `asked` (guard_source); None
    when there is nothing to ask about or the deck cannot read them, which its brief takes as guarded."""
    if not asked:
        return None
    try:
        return github.issue_labels(asked[0], issue)
    except Hold:
        return None


def reload_call(cfg, sent):
    try:
        return reload(cfg)
    except (OSError, ValueError) as error:
        raise Hold(f"config.toml was not loaded again: {error}") from error


def pause(paused):
    """POST /api/pause and /api/resume: whether queued work may start."""
    if paused:
        (config.HOME / "paused").touch()
    else:
        (config.HOME / "paused").unlink(missing_ok=True)
    events.bump("status")
    return {"paused": paused}


def cut_short(task):
    """The task as a stop would cut it short, or None. A review held for its reviewer's window runs nothing yet, so only
    the tests that run beside it would be cut, and the task is given as testing."""
    if task["state"] in STOPPING and not task.get("review_hold"):
        return task
    return task | {"state": "testing"} if tasks.tests_beside(task) else None


def shutdown(cfg, sent):
    """POST /api/shutdown. A stop that would cut work short is refused, naming it, unless `force` is true."""
    busy = [cut for task in tasks.load_all() if (cut := cut_short(task))]
    if busy and sent.get("force") is not True:
        named = ", ".join(f"#{task['id']} {tasks.state_label(task).lower()}" for task in busy)
        raise Answer(HTTPStatus.CONFLICT, {
            "error": f"Stopping the deck cuts short {named}; the deck runs it again after it starts",
            "busy": [{"id": task["id"], "title": task["title"], "state": task["state"],
                      "state_label": tasks.state_label(task), "agents": tasks.agents_of(task)} for task in busy]})
    SHUTTING.set()
    events.close()
    return {"stopping": True, "pid": os.getpid(), "managed": DECK["managed"]}


DECK_CALLS = {("GET", "/api/searched"): searched_view,
              ("POST", "/api/config/reload"): reload_call, ("POST", "/api/pause"): lambda cfg, sent: pause(True),
              ("POST", "/api/resume"): lambda cfg, sent: pause(False), ("POST", "/api/shutdown"): shutdown}


UNREAD = object()  # in place of a sign-in's mark, when the store that keeps it cannot be read


class SignIn:
    """The device flow under way, and why the last one ended without a sign-in, which the file `kept` in the deck's
    home holds, so a restart still says it, and a sign-in kept by another process, such as `deck signin`, drops it.
    `unkept` is what that file should say when it could not be written or removed: the deck says it while it runs, or
    until the sign-in kept is no longer `before`, the one of that time, as another process then dropped the reason.
    A store that cannot be read shows no change: `before` is then the sign-in found once it can be.
    `lock` guards the flow and is never held while GitHub is asked for a code. `starting`, taken before it, is: whoever
    starts a flow, or ends one so that none may follow from a start under way, waits for that start."""
    device: github.Device | None = None
    kept = github.FAILED
    unkept: str | None = None
    before: object = None
    starting = threading.Lock()
    lock = threading.Lock()
    mark = staticmethod(github.signed_mark)

    @property
    def error(self):
        if self.unkept and (now := self.signed()) is not UNREAD:
            if self.before is UNREAD:
                self.before = now
            elif now != self.before:
                self.unkept = ""
        return github.failure(self.kept) if self.unkept is None else self.unkept

    @error.setter
    def error(self, text):
        self.unkept = None if github.keep_failure(self.kept, text) else text
        self.before = self.signed() if self.unkept else None

    def signed(self):
        """The mark of the sign-in kept now, None when there is none, or UNREAD when the store cannot be read."""
        try:
            return self.mark()
        except Hold:
            return UNREAD

    def start(self, flow, *scope):
        """Start `flow`, for an OAuth App with its scope, with `starting` held, and answer its device. When GitHub gives
        no code, why is kept as for a flow that failed later, and an earlier flow whose code still waits goes on. An
        answer that comes once the deck stops changes nothing: interrupt says how the earlier flow ended."""
        try:
            device = flow.start(*scope)
        except Hold as problem:
            with self.lock:
                if not tools.STOPPING.is_set():
                    if pending(self.device) is None:
                        self.device = None
                    self.error = str(problem)
            events.bump("signin")
            raise
        with self.lock:
            if tools.STOPPING.is_set():
                raise Hold("The deck is stopping")
            self.device, self.error = device, ""
        return device

    def interrupt(self):
        """Keep that the deck's stop ended a sign-in under way, whose thread may not get to run again. The lock may be
        held while a sign-in is kept, which the stop does not wait long for."""
        if not self.lock.acquire(timeout=2):
            return
        try:
            if self.device is not None:
                self.device, self.error = None, INTERRUPTED
        finally:
            self.lock.release()


class BoardSignIn(SignIn):
    """The same for the boards of personal accounts, with what the flow under way asks for: whether to cover private
    repositories too."""
    kept = board_signin.FAILED
    mark = staticmethod(board_signin.mark)
    private = False


INTERRUPTED = "The deck stopped before the code was entered"  # said once the deck runs again
SIGNIN, BOARD_SIGNIN = SignIn(), BoardSignIn()


def pending(device):
    """The code a sign-in waits for, as the API shows it; None when none waits."""
    waiting = device is not None and device.expires > time.time()
    return {"user_code": device.user_code, "verification_uri": device.uri, "expires": device.expires} if waiting else None


def signin_view(cfg=None, sent=None):
    """GET /api/signin: whether the deck is signed in to GitHub, whether a GitHub App is set to sign in with (`app`,
    never its client id), and the code to enter while a sign-in waits for it. Read under the lock a finished sign-in
    keeps its tokens under, so no answer shows both."""
    with SIGNIN.lock:
        device, error, signed = SIGNIN.device, SIGNIN.error, github.status()
    return signed | {"app": bool((cfg or {}).get("github_app_client_id")), "error": error, "pending": pending(device)}


def start_signin(cfg, sent):
    """POST /api/signin: start GitHub's device flow, unless one waits for its code already. A thread of the deck's
    polls GitHub until the code is entered or lapses, then keeps the tokens in the Keychain."""
    not_stopping()
    with SIGNIN.starting:
        if pending(SIGNIN.device) is None:
            flow = github.DeviceFlow(cfg["github_app_client_id"])
            threading.Thread(target=finish_signin, args=(flow, SIGNIN.start(flow)), daemon=True).start()
    events.bump("signin")
    return signin_view(cfg)


def keep_signin(pair, client_id):
    """Keep the tokens of the App's sign-in."""
    def keep():
        github.sign_in(pair, client_id)
        board.relist()  # a list read before held the earlier sign-in's answer
    return keep


def finish_signin(flow, device, kept=keep_signin, at=None):
    """Poll until the code is entered, and keep the tokens unless a sign-out or a newer start replaced this flow.
    However it ends, the code it waited for is no longer shown. `kept` takes the tokens and the client id they came
    from, and gives what keeps them, called under the lock of `at`, the SignIn under way (SIGNIN). Why it failed is
    written to the deck's home, so it is scrubbed of the code and of any tokens it got."""
    at = at or SIGNIN
    error = "The sign-in stopped on an error the deck did not expect"
    secret = [device.code, device.user_code]
    try:
        pair = flow.poll(device, lambda seconds: tools.STOPPING.wait(seconds) or at.device is not device)
        secret += [token for token in (pair.access, pair.refresh) if token]
        keep = kept(pair, flow.client_id)
        with at.lock:
            if at.device is device:
                keep()
                at.device = None
        error = ""
    except tools.Stopping:
        error = INTERRUPTED
    except Hold as problem:
        error = github.scrub(str(problem), *secret)
    finally:
        with at.lock:
            if at.device is device:
                at.device, at.error = None, error
        events.bump("signin")


def signout(cfg, sent):
    """POST /api/signout: drop the tokens from the Keychain, and forget a sign-in that waits for its code."""
    with SIGNIN.starting, SIGNIN.lock:
        SIGNIN.device, SIGNIN.error = None, ""
    github.sign_out()
    board.relist()
    events.bump("signin")
    return signin_view(cfg)


def board_signin_view(cfg, sent=None):
    """GET /api/signin/board: whether the deck is signed in for the Projects boards of personal accounts, and whether
    for private repositories too, whether there is an OAuth App to sign in with (`app`, never its client id), whether
    GitHub ended the last sign-in (`expired`, and `error` how), and the code to enter while a sign-in waits for it."""
    with BOARD_SIGNIN.lock:
        device, error, signed = BOARD_SIGNIN.device, BOARD_SIGNIN.error, board_signin.status()
    ended = "" if signed["signed_in"] else board_signin.TOKEN.ended
    return signed | {"app": bool(cfg.get("github_oauth_client_id")), "expired": bool(ended), "error": error or ended,
                     "pending": pending(device)}


def start_board_signin(cfg, sent):
    """POST /api/signin/board: start the OAuth App's device flow, for public repositories or with `private` for private
    ones too, unless one for the same choice waits for its code already. `changed` says instead that `deck board`
    has just kept a pasted token or dropped one, so a flow under way stops and the boards are read again."""
    not_stopping()
    private, changed = sent.get("private", False), sent.get("changed", False)
    if type(private) is not bool or type(changed) is not bool:
        raise Hold("private and changed are true or false")
    with BOARD_SIGNIN.starting:
        if changed:
            with BOARD_SIGNIN.lock:
                BOARD_SIGNIN.device, BOARD_SIGNIN.error, board_signin.TOKEN.ended = None, "", ""
            board.signin_changed()
        elif pending(BOARD_SIGNIN.device) is None or BOARD_SIGNIN.private != private:
            flow = board_signin.flow(cfg["github_oauth_client_id"])
            device = BOARD_SIGNIN.start(flow, board_signin.scope(private))
            BOARD_SIGNIN.private = private
            threading.Thread(target=finish_signin, args=(flow, device, keep_board_signin(private), BOARD_SIGNIN),
                             daemon=True).start()
    events.bump("signin")
    return board_signin_view(cfg)


def keep_board_signin(private):
    def kept(pair, client_id):
        tokens = board_signin.approved(pair, client_id, private)  # asks GitHub, so before the lock is taken

        def keep():
            board_signin.keep(tokens)
            board.signin_changed()
        return keep
    return kept


def board_signout(cfg, sent):
    """POST /api/signout/board: drop the board sign-in from the Keychain, and the boards read with it."""
    with BOARD_SIGNIN.starting, BOARD_SIGNIN.lock:
        BOARD_SIGNIN.device, BOARD_SIGNIN.error = None, ""
        board_signin.sign_out()
    board.signin_changed()
    return board_signin_view(cfg)


def access_view(cfg, sent=None):
    """GET /api/signin/access: whether the App reaches each project's repository and board, as the signed-in user's
    token sees it (github.access), and the App's install page when github_app_slug names it. `expired` says the
    sign-in ran out on the way, and `error` why the check did not finish."""
    slug = cfg.get("github_app_slug") or ""
    answer = {"signed_in": False, "expired": False, "error": "", "projects": [],
              "install": f"https://github.com/apps/{slug}/installations/new" if slug else ""}
    if not github.status()["signed_in"]:
        return answer
    try:
        rows = github.access(github.Client(github.DeviceToken(cfg["github_app_client_id"])), board.repos(cfg))
    except github.Lapsed as lapsed:
        return answer | {"expired": True, "error": str(lapsed)}
    except Hold as problem:
        return answer | {"signed_in": True, "error": str(problem)}
    return answer | {"signed_in": True, "projects": rows}


class Onboarding:
    """The GitHub App creation whose one-shot page waits, if any."""
    creation: onboard.Creation | None = None
    lock = threading.Lock()


ONBOARDING = Onboarding()


def create_app(cfg, sent):
    """POST /api/app: open a one-shot page on 127.0.0.1 that creates the account's own GitHub App, for `org` or the
    user's account, and answer its `url` for the extension to open. An App already set is replaced only when `replace`
    is true; a page that waits already stops answering."""
    not_stopping()
    previous = onboard.app_set(cfg)
    if any(previous) and sent.get("replace") is not True:
        raise Hold(f"{onboard.SET}; send replace to create another in its place")
    org, name = sent.get("org") or "", sent.get("name") or ""
    if not (isinstance(org, str) and isinstance(name, str)):
        raise Hold("Send org and name as text")
    with ONBOARDING.lock:
        if ONBOARDING.creation is not None:
            ONBOARDING.creation.done.set()
        creation, server = onboard.start(org, name, previous)
        ONBOARDING.creation = creation
    threading.Thread(target=onboarded, args=(cfg, creation, server), daemon=True).start()
    return {"url": creation.url, "expires": creation.expires}


def onboarded(cfg, creation, server):
    """Serve the page until it ends; a created App's settings are taken at once, and Setup reads the sign-in again.
    A sign-in under way is the old App's: it stops, and the new App is taken, under the locks a sign-in starts under,
    so the next sign-in is the new App's. The loop never takes those locks under tasks.LOCK, so the order is safe."""
    onboard.serve(creation, server, tools.STOPPING.is_set)
    if creation.app is not None:
        with SIGNIN.starting, SIGNIN.lock, tasks.LOCK:
            SIGNIN.device, SIGNIN.error = None, ""
            reload(cfg)


# Outside tasks.LOCK: they wait on GitHub and the Keychain.
UNLOCKED_CALLS = {("POST", "/api/task"): new_task, ("GET", "/api/signin"): signin_view, ("POST", "/api/signin"): start_signin,
                  ("POST", "/api/signout"): signout, ("GET", "/api/signin/access"): access_view,
                  ("GET", "/api/signin/board"): board_signin_view, ("POST", "/api/signin/board"): start_board_signin,
                  ("POST", "/api/signout/board"): board_signout,
                  ("POST", "/api/app"): create_app}


class DeckServer(ThreadingHTTPServer):
    cfg: dict[str, Any]  # the settings serve started with; the handlers read them

    def server_bind(self):
        """Bind without HTTPServer's lookup of the address's host name, which nothing here reads. That lookup
        runs between bind and listen, so while a slow resolver answers, the port is bound but not listening,
        and a Mac drops the connections it gets rather than refusing them: clients wait until they time out."""
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.socket.getsockname()[:2]


class Handler(BaseHTTPRequestHandler):
    began = 0.0  # when this request's line had been read, by time.monotonic
    reason = ""  # why this request was refused, where its line in deck.log says so

    def parse_request(self):
        self.began, self.reason = time.monotonic(), ""
        return super().parse_request()

    @property
    def deck_server(self):
        """The server, as serving() makes it: a DeckServer."""
        return cast("DeckServer", self.server)

    def local(self):
        if self.headers.get("Host") == f"127.0.0.1:{self.deck_server.server_port}":
            return True
        self.close_connection = True
        self.respond("Use the deck's loopback address, 127.0.0.1\n", status=HTTPStatus.BAD_REQUEST)
        return False

    def api_allowed(self):
        """The extension's sign-in: a bearer token whose hash token.hash holds."""
        if SIGN_IN.allowed(self.headers.get("Authorization", "")):
            return True
        self.respond(json.dumps({"error": "The deck does not know this sign-in. In VS Code, run FinkyDeck: Reset sign-in "
                                          "to pair this window with the deck"}), "application/json",
                     HTTPStatus.UNAUTHORIZED)
        return False

    def api(self, method, sent=None):
        # A new issue's answer is sent inside CREATING, so a stopping deck waits for it.
        new_issue = method == "POST" and self.path.partition("?")[0] == "/api/board/item"
        with CREATING if new_issue else contextlib.nullcontext():
            self.call_api(method, sent)

    def call_api(self, method, sent):
        cfg, sent = self.deck_server.cfg, sent or {}
        path, _, query = self.path.partition("?")
        # A path that is not UTF-8 arrives percent-encoded byte by byte, and keeps those bytes.
        params = {key: values[0] for key, values in parse_qs(query, errors="surrogateescape").items()}
        try:
            if path in BOARD_ROUTES.get(method, ()):
                body = board_answer(cfg, method, path, params, sent)
            elif (method, path) in UNLOCKED_CALLS:
                body = UNLOCKED_CALLS[method, path](cfg, sent)
            elif (method, path) == ("GET", "/api/state"):
                # Without the lock, which an accept or a merge holds while it waits for git and GitHub: every task is
                # read as last saved.
                with SETTINGS:
                    settings = dict(cfg) | {"missing_agents": STATUS["missing"]}
                body = state_view(settings)
            else:
                with tasks.LOCK:
                    body = deck_call(cfg, method, path, params, sent)
        except Answer as answer:
            return self.refuse(answer, answer.body, answer.status)
        except tasks.Taken as taken:
            return self.refuse(taken, {"error": str(taken), "assignees": taken.assignees})
        except Hold as problem:
            return self.refuse(problem, {"error": str(problem)})
        self.respond(json.dumps(body), "application/json")
        if method == "POST" and path == "/api/shutdown":  # accepted: a refused stop answered above
            # From another thread: shutdown() waits for serve_forever, which waits for this request.
            threading.Thread(target=stop_deck, args=(self.server,), daemon=True).start()

    def refuse(self, problem, body, status=HTTPStatus.CONFLICT):
        """Answer a call that `problem` refused. A POST's 409 has its reason on its line in deck.log."""
        if self.command == "POST" and status == HTTPStatus.CONFLICT:
            with SETTINGS:
                settings = dict(self.deck_server.cfg)
            self.reason = reason_line(settings, self.path.partition("?")[0], problem)
        self.respond(json.dumps(body), "application/json", status)

    def api_post(self):
        """A POST to the API: a JSON object of at most BODY_LIMIT bytes, or no body at all."""
        def refuse(status, error):
            self.close_connection = True  # an unread body must not be taken for the next request
            return self.respond(json.dumps({"error": error}), "application/json", status)
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = -1
        if length < 0:
            return refuse(HTTPStatus.BAD_REQUEST, "Send a Content-Length")
        if length > BODY_LIMIT:
            return refuse(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, f"Send at most {BODY_LIMIT:,} bytes")
        data = self.rfile.read(length)
        if not self.api_allowed():
            return
        try:
            sent = json.loads(data) if data.strip() else {}
        except ValueError:
            sent = None
        if not isinstance(sent, dict):
            return refuse(HTTPStatus.BAD_REQUEST, "Send a JSON object")
        self.api("POST", sent)

    def event_stream(self):
        """GET /api/events: Server-Sent Events, `event: <topic>` with `data: {"rev": n}` whenever a topic
        changes (deck/events.py), and a `: ping` comment every events.PING seconds. Never takes tasks.LOCK.
        It ends when the deck stops or the client goes; at most events.MAX_STREAMS are open at once."""
        if SHUTTING.is_set():
            return self.respond(json.dumps({"error": "The deck is stopping"}), "application/json",
                                HTTPStatus.SERVICE_UNAVAILABLE)
        if not events.join():
            return self.respond(json.dumps({"error": f"At most {events.MAX_STREAMS} event streams may be open"}),
                                "application/json", HTTPStatus.TOO_MANY_REQUESTS)
        try:
            # Read before the answer starts: a change that comes while it is sent is then an event, not missed.
            seen = events.revisions()
            # respond() always sends a length; a stream has none, so it ends when the connection closes.
            self.close_connection = True
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(b": connected\n\n")
            while True:
                moved = events.wait(seen)
                if moved is None or SHUTTING.is_set():
                    break
                seen.update(moved)
                frames = "".join(f"event: {topic}\ndata: {json.dumps({'rev': rev})}\n\n" for topic, rev in sorted(moved.items()))
                self.wfile.write((frames or ": ping\n\n").encode())
        except OSError:  # the client went: a broken pipe or a reset
            pass
        finally:
            events.leave()

    def do_GET(self):
        if not self.local():
            return
        if self.path == "/api/events":
            return self.api_allowed() and self.event_stream()
        if self.path.startswith("/api/"):
            return self.api_allowed() and self.api("GET")
        if self.path.partition("?")[0] == "/":
            return self.respond("FinkyDeck API. Use the VS Code extension.\n")
        self.respond("Not found. FinkyDeck has only its API, under /api/.\n", status=HTTPStatus.NOT_FOUND)

    def do_POST(self):
        if not self.local():
            return
        if self.path.startswith("/api/"):
            return self.api_post()
        self.close_connection = True  # the body is never read
        self.respond("Not found. FinkyDeck has only its API, under /api/.\n", status=HTTPStatus.NOT_FOUND)

    def respond(self, content, mime="text/plain", status=HTTPStatus.OK):
        """Send the whole answer. A refusal with a reason, one that took SLOW seconds, or one whose client went before it
        was written leaves a line in deck.log. A client that went is no error: what the request did stands."""
        gone = ""
        try:
            self.send_answer(content.encode(), mime, status)
        except ConnectionError:
            self.close_connection = True
            gone = "; the client had gone before the answer"
        finally:
            self.log_answer(status, gone)

    def log_answer(self, status, gone):
        """The line an answer leaves once it is written, or could not be: a refusal's reason, how long a slow one took
        and that its client had gone, on one line."""
        took = time.monotonic() - self.began
        timing = f"took {took:.1f} s{gone}" if gone or took >= SLOW else ""
        if self.reason:
            said = f"{self.reason} ({timing})" if timing else self.reason
            self.log_message('"%s %s" %d %s', self.command, self.route(), status, said)
        elif timing:
            self.log_message('"%s %s" %d %s', self.command, self.route(), status, timing)

    def send_answer(self, data, mime, status):
        self.send_response(status)
        self.send_header("Content-Type", f"{mime}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def route(self):
        """The request's path as deck.log shows it: without the query, so a token sent in a query string
        (/login?key=<token>) never reaches the log. Every string of a token's shape in the path is hidden too: redact
        knows only a token this deck has let in, and a refused request may carry one it has not."""
        return redact.TOKEN_SHAPE.sub(redact.mark("deck-token"), getattr(self, "path", "").partition("?")[0])[:200]

    def log_request(self, code="-", size="-"):
        """Refusals only; log_answer writes a POST's 409 with its reason, a slow answer and one whose client had gone."""
        if str(code)[:1] not in "23" and not self.reason:
            self.log_message('"%s %s" %s %s', getattr(self, "command", "-"), self.route(), code, size)


def stop_deck(server):
    """Stop serving. Under launchd, KeepAlive would start the deck again at once, so a managed deck
    unloads its own LaunchAgent instead: launchd then stops it with SIGTERM, which ends serve_forever
    the same way. `deck install`, or Start in VS Code, loads it again."""
    if DECK["managed"]:
        if system.stop_service(LABEL):
            return
        print("The deck's LaunchAgent did not unload; stopping, and launchd may start the deck again", file=sys.stderr, flush=True)
    server.shutdown()


def write_pid():
    """deck.pid in the deck's home, so a deck that no longer answers can still be stopped by its pid."""
    path = config.HOME / "deck.pid"
    temp = path.with_name(f"deck.pid.{os.getpid()}.tmp")
    handle = system.open_no_follow(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC)
    with os.fdopen(handle, "w", encoding="utf-8") as file:
        file.write(f"{os.getpid()}\n")
    temp.replace(path)
    return path


def remove_pid(path):
    """Remove deck.pid, unless another deck has written its own there since."""
    try:
        if path.read_text(encoding="utf-8").strip() == str(os.getpid()):
            path.unlink()
    except OSError:
        pass


def serve(cfg, port=None):
    """Serve the API and run the loops until /api/shutdown or SIGTERM. What it prints meanwhile is
    redacted; when that goes to <home>/deck.log, the deck writes the file itself, 0600, and rotates it."""
    kept = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = redact.install(config.HOME)
    redact.KNOWN = SIGN_IN.known
    try:
        serving(cfg, port)
    finally:
        if isinstance(sys.stderr, redact.Log):
            sys.stderr.close()
        sys.stdout, sys.stderr = kept


def skill_problems(cfg):
    """What deck.log says at start of each skill a project names under workflows that Claude Code cannot find, and
    of a skills_path that is not a folder or a folder of skills the deck may not read: what doctor's skill checks
    fail on, without where it looked. Neither stops the start: a task meets the same problem when it starts."""
    found = []
    for name in cfg["projects"]:
        try:
            unfound = (tasks.unfound_skills(cfg, name) or ({},))[0]
        except Hold as problem:
            found.append(f"Project {name}: {problem}")
            continue
        except OSError as problem:
            found.append(tasks.unreadable(name, problem))
            continue
        found += [f"{tasks.unfound(cfg, name, kind, skill)}; `python3 -m deck doctor` names the folders it looked in"
                  for kind, skill in unfound.items()]
    return found


def serving(cfg, port):
    # Started from the Dock, VS Code may hand the deck a PATH without the folders these live in. The PATH
    # itself is not printed: it can be long, and say more about this Mac than the log needs.
    missing = [name for name in NEEDED if not shutil.which(name)]
    if missing:
        said = f"The deck runs {', '.join(NEEDED)}, and cannot find {', '.join(missing)} on its PATH. "
        if DECK["managed"]:  # a restart loads the same plist, and so the same PATH
            # A terminal's own python3 may find no deck, or read another home, so the commands name this deck's. The
            # first changes nothing: one that fails leaves the service loaded.
            deck = f"FINKYDECK_HOME={shlex.quote(str(config.HOME))} {shlex.quote(sys.executable)} -m deck"
            raise Hold(f"{said}Its LaunchAgent keeps the PATH `deck install` wrote. In a terminal where `which {missing[0]}` "
                       f"finds it, run `cd {shlex.quote(str(ROOT))}`, then `{deck} doctor`. Only once that says ok to "
                       f"`{missing[0]} on PATH`, run `{system.unload_command(LABEL)}`, then `{deck} install`.")
        raise Hold(f"{said}Start it from a terminal where `which {missing[0]}` finds it, or put that folder on the PATH "
                   "it starts with: in VS Code on macOS, with finkydeck.path.")
    for problem in skill_problems(cfg):
        print(problem, file=sys.stderr, flush=True)
    with tasks.LOCK:
        look_for_agents(cfg)  # before the first state is read
    board.configure(cfg)
    with DeckServer(("127.0.0.1", port if port is not None else cfg["port"]), Handler) as server:
        server.cfg = cfg
        # Written once the port is ours, so a second deck that fails to bind leaves the first one's alone.
        pid = write_pid()
        # Reviews and test runs a deck stopped by SIGKILL left behind would race the ones this deck starts.
        children = config.HOME / "children.json"
        ended = tools.reap(children)
        if ended:
            print(f"Ended {len(ended)} command(s) the last deck left running: pid {', '.join(map(str, ended))}", flush=True)
        with tools.CHILDREN_LOCK:
            tools.CHILDREN_FILE = children
        DECK["started"] = time.time()
        SHUTTING.clear()
        events.reopen()
        if threading.current_thread() is threading.main_thread():
            # A stop by pid (SIGTERM) ends serve_forever the way /api/shutdown does, so deck.pid goes too.
            signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
        try:
            threading.Thread(target=loop, args=(cfg,), daemon=True).start()
            threading.Thread(target=limits_loop, args=(cfg,), daemon=True).start()
            threading.Thread(target=board.board_loop, args=(cfg, SHUTTING), daemon=True).start()
            threading.Thread(target=keep.loop, args=(cfg, SHUTTING), daemon=True).start()
            threading.Thread(target=notify.loop, args=(cfg, SHUTTING, notice), daemon=True).start()
            print(f"FinkyDeck API at http://127.0.0.1:{server.server_port}/api/ - the VS Code extension signs in "
                  f"with a token it keeps in its SecretStorage; {config.HOME / tokens.FILE} holds only hashes "
                  f"({len(SIGN_IN.current())} paired)", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            events.close()  # every event stream ends, so its client turns to polling and reconnects
            # Codex reviews and test runs end with the deck rather than running on unwatched; they leave no
            # result, so the deck runs them again once it starts.
            tools.stop_children()
            for at in (SIGNIN, BOARD_SIGNIN):
                at.interrupt()
            if not CREATING.wait(CREATE_GRACE):
                print("The deck stopped before it answered every new issue; refresh the board to find them",
                      file=sys.stderr, flush=True)
            with tools.CHILDREN_LOCK:
                tools.CHILDREN_FILE = None
            children.unlink(missing_ok=True)
            remove_pid(pid)
