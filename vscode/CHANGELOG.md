# Changelog

FinkyDeck's changes, newest first. The extension is a preview until 1.0.

## Unreleased

- The board has three more filters. **Status** keeps the cards of the columns you tick, and the others stay in place, empty.
  **Stands** keeps the tickets that are ready, blocked, parked, guarded, waiting for the owner or not triaged, by the same rule as
  their cards, so a ticket labelled ready with an open blocker counts as blocked. A ticket that someone works, or whose
  card is in progress, in review or Done, is not among the ready, blocked, parked or not triaged ones. **Type** keeps issue types, on a board whose
  cards have them. Each takes several values, works with the other filters and **By readiness**, and goes with **Clear filters**. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- A development session now asks you less. In its first round it takes the option it would recommend on a choice that is
  easy to undo, goes on, and lists the choice in its report under **Decisions**, for you to read before **Accept**. It
  still asks about scope, security, credentials, money, anything published or sent, deleting data, and a choice that is
  costly to undo. Guarded tickets, decisions, specs and research ask as before. See
  [The contract](../docs/workflows.md#the-contract).
- The guarded label now guards a ticket when its name differs only in case, as GitHub's label names do.
- A question that Claude Code refused to show is no longer kept as your answer, and sessions are no longer told to ask in
  a way that it may refuse. An option's shape now shows indented under it on the task page.
- **Keep going** can be on for a whole project, not only for one epic: it starts the ready tickets of all the project's
  epics, by the board's Priority and then by number. For now you switch it on through the deck's API, and
  `python3 -m deck keep` lists what is on. A project's new `max_parallel` setting limits how many of its tasks are under way
  before Keep going starts another. See [Keep going for a whole project](../docs/board.md#keep-going-for-a-whole-project).
- **Reject** now stops the task's lint run, tests or review, and frees its slot only once their processes are gone. Before,
  tests that ran on their own, a lint run or a review went on after Reject, beside the next task. A process that cannot be
  stopped is named in the rejected task's status, and keeps the slot until it ends. See
  [Rejecting work under way](../docs/workflows.md#rejecting-work-under-way).
- The deck can tell you outside VS Code when a task newly needs you: a question, a hold, work that is ready, a reply or an
  open pull request. Give it a webhook address with `python3 -m deck notify-url`, and it posts a small JSON body there, with
  no issue text, path or diff. Set `notify.digest_at` for a daily digest of what started, is held, waits and merged, and
  `notify.events` to choose what sends a notice. Nothing is sent until you give an address. See
  [Notices](../docs/settings.md#notices).
- A ticket now also waits on the issues GitHub's own **Blocked by** links name, not only on those of the `**Blocked by:**`
  line in its description. **Run ready** and **Keep going** start it once the blockers of both kinds are closed, and its card
  and drawer name them. A linked issue in another repository or on no board counts as closed once it is. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- After a merge, a blocked ticket gets the ready label only once the blockers of both kinds are closed. Before, one whose
  line was clear was labelled ready while a GitHub link still held it, and one that only links blocked kept the blocked
  label. See [What the deck writes to GitHub](../docs/board.md#what-the-deck-writes-to-github).
- The board's milestone, epic, kind and priority filters take several values at once, as the area filter does, each with a
  checkbox for the cards that have none: **No milestone**, **No epic**, **No kind**, **No priority**. A card shows when it
  has one of the ticked values in every filter you use. A value the board no longer has hides no cards now: a line above
  them names it, and **Remove from the filters** drops it. The filters of a tab you already have open are kept. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- A project can leave the whole test command of a revision round to the deck: with `revise_whole_test = false`, the
  session runs the tests that cover its change and any checks the repository's instructions name for a revision round,
  and the deck runs the whole command on its commits as before. The default, `true`, changes nothing. See
  [Who runs the tests in a revision round](../docs/workflows.md#who-runs-the-tests-in-a-revision-round).
- A research task now hands back the tickets it proposes as a list, and its page shows them under the report, each with a
  tick, its size, what it changes and what blocks it. Untick what you do not want: the choice is kept with the task. The
  deck creates no issue from the list, and **Create ticket and queue development** is there as before. A research skill of
  your own is asked for the same list. See [`research`](../docs/workflows.md#research).
- Every reviewer is now told what critical, warning and suggestion mean, and names what reaches a critical or warning
  finding. What it cannot show to be reachable, and wording or style, is a suggestion, which starts no revision round and
  comes to you with the work. `revise_on` keeps its values and its default. See
  [What a finding's severity means](../docs/workflows.md#what-a-findings-severity-means).
- In the API, each open ticket's `flow` has a new `needs_owner`: whether the issue has the label `labels.owner` names, so
  it waits for your decision. A closed issue's `flow`, `null` before, now holds `needs_owner: false`
  alone. No view shows it yet. See [The board](../docs/api.md#the-board).

## 0.5.0 (preview)

The board can show, set, group and filter by a ticket's area, the sidebar and the task page put what needs you first, and
a task whose environment failed waits for you instead of going back to the worker.

**When you update from 0.4.0:**

- Run **Restart the deck**, so that the deck you have running is the new one too.
- After a merge, the deck now closes a parent issue whose sub-issues are all completed. To close a parent yourself, give it
  the label `epic`, or name labels of your own in `labels.keep_open`.
- **Group by epic** and **By readiness** are under **View** on the board, and its filters under **Filters**. **Settings**,
  **Restart the deck** and **Stop the deck** are under **More** in the sidebar.
- A board shows no areas until you choose the field that holds them, under **Board area** in **Settings**.

**A ticket's area**

- A Projects board can name the single-select field that holds a ticket's area, in **Settings** or in a
  `[board_area."<owner>/<number>"]` table of `config.toml`. Each card then shows its area as a chip, and its drawer lists
  it. A board that names no such field looks as before, and one that has no field of the name says so above its cards. See
  [Board area](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/settings.md#board-area) and [A ticket's area](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#a-tickets-area).
- Set it from the board: press `A` on a focused card, or **Area** in its drawer. It shows at once, goes back with the reason
  if GitHub refuses, and its notice has **Undo**. The form `+` opens has **Area** too, for a new issue. See
  [Acting on a card](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#acting-on-a-card).
- Group the board by **Area**, under **View**: one band per area, in the board's own order, then **No area**, each with the
  number of its open, ready, working, blocked and done tickets. A card dropped in another area's band stays where it was,
  and the board says why. See [The board by area](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#the-board-by-area).
- Filter by one or several areas, and by **No area**, under **Filters**. See
  [Columns, cards and filters](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#columns-cards-and-filters).

**Board**

- Cards are easier to scan: the number, kind and priority on one line, then the title, then one status line in words, such
  as **Waits on you · task #41** or **Blocked by #12**. A card's size, and its issue type where it has a kind, are now only
  in its drawer. **Compact spacing**, under **View**, fits more cards in the tab.
- The board says how many of its cards have a task that needs you, such as **2 need you**. Press it to see only those.
- **View** holds the grouping, **By readiness** and a new **Show done**, which hides the Done column and the finished epics.
  A board you close and open again starts with the choices it had last. **Filters** counts what is selected, and each
  selection stays in view with a button that removes it. See
  [Columns, cards and filters](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#columns-cards-and-filters).
- The arrow in a band's heading collapses it, and **Collapse all** and **Expand all**, under **View**, do it for every band
  shown. The tab keeps which are collapsed.
- A card's drawer starts with its deck task and why it waits, then one action. The other runs, **Move to…**, **Priority…**
  and **Open on GitHub** are in **More**. A card that a task works offers no second run.
- **Run ready** and **Keep going** are also on an epic's card and in its drawer, which lists the tickets a batch would start,
  or why each open one cannot. The question before each says that it covers the whole epic, and marks tickets that a filter
  hides or that are in another milestone. See [Run ready and Keep going](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#run-ready-and-keep-going).
- After you move a card to the Status the deck gives queued work, *In progress* by default, the notice offers the run of its
  kind, such as **Implement**, beside **Undo**. The move alone still starts nothing.
- Dragging a card outlines the columns that take it. Grouped by epic, those are its own epic's: a drop in another epic's
  band does nothing now, where it changed the Status. Several quick moves of a card end in one notice, whose **Undo** puts
  it back where it was before them. A new Priority shows at once too. See [Acting on a card](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#acting-on-a-card).
- The arrow keys move from the focused card to the next one on the board.
- A Projects board of more than 5,000 items says how many of them the deck read. See
  [Boards past 5,000 items](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#boards-past-5000-items).
- A large board answers a little sooner when you group it by epic, and less is sent to its tab.
- The column a merge moves cards to counts as completed when it is not named Done: it shows its newest cards with
  **Show all**, and epics with every card in it fold.
- Fixed: a card on a board with many fields could lose its Status or Size, and a kind, milestone or epic filter kept from
  another board could hide every card.

**Sidebar**

- The tasks that need you are right under the deck's state, and what holds queued work, with when a limit resets, is at the
  top. **Usage limits**, closed until you open it, **Open board** and **New task** are at the bottom.
- There is one **Pause** or **Resume** button. The deck's version, uptime, connection and pid are under **Deck details**.
- Each task is a compact row: its title and age, where it stands, **Attach** where its session can be opened, and its next
  step. The rest is in the row's **…** menu. The task you last opened from the sidebar stays marked.
- With more than one project in the deck, every task names its project, and **Working** and **Queued** group their tasks
  under a heading for each. The deck's number for a task is on the line below its title, as **Task 42**.
- A deck that answers late reads **Slow to answer**, and the sidebar keeps the tasks it last read. It no longer waits while
  the deck accepts or merges a task, or waits for GitHub.

**Tasks**

- A task whose lint or test run failed on its environment is held, where the worker was sent to fix what it could not. A
  `prepare` command that fails is run once more first. A `lint` or `test` command that could not look up a host or fetch a
  package holds the task too: those commands run without a network, so what they download belongs in `prepare`. **Retry**
  then runs the checks again on the same commit without a session. See
  [When the environment fails](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/workflows.md#when-the-environment-fails).
- The new setting `review_beside_tests`, off by default, starts a round's review together with its test run. A review that
  sends the work back stops the tests, and work it approves still waits for them. See
  [The review beside the tests](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/workflows.md#the-review-beside-the-tests).
- A parent issue is closed, with a comment, once its last sub-issue is completed, and the tickets that waited on it are
  unblocked. A parent labelled `epic` or with a section label stays open. `python3 -m deck parents` lists the parents
  finished before, and closes them with `--close`. See
  [Parents close with their last sub-issue](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/board.md#parents-close-with-their-last-sub-issue).
- **Merge** on a pull request that changes a GitHub Actions workflow says to merge it on GitHub, and the deck finishes the
  task once it is merged there. **Accept** holds a new branch that is behind a workflow change on its base, which GitHub
  refuses from the deck's App, and names the `git push` to run. See
  [When something is missing](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/getting-started.md#when-something-is-missing).
- **Accept** no longer holds a task because a short pattern of the project's deny list matches the bytes of an image or
  another binary file by chance: there the scan reads only runs of 12 or more printable ASCII characters, so it misses a
  private string in a shorter run. Text is scanned as before. See [The deny list](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/public-private.md#the-deny-list).
- A task's page has one row of at most two buttons, with what the task needs first, and **More**. It shows the question, or
  the report and the findings, sooner: changed lines, models and tokens are under **Run details** at its end.

**API and log**

- `GET /api/board` gives every single-select field of a Projects board, the option each card has in it, and each card's
  area. `POST /api/board/area` sets or clears an area, and `POST /api/board/item` takes one. See
  [the API](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/api.md#the-board).
- `deck.log` says why an Accept, a Merge or another action was refused, with secrets and matches of a deny list hidden, and
  has one line for each request that took 2 seconds or more. See [Refused requests](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/api.md#refused-requests) and
  [Slow requests](https://github.com/finkyagents/finkydeck-vscode/blob/v0.5.0/docs/api.md#slow-requests).

**Fixes**

- A `finkydeck.pollSeconds` that is not a number counts as the default, 15 seconds. It made the window read the deck's
  tasks without a pause.
- A New task form that loads after the deck stopped says so and offers **Start**. It stayed empty.
- Changing `finkydeck.url` or `finkydeck.home` takes the last deck's tasks off the screen at once. A window whose
  `finkydeck.home` changes while its sign-in is being read takes the new home's sign-in, and a request waiting for the
  sign-in meanwhile is not sent.
- A file in the **Changes** tab still opens after an earlier, slower read of the changes ends.
- Tab and Shift+Tab in an open menu move on from the button that opened it.
- In the dark high contrast theme, a **Keep going** that is on has a border that tells it from one that is off.

## 0.4.0 (preview)

FinkyDeck now runs on Windows as well as macOS, has boards for personal accounts, and lints a task's work before it
tests it.

**When you update from 0.3.0:**

- Run **Restart the deck**, so that the deck you have running is the new one too.
- The deck now needs Claude Code 2.1.257, Codex 0.122.0 or Copilot CLI 1.0.104 at least. A task whose agent is older
  is held, naming the command that updates it: run that, then **Retry**.
- A GitHub App made by 0.3.0 cannot read an organization's **Priority** field. Give the App the organization permission
  **Issue fields** (read), and accept it where the App is installed. Until then the board works with Priority off and
  says so.
- **Setup** may ask you to trust a project that 0.3.0 passed: Claude Code's trust in a folder above the project no
  longer counts. Choose **Trust folder** and accept Claude Code's prompt.

**Windows**

- The deck runs on Windows, with its secrets in Credential Manager. Claude Code, Codex and the Copilot CLI are started
  from where their installers or npm put them. The extension keeps the deck running while VS Code is open; there is no
  start at login.
- Windows has no sandbox for a project's commands. A task of a project that sets `test` or `prepare` is held before it
  starts, and a `lint` run is skipped.

**Boards**

- A personal account has a board: its repository's issues, with labels as the columns. With a sign-in of its own, by an
  OAuth App of yours or a classic token, the account's GitHub Projects boards open too.
- **Run** on a card says which checkout the task works in and where its pull request opens. When public code takes its
  issues from a private repository, development can also run in that repository's own checkout: choose it in the same
  question. The issue is then labelled guarded, so that **Run ready** and **Keep going** never take it to the public
  code. The **New task** form names the checkout and the repository as well.
- A task is held, not started or pushed, when its project has become another checkout or repository than when it was
  queued, or its remote changed while the deck was running.

**Lint**

- A project's `lint` command runs on a development task's commits before the tests, in the same sandbox. A failed run
  goes back to the worker by itself, up to `lint_rounds` times and apart from `review_rounds`, and the task's status
  names what came of it.

**Agents and tasks**

- A task's page has an **Attempts** tab: for each session and review, the model and effort the deck requested, the
  setting they came from, and what the agent's own records show it ran on, with its helpers apart. What the records do
  not show reads `unknown`, as for every Codex review. A task from before this keeps only its last request.
- The page's token totals are what the worker transcripts available record, helpers included.
- **Session output** shows every turn of a Copilot session, with what Copilot said and ran.
- Usage limits are read and shown only for the agents your projects use.
- A task whose Claude Code session has finished no longer stays **Working** until its time limit when Claude Code goes on
  listing the session as working: the deck collects it after three passes, or shows it as waiting for you when its last
  words end on a question.
- After a task merges, the temporary files its Claude Code sessions left in Claude Code's own job folders are removed.
- A Claude Code session's copy of a `skills_path` skill is in the project, beside the task's worktree in
  `.claude/worktrees/deck-<id>-skills`, where your trust in the project covers it. Claude Code 2.1.326 and later starts
  no session with the copy where it was, in the deck's home. The copy is removed with the task. A task is held when
  something else is at that path, or when the project's `.gitignore` leaves the folder in `git status`.

**Setup**

- On macOS the deck also looks for its commands in Homebrew's folders, `/usr/local/bin` and `~/.local/bin`, so it finds
  them when VS Code was opened from the Dock. The new `finkydeck.path` setting names more folders.
- In **Settings**, a worker or reviewer the project leaves unset reads `The deck's (copilot)` when the deck runs
  Copilot; it used to read `claude` or `codex` whatever the deck ran. A project can also be set to the worker the deck
  uses, so that it keeps it when the deck's changes.
- **Setup** checks Claude Code's trust by the project's own repository, as Claude Code keeps it. A project under a
  trusted folder used to pass, and its first task then failed with `Workspace not trusted`.
- **Setup** shows each agent with its version, has a button for more of its fixes, asks GitHub again when the App's
  access may have changed, and still says why a sign-in failed after a restart.

**Look**

- FinkyDeck has a mark of its own, two stacked cards with three connected nodes, in the Activity Bar, on its editor tabs
  and in the Marketplace.
- The icon on the board, task, **New task** and **Settings** tabs is light on a dark theme. It was black on every theme.
- Commands, paths and other code within text can be read in the High Contrast Light theme. They were white on light grey.

**Guides**

- **Get started** goes from the Marketplace to a first task, and **Your first development task** follows one small task
  to a diff you have read. **Set up with an agent's help** has a prompt for a coding agent that proposes your project's
  settings and shows them before it changes any.
- **What FinkyDeck sends where** has its own page. **Settings** shows which model and effort a session runs on,
  **Workflows** follows a task from the queue to its merge, and **Public code, private issues** shows which checkouts to
  register.
- The guides turn a project's review off with an empty `reviewer.agent`. A `review = false` in `config.toml` still
  works, and becomes that the next time a setting is saved.

## 0.3.0 (preview)

The first public release, for macOS.

- Run coding agents on the issues of a GitHub Project from VS Code. Open the board in an editor tab and run a
  card as research, development or a decision, or queue a task from the **New task** form or a selection in the
  editor.
- Each task works in a git worktree of its own, so several run while you keep working on your own branch. The
  worker, Claude Code or the Copilot CLI as `worker.agent` says, does the task. Claude Code works in a background
  session you attach to in a terminal when it asks a question; the Copilot CLI runs one turn at a time, and its
  session is yours to attach to between turns.
- The reviewer, Codex, Claude Code or the Copilot CLI as `reviewer.agent` says, reads each finished change, and a
  finding that needs it sends the work back for another round. The first run picks a worker that can work from the
  agents it finds, and a reviewer other than the worker, or, when it finds no other, the worker reviews too; each
  project can choose its own. An empty `reviewer.agent` turns a project's review off.
- Read a task's report, test run, the reviewer's findings and a read-only diff on one page. **Accept** opens a
  pull request and **Merge** merges it when you say so; **Fix failing checks** and **Resolve merge conflicts**
  queue a session that repairs an open pull request.
- One sidebar shows the deck, the agents' usage limits, and what is queued, working or waiting for you. New work
  for an agent waits once one of its usage windows reaches `stop_at_percent`, while other agents' work goes on.
  During the `night`, a Claude Code window that resets before morning may be used up.
- **Setup** in the sidebar creates your account's own GitHub App and signs the deck in with it, keeping its keys
  in the macOS Keychain. The deck does not need the GitHub CLI.
- Edit the deck's settings and each project's in a Settings tab.
- The extension carries the deck and runs it with Python 3.11 or newer, so no checkout is needed. On Windows and
  Linux it shows one message and starts nothing.
