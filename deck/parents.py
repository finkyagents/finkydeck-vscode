"""Close a parent issue once every sub-issue of it is closed as completed, so the tickets that wait on it move on.
A ticket that was split has no task of its own, and so no merge that would close it.

After a merge tasks.unblock climbs from the task's issue (climb); `deck parents` finds the open issues that were
finished before, or by hand (sweep). Both leave a parent open for the same reasons, which why_open gives in words."""
from . import config, github, system
from .tools import Hold, unblock

LEVELS = 5  # how far up one merge goes; GitHub nests sub-issues eight deep
LOCK = "parents.lock"  # under config.HOME; one attempt at a time comments on a parent and closes it
MARK = "<!-- deck:parent-closed -->"  # unseen on GitHub; finds the closing comment whatever sub-issues it named
FAMILY = """query IssueFamily($owner: String!, $name: String!, $number: Int!) {
  repository(owner: $owner, name: $name) { issue(number: $number) { ...Family parent { ...Family } } } }
fragment Family on Issue { number state stateReason repository { nameWithOwner } labels(first: 100) { nodes { name } }
  subIssues(first: 100) { totalCount nodes { number state stateReason repository { nameWithOwner } } } }"""
OPEN = """query OpenIssues($owner: String!, $name: String!, $after: String) { repository(owner: $owner, name: $name) {
  issues(first: 100, after: $after, states: OPEN, orderBy: {field: CREATED_AT, direction: ASC}) {
    nodes { number subIssuesSummary { total completed } } pageInfo { hasNextPage endCursor } } } }"""


def read(document, repo, **variables):
    """The repository of a query about `repo`, or a Hold when GitHub shows none."""
    found = github.client().graphql(document, github.repo_names(repo) | variables).data.get("repository")
    if not found:
        raise Hold(f"GitHub shows no repository {repo}")
    return found


def family(repo, number):
    """An issue with its labels, its sub-issues and its parent, which has its own; parent is None at the top."""
    found = read(FAMILY, repo, number=number).get("issue")
    if not found:
        raise Hold(f"GitHub shows no issue {repo}#{number}")
    return found


def home(issue):
    return issue["repository"]["nameWithOwner"].lower()


def named(issue, repo):
    """An issue as #7, or owner/name#7 when it is not one of `repo`, given in lower case."""
    return f"#{issue['number']}" if home(issue) == repo else f"{issue['repository']['nameWithOwner']}#{issue['number']}"


def completed(issue):
    return issue["state"] == "CLOSED" and issue.get("stateReason") == "COMPLETED"


def keeps(labels, issue):
    """The label that leaves an issue for its owner to close, if it has one: one of labels.keep_open, or a research
    epic's section label, since Write spec needs that epic open once its sub-issues are closed."""
    kept, section = {name.lower() for name in labels["keep_open"]}, labels["section"].lower()
    return next((one["name"] for one in issue["labels"]["nodes"]
                 if one["name"].lower() in kept or one["name"].lower().startswith(section)), None)


def unfinished(issue):
    """The sub-issue that keeps an issue open, in words, or None when each one is closed as completed."""
    subs = issue["subIssues"]["nodes"]
    left = [sub for sub in subs if not completed(sub)]
    if not left:
        return None if len(subs) == issue["subIssues"]["totalCount"] else "GitHub did not list all its sub-issues"
    first = left[0]
    reason = (first.get("stateReason") or "").lower().replace("_", " ")
    how = "is open" if first["state"] != "CLOSED" else f"was closed as {reason}" if reason else "was closed with no reason given"
    more = f", and {len(left) - 1} more {'is' if len(left) == 2 else 'are'} not completed" if left[1:] else ""
    return f"sub-issue {named(first, home(issue))} {how}{more}"


def why_open(labels, issue, working):
    """Why the deck leaves an open issue with sub-issues open, in words, or None when it may close it. `working` is
    the open task of each issue of the repository that has one, as tasks.at_work gives them."""
    kept = keeps(labels, issue)
    if kept:
        return f"it is labelled {kept}"
    if issue["number"] in working:
        return f"task #{working[issue['number']]} is working on it"
    return unfinished(issue)


def listed(issue):
    """An issue's sub-issues for a comment on it. Those of other repositories are only counted: whoever reads the
    comment may not be allowed to know of a private one."""
    subs = issue["subIssues"]["nodes"]
    own = [f"#{sub['number']}" for sub in subs if home(sub) == home(issue)]
    others = len(subs) - len(own)
    return ", and ".join([*([", ".join(own)] if own else []), *([f"{others} in other repositories"] if others else [])])


def stays(labels, issue, working):
    """Why an issue as it is now is not to be closed, in words, or None when nothing stands against it."""
    if issue["state"] == "CLOSED":
        return None if completed(issue) else "it was closed as not completed"
    if not issue["subIssues"]["totalCount"]:
        return "it has no sub-issues now"
    return why_open(labels, issue, working)


def reread(labels, repo, number, working):
    """An issue as GitHub has it now, why it is not to be closed, and whether the deck still has it to close: not
    when another attempt, or someone by hand, closed it already."""
    now = family(repo, number)
    why = stays(labels, now, working)
    return now, why, not why and now["state"] != "CLOSED"


def close(labels, repo, number, working, closed):
    """Comment which sub-issues finished an issue, close it as completed, and add it to `closed`. Returns "", or why
    it was left open after all. The comment comes first and is posted once, so whatever GitHub or the lock file
    refuses, the issue is still open for another try to find, and that try repeats no comment.

    A merge and `deck parents` may reach the same issue at once: the lock keeps both from finding no comment and
    posting one. The issue is read under the lock, since what the caller read may be out of date by then, and
    again after the comment, since a sub-issue may be reopened or detached meanwhile."""
    try:
        config.make_home()
        with system.locked(config.HOME / LOCK):
            now, why, due = reread(labels, repo, number, working)
            if due:
                said = f"Every sub-issue is closed as completed: {listed(now)}."
                github.comment_once(repo, number, said, MARK)
                now, why, due = reread(labels, repo, number, working)
            if not due:
                return why or ""
            github.complete_issue(repo, number)
    except (Hold, OSError) as error:
        raise Hold(f"Parent #{number} is still open: {error}") from error
    if number not in closed:
        closed.append(number)
    return ""


def climb(labels, repo, number, working, closed):
    """From a closed issue up: close each parent the deck may, adding its number to `closed`, until one stays open.
    Returns that one and why, or "" when there is none. A parent closed already, by hand or by a try that failed
    after it, is passed through."""
    for level in range(LEVELS + 1):
        child = family(repo, number)
        parent = child["parent"]
        if not parent or (parent["state"] == "CLOSED" and (home(parent) != home(child) or not completed(parent))):
            return ""
        shown = named(parent, home(child))
        if level == LEVELS:
            return "" if parent["state"] == "CLOSED" else f"{shown}, the deck goes {LEVELS} levels up at most"
        if parent["state"] != "CLOSED":
            if home(parent) != home(child):
                return f"{shown}, it is in another repository"
            if any((home(sub), sub["number"], sub["state"]) == (home(child), number, "OPEN") for sub in parent["subIssues"]["nodes"]):
                raise Hold(f"GitHub does not list #{number} as closed yet")
            why = why_open(labels, parent, working) or close(labels, repo, parent["number"], working, closed)
            if why:
                return f"{shown}, {why}"
        number = parent["number"]
    return ""


def finished(repo):
    """The numbers of a repository's open issues whose sub-issues are all closed, for whatever reason, oldest first."""
    found, after = [], None
    while True:
        page = read(OPEN, repo, after=after)["issues"]
        for issue in page["nodes"]:
            summary = issue["subIssuesSummary"]
            if summary["total"] and summary["completed"] >= summary["total"]:
                found.append(issue["number"])
        if not page["pageInfo"]["hasNextPage"]:
            return found
        after = page["pageInfo"]["endCursor"]


def sweep(labels, repo, working, closing):
    """Each finished issue of a repository that is still open, as (a line that says what the deck does with it, whether
    GitHub took it). With `closing` it closes those it may and the parents they finish, then unblocks each ticket
    whose blockers have closed: a run that closed nothing too, since an earlier one may have failed before it did."""
    closed = []
    for number in finished(repo):
        done = len(closed)
        error = None
        try:
            issue = family(repo, number)
            # Closed by one before it in this pass, or its sub-issues were detached since it was listed.
            if issue["state"] == "CLOSED" or not issue["subIssues"]["totalCount"]:
                continue
            why, count = why_open(labels, issue, working), issue["subIssues"]["totalCount"]
            if why or not closing:
                yield f"{repo}#{number}: {count} of {count} sub-issues closed, {f'left open: {why}' if why else 'can close'}", True
                continue
            why = close(labels, repo, number, working, closed)
            if why:
                yield f"{repo}#{number}: left open: {why}", True
            else:
                climb(labels, repo, number, working, closed)
        except Hold as refused:
            error = refused
        for one in closed[done:]:
            yield f"{repo}#{one}: closed", True
        if error:
            yield f"{repo}#{number}: {'the rest failed' if closed[done:] else 'not closed'}: {error}", False
    if closing:
        yield from unblocked(labels, repo)


def unblocked(labels, repo):
    """sweep's line for the tickets it unblocked, said before a Hold for the ones it could not."""
    moved = []
    try:
        unblock(labels, repo, moved)
    finally:
        if moved:
            yield f"{repo}: unblocked {', '.join(f'#{number}' for number in sorted(moved))}", True
