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
| Worker | Claude Code, or the Copilot CLI | Does the task in its worktree: Claude in a background session you can attach to, Copilot one `copilot -p` turn at a time, its session yours to attach to between turns |
| Reviewer | Codex, Claude Code or the Copilot CLI, optional | Reads each finished change and returns findings; serious ones send the work back for a revision |

The deck starts without any agent installed. A task that needs one waits, held with the command that
installs it, and **Retry** picks it up once it is there. Turn the reviewer off for a project with
`review = false`.

## How a task moves

```text
issue or prompt ─▶ Queued ─▶ Working ─▶ Linting ─▶ Running tests ─▶ Reviewing ─▶ Ready for you ─▶ PR open ─▶ Merged
                              (worker)   (sandbox)   (sandbox)        (reviewer)   (you: Accept)     (you: Merge)
```

| State | What is happening | What you can do |
|---|---|---|
| Queued | Waiting for a free slot and room in the usage windows | Reject |
| Working | The worker works in the task's own worktree | Attach when it asks something; Reject |
| Linting | A dev task's project sets `lint`: that command runs in the worktree, in the same sandbox as the tests. A failure goes back to the worker and, past `lint_rounds`, comes to you as Ready, neither tested nor reviewed; where the system has no sandbox, the run is skipped | Reject |
| Running tests | The project's `test` command runs in the worktree, in a sandbox | Reject |
| Reviewing | The reviewer reads the change and the test result | Reject |
| Ready for you | Report, findings and diff are on the task page | **Accept** opens a pull request, **Send back** asks for another round, **Reject** drops the task |
| PR open | The pull request's checks, and whether it conflicts with its base | **Merge**; **Resolve** a conflict; **Fix checks** |
| Held | Something needs a person; the reason is shown | Retry or Reject |

A failed lint run skips the tests and the review and goes back to the worker with the end of its output, up to
`lint_rounds` times for a task; such a round uses up none of the `review_rounds`.
Failing tests skip the review and go back to the worker with the end of their output. Findings at or above
`revise_on` go back too. After `review_rounds` rounds, or at a failed lint run past its cap, the work comes to you as it is. **Send back** gives
the worker your note and any failed lint run, tests or findings from this round. The next round comes straight
back to you. You can send it back again. Reject removes the worktree and keeps the branch, so nothing
committed is lost.

After a merge, the deck removes temporary files from finished Claude Code jobs for that task,
including earlier rounds. It keeps job records and transcripts and skips jobs that still have work
in progress or queued. Save anything you want to keep outside the job's temporary folder before merging.

While a pull request's checks run, the deck reads them each minute, and otherwise every five minutes. When
they fail on a head commit it has not tried before, and the task's branch is on that commit, it starts
**Fix checks** itself, up to `fix_checks_rounds` rounds a pull request; after that the button is yours.
Fix checks downloads the end of each failed GitHub Actions job's log and gives it to the session in its
brief, so the session needs no GitHub sign-in of its own.

The deck never answers a session for you. When a session asks a question, its card moves to **Needs
you**, and **Attach** opens a terminal on that session.

## Requirements

- macOS or Windows, with Python 3.11 or later: `brew install python@3.12` on macOS, whose own `python3` is
  older, or `winget install Python.Python.3.12` on Windows.
- Git, and your account's own GitHub App, installed on each project's repository, that the deck signs in
  with: **Setup** in the sidebar creates it and signs in, as do `python3 -m deck app create` and
  `python3 -m deck signin` (on Windows, `py -m deck app create` and `py -m deck signin`). The deck does not
  need the GitHub CLI.
- The agents a project's roles name, installed and signed in: Claude Code works and Codex reviews unless
  you choose others. The deck starts without them; a task whose next step needs one that is missing or
  signed out is held, naming the command that fixes it, and **Retry** runs it once that is done. The deck
  reads usage limits only for the agents your projects name.
- For the extension: desktop VS Code 1.90 or later.
- A git checkout of each project you want to work on, with its remote on GitHub.

The deck needs no Python packages. `python3 -m deck doctor` (`py -m deck doctor` on Windows) checks all of
the above and prints the command that fixes each missing item.

## Try the deck

From a checkout of this repository (on Windows, write `py` for `python3`):

```sh
python3 -m deck init                          # writes ~/.finkydeck/config.toml, with roles for the agents found
python3 -m deck add-project ~/projects/widget # a git checkout with a GitHub remote
python3 -m deck app create                    # create your account's GitHub App (--org ORG for an organization's)
python3 -m deck signin                        # sign in to GitHub with it, once Enable Device Flow is ticked
python3 -m deck doctor                        # what is still missing, and how to fix it
python3 -m deck serve                         # the API and the task loop, in this terminal
```

Then, in another terminal, queue a task and watch it:

```sh
python3 -m deck add widget dev "Add a test for parse_date" "Add a unit test for parse_date's error path."
python3 -m deck list
```

`python3 -m deck install` starts the deck at login instead, as a LaunchAgent. Windows has no launchd, and
there `deck install` is refused: the extension starts the deck, and while VS Code is open it starts the deck
again when it ends without a Stop, at most three times in ten minutes.
[docs/api.md](docs/api.md) lists every command and API call, and shows how to call the API with a token
of your own.

<!-- SCREENSHOT task-page: a task ready for review, with its findings and diff, dark theme, made-up data -->

## The board

Open a GitHub Project as an editor tab: columns are its Status options, and each card shows its
priority, kind, size, assignees, pull request and the deck task on it. Run a card as research,
development or a decision, move cards, set priorities and add issues without leaving VS Code. **Run
ready** queues an epic's unblocked tickets, up to 50 at a press, and **Keep going** keeps starting them
as merges unblock more. A GitHub App cannot reach a Projects board that a personal account owns, so for a
repository of a personal account the board is made of its issues, with labels for its columns. To use that
account's own Projects boards as well, sign in for them with an OAuth App of your own, or paste a classic token. See
[docs/board.md](docs/board.md#a-personal-accounts-own-projects-board).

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
  credential folders unreadable. Windows has no test sandbox in this release, so there the deck runs no `test` or `prepare` command: a task of a project that sets one is held before it starts, and `doctor` names the project.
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
| [docs/settings.md](docs/settings.md) | Every deck setting in `config.toml`, and the extension's settings |
| [docs/board.md](docs/board.md) | The board: cards, filters, Run ready, Keep going, and how it stays in sync |
| [docs/api.md](docs/api.md) | The deck's JSON API and command line |
| [docs/workflows.md](docs/workflows.md) | What a project's own stage skill is given and must do, and how to check a folder of them |
| [docs/public-private.md](docs/public-private.md) | Repository layouts, running private issues in public code, and the deny list |
| [vscode/README.md](vscode/README.md) | The extension: getting started, commands, privacy |
| [SECURITY.md](SECURITY.md) | What FinkyDeck trusts, the sandbox, secrets, and reporting |
| [CONTRIBUTING.md](CONTRIBUTING.md) | The gate, how changes are made, screenshots, and the DCO |

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
