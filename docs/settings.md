# Settings

FinkyDeck has two kinds of settings:

- **The deck's settings** live in `config.toml`, in the deck's home folder (`~/.finkydeck`, or
  `FINKYDECK_HOME`). They say what the deck runs, how often, and for which projects.
- **The extension's settings** are VS Code settings named `finkydeck.*`. They say where the deck is and
  how the extension starts and reads it.

Each version's [`config.example.toml`](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/config.example.toml)
lists every deck setting it has, with its default and a one-line help. It is generated from the deck's own schema, so it never drifts from the code.

## Changing `config.toml`

- **In VS Code:** **FinkyDeck: Settings** (**Settings** under **More** in the sidebar) opens a tab with five parts: Deck,
  Projects, Board status, Board area and Extension. A field saves when you change it. A refused value shows its
  reason under the field and nothing is written.
- **From a terminal:** `python3 -m deck config get` prints the file's path and its problems;
  `python3 -m deck config set '{"scope": "deck", "key": "max_parallel", "value": 4}'` changes one value
  (`"value": null` goes back to the default); `python3 -m deck config remove-project <name>` drops a project.
- **By hand:** edit the file. On Windows, write a path in single quotes, `path = 'D:\work\demo'`,
  or with forward slashes, `path = "D:/work/demo"`. Between double quotes TOML reads a backslash as
  the start of an escape, so `"D:\work\demo"` stops the file from loading. Write a full path, or one from your home with `~/`: a relative
  `path`, `sandbox_read` or `settings` starts at the folder that holds the deck's code, not at the deck's home.

The tab and `deck config` check each value against the schema before they write it. After it saves, the
Settings tab asks a running deck to read the file again (`POST /api/config/reload`). `deck config` and an
edit by hand only write the file: a running deck keeps its old settings until you call
`POST /api/config/reload` yourself (see [the API](api.md#signing-in) for a token), change any field in the
Settings tab, or restart the deck. Once reloaded, every setting applies at once except `port`, which waits
for a restart. Each write rewrites the file: values you set stay uncommented, the rest are written as
commented defaults, and the previous file is kept as `config.toml.bak`. Comments you added by hand are not
kept.

`config.toml` holds no secrets. A value shaped like a token or key, or a key named like one (`*token*`,
`*password*`, `*secret*`, `*api_key*`), is refused when it is set and when the deck loads the file.

## The deck

### Work

| Setting | Default | What it does |
|---|---|---|
| `max_parallel` | `3` | Sessions, lint runs, test runs and reviews running at once. A session waiting for your answer holds no slot. A rejected task holds its slot until [what it ran is gone](workflows.md#rejecting-work-under-way) |
| `stop_at_percent` | `75` | No new work starts once a usage window is this full. Running sessions are never interrupted |
| `stage_minutes` | `90` | A working session is stopped after this long; time spent waiting for you does not count |
| `review_rounds` | `3` | Rounds of work, including the first, before failed tests or the reviewer's findings come to you. `3` allows two revisions automatically and `1` allows none. **Send back** always asks for one more round |
| `lint_rounds` | `2` | Rounds the deck starts on its own to fix a failed lint run, counted apart from `review_rounds` |
| `revise_on` | `warning` | While the deck has an automatic revision round left, a finding at least this serious starts one: `warning` lets only suggestions through to you, `critical` lets warnings through too. With no round left, as with `review_rounds = 1` or after a round you sent back, every finding comes to you. See [What a finding's severity means](workflows.md#what-a-findings-severity-means) |
| `review_beside_tests` | `false` | Start a round's review with its test run, and stop the tests when the review sends the work back. Ready still waits for both to finish: see [The review beside the tests](workflows.md#the-review-beside-the-tests) |
| `skills_path` | empty | A folder of skills that a stage's skill comes from first, such as `~/dev-skills`: see [Skills from outside the repository](#skills-from-outside-the-repository). A project's own `skills_path` replaces it |
| `port` | `8770` | The port the deck's API listens on, on 127.0.0.1. Applies after a restart |

### Roles

Two roles do a task: the **worker** does the work, and the **reviewer** reviews it before it comes to you.
Each role names an agent, and a model and effort as that agent names them; the deck does not check model
names. A project can set any of these for itself in its own block, such as `reviewer.agent = "copilot"`
under `[projects.<name>]`; what it leaves unset is the deck's, and an empty model or effort is the agent's
or the model's own default, except where [a reviewer](#what-the-reviewer-runs-on) borrows the worker's model
or `reviewer.effort`. A project that picks another agent for a role does not take the deck's model
for that role. In the Settings tab, a project's `worker.agent` or `reviewer.agent` left unset shows the deck's,
such as `The deck's (copilot)`; **Reset** unsets a field, and a field where empty means something else, such
as **No review**, has a button that sets it empty. [Which model and effort runs](#which-model-and-effort-runs)
has the whole order, with an example.

| Setting | Default | What it does |
|---|---|---|
| `worker.agent` | `claude` | The agent that does a task's work: `claude` or `copilot` |
| `worker.model` | empty | The worker's model; empty is the agent's default. For Claude, a stage's own model under `models` comes first |
| `worker.effort` | empty | The worker's effort; empty is the model's default. For Claude, a stage's own effort under `efforts` comes first |
| `reviewer.agent` | `codex` | The agent that reviews finished work: `claude`, `codex` or `copilot`. Empty sends the work to you with no review |
| `reviewer.model` | empty | The reviewer's model; empty is the agent's default, except on the worker's own agent, where it is [the worker's model](#what-the-reviewer-runs-on) when one is named |
| `reviewer.effort` | empty | The reviewer's effort; empty is the model's default |
| `reviewer.recheck_effort` | empty | The reviewer's effort when it checks a revision against its earlier findings; empty is `reviewer.effort` |

Changing a role's agent, in the Settings tab or with `deck config set`, clears that role's model wherever
the agent changed: a model named for one agent means nothing to another. The deck runs each agent as found
on its `PATH`, whatever `agents` names. A role on an agent the deck cannot run in that role, such as
`codex` as the worker, gets Claude or Codex in its place, on its own defaults.

`deck init`, which the extension runs on its first start, picks the roles from the agents it finds on its
`PATH` and not signed out, and writes them into the new `config.toml`: Claude works when it is found, else
Copilot; the reviewer is Codex, else Copilot, else Claude, never the worker while another is found. Claude
and Codex together keep the pairing above. An agent found alone takes both roles, with no model set for
either. Codex alone cannot work, so init then writes no role. Copilot's sign-in is not read there, so it
counts once installed. `deck add-project` and `deck config set` pick the roles the same way when they are
the first to write `config.toml`; one that refuses its request writes no `config.toml`.

A reviewer on the worker's own agent with no model of its own reviews on the model the worker ran outside
a revision round: the one the deck gave the session, else the one its transcript shows it ended its turn
on, whatever chose it, while that round ran on the reviewer's agent. Otherwise, as after a revision moved
the worker to another agent, it is the stage's or the worker role's model, else, for Claude, the
`model` its user `settings.json` saves, which a review would otherwise skip; `ANTHROPIC_MODEL` reaches
both, so with it set the deck then names no model.

`deck doctor` reports each agent on a row of its own: installed or not, its version, signed in or out by its status
command's exit code alone (`claude auth status`, `codex login status`), whose output is never read, and
the roles it can take. An agent that a role of the deck or of a project runs warns while it is missing or
signed out, naming the command that installs it or signs it in; it does not fail, since the deck runs
without it. For a missing one it also names the folders it searched; in VS Code, **Check setup** offers them, those of the running deck while there is one. Copilot's row says whether it is installed; its sign-in is on a row for each project that runs it.

On Windows a prompt, which has line breaks, reaches only an `.exe` or a launcher npm wrote, whose script the deck
starts with `node.exe`: any other `.cmd` or `.bat` runs through `cmd.exe`, which cannot pass it on. The deck looks
through the whole `PATH` for a copy of the agent that can take one, so the `copilot.bat` that VS Code puts first on
its terminals' `PATH` gives way to the Copilot CLI you installed. With no such copy the agent's row says it was found
but cannot work, naming the file, the reason and the install command: it fails when a role runs the agent and warns
when none does. A task is held with the same words before it starts.

The deck needs at least these versions, the oldest that take everything it passes them:

| Agent | Least version | What needs it |
| --- | --- | --- |
| Claude | `2.1.257` | `claude --bg --resume` going on under the session's own id |
| Codex | `0.122.0` | `codex exec --ignore-user-config --ignore-rules` |
| Copilot | `1.0.104` | `--assisted-approval`, for `permission_mode = "auto"` |

`deck doctor` and Setup read each agent's `--version`. An older one fails its row when a role runs it and warns when
none does, and the fix is what updates it: `brew upgrade` or `winget upgrade` when one of those installed it, else
`claude update`, `copilot update`, or npm or Codex's installer again, told where it put Codex when that is not its
default. A version that cannot be read is a warning.
A prerelease counts as older than its release. Setup lists each installed agent with its version, one that passes too.
The deck reads it too, once after it starts and again when the agent's file changes, or after ten minutes when it
said none. It holds a task before it starts an agent that is too old, naming the same command: update the agent,
then **Retry**. A session stopped at a usage limit is held the same way before the deck wakes it, and Retry wakes that
session once a slot is free; an answer to a session is refused until the update, and the session stays as it was. A turn that still ends on an option its agent does not know
holds its task with that option and the update command.

A reviewer on `claude` runs one `claude -p` for each review, on the role's model and effort, in a new
session that keeps no transcript: it sees the diff, the task and the repository's own instructions, never
the worker's session. For a task from an issue, the prompt carries the issue's body and the comments of
the repository's owner, members and collaborators, since the review has no shell to fetch them. It has only
Read, Grep and Glob, in restricted mode, with no MCP servers or settings files, and the findings schema as
its output schema. Hooks are off, but Claude Code's managed settings still apply, and their hooks still
run: only managed settings can turn those off. A review on Claude waits, like a new session, while a
Claude usage window is at `stop_at_percent` or the last reading is older than `limits_often_seconds`.

A worker on `copilot` runs each turn as `copilot -p`, with its JSON output, on the role's model and effort;
the stage models and efforts under `models` and `efforts` name Claude's, so it does not take them. The
owner's answer, or a word to go on, resumes Copilot's own session. The project's `permission_mode` sets what
a turn may do without asking, and a `-p` run denies the rest:

| `permission_mode` | What a Copilot turn may do |
|---|---|
| `auto` | What Copilot's assisted-approval judge approves, request by request (`--assisted-approval`); where managed policy turns the judge off, what `default` allows |
| `acceptEdits` | Edit files (`--allow-tool=write`) |
| `bypassPermissions` | Any tool, path and URL (`--allow-all`) |
| `default`, `dontAsk`, `plan` | Read files and run only the commands Copilot knows to be read-only |

Copilot's built-in MCP servers, which call GitHub as you, are off, and so is its question form: a question
for you ends the turn. Copilot cannot keep an `add_dirs` folder read-only, so it is given none: a project
that sets `add_dirs` holds its Copilot tasks. With `agents.copilot.cap` set, each session starts with what is
left of it as `--max-ai-credits`; Copilot takes at least 30, so a task with less left is held, naming how much
to raise the cap. A turn that stops at a Copilot usage limit holds its task: the deck cannot read when the
limit resets, so Retry it once it has. A Copilot turn gets its own project's `pass_env` only, and Claude Code's
trust and usage limits do not hold a Copilot task. Once a turn is over, **Attach** opens Copilot's own session
in a terminal (`copilot --disable-builtin-mcps --resume <id>`), with `COPILOT_HOME` set to the folder the turns
kept their sessions in, as the turn that named the session noted it, so a later change to `pass_env` does not lose
the session; while a turn runs it waits.

Copilot has no command that says whether it is signed in. The deck looks where Copilot looks, in its order: a
`COPILOT_GITHUB_TOKEN` your `pass_env` gives it, an account `copilot login` stored in its `config.json` whose
credential the login Keychain still keeps (service `copilot-cli`, asked only whether the item is there), then
whether `gh auth token` succeeds, read by its exit code alone so no token is read. A task held because Copilot is
signed out names `copilot login`. `deck doctor` and Setup show the same for each project whose worker or reviewer
is Copilot, read with that project's own `pass_env`, and say when the deck cannot tell, as when the look takes
longer than 20 seconds or Copilot's `config.json` cannot be read and gh is not signed in. On Windows the deck
cannot ask Credential Manager whether it keeps a stored account's credential without reading it, so there the row
warns, naming Credential Manager, instead of failing, and Setup lists it as optional.

A `config.toml` written before the roles still loads as it did: `codex_model`, `codex_effort` and
`codex_recheck_effort` are read as the reviewer's model and efforts, and a project's `review = false` as an
empty reviewer agent. The next change from the Settings tab or `deck config set` rewrites them that way.

### Agents

The program each agent runs as, and how much a worker that runs a turn per command may use for one task.
A name is looked up on the deck's `PATH`. A project can name its own program under `[projects.<name>]`,
such as `agents.codex.command = "/opt/codex/bin/codex"`.

| Setting | Default | What it does |
|---|---|---|
| `agents.claude.command` | `claude` | The program that runs Claude Code |
| `agents.codex.command` | `codex` | The program that runs Codex |
| `agents.copilot.command` | `copilot` | The program that runs the Copilot CLI |
| `agents.copilot.cap` | `0` | How many AI credits the Copilot CLI may use for one task. Once a task's turns reach it, the deck stops the turn that runs and holds the task; raise it and **Retry** to go on. Each session also starts with what is left as Copilot's own limit, `--max-ai-credits`, at least the 30 Copilot takes. `0`: no cap. A project takes the deck's |

### GitHub

| Setting | Default | What it does |
|---|---|---|
| `github_app_client_id` | empty | The client id of the GitHub App that `deck signin` signs in with. It is not a secret, and the deck needs no client secret with it. Empty: there is no sign-in, and `deck doctor` lists setting it as a step, then `deck signin` |
| `github_app_id` | empty | The id of the same App. Its bot opens the pull requests of every project that sets no `bot.app_id`: see [A bot for pull requests](#a-bot-for-pull-requests). Creating the App sets it. Empty: you open them |
| `github_app_slug` | empty | The GitHub App's name, as in its `github.com/apps/<name>` address. VS Code's Setup links to its install page when a project's owner has not installed it |
| `github_oauth_client_id` | empty | The client id of your own OAuth App, which signs in for [a personal account's own Projects board](board.md#a-personal-accounts-own-projects-board). It is not a secret, and no client secret goes with it. Empty: that sign-in cannot start; a pasted token needs none |

### Timing

| Setting | Default | What it does |
|---|---|---|
| `loop_seconds` | `20` | How often the deck moves its tasks along |
| `limits_often_seconds` | `300` | How old a usage reading may be while VS Code is connected or work is queued |
| `limits_idle_seconds` | `1800` | How old a usage reading may be otherwise |
| `night` | `20:00-08:00` | At night, a window that resets before morning may be used up completely; empty turns this off |
| `lint_timeout_minutes` | `5` | A project's lint run is stopped after this long, from 1 to 60 minutes |
| `test_timeout_minutes` | `20` | A project's test run is stopped after this long |
| `codex_timeout_minutes` | `30` | A review is stopped after this long |
| `unblock_give_up_minutes` | `60` | After a merge, how long the deck keeps trying to unblock the tickets that waited on it |
| `keep_finished_days` | `30` | A finished task's folder (report, test output, reviews) is removed after this many days; `0` keeps it |

### Notices

The deck can tell you outside VS Code that a task waits for you, by posting to one webhook address of yours. It sends
nothing until you give it one, on standard input:

```sh
python3 -m deck notify-url
```

Paste the address, press Enter, then Ctrl-D (on Windows, Ctrl-Z and Enter). It must be an `https://` address with no user
name in it. The address often lets whoever has it write to your channel, so the deck keeps it in your login Keychain, or
on Windows in Credential Manager, one for each deck home, and `config.toml` refuses one. A running deck uses it from its
next notice. `python3 -m deck notify-url --remove` drops it, and nothing is sent any more.

| Setting | Default | What it does |
|---|---|---|
| `notify.events` | `["waiting", "held", "ready", "answered", "pr_open"]` | What a notice is sent for: a session asks you something or needs a permission (`waiting`), or the task is held, is ready for you, has a reply or has its pull request open. `[]` sends none, and leaves the digest |
| `notify.digest_at` | empty | The time of day, such as `18:00` in this machine's local time, when a digest is sent. Empty sends none |

Each notice is a `POST` with a JSON body:

```json
{"event": "held", "project": "widget", "task": 12, "title": "Sort the plan files", "state": "held",
 "reason": "Held while it ran the tests"}
```

`state` is the task's state in [the API](api.md). `reason` is always one of the deck's own sentences: a hold's full message
may quote a command, a path or an issue, so it stays on the task's page. The title is the task's own, with any secret the
deck knows the shape of taken out, and cut at a path into a task's worktree, which shows as `«path»`. A title that names
a worktree of no project the deck has is sent as `«path»` alone. For a task from an issue the title is the issue's.

The digest has the same fields for each task, in lists. `started` and `merged` are what happened since the digest before;
`held` and `waiting` are what needs you as it is sent, `waiting` holding every event but `held`:

```json
{"event": "digest", "since": "2026-03-01T18:00:03+01:00", "until": "2026-03-02T18:00:01+01:00",
 "started": [], "held": [], "waiting": [], "merged": []}
```

- A task sends one notice each time it starts to need you. What already waits when a deck first looks, or while there is no
  address, is not announced later. The deck looks every 5 seconds.
- Each try has 5 seconds, from looking the address's name up to the webhook's answer, which must be a 2xx status; a
  redirect counts as a failure. The deck tries once more,
  unless you removed or changed the address meanwhile, then drops the notice with a line in `deck.log` that leaves the
  address out. A failed notice never holds a task. When an answer
  is lost on its way, the second try can deliver the same notice twice.
- The first digest covers the time since you set `notify.digest_at`. One missed while the deck was off is sent when it
  starts.
- Changing the time after a day's digest was sent sends no other one for that day.
- The body has no chat service's own format. A Slack or Teams address, say, needs something between that turns these fields
  into a message.

### Board

See [the board](board.md) for what these change.

| Setting | Default | What it does |
|---|---|---|
| `board_watch_seconds` | `120` | A board stays watched this long after VS Code last read it |
| `board_check_seconds` | `30` | How often a watched board is checked for changes, at 1 GitHub API point each |
| `board_full_minutes` | `15` | How often a watched board is synced in full again, up to [the item limit](board.md#boards-past-5000-items) |
| `board_list_minutes` | `10` | How often the list of boards is read again |
| `board_fields.status` | `Status` | The board's single-select field that holds a card's column |
| `board_fields.priority` | `Priority` | The organization's issue field that holds Priority; on a personal account's Projects board, its single-select field |
| `board_fields.size` | `Size` | The board's single-select field that holds Size |
| `board_labels.columns` | `["Backlog", "Ready"]` | On [a personal account's board](board.md#a-personal-accounts-board), the labels of its first columns. The columns a task sets ([Board status](#board-status)) follow them |
| `board_labels.priority` | `["Urgent", "High", "Medium", "Low"]` | On a personal account's board, the labels that hold an issue's Priority, highest first |
| `board_labels.size` | `["XS", "S", "M", "L", "XL"]` | On a personal account's board, the labels that hold an issue's Size |

### Labels

The labels the deck reads on issues and writes to them.

| Setting | Default | What it marks |
|---|---|---|
| `labels.blocked` | `blocked` | An issue that waits on others; Run refuses it |
| `labels.parked` | `parked` | An issue set aside; Run refuses it |
| `labels.ready` | `ready-for-agent` | A ticket that is ready to start. The deck adds it to a blocked ticket after a merge, once the issues that its `**Blocked by:**` line and GitHub's own **Blocked by** links name have [all closed](board.md#what-the-deck-writes-to-github) |
| `labels.guarded` | `guarded` | A ticket a person should start; Run ready and Keep going leave it to its own Run, and [its session is not told to settle choices itself](workflows.md#the-contract) |
| `labels.research` | `kind:research` | A research issue |
| `labels.implementation` | `kind:implementation` | An implementation issue, run as development |
| `labels.spike` | `kind:spike` | A spike, run as development |
| `labels.decision` | `kind:decision` | A decision for the owner |
| `labels.owner` | `needs-owner-decision` | A decision whose `**Fed by:**` issues and blockers have all closed; the deck adds it after a merge |
| `labels.section` | `section:` | The prefix of a research epic's section label, such as `section:C` |
| `labels.keep_open` | `["epic"]` | A parent issue you close yourself. The deck [closes any other](board.md#parents-close-with-their-last-sub-issue) once its sub-issues are all completed, but never one with a section label |

## Projects

Each project is a `[projects.<name>]` table. **FinkyDeck: Add workspace folder as project**, or
`python3 -m deck add-project <path>`, writes one. Only `path` is required.

| Setting | Default | What it does |
|---|---|---|
| `path` | none | The project's git checkout. Its `remote` must be on GitHub |
| `base` | `origin/main` | What a task's branch starts from, and the pull request's base |
| `max_parallel` | `0` | [Keep going](board.md#keep-going-for-a-whole-project), of an epic or of the project, starts no ticket of the project while this many of its tasks are queued, working, being checked or held. `0`, or unset, sets no number of its own. The deck's `max_parallel` applies either way. It does not hold back work you start yourself |
| `notes_dir` | `docs/research` | Where research notes are written |
| `test` | empty | The command a development task must make pass, such as `make test` |
| `revise_whole_test` | `true` | Whether the session of a [revision round](workflows.md#who-runs-the-tests-in-a-revision-round) runs the whole `test` command before it finishes. With `false` it runs the tests that cover its change, and leaves the whole command to the deck's run, on a round that reaches the tests. Without a test sandbox, as on Windows, a revision round's brief asks for the whole command; the deck [holds a task of a project that sets `test`](first-task.md#on-windows) before its first session, or, where the task already has its worktree, when a round reaches the tests |
| `lint` | empty | A command the deck runs on a development task's commits before the tests, in the test sandbox with no network, such as `ruff check .`. It is the deck's own stage, before the pull request; `fix_checks_rounds` is about the pull request's GitHub checks, after it |
| `prepare` | empty | Runs before the tests, with the network open. Give it a command that runs no code from the worktree, such as `uv sync --locked --no-install-project --no-build`. One that fails is run once more, within the same time limit, and then [holds the task](workflows.md#when-the-environment-fails) |
| `permission_mode` | `auto` | The permission mode of the worker's background sessions. `bypassPermissions` lets a session run any command with no prompt: the Settings tab warns under it, and `doctor` lists it as a warning that does not fail. Claude Code starts no background session in it until you have accepted its disclaimer once, by running `claude --dangerously-skip-permissions` in a terminal; `doctor` warns, and Setup lists it as optional, until its settings record that, and a task it refuses holds with that command |
| `sandbox_read` | `[]` | More folders under your home that the tests may read |
| `add_dirs` | `[]` | More folders the worker's sessions may read. Needs `settings`: see below |
| `pass_env` | `[]` | More environment variables, by name, that the worker's sessions and the reviewer get from the deck's environment, such as `NODE_OPTIONS` or `HTTPS_PROXY`. `GH_*` and `GITHUB_*` names are never passed. Claude Code's one supervisor gives every background session its environment, so a Claude session gets the names of every project's `pass_env`; a Copilot turn gets its own project's: see [SECURITY.md](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/SECURITY.md#secrets) |
| `settings` | empty | A worker settings file that the sessions load: a JSON object, inside the deck's home and outside every repository, project and task folder |
| `remote` | `origin` | The git remote tasks fetch from and push to |
| `merge_method` | `squash` | How Merge merges a pull request: `squash`, `merge` or `rebase` |
| `fix_checks_rounds` | `1` | How many Fix checks rounds the deck starts on its own for one pull request, each the first time its checks fail on a new head commit. `0` leaves every round to the **Fix checks** button. These are GitHub's checks on the pull request, not the deck's own `lint` stage |
| `branch_prefix` | `deck/` | What a task's branch name starts with |
| `issues_repo` | empty | The repository the project's tickets come from, when it is not the project's own. Setting it makes the project public: see [public code, private issues](public-private.md) |
| `bot.app_id`, `bot.installation_id` | empty | A GitHub App of the project's own whose bot opens its pull requests, in place of the App `github_app_id` names: see [A bot for pull requests](#a-bot-for-pull-requests). It takes both |
| `worker.*`, `reviewer.*`, `agents.*.command` | the deck's | The project's own roles and agent programs: see [Roles](#roles) and [Agents](#agents). With a reviewer agent and Codex missing, a finished task waits, naming the install command |

### A bot for pull requests

Accept opens a new pull request as a GitHub App's bot: the project's own, when it sets `bot.app_id` and
`bot.installation_id`, else your account's own App, the one `github_app_id` names. With neither, you open it.
The deck signs a JWT with the App's private key, exchanges it for an installation token, which it keeps until
five minutes before it lapses, and opens the pull request with that token.

Your account's App needs no installation id: with the JWT, the deck asks GitHub for the App's installation on
the project's repository (`GET /repos/{owner}/{repo}/installation`) and keeps the answer while it runs. When
GitHub no longer knows that installation, as after the App is uninstalled and installed again, the deck asks
once more. An App not installed on the repository holds Accept before it pushes anything, naming the
repository: install the App there, or name another App in the project's `bot.*`. So does one uninstalled since
its token was kept: before each push, Accept tries a kept token on the repository, and mints another when
GitHub refuses it. The token reaches the project's repository alone, with write access to its pull requests
and read access to its contents, whatever else the App may do; the App needs those two. The deck still pushes the branch with your git credentials, and still
reads and merges pull requests as the user you signed in with (`python3 -m deck signin`).

The key stays in your login Keychain, never in `config.toml`. The deck reads it for each signing and keeps it
no longer. Creating your account's App from Setup or `deck app create` stores its key and sets
`github_app_id`. For any other App, store its key once, then delete the `.pem` file GitHub gave you:

```sh
python3 -m deck app-key 123456 < my-bot.private-key.pem
```

A key that is missing or not an RSA key, or one of the two ids set without the other, holds Accept before it
pushes anything. A key too long for the line `security` reads is refused before it is stored; GitHub's App
keys, of 2048 bits, fit. When GitHub refuses the token with 401, as it does one revoked before it lapses, the
deck drops it, and the next Accept mints another; any other failure to open the pull request keeps it.

### Extra folders for the worker

The worker is given each `add_dirs` folder with `--add-dir`, which grants writing as well as reading. So
the deck holds a task whose project sets `add_dirs` until `settings` names a worker settings file that
keeps each of those folders read-only. The file must be a JSON object in the deck's home, outside every
repository, project and task folder, where no session can edit it, and for each folder it must have:

- a `permissions.deny` rule `Edit(/<folder>/**)`;
- `sandbox.enabled` set to `true`, `sandbox.allowUnsandboxedCommands` to `false` and
  `sandbox.failIfUnavailable` to `true`;
- the folder in `sandbox.filesystem.denyWrite`;
- for a folder that is a git checkout, also a `permissions.deny` rule `Read(/<folder>/.git/**)` and its
  `.git` in `sandbox.filesystem.denyRead`.

```json
{
  "permissions": {"deny": ["Edit(//Volumes/Shared/notes/**)"]},
  "sandbox": {
    "enabled": true,
    "allowUnsandboxedCommands": false,
    "failIfUnavailable": true,
    "filesystem": {"denyWrite": ["/Volumes/Shared/notes"]}
  }
}
```

The held task's reason names each rule that is missing.

### Workflows, models and effort

Each kind of task can run one of the project's own skills in place of the deck's brief, and each can run
on its own model and effort. The kinds are `research`, `dev`, `spec`, `tickets` and `decision`; models
and effort also take `command` (any other task) and `revise` (a revision round after failed tests or
the reviewer's findings, which can run on a cheaper model than the first).

With no skill, a research or dev task's first round runs the deck's brief, which carries a whole
workflow: a dev session writes the tests first, and either kind does its work in the session rather than
in background subagents, starts no reviewer of its own, runs no production build, commits on the task's
branch without pushing, and ends its report with `## Assumptions` and `## Not checked`. With a
skill or without, a dev session [settles a reversible choice itself](workflows.md#the-contract) and lists it under
`## Decisions`. A revision round does only what its note asks and rewrites the report for the whole change: after failed tests, it fixes
the cause; after the reviewer's findings, the report ends with `## Reviewer's findings`, each finding and the
commit that closes it or why it was not taken.

| Setting | What it sets |
|---|---|
| `workflows.research`, `workflows.dev`, `workflows.spec`, `workflows.tickets`, `workflows.decision` | The skill that runs that kind of task. Empty runs the deck's brief; spec and decision tasks need one |
| `skills_path` | The project's own folder of skills. Unset is the deck's `skills_path`; empty is none |
| `models.research`, `models.dev`, `models.spec`, `models.tickets`, `models.decision`, `models.command`, `models.revise` | The worker model: an alias such as `opus` or a full id. Empty is `worker.model`; for `revise`, the stage's own |
| `efforts.research`, `efforts.dev`, `efforts.spec`, `efforts.tickets`, `efforts.decision`, `efforts.command`, `efforts.revise` | `low`, `medium`, `high`, `xhigh` or `max`. Empty is `worker.effort`; for `revise`, the stage's own |

A skill or a subagent can name a model of its own:
[Models in skills and subagents](workflows.md#models-in-skills-and-subagents) has when that counts, and why the choice
belongs here instead.

### Which model and effort runs

For each session of a Claude Code worker, the deck takes the first of these that is not empty. It looks for the model
and the effort apart, so they can come from different settings:

1. **The revision override**, `models.revise` and `efforts.revise`, for a later round that revises the work: after a
   failed lint or test run, after the reviewer's findings, or after **Send back**. A **Resolve** or **Fix checks**
   round is none of these.
2. **The stage override**, such as `models.dev` and `efforts.dev`, for the kind of task it is.
3. **The project's worker**, `worker.model` and `worker.effort` under `[projects.<name>]`.
4. **The deck's worker**, `worker.model` and `worker.effort` at the top of `config.toml`. A project that names another
   worker agent takes the effort from here, not the model.
5. **The CLI's default.** The deck names nothing, and the agent picks as it does in your terminal: for Claude Code,
   `ANTHROPIC_MODEL`, its settings files, or what your account starts on.

In **FinkyDeck: Settings**, 4 is under **Deck**, **Roles**. The rest are under **Projects**: 3 is the project's
**Roles**, and 1 and 2 its **Models** and **Effort**. Each field shows its `config.toml` key. A change counts for
sessions that start after it: one that is running, and a review under way, keep what they were started with.

#### A worked example

```toml
worker.model = "opus"            # the deck's worker
worker.effort = "high"

[projects.widget]
path = "~/projects/widget"
worker.model = "sonnet"          # this project's worker
models.dev = "claude-opus-5-5"   # its development tasks
models.revise = "haiku"          # its revision rounds
```

| Session in `widget` | Model asked for | Effort asked for |
|---|---|---|
| Development, first round | `claude-opus-5-5` from `models.dev` | `high` from `worker.effort` |
| Development, revision round | `haiku` from `models.revise` | `high` from `worker.effort` |
| Research, first round | `sonnet` from `worker.model` | `high` from `worker.effort` |
| Research, revision round | `haiku` from `models.revise` | `high` from `worker.effort` |

Now take the lines out one after another. The development task's revision round then asks for:

| Taken out as well | Model asked for |
|---|---|
| nothing | `haiku` |
| `models.revise` | `claude-opus-5-5` |
| `models.dev` | `sonnet` |
| the project's `worker.model` | `opus` |
| the deck's `worker.model` | Claude Code's own default |

#### Empty is not unset

An empty `worker.model` or `worker.effort` in a project is a choice of its own: the agent's default. Unset takes the
deck's. An empty `reviewer.*` is a choice too, but not always the agent's default:
[What the reviewer runs on](#what-the-reviewer-runs-on) has each.
An empty `models.*` or `efforts.*` is the same as an unset one: the next setting in the list counts. In the Settings
tab, **Reset** unsets a field, and **The agent's default** or **The model's default** sets it empty. With the deck's
`worker.model = "opus"`, as in the example, and only these lines under `[projects.widget]`:

| In the project | Development asks for | Because |
|---|---|---|
| no line | `opus` | Unset is the deck's |
| `worker.model = ""` | the agent's own default | Empty is a choice, and hides the deck's `opus` |
| `models.dev = ""` | `opus` | An empty stage falls through to the worker |
| `worker.model = ""` and `models.dev = "sonnet"` | `sonnet` | The stage comes first |
| `worker.agent = "copilot"` | the agent's own default | The deck's model names one of Claude's |
| `worker.agent = "copilot"` and `models.dev = "sonnet"` | the agent's own default | `models.*` is for Claude Code alone |

#### When a role's agent changes

- **In the Settings tab, or with `deck config set`**, a new agent clears that role's model wherever the agent changed:
  the deck's, and that of each project that takes the deck's agent. The effort stays, so check that the new agent has
  that level.
- **An edit by hand clears nothing.** Change the model on the same visit, or the new agent is asked for the old one's.
- **`models.*` and `efforts.*` name Claude's.** They stay in the file while Copilot works and count again once Claude
  Code does. On Copilot every stage and every revision takes `worker.model` and `worker.effort`.
- **Each task's next session** runs on the new agent; earlier attempts stay as they were recorded.

#### What the reviewer runs on

The reviewer takes `reviewer.model` and `reviewer.effort`: the project's when it sets one, even to empty, else the
deck's. A project that gives the reviewer another agent than the deck's does not take the deck's `reviewer.model`, which
names a model of the deck's agent; the deck's efforts still count. `models.*` never reach a reviewer that names its own model or runs on another agent than the worker. A reviewer on the
worker's agent that names none borrows the worker's model: [Roles](#roles) says which one.

What an empty value does depends on the field. With the deck's `worker.model = "opus"`, `reviewer.agent = "claude"`,
`reviewer.model = "sonnet"`, `reviewer.effort = "high"` and `reviewer.recheck_effort = "medium"`:

| In the project | Review's model | Review's effort | Recheck's effort |
|---|---|---|---|
| no line | `sonnet` | `high` | `medium` |
| `reviewer.agent = ""` | no review | no review | no review |
| `reviewer.model = ""` | `opus` | `high` | `medium` |
| `reviewer.agent = "codex"` | the agent's own default | `high` | `medium` |
| `reviewer.agent = "codex"` and `reviewer.model = ""` | the agent's own default | `high` | `medium` |
| `reviewer.effort = ""` | `sonnet` | the model's default | `medium` |
| `reviewer.recheck_effort = ""` | `sonnet` | `high` | `high` |

`opus` there is the worker's model, borrowed because both roles are Claude's.

A recheck is the review of a revision against the findings before it. It runs on the review's model, at
`reviewer.recheck_effort` when that is set. There is no recheck model. A project that sets only `reviewer.effort` still
rechecks at the deck's `reviewer.recheck_effort`: set both, or press **Same as effort**.

#### An alias or a full ID

| You write | What runs |
|---|---|
| `opus`, an alias | The version Anthropic points the alias at, which changes over time and can differ on another provider |
| `claude-opus-5-5`, a full ID | That version, until it is retired. Good for comparing tasks, or for a change of model you choose yourself |

[Claude Code's model page](https://code.claude.com/docs/en/model-config) lists the aliases and the IDs. The Copilot CLI
and Codex have names of their own.

The deck does not check that a model exists. It checks only the name's shape, so `opsu` is saved as readily as `opus`,
and neither **Check setup** nor `deck doctor` tries it. To see what your copy of an agent, signed in as you are, can
run:

1. `claude --help`, `copilot --help` and `codex exec --help` show that the CLI takes `--model`, and Claude's and
   Copilot's the efforts they know.
2. `/model` in a session of the agent lists the models your account offers. Your plan or your organization can leave
   some out.
3. One small request proves it, and counts against your plan:
   `claude -p --model claude-opus-5-5 --output-format json "Reply with ok"`. The answer's `modelUsage` names what ran.

A model the agent refuses shows only once a task runs: read the reason the task is held, and its **Session output**. The effort is no promise either: Claude Code runs a level the model lacks at the next lower one it has.

#### Asked for is not what ran

A setting is a request. An alias moves, an organization's policy can put a session on its default model, and an exported
`CLAUDE_CODE_EFFORT_LEVEL` overrides an effort. So a task's **Attempts** tab keeps the two apart, for each session and
review:

| Row | What it says |
|---|---|
| `Requested` | The model and effort the deck asked for when it started the attempt |
| `Source` | The setting each came from, such as `models.dev`. `worker.model` can be the project's or the deck's. Nothing is named for an agent's default |
| `Observed` | What the agent's own records show the main session ran on, each change within it included |
| `Helpers` | What its subagents ran on, by role: the session's model unless [something else names another](workflows.md#models-in-skills-and-subagents) |

`Observed` reads `unknown` when the records do not say, and the deck never fills it in from the request. Every Codex
review is unknown. So is the effort of a Claude Code review, its model when the result counts more than one, and an
attempt whose transcript is not on this machine or holds no reply. While an attempt runs, it reads *not known until it
ends*. A review that passed says nothing about the model that gave it. [Attempts](api.md#attempts) has the same in the
API, agent by agent.

### Skills from outside the repository

A skill you develop with, kept outside every repository or in a folder git ignores, never reaches a task's
worktree, which git makes from what is committed. `skills_path` names a folder of such skills, each in
`<name>/SKILL.md`, as in `~/.claude/skills`. It is read from `config.toml` alone, never from a repository.

When a task's session starts, the deck looks for its stage's skill, the one `workflows.<kind>` names, in this
order:

1. the project's `skills_path`, else the deck's;
2. the worktree's committed `.claude/skills`;
3. the folders Claude Code loads skills from itself: the `.claude/skills` of its managed settings folder
   (`/Library/Application Support/ClaudeCode` on macOS), its own folder, `~/.claude/skills`
   (`$CLAUDE_CONFIG_DIR/skills` when that is set), and, when the worktree has no `.claude/skills`, the main
   checkout's;
4. a command file, `.claude/commands/<name>.md`, in the worktree or Claude Code's own folder;
5. none of them: a research or dev task runs the deck's brief, and a spec, tickets or decision task, which
   has no brief, is still told to use the skill by name.

What each stage's skill is given, and what it must do under the deck, is in [workflows.md](workflows.md);
`python3 -m deck workflows check <folder>` checks a folder of skills against it.

`python3 -m deck doctor`, and Setup in the sidebar, which runs it, look for each skill a project's
`workflows` names in the same places before any task starts. In place of the worktree they read what is
committed on the project's `base` as git last fetched it, and the main checkout's `.claude/skills` when the
base has none. A name found in none of them, a misspelt one say, fails its check, and doctor prints the
places it looked in under it. So does a `skills_path` that is not a folder, a `base` git cannot read and a
folder of skills the deck may not read. The deck also reports each such problem when it starts, and starts
anyway: to `deck.log` when VS Code or the LaunchAgent starts it, and to the terminal's standard error when
you run `python3 -m deck serve` yourself. A project whose worker is Copilot is not checked: Copilot looks for
a skill itself where it looks, and is given a copy of a `skills_path` one, as below.

A tickets command that **Cut tickets** queued runs the skill it types, even when `workflows.tickets` has
changed since. A session that resolves conflicts or fixes failing checks runs the deck's own brief and
gets no skill, so a `skills_path` that is gone does not hold it.

A skill found in `skills_path` is copied into the project, beside the task's worktree, as the `.claude/skills` of
the folder `.claude/worktrees/deck-<id>-skills/deck-skills`. The worker gets that folder with `--add-dir`, before
any other added folder, and Claude Code loads the skills of such a folder. Claude Code refuses to start a background
session with an added folder you have not trusted; your trust in the project covers this one. The copy is made
again at every start, and removed when the task is merged, closed or rejected. It is outside the
worktree and ignored by git, so nothing of it is committed or shows in `git status`, and a session that writes in it
changes no skill another session runs. The deck removes only a folder it made for the task. A task is held when
something else is at that path, or when a rule of the project's `.gitignore` leaves the folder in `git status`. For a
project on another volume than the deck's home, the deck makes the copy in the folder the project is in and moves it
into the project; the task is held when it cannot. A relative link in the skill is copied as the file it leads to; a link that
leads nowhere or round a loop is left out, and so is a link of a worktree's skill that leads out of the worktree. A worktree's skill whose folder or
`SKILL.md` is a link out of the worktree holds the task. A `skills_path` that is not a folder holds the task.

A Copilot worker's copy of a `skills_path` skill is in a `deck-skills` folder too, but in the task's folder in the
deck's home. Its `.claude/skills` comes first in `COPILOT_SKILLS_DIRS`, the comma-separated list of folders Copilot loads
added skills from, ahead of any list your `pass_env` gives it, and every later turn of the session gets it
too, as does the terminal **Attach** opens on the session. A deck home whose path has a comma holds the task, since Copilot splits the list there. Copilot loads
the worktree's skills itself, so a skill found anywhere else is told by its name alone. Copilot runs a
project skill, one of its own (`~/.copilot/skills`, `~/.agents/skills`) or a plugin's over an added one of
the same name, and has no other name for the added one, so the copy is named `deck-skills-<name>`, in its
folder and in its `SKILL.md`'s `name:`, and the session is told to use that name. The name is cut to the 64
characters Copilot takes, and when a project skill or one of Copilot's own already has it, as its folder's or
its `SKILL.md`'s name, it ends in `-2`, `-3` and on instead. A plugin's skill runs as `<plugin>:<name>`, so the
deck does not look among them.

Claude Code runs a managed skill over its own folder's, that over the project's of the same name, and each
over one in an added folder, which then runs as `deck-skills:<name>`. The project's are the worktree's, or the
main checkout's when the worktree has no `.claude/skills`. So when a skill of a later place has the same name,
the deck tells the session `deck-skills:<name>`, and a worktree's skill that a managed or Claude Code's own
skill would hide is delivered as a copy too. That name needs Claude Code 2.1.309 or later.

## Board status

The Status a task gives its card. A `[board_status]` table sets it for every board; a
`[board_status."<owner>/<number>"]` table sets it for one.

| Setting | Default | When |
|---|---|---|
| `queued` | `In progress` | Run on a card, or a task queued for an issue |
| `accepted` | `In review` | Accept opened the pull request |
| `merged` | `Done` | The pull request merged |

```toml
[board_status]
merged = "Shipped"

[board_status."octo-org/3"]
accepted = "Review"
```

## Board area

The field that holds a ticket's area, such as Docs, Engine or Art: the part of the project it belongs to. Projects name
that field differently and most boards have none, so each board names its own in a `[board_area."<owner>/<number>"]`
table, and there is no setting for every board. GitHub names ignore
case, so two tables whose names differ only in case are refused.

| Setting | Default | What it does |
|---|---|---|
| `field` | empty | The name of the board's single-select field that holds a ticket's area, spelled as on GitHub. Empty, or a board with no table: the board has no area field |

```toml
[board_area."octo-org/3"]
field = "Part"
```

The Settings tab lists each Projects board under **Board area**, with the single-select fields the deck last read from
it, and **None**. The fields your settings name as the board's Status, Priority and Size (`board_fields`) are not
offered. A board whose fields the deck has not read yet has a text box instead: open the board once to choose from its
fields, or type the name. A saved name that is no longer a field of the board is marked **not on the board**, and stays
until you change it. A saved name that is one of those three is shown as **not offered**, whether or not the board has a field of
that name: choose another field, or **None**.

Or from a terminal:

```sh
python3 -m deck config set '{"scope": "board_area", "board": "octo-org/3", "key": "field", "value": "Part"}'
```

This field is also the one the deck writes when a card's area is set or cleared, or a new issue is given one,
[on the board](board.md#a-tickets-area) or through [the API](api.md#the-board). With `field` empty, no such write is made.

A name the board has no such field for is not refused when you set it: the board reads as if it had no area field, and
says so above its cards, and an area write is refused. So is one while `field` names the board's Status field.
[A ticket's area](board.md#a-tickets-area) says what the board does with it.

## Usage limits and slots

The deck reads the usage windows (5-hour and 7-day) of the agents your projects' roles name, and of no
other: with every project on Copilot, which reports none, it reads nothing and holds nothing. An agent a
project names that is not installed is listed under **Setup**, with the command that installs it. **Usage limits**
at the bottom of the sidebar, closed until you open it, shows each as a bar, marked where new work stops
(`stop_at_percent`). Each agent's windows gate only its own stage:

- **The worker's windows** gate new worker sessions. While one is that full, no queued task starts; a
  review can still start.
- **The reviewer's windows** gate new reviews. While one is that full, a finished change waits before its
  review, holding no slot; queued tasks can still start.

When queued work waits, the top of the sidebar says why: the pause, full slots, or a window, with when it resets. It
also says when the reviewer's window holds reviews. A review that waits for anything else says so on its own task under
**Working**.

A session that hits a usage limit mid-task stays under Working, marked *Rate limited*. Once a later
reading shows room, the deck resumes it under its own id. It tries again after 10 minutes, then twice as
long each time, up to an hour, and wakes nothing while the queue is paused.

## The extension

User settings only, for the first six: a repository's `.vscode/settings.json` cannot change which deck
gets the sign-in token, which deck home it pairs with, or what Start and the terminal run.

| Setting | Default | What it does |
|---|---|---|
| `finkydeck.url` | `http://127.0.0.1:8770` | Where the deck serves. Use 127.0.0.1: the deck answers only that address. The extension refuses any URL but `http://127.0.0.1`, `http://[::1]` or `http://localhost` with a port, and sends it nothing, so the sign-in token never leaves the machine |
| `finkydeck.home` | empty: `FINKYDECK_HOME`, or `~/.finkydeck` | The deck's home folder |
| `finkydeck.claudeCommand` | `claude` | What the attach terminal runs for Claude Code, as `<command> attach <id>`. A worker that runs a turn per command opens with its own resume command, once its turn has ended |
| `finkydeck.deckDirectory` | empty: the deck the extension carries | A checkout of this repository for Start to run, for development |
| `finkydeck.python` | empty: the first Python 3.11 or newer found | The Python that runs the deck |
| `finkydeck.path` | empty | More folders the deck looks for its commands in, as a list: each a full path or one that starts with `~/`. See below |
| `finkydeck.pollSeconds` | `15` | How often the extension reads the deck while it has no live event stream |
| `finkydeck.notify` | on | Show a notice when a task newly needs you |
| `finkydeck.startTimeoutSeconds` | `15` | How long Start waits for the deck to answer, and Stop for it to let go of its port |
| `finkydeck.boardPollSeconds` | `60` | How often an open, visible board is read again, besides each change the deck reports |
| `finkydeck.doneShown` | `20` | How many of the newest cards the board's Done column shows before **Show all** |
| `finkydeck.laneDoneShown` | `3` | Grouped by epic or area, how many cards each band's Done shows before **Show all** |

With `finkydeck.python` empty, or naming a Python older than 3.11, the extension takes the first 3.11 or
newer among `python3.14` … `python3.11` on `PATH`, Homebrew's `python3`, uv's `~/.local/bin/python3`, and
`python3`.

VS Code opened from the Dock, or reopened at login, has a short `PATH` without the folders your shell profile
adds. On macOS, then, the extension starts the deck with VS Code's `PATH` and, after it, the folders of
`finkydeck.path`, then `~/.local/bin`, Homebrew's `/opt/homebrew/bin` and `/opt/homebrew/sbin`, and
`/usr/local/bin`. Each is added once, and only when it exists. The extension does not run your shell to ask for
its `PATH`: name a folder that a version manager such as nvm or asdf uses in `finkydeck.path`, then restart the
deck. Windows gives VS Code your own `PATH`, which the deck gets as it is. A deck the LaunchAgent starts has the
`PATH` that `deck install` wrote, whatever `finkydeck.path` says; the next section changes it.

### The LaunchAgent's PATH

`deck install` writes the `PATH` of a deck that starts at login from the terminal it runs in. To change it, open a
terminal that finds the missing command, and check there that the LaunchAgent's own deck runs, with the folder,
Python and deck home its file names:

```sh
plist=~/Library/LaunchAgents/local.finkydeck.plist
cd "$(plutil -extract WorkingDirectory raw "$plist")"
export FINKYDECK_HOME="$(plutil -extract EnvironmentVariables.FINKYDECK_HOME raw "$plist")"
python="$(plutil -extract ProgramArguments.0 raw "$plist")"
"$python" -m deck doctor
```

This changes nothing. Only once doctor runs and finds the command, unload the LaunchAgent and install it again, in
the same terminal:

```sh
launchctl bootout "gui/$(id -u)/local.finkydeck"
"$python" -m deck install
```

## Kept as constants

Some limits are not settings, on purpose: the security bounds (the 1 MB request body, the diff, report
and body caps, at most 8 event streams, the id patterns, listening on 127.0.0.1 only), the event stream's
timing, the 2 seconds after which the deck logs a [slow request](api.md#slow-requests), and the task state machine.
