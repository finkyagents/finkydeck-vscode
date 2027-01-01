"""Notices outside VS Code: a small JSON body posted to one webhook address of the owner's when a task newly needs them
(web.notice), and once a day a digest of what started, is held, waits and merged.

The address may itself let its holder write to a channel, so it is a secret: it is kept in the login Keychain, never in
config.toml, a log or an answer. A body holds the task's project, number, title and state, and why it needs the owner in
the deck's own words. What a task keeps from commands and sessions, a hold's reason among it, may quote an issue, a
path or a secret, so none of it is sent.

It runs in a thread of its own and takes no lock, so that an address that hangs or refuses never holds a task. What was
announced is in <deck home>/notify.json, written before each notice goes: one that fails twice is dropped, and one is not
sent again after a restart."""
import datetime
import hashlib
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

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


def opener(*handlers):
    """What posts a notice. It takes no redirect, which could lead to an address the owner did not give."""
    return urllib.request.build_opener(github.NoRedirect(), *handlers)


def fault(error):
    """What to log of a failed call: never the error's own text, which may hold the address."""
    if isinstance(error, urllib.error.HTTPError):
        return f"HTTP {error.code}"
    reason = error.reason if isinstance(error, urllib.error.URLError) else error
    return (reason.strerror if isinstance(reason, OSError) else None) or type(reason).__name__


def post(where, body):
    """Why the webhook did not take `body`, or "" when it did."""
    request = urllib.request.Request(where, json.dumps(body).encode(),  # noqa: S310 checked: HTTPS alone
                                     {"Content-Type": "application/json", "User-Agent": "finkydeck"})
    try:
        opener().open(request, timeout=TIMEOUT).close()
    except (OSError, http.client.HTTPException, ValueError) as error:
        if isinstance(error, urllib.error.HTTPError):
            error.close()
        return fault(error)
    return ""


def deliver(body, name, stop):
    """Post `body`, and once more if that fails. With no address kept it goes nowhere."""
    try:
        where = address()
        if where is None:
            return
        failed = post(where, body)
        if failed and not stop.wait(RETRY_AFTER):
            failed = post(where, body)
    except tools.Hold as error:
        failed = str(error)
    if failed:
        print(f"{name} was not delivered: {failed}", file=sys.stderr, flush=True)


def entry(task, need):
    """A task as a notice and a digest name it."""
    return {"project": task["project"], "task": task["id"], "title": " ".join(redact.redact(task["title"]).split())[:TITLE_MOST],
            "state": task["state"], "reason": need(task)[1]}


# What was announced


def load():
    """notify.json: `told`, what each task that needs the owner was last seen to need, and `digest`, when the last digest
    went. One that is missing or cannot be read is empty: what waits then is recorded, not announced."""
    try:
        kept = json.loads((config.HOME / FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return kept if isinstance(kept, dict) else {}


def save(kept):
    config.write_private(config.HOME / FILE, json.dumps(kept, indent=1, sort_keys=True) + "\n", replace=True)


def mark(task, event):
    """What tells one need of a task from its next: a session that asks again has a new waiting_since."""
    return [event, task.get("round"), task.get("waiting_since") if event == "waiting" else None]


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
            deliver({"event": seen[0]} | entry(task, need), f"The notice for task #{number}", stop)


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
    the deck was off goes at its next start."""
    now, kept, at = time.time() if now is None else now, load(), cfg["notify"].get("digest_at")
    if not at:
        if kept.pop("digest", None) is not None:
            save(kept)
        return
    since = kept.get("digest")
    if not isinstance(since, (int, float)) or since > now:
        return save(kept | {"digest": now})
    if since >= due(at, now):
        return
    save(kept | {"digest": now})
    lists = {name: [] for name in LISTS}
    for task in tasks.load_all():
        for name in listed(task, since, now, need):
            lists[name].append(entry(task, need))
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
