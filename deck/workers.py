"""The agents that do a task's work, behind one interface, so the task loop never calls an agent's command
line itself: Claude Code, through deck.tools, and the Copilot CLI, which deck.copilot adds to WORKERS.

An agent says what it can do in its capabilities, and the loop leaves out what an agent cannot:
- detached: its sessions run on their own between the loop's passes, and are listed (`sessions`), so the
  owner can attach to one and the loop follows it by that listing;
- live_questions: a session can stop mid-turn on a question for the owner (`question`);
- quota: it reads its own usage windows, so a session stopped at a usage limit is woken once they have room.
"""
from typing import NamedTuple, Protocol

from . import system, tools

# How UI text and prompts name each agent, whichever role it takes: the task loop and the web interface
# name an agent only through these, so a role moved to another agent is named for that agent.
LABELS = {"claude": "Claude", "codex": "Codex", "copilot": "Copilot"}
PRODUCTS = {"claude": "Claude Code", "codex": "Codex", "copilot": "Copilot CLI"}  # each as the program you install


def label(name):
    """The label of the agent called `name`; the name itself for one with no label here."""
    return LABELS.get(name, name)


class Capabilities(NamedTuple):
    detached: bool
    live_questions: bool
    quota: bool


class State(NamedTuple):
    """What a listed session is doing: `word` is running, waiting (on the owner), limited (stopped at a usage
    limit), done (its turn is over), failed or stopped; `detail` what a waiting one waits for or the message a
    limited one stopped on; `busy` whether a turn is under way, as one the owner starts after it was done;
    `ended` whether the session is over, stopped or failed, even while `word` reads waiting."""
    word: str
    detail: str = ""
    busy: bool = False
    ended: bool = False


class Worker(Protocol):
    """What the task loop asks of the agent that does a task's work; a method raises Hold when it cannot.
    A session has two ids: the one `start` returns, which `stop`, `question` and `logs` take, and the one its
    words are kept under (a listing's sessionId), which `heard`, `conversation` and `usage` take."""

    name: str = ""
    capabilities: Capabilities = Capabilities(detached=False, live_questions=False, quota=False)

    @property
    def label(self):
        return label(self.name)

    def start(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=(), budget=None,
              skills=()):
        """Start a session on `prompt` in `cwd` and return its id; an empty model or effort is the agent's own.
        `budget` is what is left of the task's cap for the agent (agents.<name>.cap), None with no cap: an agent
        that can keep to a limit of its own is given it. `skills` are the folders the deck delivered the stage's
        skill in, each with it in .claude/skills, for the agent to load as it loads skills from outside the worktree."""

    def sessions(self, pass_env=()):
        """Every session of the agent, finished ones too: dicts with `id`, `sessionId` and `startedAt` (ms)."""

    def state(self, session):
        """A State for one entry of `sessions`."""

    def rested(self, session):
        """For an entry of `sessions` that `state` calls running with no turn under way: when its last words ended a
        turn, and whether they ask the owner something, (time, bool). None when a turn may be about to start, and for
        an agent whose state always says that a turn is over."""
        return None

    def question(self, session_id, previews=True):
        """What a waiting session asks the owner; previews=False leaves out the shapes its options lead to."""

    def conversation(self, session_uuid):
        """The session's last words to the owner, and the pull requests it opened: (text, {url: number})."""

    def heard(self, session_uuid):
        """What the owner told it after its brief, [{"at", "text"}], and when it last spoke; (None, 0.0) unread."""

    def answer(self, cwd, session_uuid, session_id, words=None, pass_env=()):
        """Send `words` to the session as its next turn, under its own id; with none, tell it to go on."""

    def attach(self, session_id):
        """The command line that opens the session for the owner to talk to."""

    def attach_env(self, session_id, pass_env=()):
        """What the terminal that attach's command runs in is given of its environment, so the agent there finds
        the session, whose turns ran with `pass_env`. None but the folder it keeps sessions in, never a credential."""
        return {}

    def stop(self, session_id, pass_env=()):
        """Stop the session."""

    def logs(self, session_id, pass_env=()):
        """The session's log, as text."""

    def refused(self, session_id):
        """Why a failed session's last turn never began, when its agent does not know an option the deck passed; ""
        for any other failure."""
        return ""

    def usage(self, session_uuid):
        """The tokens it used, {model: {input, cache_write, cache_read, output}}; None when unknown."""

    def model(self, session_uuid):
        """The model the session ran on when its turn ended; "" when unknown."""
        return ""

    def ran(self, session_uuid):
        """What the session was seen to run on: {main, helpers}, as tools.session_ran gives it; None when nothing shows it."""
        return None

    def has_room(self, since):
        """Whether the agent's usage windows have room again for a session limited at `since`."""
        return False

    def spent(self, session_uuid):
        """What the session used of the cap its project gives the agent (agents.<name>.cap), in the agent's
        own unit; 0 for an agent that reads none."""
        return 0

    def short(self, budget):
        """Why a session may not start on `budget`, what is left of the task's cap (None: no cap), when the agent
        takes more than that for a session; None when it may."""
        return None


class Claude(Worker):
    """Claude Code's background sessions. Every call goes through deck.tools at the time it is made."""

    name = "claude"
    capabilities = Capabilities(detached=True, live_questions=True, quota=True)

    def start(self, cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=(), budget=None,
              skills=()):
        # Claude Code loads the .claude/skills of a folder it is given with --add-dir. The skill's folder comes
        # first: of two added folders, Claude Code runs the first one's skill under its own name.
        return tools.launch(cwd, name, prompt, mode, model, effort, [*skills, *add_dirs], settings, pass_env)

    def sessions(self, pass_env=()):
        return tools.sessions(pass_env)

    def state(self, session):
        """Claude Code marks a session `blocked` both when it asks the owner something and when it stopped
        at a usage limit; only the second leaves a limit message in its job state. A `status` of busy or
        waiting is a turn under way whatever the state says."""
        word, status = session.get("state"), session.get("status")
        busy, ended = word in ("running", "blocked") or status in ("busy", "waiting"), word in ("failed", "stopped")
        limit = word == "blocked" and tools.rate_limited(session["id"])
        if limit:
            return State("limited", limit, busy)
        if word == "blocked" or status == "waiting":
            return State("waiting", session.get("waitingFor") or "", busy, ended)
        return State(word if word in ("done", "failed", "stopped") else "running", "", busy, ended)

    def rested(self, session):
        """Claude Code can leave a session `working` after its turn, as it has after one that an answer to its question
        started. Only its status then says that it is idle."""
        if (session.get("state"), session.get("status")) != ("working", "idle"):
            return None
        return tools.last_reply(session["id"], session.get("sessionId"))

    def question(self, session_id, previews=True):
        return tools.waiting_on(session_id, previews)

    def conversation(self, session_uuid):
        return tools.conversation(session_uuid)

    def heard(self, session_uuid):
        return tools.heard(session_uuid)

    def answer(self, cwd, session_uuid, session_id, words=None, pass_env=()):
        told = {} if words is None else {"words": words}  # none: wake's own "continue"
        tools.wake(cwd, session_uuid, session_id, **told, pass_env=pass_env)

    def attach(self, session_id):
        return ["claude", "attach", session_id]

    def stop(self, session_id, pass_env=()):
        tools.stop(session_id, pass_env)

    def logs(self, session_id, pass_env=()):
        if not system.program("claude"):
            raise tools.Hold("`claude` is not on the deck's PATH, so the session log cannot be read. Install it with "
                             f"`{system.INSTALL['claude']}`.")
        return tools.logs(session_id, pass_env)

    def usage(self, session_uuid):
        return tools.usage(session_uuid)

    def model(self, session_uuid):
        return tools.session_model(session_uuid)

    def ran(self, session_uuid):
        return tools.session_ran(session_uuid)

    def has_room(self, since):
        return tools.has_room(tools._admission, since)


WORKERS: dict[str, Worker] = {"claude": Claude()}


def of(cfg, project):
    """The worker of a project, by its [worker] agent. An agent with no worker here yet runs as Claude,
    the one the deck has always started."""
    return named((cfg["projects"][project].get("worker") or {}).get("agent", "claude"))


def named(name):
    """The worker called `name`; Claude for a name with none here, such as a task's that names none."""
    return WORKERS.get(name) or WORKERS["claude"]


def sessions(cfg, pass_env=(), also=(), unread=(), failed=None):
    """The sessions of every agent with detached sessions that a project works with, or that `also` names (the
    agents tasks follow, which their project may since have left), as one listing, but for the agents named in
    `unread`. Each entry names its agent under `worker`, since two agents' sessions can have the same id.

    An agent whose listing fails raises, unless `failed` is a dict: its error is then kept there under the
    agent's name and the other agents are still listed, so one agent's broken listing stops no other's tasks."""
    used = dict.fromkeys([*(of(cfg, project) for project in cfg["projects"]), *map(named, also)]) or [WORKERS["claude"]]
    listing = []
    for worker in used:
        if not worker.capabilities.detached or worker.name in unread:
            continue
        try:
            listing += [session | {"worker": worker.name} for session in worker.sessions(pass_env)]
        except (tools.Hold, OSError, ValueError) as error:
            if failed is None:
                raise
            failed[worker.name] = error
    return listing
