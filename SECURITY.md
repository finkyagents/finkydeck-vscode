# Security policy

## Reporting a vulnerability

Please do not open a public issue. Report it privately through GitHub:
**Security > Report a vulnerability** on this repository
(https://github.com/finkyagents/finkydeck-vscode/security/advisories/new).

Include what you ran, what happened, the extension's version (or the commit, for a checkout) and your
system and VS Code versions. You get a first answer within seven days. Fixes ship in the next release, and
the advisory is published once a fixed version is available.

## Supported versions

Only the latest release gets security fixes during the public preview. FinkyDeck runs on macOS and
Windows; reports about other systems are out of scope until they are supported.

## What FinkyDeck trusts

FinkyDeck runs coding agents on your machine, with your accounts. Read this before you point it at a
repository. [What FinkyDeck sends where](docs/privacy.md) lists what leaves your machine, and to whom.

- **The worker runs as you.** A worker session can read and write what you can, in the permission mode
  the project sets (`permission_mode`). The deck gives each task its own git worktree, but the worktree
  is not a sandbox for the session itself. A Copilot worker runs with its built-in MCP servers off, so
  it does not call GitHub through your Copilot sign-in, and with no `add_dirs` folder.
- **Issues are input to an agent.** The worker reads the issue it works on. Run refuses an issue written
  by someone outside the repository's owner, members and collaborators, but its comments, and what it
  links to, can still carry text from anyone who can write there. Run only issues you have read.
- **Tests run the branch's code.** A project's `test` command runs code the session wrote, and so can its
  `lint` command, which runs on a dev task's commits before the tests. Both run in the test sandbox below,
  which is a fence against accidents, not a virtual machine; where there is none, neither runs. With
  `review_beside_tests` the tests run, and can write to the worktree, while the reviewer reads it.
- **The reviewer is optional.** The Codex, Claude or Copilot reviewer, when on, reads the change and returns
  findings. Codex runs in its read-only sandbox, told to ask for no approval no one could give. Claude runs in restricted mode with only Read, Grep and
  Glob, kept to the worktree, with no MCP servers and none of your own or the repository's settings files
  or hooks, in a new session that keeps no transcript. Claude Code's managed settings still apply, and
  their hooks still run: only managed settings can turn those off. A task from an issue gives Claude the
  issue's body and the comments of the repository's owner, members and collaborators, no one else's.
  Copilot is given only its tools that view, search and list files, with writes, shell commands, URLs and
  its built-in MCP servers turned off. Copilot runs the hooks a repository's settings name in a folder it
  trusts, so the deck holds a Copilot review when a folder in Copilot's trusted folders holds the task's
  worktree. It is a second opinion, not a guarantee; you still review and accept every
  pull request yourself.

## The deck's API

- The deck listens on `127.0.0.1` only, and answers only requests whose `Host` is `127.0.0.1:<port>`, so
  a web page that rebinds a name to the loopback address is refused.
- Every API call needs a bearer token. A web page cannot send one, and the API sets no CORS headers.
- POST bodies are JSON objects of at most 1 MB. Every answer is `no-store`, `nosniff`, and has a
  `Content-Security-Policy` of `default-src 'none'`.
- The deck logs refused requests, slow ones and those whose client hung up, without their query string, headers or
  body, so a token sent in a URL does not reach the log.

## Secrets

The deck stores no credential of its own but token hashes and, once you sign in to GitHub with it, that
sign-in in your login Keychain, with the one for a personal account's Projects boards and the address for notices if you
give them. It redacts the secret shapes it knows from
its log and the records it keeps (see [Redaction](#redaction)). Text it reads from GitHub and from your
files keeps its original content.

- **The sign-in token** is 32 random bytes the extension makes and keeps in VS Code's SecretStorage, which
  the macOS keychain protects. It is never in settings, a log or a webview. The deck keeps only its
  scrypt hash (N=2^14, r=8, p=1, 32 bytes) under a random 16-byte salt of its own, in `token.hash` (mode
  0600), one entry per VS Code profile and at most 4, so a copy of that file lets no one in. Each entry
  keeps its salt and scrypt settings beside the hash, so the cost can be raised later. Start pairs the
  window by running `deck pair` with the token on standard input, never on a command line or in the
  environment.
- **Checking the token.** A running deck runs scrypt once per token: after a token passes, it remembers it
  until it stops, as an HMAC-SHA-256 under a key it makes at random when it starts (never the token itself),
  and checks later requests against that. Every paired entry is compared on every request, so the time
  taken says nothing about which one matched. A revoked or re-paired label drops what was remembered for
  it at once. An entry an older deck kept as a plain SHA-256 still lets its token in, and is rewritten as
  scrypt the first time it does, each such entry of that token under a salt of its own; a rewrite that
  fails is tried again on the next request. `deck pair` writes scrypt only.
- **FinkyDeck: Reset sign-in** makes a new token and pairs it; the old one stops working at once.
  `python3 -m deck pair --list` names the paired profiles, and `--revoke <label>` drops one. A revoked
  profile stays out until Reset sign-in is run in it. It also drops the token for a personal account's Projects
  boards, if there is one.
- **The GitHub sign-in** comes from a GitHub App's device flow: `deck signin`, or the extension through
  `POST /api/signin`, shows a code you enter on github.com. The App is the one `github_app_client_id`
  in `config.toml` names; a client id is not a secret, and the deck carries no client secret. The access token and its refresh token are kept
  together in one login Keychain item of the service `finkydeck.github`, one item for each deck home, never in
  a file, a log, the deck's state or an API answer. They go to `security` on its standard input, never on a
  command line. Near its expiry the refresh token replaces both, under a lock in the deck's home, so only one
  process spends it, as it does at once when GitHub refuses the access token before then; a refresh that
  fails, even one whose answer does not arrive, drops both, and you sign in again. A sign-out reaches the
  deck's next GitHub call. `deck signout` drops them; GitHub lists the App's
  authorization until you revoke it in your GitHub settings.
- **The sign-in for a personal account's Projects boards** is a token of its own, as no GitHub App's token reaches such a
  board: your own OAuth App's, through the device flow, or a classic token you paste. It has the `project` scope alone, or
  `project` and `repo` when you choose to see private repositories' issues. `repo` also lets the token write the code of
  every repository you can write to; GitHub has no narrower classic scope that reads private issues, so prefer `project`.
  The deck asks GitHub for the token's scopes before it keeps it, and refuses one with any other scope, or a sign-in
  that got more than you chose. It uses the token for those boards' calls only, never for git, pull requests or an
  agent. It is kept in a login Keychain item of the service `finkydeck.github-board`, one for each deck home, with its
  refresh token and the OAuth App's client id; no client secret is asked for. A pasted token goes from VS Code's
  password box to `deck board token` on standard input, never in an argument, a setting, a webview or an API call. The
  OAuth App's token is refreshed as the GitHub sign-in is; one GitHub refuses and that cannot be refreshed is dropped.
  `deck board signout` and Reset sign-in drop it too, and the deck deletes its saved copies of those boards when it
  next lists the boards; GitHub keeps the token valid until you revoke the OAuth App or delete the token. A saved copy
  names the sign-in that read it, and the deck answers nothing from one another sign-in read. On Windows the deck cannot
  delete saved copies yet, so the file stays in `boards/` until you delete it or the board is read again.
- **Why a sign-in failed** is kept, for either sign-in, in a file of its own in the deck's home (`signin-failed.txt` and
  `board-signin-failed.txt`), private to you, so that Setup still says it after the deck restarts. It is the message Setup
  shows, cut to 400 characters, with the sign-in's codes, any tokens it got and every secret shape the deck knows
  redacted. It is deleted when another sign-in starts or is kept, and when you sign out.
- **Creating the GitHub App** (`deck app create`, or **Create GitHub App** in Setup through `POST /api/app`)
  opens a one-shot page on a random 127.0.0.1 port, which exists only while it waits, ten minutes at most,
  and answers only requests addressed to 127.0.0.1 and that port. It posts the App's manifest to GitHub with a
  random state, and takes back only GitHub's code with that state; a page that is not this one cannot learn
  the state. GitHub's answer to the code holds the App's private key, client secret and webhook secret: the
  key goes to the login Keychain (service `finkydeck.github-app`, account the App's id), and the App's id,
  client id and name to `config.toml`. The two secrets are kept nowhere, and the listener logs no request,
  since its addresses carry the code. Its pages send no referrer and allow no script but their own. An App
  already set, by its client id or by its id alone, is replaced only when you say so, and not when another was
  set since; the id, client id and name are written together. Any sign-in kept is dropped then, a sign-in
  under way stops, and the tokens of a sign-in are kept only while `config.toml` names the App they came from.
- **Pull requests open as a GitHub App's bot**: the App `github_app_id` names, or a project's own `bot.*`
  App. For each JWT the deck reads the App's private key from the login Keychain, signs, and drops it: no
  attribute, log, file or answer keeps it. With it the deck asks GitHub which
  installation of the App reaches the project's repository, keeping only the id, and mints an installation
  token that reaches that one repository, with write access to its pull requests and read access to its
  contents, whatever more the App's manifest grants; it keeps the token in memory until five minutes before it
  lapses, and drops it when GitHub refuses it, as Accept tries a kept one on the repository before it pushes.
  The deck still pushes with your git credentials.
- **The address for notices** is a webhook of yours, the deck's one destination that is neither GitHub nor your git
  remote. Whoever has such an address can often write to its channel, so it is kept as a secret: in a login Keychain item of
  the service `finkydeck.notify`, one for each deck home, read by `deck notify-url` on standard input. `config.toml` refuses
  one, and no log, setting, webview or API answer holds it. Only an `https://` address is taken, checked again before each
  notice; redirects are not followed, and nothing in the webhook's answer is read but its status. A notice holds a task's
  project, number, title and state, and a reason in the deck's own fixed words, never a hold's message, which may quote
  a path, an issue or a session. The title goes through the deck's [redaction](#redaction), and is the issue's title
  for a task from an issue: give an address only to a place that may show the titles of your private issues. Notices run
  apart from the tasks, and one that fails changes none of them. `deck notify-url --remove` drops the address.
- **On Windows** the items the login Keychain keeps on macOS are generic credentials in Credential Manager,
  your own, kept on this computer and not roamed, each named `<service>/<account>` with the same service and
  account. The deck reads and writes them through Windows's own calls, so no secret passes through another
  program. One holds at most 2560 bytes: a longer secret is refused before anything is written, never split.
  Where macOS gives the deck's home mode 0700 and `token.hash`, `config.toml` and its other private files
  mode 0600, Windows makes you each one's owner and gives it an access list of one entry, your full control,
  with none inherited from the folders above, in the call that makes it, so no one else can open it first; a
  file Windows refuses it is removed. A file is replaced by one made anew, never by a temporary file left
  there. A home that is a link or junction is refused, whatever it leads to. A home there already that anyone
  else may reach is given that owner and list, each file and folder in it first, links and junctions aside, and
  the home last, so a start that stops part way does it all again. Each is opened once, never through a link,
  and checked and changed as that open file, which no one can replace while the deck holds it open.
  First, though, the deck stops and changes nothing when a file in the home
  has another link elsewhere, or any of them is owned by, or may be changed by, an account other than yours,
  SYSTEM and the Administrators: remove it, and pair VS Code again if it was `token.hash`. A `token.hash` that
  another account owns or whose list lets anyone else reach it is refused. Credential
  Manager tells whether it keeps an item only by handing over its secret, so on Windows the deck does not ask
  whether Copilot's sign-in is kept: it asks `gh`, or says it cannot tell.
- **The deck holds no other credential.** The worker and reviewer sign-ins stay in their own
  keychain entries, and the deck never reads them.
- **Worker and reviewer sessions get an allow-listed environment.** Of what is exported where the deck
  starts (your shell for `deck serve`, VS Code for **Start the deck**, launchd for `deck install`), the
  deck starts the worker's `claude` and the reviewer's `codex` with only `PATH`, `HOME`, `USER`, `LANG`,
  `TERM`, `TMPDIR` and `SHELL`, that agent's own variables (`CLAUDE_*` and `ANTHROPIC_*` for the worker,
  `CODEX_*` and `OPENAI_*` for the reviewer), and the names in the project's `pass_env`; a Copilot worker
  or reviewer gets no variables of its own beyond those. On Windows each agent also gets what a program
  needs to start there and to find your folders: `SystemRoot`, `windir`, `SystemDrive`, `ComSpec`,
  `PATHEXT`, `TEMP`, `TMP`, `USERPROFILE`, `HOMEDRIVE`, `HOMEPATH`, `APPDATA`, `LOCALAPPDATA`,
  `ProgramData`, `ProgramFiles`, `ProgramFiles(x86)` and `NUMBER_OF_PROCESSORS`, and every name is matched
  without regard to case, as Windows reads it. Every `GH_*` and
  `GITHUB_*` variable is left out, even one `pass_env` names, so a `GH_TOKEN` in the deck's environment is
  not handed to an agent. A background session takes its environment from Claude Code's supervisor, one
  process shared by every terminal, so every `claude` command the deck runs gets the names of every
  project's `pass_env` (a Copilot turn, started by the deck itself, gets only its own project's), and
  before it starts or wakes a session the deck reads the supervisor's
  environment. One started from another shell that carries a `GH_*` or `GITHUB_*` variable, or lacks a
  `pass_env` value the deck has, holds the task until you run `claude daemon stop --any --keep-workers`;
  the deck then starts the next supervisor. Test runs get less still: only `PATH`, `HOME`, `USER`, `LANG`
  and their own `TMPDIR` (see [the test sandbox](#the-test-sandbox)).
- **`config.toml` holds no secrets.** A value shaped like a token or key, or a key named like one, is
  refused.

### Redaction

In the outputs below, the deck replaces each known secret shape with `«redacted:<kind>»`: GitHub,
Anthropic, OpenAI, AWS, Slack and Google keys, JWTs, private key blocks, `Authorization` and `Bearer`
values, credentials in URLs, `password=`, `secret=`, `token=` and `api_key=` values, and the deck's own
tokens once they have signed in to it. A request's path, where `deck.log` notes one, has every string
of a token's shape hidden, signed in or not. The reason `deck.log` gives for a refused action also has each match of a
[deny list](docs/public-private.md#the-deny-list) replaced, by a mark that names the list. The outputs are `deck.log`, each task's history, reason and messages, the reviewer's findings and
errors, test output, reports, proposed tickets and the session log the task page shows. The extension redacts its notices
and the log tab with the same patterns; both sides are tested against one shared set of cases.

Redaction matches shapes, so a secret in another form passes through. These are not redacted at all:

- **Board content:** issue titles, descriptions, labels and the other rows the deck reads from GitHub. It
  keeps them in `boards/` in its home and serves them as GitHub has them.
- **Source files:** the diff on a task page shows each changed file as it is in the base commit and in
  the worktree, unchanged.
- **The worker's own transcript**, which the worker keeps in its own folder.

## The test sandbox

A project's `test` and `lint` commands run under macOS `sandbox-exec`, with a minimal environment and a time limit
(`test_timeout_minutes`, `lint_timeout_minutes`). Windows has no such sandbox in this release. On macOS:

- it writes, and opens Unix sockets, only in the worktree and a fresh temporary folder;
- its network reaches only this machine;
- under your home folder it reads file contents only in the project, the folders on `PATH`, common
  toolchain folders and caches, and the project's `sandbox_read` list; `lint` also reads the git folder the
  project shares with its main checkout, when the project is a linked worktree. `~/.ssh`, `~/.config/gh`, the
  worker's and reviewer's folders, cloud and container credentials, package-registry credentials, the
  keychains and the deck's own home stay unreadable even there;
- `launchctl`, `open`, `osascript` and `security` cannot run, and Launch Services, Apple Events and the
  Keychain services cannot be reached.

A project's `prepare` command runs first, in the same sandbox but with the network open, so packages can
be fetched. Give it a command that runs no code from the worktree: anything it runs could send what the
sandbox lets it read over the open network. The rules for both commands are worked out before the first one
runs and are kept in no file, so `prepare` cannot change what the next command may write to, not even by putting
a link in the place of the temporary folder.

The deck can also give such a command a few variables of its own, never one that replaces one the deck sets
itself, such as `PATH`, `HOME` or `TMPDIR`, and an output folder: an empty `out` in the run's temporary
folder, whose path is in `DECK_OUT`. The command writes there what it wants to hand back, and the deck,
outside the sandbox, reads it once the command ends, before it removes the temporary folder. As code under
review wrote those files:

- the deck reads only plain files directly in the folder. It follows no link, not even one put in place of the
  folder or of the temporary folder, which it holds open from before the first command runs, and leaves out
  folders, pipes and files with a second name (a hard link);
- it reads at most 20 files and 5 MB in all, in the order of their names. A file that does not fit is left out
  whole;
- it copies what it read to a folder beside the run's result, among the deck's own files, and refuses the run if
  that, or the system's temporary folder, is in the worktree, where the command could write to it. The part of the deck that makes sense of the files
  gets only that copy, so a process the command left running cannot swap a file for a link;
- the run's result counts what was left out and names all of it. Those names, and what the deck made of the
  files, are redacted before they are kept.

Code written to escape can still start a process outside the sandbox. Running tests in a container is
stronger.

## The extension

- The extension runs only the deck's own commands (`serve`, `init`, `doctor`, `add-project`, `config`,
  `pair`, `reap`). It never runs `git` or `gh` itself and never opens a worktree's files directly, so
  VS Code's Git does not run under a `.git` a session could have written.
- **Open worktree in new window** warns first. Keep that window in Restricted Mode by not trusting the
  folder.
- The webviews talk only to the extension, never to the deck, under a Content-Security-Policy of
  `default-src 'none'` that allows only the extension's own styles, fonts and images, its scripts by
  nonce, no `<base>` and no form targets. Each view accepts only the
  messages on its own allowlist.
- `finkydeck.url`, `finkydeck.home`, `finkydeck.claudeCommand`, `finkydeck.deckDirectory` and
  `finkydeck.python` are user settings only: a repository's `.vscode/settings.json` cannot change where the
  token goes or what Start runs.

## Files the deck keeps

Everything lives in the deck's home, `~/.finkydeck` (or `FINKYDECK_HOME`), created with mode 0700:

| Path | What it holds |
|---|---|
| `config.toml` | Settings, mode 0600; `config.toml.bak` is the previous copy |
| `token.hash` | The paired clients' token hashes, mode 0600 |
| `deck.log` | The deck's output, redacted, mode 0600, rotated at 5 MB keeping two older files |
| `deck.pid` | The running deck's pid |
| `github.lock` | Empty; held while the GitHub sign-in is written, replaced or dropped |
| `tasks/<id>/` | Each task's record, report, the tickets its research proposes, test output and the reviewer's findings; removed `keep_finished_days` after the task finishes |
| `boards/` | The boards' last-read rows, mode 0600; a board's copy goes when it leaves the list |
| `keep_going.json` | The Keep going switches |
| `views.json` | The saved views of each board, with the names and filters in them, mode 0600; they stay when a board leaves the list or its project is removed |
| `views.lock` | Empty; held while a change to the saved views is written |
| `notify.json` | The number of each task that needs you, with what it was last seen to need, when the last digest was sent and the day it was for, mode 0600; no address |
| `deny/<project>.txt` | The deny lists you write (see [public code, private issues](docs/public-private.md)) |
| `runtime/` | The copies of the deck that VS Code starts. The deck runs in its home, not in there, and is told where its code is through `PYTHONPATH`; with `PYTHONSAFEPATH`, Python loads no module from the home. It passes neither on to what it starts, which gets your own `PYTHONPATH` back. `starts/` in there names the process whose Start has the copies, a VS Code window or the deck it started, by its pid and when it began, so no other window replaces one that is about to run |

Task worktrees live inside each project at `.claude/worktrees/deck-<id>`, kept out of the project's own
git status.

When the deck gives a Claude Code session a copy of its stage's skill, such as one from `skills_path`, the copy is
beside the worktree, in `.claude/worktrees/deck-<id>-skills`, where your trust in the project covers it; a Copilot
session's is in `tasks/<id>/`. These are instructions a session follows, so:

- each task has a folder of its own that only you can reach (mode 0700, on Windows its access list), and its session
  is given that one alone. A session that may write anywhere you can could change another task's copy, there as in the
  deck's home;
- the deck removes the copy and makes it again from its source at every start, and removes it with the task. It deletes
  what a folder holds only when that folder is the one it made for the task, known by what identifies it and by a file
  the deck puts in it: another put in its place stays, and holds the next start. An empty folder can go, one put there
  just as the deck removes its own too, as no system removes a folder by what identifies it;
- the deck makes, marks and fills a new folder outside the project, then renames it into place in a step that
  replaces nothing. So a folder put where the copy goes is never taken for the deck's, and a process that may write only
  in the project can put nothing in the new folder's place. The new folder is made in `tasks/<id>/`. No folder is moved
  between volumes, so for a project on another one than the deck's home it is made, for that moment, in the folder the
  project is in, as `deck-<id>-skills-<random>`, readable by you alone; a process that may write in that folder could
  put its own in its place. When it cannot be made there and moved in, as for a project that is a volume of its own,
  the task is held: set `FINKYDECK_HOME` to a folder on the project's volume;
- it writes the copy through folders it holds open, follows no link, and holds the task when `.claude` or
  `.claude/worktrees` is a link, or when the project's ignore rules would leave the copy in its `git status`, which it asks before it copies
  anything. Windows
  creates by path, so a folder made a junction in the moment before a create gets that new file or folder where the
  junction leads, before the deck refuses it; nothing there is written over;
- the test sandbox reads the project, so a project's `test`, `lint` and `prepare` commands can read the copies in it.
  Keep no secret in a skill.

## The package

`python3 -m deck vscode` refuses to build a `.vsix` that holds a file that looks like a secret, or the
path of the builder's home folder (except the checkout path `--checkout` writes in on purpose).
