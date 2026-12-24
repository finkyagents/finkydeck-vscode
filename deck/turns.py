"""The base of agents that run one turn at a time as a command the deck starts, where Claude Code runs
sessions of its own that the deck lists. A subclass names the agent's command line and reads its events;
everything else is here.

A turn runs detached from the deck, in a session of its own, so a deck that stops or restarts leaves it
running. Its standard output, one JSON event per line, goes to a file in the task's folder, beside the pid
it runs as, when it began, and, once it ends, its exit status. The deck reads a turn from those files alone,
so after a restart it follows a turn begun before it the same way. N.json is in place, whole and locked,
before the turn starts, so no turn runs that a restarted deck cannot find. The turn runs while its waiter or
the agent holds the lock on N.json, and the waiter writes N.exit as the agent ends: a lock is released
however its holders end. On Windows, where neither can hold the deck's lock, they run in a job named after
N.json, which system.lock_held reads as the lock.

A turn that ended reads done, waiting (it ended on a question for the owner), limited (it stopped at a usage
limit) or failed, as the subclass reads its exit status and events, or stopped, when the deck ended it. The
next turn, the owner's answer or a word to go on, resumes the agent's own session, the one its events name,
the way the first turn ran. Attach opens that session for the owner, with the agent's own command, once no
turn runs.

A session's turns are in <task folder>/turns/<session id>/, numbered from 1; the last is the one followed:
  N.json   when the turn began, the agent's name, how the first turn ran, and the owner's words a later turn
           took; locked while the turn runs
  N.pid    the pid of the waiter system.start_detached runs the agent under, which leads its process group
  N.jsonl  the agent's standard output
  N.log    its standard error
  N.exit   its exit status, written by that waiter
  N.stopped  there when the deck stopped the turn
"""
import contextlib
import json
import os
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

from . import config, system, tools
from .workers import Capabilities, State, Worker

NAME = re.compile(r"deck-(\d+)-\d+")  # the session names tasks.launch gives, which name the task
# An agent's own session id, as attach puts it in a command line the owner's shell reads: never a flag.
OWN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,63}")
STOP_SECONDS = 5  # how long a stopped turn is given to end when asked, then again once it is made to


class Turns(Worker):
    """A worker whose agent runs a turn per command. Subclasses give `name`, `command`, `resume`, `reopen`, and
    what the events say in `own_session`, `ended`, `said`, `shown` and `used`."""

    capabilities = Capabilities(detached=True, live_questions=False, quota=False)
    # Whether `used` reads the agent's running total for its own session, which each later turn carries on
    # from the one before, rather than what that turn alone used.
    totals = False

    def command(self, prompt, mode, model, effort, add_dirs, settings, budget=None):
        """The command line that runs a first turn on `prompt`; `budget` is what the session may use, in the
        agent's own unit, for an agent that keeps to it itself, None for no limit."""
        raise NotImplementedError

    def resume(self, own, prompt, mode, model, effort, add_dirs, settings, budget=None):
        """The command line that runs a next turn on `prompt` in the agent's own session `own`."""
        raise NotImplementedError

    def reopen(self, own):
        """The command line that opens the agent's own session `own` in a terminal, for the owner to talk to."""
        raise NotImplementedError

    def own_session(self, events):
        """The id the agent gave its own session in a turn's events; empty when they name none."""
        return ""

    def ended(self, events, code):
        """How a turn that exited with `code` ended, from its events: ("done", ""), ("waiting", what it waits
        for, in a few words), ("limited", the limit's message) or ("failed", why)."""
        return ("failed", f"The turn ended with exit status {code}") if code else ("done", "")

    def said(self, events):
        """The agent's last words to the owner in a turn's events."""
        return ""

    def shown(self, events):
        """What the agent said and did in a turn's events, in order, as the entries of the session's log."""
        return []

    def used(self, events):
        """What a turn's events say it used, in the agent's own unit; 0 when they say nothing."""
        return 0

    def question(self, session_id, previews=True):
        """None: a question for the owner ends the turn, as its last words (`said`)."""
        return None

    def usage(self, session_uuid):
        """None: what a turn used is read in the agent's own unit (`used`), not in tokens per model."""
        return None

    def start(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=(), budget=None,
              skills=()):
        args = self.command(prompt, mode, model, effort, add_dirs, settings, budget)
        how = {"mode": mode, "model": model, "effort": effort, "add_dirs": [str(path) for path in add_dirs], "settings": settings,
               "budget": budget, "skills": [str(path) for path in skills]}
        env = self.environment(pass_env, skills)
        start_turn(session_folder(name), args, cwd, env, self.name, how=how, **self.noted(env, cwd))
        return name

    def environment(self, pass_env, skills):
        """The environment a turn starts with: agent_env's, and what gives the agent the stage's skill the deck
        delivered in `skills`, which the base gives none of."""
        return tools.agent_env(self.name, pass_env)

    def noted(self, env, cwd):
        """What else a turn's record keeps of how it ran with `env` in `cwd`, beyond what every turn's keeps."""
        return {}

    def sessions(self, pass_env=()):
        """The sessions this agent's turns run in, each a folder of turns. One whose last turn has not noted its
        start yet is left for the next listing."""
        found = []
        for path in sorted(config.HOME.glob("tasks/*/turns/deck-*")):
            record = read_record(path, last(path)) if NAME.fullmatch(path.name) else {}
            if record.get("agent") == self.name:
                found.append({"id": path.name, "sessionId": path.name, "startedAt": record.get("began", 0) * 1000})
        return found

    def state(self, session):
        word, detail = self.reading(session["id"])
        return State(word, detail if word in ("waiting", "limited") else "", busy=word == "running",
                     ended=word in ("failed", "stopped"))

    def reading(self, session_id):
        """What the session's last turn is doing, running or how it ended, and the detail `ended` gave."""
        path = session_folder(session_id)
        number = last(path)
        return self.turn_reading(path, number) if number else ("failed", "The session has no turn")

    def turn_reading(self, path, number):
        """What the turn `number` of the session in `path` is doing, as `reading` says it."""
        if exit_status(path, number) is None and system.lock_held(path / f"{number}.json", system.open_to_move):
            return "running", ""
        if (path / f"{number}.stopped").exists():
            return "stopped", ""
        code = exit_status(path, number)  # read again: it may have ended between the two reads
        if code is None:
            return "failed", "The turn ended without an exit status"
        return self.ended(events(path / f"{number}.jsonl", True), code)

    def conversation(self, session_uuid):
        path = session_folder(session_uuid)
        number = last(path)
        return self.said(events(path / f"{number}.jsonl", exit_status(path, number) is not None)), {}

    def heard(self, session_uuid):
        """The owner's words each later turn took, and when the last turn ended (0.0 while it runs); unread for
        a session that is no task's turns, such as an earlier round's under another agent."""
        if not NAME.fullmatch(session_uuid):
            return None, 0.0
        path = session_folder(session_uuid)
        number = last(path)
        records = [read_record(path, turn) for turn in range(1, number + 1)]
        words = [{"at": record["began"], "text": record["told"]} for record in records
                 if isinstance(record.get("told"), str) and isinstance(record.get("began"), (int, float))]
        with contextlib.suppress(OSError):
            if exit_status(path, number) is not None:
                return words, (path / f"{number}.exit").stat().st_mtime
        return words, 0.0

    def logs(self, session_id, pass_env=()):
        path = session_folder(session_id)
        numbers = [number for number in range(1, last(path) + 1) if (path / f"{number}.json").exists()]
        if not numbers:
            return self.reading(session_id)[1]
        return "\n\n".join(self.turn_log(path, number, place) for place, number in enumerate(numbers, 1))

    def turn_log(self, path, number, place):
        """One turn of the session's log, its `place`th: when it began and how it ended, the owner's words it took,
        what the agent said and did, its standard error, and why it failed."""
        word, reason = self.turn_reading(path, number)  # before the events, so one that still ran has a last line left out
        record, running = read_record(path, number), word == "running"
        wrote = [*self.shown(events(path / f"{number}.jsonl", not running)), read_text(path / f"{number}.log").rstrip("\n"),
                 reason if word == "failed" else ""]  # what a waiting or limited turn says is not a log line
        nothing = "This turn has written no output yet" if running else "This turn wrote no output"
        told = f"You: {record['told']}" if isinstance(record.get("told"), str) else ""
        return "\n".join(filter(None, (f"── Turn {place}, began {clock(record.get('began'))}, {word} ──", told,
                                       *(wrote if any(wrote) else [nothing]))))

    def refused(self, session_id):
        # An agent reads its options before it says its first event, so a turn with an event was refused none.
        said = last_turn(session_id, ".jsonl")
        found = None if events(said, True) else tools.unknown_option(self.name, f"{read_text(last_turn(session_id, '.log'))}\n{read_text(said)}")
        return found[1] if found else ""

    def answer(self, cwd, session_uuid, session_id, words=None, pass_env=()):
        """Start the session's next turn on `words`, or on "continue" with none, in the agent's own session,
        run as its first turn was. Refused while a turn runs: two turns never work in one worktree at once."""
        path = session_folder(session_id)
        args = self.resume(self.own(session_id, "resume"), "continue" if words is None else words, *first_run(path))
        told = {} if words is None else {"told": words}
        env = self.environment(pass_env, delivered(path))
        start_turn(path, args, cwd, env, self.name, **told, **self.noted(env, cwd))

    def own(self, session_id, purpose):
        """The agent's own session that the session's turns ran in, the last one its events name, to `purpose`
        it in once no turn runs: two turns, or a turn and the owner, never work in one worktree at once."""
        path = session_folder(session_id)
        if self.reading(session_id)[0] == "running":
            raise tools.Hold(f"The session {session_id}'s turn is still running")
        own = self.own_turn(path)[1]
        if not isinstance(own, str) or not OWN.fullmatch(own):
            raise tools.Hold(f"{self.name} named no session of its own to {purpose} in {session_id}")
        return own

    def own_turn(self, path):
        """The last of the session's turns whose events name the agent's own session, and the one it names;
        (0, "") when none does."""
        return next(((number, own) for number in range(last(path), 0, -1)
                     if (own := self.own_session(events(path / f"{number}.jsonl", True)))), (0, ""))

    def attach(self, session_id):
        return self.reopen(self.own(session_id, "attach to"))

    def stop(self, session_id, pass_env=()):
        """End the session's running turn: the process group its waiter leads, which holds the agent and what
        it started, asked to end and then made to. A session with no turn running has nothing to stop."""
        path = session_folder(session_id)
        number = last(path)
        # The turn's job is held before the turn reads as running: Windows forgets its name once the waiter and
        # the agent end, and what they started may still run in it.
        with system.held_job(path / f"{number}.json") as job:
            if self.reading(session_id)[0] != "running":
                return
            with open(path / f"{number}.stopped", "ab", opener=system.open_no_follow):
                pass  # so the turn reads stopped, not failed, once it ends
            if not end_turn(path, number, job):
                raise tools.Hold(f"The turn of {session_id} still runs after it was stopped")

    def spent(self, session_uuid):
        """What the session's turns used, as `used` reads each: their sum, or the highest running total; 0 for a
        session that is no task's turns."""
        if not NAME.fullmatch(session_uuid):
            return 0
        path = session_folder(session_uuid)
        each = [self.used(events(path / f"{number}.jsonl", exit_status(path, number) is not None))
                for number in range(1, last(path) + 1)]
        return max(each, default=0) if self.totals else sum(each)


def session_folder(name):
    """Where the session `name` keeps its turns: in the folder of the task its name gives."""
    named = NAME.fullmatch(name)
    if not named:
        raise tools.Hold(f"{name} is not a task's session name")
    return config.HOME / "tasks" / named[1] / "turns" / name


def last_turn(session_id, suffix):
    """The file of the session's last turn that ends in `suffix`; one that is not there when it has no turn."""
    path = session_folder(session_id)
    return path / f"{last(path)}{suffix}"


def start_turn(path, args, cwd, env, agent, **noted):
    """Run `args` in `cwd` with `env` as the next turn of the session in `path`, detached from the deck, and
    note when it began, the `agent` it is a turn of and what else is `noted`. Returns the turn's number."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        number = last(path, "*") + 1  # past any files a turn that could not start left
        turn, unnoted = path / str(number), path / f"{number}.json.tmp"
        with open(unnoted, "xb", opener=system.open_no_follow) as record:
            record.write(json.dumps(noted | {"began": time.time(), "agent": agent}).encode())
        # The lock is taken on a read-only descriptor: the agent inherits it, and must not be able to rewrite
        # the record through it.
        with open(unnoted, "rb", opener=system.open_to_move) as held, \
                open(turn.with_suffix(".jsonl"), "xb", opener=system.open_no_follow) as out, \
                open(turn.with_suffix(".log"), "xb", opener=system.open_no_follow) as err:
            system.lock_now(held.fileno())  # before it is in place, so it is never seen ended before it began
            try:
                unnoted.replace(turn.with_suffix(".json"))
                child = system.start_detached(args, turn.with_suffix(".exit"), turn.with_suffix(".pid"),
                                              held.fileno(), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                              stdout=out, stderr=err)
            except (OSError, ValueError):  # ValueError: an argument no command can take, such as one with a NUL
                # Moved out of the records' names first, so the turn before it is the session's last again at once:
                # Windows keeps a removed file's name until the last handle on it, such as a reader's, is closed.
                with contextlib.suppress(FileNotFoundError):  # not in place yet
                    turn.with_suffix(".json").replace(unnoted)
                unnoted.unlink(missing_ok=True)
                raise
            finally:
                system.release_lock(held.fileno())
    except (OSError, ValueError) as error:
        why = tools.unfit(agent) if isinstance(error, ValueError) else ""
        raise tools.Hold(f"The turn could not start: {why or error}") from error
    # This deck reaps the waiter as it ends; launchd reaps one that a deck before a restart started.
    threading.Thread(target=child.wait, daemon=True).start()
    return number


def end_turn(path, number, job):
    """Signal the turn's process group to end, then to end at once, giving each STOP_SECONDS; whether the
    turn's lock was let go and its group has emptied, so neither its waiter, its agent nor what they started
    runs: a child the agent started need not hold the lock. The waiter may not have noted its pid yet. While
    the lock is held, or the group has a member, the group's id is not another's. `job` is the turn's, as
    system.held_job holds it."""
    held = path / f"{number}.json"
    for sig in (signal.SIGTERM, system.KILL):
        deadline, sent = time.monotonic() + STOP_SECONDS, False
        while True:  # it looks once more after the last wait, which a busy machine may end past the deadline
            noted = read_text(path / f"{number}.pid").strip()
            group = int(noted) if noted.isdigit() else None
            if not system.lock_held(held, system.open_to_move) and not system.detached_alive(job, group):
                return True
            if time.monotonic() >= deadline:
                break
            if not sent:
                system.end_detached(job, group, sig)
                sent = group is not None
            time.sleep(0.05)
    return False


def first_run(path):
    """How the session's first turn that started ran, as `resume` takes it after the prompt: mode, model,
    effort, add_dirs, settings and budget. One that could not start left no record, so that turn may not be
    number 1. Records that do not say run the next turn with the agent's own."""
    how = first_how(path)
    add_dirs, budget = how.get("add_dirs"), how.get("budget")
    return (*(str(how.get(key) or "") for key in ("mode", "model", "effort")),
            tuple(map(str, add_dirs)) if isinstance(add_dirs, list) else (), str(how.get("settings") or ""),
            budget if isinstance(budget, (int, float)) and not isinstance(budget, bool) else None)


def first_how(path):
    """How the session's first turn that started ran, as its record keeps it; {} when none says."""
    return next((how for number in range(1, last(path) + 1)
                 if isinstance(how := read_record(path, number).get("how"), dict)), {})


def delivered(path):
    """The folders the deck delivered the stage's skill in for the session's first turn that started, which a
    later turn finds it in too."""
    skills = first_how(path).get("skills")
    return [Path(folder) for folder in skills if isinstance(folder, str)] if isinstance(skills, list) else []


def last(path, pattern="*.json"):
    """The number of the session's last turn, the last one noted as started unless `pattern` says otherwise;
    0 when it has none."""
    numbers = [turn.name.partition(".")[0] for turn in path.glob(pattern)]
    return max((int(number) for number in numbers if number.isdigit()), default=0)


def read_record(path, number):
    with contextlib.suppress(ValueError):
        if isinstance(record := json.loads(read_text(path / f"{number}.json")), dict):
            return record
    return {}


def clock(began):
    """When a turn began, by this machine's clock."""
    with contextlib.suppress(TypeError, ValueError, OverflowError, OSError):  # a record that does not say, or says no time
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(float(began)))
    return "at an unknown time"


def exit_status(path, number):
    """The turn's exit status, None while its waiter has written none."""
    text = read_text(path / f"{number}.exit").strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else None


def events(path, ended=False):
    """The JSON objects of a turn's output, one per line. Until the turn has `ended`, a last line without its
    newline is still being written; a line that is no JSON object is not an event."""
    lines = read_text(path).split("\n")
    return objects(lines if ended else lines[:-1])


def objects(lines):
    """The JSON objects among `lines`, one per line."""
    found = []
    for line in lines:
        with contextlib.suppress(ValueError):
            found.append(json.loads(line))
    return [event for event in found if isinstance(event, dict)]


def read_text(path):
    """A turn's file, "" when it cannot be read. It is read sharing its deletion: a turn that cannot start removes
    its record, which the deck may be reading meanwhile."""
    try:
        with os.fdopen(system.open_to_move(path, os.O_RDONLY), encoding="utf-8", errors="replace") as file:
            return file.read()
    except OSError:
        return ""
