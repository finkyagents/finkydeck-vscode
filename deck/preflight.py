"""What a project needs before its first task: Claude Code trusts each folder its sessions work in, and its
issues repository has every label the deck sets. doctor lists each gap with one sentence and one fix, and a
task's first start holds with the same sentence, so neither Claude Code's trust prompt nor a raw gh error is
what the owner sees. The deck never writes Claude Code's trust record: the owner accepts its prompt."""
import json
import os
import shlex
from pathlib import Path

from . import config, tools
from .tools import Hold


def trust_file():
    """Where Claude Code records the folders whose trust prompt was accepted: .claude.json in
    CLAUDE_CONFIG_DIR when that is set, else in the home folder."""
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(configured).expanduser() if configured else Path.home()) / ".claude.json"


def accepted():
    """The folders Claude Code was told to trust, or None when its record cannot be read."""
    try:
        projects = json.loads(trust_file().read_text(encoding="utf-8")).get("projects")
    except (OSError, ValueError, AttributeError):
        return None
    if not isinstance(projects, dict):
        return None
    return {Path(key) for key, value in projects.items() if isinstance(value, dict) and value.get("hasTrustDialogAccepted") is True}


def trusted(folder, record):
    """Whether Claude Code trusts `folder`: trust in a folder covers every folder inside it."""
    for place in {Path(folder).absolute(), Path(folder).resolve()}:
        if any(found in record for found in (place, *place.parents)):
            return True
    return False


def folders(project):
    """The folders a project's sessions work in: its checkout and each add_dirs folder."""
    found = [Path(project["path"])]
    for named in project.get("add_dirs") or ():
        try:
            found.append(Path(named).expanduser())
        except RuntimeError:  # a ~user with no home: access() holds the start for it
            continue
    return found


def deck_labels(cfg):
    """The labels the deck puts on or reads from issues: each [labels] entry but section, a prefix."""
    return list(dict.fromkeys(value for key, value in cfg["labels"].items() if key != "section"))


def missing_labels(cfg, repo):
    """The deck's labels `repo` lacks. GitHub matches label names without regard to case."""
    listed = json.loads(tools.run(["gh", "label", "list", "--limit", "1000", "--json", "name", f"--repo={repo}"]))
    have = {row["name"].lower() for row in listed}
    return [name for name in deck_labels(cfg) if name.lower() not in have]


def untrusted(folder):
    return f"Claude Code does not trust {folder} yet, so a session there would stop at its trust prompt."


def unlabelled(repo, missing):
    return f"{repo} lacks the label{'s' if len(missing) > 1 else ''} {', '.join(missing)} that the deck sets on issues."


def check(name, label, ok, fix="", detail="", action=None):
    return {"id": name, "label": label, "ok": bool(ok), "fix": "" if ok else fix, "detail": detail,
            "action": {} if ok else action or {}}


def trust_checks(name, project, record):
    """One check per folder. An unreadable record passes, saying so: a start it refuses names the folder."""
    found = []
    for number, folder in enumerate(folders(project)):
        ok = record is None or trusted(folder, record)
        found.append(check(f"trust-{name}-{number}", f"Project {name}: Claude Code trusts {folder}" if ok else untrusted(folder),
                           ok, f"cd {shlex.quote(str(folder))} && claude",
                           f"Claude Code's trust record ({trust_file()}) could not be read" if record is None else "",
                           {"kind": "trust", "folder": str(folder)}))
    return found


def label_check(cfg, name, repo):
    label = f"Project {name}: {repo} has the labels the deck sets"
    try:
        missing = missing_labels(cfg, repo)
    except (Hold, ValueError, KeyError, TypeError) as error:
        return check(f"labels-{name}", label, False, "gh auth status", f"The deck could not read {repo}'s labels: {error}")
    return check(f"labels-{name}", unlabelled(repo, missing) if missing else label, not missing,
                 f"python3 -m deck labels {name}", action={"kind": "labels", "project": name, "repo": repo, "labels": missing})


def checks(cfg, name):
    """Each of a project's setup checks, as doctor lists them."""
    project = cfg["projects"][name]
    found = trust_checks(name, project, accepted())
    repo = config.issues_of(project)
    return [*found, label_check(cfg, name, repo)] if repo else found


FIXES = {"trust": "Trust folder", "labels": "Create labels"}


def require(cfg, name):
    """Hold a task's first start on the first gap a check finds. Labels that could not be read hold nothing:
    a task that needs them fails on its own gh call."""
    for item in checks(cfg, name):
        if not item["ok"] and item["action"]:
            raise Hold(f"{item['label']} Fix it with {FIXES[item['action']['kind']]} under Setup in the sidebar "
                       f"(or `{item['fix']}`), then Retry.")


def unchecked(project):
    """What to say when Claude Code refused a launch and its trust record could not be read, so the deck
    could not check the folders first: their names, and how to trust them. "" when the record was read."""
    if accepted() is not None:
        return ""
    named = ", ".join(str(folder) for folder in folders(project))
    return (f"Claude Code did not start, and the deck could not read whether it trusts {named}. If it does not, "
            "run `claude` in each folder and accept its prompt, then Retry.")


def create_labels(cfg, name):
    """Create the deck's labels the project's issues repository lacks, and only those: (repo, created)."""
    project = cfg["projects"].get(name)
    if project is None:
        raise ValueError(f"There is no project named {name}")
    repo = config.issues_of(project)
    if not repo:
        raise ValueError(f"Project {name} has no GitHub repository for its issues")
    missing = missing_labels(cfg, repo)
    for label in missing:
        tools.run(["gh", "label", "create", f"--repo={repo}", "--", label])
    return repo, missing
