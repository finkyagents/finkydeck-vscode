# The board

The board is a GitHub Project (v2), or [a personal repository's issues](#a-personal-accounts-board), opened in a
VS Code editor tab. From it you run issues as tasks,
move cards, set priorities and add issues. The deck reads and writes the board through GitHub's GraphQL API
as the user you signed in with your account's GitHub App (**Sign in to GitHub** under Setup, or
`python3 -m deck signin`); the App's installation needs write access to the organization's Projects.

<!-- SCREENSHOT board-grouped: the board grouped by epic, dark theme, made-up data -->

## Opening a board

**Open board** in the sidebar, or **FinkyDeck: Open board** and **FinkyDeck: Pick board…**, opens a
board in its own tab; open tabs come back after a reload. The picker lists the open projects of the
owners of your configured repositories. A board can span several repositories: each card's repository
maps to the deck project that works it, and cards from a repository no project works are shown dimmed.

## A personal account's board

A GitHub App's token cannot reach a Projects board that a personal account owns. For a project whose issues
repository belongs to a personal account, the deck makes the board from that repository's issues, open and
closed. The picker and the board's header show it as **Issues of owner/repo**. It works as a Projects board does,
Run ready, Keep going and the Status a task sets included, except that:

- **Its columns are labels.** They are Backlog and Ready (`board_labels.columns`), then the Status names a task sets
  ([Board status](settings.md#board-status)): In progress, In review and Done. An issue is in the column it has a
  label named after, in any case. Moving its card swaps that label, and creates it when the repository has none.
  An issue with no such label is in the first column, or in Done once it is closed. With the labels of two
  columns, it is in the earlier one.
- **Priority and Size are labels** too (`board_labels.priority`, `board_labels.size`). Iteration is empty.
- **It has no area field.** Such a board has no fields, so it ignores a [`[board_area]`](settings.md#board-area) table
  that names it.
- **A card shows its issue type**, such as Bug. Run still goes by its `kind:` label.
- **It has the newest 5,000 issues**, where a Projects board has its first 5,000 items
  ([Boards past 5,000 items](#boards-past-5000-items)).

In `config.toml` such a board is named `<owner>/repo:<name>`, as in `[board_status."octocat/repo:notes"]`.

## A personal account's own Projects board

The account's GitHub Projects boards join the picker, beside the boards above, once the deck has a token that reaches
them. **Setup** offers this for a project whose issues repository belongs to a personal account: press
**Use its Projects board** and pick one of three ways. **Keep the issues board** puts the offer away for that account;
**Use the personal account's Projects board** under **More** in the sidebar still makes it, and the row comes back
once you start a sign-in there or GitHub ends one.

- **Sign in for this board** with an OAuth App of your own. The first time, VS Code opens GitHub's new OAuth App page
  with its name and addresses filled in: tick **Enable Device Flow**, register it, and paste its Client ID
  (`github_oauth_client_id`). It needs no client secret. Then choose what the sign-in covers and enter the code it
  shows on GitHub. The deck renews the sign-in by itself.
- **Use a token instead**: paste a classic token with the `project` scope alone, or `project` and `repo`. The deck
  asks GitHub which scopes it has and refuses any other, `read:project` included, as no card can be moved with it.
- **Move the board to an organization**, where the GitHub App reaches it.

| What it covers | Scopes | What the board shows |
|---|---|---|
| Public repositories (the default) | `project` | Issues of public repositories. A line above the board counts the items of private ones, which the deck neither shows nor changes |
| Public and private repositories | `project`, `repo` | Every item you can see. `repo` also gives write access to the code of all your repositories: GitHub has no narrower classic scope for private issues |

On such a board Priority is the board's own single-select field, named by `board_fields.priority`. A new issue is
created by the GitHub App and then added to the board. A task sets the Status of its issue's card here when the issue
is on one of these boards, and swaps the issue's column label when it is not. A task run from a card here keeps to that
card, also when another account owns the issue's repository.

The token is used for these boards only. When GitHub refuses it and it cannot be renewed, the deck drops it, the
boards leave the picker, an open tab of one empties, and **Setup** asks you to sign in again; the board of the repository's issues goes on. To end
it yourself, use **Sign out of the personal account's board** under **More** in the sidebar, or
`python3 -m deck board signout`, then revoke the OAuth App or delete the token on GitHub. **FinkyDeck: Reset sign-in** drops it too.

## Columns, cards and filters

- **Columns** are the board's Status options, in board order. Cards sort by Priority, then newest first.
  Done shows its 20 newest (`finkydeck.doneShown`), with **Show all** for the rest. So does the column that a merge
  moves a card to, where it has another name (`merged` under [Board status](settings.md#board-status)).
- **A card** has a top line with its number, its kind (or its issue type, where it has no kind) and its priority, then
  its title and one status line. On a board of several repositories the top line names the card's, with the owner where
  two share a name. A card with no priority shows none. On a board that [names an area field](#a-tickets-area) the
  top line also has the card's area. Size and issue type are in the [drawer](#acting-on-a-card).
- **The status line** says which deck task works the card and where that task is, such as **Waits on you · task #41** or
  **Running tests · task #42**. An epic's shows how many of its sub-issues are closed. The card's pull request and
  assignees are at the end of the line: where a card with one state has no room for them there, they are left out, and
  the [drawer](#acting-on-a-card) has them. A task that waits on a usage limit says **Rate limited**, and one whose
  review waits says **Review waits**. An epic's card also has [Run ready and Keep going](#run-ready-and-keep-going).
- **Where a ticket stands.** The status line of an open ticket also shows **Ready**, **Blocked by #12, #14** (its open
  blockers), **Parked** or **Guarded**, from its labels (see [Labels](settings.md#labels)) and from its
  blockers. Those are the issues that the `**Blocked by:**` line in its description names, where `owner/repo#7` is another
  repository's issue, and the ones GitHub's own **Blocked by** links name, each counted once. A blocker on this board has
  the state of its card, unless a link read after a later change of the issue says otherwise, as after it is reopened.
  One that is not on the board has the state GitHub gave with the link, and counts as open when only the line names it.
  A linked issue that GitHub does not let the deck read counts as open too, and the card says how many are
  **unreadable**. A ticket with none of these labels, or a parked one, shows **Blocked by** too while a GitHub link holds
  it. In every column but Done, ready tickets come first and blocked and parked
  ones last, dimmed.
- **Search and filters:** search by number or title in the toolbar. **Filters** opens the rest: assignee
  (anyone, you, unassigned), status, where a ticket stands, kind, issue type, priority, milestone, epic and, on a board that
  [names an area field](#a-tickets-area), area. Press it again, or `Escape`, to put them away. The button counts the selections, and each stays below the toolbar
  as a button that removes it. **Clear filters** removes them all, and the search. A filter the board has no choice for,
  such as milestone where no card has one, is not offered.
- **Several values at once:** every filter but assignee has a checkbox for each value. Tick as many as you
  want: a card with any of a filter's ticked values shows, if it matches the other filters too. So two epics, two milestones
  and the area Engine show the cards of either epic that are in either milestone and in Engine. An epic's own card counts
  as one of its epic.
- **Status** keeps the cards of the columns you tick. Every column stays in its place: one you leave out shows its name and no
  cards. To hide Done altogether, turn off **Show done** under **View**.
- **Stands** keeps the open tickets that stand in a place you tick. A ticket can be in more than one. Epics, pull requests,
  drafts and closed issues are in none, so any tick here hides them. **Ready**, **Blocked**, **Parked** and **Not triaged**
  also leave out a ticket that someone works (a deck task or an open pull request), whose Status says that it is in
  progress or in review, or whose card is in Done.
  - **Ready**: it can start.
  - **Blocked**: it is labelled blocked, or labelled ready while it still waits on a blocker. One with another label or none
    that a GitHub link holds stays where its label puts it, though its card shows **Blocked by** too.
  - **Parked** and **Guarded**: it has that label.
  - **Waits for the owner**: it has the label for a decision of yours (`labels.owner`), whatever else holds it. This is the
    ticket's label. What a deck task asks you is under **2 need you**, below.
  - **Not triaged**: it has no ready, blocked or parked label. A ticket that waits for the owner is often here too.

  These follow **By readiness**, described under **View** below: **Ready** leaves that column alone, as **Parked** and **Not
  triaged** leave theirs, and **Blocked** leaves Next, the later rounds and Waits elsewhere. **Guarded** and **Waits for the
  owner** say which label a ticket has, so they can show cards in any column.
- **Type** is the issue type, such as Bug. It is offered only where a card has one: the deck reads issue types on a
  [board of a repository's issues](#a-personal-accounts-board), not from a GitHub Project.
- **Cards with none:** the last checkbox of each but Stands is **No status**, **No kind**, **No type**, **No priority**,
  **No milestone**, **No epic** or **No area**. Alone it finds the tickets nobody has given one yet, and it can be ticked beside others. **No epic** leaves
  out the epics themselves. Where the board has a value of its own by that name, such as an area called **No area**, the
  checkbox for cards with none reads **No area (not set)**.
- **A value the board no longer has** is left out of its filter, so it hides no cards, and a line above the cards names it:
  a Status, an area or a priority someone renamed on GitHub, a milestone or an issue type that no card has now, an epic with neither its own card nor a sub-issue
  on the board. Tick the new name, if there is one, and press **Remove from the filters** to drop the old one. A board without the
  whole filter, such as one with no area field that you pick in the same tab, names what it sets aside in the same way. What
  you leave there applies again on a board that has it.
- **2 need you**, beside the number of cards, counts the cards whose deck task the sidebar lists under **Needs you**:
  it asks you something, is held, has an answer for you, is ready for review or has its pull request open. A task that
  waits for a usage limit or a free slot does not count. The count covers the cards that the search and filters match,
  so it can be lower than the sidebar's, which also has tasks with no card here. Press it to see only those cards, and
  again, or **Clear filters**, to see the rest. It follows the tasks as they change, and the board tab keeps your choice
  through a reload.
- **View** opens how the cards are laid out. Press it again, or `Escape`, to put it away. **Clear filters** leaves
  these choices. The board tab keeps them through a reload and an update of the extension, and a board you
  close and open again starts with the ones it had last. So does one you pick in another board's tab.
  - **Group by** is **Status**, the columns alone, or **Epic**: one band of columns per parent epic, with its
    progress. A band's title opens the epic. Each band's Done shows its 3 newest (`finkydeck.laneDoneShown`).
    Epics whose cards are all done fold into one line at the end. A board that
    [names an area field](#a-tickets-area) also offers **Area**: [one band per area](#the-board-by-area).
  - **The arrow in a band's heading** collapses the band to its heading and counts, and expands it again. **Collapse all**
    and **Expand all**, beside **Group by**, do it for every band shown; one that a filter hides, or that is in the folded
    line of finished epics, stays as it was. An epic's band and the bands of its sub-epics collapse each by itself. The
    tab keeps which bands are collapsed for each board, by epic and by area apart, through updates, filters and a reload.
    A new band starts expanded, and so do all of them when you close the tab and open the board again.
  - **By readiness**, offered when you group by epic or area, lays each band out by when a ticket can start instead of by
    Status: Working, Ready, Next, later rounds, Waits elsewhere, Not triaged, Parked and Done. These are
    not Statuses, so cards cannot be dropped there. A blocker that a GitHub link calls open still counts when its
    card looks done: when that card reads as closed, a ticket that stands as blocked is under Waits elsewhere. It
    stands so when it is labelled blocked, or labelled ready and still waiting. One with neither label stays under Not
    triaged, and a parked one under Parked.
  - **Show done** is on. Turn it off to hide the Done column, in each band too, and the finished epics, which one
    line still counts. The toolbar then says **Done hidden**. Nothing changes on GitHub, an epic's progress and
    drawer still count its finished tickets, and **Move to** still offers Done. Turn it on again and Done shows as many
    cards as before, with what you had expanded. While it is off, a sub-epic that is still open but whose tickets are all
    done stays as a card in its parent's band.
  - **Compact spacing** puts the cards closer together, so that more fit in the tab. They say the same, in the same
    order.

A board of a couple of thousand cards can be searched and grouped as a small one is. Each change draws the whole tab
again, so on a board that large a change of grouping can take a moment.

## Acting on a card

- **Keyboard:** with a card focused, the arrow keys move to the next card: up and down along a column, on into the next
  band's when you group by epic or area, and left and right to the nearest column that has a card. They pass over a
  collapsed band. Up and down stay in columns of the same name, so with **By readiness** they do not cross between the
  **No epic** band, which keeps the Status columns, and an epic's: `Tab` reaches it. `Enter` opens the card.
- **Move:** drag a card to another column, or focus it and press `M` (**Move to**), or `Alt+←` and
  `Alt+→`. A move changes only the card's Status: it starts, accepts and merges no task, and the card keeps its parent
  epic and its area. While you drag, the columns that take the card are outlined. Its own column is not, nor is another
  band when you group by epic or area. The card moves at once and goes back if GitHub refuses. One notice then says where
  it went, also after several quick moves, and has **Undo**, which puts the card back where it was before them. Quick
  moves that end where the card began have no **Undo**. Undo first checks that the board tab still shows the card where the move put it. A change made on GitHub
  that the tab has not read yet is not seen, and Undo can overwrite it. Priority, in the drawer under **More**, is set the
  same way and has the same Undo.
- **Run after a move:** the notice of a move to the Status the deck sets on queued work, *In progress* unless
  [Board status](settings.md#board-status) names another, also has the run of the card's kind: **Research**, **Implement**
  or **Decision**. The move alone still starts nothing. The button asks the same question as the drawer's **Run**, below,
  and cancelling that leaves only the new Status. It is there for a ticket the deck lets you run and that nothing holds
  back: not one with a deck task or an open pull request, a blocked, parked or guarded one, or one with no kind. The notice
  can stay open for long, so the board is read again when you press it. If the card has moved, the board's sign-in has
  changed or the run is no longer offered, nothing starts and a notice says why. The deck checks this once more against the card
  as GitHub has it when you confirm, so a change the tab has not read is refused too. It then asks GitHub who is signed in and
  whether what the card was blocked by is still closed, and starts nothing when GitHub cannot say. Before each request
  that then reads or edits the issue, it checks that the sign-in has not changed or been renewed, and refuses the run if it
  has. A request already sent to GitHub can still succeed: after the last one, a change no longer stops the run, and the
  task is queued. Edits already made to the issue, such as its labels or assignees, stay when a later request is refused.
- **Area:** on a board that [names an area field](#a-tickets-area), focus a card and press `A`, or press its **Area** in the
  drawer, and choose one of the board's areas or **No area**. It shows at once, goes back with the reason if GitHub
  refuses, and has the same **Undo**.
- **The drawer:** click a card, or press Enter. It says first which deck task works the card, why that task
  waits and when a usage limit resets, where the deck knows it, or what blocks the card. Under that is the
  likeliest action: **Attach** while the task's session asks you something and can be opened, **Review task**
  when the work is ready, which only opens the task's page, else **Open task**. A card with no task has the run
  of its kind instead (a spike runs as development), where the deck allows that run. **More** has the other runs the deck allows, **Attach** where the session can be opened,
  **Move to…**, **Priority…** and **Open on GitHub**. Below are the card's Status, Priority, [area](#a-tickets-area), labels, assignees,
  blockers, parent, sub-issues, pull requests and description. `Escape` closes the menu, then the drawer.
  An epic's drawer lists all its sub-issues on the board, whatever the filters hide, and starts its tickets
  with [Run ready and Keep going](#run-ready-and-keep-going).
- **Run** a card as research (**Research**), development (**Implement**) or a decision (**Decision**) from its
  drawer. The deck asks first, because it assigns the issue to you. It reads the card again, sets its `kind:`
  label to match, moves it to *In progress* and queues the task. If someone else is assigned, it asks again before taking the issue over. The question
  names the checkout the task works in and the repository its pull request opens in. When the issues live
  apart from public code, development can also run
  [in the private checkout](public-private.md#implementation-work-in-the-private-repository).
- **Add an issue:** `+` on a column opens a form: title, repository, kind, priority, [area](#a-tickets-area), parent
  epic, description, and whether to start it at once. **Create issue** asks first, and names the column and the area. A
  board with no area field has no **Area** in the form. If the board loses the field, or the area you chose, while the
  form is open, the form keeps your choice as **No longer on the board** and makes no issue until you choose another or
  **No area**. If the issue is made but its area cannot be set, the issue stays and the notice says so.
- **Write spec** on a finished research epic queues a spec task for one phase. Spec tasks need the
  project's own spec skill (`workflows.spec`).

## Run ready and Keep going

Both are on an epic's card, in its drawer and, when you group by epic, on its band. **Run ready**
starts one batch, once. **Keep going** starts that batch and then the tickets that become ready later. When a
filter hides the epic, such as a milestone it is not in, open one of its tickets and press its **Parent epic**.

Both cover the whole epic: the board's filter never limits them. The drawer lists the tickets Run ready would
start now, and the question before each names the first 12 with their titles and the rest by number. With more
than 12 to start, **Run ready** and **Keep going** on the card or the band open the drawer first, so you see
every title before you press either there. The drawer and the question mark a ticket the filter hides, and one in
another milestone than those you filter by or, without that filter, than the epic's. The drawer also marks a
ticket that Keep going leaves out because it already had a deck task, and Keep going's question does not name it.
On an epic with more than one batch holds, the drawer also lists the further ready tickets that Keep going has to
start. While the deck cannot read its task history, the drawer and the question say that Keep going starts nothing
until it can, also with no ticket ready, and that it may then leave out some of the ready tickets they list.

With no ticket to start, the card and the band say **None ready**. Press it, or open the epic: the drawer then
gives the reason for each open sub-issue, such as a blocker, the `guarded` label, a task that is
working on it already, or a kind that has its own **Run**.

**Run ready** queues, as development, a batch of the tickets under the epic that are open,
labelled ready and `kind:implementation`, not guarded, with no open pull request, assigned to nobody but
you, and whose [blockers](#columns-cards-and-filters), from the Blocked by line and from GitHub's links, are all closed. An
issue only the line names must be on this board for the deck to know that it is closed. A batch holds at most 50 tickets;
on an epic with more, the rest are not in the request and not in its answer, so press Run ready again
for them. It lists the batch, says where the tickets work, and asks first. They always
work in the default place, so give a ticket that belongs in a private checkout the `guarded` label first.
Each ticket is read again just before it starts, and one that no longer qualifies is skipped, with the reason. At most `max_parallel` run at once; the rest wait in
the queue. The deck spends at most 90 seconds on a batch: the tickets it has not reached by then are
skipped, named in the answer; press it again for those.

**Keep going** is a switch. It asks before it goes on, and not again for each ticket. Press it again to turn it
off (**Turn off Keep going** in the drawer), which asks nothing. While it is on, the card, the drawer and the
band show the last thing it did, and the deck does what Run ready would every
30 seconds, from its copy of the board, so the next tickets start soon after a merge unblocks them. It
keeps at most `max_parallel` of the epic's tickets queued, working or waiting for an answer. A task
waiting for your review, or with its pull request open, does not count, so the epic goes on while you
review; you still accept and merge each one. Lowest numbers start first. It never starts a ticket that
already had a deck task, so one you rejected or closed stays as you left it. That holds after the task's
folder is removed (`keep_finished_days`): the deck keeps the repository and number of each removed task's
issue in `tasks/retired_issues.json` in its home. While that file cannot be read, Keep going starts
nothing and says why on the epic, and no task folder is removed. A ticket that fails to start
is tried again after 10 minutes. Nothing starts while the deck is paused or stopping. The switches are
kept in `keep_going.json` in the deck's home, so they survive a restart.

### Keep going for a whole project

Keep going also has a switch for a whole project, so you need not switch on each epic. The board has no button for
it yet: call [`POST /api/keep`](api.md#the-board) with the project's name, as
`{"project": "widget", "on": true}`, or `"on": false` to turn it off. It asks nothing.

- **What it starts:** the tickets Keep going would start under each open epic of the project, on every board that the
  deck has read. An epic is the project's when it is in the repository the project takes its tickets from. Every rule
  above holds, a ticket that already had a deck task or is `guarded` included, and a ticket under no epic never starts. An
  epic's own labels hold nothing back, `parked` and `guarded` included: to keep its tickets out, put the label on
  each of them.
- **In which order:** the board's Priority first, in the order of the field's options, then the lowest number. The
  tickets with no Priority come last, together with every ticket of a board the deck reads no Priority on, and
  start by number among themselves. The switch's status names such a board.
- **How many at once:** it starts no ticket while `max_parallel` of the project's tasks are queued, working, being checked
  or held, whoever started them. A project's own [`max_parallel`](settings.md#projects) lowers that number, for an
  epic's switch too. Work that you start yourself counts, and is never held back by it.

An epic's switch and its project's can both be on: no ticket starts twice. The epic's goes first in each pass, by
number. If the project's issues come from another repository later, nothing starts until you switch it on again.

`python3 -m deck keep` lists the switches of both kinds that are on: the boards, since when, a board without Priority and
the last thing each did.

## Status follows the task

When a task is queued from an issue, its card moves to *In progress*. Accept moves it to *In review*, and
the merge moves it to *Done*. Reject and Close leave it alone. A failed update is noted in the task's
history and does not stop the task. To use other Status names, see
[Board status](settings.md#board-status).

The pull request Accept opens closes the task's own issue and no other: any other closing keyword in its
body gets the word "issue" after it, which still links the issue without closing it.

Priority is the organization's issue field, not a board field, so it is the same on every board an issue
is on. The GitHub App reads it with the organization's **Issue fields** permission (read); setting an
issue's Priority is a write to the issue, which the App's Issues permission covers. An installation
without Issue fields still reads the board, but with Priority off: no card shows a Priority, the board and
its new-issue form offer none, a Priority filter saved earlier is set aside, and named above the cards, until Priority is back, and a
note above the board that names the permission and the organization's installations page. Setup in the
sidebar and `deck doctor` name it too, with the installation's settings page. An App the deck made
before it asked for Issue fields needs it from the App's owner first: in the App's settings, under
Permissions, set Organization permissions › Issue fields to Read-only, then accept the request on the
installation. A board that shows no issue field reads the same with or without the permission.

### Parents close with their last sub-issue

A ticket split into sub-issues has no pull request of its own to close it. So after a merge, when every
sub-issue of the task's parent is closed as completed, the deck closes the parent too, with a comment that
names the sub-issues, and unblocks the tickets that waited on it. The comment only counts sub-issues that are
in other repositories, since its readers may not have access to those. Closing the parent may finish its own
parent: the deck goes on up, 5 levels at most.

The deck leaves a parent open when:

- a sub-issue is open, or was closed as anything but completed, such as *not planned*;
- it carries a label in `labels.keep_open` (`epic` unless you [change it](settings.md#labels)). Give one to
  each parent with work of its own that its sub-issues do not cover;
- it carries a section label (`labels.section`), since **Write spec** needs a research epic that is open;
- an open deck task is working on it;
- it is in another repository than its sub-issue.

The merged task says which parent it closed, or which it left open and why, on its task page and under its
row in the sidebar's **Done**. A comment or close GitHub refuses is shown
there and tried again for `unblock_give_up_minutes`; the task is not held.

No later merge reaches a parent that was finished before, or whose last sub-issue you closed by hand.
`python3 -m deck parents` lists those in each project's issues repository, with why one is left open, and
changes nothing. `python3 -m deck parents --close` closes the ones the rules above allow, then unblocks each
ticket whose blockers have all closed. Run it again if GitHub refused one of those: it unblocks even when no
parent is left to close.

## A ticket's area

A Projects board can have a single-select field for the part of the project a ticket belongs to, with options such as
Docs, Engine and Art. Choose that field for the board in the Settings tab, under [Board area](settings.md#board-area),
and each card shows its area as a chip on its top line, however the board is grouped. A long name is cut short: point at
the chip, or open the [drawer](#acting-on-a-card), to read it whole. A card with no area has no chip, and its drawer says
**No area**. The chip looks the same for every area: the colors GitHub gives the options are not used. A board that names
no area field shows neither.

To set, change or clear a card's area, press `A` on it or open the menu in its drawer: see
[Acting on a card](#acting-on-a-card). [The API](api.md#the-board) does the same. That writes this one field of the card
and nothing else: no label, no assignee and no Status. The deck reads the card and the board's fields again first.
When the card has another area than the one you saw, the field was renamed or removed on GitHub, or the field you
named is the one that holds the Status, the deck says so and writes nothing. A new issue can be given its area in the
[form that adds it](#acting-on-a-card): one the board no longer has is refused before the issue is made. The changes you make to one card, of its
Status, Priority and area, are written one after another.

When the board has no single-select field of that name, as after someone renames it on GitHub, the board opens as if
none were named. A line above its cards then names the setting and the fields it could be. A change of the setting
applies when the deck reads `config.toml` again, with no restart, and the deck does not read the board from GitHub for it.

### The board by area

**Group by** › **Area**, under [View](#columns-cards-and-filters), shows each area's tickets together, whichever epic they
are under. There is one band per option of the field, in the order the board has them on GitHub, then **No area**. That
last band also has the cards whose option was deleted on GitHub. The search and filters apply first, and an area with no
card left to show has no band.

- **A band's heading** has the area's name and counts its issues that the filters match: open, ready, working, blocked
  and done, such as `4 open · 1 ready · 2 working · 5 done`. A count of zero is left out. Done are those closed or in
  Done. Of the open ones, a ticket is working while a deck task or an open pull request works it, or its Status is In
  progress or In review. Else it is ready or blocked, as its status line says, or only open.
- **An epic is an ordinary card** in the band of its own area, wherever its tickets are, and the heading does not count
  it. A pull request or a draft that has a card of its own is in its area's band too, and is not counted.
- **The columns** are the Status columns, or those of **By readiness**, whose rounds count blockers in every area. Each
  band's Done shows its 3 newest (`finkydeck.laneDoneShown`), with **Show all** for the rest. A Done card you give
  another area also shows in its new band, until you change the View or a filter, or pick another board.
- **In the Status columns, a drop moves a card within its band** and changes only its Status. Dropped on another area's
  band, the card stays where it was and the board says why. The columns of **By readiness** take no drop, in the card's
  own band or another, and the board shows no message.
- **`+` on a Status column of a band** opens the form that adds an issue with that band's area chosen, or **No area** in
  the last band. You can choose another one there. The columns of **By readiness** have no `+`.

On a board with no area field, or whose area field is its Status field, **Group by** does not offer it, and a tab that was
grouped by area shows the Status columns.

## Keeping in sync

GitHub cannot push board changes to the deck, so the deck checks each board VS Code read in the last two
minutes (`board_watch_seconds`):

- every 30 seconds (`board_check_seconds`) it reads a 1-point stamp: the board's update time and item
  count, and the newest issue and pull request in its repositories;
- a changed stamp reads the items updated since the day before;
- a changed count, or 15 minutes (`board_full_minutes`), reads the whole board again.

Each read of a card brings its **Blocked by** links with it. A linked issue that is not on the board can close without its
ticket changing, so the ticket may show it as open until the next full read. Before **Run ready** or **Keep going** starts a
ticket, the deck reads the ticket and its links again.

A read of a whole board of 5,000 items, links included, took 302 points on a Projects board and 202 on an issues
board: 50 pages of 100 items at 6 points each, or 4, one for the board's fields or its repository, and one for the stamp.
Those are the [costs](https://docs.github.com/en/graphql/overview/rate-limits-and-query-limits-for-the-graphql-api)
GitHub reported for the deck's own queries, reading 5,000 different items of a public board of each kind. No item there
needed a further request; one with more than 100 field values, or on an issues board more than 100 labels, does. An
account has 5,000 points an hour, so a board of that size read whole every 15 minutes takes about 1,200 of them, or 800.

A renamed single-select field or option also reads the whole board again, as soon as a card read since shows
the new name. A board that [names an area field](#a-tickets-area) shows it without such a card: when the board's update
time has changed, the deck reads its fields for 1 point more, and reads the whole board again if they differ. A card with more than 100 field values takes 1 point more for each further 100 when it is read.

A change made on github.com therefore shows within about 30 seconds. An open board tab is read at least
once a minute (`finkydeck.boardPollSeconds`), which keeps the deck watching it. Rows are kept in
`boards/` in the deck's home (mode 0600), so a board opens at once after a restart; a board's copy is
removed when the board leaves the list.

## Boards past 5,000 items

The deck reads at most 5,000 items of a board, 100 at a time: the first 5,000 of a Projects board, archived items
that GitHub lists among them included, and the newest 5,000 issues of a personal account's issues board. When there are
more, a line above the board says how many the deck read and how many there are. The rest are in no column. A ticket
that waits on one of them is left out of Run ready, and so is one whose `**Blocked by:**` line alone names one, closed
or not, as the deck cannot tell. A **Blocked by** link of GitHub brings the state with it, so a ticket whose linked
blocker is closed is not held back. The counts of cards on the columns and the header are then of
the cards read and end in `+`, as in `12+`. Some of what the board counts can fall as more is read, so it says it is of
the cards read instead: a column of **By readiness** says `12 read`, an epic's or area's band `2 ready · 1 blocked of the
cards read`, the folded line `1 epic with every card read in Done`, and an epic's drawer `2 more not among the cards read`.
The line about items from private repositories says `At least`. All this goes once a full read reaches every item.

## What the deck writes to GitHub

Only the writes behind Run, Write spec, Create issue, Move, Priority, Accept, Merge and Create ticket, a card's
[area](#a-tickets-area) when you set or clear it on the board or through [the API](api.md#the-board), the
Status updates that follow a task, and after a merge, or `deck parents --close`, the
[parents it finished](#parents-close-with-their-last-sub-issue), closed with a comment, and the labels of what it unblocked:
a blocked research, implementation or spike ticket whose [blockers](#columns-cards-and-filters), from its `**Blocked by:**`
line and from GitHub's **Blocked by** links, have all closed gets the `ready` label. A blocked decision needs a
`**Fed by:**` line: it gets the `owner` label once the issues on that line and its blockers have all closed.

A merge takes the state of another repository's issue from GitHub's link. So a ticket keeps the `blocked` label, until you
change it, when only its line names such an issue, when its line has an entry with no issue number, or when GitHub links an
issue the deck cannot read. One whose last blocker you removed keeps it too, as it then names none.

When GitHub does not answer for the links, no ticket moves. A ticket that could otherwise move also stays `blocked` while
a link still shows a closed issue of the repository as open. The board can stop waiting on that issue sooner, as it goes by
the issue's own card when that is newer than the link. After a merge the deck tries both again for
`unblock_give_up_minutes`; `deck parents --close` says what failed and exits 1, so run it again. A link that is behind on a
ticket something else still holds is not reported, and does not by itself make the deck try again.

For an issue of the ticket's own repository the merge asks GitHub, so it need not be on the board. Run ready
[does need that](#run-ready-and-keep-going) of one only the line names: such a ticket gets the `ready` label and still shows
as blocked.

Worker sessions are told not to push. A command task writes whatever its own skill writes.
