"""The board: a GitHub Projects (v2) board, read and written with GraphQL through the deck's GitHub client
(deck.github), as are the calls on an issue or a label alone (the repository's label for a new issue, the issue
itself, its Priority). The board of a repository that a personal account owns is its issues: deck.issue_board gives
them in the same shapes, and what differs here asks issue_board.repo_of(key). Once the user signs in for it
(deck.board_signin), such an account's own Projects boards join them: own_board(key) tells one, its calls go through
own_call() with that sign-in's token, and its Priority is a field of the board, as its Status is.

The board keeps its own locks and its own thread (board_loop), so a slow GitHub never delays a task tick
and a read never takes tasks.LOCK:

- BOARD_LOCK guards CACHE, the board list and the watch list, and is never held across a GitHub call.
- FETCH_LOCK lets one board read run against GitHub at a time: the loop's sync, or a first open.
- AREA_LOCK lets one area write run at a time, from its read of the card to the read after it, so of two requests
  that saw the same area only one writes. It is taken before the two above. A new issue's area is written without it:
  nobody has seen that card yet.

A write (a move, a Priority, an area, a new card) lands in the cached board at once and is noted in its
`written` times. A read that began before that write lands around it (land), so a sync in flight
never brings back what a card looked like before.

A board stays watched for WATCH seconds after a client reads it, and only watched boards are polled.
Every STAMP_EVERY seconds the loop asks for a 1-point stamp: the project's updatedAt and item count,
plus the newest issue and pull request in its repositories. A changed stamp fetches a delta,
`items(query: "updated:>=<day>")`, merged by item id. A changed count, or FULL_EVERY seconds, fetches
the whole board. Each change bumps the `board:<owner>/<n>` event topic. Rows are kept in memory and
in <deck home>/boards/<owner>-<n>.json (disk), mode 0600, so a board opens at once after a restart.

WATCH, STAMP_EVERY, FULL_EVERY, BOARDS_AGE and the names of the Status, Priority and Size fields are
settings, as are the labels of an issues board (board_watch_seconds and the rest, in config.SCHEMA): configure() takes them from the deck's
config when it starts and on each reload, since the board's reads have no cfg of their own.

The loop also drains the Status syncs the task state machine asks for (tasks.want_board): it sets the
card's Status, then records the outcome in the task's history. A failure never blocks the task.
"""
import json
import math
import re
import sys
import threading
import time
from datetime import UTC, datetime, timedelta
from typing import Any, NamedTuple

from . import board_signin, config, events, github, issue_board, system, tasks, tools
from .tools import Hold

WATCH = 120  # seconds a board stays watched after a client reads it
STAMP_EVERY = 30  # seconds between stamp checks of a watched board
FULL_EVERY = 900  # a watched board is read whole at least this often
BOARDS_AGE = 600  # the board list is read again after this long
NAMES = dict(config.DEFAULTS["board_fields"])  # the fields that hold a card's Status, Priority and Size
# A board entry's `names` are the NAMES its `fields` were read with; an entry saved without them was read with the defaults.
FIRST_NAMES = dict(config.DEFAULTS["board_fields"])
LABELS = {key: config.DEFAULTS[key] for key in ("board_labels", "board_status")}  # what names an issues board's labels
STALE_AFTER = 90  # a board last synced longer ago than this shows as stale
BODY_LIMIT = 4096  # the first part of an issue's body a row carries
ENTRY_LIMIT = 200  # the text a row keeps of each entry on its Blocked by line
MAX_PAGES = 50  # 5,000 items
TITLE_LIMIT, NEW_BODY_LIMIT = 256, 65536

BOARD_LOCK = threading.Lock()
FETCH_LOCK = threading.Lock()
MOMENT_LOCK = threading.Lock()
AREA_LOCK = threading.Lock()
WAKE = threading.Event()  # set to run the loop's next pass now
CACHE = {}  # "owner/n" -> the board as last read
WATCHED = {}  # "owner/n" -> watched until
GONE = {}  # "owner/n" -> when forget_gone or forget dropped it: a read that began before then keeps nothing
# The board list as last read, for the issue repositories `repos`; `signed` counts the sign-ins and sign-outs since the
# deck started (relist).
LISTED: dict[str, Any] = {"at": 0, "boards": None, "problems": [], "signed": 0, "repos": []}
PERSONAL: dict[str, bool] = {}  # an owner's login in lower case -> whether it is a personal account, as GitHub last said
VIEWER: dict[str, str | None] = {"login": None}
MOMENT = {"last": 0.0}  # what moment last gave

# The Status option each transition sets, unless config's [board_status] names another.
TRANSITIONS = dict(config.STATUS)
LOGIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})")
# A Projects board's item, or an issue: GitHub gives one opened years ago an id in its earlier form, base64.
ITEM = re.compile(r"(?:PVTI|I)_[A-Za-z0-9_-]{1,100}|MDU6SXNzdW[A-Za-z0-9]{1,40}={0,2}")
REPO_NAME = r"[A-Za-z0-9._-]{1,100}"
KEY = re.compile(rf"({LOGIN.pattern})/([1-9][0-9]{{0,8}}|{issue_board.MARK}{REPO_NAME})")
SAVED = re.compile(rf"{LOGIN.pattern}(?:-[1-9][0-9]{{0,8}}|\.repo\.{REPO_NAME})\.json")  # a name disk() gives a board's saved copy

PROJECT = "id number title url closed updatedAt repositories(first: 20) { nodes { nameWithOwner } }"
OWNER = "owner { ... on Organization { login } ... on User { login } }"
# A personal account's Projects are not asked for here: GitHub refuses them to an App's token, so its owner is told apart.
BOARDS_QUERY = f"""query Boards($login: String!) {{
  repositoryOwner(login: $login) {{ __typename login ... on Organization {{
    projectsV2(first: 20, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{ nodes {{ {PROJECT} }} }} }} }}
}}"""
# What a personal account's own Projects boards are asked with, as the sign-in for them.
OWN_BOARDS_QUERY = f"""query OwnBoards($login: String!) {{
  user(login: $login) {{ login projectsV2(first: 20, orderBy: {{field: UPDATED_AT, direction: DESC}}) {{ nodes {{ {PROJECT} }} }} }}
}}"""
OWNER_QUERY = "query Owner($login: String!) { repositoryOwner(login: $login) { __typename } }"
SCHEMA = """query BoardSchema($login: String!, $number: Int!) {{
  repositoryOwner(login: $login) {{ login ... on ProjectV2Owner {{ projectV2(number: $number) {{
    {project}
    workflows(first: 30) {{ nodes {{ name number enabled }} }}
    fields(first: 100) {{ nodes {{ __typename
      ... on ProjectV2FieldCommon {{ id name dataType }}
      ... on ProjectV2SingleSelectField {{ isIssueField options {{ id name }}{issue_field} }}
      ... on ProjectV2IterationField {{ configuration {{ iterations {{ id title startDate duration }} }} }} }} }}
  }} }} }}
}}"""
ISSUE_FIELD = "\n        issueField { ... on IssueFieldSingleSelect { id name options { id name } } }"
SCHEMA_QUERY = SCHEMA.format(project=PROJECT, issue_field=ISSUE_FIELD)
# GitHub refuses an issue field's definition to an App without the organization's Issue fields permission, and with
# it the whole query: the board is then read without it, and shows no Priority.
SCHEMA_QUERY_BARE = SCHEMA.format(project=PROJECT, issue_field="")
NOT_ACCESSIBLE = "Resource not accessible by integration"
# The largest page GitHub gives: a call's points count the pages it asks for, not their size. all_values reads what is past it.
FIELD_VALUES = """{ pageInfo { hasNextPage endCursor } nodes { __typename
    ... on ProjectV2ItemFieldSingleSelectValue { name optionId field { ... on ProjectV2FieldCommon { id name } } }
    ... on ProjectV2ItemFieldIterationValue { title iterationId field { ... on ProjectV2FieldCommon { id name } } } } }"""
ITEM_FIELDS = f"""fragment Item on ProjectV2Item {{
  id type updatedAt isArchived project {{ id }}
  fieldValues(first: 100) {FIELD_VALUES}""" + """
  content { __typename
    ... on DraftIssue { title body updatedAt }
    ... on Issue { """ + issue_board.ISSUE_FIELDS + """
      issueFieldValues(first: 10) { nodes { __typename
        ... on IssueFieldSingleSelectValue { name optionId field { ... on IssueFieldSingleSelect { id name } } } } } }
    ... on PullRequest { id number title url state body updatedAt authorAssociation repository { nameWithOwner }
      labels(first: 30) { nodes { name } } assignees(first: 10) { nodes { login } } milestone { title } } }
}"""
ITEMS_QUERY = """query BoardItems($id: ID!, $after: String, $query: String) {
  node(id: $id) { ... on ProjectV2 {
    items(first: 100, after: $after, query: $query) { totalCount pageInfo { hasNextPage endCursor } nodes { ...Item } } } }
}
""" + ITEM_FIELDS
ITEM_QUERY = "query BoardItem($id: ID!) { node(id: $id) { ...Item } }\n" + ITEM_FIELDS
VALUES_QUERY = f"""query BoardItemValues($id: ID!, $after: String) {{
  node(id: $id) {{ ... on ProjectV2Item {{ fieldValues(first: 100, after: $after) {FIELD_VALUES} }} }} }}"""
STAMP_QUERY = """query BoardStamp($id: ID!) {
  node(id: $id) { ... on ProjectV2 { updatedAt closed items(first: 1) { totalCount }
    repositories(first: 20) { nodes { nameWithOwner
      issues(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes { updatedAt } }
      pullRequests(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes { updatedAt } } } } } }
}"""
ISSUE_ITEMS_QUERY = f"""query IssueItems($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{ issue(number: $number) {{ id
    projectItems(first: 10) {{ nodes {{ id project {{ id number closed {OWNER}
      repositories(first: 20) {{ nodes {{ nameWithOwner }} }} }} }} }} }} }}
}}"""
REPO_QUERY = """query RepoLabel($owner: String!, $name: String!, $label: String!) {
  repository(owner: $owner, name: $name) { id isPrivate label(name: $label) { id } }
}"""
VIEWER_QUERY = "query Viewer { viewer { login } }"
MOVE = """mutation BoardMove($input: UpdateProjectV2ItemFieldValueInput!) {
  updateProjectV2ItemFieldValue(input: $input) { projectV2Item { id } } }"""
CLEAR = """mutation BoardClear($input: ClearProjectV2ItemFieldValueInput!) {
  clearProjectV2ItemFieldValue(input: $input) { projectV2Item { id } } }"""
BLANK = "REDACTED"  # the type of an item whose issue the token may not read: it comes with no title, number or fields
UNREAD = "Could not resolve to a"  # how GitHub names a repository or an issue the token may not read
PRIORITY = """mutation BoardPriority($input: SetIssueFieldValueInput!) {
  setIssueFieldValue(input: $input) { issue { id } } }"""
ADD = """mutation BoardAdd($input: AddProjectV2ItemByIdInput!) {
  addProjectV2ItemById(input: $input) { item { id } } }"""
CREATE = """mutation BoardCreate($input: CreateIssueInput!) {
  createIssue(input: $input) { issue { id number url projectItems(first: 10) { nodes { id project { id } } } } } }"""


def moment():
    """The time now, and always later than the one given before: reads, writes and drops of a board are told apart by when
    they came, and a clock may stand still between two of them (on Windows, for up to 16 ms)."""
    with MOMENT_LOCK:
        MOMENT["last"] = max(time.time(), math.nextafter(MOMENT["last"], math.inf))
        return MOMENT["last"]


def graphql(document, **variables):
    """One GraphQL call through the deck's GitHub client: GitHub's "data", or a Hold for its errors."""
    return github.client().graphql(document, variables).data


def projects(key, document, **variables):
    """A GraphQL call about the Projects board `key`: own_call where a personal account owns it, else graphql."""
    return (own_call if own_board(key) else graphql)(document, **variables)


def own_call(document, **variables):
    """A GraphQL call about a personal account's Projects boards, with the token of the sign-in for them. One that has
    ended, here or in another process, takes its boards with it (signin_changed)."""
    try:
        return board_signin.graphql(document, variables)
    except github.Lapsed:
        signin_changed()
        raise
    except Hold:
        with BOARD_LOCK:
            read = any(own_board(one, ask=False) for one in CACHE)
        if read and not board_signin.status()["signed_in"]:
            signin_changed()
        raise


def own_board(key, ask=True):
    """Whether `key` is a Projects board that a personal account owns. With ask=False, only as far as GitHub has
    already said."""
    owner = split(key)[0].lower()
    return not issue_board.repo_of(key) and (personal(owner) if ask else PERSONAL.get(owner, False))


def signin_changed():
    """The sign-in for personal accounts' Projects boards was made, changed, dropped or refused: forget what was read
    with the one before, which another may not read, and have the board list and Setup read again."""
    with BOARD_LOCK:
        keys = [key for key in {*CACHE, *WATCHED} if own_board(key, ask=False)]
    forget(keys)
    relist()
    events.bump("signin")
    for key in keys:  # an open tab reads its board again, or says why it cannot
        events.bump(f"board:{key}")


# Names and ids

class Gone(Hold):
    """The item has left the board, or the board is gone."""


def configure(cfg):
    """Take the board's settings from the deck's config: when it starts, and on each reload. Boards read
    with other field names are read whole on their next sync, and nothing is written to them through the
    fields they had (current_fields) until then."""
    global WATCH, STAMP_EVERY, FULL_EVERY, BOARDS_AGE
    WATCH, STAMP_EVERY = cfg["board_watch_seconds"], cfg["board_check_seconds"]
    FULL_EVERY, BOARDS_AGE = cfg["board_full_minutes"] * 60, cfg["board_list_minutes"] * 60
    with BOARD_LOCK:
        labels = {key: cfg[key] for key in LABELS}
        if (NAMES, LABELS) != (cfg["board_fields"], labels):
            NAMES.clear()
            NAMES.update(cfg["board_fields"])
            LABELS.update(labels)
            for entry in CACHE.values():
                entry["full_at"] = 0


def label_names(key):
    """The labels that hold an issue's Status, Priority and Size on the issues board `key`, as the settings have them:
    its columns end with those a task sets, and `closed` is the one a merge sets."""
    ours = LABELS["board_labels"]
    tasks_set = [status_name(LABELS, key, transition) for transition in TRANSITIONS]
    return {"status": issue_board.distinct([*ours["columns"], *tasks_set]), "priority": issue_board.distinct(ours["priority"]),
            "size": issue_board.distinct(ours["size"]), "closed": tasks_set[-1]}


def names_for(key):
    """The names board `key` is read with now, kept beside its fields so a change of them is seen. With a personal
    account's Projects board goes the sign-in it is read with (foreign)."""
    if own_board(key):
        return NAMES | {"signin": board_signin.mark()}
    return dict(NAMES) | ({"labels": label_names(key)} if issue_board.repo_of(key) else {})


def read_by(entry):
    """The mark of the sign-in a personal account's Projects board was read with; None for any other board's copy, and for
    one saved before copies named it."""
    return (entry.get("names") or {}).get("signin")


def is_own(key, entry):
    """own_board, as the board's copy says it: GitHub is asked only for a copy saved before copies did."""
    return entry["own"] if "own" in entry else own_board(key)


def foreign(key, entry):
    """Whether the copy of a personal account's Projects board was read with a sign-in that is not the one kept now, or
    names none: what it holds, the one kept now may not read, so nothing of it is answered or acted on. The copy itself
    says so, as another process may have changed the sign-in, and a copy on disk may have outlived it."""
    if not is_own(key, entry):
        return False
    read = read_by(entry)
    return read is None or read != board_signin.mark()


def same_signin(key, mark):
    """Refuse what was read or written of a card with the sign-in `mark` (read_by) once another, or none, is kept: the one
    kept now may not read that card. On any other board `mark` is None, and nothing is refused."""
    if mark != (board_signin.mark() if own_board(key) else None):
        raise Gone(f"The sign-in for board {key} changed meanwhile; open the board again")


def cached(key):
    """The board in memory, or None. One read with another sign-in is forgotten, as signin_changed does."""
    with BOARD_LOCK:
        entry = CACHE.get(key)
    if entry is not None and foreign(key, entry):
        signin_changed()
        return None
    return entry


def split(key):
    """A board's owner, and its number or an issues board's repo:<name>."""
    found = KEY.fullmatch(key or "")
    if not found:
        raise Hold("Name a board as owner and number")
    return found[1], found[2]


def board_key(owner, number):
    """'owner/n' from a request's owner and number, checked. GitHub logins and repositories ignore case; keys are
    lower case."""
    key = f"{owner or ''}/{number or ''}".lower()
    split(key)
    return key


def repos(cfg):
    """Each repository whose issues a deck project works, lower-cased, to that project's name: the
    project whose own repository it is, else the public project that takes its dev tickets from it
    (tasks.runs_in picks the project per kind). A public project's own repository has no deck issues."""
    code = {item["issues_repo"].lower(): name for name, item in cfg["projects"].items() if config.public(item)}
    own = {item["repo"].lower(): name for name, item in cfg["projects"].items() if item.get("repo") and not config.public(item)}
    return code | own


def owners(cfg):
    """The GitHub owners of the configured projects' issue repositories: the boards the deck may read."""
    return sorted({repo.split("/")[0] for repo in repos(cfg)})


def may_read(cfg, key):
    """Whether the deck may read the board `key` under `cfg`: its owner owns a deck project's issues repository, or
    an issues board's repository is one."""
    repo = issue_board.repo_of(key)
    return repo in repos(cfg) if repo else split(key)[0].lower() in owners(cfg)


def allowed_key(cfg, key):
    if not may_read(cfg, key):
        repo = issue_board.repo_of(key)
        raise Hold(f"{repo} is the issues repository of no deck project" if repo else
                   f"{split(key)[0]} owns no repository of a deck project")
    return key


def viewer(fresh=False):
    """Your GitHub login, for telling your own assignment from someone else's. Read once, and again when `fresh`: you
    may have signed in as another account since."""
    if fresh or VIEWER["login"] is None:
        VIEWER["login"] = graphql(VIEWER_QUERY)["viewer"]["login"]
    return VIEWER["login"]


# Reading

def project_of(node, login):
    return {"key": f"{login.lower()}/{node['number']}", "id": node["id"], "owner": login, "number": node["number"],
            "title": node.get("title", ""), "url": node.get("url", ""), "closed": bool(node.get("closed")),
            "updated": node.get("updatedAt"),
            "repos": [repo["nameWithOwner"] for repo in ((node.get("repositories") or {}).get("nodes") or []) if repo]}


def issue_project(key):
    """The issues board `key` as a Projects board's project, read from GitHub."""
    return issue_board.project(issue_board.repo_of(key), label_names(key), NAMES)


def owner_boards(login, asked):
    """One owner's (boards, problems, unread): an organization's are its GitHub Projects, a personal account's one for
    each of its repositories in `asked`, those whose issues a deck project works, as an App's token cannot reach its
    Projects, then those Projects once the user signed in for them. `unread` says GitHub gave no list."""
    try:
        owner = graphql(BOARDS_QUERY, login=login).get("repositoryOwner")
    except Hold as problem:
        return [], [f"{login}: {problem}"], True
    if not owner:
        return [], [f"{login}: no such GitHub owner"], True
    PERSONAL[login] = owner.get("__typename") == "User"
    if not PERSONAL[login]:
        return [project_of(node, owner["login"]) for node in ((owner.get("projectsV2") or {}).get("nodes") or []) if node], [], False
    found, problems = [], []
    for repo in [repo for repo in asked if repo.split("/")[0] == login]:
        try:
            node = issue_project(issue_board.key_of(repo))
            found.append(project_of(node, node["owner"]))
        except Hold as problem:
            problems.append(f"{repo}: {problem}")
    try:
        if board_signin.status()["signed_in"]:
            node = own_call(OWN_BOARDS_QUERY, login=login).get("user") or {}
            found += [project_of(one, node["login"]) for one in ((node.get("projectsV2") or {}).get("nodes") or []) if one]
    except github.Lapsed:
        pass  # Setup says so, and the issues boards stand
    except Hold as problem:
        problems.append(f"{login}'s Projects: {problem}")
    return found, problems, bool(problems)


def boards(cfg, max_age=None):
    """The boards of the configured projects' owners, newest first: {boards, problems}. Read at most every
    BOARDS_AGE seconds, and again after a sign-in or sign-out (relist) or once the projects' issue repositories
    are others. A list that either change overtook is answered, but it is not kept and forgets no board."""
    asked = sorted(repos(cfg))
    with BOARD_LOCK:
        if LISTED["boards"] is not None and LISTED["repos"] == asked and time.time() - LISTED["at"] < (BOARDS_AGE if max_age is None else max_age):
            return {"boards": list(LISTED["boards"]), "problems": list(LISTED["problems"])}
        signed = LISTED["signed"]

    def current():
        return LISTED["signed"] == signed and sorted(repos(cfg)) == asked
    began, found, problems, unread = moment(), [], [], False
    for login in sorted({repo.split("/")[0] for repo in asked}):
        listed, failed, missed = owner_boards(login, asked)
        found, problems, unread = found + listed, problems + failed, unread or missed
    with BOARD_LOCK:
        if current():
            LISTED.update(at=time.time(), boards=found, problems=problems, repos=asked)
    if not unread:
        forget_gone({board["key"] for board in found}, began, current)
    return {"boards": list(found), "problems": problems}


def relist():
    """Read the board list again when it is next asked for: the sign-in it was read with has changed."""
    with BOARD_LOCK:
        LISTED.update(at=0, boards=None, problems=[], signed=LISTED["signed"] + 1)


def forget_gone(keys, began, current=lambda: True):
    """Forget the boards that left the list (deleted, or of an owner no project names any more): their
    saved copies, their rows in memory and their watch, so the loop reads them no more. A board's items
    stay on disk only while the deck may still read it. A read of one already under way when it left
    keeps nothing either (see land). Only after a list that read every owner, so an owner that failed to
    answer keeps its copies.

    The list began at `began`. A board dropped after that is still forgotten, even when the list names
    it: the list read the owners as they were before, so it does not clear that board's mark in GONE. A list that is no
    longer `current` forgets nothing. That is asked under BOARD_LOCK, so a board opened after the change that overtook
    the list is cached and saved only once this is done."""
    kept = {disk(key).name for key in keys}
    with BOARD_LOCK:
        if not current():
            return
        drop([key for key in {*CACHE, *WATCHED} if key not in keys])
        for key in [key for key, at in GONE.items() if key in keys and at < began]:
            del GONE[key]  # on the list again
        prune(config.HOME / "boards", lambda name: name not in kept)


def forget(keys):
    """Forget the boards `keys` as forget_gone forgets one that left the list: their saved copies, their
    rows in memory and their watch, and what a read of one already under way finds. The loop calls it
    for a watched board whose owner no deck project names any more, without waiting for the next list."""
    doomed = {disk(key).name for key in keys}
    with BOARD_LOCK:
        drop(keys)
        prune(config.HOME / "boards", lambda name: name in doomed)


def drop(keys):
    """Take boards out of memory and the watch, and note when in GONE (see land). Under BOARD_LOCK."""
    now = moment()
    for key in keys:
        CACHE.pop(key, None)
        WATCHED.pop(key, None)
        GONE[key] = now


def prune(folder, doomed):
    """Delete the saved board copies in `folder` whose names `doomed` is true of. The folder is opened
    without following a link and each name is deleted inside that open folder, so a link put at the
    folder, or in place of it while this runs, never deletes files elsewhere. Only names disk() gives
    a board are deleted: any other file in the folder is not the deck's to remove."""
    try:
        handle = system.open_folder(folder)
    except FileNotFoundError:
        return
    except OSError as error:
        # The open refused it; this only names why (macOS says ENOTDIR for a link opened as a folder).
        reason = "is a link" if folder.is_symlink() else str(error)
        print(f"Saved boards not pruned: {folder} {reason}", file=sys.stderr, flush=True)
        return
    try:
        try:
            names = system.names_in(handle)
        except OSError as error:  # out of descriptors, say: the list the caller asked for still stands
            print(f"Saved boards not pruned: {folder} {error}", file=sys.stderr, flush=True)
            return
        for name in names:
            if not SAVED.fullmatch(name) or not doomed(name):
                continue
            try:
                system.unlink_in(name, handle)
            except FileNotFoundError:
                pass
            except OSError as error:  # a folder with a saved copy's name, say: not one the deck wrote
                print(f"Saved board {name} not pruned: {error}", file=sys.stderr, flush=True)
    finally:
        system.close_folder(handle)


def select(field):
    return field and {"id": field["id"], "name": field["name"],
                      "options": [{"id": option["id"], "name": option["name"]} for option in field.get("options") or []]}


def schema_of(project, own=False):
    """The fields a card shows and a client may set, with their option ids in board order. `own`: the board is a
    personal account's, whose Priority is a single-select field of the board."""
    fields = [field for field in (project.get("fields") or {}).get("nodes") or [] if field]

    def single(name):
        return next((field for field in fields if field.get("__typename") == "ProjectV2SingleSelectField"
                     and field.get("name") == NAMES[name] and not field.get("isIssueField")), None)
    iteration = next((field for field in fields if field.get("__typename") == "ProjectV2IterationField"), None)
    priority = next((field for field in fields if field.get("isIssueField")
                     and (field.get("issueField") or {}).get("name") == NAMES["priority"]), None)
    return {
        "status": select(single("status")), "size": select(single("size")),
        "iteration": iteration and {"id": iteration["id"], "name": iteration["name"], "options": [
            {"id": item["id"], "name": item["title"], "start": item.get("startDate"), "days": item.get("duration")}
            for item in ((iteration.get("configuration") or {}).get("iterations") or [])]},
        # Every single-select field the board itself has, Status and Size among them. A label is no field.
        "selects": [select(field) for field in fields if field.get("__typename") == "ProjectV2SingleSelectField"
                    and not field.get("isIssueField") and not field.get("isLabel")],
        # Elsewhere Priority is an issue field of the organization, not of the board: setIssueFieldValue writes it.
        "priority": select(single("priority")) if own else priority and select(priority["issueField"]) | {"project_field": priority["id"]},
        "workflows": [flow["name"] for flow in ((project.get("workflows") or {}).get("nodes") or []) if flow and flow.get("enabled")],
    }


def row_of(node, own=False):
    """One board item as a flat row: an issue, a pull request or a draft. Only an issues board reads `issue_type`.
    `own`: as in schema_of."""
    content = node.get("content") or {}
    values, selects = {}, {}
    for value in (node.get("fieldValues") or {}).get("nodes") or []:
        field = (value or {}).get("field") or {}
        name = field.get("name")
        if value and value.get("__typename") == "ProjectV2ItemFieldSingleSelectValue" and name:
            values[name] = (value.get("name"), value.get("optionId"))
            if value.get("optionId") and not field.get("isLabel"):
                selects[name] = {"id": value["optionId"], "name": value.get("name")}
        elif value and value.get("__typename") == "ProjectV2ItemFieldIterationValue":
            values[" iteration"] = (value.get("title"), value.get("iterationId"))
    issue_fields = {((value.get("field") or {}).get("name")): (value.get("name"), value.get("optionId"))
                    for value in ((content.get("issueFieldValues") or {}).get("nodes") or []) if value and value.get("field")}
    status, status_id = values.get(NAMES["status"], (None, None))
    priority, priority_id = (values if own else issue_fields).get(NAMES["priority"], (None, None))
    summary = content.get("subIssuesSummary") or {}
    def nodes(name):
        return ((content.get(name) or {}).get("nodes") or [])
    links = links_of(content)
    return {
        "item": node["id"], "type": node.get("type") or "", "issue_type": (content.get("issueType") or {}).get("name"), "issue_id": content.get("id"),
        "number": content.get("number"), "repo": (content.get("repository") or {}).get("nameWithOwner"),
        "title": content.get("title") or "", "state": content.get("state") or ("DRAFT" if content else ""),
        "status": status, "status_id": status_id, "priority": priority, "priority_id": priority_id,
        "size": values.get(NAMES["size"], (None,))[0], "iteration": values.get(" iteration", (None,))[0],
        "selects": selects,
        "assignees": [person["login"] for person in nodes("assignees") if person],
        "labels": [label["name"] for label in nodes("labels") if label],
        "milestone": (content.get("milestone") or {}).get("title"),
        # An epic is its repository and number: on a board of several repositories, a#7 and b#7 are two.
        "parent": ({"number": content["parent"]["number"], "title": content["parent"].get("title", ""),
                    "repo": (content["parent"].get("repository") or {}).get("nameWithOwner")}
                   if content.get("parent") else None),
        "sub": {"total": summary.get("total", 0), "completed": summary.get("completed", 0)},
        "prs": [{"number": pull["number"], "state": pull["state"], "url": pull["url"]}
                for pull in nodes("closedByPullRequestsReferences") if pull],
        "updated": content.get("updatedAt") or node.get("updatedAt"),
        "trusted": content.get("authorAssociation") in tools.TRUSTED,
        "url": content.get("url"), "body": (content.get("body") or "")[:BODY_LIMIT],
        "blocked_by": blockers_of(content.get("body")),
    } | ({"links": links} if links else {})


def blockers_of(body):
    """The entries of a ticket's Blocked by line, read from its whole body ([] when it has none): the
    row's `body` is only a preview, and a line past it still holds the ticket back. Every reference is
    kept; each entry's text is cut to ENTRY_LIMIT characters. None when the line names a number too long
    to read: its blockers are unknown, so the ticket stays out of Run ready, and the rest of the board
    still loads."""
    try:
        entries = tools.blockers(body or "") or []
    except ValueError:
        return None
    return [entry | {"text": entry["text"][:ENTRY_LIMIT]} for entry in entries]


def links_of(content):
    """The issues GitHub's own blocked-by links of an issue name, each {repo, number, state, updated}: state OPEN or
    CLOSED, updated when that issue last changed, its repo lowercased. One that GitHub counts and does not show, as in a
    repository the token may not read, has null for all four: the deck cannot tell that it is closed."""
    found = content.get("blockedBy") or {}
    shown = [{"repo": node["repository"]["nameWithOwner"].lower(), "number": node["number"], "state": node["state"], "updated": node["updatedAt"]}
             for node in found.get("nodes") or [] if node]
    return shown + [{"repo": None, "number": None, "state": None, "updated": None}] * (found.get("totalCount", 0) - len(shown))


def links_read(row):
    """Whether the deck has read a row's blocked-by links: a row without `links` has none, and load_disk gives None to
    one saved before rows kept them."""
    return row.get("links", ()) is not None


def blockers_read(row):
    """Whether a row carries its Blocked by entries and its links: one saved before rows kept them does not, nor one
    whose line the deck could not read (None)."""
    return isinstance(row.get("blocked_by"), list) and links_read(row)


def all_values(key, node):
    """A Projects board's item with all its field values: those past the first page take a call of 1 point for each more."""
    values = (node or {}).get("fieldValues") or {}
    while (values.get("pageInfo") or {}).get("hasNextPage"):
        found = projects(key, VALUES_QUERY, id=node["id"], after=values["pageInfo"]["endCursor"]).get("node")
        if not found:
            raise Hold("GitHub no longer shows an item of the board; it is read again on the next check")
        values = found["fieldValues"] | {"nodes": values["nodes"] + found["fieldValues"]["nodes"]}
    return node and node | {"fieldValues": values}


def pages(key, project_id, since=None):
    """Every item of a board, or those updated from the day `since` on, 100 at a time, MAX_PAGES at most: (rows by item
    id, (how many items were read, archived and blank ones too, how many there are) when some were left unread, else
    None, the ids of the items of a personal account's board that came blank, the ids of every item read)."""
    rows, blank, seen, after, read, total, own = {}, set(), set(), None, 0, 0, own_board(key)
    for _ in range(MAX_PAGES):
        items = page(key, project_id, after, since)
        total = items["totalCount"]
        read += len(items["nodes"])
        for item in filter(None, items["nodes"]):
            seen.add(item["id"])
            if own and item.get("type") == BLANK:
                blank.add(item["id"])
            elif not item.get("isArchived"):
                rows[item["id"]] = row_of(item, own)
        if not items["pageInfo"]["hasNextPage"]:
            return rows, None, blank, seen
        after = items["pageInfo"]["endCursor"]
    return rows, (read, total), blank, seen


def cut_notice(key, read, total):
    """What a board says when it has more items than the deck reads."""
    if issue_board.repo_of(key):
        return issue_board.cut_notice(read, total)
    return (f"The deck read only the first {read:,} of this board's {total:,} items. The rest are in no column and no count, "
            "and a ticket that one of them blocks is left out of Run ready unless GitHub's own Blocked by link says that one is closed.")


def notice_of(fields):
    """What a board says above its cards when it was read without its Priority, in part, or both."""
    return " ".join(said for said in (fields.get("notice"), fields.get("cut")) if said)


def page(key, project_id, after, since):
    repo = issue_board.repo_of(key)
    if repo:
        return issue_board.page(repo, after, since, label_names(key), NAMES)
    node = projects(key, ITEMS_QUERY, id=project_id, after=after, query=since and f"updated:>={since}").get("node")
    if not node:
        raise Hold("The board is gone, or you can no longer read it")
    return node["items"] | {"nodes": [all_values(key, item) for item in node["items"]["nodes"]]}


def read_schema(key):
    """The project and its fields, from GitHub. When GitHub refuses the App the board's issue field, and the board
    reads without it, its fields have no Priority and their notice says which permission the App lacks."""
    if issue_board.repo_of(key):
        node = issue_project(key)
        return project_of(node, node["owner"]), schema_of(node) | {"notice": ""}
    owner, number = split(key)[0], int(split(key)[1])
    notice = ""
    try:
        found = projects(key, SCHEMA_QUERY, login=owner, number=number).get("repositoryOwner") or {}
    except github.Refused as refused:
        if NOT_ACCESSIBLE not in str(refused):
            raise
        found = projects(key, SCHEMA_QUERY_BARE, login=owner, number=number).get("repositoryOwner") or {}
        notice = issue_fields_notice(found.get("login") or owner)
    project = found.get("projectV2")
    if not project:
        raise Hold(f"No board {key} that you can read")
    return project_of(project, found.get("login") or owner), schema_of(project, own_board(key)) | {"notice": notice}


def issue_fields_notice(owner):
    """What a board read without its issue field says: the permission the App lacks, and where it is granted."""
    page = f"https://github.com/organizations/{owner}/settings/installations"
    return (f"Priority is off: the GitHub App's installation on {owner} lacks the organization's Issue fields permission "
            f"(read), which reading Priority needs. Fix: {github.issue_fields_fix(owner, page)}.")


def stamp_of(key, project_id):
    """What changes when anything on the board does, for 1 point."""
    repo = issue_board.repo_of(key)
    if repo:
        return issue_board.stamp(repo)
    node = projects(key, STAMP_QUERY, id=project_id).get("node")
    if not node:
        raise Hold("The board is gone, or you can no longer read it")
    newest = max((item["updatedAt"] for repo in node["repositories"]["nodes"] if repo
                  for kind in ("issues", "pullRequests") for item in repo[kind]["nodes"] if item), default="")
    return {"updated": node["updatedAt"], "total": node["items"]["totalCount"], "newest": newest,
            "closed": bool(node.get("closed"))}


def disk(key):
    owner, number = split(key)
    # ":" is in no file name on Windows, and "." in no login, so the two kinds of name never meet.
    name = number.replace(issue_board.MARK, ".repo.") if issue_board.repo_of(key) else f"-{number}"
    return config.HOME / "boards" / f"{owner}{name}.json"


def load_disk(key):
    try:
        entry = json.loads(disk(key).read_text(encoding="utf-8"))
        entry["items"] = {row["item"]: row for row in entry["items"]}
        rows = entry["items"].values()
        if "links" not in entry:
            for row in rows:
                row["links"] = None
        if "selects" not in (entry.get("fields") or {}) or not all("blocked_by" in row and "selects" in row and links_read(row) for row in rows):
            entry["full_at"] = 0  # saved before boards kept these: the next sync reads the board whole
        if "seen" not in entry:
            entry["full_at"] = 0  # nor does this copy say what was read: it may be cut and not say so
        return {"names": FIRST_NAMES} | entry | {"checked": 0, "error": "", "written": {}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def from_disk(key, began):
    """The board's saved copy, put in the cache unless forget_gone or forget dropped the board after
    `began`, when the read of the copy began: then it is only returned, as land returns such a read. None when there is
    none, or it was read with another sign-in or names none: the next read of the board replaces it."""
    entry = load_disk(key)
    if entry is None or foreign(key, entry):
        return None
    with BOARD_LOCK:
        if GONE.get(key, 0) >= began:
            return entry
        return CACHE.setdefault(key, entry)


def save_disk(key, entry):
    folder = disk(key).parent
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = {name: entry[name] for name in ("project", "fields", "names", "stamp", "synced", "full_at", "own", "blank", "seen") if name in entry}
    kept["links"] = True  # a row without links has none, where a copy saved before rows kept them cannot tell
    try:
        config.write_private(disk(key), json.dumps(kept | {"items": list(entry["items"].values())}), replace=True)
    except OSError as error:  # the board still works from memory
        print(f"Could not save board {key}: {error}", file=sys.stderr, flush=True)


def due(entry):
    """A cached board, its full read still due while a row lacks its single-select options or its links: a write can keep
    one from a copy saved by an earlier version when the card cannot be read again, and no delta is sure to bring it."""
    if not all("selects" in row and links_read(row) for row in entry["items"].values()):
        entry["full_at"] = 0
    return entry


def outdated(fields, rows):
    """Whether a row names a single-select field or option that the fields do not, as one read after a rename does."""
    known = {field["name"]: field["options"] for field in fields["selects"]}
    return any(chosen not in known.get(name, ()) for row in rows for name, chosen in row["selects"].items())


def land(key, began, fields, items=None, replace=False, changed=True):
    """Put what a read that began at `began` found into the cached board: `fields` over the entry, and
    `items` merged by id (or, with replace, in place of them all). A card written or dropped here after
    the read began keeps what the write left. Returns the entry, or None, with nothing kept, when a delta has no
    cached board to join, or its rows or the cached ones do not match the fields: only a full read brings both up to date.

    A read that began before forget_gone or forget dropped the board neither caches nor saves what it
    found: the entry is only returned. One that began after it is a new read, and the board is kept again."""
    with BOARD_LOCK:
        if GONE.get(key, 0) >= began:
            current = CACHE.get(key) or {"items": {}, "written": {}}
            return current | fields | {"items": current["items"] if items is None else items, "written": {}}
        GONE.pop(key, None)
        current = CACHE.get(key) or {"items": {}, "written": {}}
        written = {item: at for item, at in current.get("written", {}).items() if at >= began}
        rows = current["items"] if items is None else items if replace else {**current["items"], **items}
        if written and items is not None:
            rows = dict(rows)
            for item in written:
                if item in current["items"]:
                    rows[item] = current["items"][item]
                else:
                    rows.pop(item, None)
        # Checked under the lock: a card read again while the delta was read may be the only row to show a rename.
        # A board forgotten and listed again since the delta began has no cached fields or rows for it to join.
        if items is not None and not replace and ("fields" not in current or outdated(current["fields"], [*items.values(), *rows.values()])):
            return None
        entry = CACHE[key] = due(current | fields | {"items": rows, "written": written})
    if changed:
        with BOARD_LOCK:  # under the lock, so no forget can delete the file between the check and the write
            newest = CACHE.get(key)
            if newest is None:  # forgotten since: nothing goes back on disk
                return entry
            save_disk(key, newest)
        events.bump(f"board:{key}")
    return entry


def changes(key, entry):
    """The rows of a board that changed since it was last synced, and the ids of the items that came blank."""
    # GitHub filters items by day: a day back covers any time zone and a sync that ran late.
    since = (datetime.fromtimestamp(entry["synced"], UTC) - timedelta(days=1)).date().isoformat()
    rows, _, blank, _ = pages(key, entry["project"]["id"], since)
    if entry["fields"].get("cut"):  # an item left unread that changed is still past the cut its notice names
        # seen: what the last full read reached, a card archived or dropped since too, which may come back
        held = {*entry["items"], *entry.get("seen", ())}
        rows, blank = {item: row for item, row in rows.items() if item in held}, blank & held
    return rows, blank


def area_stale(cfg, key, entry, stamp):
    """Whether a board that names an area field has other single-select fields than those cached. A rename of a field
    moves the board's update time and no card's, so no delta need show it: the fields are read again, for 1 point."""
    return bool(area_name(cfg or {}, key)) and stamp["updated"] != entry["stamp"]["updated"] \
        and read_schema(key)[1]["selects"] != entry["fields"]["selects"]


def land_delta(key, entry, stamp, began, cfg):
    """Read what changed since the board was last synced into the cached board. Returns the entry, or None when only a
    full read brings the board up to date: a card it holds turned blank, or a field or option was renamed."""
    if area_stale(cfg, key, entry, stamp):
        return None
    rows, blank = changes(key, entry)
    if blank & entry["items"].keys():
        return None
    blank = sorted({*entry.get("blank", ()), *blank} - rows.keys())
    return land(key, began, {"stamp": stamp, "synced": began, "checked": began, "error": "", "blank": blank}, rows)


def sync(key, full=False, cfg=None):
    """Bring one board up to date: a stamp check, then a delta or a full read when it changed. Returns
    the entry. The first read of a board raises a Hold when GitHub refuses; later ones keep the rows and
    record the error, which shows the board as stale.

    With `cfg`, as the loop calls it, the owner is checked again once the read's turn comes: a reload may
    have removed it while the read waited. Such a board is forgotten unread, and None returned."""
    with FETCH_LOCK:
        if cfg is not None and not may_read(cfg, key):
            forget([key])
            return None
        entry = cached(key)
        began = moment()
        if entry is None:
            entry = from_disk(key, began)
        try:
            # A copy from disk may have been read with the names of earlier settings, which no stamp tells.
            named = entry is not None and entry.get("names", FIRST_NAMES) == names_for(key)
            if entry is not None and named and not full and began - entry["full_at"] < FULL_EVERY:
                stamp = stamp_of(key, entry["project"]["id"])
                if stamp["total"] == entry["stamp"]["total"]:
                    if stamp == entry["stamp"]:
                        return land(key, began, {"synced": began, "checked": began, "error": ""},
                                    changed=bool(entry["error"]))
                    landed = land_delta(key, entry, stamp, began, cfg)
                    if landed is not None:
                        return landed
            names = names_for(key)  # what read_schema reads with, kept beside the fields it finds
            project, fields = read_schema(key)
            stamp = stamp_of(key, project["id"])  # before the items, so a change made while they are read shows next time
            rows, cut, blank, seen = pages(key, project["id"])
            if cut:
                fields["cut"] = cut_notice(key, *cut)
            return land(key, began, {"project": project, "fields": fields, "names": names, "own": own_board(key), "stamp": stamp,
                                     "synced": began, "full_at": began, "checked": began, "error": "", "blank": sorted(blank),
                                     "seen": sorted(seen)}, rows, replace=True)
        except (Hold, AttributeError, KeyError, TypeError, ValueError) as error:
            if entry is None:
                raise Hold(str(error)) from error
            message = str(error) or type(error).__name__
            return land(key, began, {"checked": began, "error": message}, changed=entry["error"] != message)


def watch(key):
    with BOARD_LOCK:
        WATCHED[key] = time.time() + WATCH


def watched():
    now = time.time()
    with BOARD_LOCK:
        for key in [key for key, until in WATCHED.items() if until < now]:
            del WATCHED[key]
        return sorted(WATCHED)


def entry_for(key):
    """The board as cached, reading it first when the deck has no copy, not even on disk."""
    entry = cached(key)
    if entry is None:
        entry = from_disk(key, moment())
        if entry is not None:
            WAKE.set()  # the copy from disk is checked on the loop's next pass
        else:
            entry = sync(key, full=True)
    return entry


def view(cfg, key):
    """GET /api/board: the board as last read, each row with its deck project, task and actions. Marks
    the board watched, so the loop keeps it current while someone looks."""
    allowed_key(cfg, key)
    watch(key)
    entry = entry_for(key)
    found = lookups(cfg, entry, tasks.load_all())
    # kind_labels: the label Run puts on a card it runs as research, dev or decision. done_status: the
    # Status a merge sets on this board ([board_status] merged), where a closed issue's card belongs. queued_status:
    # the one a Run sets, so that a card moved there can be offered its run. destinations: where a Run of each kind
    # on each repository's issues may work, for the question before it.
    said = [notice_of(entry["fields"] or {}), area_notice(cfg, key, entry["fields"])]
    return {"project": entry["project"], "fields": (entry["fields"] or {}) | {"area": found.area}, "kind_labels": tasks.kind_labels(cfg),
            "destinations": {repo: {kind: tasks.destinations(cfg, repo, kind) for kind in tasks.RUN_KINDS} for repo in found.projects},
            "done_status": status_name(cfg, key, "merged"), "queued_status": status_name(cfg, key, "queued"),
            "items": [decorate(cfg, row, entry, found) for row in entry["items"].values()],
            "synced": entry["synced"], "stale": stale(entry), "error": entry["error"], "hidden": hidden(key, entry),
            "signin": read_by(entry),
            "notice": " ".join(filter(None, said)), "partial": bool((entry["fields"] or {}).get("cut"))}


def area_name(cfg, key):
    """The field that config's [board_area."<owner>/<n>"] says holds a ticket's area on a board; "" where it names none, and
    on an issues board, which has no fields. Read when a board is answered, so a change of it takes no read of GitHub."""
    return "" if issue_board.repo_of(key) else ((cfg.get("board_area") or {}).get(key) or {}).get("field", "")


def area_field(cfg, key, fields):
    """The board's area field among its single-select fields, or None."""
    name = area_name(cfg, key)
    return next((field for field in (fields or {}).get("selects") or [] if field["name"] == name), None)


def area_notice(cfg, key, fields):
    """What a board says when it has no field named as its area field: the setting, and the fields it could name. Nothing while a copy from an earlier version does not list its fields."""
    name, fields = area_name(cfg, key), fields or {}
    if not name or "selects" not in fields or area_field(cfg, key, fields):
        return ""
    free = [f'"{field["name"]}"' for field in fields["selects"]]
    could = f"It could be {' or '.join(filter(None, (', '.join(free[:-1]), free[-1])))}." if free else "It has no field that could hold it."
    return (f'No area is shown: [board_area."{key}"] in config.toml names the field "{name}", and this board has no '
            f"single-select field of that name. {could}")


def hidden(key, entry):
    """How many items of a personal account's Projects board its sign-in may not read, which are in no column, and
    whether one that covers private repositories could (`widen`); None when there are none, and on any other board."""
    count = len(entry.get("blank", ())) if is_own(key, entry) else 0
    if not count:
        return None
    try:
        return {"count": count, "widen": not board_signin.status()["private"]}
    except Hold:  # the Keychain does not answer: the board still shows
        return {"count": count, "widen": False}


def stale(entry):
    return bool(entry["error"]) or time.time() - entry["synced"] > STALE_AFTER


def open_tasks(cfg, all_tasks):
    """Each open task by its issue's (repository, number): research and dev on one repository's issues may run in
    different projects."""
    return {(tasks.issue_repo(cfg, task), task.get("issue") or task.get("epic")): task
            for task in all_tasks if task["state"] not in tasks.FINISHED}


def states_of(entry):
    """Each issue on a board as (repository, number) -> (OPEN or CLOSED, when it last changed), for the state of a
    ticket's blockers."""
    return {((row.get("repo") or "").lower(), row["number"]): (row["state"], row.get("updated") or "")
            for row in entry["items"].values() if row.get("type") == "ISSUE" and isinstance(row.get("number"), int)}


class Lookups(NamedTuple):
    """What decorate looks a row up in, built once for all the rows of one board, so reading a board does not go
    through every task and project again for each row."""
    projects: dict  # repos
    working: dict  # open_tasks
    states: dict  # states_of
    area: dict | None  # area_field


def lookups(cfg, entry, all_tasks):
    return Lookups(repos(cfg), open_tasks(cfg, all_tasks), states_of(entry), area_field(cfg, entry["project"]["key"], entry["fields"]))


def blockers_in(row, states):
    """The issues a ticket's Blocked by line and its links on GitHub name, each once, as {repo, number, state}: repo is
    null for an issue of the ticket's own repository, and state is the newer of what that issue's card on this board and
    GitHub's link say, OPEN when they disagree and carry the same time, else None. On a ticket with links, `sources` says what named each: "line", "github" or both."""
    own, links = (row.get("repo") or "").lower(), row.get("links") or ()
    def key(ref):
        return ref["repo"] if ref["repo"] != own else None, ref["number"]
    # Never the body: it is cut, and a later Blocked by line would be missed.
    line = {key(ref) for entry in row.get("blocked_by") or [] for ref in entry["refs"]}
    linked = {key(link): (link["state"], link.get("updated") or "") for link in links if link["number"]}
    found = []
    for repo, number in sorted(line | linked.keys(), key=lambda ref: (ref[0] or "", ref[1])):
        seen = [found_in for found_in in (states.get((repo or own, number)), linked.get((repo, number))) if found_in]
        # A card and a ticket's links are read at different times: either can be the one from before a close or a reopen.
        # GitHub's times are in whole seconds, so one time does not say which of the two is older: OPEN holds the ticket.
        state = max(seen, key=lambda one: (one[1], one[0] == "OPEN"))[0] if seen else None
        blocker = {"repo": repo, "number": number, "state": state}
        sources = [name for name, named in (("line", line), ("github", linked)) if (repo, number) in named]
        found.append(blocker | ({"sources": sources} if links else {}))
    return found


def holds(row, states):
    """What a ticket's Blocked by line and its links on GitHub name, for waiting: blockers (blockers_in); untracked, the
    line's entries with no reference, work that has no ticket yet or is the owner's own; unreadable, only when there are
    some: how many links name an issue that GitHub does not show."""
    found = {"blockers": blockers_in(row, states),
             "untracked": [entry["text"][:200] for entry in row.get("blocked_by") or [] if not entry["refs"]]}
    unreadable = sum(not link["number"] for link in row.get("links") or ())
    return found | ({"unreadable": unreadable} if unreadable else {})


def flow(cfg, row, task, states):
    """Where an open ticket stands, for its card and its epic's Run ready. A closed issue is no ticket and says
    only that it does not wait for the owner, {"needs_owner": False}. None for anything else (an epic, a
    pull request, a draft). An open ticket's:

    state: parked, blocked or ready, from its labels ("" when it has none of them); guarded: it carries
    the guarded label; needs_owner: it carries the owner label, whatever its state; blockers,
    untracked and unreadable: what its Blocked by line and its links on GitHub name (holds); batch: Run ready on
    its epic starts it; why: why it does not, in words for you, or None when it does (see refusal)."""
    if row.get("type") != "ISSUE" or (row.get("sub") or {}).get("total"):
        return None
    if row.get("state") != "OPEN":
        return {"needs_owner": False}
    labels, names = set(row.get("labels") or ()), cfg["labels"]
    state = ("parked" if names["parked"] in labels else "blocked" if names["blocked"] in labels
             else "ready" if names["ready"] in labels else "")
    found = {"state": state, "guarded": tasks.is_guarded(cfg, labels), "needs_owner": names["owner"] in labels} | holds(row, states)
    why = refusal(cfg, row, task, found)
    return found | {"batch": why is None, "why": why}


def refusal(cfg, row, task, found):
    """Why Run ready on its epic leaves this ticket out, or None when it starts it. On top of
    tasks.ready_refusal: no pull request of it is open, nobody but you is assigned, and nothing it
    is blocked by holds it back (waiting), whatever its label says."""
    number = row.get("number")
    if not found or "state" not in found:  # a closed issue's says only needs_owner
        return f"Issue #{number} is not an open ticket"
    held = tasks.ready_refusal(cfg, row, task)
    if held:
        return held
    pulls = [f"#{pull['number']}" for pull in row.get("prs") or () if pull.get("state") == "OPEN"]
    if pulls:  # someone works it already, in or outside the deck
        return f"Issue #{number} has an open pull request ({', '.join(pulls)}); run it from its card"
    me = (VIEWER["login"] or "").lower()
    others = [person for person in row.get("assignees") or () if person.lower() != me]
    if others:
        return f"Issue #{number} is assigned to {', '.join(others)}; run it from its card"
    return waiting(row, found)


def waiting(row, found):
    """What a ticket still waits on, in words, or None: an issue its Blocked by line or its links on GitHub name that is
    not known to be closed, work that has no ticket yet, or a line or links the deck has not read."""
    number = row.get("number")
    if not isinstance(row.get("blocked_by"), list):
        return (f"Issue #{number} has a Blocked by line the deck cannot read; fix the line" if "blocked_by" in row
                else f"Issue #{number} has a Blocked by line the deck has not read yet; refresh the board")
    if not links_read(row):
        return f"Issue #{number} has links on GitHub the deck has not read yet; refresh the board"
    still = [f"{b['repo'] or ''}#{b['number']}" for b in found["blockers"] if b["state"] != "CLOSED"]
    if still:
        return f"Issue #{number} still waits on {', '.join(still)}"
    if found["untracked"]:
        return f"Issue #{number} still waits on work with no ticket"
    if found.get("unreadable"):
        return f"Issue #{number} is blocked on GitHub by an issue the deck cannot read"
    return None


def decorate(cfg, row, entry, found=None):
    """A row with the deck project its repository maps to, the open task working it, what a client may
    do with the card, its area, and where it stands as a ticket (flow). `found` is lookups() of this
    board, which a caller that decorates many of its rows builds once and passes for each."""
    found = found or lookups(cfg, entry, tasks.load_all())
    project = found.projects.get((row.get("repo") or "").lower())
    task = found.working.get((row["repo"].lower(), row["number"])) if project else None
    # kind: which of the [labels] kinds the card carries (research, implementation, spike or decision).
    if (entry["fields"] or {}).get("notice"):
        # Read without its issue field, the board has no Priority, so no card shows one: the item query still
        # answers each issue's value, which the board could neither explain nor change.
        row = row | {"priority": None, "priority_id": None}
    row = row | {"project": project, "board": entry["project"]["key"], "kind": tasks.kind_name(cfg, row.get("labels"))}
    area = (row.get("selects") or {}).get(found.area["name"]) if found.area else None
    row |= {"area": area and area["name"], "area_id": area and area["id"]}
    return row | {"task": {"id": task["id"], "state": task["state"], "state_label": tasks.state_label(task),
                           "waiting": bool(tasks.waiting(task)), "rate_limited": bool(task.get("rate_limited")),
                           "review_hold": bool(task.get("review_hold"))} if task else None,
                  "actions": actions(cfg, row, task, entry["fields"]),
                  "flow": flow(cfg, row, task, found.states)}


def actions(cfg, row, task, fields):
    """What a card allows: Run as research, dev or decision, Write spec, Move and Priority."""
    found = [kind for kind in tasks.RUN_KINDS if tasks.run_refusal(cfg, row, kind, task) is None]
    spec = tasks.runs_in(cfg, row.get("repo"), "spec")
    if (row["type"] == "ISSUE" and not task and spec and row["state"] == "OPEN"
            and cfg["projects"][spec]["workflows"].get("spec") and tasks.spec_section(cfg, row)):
        found.append("spec")
    if fields.get("status"):
        found.append("move")
    if fields.get("priority") and row["type"] == "ISSUE":
        found.append("priority")
    return found


def locate(item):
    """The board whose rows hold this item: (key, entry, row). Only an item the deck has read is acted on."""
    if not isinstance(item, str) or not ITEM.fullmatch(item):
        raise Hold("Name a board item by its id (PVTI_… or I_…)")
    with BOARD_LOCK:
        found = next(((key, entry) for key, entry in CACHE.items() if item in entry["items"]), None)
    if found and not foreign(*found):
        return *found, found[1]["items"][item]
    raise Hold("That item is on no board the deck has read; open the board again")


def merge_row(key, row=None, drop=None, mark=None, change=None):
    """Keep a card as a write left it (or drop the item `drop`), noting when, for land. Nothing is kept on a board that has
    been read again since with another sign-in than `mark` (read_by), the one the card was read with.

    With `change`, what is kept is change() of the row the board has by now, so that what another write put there
    meanwhile stays; a card the board no longer has is not put back. Returns the row as written."""
    item = row["item"] if row else drop
    with BOARD_LOCK:
        entry = CACHE.get(key)
        if entry is None or read_by(entry) != mark or (change and item not in entry["items"]):
            return change(row) if change else row
        if change:
            row = change(entry["items"][item])
        rows = {**entry["items"], item: row} if row else {name: kept for name, kept in entry["items"].items() if name != item}
        CACHE[key] = due(entry | {"items": rows, "written": {**entry.get("written", {}), item: moment()}})
    events.bump(f"board:{key}")
    return row


def refresh(key, item):
    """Read one item again (1 point) and keep it in the cached board. Returns the new row. One read with a sign-in that
    changed meanwhile is neither kept nor returned (same_signin)."""
    own = own_board(key)
    mark = board_signin.mark() if own else None  # before the read: a sign-in kept during it has another
    if issue_board.repo_of(key):
        issue = issue_board.read(item)
        node = issue and issue_board.item(issue, label_names(key), NAMES)
    else:
        node = all_values(key, projects(key, ITEM_QUERY, id=item).get("node"))
    same_signin(key, mark)
    with BOARD_LOCK:
        entry = CACHE.get(key)
    if (not node or node.get("isArchived") or (own and node.get("type") == BLANK) or not entry
            or (node.get("project") or {}).get("id") != entry["project"]["id"]):
        merge_row(key, drop=item, mark=mark)
        raise Gone("That item is no longer on the board")
    row = row_of(node, own)
    merge_row(key, row, mark=mark)
    return row


def as_written(key, row, field, chosen):
    """A row with the option `chosen` written to its Status or Priority, or None: on an issues board, in its labels too,
    where one left with no column label shows in the column a read gives it, and elsewhere among the options chosen in the
    board's own fields."""
    labels = row["labels"]
    if issue_board.repo_of(key):
        names = label_names(key)
        add, remove = issue_board.swap(labels, names[field], chosen and chosen["name"])
        labels = [label for label in labels if label not in remove] + add
        if field == "status" and chosen is None:
            chosen = issue_board.options([issue_board.column(labels, row["state"], names)])[0]
    elif "selects" in row and (field == "status" or own_board(key, ask=False)):  # an organization's Priority is no field of the board
        row = with_option(row, NAMES[field], chosen)
    return row | {field: chosen and chosen["name"], f"{field}_id": chosen and chosen["id"], "labels": labels}


def with_option(row, name, chosen):
    """A row with `chosen`, or None, as the option its card has in the board's single-select field `name`."""
    kept = {field: value for field, value in row["selects"].items() if field != name}
    return row | {"selects": kept | ({name: {"id": chosen["id"], "name": chosen["name"]}} if chosen else {})}


def as_picked(key, row, name, chosen):
    """A row with the option `chosen` written to the area field `name` of a Projects board, or None. That field may be the
    one that holds the Size or, on a personal account's board, the Priority, which then change with it."""
    row = with_option(row, name, chosen)
    if NAMES["size"] == name:
        row |= {"size": chosen and chosen["name"]}
    if NAMES["priority"] == name and own_board(key, ask=False):
        row |= {"priority": chosen and chosen["name"], "priority_id": chosen and chosen["id"]}
    return row


def refreshed(key, row, change, mark):
    """After a write: the item read again, or when that read fails, the cached row with `change`, which applies the write
    to a row, made to it. `row` is the card as read before the write, and `mark` the sign-in it was read with (read_by)."""
    try:
        return refresh(key, row["item"])
    except Gone:
        raise
    except Hold:
        same_signin(key, mark)
        return merge_row(key, row, mark=mark, change=change)


# Writing

def option(field, option_id, what):
    if not field:
        raise Hold(f"This board has no {what} field")
    found = next((item for item in field["options"] if item["id"] == option_id), None)
    if found is None:
        raise Hold(f"That is not one of the board's {what} options")
    return found


def write_field(target, name, field, chosen):
    """Write a card's Status, its area, or a Priority that is the board's own: `target` is the card's {key, project_id,
    item_id}, `name` "status", "area" or "priority", `field` that field of the board, and `chosen` one of its options, or
    None to clear it. On an issues board, which has no area, a label of the issue holds it."""
    if issue_board.repo_of(target["key"]):
        relabel(target, name, chosen)
        return
    sent = {"projectId": target["project_id"], "itemId": target["item_id"], "fieldId": field["id"]}
    if chosen is None:
        projects(target["key"], CLEAR, input=sent)
    else:
        projects(target["key"], MOVE, input=sent | {"value": {"singleSelectOptionId": chosen["id"]}})


def relabel(target, field, chosen):
    """Swap the label that holds `field` on an issue of an issues board for that of the option `chosen`, or for none."""
    if not issue_board.relabel(target["project_id"], target["item_id"], label_names(target["key"])[field], chosen and chosen["name"]):
        merge_row(target["key"], drop=target["item_id"])
        raise Gone("That item is no longer on the board")


def status_held(key, row):
    """The id of the Status a card holds, for Undo: None for an issue shown in a column it has no label of."""
    if not issue_board.repo_of(key):
        return row["status_id"]
    name = issue_board.carried(row["labels"], label_names(key)["status"])
    return name and issue_board.options([name])[0]["id"]


def move(cfg, item, status_id):
    """Set a card's Status (status_id None clears it). Returns (row, the status it held). On a personal account's
    Projects board the card is read again first: one its sign-in may no longer read is refused (Gone) and left alone."""
    key, entry, row = locate(item)
    allowed_key(cfg, key)
    if own_board(key):
        row = refresh(key, item)
    status = current_fields(key, entry).get("status")
    if not status:
        raise Hold("This board has no Status field")
    chosen = None if status_id is None else option(status, status_id, "Status")
    write_field({"key": key, "project_id": entry["project"]["id"], "item_id": item}, "status", status, chosen)
    written = refreshed(key, row, lambda card: as_written(key, card, "status", chosen), read_by(entry))
    return written, status_held(key, row)


def set_priority(cfg, item, option_id):
    """Set an issue's Priority, an issue field of the organization, or on a personal account's board the board's own
    field or, on an issues board, a label (option_id None clears it). The issue field belongs to the issue, not the card, so the card is read again first: a card archived or
    removed since the board was read is refused (Gone) before anything is written."""
    key, entry, row = locate(item)
    allowed_key(cfg, key)
    row = refresh(key, item)
    fields = current_fields(key, entry)
    priority = fields.get("priority")
    if row["type"] != "ISSUE" or not row.get("issue_id"):
        raise Hold("Only an issue has a Priority")
    if not priority:
        raise Hold(fields.get("notice") or "This board has no Priority field")
    chosen = None if option_id is None else option(priority, option_id, "Priority")
    if issue_board.repo_of(key) or own_board(key):
        write_field({"key": key, "project_id": entry["project"]["id"], "item_id": item}, "priority", priority, chosen)
    else:
        value = {"fieldId": priority["id"]} | ({"singleSelectOptionId": option_id} if chosen else {"delete": True})
        graphql(PRIORITY, input={"issueId": row["issue_id"], "issueFields": [value]})
    return refreshed(key, row, lambda card: as_written(key, card, "priority", chosen), read_by(entry))


def set_area(cfg, key, item, option_id, seen):
    """Set the option a card has in the area field of the board `key`, the one config.toml names (option_id None clears
    it). `seen` is the id of the option the caller saw there, or None: the card is read again first, and one that has
    another by now is refused and left as it is. Returns the row."""
    allowed_key(cfg, key)
    refuse_issues_board(key)
    found, entry, _ = locate(item)
    if found != key:
        raise Hold(f"That item is not on board {key}")
    with AREA_LOCK:
        area = area_to_write(cfg, key, entry)
        chosen = None if option_id is None else option(area, option_id, area["name"])
        row = refresh(key, item)
        held = row["selects"].get(area["name"]) or {"id": None, "name": "empty"}
        if held["id"] != seen:
            raise Hold(f"The card's {area['name']} is now {held['name']}, not what it was when you chose; nothing was changed")
        write_field({"key": key, "project_id": entry["project"]["id"], "item_id": item}, "area", area, chosen)
        return refreshed(key, row, lambda card: as_picked(key, card, area["name"], chosen), read_by(entry))


def refuse_issues_board(key):
    """Refuse an area write on a board of a repository's issues, whose Status and Priority are labels."""
    if issue_board.repo_of(key):
        raise Hold(f"The board of {issue_board.repo_of(key)} is its issues, which have no area field")


def area_to_write(cfg, key, entry):
    """The board's area field as GitHub has it now, for 1 point: a field renamed there keeps its id, so a write by the
    fields the deck has cached would still reach it. When it is another than the cached one, the board is read whole
    first, so that a refusal and what the board shows agree."""
    name = area_name(cfg, key)
    if not name:
        raise Hold(f'Board {key} has no area field: [board_area."{key}"] in config.toml names none')
    fields = current_fields(key, entry)
    if area_field(cfg, key, read_schema(key)[1]) != area_field(cfg, key, fields):
        entry = sync(key, full=True)
        if entry["error"]:
            raise Hold(f"Board {key} could not be read again after its {name} field changed: {entry['error']}")
        fields = entry["fields"]
    area = area_field(cfg, key, fields)
    if not area:
        raise Hold(f'[board_area."{key}"] in config.toml names the field "{name}", and board {key} has no single-select field of that name')
    if area["id"] == (fields.get("status") or {}).get("id"):
        raise Hold(f'[board_area."{key}"] in config.toml names the field "{name}", which holds the board\'s Status; '
                   "an area write does not change that")
    return area


def create(cfg, key, repo, title, body="", kind="", priority=None, parent=None, status=None, area=None):
    """A real issue in a configured repository, on this board: labelled with its kind, its Priority and
    parent set as it is created, then its Status and the option `area` of the board's area field, both
    checked before it is made. Returns {issue, row, problems}: once GitHub has made the issue it is always
    returned, with its number and URL, so a client never makes it twice. Finding its card, setting its
    Status or its area and reading the card are each reported in `problems` when they fail, with `row`
    None when the card could not be read. A stop of the deck or a disk error while the card
    is placed is reported the same way: raised, it would lose the issue's number and URL."""
    allowed_key(cfg, key)
    entry = entry_for(key)
    only = issue_board.repo_of(key)
    if only and str(repo).lower() != only:
        raise Hold(f"This board shows the issues of {only} alone; create the issue there")
    labels = checked_new(cfg, repo, title, body, kind)
    unset = [] if area is None else [area_of_new(cfg, key, entry, area, priority)]
    entry = entry_for(key)  # the area's check may have read the board whole again
    fields = current_fields(key, entry)
    if unset and (fields.get("priority") or {}).get("id") == unset[0][0]["id"]:
        priority = None  # one field holds both, and the area write sets it
    apart = bool(only) or own_board(key)  # the App, which makes the issue, cannot put it on such a board or set its Priority
    made = new_issue(entry, fields, repo, title, body, kind, labels, priority, parent, status, apart)
    issue = graphql(issue_board.CREATE if apart else CREATE, input=made)["createIssue"]["issue"]
    made = {"id": issue["id"], "number": issue["number"], "url": issue["url"], "repo": repo}
    problems, row = [], None
    try:
        row = place(key, entry, fields, issue, made, status, problems, priority if apart else None, unset)
    except (AttributeError, KeyError, TypeError, ValueError) as error:  # the issue exists either way
        problems.append(f"GitHub's answer was not what the deck expected: {type(error).__name__}: {error}")
    except tools.Stopping:
        problems.append("The deck stopped before its card was placed; refresh the board")
    except OSError as error:
        problems.append(f"Its card could not be placed: {error}")
    if unset:
        problems.append("Its area was not set")
    return {"issue": made, "row": row, "problems": problems}


def checked_new(cfg, repo, title, body, kind):
    """Refuse a new issue's repository, title, body or kind before anything is asked of GitHub. Returns
    the kind labels."""
    if not isinstance(repo, str) or repo.lower() not in repos(cfg):
        raise Hold("Create the issue in the repository of a deck project")
    if not isinstance(title, str) or not title.strip() or len(title) > TITLE_LIMIT:
        raise Hold(f"An issue needs a title of at most {TITLE_LIMIT} characters")
    if not isinstance(body, str) or len(body) > NEW_BODY_LIMIT:
        raise Hold(f"An issue's body is text of at most {NEW_BODY_LIMIT:,} characters")
    labels = tasks.kind_labels(cfg)
    if kind and kind not in labels:
        raise Hold("Kind is research, dev or decision")
    return labels


def area_of_new(cfg, key, entry, option_id, priority):
    """The board's area field and the option of it for a new issue, checked before the issue is made. That field can be
    the Priority of a personal account's board: it holds one option, so a `priority` given with it must be the same."""
    refuse_issues_board(key)
    field = area_to_write(cfg, key, entry)
    chosen = option(field, option_id, field["name"])
    held = entry_for(key)["fields"].get("priority")
    if held and held["id"] == field["id"] and priority not in (None, option_id):
        raise Hold("The board's area field is its Priority field; choose the same option in both, or in one")
    return field, chosen


def new_issue(entry, fields, repo, title, body, kind, labels, priority, parent, status, apart):
    """The createIssue input for a new issue on the board `entry`, each id in it checked first. `apart`: it is put on
    its board, and its Priority set, once it is made (place)."""
    owner, name = repo.split("/")
    found = graphql(REPO_QUERY, owner=owner, name=name, label=labels.get(kind, labels["research"])).get("repository")
    if not found:
        raise Hold(f"Could not read {repo}")
    addable(entry["project"]["key"], repo, found)
    made = {"repositoryId": found["id"], "title": title.strip(), "body": body}
    if not apart:
        made["projectV2Ids"] = [entry["project"]["id"]]
    if kind:
        if not found.get("label"):
            raise Hold(f"{repo} has no {labels[kind]} label")
        made["labelIds"] = [found["label"]["id"]]
    if priority is not None:
        option(fields.get("priority"), priority, "Priority")
        if not apart:
            made["issueFields"] = [{"fieldId": fields["priority"]["id"], "singleSelectOptionId": priority}]
    if parent is not None:
        if parent not in entry["items"] or not entry["items"][parent].get("issue_id") or entry["items"][parent]["type"] != "ISSUE":
            raise Hold("The parent is an issue on this board")
        made["parentIssueId"] = entry["items"][parent]["issue_id"]
    if status is not None:
        option(fields.get("status"), status, "Status")
    return made


def addable(key, repo, found):
    """Refuse an issue of `repo`, which GitHub answered as `found`, on a board whose sign-in could not add it."""
    if found.get("isPrivate") and own_board(key) and not board_signin.status()["private"]:
        raise Hold(f"The sign-in for board {key} covers public repositories only, and {repo} is private: its issue could not be "
                   "added. Sign in for private repositories too, or create it on the board of the repository's issues")


def place(key, entry, fields, issue, made, status, problems, priority, unset):
    """After GitHub made the issue: find its card on this board (noted in `made`), or add it to a personal account's,
    set its Status, its `priority` where createIssue could not, and its area, and read the card. Returns the row, or
    None; what fails goes in `problems`. `unset` holds the area field and the option to set, if any: it is emptied once
    that is written or its failure is in `problems`, so what is left there says that the area was never reached."""
    project_id = entry["project"]["id"]
    try:
        item = card_of(key, project_id, issue)
    except Hold as problem:
        problems.append(f"The issue was not added to the board: {problem}")
        return None
    if item is None:
        problems.append("The issue is not on the board yet; refresh the board")
        return None
    made["item"] = item
    target = {"key": key, "project_id": project_id, "item_id": item}
    try:
        if status is not None:
            write_field(target, "status", fields["status"], option(fields["status"], status, "Status"))
        if priority is not None:
            write_field(target, "priority", fields["priority"], option(fields["priority"], priority, "Priority"))
    except Hold as problem:
        problems.append(f"Its Status {'or Priority ' if priority is not None else ''}was not set: {problem}")
    if unset:
        try:
            write_field(target, "area", *unset[0])
        except Hold as problem:
            problems.append(f"Its area was not set: {problem}")
        unset.clear()
    try:
        return refresh(key, item)
    except Hold as problem:
        problems.append(f"Its card could not be read: {problem}")
        return None


def card_of(key, project_id, issue):
    """The id of a new issue's card on the board `key`, or None while GitHub shows none."""
    if issue_board.repo_of(key):
        return issue["id"]
    if own_board(key):
        return projects(key, ADD, input={"projectId": project_id, "contentId": issue["id"]})["addProjectV2ItemById"]["item"]["id"]
    return next((node["id"] for node in (issue.get("projectItems") or {}).get("nodes") or []
                 if node and node["project"]["id"] == project_id), None)


# Status sync, asked for by the task state machine (tasks.want_board)

def status_name(cfg, key, transition):
    """The Status option a transition sets on a board: [board_status."<owner>/<n>"], then
    [board_status], then the defaults."""
    table = cfg.get("board_status") or {}
    return (table.get(key) or {}).get(transition) or table.get(transition) or TRANSITIONS[transition]


def current_fields(key, entry):
    """A board's fields for a write: read with the field names config.toml has now. A board read with
    others (board_fields changed since) is read whole again first, so no write goes to a field id of the
    old names; while that read fails, the write is refused."""
    if entry.get("names", FIRST_NAMES) == names_for(key):
        return entry["fields"]
    entry = sync(key, full=True)
    if entry.get("names", FIRST_NAMES) != names_for(key):
        raise Hold(f"Board {key} could not be read again with the field names in FinkyDeck: Settings; try again")
    return entry["fields"]


def schema_for(key):
    with BOARD_LOCK:
        entry = CACHE.get(key)
    return entry["fields"] if entry and entry.get("names", FIRST_NAMES) == names_for(key) else read_schema(key)[1]


def personal(login):
    """Whether an owner is a personal account, asked of GitHub once: the board list says it too."""
    if login.lower() not in PERSONAL:
        owner = graphql(OWNER_QUERY, login=login).get("repositoryOwner")
        if not owner:
            raise Hold(f"{login}: no such GitHub owner")
        PERSONAL[login.lower()] = owner["__typename"] == "User"
    return PERSONAL[login.lower()]


def resolve(cfg, task):
    """The board item of a task's issue, through issue.projectItems: {key, project_id, item_id}, or None
    when the issue is on no open board the deck may write. An issue can also sit on a board of another
    owner (someone's own project, another organization): only boards of the configured repositories'
    owners count, and one that lists the task's repository comes first. An issue of a personal account's repository
    is on that account's Projects board where the sign-in for it shows a card, else on that repository's own board. A
    task run from a personal account's Projects board keeps to its card there, whoever owns the issue's repository."""
    repo = tasks.issues_of(cfg, task)
    if "/" not in repo:
        return None
    owner, name = repo.split("/")
    kept = (task.get("board") or {}).get("key")
    if personal(owner) or (kept and own_board(kept)):
        card = own_card(repo, task)
        if card:
            return card
    if personal(owner):
        project_id, item_id = issue_board.locate(repo, int(task["issue"]))
        return {"key": issue_board.key_of(repo), "project_id": project_id, "item_id": item_id}
    issue = (graphql(ISSUE_ITEMS_QUERY, owner=owner, name=name, number=int(task["issue"])).get("repository") or {}).get("issue")
    if not issue:
        raise Hold(f"{repo}#{task['issue']} is not an issue")
    ours = set(owners(cfg))
    found = [node for node in issue["projectItems"]["nodes"]
             if node and not node["project"].get("closed")
             and ((node["project"].get("owner") or {}).get("login") or "").lower() in ours]
    found.sort(key=lambda node: repo.lower() not in {
        item["nameWithOwner"].lower() for item in ((node["project"].get("repositories") or {}).get("nodes") or []) if item})
    if not found:
        return None
    project = found[0]["project"]
    return {"key": f"{project['owner']['login'].lower()}/{project['number']}", "project_id": project["id"],
            "item_id": found[0]["id"]}


def own_card(repo, task):
    """The card of a task's issue on a personal account's Projects board, as resolve gives one: on the board the task was
    run from, else on one of the account that owns `repo`. None when neither has it, or the sign-in may not read the
    issue. The board's token may see cards on other boards too, an organization's among them: those are not its own."""
    if not board_signin.status()["signed_in"]:
        return None
    owner, name = repo.lower().split("/")
    try:
        found = own_call(ISSUE_ITEMS_QUERY, owner=owner, name=name, number=int(task["issue"]))
    except github.Lapsed:
        return None
    except github.Refused as refused:
        if UNREAD not in str(refused):
            raise
        return None
    nodes = (((found.get("repository") or {}).get("issue") or {}).get("projectItems") or {}).get("nodes") or []
    kept = (task.get("board") or {}).get("key")
    cards = {f"{((node['project'].get('owner') or {}).get('login') or '').lower()}/{node['project']['number']}": node
             for node in nodes if node and node.get("project") and not node["project"].get("closed")}
    key = kept if kept in cards else next((key for key in cards if personal(owner) and key.split("/")[0] == owner), None)
    return key and {"key": key, "project_id": cards[key]["project"]["id"], "item_id": cards[key]["id"]}


def target_of(cfg, task):
    """The card a task's Status goes to: the one kept with the task, else resolve's. A personal account's is asked for
    each time, as a sign-in for its boards since then moves it to its Projects board, and one that ended moves it back."""
    kept = task.get("board")
    if kept and not personal(split(kept["key"])[0]):
        return kept
    if kept and issue_board.repo_of(kept["key"]) and not board_signin.status()["signed_in"]:
        return kept
    return resolve(cfg, task)


def set_status(cfg, task, transition):
    """Set the Status of a task's card for a transition. Returns (the board item, what to record)."""
    target = target_of(cfg, task)
    if target is None:
        return None, ""
    allowed_key(cfg, target["key"])  # never a board outside the configured repositories' owners
    name = status_name(cfg, target["key"], transition)
    status = schema_for(target["key"]).get("status")
    found = next((item for item in (status or {}).get("options", []) if item["name"].lower() == name.lower()), None)
    if found is None:
        raise Hold(f"Board {target['key']} has no Status option {name!r}")
    write_field(target, "status", status, found)
    with BOARD_LOCK:
        entry = CACHE.get(target["key"]) or {"items": {}}
    row = entry["items"].get(target["item_id"])
    if row:
        merge_row(target["key"], as_written(target["key"], row, "status", found), mark=read_by(entry))
    return target, f"Board {target['key']}: Status set to {found['name']}"


def drain(cfg):
    """Set the Status each task asked for, then record the outcome in its history. A failure is recorded
    and dropped: the task never waits on the board."""
    for task in tasks.load_all():
        wanted = task.get("board_sync")
        if not wanted:
            continue
        try:
            target, text = set_status(cfg, task, wanted["to"])
        except tools.Stopping:
            return
        except (Hold, ValueError, KeyError, TypeError, OSError) as error:
            target, text = None, f"Board Status not set for {wanted['to']}: {error}"
        with tasks.LOCK:
            try:
                fresh = tasks.get(task["id"])
            except Hold:
                continue
            if fresh.get("board_sync") != wanted:  # a later transition asked again; that one wins
                continue
            fresh.pop("board_sync")
            if target:
                fresh["board"] = target
            if text:
                fresh.setdefault("history", []).append({"at": time.time(), "text": text})
            tasks.save(fresh)


def board_loop(cfg, stop):
    """The board's own thread: Status syncs first, then each watched board that is due a stamp check.
    A watched board whose owner left `cfg` (reload changes it in place) is forgotten instead of read."""
    while not stop.is_set():
        try:
            drain(cfg)
        except Exception as error:  # noqa: BLE001 -- keep the loop alive
            print(f"Board status sync: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        for key in watched():
            if not may_read(cfg, key):
                forget([key])
                continue
            with BOARD_LOCK:
                entry = CACHE.get(key)
            if entry is not None and time.time() - entry["checked"] < STAMP_EVERY:
                continue
            try:
                sync(key, cfg=cfg)
            except tools.Stopping:
                return
            except Exception as error:  # noqa: BLE001 -- reported, and the loop goes on
                print(f"Board {key}: {type(error).__name__}: {error}", file=sys.stderr, flush=True)
        WAKE.wait(5)
        WAKE.clear()
