# Contributing to FinkyDeck

Thank you for your interest. FinkyDeck is in a private preview, so pull requests from
outside the maintainers are not open yet. Bug reports and ideas are welcome once the
repository is public.

## How changes are made

- One issue per pull request. Keep a change under 400 changed source and test lines.
- Put the tests in their own commit, before the change they cover.
- The gate (lint, type check and tests) passes before review.
- Install the pre-commit hooks once per clone; they run the gate's fast checks and the
  commit-message check when you commit (see below).
- Comments explain why the code is the way it is, in plain words. They do not tell the
  history of a change or name the tools, reviews or tickets behind it.
- The pull-request description becomes the squash commit message. Use the template's
  headings, and leave out tool-attribution lines.

## Pre-commit hooks

`.pre-commit-config.yaml` runs, at commit time: whitespace, line-ending and file-format
checks, a private-key and secret scan (gitleaks), `ruff check`, `ty check`,
`scripts/lint-public.sh`, `scripts/lint-platform.sh`, zizmor on the workflows,
and a refusal of commits to `main`. A commit-msg hook runs
`scripts/lint-commits.sh --message`, so a message with a tool-attribution line is refused.
The tests stay in `sh scripts/check.sh`. Install with pre-commit 4.7 (prek works too):

    uv tool install pre-commit==4.7.0
    pre-commit install
    pre-commit run --all-files

`pre-commit install` sets up both the pre-commit and the commit-msg hook. Install the tool
with `uv tool install` rather than running it through `uvx`: the hook script remembers the
interpreter that installed it, and `uvx` keeps that interpreter in a cache that can be
cleared. CI runs every hook on every pull request, and
then `pre-commit run --all-files --hook-stage manual`: a checkout stages nothing for the
commit-time gitleaks hook, so a second gitleaks hook scans the committed history instead.

`sh scripts/lint-public.sh --history` runs the public lint's name and home-path checks over
every commit on every ref, with the private folders and the commit messages. It is not in the
gate; maintainers run it before the repository is made public.

## Developer Certificate of Origin

Contributions are accepted under the Developer Certificate of Origin 1.1
(https://developercertificate.org/). By contributing, you certify that you wrote the change
or otherwise have the right to submit it under the project's licence (Apache-2.0).

Sign off each commit with `git commit -s`, which adds a `Signed-off-by:` line with your
name and email. A coding agent does not sign off its own commits; when a maintainer
merges a pull request that an agent wrote, the maintainer's merge certifies it.

There is no contributor licence agreement.

## Code of conduct

This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).
