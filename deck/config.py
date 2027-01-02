"""Where the deck keeps its state, and what each project allows.

Every setting is written once, in SCHEMA: its scope, type, default, bounds and help. DEFAULTS, PROJECT,
the board's Status defaults, the template `deck init` writes, the checks load() runs, and the Settings tab
in VS Code (through `deck config get|set`) all come from it.
"""
import contextlib
import copy
import datetime
import functools
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import NamedTuple

from . import redact, system

# Absolute, as the deck, and the commands it gives no folder of their own, run in it.
HOME = Path(os.environ.get("FINKYDECK_HOME", Path.home() / ".finkydeck")).absolute()
CODE = Path(__file__).resolve().parents[1]  # the folder that holds the deck's code, which `python -m deck` starts in


class Setting(NamedTuple):
    key: str            # a dotted key ("labels.blocked") is a key of a table in its scope
    scope: str          # deck, project, board_status or board_area
    type: str           # int, str, bool, choice or list (of text)
    default: object
    help: str           # one line, shown in the Settings tab and in config.toml
    group: str = ""     # the heading it is shown under
    apply: str = "live"  # live: a running deck takes it on reload; restart: only on its next start
    min: int | None = None
    max: int | None = None
    choices: tuple = ()
    pattern: str = ""   # a str or list item must match it in full
    example: object = ""  # a placeholder for an empty default: text, or a list for a list setting
    warn: tuple = ()    # (value, sentence) pairs: what a value risks; its help says it too, and doctor and the Settings tab name it
    empty: str = ""     # what an empty value means, when that is not what unset means: the Settings tab offers it as an action


# A git ref part: letters, digits, ., _, - and /, never "..", "//", "/." or a leading "-", "." or "/".
REF = r"(?:[A-Za-z0-9_][A-Za-z0-9_-]*(?:\.[A-Za-z0-9_-]+)*[/-]?)*"
SKILL = r"(?:[a-z0-9][a-z0-9-]*)?"
LABEL = r"[^\x00-\x1f\x7f,]{1,50}"  # a GitHub label: up to 50 characters, and no comma (gh splits on it)
FIELD = r"[^\x00-\x1f\x7f]{1,100}"
WORKFLOWS = ("research", "dev", "spec", "tickets", "decision")
# What a session runs as, for its model and effort: a workflow, or another typed command such as /next-issue.
STAGES = (*WORKFLOWS, "command")
# A model alias (opus, fable, sonnet, haiku, opus[1m]) or a full id; never a leading "-", which claude would read as a flag.
MODEL = r"(?:[A-Za-z0-9][A-Za-z0-9_.\[\]-]{0,79})?"
EFFORT = r"(?:low|medium|high|xhigh|max)?"
# The agents a role can run on, by the name a setting gives each. A role's model and effort are free text:
# each agent names its own models. Neither may start with "-", which an agent would read as a flag, and a
# model has no space or control character; anything else Codex's old model and effort settings took passes.
AGENTS = {"claude": "Claude Code", "codex": "Codex", "copilot": "the Copilot CLI"}
WORKERS = ("claude", "copilot")
ROLES = ("worker", "reviewer")
# What a worker that runs a turn per command may use for one task, in the unit its turns report.
CAPS = {"copilot": "How many AI credits the Copilot CLI may use for one task, before the deck stops it and holds the task; "
                   "each session starts with what is left as Copilot's own limit, at least the 30 it takes; 0: no cap"}
ROLE_MODEL = r"(?:[^\s\x00-\x1f\x7f-][^\s\x00-\x1f\x7f]{0,79})?"
ROLE_EFFORT = r"(?:[A-Za-z0-9_][A-Za-z0-9_-]{0,39})?"
TRANSITIONS = ("queued", "accepted", "merged")
# What a notice tells the owner of (deck/notify.py): each way a task needs them, as web.need names it.
NOTICES = ("waiting", "held", "ready", "answered", "pr_open")
BYPASS = "bypassPermissions lets a session run any command with no prompt"


def role_settings(scope):
    """The [worker] and [reviewer] settings of a scope: the deck's, or a project's own, which override them."""
    unset = "" if scope == "deck" else "; unset: the deck's"
    # A project's empty model or effort is the agent's default, where unset is the deck's choice.
    model, effort, recheck = ("", "", "") if scope == "deck" else ("The agent's default", "The model's default", "Same as effort")
    return (
        Setting("worker.agent", scope, "choice", "claude", f"The agent that does a task's work{unset}", "Roles", choices=WORKERS),
        Setting("worker.model", scope, "str", "", f"The worker's model, as its agent names it; empty: the agent's default{unset}",
                "Roles", pattern=ROLE_MODEL, example="opus", empty=model),
        Setting("worker.effort", scope, "str", "", f"The worker's effort; empty: the model's default{unset}", "Roles",
                pattern=ROLE_EFFORT, example="high", empty=effort),
        Setting("reviewer.agent", scope, "str", "codex", f"The agent that reviews finished work: claude, codex or copilot; "
                f"empty: no review{unset}", "Roles", pattern=f"(?:{'|'.join(AGENTS)})?", empty="No review"),
        Setting("reviewer.model", scope, "str", "", f"The reviewer's model, as its agent names it; empty: the agent's default{unset}",
                "Roles", pattern=ROLE_MODEL, example="gpt-6.2-sol", empty=model),
        Setting("reviewer.effort", scope, "str", "", f"The reviewer's effort; empty: the model's default{unset}", "Roles",
                pattern=ROLE_EFFORT, example="high", empty=effort),
        Setting("reviewer.recheck_effort", scope, "str", "",
                f"The reviewer's effort when it checks a revision against its earlier findings; empty: reviewer.effort{unset}",
                "Roles", pattern=ROLE_EFFORT, example="medium", empty=recheck),
    )


def agent_settings(scope):
    """The [agents.<name>] settings of a scope: the deck's, or a project's own, which override them. A cap is
    the deck's alone."""
    unset, command = ("", "{}") if scope == "deck" else ("; unset: the deck's", "(?:{})?")
    commands = tuple(Setting(f"agents.{name}.command", scope, "str", "" if unset else name,
                             f"The program that runs {AGENTS[name]}: a name on the deck's PATH, or a full path{unset}", "Agents",
                             pattern=command.format(r"[^\x00-\x1f\x7f-][^\x00-\x1f\x7f]{0,1023}")) for name in AGENTS)
    # A worker that runs a turn per command reads what each turn used; Claude Code's usage windows limit it instead.
    caps = tuple(Setting(f"agents.{name}.cap", scope, "int", 0, CAPS[name], "Agents", min=0, max=1_000_000)
                 for name in WORKERS if name != "claude")
    return commands + (caps if scope == "deck" else ())


SCHEMA = (
    # The deck
    Setting("max_parallel", "deck", "int", 3, "Sessions, lint runs, test runs and reviews running at once; one waiting on you holds none",
            "Work", min=1, max=20),
    Setting("stop_at_percent", "deck", "int", 75, "No new work once a subscription window is this full", "Work", min=1, max=100),
    Setting("stage_minutes", "deck", "int", 90, "A working session is stopped after this long", "Work", min=1, max=1440),
    Setting("review_rounds", "deck", "int", 3, "Review rounds before the work goes to you regardless", "Work", min=1, max=10),
    Setting("lint_rounds", "deck", "int", 2,
            "Rounds the deck starts on its own to fix a failed lint run, counted apart from review_rounds", "Work", min=0, max=10),
    Setting("revise_on", "deck", "choice", "warning",
            "While the deck has an automatic revision round left, a finding at least this serious starts one: warning "
            "lets only suggestions through to you, critical lets warnings through too. With no round left, as with "
            "review_rounds = 1 or after a round you sent back, every finding comes to you", "Work",
            choices=("warning", "critical")),
    Setting("review_beside_tests", "deck", "bool", False,
            "Start a round's review with its tests, and stop the tests when the review sends the work back", "Work"),
    Setting("skills_path", "deck", "str", "",
            "A folder of skills, each in <name>/SKILL.md, that a stage's skill comes from first; a session gets a copy, "
            "outside its worktree", "Work", pattern=r"[^\x00]{0,1024}", example="~/dev-skills"),
    Setting("port", "deck", "int", 8770, "The port the deck's API listens on, on 127.0.0.1", "Work", "restart", min=1024, max=65535),
    *role_settings("deck"),
    *agent_settings("deck"),
    Setting("github_app_client_id", "deck", "str", "",
            "The client id of your account's own GitHub App, which deck signin signs in with; empty: no sign-in", "GitHub",
            pattern=r"[A-Za-z0-9._-]{0,64}"),
    Setting("github_app_id", "deck", "str", "",
            "The id of your account's own GitHub App, whose bot opens pull requests where a project names no bot App; "
            "empty: you open them", "GitHub",
            pattern=r"(?:[1-9][0-9]{0,19})?", example="123456"),
    Setting("github_app_slug", "deck", "str", "",
            "Your GitHub App's name in its github.com/apps/ address; VS Code links to its install page", "GitHub",
            pattern=r"(?:[a-z0-9][a-z0-9-]{0,62})?", example="acme-finkydeck"),
    Setting("github_oauth_client_id", "deck", "str", "",
            "The client id of your own OAuth App, which signs in for the Projects boards of a personal account; empty: no such sign-in",
            "GitHub", pattern=r"[A-Za-z0-9._-]{0,64}"),
    Setting("loop_seconds", "deck", "int", 20, "How often the deck moves its tasks along", "Timing", min=5, max=600),
    Setting("limits_often_seconds", "deck", "int", 300,
            "How old a usage reading may be while VS Code watches or work waits", "Timing", min=60, max=3600),
    Setting("limits_idle_seconds", "deck", "int", 1800, "How old a usage reading may be otherwise", "Timing", min=60, max=86400),
    Setting("night", "deck", "str", "20:00-08:00",
            "At night a window that resets before morning may be used up; empty turns this off", "Timing",
            pattern=r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9]-(?:[01][0-9]|2[0-3]):[0-5][0-9])?"),
    Setting("lint_timeout_minutes", "deck", "int", 5, "A project's lint run is stopped after this long", "Timing", min=1, max=60),
    Setting("test_timeout_minutes", "deck", "int", 20, "A project's test run is stopped after this long", "Timing", min=1, max=720),
    Setting("codex_timeout_minutes", "deck", "int", 30, "A review is stopped after this long", "Timing", min=1, max=720),
    Setting("unblock_give_up_minutes", "deck", "int", 60,
            "After a merge, how long the deck keeps trying to unblock the tickets it waited on", "Timing", min=1, max=10080),
    Setting("keep_finished_days", "deck", "int", 30,
            "A finished task's folder (report, test output, reviews) is removed after this many days; 0 keeps it",
            "Timing", min=0, max=3650),
    Setting("notify.events", "deck", "list", list(NOTICES),
            "What a notice is sent for, once `deck notify-url` keeps an address: waiting (a session asks you), held, ready, "
            "answered, pr_open", "Notices", pattern="|".join(NOTICES)),
    Setting("notify.digest_at", "deck", "str", "",
            "When a digest of what started, is held, waits and merged is sent each day, in local time; empty: none", "Notices",
            pattern=r"(?:(?:[01][0-9]|2[0-3]):[0-5][0-9])?", example="18:00"),
    Setting("board_watch_seconds", "deck", "int", 120, "A board stays watched this long after VS Code last read it", "Board",
            min=30, max=3600),
    Setting("board_check_seconds", "deck", "int", 30, "How often a watched board is checked for changes (1 point)", "Board",
            min=10, max=600),
    Setting("board_full_minutes", "deck", "int", 15, "A watched board is read whole at least this often", "Board", min=1, max=1440),
    Setting("board_list_minutes", "deck", "int", 10, "How often the list of boards is read again", "Board", min=1, max=1440),
    Setting("board_fields.status", "deck", "str", "Status", "The board's single-select field that holds a card's column", "Board",
            pattern=FIELD),
    Setting("board_fields.priority", "deck", "str", "Priority", "The organization's issue field that holds Priority; on a personal account's "
            "Projects board, its single-select field", "Board",
            pattern=FIELD),
    Setting("board_fields.size", "deck", "str", "Size", "The board's single-select field that holds Size", "Board", pattern=FIELD),
    *(Setting(f"board_labels.{key}", "deck", "list", names, f"On a personal account's board, the labels {what}", "Board", pattern=LABEL)
      for key, names, what in (
          ("columns", ["Backlog", "Ready"], "of its first columns, before those a task sets ([board_status])"),
          ("priority", ["Urgent", "High", "Medium", "Low"], "that hold an issue's Priority, highest first"),
          ("size", ["XS", "S", "M", "L", "XL"], "that hold an issue's Size"))),
    Setting("labels.blocked", "deck", "str", "blocked", "An issue that waits on others; Run refuses it", "Labels", pattern=LABEL),
    Setting("labels.parked", "deck", "str", "parked", "An issue set aside; Run refuses it", "Labels", pattern=LABEL),
    Setting("labels.ready", "deck", "str", "ready-for-agent", "What an unblocked ticket is labelled after its blockers close",
            "Labels", pattern=LABEL),
    Setting("labels.guarded", "deck", "str", "guarded",
            "A ticket that reaches risk limits, a broker, credentials or capital; Run ready leaves it to its own Run",
            "Labels", pattern=LABEL),
    Setting("labels.research", "deck", "str", "kind:research", "A research issue", "Labels", pattern=LABEL),
    Setting("labels.implementation", "deck", "str", "kind:implementation", "An implementation issue, run as development",
            "Labels", pattern=LABEL),
    Setting("labels.spike", "deck", "str", "kind:spike", "A spike, run as development", "Labels", pattern=LABEL),
    Setting("labels.decision", "deck", "str", "kind:decision", "An owner decision", "Labels", pattern=LABEL),
    Setting("labels.owner", "deck", "str", "needs-owner-decision", "A decision whose research has all closed, waiting for the owner", "Labels",
            pattern=LABEL),
    Setting("labels.section", "deck", "str", "section:", "The prefix of a research epic's section label, e.g. section:C",
            "Labels", pattern=LABEL),
    Setting("labels.keep_open", "deck", "list", ["epic"],
            "The labels of a parent issue that you close yourself; the deck closes any other once its sub-issues are all completed, "
            "but never a research epic with a section label", "Labels", pattern=LABEL),
    # Each project
    Setting("path", "project", "str", "", "The project's git checkout", "Project", pattern=r"[^\x00]{1,1024}"),
    Setting("base", "project", "str", "origin/main", "What a task's branch starts from, and the pull request's base", "Project",
            pattern=r"[A-Za-z0-9_][A-Za-z0-9_./-]{0,200}"),
    Setting("max_parallel", "project", "int", 0,
            "Keep going starts no ticket of the project while this many of its tasks are queued, at work or held; "
            "0: no cap of its own, only the deck's max_parallel", "Project", min=0, max=20),
    Setting("notes_dir", "project", "str", "docs/research", "Where research notes are written", "Project",
            pattern=r"[A-Za-z0-9_][A-Za-z0-9_./ -]{0,200}"),
    Setting("test", "project", "str", "", "The command a dev task must make pass", "Project", pattern=r"[^\x00]{0,2000}",
            example="make test"),
    Setting("revise_whole_test", "project", "bool", True,
            "A revision round's session runs the whole test command before it finishes; false: it runs the tests that cover "
            "its change and leaves the whole command to the deck's test run", "Project"),
    Setting("lint", "project", "str", "",
            "A command the deck runs on a dev task's commits before the tests, in the test sandbox with no network", "Project",
            pattern=r"[^\x00]{0,2000}", example="ruff check ."),
    Setting("prepare", "project", "str", "", "Runs before the tests, with network; it should run no worktree code", "Project",
            pattern=r"[^\x00]{0,2000}", example="uv sync --locked --no-install-project --no-build"),
    Setting("permission_mode", "project", "choice", "auto", f"The permission mode of the background sessions; {BYPASS}", "Project",
            choices=("auto", "acceptEdits", "default", "plan", "dontAsk", "bypassPermissions"), warn=(("bypassPermissions", BYPASS),)),
    Setting("sandbox_read", "project", "list", [], "More folders under your home the tests may read", "Project",
            pattern=r"[^\x00]{1,1024}"),
    Setting("add_dirs", "project", "list", [], "More folders the sessions may read, each passed as --add-dir", "Project",
            pattern=r"[^\x00]{1,1024}"),
    Setting("pass_env", "project", "list", [],
            "More environment variables the sessions and reviews get from the deck's; never a GH_ or GITHUB_ one",
            "Project", pattern=r"[A-Za-z_][A-Za-z0-9_]{0,127}", example=["NODE_OPTIONS", "HTTPS_PROXY"]),
    Setting("settings", "project", "str", "",
            "A Claude Code settings file in the deck's home that the sessions load with --settings", "Project",
            pattern=r"[^\x00]{0,1024}", example="~/.finkydeck/settings/example.json"),
    Setting("remote", "project", "str", "origin", "The git remote tasks fetch from and push to", "Git",
            pattern=r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}"),
    Setting("merge_method", "project", "choice", "squash", "How Merge merges a task's pull request", "Git",
            choices=("squash", "merge", "rebase")),
    Setting("fix_checks_rounds", "project", "int", 1,
            "Fix checks rounds the deck starts on its own when a pull request's checks fail; 0: only the button", "Git",
            min=0, max=10),
    Setting("branch_prefix", "project", "str", "deck/", "What a task's branch name starts with, before <id>-<title>", "Git",
            pattern=REF),
    Setting("issues_repo", "project", "str", "",
            "The repository its dev tickets come from, when not its own; set, the project is treated as public", "Git",
            pattern=r"(?:[A-Za-z0-9-]+/[A-Za-z0-9._-]+)?", example="owner/repo"),
    Setting("bot.app_id", "project", "str", "", "The id of the GitHub App whose bot opens the project's pull requests, "
            "its private key kept beside the deck's GitHub sign-in; empty: you open them", "GitHub", pattern=r"(?:[1-9][0-9]{0,19})?",
            example="123456"),
    Setting("bot.installation_id", "project", "str", "", "The id of that App's installation on the project's repository",
            "GitHub", pattern=r"(?:[1-9][0-9]{0,19})?", example="12345678"),
    *role_settings("project"),
    *agent_settings("project"),
    *(Setting(f"workflows.{kind}", "project", "str", "", f"The project's own skill that runs a {kind} task; empty: the deck's brief"
              if kind in ("research", "dev") else f"The project's own skill that runs a {kind} task", "Workflows",
              pattern=SKILL, example={"research": "research-section", "spec": "to-spec", "tickets": "to-tickets"}.get(kind, ""))
      for kind in WORKFLOWS),
    Setting("skills_path", "project", "str", "", "The project's own folder of skills; empty: none; unset: the deck's",
            "Workflows", pattern=r"[^\x00]{0,1024}", example="~/dev-skills/widgets", empty="No skills folder"),
    *(Setting(f"models.{stage}", "project", "str", "",
              f"The Claude model a {stage} session runs on, an alias or a full id; empty: the worker's model"
              if stage != "command" else "The Claude model any other command runs on; empty: the worker's model",
              "Models", pattern=MODEL, example="opus")
      for stage in STAGES),
    Setting("models.revise", "project", "str", "",
            "The Claude model a revision round runs on, after a review or failed tests; empty: the stage's own",
            "Models", pattern=MODEL, example="sonnet"),
    *(Setting(f"efforts.{stage}", "project", "str", "",
              f"The effort a {stage} session runs at: low, medium, high, xhigh or max; empty: the worker's effort"
              if stage != "command" else "The effort any other command runs at; empty: the worker's effort",
              "Effort", pattern=EFFORT, example="high")
      for stage in STAGES),
    Setting("efforts.revise", "project", "str", "",
            "The effort a revision round runs at: low, medium, high, xhigh or max; empty: the stage's own",
            "Effort", pattern=EFFORT, example="medium"),
    # The Status a task sets on its board card: [board_status] for every board, [board_status."<owner>/<n>"] for one
    Setting("queued", "board_status", "str", "In progress", "Run on a card, or a task queued for an issue", "Board status",
            pattern=FIELD),
    Setting("accepted", "board_status", "str", "In review", "Accept opened the pull request", "Board status", pattern=FIELD),
    Setting("merged", "board_status", "str", "Done", "The pull request merged", "Board status", pattern=FIELD),
    # The field that holds a ticket's area, which each board names for itself: [board_area."<owner>/<n>"]
    Setting("field", "board_area", "str", "", "The board's single-select field that holds a ticket's area; empty: it has none",
            "Board area", pattern=rf"(?:{FIELD})?"),
)
SETTINGS = {(item.scope, item.key): item for item in SCHEMA}
SCOPES = ("deck", "project", "board_status", "board_area")
# The tables a dotted key lives in, per scope, nested ones by their dotted path: labels and agents.claude for
# the deck, workflows for a project. TOP has only the outer ones.
TABLES = {scope: {".".join(item.key.split(".")[:depth]) for item in SCHEMA if item.scope == scope
                  for depth in range(1, item.key.count(".") + 1)} for scope in SCOPES}
TOP = {scope: {table for table in tables if "." not in table} for scope, tables in TABLES.items()}
# Keys from before the roles, read as the role settings they became; the next write moves them there.
LEGACY = {"codex_model": "model", "codex_effort": "effort", "codex_recheck_effort": "recheck_effort"}
RESTART = tuple(item.key for item in SCHEMA if item.scope == "deck" and item.apply == "restart")
RETIRED = {"issues": "the board lists a project's issues now, once its repository is on a GitHub project"}
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")  # a project name, a bare TOML key
# A board's key: owner/number, or owner/repo:name for the issues of a personal account's repository.
BOARD = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/(?:[1-9][0-9]{0,8}|repo:[A-Za-z0-9._-]{1,100})")


def nest(scope, flat):
    """Settings by dotted key -> the nested table the deck reads. A table leaves out empty text, so an
    unset workflow names no skill."""
    out = {}
    for key, value in flat.items():
        *tables, last = key.split(".")
        inner = out
        for table in tables:
            inner = inner.setdefault(table, {})
        if value != "" or not tables:
            inner[last] = value
    return out


def deck_part(raw):
    """What a parsed config.toml sets for the deck itself: all but the tables of the other scopes."""
    return {key: value for key, value in raw.items() if key not in ("projects", "board_status", "board_area")}


def defaults(scope):
    return nest(scope, {item.key: copy.deepcopy(item.default) for item in SCHEMA if item.scope == scope and item.key != "path"})


def own_roles(flat):
    """The role settings a scope's table sets, by role. A key it leaves out is the deck's; empty text is the
    agent's or the model's default, and an empty reviewer agent is no review."""
    return {role: {key.partition(".")[2]: value for key, value in flat.items() if key.partition(".")[0] == role} for role in ROLES}


def roles(deck, own):
    """A project's roles: the deck's, with what the project sets on top. A project that gives a role
    another agent does not take the deck's model for it, which names a model of the deck's agent."""
    found = {}
    for role in ROLES:
        base = deck[role]
        if own[role].get("agent", base["agent"]) != base["agent"]:
            base = base | {"model": ""}
        found[role] = base | own[role]
    return found


def deep(base, over):
    """Table `over` on table `base`, the tables inside them merged too."""
    return base | {key: deep(base[key], value) if isinstance(value, dict) and isinstance(base.get(key), dict) else value
                   for key, value in over.items()}


ROLE_DEFAULTS = {role: {item.key.partition(".")[2]: item.default for item in SCHEMA
                        if item.scope == "deck" and item.key.partition(".")[0] == role} for role in ROLES}
DEFAULTS = defaults("deck") | ROLE_DEFAULTS | {"board_status": {}, "board_area": {}}  # both only what config.toml names
PROJECT = defaults("project") | ROLE_DEFAULTS | {"agents": DEFAULTS["agents"]}  # a project that sets none runs the deck's
STATUS = {item.key: item.default for item in SCHEMA if item.scope == "board_status"}


# What a text setting takes, in the words a refusal uses.
TAKES = {"night": 'two times, "HH:MM-HH:MM", or empty', "notify": 'a time of day, "HH:MM", or empty', "branch_prefix": "letters, digits, ., _, - and /, or empty",
         "remote": "a git remote's name", "path": "a folder", "labels": "a label of 1 to 50 characters, with no comma",
         "workflows": "a skill's name (lower case letters, digits and -), or empty", "board_fields": "a field's name",
         "queued": "a Status option's name", "accepted": "a Status option's name", "merged": "a Status option's name",
         "field": "a field's name, or empty",
         "worker.model": "a model's name or id, or empty", "reviewer.model": "a model's name or id, or empty",
         "worker.effort": "an effort such as high, or empty", "reviewer.effort": "an effort such as high, or empty",
         "reviewer.recheck_effort": "an effort such as high, or empty",
         "reviewer.agent": "claude, codex or copilot, or empty for no review", "agents": "a program's name or full path",
         "models": "a model's alias (opus, fable, sonnet, haiku) or full id, or empty",
         "efforts": "low, medium, high, xhigh or max, or empty",
         "base": "a branch, such as origin/main", "issues_repo": "a GitHub repository as owner/name, or empty", "notes_dir": "a folder in the repository",
         "test": "a command line, or empty", "bot": "a number, or empty", "github_app_id": "a number, or empty", "settings": "a file's path, or empty", "skills_path": "a folder, or empty", "prepare": "a command line, or empty",
         "lint": "a command line, or empty"}


LABEL_LIST = "labels of 1 to 50 characters, with no comma"
LISTS = {"pass_env": "environment variable names", "board_labels": LABEL_LIST, "labels": LABEL_LIST,
         "notify": f"{', '.join(NOTICES[:-1])} or {NOTICES[-1]}"}  # or folders


# A key named like one of these is a secret, and config.toml keeps none: the deck needs no secret of its own,
# and gh, Claude and Codex keep theirs in the keychain.
SECRET_KEY = re.compile(r"(?i).*(?:token|password|passwd|secret|api_?key|private_?key).*")


def leaves(value, name):
    """(key, text) for every text in a value, and in the tables and lists inside it."""
    if isinstance(value, dict):
        return [found for key, item in value.items() for found in leaves(item, f"{name}.{key}")]
    if isinstance(value, list):
        return [found for item in value for found in leaves(item, name)]
    return [(name, value)] if isinstance(value, str) else []


def secret_problem(name, value):
    """Why a setting (or a table the deck does not know) looks like a secret, or "" when it does not."""
    named = [name, *(key for key, _ in leaves(value, name))] if isinstance(value, dict) else [name]
    secret = next((key for key in named if SECRET_KEY.fullmatch(key.rpartition(".")[2])), None)
    if secret:
        return f"{secret} is named like a secret; config.toml keeps no secrets"
    if name.startswith("notify") and any("://" in text for _, text in leaves(value, name)):
        return f"{name} holds an address; config.toml keeps none: keep it with {system.deck_line('notify-url')}"
    kinds = sorted({kind for _, text in leaves(value, name) for kind in redact.found(text)})
    if kinds:
        return f"{name} holds what looks like a secret ({', '.join(kinds)}); config.toml keeps no secrets"
    return ""


def check(item, value):
    """The value, or a ValueError that says what the setting takes."""
    name = item.key
    problem = secret_problem(name, value) or type_problem(item, value)
    if problem:
        raise ValueError(problem)
    if name == "night" and value and value[:5] == value[6:]:
        raise ValueError("night starts and ends at different times")
    return value


def type_problem(item, value):
    """What a value lacks for its setting's type, bounds or pattern, in a refusal's words; "" when nothing."""
    name = item.key
    if item.type == "int":
        if type(value) is not int or not item.min <= value <= item.max:
            return f"{name} is a whole number from {item.min} to {item.max}"
    elif item.type == "bool":
        if type(value) is not bool:
            return f"{name} is true or false"
    elif item.type == "choice":
        if value not in item.choices:
            return f"{name} is one of {', '.join(item.choices)}"
    elif item.type == "list":
        if (not isinstance(value, list) or len(value) > 50
                or not all(isinstance(part, str) and re.fullmatch(item.pattern, part) for part in value)):
            return f"{name} is a list of up to 50 {LISTS.get(name.split('.')[0], 'folders')}"
    elif not isinstance(value, str) or not re.fullmatch(item.pattern, value):
        return f"{name} is {TAKES.get(name) or TAKES.get(name.split('.')[0]) or 'text of the usual characters'}"
    return ""


def flatten(scope, table, where, prefix=""):
    """A scope's table from config.toml as {dotted key: value}: a table of dotted keys (labels, workflows,
    agents.claude) is opened into its keys. Keys SCHEMA does not name are kept; problems_of names them."""
    flat = {}
    for key, value in table.items():
        path = f"{prefix}{key}"
        if path in TABLES[scope]:
            if not isinstance(value, dict):
                raise ValueError(f"{where}: {path} is a table")
            flat |= flatten(scope, value, where, f"{path}.")
        else:
            flat[path] = value
    return flat


def migrate(raw):
    """Move the keys from before the roles to the role settings they became, in raw itself, and return it:
    Codex's model and efforts to the reviewer's, while the reviewer is Codex, and a project's review =
    false to a reviewer agent of "". A role setting already set wins."""
    reviewer = raw.get("reviewer", {})
    if isinstance(reviewer, dict) and any(old in raw for old in LEGACY):
        moved = {new: raw.pop(old) for old, new in LEGACY.items() if old in raw}
        if reviewer.get("agent", "codex") == "codex":
            raw["reviewer"] = moved | reviewer
    projects = raw.get("projects")
    for project in projects.values() if isinstance(projects, dict) else ():
        movable = isinstance(project, dict) and type(project.get("review")) is bool and isinstance(project.get("reviewer", {}), dict)
        if movable and not project.pop("review"):
            project["reviewer"] = {"agent": ""} | project.get("reviewer", {})
    return raw


def problems_of(raw):
    """Every problem with a parsed config.toml, one sentence each: unknown keys and bad values."""
    raw = migrate(copy.deepcopy(raw))
    return (scope_problems("deck", deck_part(raw), "config.toml") + project_problems(raw.get("projects", {}))
            + board_table_problems("board_status", raw.get("board_status", {}))
            + board_table_problems("board_area", raw.get("board_area", {})))


def scope_problems(scope, table, where):
    """The problems with one scope's table, `where` naming it: keys named like secrets, unknown keys and
    bad values."""
    if not isinstance(table, dict):
        return [f"{where} is a table"]
    try:
        flat = flatten(scope, table, where)
    except ValueError as error:
        return [str(error)]
    found = []
    for key, value in flat.items():
        if (scope, key) not in SETTINGS and secret_problem(key, value):
            found.append(f"{where}: {secret_problem(key, value)}")
    unknown = sorted(key for key in flat if (scope, key) not in SETTINGS and not secret_problem(key, flat[key]))
    if unknown:
        found.append(f"{where}: unknown setting{'s' if len(unknown) > 1 else ''} {', '.join(unknown)}")
    for key, value in flat.items():
        if (scope, key) in SETTINGS:
            try:
                check(SETTINGS[scope, key], value)
            except ValueError as error:
                found.append(f"{where}: {error}")
    return found


def project_problems(projects):
    """The problems with the [projects.<name>] blocks, and with two of them sharing an issues repository."""
    if not isinstance(projects, dict):
        return ["projects is a table of [projects.<name>] blocks"]
    found = []
    for name, project in projects.items():
        if not NAME.fullmatch(name):
            found.append(f"[projects.{name}]: a project name is letters, digits, - and _")
        if not isinstance(project, dict) or "path" not in project:
            found.append(f"[projects.{name}] needs a path")
            if not isinstance(project, dict):
                continue
        found += scope_problems("project", {key: value for key, value in project.items() if key not in RETIRED},
                                f"[projects.{name}]")
    named = [(name, project["issues_repo"].lower()) for name, project in projects.items()
             if isinstance(project, dict) and isinstance(project.get("issues_repo"), str) and project["issues_repo"]]
    for repo in sorted({repo for _, repo in named}):
        sharing = [name for name, other in named if other == repo]
        if len(sharing) > 1:
            found.append(f"[projects.{sharing[0]}] and [projects.{sharing[1]}] both take their issues from {repo}; "
                         "a dev ticket would not know where to run")
    return found


def board_table_problems(scope, table):
    """The problems with [board_status] or [board_area] and its tables for one board each, such as
    [board_status."<owner>/<n>"]. Only board_status has settings for every board too."""
    if not isinstance(table, dict):
        return [f"{scope} is a table"]
    every = {key: value for key, value in table.items() if not isinstance(value, dict)}
    if every and scope == "board_area":
        found = ['[board_area] has one table per board, [board_area."<owner>/<number>"], and no setting for every board']
    else:
        found = scope_problems(scope, every, f"[{scope}]")
    for key, values in table.items():
        if isinstance(values, dict):
            if not BOARD.fullmatch(key):
                found.append(f'[{scope}."{key}"] names a board as "<owner>/<number>" or "<owner>/repo:<name>"')
            found += scope_problems(scope, values, f'[{scope}."{key}"]')
    return found + (twice_named(table) if scope == "board_area" else [])


def twice_named(table):
    """A problem for each [board_area] table that names a board an earlier one does, in another case: the deck would
    read one of them and `config set` would write the other."""
    first = {}
    return [f'[board_area."{first[key.lower()]}"] and [board_area."{key}"] name one board; keep one of them'
            for key, values in table.items() if isinstance(values, dict) and first.setdefault(key.lower(), key) != key]


def github_repo(url):
    """owner/name from a github.com remote URL (https, ssh or scp-like), or "" for any other remote."""
    found = re.fullmatch(r"(?:https://(?:[^@/]+@)?github\.com/|ssh://git@github\.com(?::22)?/|git@github\.com:)"
                         r"([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?", url.strip())
    return f"{found[1]}/{found[2]}" if found and found[2] not in (".", "..") else ""


@functools.cache
def remote_repo(path, remote="origin", push=False):
    """The GitHub repository of a project's remote (where it pushes, with push), read from git with no
    network call; "" when there is no such remote or it is not on github.com."""
    try:
        done = system.run(["git", "-C", str(path), "remote", "get-url", *(["--push"] if push else []), remote], capture_output=True,
                          text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return github_repo(done.stdout) if done.returncode == 0 else ""


@functools.cache
def push_address(path, remote="origin"):
    """The one URL a project's remote pushes to, as git gives it with no network call; "" when it has none or more.
    Cached per checkout and remote, so the first read in a run is kept: at the deck's start, or when a project is
    added. Accept pushes to an address that is not a GitHub repository's only when it is that first read, as it cannot
    tell which repository such an address, an SSH host alias say, reaches."""
    try:
        done = system.run(["git", "-C", str(path), "remote", "get-url", "--push", "--all", remote], capture_output=True,
                          text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    urls = done.stdout.splitlines() if done.returncode == 0 else []
    return urls[0] if len(urls) == 1 else ""


@functools.cache
def reached(path, remote="origin"):
    """What a project's remote fetches from, then each address it pushes to, as git gives them with no network call:
    ("github", its name lower-cased) for a GitHub repository, ("url", the URL) for any other, so that a relative path
    spelled like a repository's name is not taken for it; () when git gives none. Cached like push_address,
    so the deck can tell that a remote changed since it read it (__wrapped__ reads it again)."""
    urls = []
    for which in ([], ["--push", "--all"]):
        try:
            done = system.run(["git", "-C", str(path), "remote", "get-url", *which, remote], capture_output=True,
                              text=True, timeout=10, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            return ()
        if done.returncode != 0:
            return ()
        urls += done.stdout.splitlines()
    return tuple(("github", name.lower()) if (name := github_repo(url)) else ("url", url) for url in urls)


def issues_of(project):
    """The repository a project's task issues are numbered in: its issues_repo, else its own."""
    return project.get("issues_repo") or project.get("repo") or ""


def repositories(project):
    """The repositories a project's remote fetches from and pushes to, lower-cased; "" for one not on GitHub."""
    repo = project.get("repo") or ""
    return [repo.lower(), (project.get("push_repo", repo) or "").lower()]


def public(project):
    """Whether a project's issues live in another repository than its code (issues_repo). Its code
    repository is then treated as public: no issue reference, issue title or issue text reaches a branch,
    commit or pull request the deck makes there, and Accept scans what it pushes (tasks.scan). The code
    repository is where its remote pushes as well as where it fetches: a remote that fetches the issues
    repository but pushes elsewhere is public too."""
    issues = (project.get("issues_repo") or "").lower()
    pushes = {(project.get(key) or "").lower() for key in ("repo", "push_repo") if key == "repo" or project.get(key)}
    return bool(issues) and pushes != {issues}


def anchored(named):
    """A configured folder or file as an absolute path, or as it is with a ~ in front. A relative one is taken from
    CODE, whatever folder the deck runs in: a deck started there took it from there, and serves from its home. A `..`
    leads where the system takes it, out of the folder a link before it leads to. Links after the last one are not
    followed: a session may have put one where its worktree was, which tasks.open_work must see."""
    if named.startswith("~") or Path(named).is_absolute():
        return named
    steps = Path(named).parts
    up = len(steps) - steps[::-1].index("..") if ".." in steps else 0
    return str(Path(os.path.realpath(CODE.joinpath(*steps[:up]))).joinpath(*steps[up:]))


def read():
    """config.toml, parsed."""
    return tomllib.loads((HOME / "config.toml").read_text(encoding="utf-8"))


def load(raw=None):
    """The settings the deck runs with: every default, and what config.toml sets. A bad value or an unknown
    key is a ValueError naming each problem."""
    raw = read() if raw is None else raw
    found = problems_of(raw)  # first: it checks the shape (projects is a table of tables) the rest relies on
    if found:
        raise ValueError("; ".join(found))
    raw = migrate(copy.deepcopy(raw))
    for name, project in raw.get("projects", {}).items():
        for key in set(RETIRED) & set(project):
            print(f"Project {name}: '{key}' is ignored; {RETIRED[key]}", file=sys.stderr, flush=True)
    flat = flatten("deck", deck_part(raw), "")
    deck = nest("deck", flat)
    tables = {table: deep(DEFAULTS[table], deck.pop(table, {})) for table in TOP["deck"]}
    deck_roles = {role: DEFAULTS[role] | own for role, own in own_roles(flat).items()}
    projects = {}
    for name, project in raw.get("projects", {}).items():
        flat = flatten("project", {key: value for key, value in project.items() if key not in RETIRED}, name)
        project = nest("project", flat)
        merged = (PROJECT | {"skills_path": deck.get("skills_path", "")} | project
                  | {table: PROJECT[table] | project.get(table, {}) for table in TOP["project"]}
                  | roles(deck_roles, own_roles(flat)) | {"agents": deep(tables["agents"], project.get("agents", {}))})
        path = Path(anchored(project["path"])).expanduser()
        merged |= {"sandbox_read": [anchored(folder) for folder in merged["sandbox_read"]],
                   "settings": merged["settings"] and anchored(merged["settings"])}
        projects[name] = merged | {"path": path, "repo": remote_repo(str(path), merged["remote"]),
                                   "push_repo": remote_repo(str(path), merged["remote"], push=True),
                                   "push_address": push_address(str(path), merged["remote"]),
                                   "reached": reached(str(path), merged["remote"])}
    # GitHub logins ignore case, and the board names its boards in lower case.
    board_status = {key.lower() if isinstance(value, dict) else key: value for key, value in raw.get("board_status", {}).items()}
    board_area = {key.lower(): value for key, value in raw.get("board_area", {}).items()}
    return DEFAULTS | deck | tables | deck_roles | {"board_status": board_status, "board_area": board_area, "projects": projects}


def night(cfg):
    """The night the usage rule uses, as (start, end) minutes after midnight, or None when it is off."""
    text = cfg.get("night", DEFAULTS["night"])
    if not text:
        return None
    start, end = (int(part[:2]) * 60 + int(part[3:]) for part in text.split("-"))
    return start, end


# config.toml, written from SCHEMA

def toml_string(text):
    """A TOML basic string. JSON's escapes are not enough: it writes a character outside the BMP, such
    as an emoji in a folder name, as two surrogate escapes, which TOML refuses."""
    escapes = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n", "\f": "\\f", "\r": "\\r"}
    return '"' + "".join(escapes.get(char) or (f"\\u{ord(char):04X}" if ord(char) < 0x20 or ord(char) == 0x7F else char)
                         for char in text) + '"'


def toml_key(key):
    return key if re.fullmatch(r"[A-Za-z0-9_-]+", key) else toml_string(key)


def toml_value(value):
    """Any value tomllib reads, written back as TOML."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, str):
        return toml_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return {"inf": "inf", "-inf": "-inf", "nan": "nan"}.get(repr(value), repr(value))
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time)):
        return value.isoformat()
    if isinstance(value, list):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        return "{" + ", ".join(f"{toml_key(key)} = {toml_value(item)}" for key, item in value.items()) + "}"
    raise ValueError(f"Cannot write {type(value).__name__} to TOML")


def line(item, flat, width=34):
    """One setting's line: uncommented when it is set, its commented default otherwise, with its help."""
    if item.key in flat:
        text = f"{toml_key_dotted(item.key)} = {toml_value(flat[item.key])}"
    else:
        text = f"# {toml_key_dotted(item.key)} = {toml_value(item.default)}"
    return f"{text.ljust(width)} # {item.help}" + (f", e.g. {toml_value(item.example)}" if item.example else "")


def toml_key_dotted(key):
    return ".".join(toml_key(part) for part in key.split("."))


def kept(table, known):
    """Lines for the keys of a table that SCHEMA does not name, as they were parsed."""
    return [f"{toml_key(key)} = {toml_value(value)}" for key, value in table.items() if key not in known]


HEADER = re.compile(r"\s*\[\[?\s*([^\]]+?)\s*\]\]?\s*(?:#.*)?")


def header_root(text):
    """The first key of a [table] header: projects in [projects.x], board_status in [ "board_status" ]."""
    found = re.match(r'"((?:[^"\\]|\\.)*)"|\'([^\']*)\'|([A-Za-z0-9_-]+)', text)
    return next((part for part in found.groups() if part is not None), "") if found else ""


def foreign_sections(text):
    """The [table] sections of config.toml that are not the deck's, kept as written, and their roots."""
    known = {"projects", "board_status", "board_area", *TABLES["deck"]}
    sections, roots, current = [], set(), None
    for row in text.splitlines():
        found = HEADER.fullmatch(row)
        if found:
            root = header_root(found[1])
            current = [] if root not in known else None
            if current is not None:
                sections.append(current)
                roots.add(root)
        if current is not None:
            current.append(row)
    return ["\n".join(section).rstrip() for section in sections], roots


def render(raw, text=""):
    """config.toml from its parsed settings: every setting of SCHEMA in its place, set ones uncommented
    and the rest as commented defaults, each with its help. Keys the deck does not know are kept: those
    of a [table] of their own as written in `text`, the rest as parsed. Free comments are not kept."""
    sections, roots = foreign_sections(text)
    deck = deck_part(raw)
    flat = flatten("deck", {key: value for key, value in deck.items() if key in TABLES["deck"] or ("deck", key) in SETTINGS}, "")
    out = ["# FinkyDeck's settings. Every setting is optional; the commented values are the defaults.",
           "# VS Code's FinkyDeck: Settings tab edits this file, and comments other than these are not kept.", ""]
    group = None
    for item in SCHEMA:
        if item.scope != "deck":
            continue
        if item.group != group:
            group = item.group
            out += ["", f"# {group}"] if group != "Work" else [f"# {group}"]
        out.append(line(item, flat))
    other = kept({key: value for key, value in deck.items() if key not in roots}, {*TABLES["deck"], *(k for s, k in SETTINGS if s == "deck")})
    if other:
        out += ["", "# Not settings of the deck; kept as they were", *other]
    projects = raw.get("projects") or {}
    if not projects:
        out += ["", "# One block per repository the deck works in. In VS Code, \"FinkyDeck: Add workspace folder as project\"",
                "# adds one; so does `python3 -m deck add-project <path>`. Only path is required:", "#",
                "# [projects.example]", '# path = "~/projects/example"']
    for name, project in projects.items():
        project = {key: value for key, value in project.items() if key not in RETIRED}
        flat = flatten("project", {key: value for key, value in project.items()
                                   if key in TABLES["project"] or ("project", key) in SETTINGS}, name)
        out += ["", f"[projects.{toml_key(name)}]"]
        out += [line(item, flat) for item in SCHEMA if item.scope == "project"]
        out += kept(project, {*TABLES["project"], *(k for s, k in SETTINGS if s == "project")})
    table = raw.get("board_status") or {}
    status_keys = [item for item in SCHEMA if item.scope == "board_status"]
    top = {key: value for key, value in table.items() if not isinstance(value, dict)}
    out += ["", "# The Status a task sets on its board card. A [board_status.\"<owner>/<n>\"] table sets it for one board.",
            "[board_status]" if top else "# [board_status]"]
    out += [line(item, table) for item in status_keys]
    out += kept(top, set(STATUS))
    out += board_tables("board_status", table)
    area = raw.get("board_area") or {}
    out += ["", "# The field that holds a ticket's area, one table per board; a board with no table has none."]
    loose = kept({key: value for key, value in area.items() if not isinstance(value, dict)}, ())
    out += ["[board_area]", *loose] if loose else []  # no setting, but load says so and names it
    out += board_tables("board_area", area) or ['# [board_area."<owner>/<n>"]', line(SETTINGS["board_area", "field"], {})]
    if sections:
        out += ["", "# Not settings of the deck; kept as they were", *sections]
    return "\n".join(out) + "\n"


def board_tables(scope, table):
    """Lines for the tables a scope has for one board each, with what they set; one that sets nothing is left out."""
    out, known = [], [item for item in SCHEMA if item.scope == scope]
    for key, values in table.items():
        if isinstance(values, dict) and values:
            out += ["", f"[{scope}.{toml_string(key)}]"]
            out += [line(item, values) for item in known if item.key in values]
            out += kept(values, {item.key for item in known})
    return out


TEMPLATE = render({})  # what `deck init` writes: every setting at its default, commented out
EXAMPLE = render({"projects": {"example": {"path": "~/projects/example"}}})  # config.example.toml


def clean(value):
    """A parsed config with its empty tables dropped, for comparing what two files mean."""
    if isinstance(value, dict):
        return {key: clean(item) for key, item in value.items() if not (isinstance(item, dict) and not clean(item))}
    return value


def make_home():
    """Make the deck's home yours alone, as system.private_folder makes a folder: on Windows one there already is
    made yours alone too, or refused."""
    HOME.parent.mkdir(parents=True, exist_ok=True)
    system.private_folder(HOME)


@contextlib.contextmanager
def locked():
    """config.lock, held from a read of config.toml to its replace, so two writers both keep theirs."""
    make_home()
    with system.locked(HOME / "config.lock"):
        yield


def write_private(path, text, replace=False):
    """Write a file only you can read, in one step: mode 0600, or on Windows made yours alone as it is made.
    Without replace, refuse one that exists. With it, the text goes to a temporary file made now, never one left
    there, which whoever has it open would read, that then takes the file's place. A file not fully written is
    removed."""
    made = path.with_name(f"{path.name}.{os.getpid()}.tmp") if replace else path
    if replace:
        made.unlink(missing_ok=True)
    with os.fdopen(system.open_private(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL), "w", encoding="utf-8") as file:
        written(file, made, text)
    if replace:
        made.replace(path)


def written(file, path, text):
    """Write `text` to the file just made at `path`; remove it if that fails."""
    try:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    except BaseException:
        file.close()
        path.unlink(missing_ok=True)
        raise


# The reviewers a first run picks from, first come first: an agent other than the worker, so Claude and Codex keep
# the pairing the deck has always had.
FIRST_REVIEWERS = ("codex", "copilot", "claude")


def first_roles(found):
    """The roles a first run writes for the agents `found` usable, as config.toml's [worker] and [reviewer]: the
    first of WORKERS found works, and the first other agent of FIRST_REVIEWERS reviews. One agent alone takes both
    roles, with no model set for either: its reviews then run on the model its worker runs (tasks.worker_model), so
    the reviewer is as capable as the worker. {} when no agent found can work: the defaults stay."""
    worker = next((name for name in WORKERS if name in found), None)
    if worker is None:
        return {}
    reviewer = next((name for name in FIRST_REVIEWERS if name in found and name != worker), worker)
    return {"worker": {"agent": worker}, "reviewer": {"agent": reviewer}}


def init(port=None, roles=None):
    """Write a commented config.toml, mode 0600, unless the deck's home already has one, with `roles` set
    (first_roles). Returns its path and whether it was written now. It holds config.lock, as rewrite does when it
    writes the first config.toml, so neither replaces the other's."""
    path = HOME / "config.toml"
    port = int(port) if port else None
    with locked():
        try:
            write_private(path, render(({"port": port} if port and port != DEFAULTS["port"] else {}) | (roles or {})))
        except FileExistsError:
            return path, False
    return path, True


def rewrite(change, roles=dict):
    """Apply `change` to the parsed config.toml and write the file again from SCHEMA, under the lock, in
    one step, keeping the file it replaces as config.toml.bak. `change(raw)` edits raw in place and may
    raise ValueError to refuse. The new file must mean what raw then holds, or nothing is written. With no
    config.toml yet, the change applies to a new one that sets what `roles()` gives (first_roles), and a
    refused change writes none."""
    path = HOME / "config.toml"
    first = {} if path.exists() else roles()
    with locked():
        new = not path.exists()
        text = render(first) if new else path.read_text(encoding="utf-8")
        try:
            raw = tomllib.loads(text)
        except tomllib.TOMLDecodeError as error:
            raise ValueError(f"{path} is not valid TOML ({error}); fix it by hand first") from None
        if not isinstance(raw.get("projects", {}), dict) or not all(isinstance(p, dict) for p in raw.get("projects", {}).values()):
            raise ValueError(f"{path}: projects is a table of [projects.<name>] blocks; fix it by hand first")
        for scope in ("board_status", "board_area"):
            if not isinstance(raw.get(scope, {}), dict):
                raise ValueError(f"{path}: {scope} is a table; fix it by hand first")
        migrate(raw)
        change(raw)
        for project in raw.get("projects", {}).values():
            for key in RETIRED:
                project.pop(key, None)
        written = render(raw, text)
        try:
            same = clean(tomllib.loads(written)) == clean(raw)
        except tomllib.TOMLDecodeError:
            same = False
        if not same:
            raise ValueError(f"Could not write {path} again without changing what it says; edit it by hand")
        if not new:
            write_private(HOME / "config.toml.bak", text, replace=True)
        write_private(path, written, replace=True)
    return raw


def scope_table(raw, scope, project=None, board=None, create=False):
    """The table of raw a scope's setting lives in: the top level, a project's block, or a board's
    [board_status] or [board_area] table."""
    if scope == "deck":
        return raw
    if scope == "project":
        projects = raw.get("projects") or {}
        if not isinstance(project, str) or project not in projects:
            raise ValueError(f"There is no project named {project}")
        return projects[project]
    table = raw.setdefault(scope, {})
    if board in (None, "") and scope == "board_status":
        return table
    if not isinstance(board, str) or not BOARD.fullmatch(board):
        raise ValueError('A board is named "<owner>/<number>" or "<owner>/repo:<name>"')
    board = board.lower()
    if scope == "board_area" and twice_named(table):
        raise ValueError("; ".join(twice_named(table)))
    found = next((key for key in table if isinstance(table[key], dict) and key.lower() == board), None)
    if found is None:
        if not create:
            return {}
        found = board
        table[found] = {}
    return table[found]


def setting(scope, key):
    item = SETTINGS.get((scope, key)) if isinstance(scope, str) and isinstance(key, str) else None
    if item is None:
        raise ValueError(f"{key} is not a {scope} setting" if scope in SCOPES else f"The scope is {', '.join(SCOPES)}")
    return item


def set_value(scope, key, value, project=None, board=None, roles=dict):
    """Set one setting in config.toml, or with value None go back to its default. Returns the setting.
    The value is checked against SCHEMA first, and a refusal is a ValueError that says why. A config.toml
    this writes first also sets what `roles()` gives (rewrite)."""
    item = setting(scope, key)
    if value is not None:
        check(item, value)
    elif key == "path":
        raise ValueError("A project needs its path; remove the project instead")
    if key == "path":
        # A task keeps the worktree it made under the old checkout, and the deck reads it through the
        # project's path: moving the checkout under it would cut the task off from its work.
        busy = open_tasks(project)
        if busy:
            raise ValueError(f"Project {project} has unfinished task{'s' if len(busy) > 1 else ''} "
                             f"{', '.join(f'#{number}' for number in busy)}; finish or reject "
                             f"{'them' if len(busy) > 1 else 'it'} before moving its checkout")

    def change(raw):
        table = scope_table(raw, scope, project, board, create=value is not None)
        role, _, sub = key.partition(".")
        before = role_agents(raw, role) if role in ROLES and sub == "agent" else None
        *names, last = key.split(".")
        for name in names:
            if not isinstance(table.get(name), dict):
                table[name] = {}
            table = table[name]
        if value is None:
            table.pop(last, None)
        else:
            table[last] = value
        if before is not None:
            clear_models(raw, role, before)
    rewrite(change, roles)
    return item


def role_agents(raw, role):
    """A role's agent in a parsed config.toml, as {"": the deck's, name: each project's}."""
    def own(table):
        inner = table.get(role) if isinstance(table, dict) else None
        return inner.get("agent") if isinstance(inner, dict) else None
    deck = own(raw)
    deck = SETTINGS["deck", f"{role}.agent"].default if deck is None else deck
    projects = raw.get("projects") or {}
    return {"": deck} | {name: deck if own(project) is None else own(project) for name, project in projects.items()}


def clear_models(raw, role, before):
    """Drop the role's model wherever its agent changed: a model names one agent's model."""
    for name, agent in role_agents(raw, role).items():
        table = raw if name == "" else raw["projects"][name]
        inner = table.get(role)
        if agent != before.get(name) and isinstance(inner, dict):
            inner.pop("model", None)


def open_tasks(name):
    """The ids of the deck's tasks that still need their project: unfinished ones, and merged ones whose
    tickets wait to be unblocked."""
    found = []
    for path in sorted((HOME / "tasks").glob("*/task.json")):
        try:  # read here: deck.tasks imports this module
            task = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if task.get("project") == name and (task.get("state") not in ("merged", "rejected", "closed")
                                            or task.get("unblock") == "pending"):
            found.append(task.get("id"))
    return found


def remove_project(name):
    """Remove a [projects.<name>] block from config.toml. Refused while the deck has an unfinished task
    in it: that task would have nowhere to go on."""
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise ValueError(f"There is no project named {name}")
    busy = open_tasks(name)
    if busy:
        raise ValueError(f"Project {name} has unfinished task{'s' if len(busy) > 1 else ''} "
                         f"{', '.join(f'#{number}' for number in busy)}; finish or reject {'them' if len(busy) > 1 else 'it'} first")

    def change(raw):
        if name not in (raw.get("projects") or {}):
            raise ValueError(f"There is no project named {name}")
        del raw["projects"][name]
    rewrite(change)


def schema_json():
    """SCHEMA as the Settings tab reads it; warn as {value: sentence}."""
    return [{key: dict(value) if key == "warn" else list(value) if isinstance(value, tuple) else value
             for key, value in item._asdict().items() if value not in (None, "", ())} | {"default": item.default}
            for item in SCHEMA]


def risks(project):
    """What a loaded project's settings risk, as (key, sentence) for each value its setting warns of."""
    found = []
    for item in SCHEMA:
        if item.scope == "project" and item.warn:
            table, _, sub = item.key.partition(".")
            value = (project.get(table) or {}).get(sub) if sub else project.get(item.key)
            found += [(item.key, sentence) for warned, sentence in item.warn if value == warned]
    return found


def values_of(raw):
    """What config.toml sets, by scope and dotted key: {deck, projects: {name: ...}, board_status: {"": ..., key: ...},
    board_area: {key: ...}}.
    Values the deck does not know are left out."""
    def known(scope, table):
        try:
            flat = flatten(scope, table if isinstance(table, dict) else {}, "")
        except ValueError:
            return {}
        return {key: value for key, value in flat.items() if (scope, key) in SETTINGS}
    raw = migrate(copy.deepcopy(raw))
    status = raw.get("board_status") if isinstance(raw.get("board_status"), dict) else {}
    area = raw.get("board_area") if isinstance(raw.get("board_area"), dict) else {}
    return {"deck": known("deck", deck_part(raw)),
            "projects": {name: known("project", project) for name, project in (raw.get("projects") or {}).items()
                         if isinstance(project, dict)} if isinstance(raw.get("projects"), dict) else {},
            "board_status": {"": known("board_status", {k: v for k, v in status.items() if not isinstance(v, dict)})}
            | {key.lower(): known("board_status", values) for key, values in status.items() if isinstance(values, dict)},
            "board_area": {key.lower(): known("board_area", values) for key, values in area.items() if isinstance(values, dict)}}


def select_names(fields):
    """The names of a saved board's single-select fields, or None when it lists none that can be read."""
    selects = fields.get("selects")
    if not isinstance(selects, list):
        return None
    names = [field.get("name") if isinstance(field, dict) else None for field in selects]
    return names if all(isinstance(name, str) for name in names) else None


def cached_boards():
    """The boards the deck has read, from its copies in <home>/boards: their key, title, Status options and the names of
    their single-select fields, for the Settings tab's Board status and Board area choices. The names are None where the copy
    lists no fields that can be read, as one an earlier version saved."""
    found = []
    for path in sorted((HOME / "boards").glob("*.json")) if (HOME / "boards").is_dir() else ():
        try:
            entry = json.loads(path.read_text(encoding="utf-8"))
            project = entry["project"]
            fields = entry.get("fields") or {}
            options = [option["name"] for option in (fields.get("status") or {}).get("options") or []]
            if BOARD.fullmatch(str(project.get("key", ""))) and all(isinstance(name, str) for name in options):
                found.append({"key": project["key"], "title": str(project.get("title") or ""), "statuses": options,
                              "selects": select_names(fields)})
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return found


def get():
    """`deck config get --json`: the schema, what config.toml sets, its path, the problems with it and the
    boards whose Status options and fields are known. Reads only the file and those copies; the deck need not run."""
    path = HOME / "config.toml"
    raw, problems = {}, []
    if path.is_file():
        try:
            raw = read()
            problems = problems_of(raw)
        except (OSError, UnicodeError, tomllib.TOMLDecodeError) as error:
            problems = [f"{path} could not be read: {error}"]
    return {"schema": schema_json(), "values": values_of(raw), "path": str(path), "exists": path.is_file(), "problems": problems,
            "boards": cached_boards(), "restart": list(RESTART)}


def add_project(folder, name=None, roles=dict):
    """Add a [projects.<name>] block for a git checkout to config.toml, writing the config first if there
    is none, with what `roles()` gives (first_roles), once the checkout is found good. The name defaults to
    the checkout's folder name; one in use, or a checkout already listed, is refused. Returns the project's
    name, path and GitHub repository."""
    given = Path(folder).expanduser()
    if not given.is_dir():
        raise ValueError(f"{given} is not a folder")
    try:
        done = system.run(["git", "-C", str(given), "rev-parse", "--show-toplevel"], capture_output=True,
                          text=True, timeout=10, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        raise ValueError(f"Could not run git in {given}: {error}") from None
    if done.returncode != 0 or not done.stdout.strip():
        raise ValueError(f"{given} is not in a git repository")
    top = Path(done.stdout.strip()).resolve()
    name = name or re.sub(r"[^a-z0-9_-]+", "-", top.name.lower()).strip("-_")
    if not NAME.fullmatch(name or ""):
        raise ValueError(f"A project name is letters, digits, - and _, starting with a letter or digit; not {name!r}")
    path, _ = init(roles={} if (HOME / "config.toml").exists() else roles())
    with locked():
        text = path.read_text(encoding="utf-8")
        projects = tomllib.loads(text).get("projects", {})
        if name in projects:
            raise ValueError(f"There is already a project named {name}; pick another with --name")
        for other, project in projects.items():
            if isinstance(project, dict) and Path(anchored(str(project.get("path", "")))).expanduser().resolve() == top:
                raise ValueError(f"{top} is already the project {other}")
        added = f"{text.rstrip(chr(10))}\n\n[projects.{name}]\npath = {toml_string(str(top))}\n".lstrip("\n")
        if tomllib.loads(added).get("projects", {}).get(name, {}).get("path") != str(top):
            raise ValueError(f"Could not add [projects.{name}] to {path}; add it by hand")
        write_private(path, added, replace=True)
    return {"name": name, "path": str(top), "repo": remote_repo(str(top))}
