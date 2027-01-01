# FinkyDeck

Run Claude Code or the Copilot CLI on your GitHub issues, from VS Code. FinkyDeck gives each task its own git
worktree, so several run while you keep working on your own branch. When one finishes, its report, test
run, the reviewer's findings and diff are on one page, and you decide whether it becomes a pull request.

**Status:** macOS and Windows (public preview). Linux and WSL are not supported. On Linux the extension
shows one message and starts nothing.

**Start here:** [Requirements](#requirements) · [Get started](#get-started) · [Limitations](#limitations) ·
[Help](#help)

![The FinkyDeck sidebar, with the deck running, why work waits and the tasks that need you above its usage limits and board, beside a board grouped by epic](../docs/images/overview.png)

## What you can do

- **Delegate work** from a board in an editor tab, from the **New task** form, or from a selection in the
  editor. The board is an organization's GitHub Project or, for a personal account, a repository's issues or
  [the account's own Project](../docs/board.md#a-personal-accounts-own-projects-board). Run a card as research,
  development or a decision.
- **Keep several tasks moving.** One sidebar shows the deck, the agents' usage limits, and what is
  queued, working or waiting for you. Attach to a session in a terminal when it asks a question.
- **Review and ship on your terms.** Read the report, the lint and test runs, the reviewer's findings and a
  read-only diff of each file. **Accept** opens a pull request; **Merge** merges it when you say so. Where the
  repository allows auto-merge, it merges once its required checks pass; elsewhere it is a plain merge,
  which fails while they still run.

![A board grouped by epic: each epic's band shows its progress, Keep going and Run ready, above columns of cards with priority, kind, area, readiness and the deck task on each](../docs/images/board-grouped.png)

![A task page ready for review: its status, the Accept, Send back and More buttons, and the reviewer's two findings, each with a file and line](../docs/images/task-page.png)

## Agents

FinkyDeck gives agents one of two roles:

| Role | Agents | Default | |
|---|---|---|---|
| Worker | Claude Code or the Copilot CLI | Claude Code | Does the task in its worktree |
| Reviewer | Codex, Claude Code or the Copilot CLI | Codex | Optional. Reads each finished change and returns findings; a finding that needs it sends the work back for a revision |

The first **Start the deck** picks both from the installed agents it can send a prompt to, passing over a Claude Code
or Codex that is signed out (Copilot's sign-in is not read then). Of those, Claude Code is the worker before Copilot,
and another agent reviews if there is one, else the worker's own does. With no worker among them, the defaults stay.
Change them for the deck or for one project under **FinkyDeck: Settings**: an empty `reviewer.agent` turns the review
off.

Each agent runs as you, with the sign-in of its own command line. The deck starts without any agent installed. A
task that needs one that is missing, signed out or [too old](../docs/settings.md#roles) waits, naming the command
that fixes it.

## Requirements

- macOS or Windows, with desktop VS Code 1.90 or later.
- Python 3.11 or later: `brew install python@3.12` on macOS, whose own `python3` is too old, or
  `winget install Python.Python.3.12` on Windows. The extension carries the deck and runs it with the first Python 3.11 or newer it finds.
- Claude Code or the Copilot CLI, installed and signed in (`claude auth login`, `copilot login`). To have Codex
  review, install it too and run `codex login`.
- Git, and your account's own GitHub App, installed on each project's repository: **Setup** in the sidebar
  creates it and signs the deck in with it. The deck does not need the GitHub CLI.
- A local git checkout of the project you want to work on, with its remote on GitHub.

## Get started

[The guide](../docs/getting-started.md) has each step in full, with GitHub's part and fixes for common problems.

1. Install the extension from the Marketplace, or from a release's `.vsix` with **Extensions: Install from VSIX…**.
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

The deck keeps running when VS Code is closed.

## Limitations

- **Linux and WSL** are not supported, nor is a remote window (SSH, a container, Codespaces).
- **Windows has no sandbox for a project's commands.** A task of a project that sets `test` or `prepare` is held
  before it starts, and a `lint` run is skipped. Leave `test` and `prepare` empty there, and let the pull request's
  checks run the tests.
- **On Windows the deck does not start at login.** The extension keeps it running while VS Code is open.
- **Codex only reviews.** It cannot be the worker.
- **Copilot's usage limits cannot be read**, so `stop_at_percent` does not hold its tasks: one that reaches a limit
  waits for your **Retry**. A Copilot task of a project that sets `add_dirs` is held; empty the setting to run it.
- **A change to a GitHub Actions workflow** is yours to push, and to merge on GitHub: the GitHub App asks for no
  permission to do it. So is pushing a new branch that is behind such a change on its base.
- **The worker is not sandboxed.** It runs as you, in the permission mode you set. Read
  [what FinkyDeck trusts](../SECURITY.md#what-finkydeck-trusts) first.

## Commands

| Command | What it does |
|---|---|
| **Start the deck**, **Stop the deck**, **Restart the deck** | Run the deck in the background. Stop asks first if it would cut a test run or review short. On Windows, while VS Code is open, a deck that ends without a Stop is started again, at most three times in ten minutes |
| **Force stop the deck (by its pid)** | End a deck that no longer answers |
| **Pause new work**, **Resume queue** | Stop or restart taking queued work; running work goes on |
| **New task**, **New deck task from selection** | Queue research, development, a decision, a spec or a command |
| **Open board**, **Pick board…** | Open a board in an editor tab |
| **Open task**, **Attach in terminal** | Open a task's page, or answer its session in a terminal |
| **Accept: open pull request**, **Merge pull request** | Ship a task you have reviewed |
| **Send back for another round** | Ask for changes to ready work, or to work held because its checks could not run. You can leave the note blank if there are failed tests or findings to pass on |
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
each project its base branch, lint and test commands, reviewer and models. The extension's own `finkydeck.*`
settings say where the deck is and how to start it.

![The Settings tab: the deck's work and role settings as cards, each with its key, what it does, its bounds and its value](../docs/images/settings.png)

The ones you are most likely to change:

| Setting | Default | What it does |
|---|---|---|
| `finkydeck.url` | `http://127.0.0.1:8770` | Where the deck serves; keep it on 127.0.0.1. Any URL but `http://127.0.0.1`, `http://[::1]` or `http://localhost` with a port is refused, and nothing is sent to it |
| `finkydeck.home` | `FINKYDECK_HOME`, or `~/.finkydeck` | The deck's home folder |
| `finkydeck.python` | the first Python 3.11 or newer found | The Python that runs the deck |
| `finkydeck.claudeCommand` | `claude` | What **Attach in terminal** runs |
| `finkydeck.notify` | on | A notice when a task newly needs you |
| `finkydeck.startTimeoutSeconds` | `15` | How long Start waits for the deck to answer |
| `max_parallel` (deck) | `3` | Sessions, lint runs, test runs and reviews at once |
| `stop_at_percent` (deck) | `75` | No new work once a usage window is this full |
| `test`, `reviewer.agent` (project) | empty, the deck's | The project's test command, and the agent that reviews its work; an empty agent is no review |

With VS Code closed, the deck can post a notice to a webhook of yours when a task needs you, and a digest once a day: see
[Notices](../docs/settings.md#notices).

Every setting is described in [the settings guide](../docs/settings.md).

## Troubleshooting

| What you see | What to do |
|---|---|
| FinkyDeck is not in the Activity Bar, its commands are missing, or its sidebar is empty | VS Code opened the folder in Restricted Mode, which it may do with no question. If this is your own project's checkout and you trust its code, choose **Manage** in the banner at the top, or **Restricted Mode** in the Status Bar, then **Trust**. The window must be a local one. Do not trust a task's worktree: use the task page and its diffs instead |
| *The deck needs Python 3.11 or newer, and none was found* | Install one (`brew install python@3.12` on macOS, `winget install Python.Python.3.12` on Windows), or set `finkydeck.python` to one |
| *Something holds http://127.0.0.1:8770 but does not answer as the deck* | Another program has the port: stop it, or set `port` in `config.toml` and `finkydeck.url` to match. If it is a deck that hangs, run **Force stop the deck (by its pid)** |
| *Slow to answer* in the sidebar, or *Deck slow* in the status bar | The deck runs, but did not answer in time. The sidebar keeps what the deck last said and asks again by itself. If it stays so, **FinkyDeck: Show the deck's log** names each [slow request](../docs/api.md#slow-requests), and **Force stop the deck (by its pid)** ends a deck that hangs |
| *The deck did not answer within 15 seconds (finkydeck.startTimeoutSeconds)* | Press **Show log** on the notice. A slow machine may need a larger `finkydeck.startTimeoutSeconds` |
| *The deck did not start: …* | The reason follows it; **FinkyDeck: Show the deck's log** shows more |
| **Setup** in the sidebar, or *Deck setup: …* | Press the button beside each item, or run the command it shows, then **FinkyDeck: Check setup**. An item whose fix needs the deck, such as **Sign in to GitHub**, offers **Start the deck** first while it is stopped |
| **No GitHub App yet** under **Setup** | Press **Create GitHub App**, name an organization or leave it empty for your account, and press **Create** on the GitHub page it opens. The page it comes back to links to the App's settings, where you tick **Enable Device Flow**, and to its install page; **Sign in to GitHub** follows |
| **Not signed in to GitHub** under **Setup**, or a row about the GitHub App | Press **Sign in to GitHub**, enter the code it shows on the page it opens, and the deck signs in by itself. Each row about the App names its fix and opens the GitHub page for it; **Check GitHub access** under **More** in the sidebar checks again |
| *… is a personal account* under **Setup** | Optional: the board is made of the repository's issues. To use the account's own GitHub Projects board, press **Use its Projects board**, then sign in with an OAuth App of your own or paste a classic token. See [the board](../docs/board.md#a-personal-accounts-own-projects-board) |
| A task held because Claude Code does not trust a folder, or a repository lacks the deck's labels | Press **Trust folder** (accept Claude Code's prompt in the terminal it opens) or **Create labels** under **Setup**, then **Retry** on the task |
| `git`, `claude` or another agent missing from the deck's `PATH` | Install it (for `git`, `xcode-select --install` on macOS, `winget install Git.Git` on Windows). If a terminal finds it, on macOS add its folder to `finkydeck.path`, then Restart the deck. If `python3 -m deck install` started the deck, install it again from that terminal instead, as [the LaunchAgent's PATH](../docs/settings.md#the-launchagents-path) shows. On Windows quit VS Code, open it again and Restart the deck |
| The sidebar stays on *FinkyDeck is not running* | Press **Start the deck**. If you run the deck from a terminal, check that `finkydeck.url` names its `port` |

**FinkyDeck: Show the deck's log** opens `deck.log` from the deck's home (`~/.finkydeck`), redacted. In
a terminal opened in a checkout of FinkyDeck, `python3 -m deck doctor` (`py -m deck doctor` on Windows) checks the
deck's needs and prints the fix for each; the installed extension does the same with **FinkyDeck: Check setup**.

## Privacy and security

- The deck runs on your machine and listens on `127.0.0.1` only. The extension signs in to it with a token it
  keeps in VS Code's SecretStorage; the deck keeps only the token's hash. It sends the token only to a
  `finkydeck.url` on this machine (`127.0.0.1`, `[::1]` or `localhost`, with a port) and refuses any other.
- The extension runs only in a local window that you trust. In a remote window (SSH, WSL, a container,
  Codespaces) it shows one message and starts nothing; in Restricted Mode or a virtual workspace it stays off.
- FinkyDeck sends no telemetry. It talks to GitHub as the user you signed in with its GitHub App (and, if you set one up, with your token for a personal account's Projects board), and the agents talk to their own
  services with their own sign-ins. If you give it a webhook address, it also posts [notices](../docs/settings.md#notices) there when a task needs you.
- Secrets in logs, reports and test output are redacted before they are written or shown.
- On macOS a project's `test` and `lint` commands run in a sandbox that reaches only this machine's network
  (loopback) and cannot read your credential folders. Its `prepare` command runs before them, in the same sandbox
  with the network open. On Windows, which has no such sandbox, the deck runs none of them
  ([Projects](../docs/settings.md#projects)).

Read [SECURITY.md](../SECURITY.md) before you run agents on a repository, and to report a vulnerability.
[What FinkyDeck sends where](../docs/privacy.md) lists what leaves your machine, and to whom.

## Help

- [Search the issues, or report a problem](https://github.com/finkyagents/finkydeck-vscode/issues). Report a
  vulnerability [privately](../SECURITY.md) instead.
- [Fixes for common problems](../docs/getting-started.md#when-something-is-missing), beside those
  [above](#troubleshooting)
- [All the guides](../docs/index.md), among them [the board](../docs/board.md),
  [public code with private issues](../docs/public-private.md), and
  [the deck's API and command line](../docs/api.md)

Licensed under Apache-2.0.
