# The deck's API

The deck serves a JSON API under `/api/` on `127.0.0.1`, at the `port` in `config.toml` (8770 by
default). The VS Code extension is its client; the API is documented so you can script the deck and
debug it. There is no web page: `GET /` says only where the deck is used from, and every other path
outside `/api/` is 404.

## Signing in

- The deck answers only requests addressed to `127.0.0.1:<port>`; any other `Host` gets 400.
- Every call needs `Authorization: Bearer <token>`. The deck keeps only each token's salted scrypt hash,
  in `token.hash` in its home. A token it does not know gets 401.
- The extension makes its own token and pairs it. To call the API from a terminal, pair a token of your
  own under its own label; `deck pair` reads it on standard input, never from its command line:

```sh
TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf '%s' "$TOKEN" | python3 -m deck pair --label cli
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/api/state
python3 -m deck pair --revoke cli    # when you are done
```

At most 4 labels are paired at once; `python3 -m deck pair --list` names them.

## Requests and answers

- A POST body is a JSON object of at most 1 MB, or empty. Anything else gets 400 or 413.
- A refusal is 409 with `{"error": "..."}`, saying why in words you can show a person.
- Text from sessions, tests and reviews, and the deck's own errors, are redacted before they are
  served (see [SECURITY.md](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/SECURITY.md#redaction)). Board rows, [saved views](#saved-views) and the `file` call
  serve their text as it is.

### The deck's log

A deck that VS Code or the LaunchAgent started writes its log to `deck.log`, in the deck's home (`~/.finkydeck`),
which **FinkyDeck: Show the deck's log** opens. A deck you run with `python3 -m deck serve` writes it to that
terminal's standard error instead. A request that is answered soon and not refused leaves no line.

### Refused requests

A refused request leaves one line, with its method, route and status. For a POST that got 409, such as an Accept or a
Merge, the line ends with the reason:

```text
127.0.0.1 - - [05/Jan/2027 10:12:41] "POST /api/task/12/accept" 409 Task 12 is held; this needs ready
```

- It is the `error` of the answer on one line, cut at 300 characters.
- A secret in it is shown as `«redacted:<kind>»`, and text that matches a project's
  [deny list](public-private.md#the-deny-list) as `«redacted:deny-list <project>.txt»`. The answer itself is not changed.
- *Reason left out* means that a deny list could not be read, so the deck could not check the reason against it.
- A refused POST that was also [slow](#slow-requests), or whose client had gone, still has one line, which ends with
  that in brackets: `(took 9.4 s; the client had gone before the answer)`.

### Slow requests

A request that takes 2 seconds or more leaves one line in [the deck's log](#the-decks-log) (a POST that got 409 has it on
its [refusal's line](#refused-requests)):

```text
127.0.0.1 - - [05/Jan/2027 10:12:41] "POST /api/task/12/merge" 200 took 9.4 s
127.0.0.1 - - [05/Jan/2027 10:12:41] "GET /api/task/12" 200 took 8.7 s; the client had gone before the answer
```

- It has the time the answer was ready, the method, the route, the status and how long the request took, waiting
  included. It never has the query, a header or a body, and a string shaped like a token is hidden in the route.
- *the client had gone before the answer* means that whoever asked had hung up, as the extension does after 8 seconds
  on most reads. What the request did still stands. Such a line is written however short the request was.
- The deck does one thing to its tasks at a time, so a read of one task waits for an accept or a merge that waits for
  git or GitHub. The slow `POST` beside a slow `GET`, at the same time, is then the cause. `GET /api/state` waits for neither.
- An event stream stays open by design and leaves no line.

## The deck

| Call | What it does |
|---|---|
| `GET /api/state` | Every task, the queue, the projects, this deck process (pid, start time, checkout, version, whether launchd runs it) and the usage windows of the agents the projects' roles name; `runner.missing` lists those of them that are not installed, each `{name, label, install}`. Each task carries its status line, the `actions` it allows and, once the deck has linted it, `lint`: `{passed, round, seconds, skipped}` of its last lint run. `skipped` is true when the system has no sandbox to run the command in, and such a run counts as passed. A task never linted has no `lint` key. A queued task also carries `queue_reason`: why that task is not starting, where `runner.queue_reason` speaks for the queue as a whole |
| `GET /api/searched` | `{missing, folders}`: the agents the projects' roles name that this deck process does not find now, as in `runner.missing`, and the folders of the PATH it looks for commands in. **Check setup** shows both. No answer about the state or a task holds them |
| `GET /api/events` | Server-Sent Events: `event: <topic>` with `data: {"rev": n}` whenever `tasks`, `status`, `limits`, `signin`, `boards` (the repositories whose boards `GET /api/boards` lists) or a board (`board:<owner>/<n>`) changes, and a `: ping` comment every 15 seconds. An event says only what changed; read it again. At most 8 streams are open at once, and a ninth gets 429. The stream ends when the deck stops |
| `POST /api/pause`, `POST /api/resume` | Stop or restart taking queued work. Running work goes on |
| `POST /api/config/reload` | Read `config.toml` again and apply every setting a running deck can change. Answers `{applied: [{scope, key}], restart: [key]}`; `restart` names changes that wait for the next start. A file the deck would refuse gets 409, and the deck keeps what it had |
| `POST /api/shutdown` `{force?}` | Stop the deck. Without `force`, it answers 409 with the `busy` tasks while a test run or review would be cut short; with it, those end with the deck and run again after it starts |

## Signing in to GitHub

The deck signs in to GitHub with the device flow of the GitHub App that `github_app_client_id` names, and
keeps the tokens in your login Keychain, or on Windows in Credential Manager. No answer carries a token or the device code. With no client id
set, `POST /api/signin` answers 409, and a reload of `config.toml` that sets or clears it raises the `signin`
event.

| Call | What it does |
|---|---|
| `GET /api/signin` | `{signed_in, expires, refresh_expires, app, pending, error}`: whether the Keychain holds a sign-in and when its access and refresh tokens lapse (epoch seconds, `null` when they do not), whether `github_app_client_id` is set (never the id itself), the `{user_code, verification_uri, expires}` to show while a sign-in waits, and why the last one ended without one, kept in the deck's home until another starts or is kept |
| `POST /api/signin` | Start a sign-in, or show the one that waits. Show the `pending.user_code` and open its `verification_uri`; the deck polls GitHub until the code is entered or lapses, then raises the `signin` event |
| `POST /api/signout` | Drop the tokens from the Keychain and stop a sign-in that waits |
| `POST /api/app` `{org?, name?, replace?}` | Open a one-shot page on 127.0.0.1 that creates your account's GitHub App, or `org`'s, from a manifest, and answer `{url, expires}`: open `url` in a browser. Once GitHub sends the App back, its private key goes to the login Keychain, `github_app_id`, `github_app_client_id` and `github_app_slug` are set, and the deck raises the `signin` event; the page then links to the App's settings, where you tick Enable Device Flow, and to its install page. With an App set already, by `github_app_client_id` or by `github_app_id` alone, it answers 409 unless `replace` is `true`. A newer call stops the page an earlier one opened |
| `GET /api/signin/board` | The sign-in for the Projects boards of personal accounts: `{signed_in, private, app, expired, pending, error}`. `private` says it covers private repositories too, `app` whether `github_oauth_client_id` is set, `expired` that GitHub refused the last one and it was dropped; `pending` and `error` are as above |
| `POST /api/signin/board` `{private?, changed?}` | Start that sign-in with your OAuth App, asking for the `project` scope, or with `private` for `project` and `repo`. With `changed`, start none: `deck board` has kept or dropped a token, so the boards are read again. A token itself is never sent here |
| `POST /api/signout/board` | Drop that sign-in's token from the Keychain, and the boards read with it |
| `GET /api/signin/access` | `{signed_in, expired, error, install, projects}`: `projects` holds `{project, repo, owner, account, problem, url}` answers. `problem` is `not_selected` (the installation's repository list leaves the repository out), one answer per repository; or, one answer per owner, naming all its projects and repositories joined by `, `, `not_installed` (on your own account, or an organization your list of memberships says you own, a list the App needs no permission to read), `not_visible` (you can see no installation on the owner: it is not installed, or gives you no repository), `no_projects` (the installation lacks write access to the organization's Projects), `no_issue_fields` (it lacks the organization's Issue fields permission, read or write, so a board shows no Priority; an App made before the deck asked for it gets it from its owner in the App's settings first, then by accepting the request on the installation) or `user_board` (the owner is a personal account, whose own Projects boards take the sign-in of `GET /api/signin/board`). An installation that lacks both permissions has an answer for each, and a personal account on which you see no installation has `user_board` beside that. A repository with no problem at all has an answer whose `problem` is empty. `url` is the installation's settings page, `install` the App's install page when `github_app_slug` is set, and `expired` says GitHub refused the sign-in or it could not be refreshed |

## Tasks

| Call | What it does |
|---|---|
| `POST /api/task` `{project, kind, title, prompt, issue?}` | Queue a task, as the New task form does. `kind` is `research`, `dev`, `spec`, `decision` or `command`; `issue` is an optional issue number |
| `GET /api/task/<id>` | One task with its report, the reviewer's findings, test run, tickets, brief and your answers. Once this round's lint run has ended, `lint` also has its `command`, exit `code` (`null` when it has none, as for a skipped run) and `output`, redacted. `attempts` lists what each session and review asked for and ran on ([Attempts](#attempts)). `notes` holds what else to know about the task, one line each, and `run_notes` those of them that only record how its rounds ran, which the task page folds under **Run details**. `findings` holds only the reviewer's. `proposals` holds the [tickets a research task proposes](workflows.md#research): `{round, problem, items}`, each item with the fields of its file and `ticked`; `problem` says why there is no list, and is empty when there is one. It is `null` for a task that has handed none back |
| `GET /api/task/<id>/log` | The worker session's output, redacted. For Copilot, every turn, oldest first: when it began and how it ended, your words to it, what Copilot said, one line per tool call, and its errors |
| `GET /api/task/<id>/changes` | The files changed since the task's base commit, untracked ones too, with lines added and removed |
| `GET /api/task/<id>/file?side=base\|work&path=` | One changed file, as it was at the base commit or as it is in the worktree. Links, `..`, absolute paths and files over 1 MB are refused |
| `POST /api/task/<id>/accept` | Push the branch and open the pull request. Refused with 409, holding the task, when only you can push the branch: it changes a GitHub Actions workflow, is new and behind a workflow change on its base, or GitHub refused the push over one. The reason names the `git push` to run. Also refused with 409, holding the task, when a commit a research branch would push holds its [list of proposals](workflows.md#research): nothing is pushed, and **Retry** has a session rewrite those commits. Do not push that branch yourself |
| `POST /api/task/<id>/revise` | Send ready work back for one round, or work held because [the environment of its lint or test run failed](workflows.md#when-the-environment-fails). Pass `{"note":"what to change"}` (up to 4,000 characters). You can omit the note when this round has a failed lint run, failed tests or findings to pass on. |
| `POST /api/task/<id>/merge` | Merge the pull request with the project's `merge_method`. In a repository that allows auto-merge, GitHub merges it once its required checks pass, and the task stays open until then. Elsewhere it is a plain merge, which fails while the checks still run. A pull request that changes a GitHub Actions workflow is refused with 409 and stays open: merge it on GitHub |
| `POST /api/task/<id>/reject` | Stop the work, [a lint run, tests or a review under way](workflows.md#rejecting-work-under-way) included, and remove the worktree; the branch stays, so nothing committed is lost. The answer can take some seconds. When a process could not be stopped, the task's `status` names it, and the task counts in `runner.in_use` until it ends |
| `POST /api/task/<id>/retry` | Try a held task again. One held because the environment of its lint or test run failed is queued to run it again once a slot is free, with no session. One held for your push is ready again, with no session: **Accept** then finds your commit on the remote and pushes nothing |
| `POST /api/task/<id>/resolve` | Queue a session that merges the pull request's base into the branch and resolves the conflicts |
| `POST /api/task/<id>/fix` | Queue a session that fixes the pull request's failing checks |
| `POST /api/task/<id>/close` | Finish a command task whose session has stopped; refused while its worktree holds work that would be lost |
| `POST /api/task/<id>/answer` `{words}` | Send your words (up to 4,000 characters) to a session that ended its turn on a question, or that replied, as its next turn. Only for an agent that asks between turns; Claude Code is answered in its own session |
| `POST /api/task/<id>/cut` | From a merged spec, queue the project's tickets skill (`workflows.tickets`) to cut it into tickets |
| `POST /api/task/<id>/ticket` `{title}` | Create an issue from a research report and queue its development |
| `POST /api/task/<id>/proposals` `{round, index, ticked}` | Keep with the task whether you want one of its proposals: `index` is its place in `items`, from 0. Refused with 409 when `round` is not the one of the list the task has now. Creates no issue |

### Attempts

`attempts` in `GET /api/task/<id>` has an entry for each session and review the deck started for the task, newest
first, and one for each review it skipped. An entry keeps what it was started with, whatever the settings say later.
A task whose worker started before the deck kept them, and has started none since, also lists that session's request,
with no `source`, `stage` or `round`:

| Field | What it holds |
|---|---|
| `role`, `agent`, `stage`, `round`, `at` | `worker` or `reviewer`, the agent, what it was for (the task's kind, `tickets`, `revise`, `fix`, `resolve`, `review` or `recheck`), the round and when it started |
| `model`, `effort` | What the deck asked for; empty is the agent's own default |
| `source` | `{model, effort}`: the setting each came from, such as `models.dev`. A reviewer on the worker's agent that names no model takes `the worker's model`, the worker's setting or `Claude's user settings` |
| `observed` | What it was seen to run on, or `null` when nothing shows it: `main`, a `{model, effort}` for each change within the session, and `helpers`, `{role, ran, sessions}` for the subagents. An effort the agent did not report is empty |
| `skipped` | Why a round got no review, else `null` |
| `title`, `facts` | The same in words: a heading, and `[label, text]` pairs, which the task page shows |

What each agent shows of an attempt, read once it ends:

| Attempt | Model | Effort |
|---|---|---|
| Claude Code session | Its own replies in the transcript | The same replies, when they name one |
| Copilot session or review | Its usage events, and its own messages in the turn's events for calls with none | Its usage events, when it prints them |
| Claude Code review | The one model whose tokens the result counts; unknown when it counts several | Unknown |
| Codex review | Unknown: `codex exec` does not report it | Unknown |

A review that fails or runs out of time keeps what its output showed. An approval does not make an unknown model known, and the deck never fills one in from what it asked for.

## The board

See [the board](board.md) for what these do in VS Code. A board item is acted on only when it is on a
board the deck has read, and an option only when it is one of that board's.

| Call | What it does |
|---|---|
| `GET /api/boards` | The boards of the configured repositories' owners: `{boards: [{key, id, owner, number, title, url, closed, updated, repos}], problems}`. An organization's are its GitHub Projects, with the key `<owner>/<number>`. A personal account has one for each of its repositories whose issues a project works, with the key `<owner>/repo:<name>`; its `number` is `repo:<name>`, here and in the calls below. Its own GitHub Projects follow while the deck is signed in for them. The list is read again after a sign-in or sign-out, and once a project's issues repository is added, changed or removed |
| `GET /api/board?owner=&number=` | One board as last read: its fields with their option ids, its items, when it was synced, your GitHub login (`viewer`), the epics (`keep_going`) and the projects (`keep_projects`) with Keep going on, `destinations`: `{<owner/name>: {<kind>: [{project, path, repo}]}}`, where a run of each kind on each repository's issues may work, its pull request opening in `repo`, the default first, `hidden`: `null`, or on a personal account's Projects board `{count, widen}`, how many items its sign-in may not read (of those read, on a board read in part) and whether one that covers private repositories could, `signin`: `null`, or on such a board a mark that is another after each sign-in for it and is no part of the token, so a client drops the answers to writes it made under an earlier one, and `notice`: empty, or sentences about a board read in part or an [area field](settings.md#board-area) the board does not have. When the GitHub App lacks the organization's Issue fields permission, the board is read without its Priority field: `fields.priority` and each item's `priority` and `priority_id` are `null`, and `notice` names the permission and the page it is granted on. A Projects board of more than 5,000 items has the first 5,000, and a personal account's issues board of more than 5,000 issues the newest 5,000: `notice` then says how many were read and how many there are, after the permission when both hold. `partial` is then `true`, and every count made from `items` is partial; it is `false` on a board read whole. Reading a board keeps it watched for `board_watch_seconds`. A 409 with `unreadable: true` says the deck holds nothing of a personal account's Projects board that its sign-in now may read, as after a sign-out: a client drops what it shows of it |
| `POST /api/board/item` `{owner, number, repo, title, body?, kind?, priority?, parent?, status?, area?, start?, destination?}` | Create an issue on the board, labelled with its kind, with its Priority and parent, then set its Status and `area`, an option of the board's [area field](settings.md#board-area). An option the board lacks is refused (409) before the issue is made; a Status or an area that could not be set afterwards is named in the answer's `problems`. `start` (`research`, `dev` or `decision`) runs it at once, in `destination` as for a run. Once GitHub has made the issue the answer is 200, so a client never creates it twice |
| `POST /api/board/move` `{item, status_id, from?}` | Set a card's Status (`null` clears it). The answer's `from` is the Status it had, for Undo: `null` when it had none, or on a personal account's board when the issue had no column label. The `from` you send is checked to be one of the board's options and is not compared with the card's Status, so it guards no write against a change made elsewhere |
| `POST /api/board/priority` `{item, option}` | Set an issue's Priority (`null` clears it). On a board read without its Priority field, refused with a message that names the permission the GitHub App lacks |
| `POST /api/board/area` `{owner, number, item, option, from}` | Set the option a card has in the board's [area field](settings.md#board-area) (`null` clears it), and answer with the card as read again, as `{row}`. `from` is the `area_id` you saw on the card, `null` for none. Both must be sent. The setting alone says which field is written: the call takes no field. It is refused, and nothing is written, when the board names no area field or no longer has it on GitHub, when the field it names is the one that holds the Status, when `option` is not one of that field's, when the card is not on that board, when the card has another area by now than `from`, and on a personal account's board of a repository's issues |
| `POST /api/board/run` `{item, kind, takeover?, destination?, offered?}` | Run a card as `research`, `dev` or `decision`: read it again, set its kind label, assign it to you and queue its task. Someone else assigned gets 409 with `assignees`; send those logins back as `takeover` to unassign them. `destination` is one of the board's `destinations` for the card's repository and kind, sent back unchanged; without it the task runs in the first. One the deck would not list now gets 409, and so does a guarded issue with several and none sent. Any but the first adds the guarded label. `offered` `{board, signin, viewer, status_id}` comes with a run [offered after a move](board.md#acting-on-a-card): what the board's answer said then. It is refused unless the card, as read again, is still on that board under that sign-in, in the Status of queued work, of that kind, and neither guarded, blocked, parked, waiting on a blocker nor worked by an open pull request. GitHub is asked then who is signed in and whether each of the card's blockers is closed, and the run is refused when it cannot say. The issue is then read and edited with that sign-in's token. Before each of these requests the deck checks that the token is still the same, and refuses the run when it is not: another account's sign-in, a sign-out or a token refresh. A request already sent can still succeed, and a change after the last one goes unnoticed: the task is queued and the call succeeds. A refusal undoes nothing, so the labels and assignees already changed stay |
| `POST /api/board/run-ready` `{epic, items}` | Start as development each of `items` (1 to 50) that Run ready would still start under the epic. Answers `{started, skipped: [{item, number, reason}]}` |
| `POST /api/board/keep-going` `{epic, on}` | Switch Keep going on or off for an epic. Answers `{keep_going}` |
| `POST /api/keep` `{project, on}` | Switch Keep going on or off for [all the epics of a project](board.md#keep-going-for-a-whole-project), by the name it has in `config.toml`. Answers `{keep_projects}`, every project switched on. Switching it on is refused (409) while no board the deck has read has an open epic of the project; switching it off works without one |
| `POST /api/board/spec` `{item, phase}` | Queue the spec of a finished research epic, for one phase |
| `GET /api/board/views?owner=&number=` | The board's [saved views](#saved-views): `{views: [{id, name, state, updated}]}`, in the order they were first saved |
| `POST /api/board/views` `{owner, number, action, id?, name?, state?}` | Save, rename or delete [one of them](#saved-views). Answers `{id, views}`: the view's id and the board's views as they are now |

A board row has `item`, `type` (`ISSUE`, `PULL_REQUEST` or `DRAFT_ISSUE`), `issue_type` (the issue's type, such as
`Bug`, on a personal account's board; else `null`), `number`, `repo`, `title`,
`state`, `status`, `priority`, `size`, `iteration`, `assignees`, `labels`, `milestone`, `parent`, `sub`
(sub-issues total and completed), `prs`, `updated`, `trusted` (written by the repository's owner, members
or collaborators), `url` and the first 4 KB of `body`, plus the deck's own `project`, `kind`, `task`,
`actions` and `flow` (where an open ticket stands: ready, blocked by what, parked or guarded). A closed issue's
`flow` is `{"needs_owner": false}` and nothing else; an epic, a pull request and a draft have `null`. In an open
ticket's `flow`, `needs_owner` is `true` when the issue has the label
[`labels.owner`](settings.md#labels) names, so it waits for your decision. It changes neither `state` nor `batch`:
a ticket can be blocked and wait for you. `batch` says whether Run ready on its epic starts the ticket, and `why`,
when it does not, gives the reason in words; otherwise `why` is `null`.

`flow.blockers` lists the issues that the ticket's `**Blocked by:**` line and GitHub's own blocked-by links name, each once,
as `{repo, number, state}`. `repo` is `null` for an issue of the ticket's own repository. `state` is `OPEN` or `CLOSED`: that
of the card when the issue is on this board, or that of the link when GitHub gave it for a later change of the issue. When
the two differ and GitHub gave both for the same second, it is `OPEN`. Off the
board it is what GitHub gave with the link, and `null` when only the line names it.
On a ticket with links each also has `sources`, `["line"]`, `["github"]` or `["line", "github"]`; without `sources`, the
line named it. Anything but `CLOSED` holds the ticket back. `flow.untracked` has the line's entries that name no issue, and
`flow.unreadable`, present only when there are any, counts the links to issues GitHub does not let the deck read. Either holds the
ticket back too. The row has what was read: `blocked_by`, the line's entries
as `{text, refs: [{repo, number}]}`, `null` when the deck cannot read the line, and `links`, the linked issues as
`{repo, number, state, updated}`, `updated` being when the linked issue last changed, all `null` for one the deck cannot read. A row with no links has no `links`; `links` is `null` in a copy
saved by an earlier version of the deck until the board is read again, which the deck does at once; until then no ticket
of it is in a batch.

Beside the rows, `keep_skips` lists the items Keep going never starts, because the issue already had a deck task. It
is `null` while the deck cannot read its task history, when Keep going starts nothing.

`keep_projects` maps the name of each project switched on that covers this board to `{since, log, boards, notice}`: `log` holds
the last 5 things Keep going did for it, each `{at, text}`, `boards` the keys of the boards it covers, and `notice` is empty, or
names the boards the deck reads no Priority on, whose tickets start by issue number.

`done_status` and `queued_status` are the names of the Status a merge and a run set on this board, as
[Board status](settings.md#board-status) has them. The board may have no option of that name.

`fields.selects` lists every single-select field the board itself has, Status and Size among them, each as
`{id, name, options: [{id, name}]}`, the fields and their options in the board's order. A row's `selects` maps a
field's name to the option chosen in it, such as `{"Area": {"id": "…", "name": "Docs"}}`; a field with no value is
absent. An organization's issue field, as its Priority is, is not in either. On a personal account's board of a
repository's issues, whose Status, Priority and Size are labels, the list and the maps are empty. A copy saved by an
earlier version of the deck has neither key until the board is read again, which the deck does at once.

`fields.area` is the one of `fields.selects` that [`[board_area]`](settings.md#board-area) names for this board, and each
row's `area` and `area_id` are the name and id of the option the card has in it, `null` where it has none. All three are
`null` when no field is named, on a personal account's board of a repository's issues, and when the board has no
single-select field of that name: `notice` then names the setting and the fields it could be.

### Saved views

A view is a name for how you look at a board, such as its filters. The VS Code board does not use them yet. The deck
keeps the views in `views.json` in its home, by board key, in a file only you can read. Every client of the deck shares
them, and none of it is sent to GitHub.

`action` in `POST /api/board/views` is one of:

| `action` | Send with it | What it does |
|---|---|---|
| `save` | `name`, `state` | Save a new view. The answer's `id` is the one the deck gave it |
| `save` | `id`, `state`, `name?` | Replace that view's state, and its name when you send one |
| `rename` | `id`, `name` | Change its name only |
| `delete` | `id` | Delete it |

- **`state`** is a JSON object of your own. The deck reads only its `version`, a whole number from 1 that says how to
  read the rest, and gives the object back as it was. Each number keeps its exact value, though it may be written
  differently (`1.50` comes back as `1.5`); an exponent too large to hold at all gets 400. It may take 32,768 bytes of JSON, as the deck writes it: with no spaces, and a
  character outside ASCII as `\uXXXX`. Lists and objects may go 20 deep, the state itself included. `NaN` and `Infinity`
  are refused.
- **`name`** is one line of 1 to 80 characters, without the spaces around it. Two views of one board cannot have the same
  name, in upper or lower case. Views of two boards can.
- A board has at most 50 views. `updated` is when a view was last saved or renamed, in epoch seconds.
- The last save wins. An `id` the board no longer has is refused, so a view deleted in one window does not come back from
  another.
- Each change raises the board's event, `board:<owner>/<n>`: read the views again.
- The views are served signed in to GitHub or not: those of a Projects board while its owner has a project's issues
  repository (the project's `issues_repo`, else its `repo`), those of a `repo:<name>` board while that repository is a
  project's issues repository. They stay when the board leaves the list, and when you remove the project: add it again
  and they are there.
- When `views.json` is damaged or cannot be read, each of these calls gets 409 with the reason, for every board, and the
  file stays as it is. Mend it, or move it away to start with none.

```sh
curl -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8770/api/board/views \
  -d '{"owner": "acme", "number": 1, "action": "save", "name": "Docs", "state": {"version": 1, "area": ["Docs"]}}'
curl -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8770/api/board/views?owner=acme&number=1'
```

## The command line

The same deck, from a checkout of this repository, with a Python 3.11 or newer:

| Command | What it does |
|---|---|
| `python3 -m deck serve` | Run the API and the task loop in this terminal |
| `python3 -m deck install` | Start the deck at login, as a macOS LaunchAgent; refused on Windows, where the extension keeps the deck running while VS Code is open |
| `python3 -m deck init` | Write a commented `config.toml` if there is none, with the roles of the agents it finds installed and not signed out |
| `python3 -m deck doctor [--json] [--no-access]` | Check what the deck needs: Python, `git`, `config.toml`, the GitHub App's client id and sign-in (warnings for now), and once signed in a warning for each installation that lacks write access to its organization's Projects or its Issue fields permission, with the page it is granted on, and for each personal account whether the deck is signed in for its Projects boards, each agent: installed, signed in and the roles it can take (a warning while a role runs one missing or signed out), and each project: its checkout, its GitHub remote, whether Claude Code trusts its folders, and whether its issues repository has the deck's labels. `--no-access` leaves out what GitHub says of the installations and personal accounts, which Setup reads from `GET /api/signin/access` |
| `python3 -m deck labels <project>` | Create the labels the deck sets that the project's issues repository lacks, and only those; `--repo` and `--label` hold it to the repository and labels a confirm showed |
| `python3 -m deck parents [--close]` | List the open issues whose sub-issues are all closed, in each project's issues repository, and why the deck would leave one open; with `--close`, close the others and unblock each ticket whose blockers, on its line and among GitHub's links, [have all closed](board.md#what-the-deck-writes-to-github). It exits 1 when GitHub refused a read or a close, or a link that still shows a closed issue as open is all that keeps a ticket blocked; run it again. See [Parents close with their last sub-issue](board.md#parents-close-with-their-last-sub-issue) |
| `python3 -m deck add-project <path>` | Add a git checkout as a project |
| `python3 -m deck config get\|set\|remove-project` | Read or change `config.toml`, as the Settings tab does |
| `python3 -m deck add <project> <kind> "<title>" "<prompt>"` | Queue a task; `-` as the prompt reads it from standard input |
| `python3 -m deck list` | Print every task's id, state and title |
| `python3 -m deck keep` | List the epics and the projects [Keep going](board.md#run-ready-and-keep-going) is on for, with the boards, since when and what it last did, or `Keep going is off everywhere` |
| `python3 -m deck pairs` | Print a Markdown table with a row for each worker and reviewer pair: `Pass` once a dev task it ran merged after the reviewer's verdict on the worker's last change, otherwise its latest task's state and why it waits or is held, or `Not run` |
| `python3 -m deck pair` | Pair, list or revoke a client's sign-in |
| `python3 -m deck signin` | Sign in to GitHub: enter the code it shows at the address it names; `--status` says whether you are signed in and until when |
| `python3 -m deck signout` | Drop the GitHub sign-in from the Keychain |
| `python3 -m deck board signin [--private]` | Sign in for the Projects boards of a personal account with your own OAuth App; `--private` covers private repositories too, with GitHub's `repo` scope |
| `python3 -m deck board token` | Keep a classic token for those boards instead, read on standard input; its scopes are `project` alone, or `project` and `repo` |
| `python3 -m deck board signout` | Drop that sign-in or token from the Keychain |
| `python3 -m deck app create [--org ORG] [--name NAME] [--replace]` | Create your account's GitHub App, or the organization's, in a browser, as `POST /api/app` does; it waits until GitHub sends the App back |
| `python3 -m deck app-key <app id> < key.pem` | Keep a GitHub App's private key in the login Keychain, read on standard input, for a project whose `bot.app_id` names the App; creating the account's App stores its key already |
| `python3 -m deck notify-url [--remove]` | Keep the `https://` address [notices](settings.md#notices) go to in the login Keychain, read on standard input; `--remove` drops it |
| `python3 -m deck workflows check <folder> [--skill STAGE=NAME]` | Check a folder of skills against the stage contract in [workflows.md](workflows.md#checking-a-folder); exits 1 when a stage's skill is missing or fails a check |
| `python3 -m deck reap` | End the reviews and test runs a killed deck left running |
| `python3 -m deck vscode` | Build the extension as a `.vsix` and install it with `code` |
