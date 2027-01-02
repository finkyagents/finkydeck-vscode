"""The board of a repository that a personal account owns: its issues, since a GitHub App's token cannot reach a
Projects board of a personal account. A label named after a column puts an issue in it, and Priority and Size are
labels too.

What GitHub answers is given here in the shape of a Projects board, its project, fields and items, so deck.board
reads, caches and shows both kinds alike. Such a board's key is <owner>/repo:<name>, where a Projects board's is
<owner>/<number>."""
import hashlib
import threading

from . import github
from .tools import Hold

MARK = "repo:"
WRITES = threading.Lock()  # held over a label swap, so two moves of one card leave it one column label
# GitHub takes at most 50 blocked-by links on an issue.
BLOCKED_BY = "blockedBy(first: 100) { totalCount nodes { number state updatedAt repository { nameWithOwner } } }"
# An issue as a card shows it, on either kind of board.
ISSUE_FIELDS = f"""id number title url state body updatedAt authorAssociation repository {{ nameWithOwner }}
      labels(first: 100) {{ nodes {{ name }} pageInfo {{ hasNextPage endCursor }} }} assignees(first: 10) {{ nodes {{ login }} }} milestone {{ title }}
      parent {{ number title repository {{ nameWithOwner }} }} subIssuesSummary {{ total completed }}
      closedByPullRequestsReferences(first: 5, includeClosedPrs: true) {{ nodes {{ number state url }} }}
      {BLOCKED_BY}"""
CARD = f"{ISSUE_FIELDS} repository {{ id }} issueType {{ name }}"
REPO = """query IssueBoard($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {
  id nameWithOwner url updatedAt isArchived owner { __typename login } } }"""
STAMP = """query IssueStamp($owner: String!, $name: String!) { repository(owner: $owner, name: $name) {
  issues(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) { totalCount nodes { updatedAt } }
  pullRequests(first: 1, orderBy: {field: UPDATED_AT, direction: DESC}) { nodes { updatedAt } } } }"""
PAGE = f"""query IssuePage($owner: String!, $name: String!, $after: String, $since: DateTime) {{
  repository(owner: $owner, name: $name) {{
    issues(first: 100, after: $after, filterBy: {{since: $since}}, orderBy: {{field: CREATED_AT, direction: DESC}}) {{
      totalCount pageInfo {{ hasNextPage endCursor }} nodes {{ {CARD} }} }} }} }}"""
ISSUE = f"query IssueCard($id: ID!) {{ node(id: $id) {{ ... on Issue {{ {CARD} }} }} }}"
LABELS = """query IssueLabels($id: ID!, $after: String) { node(id: $id) { ... on Issue {
  labels(first: 100, after: $after) { nodes { name } pageInfo { hasNextPage endCursor } } } } }"""
LINKS = f"query IssueLinks($ids: [ID!]!) {{ nodes(ids: $ids) {{ ... on Issue {{ {BLOCKED_BY} }} }} }}"
ISSUE_ID = """query IssueId($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { id issue(number: $number) { id } } }"""
CREATE = """mutation IssueCreate($input: CreateIssueInput!) { createIssue(input: $input) { issue { id number url } } }"""


def graphql(document, **variables):
    return github.client().graphql(document, variables).data


def repository(document, repo, **variables):
    """The repository of a query about `repo`, or a Hold when GitHub shows none."""
    found = graphql(document, **github.repo_names(repo), **variables).get("repository")
    if not found:
        raise Hold(f"GitHub shows no repository {repo}")
    return found


def links(ids):
    """The issues with the node ids `ids`, each with its blocked-by links alone, in the order of `ids`. GitHub takes 100
    ids in one call, and refuses a call that names an issue it does not show."""
    found = [issue for at in range(0, len(ids), 100) for issue in graphql(LINKS, ids=ids[at:at + 100])["nodes"]]
    if not all(issue and issue.get("blockedBy") for issue in found):  # read as no links, it would pass for clear
        raise Hold("GitHub did not show the blocked-by links of every ticket asked for")
    return found


def key_of(repo):
    """The key of the board of `repo`'s issues."""
    owner, name = repo.lower().split("/")
    return f"{owner}/{MARK}{name}"


def repo_of(key):
    """The repository, owner/name, whose issues the board `key` shows; None for a Projects board."""
    owner, _, name = key.partition(f"/{MARK}")
    return f"{owner}/{name}" if name else None


def options(names):
    """Options of a field, each with an id that its name alone gives, so it lasts as the names around it change."""
    return [{"id": f"label-{hashlib.sha256(name.lower().encode()).hexdigest()[:16]}", "name": name} for name in names]


def project(repo, names, fields):
    """The board of `repo` as a Projects board's project: `names` gives the labels of its Status, Priority and Size,
    and `fields` what those fields are called."""
    found = repository(REPO, repo)
    if found["owner"]["__typename"] != "User":
        raise Hold(f"{repo} belongs to an organization, whose boards are its GitHub Projects")
    def single(name):
        # isLabel is the deck's own mark: such a field is not listed among the single-select fields of a Projects board.
        return {"__typename": "ProjectV2SingleSelectField", "isLabel": True, "id": f"label-{name}", "name": fields[name], "options": options(names[name])}
    return {"id": found["id"], "number": f"{MARK}{repo.split('/')[1].lower()}", "title": found["nameWithOwner"].split("/")[1],
            "url": f"{found['url']}/issues", "closed": found["isArchived"], "updatedAt": found["updatedAt"], "owner": found["owner"]["login"],
            "repositories": {"nodes": [{"nameWithOwner": found["nameWithOwner"]}]},
            "fields": {"nodes": [single("status"), single("size"),
                                 single("priority") | {"isIssueField": True, "issueField": single("priority")}]}}


def whole(issue):
    """An issue with all its labels: one past the first page may be its column, Priority or Size."""
    labels = issue["labels"]
    while labels["pageInfo"]["hasNextPage"]:
        node = graphql(LABELS, id=issue["id"], after=labels["pageInfo"]["endCursor"]).get("node")
        if not node:
            raise Hold(f"GitHub no longer shows issue #{issue['number']}")
        labels = node["labels"] | {"nodes": labels["nodes"] + node["labels"]["nodes"]}
    return issue | {"labels": labels}


def labels_of(issue):
    return [label["name"] for label in issue["labels"]["nodes"] if label]


def carried(labels, names):
    """The first of `names` that is one of an issue's `labels`, or None. GitHub's label names ignore case."""
    found = {label.lower() for label in labels}
    return next((name for name in names if name.lower() in found), None)


def swap(labels, names, chosen):
    """What gives an issue with `labels` the one `chosen` of `names`, or none of them for None: (to add, to take off)."""
    ours, want = {name.lower() for name in names}, (chosen or "").lower()
    return ([chosen] if chosen and want not in {label.lower() for label in labels} else [],
            [label for label in labels if label.lower() in ours and label.lower() != want])


def column(labels, state, names):
    """The column of an issue with `labels`. One with no column label is in the first column, or once it is closed in
    the column a merge sets, as a Projects board moves a closed issue's card."""
    return carried(labels, names["status"]) or (names["closed"] if state == "CLOSED" else names["status"][0])


def item(issue, names, fields):
    """An issue as a Projects board's item."""
    labels = labels_of(issue)
    status = column(labels, issue["state"], names)
    def values(kind, chosen):
        return {"nodes": [{"__typename": kind, "name": name, "optionId": options([name])[0]["id"], "field": {"name": fields[field], "isLabel": True}}
                          for field, name in chosen.items() if name]}
    return {"id": issue["id"], "type": "ISSUE", "isArchived": False, "project": {"id": issue["repository"]["id"]},
            "fieldValues": values("ProjectV2ItemFieldSingleSelectValue", {"status": status, "size": carried(labels, names["size"])}),
            "content": issue | {"issueFieldValues": values("IssueFieldSingleSelectValue", {"priority": carried(labels, names["priority"])})}}


def page(repo, after, since, names, fields):
    """One page of the repository's issues, open and closed, as a page of a board's items; with `since`, those
    updated from that day on."""
    found = repository(PAGE, repo, after=after, since=since and f"{since}T00:00:00Z")["issues"]
    return found | {"nodes": [item(whole(issue), names, fields) for issue in found["nodes"] if issue]}


def cut_notice(shown, total):
    """What a board says when its repository has more issues than the deck reads."""
    return (f"This board has only the {shown:,} newest of the repository's {total:,} issues. An older one is in no column and no "
            "count, and a ticket it blocks is left out of Run ready unless GitHub's own Blocked by link says that one is closed.")


def stamp(repo):
    """What changes when an issue or a pull request of the repository does, for 1 point."""
    found = repository(STAMP, repo)
    newest = max((node["updatedAt"] for kind in ("issues", "pullRequests") for node in found[kind]["nodes"] if node), default="")
    return {"updated": "", "total": found["issues"]["totalCount"], "newest": newest, "closed": False}


def read(issue_id):
    """One issue as GitHub has it now, or None when it is gone."""
    issue = graphql(ISSUE, id=issue_id).get("node")
    return whole(issue) if issue else None


def locate(repo, number):
    """The ids of a repository and of its issue `number`."""
    found = repository(ISSUE_ID, repo, number=number)
    if not found.get("issue"):
        raise Hold(f"{repo}#{number} is not an issue")
    return found["id"], found["issue"]["id"]


def relabel(repo_id, issue_id, names, chosen):
    """Give an issue the label `chosen`, one of `names`, in place of any other of them it has now; None takes them all
    off. False when the issue is no longer in the repository `repo_id`."""
    with WRITES:
        issue = read(issue_id)
        if not issue or issue["repository"]["id"] != repo_id:
            return False
        repo, (add, remove) = issue["repository"]["nameWithOwner"], swap(labels_of(issue), names, chosen)
        create_missing(repo, add)
        github.edit_issue(repo, issue["number"], add_labels=add, remove_labels=remove)
    return True


def create_missing(repo, labels):
    """Create those of `labels` the repository has not: a column needs no setup before its first card."""
    known = {name.lower() for name in github.label_names(repo)} if labels else set()
    for label in labels:
        if label.lower() not in known:
            github.create_label(repo, label)


def distinct(names):
    """`names` without those that repeat an earlier one in another case."""
    found = {}
    for name in names:
        found.setdefault(name.lower(), name)
    return list(found.values())
