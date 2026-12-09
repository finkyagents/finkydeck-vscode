# Changelog

FinkyDeck's changes, newest first. The extension is a preview until 1.0.

## 0.3.0 (preview)

The first public release, for macOS.

- Run coding agents on the issues of a GitHub Project from VS Code. Open the board in an editor tab and run a
  card as research, development or a decision, or queue a task from the **New task** form or a selection in the
  editor.
- Each task works in a git worktree of its own, so several run while you keep working on your own branch. Claude
  Code does the work in a background session; attach to it in a terminal when it asks a question.
- Codex reviews each finished change, and a finding that needs it sends the work back for another round. Turn the
  review off for a project with `review = false`.
- Read a task's report, test run, the reviewer's findings and a read-only diff on one page. **Accept** opens a
  pull request and **Merge** merges it when you say so; **Fix failing checks** and **Resolve merge conflicts**
  queue a session that repairs an open pull request.
- One sidebar shows the deck, the agents' usage limits, and what is queued, working or waiting for you. The deck
  takes no new work once a usage window is fuller than `stop_at_percent`.
- **Setup** in the sidebar creates your account's own GitHub App and signs the deck in with it, keeping its keys
  in the macOS Keychain. The deck does not need the GitHub CLI.
- Edit the deck's settings and each project's in a Settings tab.
- The extension carries the deck and runs it with Python 3.11 or newer, so no checkout is needed. On Windows and
  Linux it shows one message and starts nothing.
