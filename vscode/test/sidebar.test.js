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

function drawn(/** @type {any} */ options) {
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
const rowOf = (/** @type {any} */ view, /** @type {number} */ id) =>
  [...ofClass(view.root, "task-row"), ...ofClass(view.root, "done-row")].find((row) => row.textContent.includes(`#${id} `));
const titleOf = (/** @type {any} */ view, /** @type {number} */ id) => ofClass(rowOf(view, id), "link-btn")[0];
const marked = (/** @type {any} */ view) => find(view.root, (n) => "data-selected" in n.attributes)
  .map((row) => [Number(row.textContent.match(/#(\d+)/)[1]), find(row, (n) => n.attributes["aria-current"] === "true").length]);
const taskMenu = (/** @type {any} */ view, /** @type {number} */ id) => {
  named(rowOf(view, id), `More for task #${id}`).click();
  return items(openMenu(view));
};

test("a task's row has its title, age, status and icon, and leaves the rest to the title's tooltip", () => {
  const view = drawn({ tasks: [READY] });
  const row = rowOf(view, 39);
  assert.match(row.textContent, /#39 Add rate limiting .*Ready: tests pass/s);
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
  assert.match(ofClass(view.root, "task-row")[0].textContent, /#40/, "it is first now");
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
  assert.deepEqual(ofClass(view.root, "task-row").map((row) => Number(row.textContent.match(/#(\d+)/)[1])), [41, 39, 37, 42]);
  assert.deepEqual(ofClass(view.content, "count").map((n) => n.textContent), ["3", "1", "0", "2"]);
  assert.match(view.content.textContent, /Nothing is queued/);
  const search = find(view.root, (n) => n.attributes.id === "done-search")[0];
  search.value = "#8";
  search.heard.input();
  assert.deepEqual(ofClass(view.root, "done-row").map((row) => row.textContent.match(/#\d+/)[0]), ["#8"]);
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
