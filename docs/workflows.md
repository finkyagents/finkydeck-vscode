# Workflows

A project can run its own skill for each stage of work in place of the deck's brief: `workflows.research`,
`workflows.dev`, `workflows.spec`, `workflows.tickets` and `workflows.decision` each name one (see
[Workflows, models and effort](settings.md#workflows-models-and-effort)). The deck finds the skill in the
project's `skills_path` first. A Claude Code worker then looks in the places Claude Code loads skills from,
and a Copilot worker where Copilot loads skills from itself: both orders are in
[Skills from outside the repository](settings.md#skills-from-outside-the-repository).

This page is the contract between the deck and such a skill: what a session that runs it is given, and what
the skill must do so the deck can collect, test, review and land its work. `python3 -m deck workflows check`
checks a folder of skills against it.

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
reviewer, `reviewer.agent` (see [Roles](settings.md#roles)), and the tests passed or there were none to run.
A failed run is not reviewed: it starts a revision round or comes to you as Ready. When the test run fails, or
the reviewer's findings include one at least as serious as `revise_on`, the deck starts a revision round by
itself while the task has run fewer rounds than `review_rounds`, lint rounds not counted. Past that, and after a round you sent back,
the work comes to you as Ready, with the failed run or the findings. **Send back** on Ready work starts one
more round with your note and what the work came with: the failed lint run or tests, or the findings (see [Work](settings.md#work)).

A revision round is a new session told that the work is already committed on the branch, to keep to the
skill's conventions, to run none of its steps again and to do only what the note at the end of the brief
asks.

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

### `dev`

Started with **Run** on a board card, as development, **Run ready** on an epic, or
`python3 -m deck add <project> dev "<title>" "<what to change>"`; a `-` in place of the last reads it from
standard input. The brief says to use
the skill; when the project has a `test` command, it adds that the deck runs it on the commits once the
session finishes, and that a failure comes back to the session. With `workflows.dev` empty, the task runs
the deck's own brief: tests first, then the change, and a report that ends with `## Assumptions` and
`## Not checked`. With a skill or without, the brief asks for a report that opens with `## Why the change`,
`## Special things to note` and `## Change outline`.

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
