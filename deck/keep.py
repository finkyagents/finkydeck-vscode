"""Run ready and Keep going: starting the ready tickets of an epic, or of every epic of a project.

Run ready is one press on an epic's band (web.run_ready). Keep going is a switch on it: while it is on,
the deck's own thread does what Run ready would every EVERY seconds, from its copy of the board, so the
next tickets start soon after a merge unblocks them. It keeps at most max_parallel of the epic's tickets
queued or working at once. A task that waits for your review does not count, so the epic goes on while
the pull requests wait for you, and you still accept and merge each one. Nothing starts while the deck is
paused or stopping, and the switch and the pause are checked again just before each ticket is assigned.
Keep going never starts a ticket that already had a deck task, so one you rejected or closed stays as you
left it until you run it yourself, even once that task's record is retired (tasks.retired_issues).

Keep going has a second kind of switch, of a whole project: it covers every open epic of the project on the
boards the deck has read, and starts their tickets by the board's Priority, then by issue number, while fewer
than max_parallel of the project's tasks, whoever started them, are BUSY. What makes a ticket eligible is the
same for both. A project's own max_parallel bounds both kinds of switch. A task, a rejection or new settings
can arrive while GitHub is asked about a ticket, so the caps, the task history and the switch's repository are
checked again under the task lock, just before the ticket is reserved (still_free). The switch itself is read last,
under LOCK, which is held until the ticket is reserved: once a switch-off returns, no more of its tickets are. A
switch-off takes LOCK only, never the task lock, which the task loop holds while it asks GitHub about pull requests.

The switches are kept in <deck home>/keep_going.json, an epic's by its board item id and a project's by its name."""
import contextlib
import functools
import json
import math
import sys
import threading
import time

from . import board, config, events, redact, tasks, tools
from .tools import Hold

FILE = "keep_going.json"
EVERY = 30  # seconds between passes; switching an epic on wakes the loop at once
RETRY_AFTER = 600  # a ticket that did not start is tried again after this long
LOG_MOST = 5  # the last lines kept per switch, for an epic's band
STARTED_MOST = 500  # the tickets a switch remembers starting, so that no switch starts one twice
# A task in one of these holds the room of its epic and project: it is queued, working, being checked, or needs you before
# it can go on. One that is ready for your review, or has a pull request open, does not.
BUSY = ("queued", "working", "linting", "testing", "reviewing", "held", "answered")

KINDS = {"epics": "epic", "projects": "project"}  # the tables of FILE, and what a switch in each is of

LOCK = threading.Lock()  # around reading and writing the file
WAKE = threading.Event()
FAILED = {}  # board item id -> when a ticket last failed to start; only the keep loop reads and writes it


class Stopped(Hold):
    """Keep going was switched off, the deck paused or began stopping, or what the pass chose from changed, before a
    ticket was assigned. The switch's pass ends there, and the next one chooses again."""


def path():
    return config.HOME / FILE


def load(kind="epics"):
    """The switches that are on: {epic item id: {board, epic, since, log, started}} or, for `kind` "projects",
    {project name: {repo, boards, notice, since, log, started}}. A file that cannot be read is an empty one:
    nothing starts by itself unless the file says so."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    found = data.get(kind) if isinstance(data, dict) else None
    good = good_epic if kind == "epics" else good_project
    return {name: entry for name, entry in (found if isinstance(found, dict) else {}).items()
            if isinstance(entry, dict) and good(name, entry)}


def good_epic(item, entry):
    return board.ITEM.fullmatch(item) and isinstance(entry.get("board"), str) and isinstance(entry.get("epic"), str)


def good_project(name, entry):
    boards = entry.get("boards")
    return (config.NAME.fullmatch(name) and isinstance(entry.get("repo"), str) and isinstance(boards, list)
            and all(isinstance(key, str) and config.BOARD.fullmatch(key) for key in boards))


def save(found, kind="epics"):
    """Write the switches of one kind beside those of the other, under LOCK. Written as the board's own copy is:
    0600, never through a link, replaced in one step."""
    tables = {other: found if other == kind else load(other) for other in KINDS}
    config.make_home()
    config.write_private(path(), json.dumps(tables, indent=1, sort_keys=True), replace=True)


def on_board(key):
    """The epics of board `key` switched on, as GET /api/board shows them: {epic item id: {since, log}}."""
    return {item: {"since": entry.get("since"), "log": entry.get("log") or []}
            for item, entry in load().items() if entry["board"] == key}


def projects_on(key=None):
    """The projects switched on that start tickets from board `key`, or all of them: {name: {since, log, boards, notice}}.
    `notice` names the boards that give no Priority to start by; empty when all do."""
    return {name: {"since": entry.get("since"), "log": entry.get("log") or [], "boards": entry["boards"], "notice": entry.get("notice") or ""}
            for name, entry in load("projects").items() if key is None or key in entry["boards"]}


def epic_of(item):
    """The board, cached board and card of an epic: (key, entry, row). Anything else is a Hold."""
    key, entry, head = board.locate(item)
    if head.get("type") != "ISSUE" or not (head.get("sub") or {}).get("total"):
        raise Hold("Run ready and Keep going start the tickets of an epic; that card has no sub-issues")
    return key, entry, head


def under(head):
    """Whether a row is a sub-issue of the epic card `head`."""
    want = ((head.get("repo") or "").lower(), head["number"])
    return lambda row: ((((row.get("parent") or {}).get("repo") or row.get("repo") or "").lower(),
                         (row.get("parent") or {}).get("number")) == want)


def switch(cfg, item, on):
    """POST /api/board/keep-going: switch an epic on or off. Switching it on wakes the loop at once.
    Switching off needs only the switch: it works for an epic gone from the board or with no sub-issues
    left, so a switch never stays on unseen."""
    if not isinstance(on, bool):
        raise Hold("on is true or false")
    if on:
        key, _, head = epic_of(item)
        board.allowed_key(cfg, key)
    with LOCK:
        epics = load()
        if on:
            epics[item] = epics.get(item) or {"board": key, "epic": f"{head.get('repo')}#{head['number']}",
                                               "since": time.time(), "log": [], "started": []}
        else:
            if item not in epics:
                raise Hold("Keep going is not on for that epic")
            key = epics[item]["board"]
            board.allowed_key(cfg, key)
            epics.pop(item)
        save(epics)
    events.bump(f"board:{key}")
    if on:
        WAKE.set()
    return on_board(key)


def switch_project(cfg, name, on):
    """POST /api/keep: switch a project on or off. On needs an open epic of the project on a board the
    deck has read; once more while it is on, it takes up the repository and boards the project has now. Off needs only
    the switch, as for an epic."""
    if not isinstance(on, bool):
        raise Hold("on is true or false")
    fresh = covered(cfg, name) if on else {}
    with LOCK:
        found = load("projects")
        if on:
            found[name] = {"since": time.time(), "log": [], "started": []} | found.get(name, {}) | fresh
        elif name not in found:
            raise Hold("Keep going is not on for that project")
        boards = found[name]["boards"]
        if not on:
            found.pop(name)
        save(found, "projects")
    for key in boards:
        events.bump(f"board:{key}")
    if on:
        WAKE.set()
    return projects_on()


def covered(cfg, name):
    """What a project's switch covers, kept on it: its issues' repository, its boards and what they say of Priority."""
    if name not in cfg["projects"]:
        raise Hold(f"There is no project named {name}")
    boards, _ = boards_with(cfg, name, [kept["key"] for kept in config.cached_boards()])
    if not boards:
        raise Hold(f"No board the deck has read has an open epic of the project {name}; open its board first")
    return {"repo": config.issues_of(cfg["projects"][name]), "boards": list(boards), "notice": unranked(boards)}


def boards_with(cfg, name, known):
    """The boards that show an open epic of a project, among those in memory and the `known` keys:
    ({key: (entry, {(repository, number): the epic's row})}, why each of the others could not be read). An epic is the
    project's when a development task on an issue of its repository runs there."""
    with board.BOARD_LOCK:
        keys = {*board.CACHE, *known}
    repos = {repo for repo in board.repos(cfg) if tasks.runs_in(cfg, repo, "dev") == name}
    found, unread = {}, []
    for key in sorted(key for key in keys if board.may_read(cfg, key)):
        try:
            entry = board.entry_for(key)
        except Hold as problem:
            unread.append(f"Board {key} could not be read: {redact.redact(str(problem))}")
            continue
        heads = {((row.get("repo") or "").lower(), row["number"]): row for row in entry["items"].values()
                 if row.get("type") == "ISSUE" and (row.get("sub") or {}).get("total") and row.get("state") == "OPEN"
                 and (row.get("repo") or "").lower() in repos}
        if heads:
            found[key] = entry, heads
    return found, unread


def priorities(entry):
    """A board's Priority options as {name: place}, in the board's order; {} for a board read without its Priority."""
    options = ((entry["fields"] or {}).get("priority") or {}).get("options") or []
    return {option["name"]: place for place, option in enumerate(options)}


def unranked(boards):
    """What a project's switch says of its boards that the deck reads no Priority on, or ""."""
    without = [key for key, (entry, _) in boards.items() if not priorities(entry)]
    return f"The deck reads no Priority on {', '.join(without)}, so tickets there start by issue number" if without else ""


def note(item, text, started=None, kind="epics"):
    """A line on the switch `item`: what Keep going last did there, shown on an epic's band. The same line twice in a
    row is kept once. `started`: the item of a ticket it just started, remembered so that it is never started again."""
    with LOCK:
        found = load(kind)
        if item not in found:
            return
        entry = found[item]
        log = entry.get("log") or []
        if not log or log[-1].get("text") != text:
            entry["log"] = [*log, {"at": time.time(), "text": text}][-LOG_MOST:]
        if started:
            entry["started"] = [*(entry.get("started") or []), started][-STARTED_MOST:]
        save(found, kind)
    for key in entry["boards"] if kind == "projects" else [entry["board"]]:
        events.bump(f"board:{key}")


def update(name, wanted, boards):
    """Keep on a project's switch the boards this pass read its epics from, and what they say of Priority. A board it
    had stays on it, so that one that could not be read is tried again."""
    fresh = {"boards": sorted({*wanted["boards"], *boards}), "notice": unranked(boards)}
    if all(wanted.get(key) == value for key, value in fresh.items()):
        return
    with LOCK:
        found = load("projects")
        if name not in found:
            return
        found[name] |= fresh
        save(found, "projects")
    for key in fresh["boards"]:
        events.bump(f"board:{key}")


def had_task(cfg, all_tasks):
    """{(repository lower-cased, number)}: every issue that has or had a deck task, in whichever project
    it ran, matched by the issue's repository. Keep going starts none of them. Load `all_tasks` before
    this: retire writes down the issues of the records it removes before it removes any."""
    had = {(tasks.issue_repo(cfg, task), task.get("issue")) for task in all_tasks if task.get("issue")}
    return had | tasks.retired_issues()


def skipped(cfg, rows):
    """The items of the board rows Keep going never starts, for the question before it is switched on.
    None while the task history cannot be read: Keep going starts nothing then, and which rows had a task
    is not known."""
    try:
        had = had_task(cfg, tasks.load_all())
    except (OSError, ValueError):
        return None
    return [row["item"] for row in rows if ((row.get("repo") or "").lower(), row.get("number")) in had]


def start(cfg, key, head, item, login, guard):
    """Start one ticket of the epic `head` as development, as Run ready does. The ticket is read again,
    and so is each of its blockers that is on this board (1 point each), so a blocker
    reopened since the board was last read keeps it waiting; then it is checked as Run ready checks it
    and queued, with no takeover. `guard` runs just before the issue is reserved. Returns the task;
    anything that stops it is a Hold (or the error that did)."""
    found, _, row = board.locate(item)
    if found != key:
        raise Hold("That item is on another board")
    row = board.refresh(key, item)
    number = row.get("number")
    if not under(head)(row):
        raise Hold(f"Issue #{number} is not a sub-issue of #{head['number']} any more")
    _, entry, _ = board.locate(item)
    on_board = {((other.get("repo") or "").lower(), other.get("number")): other["item"] for other in entry["items"].values()}
    own = (row.get("repo") or "").lower()
    for blocker in (board.flow(cfg, row, None, {}) or {}).get("blockers") or ():
        blocker_item = on_board.get((blocker["repo"] or own, blocker["number"]))
        if blocker_item:
            board.refresh(key, blocker_item)  # dropped from the cache if it left the board: then it waits
    _, entry, _ = board.locate(item)
    row = board.decorate(cfg, row, entry)
    refused = board.refusal(cfg, row, tasks.holding_row(cfg, row), row["flow"])
    if refused:
        raise Hold(refused)
    return tasks.run_issue(cfg, row, "dev", (), login, {"key": key, "project_id": entry["project"]["id"], "item_id": item},
                           guard=guard)


def viewer():
    try:
        return board.viewer()
    except Hold:
        return None  # every assignee then counts as someone else, and that ticket is left alone


def still_on(item, stopping, kind="epics"):
    """Raise Stopped unless Keep going may still start a ticket for this switch now."""
    if stopping.is_set():
        raise Stopped("The deck is stopping")
    if (config.HOME / "paused").exists():
        raise Stopped("The deck is paused")
    if item not in load(kind):
        raise Stopped("Keep going was switched off")


def tick(cfg, stopping):
    """One pass over the switches that are on, the epics' first: for each, start the tickets Run ready would, while
    there is room (epic, project). A ticket that already had a deck task, or that a switch started before, is
    never started again. A ticket that does not start waits RETRY_AFTER before another try, and the reason goes
    on the switch. One switch's trouble is noted on it and never stops the others."""
    if (config.HOME / "paused").exists():
        return
    found = {kind: load(kind) for kind in KINDS}
    if not any(found.values()):
        return
    login = viewer()  # first: a ticket assigned to you counts as yours only once your login is known
    for kind, one_pass in (("epics", epic), ("projects", project)):
        for item, wanted in found[kind].items():
            if stopping.is_set():
                return
            try:
                one_pass(cfg, item, wanted, login, stopping)
            except tools.Stopping:
                raise
            except Stopped:
                continue
            except Exception as error:  # noqa: BLE001 -- reported, and the loop goes on
                said = redact.redact(str(error) or type(error).__name__)
                note(item, f"Keep going could not read this {KINDS[kind]}: {said}", kind=kind)


def epic(cfg, item, wanted, login, stopping):
    """One epic's part of a pass: its tickets, lowest number first, while fewer than max_parallel of them are BUSY."""
    key = wanted["board"]
    try:
        board.allowed_key(cfg, key)
    except Hold:
        return  # its board left the configured repositories; the switch waits until it is back
    board.watch(key)  # the board loop keeps this board in sync while the switch is on
    board.entry_for(key)
    try:
        key, entry, head = epic_of(item)
    except Hold:
        return  # gone from the board, or no longer an epic: nothing to start
    if head.get("state") != "OPEN":
        return
    rows = [row for row in entry["items"].values() if under(head)(row)]
    all_tasks = tasks.load_all()
    found = board.lookups(cfg, entry, all_tasks)
    busy = sum(1 for row in rows if (found.working.get(((row.get("repo") or "").lower(), row.get("number"))) or {}).get("state") in BUSY)
    ready = sorted(eligible(cfg, rows, entry, found, all_tasks), key=lambda row: row.get("number") or 0)
    start_ready(cfg, ("epics", item), [(key, head, row) for row in ready], cfg["max_parallel"] - busy, all_tasks, login, stopping)


def project(cfg, name, wanted, login, stopping):
    """One project's part of a pass: the tickets under its open epics, by Priority and then number, while fewer than
    max_parallel of the project's tasks are BUSY. A ticket with no Priority, or on a board read without it, comes
    after those with one. One that is on two boards counts once, where it ranks higher."""
    if name not in cfg["projects"]:
        return  # the switch waits until the project is back
    repo = config.issues_of(cfg["projects"][name])
    if repo.lower() != wanted["repo"].lower():
        note(name, f"Nothing starts: Keep going was switched on for {wanted['repo']}, and the project's issues are now in "
                   f"{repo or 'no GitHub repository'}; switch it on again", kind="projects")
        return
    boards, unread = boards_with(cfg, name, wanted["boards"])
    if unread:
        note(name, "; ".join(unread), kind="projects")
    update(name, wanted, boards)
    # Also a board with no open epic just now: unwatched, its copy would never show the next one.
    for key in {*wanted["boards"], *boards}:
        if board.may_read(cfg, key):
            board.watch(key)
    all_tasks, ready, once = tasks.load_all(), [], {}
    for key, (entry, heads) in boards.items():
        places = priorities(entry)
        rows = [row for row in entry["items"].values() if epic_key(row) in heads and in_project(cfg, row) == name]
        ready += [(places.get(row.get("priority"), math.inf), row["number"], key, heads[epic_key(row)], row)
                  for row in eligible(cfg, rows, entry, board.lookups(cfg, entry, all_tasks), all_tasks)]
    for _, number, key, head, row in sorted(ready, key=lambda found: found[:3]):
        once.setdefault(number, (key, head, row))  # a project has one issues repository, so the number names the ticket
    start_ready(cfg, ("projects", name), list(once.values()), cfg["max_parallel"] - busy_in(all_tasks, name), all_tasks, login, stopping)


def epic_key(row):
    """The (repository, number) of the issue a row is a sub-issue of; the number is None when it has no parent."""
    parent = row.get("parent") or {}
    return (parent.get("repo") or row.get("repo") or "").lower(), parent.get("number")


def in_project(cfg, row):
    """The project in which Keep going starts a ticket."""
    return tasks.runs_in(cfg, row.get("repo"), "dev")


def busy_in(all_tasks, name):
    return sum(1 for task in all_tasks if task["project"] == name and task["state"] in BUSY)


def eligible(cfg, rows, entry, found, all_tasks):
    """The rows of one board that Run ready starts, less those Keep going never does: one that had a deck task, and one
    that a switch of either kind started. `found` is the board's lookups."""
    had = had_task(cfg, all_tasks)
    started = {item for kind in KINDS for kept in load(kind).values() for item in kept.get("started") or ()}
    return [row for row in rows if ((row.get("repo") or "").lower(), row.get("number")) not in had and row["item"] not in started
            and (board.decorate(cfg, row, entry, found)["flow"] or {}).get("batch")]


@contextlib.contextmanager
def still_free(cfg, switch, row, stopping):
    """still_on, and that what the pass chose the ticket `row` from still holds: it has had no task, its project is under
    its cap, and for a project's switch the ticket still runs in that project, from the repository the switch was
    switched on for. Entered under tasks.LOCK, just before the ticket is reserved; it holds LOCK until it is, so the
    switch cannot go off in between."""
    kind, item = switch
    all_tasks = tasks.load_all()
    if ((row.get("repo") or "").lower(), row.get("number")) in had_task(cfg, all_tasks):
        raise Stopped("The ticket has had a task meanwhile")
    name = in_project(cfg, row)
    cap = cfg["projects"].get(name, {}).get("max_parallel") or math.inf
    with LOCK:  # the scans above stay outside it, so a switch-off never waits for them
        still_on(item, stopping, kind)
        if kind == "projects":
            if name != item or config.issues_of(cfg["projects"][name]).lower() != load(kind)[item]["repo"].lower():
                raise Stopped("The project's issues repository changed")
            cap = min(cap, cfg["max_parallel"])
        if busy_in(all_tasks, name) >= cap:
            raise Stopped("The project's tasks fill its room")
        yield


def start_ready(cfg, switch, ready, room, all_tasks, login, stopping):
    """Start the tickets `ready`, each (board key, its epic's row, its own row), in their order: at most `room` of them, and
    none in a project whose own max_parallel its BUSY tasks fill. `switch` is the kind and the name of the switch."""
    kind, item = switch
    left = {name: own["max_parallel"] - busy_in(all_tasks, name) for name, own in cfg["projects"].items() if own["max_parallel"]}
    for key, head, row in ready:
        if room <= 0:
            return
        name = in_project(cfg, row)
        if left.get(name, 1) <= 0 or time.time() - FAILED.get(row["item"], 0) < RETRY_AFTER:
            continue
        still_on(item, stopping, kind)  # before any GitHub call for this ticket
        try:
            task = start(cfg, key, head, row["item"], login, functools.partial(still_free, cfg, switch, row, stopping))
        except Stopped:
            raise  # this switch's pass ends here
        except (Hold, OSError, ValueError, KeyError, TypeError, AttributeError) as problem:
            FAILED[row["item"]] = time.time()
            note(item, f"#{row.get('number')} did not start: {redact.redact(str(problem) or type(problem).__name__)}", kind=kind)
            continue
        FAILED.pop(row["item"], None)
        room -= 1
        left[name] = left.get(name, math.inf) - 1
        with tasks.LOCK:
            fresh = tasks.get(task["id"])
            where = f"#{head['number']}" if kind == "epics" else f"the project {item}"
            fresh.setdefault("history", []).append({"at": time.time(), "text": f"Started by Keep going on {where}"})
            tasks.save(fresh)
        note(item, f"Started #{row.get('number')} as task #{task['id']}", started=row["item"], kind=kind)


def loop(cfg, stop):
    """Keep going's own thread, beside the task loop and the board loop."""
    while not stop.is_set():
        try:
            tick(cfg, stop)
        except tools.Stopping:
            return
        except Exception as error:  # noqa: BLE001 -- keep the loop alive
            print(f"Keep going: {type(error).__name__}: {redact.redact(str(error))}", file=sys.stderr, flush=True)
        WAKE.wait(EVERY)
        WAKE.clear()
