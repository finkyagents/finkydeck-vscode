# Changelog

FinkyDeck's changes, newest first. The extension is a preview until 1.0.

## Unreleased

- A new guide, **Get started**, goes from the Marketplace to a first task: what you need on macOS and Windows,
  the GitHub App and the access each step needs, and what to do about common problems. **Public code, private
  issues** now shows which checkouts to register, and where each kind of run and its pull request go.
- A new guide, **Set up with an agent's help**, has a prompt you paste into a coding agent. It reads your project and the
  guides of your installed version, asks what it cannot find, and shows the smallest change to `config.toml` before it
  makes any. The guide has three worked examples, and says what **Check setup** leaves out and how to undo the change.
- **Run** on a card says which checkout the task works in and where its pull request opens. When public code takes its
  issues from a private repository, development can now also run in that repository's own checkout: choose it in the
  same question. The issue is then labelled guarded, so that **Run ready** and **Keep going**, which now say where they
  work too, never take it to the public code. The **New task** form names the checkout and the repository as well.
- A task is held, not started or pushed, when its project has become another checkout or repository than when it was
  queued, or its remote changed while the deck was running.
- A task's page has an **Attempts** tab: for each session and review, the model and effort the deck requested, the
  setting they came from, and what the agent's own records show it ran on, with its helpers apart. What the records do
  not show reads `unknown`, as for every Codex review. The page's header has the latest session and review, and says
  that its token totals are what the worker transcripts available record, helpers included. A task from before this keeps
  only its last request.
- The **Settings** guide now shows which model and effort a session runs on, from a revision's own setting down to the agent's
  default, with an example, and how to check that your agent has a model. The **Workflows** guide follows a task from the queue to its
  merge, with its worktree, and says when a model named in a skill or a subagent counts.
- The guides turn a project's review off with an empty `reviewer.agent`. A `review = false` in `config.toml` still works,
  and becomes that the next time a setting is saved.
- What FinkyDeck sends over the network, and to whom, has a guide of its own, **What FinkyDeck sends where**. It was a
  part of the repository's README.

## 0.3.0 (preview)

The first public release, for macOS.

- Run coding agents on the issues of a GitHub Project from VS Code. Open the board in an editor tab and run a
  card as research, development or a decision, or queue a task from the **New task** form or a selection in the
  editor.
- Each task works in a git worktree of its own, so several run while you keep working on your own branch. The
  worker, Claude Code or the Copilot CLI as `worker.agent` says, does the task. Claude Code works in a background
  session you attach to in a terminal when it asks a question; the Copilot CLI runs one turn at a time, and its
  session is yours to attach to between turns.
- The reviewer, Codex, Claude Code or the Copilot CLI as `reviewer.agent` says, reads each finished change, and a
  finding that needs it sends the work back for another round. The first run picks a worker that can work from the
  agents it finds, and a reviewer other than the worker, or, when it finds no other, the worker reviews too; each
  project can choose its own. An empty `reviewer.agent` turns a project's review off.
- Read a task's report, test run, the reviewer's findings and a read-only diff on one page. **Accept** opens a
  pull request and **Merge** merges it when you say so; **Fix failing checks** and **Resolve merge conflicts**
  queue a session that repairs an open pull request.
- One sidebar shows the deck, the agents' usage limits, and what is queued, working or waiting for you. New work
  for an agent waits once one of its usage windows reaches `stop_at_percent`, while other agents' work goes on.
  During the `night`, a Claude Code window that resets before morning may be used up.
- **Setup** in the sidebar creates your account's own GitHub App and signs the deck in with it, keeping its keys
  in the macOS Keychain. The deck does not need the GitHub CLI.
- Edit the deck's settings and each project's in a Settings tab.
- The extension carries the deck and runs it with Python 3.11 or newer, so no checkout is needed. On Windows and
  Linux it shows one message and starts nothing.
