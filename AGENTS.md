# Working in this repository

Rules for coding agents and people alike. [CONTRIBUTING.md](CONTRIBUTING.md) has the same rules for
contributors; this file adds what an agent needs to run the gate and shape a change.

## The gate

Run `sh scripts/check.sh` before every commit; it must exit 0. It runs:

- `ruff check`, and `ty check --error-on-warning` once each for Linux, macOS and Windows, pinned in
  `pyproject.toml` and `uv.lock` (`uv sync --locked` installs them);
- the Python tests: `unittest` on Python 3.11 or newer;
- `scripts/lint-public.sh`: no private names, home paths or plan references in the repository;
- `scripts/lint-platform.sh`: the platform rule below;
- `scripts/check_docs.py`: the documents' links, and the pages the docs index must lead to;
- the extension's `npm run check` (`tsc`, then ESLint) and `npm test`, once `npm ci` has run in `vscode/`.

`sh scripts/check.sh lint`, `test` or `vscode` runs one part. CI runs the lint and type check on Linux,
the tests on macOS and Windows, the extension's checks on Linux and Windows, `pre-commit run --all-files` and its manual stage (gitleaks on the committed history),
and `scripts/lint-commits.sh` on the pull request's commits, on every pull request, one from a fork too,
without secrets. It also builds the `.vsix` on macOS and attaches it to the run.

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

- One issue per pull request, under 400 changed source and test lines.
- Functions stay under ruff's complexity limit of 10; split a function rather than silence the rule.

## Commits

- Put the tests in their own commit, before the change they cover.
- No tool-attribution lines: no `Co-authored-by` or "Generated with" line naming a coding tool or
  model. `scripts/lint-commits.sh` rejects them.
- An agent does not add `Signed-off-by`; a maintainer's merge certifies the change.

## Pull requests

The description becomes the squash commit message. Use the template's headings, and in
**Change outline** give the smallest view that shows the change's shape: a file tree, a call tree,
pseudocode, or a diff where that shape already existed.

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
