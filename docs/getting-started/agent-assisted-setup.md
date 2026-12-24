# Set up with an agent's help

Have a coding agent read your project, work out FinkyDeck's settings for it and show you the change before it makes
any. You paste one prompt. The agent looks first, asks what it cannot find, and writes only what you agree to. To do
the same by hand, follow [Get started](../getting-started.md).

## Before you start

- **Do steps 1 and 2 of [Get started](../getting-started.md#1-install-the-extension) first**: install the extension
  and press **Start the deck**. The first start writes `~/.finkydeck/config.toml`, the file this setup adds to.
- **Use a checkout whose code you trust.** The agent reads the repository's own instructions, and your later tasks run
  its code as you.
- **Start the agent in a mode that cannot write.** A prompt asks; only the mode enforces. In your project's folder, run
  `claude --permission-mode plan`, `copilot --plan` or `codex --sandbox read-only`. Leave that mode only once you have
  agreed to the change. Where the mode has no network, as in Codex's sandbox, allow the reading of the guides or give the
  agent the files.
- **Know what it costs and sends.** This session counts against that agent's plan, and what it reads, your settings
  file included, goes to its service. The prompt has it start no other agent.

## The prompt

```text
Help me set up FinkyDeck, a VS Code extension that runs coding agents, for the project in this folder. I trust this
checkout. Work in two parts, and stop after the first. Where the docs do not answer something, say so; do not guess.

PART 1: LOOK, AND CHANGE NOTHING
Only read. Do not run this repository's scripts, tests or installs, FinkyDeck's own commands, or another agent.
1. Version: `code --list-extensions --show-versions` lists finkyagents.finkydeck@<version>. If `code` is not found, ask
   me what the Extensions view says. Ask whether it is a development build: that has a release's number, so read the docs
   in the checkout it was built from instead.
2. Docs: read docs/settings.md, docs/public-private.md and config.example.toml of that version, not of main, at
   https://github.com/finkyagents/finkydeck-vscode/tree/v<version>. If you cannot, stop and tell me. Propose only
   settings that its config.example.toml has.
3. Settings: read config.toml in FinkyDeck's home, ~/.finkydeck unless I name another. Open no other file there. If it
   is not there, stop: I have to press Start the deck first.
4. Agents: see which of claude, copilot and codex are installed, with --version. Leave their sign-ins to Check setup.
5. Project: from its instructions, README, build files and CI workflows, find the base branch and the test and lint
   commands. A remote's URL can hold a token, so never print one or .git/config. List the remotes on GitHub with
   git remote -v | sed -nE 's#^([^[:space:]]+)[[:space:]].*github\.com[:/]([A-Za-z0-9._-]+/[A-Za-z0-9._-]+) \((fetch|push)\)$#\1 \2 \3#p'

Assume one project: this checkout, with its issues in the same repository. Ask me only what you could not find:
- Are the issues in another repository? If so, do I want its research run in a checkout of it, as a second project, and
  where is that checkout? Do I have a deny list for this project? Accept refuses public code without one.
- Which agent works, and which one reviews, or none? Each review uses that agent's plan. If config.toml says, confirm it.
- If several checkouts, remotes or base branches fit, which one?

Then show me:
- The smallest diff to config.toml. Keep every setting and comment it has. Add `path`, and only settings that differ from
  defaults. If there are no tests, leave `test` out and say so.
- Any other file it needs, such as the deny list, and any skill of mine a kind of task needs.
- For each kind of task: the checkout it changes and the repository its pull request opens in.
- What the permission mode lets the worker do, and the agent and model of each role, with the setting each comes from.
  Name the deck-wide settings already there that this project will take on.
- Which steps are commands of the extension, and which need a source checkout of FinkyDeck. Assume I have none.
- How to back up, reload, check and undo.

PART 2: ONLY AFTER I SAY YES TO THAT DIFF
Copy config.toml to config.toml.before-setup beside it, or to a numbered name if that is taken. Then make exactly that
change, by editing the file. Ask me again, each time, before you change trust or a permission mode, run a command of this
repository, start an agent or a task, or write any other file.
Leave to me: sign-ins, device codes, trust prompts, the GitHub App and labels. Tell me which button to press. Never ask
for, read or print a token, key or password. Do not commit my settings, push, or post anything anywhere.
Have me run FinkyDeck: Check setup, then FinkyDeck: Restart the deck, and tell you what the check says. End with a
summary: version, docs read, settings added, what passed, what to fix, what was not checked, how to undo. In it, put
placeholders for home paths, accounts, private repositories and ids.
```

The remotes' filter prints nothing for a URL it does not know, so a remote on another host is missing from its list and is
a question for you. PowerShell has no `sed`: there, read the remotes yourself and tell the agent their `owner/name`.

## What the plan must tell you

Say yes only once the plan has answered these. Each has a short answer here and its rules in the linked guide.

- **Where each task runs.** Never in your own working copy: each task has a git worktree of its own, under
  `~/.finkydeck/tasks/`, on a branch from the project's `base`. The *project* decides which repository that is, and the
  pull request opens in the repository of its `remote`. With private issues,
  [the kind of task decides the project](../public-private.md#where-each-run-goes).
- **What it may do.** The worker runs as you, under the project's `permission_mode`: `auto` unless you set another. The
  mode, commands and folders are per project, and a new project takes none of them from another. The exception is
  [`pass_env`](../settings.md#projects): Claude Code sessions get the variables every project names. Refuse a plan that
  sets `bypassPermissions` when you did not ask for it.
- **Which agent and model.** A role a project does not set is the deck's, model included. A project that names another
  agent for a role does not take the deck's model for it. The model you run this setup on has no say.
  [Roles](../settings.md#roles) has the rules, and [models for each kind of task](../settings.md#workflows-models-and-effort).
- **What you decide.** Issues in another repository, a private planning checkout, a reviewer or none, and which remote or
  base branch when more than one fits. An agent that picks one of these without asking has guessed.
- **What you already set.** Your deck's own settings reach the new project too: its roles and models, its limits, and a
  `[board_status]` for every board, whose columns the new project's board must have.

## With the extension alone, or a source checkout

The extension carries the deck but gives you no `deck` command. The last column works only in
[a checkout of FinkyDeck's source](../getting-started.md#make-a-development-build), with Python 3.11 or later, and you
need none of it. On Windows, write `py` for `python3`.

| To | With the extension alone | In a source checkout |
|---|---|---|
| Add the project | **FinkyDeck: Add workspace folder as project** | `python3 -m deck add-project ~/projects/widget --name widget` |
| Set one setting | **FinkyDeck: Settings**, or edit `config.toml` | `python3 -m deck config set '{"scope": "project", "project": "widget", "key": "test", "value": "make test"}'` |
| Read the settings and their problems | **FinkyDeck: Settings** | `python3 -m deck config get` |
| Check | **FinkyDeck: Check setup** | `python3 -m deck doctor --no-access` |
| Create the labels | **Create labels** under **Setup** | `python3 -m deck labels widget` |
| Remove the project | **FinkyDeck: Settings**, **Remove** | `python3 -m deck config remove-project widget` |

The check is not as passive as a file read: it runs each agent's version and sign-in commands, and asks GitHub for the
labels with the deck's sign-in. That is why the prompt leaves it to you.

## Make the change

### Back up

In a terminal, unless the agent did it. Pick another name if that one is taken:

```sh
cp -p ~/.finkydeck/config.toml ~/.finkydeck/config.toml.before-setup
```

In PowerShell: `Copy-Item ~\.finkydeck\config.toml ~\.finkydeck\config.toml.before-setup`.

The deck's own `config.toml.bak` is not enough. It holds only the file before the last saved setting, adding a project
does not write it, and saving a setting drops the comments you wrote by hand.

### Check, then reload

After an edit by hand, run **FinkyDeck: Check setup** first. It reads the file itself, so a mistake shows while the
running deck still has its old settings. Then run **FinkyDeck: Restart the deck**, which asks before it cuts a test run
or a review short. The Settings tab and **FinkyDeck: Add workspace folder as project** reload a running deck themselves.

### Check

**Setup** in the sidebar lists what to fix, each with its button. In a source checkout, `doctor` prints the same checks,
those that pass too. For the [one-repository example](#one-repository), before you create the GitHub App:

```text
ok   Settings in ~/.finkydeck/config.toml
WARN Signed in to GitHub with the App - create the GitHub App first
ok   Project widget: ~/projects/widget on GitHub
FIX  Claude Code does not trust ~/projects/widget yet, so a session there would stop at its trust prompt. - cd ~/projects/widget && claude
FIX  The deck could not read octo-org/widget's labels, so it cannot tell whether octo-org/widget has those it sets on issues. - python3 -m deck signin
```

`ok` passed. `WARN` is a step or a risk that does not fail the check: here, you are *not* signed in yet. The first `FIX`
is a failure. The second is a check that **could not run**: it says nothing about the labels until you sign in and check
again. The buttons are **Create GitHub App**, **Trust folder** and **Sign in to GitHub**, and each is yours to press.

### What the check leaves out

"Everything the deck needs is in place" covers what was looked at. Count these as not checked, never as passed:

| Not checked | When | How to find out |
|---|---|---|
| Every project | `config.toml` cannot be loaded | Fix what the row names, and check again |
| Trust, labels and skills of a project | Its checkout is not there. Labels also when it has no GitHub repository to read them from | Correct `path` or `remote`, and check again |
| What the GitHub App reaches | You are not signed in, or the deck is stopped | Sign in, then **FinkyDeck: Check GitHub access** |
| The App on the code repository | Its issues are in another repository | Look at the App's installation on GitHub |
| Claude Code's trust | Another agent than Claude Code is the worker, or Claude Code's record cannot be read, which shows as passed | The first task says so |
| Skills under `workflows` | The worker is the Copilot CLI | The first task's report |
| That `test`, `lint` and `prepare` work, model names, the rules `add_dirs` needs, the deny list | Always. On Windows the check does fail on a `test` or `prepare` | A small first task, then Accept |

### Undo

1. Finish or reject the new project's tasks. A task whose project is gone cannot go on.
2. Copy `config.toml.before-setup` back over `config.toml`, the paths of [the backup](#back-up) the other way round. If
   you created the GitHub App or changed other settings since, take out only the diff's lines instead: the App's ids are
   in `config.toml` too, and an older copy does not have them.
3. Run **FinkyDeck: Check setup**, then **FinkyDeck: Restart the deck**.

This undoes the settings alone. Labels, the GitHub App and its installation stay on GitHub until you delete them there,
**FinkyDeck: Sign out of GitHub** drops the sign-in, and Claude Code keeps its trust in the folder.

## Examples

Made-up repositories of `octo-org`, with no accounts behind them. Each diff shows every line that sets something and
leaves out the commented defaults.

### One repository

*Nothing to ask: one checkout, one remote, a `make test` in its CI, and Claude Code and Codex installed.*

```diff
 worker.agent = "claude"
 reviewer.agent = "codex"
+
+[projects.widget]
+path = "~/projects/widget"
+test = "make test"
```

| Task | Changes a worktree of | Pull request in |
|---|---|---|
| Development, research | `~/projects/widget` | `octo-org/widget` |

On Windows, leave `test` out: [there is no sandbox to run it in](../getting-started.md#what-each-system-runs).

### Public code with private issues

*You answered: the issues are in `octo-org/widget-planning`, and research should run there.* With no to the second, the
last block goes, and research cards do not run. Decision and spec cards also need
[a skill of yours](../public-private.md#public-code-with-a-private-planning-repository).

```diff
 worker.agent = "claude"
 reviewer.agent = "codex"
+
+[projects.widget]
+path = "~/projects/widget"
+issues_repo = "octo-org/widget-planning"
+test = "make test"
+
+[projects.widget-planning]
+path = "~/projects/widget-planning"
```

| Task | Changes a worktree of | Pull request in |
|---|---|---|
| Development | `~/projects/widget` | `octo-org/widget` |
| Research | `~/projects/widget-planning` | `octo-org/widget-planning` |

The code project now counts as public, so Accept refuses until there is [a deny list](../public-private.md#the-deny-list).
Write that file yourself: it is a list of your private names.

### A configuration you already have

*You answered: no review for this project. No test command was found, so none is set.*

```diff
 max_parallel = 2
 worker.agent = "claude"
 worker.model = "opus"
 reviewer.agent = "codex"

 [projects.api]
 path = "~/projects/api"
 base = "origin/develop"
 permission_mode = "acceptEdits"
 test = "make check"
+
+[projects.widget]
+path = "~/projects/widget"
+reviewer.agent = ""

 [board_status]
 merged = "Shipped"
```

`widget` works on `opus`, the deck's `worker.model`. It does not take `acceptEdits`, `origin/develop` or `make check`,
which are `api`'s own: its mode is `auto` and its base `origin/main`. `api` stays as it was. A merged card of `widget`
moves to **Shipped** as well, so its board needs that column.

## The closing summary

It should be safe to paste into an issue or a chat. Read it before you do:

```text
FinkyDeck <version> (Marketplace), with the docs of tag v<version>
Added: one project, with path, issues_repo and test. Kept: every earlier setting
Runs: development in <code checkout>, pull requests in <code repository>. Review: Codex
Passed: settings file, git checkout, GitHub remote
To fix, by you: Trust folder, Create GitHub App, Sign in to GitHub
Not checked: labels and the App's access (not signed in), the test command, the deny list
Undo: copy config.toml.before-setup back, Check setup, Restart the deck
```

Then [run a first task](../getting-started.md#6-run-a-first-task) yourself. It uses your agents' plans, so it is no part
of the setup.
