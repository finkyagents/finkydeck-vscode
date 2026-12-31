// node --test vscode/test/*.test.js: what media/sidebar.js draws from the extension's snapshot, on a stand-in page.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const model = require("../model");

// Just enough of a page for media/ui.js and media/sidebar.js: elements that keep their text, children and class.
class Node {
  constructor(/** @type {string} */ tag) {
    this.tag = tag;
    /** @type {Record<string, string>} */ this.dataset = {};
    this.style = { setProperty() {} };
    /** @type {any[]} */ this.children = [];
    /** @type {Record<string, string>} */ this.attributes = {};
    /** @type {Record<string, any>} */ this.heard = {};
    this.value = "";
    /** @type {any} */ this.parent = null;
    /** @type {any} */ this.page = null;
  }
  get isConnected() { return this === this.page?.body || Boolean(this.parent?.isConnected); }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join(" "); }
  setAttribute(/** @type {string} */ name, /** @type {string} */ value) { this.attributes[name] = value; }
  getAttribute(/** @type {string} */ name) { return this.attributes[name] ?? null; }
  addEventListener(/** @type {string} */ name, /** @type {any} */ run) { this.heard[name] = run; }
  click() { this.heard.click({ stopPropagation() {}, currentTarget: this }); }
  append(/** @type {any[]} */ ...nodes) { this.children.push(...this.adopt(nodes)); }
  replaceChildren(/** @type {any[]} */ ...nodes) {
    for (const child of this.children) if (child instanceof Node) child.parent = null;
    this.children = this.adopt(nodes);
  }
  remove() {
    this.parent.children = this.parent.children.filter((/** @type {any} */ n) => n !== this);
    this.parent = null;
  }
  focus() { this.page.activeElement = this; }
  /** @returns {any} */
  closest(/** @type {string} */ selector) {
    const fits = (/** @type {string} */ one) => (one === "[hidden]" ? "hidden" in this.attributes : one === `.${this.attributes.class}`);
    return selector.split(", ").some(fits) ? this : this.parent && this.parent.closest(selector);
  }
  getBoundingClientRect() { return { left: 0, top: 0, bottom: 0 }; }
  adopt(/** @type {any[]} */ nodes) { return nodes.map((n) => (n instanceof Node ? Object.assign(n, { parent: this }) : n)); }
  contains(/** @type {any} */ node) { return find(this, (n) => n === node).length > 0; }
  querySelector(/** @type {string} */ selector) { return find(this, (n) => selector === `[data-key="${n.dataset.key}"]`)[0] || null; }
  querySelectorAll(/** @type {string} */ selector) { return ofClass(this, selector.slice(1)); }
  get id() { return this.attributes.id || ""; }
  // A box that is not shown forgets where it was scrolled, and takes no scroll until it shows.
  get scrollTop() { return this.scrolledTo || 0; }
  set scrollTop(/** @type {number} */ top) { if (!this.closest("[hidden]")) this.scrolledTo = top; }
  get scrollHeight() { return 100; }
  set hidden(/** @type {boolean} */ on) {
    if (on) for (const node of find(this, () => true)) node.scrolledTo = 0;
    if (on) this.attributes.hidden = ""; else delete this.attributes.hidden;
  }
}

// Every element under `node` that `wanted` accepts, in the order of the page.
/** @returns {any[]} */
function find(/** @type {any} */ node, /** @type {(node: any) => boolean} */ wanted) {
  return !(node instanceof Node) ? [] : [...(wanted(node) ? [node] : []), ...node.children.flatMap((c) => find(c, wanted))];
}
const ofClass = (/** @type {any} */ node, /** @type {string} */ name) => find(node, (n) => (n.attributes.class || "").split(" ").includes(name));
const named = (/** @type {any} */ node, /** @type {string} */ name) =>
  find(node, (n) => n.tag === "button" && (n.attributes["aria-label"] || n.textContent.trim()) === name)[0];
// The sections right under `node`, not one inside another block of it.
const sections = (/** @type {any} */ node) => node.children.filter((/** @type {any} */ n) => n.tag === "section").map((/** @type {any} */ n) => n.attributes["data-section"]);

// The sidebar in a window of its own: its page, what it sent, and `show`, which gives it a snapshot as the extension does.
function sidebar() {
  const root = new Node("div");
  /** @type {any} */
  let toView;
  let kept = {};
  /** @type {any[]} */
  const sent = [];
  /** @type {any} */
  const document = { createElement: (/** @type {string} */ tag) => Object.assign(new Node(tag), { page: document }),
                createTextNode: (/** @type {string} */ text) => text, activeElement: null, heard: /** @type {any} */ ({}),
                getElementById: (/** @type {string} */ id) => (id === "root" ? root : null),
                querySelector: (/** @type {string} */ selector) => document.body.querySelector(selector),
                addEventListener(/** @type {string} */ name, /** @type {any} */ run) { this.heard[name] = run; },
                removeEventListener(/** @type {string} */ name) { delete this.heard[name]; } };
  document.body = document.createElement("body");
  document.body.append(root);
  const context = vm.createContext({
    document,
    acquireVsCodeApi: () => ({ getState: () => kept, setState(/** @type {any} */ next) { kept = next; },
                               postMessage(/** @type {any} */ message) { sent.push({ ...message }); } }),
    innerWidth: 300, innerHeight: 800,
    addEventListener: (/** @type {string} */ _name, /** @type {any} */ heard) => { toView = heard; }, CSS: { escape: String },
  });
  context.window = context;
  for (const file of ["ui.js", "sidebar.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "media", file), "utf8"), context, { filename: file });
  }
  return { root, document, sent, show: (/** @type {any} */ snapshot) => toView({ data: { command: "state", model: snapshot } }) };
}

const NOW = 1_800_000_000;
const BOARDS = [{ key: "acme/7", title: "Launch plan", owner: "acme", number: 7 }, { key: "acme/2", title: "Operations", owner: "acme", number: 2 }];
const WAITING = { id: 41, title: "Pick a provider", state: "working", status: "Claude needs your answer", waiting: true, needs_you: true,
                  asked: "Which one?", attachable: true, session_id: "5292589e", updated: NOW - 60, actions: [] };

// The extension's snapshot of a deck that runs, with what a test changes of its runner and of the rest.
function snapshot(/** @type {any} */ { runner = {}, tasks = [WAITING], projects = [{ name: "app" }], boards = BOARDS, problems = [], ...rest } = {}) {
  const limits = { claude: [{ kind: "five_hour", used: 41, limit: 75, resets: NOW + 7200 }], codex: [{ kind: "five_hour", used: 82, limit: 75, resets: NOW + 1500 }],
                   labels: { claude: "Claude", codex: "Codex" }, stale: { codex: true }, error: {}, hold: {} };
  const state = { tasks, projects, others: [], deck: { pid: 1, started: NOW - 60, version: "1", path: "" },
                  runner: { paused: false, slots: 3, in_use: 1, idle: 1, hold: null, queue_reason: "", error: "", limits, ...runner } };
  return model.sidebarModel(/** @type {any} */ ({ state, offline: null, url: "u", now: NOW, versions: { extension: "1" }, link: "live",
                                                 boards: { boards, problems }, board: "acme/2", ...rest }));
}

function drawn(/** @type {any} */ options = {}) {
  const view = sidebar();
  view.show(snapshot(options));
  return { ...view, content: ofClass(view.root, "content")[0], footer: ofClass(view.root, "footer")[0] };
}

const doneRows = (/** @type {any[]} */ tasks) => ofClass(drawn({ tasks }).root, "done-row").map((row) => row.textContent);

const merged = (/** @type {number} */ id, /** @type {string} */ status) =>
  ({ id, title: `Task ${id}`, state: "merged", state_label: "Merged", status, updated: 100 - id });

test("a merged task's row in Done says which parent was left open, and what GitHub refused", () => {
  const [policy, refused, plain] = doneRows([
    merged(1, "Merged, left the parent open: #81, sub-issue #39 was closed as not planned"),
    merged(2, "Merged, unblocking tickets waits: Parent #81 is still open: GitHub refused"),
    merged(3, "Merged"),
  ]);
  assert.match(policy, /left the parent open: #81, sub-issue #39 was closed as not planned/);
  assert.match(refused, /Parent #81 is still open: GitHub refused/);
  assert.doesNotMatch(plain, /Merged/);
});

test("the tasks come right after the deck's state, and usage, the board and New task are below them", () => {
  const { root, content, footer } = drawn({ runner: { paused: true } });
  assert.deepEqual(root.children, [content, footer], "the footer is beside what scrolls, so it covers no row of it");
  assert.equal(content.children[0].attributes.class, "deck");
  assert.deepEqual(sections(content), ["needs", "working", "queued"]);
  assert.deepEqual(sections(footer), ["limits"]);
  assert.ok(named(footer, "Open board") && named(footer, "New task"));
  assert.match(ofClass(content, "task-row")[0].textContent, /Pick a provider.*Claude needs your answer.*Attach/s);
});

test("usage starts closed, shows every reading when opened, and stays as it was left when the deck is read again", () => {
  const view = drawn();
  const usage = () => ({ toggle: named(ofClass(view.root, "footer")[0], "Usage limits"), body: ofClass(ofClass(view.root, "footer")[0], "section-body")[0] });
  assert.equal(usage().toggle.attributes["aria-expanded"], "false");
  assert.ok("hidden" in usage().body.attributes);
  usage().toggle.click();
  view.show(snapshot());
  assert.equal(usage().toggle.attributes["aria-expanded"], "true");
  assert.ok(!("hidden" in usage().body.attributes));
  assert.match(usage().body.textContent, /Claude 5h.*41%.*Codex 5h.*82%.*stale/s);
  usage().toggle.click();
  view.show(snapshot());
  assert.equal(usage().toggle.attributes["aria-expanded"], "false");
});

test("a limit that holds work says why and when it resets above the tasks, whatever else the queue waits for", () => {
  const hold = "session window at 96% used; new work waits at 75% until it resets Mon 15:07";
  const limits = { claude: [], codex: [], labels: { claude: "Claude", codex: "Codex" }, hold: { codex: "Codex 5h window 82%, resets 15:05" } };
  const said = (/** @type {string} */ queue_reason) => ofClass(drawn({ runner: { hold, limits, queue_reason } }).content, "deck")[0].textContent;
  for (const reason of ["", "Waiting for a free slot: 3 of 3 in use.", `Waiting for Claude usage: ${hold}.`]) {
    assert.equal(said(reason).split(hold).length, 2, `the hold is said once beside "${reason}"`);
    assert.match(said(reason), /Codex reviews wait: +Codex 5h window 82%, resets 15:05/);
    assert.ok(said(reason).includes(reason));
  }
});

test("Setup stands above the tasks only while it holds something to do", () => {
  const passing = { id: "agent-claude", label: "Agent claude", ok: true, version: "2", fix: "" };
  const placed = (/** @type {any} */ options) => sections(drawn(options).content);
  const setup = (/** @type {any[]} */ ...checks) => ({ setup: { report: { checks } } });
  assert.deepEqual(placed(setup(passing)), ["needs", "working", "queued", "setup"]);
  assert.equal(placed(setup(passing, { id: "gh", label: "GitHub", ok: false, fix: "sign in" }))[0], "setup");
  assert.equal(placed({ runner: { missing: [{ name: "claude", label: "Claude Code", install: "brew" }] } })[0], "setup", "an agent whose tasks are held");
});

test("several boards have a picker, and one board only its button", () => {
  const { footer, sent } = drawn();
  const select = find(footer, (n) => n.tag === "select")[0];
  assert.equal(select.value, "acme/2");
  select.value = "acme/7";
  select.heard.change();
  named(footer, "Open board").click();
  assert.deepEqual(sent.slice(-2), [{ command: "pickBoard", key: "acme/7" }, { command: "openBoard", key: "acme/7" }]);
  const one = drawn({ boards: BOARDS.slice(0, 1) });
  assert.equal(find(one.footer, (n) => n.tag === "select").length, 0);
  named(one.footer, "Open board").click();
  assert.deepEqual(one.sent.at(-1), { command: "openBoard", key: "acme/7" });
});

test("a workspace with no project or board says how to get one, and names what GitHub refused", () => {
  const { footer } = drawn({ boards: [], projects: [], tasks: [], problems: ["acme's Projects: refused"] });
  assert.match(footer.textContent, /Add a project whose repository is on a GitHub Project.*acme's Projects: refused.*New task/s);
  assert.equal(named(footer, "Open board"), undefined);
});

test("a stopped deck offers Start and New task, and no usage or board", () => {
  const { content, footer } = drawn({ state: null, offline: "stopped" });
  assert.ok(named(content, "Start the deck") && named(footer, "New task"));
  assert.deepEqual([sections(footer), named(footer, "Open board")], [[], undefined]);
});

test("the keyboard keeps its place on the footer's controls and a section's heading when the deck is read again", () => {
  const { content, footer } = drawn();
  const keys = [named(footer, "Usage limits"), named(footer, "Open board"), named(footer, "New task"), ofClass(content, "section-toggle")[0]]
    .map((button) => button.dataset.key);
  assert.equal(new Set(keys.filter(Boolean)).size, 4, `each has a key of its own: ${keys}`);
});

// The deck's own controls: the line beside its state, and the More menu over the page.
const strip = (/** @type {any} */ view) => ofClass(view.root, "deck")[0];
const buttons = (/** @type {any} */ node) => find(node, (n) => n.tag === "button").map((n) => n.textContent.trim());
const openMenu = (/** @type {any} */ view) => ofClass(view.document.body, "menu")[0];
function more(/** @type {any} */ view) {
  named(strip(view), "More").click();
  return openMenu(view);
}
const press = (/** @type {any} */ view, /** @type {string} */ key) =>
  view.document.heard.keydown({ key, preventDefault() {}, stopPropagation() {} });
// What each button of a menu says, with a "-" where a line parts them.
const items = (/** @type {any} */ menu) => menu.children.map((/** @type {any} */ n) => (n.tag === "button" ? n.textContent.trim() : "-"));

for (const [paused, label, command] of /** @type {const} */ ([[false, "Pause", "pause"], [true, "Resume", "resume"]])) {
  test(`a ${paused ? "paused" : "running"} deck has one control for its queue, ${label}, which sends ${command} once`, () => {
    const view = drawn({ runner: { paused, queue_reason: paused ? "Paused: queued work starts after you resume the queue." : "" } });
    assert.deepEqual(buttons(ofClass(view.root, "deck-tools")[0]), [label, "More"]);
    const everywhere = [...buttons(view.root), ...items(more(view))];
    assert.deepEqual(everywhere.filter((name) => /pause|resume/i.test(name)), [label]);
    const before = view.sent.length;
    named(strip(view), label).click();
    assert.deepEqual(view.sent.slice(before), [{ command }]);
    assert.deepEqual(model.sidebarMessage(view.sent.at(-1), {}), { command });
  });
}

test("a paused deck still says what pausing does and why the queue waits", () => {
  const view = drawn({ runner: { paused: true, queue_reason: "Paused: queued work starts after you resume the queue." } });
  assert.match(strip(view).textContent, /Paused.*New work is paused\. Running sessions carry on\..*Queue waits: +Paused: queued work starts after you resume/s);
});

test("More holds Settings, Restart and Stop, with Force stop apart from them, and each sends its own command once", () => {
  const view = drawn();
  assert.deepEqual(buttons(strip(view)).filter((name) => /settings|restart|stop/i.test(name)), []);
  const shown = items(more(view));
  assert.deepEqual(shown.slice(0, 4), ["Settings", "Restart the deck", "Stop the deck", "-"]);
  assert.deepEqual(shown.slice(-2), ["-", "Force stop (by its pid)"]);
  const commands = { Settings: "openSettings", "Restart the deck": "restart", "Stop the deck": "stop", "Force stop (by its pid)": "forceStop",
                     "Show the deck's log": "showLog", "Check setup": "doctor", "Add workspace folder as project": "addProject", Refresh: "refresh" };
  for (const [name, command] of Object.entries(commands)) {
    const before = view.sent.length;
    named(more(view), name).click();
    assert.deepEqual(view.sent.slice(before), [{ command }], name);
    assert.deepEqual(model.sidebarMessage({ command }, {}), { command });
    assert.equal(openMenu(view), undefined, "a choice closes the menu");
  }
});

test("a deck that runs offers its GitHub sign-in, or what it can do once signed in, in More", () => {
  const github = (/** @type {any} */ more) => ({ github: { signedIn: false, app: true, known: true, rows: [], ...more } });
  assert.ok(items(more(drawn(github({})))).includes("Sign in to GitHub"));
  const signedIn = items(more(drawn(github({ signedIn: true }))));
  assert.ok(signedIn.includes("Check GitHub access") && signedIn.includes("Sign out of GitHub"));
});

for (const offline of ["stopped", "slow", "reading", "unanswering"]) {
  test(`a deck that is ${offline} has no queue control, and keeps Force stop, its log, setup and projects in More`, () => {
    const view = drawn({ state: null, offline });
    assert.deepEqual(buttons(strip(view)), offline === "stopped" ? ["More", "Start the deck"] : ["More"]);
    assert.deepEqual(items(more(view)), ["Settings", "-", "Show the deck's log", "Check setup", "Add workspace folder as project", "Refresh",
                                         "-", "Force stop (by its pid)"]);
    if (offline === "slow" || offline === "unanswering") assert.match(strip(view).textContent, /Force stop, under More, ends a deck that hangs/);
  });
}

test("the keyboard moves through More, and Escape gives the focus back to its button", () => {
  const view = drawn();
  const menu = more(view);
  const at = () => view.document.activeElement.textContent.trim();
  assert.equal(at(), "Settings");
  const moves = /** @type {const} */ ([["ArrowDown", "Restart the deck"], ["ArrowUp", "Settings"], ["ArrowUp", "Force stop (by its pid)"],
                                       ["ArrowDown", "Settings"], ["End", "Force stop (by its pid)"], ["Home", "Settings"]]);
  for (const [key, name] of moves) {
    press(view, key);
    assert.equal(at(), name, key);
  }
  assert.equal(menu.attributes.role, "menu");
  const before = view.sent.length;
  press(view, "Escape");
  assert.equal(openMenu(view), undefined);
  assert.equal(view.document.activeElement, named(strip(view), "More"));
  assert.equal(view.document.activeElement.attributes["aria-expanded"], "false");
  assert.equal(view.sent.length, before, "Escape sends nothing");
});

test("Escape gives the focus back to More when the deck was read again under the open menu", () => {
  const view = drawn();
  more(view);
  view.show(snapshot());
  assert.equal(named(strip(view), "More").attributes["aria-expanded"], "true", "the new button says its menu is open");
  press(view, "Escape");
  assert.equal(view.document.activeElement, named(strip(view), "More"));
  assert.equal(view.document.activeElement.attributes["aria-expanded"], "false");
});

for (const [change, after] of /** @type {const} */ ([["stops", { state: null, offline: "stopped" }],
  ["gets another GitHub sign-in", { github: { signedIn: true, app: true, known: true, rows: [] } }]])) {
  test(`More closes, with the focus on its button, when the deck ${change} under the open menu`, () => {
    const view = drawn();
    more(view);
    press(view, "ArrowDown");
    view.show(snapshot(after));
    assert.ok(!openMenu(view), "no command of the deck as it was can be chosen");
    assert.equal(view.document.activeElement, named(strip(view), "More"));
    assert.equal(view.document.activeElement.attributes["aria-expanded"], "false");
    assert.deepEqual(items(more(view)), items(more(drawn(after))), "opened again, it has what applies now");
  });
}

test("More stays open while a read of the deck leaves its actions as they were", () => {
  const view = drawn();
  const menu = more(view);
  view.show(snapshot({ runner: { in_use: 2 } }));
  assert.equal(openMenu(view), menu);
});

test("the focus stays on the queue's control as Pause becomes Resume", () => {
  const view = drawn();
  named(strip(view), "Pause").focus();
  view.show(snapshot({ runner: { paused: true } }));
  assert.equal(view.document.activeElement, named(strip(view), "Resume"));
});

test("the deck's version, uptime, connection and pid are in Deck details, closed until it is opened", () => {
  const view = drawn();
  const details = () => find(strip(view), (n) => n.attributes["data-section"] === "deck-details")[0];
  const body = () => ofClass(details(), "section-body")[0];
  assert.ok("hidden" in body().attributes);
  assert.match(body().textContent, /v1.*up 1m.*live.*1 waiting on you.*pid 1/s);
  named(details(), "Deck details").click();
  view.show(snapshot());
  assert.ok(!("hidden" in body().attributes), "it stays open when the deck is read again");
});

// Rows of made-up tasks: one that asks, one to accept, one at work.
const READY = { id: 39, title: "Add rate limiting", project: "app", kind_label: "Development", issue: 18, state: "ready", needs_you: true,
                status: "Ready: tests pass", updated: NOW - 1500, actions: ["accept", "revise", "reject"], worktree: "/tmp/t39" };
const BUSY = { id: 42, title: "Move the settings page", state: "working", status: "Working", attachable: true, session_id: "aa8b4bdc",
               updated: NOW - 300, actions: ["reject"] };
const PR = { id: 37, title: "Retry deliveries", state: "pr_open", needs_you: true, status: "Pull request open", updated: NOW - 5400,
             pr: "https://github.com/acme/app/pull/88" };
// The id of the task a row is for, as its title carries it.
const idOf = (/** @type {any} */ row) => Number(ofClass(row, "link-btn")[0].dataset.task);
const rowOf = (/** @type {any} */ view, /** @type {number} */ id) =>
  [...ofClass(view.root, "task-row"), ...ofClass(view.root, "done-row")].find((row) => idOf(row) === id);
const titleOf = (/** @type {any} */ view, /** @type {number} */ id) => ofClass(rowOf(view, id), "link-btn")[0];
const marked = (/** @type {any} */ view) => find(view.root, (n) => "data-selected" in n.attributes)
  .map((row) => [idOf(row), find(row, (n) => n.attributes["aria-current"] === "true").length]);
const taskMenu = (/** @type {any} */ view, /** @type {number} */ id) => {
  named(rowOf(view, id), `More for task #${id}`).click();
  return items(openMenu(view));
};

test("a task's row has its title, age, status and icon, and leaves the rest to the title's tooltip", () => {
  const view = drawn({ tasks: [READY] });
  const row = rowOf(view, 39);
  assert.match(row.textContent, /^ *Add rate limiting .*Task 39 +· +Ready: tests pass/s);
  assert.doesNotMatch(row.textContent, /Development|issue #18/);
  assert.equal(titleOf(view, 39).attributes.title, "app, Development, issue #18");
  assert.equal(ofClass(row, "codicon-pass").length, 1);
  assert.equal(ofClass(row, "when").length, 1);
});

test("a title opens its task and marks that row alone; Attach and More do neither", () => {
  const view = drawn({ tasks: [WAITING, READY, BUSY] });
  assert.deepEqual(marked(view), []);
  for (const id of [41, 39, 42]) {
    const before = view.sent.length;
    titleOf(view, id).click();
    assert.deepEqual(view.sent.slice(before), [{ command: "openTask", id }]);
    assert.deepEqual(marked(view), [[id, 1]]);
  }
  const before = view.sent.length;
  named(rowOf(view, 41), "Attach").click();
  taskMenu(view, 39);
  assert.deepEqual(view.sent.slice(before), [{ command: "attach", id: 41 }]);
  assert.deepEqual(marked(view), [[42, 1]]);
});

test("the mark and the keyboard stay on a task as rows move, and a row that goes takes its mark along", () => {
  const view = drawn({ tasks: [WAITING, { ...WAITING, id: 40, updated: NOW - 90 }] });
  titleOf(view, 40).click();
  named(rowOf(view, 40), "Attach").focus();
  view.show(snapshot({ tasks: [WAITING, { ...WAITING, id: 40, updated: NOW }] }));
  assert.equal(idOf(ofClass(view.root, "task-row")[0]), 40, "it is first now");
  assert.deepEqual(marked(view), [[40, 1]]);
  assert.equal(view.document.activeElement, named(rowOf(view, 40), "Attach"));
  view.show(snapshot({ tasks: [{ ...merged(40, "Merged"), updated: NOW }] }));
  assert.deepEqual(marked(view), [[40, 1]], "in Done it is still the task that was opened");
  view.show(snapshot({ tasks: [WAITING] }));
  view.show(snapshot({ tasks: [WAITING, { ...WAITING, id: 40 }] }));
  assert.deepEqual(marked(view), []);
});

test("the keyboard moves to a task's title when its control goes, and to the heading of a closed section it moved to", () => {
  const view = drawn({ tasks: [WAITING, READY] });
  named(rowOf(view, 41), "Attach").focus();
  view.show(snapshot({ tasks: [{ ...WAITING, attachable: false }, READY] }));
  assert.equal(view.document.activeElement, titleOf(view, 41));
  view.show(snapshot({ tasks: [merged(41, "Merged"), READY] }));
  assert.equal(view.document.activeElement.dataset.key, "section-done-toggle");
});

for (const [actions, direct, rest] of /** @type {const} */ ([[["resolve", "fix", "merge"], "Resolve", ["Fix checks", "Merge"]],
  [["fix", "merge"], "Fix checks", ["Merge"]], [["merge"], "Merge", []]])) {
  test(`a pull request that allows ${actions.join(", ")} shows ${direct} on its row and the rest under More`, () => {
    const view = drawn({ tasks: [{ ...PR, actions }] });
    assert.deepEqual(buttons(ofClass(rowOf(view, 37), "task-actions")[0]).filter(Boolean), [direct]);
    assert.deepEqual(taskMenu(view, 37), [...rest, "Open pull request"]);
  });
}

test("each command of a task's menu sends what the extension allows, and no other is offered", () => {
  const view = drawn({ tasks: [READY, BUSY] });
  assert.deepEqual(taskMenu(view, 39), ["Send back", "Reject", "Open worktree in new window…"]);
  named(openMenu(view), "Reject").click();
  assert.deepEqual(view.sent.at(-1), { command: "act", id: 39, action: "reject" });
  assert.ok(model.sidebarMessage(view.sent.at(-1), { tasks: [READY] }));
  assert.deepEqual(taskMenu(view, 42), ["Reject"]);
});

test("a task's menu stays open while its commands stay the same, and closes onto its row when they change", () => {
  const view = drawn({ tasks: [{ ...PR, actions: ["fix", "merge"] }] });
  taskMenu(view, 37);
  const menu = openMenu(view);
  view.show(snapshot({ tasks: [{ ...PR, actions: ["fix", "merge"], updated: NOW }] }));
  assert.equal(openMenu(view), menu);
  view.show(snapshot({ tasks: [{ ...PR, actions: ["merge"] }] }));
  assert.ok(!openMenu(view));
  assert.equal(view.document.activeElement, named(rowOf(view, 37), "More for task #37"));
  taskMenu(view, 37);
  view.show(snapshot({ tasks: [{ ...PR, pr: null, actions: ["merge"] }] }));
  assert.equal(view.document.activeElement, titleOf(view, 37), "a row with nothing more to offer has no More");
});

test("a task's menu closes onto the heading when its row moves into a closed section, its commands unchanged", () => {
  const view = drawn({ tasks: [BUSY] });
  heading(view).click(); // Needs you, empty, starts closed
  heading(view).click();
  taskMenu(view, 42);
  view.show(snapshot({ tasks: [{ ...BUSY, state: "ready", needs_you: true }] }));
  assert.ok(!openMenu(view));
  assert.equal(view.document.activeElement, heading(view));
});

test("a task's menu closes when its task finishes into a row that has no More", () => {
  const view = drawn({ tasks: [{ ...PR, actions: ["merge"] }] });
  taskMenu(view, 37);
  view.show(snapshot({ tasks: [{ ...PR, ...merged(37, "Merged"), actions: [], needs_you: false }] }));
  assert.ok(!openMenu(view));
  assert.equal(view.document.activeElement.dataset.key, "section-done-toggle");
});

test("the keyboard moves to Done's heading when a task finishes into a row its search leaves out", () => {
  const other = merged(7, "Merged");
  const finished = { ...PR, ...merged(37, "Merged"), actions: [], needs_you: false };
  for (const [from, use] of /** @type {const} */ ([["its menu", (/** @type {any} */ view) => taskMenu(view, 37)],
    ["its title", (/** @type {any} */ view) => titleOf(view, 37).focus()]])) {
    const view = drawn({ tasks: [{ ...PR, actions: ["merge"] }, other] });
    const search = find(view.root, (n) => n.attributes.id === "done-search")[0];
    search.value = "#7";
    search.heard.input();
    use(view);
    view.show(snapshot({ tasks: [finished, other] }));
    assert.ok(!openMenu(view), from);
    assert.equal(view.document.activeElement?.dataset.key, "section-done-toggle", from);
  }
});

test("a question can be scrolled by keyboard, and stays where it is being read until it changes", () => {
  const view = drawn();
  const said = () => ofClass(view.root, "said")[0];
  assert.deepEqual([said().attributes.tabindex, said().attributes.role, said().attributes["aria-label"]], ["0", "group", "What task #41 said"]);
  said().scrollTop = 7;
  said().focus();
  view.show(snapshot());
  assert.equal(said().scrollTop, 7);
  assert.equal(view.document.activeElement, said());
  view.show(snapshot({ tasks: [{ ...WAITING, asked: "Another?" }] }));
  assert.notEqual(said().scrollTop, 7);
});

// The Needs you section's heading, and the question in it.
const heading = (/** @type {any} */ view) => ofClass(view.content, "section-toggle").find((n) => n.dataset.key === "section-needs-toggle");
const question = (/** @type {any} */ view) => ofClass(view.root, "said")[0];

test("a question drawn in a closed section, new or changed, shows its end as soon as the section opens", () => {
  const view = drawn({ tasks: [] });
  heading(view).click(); // Needs you, empty, starts closed: open it and close it, so that it stays closed
  heading(view).click();
  view.show(snapshot({ tasks: [WAITING] }));
  heading(view).click();
  assert.equal(question(view).scrollTop, 100, "a new one");
  question(view).scrollTop = 7;
  heading(view).click();
  view.show(snapshot({ tasks: [{ ...WAITING, asked: "Another?" }] }));
  heading(view).click();
  assert.equal(question(view).scrollTop, 100, "a changed one");
});

test("a question stays where it was being read while its section is closed, through reads of the deck or none", () => {
  const view = drawn();
  question(view).scrollTop = 7;
  heading(view).click();
  heading(view).click();
  assert.equal(question(view).scrollTop, 7, "closed and opened");
  heading(view).click();
  view.show(snapshot());
  view.show(snapshot());
  heading(view).click();
  assert.equal(question(view).scrollTop, 7, "read again while closed");
});

test("a question that returns after it changed or went, its section closed meanwhile, opens at its end", () => {
  for (const [between, tasks] of /** @type {const} */ ([["changed", [{ ...WAITING, asked: "Another?" }]], ["gone", [BUSY]]])) {
    const view = drawn();
    question(view).scrollTop = 7;
    heading(view).click();
    view.show(snapshot({ tasks: [...tasks] }));
    view.show(snapshot());
    heading(view).click();
    assert.equal(question(view).scrollTop, 100, between);
  }
});

test("rows keep the order of urgency, each section its count, and Done its search", () => {
  const view = drawn({ tasks: [PR, READY, BUSY, WAITING, merged(7, "Merged"), merged(8, "Merged")].map((t) => ({ actions: [], ...t })) });
  assert.deepEqual(ofClass(view.root, "task-row").map(idOf), [41, 39, 37, 42]);
  assert.deepEqual(ofClass(view.content, "count").map((n) => n.textContent), ["3", "1", "0", "2"]);
  assert.match(view.content.textContent, /Nothing is queued/);
  const search = find(view.root, (n) => n.attributes.id === "done-search")[0];
  for (const typed of ["#8", "8", "task 8", "Task #8"]) {
    search.value = typed;
    search.heard.input();
    assert.deepEqual(ofClass(view.root, "done-row").map(idOf), [8], typed);
  }
});

// Tasks of three made-up projects, their names in neither case order nor the order of the work.
const TWO = [{ name: "Beacon" }, { name: "atlas" }];
const PROJECTS = [...TWO, { name: "Cartographers-of-the-northern-coastline" }];
const LONG = PROJECTS[2].name;
const at = (/** @type {number} */ id, /** @type {string} */ project, /** @type {any} */ more = {}) =>
  ({ ...BUSY, id, title: `Work ${id}`, project, updated: NOW - id, ...more });
const MIXED = [at(51, LONG), at(52, "Beacon"), at(53, "atlas"), at(54, "Beacon"),
  ...[[61, "Beacon"], [62, "atlas"]].map(([id, project]) => at(Number(id), String(project), { state: "queued", status: "Queued" })),
  at(71, "Beacon", { ...WAITING, id: 71, project: "Beacon" }), at(72, "atlas", { state: "ready", needs_you: true, status: "Ready" }),
  { ...merged(81, "Merged"), project: LONG }, { ...merged(82, "Merged, left the parent open"), project: "atlas" }];
const partOf = (/** @type {any} */ view, /** @type {string} */ id) => find(view.root, (n) => n.attributes["data-section"] === id)[0];
// A section's project groups: what each heading says, its rows, and its line's colour.
const groupsOf = (/** @type {any} */ view, /** @type {string} */ id) => ofClass(partOf(view, id), "task-group").map((group) =>
  [find(group, (n) => n.tag === "h3")[0].textContent, ofClass(group, "task-row").map(idOf), ofClass(group, "group-line")[0].attributes["data-colour"]]);
const coloursOf = (/** @type {any} */ view, id = "working") => Object.fromEntries(groupsOf(view, id).map(([name, , colour]) => [name.split(" ")[0], colour]));

test("Working and Queued group their tasks by project, in name order, and Needs you stays in the order of urgency", () => {
  const view = drawn({ tasks: MIXED, projects: PROJECTS });
  assert.deepEqual(groupsOf(view, "working").map((group) => group.slice(0, 2)), [["atlas 1", [53]], ["Beacon 2", [52, 54]], [`${LONG} 1`, [51]]]);
  assert.deepEqual(groupsOf(view, "queued").map((group) => group.slice(0, 2)), [["atlas 1", [62]], ["Beacon 1", [61]]]);
  assert.deepEqual([groupsOf(view, "needs"), ofClass(partOf(view, "needs"), "task-row").map(idOf)], [[], [71, 72]]);
  assert.deepEqual(["needs", "working", "queued", "done"].map((id) => ofClass(partOf(view, id), "count")[0].textContent), ["2", "4", "2", "2"]);
  for (const node of find(view.content, (n) => n.tag === "h3")) assert.ok(!find(node, (n) => n.tag === "button" || "tabindex" in n.attributes).length);
});

test("every row names its task and project before its status, and its title says both once to a screen reader", () => {
  const view = drawn({ tasks: MIXED, projects: PROJECTS });
  for (const { id, title, project, status } of MIXED) {
    const row = rowOf(view, id);
    const [where] = ofClass(row, "task-where"), [tag] = ofClass(where, "task-project");
    assert.match(where.parent.textContent, new RegExp(`^Task ${id} +· +${project}`));
    if (status !== "Merged") assert.ok(where.parent.textContent.endsWith(` ·  ${status}`), where.parent.textContent);
    assert.deepEqual([tag.textContent, tag.attributes.title], [project, project]);
    assert.equal(where.attributes["aria-hidden"], "true");
    const open = titleOf(view, id);
    assert.deepEqual([open.textContent, open.attributes["aria-label"]], [title, `${title}, task ${id}, ${project}`]);
    assert.ok(!String(open.attributes.title).includes(project), "the tooltip is read after the name");
  }
});

test("a title shows as it is stored, with its issue's number only where it has one", () => {
  const view = drawn({ tasks: [{ ...READY, title: "#18 Add rate limiting" }, BUSY] });
  assert.equal(titleOf(view, 39).textContent, "#18 Add rate limiting");
  assert.equal(rowOf(view, 39).textContent.match(/18/g).length, 1);
  assert.equal(titleOf(view, 42).textContent, BUSY.title);
});

// An element and what is in it as nested lists: its tag and class, its attributes, its children.
/** @returns {any} */
const outline = (/** @type {any} */ node) => (node instanceof Node
  ? [[node.tag, node.attributes.class].filter(Boolean).join("."), Object.fromEntries(Object.entries(node.attributes).filter(([name]) => name !== "class")),
     ...node.children.map(outline)] : node);

test("with one project the rows have no tag, line or heading, only the task's id on the status line", () => {
  const view = drawn({ tasks: [{ ...BUSY, project: "app" }, { ...merged(7, "Merged"), project: "app" }] });
  assert.deepEqual(["task-group", "group-line", "task-project"].flatMap((name) => ofClass(view.root, name)), []);
  const when = (/** @type {any} */ row) => ["span.when", { title: ofClass(row, "when")[0].attributes.title }, ofClass(row, "when")[0].textContent];
  const row = rowOf(view, 42), done = rowOf(view, 7);
  assert.deepEqual(outline(row), ["li.task-row", { "data-tone": "run" },
    ["span.codicon codicon-sync codicon-modifier-spin", { "aria-hidden": "true" }],
    ["button.link-btn", { type: "button", title: "app", "aria-label": "Move the settings page, task 42" }, "Move the settings page"],
    when(row),
    ["div.task-line", {},
      ["span.task-status", {}, ["span.task-where", { "aria-hidden": "true" }, "Task 42", " ·"], " Working"],
      ["span.task-actions", {},
        ["button.btn secondary", { type: "button", title: "Attach to task #42 in a terminal" }, ["span.codicon codicon-terminal", { "aria-hidden": "true" }], "Attach"],
        ["button.icon-btn", { type: "button", title: "More for task #42", "aria-label": "More for task #42", "aria-haspopup": "menu" },
          ["span.codicon codicon-ellipsis", { "aria-hidden": "true" }]]]]]);
  assert.deepEqual(outline(done), ["li.done-row", { "data-tone": "good" },
    ["span.codicon codicon-git-merge", { title: "Merged", "aria-label": "Merged", role: "img" }],
    ["button.link-btn", { type: "button", title: "Merged: Task 7", "aria-label": "Task 7, task 7" }, "Task 7"],
    when(done), ["span.done-note", {}, ["span.task-where", { "aria-hidden": "true" }, "Task 7"]]]);
});

test("a deck with one project shows no tag, line or heading for tasks a removed project left behind", () => {
  const tasks = [at(52, "Beacon"), at(90, "removed"), at(91, "removed", { state: "queued", status: "Queued" }),
    { ...merged(92, "Merged"), project: "removed" }];
  const view = drawn({ tasks, projects: [{ name: "Beacon" }] });
  assert.deepEqual(["task-group", "group-line", "task-project"].map((name) => ofClass(view.root, name).length), [0, 0, 0]);
  assert.equal(titleOf(view, 92).attributes["aria-label"], "Task 92, task 92");
});

test("a saved snapshot with no project names still tags the rows of a deck with several projects", () => {
  const view = drawn({ tasks: [] });
  const saved = snapshot({ tasks: [at(52, "Beacon")], projects: TWO });
  delete saved.projectNames;
  view.show(saved);
  assert.deepEqual(ofClass(view.root, "task-project").map((n) => n.textContent), ["Beacon"]);
});

test("Done's search finds a project by the whole of a name its rows cut short", () => {
  const view = drawn({ tasks: MIXED, projects: PROJECTS });
  const search = find(view.root, (n) => n.attributes.id === "done-search")[0];
  search.value = LONG;
  search.heard.input();
  assert.deepEqual(ofClass(view.root, "done-row").map(idOf), [81]);
});

test("a section whose tasks are all of one project has no heading for it, and its rows keep the tag", () => {
  const view = drawn({ tasks: [at(52, "Beacon"), at(54, "Beacon")], projects: TWO });
  assert.deepEqual([groupsOf(view, "working"), ofClass(partOf(view, "working"), "task-project").length], [[], 2]);
});

test("a project's line has one colour in every section and window, whichever tasks come and go, and is not read out", () => {
  const view = drawn({ tasks: MIXED, projects: PROJECTS });
  const colours = coloursOf(view);
  assert.equal(new Set(Object.values(colours)).size, 3);
  assert.deepEqual(coloursOf(view, "queued"), { atlas: colours.atlas, Beacon: colours.Beacon });
  assert.deepEqual(coloursOf(drawn({ tasks: MIXED, projects: [...PROJECTS].reverse() })), colours, "another window");
  view.show(snapshot({ tasks: [at(51, LONG), at(54, "Beacon"), at(90, "removed")], projects: PROJECTS }));
  const later = coloursOf(view);
  assert.deepEqual([later.Beacon, later[LONG]], [colours.Beacon, colours[LONG]], "after tasks of other projects came and went");
  for (const line of ofClass(view.root, "group-line")) assert.equal(line.attributes["aria-hidden"], "true");
  assert.doesNotMatch(JSON.stringify(snapshot({ tasks: MIXED, projects: PROJECTS })), /colour/);
});

test("projects share a line's colour only once every colour is used, and never next to each other", () => {
  for (const start of [0, 40, 80, 120]) {
    const names = Array.from({ length: 12 }, (_, n) => `project-${String(start + n).padStart(3, "0")}`);
    const colours = Object.values(coloursOf(drawn({ tasks: names.map((name, n) => at(200 + n, name)), projects: names.map((name) => ({ name })) })));
    assert.equal(new Set(colours.slice(0, 5)).size, 5, colours.join(" "));
    colours.forEach((colour, n) => assert.notEqual(colour, colours[n + 1], colours.join(" ")));
  }
});

test("the keyboard and the mark stay on a task that changes section, and a project whose last task goes leaves no heading", () => {
  const view = drawn({ tasks: MIXED, projects: PROJECTS });
  titleOf(view, 51).click();
  titleOf(view, 51).focus();
  view.show(snapshot({ tasks: MIXED.map((t) => (t.id === 51 ? { ...t, state: "ready", needs_you: true } : t)), projects: PROJECTS }));
  assert.deepEqual([view.document.activeElement, marked(view)], [titleOf(view, 51), [[51, 1]]]);
  assert.deepEqual(groupsOf(view, "working").map(([name]) => name), ["atlas 1", "Beacon 2"]);
  view.show(snapshot({ tasks: MIXED.filter((t) => t.id !== 53 && t.id !== 51), projects: PROJECTS }));
  assert.deepEqual([groupsOf(view, "working"), ofClass(partOf(view, "working"), "task-row").map(idOf)], [[], [52, 54]]);
});

test("a sidebar reloaded onto a snapshot an older version saved still draws its rows", () => {
  const view = sidebar();
  const { projectNames: _, ...older } = snapshot({ tasks: MIXED, projects: PROJECTS });
  view.show(older);
  assert.equal(groupsOf(view, "working").length, 3);
});

// A page laid out in blocks: each child of what scrolls is 200 high in a window of 400, and what is in it lies where
// it does. The keyboard is on the control `name`; `scrolled` collects the ones the sidebar scrolls into view.
function focused(/** @type {any} */ before, /** @type {string} */ name, scroll = 0) {
  const view = drawn(before);
  const { root, content } = view;
  /** @type {string[]} */
  const scrolled = [];
  const block = (/** @type {any} */ node) => (node.parent === content ? node : block(node.parent));
  const proto = /** @type {any} */ (Node.prototype);
  Object.assign(proto, /** @type {ThisType<any>} */ ({
    getBoundingClientRect() {
      const top = this === content ? 0 : content.children.indexOf(block(this)) * 200 - scroll;
      return { top, bottom: top + (this === content ? 400 : 20) };
    },
    scrollIntoView() { scrolled.push(this.dataset.key); },
  }));
  view.document.activeElement = named(root, name);
  return { ...view, scrolled };
}

const PASSING = { id: "agent-claude", label: "Agent claude", ok: true, version: "2", fix: "" };
const checked = (/** @type {any[]} */ ...checks) => ({ setup: { report: { checks } } });
const URGENT = checked(PASSING, { id: "gh", label: "GitHub", ok: false, fix: "sign in" });

test("a focused control that a new snapshot moves out of sight is scrolled to", () => {
  const view = focused(URGENT, "Setup 1", 0);
  view.show(snapshot(checked(PASSING)));
  assert.equal(view.document.activeElement.dataset.key, "section-setup-toggle");
  assert.deepEqual(view.scrolled, ["section-setup-toggle"]);
});

test("a new snapshot leaves the scroll alone while the focused control is in sight, or was already scrolled away from", () => {
  const still = focused(URGENT, "Setup 1");
  still.show(snapshot(URGENT));
  const away = focused(URGENT, "Setup 1", 600);
  away.show(snapshot(URGENT));
  assert.deepEqual([still.scrolled, away.scrolled], [[], []]);
});

test("long board diagnostics scroll in a short box of their own, so the closed footer stays small", () => {
  const { footer } = drawn({ problems: Array.from({ length: 20 }, (_, n) => `org${n}'s Projects: refused`) });
  const [notes] = ofClass(footer, "board-notes");
  assert.match(notes.textContent, /org0's.*org19's/s);
  assert.deepEqual([notes.attributes.tabindex, notes.attributes["aria-label"], notes.dataset.key], ["0", "Board notes", "board-notes"]);
  const css = fs.readFileSync(path.join(__dirname, "..", "media", "sidebar.css"), "utf8");
  assert.match(css, /\.board-notes \{[^}]*max-height: [\d.]+em;[^}]*overflow-y: auto;/);
  assert.equal(ofClass(drawn().footer, "board-notes").length, 0, "no empty box without a note");
});

test("the same board diagnostics stay where they are scrolled when the deck is read again, and others start at the top", () => {
  const problems = Array.from({ length: 20 }, (_, n) => `org${n}'s Projects: refused`);
  const view = drawn({ problems });
  const notes = () => ofClass(view.root, "board-notes")[0];
  notes().scrollTop = 120;
  view.show(snapshot({ problems }));
  view.show(snapshot({ problems }));
  assert.equal(notes().scrollTop, 120);
  view.show(snapshot({ problems: problems.slice(1) }));
  assert.ok(!notes().scrollTop);
});
