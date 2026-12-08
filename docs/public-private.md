# Public code, private issues

A project can keep its code in a public repository and its issues, plans and research in a private one.
Set the project's `issues_repo` to the private repository:

```toml
[projects.widget]
path = "~/projects/widget"           # a checkout of the public repository
issues_repo = "octo-org/widget-planning"
```

With `issues_repo` set, the deck treats the project as **public**. A remote that fetches from one
repository and pushes to another counts as public too. For a public project, the deck does two things:

- **What it writes itself** leaves the private issue out: the branch name and its own commit messages
  carry no issue number or title, and the pull request takes its title and body from the worker's report,
  never from the issue or the task's prompt (below).
- **What the worker wrote** is scanned against a [deny list](#the-deny-list) before every push. The scan
  matches patterns. It does not compare the change with the private issue's text, so a sentence the
  worker copied from the issue passes unless a pattern names it.

Before you accept, read the branch and the pull request's title and body for anything private.

## Running a private issue in public code

**Run** as development on a card from the private repository starts the task in the public project.
Research, specs and decisions on such a card still run in the project whose own repository it is.

- The worker's brief quotes the issue's body and the comments of its repository's owner, members and
  collaborators, as the deck read them through its GitHub sign-in when the task was queued, so the worker
  needs no `gh`. It is told the code repository is public, and what must not reach it.
- The branch is `<branch_prefix><id>`, with no title in it. A commit the deck makes itself says only
  `Deck task <id>`.
- The pull request's title is the first line of the worker's `DECK_REPORT.md` (`# <title>`), and its body
  is the rest of the report. It names no issue and never falls back to the task's prompt: with no such
  report, Accept holds the task.
- After the pull request opens, the deck comments its link on the private issue. Once GitHub reports the
  pull request merged, the deck closes the private issue and unblocks the tickets that waited on it.

## The deny list

Before every push, Accept scans what it would push against a deny list:

- the pull request's title and body;
- each commit's message;
- each changed file's path and every added line, commit by commit, so text one commit adds and a later
  one removes still counts.

The list is `deny/<project>.txt` in the deck's home, outside every repository: one regular expression per
line, `#` starting a comment. Put on it what must never be public, such as private repository names,
private paths and the shape of your research IDs. The deck always adds the issues repository's name, the
issue's `#<number>`, and the issue's title when it is 20 characters or longer. A public project with no
deny list is refused.

```text
# deny/widget.txt
widget-planning
/Users/[a-z]+/
\bR-[0-9]+\b
```

A match holds the task and names each place: a commit, a `path:line`, a body line. It never repeats the
text that matched, so the reason, the log and the next brief do not leak it either. **Retry** has a
session take it out, rewriting the commits it is in.

The scan also runs for a project that is not public but has a deny list.

## What Accept pushes

- Exactly the commit it scanned, to the task's branch, with no tags and no submodules.
- Only to a base that is a branch of the remote.
- A pull request the session opened itself is taken over only once its title and body pass the scan, and
  Merge scans them again, since a squash commit may be made of them. It passes the text it scanned as the
  commit's message, so a merge GitHub makes later, once the required checks pass, cannot take an edit made
  in between.

## What this does not cover

- What the worker reads is not limited: it can read the private issue, as it must. The deny list guards
  what leaves the machine through the deck, not what the session sees.
- A session told not to push could still push by itself. The deck tells worker sessions not to push and
  pushes only through Accept, but it cannot stop a process that ignores that. Review the branch before
  you accept.
- The deny list is only as good as its patterns. Check it when you add a private name.
