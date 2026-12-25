# FinkyDeck guides

<!-- development-notice:start -->
> **Which version these guides describe:** If you are reading this on the `main` branch, these are
> development guides, and they may be ahead of the extension you installed. For the published extension, read
> [the published guides](https://github.com/finkyagents/finkydeck-vscode/tree/v0.3.0/docs).
<!-- development-notice:end -->

FinkyDeck runs coding agents on the issues of a GitHub Project board, from VS Code. Each task gets its own
git worktree and branch, and its result waits for you: you decide whether it becomes a pull request.

## New to FinkyDeck

1. **Install and start it.** [Get started](getting-started.md) goes from the Marketplace to a first task: install the
   extension, start the deck, add your project, connect GitHub and finish **Setup**. These guides' version of
   FinkyDeck needs macOS or Windows, desktop VS Code 1.90 or later, Python 3.11 or later and Git. The Marketplace may
   still have an older version that lacks some of it: see
   [what release 0.3.0 does not have](getting-started.md#what-release-030-does-not-have). An agent can work out the
   project's settings with you: [Set up with an agent's help](getting-started/agent-assisted-setup.md) has the prompt.
2. **Know what it may do.** The worker runs as you, so read
   [what FinkyDeck trusts](https://github.com/finkyagents/finkydeck-vscode/blob/v0.4.0/SECURITY.md#what-finkydeck-trusts)
   before you run agents on a repository.
3. **Set up your project.** Choose its worker and reviewer, and on macOS its test command, in
   [Projects](settings.md#projects). Windows has no test sandbox yet, so there a task of a project with a test
   command is held.
4. **Try one task from start to finish.** [Your first development task](first-task.md) has the files, the prompt
   and what to check before you accept anything. It needs no board.
5. **Run a card.** [Open a board](board.md#opening-a-board), then
   [run one of its issues](board.md#acting-on-a-card).

If your code and your issues are in two repositories, [choose a layout](public-private.md#choose-a-layout) before you
run the first one.

## Guides

| Guide | What it covers |
|---|---|
| [Get started](getting-started.md) | Installing FinkyDeck, connecting GitHub, a first task, and fixes for common problems |
| [Set up with an agent's help](getting-started/agent-assisted-setup.md) | A prompt that has an agent read your project and propose its settings, what stays yours to do, and how to check and undo it |
| [Your first development task](first-task.md) | One small task from its prompt to a diff you have read, with its starting files |
| [The board](board.md) | Cards, filters, Run ready, Keep going, and how the board stays in sync |
| [Workflows](workflows.md) | How a task moves, its worktree and its rounds, what a project's own stage skill is given and must do, and models in skills and subagents |
| [Public code, private issues](public-private.md) | Which checkouts to register, running private issues in public code, and the deny list |
| [What FinkyDeck sends where](privacy.md) | What leaves your machine, to whom, and with which sign-in |
| [Settings](settings.md) | Every deck setting in `config.toml`, [which model and effort runs](settings.md#which-model-and-effort-runs), and the extension's settings |
| [The deck's API](api.md) | The deck's JSON API and command line |
