# Get started

Install FinkyDeck in VS Code, add a project, connect GitHub and queue a first task. You need no checkout of
FinkyDeck and no command line of its own: the extension carries the deck.

This page describes the version it is published with; on the `main` branch, that is the next release. The Marketplace
may still have an older one, and some steps then need a development build:
[what release 0.4.0 does not have](#what-release-040-does-not-have) lists them.

## Before you start

- **Desktop VS Code** 1.90 or later, on macOS or Windows, in a local window. Linux and WSL
  are not supported, and in a remote window (SSH, a container, Codespaces) the extension starts nothing.
- **Python 3.11 or later**: `brew install python@3.12` on macOS, whose own `python3` is older, or
  `winget install Python.Python.3.12` on Windows.
- **Git**: `xcode-select --install` on macOS, or `winget install Git.Git` on Windows.
- **A checkout of your project** on this machine, whose `origin` remote is on GitHub. Tasks start from
  `origin/main` unless you set the project's `base` to another branch.
- **An agent, installed and signed in.** Claude Code or the Copilot CLI does the work, so you need one of them:
  `claude auth login` signs Claude Code in. Codex can only review, and is optional: `codex login` signs it in.
  [Roles](settings.md#roles) has how to choose them, how to sign the Copilot CLI in and the versions the deck needs.
  With no model set, a worker runs on its agent's own default, and a reviewer on the worker's agent takes the worker's model: [Which model and effort runs](settings.md#which-model-and-effort-runs).

Open only a checkout whose code you trust: agents work in it as you. Read
[what FinkyDeck trusts](https://github.com/finkyagents/finkydeck-vscode/blob/v0.4.0/SECURITY.md#what-finkydeck-trusts)
first.

### What each system runs

macOS has a sandbox for a project's commands. Windows has none, and the deck runs no such command without one.

| Project setting | macOS | Windows |
|---|---|---|
| `test` | Runs in the sandbox, after the work | A task is held before it starts, until you clear the setting |
| `prepare` | Runs before `lint` and before `test`, with the network open | A task is held before it starts, until you clear the setting |
| `lint` | Runs in the sandbox, before the tests | The run is skipped, and the page says so. The worker is told to run it itself |

So on Windows leave `test` and `prepare` empty, and let the pull request's checks on GitHub run the tests.

### Which checkout to add

Add the code checkout, unless one of the other rows is your case.

| Your repositories | Add as a project | Layout |
|---|---|---|
| Code and its issues in one repository | That checkout | [One repository](public-private.md#one-repository) |
| Public code, with issues and plans in a private repository | The code checkout, with `issues_repo` set. Add the private checkout too, for research and decisions | [Public code with a private planning repository](public-private.md#public-code-with-a-private-planning-repository) |
| Work that stays in a planning repository | The planning checkout alone | [Planning only](public-private.md#planning-only) |

## 1. Install the extension

Install [FinkyDeck from the Marketplace](https://marketplace.visualstudio.com/items?itemName=finkyagents.finkydeck):
press **Install** there, or search for FinkyDeck in VS Code's Extensions view.

If you cannot reach the Marketplace, download `finkydeck-<version>.vsix` from
[the same version's release](https://github.com/finkyagents/finkydeck-vscode/releases) and run
**Extensions: Install from VSIX...** in VS Code.

## 2. Start the deck

A folder that is new to VS Code may open in Restricted Mode with no question, only a banner at the top of the window.
FinkyDeck is not in the Activity Bar until you trust that folder. If you trust its code, choose **Manage** in the
banner, then **Trust**. If the banner is gone, choose **Restricted Mode** in the Status Bar, then **Trust**.

Open **FinkyDeck** in the Activity Bar and press **Start the deck**. The first start writes
`~/.finkydeck/config.toml`, picks the worker and the reviewer from the agents it finds, and pairs this window with the
deck. The deck keeps running after you close VS Code.

From here the sidebar's **Setup** lists what is still missing, each with its fix.

## 3. Add your project

To have a coding agent propose the project's settings, such as its test command, before anything is written, start with
[the prompt for it](getting-started/agent-assisted-setup.md), not the command below. It also finds a project you already
added.

To add it yourself, open your project's folder in VS Code. If it opens in Restricted Mode, choose **Manage** in the
banner, or **Restricted Mode** in the Status Bar, then **Trust**, as in [step 2](#2-start-the-deck). Then run
**FinkyDeck: Add workspace folder as project** from the Command Palette. Accept the name it offers or type another. A
running deck takes the project at once.

## 4. Connect GitHub

The deck signs in through a GitHub App of your own, which it creates for you. **Setup** shows the two steps left:

![The sidebar's Setup section with two items: No GitHub App yet, with a Create GitHub App button, and Not signed in to GitHub, which waits for the App](images/setup-github-app.png)

1. Press **Create GitHub App**. Name the organization that owns your repositories, or leave it empty for your own
   account. The App is private to the account you make it for, so it can be installed only there. An organization's
   App is made by one of its owners.
2. Your browser opens GitHub's page for a new App, filled in. Confirm it.
3. The page GitHub returns to has two links. Open the App's settings, tick **Enable Device Flow** and save. Then press
   **Install it** and give the App every repository the deck will use: your code, and your private issues
   if they are apart. In an organization you do not own, GitHub sends its owners a request, and you wait for them.
4. Back in VS Code, press **Sign in to GitHub** under **Setup**. Enter the code it shows on the page it opens. The deck
   signs in by itself.

If **Setup** then shows a row about the App, its button opens the GitHub page that fixes it.
[What GitHub access each thing needs](#what-github-access-each-thing-needs) says which rows matter to you.

## 5. Finish Setup

- **Trust folder** opens a terminal running Claude Code in the folder its row names. Accept its trust prompt yourself:
  the deck never does that for you. Claude Code keeps trust for each repository: a trusted folder above your project
  does not cover a clone inside it, and each repository in the project's [`add_dirs`](settings.md#projects) needs its
  own. Press the button for each folder that **Setup** reports as untrusted.
- **Create labels** adds the labels the deck sets on issues to the issues repository, after you confirm the list.

Then run **FinkyDeck: Check setup**. It says when everything is in place. A row marked as optional can stay.

## 6. Run a first task

Press **New task**, choose your project and **Development**, and ask for something small, such as a test for an
existing function. Open the task when it needs you:

- it asks a question: **Attach in terminal** opens its session, where you answer;
- it is ready: read the report, the findings and the diff, then **Accept** to open the pull request, or **Send back**
  with
  a note.

The deck pushes nothing before you accept. The worker runs as you and could push by itself: see
[what this does not cover](public-private.md#what-this-does-not-cover).

To work from issues instead, [open a board](board.md#opening-a-board) and [run a card](board.md#acting-on-a-card).

## What GitHub access each thing needs

The deck acts as you, through the App, so each step needs both the App's permission and your own access.

| To | The App is installed on | You can |
|---|---|---|
| Run a task you typed | The issues repository, whose labels the deck reads before the first task, and the code repository if it is private | Read both, and write to the issues repository once, to create labels |
| Run a card | The issues repository | Write to it: Run assigns the issue and sets its label |
| Accept, which opens a pull request | The code repository | Push a branch. With an SSH remote the push uses your own key |
| Merge | The code repository | Merge there |
| Use an organization's Projects board (optional) | The organization, with the Projects permission. The Issue fields permission only adds Priority | Write to the board |
| Use a personal account's board (optional) | The repository: its issues make the board | Write to the repository |
| Use a personal account's own Projects board (optional) | No App reaches it. [A sign-in of its own](board.md#a-personal-accounts-own-projects-board) does | Give that sign-in the `project` scope, and `repo` only to see private repositories' issues |

You can run tasks and open pull requests with no board at all.

### What the GitHub App asks for

| Permission | Access |
|---|---|
| Contents | Read and write |
| Issues | Read and write |
| Pull requests | Read and write |
| Actions | Read |
| Checks | Read |
| Commit statuses | Read |
| Metadata | Read |
| Organization Projects | Read and write |
| Organization Issue fields | Read |

It asks for no permission to change workflows. When a branch changes a file under `.github/workflows`, you push it
yourself and merge its pull request on GitHub. You also push a new branch that is behind such a change on its base.
[SECURITY.md](https://github.com/finkyagents/finkydeck-vscode/blob/v0.4.0/SECURITY.md#secrets) says where the keys and
tokens are kept.

## When something is missing

Nothing is lost while a task is held. Fix what the reason names, then press **Retry** on the task.

| What you see | What to do |
|---|---|
| FinkyDeck is not in the Activity Bar, its commands are missing, or its sidebar is empty | VS Code opened the folder in Restricted Mode, which it may do with no question. If this is your own project's checkout and you trust its code, choose **Manage** in the banner at the top, or **Restricted Mode** in the Status Bar, then **Trust**. The window must be a local one. Do not trust a task's worktree: use the task page and its diffs instead |
| *The deck needs Python 3.11 or newer, and none was found* | Install one, or set `finkydeck.python` to one you have, then press **Start the deck** |
| *… is not installed* | Run the command shown beside it. If a terminal already finds the agent, on macOS add its folder to `finkydeck.path` and restart the deck; on Windows quit VS Code, open it again and run **FinkyDeck: Restart the deck** |
| *… older than …, the least the deck needs* | Update the agent with the command shown |
| *… is not signed in. Sign in with* | Run that command in a terminal. This is the agent's own sign-in, not GitHub's |
| *Claude Code does not trust … yet* | **Trust folder** under **Setup**, on each row that says so. You see this also when the project is inside a folder you already trust: Claude Code keeps trust for each repository |
| *… lacks the label … that the deck sets on issues* | **Create labels** under **Setup** |
| *Not signed in to GitHub* | **Sign in to GitHub** under **Setup**. If GitHub refuses to give a code, tick Enable Device Flow in the App's settings |
| *you can see no installation of the GitHub App on …* | Install the App, or ask the organization's owner to approve your request |
| *the GitHub App cannot see …* | Add the repository to the App's installation |
| *GitHub App … is not installed on …: install it on that repository* | The same, for the code repository. Accept says it before it pushes anything |
| *… remote is not on github.com* | Point the project's remote at GitHub, or set the project's `remote` to the one that is. After changing an existing remote's URL, run **FinkyDeck: Restart the deck** |
| *base: git cannot read …* | Set the project's `base` to a branch git has fetched, such as `origin/develop` |
| *Windows has no test sandbox, so the deck cannot run its test or prepare command* | Clear `test` and `prepare` in the project's settings |
| *The project's prepare command, …, failed* | Fix what the last lines of its output name, in the command or on your machine, then **Retry**: it runs the checks again, with no session |
| *… runs without a network: packages it needs belong in the project's prepare command* | Move what the `lint` or `test` command downloads to `prepare` in the project's settings, then **Retry**. See [When the environment fails](workflows.md#when-the-environment-fails) |
| *The session finished without changing any file* | Read the task's report and log, and say more in the next task |
| *The branch changes GitHub Actions workflows, which only you push* | Run the `git push` it names, then **Retry** and **Accept** |
| *The branch is behind …, which has since changed GitHub Actions workflows* | The same: run the `git push` it names, then **Retry** and **Accept**. The task changed no workflow, but GitHub takes a new branch without the base's change as one that does |
| *GitHub refused the push over GitHub Actions workflows* | The same `git push`, then **Retry** and **Accept** |
| *Merging this pull request changes GitHub Actions workflows, which only you do* | Merge the pull request on GitHub, at the address it gives, if its last commit is still the one the reason names. The deck sees the merge within five minutes and finishes the task, with no **Retry** |
| *has no deny list* | [Write the project's deny list](public-private.md#the-deny-list) |

**FinkyDeck: Show the deck's log** has the rest. [Settings](settings.md) explains each setting, and
[the extension's page](https://github.com/finkyagents/finkydeck-vscode/blob/v0.4.0/vscode/README.md#troubleshooting)
covers a deck that does not start.

## What release 0.4.0 does not have

Release 0.4.0 is the one the Marketplace offered when this page was written, and it has every step of this page. What
a later change adds to the page is listed here until a release has it. For a change that is not released yet,
[make a development build](#make-a-development-build).

## Make a development build

Skip this if the published release has what you need. A development build is made from a checkout of FinkyDeck's
current source, with Git and Python 3.11 or later:

```sh
git clone https://github.com/finkyagents/finkydeck-vscode
cd finkydeck-vscode
python3.12 -m deck vscode
```

`python3.12` is the Homebrew one on macOS; use whichever Python 3.11 or later you have. On Windows, run
`py -m deck vscode` as the last command.

It builds the extension, with the deck inside it, and installs it with VS Code's `code` command. When `code` is not on
PATH, it names the `.vsix` it wrote: install that file with **Extensions: Install from VSIX...**. Then run
**Developer: Reload Window**. If a deck was already running, also run **FinkyDeck: Restart the deck**. Go on from
[Start the deck](#2-start-the-deck).
