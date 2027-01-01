# Working in this repository

Rules for coding agents and people alike. [CONTRIBUTING.md](CONTRIBUTING.md) has the same rules for
contributors; this file adds what an agent needs to run the gate and shape a change.

## The gate

Run `sh scripts/check.sh` before every commit; it must exit 0. It runs:

- `ruff check`, and `ty check --error-on-warning` once each for Linux, macOS and Windows, pinned in
  `pyproject.toml` and `uv.lock` (`uv sync --locked` installs them);
- the Python tests: `scripts/run_tests.py` on Python 3.11 or newer, which runs each `unittest` module in a process of
  its own, four at once;
- `scripts/lint-public.sh`: no private names, home paths or plan references in the repository;
- `scripts/lint-platform.sh`: the platform rule below;
- `scripts/check_docs.py`: the documents' links, and the pages the docs index must lead to;
- the extension's `npm run check` (`tsc`, then ESLint) and `npm test`, once `npm ci` has run in `vscode/`.

One exception: when the deck's brief for a revision round leaves the whole command to the deck, run only these parts
before you commit, and the deck runs the gate on your commits:

- `sh scripts/check.sh lint`;
- the Python test modules of the files you changed, such as `test_tasks.py` for `deck/tasks.py`, each as shown below;
- `sh scripts/check.sh vscode`, for a change in `vscode/`.

`sh scripts/check.sh lint`, `test` or `vscode` runs one part. CI runs the lint and type check on Linux,
the tests on macOS and Windows, the extension's checks on Linux and Windows, `pre-commit run --all-files` and its manual stage (gitleaks on the committed history),
and `scripts/lint-commits.sh` on the pull request's commits, on every pull request, one from a fork too,
without secrets. It also builds the `.vsix` on macOS and attaches it to the run.

While you work, run only the modules your change reaches. To see whether a failure comes from modules running at the same
time, run everything in one process (`python3` is 3.11 or newer; on Windows, `py`):

    python3 -X utf8 -m unittest discover -s tests -p test_board.py   # one module, as the gate runs it
    python3 -X utf8 -m unittest discover -s tests                    # every module in one process

`TEST_PROCESSES=1 sh scripts/check.sh test` keeps a process for each module and runs them one after the other.

`sh scripts/lint-public.sh --history` is not part of the gate. It searches every commit on every ref
instead of the files: lines added or removed, paths under the private folders `.gitignore` lists, and
commit messages. Run it after `git fetch --all` before the repository is made public: a line a later
commit removed is still in its history.

## Pre-commit hooks

`.pre-commit-config.yaml` runs the gate's fast checks when you commit: ruff, ty and both repository
lints through `uv run --locked`, file hygiene, gitleaks and zizmor. Its commit-msg hook
runs `scripts/lint-commits.sh --message` on the message. The tests are not a hook; run the gate.
Install once per clone with `uv tool install pre-commit==4.7.0`, then `pre-commit install`
(prek reads the same file). [CONTRIBUTING.md](CONTRIBUTING.md#pre-commit-hooks) lists every hook.

The hooks need a writable pre-commit cache and network access to build their tools. A sandbox
that denies them makes a hook fail, and a failing hook refuses the commit: do not get past it with
`--no-verify`; report the failure instead.

## Size

- One issue per pull request. Plan an issue to change under 400 source and test lines, and split it while planning when
  it would not: small changes need fewer review rounds.
- The limit is for planning. Do not split finished work, or stop to ask, because it came out larger: give the line count
  and the reason in the report. When you review a change, do not report its size as a finding.
- Functions stay under ruff's complexity limit of 10; split a function rather than silence the rule.

## Before you report

Read your whole diff against the base once more, as a reviewer would, and fix what you find before you write the report:

- **Each acceptance check of the task:** name the test or the command that shows it, and see it pass. A test that would
  still pass without the change shows nothing.
- **Each place the change reaches:** search for the other callers, views and settings that use what you changed.
- **Each value and step you added:** what happens when it is empty, missing, stale or refused, when the step fails
  half way, on a retry, after a restart, and on each platform the deck supports.
- **Each document** in [what a change updates](CONTRIBUTING.md#what-a-change-updates): it says what the code now does.

In a revision round, do this for the lines the round changed.

## Commits

- Put the tests in their own commit, before the change they cover.
- No tool-attribution lines: no `Co-authored-by` or "Generated with" line naming a coding tool or
  model. `scripts/lint-commits.sh` rejects them.
- An agent does not add `Signed-off-by`; a maintainer's merge certifies the change.

## Pull requests

The description becomes the squash commit message. Use the template's headings, and in
**Change outline** give the smallest view that shows the change's shape: a file tree, a call tree,
pseudocode, or a diff where that shape already existed.

## Documentation

- A change to setup, a command, a setting or its default, the API, an agent's role, a platform's support, a workflow or
  how a view looks updates the documents, examples and screenshots that describe it in the same pull request.
  [CONTRIBUTING.md](CONTRIBUTING.md#what-a-change-updates) lists which.
- What a user notices goes under **Unreleased** in `vscode/CHANGELOG.md`.
- Open each link and run each command or example that you add or change.
- In the pull request, answer `Documentation:` under **Acceptance checks**: which user-facing documents changed, or why
  none needs to. A refactor that no user can notice changes none, so edit no prose for it.
- `docs/` on `main` describes the code on `main`. There is no documentation branch, and the root `README.md` holds only
  what a first visit needs: leave it alone unless that changes.
- When you review a change, compare it with that list and report a document it leaves wrong or incomplete.

## Comments

Comments explain why the code is the way it is, in plain words. They do not tell the history of a
change, and they do not name the tools, reviews or tickets behind it.

## Python

- The deck runs on the standard library alone.
- Pass `encoding=` to every `open()`, `read_text()` and `write_text()` of text (ruff's `PLW1514`), so
  a file does not change meaning with the user's locale.
- Calls that tie the deck to one operating system live in `deck/system.py` only: `fcntl`,
  `msvcrt`, `os.killpg`, `os.setsid`, `launchctl`, `sandbox-exec`, `os.fchdir`, `O_NOFOLLOW`,
  `O_DIRECTORY`, `os.getuid` and `os.fchmod`. Other modules
  call `deck.system`, so a port to another platform has one module to change.
