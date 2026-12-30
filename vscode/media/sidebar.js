// The FinkyDeck sidebar inside its webview: the deck and its controls, Setup, the task rows, Done and the
// other sessions, over a footer with the usage limits, the board and New task. It draws the snapshot the extension sends
// (model.sidebarModel) and nothing else; every button sends a message the extension checks
// (model.sidebarMessage) before a command runs, so the commands' own questions still come first.
"use strict";

(function () {
  const { el, icon, button, meter, relTime, fullTime, menu, closeMenu, section, send, save, load, keepFocus, successor } = window.DeckUI;
  const root = /** @type {HTMLElement} */ (document.getElementById("root"));
  // Both outlive each render, so a new snapshot leaves them where they are scrolled.
  const content = el("div", { class: "content" });
  const footer = el("footer", { class: "footer" });
  let model = load().model || null; // the last snapshot, so a reloaded view draws at once
  let query = load().query || "";
  let selected = load().selected || null; // the id of the task last opened here, whose row is marked
  const DONE_PAGE = 50;
  let doneShown = DONE_PAGE;
  let noted = null; // the board notes' box in the footer, where there is one
  let colours = new Map(); // the colour of each project's line by its name, for every project of the last snapshot
  const read = new Map(); // where each question was being read, kept while its section is closed

  const TONE = { running: "good", stopped: "idle", slow: "ask", reading: "idle", unanswering: "ask" };
  const LABEL = { running: "Running", stopped: "Stopped", slow: "Slow to answer", reading: "Connecting", unanswering: "Not answering" };

  const ASKING = "VS Code keeps asking. The deck's log names slow requests; Force stop, under More, ends a deck that hangs.";

  function deckItems(deck, github) {
    const items = [{ label: "Settings", icon: "gear", run: () => send("openSettings") }];
    if (deck.status === "running") {
      items.push({ label: "Restart the deck", icon: "debug-restart", run: () => send("restart") });
      items.push({ label: "Stop the deck", icon: "debug-stop", run: () => send("stop") });
      items.push({ separator: true });
      items.push(...(github.signedIn
        ? [{ label: "Check GitHub access", icon: "github", run: () => send("githubCheck") },
           ...(github.offerBoard ? [{ label: "Use the personal account's Projects board", icon: "project", run: () => send("githubBoard") }] : []),
           { label: "Sign out of GitHub", icon: "sign-out", run: () => send("githubSignOut") },
           ...(github.ownBoard ? [{ label: "Sign out of the personal account's board", icon: "sign-out", run: () => send("githubBoardSignOut") }] : [])]
        : !github.known ? [] // until the deck's sign-in is read, no one can say whether a sign-in could start
        : github.app === false ? [{ label: "Create GitHub App", icon: "github", run: () => send("githubCreateApp") }]
          : [{ label: "Sign in to GitHub", icon: "github", run: () => send("githubSignIn") }]));
    }
    if (!items[items.length - 1].separator) items.push({ separator: true });
    items.push({ label: "Show the deck's log", icon: "output", run: () => send("showLog") });
    items.push({ label: "Check setup", icon: "tools", run: () => send("doctor") });
    items.push({ label: "Add workspace folder as project", icon: "new-folder", run: () => send("addProject") });
    items.push({ label: "Refresh", icon: "refresh", run: () => send("refresh") });
    // Apart from Stop, which lets the deck end by itself: this one ends its process.
    items.push({ separator: true });
    items.push({ label: "Force stop (by its pid)", icon: "close", run: () => send("forceStop") });
    return items;
  }

  let opened = null; // the menu last opened: its button, what it offers as the deck is now, and what it offered then
  const names = (items) => items.map((item) => item.label || "-").join("\n");

  function openMenu(anchor, items, label) {
    const offered = items();
    opened = { anchor, items, names: names(offered), node: menu(anchor, offered, label) };
  }

  function pips(deck) {
    const total = Math.max(0, Math.min(12, Number(deck.slots) || 0));
    const used = Math.min(total, Number(deck.inUse) || 0);
    const waiting = Math.min(total - used, Number(deck.idle) || 0);
    return el("span", { class: "pips", "aria-hidden": "true" },
      Array.from({ length: total }, (_, n) => el("span", { class: "pip", "data-on": n < used || null,
                                                           "data-wait": n >= used && n < used + waiting ? "" : null })));
  }

  // What the process is, for when something is wrong with it.
  function deckDetails(deck) {
    return section("deck-details", "Deck details", { open: false, body: el("div", { class: "deck-facts" },
      deck.version ? el("span", { text: `v${deck.version}` }) : null,
      deck.uptime ? el("span", { text: `up ${deck.uptime}` }) : null,
      deck.link ? el("span", { class: "link", "data-link": deck.link,
                               title: deck.link === "live" ? "The deck tells VS Code what changed." : "No live connection to the deck: VS Code reads it every few seconds." },
        icon(deck.link === "live" ? "radio-tower" : "sync", "small"), deck.link) : null,
      deck.idle ? el("span", { text: `${deck.idle} waiting on you` }) : null,
      deck.pid ? el("span", { title: deck.path || null, text: `pid ${deck.pid}` }) : null) });
  }

  function deckStrip(deck) {
    const more = button("More", (event) => openMenu(event.currentTarget, () => deckItems(model.deck, model.github || {}), "Deck"), { title: "More deck actions" });
    more.setAttribute("aria-haspopup", "menu");
    more.dataset.key = "deck-more";
    const tools = [];
    if (deck.status === "running") {
      const queue = deck.paused ? button("Resume", () => send("resume"), { kind: "", title: "Resume queue" })
                                : button("Pause", () => send("pause"), { title: "Pause new work" });
      queue.dataset.key = "deck-queue"; // one key for both, so the keyboard stays on it as the one becomes the other
      tools.push(queue);
    }
    tools.push(more);
    const status = deck.slow ? "slow" : deck.status;
    const state = el("div", { class: "deck-state", "data-tone": TONE[status] },
      el("span", { class: "dot", "aria-hidden": "true" }),
      el("span", { text: status === "running" && deck.paused ? "Paused" : LABEL[status] }),
      deck.status === "running" ? el("span", { class: "slots", title: "Slots in use: sessions, test runs and reviews. A session waiting on you holds none." },
        pips(deck), el("span", { text: `${deck.inUse} of ${deck.slots}` })) : null);
    const out = [el("div", { class: "deck-line" }, state, el("div", { class: "deck-tools" }, tools))];
    if (deck.status !== "running") {
      out.push(el("p", { class: "stopped-note", text: deck.status === "stopped" ? `Nothing answers at ${deck.url}.`
        : deck.status === "slow" ? `The deck at ${deck.url} did not answer in time. ${ASKING}`
        : deck.status === "reading" ? `Asking the deck at ${deck.url}.`
        : `Something holds ${deck.url} but does not answer as the deck${deck.error ? `: ${deck.error}` : ""}. Force stop, under More, ends a deck that hangs.` }));
      if (deck.status === "stopped") out.push(button("Start the deck", () => send("start"), { kind: "", icon: "debug-start", extra: "wide" }));
    }
    if (deck.slow) out.push(el("div", { class: "callout", "data-tone": "ask" }, icon("watch"), el("p", { text: `The deck did not answer in time, so this is what it last said. ${ASKING}` })));
    for (const advice of deck.advice || []) {
      out.push(el("div", { class: "callout", "data-tone": "ask" }, icon("info"),
        el("div", {}, el("p", {}, el("strong", { text: advice.label }), " ", el("span", { text: advice.text })),
          advice.command ? el("p", {}, button(advice.label, () => send(advice.command), { kind: "link" })) : null,
          advice.detail ? el("p", { class: "muted", text: advice.detail }) : null)));
    }
    if (deck.paused) {
      out.push(el("div", { class: "callout", "data-tone": "ask" }, icon("debug-pause"),
        el("p", { text: "New work is paused. Running sessions carry on." })));
    }
    const wait = (tone, label, why) => out.push(el("div", { class: "callout", "data-tone": tone }, icon("clock"), el("p", {}, el("strong", { text: `${label}: ` }), why)));
    if (deck.waits) wait("idle", deck.waitsLabel, deck.waits);
    if (deck.hold) wait("ask", deck.holdLabel, deck.hold);
    if (deck.codexHold) wait("ask", deck.codexWaits, deck.codexHold);
    if (deck.loopError) out.push(el("div", { class: "callout error" }, icon("error"), el("p", {}, el("strong", { text: "Loop error: " }), deck.loopError)));
    if (deck.status === "running") out.push(deckDetails(deck));
    return el("header", { class: "deck", "aria-label": "Deck" }, out);
  }

  // Whether Setup holds something to do now, and not only offers and what passed.
  const setupUrgent = (deck) => (deck.setup || []).some((check) => !check.optional || check.holds);

  function setup(deck) {
    if (!deck.setup || !deck.setup.length) return null;
    // An optional row is an offer: the deck runs without it, so it is neither counted nor shown as an error. A passing
    // one only says what was found.
    const needed = deck.setup.filter((check) => !check.optional).length;
    const rows = deck.setup.map((check) => el("li", { class: "check", "data-optional": check.optional ? "" : null }, icon(check.passing ? "check" : check.optional ? "info" : "error"),
      el("span", { text: check.label }),
      el("div", { class: "check-fix" }, check.code ? el("code", { class: "device-code", text: check.code }) : null, check.action
        ? button(check.fix || "Fix", () => send(check.action, { id: check.id }), { kind: "secondary" })
        : check.fix ? el("code", { text: check.fix }) : null,
        check.also ? button(check.also.fix, () => send(check.also.action, { id: check.id }), { kind: "secondary" }) : null),
      check.detail ? el("p", { class: "check-detail", text: check.detail }) : null));
    const ready = deck.setup.every((check) => check.passing) ? "The deck can run work."
      : deck.setup.some((check) => check.holds) ? "The deck runs. A task that needs an agent that is not installed is held."
        : "The deck can run work. This is optional.";
    return section("setup", "Setup", { count: needed || undefined, tone: "bad",
      tools: [button("Check setup again", () => send("doctor"), { kind: "icon", icon: "refresh" })],
      body: [el("p", { class: "muted", text: needed ? "Fix these before the deck can run work." : ready }), el("ul", { class: "checks" }, rows)] });
  }

  function limits(deck) {
    if (deck.status !== "running") return null;
    const rows = (deck.limits || []).flatMap((w) => !w.reported ? [
      el("span", { class: "limit-label", text: w.label }),
      el("span", { class: "limit-none", text: w.note,
                   title: w.note === "usage not reported" ? `${w.agent || "This agent"} reports no usage the deck can read` : w.why || "The deck has not read it yet" }),
    ] : [
      el("span", { class: "limit-label", text: w.label }),
      meter(w.used, { limit: w.limit, label: `${w.label}: ${w.used}% used`, stale: w.stale }),
      el("span", { class: "limit-used", text: `${Math.round(w.used)}%` }),
      el("span", { class: "limit-when", "data-stale": w.stale || null,
                   title: `${w.waits} at ${w.limit}%${w.read ? `; read ${w.read}` : ""}` +
                          (w.stale ? `. Stale: ${w.why}` : "") },
        [w.resets ? `resets ${w.resets}` : "", w.stale ? `${w.resets ? ", " : ""}stale` : ""].join("")),
    ]);
    const body = rows.length ? [el("div", { class: "limits" }, rows)] : [el("p", { class: "limits-empty", text: "No agent in use to read usage for." })];
    return section("limits", "Usage limits", { open: false, body });
  }

  // The board to open: picked from a list where there are several.
  function boardPicker(m) {
    if (m.deck.status !== "running" || m.boards.length < 2) return null;
    const select = el("select", { class: "input", id: "board-pick", "aria-label": "Board",
                                  on: { change: () => send("pickBoard", { key: select.value }) } },
      m.boards.map((b) => el("option", { value: b.key, title: b.source, text: b.title })));
    select.value = m.board;
    return select;
  }

  function boardNotes(m) {
    noted = null;
    if (m.deck.status !== "running") return null;
    const none = m.projects ? "No GitHub Project lists a repository of your deck projects."
      : "Add a project whose repository is on a GitHub Project to see its board.";
    const notes = [...(m.boards.length ? [] : [none]), ...m.boardProblems].map((text) => el("p", { class: "muted", text }));
    if (!notes.length) return null;
    // What GitHub refused can run long, so it scrolls in a box of its own, which the keyboard reaches.
    const box = el("div", { class: "board-notes", tabindex: "0", role: "group", "aria-label": "Board notes" }, notes);
    box.dataset.key = "board-notes";
    noted = box;
    return box;
  }

  function controls(m) {
    const picker = boardPicker(m);
    const add = button("New task", () => send("newTask"), { kind: "", icon: "add" });
    add.dataset.key = "new-task";
    const buttons = [add];
    if (m.deck.status === "running" && m.boards.length) {
      const open = button("Open board", () => send("openBoard", { key: picker ? picker.value : m.board }),
                          { kind: "secondary", icon: "project", title: picker ? undefined : `Open ${m.boards[0].title}` });
      open.dataset.key = "open-board";
      buttons.unshift(open);
    }
    return el("div", { class: "controls" }, boardNotes(m), picker, el("div", { class: "control-buttons" }, buttons));
  }

  const taskOf = (id) => model.sections.flatMap((s) => s.tasks).find((task) => task.id === id);
  // The one command a row shows beside Attach. The deck lists a conflict or failing checks ahead of Merge.
  const nextStep = (task) => task.actions.find((action) => action.primary);

  // What a task offers under More: the rest of what the deck allows, and where else it can be opened.
  function taskItems(task) {
    if (!task) return [];
    const items = task.actions.filter((action) => action !== nextStep(task))
      .map((action) => ({ label: action.label, run: () => send("act", { id: task.id, action: action.name }) }));
    if (task.pr) items.push({ label: "Open pull request", icon: "git-pull-request", run: () => send("openPullRequest", { id: task.id }) });
    if (task.worktree) items.push({ label: "Open worktree in new window…", icon: "folder-opened", run: () => send("openWorktree", { id: task.id }) });
    return items;
  }

  // A search, or the length of the list, can leave a finished task's row out of Done: its heading stands for it then.
  const doneHeading = (node) => (model.sections.find((s) => s.id === "done")?.tasks.some((t) => String(t.id) === node.dataset.task)
    ? root.querySelector('[data-key="section-done-toggle"]') : null);

  // A control of one task: a new snapshot finds it again by its key, wherever the task's row has moved.
  function keyedTo(task, name, control) {
    control.dataset.key = `${name}-${task.id}`;
    control.dataset.task = String(task.id);
    return control;
  }

  // The theme's chart colours a project's line may take. Orange is not one: a high contrast theme gives it the colour
  // of its borders.
  const COLOURS = ["blue", "green", "purple", "yellow", "red"];
  const inOrder = (names) => [...new Set(names)].sort((a, b) => {
    const [x, y] = [a.toLowerCase(), b.toLowerCase()];
    return x < y || (x === y && a < b) ? -1 : 1;
  });

  // Each project's colour: the one its name gives, or the next that is free, so that neighbours differ. The deck's own
  // projects choose before those only a task still names: their colours do not change as tasks come and go.
  function projectColours(m) {
    const own = inOrder(m.projectNames || []);
    const others = inOrder(m.sections.flatMap((s) => s.tasks.map((task) => task.project))).filter((name) => name && !own.includes(name));
    const given = new Map();
    let last = "", free = COLOURS;
    for (const name of [...own, ...others]) {
      if (!free.length) free = COLOURS.filter((colour) => colour !== last);
      const start = [...name].reduce((sum, letter) => (sum * 31 + letter.charCodeAt(0)) >>> 0, 0) % COLOURS.length;
      last = [...COLOURS.slice(start), ...COLOURS.slice(0, start)].find((colour) => free.includes(colour));
      free = free.filter((colour) => colour !== last);
      given.set(name, last);
    }
    return given;
  }

  // Only a deck with several projects names them: a finished task can still carry one the deck no longer has.
  const several = () => model.projects > 1;
  // The project to name on a task's row.
  const tagOf = (task) => (several() ? task.project : "");

  // Which task of which project a row is, then `status`. Hidden from a screen reader, which has both in the title's name.
  function standing(task, status) {
    const tag = tagOf(task);
    const then = status ? " ·" : null; // stays on the line of what it follows
    return [el("span", { class: "task-where", "aria-hidden": "true" }, `Task ${task.id}`, tag ? " · " : then,
      tag ? el("span", { class: "task-tag" }, el("span", { class: "task-project", title: tag, text: tag }), then) : null), status ? ` ${status}` : null];
  }

  // A task's title, which opens its page and marks its row.
  function opener(task, title) {
    const open = keyedTo(task, "open", button(task.title, () => {
      selected = task.id;
      save({ selected });
      send("openTask", { id: task.id });
      render();
    }, { kind: "link", title }));
    open.setAttribute("aria-label", [task.title, `task ${task.id}`, tagOf(task)].filter(Boolean).join(", "));
    if (task.id === selected) open.setAttribute("aria-current", "true");
    return open;
  }

  function taskButtons(task) {
    const buttons = [];
    if (task.attach) buttons.push(keyedTo(task, "attach", button("Attach", () => send("attach", { id: task.id }),
      { kind: task.waiting ? "" : "secondary", icon: "terminal", title: `Attach to task #${task.id} in a terminal` })));
    const next = nextStep(task);
    if (next) buttons.push(keyedTo(task, `act-${next.name}`, button(next.label, () => send("act", { id: task.id, action: next.name }))));
    if (taskItems(task).length) {
      const name = `More for task #${task.id}`;
      const more = keyedTo(task, "more", button(name, (event) => openMenu(event.currentTarget, () => taskItems(taskOf(task.id)), `Task #${task.id}`),
                                                { kind: "icon", icon: "ellipsis" }));
      more.setAttribute("aria-haspopup", "menu");
      buttons.push(more);
    }
    return buttons;
  }

  function row(task) {
    const tone = task.icon.rail;
    const buttons = taskButtons(task);
    // A screen reader may read the tooltip after the title's name, which has the project wherever the row shows it.
    const facts = [tagOf(task) ? "" : task.project, task.kind, task.issue ? `issue #${task.issue}` : ""].filter(Boolean).join(", ");
    return el("li", { class: "task-row", "data-tone": tone, "data-selected": task.id === selected },
      icon(task.icon.id), opener(task, facts), el("span", { class: "when", title: fullTime(task.updated), text: relTime(task.updated) }),
      el("div", { class: "task-line" }, el("span", { class: "task-status" }, standing(task, task.status)),
        buttons.length ? el("span", { class: "task-actions" }, buttons) : null),
      task.said ? keyedTo(task, "said", el("pre", { class: "said", tabindex: "0", role: "group", "aria-label": `What task #${task.id} said`, text: task.said })) : null);
  }

  // The questions in `box` that show: a hidden one has no scroll to keep or set.
  const shownSaid = (box) => [...box.querySelectorAll(".said")].filter((said) => !said.closest("[hidden]"));
  const keepPlaces = (box) => shownSaid(box).forEach((said) => read.set(said.dataset.key, { text: said.textContent, top: said.scrollTop }));
  // A place belongs to one question: once that changes or goes, the same words asked again are a new one.
  function forgetPlaces() {
    const drawn = new Map([...root.querySelectorAll(".said")].map((said) => [said.dataset.key, said.textContent]));
    for (const [key, place] of read) if (drawn.get(key) !== place.text) read.delete(key);
  }
  // What a session asks comes last: show the end of it, unless it was being read.
  const placeSaid = (box) => shownSaid(box).forEach((said) => {
    said.scrollTop = read.get(said.dataset.key)?.top ?? said.scrollHeight;
  });

  const EMPTY = {
    needs: "Nothing waits on you.",
    working: "No session is working.",
    queued: "Nothing is queued.",
  };

  // Rows in one list, or in one for each project where they are of several.
  function grouped(list) {
    const names = inOrder(list.map((task) => task.project));
    if (!several() || names.length < 2) return el("ul", { class: "tasks" }, list.map(row));
    return names.map((name) => {
      const own = list.filter((task) => task.project === name);
      return el("div", { class: "task-group" }, el("div", { class: "group-line", "data-colour": colours.get(name), "aria-hidden": "true" }),
        el("h3", { class: "group-head" }, el("span", { class: "group-name", text: name }), el("span", { class: "count", text: String(own.length) })),
        el("ul", { class: "tasks" }, own.map(row)));
    });
  }

  function tasks(m) {
    if (m.deck.status !== "running") return [];
    return m.sections.filter((s) => s.id !== "done").map((s) => {
      // An empty section stays, closed, so the order of the sidebar never shifts.
      if (!s.tasks.length) return section(s.id, s.label, { count: 0, open: false, body: [el("p", { class: "empty", text: EMPTY[s.id] })] });
      return section(s.id, s.label, { count: s.tasks.length, tone: s.id === "needs" ? "ask" : null, onClose: keepPlaces, onOpen: placeSaid,
                                      // What waits on a person is never moved below another project's work.
                                      body: [s.id === "needs" ? el("ul", { class: "tasks" }, s.tasks.map(row)) : grouped(s.tasks)] });
    });
  }

  function done(m) {
    const finished = (m.sections.find((s) => s.id === "done") || { tasks: [] }).tasks;
    if (m.deck.status !== "running" || !finished.length) return null;
    const search = el("input", { class: "input", type: "search", id: "done-search", placeholder: "Search finished tasks",
                                 "aria-label": "Search finished tasks", value: query, autocomplete: "off" });
    const list = el("ul", { class: "done-list", "aria-live": "polite" });
    const draw = () => {
      const q = query.trim().toLowerCase();
      const id = /^task #?(\d+)$/.exec(q)?.[1]; // as a row names it
      const hits = finished.filter((t) => !q || String(t.id) === id || `#${t.id} ${t.title} ${t.project} ${t.stateLabel}`.toLowerCase().includes(q));
      list.replaceChildren(...hits.slice(0, doneShown).map((t) => {
        const open = opener(t, `${t.stateLabel}: ${t.title}`);
        return el("li", { class: "done-row", "data-selected": t.id === selected, "data-tone": t.icon.rail === "done" && t.state === "merged" ? "good" : "done" },
          el("span", { class: `codicon codicon-${t.icon.id.replace(/~.*/, "")}`, title: t.stateLabel, "aria-label": t.stateLabel, role: "img" }),
          open, el("span", { class: "when", title: fullTime(t.updated), text: relTime(t.updated) }),
          // Its icon has its state: only what that does not say follows, such as the parent a merge left open and why.
          el("span", { class: "done-note" }, standing(t, t.status !== t.stateLabel ? t.status : "")));
      }));
      if (!hits.length) list.append(el("li", { class: "empty", text: `No finished task matches "${query.trim()}".` }));
      if (hits.length > doneShown) {
        list.append(el("li", { class: "more-row" }, button(`Show ${Math.min(DONE_PAGE, hits.length - doneShown)} more of ${hits.length - doneShown}`, () => {
          doneShown += DONE_PAGE;
          draw();
        }, { kind: "link" })));
      }
    };
    search.addEventListener("input", () => {
      query = search.value;
      doneShown = DONE_PAGE;
      save({ query });
      draw();
    });
    draw();
    return section("done", "Done", { count: finished.length, open: false, body: [el("div", { class: "search" }, icon("search"), search), list] });
  }

  function others(deck) {
    if (deck.status !== "running" || !deck.others.length) return null;
    return section("others", "Other agent sessions", { count: deck.others.length, open: false, body: [
      el("p", { class: "muted", text: "Agent sessions the deck did not start." }),
      el("ul", { class: "others" }, deck.others.map((o) => el("li", { class: "other", title: o.cwd },
        icon("terminal"), el("span", { text: o.name }),
        el("span", { class: "other-facts", text: [o.state, o.kind, o.folder].filter(Boolean).join(", ") })))),
    ] });
  }

  function render() {
    if (!model) return;
    // Read before the render takes the box off the page, which forgets where it was scrolled.
    const was = noted, at = was ? was.scrollTop : 0;
    keepPlaces(root);
    if (selected && !taskOf(selected)) {
      selected = null;
      save({ selected });
    }
    colours = projectColours(model);
    keepFocus(root, () => {
      const m = model;
      const urgent = setupUrgent(m.deck);
      if (!content.isConnected) root.replaceChildren(content, footer);
      content.replaceChildren(...[deckStrip(m.deck), urgent ? setup(m.deck) : null, ...tasks(m), done(m), others(m.deck),
                                  urgent ? null : setup(m.deck)].filter(Boolean));
      footer.replaceChildren(...[limits(m.deck), controls(m)].filter(Boolean));
      root.setAttribute("aria-busy", "false");
    }, { panes: ".content, .footer", otherwise: doneHeading });
    forgetPlaces();
    // An open menu offers what applied when it opened, under a button that shows. Otherwise it is closed, onto that
    // button or what stands for it.
    if (opened?.node.isConnected) {
      const under = root.querySelector(`[data-key="${CSS.escape(opened.anchor.dataset.key)}"]`);
      if (!under || under.closest("[hidden]") || opened.names !== names(opened.items())) {
        closeMenu(false);
        successor(root, opened.anchor, doneHeading)?.focus();
      }
    }
    // The notes' box is new each time: the same notes stay where they were being read.
    if (was && noted && noted.textContent === was.textContent) noted.scrollTop = at;
    placeSaid(root);
  }

  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (message.command === "state" && message.model) {
      model = message.model;
      save({ model });
      render();
    }
  });
  render();
  send("ready");
})();
