# Workflows

A project can run its own skill for each stage of work in place of the deck's brief: `workflows.research`,
`workflows.dev`, `workflows.spec`, `workflows.tickets` and `workflows.decision` each name one (see
[Workflows, models and effort](settings.md#workflows-models-and-effort)). The deck finds the skill in the
project's `skills_path` first. A Claude Code worker then looks in the places Claude Code loads skills from,
and a Copilot worker where Copilot loads skills from itself: both orders are in
[Skills from outside the repository](settings.md#skills-from-outside-the-repository).

This page first follows a task [from the queue to its merge](#how-a-task-moves), with a skill or without. The rest
is the contract between the deck and such a skill: what a session that runs it is given, and what the skill must do
so the deck can collect, test, review and land its work. `python3 -m deck workflows check` checks a folder of
skills against it.

## How a task moves

```text
issue or prompt ─▶ Queued ─▶ Working ─▶ Linting ─▶ Running tests ─▶ Reviewing ─▶ Ready for you ─▶ PR open ─▶ Merged
                              (worker)   (sandbox)   (sandbox)        (reviewer)   (you: Accept)     (you: Merge)
```

Linting, the tests and the review are optional: a project with no `lint` command, no `test` command or no reviewer
skips that step. Only development tasks are linted. The deck pushes nothing before you accept.

| State | What is happening | What you can do |
|---|---|---|
| Queued | The task waits for a free slot and room in [the usage windows](settings.md#usage-limits-and-slots) | **Reject** |
| Working | The worker works in the task's own worktree. When it asks something, the task moves to *Needs you*: the deck never answers for you | Attach to a Claude Code session in a terminal; **Reject** |
| Linting | The project's `lint` command runs in the worktree, in the test sandbox. Where the system has no sandbox, as on Windows, the run is skipped and counts as passed | **Reject** |
| Running tests | The project's `test` command runs in the worktree, in the test sandbox. Windows has none, so there a task of a project that sets `test` or `prepare` is held before it starts | **Reject** |
| *Reviewer* reviewing | The reviewer reads the change and the test result. With [`review_beside_tests`](#the-review-beside-the-tests) the tests still run meanwhile | **Reject** |
| Ready for you | The report, the findings and the diff are on the task's page. This does not say that tests passed or ran | **Accept** opens a pull request; **Send back** asks for another round; **Reject** drops the task |
| *Worker* replied | A decision's first turn, or a tickets command, ended with words for you | Answer in the session; **Close task**; **Reject** |
| Held | Something needs a person; the reason is shown, most often with the command that fixes it | **Retry** once it is fixed; **Reject**. Work held because [the environment of its lint or test run failed](#when-the-environment-fails) can also be sent back |
| PR open | The deck follows the pull request's checks, and whether it conflicts with its base | **Merge**; **Resolve** a conflict; **Fix checks** |
| Merged | The pull request merged | **Cut tickets** on a spec, when the project names a tickets skill |
| Rejected | You rejected the task, or its pull request was closed without a merge. [A lint run, tests or a review under way](#rejecting-work-under-way) were stopped | Nothing more: the branch is still there |
| Closed | You closed a task that had replied | Nothing more |

In the sidebar a task's row shows **Attach**, where its session can be opened, and one next step, such as **Accept**,
**Resolve**, **Fix checks** or **Merge**. The row's **…** menu has the rest; while a pull request has a conflict or failing
checks, **Merge** is there. The task's page shows every button.

A row's first line is the task's title, which for a task made from an issue starts with the issue's number. The line
under it starts with the deck's own number, such as **Task 42**, then where the task stands. Once the deck has more than one
project, the project stands between the two, a long name cut short: point at it for all of it. **Working** and **Queued** then have
a heading for each project with tasks there, by name, under a line in the project's colour; a section whose tasks are all of one
project has none. **Needs you** stays one list, the most urgent first. The search under **Done** finds a task by its title, number,
project or state.

What sends work back to the worker, and how often, is in [Revision rounds](#revision-rounds).

### Worktrees and branches

- **Where.** Each task has a git worktree of its own, `.claude/worktrees/deck-<id>` in the project's checkout, made
  when it first starts. The deck keeps that folder out of the checkout's `git status`, and your own files and branch
  stay as they are. The worktree is not a sandbox: the worker
  [runs as you](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/SECURITY.md#what-finkydeck-trusts).
- **On what.** The branch is `<branch_prefix><id>-<title>`, such as `deck/12-add-a-test`, cut from the project's
  `base`, which the deck fetches first when it is a branch of the remote. [A public project's](public-private.md#what-makes-a-project-public) branch is
  `<branch_prefix><id>`, with no title.
- **Later rounds stay on that commit.** A revision round, **Send back** or **Retry** goes on in the same worktree, and the
  deck does not bring in what was merged to `base` since. Only **Resolve** has a session merge the newer base. See
  [When the failure is already fixed on the base](#when-the-failure-is-already-fixed-on-the-base).
- **What git leaves out.** Files git ignores or does not track, such as a `.env` or installed packages, are not in a
  new worktree. A project's `prepare` command can install what its tests need.
- **When it goes.** Reject removes the worktree, with anything not committed in it, and keeps the branch. A merge
  removes both. The task's record, report, test output and reviews stay for `keep_finished_days`.

After a merge the deck also removes the temporary files of the task's finished Claude Code jobs, those of earlier
rounds included. It keeps the jobs' records and transcripts, and skips a job that still has work in progress or
queued. Save anything you want from a job's temporary folder before you merge.

### Rejecting work under way

**Reject** stops the task's lint run, its tests or its review too, with what each started. A run stopped so leaves no
result. Each is given up to 5 seconds to be gone, one after the other, so with tests beside a review the answer can take
10. Then the deck tries to remove the worktree, also when a process still runs. It can fail to, as on Windows while a
process holds a file there open: **Reject** then answers with an error, the task is not *Rejected*, and it keeps its slot
while the process runs. Choose **Reject** again once that process has ended.

The task's slot is free only once those processes are gone, so the next task never starts beside them. When one could not
be stopped and the worktree is gone, the task is *Rejected*, its status names the process group that still runs, and it keeps its slot until that
group ends, also after the deck restarts. The same holds for a test run the deck stopped earlier, when its review sent the
work back, if a process of it still runs at the time of the **Reject**. Such a process is most often stuck in the system,
as on a network disk that does not answer: clear that, or restart the machine, to free the slot sooner.

The deck finds what a command started by its process group. A process that left the group, as a daemon does, is neither
stopped nor counted.

### Once the pull request is open

The deck reads the pull request each minute while its checks run, and otherwise every five minutes. When the checks
fail on a head commit it has not tried before, and the task's branch is on that commit, it starts **Fix checks**
itself, up to `fix_checks_rounds` rounds for one pull request. After that the button is yours. The session gets the
end of each failed GitHub Actions job's log in its brief, so it needs no GitHub sign-in of its own.

A **Fix checks** or **Resolve** round is linted and tested like any other, but not reviewed: the reviewer read the change
before its pull request opened. It then waits for you as Ready, and **Accept** pushes it. A Fix checks round that
changes nothing leaves the pull request as it was, and its report says why.

A pull request that changes a file under `.github/workflows` you merge on GitHub, as GitHub refuses that merge from
the deck's App. **Merge** says so, and the deck finishes the task when it next reads the pull request. Where the base
changed the same file, or the deck cannot compare the two, it sends the merge and says the same if GitHub refuses it.

## The contract

Each task runs in a git worktree the deck made for it, on the task's own branch, whose name starts with
`branch_prefix`. For every stage but `tickets`, the deck sends the session a brief that tells it to use the
skill, then rules that replace the skill's own steps for claiming or assigning the issue, writing to
GitHub, running a reviewer and landing the work. A stage skill keeps to them:

- **It commits on the deck's branch.** The brief says "Commit your work on this branch. Do not push, open a
  pull request or switch branches." The deck commits whatever the session leaves uncommitted, and holds the
  task when, at the end of a round, the branch has no change from the task's base, the commit it was cut from.
- **It never pushes**, opens a pull request, switches branch, or writes to the issue: no comment, label or
  assignee. The deck does those itself: it labels and assigns a card's issue when you run it, and pushes the
  branch and opens the pull request only for work you accepted.
- **It writes `DECK_REPORT.md`** at the top of the worktree and leaves it uncommitted: what it did, how it
  checked it, and any question only the owner can answer. The report becomes the pull request's body. In a
  project whose code is public and whose issues are private, its first line is `# ` and the pull request's
  title, and the session never writes the issue's number, its repository's name or paths, a research or spec ID,
  or text from the issue or its spec into code, comments, tests, commit messages or the report, though the
  brief quotes the issue. Accept scans what it pushes against the project's
  [deny list](public-private.md#the-deny-list) and holds the task when a pattern matches: it catches only what
  a pattern names.
- **It asks the owner through the agent's question tool.** On Claude Code that is `AskUserQuestion`: the
  session waits, the deck shows the question in VS Code, the owner answers in the session, and the same turn
  goes on. It never ends a turn on a question in plain text: the deck collects a finished turn as finished
  work, commits it and sends it to tests and review, or holds the task when the branch has no change. On
  either agent, only two turns end on words for the owner and wait for the answer: a `decision` session's
  first turn, while it has changed no file, and a `tickets` command's reply. Copilot runs with
  `--no-ask-user` and has no live question tool: in any other turn, a question it cannot settle goes in
  `DECK_REPORT.md`, which comes to the owner with the finished work.
- **It settles a reversible choice itself, in the first round of a `dev` task.** The brief says to ask the owner
  before work beyond the task, when an acceptance check cannot be met, and before a choice that touches security,
  credentials, money or anything published or sent, that deletes data, or that is costly to undo. For any other choice
  the session takes the option it would recommend, goes on, and lists it in `DECK_REPORT.md` under `## Decisions`: the
  choice, the other option and why. The task page shows the section with the report, and **Send back** has a choice
  changed. A revision round is given the list again, to keep in its new report. A list too long for its brief, and on
  Windows any list, is in a `DECK_DECISIONS-<random>.md` file at the top of the worktree, which the deck removes when
  the round ends; if it cannot, or finds another file under that name, the task is held and nothing is committed until
  **Retry**. The brief has no
  such rule for:
  - a `research`, `spec` or `decision` task;
  - a ticket that had the `labels.guarded` label when it was run, or got it then because it runs in the private checkout;
  - a task given an issue number in **New task** whose issue has that label, or whose labels the deck could not read,
    which includes a reload that changed the issues' repository or that label while the deck was reading them.
- **It does the work in the session.** A subagent may search or read for it, but a turn that ends while a
  background subagent still works is collected as finished. It starts no reviewer of its own: the project's
  reviewer reads the branch once the session finishes.

A skill that also runs outside the deck can keep its own steps for those: under the deck the brief's rules
come first, and the skill's other steps, its conventions for code, tests and notes, still hold.

## Revision rounds

A development task's work is linted first when the project has a `lint` command. A failed lint run starts a
lint round: a new session with the end of the command's output, told to fix the cause. The deck starts up to
`lint_rounds` of them for a task, and a lint round uses up none of the `review_rounds`. Past that cap, and after
a round you sent back, a failed lint run comes to you as Ready, neither tested nor reviewed.

A round's work is tested when the project has a `test` command. It is then reviewed when the project has a
reviewer, `reviewer.agent` (see [Roles](settings.md#roles)), and the tests passed or there were none to run,
unless [the review runs beside the tests](#the-review-beside-the-tests).
A failed run is not reviewed in this order: it starts a revision round or comes to you as Ready. When the test run fails, or
the reviewer's findings include one at least as serious as `revise_on`, the deck starts a revision round by
itself while the task has run fewer rounds than `review_rounds`, lint rounds not counted. Past that, and after a round you sent back,
the work comes to you as Ready, with the failed run or the findings. **Send back** on Ready work starts one
more round with your note and what the work came with: the failed lint run or tests, or the findings (see [Work](settings.md#work)).

### Who runs the tests in a revision round

The deck runs the whole `test` command itself on the commits of each round that reaches the tests, and only that run
counts as the work's test result. The brief of a development task has the session run the command once as well, before it
finishes. Where the command is slow, set
`revise_whole_test = false` for the project (see [Projects](settings.md#projects)) to drop that second run from revision
rounds:

| Round | What the session runs before it finishes, with `revise_whole_test = false` |
|---|---|
| A revision round, after a failed lint or test run, findings or **Send back** | The tests that cover what it changed, and any part of the command that the repository's instructions name for a revision round |
| The first round, **Fix checks** and **Resolve** | The whole command, as with `true` |

Without a test sandbox, as on Windows, the deck runs no `test` command. It
[holds a task of a project that sets one](first-task.md#on-windows) before the task's first session. A task that already
has its worktree, as when `test` was set after it started, is not held then: the session of its next round is asked for
the whole command, whatever the setting says, and the deck holds the task when the round reaches the tests.

If `CLAUDE.md` or `AGENTS.md` asks for the whole command before every commit, give it the same exception and name the
parts to run, or the session has two rules that differ. A failure that the session did not see shows in the deck's run,
and uses a round like any failed test run.

### What a finding's severity means

Every reviewer gets the same three definitions, for a first review and for the check of a revision:

- **critical**: a stated acceptance check fails, or in normal use the change loses or corrupts data, exposes a secret,
  weakens a security boundary or stops a main action from working.
- **warning**: a defect a user or maintainer can reach by a path the reviewer names, or a document that now says
  something untrue.
- **suggestion**: anything else worth saying: wording, style, structure, a state the reviewer cannot show to be
  reachable, or a rule about the size of the change.

The reviewer is told to name, in a critical or warning finding, the input or state that reaches it, and to give one that
cannot as a suggestion. In the check of a revision, an earlier finding keeps its severity unless the revision changed
what it affects.

[`revise_on`](settings.md#work) sets which findings start a revision round by themselves. While the deck has an automatic
revision round left, a finding at least this serious starts one: `warning` lets only suggestions through to you,
`critical` lets warnings through too. With no round left, as with `review_rounds = 1` or after a round you sent back, every
finding comes to you (see [Revision rounds](#revision-rounds)).

| `revise_on` | Starts a round, while one is left | Comes to you with the work, without a round |
|---|---|---|
| `warning`, the default | A critical or a warning | Suggestions |
| `critical` | A critical | Warnings and suggestions |

A round that starts gets all the review's findings, the less serious ones too. Findings that came to you are on the
task's page, and **Send back** gives them to the worker.

### When the environment fails

A lint or test run can fail for a reason no change to the code mends. The deck then holds the task and starts no
round, also past the last one:

| What failed | What the deck does |
|---|---|
| The project's `prepare` command | It runs `prepare` once more. If that passes, the lint or test command runs. If it fails again, the task is held with the last lines of its output. One that could not start is run once more in the same way; one that ran out of the run's time is not, and the task is held at once |
| The `lint` or `test` command, with `ENOTFOUND`, `EAI_AGAIN`, `Could not resolve host` or uv's ``Failed to fetch: ` `` in its output | It holds the task. These commands run without a network, so what they need from one belongs in `prepare`, which has it |

Any other failure starts a round as above. The code under test writes that output, so the deck uses such a text only to
hold a task, never to pass a run.

- **Retry** queues the task, and once a slot is free the deck runs `prepare` and the command again on the same commit,
  without a session. If by then the worktree has moved to another commit, or holds an uncommitted change that the last
  run did not leave, nothing runs and the task is held again; the next **Retry** starts a session there. A run that a
  restart of the deck cut short is checked in the same way before it starts again, and what it had changed by then is
  refused too.
- **Send back** gives the failure to the worker in a new round, for when the change is at fault after all, such as a
  test that looks up a host.

### When the failure is already fixed on the base

A test can fail for a reason that is not in the task's change and that a later commit on `base` has fixed. The task's
branch was cut before that commit, so **Retry** and further rounds meet the same failure until the branch has the fix. To
tell, see whether the task changes the failing test or the code it covers, and look for a newer commit to them on `base`.

On work that is Ready with that failure, either:

- **Send back** with a note that names the fix and asks the session to merge `base`, or to take only that fix. The round
  is tested and reviewed as usual. After a merge, **Changes** and the reviewer also show what came from `base`, because
  the deck still compares with the commit the branch was cut from. Taking only the fix keeps that small.
- **Accept**, when you are content with the change as it is, and then **Resolve** if GitHub reports a conflict. That round
  merges the newer base and is tested, and **Changes** then shows the task's own change only. It is not reviewed, and a
  round whose tests failed may not have been either, so read the change yourself first. Without a conflict there is no
  **Resolve**.

### The review beside the tests

Where the tests are slow and the review often sends work back, set `review_beside_tests = true` (see
[Work](settings.md#work)). A round's review then starts with its test run, on the same commit, after any lint run:

| What happens | What the deck does |
|---|---|
| The review sends the work back while the tests run | It stops that test run and what it started, and starts the revision round. The round has no test result, and the task's page says that its tests were stopped |
| The review approves, or starts no revision, while the tests run | The task goes on as *Running tests*, and is Ready only once they have ended. **Accept** is refused until then |
| The tests fail while the review runs | The review finishes, and one revision round gets the failed run and the findings |
| [The environment of the tests fails](#when-the-environment-fails) | The review finishes. If it sends the work back, the round gets its findings and is told that the commits could not be tested. Otherwise the task is held, and **Retry** runs the tests again and keeps the review. A task whose review still waits to start is held at once |
| The review waits for the reviewer's usage window | The tests go on. If they fail before it starts, the revision round starts without a review, or past the last round the work comes to you |
| The reviewer cannot start, or its review fails, while the tests run | The task is held. If the tests then fail, the revision round starts without a review, once a slot is free. Past the last round the work comes to you, with no slot needed |
| The deck restarts | What had not ended starts again on the same commit |

The task holds one of the `max_parallel` slots for both. The reviewer is told that the tests are still running, not that
they passed, and its verdict can come before their result: an approval alone never makes the work Ready. A round
whose tests fail has then used a review too, where the usual order uses none.
A round that gets no review, such as **Resolve** or **Fix checks**, is tested as usual.
A stopped run gets no chance to clean up, as one past `test_timeout_minutes` gets none: files the tests write into the
worktree and git does not ignore stay there for the next session.

A revision round is a new session told that the work is already committed on the branch, to keep to the
skill's conventions, to run none of its steps again and to do only what the note at the end of the brief
asks.

## Models in skills and subagents

A skill says *how* the work is done. Which model does it belongs in Settings, under `worker.*`, `models.*` and
`efforts.*`: see [Which model and effort runs](settings.md#which-model-and-effort-runs). A model set there reaches
every session of its kind, with a skill or without. It can differ between projects that share the skill, and the task's
page names the setting it came from. A model written into a skill or a subagent is one the deck neither sets nor names as a source.

**A skill's own model.** Claude Code reads `model` and `effort` in a skill's frontmatter
([its reference](https://code.claude.com/docs/en/skills#frontmatter-reference)):

```yaml
---
name: build-it
description: Builds one ticket, tests first
model: sonnet
effort: medium
---
```

- `model` counts for the turn in which the skill is typed as `/build-it`. When Claude runs the skill, the session keeps
  its model, and Claude Code says the same can happen in plan mode, in auto mode, which is the deck's default
  `permission_mode`, or under model restrictions.
- The deck types a skill for a spec's first round, for a `tickets` command, and for a command of your own that starts
  with a slash, such as `/build-it`, which is sent as written. For research, development and a decision the brief tells
  Claude to use the skill. A spec's revision round does not type it either. So this `model` does nothing for a
  `workflows.dev` skill: set `models.dev`.
- `effort` counts for the rest of the turn, however the skill started, and overrides the session's effort, such as
  `efforts.dev`. An exported `CLAUDE_CODE_EFFORT_LEVEL` still wins. The task's page shows what the deck asked for.
- `context: fork` moves the skill's work into a subagent. Leave it out of a stage's skill, which must
  [do the work in the session](#the-contract).
- The Copilot CLI's guides name no such field for a skill.

**A subagent's own model.** For a custom Claude Code subagent, the first of these counts: the model the call that starts it
passes, the `model` in its definition, `CLAUDE_CODE_SUBAGENT_MODEL`, else the session's
([its reference](https://code.claude.com/docs/en/sub-agents#choose-a-model)). With
`CLAUDE_CODE_SUBAGENT_MODEL_FORCE` set to `1` as well, that variable's model replaces both the call's and the definition's.
Setting `CLAUDE_CODE_SUBAGENT_MODEL` alone does not change the model of the built-in Explore and Plan subagents. A
project that wants cheap searches commits a definition such as `.claude/agents/finder.md`:

```yaml
---
name: finder
description: Finds the files a change touches
tools: Read, Grep, Glob
model: haiku
---
```

Unless the call names another model or force mode is on, that helper asks for `haiku`, and the session that writes the
change stays on the model Settings gives it. An `availableModels` list that leaves `haiku` out can still put the helper
on another. A Copilot custom agent can name a `model` in its definition too.

**Where to look.** On a task's page, **Attempts** lists what each helper was seen to run on under `Helpers`, apart from
the session's own `Observed`. The page's token totals, under its collapsed **Run details**, include the helpers, so a
cheap main model does not make a cheap task by itself. A skill that starts a reviewer of its own is told to leave that step out: the project's reviewer is
the only one.

## What each stage receives

Each brief has the task's title, its text and the rules above. A task run from an issue's card also has
the issue, where to read it, and its body and the comments of its repository's owner, members and
collaborators, as the deck read them when the task was queued; a task queued with `python3 -m deck add` has
none. What the owner told earlier sessions of the task is quoted only once the owner has said something.

### `research`

Started with **Run** on a board card, as research, or
`python3 -m deck add <project> research "<title>" "<the question>"`. The brief says to use the
skill and, in `DECK_REPORT.md`, to list the questions it answered and those left for the owner, with the path
of its note. With `workflows.research` empty, the task runs the deck's own brief: a note under `notes_dir`
that cites a primary source for every claim and ends with the tickets it supports.

With a skill or without, a rule of the brief also asks for those tickets as a list the deck can read, in
`DECK_PROPOSALS.json` beside the report, uncommitted too. It is one JSON object:

```json
{"proposals": [{"title": "Cache the index", "why": "Each search reads it from disk.", "change": "Keep it in memory.",
  "acceptance": ["A second search reads no file."], "files": ["src/index.py"], "size": "S",
  "needs_owner": false, "security_review": false, "blocked_by": ["Split the index from the search", 42]},
 {"title": "Split the index from the search", "why": "They share one module.", "change": "Give each its own.",
  "acceptance": ["The search tests pass unchanged."], "files": [], "size": "M",
  "needs_owner": false, "security_review": false, "blocked_by": []}]}
```

- Every key is required and no other is taken. `size` is `S`, `M` or `L`; `files` and `blocked_by` may be empty.
- `blocked_by` names another proposal by its exact title, or an issue by its number. Titles are one line and differ, and
  proposals never block each other in a circle.
- An empty list, `{"proposals": []}`, says that the research supports no ticket.
- At most 30 proposals in a file of at most 200,000 bytes: a title has up to 120 characters, `why` and `change` up to
  4,000 each, and a list up to 30 entries of up to 500.

The deck takes the file out of the worktree, so it is in neither the branch nor the pull request, and keeps the list with
the round. The task's page shows it under the report as **Proposed tickets**, each with a tick you can take away; your
choice is kept with the task. A revision round hands back a whole new list, which replaces the earlier one and your
choice; a round that only resolves conflicts or fixes checks leaves it. A list that is missing or that the deck cannot
take never holds the task: the page says that the research handed back no list, and why. The deck creates no issue from
the list.

The deck knows the file by its name in any letter case, and takes no list when there are two such names. If the session
commits it, **Accept** holds the task and pushes nothing, as the file is still in the history of the branch; **Retry**
has a session rewrite those commits. A folder left under that name is neither removed nor committed. A project that
tracks a `DECK_PROPOSALS.json` of its own keeps it, and gets no list, also when the file comes with a base that a
resolve session merges.

### `dev`

Started with **Run** on a board card, as development, **Run ready** on an epic, or
`python3 -m deck add <project> dev "<title>" "<what to change>"`; a `-` in place of the last reads it from
standard input. The brief says to use
the skill; when the project has a `test` command, it adds that the deck runs it on the commits once the
session finishes, and that a failure comes back to the session. With `workflows.dev` empty, the task runs
the deck's own brief: tests first, then the change, and a report that ends with `## Assumptions` and
`## Not checked`. With a skill or without, the brief asks for a report that opens with `## Why the change`,
`## Special things to note` and `## Change outline`, and, unless the ticket is guarded, for the choices the session
made without the owner under `## Decisions` (see [The contract](#the-contract)).

### `spec`

Started with **Write spec** on a research epic whose sub-issues are all closed, for one phase of its
section, or as a new spec task that names the section and the phase.
The brief opens with the skill as a typed command, `/<skill> <task>`, where the task names the section
and the phase, so the rest of the brief is the command's arguments. It names the file the spec is written
to. At the end of every round that file must differ between the task's base and the branch, or the task is
held, so a revision round may fix another file once the spec is on the branch. `DECK_REPORT.md` carries what the pull request
would: the cut, what was scoped out and why, and each decision the spec makes that no research backs. A spec
task needs a skill: with `workflows.spec` empty, **Write spec** is refused.

### `tickets`

Started with **Cut tickets** on a merged spec task. The session is sent the command `/<skill> <spec path>` alone,
with no brief and no rules: the skill cuts the spec into issues and writes them to GitHub itself. Its last
message is the reply the owner reads in VS Code; the deck runs no tests, no review and no Accept for it.
With `workflows.tickets` empty, **Cut tickets** is refused.

### `decision`

Started with **Run** on a board card, as a decision. The brief says to use the skill, to change no file until the
owner has answered, and to end the turn with the brief for the owner as its last message, which the deck
shows in VS Code. The owner answers in the session. The skill then records the answer in the owner's
terms, never the recommendation in its place, asks any later question with `AskUserQuestion`, and writes in
`DECK_REPORT.md` the brief, the answer and what changed. A session started again after the answer is given
the owner's words, quoted. A decision task needs a skill: with `workflows.decision` empty, the card cannot run
as one.

## Checking a folder

```sh
python3 -m deck workflows check ~/dev-skills
python3 -m deck workflows check ~/dev-skills --skill dev=build-it --skill research=
```

The check takes each stage's skill to be named after the stage, `<folder>/dev/SKILL.md` for `dev`;
`--skill STAGE=NAME` names another, as `workflows.<stage>` does, and an empty name leaves the stage out. It
prints a row per stage, as `doctor` does, and exits 1 when one fails. A stage fails when its skill has:

- no `SKILL.md` in the folder: the stage is missing;
- a `SKILL.md` that cannot be read as UTF-8;
- no frontmatter between two `---` lines, each a line of its own, or one whose `description` is missing,
  empty, a comment alone or a plain `null`, which Copilot needs to load the skill;
- a frontmatter `name` other than its folder's, the name `workflows.<stage>` gives and the session is told
  to use.

A skill whose text has a step the deck does itself is warned of, and passes: the brief's rules replace the
step under the deck. The check looks for `git push`, `gh pr create`, `gh issue`, `git checkout -b` and
`git switch`. A `tickets` skill is not warned of, as it is sent no rules and writes its issues itself.

The check reads the skills' files only, and makes no deck home to run. What a skill tells its session to do beyond these words, and whether
it asks with the question tool, is for you to read.
