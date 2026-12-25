# What FinkyDeck sends where

FinkyDeck sends no telemetry: no usage data, crash report or update check goes to us or anyone else. What
leaves your machine goes to GitHub, to an agent's own service, or to an address GitHub or your own setup
names: the host GitHub redirects an Actions log to, and a project's git remote when it is not on GitHub.

| From | To | What |
|---|---|---|
| The extension | The deck on this machine: `127.0.0.1`, `[::1]` or `localhost` | Its API calls, with its sign-in token. A GitHub link you click opens in your browser, at `github.com`. |
| The deck | `api.github.com` | With your GitHub sign-in or an installation token: the issues, board, pull requests, checks, labels and comments of the projects you add. With the sign-in or classic token you give for a personal account's Projects boards: those boards' reads and writes, and that token's own scopes. A JWT signed with the App's private key, which stays on this machine, mints each installation token. When you create the App, the one-time code GitHub hands back goes with no sign-in, and collects the App's id and key. |
| The deck | The host GitHub redirects an Actions log to | A request for a failed job's log, at the short-lived signed address GitHub gives, without the token. |
| The deck | `github.com` | The device-flow sign-in and its refresh, and git's fetches and pushes to a project's HTTPS remote on GitHub, with that token. |
| git, as you set it up | A project's SSH remote, or one not on GitHub | git's fetches and the branch Accept pushes, with your own git credentials. A push address not on GitHub must be the one the deck first read for that checkout and remote in this run: at its start, or when you add the project. |
| Your browser | `github.com` | **Create the App**: a deck page at `127.0.0.1` has your browser send the App's manifest to GitHub. |
| The worker and reviewer | Their own services | Claude Code, Codex and Copilot CLI run as you, with their own sign-ins: the brief, the issue and what they read in the worktree go to Anthropic, OpenAI or GitHub under each agent's own settings. That includes the end of each failed job's log, which **Fix checks** puts in its brief, and for Claude Code the files it reads in a project's `add_dirs` folders. |
| You, running doctor's fix for a missing Codex on Windows, or an old one its installer put there | `chatgpt.com` | The download of Codex's own installer. The deck only names that command; it never runs it. |
| A project's `prepare` command | What it reaches | It runs with the network open. The tests reach only this machine. |

The extension's `.vsix` carries no npm package, and the deck runs on Python's standard library alone.
