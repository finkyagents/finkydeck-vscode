"""Try a personal account's Projects board with each token its owner could give the deck, and write down what works:
    python3 scripts/board_probe.py OUT BOARD PUBLIC_ISSUE PRIVATE_ISSUE CLIENT_ID
in a terminal of your own, as it asks for tokens. BOARD is a board of your own account, as LOGIN/NUMBER, with Status
and Priority fields that have options, and at most 100 items. The two issues named by their addresses are on it, and the
private one is its only item from a private repository. CLIENT_ID is an OAuth App's. It signs in by device flow asking
for the project scope alone, then asks for a classic token with project and one with read:project (Enter leaves a
column out). Last, it asks the deck's own GitHub App sign-in, which also gives the ids of the issues that the other
tokens may not read; gh gives an id the App may not. OUT is a Markdown table of call by token, with GitHub's error where a call failed. Tokens are kept
in memory only. The two issues' items are taken off and added again, so set their fields afterwards; no other item is
changed."""

import getpass
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from deck import board, github, tools
from deck.redact import redact

APP = "GitHub App"
FIELDS = ("Status", "Priority")
VALUE = "fieldValueByName(name: \"%s\") { ... on ProjectV2ItemFieldSingleSelectValue { name } }"
LIST = "query { viewer { projectsV2(first: 20) { nodes { number title updatedAt } } } }"
ISSUE = """query($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { id title number state } } }"""
BOARD = """query($login: String!, $number: Int!) { user(login: $login) { projectV2(number: $number) { id title updatedAt
  fields(first: 50) { nodes { ... on ProjectV2SingleSelectField { id name options { id name } } } } } } }"""
ITEMS = f"""query($id: ID!) {{ node(id: $id) {{ ... on ProjectV2 {{ updatedAt items(first: 100) {{ nodes {{ id type
  title: fieldValueByName(name: "Title") {{ ... on ProjectV2ItemFieldTextValue {{ text }} }}
  status: {VALUE % "Status"} priority: {VALUE % "Priority"}
  content {{ ... on Issue {{ title number state url }} }} }} }} }} }} }}"""
ADD = "mutation($input: AddProjectV2ItemByIdInput!) { addProjectV2ItemById(input: $input) { item { id } } }"
REMOVE = "mutation($input: DeleteProjectV2ItemInput!) { deleteProjectV2Item(input: $input) { deletedItemId } }"


class Issue(NamedTuple):
    url: str
    owner: str
    name: str
    number: int


class Spot(NamedTuple):
    login: str
    number: int
    issues: dict[str, Issue]  # by "public" and "private"


class Known:
    """What one token found that another may not read: the issues' ids, the board and its two items."""

    def __init__(self):
        self.issues, self.project, self.items = {}, {}, {}


class Flow(github.DeviceFlow):
    """The deck's device flow for an OAuth App, which is asked for scopes where a GitHub App has permissions."""

    def post(self, path, fields):
        return super().post(path, fields | ({"scope": "project"} if path == "/login/device/code" else {}))


class Given:
    """The one token of a column, which nothing can replace."""
    cached = False

    def __init__(self, value):
        self.value = value

    def token(self):
        return github.Token(self.value, None)

    def refused(self, token):
        pass


def places(args):
    """The board and the issues named, or None when one is not a board or an issue."""
    at = board.KEY.fullmatch(args[0])
    found = [re.fullmatch(r"https://github\.com/([\w-]+)/([\w.-]+)/issues/(\d+)", one) for one in args[1:3]]
    if not at or not all(found):
        return None
    issues = [Issue(one[0], one[1], one[2], int(one[3])) for one in found if one]
    return Spot(at[1], int(at[2]), dict(zip(("public", "private"), issues, strict=True)))


def dig(data, *keys):
    for key in keys:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def has(value):
    """Whether there is anything in an answer but nulls."""
    inside = value.values() if isinstance(value, dict) else value if isinstance(value, list) else None
    return value is not None if inside is None else any(has(one) for one in inside)


def cell(data, error, note=""):
    if not has(data):
        return f"no: {error or 'an empty answer'}"
    return f"partly: {error}" if error else f"yes: {note}" if note else "yes"


def ask(client, document, /, **variables):
    """The answer's data and its errors, which can come together. The deck's own client refuses such an answer whole."""
    try:
        payload = client.rest("POST", "/graphql", {"query": document, "variables": variables}).data
    except tools.Hold as failed:
        return None, str(failed)
    errors = [f"{one.get('type') or 'error'}: {one.get('message')}" for one in dig(payload, "errors") or []]
    return dig(payload, "data"), redact("; ".join(dict.fromkeys(errors)))


def items_of(data):
    return [one for one in dig(data, "node", "items", "nodes") or [] if one]


def holds(item):
    """Which of the parts the deck's board shows came with an item, without the parts themselves."""
    content = item.get("content") or {}
    blank = [part for part in ("title", "number", "state") if content.get(part) is None]
    parts = "title, number, state" if not blank else f"no {', '.join(blank)}"
    return f"type {item.get('type')}; {parts}; {'' if dig(item, 'title', 'text') else 'no '}Title field"


def identify(items, spot, known):
    """Find the two issues' items by address. The private one may come with none, and is then the only such item."""
    for which, issue in spot.issues.items():
        found = [one["id"] for one in items if dig(one, "content", "url") == issue.url]
        if not found and which == "private":
            found = [one["id"] for one in items if not one.get("content")]
        if len(found) == 1:
            known.items[which] = found[0]


def set_field(client, known, item, name):
    """Set a field of an item to another option than it has, and read it back."""
    def now():
        rows = items_of(ask(client, ITEMS, id=known.project["id"])[0])
        return next((dig(one, name.lower(), "name") for one in rows if one["id"] == item), None)
    fields = dig(known.project, "fields", "nodes") or []
    field = next((one for one in fields if one and one.get("name") == name), {"options": []})
    before = now()
    option = next((one for one in field["options"] if one["name"] != before), None)
    if option is None:
        return f"not asked: the board has no {name} field with another option"
    data, error = ask(client, board.MOVE, input={"projectId": known.project["id"], "itemId": item, "fieldId": field["id"],
                                                 "value": {"singleSelectOptionId": option["id"]}})
    if error or not has(data):
        return cell(data, error)
    after = now()
    return "yes" if after == option["name"] else f"no error, but {name} reads back as {after}"


def add(client, known, which):
    """Add an issue that is on the board, then take its item off and add it again. A token that may not add it at all
    is found out by the first call, so the board keeps the item."""
    first, removal, again = f"add the {which} issue when it is there", f"remove the {which} item", f"add the {which} issue"
    if not known.issues.get(which):
        return {again: "not asked: no id for the issue"}
    there = {"projectId": known.project["id"], "contentId": known.issues[which]}
    data, error = ask(client, ADD, input=there)
    item = dig(data, "addProjectV2ItemById", "item", "id")
    if not item:
        return {again: cell(data, error)}
    cells = {first: cell(data, error, "the same item" if item == known.items[which] else "another item")}
    data, error = ask(client, REMOVE, input={"projectId": known.project["id"], "itemId": item})
    cells[removal] = cell(data, error)
    if error:
        return cells
    data, error = ask(client, ADD, input=there)
    known.items[which] = dig(data, "addProjectV2ItemById", "item", "id") or item
    return cells | {again: cell(data, error)}


def calls(client, spot, known):
    """One token's column: each call, and whether it worked."""
    cells = {}

    def asked(call, document, /, **variables):
        data, error = ask(client, document, **variables)
        cells[call] = cell(data, error)
        return data

    for which, (_, owner, name, number) in spot.issues.items():
        asked(f"read the {which} issue itself", ISSUE, owner=owner, name=name, number=number)
    listed = [one for one in dig(asked("list the account's boards", LIST), "viewer", "projectsV2", "nodes") or [] if one]
    if listed and spot.number not in [one["number"] for one in listed]:
        has_them = ", ".join(f"{one['number']} {one['title']}" for one in listed)
        raise tools.Hold(f"{spot.login} has no board {spot.number}: it has {has_them}")
    project = dig(asked("read the board and its fields", BOARD, login=spot.login, number=spot.number), "user", "projectV2")
    asked("the deck's own field query", board.SCHEMA_QUERY, login=spot.login, number=spot.number)
    known.project = project or known.project
    if not known.project:
        return cells
    data, error = ask(client, ITEMS, id=known.project["id"])
    items = items_of(data)
    cells["read the items"] = cell(data, error, f"{len(items)} items, updatedAt {dig(data, 'node', 'updatedAt')}")
    asked("the deck's own item query", board.ITEMS_QUERY, id=known.project["id"], after=None, query=None)
    asked("the deck's own stamp query", board.STAMP_QUERY, id=known.project["id"])
    identify(items, spot, known)
    for which, item in list(known.items.items()):
        cells |= {f"what the {which} item holds": holds(one) for one in items if one["id"] == item}
        cells |= {f"set {name} of the {which} item": set_field(client, known, item, name) for name in FIELDS}
        cells |= add(client, known, which)
    return cells


def column(token, scope, spot, known):
    """The column of a token that should have `scope` alone; one with another scope would make the table lie."""
    client = github.Client(Given(token))
    reply = client.rest("GET", "/user")
    scopes = reply.headers.get("x-oauth-scopes", "")
    if scopes != scope:
        raise tools.Hold(f"this token has {scopes or 'no scope'}, not {scope}")
    if reply.data["login"].lower() != spot.login.lower():
        raise tools.Hold(f"this token is of another account than {spot.login}, the board's owner")
    prefix = re.match(r"(gh[a-z]|github_pat)_", token)
    return {"token prefix": prefix[0] if prefix else "none", "scopes GitHub reports": scopes,
            "expiry header": reply.headers.get("github-authentication-token-expiration", "none")} | calls(client, spot, known)


def issue_id(app, issue):
    """The issue's id, from the App or else from gh, so that adding it is tried even where the App is not installed."""
    found, _ = ask(app, ISSUE, owner=issue.owner, name=issue.name, number=issue.number)
    if seen := dig(found, "repository", "issue", "id"):
        return seen
    print(f"The GitHub App may not read {issue.url}, so its column will say so", flush=True)
    try:
        done = subprocess.run(["gh", "issue", "view", issue.url, "--json", "id", "--jq", ".id"], timeout=60,
                              check=True, capture_output=True, encoding="utf-8")
    except (OSError, subprocess.SubprocessError) as failed:
        raise tools.Hold(f"neither the GitHub App nor gh could read {issue.url}: {type(failed).__name__}") from None
    return done.stdout.strip()


def signed_in(client_id):
    """The OAuth App's token, and what its sign-in said of its lifetime. One that lapses is refreshed once first."""
    flow = Flow(client_id)
    device = flow.start()
    print(f"Enter {device.user_code} at {device.uri}", flush=True)
    pair = flow.poll(device)
    left = f"{(pair.expires - time.time()) / 3600:.1f} hours" if pair.expires else "none given"
    cells = {"lifetime GitHub gives": f"{left}, {'with a' if pair.refresh else 'no'} refresh token"}
    if pair.refresh:
        try:
            pair = flow.refresh(pair.refresh)
            cells["refresh with the client id alone"] = "yes"
        except tools.Hold as failed:
            cells["refresh with the client id alone"] = f"no: {failed}"
    return pair.access, cells


def save(out, columns):
    rows = list(dict.fromkeys(call for cells in columns.values() for call in cells))
    table = [["call", *columns], ["---"] * (len(columns) + 1),
             *([call, *(cells.get(call, "-") for cells in columns.values())] for call in rows)]
    out.write_text("".join(f"| {' | '.join(' '.join(one.replace('|', '/').split()) for one in row)} |\n" for row in table),
                   encoding="utf-8")


def measure(out, spot, client_id):
    app, known, columns = github.client(), Known(), {}
    known.issues = {which: issue_id(app, issue) for which, issue in spot.issues.items()}
    token, said = signed_in(client_id)
    columns["OAuth App `project`"] = said
    save(out, columns)
    said |= column(token, "project", spot, known)
    save(out, columns)
    for scope in ("project", "read:project"):
        if pasted := getpass.getpass(f"A classic token with {scope} alone (not shown; Enter to leave it out): ").strip():
            columns[f"classic `{scope}`"] = column(pasted, scope, spot, known)
            save(out, columns)
    columns[APP] = calls(app, spot, known)
    save(out, columns)
    input("Revoke the OAuth App at https://github.com/settings/applications, then press Enter: ")
    try:
        github.Client(Given(token)).rest("GET", "/user")
        said["after the grant is revoked"] = "the token still works"
    except tools.Hold as failed:
        said["after the grant is revoked"] = f"no: {failed}"
    save(out, columns)


def main(args):
    spot = places(args[1:]) if len(args) == 5 else None
    if spot is None:
        print("usage: python3 scripts/board_probe.py OUT BOARD PUBLIC_ISSUE PRIVATE_ISSUE CLIENT_ID\n"
              "  BOARD is LOGIN/NUMBER, an issue https://github.com/LOGIN/REPO/issues/NUMBER", file=sys.stderr)
        return 2
    out = Path(args[0])
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        measure(out, spot, args[4])
    except tools.Hold as failed:
        print(f"board-probe: {failed}", file=sys.stderr)
        return 1
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
