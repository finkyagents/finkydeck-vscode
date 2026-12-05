# FinkyDeck

Run coding agents on the issues of a GitHub Project, from VS Code. FinkyDeck gives each task its own git
worktree, so several run while you keep working on your own branch. When one finishes, its report, test
run, the reviewer's findings and diff are on one page, and you decide whether it becomes a pull request.

**Status:** macOS only (public preview); Windows next. Linux and WSL are not supported.

<!-- SCREENSHOT vscode-overview: the sidebar beside the board, dark theme, made-up data -->

## What you can do

- **Delegate work** from your GitHub Project board in an editor tab, from the **New task** form, or from a
  selection in the editor. Run a card as research, development or a decision.
- **Keep several tasks moving.** One sidebar shows the deck, the agents' usage limits, and what is
  queued, working or waiting for you. Attach to a session in a terminal when it asks a question.
- **Review and ship on your terms.** Read the report, the test run, the reviewer's findings and a read-only
  diff of each file. **Accept** opens a pull request; **Merge** merges it when you say so.

## Agents

FinkyDeck gives agents one of two roles:

| Role | Agent | |
|---|---|---|
| Worker | Claude Code | Does the task in its worktree, in a background session |
| Reviewer | Codex | Optional. Reads each finished change and returns findings; a finding that needs it sends the work back for a revision. Turn it off per project with `review = false` |

The deck starts without either agent installed. A task that needs one waits, naming the command that
installs it.

## Requirements

- macOS, with desktop VS Code 1.90 or later.
- Python 3.11 or later (`brew install python@3.12`; macOS's own `python3` is too old). The extension
  carries the deck and runs it with the first Python 3.11 or newer it finds.
- Git, and the GitHub CLI signed in with the `project` scope: `gh auth login -s project`.
- A local git checkout of the project you want to work on, with its remote on GitHub.

## Get started

1. Install the extension from its `.vsix`: **Extensions: Install from VSIX…**, or
   `code --install-extension finkydeck-<version>.vsix`. Reload the window.
2. Open **FinkyDeck** in the Activity Bar and press **Start the deck**. The first Start writes
   `~/.finkydeck/config.toml`, pairs this window with the deck, and runs the deck from its copy in
   `~/.finkydeck/runtime/`.
3. Open your project's checkout and run **FinkyDeck: Add workspace folder as project**. The running deck
   takes it at once.
4. If the sidebar shows **Setup**, run the fix shown beside each item, then **FinkyDeck: Check setup**.
5. Press **New task**, choose **Development**, and ask for something small, such as a test for an
   existing function. Or **Open board** and run a card.
6. Open the task when it needs you or is ready. **Attach in terminal** answers the session; read the
   diff and findings before **Accept: open pull request**.

The deck keeps running when VS Code is closed. If Start says `gh` or `git` is missing from its `PATH`,
start VS Code from a terminal that finds them.

## Commands

| Command | What it does |
|---|---|
| **Start the deck**, **Stop the deck**, **Restart the deck** | Run the deck in the background. Stop asks first if it would cut a test run or review short |
| **Force stop the deck (by its pid)** | End a deck that no longer answers |
| **Pause new work**, **Resume queue** | Stop or restart taking queued work; running work goes on |
| **New task**, **New deck task from selection** | Queue research, development, a decision, a spec or a command |
| **Open board**, **Pick board…** | Open a GitHub Project board in an editor tab |
| **Open task**, **Attach in terminal** | Open a task's page, or answer its session in a terminal |
| **Accept: open pull request**, **Merge pull request** | Ship a task you have reviewed |
| **Reject, keep branch**, **Retry**, **Close task** | Drop, retry or finish a task |
| **Resolve merge conflicts**, **Fix failing checks** | Queue a session that fixes an open pull request |
| **Cut tickets** | Queue the project's tickets skill on a merged spec |
| **Open worktree in new window…** | Open a task's worktree; keep that window in Restricted Mode |
| **Open pull request** | Open a task's pull request on GitHub |
| **Settings** | Edit the deck's settings and each project's |
| **Add workspace folder as project** | Add the open checkout as a project |
| **Check setup**, **Show the deck's log**, **Reset sign-in** | Find what is missing, read the log, or pair the window again |
| **Reinstall the extension from the checkout** | For development: install the extension built from a checkout |
| **Refresh** | Read the deck again now |

## Settings

**FinkyDeck: Settings** edits the deck's `config.toml`: slots, usage limits, timeouts, labels, and for
each project its base branch, test command, reviewer and models. The extension's own `finkydeck.*`
settings say where the deck is and how to start it. Both are described in
[docs/settings.md](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/settings.md).

## Privacy and security

- The deck runs on your Mac and listens on `127.0.0.1` only. The extension signs in to it with a token it
  keeps in VS Code's SecretStorage; the deck keeps only the token's hash.
- FinkyDeck sends no telemetry. It talks to GitHub through your `gh`, and the agents talk to their own
  services with their own sign-ins.
- Secrets in logs, reports and test output are redacted before they are written or shown.
- Tests run in a macOS sandbox that cannot reach the network or your credential folders.

Read [SECURITY.md](https://github.com/finkyagents/finkydeck-vscode/blob/main/SECURITY.md) before you
run agents on a repository, and to report a vulnerability.

## More

- [The board](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/board.md)
- [Public code, private issues](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/public-private.md)
- [The deck's API and command line](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/api.md)

Licensed under Apache-2.0.
