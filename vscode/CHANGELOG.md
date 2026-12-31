# Changelog

FinkyDeck's changes, newest first. The extension is a preview until 1.0.

## Unreleased

- A `finkydeck.pollSeconds` that is not a number counts as the default, 15 seconds. It made the window read the deck's
  tasks without a pause.
- A New task form that loads after the deck stopped says so and offers **Start**. It stayed empty.
- A window whose `finkydeck.home` changes while its sign-in is being read takes the new home's sign-in. It took none, and
  pairing in that moment replaced the token kept for that home. A request waiting for the sign-in while `finkydeck.url`
  or `finkydeck.home` changes is not sent.
- After you move a card to the Status the deck gives queued work, *In progress* by default, the notice offers the run of
  its kind beside **Undo**, such as **Implement**. The move alone still starts nothing: the button asks the question
  **Run** always asks. A card with a task or an open pull request, one that is blocked, parked or guarded, and one with
  no kind get only **Undo**. See [Acting on a card](../docs/board.md#acting-on-a-card).
- **Accept** no longer holds a task because a short pattern of the project's deny list matches the bytes of an image or
  another binary file by chance. In a binary file, one with a zero byte near its start or that the base branch's
  `.gitattributes` marks binary, the scan now reads only runs of 12 or more printable ASCII characters, so it misses a
  private string in a shorter run. Text files, paths, commit messages and the pull request's title and
  body are scanned as before. See [The deny list](../docs/public-private.md#the-deny-list).
- **Merge** on a pull request that changes a GitHub Actions workflow says to merge it on GitHub, where it gave GitHub's
  refusal and nothing to do about it. The deck finishes the task once it is merged there. **Accept** also holds a new
  branch that is behind a workflow change on its base, which GitHub refuses from the deck's App, and names the `git push`
  to run, as it does for a branch that changes a workflow itself. See
  [When something is missing](../docs/getting-started.md#when-something-is-missing).
- A task whose lint or test run failed on its environment is held, where the worker was sent to fix what it could not.
  A `prepare` command that fails is run once more, and holds the task if it fails again. A `lint` or `test` command that
  could not look up a host or fetch a package holds it too: those commands run without a network, so what they download
  belongs in `prepare`. **Retry** then runs the checks again on the same commit, once a slot is free, without starting a
  session, and **Send back** still gives the failure to the worker. See
  [When the environment fails](../docs/workflows.md#when-the-environment-fails).
- A large board answers a little sooner when you group it by epic: laying out a made-up board of 2,000 cards takes about a
  third of the time it did, and little more than half as much is sent to its tab.
- The deck setting `review_beside_tests`, off by default, starts a round's review together with its test run. A review
  that sends the work back stops the tests and starts the revision, so slow tests no longer run to their end first. An
  approval alone does not make the work Ready: it waits for the test run to finish, and the task's status says how far
  the tests are.
  See [The review beside the tests](../docs/workflows.md#the-review-beside-the-tests).
- A Projects board can name the single-select field that holds a ticket's area, in a `[board_area."<owner>/<number>"]`
  table of `config.toml`. Each card on the board then shows its area as a chip, and its drawer lists it, with **No area**
  for a ticket that has none. A board that names no such field looks as before, and one that has no field of the name says
  so above its cards. `GET /api/board` gives each card's area, and `POST /api/board/area` sets or clears it. See
  [Board area](../docs/settings.md#board-area) and [A ticket's area](../docs/board.md#a-tickets-area).
- Set a ticket's area from the board: press `A` on a focused card, or **Area** in its drawer, and choose one of the board's
  areas or **No area**. It shows at once, goes back with the reason if GitHub refuses, and its notice has **Undo**. A
  Priority now shows at once too, and several quick changes of one end in one notice. The changes of one card are written
  one after another. See [Acting on a card](../docs/board.md#acting-on-a-card).
- Choose a new issue's area as you add it: the form `+` opens has **Area** on a board that names an area field. Grouped by
  area, each band's Status columns have a `+` too, which starts from that band's area. The question before the issue is
  made names the area, and an area that could not be set afterwards is said in the notice. `POST /api/board/item` takes
  `area`. See [Acting on a card](../docs/board.md#acting-on-a-card).
- A board that names an area field can be grouped by **Area**, under **View**: one band per area, in the board's own order,
  then **No area**, each with the number of its open, ready, working, blocked and done tickets. The columns in a band are
  the Status ones, or those of **By readiness**. An epic is a card in the band of its own area. In the Status columns, a
  card dropped in another area's band stays where it was, and the board says why. The columns of **By readiness** take no
  drop. See
  [The board by area](../docs/board.md#the-board-by-area).
- Filter a board that names an area field by one or several areas, under **Filters**, and by **No area** to find the
  tickets without one. The other filters and the search still apply, and each area is a selection of its own that you can
  remove. An area the board no longer has hides no card: a line above the board names it. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- The arrow keys move from the focused card to the next one on the board, and pass over a collapsed band. See
  [Acting on a card](../docs/board.md#acting-on-a-card).
- On a board grouped by epic or area, the arrow in a band's heading collapses it to its heading and counts, and
  **Collapse all** and **Expand all**, under **View**, do it for every band shown. The tab keeps which are collapsed, for
  each board and grouping, through updates, filters and a reload. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- The Settings tab has a **Board area** section, where you choose that field for each Projects board from the
  single-select fields the deck last read from it, or **None**. A board the deck has not read yet takes a typed name, and
  a saved name that is no longer on the board is marked so and kept until you change it. See
  [Board area](../docs/settings.md#board-area).
- With more than one project in the deck, every task in the sidebar names its project, and **Working** and **Queued** group
  their tasks under a heading for each project, with a line in the project's colour. **Needs you** stays one list, the most
  urgent first. The deck's number for a task moved from the front of its title to the line below, as **Task 42**, so a title
  that starts with its issue's number no longer shows two. See
  [How a task moves](../docs/workflows.md#how-a-task-moves).
- Board cards are easier to scan: the number, kind and priority on one line, then the title, then one status line that
  says in words where the card stands, such as **Waits on you · task #41** or **Blocked by #12**, where a task was only a
  number in a badge. A card's size, and its issue type where it has a kind, are now only in its drawer. **Compact
  spacing**, under **View**, fits more cards in the tab and is kept with the other View choices. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- Dragging a card on the board outlines the columns that take it. On a board grouped by epic those are its own epic's:
  dropping it in another epic's band does nothing now, where it changed the Status and left the epic as it was. The
  notice after a move says that only the Status changed. Several quick moves of a card end in one notice, whose **Undo**
  puts it back where it was before them. See [Acting on a card](../docs/board.md#acting-on-a-card).
- The board says how many of its cards have a task that needs you, beside the number of cards: **2 need you**. Press it to
  see only those cards. It works with the search and filters, and **Clear filters** turns it off. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- In the dark high contrast theme, a **Keep going** that is on has a border that tells it from one that is off.
- **Group by epic** and **By readiness** are now under **View**, beside **Filters**, with a new **Show done**. Turn it off
  to hide the Done column and the finished epics; nothing changes on GitHub. **Clear filters** leaves these choices, and
  a board you close and open again starts with the ones it had last. See
  [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- The column a merge moves cards to counts as completed when it is not named Done (`merged` under Board status in
  Settings): it shows its newest cards with **Show all**, and epics with every card in it fold.
- A card's drawer starts with its deck task: why it waits, and when a usage limit resets where the deck knows it. Under
  that is one action, **Attach**, **Review task** or **Open task**, or, where no task works it, the run of the card's kind
  if the deck allows it.
  The other runs, **Move to…**, **Priority…** and **Open on GitHub** are now in **More**. **Attach** shows only where the
  session can be opened, and a card that a task works offers no second run. See
  [Acting on a card](../docs/board.md#acting-on-a-card).
- **Run ready** and **Keep going** are on an epic's card and in its drawer, not only on its band on a board grouped by epic.
  The drawer lists the tickets a batch would start, or why each open one cannot, where the button used to disappear.
  The question before each says that it covers the whole epic, and marks tickets that the board's filter hides or that
  are in another milestone. With more than 12 tickets to start, the card and the band open the drawer, which lists them
  all, before anything is asked. See [Run ready and Keep going](../docs/board.md#run-ready-and-keep-going).
- The board's assignee, kind, priority, milestone and epic filters are now under **Filters**, beside the search. The
  button counts what is selected, and each selection stays in view with a button that removes it, next to
  **Clear filters**. See [Columns, cards and filters](../docs/board.md#columns-cards-and-filters).
- A kind, milestone or epic filter kept from another board no longer hides every card of a board that has none to
  choose from. It is set aside, as Priority's was, and applies again on a board that has it.
- A task's page has one row of actions, under its tabs whichever is open: at most two buttons, with what the task needs
  first, and **More**. **Attach in terminal** shows once, and **Resolve merge conflicts** and **Fix failing checks** come
  before **Merge pull request**. **Reject, keep branch**, **Open worktree in new window…** and **Refresh** are now in
  **More**. Pull requests and the tickets task are links among the task's facts.
- Tab and Shift+Tab in an open menu now move on from the button that opened it.
- The sidebar shows the tasks that need you right under the deck's state. **Usage limits**, closed until you open it,
  **Open board** and **New task** are together at its bottom, which never covers a task. A limit that holds work says why
  and when it resets at the top. **Setup** moves below the tasks once it holds nothing to do, and the list of boards shows
  only where there are several.
- The sidebar has one **Pause** or **Resume** button beside the deck's state, where a paused deck offered **Resume**
  three times. **Settings**, **Restart the deck** and **Stop the deck** are in the **More** menu next to it, with **Force
  stop** apart at its end. The deck's version, uptime, connection and pid are under **Deck details**, closed until you
  open it.
- Each task in the sidebar is now a compact row: its title and age, where it stands, **Attach** where its session can be
  opened, and its next step. The rest is in the row's **…** menu, **Merge** too while the pull request has a conflict or
  failing checks. The kind and the issue show when you point at the title, and the project where the deck has only one.
  The task you last opened from the sidebar stays marked as rows move, and a question stays where you scrolled it.
- A board tab now saves its grouping as `group`, and reads what an older version saved. For one release it
  also writes the old `lanes` key, so a tab opens grouped the same after a return to that version.
- After a merge, the deck closes a parent issue whose sub-issues are now all completed, with a comment, and unblocks
  the tickets that waited on it. The task says which parent it closed, or why it left it open. A parent labelled
  `epic` (`labels.keep_open`) or with a section label stays open. `python3 -m deck parents` lists the parents finished
  before, and closes them with `--close`. See
  [Parents close with their last sub-issue](../docs/board.md#parents-close-with-their-last-sub-issue).
- The sidebar no longer shows a deck that answers late as one that does not answer. It says **Slow to answer**, keeps
  the tasks it last read and asks again by itself.
- The sidebar's read of the deck no longer waits while the deck accepts or merges a task, or waits for GitHub, which
  could take longer than the extension waits.
- `deck.log` says why an Accept, a Merge or another action was refused, where it had only the route and `409`. The
  reason is on the same line, cut at 300 characters, with secrets and matches of a deny list hidden. See
  [Refused requests](../docs/api.md#refused-requests).
- `deck.log` has one line for each request that took 2 seconds or more, with its route and how long it took, and one
  line in place of a traceback when the extension had stopped waiting. See
  [Slow requests](../docs/api.md#slow-requests).
- Changing `finkydeck.url` or `finkydeck.home` takes the last deck's tasks off the screen at once, and nothing it
  still answers is shown.
- A card on a board with many fields no longer loses its Status or Size: the deck read only the first 20 values of a card.
- `GET /api/board` answers every single-select field of a Projects board, and the option each card has in it. See
  [the API](../docs/api.md#the-board).
- A Projects board of more than 5,000 items says above its cards how many of them the deck read, and the counts of
  cards on a board read in part end in `+`, or say they are of the cards read where they can fall. See
  [Boards past 5,000 items](../docs/board.md#boards-past-5000-items).
- A task's page shows the question, or the report and the findings, sooner: the lines each round changed, the models
  and the tokens are under **Run details**, closed at the end of the page. Errors, warnings and your own note on work
  you sent back stay at the top. When the task moves on, the page keeps **Run details** open or closed and the keyboard
  on the control it was on.
- A file in the **Changes** tab still opens after an earlier, slower read of the changes ends.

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
