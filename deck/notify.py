"""Notices outside VS Code: a small JSON body posted to one webhook address of the owner's when a task newly needs them
(web.notice), and once a day a digest of what started, is held, waits and merged.

The address may itself let its holder write to a channel, so it is a secret: it is kept in the login Keychain, never in
config.toml, a log or an answer. A body holds the task's project, number, title and state, and why it needs the owner in
the deck's own words. A title is cut where it names a path into a worktree, or left out whole when that worktree is of no
project of the deck. What a task keeps from commands and sessions, a hold's reason among it, may quote an issue, a path
or a secret, so none of it is sent.

It runs in a thread of its own and takes no lock, so that an address that hangs or refuses never holds a task. What was
announced is in <deck home>/notify.json, written before each notice goes: one that fails twice is dropped, and one is not
sent again after a restart."""
import concurrent.futures
import contextlib
import datetime
import hashlib
import http.client
import json
import re
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, cast

from . import config, events, github, redact, system, tasks, tools

KEYCHAIN = "finkydeck.notify"  # the service of its Keychain items, one for each deck home
FILE = "notify.json"
EVERY = 5  # seconds between looks at the tasks: the task loop passes at most this often (loop_seconds)
TIMEOUT = 5  # seconds the webhook has to answer
RETRY_AFTER = 2  # seconds before the one retry
TITLE_MOST = 200
LISTS = ("started", "held", "waiting", "merged")  # a digest's


# The address


def item():
    """The Keychain item, as service and account, of this deck's home."""
    return KEYCHAIN, "webhook-" + hashlib.sha256(str(config.HOME.resolve()).encode()).hexdigest()[:16]


def checked(text):
    """The address in `text`, or a Hold that does not repeat it."""
    found = text.strip()
    try:
        parts = urllib.parse.urlsplit(found)
        fit = parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc and not parts.fragment and parts.port != 0
    except ValueError:  # a port that is no number, or a host in brackets that is no address
        fit = False
    if not fit or not re.fullmatch(r"[!-~]+", found):
        raise tools.Hold("The address for notices is one https:// address, with no user name, space or # part")
    return found


def keep(text):
    """Keep the address and return its host, which is all of it the deck shows."""
    found = checked(text)
    try:
        system.keychain_write(*item(), found)
    except OSError as error:
        raise tools.Hold(str(error)) from None
    return urllib.parse.urlsplit(found).hostname


def drop():
    try:
        system.keychain_delete(*item())
    except OSError as error:
        raise tools.Hold(str(error)) from None


def address():
    """The address kept, or None. It is read for each notice, so that one just kept or dropped counts at once."""
    try:
        found = system.keychain_read(*item())
    except OSError as error:
        raise tools.Hold(str(error)) from None
    return None if found is None else checked(found)


# One notice


def dialled(dial, to, ends):
    """`dial(*to)`, or TimeoutError at `ends`. Looking a name up takes no timeout, and each address it has takes a whole
    one of its own, so the dial has a thread that is not waited for past `ends`. A connection it makes later is closed,
    with nothing sent on it. Neither is one that is here only after `ends`, and past it nothing is dialled."""
    if time.monotonic() >= ends:
        raise TimeoutError
    found = concurrent.futures.Future()

    def run():
        try:
            if time.monotonic() >= ends:  # this thread may first run only now
                raise TimeoutError
            found.set_result(dial(*to))
        except Exception as error:  # noqa: BLE001 -- raised again by found.result
            found.set_exception(error)
    threading.Thread(target=run, daemon=True).start()
    try:
        sock = found.result(max(0, ends - time.monotonic()))
    except concurrent.futures.TimeoutError:
        found.add_done_callback(lambda late: late.exception() is None and late.result().close())
        raise TimeoutError from None
    if time.monotonic() >= ends:  # the dial was done in time for the wait, and this thread was not
        sock.close()
        raise TimeoutError
    return sock


class Bounded(urllib.request.HTTPSHandler):
    """HTTPS that must be connected, through a proxy when one is set, and answered within TIMEOUT of the request's start.
    urllib's own timeout bounds each read alone, which an answer that trickles in never passes: the connection is shut
    down instead, and `late` says so, as http.client may take headers cut short for whole ones."""

    connection: Any = http.client.HTTPSConnection  # the class a connection is made from

    def __init__(self):
        super().__init__()
        self.late, self.timer = threading.Event(), cast("threading.Timer | None", None)
        self.held = cast("socket.socket | None", None)

    def https_open(self, req):
        handler, ends = self, time.monotonic() + req.timeout
        self.late.clear()

        class Connection(self.connection):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                dial = self._create_connection  # what http.client opens its socket with, before a proxy or TLS
                self._create_connection = lambda *to: handler.watch(dialled(dial, to, ends), ends)
        return self.do_open(cast("Any", Connection), req)

    def watch(self, sock, ends):
        """Have `sock` shut down at `ends`. A second handle on it is kept for that: TLS takes the socket over for one of
        its own, and its handshake must be cut off too."""
        self.held = sock.dup()
        self.timer = threading.Timer(max(0, ends - time.monotonic()), self.cut, (self.held,))
        self.timer.daemon = True
        self.timer.start()
        return sock

    def cut(self, sock):
        self.late.set()
        with contextlib.suppress(OSError):  # closed already
            sock.shutdown(socket.SHUT_RDWR)

    def done(self):
        if self.timer:
            self.timer.cancel()
        if self.held:
            self.held.close()


def fault(error):
    """What to log of a failed call: never the error's own text, which may hold the address."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return (reason.strerror if isinstance(reason, OSError) else None) or type(reason).__name__


def post(where, body):
    """Why the webhook did not take `body`, or "" when it did. A redirect is not taken: it could lead to an address the
    owner did not give."""
    request = urllib.request.Request(where, json.dumps(body).encode(),  # noqa: S310 checked: HTTPS alone
                                     {"Content-Type": "application/json", "User-Agent": "finkydeck"})
    handler, failed = Bounded(), ""
    try:
        urllib.request.build_opener(github.NoRedirect(), handler).open(request, timeout=TIMEOUT).close()
    except (OSError, http.client.HTTPException, ValueError) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        failed = fault(error)
    finally:
        handler.done()
    return "TimeoutError" if handler.late.is_set() else failed


def deliver(body, name, stop):
    """Post `body`, and once more if that fails. With no address kept it goes nowhere."""
    try:
        where = address()
        if where is None:
            return
        failed = post(where, body)
        if failed and not stop.wait(RETRY_AFTER) and address() == where:  # not one removed or replaced meanwhile
            failed = post(where, body)
    except tools.Hold as error:
        failed = str(error)
    if failed:
        print(f"{name} was not delivered: {failed}", file=sys.stderr, flush=True)


def found(title, left_out, search):
    """Where `search` finds its match in `title` with every `left_out` gone, as a place in `title` itself, or None. Each
    step takes time in proportion to the title."""
    start = search(left_out.sub("", title))
    if start is not None:
        for left in left_out.finditer(title):  # add what was left out before it
            if left.start() >= start:
                break
            start += len(left[0])
    return start


def spare(separator):
    """The doubled separators and `.` components of a path, which name nothing."""
    return re.compile(rf"(?<={separator})(?:\.?{separator})+")


def placed(title, separator, pattern):
    """Where `pattern` first starts in `title`, or None. It is searched for with what is spare left out, so that each
    spelling of a path is one."""
    def search(plain):
        match = re.search(pattern, plain, re.IGNORECASE)
        return match and match.start()
    return found(title, spare(separator), search)


def spots(title, pattern):
    """Where `pattern` first starts in `title` as it is spelled, and except on Windows also with every backslash gone: a
    POSIX shell takes a backslash before any mark for that mark alone."""
    found_at = [placed(title, r"[\\/]", pattern)]
    if not system.WINDOWS:
        found_at.append(found(title, re.compile(r"\\+"), lambda bare: placed(bare, "/", pattern)))
    return [start for start in found_at if start is not None]


def untreed(cfg, task):
    """The task's title up to where it first names a path into a worktree: the task's own, or one of a project's. The
    rest goes too, since a name with a space in it does not show where such a path ends.

    A worktree of no project the deck has takes the whole title: a name with a space in it does not show where such a
    path starts either. One with no folder before its .claude has nothing there to tell, and is cut like the others."""
    title = task["title"]
    trees = [tasks.work(task), *(Path(project["path"], *tasks.WORKTREES) for project in cfg["projects"].values())]
    if system.WINDOWS:
        separator, names = r"[\\/]", [str(tree) for tree in trees]
    else:  # the folders' names lose their backslashes as the title does
        separator, names = "/", [spare("/").sub("", str(tree).replace("\\", "")) for tree in trees]
    known = "|".join(f"{separator}+".join(map(re.escape, re.split(separator, name))) for name in names)
    if system.WINDOWS:
        start = placed(title, separator, known)
    else:
        start = found(title, re.compile(r"\\+"), lambda bare: placed(bare, separator, known))
    cut = len(title) if start is None else start
    # A separator before .claude, ahead of every known path: the worktree is of no project here.
    if any(at < cut for at in spots(title, r"[\\/]\.claude[\\/]worktrees[\\/](?=\S)")):
        return "«path»"
    cut = min([cut, *spots(title, r"(?<!\S)\S*?\.claude[\\/]worktrees[\\/](?=\S)")])
    return title[:cut] + "«path»" if cut < len(title) else title


def entry(cfg, task, need):
    """A task as a notice and a digest name it."""
    title = " ".join(redact.redact(untreed(cfg, task)).split())[:TITLE_MOST]
    return {"project": task["project"], "task": task["id"], "title": title, "state": task["state"], "reason": need(task)[1]}


# What was announced


def load():
    """notify.json: `told`, what each task that needs the owner was last seen to need; `digest`, when the last digest
    went, which the next one covers from; and `day`, the date of the time it was due at. One that is missing or cannot
    be read is empty: what waits then is recorded, not announced."""
    try:
        kept = json.loads((config.HOME / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def save(kept):
    config.write_private(config.HOME / FILE, json.dumps(kept, indent=1, sort_keys=True) + "\n", replace=True)


def mark(task, event):
    """What tells one need of a task from its next: a session that asks again has a new waiting_since, and each hold a
    new held_mark (tasks.save)."""
    return [event, task.get("round"), task.get({"waiting": "waiting_since", "held": "held_mark"}.get(event))]


def notices(cfg, stop, need):
    """Send a notice for each task that needs the owner and did not at the last look. What an event the settings leave
    out needed is recorded too, so that naming it later announces nothing old."""
    kept, waits = load(), {}
    for task in tasks.load_all():
        event = need(task)[0]
        if event:
            waits[str(task["id"])] = (task, mark(task, event))
    before = kept.get("told")
    if not isinstance(before, dict):
        return save(kept | {"told": {number: seen for number, (_, seen) in waits.items()}})
    told = {number: seen for number, (_, seen) in waits.items() if before.get(number) == seen}
    if told != before:
        save(kept | {"told": told})
    for number, (task, seen) in waits.items():
        if number in told:
            continue
        if stop.is_set():
            return
        told[number] = seen
        save(kept | {"told": told})
        if seen[0] in cfg["notify"]["events"]:
            deliver({"event": seen[0]} | entry(cfg, task, need), f"The notice for task #{number}", stop)


# The daily digest


def due(at, now):
    """When the last digest was due: the latest `at` (HH:MM, local time) that is not after `now`."""
    day = time.localtime(now)
    today, yesterday = (time.mktime((day.tm_year, day.tm_mon, day.tm_mday - back, int(at[:2]), int(at[3:]), 0, 0, 0, -1))
                        for back in (0, 1))  # mktime takes a day 0 for the last of the month before
    return today if today <= now else yesterday


def stamp(when):
    return datetime.datetime.fromtimestamp(when).astimezone().isoformat(timespec="seconds")


def started(task):
    """When a task's first session began: its first attempt, or its session for one from before attempts were kept."""
    return next((attempt.get("at") for attempt in task.get("attempts") or ()), task.get("launched")) or 0


def listed(task, since, now, need):
    """The lists of a digest from `since` to `now` a task is in: what it did then, and what it needs now."""
    event = need(task)[0]
    fits = (since < started(task) <= now, event == "held", bool(event) and event != "held", since < task.get("merged_at", 0) <= now)
    return [name for name, fit in zip(LISTS, fits, strict=True) if fit]


def digest(cfg, stop, need, now=None):
    """Send the digest that is due. The first look after a time is set starts what the first one covers; one missed while
    the deck was off goes at its next start. No second one goes for a day that had one, so a time moved later that day
    sends nothing more."""
    now, kept, at = time.time() if now is None else now, load(), cfg["notify"].get("digest_at")
    if not at:
        if kept.pop("digest", None) is not None:
            save(kept)
        return
    since = kept.get("digest")
    if not isinstance(since, (int, float)) or since > now:
        return save(kept | {"digest": now})
    last = due(at, now)
    day = time.strftime("%Y-%m-%d", time.localtime(last))
    if since >= last or kept.get("day") == day:
        return
    save(kept | {"digest": now, "day": day})
    lists = {name: [] for name in LISTS}
    for task in tasks.load_all():
        for name in listed(task, since, now, need):
            lists[name].append(entry(cfg, task, need))
    deliver({"event": "digest", "since": stamp(since), "until": stamp(now)} | lists, "The daily digest", stop)


def loop(cfg, stop, need):
    """The notices' own thread. `need(task)` is what a task needs the owner for and why, as web.notice says it. A pass that
    fails is tried again, and said once for as long as it fails the same way."""
    seen, said = None, ""
    while not stop.is_set():
        try:
            saved = events.revisions().get("tasks", 0)
            if saved != seen:
                notices(cfg, stop, need)
                seen = saved
            digest(cfg, stop, need)
            failed = ""
        except Exception as error:  # noqa: BLE001 -- keep the loop alive
            failed = f"Notices: {type(error).__name__}: {redact.redact(str(error))}"
        if failed and failed != said:
            print(failed, file=sys.stderr, flush=True)
        said = failed
        stop.wait(EVERY)
