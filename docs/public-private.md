# Public code, private issues

A project can keep its code in a public repository and its issues, plans and research in a private one. This page
shows how to register your checkouts for that and for the two simpler layouts, then what the deck does to keep the
private side private.

## Choose a layout

A project is one checkout the deck may change. For ordinary work, register the code checkout and nothing else. The
examples use made-up repositories of `octo-org`; each block goes in `config.toml`.
**FinkyDeck: Add workspace folder as project** writes a project's `path`, and the Settings tab the rest.

### One repository

The code and its issues are in one repository, public or private.

```toml
[projects.widget]
path = "~/projects/widget"  # a checkout of octo-org/widget
```

The App needs `octo-org/widget`. Name `workflows.spec` and `workflows.decision` only if you run those tasks: each
needs a skill of your own, as the deck has no brief for them.

### Public code with a private planning repository

The code is public and its issues are private. Set `issues_repo` on the code project, and register the planning
checkout as a project of its own, for research, decisions and specs.

```toml
[projects.widget]
path = "~/projects/widget"  # a checkout of octo-org/widget, the public code
issues_repo = "octo-org/widget-planning"

[projects.widget-planning]
path = "~/projects/widget-planning"  # a checkout of the private repository
workflows.spec = "write-spec"  # your own skills; leave out what you do not run
workflows.decision = "decide"
```

- **Access:** install the App on both repositories. It needs Issues on the private one, and Contents and Pull requests
  on both. Keep both under one owner: the App can be installed only on the account it was made for.
- **Deny list:** write [`deny/widget.txt`](#the-deny-list) before the first Accept, which refuses without it.
- **Skills:** `workflows.spec` and `workflows.decision` go on the planning project, where those tasks run.

A folder a session may read registers no project. Neither `add_dirs`, which lets a Claude Code worker read the plans
(a Copilot project must leave it empty, or its tasks are held), nor `sandbox_read`, nor a `skills_path` in the planning checkout makes its research cards run. Only a
`[projects.<name>]` block does.

### Planning only

All the work stays in the planning repository: research notes, decisions, documents, its own scripts.

```toml
[projects.widget-planning]
path = "~/projects/widget-planning"  # a checkout of octo-org/widget-planning
workflows.decision = "decide"
```

The App needs `octo-org/widget-planning`. No `issues_repo` and no deny list: the pull request stays beside its issue.
With this layout a development card changes the planning checkout too, so do not use it for work on the code.

### Where each run goes

| Layout | Issue in | Run as | Checkout that changes | Pull request in |
|---|---|---|---|---|
| One repository | `octo-org/widget` | development, research, decision, spec | `~/projects/widget` | `octo-org/widget` |
| Public code with a private planning repository | `octo-org/widget-planning` | development | `~/projects/widget` | `octo-org/widget` |
| Public code with a private planning repository | `octo-org/widget-planning` | research, decision, spec | `~/projects/widget-planning` | `octo-org/widget-planning` |
| Planning only | `octo-org/widget-planning` | development, research, decision | `~/projects/widget-planning` | `octo-org/widget-planning` |

### Implementation work in the private repository

In the split layout a development card goes to the public code unless you say otherwise, also one whose work belongs in
the planning repository, such as a script kept there. The deck cannot tell the two apart, so you do:

1. **Run** the card as development. Before anything starts, the question names the issue, the checkout the task works in
   and the repository its pull request opens in, and has a button for each place: the public code first, then
   *Implement #8 in widget-planning*.
2. Choose the planning checkout. The task works there, and its pull request opens there and says it closes the issue.
   GitHub closes it when it merges into the repository's default branch. With another `base`, close the issue
   yourself: until then, tickets that wait on it stay blocked.

The deck offers a private checkout only when it is a project of its own whose remote both fetches from and pushes to the
issues' repository, with one push URL, and it checks the choice again before it queues the task. The task stays with that
project through each round, **Retry**, **Accept** and **Merge**. The deck holds it, rather than start it or push, if the
project has become another checkout or repository meanwhile, or if its remote changed since the deck read it. That holds
too when the settings change while **Run** is assigning the issue.

**Run ready** and **Keep going** ask nothing per ticket and always use the public code. Before you use either on an
epic, or [Keep going for the whole project](board.md#keep-going-for-a-whole-project), give each ticket whose work is private the `guarded` label (`labels.guarded`): both leave it to its own **Run**.
Choosing the private checkout adds the label for you, so neither takes that ticket to the public code later, even after
you reject its task. An extension too old to ask where a task works gets a refusal for a guarded ticket that has a
choice.

For work with no card, press **New task** and choose the planning project (`widget-planning`). The form names the
checkout and the repository of the pull request under **Workflow**. A task from the form carries the issue's number but
not its text, does not assign the issue to you and does not label it: add `guarded` yourself.

### When a mapping is missing

| What you see | What is missing |
|---|---|
| *widget only runs octo-org/widget-planning's dev tickets; add octo-org/widget-planning as a project to run its research issues* | The planning checkout is not a project. Add it |
| *octo-org/widget is not the repository of a deck project; add it as a project first* | You ran an issue of the public repository. With `issues_repo` set, the code project takes issues only from the private one |
| *Project widget-planning names no decision skill under workflows* | Name the skill in `workflows.decision`; for a spec, in `workflows.spec` |
| **Run** offers no private checkout for a development card | The planning checkout is not a project, or its remote has, or had as the deck read it, more than one push URL, or one other than the issues' repository on GitHub |
| *cannot run in the place chosen* | A project or its remote changed since the board was read. Refresh the board and choose again |
| *The remote origin of project widget-planning was changed since the deck read it* | Point the remote back, or restart the deck so it reads it again |
| *Project widget-planning now fetches from … and pushes to …*, or *is now the checkout …* | The project was pointed elsewhere after the task was queued. Point it back and reload the settings, restarting the deck if you changed the remote, then **Retry** or **Accept** again; or reject the task |
| *Public project widget has no deny list* | Write [the deny list](#the-deny-list), then Accept again |
| A development card changed the planning checkout | `issues_repo` is not set on the code project. Reject the task, set it and run the card again |
| Accept says the App is not installed on `octo-org/widget` | Install it there. Setup does not check the App on `octo-org/widget`, only on the repository the issues are in |

The deck refuses settings in which two projects set the same `issues_repo`, as it could not tell where a development
card should run. It does not refuse two projects whose checkouts are of one repository and set none: a card of that
repository runs in the one listed last in `config.toml`.

## What makes a project public

With `issues_repo` set to another repository, the deck treats the project as **public**. A remote that fetches from one
repository and pushes to another counts as public too. For a public project, the deck does two things:

- **What it writes itself** leaves the private issue out: the branch name and its own commit messages
  carry no issue number or title, and the pull request takes its title and body from the worker's report,
  never from the issue or the task's prompt (below).
- **What the worker wrote** is scanned against a [deny list](#the-deny-list) before every push. The scan
  matches patterns. It does not compare the change with the private issue's text, so a sentence the
  worker copied from the issue passes unless a pattern names it.

Before you accept, read the branch and the pull request's title and body for anything private.

## Running a private issue in public code

**Run** as development on a card from the private repository starts the task in the public project, unless you
[choose the private checkout](#implementation-work-in-the-private-repository).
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
  pull request merged, the deck closes the private issue, and
  [its parent](board.md#parents-close-with-their-last-sub-issue) when that was its last open sub-issue, and unblocks the tickets
  that waited on them.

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

In a binary file, such as an image or an archive, the scan reads only the runs of 12 or more printable ASCII
characters in a row, and matches each run by itself. The bytes of an image look like any mix of characters, so somewhere
in them a pattern of three or four characters nearly always matches, and would hold work that names nothing private.

A file is binary when Git calls it binary:

- a `.gitattributes` marks it `binary` or `-diff`;
- or nothing there marks it `diff` or `-diff`, and there is a zero byte in its first 8,000 bytes. A named diff driver, such as `diff=word`, counts
  as neither, unless your own Git configuration makes that driver binary.

A large file is not binary for its size: your own `core.bigFileThreshold` does not lower the size from which the scan
takes one for binary.

The `.gitattributes` that count are those of the base branch, as the task last took it. One that the branch adds or changes, and the
clone's `.git/info/attributes`, do not change how a file is scanned. A link and a submodule are read as text.

In a binary file the scan therefore misses:

- a private string in a run shorter than 12 characters;
- one that other bytes cut into shorter runs, such as a letter outside ASCII, or the zero bytes that some text encodings put
  between letters;
- text in a compressed part of the file, such as a document in a `.zip`, or what a picture shows.

Look at each binary file in the branch yourself before you accept.

The scan also runs for a project that is not public but has a deny list.

`deck.log` says why an Accept, a Merge or another action was refused. Where that reason holds text that matches a deny
list, one from GitHub say, the log has `«redacted:deny-list widget.txt»` in its place, whichever project the action was for.
See [Refused requests](api.md#refused-requests).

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
