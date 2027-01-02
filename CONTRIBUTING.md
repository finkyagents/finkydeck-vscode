# Contributing to FinkyDeck

Thank you for your interest. During the preview, pull requests from outside the maintainers are not
open yet. Bug reports and ideas are welcome through the issue templates; report a vulnerability
privately, as [SECURITY.md](SECURITY.md) says.

## What is in this repository

- **The deck** (`deck/`): a small Python process on your machine, standard library only. It keeps a queue of tasks,
  runs the agents, runs each project's tests in a sandbox, and serves a JSON API on `127.0.0.1`. It keeps running when
  VS Code is closed.
- **The VS Code extension** (`vscode/`): the sidebar, the board, the task pages, the New task form and the Settings
  tab, as webviews that talk only to the extension, which talks to the deck.
- **The guides** (`docs/`): [docs/index.md](docs/index.md) links each one.

## The gate

Run the gate before every commit. It must exit 0:

    sh scripts/check.sh

It runs, in order:

- `ruff check`, and `ty check --error-on-warning` once each for Linux, macOS and Windows
  (`--python-platform`), at the versions pinned in `pyproject.toml` and
  `uv.lock` (`uv sync --locked` installs them);
- the Python tests, with `unittest` on a Python 3.11 or newer that [uv](https://docs.astral.sh/uv/)
  finds: `scripts/run_tests.py` runs each test module in a process of its own, four at once;
- `scripts/lint-public.sh`: no private names, home paths, plan references or history narration in the
  code, the scripts or these documents;
- `scripts/lint-platform.sh`: calls that tie the deck to one operating system stay in `deck/system.py`;
- `scripts/check_docs.py`: links, headings and pictures in these documents resolve, and `docs/index.md` leads to what
  a new user needs. It uses no network;
- the extension's `npm run check` (`tsc`, then ESLint) and `npm test`. They need Node.js 22.13 or newer
  in the 22 line, which CI uses, or Node.js 24 or newer: the pinned ESLint refuses older ones. Run
  `npm ci` in `vscode/` once first.

The one exception is an agent in a revision round whose brief leaves the whole command to the deck: it runs
[the parts AGENTS.md names](AGENTS.md#the-gate), and the deck runs the gate on its commits.

`sh scripts/check.sh lint`, `test` or `vscode` runs one part. CI runs the lint and type check on Linux,
the tests on macOS and Windows, the extension's checks on Linux and Windows, every pre-commit hook, and
`scripts/lint-commits.sh` on the pull request's commits.
It runs on every pull request, one from a fork too, and needs no secret. It also builds the extension's
`.vsix` on macOS and keeps it on the run as the `finkydeck-vsix` artifact, for a reviewer to install. A
pull request merges once the `ci` check passes and CodeQL has scanned it without finding a new error or
a new security alert of high severity or above.

To run one Python test module, or every one in one process, with a Python 3.11 or newer as `python3` (on Windows,
write `py`):

    python3 -X utf8 -m unittest discover -s tests -p test_board.py
    python3 -X utf8 -m unittest discover -s tests

The gate's run ends with its ten slowest modules and one line of tests, seconds, skips and the modules that failed, and
shows all that a failed module printed. The variable `TEST_PROCESSES` sets how many modules run at once: 4 when it is
not set, and 1 runs them one after the other. So a test shares nothing with the tests of another module: it uses no
fixed port and writes no file outside its temporary folder.

The tests use a temporary git repository and fake the worker, the reviewer and GitHub. The extension's
tests run under plain `node --test`, without VS Code.

The tests that fail on Windows because the deck does not yet do there what they check are listed in
`tests/windows_gaps.py`, under the gap behind them, and skipped there with it as the reason. A change that
closes a gap deletes its list. A test that fakes a command writes it with `fake_command` in
`tests/support.py`, which gives it a `.cmd` file on Windows, and writes a path into `config.toml` with
`config.toml_value`.

To see how Claude Code, Codex and Copilot themselves run headless on Windows, run
`sh scripts/agent-probe.sh push OWNER/NAME`, where OWNER/NAME is a private repository on GitHub, never this
one, whose run logs are public. Give that repository an environment `windows-agent-probe` holding
`ANTHROPIC_API_KEY`, `OPENAI_API_KEY` and `COPILOT_GITHUB_TOKEN` first; the push stops while one is missing. `scripts/agent-probe.yml` runs `scripts/agent_probe.py`
once per agent on `windows-latest`: install, sign-in, a turn with JSON events, the deck's reviewer, a stop
and the processes it leaves, and the files the agent wrote under the home folder. Each job's summary has
the agent's row. Delete the branch with `sh scripts/agent-probe.sh delete OWNER/NAME`, then the environment.

To see how the pinned linters run as a task's test command (offline, in the deck's macOS sandbox, after a
prepare step), run `python3 scripts/lint_probe.py OUT` in a terminal of your own. It works in a worktree it
removes again, and writes a table of timings and a short sample of each tool's output to the new folder OUT.

## How changes are made

- One issue per pull request. Plan an issue to change under 400 source and test lines, and split a larger one before
  the work starts. Finished work that came out larger stays whole: say why in the pull request.
- Before you open the pull request, go through [the checks in AGENTS.md](AGENTS.md#before-you-report) on your own diff.
- Put the tests in their own commit, before the change they cover.
- Keep functions under ruff's complexity limit; split a function rather than silence the rule.
- The deck runs on the Python standard library alone. Pass `encoding=` to every text `open()`,
  `read_text()` and `write_text()`.
- Comments explain why the code is the way it is, in plain words. They do not tell the history of a
  change or name the tools, reviews or tickets behind it.
- The documents that a change affects are part of the change: see [what a change updates](#what-a-change-updates).
- The pull request's description becomes the squash commit message. Use the template's headings, and
  leave out tool-attribution lines.

## Working on the deck

To run the deck from a checkout, with a Python 3.11 or newer as `python3` (on Windows, write `py`):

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

The deck needs no Python packages. [Get started](docs/getting-started.md#before-you-start) has what it needs beside
Python, and [the command line](docs/api.md#the-command-line) every command.

To run it other ways, and to build the extension:

- `python3 -m deck install` starts the deck at login under launchd, on macOS. Windows refuses it: there the extension
  starts the deck, and starts it again when it ends without a Stop.
- `python3 -m deck vscode` builds the extension in `vscode/`, with the deck inside it, and installs it
  with `code`. Then run **Developer: Reload Window**. `--checkout` makes Start run this checkout instead
  of the deck the extension carries. `--package-only` only writes the `.vsix`; that file holds no path
  from your machine, and is the one to share.
- On Windows, run `py -m deck vscode`, with the same options, in place of `python3 -m deck vscode`: it finds
  VS Code's `code.cmd` on PATH and installs the extension into every profile. When `code` is not on PATH, it says so
  and names the `.vsix` it wrote: install that file in VS Code with **Extensions: Install from VSIX...**,
  or put `code` on PATH (VS Code's installer offers it) and run the command again.
- `code --extensionDevelopmentPath="$PWD/vscode"` opens a window that runs the working tree's extension.

Point `FINKYDECK_HOME` at a scratch folder to keep a development deck apart from the one you use.

## Pre-commit hooks

`.pre-commit-config.yaml` runs, at commit time: whitespace, line-ending and file-format checks, a
private-key and secret scan (gitleaks), `ruff check`, `ty check`, `scripts/lint-public.sh`,
`scripts/lint-platform.sh`, zizmor on the workflows, and a refusal of commits to `main`. A commit-msg
hook runs `scripts/lint-commits.sh --message`, so a message with a tool-attribution line is refused.
The tests stay in the gate. Install with pre-commit 4.7 (prek works too):

    uv tool install pre-commit==4.7.0
    pre-commit install
    pre-commit run --all-files

`pre-commit install` sets up both the pre-commit and the commit-msg hook. Install the tool with
`uv tool install` rather than running it through `uvx`: the hook script remembers the interpreter that
installed it, and `uvx` keeps that interpreter in a cache that can be cleared. CI runs every hook on
every pull request, then `pre-commit run --all-files --hook-stage manual`: a checkout stages nothing for
the commit-time gitleaks hook, so a second gitleaks hook scans the committed history instead.

A hook that fails refuses the commit. Fix the cause; do not commit with `--no-verify`.

## Screenshots

The extension's README and the docs mark where a picture goes with a comment:

    <!-- SCREENSHOT board-grouped: the board grouped by epic, dark theme, made-up data -->

The name before the colon is the file's name; the rest says what to capture. To replace one:

1. **Capture from the browser harness, never from your own VS Code.** `vscode/test/harness/` shows the
   webviews with a fake VS Code and made-up data. Serve it with
   `python3 -m http.server 8790 --bind 127.0.0.1 --directory vscode` and open
   `http://127.0.0.1:8790/test/harness/workbench.html?theme=dark`. `&main=board`, `task` or `form`
   picks the main view; `sidebar.html`, `board.html`, `task.html` and `form.html` show one view alone;
   `?variant=stopped`, `slow`, `setup`, `paused`, `polling`, `unanswering`, `empty`, `one-board` or `projects`
   (tasks of three projects) changes the sidebar's deck. `board.html?cards=2000` shows a made-up board of that many
   cards, to see how a change to the board does on a large one; `node vscode/test/board-timings.js` prints how long
   that board takes to lay out and how large its message is, in each grouping. `board.html?areas=1` shows a board whose
   cards have areas, and `?types=1` one where some have issue types.
2. **Use the dark theme** unless the placeholder asks for `light`, `hc` or `hc-light`, at a 1440×900 viewport and a
   device scale of 2. Crop to the view the placeholder names.
3. **Show nothing real.** No real board, repository, login, name, path from your machine, token or
   issue text. The harness data is made up for this; do not edit it to look like a real project. The
   public lint reads text, not images, so this check is yours.
4. **Save a PNG** as `docs/images/<name>.png`, under 500 KB, and replace the comment with
   `![<what it shows>](docs/images/<name>.png)`, with the path relative to the document. The alt text says
   what the picture shows, for a reader who cannot see it.
5. **Change a picture with the view.** A pull request that changes how a view looks replaces its
   screenshots in the same pull request.

The repository's social preview is `docs/images/social-preview.png`, 1280×640: the mark, the name, one line
about the extension and the overview screenshot. GitHub does not read it from the repository: a maintainer
uploads it under the repository's **Settings → General → Social preview**, again whenever the overview or
the mark changes.

`sh scripts/lint-public.sh --history` runs the public lint's name and home-path checks over
every commit on every ref, with the private folders and the commit messages. It is not in the
gate; maintainers run it before the repository is made public.

## The mark

FinkyDeck's mark is two stacked cards with three connected nodes on the top one. Its source is
[docs/images/finkydeck-mark.svg](docs/images/finkydeck-mark.svg), in colour on a transparent ground; [README.md](README.md)
shows that file. A page outside this repository links it at a release's tag:
`https://github.com/finkyagents/finkydeck-vscode/raw/v<version>/docs/images/finkydeck-mark.svg`.

The files in `vscode/media/` follow from it. After a change, export the Marketplace icon, 256×256, from the
repository's root:

    uv run --no-project --with resvg-py==0.6.0 python -c 'import resvg_py, sys; open(sys.argv[2], "wb").write(resvg_py.svg_to_bytes(svg_path=sys.argv[1]))' docs/images/finkydeck-mark.svg vscode/media/icon.png

Then copy the shapes into the one-colour files, where the connection is a hole in the top card. `deck.svg` is
the Activity Bar's and takes the theme's colour; `deck-light.svg` and `deck-dark.svg` are the editor tabs' on light
and on dark themes, each with a colour of its own. Look at them at 16 and 24 pixels on light, dark and high contrast
themes, and replace the mark in the social preview. `tests/test_docs.py` and `vscode/test/webview.test.js` compare the
files.

## Changing the guides

- Each topic has one home, which other pages link. [docs/index.md](docs/index.md) says what each guide covers.
- [README.md](README.md) is for a first visit: what FinkyDeck is, how to install it and where to go next. Its one
  picture is the mark. Keep features, settings, screenshots and release numbers out of it; they go in a guide.
- When a heading that others link changes, change those links too. `scripts/check_docs.py` names the ones in this
  repository. When a page or heading in its `ENTRIES` moves, change it there too.

### What a change updates

A change to what a user sees or does updates the documents that describe it in the same pull request, not in a later
one. Look for what it touches:

| The change touches | Look at |
|---|---|
| Setup or requirements | [docs/getting-started.md](docs/getting-started.md), [its agent-assisted form](docs/getting-started/agent-assisted-setup.md), [docs/first-task.md](docs/first-task.md) and [vscode/README.md](vscode/README.md) |
| A platform's support | The same pages, [docs/index.md](docs/index.md), and the limits in [docs/settings.md](docs/settings.md) and [SECURITY.md](SECURITY.md) |
| A `deck` command or an API route | [docs/api.md](docs/api.md), and each page that shows it |
| A command in VS Code | [vscode/README.md](vscode/README.md#commands), and each page that names it |
| A deck setting or its default | [docs/settings.md](docs/settings.md), [config.example.toml](config.example.toml), the Settings tab's [test data](vscode/test/fixtures/settings.json), and [vscode/README.md](vscode/README.md#settings) if it lists the setting |
| An extension setting or its default | [docs/settings.md](docs/settings.md#the-extension), and [vscode/README.md](vscode/README.md#settings) if it lists the setting |
| What an agent can do as worker or reviewer | [docs/settings.md](docs/settings.md#roles), [vscode/README.md](vscode/README.md#agents), and which agent to install in [Get started](docs/getting-started.md#before-you-start) and [the first task](docs/first-task.md#accounts-and-agents) |
| A stage, a round, a review or what a task goes through | [docs/workflows.md](docs/workflows.md) |
| The board, or private issues in public code | [docs/board.md](docs/board.md), [docs/public-private.md](docs/public-private.md) |
| What leaves the machine, or what the deck trusts or keeps | [docs/privacy.md](docs/privacy.md), [SECURITY.md](SECURITY.md) |
| How a view looks | Its [screenshots](#screenshots) |
| Anything a user notices | **Unreleased** in [vscode/CHANGELOG.md](vscode/CHANGELOG.md), with what they must do to move to it |

Change only what the change made wrong or incomplete. [README.md](README.md) changes only when what FinkyDeck is, how
to install it, which systems it supports or where to go next does.

Open each link you add or change, and run each command or example. `scripts/check_docs.py` reads links to this
repository's files and headings; it opens no other address and runs no example.

Then answer `Documentation:` under the template's **Acceptance checks**: the documents you changed, or why none needs a
change. For example:

- A new default for `max_parallel`: "Documentation: docs/settings.md, vscode/README.md, config.example.toml, the Settings
  tab's test data and Unreleased in the changelog give the new default. I ran the `config set` example."
- A function split in two: "Documentation: none: no behaviour, command, setting or screen changes."

### One branch

`docs/` on `main` describes the code on `main`, for every contributor, and there is no documentation branch. So the
guides there can be ahead of the published extension, as the notice in [docs/index.md](docs/index.md) tells a reader.
What the next release changes goes under **Unreleased** in the changelog until the commit that names the version. A
setup step that the published release lacks is also named where [docs/getting-started.md](docs/getting-started.md)
says what that release does not have.

Keep no copy of a published release's guides: its tag has them. The root README leads to those, and its links that
select a published version stay as they are between releases. A change to its essential entry information, as
[above](#what-a-change-updates), still updates it in its own pull request.

## Links in the guides

`docs/` is also read away from this repository, so a page there links another page or picture in the folder by a
relative path, and nothing outside it that way. It links the rest of the repository by its full address at the
tag of the version in `vscode/package.json`, such as `https://github.com/finkyagents/finkydeck-vscode/blob/v<version>/SECURITY.md`.
Change those addresses in the commit that changes the version: `tests/test_docs.py` fails until they name the new
tag, and checks each file and heading against your checkout, since the tag is made only when the release is
published.

[vscode/README.md](vscode/README.md) links files here by relative path only. The package turns each into its address at
the version's tag, so a link to `main`, which would change under a reader of a published version, has no place in it. A
package built before its release has links that open only once the tag is there.

Two pages link the latest release already published instead: the notice at the top of [docs/index.md](docs/index.md),
and [README.md](README.md), whose **Get started** link goes to `docs/getting-started.md` at that tag, or where `STARTS` in
`tests/test_docs.py` says for a release without that page. The README's link to the platform requirements goes to the
same tag, where `REQUIREMENTS` says. Move those links, and `PUBLISHED` in `tests/test_docs.py`,
once a release is out, and rewrite the part of [docs/getting-started.md](docs/getting-started.md) that says what the
published release does not have.

[docs/index.md](docs/index.md) links every guide, so a new page adds itself there. Its notice about `main` sits
between `<!-- development-notice:start -->` and `<!-- development-notice:end -->`. A site that shows a published
version leaves out both lines and all between them, so keep the notice whole and the lines as they are.

## Releases

A maintainer releases from `main` by running the `release` workflow by hand; it never runs from a tag. It
builds the `.vsix` once on macOS, checks it against the commit, attests it, and puts it in a draft release.
The draft's notes start with the version's entry in the package's changelog, before GitHub's list of pull
requests, and a package without that entry gets no draft. Then the run waits for a reviewer to approve the
`release` environment. Once approved, it publishes that same file to the Marketplace by Trusted Publishing,
with no stored token. Last, the release App publishes the draft, restating its tag, commit and prerelease
flag, which creates the `v<version>` tag at the commit built; immutable releases then lock the tag and the
file. A changed draft or a `v<version>` tag that is already there stops the run before the Marketplace and
again before the draft is published, and the published tag must name the commit built.

Before the first run, a repository admin sets up what the workflow cannot read:

- **Environments → `release`**: a required reviewer, and `main` as its only deployment branch. A run
  creates the environment with no reviewer if it is missing, and then nothing waits for approval.
- **General → Releases → Enable release immutability** is on. Without it the published release can be
  changed, and `gh release verify` fails only after it is public.
- The Marketplace publisher's Trusted Publishing policy names this repository, `release.yml` and the
  `release` environment.
- A release App owned by the organization, installed on this repository alone with **Contents: read and
  write** and nothing else. Its client ID is the `release` environment's variable `RELEASE_APP_CLIENT_ID`
  and its private key the environment's secret `RELEASE_APP_KEY`, so only an approved run can read it.
- Two `v*` tag rulesets. One restricts updates and deletions and has no bypass. The other has only
  **Restrict creations**, with the release App as its one bypass: a bypass skips every rule of its
  ruleset, so the App can create a tag but not move or delete one. GitHub does not take GitHub Actions,
  the identity behind `GITHUB_TOKEN`, as a ruleset's bypass, so the workflow publishes as the App.

Before a real release, check the rulesets on the dry run: push a `v<version>-check` tag by hand and see it
refused, then run the dry run and see it create its tag.

The `dry_run` input is on by default. A dry run skips the Marketplace and publishes a prerelease under
`v<version>-dry-run.<run number>`, a tag that no real release takes. Anyone can check a release:

    gh release verify v<version> --repo finkyagents/finkydeck-vscode
    gh release verify-asset v<version> finkydeck-<version>.vsix --repo finkyagents/finkydeck-vscode
    gh attestation verify finkydeck-<version>.vsix --repo finkyagents/finkydeck-vscode

### Before a release

The version's own changelog entry must be the newest, headed `## <version> (preview)` while the extension is a preview,
with nothing left under **Unreleased**. Commit everything, build the package, and run the check that the workflow runs:

    FINKYDECK_HOME=/tmp/candidate python3 -m deck vscode --package-only
    python3 scripts/check_docs.py --vsix /tmp/candidate/finkydeck-<version>.vsix --tag v<version>

`--tag` is the name that the release will have, compared with the package's version. The tag need not exist, and you do
not make it: the script reads each link to it from the commit checked out, and the release creates it at that commit.

It reads the package without building another, and needs no network, credential or tag. The package must hold what the
commit holds, under one version. Its Marketplace page and the guides may link this repository's files at that version's
tag only, and each link must be in the commit that the tag will name. [README.md](README.md) and the notice for readers
on `main` may link any release in the changelog. Each problem names its page, its target and what to do. The workflow
stops on one before it attests or drafts anything, in a dry run too. A pull request needs no finished changelog entry
and no tag: the gate runs the same script without a package, which checks the links alone.

The check cannot tell whether a guide is right. Before you approve the release, follow
[the first task](docs/first-task.md) by hand with the package, and read what the guides say of each platform.

### After a release

1. The tag must name the commit that the check printed in the run's **build and attest** job, which this prints in full:
   `gh api repos/finkyagents/finkydeck-vscode/commits/v<version> --jq .sha`.
2. The Marketplace must offer the version: `npx --yes @vscode/vsce@4.1.1 show finkyagents.finkydeck`. It can take some
   minutes to appear.
3. Signed out of GitHub, open the links of the extension's Marketplace page and
   `https://github.com/finkyagents/finkydeck-vscode/tree/v<version>/docs`, with **Get started** and the first task.
4. Move the links to the published release, as [Links in the guides](#links-in-the-guides) says.
5. Hand a site that shows the guides the published tag and the full commit from step 1, always as a pair, and only once
   steps 1 to 3 hold. Never hand it a branch, a draft, a dry run's tag, or a tag or commit alone. The site takes the
   guides from that pair by a change of its own that someone reviews. A site that is behind holds up no release.

## Developer Certificate of Origin

Contributions are accepted under the Developer Certificate of Origin 1.1
(https://developercertificate.org/). By contributing, you certify that you wrote the change or otherwise
have the right to submit it under the project's licence (Apache-2.0).

Sign off each commit with `git commit -s`, which adds a `Signed-off-by:` line with your name and email.
A coding agent does not sign off its own commits; when a maintainer merges a pull request that an agent
wrote, the maintainer's merge certifies it.

There is no contributor licence agreement.

## Code of conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).
