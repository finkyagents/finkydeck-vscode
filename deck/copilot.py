"""The Copilot CLI as a worker: each turn is one `copilot -p` run, and a later turn resumes Copilot's own session
by its id. Importing this module adds it to workers.WORKERS.

A turn's standard output is one JSON event per line (--output-format=json). The events the deck reads:
  session.start             data.sessionId: the session's own id; a resumed turn prints session.resume, with none
  assistant.message         data.content: what Copilot said, empty while it only calls tools
  tool.execution_start      data.toolName and data.arguments: a tool call as it starts; the arguments are an object,
                            or the patch itself for apply_patch
  session.usage_checkpoint  data.totalNanoAiu: the AI credits the session has used so far, over all its turns,
                            in nano AIU (10^9 to a credit)
  assistant.message         data.model too, when given: the model that wrote it; agentId names the helper it is from
  assistant.usage           one for each model call: data.model and data.reasoningEffort, with agentId,
                            data.initiator "sub-agent" or the older data.parentToolCallId on a helper's
  subagent.completed        data.agentName and data.model: a helper and what it ran on
  session.error             data.message: why a model call failed, such as a rate limit
  result                    sessionId and exitCode, last

Every option that takes a value is given it after "=", so an owner's answer that starts with "-" is still
the prompt, not a flag."""

import json
import re
import subprocess
import time
from pathlib import Path

from . import redact, system, tools, turns, workers

NANO = 10**9  # nano AIU to an AI credit
LEAST_CREDITS = 30  # the smallest --max-ai-credits Copilot takes
LIMITS = re.compile(r"rate limit|quota|AI credit|session limit", re.IGNORECASE)
# What a turn may do without asking, per permission mode. A -p run cannot ask, so it denies anything else:
# the modes with no entry read files and run only the commands Copilot knows to be read-only. auto asks the
# assisted-approval judge alone: Copilot ignores that flag where managed policy blocks it, and --allow-all-tools
# beside it would then allow every tool.
MODES = {"bypassPermissions": ("--allow-all",), "auto": ("--assisted-approval",), "acceptEdits": ("--allow-tool=write",)}
# The tokens Copilot takes from its environment before any stored sign-in, in its order; agent_env passes only the first.
TOKENS = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN")
SKILLS_DIRS = "COPILOT_SKILLS_DIRS"  # the folders, a comma-separated list, Copilot loads added skills from
NAME_MOST = 64  # the most characters a skill's name may have
KEYCHAIN = "copilot-cli"  # the Keychain service `copilot login` keeps each account's credential under, as host:login
SECONDS = 20  # the most one look for Copilot's sign-in takes, its Keychain and gh calls together
# The arguments that say what a tool call ran or changed, the most telling first. A call with none of them is shown
# by its tool's name alone.
TELLING = ("command", "pattern", "path", "query", "url", "skill", "intent", "description")
# A file apply_patch's patch changes, and where the patch moves it when it does.
PATCHED = re.compile(r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\r?(?:\n\*\*\* Move to: (.+?)\r?)?$", re.MULTILINE)
LINE_MOST = 200  # the most characters of a tool call's argument that the log shows
SIGNS = {"\n": "↵", "\t": "⇥"}  # what a line break and a tab in that argument show as
# A JSON string, kept whole, or a comment, dropped: Copilot takes comments anywhere in its JSON files.
COMMENTS = re.compile(r'("(?:\\.|[^"\\])*")|//[^\n]*|/\*.*?\*/', re.DOTALL)


class Copilot(turns.Turns):
    """`copilot -p` with no question form, so a question for the owner ends the turn as its last words, and
    without its built-in MCP servers, which call GitHub as the signed-in owner."""

    name = "copilot"
    totals = True

    def command(self, prompt, mode, model, effort, add_dirs, settings, budget=None):
        if add_dirs:  # Claude's settings file keeps them read-only; Copilot reads no such file
            raise tools.Hold("add_dirs: Copilot cannot be kept from writing in those folders, so the deck gives it "
                             "none; empty add_dirs to run this project's tasks on Copilot")
        if why := self.short(budget):
            raise tools.Hold(why)
        return [self.name, f"--prompt={prompt}", "--output-format=json", "--no-ask-user", "--disable-builtin-mcps",
                *MODES.get(mode, ()), *([f"--model={model}"] if model else []),
                *([f"--reasoning-effort={effort}"] if effort else []),
                *([f"--max-ai-credits={int(budget)}"] if budget is not None else [])]

    def short(self, budget):
        if budget is None or budget >= LEAST_CREDITS:
            return None
        # Copilot would take its least instead, and could spend past the cap before the deck reads a checkpoint.
        return (f"Only {budget:g} AI credits are left of this task's cap, and Copilot takes at least {LEAST_CREDITS} "
                f"for a session: raise agents.copilot.cap by {LEAST_CREDITS - budget:g} to go on")

    def resume(self, own, prompt, mode, model, effort, add_dirs, settings, budget=None):
        return [*self.command(prompt, mode, model, effort, add_dirs, settings, budget), f"--session-id={own}"]

    def reopen(self, own):
        return [self.name, "--disable-builtin-mcps", "--resume", own]

    def environment(self, pass_env, skills):
        # Copilot loads the skills of each folder COPILOT_SKILLS_DIRS lists, after the project's, its own and its
        # plugins', and of two with one name the first it finds: the deck's copy comes before the owner's list.
        env = super().environment(pass_env, skills)
        folders = [str(Path(folder) / ".claude" / "skills") for folder in skills]
        if split := next((folder for folder in folders if "," in folder), None):
            raise tools.Hold(f"Copilot reads COPILOT_SKILLS_DIRS as a list split at each comma, so it cannot find the "
                             f"stage's skill in {split}: give the deck a home whose path has no comma")
        if listed := ",".join(filter(None, [*folders, env.get(SKILLS_DIRS)])):
            env[SKILLS_DIRS] = listed
        return env

    def noted(self, env, cwd):
        # The session store the turn uses, as an absolute path: Copilot reads a relative COPILOT_HOME from its cwd.
        return {"home": str(Path(cwd) / homes(env)[0])}

    def attach_env(self, session_id, pass_env=()):
        # A terminal's own COPILOT_HOME, or none, may name another session store than the turns used. The one the
        # turn that named the session noted holds it, even once the project or the deck no longer passes it.
        path = turns.session_folder(session_id)
        home = turns.read_record(path, self.own_turn(path)[0]).get("home")
        if not (isinstance(home, str) and Path(home).is_absolute()):  # a turn begun before turns noted their home
            home = str(homes(tools.agent_env(self.name, pass_env))[0])
        # The stage's skill the deck delivered, which `--resume` there loads as the session's turns did.
        skills = turns.delivered(path)
        return {"COPILOT_HOME": home, **({SKILLS_DIRS: self.environment(pass_env, skills)[SKILLS_DIRS]} if skills else {})}

    def own_session(self, events):
        started = next((event.get("data") or {} for event in events if event.get("type") == "session.start"), {})
        ended = next((event for event in reversed(events) if event.get("type") == "result"), {})
        return started.get("sessionId") or ended.get("sessionId") or ""

    def ended(self, events, code):
        if not code:
            return "done", ""
        errors = [message for event in events if event.get("type") == "session.error"
                  and isinstance(message := (event.get("data") or {}).get("message"), str)]
        if errors and LIMITS.search(errors[-1]):
            return "limited", errors[-1]
        return "failed", errors[-1] if errors else f"Copilot ended with exit status {code}"

    def said(self, events):
        return next((content for event in reversed(events) if event.get("type") == "assistant.message"
                     and isinstance(content := (event.get("data") or {}).get("content"), str) and content.strip()), "")

    def shown(self, events):
        entries = []
        for event in events:
            data = event.get("data")
            if not isinstance(data, dict):
                continue
            if event.get("type") == "assistant.message" and isinstance(content := data.get("content"), str) and content.strip():
                entries.append(f"● {content.strip()}")
            elif event.get("type") == "tool.execution_start" and isinstance(tool := data.get("toolName"), str):
                told = telling(data.get("arguments"))
                entries.append(f"● {tool}({told})" if told else f"● {tool}")
        return entries

    def ran(self, session_uuid):
        if not turns.NAME.fullmatch(session_uuid):
            return None
        path = turns.session_folder(session_uuid)
        return ran_in([event for number in range(1, turns.last(path) + 1) for event in turns.events(path / f"{number}.jsonl", True)])

    def used(self, events):
        """The AI credits the session had used by the turn's last checkpoint."""
        totals = [total for event in events if event.get("type") == "session.usage_checkpoint"
                  and isinstance(total := (event.get("data") or {}).get("totalNanoAiu"), int) and not isinstance(total, bool)]
        return max(totals, default=0) / NANO


def ran_in(events):
    """What Copilot's events show the session ran on, {main, helpers}: the main agent's own calls, in order, each with
    its effort, and a call that only its message names, with none. What session.start selected is only what was asked
    for."""
    named = [(event.get("type"), event["data"], event.get("agentId")) for event in events if isinstance(event.get("data"), dict)]
    main = [(kind, data) for kind, data, helper in named
            if not helper and data.get("initiator") != "sub-agent" and not data.get("parentToolCallId")]
    return {"main": tools.ran_on((data.get("model"), data.get("reasoningEffort")) for data in calls(main)),
            "helpers": tools.helpers_on((data.get("agentName"), [(data.get("model"), "")])
                                        for kind, data, _ in named if kind == "subagent.completed")}


def calls(events):
    """One entry for each model call that (type, data) events name, in order. A call has a usage event, a message or
    both, and no id ties the two: a message is its neighbour's call when that is a usage event of the same model."""
    named = [(kind == "assistant.usage", data) for kind, data in events
             if kind in ("assistant.usage", "assistant.message") and data.get("model")]
    for index, (usage, data) in enumerate(named):
        beside = named[max(index - 1, 0):index] + named[index + 1:index + 2]
        if usage or not any(other and near["model"] == data["model"] for other, near in beside):
            yield data


def telling(arguments):
    """What a tool call ran or changed, from its arguments, on one short line; "" when they do not say."""
    if isinstance(arguments, str):
        text = ", ".join(" → ".join(filter(None, names)) for names in PATCHED.findall(arguments))
    elif isinstance(arguments, dict):
        text = next((value for key in TELLING if isinstance(value := arguments.get(key), str) and value), "")
    else:
        text = ""
    # Redacted before it is cut: what is left of a secret cut short no longer reads as one.
    line = "".join(map(sign, redact.redact(text)))
    return line if len(line) <= LINE_MOST else f"{line[:LINE_MOST - 1]}…"


def sign(char):
    """How a tool call's line shows a character: a line break and a tab as signs, not as \\n and \\t, which a command
    may itself hold, and any other that does not print, or that is one of these signs, by its code point, so two
    paths that differ in one of these do not read the same."""
    if char in SIGNS:
        return SIGNS[char]
    return char if char.isprintable() and char not in "↵⇥⟨" else f"⟨U+{ord(char):04X}⟩"


def skill_folders(env, cwd):
    """The folders Copilot started with `env` in `cwd`, a repository's top folder, finds skills in before an added one,
    which a skill of the same name in them shadows: the project's, every .github/skills before .agents/skills and
    those before .claude/skills, then its own, in each folder it may keep its settings in, and ~/.agents/skills. A
    plugin's skill runs as <plugin>:<name>, or as the plugin's name when it has that name, and is not read."""
    return [*(Path(cwd) / kind / "skills" for kind in (".github", ".agents", ".claude")), *(home / "skills" for home in homes(env)),
            Path(env.get("HOME") or Path.home()) / ".agents" / "skills"]


def homes(env):
    """The folders Copilot started with `env` reads its config.json from."""
    return [Path(env["COPILOT_HOME"]) if env.get("COPILOT_HOME") else Path(env.get("HOME") or Path.home()) / ".copilot",
            *([Path(env["XDG_CONFIG_HOME"]) / ".copilot"] if env.get("XDG_CONFIG_HOME") else [])]


def record(config):
    """A Copilot config.json or settings.json, read past its comments; {} when there is none."""
    try:
        text = config.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    return json.loads(COMMENTS.sub(lambda match: match[1] or "", text))


def signed_in(env, seconds=SECONDS):
    """Whether Copilot started with `env` has a sign-in, looked for where Copilot looks, in its order: a token in
    its environment, the credential of the account `copilot login` stored, then gh's sign-in. Copilot has no status
    command; the Keychain is asked only whether it keeps the credential, and gh is read by its exit code alone, so
    no token is read or shown. None when the deck cannot tell, such as when the look takes longer than `seconds`."""
    if any(env.get(name) for name in TOKENS):
        return True
    deadline = time.monotonic() + seconds
    try:
        kept = stored(env, deadline)
    except (OSError, ValueError):  # gh's sign-in may still tell
        kept = None
    if kept:
        return True
    by_gh = gh_signed_in(env, deadline)
    return True if by_gh else None if kept is None or by_gh is None else False


def stored(env, deadline):
    """Whether the account Copilot signs in with, the one it last signed in with among those `copilot login` stored,
    has its credential kept: False with no account, None when the Keychain cannot be asked or Copilot keeps its
    credentials as plain text instead, under a name the deck does not know. A record it cannot read raises, and
    a lookup made after `deadline` tells nothing."""
    records = [found for found in (record(home / "config.json") for home in homes(env)) if isinstance(found, dict)]
    listed = [found.get("loggedInUsers") or [] for found in records]
    if not all(isinstance(users, list) for users in listed):
        raise ValueError("loggedInUsers is not a list")
    users = [user for users in listed for user in users if isinstance(user, dict)]
    chosen = [user for user in users if any(same(user, found.get("lastLoggedInUser")) for found in records)] or users
    kept = [system.keychain_has(KEYCHAIN, f"{user.get('host')}:{user.get('login')}", left)
            if (left := deadline - time.monotonic()) > 0 else None for user in chosen]
    if any(kept):
        return True
    plain = any(isinstance(found, dict) and found.get("storeTokenPlaintext")
                for home in homes(env) for found in (record(home / "settings.json"), record(home / "config.json")))
    return None if users and (plain or None in kept) else False


def same(user, other):
    return isinstance(other, dict) and (user.get("host"), user.get("login")) == (other.get("host"), other.get("login"))


def gh_signed_in(env, deadline):
    """Whether gh, which Copilot falls back to, is signed in, by `gh auth token`'s exit code alone; None unread,
    as when it does not answer by `deadline`."""
    if (left := deadline - time.monotonic()) <= 0:
        return None
    try:
        done = system.run(system.startable(["gh", "auth", "token"]), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, timeout=left, check=False)
    except FileNotFoundError:
        return False
    except (OSError, subprocess.TimeoutExpired):
        return None
    return done.returncode == 0


workers.WORKERS["copilot"] = Copilot()
tools.SIGN_IN["copilot"] = (signed_in, "copilot login")
