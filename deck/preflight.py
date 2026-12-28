"""What a project needs before its first task: Claude Code trusts each folder its sessions work in, and its
issues repository has every label the deck sets. doctor lists each gap with one sentence and one fix, and a
task's first start holds with the same sentence, so neither Claude Code's trust prompt nor a raw GitHub error is
what the owner sees. The deck never writes Claude Code's trust record: the owner accepts its prompt."""
import json
import os
import shlex
from pathlib import Path

from . import config, github, system, tools, workers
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


def holds_git(folder):
    try:
        return (folder / ".git").exists()
    except OSError:  # a folder this user may not look into
        return False


def git_folders(root):
    """The git folder of the checkout at `root`, the one its repository's worktrees share, links resolved, and
    whether git takes `root` for a bare repository, or None when git cannot say."""
    try:
        said = tools.git("rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir", "--is-bare-repository", cwd=root)
        own, common, bare = said.removesuffix("\n").split("\n")
        return Path(own).resolve(), Path(common).resolve(), bare == "true"
    except (Hold, OSError, ValueError):
        return None


def knows(common, own, root):
    """Whether the repository whose shared git folder is `common` lists the checkout at `root`, whose git folder is
    `own`, as a worktree. A folder's .git file can name any repository, so only the repository's own path back to
    the folder counts; git may write that path relative to the folder that holds it."""
    if own.parent != common / "worktrees":
        return False
    try:
        back = (own / (own / "gitdir").read_text(encoding="utf-8").rstrip()).resolve()
        return back.name == ".git" and back.parent.samefile(root)
    except (OSError, ValueError, RuntimeError):  # Python 3.11 raises RuntimeError for a loop of links
        return False


def owns(main, common, root, bare):
    """Whether the repository with main checkout `main` is that of the checkout at `root`, which is no linked worktree
    of it. A separate git folder or a submodule's is its own main checkout and may be anywhere. A .git file can also
    name a .git folder or a bare repository elsewhere, so those count only when `root` is where they are. A folder
    that has moved since git read it does not count."""
    if main == common and not bare:
        return True
    try:
        return (common.parent if main == common else main).samefile(root)
    except OSError:
        return False


def covering(folder):
    """(main, places) for `folder`: the main checkout of its repository, None outside one, and the folders of which any
    one's trust record covers `folder`. Claude Code keeps trust for each repository, by paths with links resolved: a
    record above a repository does not cover it, while one on the main checkout covers its worktrees. A checkout the
    repository does not know as its own stands alone."""
    place = Path(folder).resolve()
    above = [place, *place.parents]
    root = next((at for at in above if holds_git(at)), None)
    if root is None:
        return None, above
    places = above[:above.index(root) + 1]
    found = git_folders(root)
    if found is None:
        return root, places
    own, common, bare = found
    main = common.parent if common.name == ".git" else common
    if knows(common, own, root):
        return main, [*places, main]
    if own == common and owns(main, common, root, bare):
        return main, places
    return root, places


def main_checkout(project):
    """The folder whose trust a project's checkout needs: the deck's sessions work in worktrees of their own, which
    a record on the main checkout covers, and one on another worktree or on a subfolder does not."""
    main, places = covering(project["path"])
    return main or places[0]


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
    """The labels the deck puts on or reads from issues: each [labels] entry but section, a prefix, and
    keep_open, the labels of your own that it only heeds."""
    return list(dict.fromkeys(value for key, value in cfg["labels"].items() if key not in ("section", "keep_open")))


def missing_labels(cfg, repo):
    """The deck's labels `repo` lacks. GitHub matches label names without regard to case."""
    have = {name.lower() for name in github.label_names(repo)}
    return [name for name in deck_labels(cfg) if name.lower() not in have]


def untrusted(folder):
    return f"Claude Code does not trust {folder} yet, so a session there would stop at its trust prompt."


def unlabelled(repo, missing):
    return f"{repo} lacks the label{'s' if len(missing) > 1 else ''} {', '.join(missing)} that the deck sets on issues."


def unread(repo):
    return f"The deck could not read {repo}'s labels, so it cannot tell whether {repo} has those it sets on issues."


def check(name, label, ok, fix="", detail="", action=None):
    return {"id": name, "label": label, "ok": bool(ok), "fix": "" if ok else fix, "detail": detail,
            "action": {} if ok else action or {}}


def trust_checks(name, project, record):
    """One check per folder, the project's checkout by its main checkout. An unreadable record passes, saying so: a
    start it refuses names the folder.
    An add_dirs entry that is not a folder is a mistake in config.toml, which no trust prompt fixes."""
    found = []
    for number, folder in enumerate(folders(project)):
        if number and not (folder.is_absolute() and folder.is_dir()):
            found.append(check(f"trust-{name}-{number}", f"Project {name}: add_dirs: {folder} is not a folder", False,
                               f"correct add_dirs under [projects.{name}] in {config.HOME / 'config.toml'}"))
            continue
        if number:
            places = covering(folder)[1]
        else:
            folder = main_checkout(project)
            places = [folder]
        ok = record is None or any(place in record for place in places)
        found.append(check(f"trust-{name}-{number}", f"Project {name}: Claude Code trusts {folder}" if ok else untrusted(folder),
                           ok, f"cd {shlex.quote(str(folder))} && claude",
                           f"Claude Code's trust record ({trust_file()}) could not be read" if record is None else "",
                           {"kind": "trust", "folder": str(folder)}))
    return found


def signed_out():
    """Whether the deck keeps no GitHub sign-in. A Keychain that cannot be asked counts as signed in: a sign-in
    would not fix that, so the check offers to look again."""
    try:
        return not github.status()["signed_in"]
    except Hold:
        return False


def unread_check(name, repo, error):
    """Labels that cannot be read: for want of a sign-in, the sign-in is the fix; otherwise GitHub's words are the
    detail and the fix is to check again. Each carries an action, which Setup in VS Code offers as a button in place
    of the command line doctor prints in a terminal."""
    if signed_out():
        return check(f"labels-{name}", unread(repo), False, system.deck_line("signin"), github.DeviceToken.absent,
                     {"kind": "signin"})
    return check(f"labels-{name}", unread(repo), False, system.deck_line("doctor"), str(error), {"kind": "recheck"})


def label_check(cfg, name, repo):
    """Whether `repo` has the deck's labels. Labels that cannot be read fail too (unread_check)."""
    label = f"Project {name}: {repo} has the labels the deck sets"
    try:
        missing = missing_labels(cfg, repo)
    except (Hold, ValueError, KeyError, TypeError) as error:
        return unread_check(name, repo, error)
    return check(f"labels-{name}", unlabelled(repo, missing) if missing else label, not missing,
                 system.deck_line(f"labels {name}"), action={"kind": "labels", "project": name, "repo": repo, "labels": missing})


def reading(cfg, name):
    """What a label check of project `name` is read for: its issues repository and the deck's labels. The
    runner reads it before it takes tasks.LOCK, and a start under the lock uses it only while both hold."""
    return (name, config.issues_of(cfg["projects"][name]), tuple(deck_labels(cfg)))


def survey(cfg, names):
    """The label check of each project named, read outside tasks.LOCK, so a slow GitHub never holds it."""
    return {reading(cfg, name): label_check(cfg, name, reading(cfg, name)[1])
            for name in names if config.issues_of(cfg["projects"][name])}


def surveyed(cfg, name, labels):
    """Whether a start may check project `name` now: with no reading given (None), it reads its own."""
    return labels is None or not config.issues_of(cfg["projects"][name]) or reading(cfg, name) in labels


def sandbox_check(name, project):
    """On Windows, which has no test sandbox, a failing check for a project that sets a test or prepare command: the
    deck runs neither without one, and says so before a task starts rather than after its first round. None
    elsewhere, and for a project that sets neither."""
    if system.SANDBOX or not (project["test"] or project["prepare"]):
        return None
    return check(f"sandbox-{name}", f"Project {name}: Windows has no test sandbox, so the deck cannot run its test or "
                 "prepare command.", False, f"remove test and prepare under [projects.{name}] in {config.HOME / 'config.toml'}")


def checks(cfg, name, labels=None):
    """Each of a project's setup checks, as doctor lists them; the label check from `labels` (survey) if given.
    Claude Code's trust is checked only for a project whose worker is Claude: no other agent reads its record."""
    project = cfg["projects"][name]
    found = [item for item in (sandbox_check(name, project),) if item]
    found += trust_checks(name, project, accepted()) if workers.of(cfg, name).name == "claude" else []
    repo = config.issues_of(project)
    if not repo:
        return found
    return [*found, labels[reading(cfg, name)] if labels is not None else label_check(cfg, name, repo)]


FIXES = {"trust": "Trust folder", "labels": "Create labels", "signin": "Sign in to GitHub", "recheck": "Check setup"}


def held(item, then="Retry"):
    """A failed check as the reason a start holds: its sentence and its one fix, without GitHub's or Claude
    Code's own output, which doctor shows as the check's detail."""
    kind = item["action"].get("kind")
    how = f"{FIXES[kind]} under Setup in the sidebar (or `{item['fix']}`)" if kind in FIXES else f"`{item['fix']}`"
    return f"{item['label']} Fix it with {how}, then {then}."


def require(cfg, name, labels=None):
    """Hold a task's first start on the first check that fails."""
    for item in checks(cfg, name, labels):
        if not item["ok"]:
            raise Hold(held(item))


def require_labels(cfg, name, repo):
    """Refuse a Run that would put a label on an issue of `repo` before any label is added, when the label check fails."""
    item = label_check(cfg, name, repo)
    if not item["ok"]:
        raise Hold(held(item, "Run it again"))


def unchecked(project):
    """What to say when Claude Code refused a launch and its trust record could not be read, so the deck
    could not check the folders first: their names, and how to trust them. "" when the record was read."""
    if accepted() is not None:
        return ""
    named = ", ".join(str(folder) for folder in (main_checkout(project), *folders(project)[1:]))
    return (f"Claude Code did not start, and the deck could not read whether it trusts {named}. If it does not, "
            "run `claude` in each folder and accept its prompt, then Retry. deck.log has Claude Code's own words.")


def create_labels(cfg, name, confirmed_repo=None, confirmed=None):
    """Create the deck's labels the project's issues repository lacks, and only those: (repo, created).
    With what a confirm showed, `confirmed_repo` and the labels `confirmed`, it creates none unless the
    repository is still that one and each is still a label the deck sets, and only those still missing."""
    project = cfg["projects"].get(name)
    if project is None:
        raise ValueError(f"There is no project named {name}")
    repo = config.issues_of(project)
    if not repo:
        raise ValueError(f"Project {name} has no GitHub repository for its issues")
    if confirmed_repo is not None and confirmed_repo.lower() != repo.lower():
        raise ValueError(f"Project {name}'s issues repository is {repo} now, not {confirmed_repo}; check Setup again")
    unknown = [label for label in confirmed or () if label not in deck_labels(cfg)]
    if unknown:
        raise ValueError(f"{', '.join(unknown)} is not a label the deck sets now; check Setup again")
    missing = [label for label in missing_labels(cfg, repo) if confirmed is None or label in confirmed]
    for label in missing:
        github.create_label(repo, label)
    return repo, missing
