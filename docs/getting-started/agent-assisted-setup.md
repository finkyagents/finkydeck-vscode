# Set up with an agent's help

Have a coding agent read your project, work out FinkyDeck's settings for it and show you the change before it makes
any. You paste one prompt. The agent looks first, asks what it cannot find, and writes only what you agree to. To do
the same by hand, follow [Get started](../getting-started.md).

## Before you start

- **Do steps 1 and 2 of [Get started](../getting-started.md#1-install-the-extension) first**: install the extension
  and press **Start the deck**. The first start writes `~/.finkydeck/config.toml`, the file this setup adds to.
- **Use a checkout whose code you trust.** The agent reads the repository's own instructions, and your later tasks run
  its code as you.
- **Start the agent without hooks or the tools that write.** A prompt asks; only how you start the agent enforces. A
  startup hook can run commands before you agree to anything, whatever tools the model has. Plan mode is not enough:
  Claude Code and Copilot CLI can still write there, plan files for one, and Copilot's can still call connected tools.
  In your project's folder, start one of these:
  - `claude --safe-mode --tools "Read,Glob,Grep,WebFetch" --disallowedTools "mcp__*" --strict-mcp-config`: no hooks or
    plugins of yours or the project's, no shell, no file edits and no MCP tools. Hooks your organization manages still
    run: if you have any, take the manual path below.
  - `copilot --available-tools="view,grep,glob,web_fetch"`: the model sees these tools and no other. Copilot has no
    switch for hooks in one session, so if you, the project or a plugin has any hook, take the manual path below. Look in
    `hooks/` and `settings.json` in Copilot's own folder (`COPILOT_HOME` where that is set, else `~/.copilot`), in the
    project's `.github/hooks/`, `.github/copilot/` and `.claude/settings*.json`, at your installed plugins and at your
    organization's policy. If you cannot check every one of these, take the manual path too.
  - `codex --disable hooks --sandbox read-only --ask-for-approval never`: the sandbox stops its shell from writing or
    using the network, and it cannot ask to leave. It does not cover MCP servers or connectors: if your Codex has any, or
    your organization manages its hooks, take the manual path below. Give it the three guides the prompt names, as files.
- **Once you agree to the diff**, exit and continue the same conversation without the tool limits, still without hooks,
  approving each write: `claude --continue --safe-mode --permission-mode manual`, `copilot --continue` or
  `codex resume --last --disable hooks`.
- **Where you cannot start an agent that way**, use a chat that reaches nothing on your machine. Give it the prompt, the
  three guides, what the prompt's commands print and a copy of `config.toml` with placeholders for home paths, accounts,
  private repositories and ids. Then make the change yourself.
- **Know what it costs and sends.** This session counts against that agent's plan, and what it reads, your settings
  file included, goes to its service. The prompt has it start no other agent.

## The prompt

```text
Help me set up FinkyDeck, a VS Code extension that runs coding agents, for the project in this folder. I trust this
checkout. Work in two parts, and stop after the first. Where the docs do not answer something, say so; do not guess.

PART 1: LOOK, AND CHANGE NOTHING
Only read. Do not run this repository's scripts, tests or installs, FinkyDeck's own commands, or another agent.
If you have no shell, ask me to run each command below and paste what it prints.
1. Version: `code --list-extensions --show-versions` lists finkyagents.finkydeck@<version>. If `code` is not found, ask
   me what the Extensions view says. Ask whether it is a development build: that has a release's number, so read the docs
   in the checkout it was built from instead.
2. Docs: read docs/settings.md, docs/public-private.md and config.example.toml of that version, not of main, at
   https://github.com/finkyagents/finkydeck-vscode/tree/v<version>. If you cannot, stop and tell me. Propose only
   settings that its config.example.toml has.
3. Settings: first ask me what VS Code's finkydeck.home setting holds: it comes before FINKYDECK_HOME, which comes
   before ~/.finkydeck. Have me confirm that home, then read config.toml there and tell me its full path: that file is
   the one to back up, change and restore. Open no other file there. If it is not there, stop: I have to press Start
   the deck.
4. Agents: see which of claude, copilot and codex are installed, with --version. Leave their sign-ins to Check setup.
5. Project: from its instructions, README, build files and CI workflows, find the base branch and the test and lint
   commands. A remote's URL can hold a token, so never print one or .git/config. List the remotes on GitHub with
   git remote -v | sed -nE '\#/\.\.?(\.git)?/? \((fetch|push)\)$#d; s#^([^[:space:]]+)[[:space:]]+(https://([^@/]+@)?github\.com/|ssh://git@github\.com(:22)?/|git@github\.com:)([A-Za-z0-9-]+/[A-Za-z0-9._-]+)/? \((fetch|push)\)$#\1 \5 \6#p'
6. Registered already? Find this checkout's Git root (git rev-parse --show-toplevel) and the GitHub repository of
   origin, or of the remote I choose. Find the same two for every [projects.*] in config.toml. A relative `path` starts
   at the code folder of the deck that runs, not this one. Before you choose that folder, ask me how the running deck
   was started: VS Code can attach to a deck that a `deck` command or a login agent started elsewhere. If the extension
   started it, use finkydeck.deckDirectory, if it was set for that start, else runtime/current in that home for the
   installed extension, or the opened checkout for an extension development host. Otherwise, or if that is unclear, ask
   me which checkout is in use. Then take that folder's Git root and the repository of its own remote (its `remote`,
   else origin), with git -C <folder>. No other remote counts. If one project has this root or repository, change that
   one, not a second project. If several do, or base, checks or roles conflict, ask me which stays. If a remote fetches
   from one repository and pushes to another, or which is meant is unclear, ask me.

Assume one project: this checkout, with its issues in the same repository. Ask me only what you could not find:
- Are the issues in another repository? If so, do I want its research run in a checkout of it, as a second project, and
  where is that checkout? Do I have a deny list for this project? Accept refuses public code without one.
- Which agent works, and which one reviews, or none? Each review uses that agent's plan. If config.toml says, confirm it.
- If several checkouts, remotes or base branches fit, which one?

Then show me:
- The smallest diff to config.toml. Keep every setting and comment it has. A new project takes `path`; add only settings
  that differ from defaults. If there are no tests, leave `test` out and say so.
  On Windows, add no `test` or `prepare`, and say so: the deck holds a task that has either, before it starts.
- Any other file it needs, such as the deny list, and any skill of mine a kind of task needs.
- For each kind of task: the checkout it changes and the repository its pull request opens in.
- What the permission mode lets the worker do, and the agent and model of each role, with the setting each comes from.
  Name the deck-wide settings already there that this project will take on.
- Which steps are commands of the extension, and which need a source checkout of FinkyDeck. Assume I have none.
- How to back up, reload, check and undo.

PART 2: ONLY AFTER I SAY YES TO THAT DIFF
Copy the config.toml you read to config.toml.before-setup beside it, or, if that exists, to config.toml.before-setup-2,
-3 and so on. Never write over one. Tell me the exact source and backup, and use those two in how to undo. Then make
exactly that change, by editing the file. Ask me again, each time, before you change trust or a permission mode, run a
command of this repository, start an agent or a task, or write any other file.
Leave to me: sign-ins, device codes, trust prompts, the GitHub App and labels. Tell me which button to press. Never ask
for, read or print a token, key or password. Do not commit my settings, push, or post anything anywhere.
Have me run FinkyDeck: Check setup, and tell you what it says. If config.toml cannot be loaded, fix it or have me copy
the backup back, then have me check again. Only once it loads, have me run FinkyDeck: Restart the deck, then
FinkyDeck: Check GitHub access, which Check setup leaves out. End with a summary: version, docs read, settings added,
what passed, what to fix, what was not checked, how to undo. In it, put placeholders for home paths, accounts, private
repositories and ids.
```

The remotes' filter prints nothing for a URL it does not know, so a remote on another host is missing from its list and is
a question for you. PowerShell has no `sed`: there, read the remotes yourself and tell the agent their `owner/name`.

## What the plan must tell you

Say yes only once the plan has answered these. Each has a short answer here and its rules in the linked guide.

- **Where each task runs.** Never in your own working copy: each task has a git worktree of its own, at
  `.claude/worktrees/deck-<task>` in the project's checkout, on a branch from the project's `base`. The *project* decides which repository that is, and the
  pull request opens in the repository of its `remote`. With private issues,
  [the kind of task decides the project](../public-private.md#where-each-run-goes).
- **What it may do.** The worker runs as you, under the project's `permission_mode`: `auto` unless you set another. The
  mode, commands and folders are per project, and a new project takes none of them from another. The exception is
  [`pass_env`](../settings.md#projects): Claude Code sessions get the variables every project names. Refuse a plan that
  sets `bypassPermissions` when you did not ask for it.
- **Which agent and model.** A role a project does not set is the deck's, model included. A project that names another
  agent for a role does not take the deck's model for it. The model you run this setup on has no say.
  [Roles](../settings.md#roles) has the rules, and
  [Which model and effort runs](../settings.md#which-model-and-effort-runs) the order, with a kind of task's own model.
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

In a terminal, unless the agent did it. In the first line, put the `config.toml` of the home your extension uses: the
`finkydeck.home` setting, else `FINKYDECK_HOME`, else `~/.finkydeck`. The commands take the first free name, so an
earlier backup stays (`config.toml.before-setup`, then `config.toml.before-setup-2` and so on), and print it: note it for
the undo. If another file takes that name first, they stop with an error and no backup is made: run them again.

```sh
config="$HOME/.finkydeck/config.toml"
backup="$config.before-setup" n=2
while [ -e "$backup" ]; do backup="$config.before-setup-$n" n=$((n+1)); done
part=$(mktemp "$config.XXXXXX") && cat < "$config" > "$part" && link "$part" "$backup" && echo "Backup of $config: $backup"
made=$?
rm -f "$part"
(exit "$made")  # fails when no backup was made
```

In PowerShell:

```powershell
$config = "$HOME\.finkydeck\config.toml"
$backup = "$config.before-setup"; $n = 2
while (Test-Path -LiteralPath $backup) { $backup = "$config.before-setup-$n"; $n++ }
[IO.File]::Copy($config, $backup); if ($?) { "Backup of ${config}: $backup" }
```

The deck's own `config.toml.bak` is not enough. It holds only the file before the last saved setting, adding a project
does not write it, and saving a setting drops the comments you wrote by hand.

### Check, then reload

After an edit by hand, run **FinkyDeck: Check setup** first. It reads the file itself, so a mistake shows while the
running deck still has its old settings. If the file cannot be loaded, fix it or copy the backup back, and check again.
Only once it loads, run **FinkyDeck: Restart the deck**: it stops the running deck before it starts the next one, and
asks before it cuts a test run or a review short. The Settings tab and **FinkyDeck: Add workspace folder as project** reload a running deck themselves.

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

Claude Code keeps trust for each repository: a trusted folder above your project does not cover a clone inside it, and
each repository in the project's [`add_dirs`](../settings.md#projects) needs its own. Follow the trust fix for
each folder that **Setup** or `doctor` reports as untrusted.

### What the check leaves out

"Everything the deck needs is in place" covers what was looked at. Count these as not checked, never as passed:

| Not checked | When | How to find out |
|---|---|---|
| Every project | `config.toml` cannot be loaded | Fix what the row names, and check again |
| Trust, labels and skills of a project | Its checkout is not there. Labels also when it has no GitHub repository to read them from | Correct `path` or `remote`, and check again |
| What the GitHub App reaches | Always: Check setup skips the App access report, though it can still ask for labels | After the restart, **FinkyDeck: Check GitHub access** |
| The App on the code repository | Its issues are in another repository | Look at the App's installation on GitHub |
| Claude Code's trust | Another agent than Claude Code is the worker, or Claude Code's record cannot be read, which shows as passed | The first task says so |
| Skills under `workflows` | The worker is the Copilot CLI | The first task's report |
| That `test`, `lint` and `prepare` work, model names, the rules `add_dirs` needs, the deny list | Always. On Windows the check does fail on a `test` or `prepare` | Nothing in setup: count them as not checked. Your own [first task](../getting-started.md#6-run-a-first-task) shows them |

### Undo

1. Finish or reject the new project's tasks. A task whose project is gone cannot go on.
2. Copy the backup made for this change, under the exact name the agent told you or you chose, such as
   `config.toml.before-setup-2`, back over the `config.toml` it came from. Another `config.toml.before-setup` may be from
   an earlier setup. If
   you created the GitHub App or changed other settings since, take out only the diff's lines instead: the App's ids are
   in `config.toml` too, and an older copy does not have them.
3. Run **FinkyDeck: Check setup**, and once the file loads, **FinkyDeck: Restart the deck**.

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
Write that file yourself: it is a list of your private names. On Windows, leave `test` out here too.

### A configuration you already have

*You answered: no review for this project. No test command was found, so none is set, on any system.*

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
Undo: copy <deck home>/config.toml.before-setup-2 back, Check setup, Restart the deck only once it loads
```

Then [run a first task](../getting-started.md#6-run-a-first-task) yourself. It uses your agents' plans, so it is no part
of the setup.
