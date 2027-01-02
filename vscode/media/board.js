// A GitHub Project board inside its webview. The extension sends the board already filtered and laid
// out (model.boardView, packed by model.packBoard); this draws it, keeps the filter in the view state, and asks for everything
// else with a message the extension checks (model.boardMessage): moves, Priority, area, Run, Write spec, a new
// issue, opening a task or GitHub. Card text is set with textContent only; an issue's body is shown in
// a <pre>, never as HTML or Markdown.
"use strict";

(function () {
  const { el, icon, button, meter, relTime, fullTime, menu, closeMenu, send, save, load, keepFocus, toast } = window.DeckUI;
  const root = /** @type {HTMLElement} */ (document.getElementById("root"));
  let shown = null; // the extension's last { command: "board", ... }
  let detail = null; // the drawer's card, with its body, or null
  let drawerItem = load().drawer || "";
  // The toolbar's button whose controls show under it: "filters", "view" or "" for neither.
  let panelOpen = load().filtersOpen === true ? "filters" : load().viewOpen === true ? "view" : "";
  let asked = null; // the filter as this tab has changed it; only the tab does, so an answer to an earlier change is behind
  let switching = null; // from a pick until its own filter arrives: { id, patch: what was changed meanwhile }
  let picks = 0; // numbers each pick, for its reply to be told from an earlier one of the same board
  let adding = null; // the column the add form is open in: { id, lane: its area's band, draft, errors, busy, alert }
  let problem = "";
  const pending = new Map(); // item -> the column it was dropped in, until the extension answers

  const STATUS_TONE = { "in progress": "run", "in review": "pr", done: "good", ready: "ask", backlog: "idle", todo: "idle",
                        // By readiness (model.READINESS)
                        working: "run", next: "idle", "round 3": "idle", "round 4": "idle", "round 5": "idle", later: "idle",
                        "waits elsewhere": "bad", "not triaged": "idle", parked: "idle" };
  // On a board read in part, a count of its cards is only of those read.
  const counted = (n) => (shown.partial ? `${n}+` : String(n));
  const BADGE_ICON = { run: "circle-filled", ask: "question", good: "check", idle: "clock" };
  const KIND_NAMES = { research: "Research", implementation: "Implementation", decision: "Decision", epic: "Epic" };
  // model.STANDS, as the Stands filter names them.
  const STAND_NAMES = { ready: "Ready", blocked: "Blocked", parked: "Parked", guarded: "Guarded", owner: "Waits for the owner", untriaged: "Not triaged" };

  const filter = () => asked || (shown ? shown.view.filter : load().filter || {});

  function setFilter(patch) {
    asked = { ...filter(), ...patch };
    if (switching) Object.assign(switching.patch, patch);
    save({ filter: asked });
    // Only the change: until a picked board's filter arrives, the rest of this tab's is the other board's.
    send("filter", { filter: patch });
  }

  // The bands `f` has collapsed on this board as it is grouped, and the filter's `collapsed` with `keys` in their place.
  // It is kept by board, so a change made while another board is being picked stays this one's. The tab's saved state
  // keeps no more than the extension does: the bands and the boards collapsed last.
  const collapsedIn = (f) => f.collapsed?.[shown.key]?.[shown.view.filter.group] || [];
  const newestBoards = (boards) => Object.fromEntries(Object.entries(boards)
    .filter(([, held]) => held.epic?.length || held.area?.length).slice(-shown.view.keeps.boards));
  function withCollapsed(f, keys) {
    const { [shown.key]: own, ...others } = f.collapsed || {};
    return newestBoards({ ...others, [shown.key]: { ...own, [shown.view.filter.group]: keys.slice(-shown.view.keeps.bands) } });
  }
  function collapseBands(keys, collapse) {
    const named = new Set(keys);
    const others = collapsedIn(filter()).filter((key) => !named.has(key));
    setFilter({ collapsed: withCollapsed(filter(), collapse ? [...others, ...keys] : others) });
  }

  // The collapsed bands that are gone from the board leave the tab's saved filter, as they left the extension's.
  function forgetBands() {
    const own = asked?.collapsed?.[shown.key];
    if (own) {
      const still = (group) => {
        const known = shown.view.bands[group] && new Set(shown.view.bands[group]);
        return (own[group] || []).filter((key) => !known || known.has(key));
      };
      asked = { ...asked, collapsed: newestBoards({ ...asked.collapsed, [shown.key]: { epic: still("epic"), area: still("area") } }) };
    }
    if (load().filter) save({ filter: filter() });
  }

  // The layout with its cards back in each place that names one (model.packBoard sends each card once).
  function unpacked({ cards, ...view }) {
    const rowsOf = (items) => items.map((item) => cards[item]);
    const whole = (columns) => columns.map((column) => ({ ...column, rows: rowsOf(column.rows) }));
    const subs = Object.entries(view.subs).map(([item, { early, ...sub }]) => {
      const closedEarly = new Set(early);
      return [item, { ...sub, epic: cards[item], rows: rowsOf(sub.rows).map((row) => ({ ...row, closedEarly: closedEarly.has(row.item) })) }];
    });
    return { ...view, columns: whole(view.columns), lanes: view.lanes && view.lanes.map((lane) => ({ ...lane, columns: whole(lane.columns) })), subs: Object.fromEntries(subs) };
  }

  const rowOf = (item) => {
    if (!shown) return null;
    for (const column of shown.view.columns) for (const row of column.rows) if (row.item === item) return row;
    // Grouped by epic or area, a board shows cards past Done's board-wide cut.
    for (const lane of shown.view.lanes || []) for (const column of lane.columns) for (const row of column.rows) if (row.item === item) return row;
    // A card the filter or Done's cut hides can still be opened from its epic's drawer.
    for (const sub of Object.values(shown.view.subs || {})) {
      if (sub.epic.item === item) return sub.epic;
      const found = sub.rows.find((row) => row.item === item);
      if (found) return found;
    }
    return null;
  };

  // The epic a card is a sub-issue of, when that epic is on this board.
  const epicRowOf = (row) => {
    const sub = Object.values(shown.view.subs || {}).find((s) => s.rows.some((r) => r.item === row.item));
    return sub ? sub.epic : null;
  };

  // A drawer link keeps its place through a re-render: keepFocus finds it again by data-key.
  const keyed = (node, key) => { node.dataset.key = key; return node; };
  const at = (key) => /** @type {HTMLElement | null} */ (key ? root.querySelector(`[data-key="${CSS.escape(key)}"]`) : null);

  // --- Where an open ticket stands (the deck's row.flow)

  const GUARDED = "Guarded: it reaches risk limits, a broker, credentials or capital, or belongs in the private checkout. Run ready leaves it to its own Run.";
  const openBlockers = (flow) => (flow.blockers || []).filter((b) => b.state !== "CLOSED");
  // A blocker as the line names it: #7, or owner/repo#7 for another repository's issue.
  const ref = (b) => `${b.repo || ""}#${b.number}`;
  // model.boardView's standing: a ticket labelled ready that still waits on a blocker stands as blocked.
  const standing = (row) => (typeof row.standing === "string" ? row.standing : row.flow ? row.flow.state : "");

  // One line for each link to an issue that GitHub counts and does not show.
  const unreadable = (flow) => Array.from({ length: flow.unreadable || 0 }, () => "An issue GitHub links, which the deck cannot read");

  // Whether a GitHub link holds a ticket back, which the card says whatever the ticket's label.
  const linkHolds = (flow) => !!flow.unreadable || openBlockers(flow).some((b) => (b.sources || []).includes("github"));

  // A merge moves a ticket's labels once every blocker is closed. It reads the state of another repository's issue from
  // GitHub's link alone, so one that only the line names keeps the label, and so does a ticket with no blocker left.
  // A decision goes by its Fed by line too, and moves to the owner's label, not to ready.
  function unblockedText(flow, kind) {
    if (kind === "decision") return "Its blockers are closed, but it is still blocked: a merge moves a decision on only when the issues on its Fed by line have closed too";
    const blockers = flow.blockers || [];
    return blockers.length && blockers.every((b) => !b.repo || (b.sources || []).includes("github"))
      ? "Its blockers are closed; the deck moves it to ready after the next merge"
      : "Its blockers are closed, but the blocked label still needs to change: no Blocked by line or GitHub link lets a merge do it";
  }

  function blockedText(flow, short) {
    const open = openBlockers(flow).map(ref);
    const untracked = (flow.untracked || []).length;
    if (short) return "Blocked";
    // At most two on the card; the chip's tooltip and the drawer list them all.
    const named = open.length > 2 ? `${open.slice(0, 2).join(", ")} +${open.length - 2}` : open.join(", ");
    const rest = [untracked && `${untracked} with no ticket`, flow.unreadable && `${flow.unreadable} unreadable`].filter(Boolean);
    const head = open.length ? `Blocked by ${named}` : rest.length ? "Blocked" : "Blocked · its blockers are closed";
    return [head, ...rest].join(" · ");
  }

  // Ready, Blocked by (its open blockers, and entries with no ticket yet), Parked and Guarded, each { text, icon, tone,
  // title }. Ready is left off while a deck task or an open pull request works the ticket: its badge says more.
  // `short`: one word each, for lists.
  function flowParts(row, short = false) {
    const flow = row.flow;
    if (!flow) return [];
    const parts = [];
    const state = standing(row);
    // Ready says it can start: not once a deck task or an open pull request works it.
    const worked = row.task || (row.prs || []).some((p) => p.state === "OPEN");
    if (state === "ready" && !worked) parts.push({ text: "Ready", icon: "play", tone: "good", title: flow.batch ? "Ready: Run ready on its epic starts it" : "Ready" });
    if (state === "blocked" || linkHolds(flow)) {
      const labelled = flow.state === "ready" ? "Labelled ready, but it still waits on:" : "Waits on:";
      const why = [...openBlockers(flow).map((b) => `${ref(b)}${b.state ? "" : " (not on this board)"}`),
                   ...(flow.untracked || []).map((text) => `No ticket: ${text}`), ...unreadable(flow)];
      parts.push({ text: blockedText(flow, short), icon: "circle-slash", tone: "bad",
                   title: why.length ? `${labelled}\n${why.join("\n")}` : unblockedText(flow, row.kind) });
    }
    if (state === "parked") parts.push({ text: "Parked", icon: "debug-pause", tone: "idle" });
    if (flow.guarded) parts.push({ text: "Guarded", icon: "shield", tone: "ask", title: GUARDED });
    return parts;
  }

  // The same as chips, for the drawer and its lists.
  const flowChips = (row, { short = false } = {}) => flowParts(row, short).map((part) => (part.icon === "shield"
    ? el("span", { class: "chip guarded", title: part.title, "aria-label": part.title }, icon(part.icon), el("span", { text: part.text }))
    : el("span", { class: "chip", "data-tone": part.tone, title: part.title, text: part.text })));

  // The drawer's Blocked by: each blocker, a link to its card when it is on this board, then the entries
  // with no ticket, as the issue's text has them, then the linked issues the deck cannot read.
  function blockerList(row) {
    const flow = row.flow;
    if (!flow || (!(flow.blockers || []).length && !(flow.untracked || []).length && !flow.unreadable)) return null;
    const cardOf = (b) => (shown.view.blockers || {})[`${String(b.repo || row.repo || "").toLowerCase()}#${b.number}`];
    return el("div", {}, el("h3", { text: "Blocked by" }),
      el("ul", { class: "subs", "aria-label": "Blocked by" },
        (flow.blockers || []).map((b) => {
          const card = cardOf(b);
          const closed = b.state === "CLOSED";
          return el("li", { "data-closed": closed ? "" : null },
            icon(closed ? "issue-closed" : "issues", "sub-state"),
            card ? keyed(button(`${ref(b)} ${card.title}`, () => openDrawer(card.item), { kind: "link", title: `Open ${ref(b)}` }), `drawer-blocker-${card.item}`)
              : el("span", { text: ref(b) }),
            el("span", { class: "sub-meta muted", text: closed ? "Closed" : b.state === "OPEN" ? "Open" : "Not on this board" }));
        }),
        (flow.untracked || []).map((text) => el("li", { "data-untracked": "" }, icon("circle-large-outline", "sub-state"),
          el("span", { text }), el("span", { class: "sub-meta muted", text: "No ticket" }))),
        unreadable(flow).map((text) => el("li", { "data-unreadable": "" }, icon("circle-large-outline", "sub-state"),
          el("span", { text }), el("span", { class: "sub-meta muted", text: "Unknown" })))));
  }

  // An epic's sub-issues, each one a link to its card, with its Status. A closed issue outside Done says so.
  function subList(row) {
    const sub = (shown.view.subs || {})[row.item];
    if (!sub) return null;
    const closed = (r) => r.state === "CLOSED" || r.state === "MERGED";
    return [
      sub.rows.length ? el("ul", { class: "subs", "aria-label": "Sub-issues" }, sub.rows.map((r) => {
        const b = shown.badges[r.item];
        return el("li", { "data-closed": closed(r) ? "" : null },
          icon(closed(r) ? "issue-closed" : "issues", "sub-state"),
          keyed(button(`#${r.number} ${r.title}`, () => openDrawer(r.item), { kind: "link", title: `Open #${r.number}` }), `drawer-sub-${r.item}`),
          el("span", { class: "sub-meta" },
            r.closedEarly ? el("span", { class: "badge", "data-tone": "ask", title: "Closed on GitHub, but its card is not in Done", text: `Closed · ${r.status || "No status"}` })
              : el("span", { class: "muted", text: closed(r) ? "Closed" : r.status || "No status" }),
            flowChips(r, { short: true }),
            b ? el("span", { class: "badge", "data-tone": b.tone, title: `Deck task #${b.id}: ${b.label}`, "aria-label": `Deck task #${b.id}: ${b.label}`, text: `#${b.id}` }) : null));
      })) : null,
      // Past what was read, a sub-issue may well be on the board.
      sub.missing ? el("p", { class: "muted", text: `${sub.missing} more not ${shown.partial ? "among the cards read" : "on this board"}.` }) : null,
    ];
  }

  // The completed columns, as the board names them, and whether View hides them now.
  const doneName = () => shown.view.done.join(" and ") || "Done";
  const doneHidden = () => !shown.view.filter.showDone;

  const columnName = (id) => (shown.fields.status.find((o) => o.id === id) || { name: "No status" }).name;

  // Priority's tone by its place in the board's order: the first two stand out.
  function priorityTone(name) {
    const at = shown.fields.priority.findIndex((o) => o.name === name);
    return at === 0 ? "bad" : at === 1 ? "ask" : "idle";
  }

  function initials(login) {
    const parts = String(login).split(/[-_.]/).filter(Boolean);
    return (parts.length > 1 ? parts[0][0] + parts[1][0] : String(login).slice(0, 2)).toUpperCase();
  }

  // --- Moves: dropped or chosen, shown at once, sent to the extension, put back if refused.

  // The column a card is in as the person sees it: the one it was dropped in, until the extension answers. A Status
  // the board's options lack is shown in No status.
  const columnOf = (row) => {
    const id = pending.has(row.item) ? pending.get(row.item) : row.status_id;
    return shown.fields.status.some((o) => o.id === id) ? id : null;
  };

  function move(item, statusId) {
    const row = rowOf(item);
    if (!row || !row.actions.includes("move")) return;
    if (columnOf(row) === (statusId || null)) return;
    pending.set(item, statusId);
    send("move", { item, status_id: statusId });
    render();
  }

  function moveMenu(row) {
    if (!row.actions.includes("move")) return [];
    const columns = [...(shown.view.columns.some((c) => c.id === null) ? [{ id: null, name: "No status" }] : []), ...shown.fields.status];
    return columns.map((c) => ({ label: c.name, value: c.id, checked: columnOf(row) === c.id, run: () => move(row.item, c.id) }));
  }
  const moveLabel = (row) => `Move #${row.number || ""} to`;

  // The options of a card's Priority or area, then `none`, which clears it. Empty on a board without the field.
  function optionMenu(row, field, none) {
    const choice = (label, id) => ({ label, value: id, checked: (row[`${field}_id`] || null) === id, run: () => send(field, { item: row.item, option: id, from: row[`${field}_id`] || null }) });
    const options = shown.fields[field];
    return options.length ? [...options.map((o) => choice(o.name, o.id)), { separator: true }, choice(none, null)] : [];
  }
  const priorityMenu = (row) => (row.actions.includes("priority") ? optionMenu(row, "priority", "No priority") : []);
  const areaMenu = (row) => optionMenu(row, "area", "No area");

  function specMenu(row) {
    return !row.actions.includes("spec") ? [] : [0, 1, 2, 3, 4, 5, 6].map((phase) => ({ label: `Phase ${phase}`, run: () => send("spec", { item: row.item, phase }) }));
  }

  // The menu open under a button of the drawer or a card, its choices worked out from the card (`choices(row)`), or null.
  let opened = null;
  const offered = (items) => JSON.stringify(items.map((item) => [item.label, item.checked, item.value]));
  function rowMenu(item, key, label, choices) {
    const row = rowOf(item), anchor = at(key);
    const items = row && anchor ? choices(row) : [];
    if (items.length) opened = { node: menu(anchor, items, label), item, key, choices, offered: offered(items) };
  }
  const drawerMenu = (key, label, choices) => rowMenu(drawerItem, key, label, choices);

  // After a render the open menu stays only over the same card with the same choices, so none is left that no longer applies.
  function settleMenu() {
    if (!opened || !opened.node.isConnected) return;
    const row = opened.item === drawerItem || !opened.key.startsWith("drawer-") ? rowOf(opened.item) : null;
    if (row && at(opened.key) && offered(opened.choices(row)) === opened.offered) return;
    closeMenu(false);
    if (row) (at(opened.key) || at("drawer-more"))?.focus();
  }

  // --- Starting an epic's tickets

  // Run ready and Keep going, the same on an epic's card, its drawer and its band (`place`). With no ticket to start,
  // the button on the card and the band opens the drawer, which says why. The drawer's stays there without effect, so
  // that a batch just started does not take the keyboard's focus away with it. A batch longer than a question can name
  // (run.long) is asked about from the drawer alone, which lists it whole: elsewhere both buttons open it.
  const lastKept = (kept) => (kept && kept.log && kept.log.length ? kept.log[kept.log.length - 1] : null);
  // `led`: the drawer has a likelier action before them, which is the one emphasized, and no Run ready without effect.
  function epicActions(item, place, led = false) {
    const sub = (shown.view.subs || {})[item];
    if (!sub) return null;
    const { epic, run } = sub, n = run.batch.length;
    const kept = (shown.keepGoing || {})[item];
    const last = lastKept(kept);
    const work = n || run.left.length || epic.sub.completed < epic.sub.total;
    if (!work && !kept) return null;
    const drawn = place === "drawer";
    const title = kept
      ? `Keep going is on: the deck starts this epic's ready tickets by itself.${last ? `\nLast: ${last.text} (${relTime(last.at)})` : ""}\nClick to switch it off.`
      : "Start this epic's ready tickets by itself after each merge; asks first";
    const first = run.long && !drawn;
    const ask = (command, more) => (first ? openDrawer(item) : send(command, { item, ...more }));
    const keep = keyed(button(drawn && kept ? "Turn off Keep going" : "Keep going", () => (kept ? send("keepGoing", { item, on: false }) : ask("keepGoing", { on: true })),
      { kind: drawn ? "secondary" : "quiet", icon: "sync", title, extra: drawn ? "" : "toggle" }), `${place}-keep-${item}`);
    if (!drawn) keep.setAttribute("aria-pressed", String(Boolean(kept)));
    const starting = `Start ${run.batch.map((t) => `#${t.number}`).join(", ")} as Development tasks, once`;
    const start = n || (drawn && !led) ? button(`Run ready (${n})`, () => n && ask("runReady"), { kind: drawn && n && !led ? "" : "secondary", icon: "run-all",
      title: !n ? "No ticket of this epic can start now" : first ? `${starting}. Opens the epic to list them all first` : `${starting}; asks first` })
      : work && !drawn ? button("None ready", () => openDrawer(item), { kind: "quiet", icon: "info", title: "No ticket of this epic can start now. Open it to see why" }) : null;
    const shownKeep = kept || epic.state !== "CLOSED" ? keep : null;
    if (start) keyed(start, `${place}-run-${item}`).setAttribute("aria-disabled", String(drawn && !n));
    return drawn ? [start, shownKeep]
      : [last ? el("span", { class: "lane-last muted", text: last.text, title: `${last.text} (${fullTime(last.at)})` }) : null, shownKeep, start];
  }

  // The drawer's part for an epic, under its actions: what each does, the tickets Run ready starts now, or why there are none.
  function epicStart(item) {
    const { batch, beyond, keep, unknown, left } = shown.view.subs[item].run;
    const kept = (shown.keepGoing || {})[item];
    const last = lastKept(kept);
    const list = (tickets, label, more) => el("ul", { class: "subs", "aria-label": label }, tickets.map((t) => el("li", { "data-start": "" },
      keyed(button(`#${t.number} ${t.title}`, () => openDrawer(t.item), { kind: "link", title: `Open #${t.number}` }), `drawer-start-${t.item}`),
      more(t) ? el("span", { class: "muted", text: more(t) }) : null)));
    const n = batch.length;
    const listed = new Set(batch.map((t) => t.item));
    const further = keep.filter((t) => !listed.has(t.item)); // ready, past what one Run ready names
    return el("div", { class: "epic-start" }, el("h3", { text: "Start its tickets" }),
      kept ? el("p", { role: "status" }, `Keep going is on. ${last ? `Last: ${last.text} (${relTime(last.at)})` : "It has started nothing yet."}`) : null,
      n ? [el("p", { text: `Run ready starts ${n === 1 ? "this ticket" : `these ${n} tickets`} once, as one batch, after you confirm. The batch is the whole epic's, whatever the board's filter shows.` }),
           list(batch, "Tickets Run ready starts", (t) => [t.note, t.skipped ? "had a deck task: Keep going leaves it out" : ""].filter(Boolean).join(", ")),
           beyond ? el("p", { text: `${beyond} more can start with another Run ready.` }) : null]
        : left.length ? [el("p", { text: "Run ready can start no ticket of this epic now:" }), list(left, "Why each ticket cannot start", (t) => t.why)]
          : el("p", { text: `Run ready can start no ticket: no open sub-issue is ${shown.partial ? "among the cards read" : "on this board"}.` }),
      unknown ? el("p", { text: "The deck cannot read its task history, so Keep going starts nothing until it can. It then leaves out each ticket that already had a deck task." }) : null,
      further.length ? [el("p", { text: unknown ? "Ready now past Run ready's cut, but Keep going may leave some out:"
        : "Keep going also starts these, which are ready now, past Run ready's cut:" }),
        list(further, unknown ? "Further ready tickets" : "Further tickets Keep going starts", (t) => t.note)] : null,
      el("p", { class: "muted", text: "Keep going also starts the tickets that become ready later, such as after a merge, without asking again. You still review and merge each pull request." }));
  }

  // The card the arrow `key` goes to from `item`, among those drawn, so that a collapsed band is passed over: up and
  // down along a column and on into the next band's, left and right to the nearest column of the band that has a card.
  function cardBeside(item, key) {
    const v = shown.view;
    const bands = (v.lanes ? v.lanes.filter((lane) => !lane.collapsed) : [v]).map((band) => band.columns.filter((c) => !c.hidden));
    const holds = (column) => column.rows.some((r) => r.item === item);
    const columns = bands.find((band) => band.some(holds));
    if (!columns) return null;
    const own = columns.findIndex(holds);
    const at = columns[own].rows.findIndex((r) => r.item === item);
    if (key === "ArrowUp" || key === "ArrowDown") {
      const along = bands.flatMap((band) => band.filter((c) => c.id === columns[own].id).flatMap((c) => c.rows));
      return along[along.findIndex((r) => r.item === item) + (key === "ArrowUp" ? -1 : 1)];
    }
    const side = key === "ArrowLeft" ? columns.slice(0, own).reverse() : columns.slice(own + 1);
    const next = side.find((c) => c.rows.length);
    return next && next.rows[Math.min(at, next.rows.length - 1)];
  }

  // The arrow keys move between cards; where there is none that way, the key scrolls the board as usual.
  function arrowKeys(event, row) {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const beside = cardBeside(row.item, event.key);
    const node = beside && at(`card-${beside.item}`);
    if (!node) return;
    event.preventDefault();
    node.focus();
  }

  // Alt+Left and Alt+Right move a focused card a column over; M opens Move to and A its areas; Enter opens the
  // drawer. A key pressed on a button of the card is that button's.
  function cardKeys(event, row) {
    if (event.target !== event.currentTarget) return;
    const ids = shown.view.columns.filter((c) => !c.hidden).map((c) => c.id);
    const at = ids.indexOf(columnOf(row));
    if (event.altKey && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
      event.preventDefault();
      const next = ids[at + (event.key === "ArrowLeft" ? -1 : 1)];
      if (next !== undefined) move(row.item, next);
    } else if (event.key.startsWith("Arrow")) {
      arrowKeys(event, row);
    } else if (event.key === "Enter" || event.key === " ") {
      event.preventDefault();
      openDrawer(row.item);
    } else if (event.key.toLowerCase() === "m" && !event.metaKey && !event.ctrlKey) {
      event.preventDefault();
      if (row.actions.includes("move")) menu(/** @type {any} */ (event.currentTarget), moveMenu(row), moveLabel(row));
    } else if (event.key.toLowerCase() === "a" && !event.metaKey && !event.ctrlKey && !event.altKey) {
      event.preventDefault();
      rowMenu(row.item, `card-${row.item}`, "Area", areaMenu);
    }
  }

  // --- Cards

  // What a card's status line says: the deck task on it, then where its ticket stands, each in words beside an icon.
  function statusParts(row) {
    const b = shown.badges[row.item];
    return [
      b ? { text: `${b.label} · task #${b.id}`, icon: BADGE_ICON[b.tone] || "circle-filled", tone: b.tone, title: `Deck task #${b.id}: ${b.label}` } : null,
      row.state === "CLOSED" && !shown.view.done.includes(row.status) ? { text: "Closed", icon: "issue-closed", tone: "done" } : null,
      ...flowParts(row)].filter(Boolean);
  }

  // Priority's shape by its place in the board's order, so that it does not depend on its colour.
  function priorityIcon(name) {
    const at = shown.fields.priority.findIndex((o) => o.name === name);
    return at === 0 ? "flame" : at > 0 && at === shown.fields.priority.length - 1 ? "arrow-down" : at === 1 ? "arrow-up" : "dash";
  }

  // The repository a card names, where the board's cards come from several: with its owner where another here has the
  // same name.
  function repoName(repo) {
    const { repos } = shown.view;
    const tail = (name) => name.split("/")[1];
    if (repos.length < 2 || !repo) return "";
    return repos.some((other) => other !== repo && tail(other) === tail(repo)) ? repo : tail(repo);
  }

  function card(row) {
    const kind = row.kind;
    const kindText = KIND_NAMES[kind] || kind || row.issue_type;
    const repo = repoName(row.repo);
    const area = shown.view.area ? row.area : null;
    const sub = row.sub && row.sub.total ? row.sub : null;
    const prs = row.prs || [];
    const pr = prs.find((p) => p.state === "OPEN") || prs[0];
    const tone = shown.badges[row.item] ? shown.badges[row.item].tone : STATUS_TONE[String(row.status || "").toLowerCase()] || "idle";
    const unmapped = row.type === "ISSUE" && !row.project;
    const parts = statusParts(row);
    // A screen reader says a focused card's name, not what is in it: so the name says what its lines show.
    const label = [`${row.number ? `#${row.number} ` : "Draft "}${row.title}`, repo, kindText, area ? `${area} area` : "", row.priority ? `${row.priority} priority` : "",
                   ...parts.map((part) => part.text), sub ? `${sub.completed} of ${sub.total} sub-issues closed` : "",
                   pr ? `pull request #${pr.number} ${pr.state.toLowerCase()}` : ""].filter(Boolean).join(", ");
    const starts = epicActions(row.item, "card");
    const node = el("article", {
      class: "card bcard", tabindex: "0", draggable: row.actions.includes("move") ? "true" : "false", "data-key": `card-${row.item}`,
      "data-tone": tone, "data-pending": pending.has(row.item) || null, "data-unmapped": unmapped || null,
      "data-flow": row.flow && ["blocked", "parked"].includes(standing(row)) && !row.task ? standing(row) : null,
      "aria-label": label, "aria-describedby": "card-keys",
      title: unmapped ? `No deck project works ${row.repo}. Add project to run it from here.` : null,
      on: {
        click: () => openDrawer(row.item),
        keydown: (event) => cardKeys(event, row),
        dragstart: (event) => {
          event.dataTransfer.setData("text/x-deck-item", row.item);
          event.dataTransfer.effectAllowed = "move";
          node.dataset.dragging = "";
          setDragged(row.item);
        },
        dragend: () => {
          delete node.dataset.dragging;
          setDragged("");
        },
      },
    },
      el("div", { class: "bcard-top" },
        el("span", { class: "num", text: row.number ? `#${row.number}` : "Draft" }),
        repo ? el("span", { class: "repo", title: row.repo, text: repo }) : null,
        kindText ? el("span", { class: "kind", text: kindText }) : null,
        area ? el("span", { class: "chip area", role: "group", "aria-label": area, title: area, text: area }) : null,
        row.priority ? el("span", { class: "priority", "data-tone": priorityTone(row.priority) },
          icon(priorityIcon(row.priority)), el("span", { text: row.priority }), el("span", { class: "sr-only", text: "priority" })) : null),
      el("p", { class: "bcard-title", text: row.title }),
      parts.length || sub || row.assignees.length || pr
        ? el("div", { class: "bcard-status", "data-single": parts.length + (sub ? 1 : 0) < 2 ? "" : null },
          sub ? el("span", { class: "state" }, meter(100 * sub.completed / sub.total, { tone: "good", label: `${sub.completed} of ${sub.total} sub-issues closed` }),
            el("span", { text: `${sub.completed}/${sub.total}` })) : null,
          parts.map((part) => el("span", { class: "state", "data-tone": part.tone, title: part.title }, icon(part.icon), el("span", { text: part.text }))),
          pr ? el("span", { class: "pr", "data-tone": pr.state === "MERGED" ? "pr" : pr.state === "OPEN" ? "good" : "done", title: `Pull request #${pr.number}: ${pr.state.toLowerCase()}` },
              icon(pr.state === "MERGED" ? "git-merge" : pr.state === "CLOSED" ? "git-pull-request-closed" : "git-pull-request"), el("span", { text: `#${pr.number}` })) : null,
          row.assignees.length ? el("span", { class: "people", title: `Assigned to ${row.assignees.join(", ")}` },
              row.assignees.slice(0, 3).map((login) => el("span", { class: "person", "aria-hidden": "true", text: initials(login) }))) : null)
        : null,
      starts ? el("div", { class: "bcard-start" }, starts) : null);
    return node;
  }

  // --- Columns and the add form

  let dragged = ""; // the item of the card being dragged
  let zones = []; // the drawn columns that are a Status: { node, takes: whether the dragged card may be dropped there }

  function setDragged(item) {
    dragged = item;
    for (const { node, takes } of zones) {
      delete node.dataset.over;
      if (takes()) node.dataset.drop = "";
      else delete node.dataset.drop;
    }
  }
  // A card drawn again during its drag is another element, and the browser tells the old one nothing when the drag
  // ends. It reports no mouse moves during a drag, so the next one says that it is over.
  document.addEventListener("mousemove", () => dragged && setDragged(""));

  // The band a card is in, and its key: "" on a board grouped by Status alone.
  const laneOf = (item) => (shown.view.lanes || []).find((lane) => lane.columns.some((c) => c.rows.some((r) => r.item === item)));
  const bandOf = (item) => laneOf(item)?.key || "";
  // What stands for a card that is not drawn since its band is collapsed: the band's toggle.
  const bandToggle = (item) => {
    const lane = laneOf(item);
    return lane?.collapsed ? at(`band-${lane.key}`) : null;
  };

  // A drop changes the Status alone, so another epic's or area's band takes none: it would look like a new parent or area.
  function dropZone(node, columnId, band) {
    const takes = () => {
      const row = dragged && rowOf(dragged);
      return Boolean(row) && row.actions.includes("move") && columnOf(row) !== columnId && bandOf(dragged) === band;
    };
    zones.push({ node, takes });
    if (takes()) node.dataset.drop = "";
    node.addEventListener("dragover", (event) => {
      if (!takes()) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
      node.dataset.over = "";
    });
    node.addEventListener("dragleave", (event) => {
      if (!node.contains(/** @type {Node} */ (event.relatedTarget))) delete node.dataset.over;
    });
    node.addEventListener("drop", (event) => {
      event.preventDefault();
      if (!takes()) return; // for the band around it to explain (explainDrop)
      const item = dragged;
      setDragged("");
      move(item, columnId);
    });
  }

  // An area's band takes the drop of another band's card, but only to say why nothing moved: the page is told of no
  // drop where it took none. Its columns stay unlit.
  function explainDrop(node, band) {
    const refused = () => {
      const row = dragged && rowOf(dragged);
      return row && row.actions.includes("move") && bandOf(dragged) !== band ? row : null;
    };
    node.addEventListener("dragover", (event) => {
      if (!refused()) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "move";
    });
    node.addEventListener("drop", (event) => {
      const row = refused();
      if (!row) return;
      event.preventDefault();
      setDragged("");
      toast(`${row.number ? `#${row.number}` : "The draft"} did not move: a drop changes only its Status, not its area.`);
    });
  }

  // `place`: the column's name, and its band's where it is in one.
  function addForm(column, place) {
    const draft = adding.draft;
    const field = (name, label, control) => {
      control.id = `add-${name}`;
      control.dataset.key = `add-${name}`;
      control.setAttribute("aria-invalid", adding.errors[name] ? "true" : "false");
      control.setAttribute("aria-describedby", `add-${name}-error`);
      control.addEventListener("input", () => { draft[name] = control.value; save({ adding: { id: adding.id, lane: adding.lane, draft } }); });
      if (draft[name] !== undefined) control.value = draft[name];
      return el("label", { class: "field" }, el("span", { text: label }), control,
        el("span", { class: "field-error", id: `add-${name}-error`, text: adding.errors[name] || "" }));
    };
    const select = (options) => el("select", { class: "input" }, options.map(([value, text]) => el("option", { value, text })));
    const repos = shown.repos;
    if (draft.repo === undefined && repos.length) draft.repo = repos[0];
    const epics = shown.epics;
    // A choice whose option or whole field has gone from the board stays, for the check to refuse: left out, the issue
    // would be made with no area.
    const offered = shown.view.byArea ? shown.fields.area.map((o) => [o.id, o.name]) : [];
    const areas = shown.view.byArea || draft.area ? [["", "No area"], ...offered] : [];
    if (draft.area && !areas.some(([id]) => id === draft.area)) areas.push([draft.area, "No longer on the board"]);
    const form = el("form", { class: "add", novalidate: true, "aria-label": `New issue in ${place}` },
      field("title", "Title", el("input", { class: "input", maxlength: 256, autocomplete: "off", required: true })),
      repos.length > 1 ? field("repo", "Repository", select(repos.map((r) => [r, r]))) : null,
      el("div", { class: "add-row" },
        field("kind", "Kind", select([["research", "Research"], ["dev", "Implementation"], ["decision", "Decision"], ["", "No kind"]])),
        shown.fields.priority.length ? field("priority", "Priority", select([["", "None"], ...shown.fields.priority.map((o) => [o.id, o.name])])) : null),
      areas.length ? field("area", "Area", select(areas)) : null,
      epics.length ? field("parent", "Parent epic", select([["", "None"], ...epics.map((e) => [e.item, `${e.label} ${e.title}`])])) : null,
      field("body", "Description", el("textarea", { class: "input", rows: 4 })),
      field("start", "Start now", select([["", "No, just add it"], ["research", "Run research"], ["dev", "Run implementation"]])),
      adding.alert ? el("p", { class: "alert", role: "alert", text: adding.alert }) : null,
      el("p", { class: "note", text: repos.length === 1 ? `Creates an issue in ${repos[0]} and puts it in ${column.name}.` : `Puts the new issue in ${column.name}.` }),
      el("div", { class: "buttons" },
        el("button", { type: "submit", class: "btn", disabled: adding.busy }, adding.busy ? "Creating…" : "Create issue"),
        button("Cancel", () => { adding = null; save({ adding: null }); render(); }, { kind: "secondary" })));
    if (draft.kind === undefined) /** @type {any} */ (form.querySelector("#add-kind")).value = "research";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      if (adding.busy) return;
      const values = {};
      for (const name of ["title", "repo", "kind", "priority", "area", "parent", "body", "start"]) {
        const control = /** @type {any} */ (form.querySelector(`#add-${name}`));
        values[name] = control ? control.value : name === "repo" ? repos[0] || "" : "";
      }
      adding.busy = true;
      adding.alert = "";
      send("create", { form: { ...values, status: column.id || "" } });
      render();
    });
    form.addEventListener("keydown", (event) => {
      if (event.key === "Escape") { event.preventDefault(); adding = null; save({ adding: null }); render(); }
      if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) form.requestSubmit();
    });
    return form;
  }

  // A lane's Done shows its newest few; Show all opens that lane's alone, kept in the filter's laneDone.
  // Reading more of a board can move a card to another readiness column, so such a column's count is no lower bound.
  const columnCount = (column, n) => (shown.partial && column.readiness ? `${n} read` : counted(n));

  function laneDoneLinks(column, lane) {
    const keys = filter().laneDone || [];
    if (column.more) {
      return button(`Show all ${columnCount(column, column.total)}`, () => setFilter({ laneDone: [...keys.filter((k) => k !== lane), lane] }),
                    { kind: "link", extra: "show-all" });
    }
    return column.done && column.open && column.total > column.shown
      ? button(`Show the newest ${column.shown}`, () => setFilter({ laneDone: keys.filter((k) => k !== lane) }), { kind: "link", extra: "show-all" })
      : null;
  }

  // Whether the add form shows in this column: of the band it was opened in when grouped by area, or, where the board has
  // no such band now, as after a refresh that leaves it no card, of the first one that is not collapsed.
  function addsHere(column, lane) {
    if (!adding || adding.id !== column.id) return false;
    const lanes = shown.view.lanes || [];
    const band = lanes.find((l) => l.key === adding.lane) || lanes.find((l) => !l.collapsed);
    return lane === (band ? band.key : "");
  }

  // `area`: the name of the area whose band the column is in.
  function columnNode(column, { inLane = false, lane = "", area = "" } = {}) {
    const adds = !inLane || area; // no epic's band has a form
    const form = adds && addsHere(column, lane);
    const place = area ? `${column.name}, ${area}` : column.name;
    const cards = el("div", { class: "column-cards" }, column.rows.map(card));
    if (!column.rows.length && !form) {
      cards.append(el("p", { class: "column-empty", text: inLane ? "" : "No cards" }));
    }
    const tone = column.done ? "good" : STATUS_TONE[String(column.name).toLowerCase()] || "idle";
    const canAdd = adds && !column.readiness && column.id !== null && shown.repos.length;
    const add = canAdd ? button(`Add an issue to ${place}`, () => {
      const option = shown.fields.area.find((o) => lane === `area:${o.id}`); // none in No area's band
      adding = { id: column.id, lane, draft: option ? { area: option.id } : {}, errors: {}, busy: false, alert: "" };
      render();
      const title = document.getElementById("add-title");
      if (title) title.focus();
    }, { kind: "icon", icon: "add" }) : null;
    if (add) add.dataset.key = `add-to-${lane}${column.id}`;
    const total = column.total ?? column.rows.length;
    const cardsSpoken = `${total} card${total === 1 ? "" : "s"}`;
    const spoken = !shown.partial ? cardsSpoken : column.readiness ? `${cardsSpoken} read` : `at least ${cardsSpoken}`;
    const node = el("section", { class: "column", "aria-label": `${column.name}, ${spoken}` },
      el("header", { class: "column-head", "data-tone": tone },
        el("h2", {}, el("span", { class: "swatch", "aria-hidden": "true" }), el("span", { text: column.name }),
          el("span", { class: "count", text: columnCount(column, total) })),
        column.readiness ? null : el("span", { class: "drop-hint", "aria-hidden": "true", text: "Status only" }), add),
      form ? addForm(column, place) : null,
      cards,
      inLane ? laneDoneLinks(column, lane) : null,
      !inLane && column.more ? button(`Show all ${counted(column.total)}`, () => setFilter({ allDone: true }), { kind: "link", extra: "show-all" }) : null,
      column.done && !column.more && filter().allDone && !inLane && column.total > (column.shown || 20)
        ? button(`Show the newest ${column.shown || 20}`, () => setFilter({ allDone: false }), { kind: "link", extra: "show-all" }) : null);
    // A readiness column is not a Status: nothing is dropped in it.
    if (!column.readiness) dropZone(node, column.id, lane);
    return node;
  }

  // --- The header

  // What a filter holds: nothing, one value or a list of them.
  const chosen = (key) => [filter()[key] || []].flat();

  // The filters that take several values, in their order under Filters, by what the board is said to have none of.
  const LISTS = { status: "Status field", stands: "places", kind: "kinds", type: "issue types", priority: "priorities", milestone: "milestones", epic: "epics", area: "area field" };
  // Those whose values are the options of a field of the board; the others' are known from the cards that were read.
  const FIELD_LISTS = ["status", "priority", "area"];

  // What this board has to choose from in one of them, "" last for the cards with none, which Stands does not have.
  // Empty where it is not offered.
  function offers(key) {
    const { values, area } = shown.view;
    const own = key === "epic" ? values.epic.map((e) => e.key) : values[key];
    if (key === "stands") return own;
    return own.length || (key === "area" && area) ? [...own, ""] : [];
  }

  // The values in the filter that this board does not offer now, which the model leaves out of it.
  function aside(key) {
    const offered = offers(key);
    return chosen(key).filter((value) => !offered.includes(value));
  }
  const anyAside = () => Object.keys(LISTS).some((key) => aside(key).length);

  // How a value is called: one the board does not have by what the filter keeps of it, and "" never by the name of
  // one of the board's own.
  function valueName(key, value) {
    const { values } = shown.view;
    if (key === "kind" && value) return KIND_NAMES[value] || value;
    if (key === "stands") return STAND_NAMES[value] || value;
    const epic = key === "epic" && values.epic.find((e) => e.key === value);
    if (value) return epic ? `${epic.label} ${epic.title}` : value;
    // The page shows a run of spaces as one, so names that differ only there look the same.
    const taken = new Set(offers(key).map((name) => name.replace(/\s+/g, " ").trim().toLowerCase()));
    let label = `No ${key}`;
    while (taken.has(label.toLowerCase())) label += " (not set)";
    return label;
  }

  // The filters this board has choices for: { key, label, choices: [value, text] }, and `any` for the one that takes a
  // single value.
  function offeredFilters() {
    return [
      { key: "assignee", label: "Assignee", any: "Anyone", choices: [["me", shown.viewer ? `Me (${shown.viewer})` : "Me"], ["unassigned", "Unassigned"]] },
      ...Object.keys(LISTS).map((key) => ({ key, label: key[0].toUpperCase() + key.slice(1), any: "", choices: offers(key).map((value) => [value, valueName(key, value)]) })),
    ].filter((f) => f.choices.length);
  }

  function filterSelect({ key, label, any, choices }) {
    const [value = ""] = chosen(key);
    const node = el("select", { class: "input", "data-set": value || null, "data-key": `filter-${key}`,
                                on: { change: () => setFilter({ [key]: node.value }) } },
      [["", any], ...choices].map(([v, text]) => el("option", { value: v, text })));
    node.value = value;
    return el("label", { class: "field" }, el("span", { text: label }), node);
  }

  // A filter that takes several values: a checkbox for each.
  function filterChecks({ key, label, choices }) {
    const boxes = choices.map(([value, text]) => {
      const box = el("input", { type: "checkbox", "data-key": `filter-${key}-${value}`, on: { change: () => {
        const others = chosen(key).filter((held) => held !== value);
        setFilter({ [key]: box.checked ? [...others, value] : others });
      } } });
      box.checked = chosen(key).includes(value);
      return el("label", { class: "check", title: text }, box, el("span", { text }));
    });
    return el("div", { class: "field many", role: "group", "aria-label": label }, el("span", { "aria-hidden": "true", text: label }),
      el("div", { class: "checks", "data-key": `checks-${key}` }, boxes));
  }

  // Renders with the filters scrolled where they were, so that several values can be ticked one after the other.
  function keepScroll(render) {
    const keys = ["filters-controls", ...Object.keys(LISTS).map((key) => `checks-${key}`)];
    const tops = keys.map((key) => at(key)?.scrollTop || 0);
    render();
    keys.forEach((key, n) => {
      const node = at(key);
      if (node && tops[n]) node.scrollTop = tops[n];
    });
  }

  // Says which of the filters' values do not apply here, so that more cards than were asked for have a reason.
  function asideNotice() {
    if (!anyAside()) return null;
    const said = (key) => {
      const gone = aside(key);
      if (!gone.length) return "";
      const names = gone.map((value) => (value ? `"${valueName(key, value)}"` : valueName(key, value)));
      const lacks = shown.partial && !FIELD_LISTS.includes(key) ? "The cards read so far have no" : "This board has no";
      return !offers(key).length ? `${lacks} ${LISTS[key]}, so the ${key} filter is set aside: ${names.join(", ")}. `
        : `${lacks} ${key} named ${names.join(" or ")} now, so the filter leaves ${gone.length === 1 ? "it" : "them"} out. `;
    };
    const forget = () => {
      focusOn("filters");
      setFilter(Object.fromEntries(Object.keys(LISTS).map((key) => [key, offers(key)]).map(([key, offered]) => [key, chosen(key).filter((value) => offered.includes(value))])));
    };
    return el("div", { class: "callout notice", "data-tone": "ask", role: "status" }, icon("info"), el("p", {},
      // Takes the focus, so that the arrow keys scroll many names: VS Code 1.90 does not give a scroller the focus by itself.
      keyed(el("span", { class: "aside-text", tabindex: "0", role: "group", "aria-label": "Left out of the filters", text: Object.keys(LISTS).map(said).join("") }), "aside-text"),
      keyed(button("Remove from the filters", forget, { kind: "link" }), "aside")));
  }

  // Moves the focus before a control that has it goes: keepFocus then carries it through the re-render.
  function focusOn(key) {
    const node = root.querySelector(`[data-key="${CSS.escape(key)}"]`);
    if (node) /** @type {HTMLElement} */ (node).focus();
  }

  // The buttons and their controls change in place: a render would replace the search field, and with it text
  // typed but not yet applied. Opening Filters closes View, and the other way round.
  function togglePanel(name) {
    panelOpen = panelOpen === name ? "" : name;
    save({ filtersOpen: panelOpen === "filters", viewOpen: panelOpen === "view" });
    for (const key of ["filters", "view"]) {
      const open = panelOpen === key;
      const toggle = at(key);
      toggle.setAttribute("aria-expanded", String(open));
      toggle.lastElementChild.setAttribute("class", `codicon codicon-chevron-${open ? "up" : "down"}`);
      at(`${key}-controls`).toggleAttribute("hidden", !open);
    }
    at(name).focus();
  }

  // A toolbar button that shows and hides its controls, and those controls. `count`: how many of them are set.
  function panelToggle(name, label, glyph, count = 0) {
    const toggle = keyed(button(label, () => togglePanel(name), { kind: "quiet", icon: glyph }), name);
    if (count) {
      toggle.append(el("span", { class: "count", text: String(count) }));
      toggle.setAttribute("aria-label", `${label}, ${count} applied`);
    }
    toggle.append(icon(panelOpen === name ? "chevron-up" : "chevron-down"));
    toggle.setAttribute("aria-expanded", String(panelOpen === name));
    toggle.setAttribute("aria-controls", `${name}-controls`);
    return toggle;
  }
  const panel = (name, label, controls) => el("div", { class: `controls ${name}`, id: `${name}-controls`, role: "group", "aria-label": label,
    "data-key": `${name}-controls`, hidden: panelOpen !== name }, controls);

  // How the cards are laid out, whatever the filters choose. Clear filters leaves these. A saved choice of Area is kept
  // for a board that has the field: one without it is laid out by Status (model.boardView).
  function viewControls() {
    const f = filter();
    const by = f.group === "area" && !shown.view.byArea ? "status" : f.group;
    const group = el("select", { class: "input", "data-key": "view-group",
      // `lanes` is how an older build reads the grouping from the tab's state.
      on: { change: () => setFilter({ group: group.value, lanes: group.value === "epic" }) } },
      [["status", "Status"], ["epic", "Epic"], ...(shown.view.byArea ? [["area", "Area"]] : [])].map(([value, text]) => el("option", { value, text })));
    group.value = by;
    // Over the bands that are drawn, which a board still being read, or not read at all, may not group as View says.
    const bands = shown.view.lanes;
    const all = (key, label, collapse) => keyed(button(label, () => collapseBands(bands.map((lane) => lane.key), collapse),
      { title: `${label} the ${shown.view.filter.group === "area" ? "areas" : "epics"} shown` }), key);
    const check = (key, label, title, on, change) => {
      const box = el("input", { type: "checkbox", "data-key": `view-${key}`, on: { change: () => change(box.checked) } });
      box.checked = on;
      return el("label", { class: "check", title }, box, el("span", { text: label }));
    };
    return [el("label", { class: "field" }, el("span", { text: "Group by" }), group),
      bands ? el("div", { class: "folds" }, all("bands-collapse", "Collapse all", true), all("bands-expand", "Expand all", false)) : null,
      by !== "status" ? check("readiness", "By readiness",
        `Inside each ${by}, columns by when a ticket can start (Working, Ready, Next, then each later round) instead of Status`,
        f.readiness, (readiness) => setFilter({ readiness })) : null,
      check("done", "Show done", `Show the cards in ${doneName()}, and the ${by === "area" ? "areas" : "epics"} with nothing else. Hiding them changes nothing on GitHub`,
        f.showDone, (showDone) => setFilter({ showDone })),
      check("compact", "Compact spacing", "Put the cards closer together. They say the same", f.compact, (compact) => setFilter({ compact }))];
  }

  // Escape anywhere on the board puts the open controls away, unless the open card, the add form or a menu has
  // taken it, or it clears the text of the search field.
  root.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || event.defaultPrevented || !panelOpen) return;
    const target = /** @type {any} */ (event.target);
    if (target.dataset.key === "board-search" && target.value) return;
    event.preventDefault();
    togglePanel(panelOpen);
  });

  // The selections in force, one button each, which removes it. They show whether the controls do or not.
  function appliedFilters(offered) {
    const applied = offered.flatMap(({ key, label, choices }) => chosen(key).flatMap((value) => choices.filter(([v]) => v === value))
      .map(([value, text]) => ({ key, value, id: `applied-${key}-${value}`, text: `${label}: ${text}` })));
    return applied.map(({ key, value, id, text }, at) => {
      const remove = () => {
        const held = filter()[key];
        const beside = applied[at + 1] || applied[at - 1];
        focusOn(beside ? beside.id : "filters");
        setFilter({ [key]: Array.isArray(held) ? held.filter((v) => v !== value) : "" });
      };
      return el("button", { type: "button", class: "chip applied", title: `Remove filter ${text}`, "aria-label": `Remove filter ${text}`,
                            "data-key": id, on: { click: remove } }, el("span", { text }), icon("close"));
    });
  }

  // How many cards the other filters match have a task that needs you, on a button that shows only those.
  function needsToggle(n) {
    const only = filter().needs === true;
    const toggle = keyed(button(`${counted(n)} ${n === 1 && !shown.partial ? "needs" : "need"} you`, () => setFilter({ needs: !only }),
      { kind: "quiet", icon: n ? "bell-dot" : "bell", title: "Show only the cards whose deck task needs you", extra: "toggle" }), "needs");
    toggle.setAttribute("aria-pressed", String(only));
    return toggle;
  }

  // The search's pause before it applies. It outlives the toolbar, so that Clear filters can end one begun on a field
  // that a render has since replaced.
  let typing = null;

  function header() {
    const v = shown.view;
    const f = filter();
    const pick = el("select", { class: "input", "aria-label": "Board", "data-key": "board-pick",
                                on: { change: () => { switching = { id: ++picks, patch: {} }; send("pick", { key: pick.value, id: picks }); } } },
      shown.boards.map((b) => el("option", { value: b.key, text: b.title })));
    pick.value = shown.key;
    const search = el("input", { class: "input", type: "search", placeholder: "Search by number or title", "aria-label": "Search cards",
                                 "data-key": "board-search", value: f.q || "", autocomplete: "off" });
    search.addEventListener("input", () => {
      // The board matches by 200 characters of the trimmed text. A maxlength would count the spaces around it.
      const query = search.value.trim();
      if (query.length > 200) {
        const caret = Math.max(0, search.selectionStart - (search.value.length - search.value.trimStart().length));
        search.value = query.slice(0, 200);
        search.setSelectionRange(caret, caret);
      }
      clearTimeout(typing);
      typing = setTimeout(() => setFilter({ q: search.value }), 150);
    });
    const offered = offeredFilters();
    const applied = appliedFilters(offered);
    const clear = f.q || f.needs || applied.length || anyAside() ? keyed(button("Clear filters", () => {
      focusOn("filters");
      clearTimeout(typing);
      setFilter({ q: "", assignee: "", ...Object.fromEntries(Object.keys(LISTS).map((key) => [key, []])), needs: false });
    }, { kind: "link" }), "filters-clear") : null;
    const synced = el("span", { title: shown.error || (shown.synced ? `Read from GitHub ${fullTime(shown.synced)}` : ""), "data-stale": shown.stale || null },
      shown.stale ? `Stale${shown.error ? `: ${shown.error}` : ""}` : shown.synced ? `Synced ${relTime(shown.synced)}` : "");
    return el("header", { class: "bar" },
      el("div", { class: "bar-title" }, icon("project"), shown.boards.length > 1 ? pick : el("h1", { text: shown.project.title }),
        el("span", { class: "muted source", title: "Where its cards come from", text: shown.source })),
      el("div", { class: "search" }, icon("search"), search),
      el("div", { class: "tools" }, panelToggle("filters", "Filters", "filter", applied.length), panelToggle("view", "View", "layout"), applied.length ? null : clear),
      el("div", { class: "bar-end" },
        el("span", { text: v.shown !== v.total ? `${v.shown} of ${counted(v.total)} cards`
          : `${counted(v.total)} card${v.total === 1 && !shown.partial ? "" : "s"}` }),
        needsToggle(v.needs),
        doneHidden() ? el("span", { title: "Show done, under View, shows it again", text: `${doneName()} hidden` }) : null, synced,
        keyed(button("Refresh", () => send("refresh"), { kind: "icon", icon: "refresh" }), "refresh"),
        keyed(button("Open the board on GitHub", () => send("openProject"), { kind: "icon", icon: "link-external" }), "open-project")),
      panel("filters", "Filters", offered.map((f) => (f.any ? filterSelect(f) : filterChecks(f)))), panel("view", "View", viewControls()),
      applied.length ? el("div", { class: "applied-row", role: "group", "aria-label": "Applied filters" },
        el("div", { class: "applied-chips" }, applied), clear) : null);
  }

  // --- The drawer

  // The data-key of the control outside the drawer that opened it, where the focus returns when it closes: a band's
  // button has no card to go back to.
  let opener = "";

  function openDrawer(item) {
    const from = /** @type {any} */ (document.activeElement);
    const key = (from && from.dataset && from.dataset.key) || "";
    if (!drawerItem || (key && !key.startsWith("drawer-"))) opener = key.startsWith("drawer-") ? "" : key;
    drawerItem = item;
    detail = null;
    save({ drawer: item });
    send("detail", { item });
    render();
    const close = document.getElementById("drawer-close");
    if (close) close.focus();
  }

  function closeDrawer() {
    const item = drawerItem;
    drawerItem = "";
    detail = null;
    save({ drawer: "" });
    render();
    const back = at(opener) || at(`card-${item}`) || bandToggle(item);
    if (back) /** @type {HTMLElement} */ (back).focus();
  }

  // The parent epic, a link back to its card when it is on this board.
  function parentLine(row) {
    const text = `${row.parent.repo && row.parent.repo !== row.repo ? row.parent.repo : ""}#${row.parent.number} ${row.parent.title}`;
    const epic = epicRowOf(row);
    return epic ? el("p", {}, keyed(button(text, () => openDrawer(epic.item), { kind: "link", title: `Open #${row.parent.number}` }), "drawer-parent"))
      : el("p", { text });
  }

  // What the deck allows on the card, the likeliest first. `lead`: it may be the row's one button; `quiet`: without
  // emphasis. A card's task comes first: its session while that asks, else its page. A fresh card leads with the run of
  // its kind, or the first allowed if it has none, and no run is emphasized on one that is blocked or parked.
  function cardActions(row) {
    const b = shown.badges[row.item];
    const ask = (command, extra) => () => send(command, { item: row.item, ...extra });
    if (b || row.task) {
      const open = { name: "task", label: (b || row.task).state === "ready" ? "Review task" : "Open task", icon: "layers", run: ask("openTask"), lead: true };
      const attach = { name: "attach", label: "Attach", icon: "terminal", run: ask("attach"), lead: true };
      return !b || !b.attach ? [open] : b.waiting ? [attach, open] : [open, attach];
    }
    const own = { research: "research", implementation: "dev", spike: "dev", decision: "decision" }[row.kind] || "";
    const quiet = !own || ["blocked", "parked"].includes(standing(row));
    const runs = [["research", "Research", "search"], ["dev", "Implement", "play"], ["decision", "Decision", "law"]]
      .filter(([kind]) => row.actions.includes(kind))
      .sort(([a], [b]) => Number(b === own) - Number(a === own))
      .map(([kind, label, icon]) => ({ name: kind, label, icon, run: ask("run", { kind }), lead: kind === own || !row.kind, quiet }));
    return row.actions.includes("spec")
      ? [...runs, { name: "spec", label: "Write spec", icon: "book", lead: true, menu: true, run: () => drawerMenu("drawer-do-spec", "Write the spec of phase", specMenu) }] : runs;
  }

  const leading = (row) => cardActions(row).find((action) => action.lead);

  // More: the actions beside the leading one, then what changes the card, then its page on GitHub.
  function moreMenu(row) {
    const under = (label, icon, title, choices) => (choices(row).length ? [{ label, icon, run: () => drawerMenu("drawer-more", title, choices) }] : []);
    const groups = [cardActions(row).filter((action) => action.name !== leading(row)?.name),
                    [...under("Move to…", "arrow-swap", moveLabel(row), moveMenu), ...under("Priority…", "flame", "Priority", priorityMenu)],
                    row.url ? [{ label: "Open on GitHub", icon: "github", run: () => send("openUrl", { item: row.item }) }] : []];
    return groups.filter((group) => group.length).flatMap((group, n) => (n ? [{ separator: true }, ...group] : group));
  }

  const popup = (node) => { node.setAttribute("aria-haspopup", "menu"); node.setAttribute("aria-expanded", "false"); return node; };

  // A card's area in the drawer: a button that opens its menu, or only its name on a board that has none to choose.
  function areaValue(row) {
    const name = row.area || "No area";
    if (!areaMenu(row).length) return name;
    const node = popup(keyed(button(name, () => drawerMenu("drawer-area", "Area", areaMenu), { title: "Change the area", extra: "fact-menu" }), "drawer-area"));
    node.setAttribute("aria-label", `Area: ${name}`);
    node.append(icon("chevron-down"));
    return node;
  }

  // The drawer's one row: the leading action, an epic's Run ready and Keep going, and More.
  function actionRow(row, starts) {
    const lead = leading(row);
    const first = lead ? keyed(button(lead.label, lead.run, { kind: lead.quiet ? "secondary" : "", icon: lead.icon }), `drawer-do-${lead.name}`) : null;
    if (lead && lead.menu) popup(first);
    const more = moreMenu(row).length ? popup(keyed(button("More", () => drawerMenu("drawer-more", "More actions", moreMenu), { icon: "ellipsis" }), "drawer-more")) : null;
    return first || starts || more ? el("div", { class: "drawer-actions", role: "group", "aria-label": "Actions" }, first, starts, more) : null;
  }

  // The deck task on the card: where it stands, why it waits and until when, in the deck's words.
  function taskBox(row) {
    const b = shown.badges[row.item];
    if (!b && !row.task) return null;
    const { id, tone, status, wait } = b || { ...row.task, tone: "idle", status: row.task.waiting ? "Waits on you" : row.task.state_label || row.task.state, wait: "" };
    return el("div", { class: "callout", "data-tone": tone }, icon(BADGE_ICON[tone]),
      el("div", {}, el("p", {}, el("strong", { text: `Deck task #${id}` })), el("p", { text: status }), wait ? el("p", { text: `Queue: ${wait}` }) : null));
  }

  function drawer() {
    const base = drawerItem && rowOf(drawerItem);
    const row = base ? { ...base, body: detail && detail.item === base.item ? detail.body : null } : detail;
    const node = el("aside", { class: "drawer", role: "dialog", "aria-modal": "false", "aria-labelledby": "drawer-title", "data-closed": row ? null : "",
                               on: { keydown: (event) => { if (event.key === "Escape") { event.preventDefault(); closeDrawer(); } } } });
    if (!row) return node;
    const starts = epicActions(row.item, "drawer", Boolean(leading(row))), chips = flowChips(row);
    const facts = [
      ["Status", pending.has(row.item) ? columnName(pending.get(row.item)) : row.status || "No status"],
      ["Repository", row.repo || "Draft"],
      ["Type", row.issue_type], ["Priority", row.priority], ["Area", shown.view.area ? areaValue(row) : ""], ["Size", row.size], ["Iteration", row.iteration], ["Milestone", row.milestone],
      ["Assignees", row.assignees.join(", ") || "Nobody"],
      ["Labels", row.labels.join(", ")],
      ["Updated", row.updated ? `${relTime(row.updated)} (${fullTime(row.updated)})` : ""],
    ].filter(([, value]) => value);
    return el("aside", { class: "drawer", role: "dialog", "aria-modal": "false", "aria-labelledby": "drawer-title",
                         on: { keydown: (event) => { if (event.key === "Escape") { event.preventDefault(); closeDrawer(); } } } },
      el("div", { class: "drawer-head" },
        el("h2", { id: "drawer-title" }, el("span", { class: "muted", text: row.number ? `#${row.number} ` : "Draft " }), row.title),
        Object.assign(button("Close", closeDrawer, { kind: "icon", icon: "close" }), { id: "drawer-close" })),
      el("div", { class: "drawer-body" },
        row.type === "ISSUE" && !row.project
          ? el("div", { class: "callout", "data-tone": "ask" }, icon("info"),
            el("div", {}, el("p", { text: `No deck project works ${row.repo}, so this card cannot run from here.` }),
              keyed(button("Add workspace folder as project", () => send("addProject"), { kind: "link" }), "drawer-project")))
          : null,
        taskBox(row),
        chips.length ? el("div", { class: "chips" }, chips) : null,
        actionRow(row, starts),
        starts ? epicStart(row.item) : null,
        el("dl", { class: "facts" }, facts.flatMap(([name, value]) => [el("dt", { text: name }), el("dd", {}, value)])),
        blockerList(row),
        row.parent ? el("div", {}, el("h3", { text: "Parent epic" }), parentLine(row)) : null,
        row.sub && row.sub.total ? el("div", {}, el("h3", { text: "Sub-issues" }),
          el("div", { class: "drawer-sub" }, meter(100 * row.sub.completed / row.sub.total, { tone: "good", label: "Sub-issues closed" }),
            el("span", { text: `${row.sub.completed} of ${row.sub.total} closed` })),
          subList(row)) : null,
        row.prs.length ? el("div", {}, el("h3", { text: "Pull requests" }),
          el("ul", { class: "prs" }, row.prs.map((p) => el("li", {}, icon(p.state === "MERGED" ? "git-merge" : "git-pull-request"),
            keyed(button(`#${p.number}`, () => send("openUrl", { item: row.item, pr: p.number }), { kind: "link" }), `drawer-pr-${p.number}`),
            el("span", { class: "muted", text: p.state.toLowerCase() }))))) : null,
        el("div", {}, el("h3", { text: "Description" }),
          row.body === null || row.body === undefined ? el("p", { class: "muted", text: "Reading…" })
            : row.body ? el("pre", { class: "text", text: row.body }) : el("p", { class: "muted", text: "No description." }))));
  }

  // --- The page

  // A band's name with the button that collapses it, which leaves its heading and counts and draws none of its cards.
  const laneTitle = (lane, name, heading) => {
    const toggle = keyed(button(`Cards of ${name}`, () => collapseBands([lane.key], !lane.collapsed),
      { kind: "icon", icon: lane.collapsed ? "chevron-right" : "chevron-down", title: lane.collapsed ? "Expand" : "Collapse" }), `band-${lane.key}`);
    toggle.setAttribute("aria-expanded", String(!lane.collapsed));
    return el("div", { class: "lane-title" }, toggle, heading);
  };

  // An area's band: its name and its counts, none left out but zeros. By readiness no column takes a drop, so there is
  // none to explain.
  function areaNode(lane) {
    const { name, counts } = lane.area;
    const node = el("section", { class: "lane", "aria-label": `Area: ${name}` },
      el("header", { class: "lane-head" }, laneTitle(lane, name, el("h2", {}, el("span", { title: name, text: name }))),
        laneCount(["open", "ready", "working", "blocked", "done"].map((what) => [counts[what], what]))),
      laneColumns(lane));
    if (!lane.columns.some((c) => c.readiness)) explainDrop(node, lane.key);
    return node;
  }

  const laneColumns = (lane) => (lane.collapsed ? null : el("div", { class: "columns", "data-readiness": lane.columns.some((c) => c.readiness) || null },
    lane.columns.filter((c) => !c.hidden).map((c) => columnNode(c, { inLane: true, lane: lane.key, area: lane.area ? lane.area.name : "" }))));

  // What a band's heading counts in one line: `counts` as [how many, of what].
  function laneCount(counts) {
    const parts = counts.filter(([n]) => n).map(([n, what]) => `${n} ${what}`);
    // A blocker read later can unblock a ticket, so none of these is a lower bound.
    return parts.length ? el("span", { class: "lane-count muted", text: parts.join(" · ") + (shown.partial ? " of the cards read" : "") }) : null;
  }

  // One band per epic: its header opens the epic's drawer (the epic is not also a card in it). Epics with
  // nothing outside Done fold into one line after the others, unless the filter shows them.
  function laneNode(lane) {
    const title = lane.parent ? lane.parent.title || "Epic" : "No epic";
    const name = lane.parent && lane.parent.item
      ? keyed(button(title, () => openDrawer(lane.parent.item), { kind: "link", title: `Open ${lane.parent.label}` }), `lane-${lane.key}`)
      : el("span", { text: title });
    const node = el("section", { class: "lane", "data-finished": lane.finished ? "" : null,
                                 "aria-label": lane.parent ? `Epic ${lane.parent.label}` : "No epic" },
      el("header", { class: "lane-head" },
        laneTitle(lane, lane.parent ? `${lane.parent.label} ${title}` : title, el("h2", {}, lane.parent ? el("span", { class: "muted", text: lane.parent.label }) : null, name)),
        lane.parent && lane.parent.sub && lane.parent.sub.total
          ? [meter(100 * lane.parent.sub.completed / lane.parent.sub.total, { tone: "good", label: "Sub-issues closed" }),
             el("span", { class: "muted", text: `${lane.parent.sub.completed}/${lane.parent.sub.total}` })] : null,
        laneTickets(lane)),
      laneColumns(lane));
    if (lane.depth) node.dataset.depth = String(lane.depth);
    return node;
  }

  // A band's open tickets in one line (ready, blocked, guarded, running; none left out but zeros), and its epic's actions.
  function laneTickets(lane) {
    const t = lane.tickets;
    if (!t || (lane.finished && !(shown.keepGoing || {})[lane.parent.item])) return null;
    return [
      laneCount([[t.ready, "ready"], [t.blocked, "blocked"], [t.guarded, "guarded"], [t.running, "running"]]),
      el("span", { class: "lane-actions" }, epicActions(lane.parent.item, "lane")),
    ];
  }

  function lanes(v) {
    const open = v.lanes.filter((lane) => !lane.finished);
    const done = v.lanes.filter((lane) => lane.finished);
    const count = v.folded || done.length;
    // While Done is hidden this line stands for a finished epic the filter names, too.
    const hidden = doneHidden();
    // By readiness, a closed card is in the Done column whatever Status it has, so no Status is named.
    const name = v.filter.readiness ? "Done" : doneName();
    const said = `${count} epic${count === 1 ? "" : "s"} with every card ${shown.partial ? "read " : ""}in ${name}`;
    const fold = count && (hidden || !v.filter.epic.some((key) => offers("epic").includes(key)))
      ? el("div", { class: "lane-fold" }, el("span", { class: "muted", text: hidden ? `${said} ${count === 1 ? "is" : "are"} hidden` : said }),
          keyed(hidden ? button("Show done", () => { focusOn("view"); setFilter({ showDone: true }); }, { kind: "link" })
            : button(v.folded ? "Show" : "Hide", () => setFilter({ finished: !filter().finished }), { kind: "link" }), "lanes-finished"))
      : null;
    const nothing = !open.length && !done.length
      ? el("p", { class: "column-empty", text: !v.folded ? `No cards ${hidden ? `outside ${name} ` : ""}match.`
        : shown.partial ? `Every card read of each epic here is in ${name}.` : `Every epic here has all its cards in ${name}.` }) : null;
    return [...open.map((lane) => (lane.area ? areaNode(lane) : laneNode(lane))), nothing, fold, ...done.map(laneNode)].filter(Boolean);
  }

  function render() {
    if (!shown) {
      closeMenu(false);
      if (problem) root.replaceChildren(el("div", { class: "empty-board" }, icon("warning"), el("p", { text: problem }),
        button("Try again", () => send("refresh"), { kind: "secondary" })));
      return;
    }
    keepFocus(root, () => {
      zones = [];
      const v = shown.view;
      const body = v.lanes ? lanes(v) : [el("div", { class: "columns" }, v.columns.filter((c) => !c.hidden).map((c) => columnNode(c)))];
      const drawn = [
        header(),
        problem ? el("div", { class: "callout error notice", role: "alert" }, icon("error"), el("p", { text: problem })) : null,
        // What the deck says of a board it read in part, such as one whose Priority the App may not read.
        shown.notice ? el("div", { class: "callout notice", "data-tone": "ask", role: "status" }, icon("info"), el("p", { text: shown.notice })) : null,
        shown.hidden ? el("div", { class: "callout notice", "data-tone": "ask", role: "status" }, icon("lock"), el("p", {}, `${shown.hidden.text}. `,
          shown.hidden.widen ? button("Sign in for private repositories too", () => send("widen"), { kind: "link" }) : null)) : null,
        asideNotice(),
        el("p", { class: "sr-only", id: "card-keys", text: `The arrow keys move between cards. Enter opens the card. M moves it to a column; Alt with the left or right arrow moves it a column over. A move changes only its Status.${shown.fields.area.length ? " A sets its area." : ""}` }),
        // A new board with no cards still shows its columns, so the first issue can be added to one.
        el("main", { class: "board", "aria-label": shown.project.title, "data-compact": filter().compact || null }, v.total || v.columns.length ? body
          : el("div", { class: "empty-board" }, icon("project"), el("p", { text: "This board has no Status field yet. Add one to the project on GitHub, then refresh." }))),
        drawer()].filter(Boolean);
      keepScroll(() => root.replaceChildren(...drawn));
      root.setAttribute("aria-busy", "false");
      // A drawer's control that is gone, such as a run once its task began, leaves the keyboard on More. A card that
      // no longer needs you, on a board of those alone, leaves it on that toggle; one that went to a hidden column, on
      // View; one that went to a collapsed band, on that band's toggle; and one that the filter
      // leaves out since it moved, started or was given another type, area or priority, on Filters.
    }, { otherwise: (node) => (String(node.dataset.key || "").startsWith("drawer-") && (at("drawer-more") || document.getElementById("drawer-close")))
      || bandToggle(String(node.dataset.key || "").replace(/^card-/, "")) || (filter().needs ? at("needs") : doneHidden() ? at("view") : [...FIELD_LISTS, "stands", "type"].some((key) => chosen(key).length) ? at("filters") : null) });
    settleMenu();
  }

  // Nothing of the board stays: not its cards, an open card or a move on its way, nor an issue being written.
  function forget() {
    shown = detail = adding = null;
    drawerItem = "";
    pending.clear();
    save({ drawer: "", adding: null });
  }

  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (message.command === "board") {
      if (shown && shown.key !== message.key) {
        drawerItem = "";
        detail = adding = null;
        pending.clear();
      }
      shown = { ...message, view: unpacked(message.view) };
      save({ key: message.key }); // what the serializer reopens after a reload
      forgetBands();
      // A move the extension has answered for is shown as the extension now has it.
      for (const [item, column] of pending) {
        const row = rowOf(item);
        if (!row || (row.status_id || null) === (column || null)) pending.delete(item);
      }
      problem = message.problem || "";
      if (drawerItem && !rowOf(drawerItem)) {
        drawerItem = "";
        detail = null; // else the drawer would still show the card
      }
      render();
    } else if (message.command === "filter") { // another board was picked, with View choices of its own
      // What was changed since the pick reaches the extension after it wrote this, so it goes on top.
      asked = switching ? { ...message.filter, ...switching.patch } : message.filter;
      if (switching && switching.id === message.id) switching = null; // an earlier pick's reply leaves them for this one's
      save({ key: message.key, filter: asked }); // both, so that a reload cannot give them to the other board
    } else if (message.command === "detail") {
      if (message.row && message.row.item === drawerItem) {
        detail = message.row;
        render();
      }
    } else if (message.command === "moved") {
      pending.delete(message.item);
      if (message.error) toast(`#${message.number || ""} did not move: ${message.error}`);
      render();
    } else if (message.command === "created") {
      if (!adding) return;
      adding.busy = false;
      if (message.errors) {
        adding.errors = message.errors;
        render();
        const first = ["title", "repo", "kind", "priority", "area", "parent", "body", "start"].find((name) => message.errors[name]);
        const field = first && document.getElementById(`add-${first}`);
        if (field) field.focus();
        return;
      }
      else if (message.error) adding.alert = message.error;
      else if (message.cancelled) adding.alert = "";
      else {
        adding = null;
        save({ adding: null });
      }
      render();
    } else if (message.command === "problem") {
      problem = String(message.text || "");
      if (message.unreadable === true) forget();
      render();
    }
  });

  const kept = load();
  if (kept.adding) adding = { id: kept.adding.id, lane: kept.adding.lane || "", draft: kept.adding.draft || {}, errors: {}, busy: false, alert: "" };
  // A later build may have saved a grouping this one does not know. The extension refuses it, so it is
  // dropped here and the tab opens grouped by the key beside it.
  if (kept.filter && !["status", "epic", "area"].includes(kept.filter.group)) delete kept.filter.group;
  send("ready", kept.filter ? { filter: kept.filter } : {}); // with none, the extension has this board's last View
})();
