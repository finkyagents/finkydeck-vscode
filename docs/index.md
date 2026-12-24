# FinkyDeck guides

<!-- development-notice:start -->
> **Which version these guides describe:** If you are reading this on the `main` branch, these are
> development guides, and they may be ahead of the extension you installed. For the published extension, read
> [the published guides](https://github.com/finkyagents/finkydeck-vscode/tree/v0.3.0/docs).
<!-- development-notice:end -->

FinkyDeck runs coding agents on the issues of a GitHub Project board, from VS Code. Each task gets its own
git worktree and branch, and its result waits for you: you decide whether it becomes a pull request.

## New to FinkyDeck

1. **Install and start it.** These guides' version of FinkyDeck needs macOS or Windows, desktop VS Code 1.90 or
   later, Python 3.11 or later and Git. The links here open the README of release v0.3.0, with that release's
   instructions: check
   [what it needs](https://github.com/finkyagents/finkydeck-vscode/blob/v0.3.0/vscode/README.md#requirements), which
   may name fewer systems, then follow
   [Get started](https://github.com/finkyagents/finkydeck-vscode/blob/v0.3.0/vscode/README.md#get-started):
   install the extension, start the deck, add your project and finish **Setup**.
2. **Know what it may do.** The worker runs as you, so read
   [what FinkyDeck trusts](https://github.com/finkyagents/finkydeck-vscode/blob/v0.3.0/SECURITY.md#what-finkydeck-trusts)
   before you run agents on a repository.
3. **Set up your project.** Choose its worker and reviewer, and on macOS its test command, in
   [Projects](settings.md#projects). Windows has no test sandbox yet, so there a task of a project with a test
   command is held.
4. **Try one task from start to finish.** [Your first development task](first-task.md) has the files, the prompt
   and what to check before you accept anything. It needs no board.
5. **Run a card.** [Open a board](board.md#opening-a-board), then
   [run one of its issues](board.md#acting-on-a-card).

If your code is public and your issues are not, read [Public code, private issues](public-private.md) before you
run the first one.

## Guides

| Guide | What it covers |
|---|---|
| [Your first development task](first-task.md) | One small task from its prompt to a diff you have read, with its starting files |
| [The board](board.md) | Cards, filters, Run ready, Keep going, and how the board stays in sync |
| [Workflows](workflows.md) | What a project's own stage skill is given and must do, and how to check a folder of them |
| [Public code, private issues](public-private.md) | Running private issues in public code, and the deny list |
| [Settings](settings.md) | Every deck setting in `config.toml`, and the extension's settings |
| [The deck's API](api.md) | The deck's JSON API and command line |
