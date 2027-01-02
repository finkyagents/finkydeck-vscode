"""FinkyDeck: queue work for Claude background sessions and review it in one place."""
import sys

# Before any of the deck's own imports: deck.system, which every module reaches, holds macOS's and Windows's
# calls, and elsewhere importing it would end the deck with a traceback. WSL is Linux to Python.
if sys.platform not in ("darwin", "win32"):
    sys.exit("FinkyDeck runs on macOS and Windows in this release. Linux and WSL are not supported.")

from . import system  # it imports on an older Python too, so the check below can name the install

# macOS's own python3 is older, and may be the one that runs this.
if sys.version_info < (3, 11):  # noqa: UP036 -- before the other imports, which need 3.11 (tomllib)
    sys.exit(f"The deck needs Python 3.11 or newer; {sys.executable} is {sys.version.split()[0]}. "
             f"Install one: {system.INSTALL['python']}.")

import argparse
import concurrent.futures
import json
import os
import re
import shutil
import subprocess
import time
import webbrowser
from pathlib import Path

from . import (
    board_signin,
    config,
    copilot,
    github,
    keep,
    notify,
    onboard,
    parents,
    preflight,
    redact,
    reviewers,
    tasks,
    tokens,
    tools,
    vsix,
    web,
    workers,
)

LABEL = web.LABEL


def working_directory(root=None):
    """Where launchd starts the deck. A deck run from the copy VS Code keeps in <home>/runtime/<version>
    starts from runtime/current, so the next version VS Code installs is the one launchd starts. The path
    is built, not read back: getcwd and resolve() both see through the link."""
    root = root or Path(__file__).resolve().parents[1]
    runtime = config.HOME / "runtime"
    if (root / "deck" / "VERSION").is_file() and root.parent == runtime.resolve():
        return runtime / "current"
    return root


def forget_code_path():
    """Put back the PYTHONPATH that VS Code was given, kept in FINKYDECK_PYTHONPATH, in place of the one it starts the
    deck with so that it finds its code from any folder, and drop the PYTHONSAFEPATH beside that. Those two are for this
    process alone: a project's own Python, in an agent's session or a test run, would find the deck's modules through
    them. The deck loads nothing from yours, where an empty or relative folder would name one in its home."""
    yours = os.environ.pop("FINKYDECK_PYTHONPATH", "")
    code = os.environ.get("PYTHONPATH")
    if not code or Path(code).resolve() != config.CODE:
        return
    os.environ.pop("PYTHONSAFEPATH", None)
    if yours:
        os.environ["PYTHONPATH"] = yours
    else:
        del os.environ["PYTHONPATH"]


def install():
    """Keep the deck and its loop running whenever you are logged in. Its PATH holds the folders of the
    commands it needs and of each agent command line found, so a task that needs an agent finds it. Each
    folder is made absolute: launchd starts the deck in another folder, where a relative one names nothing.
    Windows has none to install, which is said before anything is looked for."""
    system.check_service()
    found = {name: shutil.which(name) for name in (*web.NEEDED, *web.AGENTS)}
    missing = [name for name in web.NEEDED if not found[name]]
    if missing:
        raise ValueError(f"`deck install` puts the folders of {', '.join(web.NEEDED)} on the deck's PATH, and cannot "
                         f"find {', '.join(missing)} on this one")
    folders = [str(Path(where).absolute().parent) for where in found.values() if where]
    environment = {"PATH": os.pathsep.join(dict.fromkeys([*folders, *system.SYSTEM_PATH])), "FINKYDECK_HOME": str(config.HOME)}
    path = system.install_service(LABEL, [sys.executable, "-m", "deck", "serve"], working_directory(), environment,
                                  config.HOME / "deck.log")
    print(f"Installed {path}")


def check(name, label, ok, fix="", detail="", action=None):
    """A row of doctor's report. `action` names what Setup in VS Code offers in place of a command line `fix`."""
    row = {"id": name, "label": label, "ok": bool(ok), "fix": "" if ok else fix, "detail": detail}
    return row | {"action": action} if action and not ok else row


def command(args, timeout=20):
    """A command's exit code and its output, both streams; (None, why) when it could not run."""
    try:
        done = system.run(args, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as error:
        return None, str(error)
    return done.returncode, done.stdout + done.stderr


def github_remote(name, project):
    """Whether a project's remote is on GitHub, as (check). The fix points a remote that exists elsewhere
    at GitHub with set-url, since git refuses to add a remote by a name it already has."""
    folder, remote = project["path"], project["remote"]
    verb = "set-url" if command(["git", "-C", str(folder), "remote", "get-url", remote], 10)[0] == 0 else "add"
    return check(f"project-{name}", f"Project {name}: {folder} on GitHub", project["repo"],
                 f"git -C {folder} remote {verb} {remote} https://github.com/OWNER/NAME.git",
                 project["repo"] or f"its {remote} remote is not on github.com")


def warnings(name, project):
    """A check per value of the project's settings that risks something: it passes, marked warn, so doctor
    names the risk without failing on a value the owner may have chosen on purpose."""
    return [{"id": f"warn-{name}-{key}", "label": f"Project {name}: {sentence}", "ok": True, "warn": True,
             "fix": f"choose another {key} under [projects.{name}] unless you mean it", "detail": ""}
            for key, sentence in config.risks(project)]




def skill_checks(cfg, name):
    """A check per skill the project names under workflows: found where a Claude session's skill is looked for, so a
    misspelt name shows before a task starts, not inside its session."""
    project, where = cfg["projects"][name], config.HOME / "config.toml"
    try:
        found = tasks.unfound_skills(cfg, name)
    except tools.Hold as problem:
        return [check(f"skills-path-{name}", f"Project {name}: {problem}", False,
                      f"correct skills_path or base under [projects.{name}], or the deck's, in {where}")]
    except OSError as problem:
        return [check(f"skills-read-{name}", tasks.unreadable(name, problem), False,
                      "let the user the deck runs as read that folder, then run doctor again")]
    if found is None:
        return []
    unfound, skills, commands = found

    def looked(skill):
        return f"Looked for {skill}/SKILL.md in {', '.join(skills)}, and for {skill}.md in {' and '.join(commands)}"
    return [check(f"skill-{name}-{kind}", tasks.unfound(cfg, name, kind, skill, kind not in unfound), kind not in unfound,
                  f"correct workflows.{kind} under [projects.{name}] in {where}, or add the skill", looked(skill) if kind in unfound else "")
            for kind, skill in project["workflows"].items() if skill]


def warn(name, label, fix, detail="", optional=False):
    """A check that warns and passes: one Setup in the sidebar shows from its own GitHub rows instead. An `optional`
    one Setup lists as an offer, apart from the rows the deck needs fixed."""
    return {"id": name, "label": label, "ok": True, "warn": True, "fix": fix, "detail": detail,
            **({"optional": True} if optional else {})}


# What an installation lacks that keeps a board from the App, from github.access: what it lacks, and the fix.
GRANTS = {"no_projects": ("write access to the organization's Projects",
                          lambda owner, url: f"accept the App's requested permissions at {url}, or ask an owner of {owner} to"),
          "no_issue_fields": ("the organization's Issue fields permission (read), which a board's Priority needs",
                              github.issue_fields_fix)}
OWN_BOARD = "Project {project}: {owner} is a personal account, and no GitHub App can reach its Projects boards"


def github_signin(cfg, access=True):
    """The GitHub App's client id and the sign-in, as checks that warn while missing: Setup in the sidebar offers each
    as a step of its own, with the App's access to each project, so a failing check would show it twice. Reads
    whether the Keychain holds a sign-in, never a token. Signed in, each installation that lacks a permission the
    App asks for warns too, with the page it is granted on, unless `access` is false."""
    app, signin = "GitHub App client id (github_app_client_id)", "Signed in to GitHub with the App"
    if not cfg["github_app_client_id"]:
        return [warn("github-app", "No GitHub App yet: create your account's GitHub App, which names its client id "
                     "(github_app_client_id)", system.deck_line("app create [--org ORG]"), "deck signin needs it"),
                warn("github-signin", signin, "create the GitHub App first", "it waits for the GitHub App")]
    try:
        signed = github.status()["signed_in"]
    except tools.Hold as problem:
        return [check("github-app", app, True), warn("github-signin", signin, system.deck_line("signin"), str(problem))]
    if not signed:
        return [check("github-app", app, True), warn("github-signin", signin, system.deck_line("signin"))]
    return [check("github-app", app, True), check("github-signin", signin, True), *(grant_checks(cfg) if access else [])]


def grant_checks(cfg):
    """A warning for each installation that lacks a permission of GRANTS, as the App's access check finds it, or one
    saying the check did not finish."""
    answer = web.access_view(cfg)
    if answer["error"]:
        return [warn("github-access", "The GitHub App's access to each project was checked", "run doctor again once GitHub answers",
                     answer["error"])]
    return [warn(f"github-{row['problem']}-{row['owner']}",
                 f"Project {row['project']}: the GitHub App's installation on {row['owner']} lacks {GRANTS[row['problem']][0]}",
                 GRANTS[row["problem"]][1](row["owner"], row["url"]))
            for row in answer["projects"] if row["problem"] in GRANTS] + own_board_checks(answer["projects"])


def own_board_checks(rows):
    """A check for each personal account a project's issues are in: whether the deck is signed in for its Projects
    boards. It warns and passes while not, as the repository's issues make a board without it."""
    found = []
    for row in rows:
        if row["problem"] != "user_board":
            continue
        name, label, fix = f"github-user_board-{row['owner']}", OWN_BOARD.format(**row), system.deck_line("board signin [--private]")
        try:
            signed = board_signin.status()["signed_in"]
        except tools.Hold as problem:
            found.append(warn(name, label, fix, str(problem)))
            continue
        found.append(check(name, f"Signed in for the Projects boards of {row['owner']}, a personal account", True) if signed else
                     warn(name, label, f"{fix}, or move the board to an organization", "its repositories' issues make a board without it"))
    return found


def copilot_checks(cfg):
    """Whether Copilot is signed in for each project whose worker or reviewer is Copilot, once it is on the deck's
    PATH. Its agent row (agent_checks) says whether it is installed."""
    on_it = [(name, project) for name, project in cfg["projects"].items()
             if workers.of(cfg, name).name == "copilot" or reviewers.chosen(project)[0].name == "copilot"]
    return copilot_signins(on_it) if on_it and system.program("copilot") else []


def copilot_signins(on_it):
    """Whether Copilot is signed in as each project's turns and reviews start it: with that project's own pass_env.
    Its sign-in is looked for where Copilot looks for one (deck.copilot.signed_in), which shows no token. Projects
    that give Copilot the same environment share one look, and the looks run at once, so doctor waits as long as the
    slowest, which keeps to one time limit for all its Keychain and gh calls, however many projects there are."""
    envs = {name: tools.agent_env("copilot", project["pass_env"]) for name, project in on_it}
    distinct = {json.dumps(env, sort_keys=True): env for env in envs.values()}
    with concurrent.futures.ThreadPoolExecutor(len(distinct)) as pool:
        said = dict(zip(distinct, pool.map(copilot.signed_in, distinct.values()), strict=True))
    return [copilot_signin(name, said[json.dumps(env, sort_keys=True)]) for name, env in envs.items()]


def copilot_signin(name, signed):
    """The project's row for what deck.copilot.signed_in said. One the deck cannot read fails here, unlike at a
    start: doctor does not call signed in what it could not see. On Windows it warns instead, since Credential
    Manager tells whether it keeps Copilot's credential only by handing it over, which the deck does not ask for."""
    why = {False: "Copilot has no token in its environment and no account `copilot login` stored with its credential, "
                  "and gh is not signed in",
           None: "The deck cannot tell: Copilot's config.json cannot be read, the Keychain cannot be asked for its "
                 "credential or Copilot keeps it as plain text, or `gh auth token` did not answer"}
    label = f"Project {name}: Copilot CLI signed in"
    if signed is None and system.WINDOWS:
        return warn(f"copilot-signin-{name}", label, "copilot login",
                    "The deck cannot tell: `gh auth token` did not answer, or gh is not signed in and either Copilot's "
                    "config.json cannot be read or it names an account `copilot login` stored, whose credential the deck "
                    "cannot ask Windows Credential Manager about without reading it. A turn or review that finds none "
                    "says so", optional=True)
    return check(f"copilot-signin-{name}", label, signed, "copilot login", why.get(signed, ""))


def bypass_checks(cfg):
    """Whether Claude Code records that you accepted its bypassPermissions disclaimer, once a project runs Claude's
    background sessions in that mode: until you do, `claude --bg` refuses them. It warns and passes while not."""
    on_it = [name for name, project in cfg["projects"].items()
             if project["permission_mode"] == "bypassPermissions" and workers.of(cfg, name).name == "claude"]
    if not on_it:
        return []
    label = f"Claude Code's bypassPermissions disclaimer accepted, for the sessions of {', '.join(on_it)}"
    if tools.bypass_accepted():
        return [check("claude-bypass", label, True)]
    return [warn("claude-bypass", label, tools.BYPASS_ACCEPT, "run it once in a terminal and accept the disclaimer: "
                 f"until then Claude Code starts no background session in bypassPermissions ({tools.BYPASS_SETTING})", optional=True)]


def agent_checks(cfg):
    """A row per agent command line: whether it is installed, its version, whether its status command's exit code says
    it is signed in, and the roles it can take. One that a role of the deck or of a project runs warns while it is
    missing or signed out, with its fix, and passes: the deck runs with no agent and holds only the tasks that need one.
    It fails while it cannot be given a prompt (tools.cannot_work) or is older than the deck needs, which only warns for
    one no role runs, as an unread version does.
    The row of an installed one has its `version`, "" unread, which Setup in VS Code shows whether or not it passes.
    Copilot has no status command; its sign-in is read for each project that runs it (copilot_checks)."""
    found = tools.agents(tuple(config.AGENTS), tasks.passed_env(cfg) if cfg else ())
    uses = role_uses(cfg)
    return [agent_check(name, found[name], uses.get(name, [])) for name in config.AGENTS]


def role_uses(cfg):
    """Which roles run each agent, as {agent: ["the deck's worker", "project demo's reviewer", ...]}."""
    uses = {}
    if cfg is None:
        return uses
    owners = [("the deck's", cfg), *((f"project {name}'s", project) for name, project in cfg["projects"].items())]
    for owner, table in owners:
        for role in config.ROLES:
            agent = (table.get(role) or {}).get("agent")
            if agent:
                uses.setdefault(agent, []).append(f"{owner} {role}")
    return uses


def agent_check(name, found, uses):
    """The row of agent `name`, from what deck.tools.agents found of it and the roles that run it (role_uses)."""
    signed = {True: "signed in", False: "signed out", None: "sign-in read for each project that runs it"
              if name not in tools.AGENT_LOGIN else "sign-in unknown"}[found["signed_in"]]
    version = found["version"]
    unfit, does = tools.cannot_work(name, found["path"]), "work and review" if name in config.WORKERS else "review"
    state = f"installed, {version or 'version unknown'}, {signed}; can {does}" if found["path"] else f"not installed; can {does}"
    old = tools.older(name, version)
    if unfit:
        state, fix = f"found, but it cannot {does.replace('and', 'or')}", system.INSTALL[name]
    elif old:
        fix = system.update_command(name, found["path"])
    elif uses and (not found["path"] or found["signed_in"] is False):
        fix = tools.AGENT_LOGIN[name][1] if found["path"] else system.INSTALL[name]
    else:
        fix = f"run `{name} --version` to see why it says no version" if found["path"] and not version else ""
    row = check(f"agent-{name}", f"Agent {name}: {state}", not ((unfit or old) and uses), fix,
                "; ".join(filter(None, (unfit or (tools.too_old(name, version) if old else ""), ", ".join(uses)))))
    if found["path"]:
        row["version"] = version
    elif uses:  # apart from `detail`, which the sidebar shows
        row["searched"] = [redact.redact(folder) for folder in system.path_folders()]
    return row | {"warn": True, "fix": fix} if row["ok"] and fix else row


def doctor(access=True):
    """What the deck needs and whether it has it, each with how to fix it: Python, the commands it runs,
    config.toml, each agent command line (agent_checks), the GitHub App's client id and sign-in, and each
    project's checkout, GitHub remote and setup: Claude Code trusts its folders, its issues repository has the deck's labels (preflight)
    and Claude Code can find each skill it names under workflows. A setting whose value risks something, such
    as bypassPermissions, is a warning that passes. Shows no secret. Without `access` GitHub is not asked what the App
    reaches."""
    version = ".".join(map(str, sys.version_info[:3]))
    checks = [check("python", f"Python {version} ({sys.executable})", sys.version_info >= (3, 11),
                    system.INSTALL["python"])]
    for name in web.NEEDED:
        found = shutil.which(name)
        checks.append(check(f"tool-{name}", f"{name} on PATH", found, system.INSTALL[name], found or f"no {name} on the deck's PATH"))
    path, cfg = config.HOME / "config.toml", None
    if not path.is_file():
        checks.append(check("config", f"Settings in {path}", False, system.deck_line("init"), "there is no config.toml",
                            {"kind": "init"}))
    else:
        try:
            cfg = config.load()
            checks.append(check("config", f"Settings in {path}", True))
        except (OSError, ValueError) as error:
            checks.append(check("config", f"Settings in {path}", False, f"fix {path}", str(error)))
    checks += agent_checks(cfg)
    if cfg is not None:
        checks += github_signin(cfg, access) + copilot_checks(cfg) + bypass_checks(cfg)
    if cfg is not None and not cfg["projects"]:
        checks.append(check("projects", "At least one project", False,
                            f"FinkyDeck: Add workspace folder as project, or {system.deck_line('add-project <path>')}"))
    for name, project in (cfg or {}).get("projects", {}).items():
        folder = project["path"]
        code, said = command(["git", "-C", str(folder), "rev-parse", "--is-inside-work-tree"], 10)
        if code != 0:
            checks.append(check(f"project-{name}", f"Project {name}: a git checkout at {folder}", False,
                                f"clone it to {folder}, or remove [projects.{name}] from {path}", said.strip()[:200]))
        else:
            checks.append(github_remote(name, project))
            checks += preflight.checks(cfg, name) + skill_checks(cfg, name)
        # A risky setting stays risky while the checkout is missing, so its warning shows either way.
        checks += warnings(name, project)
    return {"ok": all(item["ok"] for item in checks), "version": web.VERSION, "home": str(config.HOME),
            "python": sys.executable, "platform": sys.platform, "install": system.INSTALL, "checks": checks}


# What a stage skill's text may tell its session to do that the deck does itself, once the work is accepted. The
# deck's brief replaces those steps, so a skill that has them still runs; the check only warns of each. A tickets
# skill is sent no brief, only its command, and writes its issues itself, so it is not warned of.
LANDING = (("git push", "pushes"), ("gh pr create", "opens a pull request"), ("gh issue", "writes to the issue"),
           ("git checkout -b", "switches branch"), ("git switch", "switches branch"))


# A SKILL.md's frontmatter, as a YAML reader takes it: from a first line of --- to the next line that is --- alone.
FRONTMATTER = re.compile(r"---[ \t]*\r?\n(.*?)^---[ \t]*\r?$", re.DOTALL | re.MULTILINE)
DESCRIPTION = re.compile(r"""(?:description|"description"|'description')[ \t]*:(?=\s|$)""")
# The plain values YAML reads as null, which give a skill no description.
NULL = ("null", "Null", "NULL", "~")


def described(entry):
    """Whether the frontmatter entry `entry` gives a value, as YAML reads it: a line that holds only a comment
    adds nothing to a plain value, and a plain null is none. In a | or > block, # is text."""
    key, _, value = entry.partition(":")
    if value.strip()[:1] not in ("|", ">"):
        value = "\n".join(line for line in value.split("\n") if not line.strip().startswith("#"))
    found = tasks.name_value(f"{key}:{value}")
    return bool(found) and not (value.strip()[:1] not in ('"', "'") and found in NULL)


def stage_skills(named):
    """{stage: skill} for deck workflows check: each workflow stage's skill is named after the stage, unless a
    STAGE=NAME item names another; an empty NAME leaves the stage out, as an empty workflows.<stage> does."""
    skills = dict(zip(config.WORKFLOWS, config.WORKFLOWS, strict=True))
    for item in named:
        stage, equals, skill = item.partition("=")
        if not equals or stage not in skills:
            raise ValueError(f"--skill takes STAGE=NAME, with a stage from {', '.join(config.WORKFLOWS)}: not {item}")
        if not re.fullmatch(config.SKILL, skill):
            raise ValueError(f"--skill {item}: a skill's name is lower case letters, digits and -")
        skills[stage] = skill
    return skills


def skill_problems(folder, stage, skill):
    """What fails the skill `skill` that runs `stage` in `folder` (each a sentence), and what it is warned of."""
    path = folder / skill / "SKILL.md"
    if not path.is_file():
        return [f"no {skill}/SKILL.md in {folder}"], []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, ValueError) as problem:
        return [f"{skill}/SKILL.md cannot be read: {problem}"], []
    head = FRONTMATTER.match(text)
    if not head:
        return [f"{skill}/SKILL.md opens with no frontmatter, between --- lines, that gives its description"], []
    entries = tasks.front_entries(head[1])
    problems = [] if any(DESCRIPTION.match(entry) and described(entry) for entry in entries) else [
        f"the frontmatter of {skill}/SKILL.md has no description"]
    names = {tasks.name_value(entry) for entry in entries if tasks.NAME_KEY.match(entry)}
    problems += [f"the frontmatter of {skill}/SKILL.md names it {name}, not {skill}, its folder's name"
                 for name in sorted(names - {skill})]
    lands = [] if stage == "tickets" else [words for words in LANDING if words[0] in text]
    return problems, [f"it says `{words}`: it {what}, which the deck does itself" for words, what in lands]


def check_workflows(folder, skills):
    """A row per stage of what `folder` holds for it against the stage contract in docs/workflows.md: (stage,
    skill, problems, warnings), with skill "" for a stage left out."""
    folder = Path(folder).expanduser()
    if not folder.is_dir():
        raise ValueError(f"{folder} is not a folder")
    return [(stage, skill, *(skill_problems(folder, stage, skill) if skill else ([], []))) for stage, skill in skills.items()]


def workflows_command(args):
    """deck workflows check: a row per stage, as doctor prints its checks, and exit code 1 when one fails."""
    rows = check_workflows(args.path, stage_skills(args.skill))
    for stage, skill, problems, warned in rows:
        mark = "-    " if not skill else "FIX  " if problems else "WARN " if warned else "ok   "
        print(f"{mark}{stage}: " + (f"{skill}/SKILL.md" if skill else "not checked: --skill leaves it out"))
        for line in problems + warned:
            print(f"     {line}")
    sys.exit(1 if any(problems for _, _, problems, _ in rows) else 0)


def config_command(args):
    """deck config get|set|remove-project. With --json a refusal is {"ok": false, "error"} and exit code 1."""
    if args.config_action == "get":
        found = config.get()
        if args.json:
            print(json.dumps(found))
        else:
            print(found["path"])
            for line in found["problems"]:
                print(f"FIX  {line}")
        return
    try:
        if args.config_action == "set":
            try:
                change = json.loads(args.change)
            except ValueError:
                change = None
            if not isinstance(change, dict) or not {"scope", "key", "value"} <= set(change) or set(change) - {
                    "scope", "project", "board", "key", "value"}:
                raise ValueError('Send {"scope", "key", "value"} and, for a project or a board, "project" or "board"')
            item = config.set_value(change["scope"], change["key"], change["value"], change.get("project"),
                                    change.get("board"), first_run_roles)
            answer = {"ok": True, "scope": item.scope, "key": item.key, "apply": item.apply}
        else:
            config.remove_project(args.name)
            answer = {"ok": True, "removed": args.name}
    except ValueError as problem:
        if not args.json:
            raise
        print(json.dumps({"ok": False, "error": str(problem)}))
        sys.exit(1)
    print(json.dumps(answer) if args.json else "Saved. A running deck takes it on FinkyDeck: Settings, or its next start.")


def parser():
    """The command line's actions and their arguments."""
    deck = argparse.ArgumentParser(prog="deck", description=__doc__)
    sub, store = deck.add_subparsers(dest="action", required=True), system.secret_store()
    sub.add_parser("serve", help="run the API the VS Code extension reads, and the task loop").add_argument("--port", type=int)
    sub.add_parser("install", help="start the deck at login (macOS LaunchAgent)")
    sub.add_parser("list", help="print every task's id, state and title")
    sub.add_parser("pairs", help="print, as a Markdown table, whether each worker and reviewer pair took a dev task to a merge")
    sub.add_parser("keep", help="list the epics and the projects Keep going is on for, and what it last did for each")
    code = sub.add_parser("vscode", help="build the VS Code extension and install it with `code`")
    code.add_argument("--checkout", action="store_true",
                      help="make Start run this checkout, with this Python, instead of the deck the extension carries")
    code.add_argument("--package-only", action="store_true", help="only write the .vsix, to share it")
    sub.add_parser("reap", help="end the reviews and test runs a deck that was killed left running")
    checkup = sub.add_parser("doctor", help="check what the deck needs: Python, commands, config, the GitHub sign-in and projects")
    checkup.add_argument("--json", action="store_true")
    checkup.add_argument("--no-access", action="store_true",
                         help="do not ask GitHub what the App reaches, which Setup in VS Code reads from the running deck")
    labels = sub.add_parser("labels", help="create the labels the deck sets that a project's issues repository lacks")
    labels.add_argument("project")
    labels.add_argument("--repo", help="the issues repository a confirm showed: nothing is created if it is another now")
    labels.add_argument("--label", action="append", help="a label a confirm showed: only those are created")
    labels.add_argument("--json", action="store_true")
    done = sub.add_parser("parents", help="list the open issues whose sub-issues are all closed, in each project's issues repository")
    done.add_argument("--close", action="store_true",
                      help="close those that labels.keep_open and an open task do not hold, and unblock what waited on them")
    sub.add_parser("init", help="write a commented config.toml if there is none").add_argument("--port", type=int)
    project = sub.add_parser("add-project", help="add a git checkout to config.toml as a project")
    project.add_argument("path")
    project.add_argument("--name", help="the project's name; the checkout's folder name by default")
    project.add_argument("--json", action="store_true")
    settings = sub.add_parser("config", help="read or change config.toml, as the Settings tab in VS Code does")
    which = settings.add_subparsers(dest="config_action", required=True)
    which.add_parser("get", help="the schema, what config.toml sets and its problems").add_argument("--json", action="store_true")
    change = which.add_parser("set", help="set one setting, or with value null go back to its default")
    change.add_argument("--json", action="store_true", help="answer in JSON")
    change.add_argument("change", help='JSON: {"scope": "deck|project|board_status|board_area", "project"?, "board"?, "key", "value"}')
    drop = which.add_parser("remove-project", help="remove a [projects.<name>] block")
    drop.add_argument("name")
    drop.add_argument("--json", action="store_true")
    paired = sub.add_parser("pair", help="let a client sign in: reads its token on standard input and keeps only its hash")
    paired.add_argument("--label", help="the client's name, one per VS Code profile; pairing it again replaces it")
    paired.add_argument("--revoke", metavar="LABEL", help="stop the client paired as LABEL signing in")
    paired.add_argument("--list", action="store_true", help="name the paired clients")
    paired.add_argument("--unless-revoked", action="store_true",
                        help="refuse a label --revoke dropped (the extension pairing by itself); without it the mark is cleared")
    paired.add_argument("--json", action="store_true")
    sub.add_parser("signin", help=f"sign in to GitHub in a browser with the FinkyDeck App; the tokens go to {store}"
                   ).add_argument("--status", action="store_true", help="say whether you are signed in, and until when")
    sub.add_parser("signout", help=f"drop the GitHub sign-in from {store}")
    own = sub.add_parser("board", help="the sign-in for the Projects boards of a personal account, which no GitHub App reaches"
                         ).add_subparsers(dest="board_action", required=True)
    own.add_parser("signin", help="sign in with your own OAuth App, which github_oauth_client_id names").add_argument(
        "--private", action="store_true", help="cover private repositories too: GitHub's repo scope, which also lets "
        "the token write the code of all your repositories")
    for name, what in (("token", "keep a classic token with the project scope alone, or project and repo, read on standard input"),
                       ("signout", f"drop the board sign-in from {store}")):
        own.add_parser(name, help=what).add_argument("--json", action="store_true")
    app = sub.add_parser("app", help="the account's own GitHub App").add_subparsers(dest="app_action", required=True)
    create = app.add_parser("create", help=f"create it on GitHub from a manifest, in a browser; its key goes to {store}")
    create.add_argument("--org", default="", help="the organization to create it for; your own account by default")
    create.add_argument("--name", default="", help="its name on GitHub; FinkyDeck and the organization by default")
    create.add_argument("--replace", action="store_true", help="create one in place of the App github_app_client_id or github_app_id names")
    key = sub.add_parser("app-key", help=f"keep a GitHub App's private key, read as PEM on standard input, in {store}")
    key.add_argument("app_id", type=int, help="the App's id, which a project's bot.app_id names")
    hook = sub.add_parser("notify-url", help=f"keep the https address notices go to, read on standard input, in {store}")
    hook.add_argument("--remove", action="store_true", help="drop the address: no notice is sent")
    flows = sub.add_parser("workflows", help="the stage skills a folder of skills holds").add_subparsers(
        dest="workflows_action", required=True)
    flows = flows.add_parser("check", help="check a folder of skills against the stage contract in docs/workflows.md")
    flows.add_argument("path", help="the folder, such as the one skills_path names")
    flows.add_argument("--skill", action="append", default=[], metavar="STAGE=NAME",
                       help="the skill a stage runs when it is not named after the stage; an empty NAME leaves the stage out")
    add = sub.add_parser("add", help="queue a task")
    add.add_argument("project")
    add.add_argument("kind", choices=tasks.KINDS)
    add.add_argument("title")
    add.add_argument("prompt", help="what to do, or - to read it from standard input")
    return deck


def doctor_command(args):
    report = doctor(access=not args.no_access)
    if args.json:
        print(json.dumps(report))
        return
    for item in report["checks"]:
        mark = "FIX  " if not item["ok"] else "WARN " if item.get("warn") else "ok   "
        print(mark + item["label"] + (f" - {item['fix']}" if item["fix"] else ""))
        if (not item["ok"] or item.get("warn")) and item["detail"]:
            print(f"     {item['detail']}")
        for folder in item.get("searched", ()):  # a line each: on Windows a folder's name may hold a semicolon
            print(f"     looked in {folder}")
    sys.exit(0 if report["ok"] else 1)


def labels_command(cfg, args):
    repo, created = preflight.create_labels(cfg, args.project, args.repo, args.label)
    print(json.dumps({"ok": True, "repo": repo, "created": created}) if args.json else
          f"Created in {repo}: {', '.join(created)}" if created else f"{repo} has every label the deck sets")


def parents_command(cfg, args):
    """deck parents: exits 1 when GitHub refused to show a repository or to close an issue; the others still go on."""
    found, good = False, True
    for repo in {repo.lower(): repo for repo in map(config.issues_of, cfg["projects"].values()) if repo}.values():
        try:
            for line, taken in parents.sweep(cfg["labels"], repo, tasks.at_work(cfg, repo), args.close):
                print(line)
                found, good = True, good and taken
        except tools.Hold as error:
            print(f"{repo}: {error}")
            found, good = True, False
    if not found:
        print("No open issue has all its sub-issues closed")
    if not good:
        sys.exit(1)


def first_run_roles():
    """The roles a new config.toml gets: those of the agents found installed, able to work and not signed out
    (first_roles), or {} once there is a config.toml. Copilot's sign-in is not read here, so it counts once installed. Each command
    that may write the first config.toml asks, init, add-project and config set, where it writes the file, after
    its request is found good, so whichever runs first writes them and a refused one writes nothing."""
    if (config.HOME / "config.toml").exists():
        return {}
    found = tools.agents(tuple(config.AGENTS))
    return config.first_roles({name for name, item in found.items() if item["path"] and item["signed_in"] is not False
                               and not tools.cannot_work(name, item["path"])})


def init_command(args):
    """deck init: a new config.toml, with the roles first_run_roles picks."""
    roles = first_run_roles()
    path, written = config.init(args.port, roles)
    print(f"Wrote {path}" if written else f"{path} already exists; it was left as it is")
    if written and roles:
        print(f"The worker is {roles['worker']['agent']} and the reviewer {roles['reviewer']['agent']}, "
              "from the agents found on PATH")


def add_project_command(args):
    added = config.add_project(args.path, args.name, first_run_roles)
    print(json.dumps(added) if args.json else
          f"Added the project {added['name']} ({added['path']}). Restart the deck to load it.")


def list_command(_args):
    for line in tasks.summary():
        print(line)


def pairs_command(_args):
    for line in tasks.pairs():
        print(line)


def keep_command(_args):
    """deck keep: a line per switch, read from its file, so the deck need not run."""
    found = [(f"Epic {entry['epic']} on {entry['board']}", entry) for entry in keep.load().values()]
    found += [(f"Project {name} on {', '.join(entry['boards'])}", entry) for name, entry in keep.load("projects").items()]
    for what, entry in found:
        last = f"Last: {entry['log'][-1]['text']}" if entry.get("log") else ""
        print(". ".join(filter(None, (f"{what}, since {when(entry['since'])}", entry.get("notice"), last))))
    if not found:
        print("Keep going is off everywhere")


def vscode_command(args):
    if not (vsix.SOURCE / "package.json").is_file():
        raise ValueError("`deck vscode` packages the extension from a FinkyDeck checkout, and this is not one")
    if args.package_only:
        target = vsix.build(config.HOME, args.checkout)
        print(f"Wrote {target}. Install it with: code --install-extension {target}")
        return
    target, into = vsix.install(config.HOME, checkout=args.checkout)
    print(f"Installed {target} into the VS Code profiles {', '.join(into)}; "
          "reload VS Code windows (Developer: Reload Window) to load it.")


def when(seconds):
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(seconds))


def signin_command(args):
    """deck signin: GitHub's device flow, the code shown here and entered in a browser. --status reads the Keychain."""
    if args.status:
        found = github.status()
        if not found["signed_in"]:
            print(f"Not signed in to GitHub; {github.SIGN_IN}")
        elif found["refresh_expires"]:
            print(f"Signed in to GitHub, renewed until {when(found['refresh_expires'])}")
        else:
            print("Signed in to GitHub" + (f" until {when(found['expires'])}" if found["expires"] else ""))
        return
    flow = github.DeviceFlow(config.load()["github_app_client_id"])
    device = flow.start()
    github.keep_failure(github.FAILED, "")
    print(f"Open {device.uri} and enter the code {device.user_code}. Waiting for GitHub...", flush=True)
    github.sign_in(flow.poll(device), flow.client_id)
    print(f"Signed in to GitHub. The tokens are in {system.secret_store()}.")


def signout_command(_args):
    github.sign_out()
    print(f"Signed out: FinkyDeck's GitHub tokens are no longer in {system.secret_store()}. GitHub lists the App's authorization "
          "under Settings > Applications until you revoke it there.")


def board_command(args):
    """deck board: the sign-in for personal accounts' Projects boards. A pasted token comes on standard input, never as
    an argument that ps shows."""
    if args.board_action == "signin":
        flow = board_signin.flow(config.load()["github_oauth_client_id"])
        device = flow.start(board_signin.scope(args.private))
        github.keep_failure(board_signin.FAILED, "")
        print(f"Open {device.uri} and enter the code {device.user_code}. Waiting for GitHub...", flush=True)
        board_signin.keep(board_signin.approved(flow.poll(device), flow.client_id, args.private))
    elif args.board_action == "token":
        board_signin.keep(board_signin.pasted(sys.stdin.read(TOKEN_MOST)))
    else:
        board_signin.sign_out()
    signed = board_signin.status()
    if getattr(args, "json", False):
        print(json.dumps({"ok": True, "private": signed["private"]}))
    elif signed["signed_in"]:
        print(f"Signed in for the Projects boards of personal accounts, {'public and private' if signed['private'] else 'public'} "
              f"repositories. The token is in {system.secret_store()}; a running deck lists the boards when it next reads its list.")
    else:
        print(f"Signed out: the board token is no longer in {system.secret_store()}. GitHub keeps it valid until you revoke your OAuth "
              "App under Settings > Applications, or delete the classic token.")


def app_key_command(args):
    """deck app-key: the key from standard input, never from an argument that ps shows, to the Keychain."""
    github.store_app_key(args.app_id, sys.stdin.read())
    print(f"The private key of GitHub App {args.app_id} is in {system.secret_store()}. Delete the .pem file you read it from.")


def notify_url_command(args):
    """deck notify-url: the webhook address from standard input, never from an argument that ps shows, to the Keychain."""
    if args.remove:
        notify.drop()
        print(f"No notice is sent any more: the address is no longer in {system.secret_store()}.")
        return
    host = notify.keep(sys.stdin.read())
    print(f"Notices go to {host}. The address is in {system.secret_store()}; a running deck uses it from its next notice.")


def app_command(cfg, args):
    """deck app create: the one-shot page that creates the App, opened in a browser, served until it is done."""
    previous = onboard.app_set(cfg)
    if any(previous) and not args.replace:
        raise ValueError(f"{onboard.SET}; add --replace to create another in its place")
    creation, server = onboard.start(args.org, args.name, previous)
    print(f"Open {creation.url} to create the GitHub App on GitHub. Waiting for GitHub...", flush=True)
    webbrowser.open(creation.url)
    onboard.serve(creation, server, tools.STOPPING.is_set)
    if creation.app is None:
        raise tools.Hold(creation.error or "The GitHub App was not created")
    slug = creation.app["slug"]
    print(f"Created GitHub App {slug} (id {creation.app['id']}); its private key is in {system.secret_store()}. Next: tick "
          f"Enable Device Flow at {creation.settings_page(slug)}, install it at https://github.com/apps/{slug}/"
          f"installations/new, then sign in. A running deck takes the App on FinkyDeck: Settings, or its next start.")


def reap_command(_args):
    ended = tools.reap(config.HOME / "children.json")
    print(f"Ended pid {', '.join(map(str, ended))}" if ended else "Nothing was left running")


# The actions that do not read config.toml, so they run before there is one, or while it is wrong.
WITHOUT_CONFIG = {"doctor": doctor_command, "init": init_command, "add-project": add_project_command,
                  "config": config_command, "pair": tokens.command, "list": list_command, "pairs": pairs_command, "keep": keep_command, "vscode": vscode_command,
                  "reap": reap_command, "signin": signin_command, "signout": signout_command,
                  "app-key": app_key_command, "notify-url": notify_url_command, "board": board_command}
TOKEN_MOST = 4096  # characters read of a pasted token: GitHub's are far shorter


def main():
    forget_code_path()
    args = parser().parse_args()
    if args.action == "workflows":  # it reads a folder of skills alone, so it makes no deck home
        return workflows_command(args)
    if args.action == "install":
        system.check_service()  # Windows has no login service: say so before a missing config.toml is the reason given
    config.make_home()
    if args.action in WITHOUT_CONFIG:
        return WITHOUT_CONFIG[args.action](args)
    cfg = config.load()
    if args.action == "serve":
        os.chdir(config.HOME)  # launchd, or your terminal, started it in the folder of its code: see tools.folder_of
        web.serve(cfg, args.port)
    elif args.action == "install":
        install()
    elif args.action == "labels":
        labels_command(cfg, args)
    elif args.action == "parents":
        parents_command(cfg, args)
    elif args.action == "app":
        app_command(cfg, args)
    else:
        task = tasks.add(cfg, args.project, args.kind, args.title,
                         sys.stdin.read() if args.prompt == "-" else args.prompt)
        print(f"Queued task #{task['id']}")


if __name__ == "__main__":
    try:
        main()
    except (tools.Hold, OSError, ValueError) as problem:
        sys.exit(str(problem))
