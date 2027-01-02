"""Thin wrappers around the git, gh, claude and codex command lines."""
import concurrent.futures
import contextlib
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import Counter
from collections.abc import Callable
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any, cast

from . import config, system
from .redact import redact

SCHEMA = Path(__file__).with_name("findings.schema.json")
USAGE = ["claude", "-p", "--restricted", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
         "--setting-sources", "project", "--settings", '{"disableAllHooks":true,"autoMemoryEnabled":false}',
         "--permission-mode", "dontAsk", "--no-session-persistence", "--tools", "",
         "--output-format", "stream-json", "--verbose", "/usage"]


class Hold(Exception):
    """The task, or the whole queue, needs the owner's attention."""

    def __init__(self, *args, printed="", logged="", said=""):
        super().__init__(*args)
        self.logged = logged  # what deck.log says in place of a message that quotes something private
        # What a command that failed had written to its standard output, for the caller alone: no message holds it.
        self.printed = printed if isinstance(printed, str) else ""
        # All of what a failed command or call said of it, redacted: the message keeps only a part.
        self.said = said


class Stopping(Exception):
    """The deck is stopping. Not a Hold, so nothing is parked for it; the work runs again after a start."""


STOPPING = threading.Event()
CHILDREN: dict[subprocess.Popen, float] = {}  # the commands running now, each in a process group of its own, and when it began
CHILDREN_LOCK = threading.Lock()
# Where serve lists CHILDREN, so reap() can end them after a stop that gave the deck no time to (SIGKILL).
CHILDREN_FILE: Path | None = None


def folder_of(cwd=None):
    """The folder a command runs in: `cwd`, or for one given none the deck's home, once there is one. What such a command
    leaves running, as an agent's supervisor, keeps that folder as its own, and Windows moves or deletes no such folder:
    it must not be the copy of the deck that the next start replaces."""
    return cwd or (config.HOME if config.HOME.is_dir() else None)


def read_so_far(data, output):
    """A cut-off command's output, which subprocess gives as bytes, decoded as `output` asks of the whole."""
    if data is None or not output.get("text"):
        return data
    return data.decode(output.get("encoding") or "utf-8", "replace").replace("\r\n", "\n")


class Run:
    """A test run, lint run or review under way, for stop_run: its commands, each with when its leader began, None where
    the system did not say, and whether it was stopped. The group id of a command stays its own until the run ends
    (system.start_reserved), so what an ended command left running is still found. A command whose group no process holds
    any more is taken off the list."""
    stopped = False

    def __init__(self):
        self.children: dict[subprocess.Popen, float | None] = {}
        self.releases: list[Callable[[], None]] = []
        self.killed: set[subprocess.Popen] = set()  # the commands a timeout has killed


RUNS: dict[str, Run] = {}  # by the path of the result it will leave; read and changed with CHILDREN_LOCK held
REVIEW = threading.local()  # `during`: the Run of the review this thread carries out, which every command it runs is part of
# The commands a stop could not end. Kept, so that on Windows the job of each is still found by its name (system.group_alive).
UNSTOPPED: list[subprocess.Popen] = []


def spawn(args, cwd=None, timeout=60, env=None, during=None, **output):
    """Run a command to its end, as subprocess.run(capture_output=True) does, in folder_of(cwd) and a process group of
    its own, so a timeout or the deck stopping ends the command and whatever it started (stop_children). `during` is
    the test or lint Run it is part of, which stop_run can stop alone; a command of a review is part of that review's."""
    review = getattr(REVIEW, "during", None) if during is None else None
    during = during or review
    with CHILDREN_LOCK:
        if STOPPING.is_set() or (during and during.stopped):
            raise Stopping("The deck is stopping" if STOPPING.is_set() else "The deck stopped this run")
        options = dict(cwd=folder_of(cwd), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, **output)
        if during and (not review or can_reserve(args, options["cwd"], env, output.get("pass_fds"))):
            child, release = system.start_reserved(args, **options)
            during.releases.append(release)
        else:
            child = system.start_group(args, **options)
        CHILDREN[child] = time.time()
        if during:
            # The system's own start time, which still_runs asks for again, and never the deck's clock: the deck may
            # note a command late. The command is not reaped yet, so its pid is still its own.
            during.children[child] = system.began_at(child.pid)
        list_children()
    try:
        out, err = child.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        with CHILDREN_LOCK:
            end_group(child, system.KILL)
            if during:  # the kill ends what holds its group's id too, so once reaped that id can be a stranger's
                during.killed.add(child)
        try:
            out, err = child.communicate(timeout=5)
        except subprocess.TimeoutExpired as late:
            # Something left the group (a new session) and still holds the pipes: stop reading.
            for pipe in filter(None, (child.stdout, child.stderr)):
                pipe.close()
            child.wait()
            # What was read by now is all there will be. Windows gives none of it.
            out, err = read_so_far(late.output, output), read_so_far(late.stderr, output)
        raise subprocess.TimeoutExpired(args, timeout, out, err) from None
    finally:
        with CHILDREN_LOCK:
            CHILDREN.pop(child, None)
            # An id that no process holds can be given to a stranger, whom stop_run must not signal. A command the
            # timeout's kill did not end stays listed: while any process of a group runs, its id is its own.
            if during and not system.group_alive(child.pid):
                during.children.pop(child, None)
            list_children()
    if STOPPING.is_set() or (during and during.stopped):
        raise Stopping("The deck stopped this command")
    return subprocess.CompletedProcess(args, child.returncode, out, err)


def found_from(name, cwd, env):
    """Whether a command that starts in the folder `cwd` with `env` finds `name`: a relative entry of its PATH, and a
    relative `name`, are taken from there, not from the deck's folder. A path may hold a colon, so no PATH is made of
    these: each file is asked for."""
    start = Path(cwd or "").absolute()
    folders = os.get_exec_path(env) if Path(name).name == name else [""]
    return any(shutil.which(str(start / folder / name)) for folder in folders)


def can_reserve(args, cwd, env, pass_fds):
    """Whether a review's command can start with its group's id reserved (system.start_reserved). The shell that does it
    would hide that a command is not installed, and takes a descriptor that one given descriptors may need."""
    if system.WINDOWS:  # no shell: the job holds the id
        return True
    return not pass_fds and found_from(args[0], cwd, env)


def list_children():
    """Write CHILDREN_FILE: this deck's pid and each command's pid and start. Call with CHILDREN_LOCK held."""
    if CHILDREN_FILE is None:
        return
    rows = [{"pid": child.pid, "began": began} for child, began in CHILDREN.items()]
    temp = CHILDREN_FILE.with_name(f"{CHILDREN_FILE.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps({"deck": os.getpid(), "children": rows}), encoding="utf-8")
        temp.replace(CHILDREN_FILE)
    except OSError:
        pass  # best effort: a stop the deck sees still ends them through stop_children


def reap(path, grace=5):
    """End the commands, and what they started, that a deck which is gone left running: a SIGKILL or a
    crash gave it no time to. Only a process that is still the one the deck started, the same pid begun
    when the deck listed it, so a pid used again since is left alone; nothing while that deck still runs.
    Returns the pids it ended."""
    try:
        listed = json.loads(path.read_text(encoding="utf-8"))
        deck, rows = int(listed["deck"]), [(int(row["pid"]), float(row["began"])) for row in listed["children"]]
    except (OSError, ValueError, KeyError, TypeError):
        return []
    if deck != os.getpid() and system.alive(deck):
        return []
    # ps shows the start to the second, and the deck noted it just after the command began.
    ours = [pid for pid, began in rows
            if pid > 1 and (start := system.began_at(pid)) is not None and -1 <= began - start <= 3]
    with contextlib.ExitStack() as held:
        for pid in ours:
            held.enter_context(system.held_group(pid))
            system.end_group(pid, signal.SIGTERM)
        deadline = time.monotonic() + grace
        while any(system.alive(pid) for pid in ours) and time.monotonic() < deadline:
            time.sleep(0.1)
        for pid in ours:
            system.end_group(pid, system.KILL)
    path.unlink(missing_ok=True)
    return ours


def end_group(child, sig):
    system.end_group(child.pid, sig)


def stop_children(grace=5):
    """End every command the deck is running, Codex reviews and test runs included, and refuse new ones.
    Their threads write no result, so the deck runs that work again once it starts."""
    with CHILDREN_LOCK:
        STOPPING.set()
        running = list(CHILDREN)
    for child in running:
        end_group(child, signal.SIGTERM)
    deadline = time.monotonic() + grace
    for child in running:
        with contextlib.suppress(subprocess.TimeoutExpired):
            child.wait(max(0, deadline - time.monotonic()))
        end_group(child, system.KILL)  # anything it started is gone too, even when it already exited


def stop_run(result, wait=5):
    """End the test run, lint run or review that writes `result`, with what it started, and nothing else the deck runs.
    It then leaves no result. None when no such run is under way: one that has just ended keeps its result. What it
    started has `wait` seconds to be gone, so that it does not write to the worktree beside the next session, or run
    beside the next task. Returns the commands of which something still runs then, as still_runs takes each."""
    with CHILDREN_LOCK:
        run = RUNS.pop(str(result), None)
        if run is None:
            return None
        run.stopped = True
        children = {child: began for child, began in run.children.items() if system.group_alive(child.pid)}
        # A start time not read at launch: until the leader is reaped its pid is its own, so it can be read now
        for child, began in children.items():
            if began is None and child.returncode is None:
                children[child] = system.began_at(child.pid)
        # With the lock held: spawn neither adds to the list nor lets go of a command meanwhile
        for child in children.keys() - run.killed:  # a timed-out command has had its kill, and its id may not be its own
            end_group(child, system.KILL)
    deadline = time.monotonic() + wait
    while (left := [child for child in children if system.group_alive(child.pid)]) and time.monotonic() < deadline:
        time.sleep(0.02)
    # A timed-out command's id may be a stranger's by now, which still_runs tells by when its leader began
    left = [child for child in left if child not in run.killed or still_runs({"pid": child.pid, "began": children[child]})]
    UNSTOPPED.extend(left)
    return [{"pid": child.pid, "began": children[child]} for child in left]


def still_runs(command):
    """Whether anything of a command stop_run could not end still runs. No other process is given a group's id while
    one of the group is left, but after a restart of the machine one may have it: its leader began at another time.
    A command whose start was never read counts for as long as its group has a process."""
    if not system.group_alive(command["pid"]):
        return False
    start = system.began_at(command["pid"])  # None once the leader has ended, whatever else of the group runs
    return start is None or command["began"] is None or -1 <= command["began"] - start <= 3  # as in reap


def run(args, cwd=None, timeout=60, raw=False, pass_fds=(), shown=None, env=None):
    """A command's standard output: text, or the bytes as they are with raw (file contents, paths).
    `shown` names the command in errors, in place of its first three arguments. `env`, when given, is the
    command's whole environment; else it gets the deck's."""
    args = [str(arg) for arg in args]
    shown = redact(shown or " ".join(args[:3]))  # the command's own arguments can hold a secret
    try:
        command = system.startable(args)
    except ValueError:
        raise Hold(f"`{shown}` cannot start: " + (unfit(args[0]) or (
            "Windows runs it through cmd.exe, which cannot pass on an argument with a line break. Install it as a program, "
            "or with npm's own launcher, which the deck starts with node"))) from None
    try:
        done = spawn(command, cwd, timeout, env, pass_fds=pass_fds, **({} if raw else {"text": True, "encoding": "utf-8"}))
    except subprocess.TimeoutExpired as error:
        raise Hold(f"`{shown}` gave no answer in {timeout} seconds", printed=error.output) from error
    except FileNotFoundError as error:
        if error.filename not in (None, args[0]):  # `cwd` is gone, not the command; Windows names neither
            raise
        raise Hold(cannot_start(args[0], folder_of(cwd), env)) from error
    if done.returncode:
        detail = done.stderr or done.stdout or ""
        if isinstance(detail, bytes):  # raw
            detail = detail.decode(errors="replace")
        # Only an option the deck passed: what an agent ran, or read, may have refused one of its own.
        refused = unknown_option(args[0], detail)
        if refused and refused[0] in {arg.partition("=")[0] for arg in args}:
            raise Hold(refused[1])
        # What gh, git and claude print on failure ends up in the task, the sidebar and deck.log: redacted
        # before it is cut, so a cut never leaves half a secret that no longer matches.
        detail = redact(detail.strip())
        raise Hold(f"`{shown}` failed: {detail[-400:]}", printed=done.stdout, said=detail)
    return done.stdout


SEARCHED: set[tuple[str, str]] = set()  # each command and PATH deck.log has said was searched in vain


def log_searched(name, path):
    """Say in deck.log, once for each command and PATH, where the deck looked for a command it did not find."""
    if (name, path) not in SEARCHED:
        SEARCHED.add((name, path))
        print(redact(f"`{name}` is not on the deck's PATH, which is {path}"), file=sys.stderr, flush=True)


# What an older deck said of a command it did not find, with the PATH, which a task it held still keeps.
PATH_SAID = re.compile(r"(is not on the deck's PATH), which is .*?(\. Install it, or restart the deck with its folder on that PATH)", re.DOTALL)


def without_path(text):
    return PATH_SAID.sub(r"\1\2", text) if isinstance(text, str) else text


# What an older deck said of a turn it could not start on Windows, with the whole prompt quoted to the end of the text,
# or to the words a Retry ends its note with. That prompt may hold the same again, from the Retry before.
PROMPT_SAID = re.compile(r"(The turn could not start: cmd\.exe cannot pass on an argument with a line break): ['\"]--prompt=.*?"
                         r"( The worktree keeps what it did; continue from there\.)?\Z", re.DOTALL)


def without_prompt(text):
    return PROMPT_SAID.sub(lambda found: found[1] + (found[2] or ""), text) if isinstance(text, str) else text


def cannot_start(name: str, cwd=None, env=None):
    """Why the system found no command `name` to start in the folder `cwd` with `env`, or with the deck's own.
    The sidebar and the cards show it, so it leaves out the PATH, dozens of folders long: deck.log says that, once."""
    folders = os.get_exec_path(env)
    path = os.pathsep.join(folders)
    if system.WINDOWS:  # a relative or empty entry names a folder from where the deck runs
        found = shutil.which(name, path=os.pathsep.join(str(Path(folder)) for folder in folders))
    else:
        found = found_from(name, cwd, env)
    if Path(name).name != name or found:
        return redact(f"`{name}` cannot start: it, or the program its first line names, is not there. Install it again")
    log_searched(name, path)
    install = f" with `{system.INSTALL[name]}`" if name in system.INSTALL else ""
    return redact(f"`{name}` is not on the deck's PATH. Install it{install}, or restart the deck with its folder on that PATH")


def git(*args, cwd, timeout=60):
    return run(["git", *args], cwd, timeout)


# A push or fetch to GitHub gives git the deck's token through a credential helper that prints it from its own
# environment, set for that one git process: git keeps no copy, in .git/config or anywhere else. Every helper git is
# set up with is dropped first, so none of them stores it either. The helper answers for https://github.com alone,
# git takes no other protocol and runs no askpass program, and TLS is checked for the URL, whatever config git reads.
GITHUB_GIT = "https://github.com"
PROTOCOLS = ("ext", "file", "git", "http", "https", "ssh")  # each turned off by name: a repository may allow one by name
CREDENTIAL_VARIABLE = "FINKYDECK_GIT_TOKEN"  # the helper's own environment variable
GIT_HELPER = f'!f() {{ test "$1" = get && printf "username=x-access-token\\npassword=%s\\n" "${CREDENTIAL_VARIABLE}"; }}; f'


def github_url(repo):
    """The HTTPS URL git pushes to and fetches from for a GitHub repository, "owner/name"."""
    return f"{GITHUB_GIT}/{repo}.git"


def github_https_repo(url):
    """owner/name of a GitHub repository's HTTPS URL, which git reaches with the deck's token at github_url, whatever
    user name the URL carries; "" for any other URL, such as one over SSH, which git reaches as you set it up."""
    scheme, _, host = GITHUB_GIT.partition("://")
    found = re.fullmatch(re.escape(f"{scheme}://") + r"(?:[^@/]+@)?" + re.escape(host)
                         + r"/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?", url.strip())
    return f"{found[1]}/{found[2]}" if found and found[2] not in (".", "..") else ""


def credentials(url):
    """The git options that give the token in credential_env to GitHub for `url`, and to no other host."""
    scheme = GITHUB_GIT.partition(":")[0]
    allowed = [f"protocol.{name}.allow=never" for name in PROTOCOLS] + ["protocol.allow=never", f"protocol.{scheme}.allow=always"]
    return ["-c", "credential.helper=", "-c", f"credential.{GITHUB_GIT}.helper={GIT_HELPER}", "-c", f"http.{url}.sslVerify=true",
            "-c", "core.askPass=", *[part for setting in allowed for part in ("-c", setting)]]


def credential_env(token, environ=None):
    """The whole environment of a git command run with `credentials`: the deck's own with no askpass program, the
    token, and no prompt when GitHub refuses it."""
    kept = {key: value for key, value in (os.environ if environ is None else environ).items() if key not in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_SSL_NO_VERIFY")}
    return kept | {CREDENTIAL_VARIABLE: token, "GIT_TERMINAL_PROMPT": "0"}


# What a session or review is given of the deck's environment. The deck's own gh calls need its GitHub
# sign-in, and whatever else is exported where the deck starts; an agent working through code it was
# handed gets only what it runs on: these names, its own settings and a project's pass_env. A background
# session takes its environment from Claude Code's supervisor, one process shared by every project, so
# each claude command the deck runs is given every project's pass_env: whichever starts the supervisor
# starts it the same way.
AGENT_BASE = ("PATH", "HOME", "USER", "LANG", "TERM", "TMPDIR", "SHELL")
# And on Windows what a program needs there: Bun and Node stop at start-up without SystemRoot, and an agent finds
# its settings and sign-in through the user's folders. ProgramFiles(x86) is no name pass_env takes.
WINDOWS_BASE = ("SystemRoot", "windir", "SystemDrive", "ComSpec", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE",
                "HOMEPATH", "APPDATA", "LOCALAPPDATA", "ProgramData", "ProgramFiles", "ProgramFiles(x86)",
                "NUMBER_OF_PROCESSORS")
AGENT_OWN = {"claude": ("CLAUDE_", "ANTHROPIC_"), "codex": ("CODEX_", "OPENAI_")}
# Never passed, even when pass_env names one: gh and git take a token from these, so an agent could push
# or call GitHub's API as you. The match ignores case, as one tool or another may.
GITHUB_ENV = ("GH_", "GITHUB_")


def agent_env(agent, pass_env=(), environ=None):
    """The environment `agent` is started with, from the deck's own (`environ`): an agent not in AGENT_OWN
    gets none of the deck's variables beyond the ones every agent gets and `pass_env`. Windows reads a variable's
    name without regard to case, and Python gives each in upper case, so there names are matched in upper case."""
    environ = os.environ if environ is None else environ
    named, own = {*AGENT_BASE, *(WINDOWS_BASE if system.WINDOWS else ()), *pass_env}, AGENT_OWN.get(agent, ())
    if system.WINDOWS:
        named = {name.upper() for name in named}

    def kept(key):
        key = key.upper() if system.WINDOWS else key
        return key in named or key.startswith(own)
    return {key: value for key, value in environ.items() if kept(key) and not key.upper().startswith(GITHUB_ENV)}


# Each agent command line's status command, which exits 1 when it is signed out, and the command that signs
# it in. Each says so in words of its own, so an exit 1 for any other reason, such as an older version with
# no such command, is not read as signed out.
AGENT_LOGIN = {"claude": (["claude", "auth", "status"], "claude auth login"),
               "codex": (["codex", "login", "status"], "codex login")}
SIGNED_OUT = {"claude": re.compile(r'"loggedIn"\s*:\s*false'), "codex": re.compile(r"^Not logged in", re.MULTILINE)}
# An agent with no status command reads its sign-in itself, from the environment its sessions get: False when it
# is signed out, True when signed in, None when it cannot tell; with the command that signs it in. deck.copilot
# adds Copilot's.
SIGN_IN: dict[str, tuple[Callable[[dict[str, str]], bool | None], str]] = {}
LOGIN_SECONDS = 600  # how long a sign-in the status command read is trusted before it is read again
_signed_in: dict[str, float] = {}  # agent -> when its status command last said it is signed in


def signed_in(agent, pass_env=(), fresh=False):
    """Whether `agent`'s command line is signed in, as its status command (or its SIGN_IN reader) says, in the
    environment a session of it gets. A sign-out is read again each time, so a sign-in shows on the next call; a
    sign-in is trusted for LOGIN_SECONDS, unless `fresh` asks again, as a start does, since the owner may have
    signed out since. What the deck cannot read (no way known to read the agent's sign-in, a status command that
    fails another way or gives no answer) counts as signed in: the agent's start then fails, saying why."""
    trusted = not fresh and time.time() - _signed_in.get(agent, -LOGIN_SECONDS) < LOGIN_SECONDS
    if trusted or agent not in {*AGENT_LOGIN, *SIGN_IN}:
        return True
    env = agent_env(agent, pass_env)
    said = SIGN_IN[agent][0](env) if agent in SIGN_IN else status_says(agent, env)
    if said is False:
        _signed_in.pop(agent, None)
        return False
    if said:
        _signed_in[agent] = time.time()
    return True


def status_says(agent, env):
    """What `agent`'s status command says of its sign-in: False signed out, True signed in, None unread."""
    try:
        done = spawn(system.startable(AGENT_LOGIN[agent][0]), timeout=20, env=env, text=True, encoding="utf-8")
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode == 1 and SIGNED_OUT[agent].search(f"{done.stdout}\n{done.stderr}"):
        return False
    return True if done.returncode == 0 else None


def exit_says(agent, env, timeout=20):
    """Whether `agent` is signed in, by its status command's exit code alone: 0 signed in, 1 signed out, None for
    any other end and for an agent with no status command. Its output goes to /dev/null unread, so nothing it
    prints, a token among it, can reach what the deck shows."""
    if agent not in AGENT_LOGIN:
        return None
    try:
        done = system.run(system.startable(AGENT_LOGIN[agent][0]), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return {0: True, 1: False}.get(done.returncode)


def agents(names, pass_env=()):
    """Each agent command line of `names`, as {name: {"path", "signed_in", "version"}}: where it is on PATH, None when
    it is not, what its status command's exit code says (exit_says), None for one not installed, and its version, ""
    when unread. The commands run at once, so this waits as long as the slowest. One that cannot be given a prompt is
    not asked: what it says of itself does not make it work."""
    paths = {name: system.program(str(name)) for name in names}  # the file its commands start, so a fix is for that copy
    with concurrent.futures.ThreadPoolExecutor(2 * len(paths) or 1) as pool:
        said = {name: pool.submit(exit_says, name, agent_env(name, pass_env)) for name, path in paths.items()
                if path and not cannot_work(name, path)}
        versions = {name: pool.submit(version, name, pass_env) for name in said}
    return {name: {"path": paths[name], "signed_in": said[name].result() if name in said else None,
                   "version": versions[name].result() if name in said else ""} for name in paths}


# The oldest release of each agent's command line that takes everything the deck passes it, with what came last:
LEAST = {"claude": "2.1.257",  # `--bg --resume` that goes on under the session's own id (wake); --restricted is 2.1.248's
         "codex": "0.122.0",  # `exec` with --ignore-user-config and --ignore-rules
         "copilot": "1.0.104"}  # --assisted-approval, outside Copilot's experimental mode
VERSION = re.compile(r"(?<![\w.])(\d+\.\d+\.\d+(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)")  # with a prerelease's suffix
VERSION_SECONDS = 10  # how long `--version` is given
UNREAD_SECONDS = 600  # how long an agent that said no version is not asked again
_versions: dict[str, tuple[Any, str, float]] = {}  # agent -> its copy (system.copy_at), the version it said, and when


def version(agent, pass_env=()):
    """The version `agent --version` says, in the environment a session of it gets; "" when it says none."""
    try:
        done = spawn(system.startable([agent, "--version"]), timeout=VERSION_SECONDS, env=agent_env(agent, pass_env),
                     text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        return ""
    found = VERSION.search(done.stdout) if done.returncode == 0 else None
    return found[1] if found else ""


def older(agent, said):
    """Whether `said`, a version of `agent` or "" unread, is older than the least the deck needs. A prerelease comes
    before the release it leads to."""
    def order(text):
        release, _, early = text.partition("-")
        return [int(part) for part in release.split(".")], not early
    return bool(said) and agent in LEAST and order(said) < order(LEAST[agent])


def too_old(agent, said):
    return f"`{agent}` is {said}, older than {LEAST[agent]}, the least the deck needs"


def cannot_work(agent, path):
    """Why the deck cannot work with the `agent` found at `path`, for Setup and for a task's hold; "" when it can."""
    why = system.refuses_prompt(path) if path and agent in system.AGENTS else ""
    return redact(f"`{agent}` was found at {path}, but the deck cannot give it a prompt: {why}") if why else ""


def unfit(agent, then="Retry"):
    """The hold of a task whose agent PATH has no copy of that can be given a prompt, naming the one found, the reason,
    the command that installs another and what to do `then`; "" for any other."""
    why = cannot_work(agent, system.program(agent))
    return f"{why}. Install it with `{system.INSTALL[agent]}`, then {then}." if why else ""


def outdated(agent, pass_env=(), then="Retry"):
    """The hold of a task whose agent cannot be given a prompt (unfit) or is older than the deck needs, naming the
    command that installs or updates it and what to do `then`; "" for any other, one whose version cannot be read among
    them. A version is read once while the agent is the same copy, but an old one each time, so an update shows on the
    next call, and an unread one again after UNREAD_SECONDS."""
    if agent not in LEAST:
        return ""
    if why := unfit(agent, then):
        return why
    where = system.program(agent)
    copy = system.copy_at(where)
    kept, said, at = _versions.get(agent, (None, "", 0.0))
    stale = older(agent, said) if said else time.time() - at >= UNREAD_SECONDS
    if agent not in _versions or kept != copy or stale:
        said = version(agent, pass_env)
        _versions[agent] = (copy, said, time.time())
    if not older(agent, said):
        return ""
    return f"{too_old(agent, said)}. Update it with `{system.update_command(agent, where)}`, then {then}."


# How an agent's option parser refuses an option, at the start of a line: Claude Code's and Copilot's, then Codex's.
UNKNOWN_OPTION = re.compile(r"^(?:[\w.-]+: )?(?:unknown option|unrecognized option|unexpected argument):? ['\"`]?(--?[A-Za-z][\w-]*)",
                            re.MULTILINE | re.IGNORECASE)


def unknown_option(agent, output):
    """The option the agent's `output` says it does not know, and the hold that names it and the agent's update; None
    when it says no such thing."""
    from . import workers  # here, not at the top: deck.workers imports this module
    found = UNKNOWN_OPTION.search(output) if agent in LEAST else None
    if not found:
        return None
    update = system.update_command(agent, system.program(agent))
    return found[1], f"{workers.label(agent)} does not know {found[1]}: update it with `{update}`"


def sign_in_fix(agent):
    """The hold of a task whose agent is signed out, naming the command that signs it in."""
    return f"`{agent}` is not signed in. Sign in with `{(SIGN_IN.get(agent) or AGENT_LOGIN[agent])[1]}`, then Retry."


# GitHub issues, read and written through deck.github

# Only people with a hand in the repository write issues an agent may be started on.
TRUSTED = ("OWNER", "MEMBER", "COLLABORATOR")


REFERENCE = re.compile(r"(?<![\w/.-])(?:([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+))?#([0-9]+)\b")


def blockers(body, line="Blocked by"):
    """The entries of a ticket's Blocked by line, or of another `line` written the same way, each {"text", "refs"}, split at ";": [] when it says
    "nothing" (or "none"), None when there is no such line. Each ref is {"repo", "number"}: repo is the
    "owner/name" an `owner/name#7` reference names, lowercased, and None for a plain `#7`, an issue of
    the ticket's own repository. An entry with no reference is work that has no ticket yet, or the
    owner's own."""
    found = re.search(rf"^\*\*{re.escape(line)}:\*\*(.*)$", body or "", re.MULTILINE)
    if not found:
        return None
    entries = [entry.strip() for entry in found[1].split(";") if entry.strip()]
    if [entry.lower().rstrip(".") for entry in entries] in (["nothing"], ["none"]):
        return []
    def refs(entry):
        return sorted({((repo or "").lower() or None, int(number)) for repo, number in REFERENCE.findall(entry)},
                      key=lambda ref: (ref[0] or "", ref[1]))
    return [{"text": entry, "refs": [{"repo": repo, "number": number} for repo, number in refs(entry)]} for entry in entries]


def blocked_by(body, line="Blocked by"):
    """The issue numbers on a ticket's Blocked by line, or on another `line` written the same way, or None when the line is missing, says
    nothing, or has an entry without a number: an entry without a number counts as open. So does one
    that names another repository's issue (`owner/name#7`), which this cannot look up by number. A ticket's
    blockers are this line's and its links' on GitHub together: waits_on."""
    entries = blockers(body, line)
    if not entries or not all(entry["refs"] for entry in entries) or any(
            ref["repo"] for entry in entries for ref in entry["refs"]):
        return None
    return sorted({ref["number"] for entry in entries for ref in entry["refs"]})


def next_label(row, labels):
    """The label a blocked issue moves to once its blockers have closed (waits_on), and the numbers on its Fed by line,
    which have to close too; None for one that stays. Research, implementation and spike tickets become ready, and have
    no such line. A decision needs the research on that line, and goes to the owner: an agent is not to take it as
    ready work."""
    names = {label["name"] for label in row["labels"]}
    if row.get("author_association") not in TRUSTED or labels["parked"] in names:
        return None
    if {labels["research"], labels["implementation"], labels["spike"]} & names:
        return labels["ready"], []
    fed = blocked_by(row["body"], "Fed by") if labels["decision"] in names else None
    return (labels["owner"], fed) if fed else None


def waits_on(repo, row, linked, fed):
    """The issues of `repo` that have to close before its blocked ticket `row` moves, by number: those `fed`, and those
    that its Blocked by line and GitHub's own blocked-by links (`linked`, one of issue_board.links) name; and whether a link
    shows one of them as open. An issue of
    another repository has the state its link gives. None for a ticket that names nothing, and for one the board's own
    check (board.waiting) holds back whatever these are: on an issue elsewhere that is open or that only the line names,
    on work without a ticket, or on a line or link the deck cannot read."""
    from . import board  # here, not at the top: deck.board imports this module
    ticket = {"repo": repo, "number": row["number"], "blocked_by": board.blockers_of(row["body"]), "links": board.links_of(linked)}
    found = board.holds(ticket, {})
    elsewhere = [blocker for blocker in found["blockers"] if blocker["repo"]]
    if not (fed or found["blockers"]) or board.waiting(ticket, found | {"blockers": elsewhere}):
        return None
    own = [blocker for blocker in found["blockers"] if not blocker["repo"]]
    return fed + [blocker["number"] for blocker in own], any(blocker["state"] == "OPEN" for blocker in own)


def unblock(labels, repo, moved=None):
    """Move each blocked ticket whose blockers, on its line and among its links on GitHub, have all closed to the ready label, and
    each blocked decision whose research has all closed too to the owner's label (next_label, waits_on). Returns the numbers it moved, and
    adds each to `moved` as it goes, for a caller that gets a Hold instead. It raises one, after the others have moved, for a ticket that
    would move but for a link still showing a closed issue as open: the board can go by that link, so the ticket waits for the next try. Only
    tickets written by the repository's owner, members and collaborators are moved, the rule Run applies, since an issue's author can edit
    its lines. `labels` is the deck's [labels] setting; `repo` the project's repository."""
    from . import github, issue_board  # here, not at the top: both import this module
    states, behind, moved = {}, [], [] if moved is None else moved
    rows = [(row, *found) for row in github.labelled(repo, labels["blocked"]) if (found := next_label(row, labels))]
    links = issue_board.links([row["node_id"] for row, _, _ in rows])
    for (row, label, fed), linked in zip(rows, links, strict=True):
        found = waits_on(repo, row, linked, fed)
        if found is None:
            continue
        waits, shown_open = found
        # Read after the links, and by number: GitHub may still list an issue that just closed as an open link.
        for number in waits:
            if number not in states:
                states[number] = github.issue_state(repo, number)
        if not all(states[number] == "CLOSED" for number in waits):
            continue
        if shown_open:
            behind.append(row["number"])
            continue
        github.edit_issue(repo, row["number"], add_labels=[label], remove_labels=[labels["blocked"]])
        moved.append(row["number"])
    if behind:
        raise Hold(f"GitHub's links still show a closed issue as open on {', '.join(f'#{number}' for number in sorted(behind))}")
    return sorted(moved)


# Claude background sessions

def sessions(pass_env=()):
    """Every Claude Code session on this machine, finished background ones included."""
    return json.loads(run(["claude", "agents", "--json", "--all"], env=agent_env("claude", pass_env)))


SUPERVISOR_RESTART = "claude daemon stop --any --keep-workers"


def supervisor_pid(pass_env=()):
    """The pid of Claude Code's running supervisor, from `claude daemon status`; None when none runs.
    Claude Code starts its supervisor on demand and ends it once idle, and then `daemon status` says
    "not running" and exits 1: that is no supervisor, not a failure."""
    try:
        output = run(["claude", "daemon", "status"], env=agent_env("claude", pass_env))
    except Hold as error:
        if re.search(r"` failed: not running\b", str(error)):
            return None
        raise
    found = re.search(r"^\s*pid:\s+(\d+)\b", output, re.MULTILINE)
    return int(found[1]) if found else None


def check_supervisor(pass_env=()):
    """Hold unless Claude Code's running supervisor, whose environment every background session gets,
    carries no GitHub variable and has each `pass_env` name the deck has, with the deck's value. With none
    running, the claude --bg that follows starts one with agent_env's environment. Names only in what it
    says: the values can be secrets."""
    pid = supervisor_pid(pass_env)
    if pid is None:
        return
    try:
        found = system.environment(pid)
    except OSError as error:
        found, problem = {}, str(error)
    else:
        problem = "" if found else "the system showed none"
    if problem:
        raise Hold(f"Could not read the environment of Claude Code's supervisor (pid {pid}), which every "
                   f"background session gets: {problem}. Run `{SUPERVISOR_RESTART}` to let the deck start it")
    wanted = agent_env("claude", pass_env)
    github = sorted(name for name in found if name.upper().startswith(GITHUB_ENV))
    differ = sorted(name for name in pass_env if name in wanted and found.get(name) != wanted[name])
    if github or differ:
        said = "; ".join([*(["it carries " + ", ".join(github)] if github else []),
                          *(["it lacks the deck's " + ", ".join(differ)] if differ else [])])
        raise Hold(f"Claude Code's supervisor (pid {pid}), which gives every background session its environment, "
                   f"was not started with the deck's: {said}. Run `{SUPERVISOR_RESTART}` (running sessions keep "
                   "going) and the deck starts the next one with its own")


def started(output):
    """The id `claude --bg` printed for the session it started: `backgrounded · <id> · <name>`.

    Sessions are tracked by this id, never by name: a resume that starts a copy gives the copy the
    original's name, and the original stays in the listing."""
    found = re.search(r"^backgrounded · (\S+)", output, re.MULTILINE)
    if not found:
        raise Hold(f"`claude --bg` did not say which session it started: {output.strip()[-300:]}")
    return found[1]


def launch(cwd, name, prompt, mode, model="", effort="", add_dirs=(), settings="", pass_env=()):
    """Start a background session and return its id. --bg has to be the first flag. An empty model or
    effort leaves it to Claude Code's own settings. Each of `add_dirs` is one more folder the session may
    reach (--add-dir), and `settings` a settings file it loads on top of the others (--settings). --add-dir
    takes several values, so each comes before --name, never right before the prompt. The session's
    environment is agent_env's, with `pass_env`, once check_supervisor finds Claude Code's supervisor holds it."""
    check_supervisor(pass_env)
    dirs = [arg for folder in add_dirs for arg in ("--add-dir", str(folder))]
    try:
        return started(run(["claude", "--bg", *dirs, *(["--settings", str(settings)] if settings else []),
                            "--name", name, "--permission-mode", mode,
                            *(["--model", model] if model else []), *(["--effort", effort] if effort else []), prompt],
                           cwd, env=agent_env("claude", pass_env)))
    except Hold as error:
        if BYPASS_REFUSED.search(str(error)):
            raise Hold(BYPASS_HOLD) from error
        raise


# Claude Code starts no background session in bypassPermissions until its disclaimer has been accepted once, in an
# interactive session, which its user settings then record.
BYPASS_ACCEPT = "claude --dangerously-skip-permissions"
BYPASS_SETTING = "skipDangerousModePermissionPrompt"
BYPASS_REFUSED = re.compile(r"--bg with bypassPermissions requires accepting the disclaimer")
BYPASS_HOLD = (f"Claude Code starts no background session in bypassPermissions until you accept its disclaimer once: "
               f"run `{BYPASS_ACCEPT}` in a terminal, accept it and quit, then Retry")


def bypass_accepted():
    """Whether Claude Code's user settings record that you accepted its bypassPermissions disclaimer."""
    return claude_settings().get(BYPASS_SETTING) is True


def claude_home():
    """Claude Code's own folder, where it keeps transcripts and background jobs: CLAUDE_CONFIG_DIR when
    set (agent_env passes it to the sessions the deck starts), else ~/.claude."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".claude"


def claude_model(pass_env=()):
    """The model Claude Code's user settings save (settings.json's "model"), which a session given no --model runs
    on; "" when they save none or cannot be read, and when ANTHROPIC_MODEL, which comes before them, is in the
    environment Claude is started with."""
    if agent_env("claude", pass_env).get("ANTHROPIC_MODEL"):
        return ""
    saved = claude_settings().get("model")
    return saved if isinstance(saved, str) else ""


def claude_settings():
    """Claude Code's user settings, settings.json; {} when there are none or they cannot be read."""
    try:
        found = json.loads((claude_home() / "settings.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def copilot_home():
    """The Copilot CLI's own folder, which holds its sign-in, settings and trusted folders: COPILOT_HOME
    when set, else ~/.copilot."""
    configured = os.environ.get("COPILOT_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".copilot"


def transcript_path(session_uuid):
    """A session's transcript file, or None when there is none on this machine."""
    return next((claude_home() / "projects").glob(f"*/{session_uuid}.jsonl"), None)


USAGE_KEYS = {"input": "input_tokens", "cache_write": "cache_creation_input_tokens",
              "cache_read": "cache_read_input_tokens", "output": "output_tokens"}


def usage(session_uuid):
    """The tokens a session used, per model: {model: {input, cache_write, cache_read, output}}, its
    subagents' transcripts included; None when it has no transcript on this machine. One reply is
    written as several rows under one message id, and an early row can carry a partial count, so each
    reply counts once, as its row with the most output tokens."""
    path = transcript_path(session_uuid)
    if not path:
        return None
    files = [path, *sorted((path.parent / session_uuid / "subagents").rglob("*.jsonl"))]
    replies, loose = {}, []  # message id -> (model, usage) of its fullest row; rows with no id, each once
    for file in files:
        for key, model, used in counted_replies(file):
            if not key:
                loose.append((model, used))
            elif key not in replies or tokens(used, "output_tokens") >= tokens(replies[key][1], "output_tokens"):
                replies[key] = (model, used)
    totals = {}
    for model, used in [*replies.values(), *loose]:
        counts = totals.setdefault(model, dict.fromkeys(USAGE_KEYS, 0))
        for name, field in USAGE_KEYS.items():
            counts[name] += tokens(used, field)
    return totals


def counted_replies(file):
    """(message id, model, usage) for each row of one transcript file in which a model replied and
    counted its tokens; nothing when the file cannot be read."""
    try:
        with file.open(encoding="utf-8", errors="replace") as handle:
            lines = handle.readlines()
    except OSError:
        return []
    return [reply for reply in map(counted_reply, lines) if reply]


def counted_reply(line):
    """One transcript line as (message id, model, usage) when a model wrote it with a token count; None else."""
    try:
        row = json.loads(line)
    except ValueError:
        return None
    message = row.get("message") if isinstance(row, dict) and row.get("type") == "assistant" else None
    if not isinstance(message, dict) or not isinstance(message.get("usage"), dict):
        return None
    model = message.get("model")
    if not isinstance(model, str) or not model or model == "<synthetic>":
        return None
    return message.get("id") or row.get("uuid"), model, message["usage"]


def tokens(used, field):
    """One count from a reply's usage; 0 when it is missing or not a count."""
    value = used.get(field)
    return value if type(value) is int and value > 0 else 0


def transcript_rows(session_uuid):
    """The rows of the session's transcript, skipping any that cannot be read; None when there is no
    transcript on this machine or it can't be opened, which is not the same as one with no rows."""
    path = transcript_path(session_uuid)
    return rows_of(path) if path else None


def rows_of(path):
    """The rows of one transcript file, as transcript_rows gives them; None when it can't be opened."""
    try:
        with path.open(encoding="utf-8", errors="replace") as file:
            lines = file.readlines()
    except OSError:  # removed between the lookup and the read
        return None
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


# A model's name as Claude Code takes it for --model: an alias, an id, or one with a [1m] context suffix.
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}(?:\[[A-Za-z0-9]{1,16}\])?")


def session_model(session_uuid):
    """The model of the last reply in a session's own transcript, a subagent's left out: the one it ran on when its
    turn ended, whichever of --model, ANTHROPIC_MODEL or a settings file chose it; "" when that is unknown or does
    not read as a model's name, since the deck may pass it on as an argument."""
    found = ""
    for row in (transcript_rows(session_uuid) or []) if session_uuid else []:
        message = row.get("message") if row.get("type") == "assistant" and not row.get("isSidechain") else None
        model = message.get("model") if isinstance(message, dict) else None
        if isinstance(model, str) and model and model != "<synthetic>":
            found = model
    return found if MODEL_NAME.fullmatch(found) else ""


EFFORT = re.compile(r"[a-z]{1,16}")
HELPER = re.compile(r"[A-Za-z0-9_:.-]{1,64}")
CHANGES = 10  # how many of a session's last changes of model or effort, and kinds of helper, an attempt keeps


def plain(value, shape):
    """`value` when it is text of that shape with no secret in it, else "": a session can write its own transcript."""
    return value if isinstance(value, str) and shape.fullmatch(value) and redact(value) == value else ""


def ran_on(replies):
    """What replies, (model, effort) in order, ran on: [{model, effort}], one for each change. An effort not reported is ""."""
    named = [(plain(model, MODEL_NAME), plain(effort, EFFORT)) for model, effort in replies]
    changes = [pair for pair, _ in itertools.groupby(pair for pair in named if pair[0])]
    return [{"model": model, "effort": effort} for model, effort in changes[-CHANGES:]]


def helpers_on(each):
    """What a session's helpers ran on, from (role, replies) for each: [{role, ran, sessions}], the like ones counted together."""
    found = {}
    for role, replies in each:
        if ran := ran_on(replies):
            kind = {"role": plain(role, HELPER), "ran": ran}
            found.setdefault(json.dumps(kind), kind | {"sessions": 0})["sessions"] += 1
    return list(found.values())[:CHANGES]


def session_ran(session_uuid):
    """What a session's transcripts show it ran on: {main, helpers}, its own replies apart from its helpers'. None
    when it has no transcript on this machine."""
    path = transcript_path(session_uuid)
    rows = rows_of(path) if path else None
    if rows is None:
        return None
    each = [("", replies_in(row for row in rows if row.get("isSidechain")))]
    for file in sorted((path.parent / session_uuid / "subagents").rglob("*.jsonl")):
        try:
            kind = json.loads(file.with_suffix(".meta.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            kind = None
        each.append((kind.get("agentType") if isinstance(kind, dict) else "", replies_in(rows_of(file) or [])))
    return {"main": ran_on(replies_in(row for row in rows if not row.get("isSidechain"))), "helpers": helpers_on(each)}


def replies_in(rows):
    """The (model, effort) that each reply among a transcript's rows names."""
    return [(row["message"].get("model"), row.get("effort")) for row in rows
            if row.get("type") == "assistant" and isinstance(row.get("message"), dict)]


def transcript(session_uuid):
    """The rows of the session's transcript, none when it has no transcript."""
    yield from transcript_rows(session_uuid) or []


def conversation(session_uuid):
    """The session's last words to you, and the pull requests it opened, from its transcript."""
    last, pulls = "", {}
    for row in transcript(session_uuid):
        if row.get("type") == "pr-link" and row.get("prUrl"):
            pulls[row["prUrl"]] = row.get("prNumber")
        # Claude Code writes its own "No response requested." when a resume follows an unanswered turn.
        if (row.get("type") != "assistant" or row.get("isSidechain")
                or row.get("message", {}).get("model") == "<synthetic>"):
            continue
        said = []
        for block in row.get("message", {}).get("content", []):
            if block.get("type") == "text" and block.get("text", "").strip():
                said.append(block["text"].strip())
            elif block.get("type") == "tool_use" and block.get("name") == "AskUserQuestion":
                said.append(questions(block.get("input", {}).get("questions", [])))
        if said:
            last = "\n\n".join(said)
    return last, pulls


def when(row):
    """A transcript row's time, in seconds since the epoch; 0 when it has none."""
    try:
        return datetime.fromisoformat(row["timestamp"]).timestamp()
    except (KeyError, TypeError, ValueError):
        return 0.0


# The tags Claude Code wraps around text pasted into a prompt, as the transcript keeps them.
PASTED = re.compile(r'<pasted_content(?: id="[^"]*")?>\n?|\n?</pasted_content(?: id="[^"]*")?>')


def heard(session_uuid):
    """What you told the session after its brief, and when Claude last spoke.

    Your words are the prompts you typed into it, with `claude attach` or another Claude Code
    window, and your answers to its AskUserQuestion dialogs. The first typed prompt is the deck's
    brief, so it is left out. Returns ([{"at", "text"}], the time of Claude's last row), or
    (None, 0.0) when the session has no transcript to read."""
    rows = transcript_rows(session_uuid)
    if rows is None:
        return None, 0.0
    words, asked, prompts, spoke = [], set(), 0, 0.0
    for row in rows:
        if row.get("isSidechain") or not isinstance(row.get("message"), dict):
            continue
        content = row["message"].get("content")
        blocks = content if isinstance(content, list) else []
        if row.get("type") == "assistant" and row["message"].get("model") != "<synthetic>":
            spoke = max(spoke, when(row))
            asked |= {block.get("id") for block in blocks if block.get("type") == "tool_use"
                      and block.get("name") == "AskUserQuestion"}
        elif row.get("type") == "user" and (row.get("origin") or {}).get("kind") == "human":
            prompts += 1
            text = typed(content, blocks)
            if prompts > 1 and text.strip():
                words.append({"at": when(row), "text": text.strip()})
        elif row.get("type") == "user":
            words += [{"at": when(row), "text": text} for text in answers(blocks, asked)]
    return words, spoke


def last_reply(session_id, session_uuid):
    """The reply that ended an idle session's last turn, (when, whether it asks you something); None when that turn
    may not be over: its job cannot be read, is active or has work in flight that is not a background helper (a turn
    that ends while one still runs is over), or the conversation does not end on a whole reply of Claude's. A tool call, its result, your next words and Claude Code's own (synthetic) words, such
    as a usage limit's, are each followed by more."""
    state = job_state(session_id)
    if not state or (not helpers_only(state) and (state.get("tempo") == "active" or in_flight(state))):
        return None
    row = next((row for row in reversed(transcript_rows(session_uuid) or []) if row.get("type") in ("user", "assistant")
                and not row.get("isSidechain") and isinstance(row.get("message"), dict)), None)
    if not row or row["type"] != "assistant":
        return None
    message = row["message"]
    if message.get("stop_reason") != "end_turn" or message.get("model") == "<synthetic>":
        return None
    content = message.get("content")
    return when(row), asks(typed(content, content if isinstance(content, list) else []))


def asks(words):
    """Whether words to you end on a question mark, whatever Markdown emphasis or bracket closes after it. A question
    in code, on a line marked as a block quote, or with more words after it does not count: a finished task's summary
    often holds one, as the name of what it changed, or answered. No other Markdown is read: whether an unmarked line
    carries a quote on is easy to get wrong, and a task that waits can be answered, while one collected cannot."""
    words = words.rstrip("*_~)] \n")
    return words.endswith("?") and not words.split("\n")[-1].lstrip().startswith(">")


def typed(content, blocks):
    """The text of a prompt you typed, or of a reply, from its content: a string, or text blocks."""
    text = content if isinstance(content, str) else "\n".join(
        block.get("text", "") for block in blocks if block.get("type") == "text")
    return PASTED.sub("", text)  # what you pasted is your words as much as what you typed


def answers(blocks, asked):
    """Your answers in a user row's tool results to the AskUserQuestion calls whose ids are in `asked`. A result marked as
    an error holds no answer: its words are Claude Code's own, as when it refuses the question."""
    found = []
    for block in blocks:
        if block.get("type") == "tool_result" and block.get("tool_use_id") in asked and not block.get("is_error"):
            text = block.get("content")
            if isinstance(text, list):
                text = "\n".join(item.get("text", "") for item in text if isinstance(item, dict))
            if isinstance(text, str) and text.strip():
                found.append(text.strip())
    return found


def questions(items, previews=True):
    """AskUserQuestion's questions as the dashboard shows them: each question, its options under it, and
    the shape a choice leads to (the lines below the first of its description, and its preview) indented under that
    option. A question that carries a shape of its own, or options that do, gets a blank line before each option, so an
    option never reads as one more line of the shape above it. previews=False leaves the options' shapes out, for the
    sidebar's card, which keeps only the end of what it is given."""
    def option(item):
        said, *shape = str(item.get("description") or "").splitlines() or [""]
        if isinstance(item.get("preview"), str):
            shape += item["preview"].splitlines()
        return f"  - {item.get('label')}: {said}" + "".join(f"\n      {line}" for line in shape if previews)

    def shown(question):
        text, options = question.get("question", ""), [option(item) for item in question.get("options", [])]
        gap = "\n\n" if "\n" in text or any("\n" in item for item in options) else "\n"
        return text + "".join(f"{gap}{item}" for item in options)

    return "\n\n".join(map(shown, items))


def job_state(session_id):
    """A background session's job state, <Claude's folder>/jobs/<id>/state.json; {} when it can't be read."""
    try:
        state = json.loads((claude_home() / "jobs" / session_id / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def in_flight(state):
    """Whether a job state names background work still running or queued, or names it in a way the deck cannot read."""
    pending = state.get("inFlight")
    return pending is not None and (not isinstance(pending, dict) or bool(pending.get("tasks") or pending.get("queued")))


def helpers_only(state):
    """Whether all the background work a job state names is helpers: subagents, with nothing queued for the session."""
    pending = state.get("inFlight")
    if not isinstance(pending, dict) or pending.get("queued"):
        return False
    kinds = pending.get("kinds")
    return isinstance(kinds, list) and bool(kinds) and all(kind == "local_agent" for kind in kinds)


def idle_job(state, sessions, cwd, task_id):
    """A finished turn can still have background work queued. Leave those files for the worker."""
    if not isinstance(state, dict) or state.get("state") not in ("done", "stopped"):
        return False
    if in_flight(state):
        return False
    return (state.get("sessionId") in sessions and state.get("cwd") == str(cwd)
            and re.fullmatch(rf"deck-{task_id}-[0-9]+", str(state.get("name"))) is not None)


def clean_jobs(home, sessions, cwd, task_id):
    """Earlier rounds keep their transcript UUIDs, not the short job ids. Match those UUIDs in the
    job records and remove only the temporary directory alongside each matching record.

    Yields each job tried as it is done, (its name, None), or the OSError that left files behind in place of None:
    a removal cut short has still said what it removed."""
    try:
        with system.held_folder(home / "jobs") as jobs:
            for name in system.names_in(jobs):
                if not re.fullmatch("[0-9a-f]{8}", name):
                    continue
                try:
                    with system.held_folder(name, dir_fd=jobs) as job:
                        raw = system.plain_file("state.json", 1024 * 1024, job)
                        if raw and idle_job(json.loads(raw), sessions, cwd, task_id):
                            yield name, removed_tmp(job)
                except (OSError, ValueError, RecursionError):
                    continue  # An unreadable job must not prevent cleaning the others.
    except OSError:
        return  # Claude Code may already have removed the jobs.


def removed_tmp(job):
    """Remove the temporary directory of the job open as `job`: None, or the OSError that stopped it. A job that
    has none is done."""
    try:
        system.remove_job_tmp(job)
    except FileNotFoundError:
        return None
    except OSError as error:
        return error
    return None


def waiting_on(session_id, previews=True):
    """What a waiting session is asking, from its background job's state.

    An open AskUserQuestion is not in the transcript: Claude Code writes the call there only once it
    is answered, and drops it if the session is stopped first. The job state holds the open dialog."""
    state = job_state(session_id)
    block = state.get("block") if isinstance(state.get("block"), dict) else {}
    if block.get("questions"):
        return questions(block["questions"], previews)
    return state.get("needs") if isinstance(state.get("needs"), str) else ""


LIMIT_HIT = re.compile(r"(?i)\bhit your\b.{0,40}\blimit\b")


def rate_limited(session_id):
    """The usage-limit message a blocked session stopped on, such as "You've hit your 5-hour limit ·
    resets 5:30pm (UTC)", or "" when it is blocked on anything else.

    Claude Code marks such a session `blocked`, as it does one with a question for you, and does not
    retry it by itself once the limit resets. A session with an open question or a summary of what it
    needs is waiting on you, whatever its detail says."""
    state = job_state(session_id)
    block = state.get("block") if isinstance(state.get("block"), dict) else {}
    if state.get("state") != "blocked" or state.get("needs") or block.get("questions"):
        return ""
    detail = state.get("detail")
    return detail if isinstance(detail, str) and LIMIT_HIT.search(detail) else ""


def has_room(limits, since, now=None):
    """Whether Claude's usage windows have room again for a session rate limited at `since`: a reading
    taken after that, with at least one window in it, in which no window is used up unless its reset has
    already passed. A reading that lacks a window says nothing about that window: a subscription with no
    five-hour limit reports only its weekly ones, and those alone decide."""
    now = time.time() if now is None else now
    if limits["stale"] or (limits["read_at"] or 0) <= since or not limits["limits"]:
        return False
    return all(row["used"] < 100 or (row["resets"] and row["resets"] <= now) for row in limits["limits"])


class Copied(Hold):
    """A wake started a copy of the session under a new id, and the copy could not be stopped."""

    def __init__(self, message, copy):
        super().__init__(message)
        self.copy = copy


def wake(cwd, session_uuid, session_id, words="continue", pass_env=()):
    """Send `words` to a background session as its next turn, under its own id.

    Claude Code has no command that writes to a running background session, so it is stopped and then
    resumed with no flags: that wakes it under the same id with its saved name, permission mode and
    model. A resume with any flag, or of a session still running, starts a copy under a new id, which
    the deck could not follow. One that starts anyway has already been told `words` in the worktree, so
    it is stopped at once and the wake is a Hold; if it can't be stopped, Copied names it for later.
    check_supervisor comes first, so a supervisor that would hand the session a GitHub token stops nothing."""
    check_supervisor(pass_env)
    stop(session_id, pass_env)
    output = run(["claude", "--bg", "--resume", session_uuid, words], cwd, env=agent_env("claude", pass_env))
    found = re.search(r"^(?:backgrounded · |note: woke session )(\S+)", output, re.MULTILINE)
    if not found:
        raise Hold(f"`claude --bg --resume` did not say which session it woke: {output.strip()[-300:]}")
    if found[1] != session_id:
        try:
            stop(found[1], pass_env)
        except Hold as error:
            raise Copied(f"Waking session {session_id} started a copy, {found[1]}, that could not be stopped: "
                         f"{error}. Retry and Reject stop it first", found[1]) from error
        raise Hold(f"Waking session {session_id} started a copy, {found[1]}, which the deck stopped")


def stop(session_id, pass_env=()):
    run(["claude", "stop", session_id], env=agent_env("claude", pass_env))


def logs(session_id, pass_env=()):
    return run(["claude", "logs", session_id], env=agent_env("claude", pass_env))


# Codex review

def scrubbed(value):
    """A JSON value with every string in it redacted, the keys of its objects too. Keys that redaction makes the
    same are numbered, so no value is lost."""
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [scrubbed(item) for item in value]
    if isinstance(value, dict):
        found, times = {}, Counter()
        for key, item in value.items():
            name = plain = redact(key)
            while name in found:
                times[plain] += 1
                name = f"{plain} ({times[plain] + 1})"
            found[name] = scrubbed(item)
        return found
    return value


def start_review(cwd, result, prompt, model, effort="", timeout=1800, pass_env=()):
    """Run Codex in a thread, for at most `timeout` seconds. It leaves `result`, or a .error file beside it."""
    # Codex creates its output file when it starts. It writes beside `result`, and only once it has
    # finished is that read, checked against the schema and redacted (Codex quotes the change it read,
    # secrets and all) into `result`, mode 0600. Its own file is removed whatever happens, so Codex's raw
    # words never stay on disk, and a review cut short by a deck restart leaves no `result`: the deck
    # runs it again instead of reading an empty file.
    partial = result.with_suffix(".partial")
    partial.unlink(missing_ok=True)
    # The user config is ignored, so model and reasoning effort travel on the command line. No one is there to
    # approve a command, so Codex is told to ask for none, and stays in its read-only sandbox.
    args = ["codex", "exec", "--ignore-user-config", "--ignore-rules", "-s", "read-only", "-c", 'approval_policy="never"',
            "--ephemeral", "--output-schema", SCHEMA, "-o", partial, *(["-m", model] if model else []),
            *(["-c", f"model_reasoning_effort={json.dumps(effort)}"] if effort else []), prompt]

    def work():
        try:
            run(args, cwd, timeout=timeout, env=agent_env("codex", pass_env))
            if not partial.exists() or not partial.stat().st_size:
                raise Hold("Codex finished without writing its findings")
            return read_review(partial)
        finally:
            partial.unlink(missing_ok=True)

    review_in_thread(result, work)


def note_ran(result, ran):
    """Keep what a review ran on, {main, helpers}, in a .ran file beside `result`. One that cannot be written is left
    out: the review goes on without it."""
    with contextlib.suppress(OSError):
        result.with_suffix(".ran").write_text(json.dumps(ran), encoding="utf-8")


def review_in_thread(result, work):
    """Run `work` in a thread named for `result`. The findings it returns are redacted into `result`, mode
    0600; what it raises goes to a .error file beside it, unless the deck is stopping or stopped the review (stop_run)."""
    result.with_suffix(".ran").unlink(missing_ok=True)  # an earlier attempt's is no evidence of this one
    during = Run()

    def run_it():
        REVIEW.during = during
        try:
            review = scrubbed(work())
            temp = result.with_suffix(".tmp")
            with os.fdopen(system.open_no_follow(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "w",
                           encoding="utf-8") as file:
                json.dump(review, file, indent=1)
            with CHILDREN_LOCK:  # so stop_run either finds the run and there are no findings, or finds none and there are
                if not during.stopped:
                    temp.replace(result)
                    RUNS.pop(str(result), None)
        except (Hold, Stopping, OSError) as error:
            if not (STOPPING.is_set() or during.stopped):
                result.with_suffix(".error").write_text(redact(str(error)), encoding="utf-8")
        finally:
            REVIEW.during = None

    run_in_thread(result, during, run_it)


# The test command runs code the session wrote, so it gets only what a build needs, and runs in a
# macOS sandbox: no network beyond this machine, writes only to the worktree and a fresh temporary
# folder, and no reading of file contents under your home folder except the project, the toolchains
# below and PATH entries. Credentials and the deck's own state stay unreadable even inside those.
TEST_BASE = ("PATH", "HOME", "USER", "LANG")
TEST_ENV = {key: os.environ[key] for key in TEST_BASE if key in os.environ}
TEST_OWN = (*TEST_BASE, "TMPDIR", "XDG_CACHE_HOME", "DECK_OUT")  # the names only the deck sets for such a run
OUT_FILES, OUT_BYTES = 20, 5_000_000  # what the deck reads of the files a command leaves in its output folder
TOOLCHAINS = [".gitconfig", ".gitignore_global", ".config/git", ".pyenv", ".local", ".cache", "Library/Caches",
              ".nvm", ".npm", ".volta", ".bun", ".deno", "Library/pnpm", ".pnpm-store", ".cargo", ".rustup", "go",
              ".gradle", ".m2", ".sdkman", ".asdf"]
# Always unreadable, including credential files that sit inside the toolchain folders opened above.
SECRETS = [".ssh", ".config/gh", ".codex", ".claude", ".copilot", ".aws", ".azure", ".kube", ".docker", ".gnupg",
           ".netrc", "Library/Keychains", ".config/gcloud", ".git-credentials", ".config/git/credentials",
           ".cargo/credentials", ".cargo/credentials.toml", ".gradle/gradle.properties", ".m2/settings.xml",
           ".m2/settings-security.xml", ".local/share/keyrings", ".local/share/gh", ".npmrc", ".pypirc",
           ".config/pip", ".pyenv/.pyenv-credentials"]


def sandbox_profile(writable, readable=(), network=False):
    """Later rules win. Each layer narrows or reopens the one before it. `network` lifts only the
    network rules, for a prepare step that fetches packages; the file rules stay."""
    def quote(path):
        return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'

    def paths(items):
        return " ".join(f"(subpath {quote(Path(item).expanduser().resolve())})" for item in items)

    from . import config
    home = Path.home().resolve()
    on_path = [entry for entry in os.environ.get("PATH", "").split(":")
               if entry and Path(entry).expanduser().resolve().is_relative_to(home)]
    opened = [*writable, *readable, *on_path, *(home / name for name in TOOLCHAINS)]
    hidden = [home / name for name in SECRETS] + [claude_home(), copilot_home(), config.HOME]  # these may be moved
    return "\n".join([
        "(version 1)", "(allow default)",
        *([] if network else [
            "(deny network*)",
            # A "local ip" rule on its own also matches outbound internet connections.
            '(allow network-bind network-inbound (local ip "localhost:*"))',
            '(allow network-outbound (remote ip "localhost:*"))',
            f"(allow network-bind network-inbound (local unix-socket {paths(writable)}))",
            f"(allow network-outbound (remote unix-socket {paths(writable)}))"]),
        "(deny file-write*)",
        f'(allow file-write* {paths(writable)} (literal "/dev/null") (literal "/dev/tty") (regex #"^/dev/fd/"))',
        f"(deny file-read-data (subpath {quote(home)}))",
        f"(allow file-read-data {paths(opened)})",
        # A later file-read* deny does not override the file-read-data allow above, so the same
        # operation is denied again.
        f"(deny file-read* {paths(hidden)})",
        f"(deny file-read-data {paths(hidden)})",
        "(deny process-exec " + " ".join(f"(literal {quote(p)})" for p in system.BLOCKED_PROGRAMS) + ")",
        "(deny mach-lookup " + " ".join(f"(global-name {quote(s)})" for s in system.BLOCKED_SERVICES) + ")",
    ])


def refuse_own(env):
    """A Hold when `env`, extra variables for a run, names one the deck sets itself. Windows reads a name in any case."""
    for name in env:
        if name.upper() in TEST_OWN:
            raise Hold(f"The deck sets {name} itself for a command it runs in the test sandbox: give it another name")


def out_of_reach(folder, cwd):
    """The real path of `folder`, where the deck keeps what a command that writes to `cwd` must not change; a Hold
    when it is in there. Folders are compared as the system knows them, not by how their paths are spelled."""
    kept = Path(folder).resolve()
    if any(parent.samefile(cwd) for parent in (kept, *kept.parents)):
        raise Hold(f"The deck reads no output files of a command by way of {kept}, which the command could write to")
    return kept


@contextlib.contextmanager
def scratch_folder(above):
    """A fresh temporary folder for a run, in `above` or the system's own for None: its path, and it held open (see
    system.held_folder). The sandbox lets the run rename even that folder and put a link at its path. The link is
    not followed when the folder is removed, and no failure to remove it costs the run its result."""
    scratch = tempfile.TemporaryDirectory(prefix="deck-tests-", dir=above, ignore_cleanup_errors=True)
    try:
        with system.held_folder(scratch.name) as held:
            yield scratch.name, held
    finally:
        with contextlib.suppress(OSError):  # on Windows a file the command's child has not let go yet is waited for
            system.remove_tree(scratch.name)
        scratch.cleanup()  # what remove_tree could not remove; a folder already gone is no error


def gathered(folder, held, gather, kept):
    """What `gather` makes of the plain files a command left in `folder`, in the folder `held` open above it, and
    what was left out, for the run's result; or the `problem` that kept them from being read.

    `gather` gets a copy of those files in a new folder in `kept`, where the sandbox does not let the command write
    (see out_of_reach), so something the command left running cannot put a link in a file's place before it is
    read. What it returns can quote the code under test, so it is redacted, as are the names."""
    try:
        files, left = system.plain_files(folder, held, OUT_FILES, OUT_BYTES)
        with tempfile.TemporaryDirectory(prefix="deck-out-", dir=kept) as copy:
            for name, held in files.items():
                (Path(copy) / name).write_bytes(held)
            found = json.loads(json.dumps(gather(Path(copy))))  # as the result will hold it: scrubbed reads no tuple
        return {"gathered": scrubbed(found),
                "left_out": {"count": len(left), "names": [redact(name) for name in left]}}
    except Exception as error:  # noqa: BLE001 -- the command's files can fail it in any way, and a run with no result starts again
        return {"problem": f"Could not read what the command wrote to its output folder: {error!r}"}


def run_sandboxed(line, cwd, env, rules, timeout, began, during):
    """The exit code and output of one command line of the Run `during`, which `began` then and has `timeout` seconds in
    all, under the sandbox profile `rules`. The code is None for one that could not start, or was stopped."""
    left = max(1, timeout - (time.monotonic() - began))
    try:
        done = spawn(system.sandboxed(rules, shlex.split(line)), cwd, left, env, during,
                     text=True, encoding="utf-8", errors="replace")
        return done.returncode, done.stdout + done.stderr
    except subprocess.TimeoutExpired as error:
        return None, f"{error.stdout or ''}{error.stderr or ''}\nStopped after {timeout} seconds."
    except (OSError, ValueError) as error:
        return None, f"Could not run `{line}`: {error}"
    except Stopping as error:
        return None, str(error)


# What a command prints when it could not look up a host or fetch a package. uv puts the address in backticks after its
# words; without them "Failed to fetch" is what a browser says of any request, which a test of a page may print.
NO_NETWORK = re.compile(r"ENOTFOUND|EAI_AGAIN|Could not resolve host|Failed to fetch(?=: `)")


def time_left(began, timeout, during):
    """Whether the Run `during`, which `began` then and has `timeout` seconds in all, may start another command."""
    return time.monotonic() - began < timeout and not (STOPPING.is_set() or during.stopped)


def run_prepare(prepare, attempt, again, what):
    """The exit code, output and number of attempts of the command line `prepare`, which `attempt` runs. One that fails, or cannot start,
    runs once more, as either can happen in passing, while `again` says that the run has time left and was not stopped."""
    code, output = attempt()
    attempts = 1
    if code != 0 and again():
        earlier = output
        code, output = attempt()
        attempts = 2
        if code == 0:
            output = earlier + output
    if code != 0:
        output = f"`{prepare}` failed before {what} ran (exit code {code}).\n{output}"
    return code, output, attempts


def start_tests(cwd, command, result, readable=(), timeout=1200, prepare="", env=None, gather=None, what="the tests"):
    """Run the project's test command, or another that the result calls `what`, in a thread. It leaves `result` as JSON.

    `prepare` runs first, in the same sandbox with the network open, so it can fetch locked
    packages. Both share one fresh cache folder (XDG_CACHE_HOME), so nothing it fetches is
    written outside the worktree and that folder, and the tests can then run offline.

    The result's `failed` says which of the two failed, "prepare" or "command", or is empty, and `attempts` how often
    `prepare` ran. `network` is the known text of
    a failed name lookup or package fetch (NO_NETWORK) in the output of a `command` that failed, or empty. That output is
    written by the code under test, so it may stop work from going on, and never counts for the change.

    `env` holds extra variables for both; a Hold refuses one the deck sets itself. With `gather`, DECK_OUT
    names an empty folder, and once the command ends `gather` is called with a folder that holds the plain
    files it left there (see gathered); what it returns, which JSON must be able to hold, is the result's
    `gathered`. That folder is made beside `result`, and a Hold refuses a `result`, or a temporary folder, that
    is in the worktree."""
    extra = dict(env or {})
    refuse_own(extra)
    kept, above = (out_of_reach(folder, cwd) for folder in (result.parent, tempfile.gettempdir())) if gather else (None, None)
    during = Run()

    def work():
        began = time.monotonic()
        with scratch_folder(above) as (scratch, held):
            variables = TEST_ENV | extra | {"TMPDIR": scratch + "/"}
            if prepare:
                variables["XDG_CACHE_HOME"] = str(Path(scratch) / "cache")
            out, handed = Path(scratch) / "out", {}
            if gather:
                out.mkdir()
                variables["DECK_OUT"] = str(out)
            # Both are worked out before either command runs: the first could put a link where the rules let it
            # write, and rules worked out after that would let the second write where the link leads.
            online, offline = (sandbox_profile([cwd, scratch], readable, network) for network in (True, False))
            def attempt(line, rules):
                return run_sandboxed(line, cwd, variables, rules, timeout, began, during)
            code, output, attempts = run_prepare(prepare, lambda: attempt(prepare, online),
                                                 lambda: time_left(began, timeout, during), what) if prepare else (0, "", 0)
            failed, network = "" if code == 0 else "prepare", None
            if code == 0:
                code, ran = attempt(command, offline)
                output += ran
                network = NO_NETWORK.search(ran) if code != 0 else None
                if gather and not STOPPING.is_set():
                    handed = gathered(out, held, gather, kept)
                    if "problem" in handed:
                        code, output = None, f"{output}\n{handed.pop('problem')}"
                failed = "" if code == 0 else "command"
        if STOPPING.is_set() or during.stopped:
            return  # cut short by a stop, not a result: a deck that stopped runs the tests again after it starts
        temp = result.with_suffix(".tmp")
        # The output is the project's own, and can print what the code under test read: redacted.
        temp.write_text(json.dumps({"command": command, "passed": code == 0, "code": code, "failed": failed, "prepare": prepare,
                                    "attempts": attempts, "network": network[0] if network else "",
                                    "seconds": round(time.monotonic() - began), "output": redact(output)[-50_000:]} | handed),
                        encoding="utf-8")
        with CHILDREN_LOCK:  # so stop_run either finds the run and there is no result, or finds none and there is one
            if not during.stopped:
                temp.replace(result)
                RUNS.pop(str(result), None)

    run_in_thread(result, during, work)


def run_in_thread(result, during, work):
    """Run `work`, which carries out the Run `during`, in a thread named for `result`, where stop_run finds it."""
    def run_it():
        try:
            work()
        finally:
            with CHILDREN_LOCK:
                if RUNS.get(str(result)) is during:
                    del RUNS[str(result)]
                for release in during.releases:  # the run is out of stop_run's reach, or it has ended what it found
                    release()

    with CHILDREN_LOCK:
        RUNS[str(result)] = during
    threading.Thread(target=run_it, daemon=True, name=str(result)).start()


def running(result):
    """Whether a Codex review or test run that writes `result` is still going."""
    return any(thread.name == str(result) for thread in threading.enumerate())


def read_review(result):
    """The findings, once they match the schema and agree with their own verdict."""
    try:
        review = json.loads(result.read_text(encoding="utf-8"))
    except ValueError as error:
        raise Hold("The review's findings are not valid JSON") from error
    problem = review_problem(review)
    if problem:
        raise Hold(f"The review's findings {problem}")
    return review


def matches(value, spec):
    """Whether a parsed JSON value is of a schema, in the few words the deck's own schemas use: every property an
    object names is required, and it has no other."""
    kinds = {"string": str, "integer": int, "boolean": bool, "null": type(None), "array": list, "object": dict}
    types = spec["type"] if isinstance(spec["type"], list) else [spec["type"]]
    if type(value) not in [kinds[kind] for kind in types] or ("enum" in spec and value not in spec["enum"]):
        return False
    if isinstance(value, dict):
        return set(value) == set(spec["required"]) and all(
            matches(item, spec["properties"][key]) for key, item in value.items())
    return in_bounds(value, spec) and (not isinstance(value, list) or all(matches(item, spec["items"]) for item in value))


def in_bounds(value, spec):
    """Whether a text's length, a list's length or a whole number is within what its schema allows, where it says."""
    if type(value) not in (str, list, int):
        return True
    least, most = {str: ("minLength", "maxLength"), list: ("minItems", "maxItems"), int: ("minimum", "maximum")}[type(value)]
    size = value if isinstance(value, int) else len(value)
    return spec.get(least, size) <= size <= spec.get(most, size)


def review_problem(review):
    """Why a parsed review is not one the deck takes: "do not match the schema" or "disagree with its
    verdict"; empty when it is."""
    if not matches(review, json.loads(SCHEMA.read_text(encoding="utf-8"))):
        return "do not match the schema"
    serious = any(finding["severity"] in ("critical", "warning") for finding in review["findings"])
    return "disagree with its verdict" if serious != (review["verdict"] == "REVISE") else ""


# Subscription quota

NIGHT = (20 * 60, 8 * 60)  # config's night, "20:00-08:00", as minutes after midnight


def at_night(now, night):
    """Whether `now` falls in the night, (start, end) minutes after midnight; never when night is None."""
    if not night:
        return False
    minute, (start, end) = now.hour * 60 + now.minute, night
    return start <= minute < end if start < end else minute >= start or minute < end


def morning(now, night):
    """The next time the night ends, after `now`."""
    end = now.replace(hour=night[1] // 60, minute=night[1] % 60, second=0, microsecond=0)
    return end if end > now else end + timedelta(days=1)


def clock(minutes):
    return f"{minutes // 60:02d}:{minutes % 60:02d}"


def quota(now, limits, cap, night=NIGHT):
    """One row per subscription window (kind, percent used, the percent new work stops at, and
    when it resets), and the reason new work should wait, if it should."""
    rows = limits["limits"]
    # The weekly window is always reported. A subscription without a 5-hour limit has no session row at
    # all, so a report without one has nothing to wait for there.
    if "weekly_all" not in {row["kind"] for row in rows}:
        raise Hold("Claude usage report lacks its weekly window")
    if limits["extra_usage"]["is_enabled"] is not False:
        raise Hold("Claude extra-usage credits are enabled or unknown")
    report, full = [], None
    for row in rows:
        used = row["percent"]
        # A window nobody has used yet has no reset time.
        unused = row["resets_at"] is None and row.get("is_active") is False and used == 0
        end = None if unused else datetime.fromisoformat(row["resets_at"])
        if (end is not None and end <= now) or type(used) not in (float, int) or not 0 <= used <= 100:
            raise Hold("Stale or invalid Claude usage window")
        limit = window_limit(now, end, cap, night)
        report.append({"kind": row["kind"], "used": used, "limit": limit,
                       "resets": end.astimezone(now.tzinfo).strftime("%a %H:%M") if end else ""})
        if used >= limit and not full:
            full = f"{row['kind']} window at {used}% used; new work waits at {limit}%"
            if end:
                resets = end.astimezone(now.tzinfo)
                full += f" until it resets {resets:%a %H:%M}"
                if night and limit == cap and not at_night(now, night) and end <= morning(now, night):
                    full += (f", or from {clock(night[0])}, because it resets before {clock(night[1])} "
                             "and may then be used up")
    return report, full


def window_limit(now, end, cap, night=NIGHT):
    """The percent new work stops at in a window that ends at `end`: `cap`, except at night, when a
    window that resets before the night ends can be used up, since nothing is left to protect."""
    return 100 if at_night(now, night) and end and end <= morning(now, night) else cap


WINDOW_NAMES = {"five_hour": "5h", "seven_day": "7d"}


def window_name(kind, model=None):
    """5h, 7d, or 7d and the model a scoped window counts."""
    if kind.startswith("seven_day_"):
        return f"7d {model or kind.removeprefix('seven_day_').replace('_', ' ').title()}"
    return WINDOW_NAMES.get(kind, kind.replace("_", " "))


def claude_kind(row):
    """The normalized kind of one /usage window, and the model it is scoped to: session is five_hour,
    weekly_all seven_day, and weekly_scoped (or an older weekly_<model>) seven_day_<model>."""
    kind = row.get("kind")
    if kind == "session":
        return "five_hour", None
    if kind == "weekly_all":
        return "seven_day", None
    scope = row.get("scope") if isinstance(row.get("scope"), dict) else {}
    model = (scope.get("model") or {}).get("display_name") if isinstance(scope.get("model"), dict) else None
    if not model and isinstance(kind, str) and kind.startswith("weekly_") and kind != "weekly_scoped":
        model = kind.removeprefix("weekly_").title()
    slug = re.sub(r"[^a-z0-9]+", "_", str(model or "").lower()).strip("_")
    return (f"seven_day_{slug}", model) if slug else (None, None)


def claude_limits(report, cap, now, night=NIGHT):
    """The /usage windows as the extension shows them: {source, kind, model, used, limit, resets},
    with `resets` in epoch seconds. Unlike quota() it refuses nothing, so the windows show even while
    new work waits; a row it cannot read is left out."""
    rows = []
    for row in ((report or {}).get("rate_limits") or {}).get("limits") or []:
        if not isinstance(row, dict):
            continue
        kind, model = claude_kind(row)
        used = row.get("percent")
        if not kind or type(used) not in (float, int) or not 0 <= used <= 100:
            continue
        try:
            end = datetime.fromisoformat(row["resets_at"]) if row.get("resets_at") else None
        except (TypeError, ValueError):
            continue
        if end is not None and end.utcoffset() is None:
            continue  # a reset time with no zone cannot be compared with now
        rows.append({"source": "claude", "kind": kind, "model": model, "name": window_name(kind, model), "used": used,
                     "limit": window_limit(now, end, cap, night), "resets": end.timestamp() if end else None})
    return rows


_admission: dict[str, Any] = {"at": 0, "windows": [], "hold": "Quota not read yet", "limits": [], "read_at": None, "stale": True}
ADMISSION_LOCK = threading.Lock()  # the loop and the limits loop both read it; one /usage probe at a time


def judge(report, cap, night, now):
    """What a fresh /usage report allows under a policy (cap, night): its windows, the hold and the limits."""
    try:
        windows, hold = quota(now, report["rate_limits"], cap, night)
    except Hold as error:
        windows, hold = [], str(error)
    except (ValueError, TypeError, KeyError, IndexError, AttributeError):
        windows, hold = [], "Claude usage report unavailable"
    try:
        limits = claude_limits(report, cap, now, night)
    except (ValueError, TypeError, KeyError, AttributeError):
        limits = []
    return windows, hold, limits


def admission(cap, max_age=300, night=NIGHT, pass_env=()):
    """The last quota reading, refreshed when older than `max_age` seconds. The probe gets the environment
    a session does, `pass_env` and all, so it reaches Claude through the same proxy. `limits` keeps the last
    windows read, marked stale when the newest probe could not read fresh ones. A reading still fresh
    enough is judged again when the policy (stop_at_percent, night) changed since: a reload of the
    settings takes effect on the next pass, not after the reading ages out."""
    with ADMISSION_LOCK:
        if time.time() - _admission["at"] <= max_age:
            if _admission.get("policy", (cap, night)) != (cap, night):
                if _admission.get("report"):
                    windows, hold, limits = judge(_admission["report"], cap, night, datetime.now().astimezone())
                    _admission.update(windows=windows, hold=hold, **({"limits": limits} if limits else {}))
                _admission["policy"] = (cap, night)
            return _admission
        now, report, fresh = datetime.now().astimezone(), None, False
        try:
            raw = run(USAGE, env=agent_env("claude", pass_env))
            events = [json.loads(line) for line in raw.splitlines()]
            report = next((event["usage_report"] for event in events
                           if isinstance(event, dict) and event.get("usage_report")), None)
            if "last-known" in raw.lower() or events[-1].get("is_error") is not False:
                raise Hold("Fresh Claude usage unavailable")
            fresh = True
            # No report at all lands in the KeyError below: "Claude usage report unavailable".
            windows, hold = quota(now, (report or {})["rate_limits"], cap, night)
        except Hold as error:
            windows, hold = [], str(error)
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError):
            windows, hold = [], "Claude usage report unavailable"
        try:
            limits = claude_limits(report, cap, now, night) if isinstance(report, dict) else []
        except (ValueError, TypeError, KeyError, AttributeError):
            limits = []
        if limits and fresh:
            _admission.update(limits=limits, read_at=time.time(), stale=False)
        elif limits and not _admission["limits"]:
            _admission.update(limits=limits, stale=True)  # Claude's last-known reading beats none
        else:
            _admission["stale"] = True
        _admission.update(at=time.time(), windows=windows, hold=hold, policy=(cap, night),
                          report=report if fresh and isinstance(report, dict) else None)
        return _admission


def claude_hold(cap, night, max_age):
    """Why a review on Claude waits, as the loop admits a new session: the last admission() reading's hold, or
    that reading being over `max_age` seconds old or judged under another (cap, night). Reads nothing: while
    a review waits, the limits loop reads often and judges the reading again under the policy in force."""
    if _admission["at"] and time.time() - _admission["at"] > max_age:
        return (f"Claude usage was last read {int((time.time() - _admission['at']) // 60)} minutes ago: "
                "the review starts on a fresh reading")
    if _admission["at"] and _admission.get("policy") != (cap, night):
        return f"Claude usage is judged at stop_at_percent {cap} on the next reading: the review starts then"
    return _admission["hold"]


# Codex's usage windows. Codex writes each reading into its session log (a rollout) as a token_count
# event; with no recent one, `codex app-server` is asked.

CODEX_STALE = 30 * 60  # a reading older than this is stale, and the app server is asked
ROLLOUT_TAIL = 256 * 1024
_codex: dict[str, Any] = {"at": 0, "windows": [], "read_at": None, "stale": True, "via": "", "error": ""}
CODEX_LOCK = threading.Lock()


def codex_home():
    return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")


def codex_window(hint, window, read_at):
    """One window from a rollout (snake_case: resets_at, or resets_in_seconds in older Codex versions)
    or from the app server (camelCase). Its kind follows its length, or else its place (`hint`)."""
    if not isinstance(window, dict):
        return None
    used = window.get("used_percent", window.get("usedPercent"))
    minutes = window.get("window_minutes", window.get("windowDurationMins"))
    resets = window.get("resets_at", window.get("resetsAt"))
    if resets is None and type(window.get("resets_in_seconds")) in (int, float):
        resets = read_at + window["resets_in_seconds"]
    if type(used) not in (int, float) or not 0 <= used <= 100:
        return None
    kind = hint if type(minutes) not in (int, float) else "five_hour" if minutes <= 24 * 60 else "seven_day"
    return {"source": "codex", "kind": kind, "model": None, "name": window_name(kind), "used": used,
            "resets": float(resets) if type(resets) in (int, float) else None}


def codex_windows(snapshot, read_at):
    """primary and secondary, as five_hour and seven_day."""
    rows, kinds = [], set()
    if isinstance(snapshot, dict):
        for key, hint in (("primary", "five_hour"), ("secondary", "seven_day")):
            row = codex_window(hint, snapshot.get(key), read_at)
            if row and row["kind"] not in kinds:
                kinds.add(row["kind"])
                rows.append(row)
    return rows


def rollout_reading(path):
    """The last rate-limit reading in one rollout's last ROLLOUT_TAIL bytes: (read at, windows) or None."""
    with path.open("rb") as file:
        size = file.seek(0, os.SEEK_END)
        file.seek(max(0, size - ROLLOUT_TAIL))
        lines = file.read().split(b"\n")
    if size > ROLLOUT_TAIL:
        lines = lines[1:]  # starts mid-line
    for line in reversed(lines):
        try:
            row = json.loads(line)
        except ValueError:
            continue
        payload = row.get("payload") if isinstance(row, dict) else None
        if not isinstance(payload, dict) or payload.get("type") != "token_count":
            continue
        limits = payload.get("rate_limits")
        if not isinstance(limits, dict) or limits.get("limit_id") not in (None, "codex"):
            continue
        try:
            read_at = datetime.fromisoformat(row["timestamp"]).timestamp()
        except (KeyError, TypeError, ValueError):
            read_at = path.stat().st_mtime
        windows = codex_windows(limits, read_at)
        if windows:
            return read_at, windows
    return None


def rollout_limits(home=None, now=None, days=3, files=5):
    """The newest reading, by the time it was read, in the `files` most recently written rollouts of the
    last `days` days, or None. A file's mtime moves with any event, so a newer file can hold an older
    reading; a file last written before the best reading so far cannot hold a newer one."""
    root, now = (home or codex_home()) / "sessions", now or time.time()
    found = []
    for back in range(days):
        day = datetime.fromtimestamp(now - back * 86400).astimezone()  # Codex files its sessions by local date
        for path in (root / f"{day:%Y}" / f"{day:%m}" / f"{day:%d}").glob("rollout-*.jsonl"):
            with contextlib.suppress(OSError):
                found.append((path.stat().st_mtime, path))
    best = None
    for mtime, path in sorted(found, reverse=True)[:files]:
        if best and mtime < best[0]:
            break
        try:
            reading = rollout_reading(path)
        except OSError:
            continue
        if reading and (best is None or reading[0] > best[0]):
            best = reading
    return best


def app_server_limits(timeout=15, pass_env=()):
    """Codex's windows from `codex app-server`, over JSON-RPC on stdio: initialize, the initialized
    notification, then account/rateLimits/read (as `codex app-server generate-ts` describes them,
    codex-cli 0.171). Returns the read's result."""
    with CHILDREN_LOCK:
        if STOPPING.is_set():
            raise Stopping("The deck is stopping")
        child = system.start_group(system.startable(["codex", "app-server"]), cwd=tempfile.gettempdir(), stdin=subprocess.PIPE,
                                   stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=agent_env("codex", pass_env))
        CHILDREN[child] = time.time()
        list_children()

    stdin, stdout = cast("IO[bytes]", child.stdin), cast("IO[bytes]", child.stdout)  # both PIPE above, never None

    def send(message):
        stdin.write((json.dumps(message) + "\n").encode())
        stdin.flush()

    try:
        send({"id": 1, "method": "initialize",
              "params": {"clientInfo": {"name": "finkydeck", "title": "FinkyDeck", "version": "1"}, "capabilities": None}})
        return app_server_reply(stdout, send, timeout)
    finally:
        end_app_server(child, (stdin, stdout))


def app_server_reply(stdout, send, timeout):
    """Read the app server's lines until the rate-limit read answers, for at most `timeout` seconds."""
    deadline, buffer = time.monotonic() + timeout, b""
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            raise Hold(f"`codex app-server` sent no rate limits in {timeout} seconds")
        if not system.readable(stdout, left):
            continue
        chunk = os.read(stdout.fileno(), 65536)
        if not chunk:
            raise Hold("`codex app-server` ended before it sent its rate limits")
        buffer += chunk
        if len(buffer) > 4_000_000:
            raise Hold("`codex app-server` sent more than it should")
        *lines, buffer = buffer.split(b"\n")
        for line in lines:
            answered, result = app_server_answer(line, send)
            if answered:
                return result


def app_server_answer(line, send):
    """Act on one line from the app server: (True, the result) once the rate-limit read answers, else
    (False, None). The answer to initialize sends the initialized notification and the read."""
    try:
        message = json.loads(line)
    except ValueError:
        return False, None
    if not isinstance(message, dict) or message.get("id") not in (1, 2):
        return False, None  # a notification
    if "error" in message:
        raise Hold(f"`codex app-server` refused: {str(message['error'])[:300]}")
    if message["id"] == 1:
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read", "params": {"excludeResetCreditDetails": True}})
        return False, None
    return True, message.get("result")


def end_app_server(child, pipes):
    """Stop the app server and what it started, close its pipes, and drop it from CHILDREN."""
    end_group(child, signal.SIGTERM)
    with contextlib.suppress(subprocess.TimeoutExpired):
        child.wait(5)
    end_group(child, system.KILL)  # anything it started is gone too, even when it already exited
    child.wait()
    for pipe in pipes:
        with contextlib.suppress(OSError):
            pipe.close()
    with CHILDREN_LOCK:
        CHILDREN.pop(child, None)
        list_children()


def codex_limits(max_age=300, home=None, probe=None, pass_env=()):
    """The last Codex reading, refreshed when older than `max_age` seconds: from the newest rollout,
    or, when that is older than CODEX_STALE, from the app server. A failed probe keeps the last
    reading and marks it stale."""
    probe = probe or (lambda: app_server_limits(pass_env=pass_env))
    with CODEX_LOCK:
        now = time.time()
        if now - _codex["at"] <= max_age:
            return _codex
        reading, via, error = rollout_limits(home, now), "rollout", ""
        if reading is None or now - reading[0] > CODEX_STALE:
            try:
                result = probe()
                snapshot = ((result.get("rateLimitsByLimitId") or {}).get("codex") or result.get("rateLimits")
                            if isinstance(result, dict) else None)
                windows = codex_windows(snapshot, now)
                if windows:
                    reading, via = (now, windows), "app-server"
                else:
                    error = "`codex app-server` sent no usage windows"
            except (Hold, Stopping, OSError, ValueError, AttributeError, TypeError) as problem:
                error = str(problem) or type(problem).__name__
        if _codex["read_at"] and (reading is None or reading[0] < _codex["read_at"]):
            reading, via = (_codex["read_at"], _codex["windows"]), _codex["via"]  # what we had is newer
        if reading:
            _codex.update(read_at=reading[0], windows=reading[1], via=via)
        _codex.update(at=now, error=error, stale=reading is None or now - reading[0] > CODEX_STALE)
        return _codex


def when_resets(stamp, now=None):
    """15:05 within a day, Sat 15:05 after."""
    now = time.time() if now is None else now
    return datetime.fromtimestamp(stamp).astimezone().strftime("%H:%M" if stamp - now < 86400 else "%a %H:%M")


def codex_hold(cap, now=None):
    """Why a new Codex review waits: a Codex window at `cap` percent or more that has not reset since
    it was read. Reads nothing: the last codex_limits() reading decides. Until the first read has been
    tried (a deck that just started) every review waits; a first read that fails holds nothing."""
    now = time.time() if now is None else now
    if not _codex["at"]:
        return "Codex usage not read yet"
    for row in _codex["windows"]:
        if row["used"] >= cap and (row["resets"] is None or row["resets"] > now):
            return (f"Codex {row['name']} window {row['used']:g}%"
                    + (f", resets {when_resets(row['resets'], now)}" if row["resets"] else ""))
    return None
