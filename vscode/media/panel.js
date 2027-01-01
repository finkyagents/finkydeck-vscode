// A deck task's page inside its webview. Everything from the deck is set as text (textContent, or
// <pre>), never as HTML. Every button sends a message the extension checks (model.pageMessage); this
// script never names the task it acts on, and never reaches the deck or the worktree itself.
"use strict";

(function () {
  const { vscode, el, icon, menu, closeMenu } = window.DeckUI;
  const root = /** @type {HTMLElement} */ (document.getElementById("page"));
  let shown = null; // the last page the extension sent: { task, tabs, actions, pr, worktree }
  let active = (vscode.getState() || {}).tab || "";
  let files = null; // the Changes tab's answer, or { error }
  let log = null; // the Session output tab's answer
  let ticketDraft = (vscode.getState() || {}).ticket;
  let ticketBusy = false;
  let ticketNote = { text: "", error: false };
  let detailsOpen = Boolean((vscode.getState() || {}).details);
  let problem = "";
  let drawn; // what the last render stands for, handed back with a tick (panel.js)
  let awaited = ""; // the changed file the keyboard was on, while the list is read again
  const TONES = { good: "good", warn: "ask", bad: "bad", active: "run", neutral: "idle" };
  const CLASSES = { "": "btn", secondary: "btn secondary", link: "link-btn", quiet: "btn quiet" };

  // Each request for the changes is numbered: their replies can arrive after a later one was asked for. The number
  // is saved, because a page that was hidden is made again and may still get a reply meant for the one before.
  let asked = Number((vscode.getState() || {}).asked) || 0;
  function send(command, extra) {
    const numbered = {};
    if (command === "changes") {
      numbered.request = ++asked;
      save();
    }
    vscode.postMessage({ command, ...extra, ...numbered });
  }
  // Its id says what it does, so that the page, drawn again, finds the button the keyboard was on. An id
  // holds no space, and each one is escaped rather than replaced, so that two file names never share an id.
  const escaped = (text) => text.replace(/[%\s]/g, (c) => `%${c.charCodeAt(0).toString(16)};`);
  // One that only takes the owner somewhere else is a link to a screen reader, and listed among the page's links.
  const PLACES = new Set(["openPullRequest", "openTicketTask"]);
  const button = (label, command, extra, kind, glyph) =>
    el("button", { type: "button", role: PLACES.has(command) ? "link" : null, id: `do-${command}-${escaped(JSON.stringify([label, extra || {}]))}`,
                   class: CLASSES[kind || ""] || "btn", on: { click: () => send(command, extra) } }, glyph ? icon(glyph) : null, label);
  const when = (seconds) => (seconds ? new Date(seconds * 1000).toLocaleString() : "");

  // The session the Session output tab shows, as the extension keys it (model.logSession).
  const session = () => (shown && typeof shown.task.session_id === "string" && shown.task.session_id) || "";

  function save() {
    vscode.setState({ tab: active, ticket: ticketDraft, details: detailsOpen, asked });
  }

  function header(page) {
    const { task } = page;
    const tone = TONES[/^[a-z]+$/.test(task.tone || "") ? task.tone : "neutral"] || "idle";
    // Where the task led is a link among its facts, so that going there never looks like a decision on it.
    const links = [
      page.pr ? button(page.prLabel, "openPullRequest", {}, "link", "git-pull-request") : null,
      ...page.pulls.map((linked) => button(linked.label, "openPullRequest", { url: linked.url }, "link", "git-pull-request")),
      page.ticketsTask ? button(`Tickets task #${page.ticketsTask}`, "openTicketTask", { id: page.ticketsTask }, "link", "go-to-file") : null,
    ];
    const facts = [task.project, task.kind_label, task.branch, task.issue ? `issue #${task.issue}` : "", task.updated ? `updated ${when(task.updated)}` : ""]
      .filter(Boolean).map((fact) => el("span", {}, fact));
    return el("header", { class: "head card", "data-tone": tone },
      el("p", { class: "number" }, `Task #${task.id}`),
      el("h1", {}, task.title),
      el("p", { class: "status", "data-tone": tone, role: "status" }, el("span", { class: "dot", "aria-hidden": "true" }), task.status),
      el("p", { class: "facts" }, facts, links),
      noteList(notes(task).other),
      problem ? el("p", { class: "callout error", role: "alert" }, problem) : null);
  }

  // The one row of decisions, above whichever tab is shown: what the task needs now, and More for the rest.
  const request = (action) => (action.name === "attach" ? ["attach", {}] : ["act", { action: action.name }]);
  function decisions(page) {
    const direct = page.actions.filter((a) => a.direct)
      .map((a) => button(a.label, ...request(a), a.primary ? "" : "secondary", a.name === "attach" ? "terminal" : ""));
    const more = el("button", { type: "button", id: "more", class: "btn quiet", "aria-haspopup": "menu", "aria-expanded": "false",
                                on: { click: () => openMore(page) } }, "More", icon("chevron-down"));
    return el("div", { id: "decisions", class: "decisions", role: "group", "aria-label": "Actions" }, direct, more);
  }

  // Each choice has an id, as a button has, so that the page, drawn again, finds the one the keyboard was on.
  function moreItems(page) {
    const item = (name, label, glyph, command, extra) => ({ id: `more-${name}`, label, icon: glyph, run: () => send(command, extra) });
    const rest = page.actions.filter((a) => !a.direct).map((a) => item(a.name, a.label, a.name === "attach" ? "terminal" : "", ...request(a)));
    const last = rest.filter((choice) => choice.id === "more-reject"); // never the choice the menu opens on
    return [
      ...rest.filter((choice) => !last.includes(choice)),
      ...(page.worktree ? [item("worktree", "Open worktree in new window…", "folder-opened", "openWorktree")] : []),
      item("refresh", "Refresh", "refresh", "refresh"),
      ...(last.length ? [{ separator: true }, ...last] : []),
    ];
  }

  function openMore(page) {
    menu(/** @type {HTMLElement} */ (document.getElementById("more")), moreItems(page), "More actions");
  }

  // What else the deck knows about the task, one plain line each (web.notes). `run` holds those the deck says only
  // record how its rounds ran (web.run_notes). Any other line, such as an error, a warning or what a merge moved on,
  // is in `other`, which the header shows; so is every line of a deck that does not tell them apart.
  function notes(task) {
    const lines = Array.isArray(task.notes) ? task.notes.filter((n) => typeof n === "string" && n) : [];
    const routine = new Set(Array.isArray(task.run_notes) ? task.run_notes : []);
    return { run: lines.filter((line) => routine.has(line)), other: lines.filter((line) => !routine.has(line)) };
  }

  const noteList = (lines) => (lines.length ? el("ul", { class: "notes" }, lines.map((line) => el("li", {}, line))) : null);

  // The routine notes, folded away after what the owner came to read.
  function runDetails(task) {
    const { run } = notes(task);
    if (!run.length) return null;
    const details = el("details", { id: "run-details", class: "run-details", open: detailsOpen },
      el("summary", { id: "run-details-summary" }, "Run details"), noteList(run));
    details.addEventListener("toggle", () => { detailsOpen = details.open; save(); });
    return details;
  }

  function pre(text, extra) {
    const props = extra || {};
    return el("pre", { ...props, class: `text${props.class ? " " + props.class : ""}` }, text || "");
  }

  // The tickets a research session handed back with its report (tasks.proposed), each with a tick for the owner's choice.
  // Nothing for a task that was asked for none, or an older deck.
  function proposedTickets(list) {
    if (!list) return [];
    const head = el("h3", {}, "Proposed tickets");
    if (list.problem) return [head, el("p", { class: "note" }, `The research handed back no list of tickets: ${list.problem}.`)];
    if (!list.items.length) return [head, el("p", { class: "note" }, "The research says that it supports no ticket.")];
    return [head, el("p", { class: "note" }, "Untick what you do not want. Your choice is kept with the task and creates no issue."),
      el("ul", { class: "findings proposals" }, list.items.map((item, index) => proposal(list.round, item, index)))];
  }

  function proposal(round, item, index) {
    const id = `proposal-${round}-${index}`;
    const box = el("input", { type: "checkbox", id, "aria-describedby": `${id}-facts`, on: { change: () => {
      item.ticked = box.checked; // drawn again before the deck answers, the page still shows the choice
      send("proposal", { round, index, ticked: box.checked, render: drawn });
    } } });
    box.checked = item.ticked;
    const facts = [`Size ${item.size}`, item.needs_owner ? "Needs the owner" : "", item.security_review ? "Needs a security review" : ""].filter(Boolean).join(" \u00b7 ");
    const lines = (values) => el("ul", {}, values.map((value) => el("li", {}, value)));
    const rows = [["Why", item.why], ["Change", item.change], ["Acceptance", lines(item.acceptance)],
      item.files.length ? ["Touches", lines(item.files)] : null,
      item.blocked_by.length ? ["Blocked by", item.blocked_by.map((name) => (typeof name === "number" ? `#${name}` : name)).join("; ")] : null];
    return el("li", {}, el("label", { class: "pick", for: id }, box, el("span", {}, item.title)), el("p", { class: "meta", id: `${id}-facts` }, facts),
      el("dl", { class: "details" }, rows.filter((row) => row !== null).map(([label, value]) => el("div", {}, el("dt", {}, label), el("dd", {}, value)))));
  }

  const PANELS = {
    question(task, page) {
      const asking = task.waiting && task.asked;
      const agent = (task.agents && task.agents.worker) || "The agent";
      return [
        el("h2", {}, asking ? (/permission/i.test(task.status) ? `${agent} needs a permission approved` : `${agent} is asking`) : `${agent}'s last message`),
        pre(asking ? task.asked : task.last, { class: "said" }),
        page.actions.some((a) => a.name === "attach")
          ? el("p", { class: "note" }, `Answer in the session: ${(task.attach || []).join(" ")}`)
          : el("p", { class: "note" }, "The deck never writes to a session; answer it in its terminal."),
      ];
    },
    report(task) {
      const proposed = proposedTickets(task.proposals);
      if (!task.report) return proposed;
      const made = (task.tickets || []).map((t) => el("li", {}, `${t.url} → `, button(`Open task #${t.task}`, "openTicketTask", { id: Number(t.task) }, "link")));
      const input = el("input", { id: "ticket-title", class: "input", maxlength: 120, autocomplete: "off", "aria-describedby": "ticket-note" });
      input.value = typeof ticketDraft === "string" ? ticketDraft : task.title;
      input.addEventListener("input", () => { ticketDraft = input.value; save(); });
      const submit = el("button", { type: "submit", id: "ticket-submit", class: "btn", disabled: ticketBusy }, ticketBusy ? "Creating…" : "Create ticket and queue development");
      const form = el("form", { class: "ticket", novalidate: true },
        el("label", { for: "ticket-title" }, "Open a GitHub issue from this report and queue its development"),
        el("div", { class: "row" }, input, submit),
        el("p", { id: "ticket-note", class: ticketNote.error ? "field-error" : "note", role: ticketNote.error ? "alert" : "status" }, ticketNote.text));
      form.addEventListener("submit", (event) => {
        event.preventDefault();
        if (ticketBusy) return;
        ticketBusy = true;
        ticketNote = { text: "", error: false };
        send("ticket", { title: input.value });
        render();
      });
      return [
        el("div", { class: "bar" }, el("h2", {}, "Report"), button("Copy report", "copyReport", {}, "secondary")),
        pre(task.report, { class: "report" }),
        proposed,
        el("h3", {}, "Ticket"),
        made.length ? el("ul", { class: "tickets" }, made) : null,
        form,
      ];
    },
    findings(task, page) {
      const review = task.review;
      // The verdict names the agent that gave it; a round whose review has not come names the one it runs on.
      const reviewer = (task.agents && task.agents.reviewer) || "The reviewer";
      const verdict = (task.agents && task.agents.reviewed_by) || "The reviewer";
      const items = (task.findings || []).map((f, index) => {
        // Only a place inside the worktree is a link; anything else the reviewer named stays text.
        const place = (page.places || [])[index];
        const where = place ? `${place.path}:${place.line}` : f.file ? `${f.file}${f.line ? ":" + f.line : ""}` : "";
        return el("li", {},
          el("p", { class: "meta" }, el("span", { class: `severity severity-${/^[a-z]+$/.test(f.severity) ? f.severity : "note"}` }, f.severity),
            where ? " · " : "", place ? button(where, "openFinding", { index }, "link")
              : where ? el("span", { title: "Not inside the worktree, so it does not open here" }, where) : null),
          el("h3", {}, f.claim), el("p", {}, f.why_it_matters), f.fix ? el("p", {}, el("strong", {}, "Fix "), f.fix) : null);
      });
      return [
        // The deck names the agent whose findings these are, which may not be the one the saved verdict came from.
        el("h2", {}, task.findings_by ? `${task.findings_by} findings` : "Findings"),
        review ? el("p", {}, el("strong", {}, `${verdict} ${review.verdict}`), `, round ${review.round}: `, review.summary) : null,
        items.length ? el("ol", { class: "findings" }, items) : el("p", { class: "note" }, review ? "No findings." : `${reviewer} has not reviewed this round yet.`),
        items.length ? el("p", { class: "note" }, "A file:line opens the worktree's copy read-only, as the deck reads it.") : null,
      ];
    },
    changes() {
      const out = [el("div", { class: "bar" }, el("h2", {}, "Changes"), button("Refresh", "changes", { fresh: true }, "secondary"))];
      if (!files) return [...out, el("p", { class: "note" }, "Reading the changes…")];
      if (files.error) return [...out, el("p", { class: "callout error", role: "alert" }, files.error)];
      const { answer, items } = files;
      out.push(el("p", { class: "note" }, `Against base ${String(answer.base || "").slice(0, 12)}. ` +
        "A file opens VS Code's diff, read-only: the base commit and the worktree, both read by the deck."));
      if (!items.length) return [...out, el("p", {}, "Nothing changed yet.")];
      out.push(el("ul", { class: "files" }, items.map((item) => el("li", {},
        el("span", { class: `change change-${item.status.replace(/[^a-z]/g, "")}` }, icon(item.icon.id), item.status),
        item.text ? button(item.path, "openChange", { path: item.path }, "link") : el("span", { class: "path" }, item.path),
        el("span", { class: "meta" }, [item.old_path ? `from ${item.old_path}` : "", item.counts].filter(Boolean).join(" \u00b7 "))))));
      return out;
    },
    tests(task) {
      const t = task.tests;
      return [
        el("h2", {}, "Tests"),
        el("p", {}, el("strong", {}, t.passed ? "Passed" : "Failed"), `, round ${t.round}` + (t.seconds !== undefined ? `, ${t.seconds} s` : "")),
        t.command ? el("p", {}, el("code", {}, t.command), ` exit code ${t.code}`) : null,
        t.output !== undefined ? pre(t.output, { id: "output", class: "output" }) : el("p", { class: "note" }, "The deck kept no output of this run."),
      ];
    },
    session() {
      const out = [el("div", { class: "bar" }, el("h2", {}, "Session output"), button("Reload", "log", { fresh: true }, "secondary"))];
      if (!log || log.loading) return [...out, el("p", { class: "note" }, "Reading the session log…")];
      if (log.error) return [...out, el("p", { class: "callout error", role: "alert" }, log.error)];
      if (log.cut) out.push(el("p", { class: "note" }, `The first ${log.cut.toLocaleString()} characters are left out.`));
      if (!String(log.text || "").trim()) return [...out, el("p", { class: "note" }, "This turn has written no output yet.")];
      return [...out, pre(log.text, { id: "output", class: "output" })];
    },
    // What each session and review asked for and was seen to run on, newest first, in the deck's words (attempts.view).
    attempts(task) {
      const items = (task.attempts || []).map((a) => el("li", {},
        el("h3", {}, a.title), el("p", { class: "meta" }, when(a.at)),
        el("dl", { class: "details" }, (Array.isArray(a.facts) ? a.facts : []).filter(Array.isArray)
          .map(([label, text]) => el("div", {}, el("dt", {}, label), el("dd", {}, text))))));
      return [
        el("h2", {}, "Attempts"),
        el("p", { class: "note" }, "Requested is what the deck asked the agent for. Observed is what the agent's own records show it ran on, or unknown when they do not say."),
        el("ol", { class: "findings" }, items),
      ];
    },
    brief(task) {
      const answers = (task.answers || []).map((a) => el("li", {}, el("p", { class: "meta" }, when(a.at)), pre(a.text)));
      return [
        el("h2", {}, "Brief"),
        pre(task.prompt, { class: "brief" }),
        task.issue ? el("p", { class: "meta" }, `GitHub issue #${task.issue}`) : null,
        el("h3", {}, "Your answers"),
        answers.length ? el("ul", { class: "answers" }, answers) : el("p", { class: "note" }, "None yet."),
      ];
    },
  };

  // The tabs the page shows: only those with a panel of their own here, so a name such as "constructor"
  // never reaches what every object inherits. Drawing, stepping and loading all go by this one list.
  const known = (page) => page.tabs.filter((t) => Object.hasOwn(PANELS, t.key));

  // The tab opens what it shows on demand: the changes run git in the deck, the log runs claude logs.
  function wanted(tab) {
    if (tab === "changes" && !files) send("changes");
    if (tab === "session" && !log) send("log");
  }

  function choose(tab, focus) {
    active = tab;
    save();
    wanted(tab);
    render();
    if (focus) /** @type {HTMLElement} */ (document.getElementById(`tab-${tab}`)).focus();
  }

  function tabs(page) {
    const shows = known(page);
    const keys = shows.map((t) => t.key);
    const list = el("div", { class: "tabs", role: "tablist", "aria-label": "Task" }, shows.map((t) => el("button", {
      type: "button", role: "tab", id: `tab-${t.key}`, "aria-controls": `panel-${t.key}`,
      "aria-selected": t.key === active ? "true" : "false", tabindex: t.key === active ? "0" : "-1",
      on: { click: () => choose(t.key, false) },
    }, t.label)));
    list.addEventListener("keydown", (event) => {
      const at = keys.indexOf(active);
      const next = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: keys.length - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      choose(keys[(next + keys.length) % keys.length], true);
    });
    return list;
  }

  function render() {
    if (!shown) return;
    const keys = known(shown).map((t) => t.key);
    if (!keys.includes(active)) active = keys[0] || "";
    const body = Object.hasOwn(PANELS, active) ? [el("section", { class: "panel", role: "tabpanel", id: `panel-${active}`, "aria-labelledby": `tab-${active}`, tabindex: "0" },
      PANELS[active](shown.task, shown))] : [];
    const held = document.activeElement;
    const waited = awaited; // drawing over the focused tab blurs it, which forgets the file
    // The browser reports a toggle a moment after it, and this drawing may come first.
    const details = document.getElementById("run-details");
    if (details) detailsOpen = details.open;
    // An open menu belongs to the button about to go, and may offer what the deck no longer allows. It opens again
    // with what is allowed now if the choice the keyboard is on is still there, so that Enter never means another.
    const inMenu = Boolean(held && held.id && held.id.startsWith("more-"));
    const kept = inMenu && moreItems(shown).some((item) => item.id === held.id);
    closeMenu(false);
    root.replaceChildren(...[header(shown), tabs(shown), decisions(shown), ...body, runDetails(shown.task)].filter(Boolean));
    root.setAttribute("aria-busy", "false");
    awaited = "";
    if (kept) openMore(shown);
    if (held && held.id) refocus(inMenu && !kept ? { id: "more" } : held, waited);
  }

  // Puts the keyboard back on the control it was on, or on the shown tab when that control is gone, and
  // leaves the page scrolled where it was. In a text field the caret goes back too. A changed file that is gone
  // only while the list is read again gets the keyboard back with the list, unless it has left the tab since.
  function refocus(held, waited) {
    const onTab = held.id === `tab-${active}`;
    const back = onTab && waited ? document.getElementById(waited) : null;
    const again = back || document.getElementById(held.id);
    const target = again || document.getElementById(`tab-${active}`);
    if (!target) return;
    target.focus({ preventScroll: true });
    if (again && typeof held.selectionStart === "number") again.setSelectionRange(held.selectionStart, held.selectionEnd);
    if (!files) awaited = !again && held.id.startsWith("do-openChange-") ? held.id : onTab ? waited : "";
    if (awaited) target.addEventListener("blur", () => { awaited = ""; });
  }

  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (message.command === "render") {
      const first = !shown;
      const before = shown && shown.task;
      shown = message.page;
      drawn = message.render;
      problem = "";
      if (!first && before.updated !== shown.task.updated) {
        // The task moved: what the tabs read on demand is read again when shown.
        files = null;
      }
      if (log && log.session !== session()) log = null; // a new session has its own output
      const keys = known(shown).map((t) => t.key);
      wanted(keys.includes(active) ? active : keys[0]);
      render();
    } else if (message.command === "problem") {
      problem = String(message.text || "");
      if (shown) render();
      else root.replaceChildren(el("p", { class: "callout error", role: "alert" }, problem));
    } else if (message.command === "changes") {
      if (message.request !== asked) return; // an earlier request's answer, which the latest one's replaces
      files = message.error ? { error: String(message.error) } : { answer: message.answer, items: message.items || [] };
      render();
    } else if (message.command === "log") {
      if (!shown || message.session !== session()) return; // an answer for a session the task has left
      log = message;
      render();
    } else if (message.command === "ticketDone") {
      ticketBusy = false;
      if (message.ok) {
        ticketDraft = undefined;
        ticketNote = { text: "Ticket created; its development task is queued.", error: false };
      } else if (message.error) {
        ticketNote = { text: `The deck did not create the ticket: ${message.error}`, error: true };
      } else {
        ticketNote = { text: "", error: false };
      }
      save();
      render();
    }
  });
  send("ready");
})();
