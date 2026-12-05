# Settings

FinkyDeck has two kinds of settings:

- **The deck's settings** live in `config.toml`, in the deck's home folder (`~/.finkydeck`, or
  `FINKYDECK_HOME`). They say what the deck runs, how often, and for which projects.
- **The extension's settings** are VS Code settings named `finkydeck.*`. They say where the deck is and
  how the extension starts and reads it.

[`config.example.toml`](../config.example.toml) lists every deck setting with its default and a one-line
help. It is generated from the deck's own schema, so it never drifts from the code.

## Changing `config.toml`

- **In VS Code:** **FinkyDeck: Settings** (the gear in the sidebar) opens a tab with four parts: Deck,
  Projects, Board status and Extension. A field saves when you change it. A refused value shows its
  reason under the field and nothing is written.
- **From a terminal:** `python3 -m deck config get` prints the file's path and its problems;
  `python3 -m deck config set '{"scope": "deck", "key": "max_parallel", "value": 4}'` changes one value
  (`"value": null` goes back to the default); `python3 -m deck config remove-project <name>` drops a project.
- **By hand:** edit the file. A running deck reads it again on the next change from the Settings tab, or
  when it starts.

The tab and `deck config` check each value against the schema, then ask a running deck to read the file
again (`POST /api/config/reload`). Every setting applies at once except `port`, which waits for a
restart. Each write rewrites the file: values you set stay uncommented, the rest are written as commented
defaults, and the previous file is kept as `config.toml.bak`. Comments you added by hand are not kept.

`config.toml` holds no secrets. A value shaped like a token or key, or a key named like one (`*token*`,
`*password*`, `*secret*`, `*api_key*`), is refused when it is set and when the deck loads the file.

## The deck

### Work

| Setting | Default | What it does |
|---|---|---|
| `max_parallel` | `3` | Sessions, test runs and reviews running at once. A session waiting for your answer holds no slot |
| `stop_at_percent` | `75` | No new work starts once a usage window is this full. Running sessions are never interrupted |
| `stage_minutes` | `90` | A working session is stopped after this long; time spent waiting for you does not count |
| `review_rounds` | `3` | Revision rounds (failed tests or reviewer findings) before the work comes to you as it is |
| `codex_model` | empty | The model the Codex reviewer uses; empty is Codex's own default |
| `codex_effort` | empty | The reviewer's reasoning effort; empty is the model's default |
| `codex_recheck_effort` | empty | The reviewer's effort when it checks a revision against its earlier findings; empty is `codex_effort` |
| `revise_on` | `warning` | The least serious finding that sends work back for a revision; `critical` sends back only critical ones |
| `port` | `8770` | The port the deck's API listens on, on 127.0.0.1. Applies after a restart |

### Timing

| Setting | Default | What it does |
|---|---|---|
| `loop_seconds` | `20` | How often the deck moves its tasks along |
| `limits_often_seconds` | `300` | How old a usage reading may be while VS Code is connected or work is queued |
| `limits_idle_seconds` | `1800` | How old a usage reading may be otherwise |
| `night` | `20:00-08:00` | At night, a window that resets before morning may be used up completely; empty turns this off |
| `test_timeout_minutes` | `20` | A project's test run is stopped after this long |
| `codex_timeout_minutes` | `30` | A review is stopped after this long |
| `unblock_give_up_minutes` | `60` | After a merge, how long the deck keeps trying to unblock the tickets that waited on it |
| `keep_finished_days` | `30` | A finished task's folder (report, test output, reviews) is removed after this many days; `0` keeps it |

### Board

See [the board](board.md) for what these change.

| Setting | Default | What it does |
|---|---|---|
| `board_watch_seconds` | `120` | A board stays watched this long after VS Code last read it |
| `board_check_seconds` | `30` | How often a watched board is checked for changes, at 1 GitHub API point each |
| `board_full_minutes` | `15` | A watched board is read whole at least this often |
| `board_list_minutes` | `10` | How often the list of boards is read again |
| `board_fields.status` | `Status` | The board's single-select field that holds a card's column |
| `board_fields.priority` | `Priority` | The organization's issue field that holds Priority |
| `board_fields.size` | `Size` | The board's single-select field that holds Size |

### Labels

The labels the deck reads on issues and writes to them.

| Setting | Default | What it marks |
|---|---|---|
| `labels.blocked` | `blocked` | An issue that waits on others; Run refuses it |
| `labels.parked` | `parked` | An issue set aside; Run refuses it |
| `labels.ready` | `ready-for-agent` | A ticket whose blockers have all closed; the deck adds it after a merge |
| `labels.guarded` | `guarded` | A ticket a person should start; Run ready and Keep going leave it to its own Run |
| `labels.research` | `kind:research` | A research issue |
| `labels.implementation` | `kind:implementation` | An implementation issue, run as development |
| `labels.spike` | `kind:spike` | A spike, run as development |
| `labels.decision` | `kind:decision` | A decision for the owner |
| `labels.section` | `section:` | The prefix of a research epic's section label, such as `section:C` |

## Projects

Each project is a `[projects.<name>]` table. **FinkyDeck: Add workspace folder as project**, or
`python3 -m deck add-project <path>`, writes one. Only `path` is required.

| Setting | Default | What it does |
|---|---|---|
| `path` | none | The project's git checkout. Its `remote` must be on GitHub |
| `base` | `origin/main` | What a task's branch starts from, and the pull request's base |
| `notes_dir` | `docs/research` | Where research notes are written |
| `test` | empty | The command a development task must make pass, such as `make test` |
| `prepare` | empty | Runs before the tests, with the network open. Give it a command that runs no code from the worktree, such as `uv sync --locked --no-install-project --no-build` |
| `review` | `true` | Send finished work to the reviewer. With it on and Codex missing, the task waits, naming the install command |
| `permission_mode` | `auto` | The permission mode of the worker's background sessions |
| `sandbox_read` | `[]` | More folders under your home that the tests may read |
| `add_dirs` | `[]` | More folders the worker's sessions may read |
| `settings` | empty | A worker settings file, inside the deck's home, that the sessions load |
| `remote` | `origin` | The git remote tasks fetch from and push to |
| `merge_method` | `squash` | How Merge merges a pull request: `squash`, `merge` or `rebase` |
| `branch_prefix` | `deck/` | What a task's branch name starts with |
| `issues_repo` | empty | The repository the project's tickets come from, when it is not the project's own. Setting it makes the project public: see [public code, private issues](public-private.md) |

### Workflows, models and effort

Each kind of task can run one of the project's own skills in place of the deck's brief, and each can run
on its own model and effort. The kinds are `research`, `dev`, `spec`, `tickets` and `decision`; models
and effort also take `command` (any other task) and `revise` (a revision round after failed tests or
the reviewer's findings, which can run on a cheaper model than the first).

| Setting | What it sets |
|---|---|
| `workflows.research`, `workflows.dev`, `workflows.spec`, `workflows.tickets`, `workflows.decision` | The skill that runs that kind of task. Empty runs the deck's brief; spec and decision tasks need one |
| `models.research`, `models.dev`, `models.spec`, `models.tickets`, `models.decision`, `models.command`, `models.revise` | The worker model: an alias such as `opus` or a full id. Empty is the worker's default; for `revise`, the stage's own |
| `efforts.research`, `efforts.dev`, `efforts.spec`, `efforts.tickets`, `efforts.decision`, `efforts.command`, `efforts.revise` | `low`, `medium`, `high`, `xhigh` or `max`. Empty is the model's default; for `revise`, the stage's own |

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

## Usage limits and slots

Before it starts queued work, the deck reads the worker's and the reviewer's usage windows (5-hour and
7-day). The sidebar shows each as a bar, marked where new work stops (`stop_at_percent`). While a window
is that full, nothing new starts; a finished change that waits for a full reviewer window holds no slot.
When queued work waits, the sidebar says why: the pause, full slots, or a window, with when it resets.

A session that hits a usage limit mid-task stays under Working, marked *Rate limited*. Once a later
reading shows room, the deck resumes it under its own id. It tries again after 10 minutes, then twice as
long each time, up to an hour, and wakes nothing while the queue is paused.

## The extension

User settings only, for the first five: a repository's `.vscode/settings.json` cannot change which deck
gets the sign-in token, which deck home it pairs with, or what Start and the terminal run.

| Setting | Default | What it does |
|---|---|---|
| `finkydeck.url` | `http://127.0.0.1:8770` | Where the deck serves. Use 127.0.0.1: the deck answers only that address |
| `finkydeck.home` | empty: `FINKYDECK_HOME`, or `~/.finkydeck` | The deck's home folder |
| `finkydeck.claudeCommand` | `claude` | What the attach terminal runs, as `<command> attach <id>` |
| `finkydeck.deckDirectory` | empty: the deck the extension carries | A checkout of this repository for Start to run, for development |
| `finkydeck.python` | empty: the first Python 3.11 or newer found | The Python that runs the deck |
| `finkydeck.pollSeconds` | `15` | How often the extension reads the deck while it has no live event stream |
| `finkydeck.notify` | on | Show a notice when a task newly needs you |
| `finkydeck.startTimeoutSeconds` | `15` | How long Start waits for the deck to answer, and Stop for it to let go of its port |
| `finkydeck.boardPollSeconds` | `60` | How often an open, visible board is read again, besides each change the deck reports |
| `finkydeck.doneShown` | `20` | How many of the newest cards the board's Done column shows before **Show all** |
| `finkydeck.laneDoneShown` | `3` | With **Group by epic**, how many cards each epic's Done shows before **Show all** |

With `finkydeck.python` empty, or naming a Python older than 3.11, the extension takes the first 3.11 or
newer among `python3.14` … `python3.11` on `PATH`, Homebrew's `python3`, uv's `~/.local/bin/python3`, and
`python3`.

## Kept as constants

Some limits are not settings, on purpose: the security bounds (the 1 MB request body, the diff, report
and body caps, at most 8 event streams, the id patterns, listening on 127.0.0.1 only), the event stream's
timing, and the task state machine.
