"""Run ready and Keep going: starting an epic's ready tickets.

Run ready is one press on an epic's band (web.run_ready). Keep going is a switch on it: while it is on,
the deck's own thread does what Run ready would every EVERY seconds, from its copy of the board, so the
next tickets start soon after a merge unblocks them. It keeps at most max_parallel of the epic's tickets
queued or working at once. A task that waits for your review does not count, so the epic goes on while
the pull requests wait for you, and you still accept and merge each one. Nothing starts while the deck is
paused or stopping, and the switch and the pause are checked again just before each ticket is assigned.
Keep going never starts a ticket that already had a deck task, so one you rejected or closed stays as you
left it until you run it yourself, even once that task's record is retired (tasks.retired_issues).

The switches are kept in <deck home>/keep_going.json, by the epic's board item id."""
import json
import sys
import threading
import time

from . import board, config, events, redact, tasks, tools
from .tools import Hold

FILE = "keep_going.json"
EVERY = 30  # seconds between passes; switching an epic on wakes the loop at once
RETRY_AFTER = 600  # a ticket that did not start is tried again after this long
LOG_MOST = 5  # the last lines kept per epic, for its band
STARTED_MOST = 500  # the tickets an epic remembers starting, so it never starts one twice
# A task in one of these holds the epic's room: it is queued, working, being checked, or needs you before
# it can go on. One that is ready for your review, or has a pull request open, does not.
BUSY = ("queued", "working", "linting", "testing", "reviewing", "held", "answered")

LOCK = threading.Lock()  # around reading and writing the file
WAKE = threading.Event()
FAILED = {}  # board item id -> when a ticket last failed to start; only the keep loop reads and writes it


class Stopped(Hold):
    """Keep going was switched off, or the deck paused or began stopping, before a ticket was assigned."""


def path():
    return config.HOME / FILE


def load():
    """The epics switched on: {epic item id: {board, epic, since, log, started}}. A file that cannot be
    read is an empty one: nothing starts by itself unless the file says so."""
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    epics = data.get("epics") if isinstance(data, dict) else None
    return {item: entry for item, entry in (epics if isinstance(epics, dict) else {}).items()
            if isinstance(item, str) and board.ITEM.fullmatch(item) and isinstance(entry, dict)
            and isinstance(entry.get("board"), str) and isinstance(entry.get("epic"), str)}


def save(epics):
    """Written as the board's own copy is: 0600, never through a link, replaced in one step."""
    config.make_home()
    config.write_private(path(), json.dumps({"epics": epics}, indent=1, sort_keys=True), replace=True)


def on_board(key):
    """The epics of board `key` switched on, as GET /api/board shows them: {epic item id: {since, log}}."""
    return {item: {"since": entry.get("since"), "log": entry.get("log") or []}
            for item, entry in load().items() if entry["board"] == key}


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


def note(item, text, started=None):
    """A line on the epic's band: what Keep going last did there. The same line twice in a row is kept
    once. `started`: the item of a ticket it just started, remembered so it never starts it again."""
    with LOCK:
        epics = load()
        if item not in epics:
            return
        entry = epics[item]
        log = entry.get("log") or []
        if not log or log[-1].get("text") != text:
            entry["log"] = [*log, {"at": time.time(), "text": text}][-LOG_MOST:]
        if started:
            entry["started"] = [*(entry.get("started") or []), started][-STARTED_MOST:]
        save(epics)
    events.bump(f"board:{entry['board']}")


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
    and so is each blocker its Blocked by line names that is on this board (1 point each), so a blocker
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


def still_on(item, stopping):
    """Raise Stopped unless Keep going may still start a ticket of this epic now."""
    if stopping.is_set():
        raise Stopped("The deck is stopping")
    if (config.HOME / "paused").exists():
        raise Stopped("The deck is paused")
    if item not in load():
        raise Stopped("Keep going was switched off")


def tick(cfg, stopping):
    """One pass over the epics switched on: in each, start the tickets Run ready would, lowest number
    first, while fewer than max_parallel of its tickets are BUSY. A ticket that already had a deck task,
    or that this epic started before, is never started again. A ticket that does not start waits
    RETRY_AFTER before another try, and the reason goes on the band. One epic's trouble is noted on its
    band and never stops the others."""
    if (config.HOME / "paused").exists():
        return
    epics = load()
    if not epics:
        return
    login = viewer()  # first: a ticket assigned to you counts as yours only once your login is known
    for item, wanted in epics.items():
        if stopping.is_set():
            return
        try:
            epic(cfg, item, wanted, login, stopping)
        except tools.Stopping:
            raise
        except Stopped:
            continue
        except Exception as error:  # noqa: BLE001 -- reported, and the loop goes on
            note(item, f"Keep going could not read this epic: {redact.redact(str(error) or type(error).__name__)}")


def epic(cfg, item, wanted, login, stopping):
    """One epic's part of a pass."""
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
    room = cfg["max_parallel"] - busy
    had = had_task(cfg, all_tasks)
    started = set(wanted.get("started") or ())
    ready = sorted((row for row in rows
                    if ((row.get("repo") or "").lower(), row.get("number")) not in had and row["item"] not in started
                    and (board.decorate(cfg, row, entry, found)["flow"] or {}).get("batch")),
                   key=lambda row: row.get("number") or 0)
    for row in ready:
        if room <= 0:
            return
        if time.time() - FAILED.get(row["item"], 0) < RETRY_AFTER:
            continue
        still_on(item, stopping)  # before any GitHub call for this ticket
        try:
            task = start(cfg, key, head, row["item"], login, lambda: still_on(item, stopping))
        except Stopped:
            raise  # switched off, paused or stopping meanwhile: this epic's pass ends here
        except (Hold, OSError, ValueError, KeyError, TypeError, AttributeError) as problem:
            FAILED[row["item"]] = time.time()
            note(item, f"#{row.get('number')} did not start: {redact.redact(str(problem) or type(problem).__name__)}")
            continue
        FAILED.pop(row["item"], None)
        room -= 1
        with tasks.LOCK:
            fresh = tasks.get(task["id"])
            fresh.setdefault("history", []).append({"at": time.time(), "text": f"Started by Keep going on #{head['number']}"})
            tasks.save(fresh)
        note(item, f"Started #{row.get('number')} as task #{task['id']}", started=row["item"])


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
