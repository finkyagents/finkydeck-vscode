# FinkyDeck

FinkyDeck runs coding agents on the issues of a GitHub Project board, from VS Code. Each task gets its
own git worktree and branch, so several run while you keep working on yours. A worker agent does the
task, the project's tests check it, an optional reviewer agent reads it, and the result waits for you:
you decide whether it becomes a pull request, and when it merges.

**Status:** macOS and Windows (public preview). Linux and WSL are not supported.

<!-- SCREENSHOT overview: the sidebar beside the board grouped by epic, dark theme, made-up data -->

## What is in this repository

- **The deck** (`deck/`): a small Python process on your machine, standard library only. It keeps a queue of
  tasks, runs the agents, runs each project's tests in a sandbox, and serves a JSON API on `127.0.0.1`.
  It keeps running when VS Code is closed.
- **The VS Code extension** (`vscode/`): the sidebar, the board, the task pages, the New task form and
  the Settings tab, as webviews that talk only to the extension, which talks to the deck.

To use FinkyDeck, install the extension, which carries the deck: [Get started](docs/getting-started.md) goes from the
Marketplace to a first task. To build it from this repository, see
[CONTRIBUTING.md](CONTRIBUTING.md#working-on-the-deck).

## Agents

FinkyDeck gives agents roles, not a fixed command line:

| Role | Agent | What it does |
|---|---|---|
| Worker | Claude Code or the Copilot CLI | Does the task in its own worktree |
| Reviewer | Codex, Claude Code or the Copilot CLI, optional | Reads each finished change and returns findings; serious ones send the work back for a revision |

The deck starts without any agent installed. A task that needs one waits, held with the command that installs it.
Turn the reviewer off with an empty `reviewer.agent`. [Roles](docs/settings.md#roles) has the defaults, the versions
and what each agent may do; [Which model and effort runs](docs/settings.md#which-model-and-effort-runs) has how to choose
what it runs on.

## How a task moves

```text
issue or prompt ─▶ Queued ─▶ Working ─▶ Linting ─▶ Running tests ─▶ Reviewing ─▶ Ready for you ─▶ PR open ─▶ Merged
                              (worker)   (sandbox)   (sandbox)        (reviewer)   (you: Accept)     (you: Merge)
```

Linting, tests and review run where the project sets them. A failure or a serious finding goes back to the worker, for a
set number of rounds; then the work comes to you as it is. You accept it, send it back with a note or reject it, and the
deck never answers a session for you.

- [Each state, and what you can do in it](docs/workflows.md#how-a-task-moves)
- [When work goes back, and how often](docs/workflows.md#revision-rounds)
- [Worktrees and branches](docs/workflows.md#worktrees-and-branches), and what a merge or a reject removes
- [Failing checks and conflicts on an open pull request](docs/workflows.md#once-the-pull-request-is-open)

## Requirements

- macOS or Windows, desktop VS Code 1.90 or later, Python 3.11 or later, and Git.
- A git checkout of each project, with its remote on GitHub, and a GitHub App of your own, which **Setup** in the
  sidebar creates. The deck does not need the GitHub CLI.
- The agents your projects' roles name, installed and signed in: Claude Code or the Copilot CLI to do the work.

[Before you start](docs/getting-started.md#before-you-start) has the commands that install each, and
[What GitHub access each thing needs](docs/getting-started.md#what-github-access-each-thing-needs) the App's permissions
and yours.

## Try the deck

The extension starts the deck for you. To run it from a checkout of this repository instead, follow
[Working on the deck](CONTRIBUTING.md#working-on-the-deck). [The command line](docs/api.md#the-command-line) lists every
command, and [the API](docs/api.md) every call.

<!-- SCREENSHOT task-page: a task ready for review, with its findings and diff, dark theme, made-up data -->

## The board

Open a GitHub Project as an editor tab: columns are its Status options, and each card shows its
priority, kind, size, assignees, pull request and the deck task on it. Run a card as research,
development or a decision, move cards, set priorities and add issues without leaving VS Code. **Run
ready** queues an epic's unblocked tickets, up to 50 at a press, and **Keep going** keeps starting them
as merges unblock more. [The board](docs/board.md) has the details.

A personal account's board is made of its repository's issues, with labels for its columns. Its own Projects boards
need [a sign-in of their own](docs/board.md#a-personal-accounts-own-projects-board).

## Public code, private issues

A project can keep its code public and its issues in a private repository. The deck then leaves the
private issue's number and title out of the branch, commits and pull request it writes, and scans every
commit, path, added line and pull-request text against a deny list before it pushes. The deny list
catches only what its patterns match, so read the change before you accept it. See
[docs/public-private.md](docs/public-private.md).

## What FinkyDeck sends where

FinkyDeck sends no telemetry: no usage data, crash report or update check goes to us or anyone else. What
leaves your machine goes to GitHub, to an agent's own service, or to an address GitHub or your own setup
names: the host GitHub redirects an Actions log to, and a project's git remote when it is not on GitHub.

| From | To | What |
|---|---|---|
| The extension | The deck on this machine: `127.0.0.1`, `[::1]` or `localhost` | Its API calls, with its sign-in token. A GitHub link you click opens in your browser, at `github.com`. |
| The deck | `api.github.com` | With your GitHub sign-in or an installation token: the issues, board, pull requests, checks, labels and comments of the projects you add. With the sign-in or classic token you give for a personal account's Projects boards: those boards' reads and writes, and that token's own scopes. A JWT signed with the App's private key, which stays on this machine, mints each installation token. When you create the App, the one-time code GitHub hands back goes with no sign-in, and collects the App's id and key. |
| The deck | The host GitHub redirects an Actions log to | A request for a failed job's log, at the short-lived signed address GitHub gives, without the token. |
| The deck | `github.com` | The device-flow sign-in and its refresh, and git's fetches and pushes to a project's HTTPS remote on GitHub, with that token. |
| git, as you set it up | A project's SSH remote, or one not on GitHub | git's fetches and the branch Accept pushes, with your own git credentials. A push address not on GitHub must be the one the deck first read for that checkout and remote in this run: at its start, or when you add the project. |
| Your browser | `github.com` | **Create the App**: a deck page at `127.0.0.1` has your browser send the App's manifest to GitHub. |
| The worker and reviewer | Their own services | Claude Code, Codex and Copilot CLI run as you, with their own sign-ins: the brief, the issue and what they read in the worktree go to Anthropic, OpenAI or GitHub under each agent's own settings. That includes the end of each failed job's log, which **Fix checks** puts in its brief, and for Claude Code the files it reads in a project's `add_dirs` folders. |
| You, running doctor's fix for a missing Codex on Windows, or an old one its installer put there | `chatgpt.com` | The download of Codex's own installer. The deck only names that command; it never runs it. |
| A project's `prepare` command | What it reaches | It runs with the network open. The tests reach only this machine. |

The extension's `.vsix` carries no npm package, and the deck runs on Python's standard library alone.

## Safety

- The deck listens on `127.0.0.1` only, and every API call needs a token. The extension keeps its token
  in VS Code's SecretStorage; the deck keeps only its hash.
- Tests run in a macOS sandbox: writes only in the worktree, network only to this machine, and your
  credential folders unreadable. Windows has no test sandbox in this release:
  [what each system runs](docs/getting-started.md#what-each-system-runs) says what the deck holds or skips there.
- Known secret shapes are redacted from the deck's log, task records, reports and test output. Board
  content and the files a diff shows keep their original text.
- The worker runs as you. Run only issues you have read.

[SECURITY.md](SECURITY.md) has the details, and how to report a vulnerability.

## Documentation

Start at [docs/index.md](docs/index.md), which has a path for new users and links every guide.

| Document | What it covers |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | Installing the extension, connecting GitHub, a first task, and common fixes |
| [docs/first-task.md](docs/first-task.md) | A walkthrough of one development task, from its prompt to a diff you have read |
| [docs/settings.md](docs/settings.md) | Every deck setting in `config.toml`, which model and effort runs, and the extension's settings |
| [docs/board.md](docs/board.md) | The board: cards, filters, Run ready, Keep going, and how it stays in sync |
| [docs/api.md](docs/api.md) | The deck's JSON API and command line |
| [docs/workflows.md](docs/workflows.md) | How a task moves, from the queue to its merge, and what a project's own stage skill is given and must do |
| [docs/public-private.md](docs/public-private.md) | Repository layouts, running private issues in public code, and the deny list |
| [vscode/README.md](vscode/README.md) | The extension: getting started, commands, privacy |
| [SECURITY.md](SECURITY.md) | What FinkyDeck trusts, the sandbox, secrets, and reporting |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Running the deck from a checkout, the gate, how changes are made, screenshots, and the DCO |

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
