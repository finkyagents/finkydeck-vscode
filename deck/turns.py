"""The base of agents that run one turn at a time as a command the deck starts, where Claude Code runs
sessions of its own that the deck lists. A subclass names the agent's command line and reads its events;
everything else is here.

A turn runs detached from the deck, in a session of its own, so a deck that stops or restarts leaves it
running. Its standard output, one JSON event per line, goes to a file in the task's folder, beside the pid
it runs as, when it began, and, once it ends, its exit status. The deck reads a turn from those files alone,
so after a restart it follows a turn begun before it the same way. The turn runs while its waiter holds the
lock on N.json, and the waiter writes N.exit as it ends: a lock is released however its holder ends.

A session's turns are in <task folder>/turns/<session id>/, numbered from 1; the last is the one followed:
  N.json   the turn's pid, when it began and the agent's name, locked while the turn runs
  N.jsonl  the agent's standard output
  N.log    its standard error
  N.exit   its exit status, written by the waiter system.start_detached runs it under
"""
import contextlib
import json
import os
import re
import subprocess
import threading
import time

from . import config, system, tools
from .workers import Capabilities, State, Worker

NAME = re.compile(r"deck-(\d+)-\d+")  # the session names tasks.launch gives, which name the task


class Turns(Worker):
    """A worker whose agent runs a turn per command. Subclasses give `name`, `command`, and what the events
    say in `outcome` and `said`."""

    capabilities = Capabilities(detached=True, live_questions=False, quota=False)

    def command(self, prompt, mode, model, effort, add_dirs, settings):
        """The command line that runs a first turn on `prompt`."""
        raise NotImplementedError

    def outcome(self, events):
        """Why a turn that exited 0 failed, from its events; empty when it did its work."""
        return ""

    def said(self, events):
        """The agent's last words to the owner in a turn's events."""
        return ""

    def start(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=()):
        args = self.command(prompt, mode, model, effort, add_dirs, settings)
        start_turn(session_folder(name), args, cwd, tools.agent_env(self.name, pass_env), self.name)
        return name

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
        word, _ = self.reading(session["id"])
        return State(word, busy=word == "running", ended=word == "failed")

    def reading(self, session_id):
        """What the session's last turn is doing, running, done or failed, and why a failed one failed."""
        path = session_folder(session_id)
        number = last(path)
        if not number:
            return "failed", "The session has no turn"
        if exit_status(path, number) is None and system.lock_held(path / f"{number}.json"):
            return "running", ""
        code = exit_status(path, number)  # read again: it may have ended between the two reads
        if code is None:
            return "failed", "The turn ended without an exit status"
        reason = f"The turn ended with exit status {code}" if code else self.outcome(events(path / f"{number}.jsonl"))
        return ("failed" if reason else "done"), reason

    def conversation(self, session_uuid):
        return self.said(events(last_turn(session_uuid, ".jsonl"))), {}

    def heard(self, session_uuid):
        return [], 0.0

    def logs(self, session_id, pass_env=()):
        _, reason = self.reading(session_id)
        return "\n".join(filter(None, (read_text(last_turn(session_id, ".log")).rstrip("\n"), reason)))

    def answer(self, cwd, session_uuid, session_id, words=None, pass_env=()):
        raise tools.Hold(f"{self.name} takes no answer to a turn")

    def attach(self, session_id):
        raise tools.Hold(f"{self.name} has no session to attach to")

    def stop(self, session_id, pass_env=()):
        raise tools.Hold(f"{self.name} cannot stop a turn")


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


def start_turn(path, args, cwd, env, agent):
    """Run `args` in `cwd` with `env` as the next turn of the session in `path`, detached from the deck, and
    note its pid and the `agent` it is a turn of. Returns the turn's number."""
    try:
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        number = last(path, "*") + 1  # past any files a turn that could not start left
        turn = path / str(number)
        with open(turn.with_suffix(".json"), "xb", opener=system.open_no_follow) as record, \
                open(turn.with_suffix(".jsonl"), "xb", opener=system.open_no_follow) as out, \
                open(turn.with_suffix(".log"), "xb", opener=system.open_no_follow) as err:
            system.lock_now(record.fileno())  # before the turn starts, so it is never seen ended before it began
            child = system.start_detached(args, turn.with_suffix(".exit"), record.fileno(), cwd=cwd, env=env,
                                          stdin=subprocess.DEVNULL, stdout=out, stderr=err)
            record.write(json.dumps({"pid": child.pid, "began": time.time(), "agent": agent}).encode())
    except OSError as error:
        raise tools.Hold(f"The turn could not start: {error}") from error
    # This deck reaps the waiter as it ends; launchd reaps one that a deck before a restart started.
    threading.Thread(target=child.wait, daemon=True).start()
    return number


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


def exit_status(path, number):
    """The turn's exit status, None while its waiter has written none."""
    text = read_text(path / f"{number}.exit").strip()
    return int(text) if re.fullmatch(r"-?\d+", text) else None


def events(path):
    """The JSON objects of a turn's output, one per whole line. A last line without its newline is still
    being written, and a line that is no JSON object is not an event."""
    found = []
    for line in read_text(path).split("\n")[:-1]:
        with contextlib.suppress(ValueError):
            found.append(json.loads(line))
    return [event for event in found if isinstance(event, dict)]


def read_text(path):
    try:
        with os.fdopen(system.open_no_follow(path, os.O_RDONLY), encoding="utf-8", errors="replace") as file:
            return file.read()
    except OSError:
        return ""
