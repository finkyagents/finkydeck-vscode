// npm test: the task page's script (media/panel.js) in node, on stand-ins for DeckUI and the page.
// Each element it draws is kept as a plain { tag, props, children } so a test can read what it shows.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const model = require("../model");
const { present } = require("./present");

const script = path.join(__dirname, "..", "media", "panel.js");

// The task page with `saved` as its webview state; show() hands it a page as the extension does.
function taskPage(/** @type {any} */ saved) {
  /** @type {any} */
  let listen = null;
  /** @type {any[]} */
  const sent = [];
  /** @type {any[]} */
  const kept = [];
  /** @type {any[]} the menu that is open, a node the page itself does not hold */
  let menus = [];
  const root = { shown: /** @type {any[]} */ ([]), replaceChildren(/** @type {any[]} */ ...nodes) { this.shown = nodes; }, setAttribute() {} };
  const el = (/** @type {string} */ tag, /** @type {any} */ props, /** @type {any[]} */ ...children) => ({
    tag, props: props || {}, children: children.flat(Infinity), /** @type {any} */ listeners: {},
    open: Boolean(props && props.open),
    addEventListener(/** @type {string} */ kind, /** @type {any} */ run) { this.listeners[kind] = run; },
    focus() { page.activeElement = { id: this.props.id, selectionStart: this.caret, selectionEnd: this.caret }; },
    /** @type {any} */ caret: undefined, setSelectionRange(/** @type {number} */ start) { this.caret = start; this.focus(); },
  });
  // The element drawn with this id, searched for as the page's document would.
  const find = (/** @type {any[]} */ nodes, /** @type {string} */ id) => {
    for (const node of nodes) {
      if (!node || typeof node !== "object") continue;
      if (node.props.id === id) return node;
      const inside = find(node.children, id);
      if (inside) return inside;
    }
    return null;
  };
  const vscode = { getState: () => saved, setState: (/** @type {any} */ state) => kept.push(state), postMessage: (/** @type {any} */ message) => sent.push(message) };
  /** @type {any} */
  const page = { getElementById: (/** @type {string} */ id) => (id === "page" ? root : find([...root.shown, ...menus], id)), activeElement: null };
  /** @type {any} */
  const context = vm.createContext({ document: page });
  // As ui.js does it: a choice closes the menu and gives the keyboard back to its button before it runs.
  const closeMenu = () => { menus = []; };
  const menu = (/** @type {any} */ anchor, /** @type {any[]} */ items, /** @type {string} */ label) => {
    const choose = (/** @type {any} */ item) => { closeMenu(); anchor.focus(); item.run(); };
    menus = [el("div", { role: "menu", "aria-label": label }, items.filter((item) => !item.separator)
      .map((item) => el("button", { id: item.id, role: "menuitem", on: { click: () => choose(item) } }, item.label)))];
    menus[0].children[0].focus();
  };
  Object.assign(context, { window: context, DeckUI: { vscode, el, icon: () => null, menu, closeMenu },
                           addEventListener: (/** @type {string} */ kind, /** @type {any} */ run) => { if (kind === "message") listen = run; } });
  vm.runInContext(fs.readFileSync(script, "utf8"), context, { filename: script });
  // The part of the page with this role.
  const drawn = (/** @type {string} */ role) => present(root.shown.find((node) => node.props.role === role), `the page's ${role}`);
  return {
    sent, kept, root,
    find: (/** @type {string} */ id) => find([...root.shown, ...menus], id),
    row: () => drawn("group"),
    menu: () => (menus.length ? menus[0].children.map((/** @type {any} */ item) => item.children[0]) : null),
    focused: () => page.activeElement && page.activeElement.id,
    show: (/** @type {any} */ page, /** @type {number=} */ render) => listen({ data: { command: "render", page, render } }),
    // A reply to the last time the page asked for the changes, unless the answer names an earlier one.
    changes: (/** @type {any} */ answer) => listen({ data: { command: "changes",
      request: sent.filter((message) => message.command === "changes").at(-1)?.request, ...answer } }),
    log: (/** @type {any} */ answer) => listen({ data: { command: "log", ...answer } }),
    panel: () => drawn("tabpanel"),
    tablist: () => drawn("tablist"),
    key: (/** @type {string} */ key) => drawn("tablist").listeners.keydown({ key, preventDefault() {} }),
  };
}

const page = (/** @type {any[]} */ tabs) => ({ ...model.taskPage({ id: 7, state: "done", title: "A task", status: "Done", prompt: "Do it." }), tabs });
const brief = { key: "brief", label: "Brief and your answers" };

test("a tab the task page has no panel for, though the extension sent it, shows the first tab", () => {
  const view = taskPage({ tab: "constructor" });
  view.show(page([brief, { key: "constructor", label: "Constructor" }]));
  assert.equal(view.panel().props.id, "panel-brief");
  assert.ok(view.panel().children.some((node) => node.tag === "h2" && node.children[0] === "Brief"), "the brief is drawn");
});

test("a first tab the task page has no panel for gives way to the first tab it has one for", () => {
  const view = taskPage(undefined);
  view.show(page([{ key: "toString", label: "To string" }, brief]));
  assert.equal(view.panel().props.id, "panel-brief");
});

test("a tab the page has a panel for, kept from before, is still the one shown", () => {
  const view = taskPage({ tab: "report" });
  view.show(model.taskPage({ id: 7, state: "done", title: "A task", status: "Done", report: "All done.", prompt: "Do it." }));
  assert.equal(view.panel().props.id, "panel-report");
});

test("an arrow key steps over a tab the page has no panel for, which gets no tab of its own", () => {
  const view = taskPage({ tab: "report" });
  const done = model.taskPage({ id: 7, state: "done", title: "A task", status: "Done", report: "All done.", prompt: "Do it." });
  view.show({ ...done, tabs: [{ key: "report", label: "Report" }, { key: "constructor", label: "Constructor" }, brief] });
  assert.deepEqual(view.tablist().children.map((/** @type {any} */ node) => node.props.id), ["tab-report", "tab-brief"]);
  view.key("ArrowRight");
  assert.equal(view.panel().props.id, "panel-brief");
  view.key("ArrowLeft");
  assert.equal(view.panel().props.id, "panel-report");
});

test("a tab the page falls back to asks for what it shows", () => {
  const view = taskPage(undefined);
  view.show(page([{ key: "toString", label: "To string" }, { key: "changes", label: "Changes" }, brief]));
  assert.equal(view.panel().props.id, "panel-changes");
  assert.ok(view.sent.some((message) => message.command === "changes"), "the changes are asked for");
});

test("a session with no output yet says so in place of a blank page", () => {
  const view = taskPage({ tab: "session" });
  view.show(model.taskPage({ id: 7, state: "working", title: "A task", status: "Working", session_id: "s1", prompt: "Do it." }));
  const shown = () => view.panel().children.filter((node) => node && ["p", "pre"].includes(node.tag)).map((node) => node.children[0]);
  view.log({ session: "s1", text: "\n", cut: 0 });
  assert.deepEqual(shown(), ["This turn has written no output yet."]);
  view.log({ session: "s1", text: "● Reading a.py", cut: 0 });
  assert.deepEqual(shown(), ["● Reading a.py"]);
});

test("the Attempts tab lists each attempt with its facts, and passes over a fact it cannot read", () => {
  const view = taskPage({ tab: "attempts" });
  view.show(model.taskPage({ id: 7, state: "ready", title: "A task", status: "Ready", prompt: "Do it.", attempts: [
    { title: "Review, round 1, Codex", at: 0, facts: [["Requested", "gpt-6.2-sol at high effort"], ["Observed", "unknown"], "odd"] }] }));
  const [item] = view.panel().children.find((node) => node && node.tag === "ol").children;
  assert.equal(item.children[0].children[0], "Review, round 1, Codex");
  const facts = item.children.find((node) => node && node.tag === "dl").children;
  assert.deepEqual(facts.map((/** @type {any} */ row) => row.children.map((/** @type {any} */ cell) => cell.children[0])),
                   [["Requested", "gpt-6.2-sol at high effort"], ["Observed", "unknown"]]);
});

// Every text a drawn node holds, in the order the page shows it.
const words = (/** @type {any} */ node) => (node && typeof node === "object" ? node.children.map(words).join(" ") : String(node || ""));
// The button drawn with this label, in the order the page shows them.
const buttons = (/** @type {any} */ node, /** @type {string} */ label) => (!node || typeof node !== "object" ? []
  : [...(node.tag === "button" && words(node).trim() === label ? [node] : []), ...node.children.flatMap((/** @type {any} */ child) => buttons(child, label))]);
const RUN = ["Lines against the base after round 1: +5/\u22120 src", "Recorded tokens: opus 9 in, 1 out"];
const SAID = "You sent it back: <b>Add a test.</b>";
const asking = (/** @type {any} */ more = {}) => model.taskPage({ id: 7, state: "working", title: "A task", status: "Claude needs your answer", waiting: true,
  asked: "Which one?", prompt: "Do it.", attachable: true, session_id: "5292589e", notes: [RUN[0], SAID, RUN[1]], run_notes: RUN, ...more });
const ready = (/** @type {any} */ more = {}) => model.taskPage({ id: 7, state: "ready", title: "A task", status: "Ready", report: "All done.", prompt: "Do it.",
  worktree: "/tmp/t7", review: { verdict: "APPROVED", round: 1, summary: "Fine." }, tests: { passed: true, round: 1 },
  findings: [{ severity: "note", file: "a.ts", line: 3, claim: "One" }, { severity: "note", file: "b.ts", line: 4, claim: "Two" }],
  notes: RUN, run_notes: RUN, actions: ["accept", "revise"], ...more });

test("the question comes before the notes on the run, which wait in a closed Run details", () => {
  const view = taskPage(undefined);
  view.show(asking());
  assert.deepEqual(view.root.shown.map((node) => node.props.id || node.tag), ["header", "div", "decisions", "panel-question", "run-details"]);
  const details = view.find("run-details");
  assert.deepEqual([details.tag, details.open, details.children[0].tag, words(details.children[0])], ["details", false, "summary", "Run details"]);
  assert.deepEqual(details.children[1].children.map(words), RUN);
});

test("a note that is not on the run stays in the header, as text", () => {
  const view = taskPage(undefined);
  view.show(asking());
  const [header] = view.root.shown;
  assert.ok(words(header).includes(SAID));
  assert.ok(!RUN.some((note) => words(header).includes(note)));
});

test("a task with no notes on its run has no Run details, and an older deck's notes all stay in the header", () => {
  const view = taskPage(undefined);
  for (const run_notes of [[], undefined, "odd"]) {
    view.show(asking({ run_notes }));
    assert.equal(view.find("run-details"), null);
    assert.ok([...RUN, SAID].every((note) => words(view.root.shown[0]).includes(note)));
  }
});

test("a ready task shows its report, and the way to its review and tests, before Run details", () => {
  const view = taskPage(undefined);
  view.show(ready());
  assert.deepEqual(view.root.shown.map((node) => node.props.id || node.tag), ["header", "div", "decisions", "panel-report", "run-details"]);
  assert.deepEqual(view.tablist().children.map((/** @type {any} */ tab) => tab.props.id), ["tab-report", "tab-findings", "tab-changes", "tab-tests", "tab-brief"]);
});

test("Run details stays open across updates and when the page is made again", () => {
  const view = taskPage(undefined);
  view.show(ready());
  view.find("run-details").open = true; // the browser opens it, and tells the page a moment later
  const { toggle } = view.find("run-details").listeners;
  view.show(ready({ updated: 2 }));
  assert.equal(view.find("run-details").open, true);
  toggle();
  assert.equal(view.kept.at(-1).details, true);
  const again = taskPage(view.kept.at(-1));
  again.show(ready());
  assert.equal(again.find("run-details").open, true);
  again.find("run-details").open = false;
  again.show(ready({ updated: 3 }));
  assert.equal(again.find("run-details").open, false);
});

test("an update keeps the tab, the ticket's draft and where the owner types in it", () => {
  const view = taskPage({ tab: "report", ticket: "My title" });
  view.show(ready());
  view.find("ticket-title").caret = 2;
  view.find("ticket-title").focus();
  view.show(ready({ updated: 2 }));
  assert.equal(view.panel().props.id, "panel-report");
  assert.deepEqual([view.find("ticket-title").value, view.find("ticket-title").caret, view.focused()], ["My title", 2, "ticket-title"]);
});

test("an update keeps the keyboard on the control it was on", () => {
  const view = taskPage({ tab: "findings" });
  view.show(ready());
  view.find("run-details").children[0].focus();
  view.show(ready({ updated: 2 }));
  assert.equal(view.focused(), "run-details-summary");
  for (const label of ["a.ts:3", "b.ts:4", "Send back"]) {
    const [control] = buttons({ tag: "", children: view.root.shown }, label);
    control.focus();
    const id = view.focused();
    assert.ok(id, `${label} can be found again`);
    view.show(ready({ updated: 3 }));
    assert.equal(view.focused(), id);
    assert.equal(words(view.find(id)).trim(), label);
  }
});

// The labels on the row of decisions, the menu's button last, and those of them drawn as the one to press.
const row = (/** @type {any} */ view) => view.row().children.map((/** @type {any} */ node) => words(node).trim());
const emphasized = (/** @type {any} */ view) => view.row().children.filter((/** @type {any} */ node) => node.props.class === "btn").map((/** @type {any} */ node) => words(node).trim());
const PR = "https://github.com/acme/app/pull/88";
// The messages one press of `control` sends.
function press(/** @type {any} */ view, /** @type {any} */ control) {
  const before = view.sent.length;
  control.props.on.click();
  return view.sent.slice(before).map((/** @type {any} */ message) => ({ ...message }));
}

test("ready work has one row: Accept, Send back and More, which holds the rest", () => {
  const view = taskPage(undefined);
  view.show(ready({ actions: ["accept", "revise", "reject"], attachable: true, session_id: "5292589e" }));
  assert.deepEqual([row(view), emphasized(view)], [["Accept: open pull request", "Send back", "More"], ["Accept: open pull request"]]);
  assert.equal(buttons(view.root.shown[0], "Accept: open pull request").length, 0);
  view.find("more").props.on.click();
  assert.deepEqual(view.menu(), ["Attach in terminal", "Open worktree in new window\u2026", "Refresh", "Reject, keep branch"]);
});

test("a waiting task has one Attach in terminal on every tab, and none without a session to attach to", () => {
  const view = taskPage(undefined);
  view.show(asking({ actions: ["reject"] }));
  for (const tab of ["tab-question", "tab-session", "tab-brief"]) {
    view.find(tab).props.on.click();
    assert.deepEqual([row(view), emphasized(view)], [["Attach in terminal", "More"], ["Attach in terminal"]], tab);
    assert.equal(buttons({ tag: "", children: view.root.shown }, "Attach in terminal").length, 1, tab);
  }
  assert.deepEqual(press(view, view.row().children[0]), [{ command: "attach" }]);
  for (const gone of [{ attachable: false }, { session_id: "x; rm" }]) {
    view.show(asking({ actions: ["reject"], ...gone }));
    view.find("more").props.on.click();
    assert.deepEqual([row(view), view.menu()], [["More"], ["Refresh", "Reject, keep branch"]]);
  }
});

test("each control sends one message, and a pull request's link never accepts", () => {
  const view = taskPage(undefined);
  view.show(ready({ actions: ["accept", "revise", "reject"], pr: PR, pulls: [PR.replace("88", "87")], tickets_task: 52 }));
  const [header] = view.root.shown;
  const facts = header.children.find((/** @type {any} */ node) => node && node.props.class === "facts");
  assert.deepEqual(press(view, buttons(facts, "Pull request #88")[0]), [{ command: "openPullRequest" }]);
  assert.deepEqual(press(view, buttons(facts, "Pull request #87")[0]), [{ command: "openPullRequest", url: PR.replace("88", "87") }]);
  assert.deepEqual(press(view, buttons(facts, "Tickets task #52")[0]), [{ command: "openTicketTask", id: 52 }]);
  assert.deepEqual(press(view, view.row().children[0]), [{ command: "act", action: "accept" }]);
  assert.deepEqual(press(view, view.row().children[1]), [{ command: "act", action: "revise" }]);
  assert.deepEqual(press(view, view.find("more")), []);
  assert.deepEqual(press(view, view.find("more-reject")), [{ command: "act", action: "reject" }]);
  assert.deepEqual([view.menu(), view.focused()], [null, "more"]);
  view.find("more").props.on.click();
  assert.deepEqual(press(view, view.find("more-worktree")), [{ command: "openWorktree" }]);
  view.find("more").props.on.click();
  assert.deepEqual(press(view, view.find("more-refresh")), [{ command: "refresh" }]);
});

test("the ways to a pull request and to tickets are links to a screen reader, and the actions stay buttons", () => {
  const view = taskPage({ tab: "report" });
  view.show(ready({ pr: PR, pulls: [PR.replace("88", "87")], tickets_task: 52, report: "All done.",
    tickets: [{ url: "https://github.com/acme/app/issues/9", task: 53 }] }));
  const all = { tag: "", children: view.root.shown };
  for (const label of ["Pull request #88", "Pull request #87", "Tickets task #52", "Open task #53"]) {
    assert.equal(buttons(all, label)[0].props.role, "link", label);
  }
  for (const label of ["Accept: open pull request", "Send back", "More", "Copy report"]) assert.ok(!buttons(all, label)[0].props.role, label);
});

// Every control of the states a ready or waiting task does not have: its row, then what More holds.
const STATES = [
  { name: "failed checks", task: { state: "pr_open", actions: ["fix", "merge"] }, direct: ["fix", "merge"], more: [] },
  { name: "conflict", task: { state: "pr_open", actions: ["resolve", "merge"] }, direct: ["resolve", "merge"], more: [] },
  { name: "conflict and failed checks", task: { state: "pr_open", actions: ["resolve", "fix", "merge"] }, direct: ["resolve", "fix"], more: ["merge"] },
  { name: "held", task: { state: "held", actions: ["retry", "reject"] }, direct: ["retry"], more: ["reject"] },
  { name: "answered", task: { state: "answered", actions: ["close", "reject"] }, direct: ["close"], more: ["reject"] },
  { name: "merged spec", task: { state: "merged", actions: ["cut"] }, direct: ["cut"], more: [] },
];

test("each control of the other states sends its own action, once", () => {
  for (const { name, task, direct, more } of STATES) {
    const view = taskPage(undefined);
    view.show(ready(task));
    const sends = (/** @type {string} */ action) => [{ command: "act", action }];
    assert.equal(view.row().children.length, direct.length + 1, name);
    direct.forEach((action, n) => assert.deepEqual(press(view, view.row().children[n]), sends(action), `${name}: ${action}`));
    for (const action of more) {
      view.find("more").props.on.click();
      assert.deepEqual(press(view, view.find(`more-${action}`)), sends(action), `${name}: ${action}`);
    }
  }
});

// The real menu of media/ui.js on a stand-in page: its button, where the keyboard is, and the keys it hears.
function openedMenu() {
  /** @type {any} */
  const heard = {};
  const node = () => ({ offsetWidth: 0, offsetHeight: 0, style: { setProperty() {} }, setAttribute() {}, append() {}, addEventListener() {},
                        remove() {}, focus() { document.activeElement = this; } });
  /** @type {any} */
  const document = { activeElement: null, createElement: node, createTextNode: String, body: node(),
                     addEventListener: (/** @type {string} */ kind, /** @type {any} */ run) => { heard[kind] = run; },
                     removeEventListener: (/** @type {string} */ kind) => { delete heard[kind]; } };
  const context = vm.createContext({ document, acquireVsCodeApi: () => ({}), innerWidth: 800, innerHeight: 600 });
  context.window = context;
  vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "media", "ui.js"), "utf8"), context);
  const anchor = { ...node(), isConnected: true, getBoundingClientRect: () => ({ left: 0, top: 0, bottom: 0 }) };
  context.DeckUI.menu(anchor, [{ label: "Refresh", run() {} }]);
  return { anchor, document, heard };
}

test("Tab and Shift+Tab leave a menu from its button, so the next stop is the one beside it", () => {
  for (const shiftKey of [false, true]) {
    const { anchor, document, heard } = openedMenu();
    assert.notEqual(document.activeElement, anchor);
    // The key keeps its own effect: the browser moves on from the button.
    heard.keydown({ key: "Tab", shiftKey, preventDefault: () => assert.fail("Tab is left to the browser") });
    assert.equal(document.activeElement, anchor);
    assert.equal(heard.keydown, undefined, "the menu is closed");
  }
});

test("an update keeps the open menu and the choice the keyboard is on, and closes it when that choice is gone", () => {
  const view = taskPage(undefined);
  view.show(ready({ actions: ["accept", "revise", "reject"] }));
  view.find("more").props.on.click();
  view.find("more-worktree").focus();
  view.show(ready({ actions: ["accept", "revise"], updated: 2 }));
  assert.deepEqual([view.menu(), view.focused()], [["Open worktree in new window\u2026", "Refresh"], "more-worktree"]);
  view.show(ready({ actions: ["accept", "revise"], worktree: null, updated: 3 }));
  assert.deepEqual([view.menu(), view.focused()], [null, "more"]);
});

test("an update takes away the actions the deck no longer allows, and a menu the keyboard has left", () => {
  const view = taskPage(undefined);
  view.show(ready({ actions: ["accept", "revise", "reject"] }));
  view.find("more").props.on.click();
  view.find("tab-report").focus();
  view.show(ready({ state: "merged", actions: [], pr: PR, updated: 2 }));
  assert.deepEqual([row(view), view.menu(), view.focused()], [["More"], null, "tab-report"]);
});

test("when an update takes away the control the keyboard is on, the shown tab gets it", () => {
  const view = taskPage(undefined);
  view.show(asking());
  view.find("tab-question").focus();
  view.show(ready());
  assert.equal(view.focused(), "tab-report");
});

test("the links to findings and changes still ask for the one they name", () => {
  const view = taskPage({ tab: "findings" });
  view.show(ready());
  buttons(view.panel(), "b.ts:4")[0].props.on.click();
  assert.deepEqual({ ...view.sent.at(-1) }, { command: "openFinding", index: 1 });
  view.key("ArrowRight");
  view.changes({ answer: { base: "4f2c" }, items: [{ path: "a b.ts", status: "modified", icon: { id: "diff" }, text: true }] });
  buttons(view.panel(), "a b.ts")[0].props.on.click();
  assert.deepEqual({ ...view.sent.at(-1) }, { command: "openChange", path: "a b.ts" });
  view.key("ArrowRight");
  assert.equal(view.panel().props.id, "panel-tests");
});

const listed = (/** @type {string[]} */ ...paths) => ({ answer: { base: "4f2c" },
  items: paths.map((file) => ({ path: file, status: "modified", icon: { id: "diff" }, text: true })) });
// The Changes tab with the keyboard on a.ts, after an update has taken the list away to read it again.
function reloading() {
  const view = taskPage({ tab: "changes" });
  view.show(ready());
  view.changes(listed("a.ts", "b.ts"));
  buttons(view.panel(), "b.ts")[0].focus();
  const file = view.focused();
  view.show(ready({ updated: 2 }));
  assert.equal(view.focused(), "tab-changes");
  return { view, file };
}

test("a changed file gets the keyboard back once the list an update took away is read again", () => {
  const { view, file } = reloading();
  view.show(ready({ updated: 3 }));
  view.changes(listed("a.ts", "b.ts"));
  assert.equal(view.focused(), file);
});

test("a changed file that is gone from the list read again leaves the keyboard on the tab", () => {
  const { view } = reloading();
  view.changes(listed("a.ts"));
  assert.equal(view.focused(), "tab-changes");
  view.changes(listed("a.ts", "b.ts"));
  assert.equal(view.focused(), "tab-changes");
});

test("a reply to an earlier request does not settle where the keyboard goes", () => {
  const { view, file } = reloading();
  const earlier = view.sent.at(-1).request;
  view.show(ready({ updated: 3 }));
  view.changes({ ...listed("a.ts"), request: earlier });
  view.changes({ error: "Too slow", request: earlier });
  view.changes(listed("a.ts", "b.ts"));
  assert.equal(view.focused(), file);
});

test("the list read again does not take the keyboard from where the owner moved it", () => {
  const moved = reloading().view;
  moved.find("run-details-summary").focus();
  moved.changes(listed("a.ts", "b.ts"));
  assert.equal(moved.focused(), "run-details-summary");

  const returned = reloading().view;
  returned.find("tab-changes").listeners.blur(); // away from the tab, and back to it before the reply
  returned.changes(listed("a.ts", "b.ts"));
  assert.equal(returned.focused(), "tab-changes");

  const switched = reloading().view;
  switched.key("ArrowRight");
  switched.key("ArrowLeft");
  switched.changes(listed("a.ts", "b.ts"));
  assert.equal(switched.focused(), "tab-changes");
});

test("files whose names differ only in a space are told apart", () => {
  const view = taskPage({ tab: "changes" });
  view.show(ready());
  view.changes(listed("a b.ts", "a_b.ts", "a%20b.ts"));
  const ids = ["a b.ts", "a_b.ts", "a%20b.ts"].map((file) => buttons(view.panel(), file)[0].props.id);
  assert.equal(new Set(ids).size, 3);
  assert.ok(ids.every((id) => !/\s/.test(id)));
  buttons(view.panel(), "a_b.ts")[0].focus();
  view.changes(listed("a b.ts", "a_b.ts"));
  assert.equal(view.focused(), ids[1]);
});

test("an update keeps the keyboard on the button that creates the ticket", () => {
  const view = taskPage({ tab: "report" });
  view.show(ready());
  buttons(view.panel(), "Create ticket and queue development")[0].focus();
  assert.ok(view.focused());
  const id = view.focused();
  view.show(ready({ updated: 2 }));
  assert.equal(view.focused(), id);
});

// The extension's side, ../panel.js, requires("vscode"), which exists only inside VS Code: it gets a stand-in.
// Task 7's page is open and ready; `task` is what the deck says of it, `posted` what the webview was sent.
async function extensionPage(/** @type {() => Promise<any>} */ read) {
  const Module = /** @type {any} */ (require("node:module"));
  const resolve = Module._resolveFilename;
  Module._resolveFilename = function (/** @type {string} */ request, /** @type {any[]} */ ...rest) {
    return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
  };
  /** @type {any[]} */
  const posted = [];
  /** @type {any[]} */
  const opened = [];
  /** @type {any} */
  let receive = null;
  const webview = { asWebviewUri: String, cspSource: "", html: "", postMessage: (/** @type {any} */ message) => posted.push(message),
                    onDidReceiveMessage: (/** @type {any} */ run) => { receive = run; } };
  const vscode = { ViewColumn: { Active: 1 }, Uri: { joinPath: (/** @type {any[]} */ ...parts) => parts.join("/") },
                   window: { createWebviewPanel: () => ({ webview, reveal() {}, onDidDispose() {} }) } };
  /** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
  delete require.cache[require.resolve("../panel")]; // each page gets the stand-in made for it
  const changes = { reread() {}, read, openDiff: (/** @type {number} */ id, /** @type {any} */ change) => opened.push(change.path) };
  const task = { id: 7, state: "done", title: "A task", status: "Done", prompt: "Do it.", updated: 1 };
  const call = async () => ({ ...task });
  const pages = require("../panel").create({ extensionUri: "ext" }, { call, deck: () => "deck", act() {}, attach() {}, refresh() {}, changes });
  pages.open({ id: 7 });
  Module._resolveFilename = resolve;
  await receive({ command: "ready" });
  const replies = () => posted.filter((message) => message.command === "changes");
  return { task, opened, replies, moved: () => pages.moved(7), receive: (/** @type {any} */ message) => receive(message) };
}

test("the extension's reply names the request for the changes it answers", async () => {
  let fails = false;
  const view = await extensionPage(async () => { if (fails) throw new Error("Too slow"); return { base: "4f2c", files: [] }; });
  await view.receive({ command: "changes", request: 3 });
  fails = true;
  await view.receive({ command: "changes", fresh: true, request: 4 });
  assert.deepEqual(view.replies().map((message) => [message.request, message.error]), [[3, undefined], [4, "Too slow"]]);
});

// Reads of the changes that wait to be answered, in the order they were asked for.
function slowReads() {
  /** @type {{ resolve: (answer: any) => void, reject: (error: Error) => void }[]} */
  const waiting = [];
  return { waiting, read: () => new Promise((resolve, reject) => waiting.push({ resolve, reject })) };
}
const answer = (/** @type {string[]} */ ...paths) => ({ base: "4f2c", files: paths.map((file) => ({ path: file, added: 1, removed: 0 })) });

test("an older read of the changes that ends late leaves the newer list's files openable", async () => {
  for (const late of ["without the file", "refused"]) {
    const { waiting, read } = slowReads();
    const view = await extensionPage(read);
    const older = view.receive({ command: "changes", request: 1 });
    const newer = view.receive({ command: "changes", fresh: true, request: 2 });
    waiting[1].resolve(answer("new.ts"));
    await newer;
    if (late === "refused") waiting[0].reject(new Error("Too slow"));
    else waiting[0].resolve(answer("old.ts"));
    await older;
    await view.receive({ command: "openChange", path: "new.ts" });
    assert.deepEqual(view.opened, ["new.ts"], late);
    assert.deepEqual(view.replies().map((message) => message.request), [2], late);
  }
});

test("a read of the changes begun before the task moved is dropped", async () => {
  const { waiting, read } = slowReads();
  const view = await extensionPage(read);
  const older = view.receive({ command: "changes", request: 1 });
  view.task.updated = 2;
  view.moved();
  await new Promise(setImmediate);
  waiting[0].resolve(answer("old.ts"));
  await older;
  assert.deepEqual(view.replies(), []);
  const newer = view.receive({ command: "changes", request: 2 });
  assert.equal(waiting.length, 2, "the changes are read again");
  waiting[1].resolve(answer("new.ts"));
  await newer;
});

test("a page made again numbers its requests after the ones before it", () => {
  const first = taskPage({ tab: "changes" });
  first.show(ready());
  const earlier = first.sent.at(-1).request;
  // Hidden and shown again, with the first request still in flight.
  const again = taskPage({ tab: "changes", ...first.kept.at(-1) });
  again.show(ready());
  again.changes({ ...listed("old.ts"), request: earlier });
  assert.equal(buttons(again.panel(), "old.ts").length, 0);
});

// The report of a research task that handed back `proposals`, and every text it draws.
const research = (/** @type {any} */ proposals, report = "All done.") =>
  model.taskPage({ id: 7, state: "ready", title: "A task", status: "Ready", prompt: "Look.", report, proposals });
/** @type {(node: any) => string[]} */
const texts = (node) => (Array.isArray(node) ? node.flatMap(texts) : node && typeof node === "object" ? texts(node.children) : node ? [String(node)] : []);
const proposed = (/** @type {any} */ extra) => ({ title: "<b>Cache</b> the index", why: "It is slow.", change: "Keep it.", acceptance: ["It is fast."], files: ["a.py"],
  size: "S", needs_owner: false, security_review: false, blocked_by: [], ticked: true, ...extra });

test("the report lists each proposed ticket with a tick, as text, and a tick is sent with its round", () => {
  const view = taskPage({ tab: "report" });
  view.show(research({ round: 2, problem: "", items: [proposed({}), proposed({ title: "Warm it up", needs_owner: true, security_review: true, blocked_by: ["<b>Cache</b> the index", 12], ticked: false })] }), 3);
  const said = texts(view.panel());
  for (const text of ["<b>Cache</b> the index", "Warm it up", "It is slow.", "Keep it.", "It is fast.", "a.py", "Size S · Needs the owner · Needs a security review",
                      "<b>Cache</b> the index; #12"]) assert.ok(said.includes(text), `${text} in ${said.join(" | ")}`);
  const [first, second] = [0, 1].map((index) => view.find(`proposal-2-${index}`));
  assert.deepEqual([first.checked, second.checked], [true, false]);
  first.checked = false;
  first.props.on.change();
  assert.deepEqual({ ...view.sent.at(-1) }, { command: "proposal", round: 2, index: 0, ticked: false, render: 3 });
  view.log({ session: "", text: "" }); // drawn again before the deck has answered: the choice still shows
  assert.equal(view.find("proposal-2-0").checked, false);
  assert.ok(view.find("ticket-submit"), "the one issue from the whole report is still offered");
});

test("a research task with no list says so, one that supports no ticket says that, and other tasks say neither", () => {
  const view = taskPage({ tab: "report" });
  const said = (/** @type {any} */ proposals, report = "All done.") => { view.show(research(proposals, report)); return texts(view.panel()).join(" | "); };
  assert.match(said({ round: 1, problem: "the session left no file", items: [] }), /handed back no list of tickets: the session left no file/);
  assert.match(said({ round: 1, problem: "", items: [] }), /supports no ticket/);
  assert.doesNotMatch(said(null), /Proposed tickets/);
  assert.doesNotMatch(said(undefined), /Proposed tickets/);
  // A session that wrote a list and no report: the list still has a tab, with nothing to copy or open an issue from.
  assert.match(said({ round: 1, problem: "", items: [proposed({})] }, ""), /It is slow/);
  assert.equal(view.find("ticket-submit"), null);
  assert.match(said({ round: 1, problem: "the session left no file", items: [] }, ""), /handed back no list of tickets/);
  assert.match(said({ round: 1, problem: "", items: [] }, ""), /supports no ticket/);
});
