# FinkyDeck

Run coding agents on the issues of a GitHub Project, from VS Code. FinkyDeck gives each task its own git
worktree, so several run while you keep working on your own branch. When one finishes, its report, test
run, the reviewer's findings and diff are on one page, and you decide whether it becomes a pull request.

**Status:** macOS and Windows (public preview). Linux and WSL are not supported. On Linux the extension
shows one message and starts nothing.

![The FinkyDeck sidebar, with the deck running, its usage limits and two tasks that need you, beside a board grouped by epic](../docs/images/overview.png)

## What you can do

- **Delegate work** from your GitHub Project board in an editor tab, from the **New task** form, or from a
  selection in the editor. Run a card as research, development or a decision.
- **Keep several tasks moving.** One sidebar shows the deck, the agents' usage limits, and what is
  queued, working or waiting for you. Attach to a session in a terminal when it asks a question.
- **Review and ship on your terms.** Read the report, the test run, the reviewer's findings and a read-only
  diff of each file. **Accept** opens a pull request; **Merge** merges it when you say so. Where the
  repository allows auto-merge, it merges once its required checks pass; elsewhere it is a plain merge,
  which fails while they still run.

![A board grouped by epic: each epic's band shows its progress, Keep going and Run ready, above columns of cards with priority, kind, readiness and the deck task on each](../docs/images/board-grouped.png)

![A task page ready for review: its status, the Accept, Send back and Reject buttons, and the reviewer's two findings, each with a file and line](../docs/images/task-page.png)

## Agents

FinkyDeck gives agents one of two roles:

| Role | Agent | |
|---|---|---|
| Worker | Claude Code or the Copilot CLI | Does the task in its worktree |
| Reviewer | Codex, Claude Code or the Copilot CLI | Optional. Reads each finished change and returns findings; a finding that needs it sends the work back for a revision. Turn it off per project with an empty `reviewer.agent` |

The deck starts without any agent installed. A task that needs one waits, naming the command that
installs it.

## Requirements

- macOS or Windows, with desktop VS Code 1.90 or later.
- Python 3.11 or later: `brew install python@3.12` on macOS, whose own `python3` is too old, or
  `winget install Python.Python.3.12` on Windows. The extension carries the deck and runs it with the first Python 3.11 or newer it finds.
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

## Commands

| Command | What it does |
|---|---|
| **Start the deck**, **Stop the deck**, **Restart the deck** | Run the deck in the background. Stop asks first if it would cut a test run or review short. On Windows, while VS Code is open, a deck that ends without a Stop is started again, at most three times in ten minutes |
| **Force stop the deck (by its pid)** | End a deck that no longer answers |
| **Pause new work**, **Resume queue** | Stop or restart taking queued work; running work goes on |
| **New task**, **New deck task from selection** | Queue research, development, a decision, a spec or a command |
| **Open board**, **Pick board…** | Open a GitHub Project board in an editor tab |
| **Open task**, **Attach in terminal** | Open a task's page, or answer its session in a terminal |
| **Accept: open pull request**, **Merge pull request** | Ship a task you have reviewed |
| **Send back for another round** | Ask for changes to ready work. You can leave the note blank if there are failed tests or findings to pass on |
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
| `max_parallel` (deck) | `3` | Sessions, test runs and reviews at once |
| `stop_at_percent` (deck) | `75` | No new work once a usage window is this full |
| `test`, `reviewer.agent` (project) | empty, the deck's | The project's test command, and the agent that reviews its work; an empty agent is no review |

Every setting is described in [docs/settings.md](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/settings.md).

## Troubleshooting

| What you see | What to do |
|---|---|
| *The deck needs Python 3.11 or newer, and none was found* | Install one (`brew install python@3.12` on macOS, `winget install Python.Python.3.12` on Windows), or set `finkydeck.python` to one |
| *Something holds http://127.0.0.1:8770 but does not answer as the deck* | Another program has the port: stop it, or set `port` in `config.toml` and `finkydeck.url` to match. If it is a deck that hangs, run **Force stop the deck (by its pid)** |
| *The deck did not answer within 15 seconds (finkydeck.startTimeoutSeconds)* | Press **Show log** on the notice. A slow Mac may need a larger `finkydeck.startTimeoutSeconds` |
| *The deck did not start: …* | The reason follows it; **FinkyDeck: Show the deck's log** shows more |
| **Setup** in the sidebar, or *Deck setup: …* | Press the button beside each item, or run the command it shows, then **FinkyDeck: Check setup**. An item whose fix needs the deck, such as **Sign in to GitHub**, offers **Start the deck** first while it is stopped |
| **No GitHub App yet** under **Setup** | Press **Create GitHub App**, name an organization or leave it empty for your account, and press **Create** on the GitHub page it opens. The page it comes back to links to the App's settings, where you tick **Enable Device Flow**, and to its install page; **Sign in to GitHub** follows |
| **Not signed in to GitHub** under **Setup**, or a row about the GitHub App | Press **Sign in to GitHub**, enter the code it shows on the page it opens, and the deck signs in by itself. Each row about the App names its fix and opens the GitHub page for it; **Check GitHub access** in the deck's menu checks again |
| *… is a personal account* under **Setup** | Optional: the board is made of the repository's issues. To use the account's own GitHub Projects board, press **Use its Projects board**, then sign in with an OAuth App of your own or paste a classic token. See [the board](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/board.md#a-personal-accounts-own-projects-board) |
| A task held because Claude Code does not trust a folder, or a repository lacks the deck's labels | Press **Trust folder** (accept Claude Code's prompt in the terminal it opens) or **Create labels** under **Setup**, then **Retry** on the task |
| `git`, `claude` or another agent missing from the deck's `PATH` | Install it (for `git`, `xcode-select --install` on macOS, `winget install Git.Git` on Windows). If a terminal finds it, on macOS add its folder to `finkydeck.path`, then Restart the deck. If `python3 -m deck install` started the deck, install it again from that terminal instead, as [the LaunchAgent's PATH](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/settings.md#the-launchagents-path) shows. On Windows quit VS Code, open it again and Restart the deck |
| The sidebar stays on *FinkyDeck is not running* | Press **Start the deck**. If you run the deck from a terminal, check that `finkydeck.url` names its `port` |

**FinkyDeck: Show the deck's log** opens `deck.log` from the deck's home (`~/.finkydeck`), redacted. From a
terminal, `python3 -m deck doctor` (`py -m deck doctor` on Windows) checks the deck's needs and prints the fix
for each.

## Privacy and security

- The deck runs on your Mac and listens on `127.0.0.1` only. The extension signs in to it with a token it
  keeps in VS Code's SecretStorage; the deck keeps only the token's hash. It sends the token only to a
  `finkydeck.url` on this machine (`127.0.0.1`, `[::1]` or `localhost`, with a port) and refuses any other.
- The extension runs only in a local window that you trust. In a remote window (SSH, WSL, a container,
  Codespaces) it shows one message and starts nothing; in Restricted Mode or a virtual workspace it stays off.
- FinkyDeck sends no telemetry. It talks to GitHub as the user you signed in with its GitHub App (and, if you set one up, with your token for a personal account's Projects board), and the agents talk to their own
  services with their own sign-ins. [What FinkyDeck sends where](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/privacy.md) lists it all.
- Secrets in logs, reports and test output are redacted before they are written or shown.
- Tests run in a macOS sandbox that reaches only this machine's network (loopback) and cannot read your
  credential folders. Windows has no test sandbox in this release, so there the deck runs no `test` or `prepare` command: a task of a project that sets one is held before it starts, and `doctor` names the project. A project's `prepare` command runs before them with the network open
  ([Projects](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/settings.md#projects)).

Read [SECURITY.md](https://github.com/finkyagents/finkydeck-vscode/blob/main/SECURITY.md) before you
run agents on a repository, and to report a vulnerability.

## More

- [All the guides](https://github.com/finkyagents/finkydeck-vscode/tree/main/docs)
- [The board](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/board.md)
- [Public code, private issues](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/public-private.md)
- [The deck's API and command line](https://github.com/finkyagents/finkydeck-vscode/blob/main/docs/api.md)

Licensed under Apache-2.0.
