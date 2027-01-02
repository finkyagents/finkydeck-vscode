// node --test vscode/test/*.test.js: the board list board.js keeps, as GET /api/boards answers it, and what a board's
// tab shows, with media/board.js drawing it on a stand-in page.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const Module = require("node:module");

// board.js requires("vscode"), which exists only inside VS Code: it gets a stand-in with what create() calls.
const vscode = /** @type {any} */ ({
  Uri: { joinPath: () => ({}) },
  window: { registerWebviewPanelSerializer: (/** @type {string} */ _type, /** @type {any} */ serializer) => {
    vscode.serializer = serializer;
    return { dispose() {} };
  } },
  commands: { registerCommand: () => ({ dispose() {} }) },
  workspace: { getConfiguration: () => ({ get: () => undefined }) },
});
const loader = /** @type {any} */ (Module);
const resolve = loader._resolveFilename;
loader._resolveFilename = function (/** @type {string} */ request, /** @type {unknown[]} */ ...rest) {
  return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
};
/** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
const boardHost = require("../board");
const { bigBoard } = require("./fixtures/big-board");
const { present } = require("./present");

test("a forced read of the board list while one is under way reads it again once that one ends", async () => {
  /** @type {((answer: any) => void)[]} */
  const answers = []; // one for each GET /api/boards, in order
  const call = () => new Promise((answer) => answers.push(answer));
  const context = /** @type {any} */ ({ extensionUri: {}, subscriptions: [], globalState: { get: () => undefined } });
  const host = boardHost.create(context, { call, state: () => null, openTask() {}, attach() {}, refresh: async () => {}, changed() {} });
  const before = host.list();
  const after = host.list(true); // a sign-in while the first read is under way
  answers[0]({ boards: [], problems: ["acme: not signed in"] });
  await before;
  await new Promise((tick) => setImmediate(tick));
  assert.equal(answers.length, 2);
  answers[1]({ boards: [], problems: [] });
  assert.deepEqual((await after).answer.problems, []);
});

test("Undo of a move from a column the issue had no label for takes the label off and names where the card went", async () => {
  const ready = { id: "label-1", name: "Ready" };
  const backlog = { id: "label-0", name: "Backlog" };
  const row = (/** @type {{ id: string, name: string }} */ column) => ({ item: "I_5", number: 5, type: "ISSUE", title: "Fix it", status: column.name,
    status_id: column.id, labels: [], assignees: [], prs: [], actions: ["move"], sub: { total: 0, completed: 0 } });
  /** @type {any[]} */
  const moves = [];
  const call = async (/** @type {string} */ _method, /** @type {string} */ route, /** @type {any} */ sent) => {
    if (route === "/api/boards") return { boards: [], problems: [] };
    if (route !== "/api/board/move") {
      return { project: { key: "solo/repo:notes", title: "notes", repos: ["solo/notes"] }, fields: { status: { options: [backlog, ready] } }, items: [row(backlog)] };
    }
    moves.push(sent.status_id);
    return sent.status_id ? { row: row(ready), from: null } : { row: row(backlog), from: ready.id };
  };
  /** @type {(text: string) => void} */
  let undone = () => {};
  const said = new Promise((done) => { undone = done; });
  vscode.window.showInformationMessage = async () => "Undo";
  vscode.window.setStatusBarMessage = (/** @type {string} */ text) => undone(text);
  /** @type {(message: any) => Promise<void>} */
  let receive = async () => {};
  let dispose = () => {};
  const listener = () => ({ dispose() {} });
  const panel = { visible: true, onDidChangeViewState: listener, onDidDispose: (/** @type {() => void} */ end) => { dispose = end; }, webview: {
    asWebviewUri: () => "", postMessage() {}, onDidReceiveMessage: (/** @type {any} */ heard) => { receive = heard; } } };
  const context = /** @type {any} */ ({ extensionUri: {}, subscriptions: [], globalState: { get: () => undefined, update: async () => {} } });
  boardHost.create(context, { call, state: () => null, openTask() {}, attach() {}, refresh: async () => {}, changed() {} });
  await vscode.serializer.deserializeWebviewPanel(panel, { key: "solo/repo:notes" });
  await receive({ command: "ready", filter: {} });
  await receive({ command: "move", item: "I_5", status_id: ready.id });
  const text = await said;
  dispose();
  assert.deepEqual([moves, text], [[ready.id, null], "Moved #5 back to Backlog"]);
});

// Just enough of a page for media/ui.js and media/board.js: elements that keep their text, children and listeners, and
// which of them has the keyboard's focus.
/** @type {any} */
let focused = null;
class Node {
  constructor(/** @type {string} */ tag) {
    this.tag = tag;
    /** @type {Record<string, string>} */ this.dataset = {};
    this.style = { setProperty() {} };
    this.id = "";
    /** @type {any} */ this.parent = null;
    /** @type {any[]} */ this.children = [];
    /** @type {Record<string, string>} */ this.attributes = {};
    /** @type {Record<string, Function>} */ this.on = {};
    this.value = "";
  }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join(" "); }
  setAttribute(/** @type {string} */ name, /** @type {string} */ value) {
    this.attributes[name] = value;
    if (name === "data-key") this.dataset.key = value;
  }
  addEventListener(/** @type {string} */ name, /** @type {Function} */ fn) { this.on[name] = fn; }
  toggleAttribute(/** @type {string} */ name, /** @type {boolean} */ on) { if (on) this.attributes[name] = ""; else delete this.attributes[name]; }
  get lastElementChild() { return this.children.filter((c) => c instanceof Node).at(-1) || null; }
  append(/** @type {any[]} */ ...nodes) { this.children.push(...this.adopt(nodes)); }
  replaceChildren(/** @type {any[]} */ ...nodes) {
    for (const child of this.children) if (child instanceof Node) child.parent = null;
    this.children = this.adopt(nodes);
  }
  /** @returns {boolean} */
  get isConnected() { return this.tag === "body" || Boolean(this.parent && this.parent.isConnected); }
  getBoundingClientRect() { return { left: 0, top: 0, bottom: 0 }; }
  adopt(/** @type {any[]} */ nodes) { return nodes.map((n) => (n instanceof Node ? Object.assign(n, { parent: this }) : n)); }
  // Only by an attribute, such as "[hidden]".
  /** @returns {any} */
  closest(/** @type {string} */ selector) { return selector.slice(1, -1) in this.attributes ? this : this.parent && this.parent.closest(selector); }
  /** @returns {Node[]} */
  within() { return this.children.flatMap((c) => (c instanceof Node ? [c, ...c.within()] : [])); }
  contains(/** @type {any} */ node) { return this === node || this.within().includes(node); }
  querySelector(/** @type {string} */ selector) {
    if (selector[0] === "#") return this.within().find((node) => (node.id || node.attributes.id) === selector.slice(1)) || null;
    const [, key] = /^\[data-key="(.*)"\]$/.exec(selector) || [];
    return this.within().find((node) => key !== undefined && node.dataset.key === key) || null;
  }
  focus() { focused = this; }
  setSelectionRange(/** @type {number} */ start, /** @type {number} */ end) { Object.assign(this, { selectionStart: start, selectionEnd: end }); }
  remove() { this.parent?.replaceChildren(...this.parent.children.filter((/** @type {any} */ c) => c !== this)); }
}

// A board's tab whole: board.js, and its page's scripts in the context the host's messages reach.
function tab(/** @type {string} */ key, /** @type {(method: string, route: string, sent?: any) => Promise<any>} */ call, /** @type {any} */ saved = {}, /** @type {any} */ wiring = {}) {
  const root = new Node("body"), body = new Node("body"); // the view, and what it opens over itself
  const heard = /** @type {Set<Function>} the page's keydown listeners, which hear a key first */ (new Set());
  /** @type {any} */
  let kept = saved;
  /** @type {any} */
  let receive;
  /** @type {any} */
  let toView;
  /** @type {() => void} */
  let dispose = () => {};
  /** @type {(() => void)[]} */
  const timers = [];
  const context = vm.createContext({
    document: { createElement: (/** @type {string} */ tag) => new Node(tag), createTextNode: (/** @type {string} */ text) => text, get activeElement() { return focused; },
                getElementById: (/** @type {string} */ id) => (id === "root" ? root : root.querySelector(`#${id}`)), querySelectorAll: () => [], body,
                addEventListener: (/** @type {string} */ name, /** @type {Function} */ fn) => name === "keydown" && heard.add(fn),
                removeEventListener: (/** @type {string} */ _name, /** @type {Function} */ fn) => heard.delete(fn) },
    acquireVsCodeApi: () => ({ getState: () => kept, setState: (/** @type {any} */ state) => { kept = state; }, postMessage: (/** @type {any} */ message) => receive(message) }),
    addEventListener: (/** @type {string} */ _name, /** @type {any} */ heard) => { toView = heard; }, CSS: { escape: String }, setTimeout: (/** @type {() => void} */ run) => timers.push(run),
    clearTimeout: (/** @type {number} */ id) => { if (id) timers[id - 1] = () => {}; },
  });
  context.window = context;
  const listener = () => ({ dispose() {} });
  const panel = { title: "", visible: true, onDidChangeViewState: listener, onDidDispose: (/** @type {() => void} */ end) => { dispose = end; }, webview: {
    asWebviewUri: () => "", postMessage: (/** @type {any} */ data) => toView({ data }), onDidReceiveMessage: (/** @type {any} */ heard) => { receive = heard; } } };
  const { globalState = { get: () => undefined, update: async () => {} }, ...hooks } = wiring;
  const host = boardHost.create(/** @type {any} */ ({ extensionUri: {}, subscriptions: [], globalState }),
                                { call, state: () => null, openTask() {}, attach() {}, refresh: async () => {}, changed() {}, ...hooks });
  vscode.serializer.deserializeWebviewPanel(panel, { key });
  for (const file of ["ui.js", "board.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "media", file), "utf8"), context, { filename: file });
  }
  const find = (/** @type {string} */ data, /** @type {any} */ node = root) => node instanceof Node
    ? node.attributes["data-key"] === data ? node : node.children.map((c) => find(data, c)).find(Boolean) : null;
  const settle = async () => { for (let turn = 0; turn < 10; turn++) await new Promise((tick) => setImmediate(tick)); };
  // A key pressed where the focus is: heard by the page, then the control and what holds it, until one stops it.
  const pressKey = (/** @type {string} */ name) => {
    let stopped = false;
    const event = { key: name, target: focused, preventDefault() {}, stopPropagation() { stopped = true; } };
    for (const fn of [...heard]) if (!stopped) fn(event);
    for (let node = focused; node && !stopped; node = node.parent) node.on.keydown?.({ ...event, currentTarget: node });
  };
  return { host, panel, root, body, find, settle, timers, pressKey, state: () => kept, dispose: () => dispose() };
}

const privateRow = (/** @type {number} */ number, /** @type {string} */ title) => ({ item: `PVTI_${number}`, number, type: "ISSUE", title, body: `Body of ${title}`,
  repo: "solo/notes", status: "Backlog", status_id: "s0", labels: [], assignees: [], prs: [], actions: ["move"], sub: { total: 0, completed: 0 } });
const soloBoard = (/** @type {any[]} */ ...items) => ({ project: { key: "solo/4", title: "Lantern", repos: ["solo/notes"] },
  fields: { status: { options: [{ id: "s0", name: "Backlog" }] } }, items });

test("signing out with a private card open leaves nothing of the board in its tab; another refusal leaves it as shown", async (t) => {
  /** @type {any} */
  let answer = soloBoard(privateRow(8, "Behind a door"));
  const shown = tab("solo/4", async (_method, route) => {
    if (route === "/api/boards") return { boards: [], problems: [] };
    if (answer instanceof Error) throw answer;
    return structuredClone(answer);
  });
  t.after(shown.dispose);
  await shown.settle();
  shown.find("card-PVTI_8").on.click(); // its drawer opens, with the description
  await shown.settle();
  assert.match(shown.root.textContent, /Body of Behind a door/);
  assert.equal(shown.state().drawer, "PVTI_8");

  answer = Object.assign(new Error("GitHub did not answer"), { status: 409, body: {} });
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(shown.root.textContent, /GitHub did not answer.*Body of Behind a door/);

  answer = Object.assign(new Error("not signed in for a personal account's board"), { status: 409, body: { unreadable: true } });
  shown.host.boardChanged("solo/4"); // the deck's event for a sign-out, or for a sign-in GitHub revoked
  await shown.settle();
  assert.match(shown.root.textContent, /not signed in for a personal account's board/);
  assert.doesNotMatch(shown.root.textContent, /Behind a door/);
  assert.ok(!shown.panel.title.includes("Lantern") && !shown.state().drawer);
  await shown.host.send("solo/4", { command: "detail", item: "PVTI_8" }); // the host holds no card to answer with either
  shown.host.settingsChanged();
  assert.doesNotMatch(shown.root.textContent, /Behind a door/);

  answer = soloBoard(privateRow(7, "In the open")); // signed in again, for public repositories alone
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(shown.root.textContent, /In the open/);
  assert.doesNotMatch(shown.root.textContent, /Behind a door|not signed in/);
});

test("the drawer of a card that a narrower sign-in no longer shows closes with it", async (t) => {
  let answer = soloBoard(privateRow(7, "In the open"), privateRow(8, "Behind a door"));
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  shown.find("card-PVTI_8").on.click();
  await shown.settle();
  assert.match(shown.root.textContent, /Body of Behind a door/);
  answer = soloBoard(privateRow(7, "In the open"));
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(shown.root.textContent, /In the open/);
  assert.doesNotMatch(shown.root.textContent, /Behind a door/);
});

test("a move under way when the sign-in changes puts no card back, and one queued after it is not sent", async (t) => {
  const open = privateRow(7, "In the open"), hidden = { ...privateRow(8, "Behind a door"), actions: ["move", "priority"] };
  const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Ready" }, { id: "s2", name: "Done" }] }, priority: { options: [{ id: "p1", name: "High" }] } };
  const wide = { ...soloBoard(open, hidden), fields, signin: "wide" }, narrow = { ...soloBoard(open), fields, signin: "narrow" };
  const refused = Object.assign(new Error("not signed in for a personal account's board"), { status: 409, body: { unreadable: true } });
  for (const after of [[narrow], [refused], [refused, narrow]]) { // signed in for less, signed out, and both in turn
    /** @type {any} */
    let answer = wide;
    /** @type {any[]} */
    const sent = [];
    /** @type {((row: any) => void)[]} */
    const answered = [];
    const shown = tab("solo/4", async (method, route, body) => {
      if (method === "POST") {
        sent.push([route, body.status_id || body.option]);
        return new Promise((done) => answered.push((row) => done({ row, from: "s0" })));
      }
      if (route === "/api/boards") return { boards: [], problems: [] };
      if (answer instanceof Error) throw answer;
      return structuredClone(answer);
    });
    t.after(shown.dispose);
    await shown.settle();
    for (const asked of [{ command: "move", status_id: "s1" }, { command: "move", status_id: "s2" }, { command: "priority", option: "p1" }]) {
      shown.host.send("solo/4", { ...asked, item: hidden.item });
    }
    await shown.settle();
    const first = [["/api/board/move", "s1"]]; // the rest wait for it
    assert.deepEqual(sent, first);
    for (answer of after) {
      shown.host.boardChanged("solo/4");
      await shown.settle();
    }
    for (const done of answered) done({ ...hidden, status: "Ready", status_id: "s1", priority: "High", priority_id: "p1" });
    await shown.settle();
    assert.deepEqual(sent, first);
    assert.doesNotMatch(shown.root.textContent, /Behind a door/);
    shown.host.settingsChanged(); // drawn again, from what the host holds
    assert.doesNotMatch(shown.root.textContent, /Behind a door/);
    if (answer === narrow) { // the board shown now still takes a move
      const move = shown.host.send("solo/4", { command: "move", item: open.item, status_id: "s1" });
      await shown.settle();
      assert.deepEqual(sent.at(-1), ["/api/board/move", "s1"]);
      answered.at(-1)?.({ ...open, status: "Ready", status_id: "s1" });
      await move;
      shown.find("card-PVTI_7").on.click();
      assert.match(shown.root.textContent, /In the open/);
    }
  }
});

test("a board read in part says that its counts are of the cards read, and one read whole does not", async (t) => {
  const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Done" }] } };
  const parent = { number: 1, title: "Engine", repo: "solo/notes" };
  const epic = { ...privateRow(1, "Engine"), sub: { total: 3, completed: 1 } };
  const ready = { ...privateRow(2, "Art"), parent, flow: { state: "ready", blockers: [], batch: true } };
  const done = { ...privateRow(3, "Docs"), parent: { ...parent, number: 4 }, status: "Done", status_id: "s1" };
  let answer = { ...soloBoard(epic, ready, done), fields, partial: true };
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  const text = () => shown.root.textContent.replace(/\s+/g, " ");
  const labels = (/** @type {any} */ node = shown.root) => (node instanceof Node
    ? [node.attributes["aria-label"], ...node.children.flatMap(labels)].filter(Boolean) : []);
  assert.match(text(), /\b3\+ cards\b/);
  assert.match(text(), /Backlog 2\+ /);
  assert.ok(labels().includes("Backlog, at least 2 cards"), labels().join("; "));
  await shown.host.send("solo/4", { command: "filter", filter: { lanes: true } });
  await shown.settle();
  assert.match(text(), /1 ready of the cards read/);
  assert.match(text(), /1 epic with every card read in Done/);

  answer = { ...answer, partial: false };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(text(), /\b3 cards\b/);
  assert.match(text(), /1 epic with every card in Done/);
  assert.doesNotMatch(text(), /\d\+/);
  assert.ok(!labels().some((label) => label.includes("at least")));
});

test("View's grouping is kept in the tab under its value and the key an older build reads", async (t) => {
  const child = { ...privateRow(2, "Art"), parent: { number: 1, title: "Engine", repo: "solo/notes" } };
  const board = await filtering(t, () => soloBoard({ ...privateRow(1, "Engine"), sub: { total: 1, completed: 0 } }, child));
  const seen = () => [board.at("view-group").value, Boolean(board.at("view-readiness")), board.state().filter.group, board.state().filter.lanes];
  await board.view("group", "epic");
  assert.deepEqual(seen(), ["epic", true, "epic", true]);
  await board.view("group", "status");
  assert.deepEqual(seen(), ["status", false, "status", false]);
});

test("a tab saved with a grouping this build does not know still opens, grouped by the key beside it", async (t) => {
  const child = { ...privateRow(2, "Art"), parent: { number: 1, title: "Engine", repo: "solo/notes" } };
  const board = await filtering(t, () => soloBoard({ ...privateRow(1, "Engine"), sub: { total: 1, completed: 0 } }, child),
    { filter: { group: "size", lanes: true } });
  assert.equal(board.at("view-group").value, "epic");
  assert.equal(board.at("view-done").checked, true, "a view saved before Show done shows Done");
});

test("a readiness column of a board read in part counts the cards read, since a blocker past the cut moves a card out of it", async (t) => {
  const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Done" }] } };
  const epic = { ...privateRow(1, "Engine"), sub: { total: 2, completed: 0 } };
  const under = { parent: { number: 1, title: "Engine", repo: "solo/notes" } };
  const waiting = { ...privateRow(2, "Art"), ...under, flow: { state: "blocked", blockers: [{ repo: null, number: 3, state: "OPEN" }] } };
  const blocker = { ...privateRow(3, "Docs"), ...under, flow: { state: "ready", blockers: [] } };
  let answer = { ...soloBoard(epic, waiting), fields, partial: true };
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  await shown.host.send("solo/4", { command: "filter", filter: { lanes: true, readiness: true } });
  await shown.settle();
  const text = () => shown.root.textContent.replace(/\s+/g, " ");
  const columns = (/** @type {any} */ node = shown.root) => (node instanceof Node
    ? [node.attributes["aria-label"], ...node.children.flatMap(columns)].filter((label) => /, .*\bcards?\b/.test(label || "")) : []);
  assert.deepEqual(columns(), ["Waits elsewhere, 1 card read"]);
  assert.match(text(), /Waits elsewhere 1 read /);

  answer = { ...answer, items: [epic, waiting, blocker] };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.deepEqual(columns(), ["Ready, 1 card read", "Next, 1 card read"]);

  answer = { ...answer, partial: false };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.deepEqual(columns(), ["Ready, 1 card", "Next, 1 card"]);
  assert.doesNotMatch(text(), /\d read\b/);
});

test("an epic's counts on a board read in part are of the cards read, and may fall as more of it is read", async (t) => {
  const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Done" }] } };
  const epic = (/** @type {number} */ number, /** @type {string} */ title) => ({ ...privateRow(number, title), sub: { total: 2, completed: 0 } });
  const under = (/** @type {number} */ number) => ({ parent: { number, title: "Engine", repo: "solo/notes" } });
  const done = { status: "Done", status_id: "s1" };
  const waiting = { ...privateRow(2, "Art"), ...under(1), flow: { state: "blocked", blockers: [] } };
  const finished = { ...privateRow(5, "Docs"), ...under(4), ...done };
  let answer = { ...soloBoard(epic(1, "Engine"), waiting, epic(4, "Sound"), finished), fields, partial: true };
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  await shown.host.send("solo/4", { command: "filter", filter: { lanes: true } });
  await shown.settle();
  const text = () => shown.root.textContent.replace(/\s+/g, " ");
  assert.match(text(), /1 blocked of the cards read/);
  assert.match(text(), /1 epic with every card read in Done/);

  const ready = { ...waiting, flow: { state: "ready", blockers: [], batch: true } };
  const open = { ...privateRow(6, "Engine"), ...under(4) };
  answer = { ...answer, items: [epic(1, "Engine"), ready, epic(4, "Sound"), finished, open] };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(text(), /1 ready of the cards read/);
  assert.doesNotMatch(text(), /blocked|with every card/);

  answer = { ...answer, partial: false };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(text(), /1 ready/);
  assert.doesNotMatch(text(), /cards read/);
});

test("an epic's drawer on a board read in part does not say that a sub-issue it has not read is off the board", async (t) => {
  const epic = { ...privateRow(1, "Engine"), sub: { total: 3, completed: 0 } };
  const child = { ...privateRow(2, "Art"), parent: { number: 1, title: "Engine", repo: "solo/notes" } };
  let answer = { ...soloBoard(epic, child), partial: true };
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  shown.find("card-PVTI_1").on.click();
  await shown.settle();
  const text = () => shown.root.textContent.replace(/\s+/g, " ");
  assert.match(text(), /2 more not among the cards read\./);
  assert.doesNotMatch(text(), /not on this board/);

  answer = { ...answer, partial: false };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(text(), /2 more not on this board\./);
});

test("the count of items a sign-in may not read is a lower bound on a board read in part", async (t) => {
  let answer = { ...soloBoard(privateRow(7, "In the open")), hidden: { count: 1, widen: false }, partial: true };
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer)));
  t.after(shown.dispose);
  await shown.settle();
  assert.match(shown.root.textContent, /At least 1 item from a private repository can't be shown\./);

  answer = { ...answer, partial: false };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  assert.match(shown.root.textContent, /1 item from a private repository can't be shown\./);
  assert.doesNotMatch(shown.root.textContent, /At least/);
});

test("Run sends the place that was chosen, exactly as the deck listed it, and none to a deck that lists none", async (t) => {
  const code = { project: "app", path: "/src/app", repo: "o/app" }, plans = { project: "plans", path: "/src/plans", repo: "solo/notes" };
  /** @type {any[]} */
  const sent = [];
  /** @type {string[]} */
  let offered = [];
  let press = 0;
  Object.assign(vscode, { ProgressLocation: {} });
  Object.assign(vscode.window, {
    withProgress: (/** @type {any} */ _options, /** @type {() => any} */ work) => work(), showInformationMessage: async () => undefined,
    showWarningMessage: async (/** @type {string} */ _text, /** @type {any} */ _modal, /** @type {string[]} */ ...labels) => { offered = labels; return labels[press]; },
  });
  const board = { ...soloBoard({ ...privateRow(8, "Sort the plan"), actions: ["dev"] }), destinations: { "solo/notes": { dev: [code, plans] } } };
  /** @type {any} */
  let answer = board;
  const shown = tab("solo/4", async (method, route, body) => {
    if (method === "POST") sent.push([route, body]);
    return method === "POST" ? { id: 3, title: "Sort the plan", issue: { number: 9 } } : route === "/api/boards" ? { boards: [], problems: [] } : structuredClone(answer);
  });
  t.after(shown.dispose);
  await shown.settle();
  const run = () => shown.host.send("solo/4", { command: "run", item: "PVTI_8", kind: "dev" });
  for (press of [0, 1, 2]) await run(); // the default, the private checkout, and Cancel
  assert.deepEqual(offered, ["Implement #8", "Implement #8 in plans"]);
  answer = { ...board, destinations: undefined };
  shown.host.boardChanged("solo/4");
  await shown.settle();
  press = 0;
  await run();
  const item = { item: "PVTI_8", kind: "dev" };
  assert.deepEqual(sent, [{ ...item, destination: code }, { ...item, destination: plans }, item].map((body) => ["/api/board/run", body]));
  assert.deepEqual(offered, ["Implement #8"]);
});

const click = { stopPropagation() {} };
// A board's tab as a person filters it: its toolbar's controls, the filters applied and the cards shown.
async function filtering(/** @type {any} */ t, /** @type {(route: string) => any} */ board, /** @type {any} */ saved = {}, /** @type {any} */ wiring = {}) {
  const shown = tab("solo/4", async (_method, route) => (route === "/api/boards"
    ? { boards: [{ key: "solo/4", title: "Lantern" }, { key: "solo/5", title: "Bare" }], problems: [] } : structuredClone(board(route))), saved, wiring);
  t.after(shown.dispose);
  await shown.settle();
  const at = (/** @type {string} */ key) => /** @type {any} */ (shown.root.querySelector(`[data-key="${key}"]`));
  const keys = (/** @type {string} */ start) => shown.root.within().map((node) => node.dataset.key || "").filter((key) => key.startsWith(start));
  const press = async (/** @type {string} */ key) => { at(key).on.click(click); await shown.settle(); };
  // A filter takes a value: its select holds it, or the checkbox for it is ticked, or unticked.
  const choose = async (/** @type {string} */ key, /** @type {string} */ value) => {
    const box = at(`filter-${key}-${value}`);
    Object.assign(box || at(`filter-${key}`), box ? { checked: !box.checked } : { value });
    (box || at(`filter-${key}`)).on.change();
    await shown.settle();
  };
  // One of View's controls: its select takes a value, its checkboxes true or false.
  const view = async (/** @type {string} */ key, /** @type {any} */ value) => {
    Object.assign(at(`view-${key}`), typeof value === "boolean" ? { checked: value } : { value });
    at(`view-${key}`).on.change();
    await shown.settle();
  };
  const panel = () => /** @type {any} */ (shown.root.within().find((node) => node.attributes.id === at("filters").attributes["aria-controls"]));
  const seen = () => ({
    cards: keys("card-").map((key) => Number(key.replace("card-PVTI_", ""))).sort(),
    count: (/(\d+(?: of \d+)?) cards?\b/.exec(shown.root.textContent) || [])[1],
    applied: keys("applied-").map((key) => at(key).textContent.trim()), button: at("filters").textContent.trim().replace(/\s+/g, " "),
    open: [at("filters").attributes["aria-expanded"], !("hidden" in panel().attributes)],
  });
  // Escape pressed with the focus on `node`: each element from it up to the root hears it, as a page bubbles it.
  const escape = (/** @type {any} */ node) => {
    const event = { key: "Escape", target: node, defaultPrevented: false, preventDefault() { this.defaultPrevented = true; } };
    const above = [shown.root, ...shown.root.within()].filter((other) => other.contains(node)).reverse();
    for (const heard of above) heard.on.keydown?.(event);
  };
  return { ...shown, webview: shown.panel.webview, at, keys, press, choose, view, seen, escape };
}

const filterRows = [
  { ...privateRow(1, "Red lamp"), assignees: ["sam"], milestone: "Beta", priority: "High" },
  { ...privateRow(2, "Red door"), milestone: "Beta", priority: "Low" },
  { ...privateRow(3, "Red roof"), assignees: ["sam"], milestone: "1.0" },
  { ...privateRow(4, "Blue lamp"), assignees: ["sam"], milestone: "Beta" }];
const filterBoard = { ...soloBoard(...filterRows), viewer: "sam",
  fields: { status: { options: [{ id: "s0", name: "Backlog" }] }, priority: { options: [{ id: "p1", name: "High" }, { id: "p2", name: "Low" }] } } };

test("filters chosen and then collapsed stay in view, and removing one or clearing them keeps the cards and count agreeing", async (t) => {
  const board = await filtering(t, () => filterBoard, { filter: { q: "red" } });
  assert.deepEqual(board.seen(), { cards: [1, 2, 3], count: "3 of 4", applied: [], button: "Filters", open: ["false", false] });
  await board.press("filters");
  await board.choose("assignee", "me");
  await board.choose("milestone", "Beta");
  const both = { cards: [1], count: "1 of 4", applied: ["Assignee: Me (sam)", "Milestone: Beta"], button: "Filters 2" };
  assert.deepEqual(board.seen(), { ...both, open: ["true", true] });
  await board.press("filters");
  assert.deepEqual(board.seen(), { ...both, open: ["false", false] });
  assert.equal(board.at("board-search").attributes.value, "red");

  board.at("applied-assignee-me").focus();
  await board.press("applied-assignee-me");
  assert.deepEqual(board.seen(), { cards: [1, 2], count: "2 of 4", applied: ["Milestone: Beta"], button: "Filters 1", open: ["false", false] });
  assert.equal(focused, board.at("applied-milestone-Beta"), "the focus goes to the selection beside the one removed");
  await board.press("filters-clear");
  assert.deepEqual(board.seen(), { cards: [1, 2, 3, 4], count: "4", applied: [], button: "Filters", open: ["false", false] });
  assert.equal(focused, board.at("filters"));
  assert.equal(board.at("filters-clear"), null);
});

test("a board grouped by epic is sent with each card once, and still draws it in its band and its epic's drawer", async (t) => {
  const parent = { number: 1, title: "Engine", repo: "solo/notes" };
  const epic = { ...privateRow(1, "Engine"), sub: { total: 2, completed: 1 } };
  const board = await filtering(t, () => soloBoard(epic, { ...privateRow(2, "Art"), parent }, { ...privateRow(3, "Docs"), parent, state: "CLOSED" }), { filter: { group: "epic" } });
  const post = board.webview.postMessage;
  let sent = "";
  board.webview.postMessage = (/** @type {any} */ data) => { sent = JSON.stringify(data.view); post(JSON.parse(JSON.stringify(data))); };
  board.host.settingsChanged();
  for (const number of [2, 3]) assert.equal(sent.split(`"item":"PVTI_${number}","number":${number},"type"`).length, 2, `card ${number}`);
  assert.deepEqual(board.keys("card-"), ["card-PVTI_2", "card-PVTI_3"]);
  await board.press("lane-solo/notes#1");
  assert.deepEqual(board.keys("drawer-sub-"), ["drawer-sub-PVTI_2", "drawer-sub-PVTI_3"]);
  assert.match(board.root.textContent, /#3 Docs\s+Closed · Backlog/);
  await board.press("drawer-sub-PVTI_2");
  assert.equal(board.at("drawer-parent").textContent.trim(), "#1 Engine");
});

test("a filter holding several values shows and counts each, and each is removed by itself", async (t) => {
  const board = await filtering(t, () => filterBoard);
  const post = board.webview.postMessage;
  /** @type {any} */
  let last;
  board.webview.postMessage = (/** @type {any} */ data) => { last = data; post(data); };
  board.host.settingsChanged();
  last.view.filter = { ...last.view.filter, milestone: ["Beta", "1.0"], priority: ["High"] };
  post(last);
  assert.deepEqual(board.seen().applied, ["Priority: High", "Milestone: Beta", "Milestone: 1.0"]);
  assert.equal(board.seen().button, "Filters 3");
  board.at("applied-milestone-Beta").on.click(click);
  const { milestone, priority } = board.state().filter;
  assert.deepEqual([[...milestone], [...priority]], [["1.0"], ["High"]]);
});

test("an answer for an earlier filter, arriving before the last one's, loses no selection made since", async (t) => {
  const board = await filtering(t, () => filterBoard);
  const post = board.webview.postMessage;
  /** @type {any[]} */
  const answers = [];
  board.webview.postMessage = (/** @type {any} */ data) => answers.push(data);
  await board.choose("assignee", "me");
  await board.choose("milestone", "Beta");
  post(answers.shift()); // for the assignee alone
  assert.deepEqual(board.seen().applied, ["Assignee: Me (sam)", "Milestone: Beta"]);
  await board.choose("priority", "High");
  for (const answer of answers) post(answer);
  assert.deepEqual(board.seen().applied, ["Assignee: Me (sam)", "Priority: High", "Milestone: Beta"]);
  assert.deepEqual(board.seen().cards, [1]);
});

test("the search field's limit of 200 characters does not count the spaces around the query", async (t) => {
  const title = "a".repeat(200);
  const board = await filtering(t, () => soloBoard(privateRow(1, `${title.slice(1)}b`), privateRow(2, title)));
  // Text put into the field whole, with the caret after it, and the wait after it over.
  const enter = async (/** @type {string} */ value) => {
    const search = Object.assign(board.at("board-search"), { value, selectionStart: value.length });
    search.on.input();
    board.timers.at(-1)?.();
    await board.settle();
  };
  await enter(` ${title}`);
  assert.deepEqual(board.seen().cards, [2], "the last character still counts");
  assert.equal(board.at("board-search").attributes.value.trim(), title);
  await enter(`  ${title}tail  `);
  assert.equal(board.state().filter.q, title);
  const search = board.at("board-search");
  assert.equal(search.attributes.value, title, "the field shows what the board matches by");
  Object.assign(search, { value: `x${title}`, selectionStart: 1 }); // typed at the start of a full field
  search.on.input();
  assert.deepEqual([search.value, search.selectionStart], [`x${title.slice(1)}`, 1], "the caret stays where it was typed");
});

test("spaces in a query still being typed stay in the field", async (t) => {
  const board = await filtering(t, () => filterBoard);
  const search = Object.assign(board.at("board-search"), { value: " red " });
  search.on.input();
  assert.equal(search.value, " red ");
});

test("opening or closing Filters keeps the search text not yet applied", async (t) => {
  const board = await filtering(t, () => filterBoard);
  const search = board.at("board-search");
  search.value = "lamp";
  search.on.input(); // the page's timers never fire here, so the text is still waiting
  for (const open of ["true", "false"]) {
    await board.press("filters");
    assert.equal(board.seen().open[0], open);
    assert.equal(board.at("board-search"), search);
    assert.equal(search.value, "lamp");
  }
});

test("Escape closes the filters from Clear filters or a card, not while it closes a card or clears the search", async (t) => {
  const board = await filtering(t, () => filterBoard);
  const openWithFocus = async (/** @type {string} */ key) => {
    if (board.seen().open[0] !== "true") await board.press("filters");
    board.at(key).focus();
    return board.at(key);
  };
  await board.press("filters");
  await board.choose("assignee", "me");
  for (const key of ["filters-clear", "card-PVTI_1", "board-search"]) {
    board.escape(await openWithFocus(key));
    assert.deepEqual(board.seen().open, ["false", false], key);
    assert.equal(focused, board.at("filters"), key);
  }
  const search = await openWithFocus("board-search");
  search.value = "lamp";
  board.escape(search); // the field's own Escape clears it
  assert.equal(board.seen().open[0], "true");

  await board.press("card-PVTI_1");
  const drawer = board.root.within().find((node) => node.attributes.role === "dialog");
  board.escape(drawer);
  assert.equal(board.state().drawer, "");
  assert.equal(board.seen().open[0], "true");
});

// The checkboxes of Status and Stands, which every board with a Status field has.
const always = ["filter-status-Backlog", "filter-status-", ...["ready", "blocked", "parked", "guarded", "owner", "untriaged"].map((stands) => `filter-stands-${stands}`)];

test("a filter the board offers no choice for is absent and hides no card, and its selection applies again where there is one", async (t) => {
  const bare = { ...soloBoard(privateRow(5, "Plain"), privateRow(6, "Simple")), project: { key: "solo/5", title: "Bare", repos: ["solo/notes"] } };
  const saved = { priority: "High", milestone: "Beta" };
  const board = await filtering(t, (route) => (route.endsWith("number=5") ? bare : filterBoard), { filter: { milestone: "Beta" } });
  assert.deepEqual(board.keys("filter-"), ["filter-assignee", ...always, "filter-priority-High", "filter-priority-Low", "filter-priority-",
                                               "filter-milestone-1.0", "filter-milestone-Beta", "filter-milestone-"]);
  assert.deepEqual(board.seen().cards, [1, 2, 4]);
  await board.host.send("solo/4", { command: "filter", filter: saved });
  assert.deepEqual(board.seen().applied, ["Priority: High", "Milestone: Beta"]);
  assert.deepEqual(board.seen().cards, [1]);

  board.at("board-pick").value = "solo/5";
  board.at("board-pick").on.change();
  await board.settle();
  assert.deepEqual(board.keys("filter-"), ["filter-assignee", ...always]);
  assert.deepEqual(board.seen(), { cards: [5, 6], count: "2", applied: [], button: "Filters", open: ["false", false] });
  assert.equal(board.at("aside").parent.textContent.trim().replace(/\s+/g, " "), 'This board has no priorities, so the priority filter is set aside: "High". '
    + 'This board has no milestones, so the milestone filter is set aside: "Beta". Remove from the filters');
  await board.host.send("solo/5", { command: "pick", key: "solo/4" });
  await board.settle();
  assert.deepEqual([board.seen().cards, board.seen().applied], [[1], ["Priority: High", "Milestone: Beta"]]);
});

test("values that left the board are set aside and named, each filter's by itself, and go together when asked", async (t) => {
  const filter = { kind: ["decision"], priority: ["High", "Soon"], milestone: ["Alpha", "Beta", "Old"], epic: ["solo/notes#9", ""] };
  const parent = { number: 1, title: "Lamps", repo: "solo/notes" };
  const rows = [{ ...filterRows[0], kind: "research" }, { ...filterRows[1], parent }, ...filterRows.slice(2)];
  const board = await filtering(t, () => ({ ...filterBoard, items: rows }), { filter });
  const said = () => board.at("aside")?.parent.textContent.replace(/\s+/g, " ").trim();
  assert.deepEqual([board.seen().cards, board.seen().applied], [[], ["Priority: High", "Milestone: Beta", "Epic: No epic"]], "#1 is an epic");
  assert.equal(said(), 'This board has no kind named "Decision" now, so the filter leaves it out. This board has no priority named "Soon" now, so the filter leaves it out. '
    + 'This board has no milestone named "Alpha" or "Old" now, so the filter leaves them out. This board has no epic named "solo/notes#9" now, so the filter leaves it out. Remove from the filters');
  await board.press("aside");
  const held = board.state().filter;
  assert.deepEqual([said(), focused, ...["kind", "priority", "milestone", "epic"].map((key) => [...held[key]])], [undefined, board.at("filters"), [], ["High"], ["Beta"], [""]]);
});

test("milestones are ticked and unticked like areas, with No milestone last, and each is removed by itself", async (t) => {
  const board = await filtering(t, () => ({ ...filterBoard, items: [...filterRows, privateRow(5, "Plain")] }));
  await board.press("filters");
  for (const value of ["Beta", "1.0", ""]) await board.choose("milestone", value);
  assert.deepEqual([board.seen().cards, board.seen().applied], [[1, 2, 3, 4, 5], ["Milestone: Beta", "Milestone: 1.0", "Milestone: No milestone"]]);
  await board.press("applied-milestone-Beta");
  assert.deepEqual([board.seen().cards, board.seen().button], [[3, 5], "Filters 2"]);
  await board.choose("milestone", "1.0");
  assert.deepEqual([board.seen().cards, [...board.state().filter.milestone]], [[5], [""]]);
  await board.press("filters-clear");
  assert.deepEqual([board.seen().cards.length, [...board.state().filter.milestone]], [5, []]);
});

test("the filters stay scrolled where they were as a value is ticked", async (t) => {
  const board = await filtering(t, () => filterBoard);
  await board.press("filters");
  board.at("filters-controls").scrollTop = 120;
  board.at("checks-milestone").scrollTop = 30;
  await board.choose("milestone", "Beta");
  assert.deepEqual(["filters-controls", "checks-milestone", "checks-priority"].map((key) => board.at(key).scrollTop || 0), [120, 30, 0]);
});

test("on a board read in part, a milestone no card read has is said to be missing from those alone", async (t) => {
  const board = await filtering(t, () => ({ ...filterBoard, partial: true }), { filter: { milestone: "Alpha", priority: "Soon" } });
  assert.match(board.at("aside").parent.textContent, /^This board has no priority named "Soon" now.*The cards read so far have no milestone named "Alpha" now, so the filter leaves it out\./);
});

test("Escape collapses the filters and returns the focus; a refresh and a reopened tab keep them as they were", async (t) => {
  const board = await filtering(t, () => filterBoard);
  await board.press("filters");
  await board.choose("priority", "Low");
  board.host.boardChanged("solo/4");
  await board.settle();
  assert.deepEqual(board.seen().open, ["true", true]);
  const again = await filtering(t, () => filterBoard, structuredClone(board.state()));
  assert.deepEqual(again.seen(), { cards: [2], count: "1 of 4", applied: ["Priority: Low"], button: "Filters 1", open: ["true", true] });
  again.at("filter-priority-Low").focus();
  again.escape(again.at("filter-priority-Low"));
  assert.deepEqual(again.seen().open, ["false", false]);
  assert.equal(focused, again.at("filters"));
});

// Two epics, one of them finished, and more cards in the completed column than each of its limits shows. `done` names that column.
function finishedWork(/** @type {string} */ done = "Done", /** @type {any} */ more = {}) {
  const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: done }] } };
  const under = (/** @type {number} */ number) => ({ parent: { number, title: `Epic ${number}`, repo: "solo/notes" } });
  const closed = { status: done, status_id: "s1", state: "CLOSED" };
  const many = (/** @type {number} */ from, /** @type {number} */ count, /** @type {any} */ extra) =>
    Array.from({ length: count }, (_, n) => ({ ...privateRow(from + n, "Over"), ...closed, ...extra }));
  return { ...soloBoard({ ...privateRow(1, "Engine"), sub: { total: 6, completed: 5 } }, { ...privateRow(2, "Sound"), sub: { total: 1, completed: 1 } },
    { ...privateRow(3, "Art"), ...under(1), state: "OPEN", flow: { state: "ready", blockers: [], batch: true, why: null } },
    ...many(10, 5, under(1)), ...many(20, 1, under(2)), ...many(30, 17, {})), fields, ...more };
}
const columnsOf = (/** @type {any} */ board) => board.root.within().map((/** @type {any} */ node) => node.attributes["aria-label"] || "")
  .filter((/** @type {string} */ label) => /, \d+ cards?$/.test(label));

test("Show done hides the completed column, flat and in each epic's band, and showing it brings back its limits and what was expanded", async (t) => {
  /** @type {string[]} */
  const asked = [];
  const board = await filtering(t, (route) => { asked.push(route); return finishedWork(); });
  const done = () => board.seen().cards.filter((card) => card >= 10).length;
  const link = (/** @type {RegExp} */ text) => /** @type {any} */ (board.root.within().find((node) => node.tag === "button" && text.test(node.textContent)));
  const toggled = async () => {
    await board.view("done", false);
    const hidden = [done(), columnsOf(board).some((/** @type {string} */ label) => label.startsWith("Done")), /Done hidden/.test(board.root.textContent)];
    await board.view("done", true);
    assert.doesNotMatch(board.root.textContent, /Done hidden/);
    return hidden;
  };
  assert.equal(done(), 20);
  assert.deepEqual(await toggled(), [0, false, true]);
  assert.equal(done(), 20);
  link(/Show all 23/).on.click(click);
  await board.settle();
  assert.deepEqual([await toggled(), done()], [[0, false, true], 23]);
  assert.ok(link(/Show the newest 20/));

  await board.view("group", "epic");
  const grouped = () => [columnsOf(board), done(), Boolean(link(/^Show all 5$/)), /1 epic with every card in Done/.test(board.root.textContent)];
  const before = grouped();
  assert.deepEqual(before.slice(1), [6, true, true]);
  link(/^Show all 5$/).on.click(click);
  await board.settle();
  assert.deepEqual([await toggled(), done()], [[0, false, true], 8]);
  await board.view("done", false);
  assert.match(board.root.textContent, /1 epic with every card in Done is hidden/);
  assert.match(board.root.textContent, /5\/6/, "the epic's progress still counts its finished tickets");
  assert.ok(link(/Run ready \(1\)/) && link(/Keep going/));
  await board.press("lanes-finished"); // Show done, from the line that says the epic is hidden
  assert.equal(board.at("view-done").checked, true);
  assert.equal(asked.length, 1, "nothing is read again or written");
});

test("By readiness is offered only with the board grouped, hides its Done too, and takes no drop", async (t) => {
  const board = await filtering(t, () => finishedWork(), { filter: { readiness: true } });
  assert.equal(board.at("view-readiness"), null);
  await board.view("group", "epic");
  assert.equal(board.at("view-readiness").checked, true);
  const band = () => board.root.within().filter((node) => node.tag === "section" && node.attributes.class === "column" && /^(Ready|Done), [15] card/.test(node.attributes["aria-label"]));
  assert.deepEqual(band().map((node) => [node.attributes["aria-label"], Object.keys(node.on)]), [["Ready, 1 card", []], ["Done, 5 cards", []]]);
  await board.view("done", false);
  assert.deepEqual(band().map((node) => [node.attributes["aria-label"], Object.keys(node.on)]), [["Ready, 1 card", []]]);
  await board.view("readiness", false);
  assert.ok(board.root.within().some((node) => node.attributes["aria-label"] === "Backlog, 1 card" && node.on.drop), "a Status column takes one");
});

test("Clear filters leaves View's choices, and a filter leaves Show done as it was", async (t) => {
  const board = await filtering(t, () => finishedWork());
  await board.view("group", "epic");
  await board.view("readiness", true);
  await board.view("done", false);
  await board.choose("epic", "solo/notes#1");
  await board.press("filters-clear");
  const { epic, group, readiness, showDone } = board.state().filter;
  assert.deepEqual([[...epic], group, readiness, showDone], [[], "epic", true, false]);
  assert.equal(board.seen().button, "Filters", "View's choices are not counted as filters");
});

test("the line of finished epics stays while the filter names only an epic that left the board", async (t) => {
  const folded = async (/** @type {string} */ epic) => (await filtering(t, () => finishedWork(), { filter: { group: "epic", epic } })).at("lanes-finished")?.textContent.trim();
  assert.deepEqual([await folded("solo/notes#99"), await folded("solo/notes#2")], ["Show", undefined]);
});

// Tickets in two columns, two of them with an issue type.
const standsFlow = (/** @type {string} */ state, more = {}) => ({ flow: { state, guarded: false, needs_owner: false, blockers: [], untracked: [], ...more } });
const standsBoard = { ...filterBoard, fields: { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "In progress" }] } },
  items: [{ ...privateRow(1, "Draw the map"), ...standsFlow("ready"), issue_type: "Bug" },
          { ...privateRow(2, "Light the map"), ...standsFlow("ready", { blockers: [{ number: 1, state: "OPEN" }] }), issue_type: "Feature" },
          { ...privateRow(3, "Name the map"), ...standsFlow("", { needs_owner: true }), status: "In progress", status_id: "s1" }] };

test("Status, Stands and Type are ticked with the others, each tick has its chip, and Clear filters empties all three", async (t) => {
  const board = await filtering(t, () => standsBoard, { filter: { kind: [], milestone: "" } });
  await board.press("filters");
  assert.deepEqual([board.seen().cards, board.keys("filter-type-")], [[1, 2, 3], ["filter-type-Bug", "filter-type-Feature", "filter-type-"]]);
  await board.choose("stands", "blocked");
  assert.deepEqual([board.seen().cards, board.seen().applied], [[2], ["Stands: Blocked"]], "labelled ready, but #1 is still open");
  await board.choose("stands", "owner");
  await board.choose("status", "In progress");
  assert.deepEqual([board.seen().cards, board.seen().applied], [[3], ["Status: In progress", "Stands: Blocked", "Stands: Waits for the owner"]]);
  assert.deepEqual(columnsOf(board), ["Backlog, 0 cards", "In progress, 1 card"]);
  await board.choose("type", "");
  assert.deepEqual([board.seen().cards, board.seen().button, board.seen().applied.at(-1)], [[3], "Filters 4", "Type: No type"]);
  await board.press("filters-clear");
  const held = board.state().filter;
  assert.deepEqual([board.seen().cards, ...["status", "stands", "type"].map((key) => [...held[key]])], [[1, 2, 3], [], [], []]);
});

test("a Status or a type that the board lacks is set aside by name", async (t) => {
  const saved = { filter: { status: ["Shipped"], type: ["Chore"] } };
  const board = await filtering(t, () => ({ ...standsBoard, partial: true }), saved);
  assert.match(board.at("aside").parent.textContent, /^This board has no status named "Shipped" now.*The cards read so far have no type named "Chore" now/);
  const plain = await filtering(t, () => ({ ...filterBoard, fields: {} }), saved);
  assert.match(plain.at("aside").parent.textContent, /^This board has no Status field, so the status filter is set aside: "Shipped"\. This board has no issue types, so the type filter is set aside: "Chore"\./);
});

test("a card that leaves the ticked columns, places or types hands the focus to Filters", async (t) => {
  for (const [filter, change] of /** @type {[any, any][]} */ ([[{ status: ["Backlog"] }, { status: "In progress", status_id: "s1" }], [{ stands: ["ready"] }, standsFlow("parked")],
                                                               [{ type: ["Bug"] }, { issue_type: "Feature" }]])) {
    const answer = structuredClone(standsBoard);
    // Another card keeps the type, so the filter stays in force once the first one leaves it.
    Object.assign(answer.items[2], { issue_type: "Bug" });
    const board = await filtering(t, () => answer, { filter });
    board.at("card-PVTI_1").focus();
    Object.assign(answer.items[0], change);
    board.host.boardChanged("solo/4");
    await board.settle();
    assert.deepEqual([board.seen().cards.includes(1), focused], [false, board.at("filters")]);
  }
});

test("a card given a priority the filter leaves out hands the focus to Filters", async (t) => {
  const answer = structuredClone(filterBoard);
  const board = await filtering(t, () => answer, { filter: { priority: ["High"] } });
  board.at("card-PVTI_1").focus();
  answer.items[0].priority = "Low";
  board.host.boardChanged("solo/4");
  await board.settle();
  assert.deepEqual([board.seen().cards, focused], [[], board.at("filters")]);
});

test("a renamed completed column is the one Show done hides, and an empty board keeps its other columns", async (t) => {
  const board = await filtering(t, () => finishedWork("Shipped", { done_status: "Shipped" }));
  assert.deepEqual(columnsOf(board), ["Backlog, 3 cards", "Shipped, 23 cards"]);
  assert.equal(board.seen().cards.filter((card) => card >= 10).length, 20, "its limit applies");
  await board.view("done", false);
  assert.deepEqual(columnsOf(board), ["Backlog, 3 cards"]);
  assert.match(board.root.textContent, /Shipped hidden/);

  const empty = await filtering(t, () => ({ ...finishedWork(), items: [] }), { filter: { showDone: false } });
  assert.deepEqual(columnsOf(empty), ["Backlog, 0 cards"]);
  await empty.view("group", "epic");
  assert.match(empty.root.textContent, /No cards outside Done match\./);
  await empty.view("done", true);
  await empty.view("group", "status");
  assert.deepEqual(columnsOf(empty), ["Backlog, 0 cards", "Done, 0 cards"]);
});

test("View's choices come back after a refresh, a reload and a tab closed and opened again, for each board its own", async (t) => {
  const kept = new Map();
  const globalState = { get: (/** @type {string} */ key) => kept.get(key), update: async (/** @type {string} */ key, /** @type {any} */ value) => { kept.set(key, structuredClone(value)); } };
  const open = (/** @type {any} */ saved = {}) => filtering(t, () => finishedWork(), saved, { globalState });
  const seen = (/** @type {any} */ board) => [board.at("view-group").value, board.at("view-readiness")?.checked, board.at("view-done").checked];
  const board = await open();
  await board.view("group", "epic");
  await board.view("readiness", true);
  await board.view("done", false);
  await board.choose("epic", "solo/notes#1");
  board.host.boardChanged("solo/4");
  await board.settle();
  assert.deepEqual(seen(board), ["epic", true, false]);
  assert.deepEqual(seen(await open(structuredClone(board.state()))), ["epic", true, false]);
  const again = await open();
  assert.deepEqual([seen(again), again.seen().applied], [["epic", true, false], []], "a new tab has the view, not the filters");
  // A tab with a state of its own opens as that says, also one saved before Show done.
  assert.deepEqual(seen(await open({ filter: { lanes: false } })), ["status", undefined, true]);
  assert.deepEqual([...kept.values()].map((boards) => Object.keys(boards)), [["solo/4"]]);
});

// What a board's View controls show: the grouping, By readiness where it is offered, and Show done.
const viewed = (/** @type {any} */ board) => [board.at("view-group").value, board.at("view-readiness")?.checked, board.at("view-done").checked];
// globalState as VS Code keeps it, and what is in it.
function memento() {
  const kept = new Map();
  return { kept, globalState: { get: (/** @type {string} */ key) => kept.get(key),
                                update: async (/** @type {string} */ key, /** @type {any} */ value) => { kept.set(key, structuredClone(value)); } } };
}

test("another board picked in a tab opens with its own View choices, under the tab's filters", async (t) => {
  const { kept, globalState } = memento();
  const closed = { group: "status", lanes: false, readiness: false, showDone: true, compact: false };
  await globalState.update("finkydeck.boardDisplays", { "solo/5": closed });
  const board = await filtering(t, () => finishedWork(), {}, { globalState });
  await board.view("group", "epic");
  await board.view("done", false);
  await board.choose("epic", "solo/notes#1");
  const source = { group: "epic", lanes: true, readiness: false, showDone: false, compact: false };
  const pickBoard = async (/** @type {string} */ key) => {
    board.at("board-pick").value = key;
    board.at("board-pick").on.change();
    await board.settle();
  };
  await pickBoard("solo/5");
  assert.deepEqual([viewed(board), board.seen().applied.length], [["status", undefined, true], 1]);
  assert.deepEqual([board.state().key, board.state().filter.showDone, [...board.state().filter.epic]], ["solo/5", true, ["solo/notes#1"]]);
  await board.press("filters-clear"); // the next change the tab sends is built on this board's choices
  const views = () => Object.values(kept.get("finkydeck.boardDisplays"));
  assert.deepEqual(views(), [closed, source]);
  await pickBoard("solo/4");
  assert.deepEqual([viewed(board), views()], [["epic", false, false], [closed, source]]);
});

test("a search sent before a picked board's reply arrives keeps that board's View choices, and the search", async (t) => {
  const { kept, globalState } = memento();
  const closed = { group: "status", lanes: false, readiness: false, showDone: true, compact: false };
  await globalState.update("finkydeck.boardDisplays", { "solo/5": closed });
  const board = await filtering(t, () => finishedWork(), {}, { globalState });
  await board.view("group", "epic");
  await board.view("done", false);
  const post = board.webview.postMessage;
  /** @type {any[]} */
  const held = [];
  board.webview.postMessage = (/** @type {any} */ data) => held.push(data);
  board.at("board-pick").value = "solo/5";
  board.at("board-pick").on.change();
  board.at("board-search").value = "a";
  board.at("board-search").on.input();
  board.timers.at(-1)?.(); // the search's pause ends
  await board.settle();
  board.webview.postMessage = post;
  for (const data of held) post(data);
  await board.settle();
  assert.deepEqual(kept.get("finkydeck.boardDisplays")["solo/5"], closed);
  assert.deepEqual([viewed(board), board.at("board-search").attributes.value, board.state().filter.q, board.state().filter.showDone], [["status", undefined, true], "a", "a", true]);
});

test("a search sent while a board is picked twice over stays in the field, the saved filter and the cards", async (t) => {
  const board = await filtering(t, () => finishedWork());
  const post = board.webview.postMessage;
  /** @type {any[]} */
  const held = [];
  board.webview.postMessage = (/** @type {any} */ data) => held.push(data);
  for (const key of ["solo/5", "solo/4", "solo/5"]) {
    board.at("board-pick").value = key;
    board.at("board-pick").on.change();
  }
  board.at("board-search").value = "Art";
  board.at("board-search").on.input();
  board.timers.at(-1)?.(); // the search's pause ends
  await board.settle();
  board.webview.postMessage = post;
  for (const data of held) post(data);
  await board.settle();
  assert.deepEqual([board.at("board-search").attributes.value, board.state().filter.q, columnsOf(board)], ["Art", "Art", ["Backlog, 1 card", "Done, 0 cards"]]);
});

test("a restored tab's View choices are kept for the board's next tab, with no control changed", async (t) => {
  const { globalState } = memento();
  const restored = await filtering(t, () => finishedWork(), { filter: { lanes: true, readiness: true } }, { globalState });
  restored.dispose();
  assert.deepEqual(viewed(await filtering(t, () => finishedWork(), {}, { globalState })), ["epic", true, true]);
});

test("by readiness, the line for finished epics says Done, not the Status a closed card may not have", async (t) => {
  const under = { parent: { number: 1, title: "Engine", repo: "solo/notes" } };
  const items = [{ ...privateRow(1, "Engine"), sub: { total: 1, completed: 1 } }, { ...privateRow(2, "Art"), ...under, state: "CLOSED" }];
  const board = await filtering(t, () => finishedWork("Shipped", { done_status: "Shipped", items }), { filter: { group: "epic", readiness: true } });
  assert.match(board.root.textContent, /Every epic here has all its cards in Done\..*1 epic with every card in Done(?! is)/);
  await board.view("done", false);
  assert.match(board.root.textContent, /Every epic here has all its cards in Done\..*1 epic with every card in Done is hidden/);
  await board.view("readiness", false); // by Status the card is still in Backlog, so its epic is not finished
  assert.doesNotMatch(board.root.textContent, /with every card/);
});

test("View and Filters open one at a time, and Escape closes View onto its button", async (t) => {
  const board = await filtering(t, () => finishedWork());
  const open = () => ["filters", "view"].map((key) => [board.at(key).attributes["aria-expanded"], !("hidden" in board.at(`${key}-controls`).attributes)]);
  await board.press("filters");
  await board.press("view");
  assert.deepEqual(open(), [["false", false], ["true", true]]);
  await board.view("done", false);
  assert.deepEqual(open()[1], ["true", true]);
  const again = await filtering(t, () => finishedWork(), structuredClone(board.state()));
  assert.equal(again.at("view").attributes["aria-expanded"], "true");
  board.escape(board.at("view-done"));
  assert.deepEqual(open(), [["false", false], ["false", false]]);
  assert.equal(focused, board.at("view"));
});

test("Alt+Right does not reach the hidden column, and a card that goes there leaves the keyboard on View", async (t) => {
  let answer = finishedWork();
  const board = await filtering(t, () => answer, { filter: { showDone: false } });
  const card = board.at("card-PVTI_3");
  card.focus();
  card.on.keydown({ key: "ArrowRight", altKey: true, target: card, currentTarget: card, preventDefault() {} });
  assert.ok(board.at("card-PVTI_3") && !("data-pending" in board.at("card-PVTI_3").attributes));
  answer = { ...answer, items: answer.items.map((/** @type {any} */ row) => (row.number === 3 ? { ...row, status: "Done", status_id: "s1" } : row)) };
  board.host.boardChanged("solo/4");
  await board.settle();
  assert.equal(board.at("card-PVTI_3"), null);
  assert.equal(focused, board.at("view"));
});

// Four cards under two epics: #12 and #18 have a task that needs you, #24's waits for a usage limit, #30 has none.
const under = (/** @type {number} */ number) => ({ project: "notes", parent: { number, title: `Epic ${number}`, repo: "solo/notes" } });
const needBoard = { ...soloBoard({ ...privateRow(12, "Pick a provider"), ...under(3), kind: "research" }, { ...privateRow(18, "Add a limit"), ...under(3), kind: "implementation" },
  { ...privateRow(24, "Rotate the key"), ...under(4), kind: "implementation" }, { ...privateRow(30, "Write the guide"), ...under(4), kind: "research" }), viewer: "sam" };
const needTasks = () => [
  { id: 41, project: "notes", issue: 12, state: "working", state_label: "Working", status: "Claude needs your answer", waiting: true, needs_you: true },
  { id: 39, project: "notes", issue: 18, state: "ready", state_label: "Ready", status: "Ready", needs_you: true },
  { id: 45, project: "notes", issue: 24, state: "working", state_label: "Working", status: "Rate limited: resets 5:30pm", needs_you: false }];
async function needTab(/** @type {any} */ t, /** @type {any} */ saved = {}) {
  const now = { tasks: needTasks() };
  const board = await filtering(t, () => needBoard, saved, { state: () => ({ tasks: now.tasks, projects: [], runner: {} }) });
  const toggle = () => [board.at("needs").textContent.trim(), board.at("needs").attributes["aria-pressed"], board.seen().cards, board.seen().count];
  const tasksRead = async (/** @type {any[]} */ tasks) => { now.tasks = tasks; board.host.stateChanged(); await board.settle(); };
  return { ...board, toggle, tasksRead };
}

test("the board counts the cards that need you and shows only them, with the other filters and until they are cleared", async (t) => {
  const board = await needTab(t);
  assert.deepEqual(board.toggle(), ["2 need you", "false", [12, 18, 24, 30], "4"]);
  assert.equal(board.at("filters-clear"), null);
  board.at("needs").focus();
  await board.press("needs");
  assert.deepEqual(board.toggle(), ["2 need you", "true", [12, 18], "2 of 4"]);
  assert.equal(focused, board.at("needs"), "the keyboard stays on the toggle");
  assert.equal(board.seen().button, "Filters", "it is a control of its own, not counted under Filters");
  await board.choose("kind", "research");
  assert.deepEqual(board.toggle(), ["1 needs you", "true", [12], "1 of 4"]);
  await board.choose("epic", "solo/notes#4");
  assert.deepEqual(board.toggle(), ["0 need you", "true", [], "0 of 4"]);
  await board.press("needs");
  assert.deepEqual(board.toggle(), ["0 need you", "false", [30], "1 of 4"]);
  await board.press("needs");
  await board.press("filters-clear");
  assert.deepEqual(board.toggle(), ["2 need you", "false", [12, 18, 24, 30], "4"]);
  await board.press("needs");
  await board.press("filters-clear"); // offered for the toggle alone too
  assert.deepEqual([board.toggle()[1], board.state().filter.needs, board.at("filters-clear")], ["false", false, null]);
});

test("Clear filters drops a search still waiting to be applied", async (t) => {
  const board = await needTab(t, { filter: { needs: true } });
  const search = board.at("board-search");
  search.value = "rotate";
  search.on.input();
  await board.press("filters-clear");
  for (const run of board.timers) run();
  await board.settle();
  assert.deepEqual([board.state().filter.q, board.toggle()], ["", ["2 need you", "false", [12, 18, 24, 30], "4"]]);
});

test("the count follows a task's need of you though its state stays the same, and a card that leaves puts the keyboard on the toggle", async (t) => {
  const board = await needTab(t, { filter: { needs: true } });
  board.at("card-PVTI_18").focus();
  await board.tasksRead(needTasks().map((task) => (task.id === 39 ? { ...task, needs_you: false } : task)));
  assert.deepEqual(board.toggle(), ["1 needs you", "true", [12], "1 of 4"]);
  assert.equal(focused, board.at("needs"));
  await board.tasksRead(needTasks().map((task) => ({ ...task, needs_you: true })));
  assert.deepEqual(board.toggle(), ["3 need you", "true", [12, 18, 24], "3 of 4"]);
});

test("only what needs you stays chosen in a restored tab, grouped by epic or not", async (t) => {
  const board = await needTab(t);
  await board.press("needs");
  await board.view("group", "epic");
  const bands = (/** @type {any} */ shown) => shown.root.within().map((/** @type {any} */ node) => node.attributes["aria-label"] || "").filter((/** @type {string} */ label) => /^Epic #/.test(label));
  assert.deepEqual([board.toggle().slice(0, 3), bands(board)], [["2 need you", "true", [12, 18]], ["Epic #3"]]);
  const again = await needTab(t, structuredClone(board.state()));
  assert.deepEqual([again.toggle(), bands(again)], [board.toggle(), ["Epic #3"]]);
  await again.press("needs");
  assert.deepEqual(bands(again), ["Epic #3", "Epic #4"]);
});

// An epic, #1, with two tickets that can start and one that waits, on a board not grouped by epic.
const engine = { parent: { number: 1, title: "Engine", repo: "solo/notes" }, state: "OPEN" };
const canStart = { state: "ready", blockers: [], batch: true, why: null };
const epicRows = [{ ...privateRow(1, "Engine"), state: "OPEN", sub: { total: 3, completed: 0 } },
  { ...privateRow(2, "Art"), ...engine, milestone: "Beta", flow: canStart }, { ...privateRow(3, "Docs"), ...engine, flow: canStart },
  { ...privateRow(4, "Ship"), ...engine, flow: { state: "ready", guarded: true, blockers: [], batch: false, why: "Issue #4 is guarded; run it from its card" } }];

// That board's tab, with the questions it asked, what it posted, and `now`: what the deck answers next, and whether a question is agreed to.
async function epicTab(/** @type {any} */ t, /** @type {any[]} */ rows, /** @type {any} */ filter = {}) {
  /** @type {any} */
  const now = { rows, keep: {}, skips: [], press: true, hold: null, write: null };
  const asked = /** @type {string[]} */ ([]), sent = /** @type {any[]} */ ([]);
  Object.assign(vscode, { ProgressLocation: {} });
  Object.assign(vscode.window, {
    withProgress: (/** @type {any} */ _options, /** @type {() => any} */ work) => work(), showInformationMessage: async () => undefined,
    showWarningMessage: async (/** @type {string} */ text, /** @type {any} */ _modal, /** @type {string} */ label) => {
      asked.push(text);
      await now.hold;
      return now.press ? label : undefined;
    },
  });
  const shown = tab("solo/4", async (method, route, body) => {
    if (route === "/api/boards") return { boards: [], problems: [] };
    if (method === "GET") return structuredClone({ ...soloBoard(...now.rows), ...(now.fields ? { fields: now.fields } : {}), keep_going: now.keep, keep_skips: now.skips });
    sent.push([route, body]);
    if (route === "/api/board/move") await now.write;
    return { started: (body.items || []).map((/** @type {string} */ item) => ({ issue: Number(item.slice(5)) })), skipped: [] };
  }, { filter });
  t.after(shown.dispose);
  await shown.settle();
  const at = (/** @type {string} */ key) => /** @type {any} */ (shown.root.querySelector(`[data-key="${key}"]`));
  const press = async (/** @type {string} */ key) => { at(key).on.click(click); await shown.settle(); };
  const update = async (/** @type {any} */ change) => { Object.assign(now, change); shown.host.boardChanged("solo/4"); await shown.settle(); };
  const drawer = () => shown.root.within().find((node) => node.attributes.class === "drawer")?.textContent.replace(/\s+/g, " ") || "";
  return { now, asked, sent, at, press, update, drawer, host: shown.host, root: shown.root, settle: shown.settle };
}

test("a blocker GitHub links that the deck cannot read is not said to be work with no ticket", async (t) => {
  const flow = { state: "ready", blockers: [], untracked: [], unreadable: 1, batch: false, why: "Issue #3 is blocked on GitHub by an issue the deck cannot read" };
  const board = await epicTab(t, [epicRows[0], { ...epicRows[2], flow }]);
  const card = board.at("card-PVTI_3");
  assert.match(card.textContent, /Blocked · 1 unreadable/);
  assert.doesNotMatch(card.textContent, /no ticket/i);
  card.on.keydown({ key: "Enter", target: card, currentTarget: card, preventDefault() {} });
  assert.match(board.drawer(), /Blocked by.*An issue GitHub links, which the deck cannot read.*Unknown/);
  assert.doesNotMatch(board.drawer(), /no ticket/i);
});

test("a card with no readiness label, or a parked one, still says what a GitHub link holds it on", async (t) => {
  const held = (/** @type {string} */ state) => ({ state, blockers: [{ repo: null, number: 9, state: "OPEN", sources: ["github"] }], batch: false, why: "" });
  const board = await epicTab(t, [epicRows[0], { ...epicRows[1], flow: held("") }, { ...epicRows[2], flow: held("parked") },
    { ...epicRows[3], flow: { state: "", blockers: [], unreadable: 1, batch: false, why: "" } }]);
  assert.match(board.at("card-PVTI_2").textContent, /Blocked by #9/);
  assert.match(board.at("card-PVTI_3").textContent, /Blocked by #9.*Parked/);
  assert.match(board.at("card-PVTI_4").textContent, /Blocked · 1 unreadable/);
});

test("a blocked ticket is told to wait for a merge only when its line or a link lets one move it", async (t) => {
  const blocked = (/** @type {object[]} */ blockers) => ({ state: "blocked", blockers, batch: false, why: "" });
  const closed = (/** @type {string[]} */ sources, /** @type {string | null} */ repo = null) => ({ repo, number: 9, state: "CLOSED", sources });
  const titles = async (/** @type {object[]} */ blockers) => {
    const board = await epicTab(t, [epicRows[0], { ...epicRows[1], flow: blocked(blockers) }]);
    return board.at("card-PVTI_2").within().map((/** @type {any} */ node) => node.attributes.title || "").join("\n");
  };
  // No line, or the last link removed; and another repository's issue that only the line names, whose state a merge does not read.
  for (const blockers of [[], [closed(["line"], "other/repo")], [closed(["line", "github"]), closed(["line"], "other/repo")]]) {
    const said = await titles(blockers);
    assert.match(said, /blocked label still needs to change/);
    assert.doesNotMatch(said, /next merge/);
  }
  for (const blockers of [[closed(["line"])], [closed(["github"])], [closed(["line", "github"], "other/repo"), closed(["line"])]]) {
    assert.match(await titles(blockers), /moves it to ready after the next merge/);
  }
});

test("a blocked decision whose blockers are closed is not told that a merge makes it ready", async (t) => {
  for (const blockers of [[], [{ repo: null, number: 9, state: "CLOSED", sources: ["github"] }]]) {
    const flow = { state: "blocked", blockers, batch: false, why: "" };
    const board = await epicTab(t, [epicRows[0], { ...epicRows[1], kind: "decision", flow }]);
    const said = board.at("card-PVTI_2").within().map((/** @type {any} */ node) => node.attributes.title || "").join("\n");
    assert.match(said, /Fed by/);
    assert.doesNotMatch(said, /ready/);
  }
});

test("an epic's card and drawer start its ready tickets as one confirmed batch, once however often they are pressed", async (t) => {
  const board = await epicTab(t, epicRows);
  assert.match(board.at("card-run-PVTI_1").textContent, /Run ready \(2\)/);
  assert.equal(board.at("card-run-PVTI_2"), null); // a ticket has no batch of its own
  const card = board.at("card-PVTI_1");
  const enter = (/** @type {any} */ target) => card.on.keydown({ key: "Enter", target, currentTarget: card, preventDefault() {} });
  enter(board.at("card-run-PVTI_1")); // the button's own key, not the card's
  assert.equal(board.drawer(), "");
  enter(card);
  assert.match(board.drawer(), /starts these 2 tickets once.*whatever the board's filter shows.*#2 Art.*#3 Docs/);
  board.now.press = false;
  await board.press("drawer-run-PVTI_1"); // Cancel
  assert.deepEqual([board.asked.length, board.sent], [1, []]);

  let agree = () => {};
  Object.assign(board.now, { press: true, hold: new Promise((done) => { agree = () => done(undefined); }) });
  await board.press("drawer-run-PVTI_1");
  await board.press("card-run-PVTI_1");
  agree();
  await board.settle();
  assert.match(board.asked[1], /^Start 2 ready tickets of solo\/notes #1\?\nEngine\n\n#2 Art\n#3 Docs\n/);
  assert.deepEqual([board.asked.length, board.sent], [2, [["/api/board/run-ready", { epic: "PVTI_1", items: ["PVTI_2", "PVTI_3"] }]]]);
});

test("an epic with nothing ready says why on its drawer, and its next tickets are offered once a merge unblocks them", async (t) => {
  const none = [epicRows[0], epicRows[3], { ...epicRows[2], flow: { ...canStart, batch: false, blockers: [{ repo: "o/site", number: 7, state: null }], why: "Issue #3 still waits on o/site#7" } }];
  const board = await epicTab(t, none);
  await board.press("card-run-PVTI_1");
  assert.match(board.drawer(), /can start no ticket.*#3 Docs Issue #3 still waits on o\/site#7.*#4 Ship Issue #4 is guarded; run it from its card/);
  await board.press("drawer-run-PVTI_1"); // still there for the keyboard's focus, but it starts nothing
  assert.equal(board.at("drawer-run-PVTI_1").attributes["aria-disabled"], "true");
  assert.deepEqual([board.asked, board.sent], [[], []]);
  await board.update({ rows: [epicRows[0], epicRows[3], epicRows[2]] });
  assert.match(board.at("drawer-run-PVTI_1").textContent, /Run ready \(1\)/);
  await board.update({ rows: [{ ...epicRows[0], sub: { total: 3, completed: 3 } }] });
  assert.deepEqual([board.at("card-run-PVTI_1"), board.at("card-keep-PVTI_1")], [null, null]); // nothing left to start
});

test("Keep going is asked for, shown and switched off on an epic's card and drawer as on its band", async (t) => {
  const board = await epicTab(t, epicRows);
  await board.press("card-PVTI_1");
  assert.match(board.drawer(), /become ready later.*without asking again.*still review and merge/);
  await board.press("drawer-keep-PVTI_1");
  assert.match(board.asked[0], /^Keep going on solo\/notes #1\?.*Ready now:\n#2 Art\n#3 Docs\n/s);
  await board.update({ keep: { PVTI_1: { since: 1, log: [{ at: 2, text: "Started #2 as task #9" }] } } });
  assert.match(board.drawer(), /Turn off Keep going.*Keep going is on.*Last: Started #2 as task #9/);
  assert.equal(board.at("card-keep-PVTI_1").attributes["aria-pressed"], "true");
  assert.match(board.at("card-PVTI_1").textContent, /Started #2 as task #9/);
  await board.press("drawer-keep-PVTI_1");
  assert.equal(board.asked.length, 1); // switching it off asks nothing
  assert.deepEqual(board.sent.map(([, body]) => body), [{ epic: "PVTI_1", on: true }, { epic: "PVTI_1", on: false }]);
  Object.assign(board.at("view-group"), { value: "epic" }).on.change();
  await board.settle();
  assert.equal(board.at("lane-keep-PVTI_1").attributes["aria-pressed"], "true");
  assert.match(board.at("lane-run-PVTI_1").textContent, /Run ready \(2\)/);
  await board.update({ rows: [{ ...epicRows[0], sub: { total: 3, completed: 3 } }] }); // its last ticket closed: it can still go off
  assert.ok(board.at("drawer-keep-PVTI_1"));
});

test("an epic outside the milestone filter is reached from its ticket, and its batch says which tickets the filter hides", async (t) => {
  const board = await epicTab(t, epicRows, { milestone: "Beta" });
  assert.equal(board.at("card-PVTI_1"), null);
  for (const key of ["card-PVTI_2", "drawer-parent"]) await board.press(key);
  assert.match(board.drawer(), /#3 Docs hidden by the filter, no milestone/);
  await board.press("drawer-run-PVTI_1");
  assert.match(board.asked[0], /#3 Docs \(hidden by the filter, no milestone\)/);
  assert.deepEqual(board.sent[0][1].items, ["PVTI_2", "PVTI_3"]);
});

test("a batch too long for its question is listed whole in the drawer before anything is asked, from the card and the band", async (t) => {
  // #14 is the 13th ticket, in no milestone, so the filter hides it.
  const many = Array.from({ length: 14 }, (_, n) => ({ ...privateRow(n + 2, `Part ${n + 2}`), ...engine, flow: canStart, ...(n === 12 ? {} : { milestone: "Beta" }) }));
  const rows = [{ ...epicRows[0], milestone: "Beta", sub: { total: 14, completed: 0 } }, ...many];
  for (const [grouped, place] of /** @type {[boolean, string][]} */ ([[false, "card"], [true, "lane"]])) {
    for (const action of ["run", "keep"]) {
      const board = await epicTab(t, rows, { milestone: "Beta", ...(grouped ? { group: "epic", lanes: true } : {}) });
      await board.press(`${place}-${action}-PVTI_1`);
      assert.deepEqual([board.asked, board.sent], [[], []], `${place} ${action}`);
      assert.match(board.drawer(), /#14 Part 14 hidden by the filter, no milestone.*#15 Part 15/);
      await board.press(`drawer-${action}-PVTI_1`);
      assert.equal(board.asked.length, 1, `${place} ${action}`);
      assert.equal(board.sent.length, 1);
    }
  }
});

test("a batch asked for while a move is on its way says the filter hides the moved ticket, as the board does", async (t) => {
  const rows = epicRows.map((row) => ({ ...row, status: "Backlog", status_id: "s0" }));
  for (const action of ["run", "keep"]) {
    const board = await epicTab(t, rows, { stands: ["ready"] });
    const fields = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Done" }] } };
    await board.update({ fields });
    Object.assign(board.now, { write: new Promise(() => {}) });
    board.host.send("solo/4", { command: "move", item: "PVTI_2", status_id: "s1" });
    await board.settle();
    assert.equal(board.at("card-PVTI_2"), null);
    for (const key of ["card-PVTI_3", "drawer-parent"]) await board.press(key);
    await board.press(`drawer-${action}-PVTI_1`);
    assert.match(board.asked[0], /#2 Art \(hidden by the filter\b/, action);
    assert.doesNotMatch(board.asked[0], /#3 Docs \(hidden/, action);
  }
});

test("Keep going's question leaves out a ticket it never starts, and the drawer says which", async (t) => {
  const board = await epicTab(t, epicRows);
  await board.update({ skips: ["PVTI_2"] }); // its task was rejected, and the record is gone
  await board.press("card-PVTI_1");
  assert.match(board.drawer(), /#2 Art had a deck task: Keep going leaves it out/);
  await board.press("drawer-keep-PVTI_1");
  assert.match(board.asked[0], /Ready now:\n#3 Docs\n\n/);
  await board.press("drawer-run-PVTI_1"); // Run ready still takes both
  assert.match(board.asked[1], /#2 Art\n#3 Docs\n/);
});

test("Keep going previews its own tickets, past Run ready's cut too, marked as the filter hides them", async (t) => {
  // #52 is the 51st ticket, in no milestone. #2 had a task, so Keep going has #3 to #52.
  const many = Array.from({ length: 51 }, (_, n) => ({ ...privateRow(n + 2, `Part ${n + 2}`), ...engine, flow: canStart, ...(n === 50 ? {} : { milestone: "Beta" }) }));
  const board = await epicTab(t, [{ ...epicRows[0], milestone: "Beta", sub: { total: 51, completed: 0 } }, ...many], { milestone: "Beta" });
  await board.update({ skips: ["PVTI_2"] });
  await board.press("card-keep-PVTI_1");
  assert.match(board.drawer(), /1 more can start with another Run ready.*Keep going also starts.*past Run ready's cut.*#52 Part 52 hidden by the filter, no milestone/);
  await board.press("drawer-keep-PVTI_1");
  assert.match(board.asked[0], /Ready now:\n#3 Part 3\n.*and 38 more: #15, .*#51, #52\n\n/s);
});

test("task history the deck cannot read is said to be so, not that each ticket had a task", async (t) => {
  const board = await epicTab(t, epicRows);
  await board.update({ skips: null });
  await board.press("card-PVTI_1");
  assert.match(board.drawer(), /cannot read its task history, so Keep going starts nothing until it can/);
  assert.doesNotMatch(board.drawer(), /had a deck task:/);
  await board.press("drawer-keep-PVTI_1");
  assert.match(board.asked[0], /cannot read its task history, so Keep going starts nothing until it can.*\nReady now, but Keep going may leave some out:\n#2 Art\n#3 Docs\n/s);
  assert.deepEqual(board.sent.map(([, body]) => body), [{ epic: "PVTI_1", on: true }]);
});

test("an unreadable task history is said with no ticket ready, and leaves those past Run ready's cut unpromised", async (t) => {
  const none = await epicTab(t, [epicRows[0], epicRows[3]]);
  await none.update({ skips: null });
  await none.press("card-keep-PVTI_1");
  assert.match(none.asked[0], /cannot read its task history, so Keep going starts nothing until it can.*\nNo ticket can start now\./s);

  const many = Array.from({ length: 51 }, (_, n) => ({ ...privateRow(n + 2, `Part ${n + 2}`), ...engine, flow: canStart }));
  const board = await epicTab(t, [{ ...epicRows[0], sub: { total: 51, completed: 0 } }, ...many]);
  await board.update({ skips: null });
  await board.press("card-keep-PVTI_1"); // too long for its question: the drawer first
  assert.match(board.drawer(), /Ready now past Run ready's cut, but Keep going may leave some out:.*#52 Part 52/);
  assert.doesNotMatch(board.drawer(), /Keep going also starts these/);
  await board.press("drawer-keep-PVTI_1");
  assert.match(board.asked[0], /Ready now, but Keep going may leave some out:\n#2 Part 2\n.*#52\n\n/s);
});

test("closing a drawer puts the keyboard's focus back on the control that opened it, also where the epic has no card", async (t) => {
  const none = [epicRows[0], epicRows[3]];
  const board = await epicTab(t, none, { group: "epic", lanes: true });
  const close = async () => {
    /** @type {any} */ (board.root.within().find((node) => /** @type {any} */ (node).id === "drawer-close")).on.click(click);
    await board.settle();
  };
  for (const key of ["lane-run-PVTI_1", "card-PVTI_4"]) {
    board.at(key).focus();
    await board.press(key);
    assert.ok(board.drawer(), key);
    await close();
    assert.equal(focused, board.at(key), key);
  }
  // A link inside the drawer is not where the keyboard came from: it goes back to the band's button.
  board.at("lane-run-PVTI_1").focus();
  await board.press("lane-run-PVTI_1");
  board.at("drawer-sub-PVTI_4").focus();
  await board.press("drawer-sub-PVTI_4");
  await close();
  assert.equal(focused, board.at("lane-run-PVTI_1"));
});

// A card's drawer as a person meets it: what it says before its row of actions, that row, and the More menu's choices.
const day = { fields: { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Ready" }] }, priority: { options: [{ id: "p0", name: "Urgent" }] } } };
const mine = (/** @type {number} */ number, /** @type {any} */ more = {}) => ({ ...privateRow(number, `Card ${number}`), state: "OPEN", project: "notes",
  url: `https://github.com/solo/notes/issues/${number}`, actions: ["research", "dev", "decision", "move", "priority"], ...more });
const work = (/** @type {any} */ more) => ({ id: 45, project: "notes", issue: 2, state: "working", state_label: "Working", status: "Working", ...more });
async function cardDrawer(/** @type {any} */ t, /** @type {any[]} */ rows, /** @type {any[]} */ tasks = [], /** @type {any} */ runner = {}) {
  const now = { rows, tasks, fields: day.fields, reread: /** @type {any[] | null} */ (null), onBoardRead: () => {}, hold: /** @type {Promise<any> | null} */ (null), reads: 0 }, sent = /** @type {any[]} */ ([]), asked = /** @type {string[]} */ ([]);
  Object.assign(vscode, { ProgressLocation: {}, Uri: { ...vscode.Uri, parse: String }, env: { openExternal: (/** @type {string} */ url) => sent.push(["open", url]) } });
  Object.assign(vscode.window, {
    withProgress: (/** @type {any} */ _options, /** @type {() => any} */ start) => start(), showInformationMessage: async () => undefined,
    showWarningMessage: async (/** @type {string} */ text) => { asked.push(text); },
  });
  const shown = tab("solo/4", async (method, route, body) => {
    if (route === "/api/boards") return { boards: [], problems: [] };
    if (method === "GET") {
      now.onBoardRead();
      now.reads++;
      const answer = structuredClone({ ...soloBoard(...now.rows), fields: now.fields });
      await now.hold; // an answer already made, still on its way
      return answer;
    }
    sent.push([route, body]);
    return { row: now.rows.find((row) => row.item === body.item), id: 46 };
  }, {}, { state: () => ({ tasks: now.tasks, projects: [], runner }), openTask: (/** @type {any} */ task) => sent.push(["task", task.id]),
           attach: (/** @type {any} */ id) => sent.push(["attach", id]),
           refresh: async () => {
             now.tasks = now.reread || now.tasks;
             shown.host.stateChanged(); // as the extension does after each read of the tasks
           } });
  t.after(shown.dispose);
  await shown.settle();
  const text = (/** @type {any} */ node) => node.textContent.replace(/\s+/g, " ").trim();
  const named = (/** @type {string} */ name) => shown.root.within().find((node) => node.attributes.class === name);
  const row = () => /** @type {Node[]} */ (named("drawer-actions")?.children || []);
  const choices = () => shown.body.within().filter((node) => /^menuitem/.test(node.attributes.role));
  const press = async (/** @type {any} */ node) => { node.focus(); node.on.click(click); await shown.settle(); };
  const pick = (/** @type {Node[]} */ nodes, /** @type {string} */ label) => press(nodes.find((node) => text(node) === label));
  return {
    now, sent, asked, choices: () => choices().map(text), row: () => row().map(text), focus: () => focused && focused.dataset.key,
    main: () => row().filter((node) => node.attributes.class === "btn").map(text),
    drawer: () => (named("drawer") ? text(named("drawer")) : ""),
    before: () => { const body = /** @type {any} */ (named("drawer-body")); return body.children.slice(0, body.children.indexOf(named("drawer-actions"))).map(text).join(" "); },
    open: (/** @type {number} */ number) => press(shown.find(`card-PVTI_${number}`)),
    act: (/** @type {string} */ label) => pick(row(), label), choose: (/** @type {string} */ label) => pick(choices(), label),
    escape: () => shown.pressKey("Escape"), refresh: () => press(shown.root.querySelector('[data-key="refresh"]')),
    update: async (/** @type {any} */ change) => { Object.assign(now, change); shown.host.boardChanged("solo/4"); await shown.settle(); },
    tasksRead: async (/** @type {any[]} */ tasks) => { now.tasks = tasks; shown.host.stateChanged(); await shown.settle(); },
  };
}

test("a card a task works leads with the task, why it waits and until when, then Open task and More", async (t) => {
  const status = "Rate limited: You've hit your limit, resets 5:30pm (UTC); the deck wakes it after the reset";
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:decision"] })], [work({ status, attachable: true, session_id: "b6cd3481" })]);
  await card.open(2);
  assert.match(card.before(), /^Deck task #45 Rate limited: .*resets 5:30pm/);
  assert.deepEqual([card.row(), card.main()], [["Open task", "More"], ["Open task"]]);
  await card.act("More");
  assert.deepEqual(card.choices(), ["Attach", "Move to…", "Priority…", "Open on GitHub"]); // no second run, though the board was read before the task began
  await card.choose("Attach");
  await card.act("Open task");
  assert.deepEqual(card.sent, [["attach", 45], ["task", 45]]);
  assert.match(card.drawer(), /Status Backlog.*Description Body of Card 2/);
});

test("a session that asks is attached to, ready work is reviewed on its page, and queued work says what the queue waits for", async (t) => {
  const asks = { waiting: true, status: "Claude needs your answer", attachable: true, session_id: "b6cd3481" };
  const card = await cardDrawer(t, [mine(2)], [work(asks)]);
  await card.open(2);
  assert.deepEqual([card.row(), card.before()], [["Attach", "More"], "Deck task #45 Claude needs your answer"]);
  await card.act("Attach");
  await card.update({ tasks: [work({ ...asks, attachable: false })] });
  assert.deepEqual([card.row(), card.focus()], [["Open task", "More"], "drawer-more"]); // no session to open now: the button in focus is gone
  await card.act("More");
  assert.ok(!card.choices().includes("Attach"));
  await card.update({ tasks: [work({ state: "ready", status: "Ready to accept, Codex approved" })] });
  assert.match(card.before(), /Ready to accept, Codex approved/);
  await card.act("Review task");
  assert.deepEqual([card.sent, card.asked], [[["attach", 45], ["task", 45]], []]); // to look at: nothing is accepted
  await card.update({ tasks: [work({ state: "queued", status: "Queued", queue_reason: "Waiting for Claude usage: it resets 15:05." })] });
  assert.match(card.before(), /Queued Queue: Waiting for Claude usage: it resets 15:05\./);
});

test("each queued card says why its own task waits, not why another one does", async (t) => {
  const queued = (/** @type {number} */ id, /** @type {number} */ issue, /** @type {string} */ queue_reason) => work({ id, issue, state: "queued", status: "Queued", queue_reason });
  const card = await cardDrawer(t, [mine(2), mine(3)], [queued(45, 2, "Waiting for Claude usage: it resets 15:05."), queued(46, 3, "Starts on the next pass, within 20 seconds.")],
    { queue_reason: "Waiting for Claude usage: it resets 15:05." });
  await card.open(2);
  assert.match(card.before(), /Queue: Waiting for Claude usage: it resets 15:05\./);
  await card.open(3);
  assert.match(card.before(), /Queue: Starts on the next pass/);
  assert.doesNotMatch(card.before(), /Claude usage/);
});

test("Refresh reads the tasks again with the board, so a task rejected since no longer stands in the way of a run", async (t) => {
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:implementation"] })], [work({ state: "ready", status: "Ready to accept" })]);
  await card.open(2);
  assert.deepEqual(card.row(), ["Review task", "More"]);
  card.sent.length = 0;
  Object.assign(card.now, { reread: [work({ state: "rejected", status: "Rejected" })] });
  await card.refresh();
  assert.deepEqual(card.row(), ["Implement", "More"]);
});

test("a task rejected while Refresh reads does not outlive the board that already allows a run", async (t) => {
  const ready = work({ state: "ready", status: "Ready to accept" });
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:implementation"] })], [ready]);
  await card.open(2);
  // Rejected just before the board is read: a read of the tasks made earlier still has it ready.
  card.now.onBoardRead = () => { card.now.reread = [work({ state: "rejected", status: "Rejected" })]; };
  await card.refresh();
  assert.deepEqual(card.row(), ["Implement", "More"]);
});

test("a task rejected after the board is read and before the tasks are has the board read again for the run it now allows", async (t) => {
  const labels = ["kind:implementation"];
  const ready = { id: 45, state: "ready", state_label: "Ready", waiting: false };
  const card = await cardDrawer(t, [mine(2, { labels, task: ready, actions: ["move", "priority"] })], [work({ state: "ready", status: "Ready to accept" })]);
  await card.open(2);
  assert.deepEqual(card.row(), ["Review task", "More"]);
  card.now.onBoardRead = () => {
    card.now.onBoardRead = () => {};
    queueMicrotask(() => Object.assign(card.now, { rows: [mine(2, { labels })], reread: [work({ state: "rejected", status: "Rejected" })] })); // the read under way keeps the old row
  };
  await card.refresh();
  assert.deepEqual(card.row(), ["Implement", "More"]);
});

test("a board answer that arrives after its task was rejected has the board read again, once", async (t) => {
  const labels = ["kind:implementation"];
  const stale = mine(2, { labels, task: { id: 45, state: "ready", state_label: "Ready", waiting: false }, actions: ["move", "priority"] });
  const rejected = [work({ state: "rejected", status: "Rejected" })];
  for (const [fresh, row] of [[mine(2, { labels }), ["Implement", "More"]], [stale, ["Review task", "More"]]]) {
    const card = await cardDrawer(t, [mine(2, { labels })]);
    await card.open(2);
    let release = () => {};
    await card.update({ rows: [stale], hold: new Promise((done) => { release = () => done(undefined); }) });
    Object.assign(card.now, { rows: [fresh], hold: null });
    await card.tasksRead(rejected); // the board installed names no task yet
    card.now.reads = 0;
    release();
    await card.tasksRead(rejected);
    assert.deepEqual([card.row(), card.now.reads], [row, 1]); // a board that still names it is not read over and over
  }
});

test("a menu of columns or priorities closes when a refresh gives its choices other ids under the same names", async (t) => {
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:implementation"] })]);
  const renumbered = { status: { options: [{ id: "s0", name: "Backlog" }, { id: "s2", name: "Ready" }] }, priority: { options: [{ id: "p9", name: "Urgent" }] } };
  await card.open(2);
  for (const menu of ["Move to…", "Priority…"]) {
    Object.assign(card.now, { fields: day.fields });
    await card.update({});
    await card.act("More");
    await card.choose(menu);
    await card.update({ fields: renumbered });
    assert.deepEqual([card.choices(), card.focus()], [[], "drawer-more"], menu);
  }
});

test("a fresh card offers the run of its kind, and only what the deck allows", async (t) => {
  const flow = { state: "blocked", blockers: [{ number: 9, state: "OPEN" }] };
  const card = await cardDrawer(t, [
    mine(2, { labels: ["kind:implementation"] }), mine(3, { labels: ["kind:research"], actions: ["dev", "research"] }),
    mine(4, { labels: ["kind:decision"], actions: ["research", "dev", "move"] }), mine(5, { labels: ["kind:implementation"], flow, actions: ["dev", "move"] }),
    mine(6, { labels: ["kind:implementation"], flow, actions: ["move"], url: "" }), mine(7, { project: null, actions: ["move", "priority"] }),
    mine(8, { sub: { total: 1, completed: 0 }, actions: ["move"] }), mine(9, { sub: { total: 1, completed: 1 }, actions: ["spec", "move"] }), mine(10),
    mine(11, { sub: { total: 2, completed: 1 }, actions: ["spec", "move"] }), mine(12, { kind: "spike" })]);
  const rows = /** @type {any} */ ({ 2: [["Implement", "More"], ["Implement"]], 3: [["Research", "More"], ["Research"]], 4: [["More"], []], 5: [["Implement", "More"], []],
    6: [["More"], []], 7: [["More"], []], 8: [["Run ready (0)", "Keep going", "More"], []], 9: [["Write spec", "More"], ["Write spec"]], 10: [["Research", "More"], []],
    11: [["Write spec", "Keep going", "More"], ["Write spec"]], 12: [["Implement", "More"], ["Implement"]] });
  for (const [number, [row, main]] of Object.entries(rows)) {
    await card.open(Number(number));
    assert.deepEqual([card.row(), card.main()], [row, main], number);
  }
  await card.open(6);
  assert.match(card.before(), /Blocked by #9/);
  await card.act("More");
  assert.deepEqual(card.choices(), ["Move to…"]);
  await card.open(7);
  assert.match(card.before(), /No deck project works solo\/notes.*Add workspace folder as project/);
  await card.open(4);
  await card.act("More");
  assert.deepEqual(card.choices(), ["Research", "Implement", "Move to…", "Open on GitHub"]);
});

test("every choice in More does what its button did: a run asks, a column and a priority are chosen, a spec takes its phase", async (t) => {
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:implementation"] }), mine(9, { sub: { total: 1, completed: 1 }, actions: ["spec"] })]);
  await card.open(2);
  await card.act("Implement");
  for (const [choice, then] of [["Research", ""], ["Move to…", "Ready"], ["Priority…", "Urgent"], ["Open on GitHub", ""]]) {
    await card.act("More");
    await card.choose(choice);
    if (then) await card.choose(then);
  }
  assert.match(card.asked.join("\n"), /a development task on solo\/notes #2[^]*a research task on solo\/notes #2/);
  assert.deepEqual([card.asked.length, ...card.sent], [2, ["/api/board/move", { item: "PVTI_2", status_id: "s1", from: "s0" }], ["/api/board/priority", { item: "PVTI_2", option: "p0" }],
    ["open", "https://github.com/solo/notes/issues/2"]]);
  await card.open(9);
  await card.act("Write spec");
  assert.equal(card.choices().length, 7);
  await card.choose("Phase 3");
  assert.deepEqual(card.sent.at(-1), ["/api/board/spec", { item: "PVTI_9", phase: 3 }]);
});

test("Escape closes the menu, then the drawer, onto the card; a refresh or another card leaves no choice that no longer applies", async (t) => {
  const card = await cardDrawer(t, [mine(2, { labels: ["kind:implementation"] }), mine(3)]);
  await card.open(2);
  await card.act("More");
  card.escape();
  assert.deepEqual([card.choices(), card.focus(), card.row()], [[], "drawer-more", ["Implement", "More"]]);
  card.escape();
  assert.deepEqual([card.drawer(), card.focus()], ["", "card-PVTI_2"]);
  await card.open(2);
  await card.act("More");
  await card.update({}); // the same choices: the menu stays where the keyboard is
  assert.equal(card.choices().length, 5);
  await card.update({ tasks: [work({})] });
  assert.deepEqual([card.choices(), card.focus(), card.row()], [[], "drawer-more", ["Open task", "More"]]);
  await card.act("More");
  await card.choose("Move to…");
  await card.open(3);
  assert.deepEqual([card.choices(), card.row()], [[], ["Research", "More"]]);
  await card.act("More");
  await card.update({ rows: [mine(2)] }); // the card left the board
  assert.deepEqual([card.choices(), card.drawer()], [[], ""]);
});

// A board of four Status columns whose moves the test answers. #29 is Ready, under epic #3, with a task; #5 is under
// epic #4. `said` holds each notice with its buttons, and answers it when the test calls its `choose`.
const ladder = ["Backlog", "Ready", "In progress", "Done"].map((name, n) => ({ id: `s${n}`, name }));
const standing = (/** @type {number} */ n) => ({ status: ladder[n].name, status_id: ladder[n].id });
const STATUS_ONLY = "Only its Status changed: no task was started, accepted or merged.";
async function moving(/** @type {any} */ t, /** @type {any} */ saved = {}, /** @type {any} */ change = {}) {
  const parent = (/** @type {number} */ number) => ({ number, title: `Epic ${number}`, repo: "solo/notes" });
  const now = /** @type {any} */ ({ signin: "wide", items: [{ ...mine(29), ...standing(1), actions: ["dev", "move"], parent: parent(3), task: { id: 45, state: "working" } },
    { ...mine(5), ...standing(0), parent: parent(4) }, { ...mine(6), ...standing(2), actions: [] }], area: null, ...change });
  now.tasks ||= [work({ issue: 29 })];
  const sent = /** @type {any[]} */ ([]), said = /** @type {any[]} */ ([]), errors = /** @type {string[]} */ ([]), bar = /** @type {string[]} */ ([]);
  const answers = /** @type {((refusal?: string) => Promise<void>)[]} */ ([]);
  const asked = /** @type {any[]} */ ([]), runs = /** @type {any[]} */ ([]);
  Object.assign(vscode, { ProgressLocation: {} });
  Object.assign(vscode.window, {
    showInformationMessage: (/** @type {string} */ text, /** @type {string[]} */ ...buttons) => new Promise((choose) => said.push({ text, buttons, choose })),
    showWarningMessage: (/** @type {string} */ text, /** @type {any} */ options, /** @type {string[]} */ ...buttons) => new Promise((choose) => asked.push({ text, modal: options.modal, buttons, choose })),
    withProgress: (/** @type {any} */ _options, /** @type {() => any} */ start) => start(),
    showErrorMessage: async (/** @type {string} */ text) => { errors.push(text); }, setStatusBarMessage: (/** @type {string} */ text) => bar.push(text),
  });
  const shown = tab("solo/4", async (method, route, body) => {
    if (route === "/api/boards") return { boards: now.boards || [], problems: [] };
    if (method === "GET") {
      if (now.unread) throw new Error(now.unread);
      return structuredClone({ ...soloBoard(...now.items), fields: { status: { options: ladder }, area: now.area }, signin: now.signin, viewer: now.viewer, queued_status: now.queued });
    }
    if (route === "/api/board/run") {
      runs.push(body);
      return now.run(body);
    }
    sent.push([route, body.item, body.from, body.status_id]);
    return new Promise((done, refuse) => answers.push(async (refusal) => {
      const row = /** @type {any} */ (now.items.find((r) => r.item === body.item));
      const from = row.status_id;
      if (refusal) refuse(new Error(refusal));
      else done({ row: structuredClone(Object.assign(row, standing(ladder.findIndex((o) => o.id === body.status_id)))), from });
      await shown.settle();
    }));
  }, saved, { state: () => ({ tasks: now.tasks, projects: [], runner: {} }) });
  t.after(shown.dispose);
  await shown.settle();
  const columns = () => shown.root.within().filter((node) => node.attributes.class === "column");
  const column = (/** @type {string} */ name, band = 0) => /** @type {any} */ (columns().filter((node) => node.attributes["aria-label"].startsWith(`${name}, `))[band]);
  const card = (/** @type {number} */ number) => shown.find(`card-PVTI_${number}`);
  const data = new Map();
  const event = () => ({ prevented: false, preventDefault() { this.prevented = true; }, relatedTarget: null,
                         dataTransfer: { types: ["text/x-deck-item"], setData: data.set.bind(data), getData: data.get.bind(data) } });
  // Fires a drag event at a node and then at what holds it, as a page bubbles it, and says whether one of them took it.
  const fire = (/** @type {any} */ node, /** @type {string} */ name) => { const e = event(); for (let at = node; at; at = at.parent) at.on[name]?.(e); return e.prevented; };
  const where = (/** @type {number} */ number) => columns().find((node) => node.contains(card(number)))?.attributes["aria-label"].split(",")[0];
  return { ...shown, now, sent, said, errors, bar, asked, runs, answers, column, card,
           choose: async (/** @type {any} */ box, /** @type {string | undefined} */ label) => { box.choose(label); await shown.settle(); },
           fire, where,
           targets: () => columns().filter((node) => "drop" in node.dataset).map((node) => node.attributes["aria-label"].split(",")[0]),
           move: (/** @type {number} */ to, number = 29) => { shown.host.send("solo/4", { command: "move", item: `PVTI_${number}`, status_id: `s${to}` }); },
           reread: async (/** @type {any} */ change) => { Object.assign(now, change); shown.host.boardChanged("solo/4"); await shown.settle(); },
           undo: async (/** @type {any} */ notice) => { notice.choose("Undo"); await shown.settle(); } };
}

test("a dragged card lights only the columns that take it, and its drop sends one move and nothing else", async (t) => {
  const board = await moving(t);
  const before = structuredClone(board.now.items[0]);
  board.fire(board.card(29), "dragstart");
  assert.deepEqual(board.targets(), ["Backlog", "In progress", "Done"]);
  assert.equal(board.fire(board.column("Ready"), "dragover"), false, "its own column takes no drop");
  board.fire(board.column("Ready"), "drop");
  assert.deepEqual([board.sent, "over" in board.column("Ready").dataset], [[], false]);

  board.fire(board.card(29), "dragstart");
  assert.equal(board.fire(board.column("In progress"), "dragover"), true);
  assert.ok("over" in board.column("In progress").dataset);
  board.fire(board.column("In progress"), "drop");
  assert.deepEqual([board.targets(), board.where(29)], [[], "In progress"]);
  await board.settle();
  await board.answers[0]();
  assert.deepEqual(board.sent, [["/api/board/move", "PVTI_29", "s1", "s2"]]);
  assert.deepEqual(board.said.map(({ text, buttons }) => [text, buttons]), [[`Moved #29 to In progress. ${STATUS_ONLY}`, ["Undo"]]]);
  assert.deepEqual(board.now.items[0], { ...before, ...standing(2) });
  assert.match(board.card(29).textContent, /#45/, "the card keeps its task");

  board.fire(board.card(6), "dragstart"); // a card the deck lets nobody move
  assert.deepEqual(board.targets(), []);
});

test("a card shown in No status does not take a drop there, though it names a Status the board lacks", async (t) => {
  const board = await moving(t);
  const [card] = board.now.items;
  await board.reread({ items: [{ ...card, status: "Gone", status_id: "gone" }, ...board.now.items.slice(1)] });
  assert.equal(board.where(29), "No status");
  board.fire(board.card(29), "dragstart");
  assert.deepEqual(board.targets(), ["Backlog", "Ready", "In progress", "Done"]);
  assert.equal(board.fire(board.column("No status"), "dragover"), false);
  board.fire(board.column("No status"), "drop");
  await board.settle();
  assert.deepEqual(board.sent, []);
});

test("the lit columns follow the board as it is read again under a drag, and go out when the drag ends", async (t) => {
  const board = await moving(t);
  board.fire(board.card(29), "dragstart");
  const [card] = board.now.items;
  await board.reread({ items: [{ ...card, ...standing(3) }, ...board.now.items.slice(1)] });
  assert.deepEqual(board.targets(), ["Backlog", "Ready", "In progress"]);
  assert.equal(board.fire(board.column("Done"), "dragover"), false);
  board.fire(board.card(29), "dragend");
  assert.deepEqual([board.targets(), board.fire(board.column("Ready"), "dragover")], [[], false]);
});

test("grouped by epic, a card is dropped in its own epic's band alone, and nowhere by readiness", async (t) => {
  const board = await moving(t, { filter: { group: "epic" } });
  board.fire(board.card(29), "dragstart");
  assert.deepEqual(board.targets(), ["Backlog", "In progress", "Done"]); // one band of the three
  const taken = [0, 1, 2].map((band) => board.fire(board.column("In progress", band), "dragover"));
  assert.equal(taken.filter(Boolean).length, 1);
  board.fire(board.column("In progress", (taken.indexOf(true) + 1) % 3), "drop");
  await board.settle();
  assert.deepEqual(board.sent, []);

  const ready = await moving(t, { filter: { group: "epic", readiness: true } });
  ready.fire(ready.card(29), "dragstart");
  assert.deepEqual(ready.targets(), []);
});

test("grouped by area, a card moves in its own area's band, and a drop on another says why it did not move", async (t) => {
  const areas = { id: "a", name: "Area", options: [{ id: "a1", name: "Docs" }, { id: "a2", name: "Engine" }] };
  const items = [{ ...mine(29), ...standing(1), area: "Docs", area_id: "a1" }, { ...mine(5), ...standing(0), area: "Engine", area_id: "a2" }, { ...mine(6), ...standing(2) }];
  const board = await moving(t, { filter: { group: "area" } }, { items, area: areas });
  const said = () => board.body.textContent.replace(/\s+/g, " ").trim();
  board.fire(board.card(29), "dragstart");
  assert.deepEqual(board.targets(), ["Backlog", "In progress", "Done"]); // of Docs alone
  board.fire(board.column("Ready", 0), "drop");
  assert.equal(said(), "", "its own column takes no drop, and there is nothing to explain");
  for (const band of [1, 2]) {
    board.fire(board.card(29), "dragstart");
    assert.equal(board.fire(board.column("In progress", band), "dragover"), true, "a drop the page took no notice of could not be explained");
    assert.ok(!("over" in board.column("In progress", band).dataset));
    board.fire(board.column("In progress", band), "drop");
    assert.equal(said(), "#29 did not move: a drop changes only its Status, not its area.");
    assert.deepEqual([board.targets(), board.fire(board.column("In progress", band), "dragover")], [[], false], "the drag is over");
    board.body.replaceChildren();
  }
  assert.deepEqual([board.sent, board.where(29)], [[], "Ready"]);

  board.fire(board.card(29), "dragstart");
  board.fire(board.column("In progress", 0), "drop");
  await board.settle();
  assert.deepEqual([board.sent, said()], [[["/api/board/move", "PVTI_29", "s1", "s2"]], ""]);

  // By readiness no column takes a drop, so another area's band does not look as if it did.
  const byReadiness = await moving(t, { filter: { group: "area", readiness: true } }, { items, area: areas });
  const readiness = byReadiness.root.within().filter((/** @type {any} */ node) => node.attributes.class === "column");
  assert.ok(readiness.length >= 2);
  byReadiness.fire(byReadiness.card(29), "dragstart");
  assert.deepEqual(readiness.map((/** @type {any} */ column) => byReadiness.fire(column, "dragover")), readiness.map(() => false));
});

test("a refused move puts the card back with the reason, and offers no Undo", async (t) => {
  const board = await moving(t);
  board.move(2);
  await board.settle();
  assert.equal(board.where(29), "In progress");
  await board.answers[0]("GitHub refused the change");
  assert.deepEqual([board.where(29), board.errors, board.said], ["Ready", ["#29 did not move: GitHub refused the change"], []]);
});

test("quick moves of one card are written in order and end in one notice, whose Undo goes back to where they began", async (t) => {
  const board = await moving(t);
  board.move(2);
  board.move(3);
  await board.settle();
  assert.equal(board.sent.length, 1, "the second waits for the first");
  await board.answers[0]();
  assert.deepEqual(board.said, []);
  await board.answers[1]();
  assert.deepEqual(board.said.map(({ text }) => text), [`Moved #29 to Done. ${STATUS_ONLY}`]);
  await board.undo(board.said[0]);
  await board.answers[2]();
  assert.deepEqual(board.sent.map((move) => move.slice(2)), [["s1", "s2"], ["s2", "s3"], ["s3", "s1"]]);
  assert.deepEqual([board.where(29), board.bar, board.said.length], ["Ready", ["Moved #29 back to Ready"], 1]);

  board.move(2); // there and back again: nothing is left to undo
  board.move(1);
  await board.settle();
  await board.answers[3]();
  await board.answers[4]();
  assert.deepEqual([board.where(29), board.bar.length, board.said.length], ["Ready", 2, 1]);

  board.move(2); // the last of two is refused: the first stands, and can be undone
  board.move(3);
  await board.settle();
  await board.answers[5]();
  await board.answers[6]("GitHub refused the change");
  assert.deepEqual([board.where(29), board.errors.length, board.said.map(({ text }) => text)[1]], ["In progress", 1, `Moved #29 to In progress. ${STATUS_ONLY}`]);
});

test("a move made while an Undo is written has an Undo of its own, to where that one put the card", async (t) => {
  const board = await moving(t);
  board.move(2);
  await board.settle();
  await board.answers[0]();
  await board.undo(board.said[0]);
  board.move(3);
  await board.settle();
  await board.answers[1]();
  await board.answers[2]();
  await board.undo(board.said[1]);
  assert.deepEqual(board.sent.map((move) => move.slice(2)), [["s1", "s2"], ["s2", "s1"], ["s1", "s3"], ["s3", "s1"]]);
});

test("a move back pressed before the first one is drawn is sent too", async (t) => {
  const board = await moving(t);
  const post = board.panel.webview.postMessage, held = /** @type {any[]} */ ([]);
  board.panel.webview.postMessage = (message) => held.push(message);
  const press = (/** @type {string} */ key) => board.card(29).on.keydown({ key, altKey: true, target: board.card(29), currentTarget: board.card(29), preventDefault() {} });
  press("ArrowRight");
  press("ArrowLeft");
  board.panel.webview.postMessage = post;
  held.forEach((message) => post(message));
  await board.settle();
  await board.answers[0]();
  await board.answers[1]?.();
  assert.deepEqual([board.sent.map((move) => move.slice(2)), board.where(29)], [[["s1", "s2"], ["s2", "s1"]], "Ready"]);
});

test("an Undo writes nothing once the card has moved on or another sign-in no longer shows it", async (t) => {
  const board = await moving(t);
  board.move(2);
  await board.settle();
  await board.answers[0]();
  await board.reread({ items: [{ ...board.now.items[0], ...standing(3) }, ...board.now.items.slice(1)] });
  await board.undo(board.said[0]);
  assert.match(board.said[1].text, /^#29 was not put back: it has changed since/);

  board.move(1);
  await board.settle();
  await board.answers[1]();
  await board.reread({ signin: "narrow", items: board.now.items.slice(1) });
  await board.undo(board.said[2]);
  assert.match(board.said[3].text, /^#29 was not put back: the board does not show it now/);
  assert.deepEqual([board.sent.length, board.where(5)], [2, "Backlog"]);
});

// #29 as a fresh ticket on that board, on a deck that names the Status of queued work, moved there by its first move.
const fresh = (/** @type {any} */ more = {}) => ({ ...mine(29), ...standing(1), labels: ["kind:implementation"], blocked_by: [], flow: { state: "ready", blockers: [], untracked: [], guarded: false }, ...more });
// What the notice's run tells the deck it was offered on.
const offered = { board: "solo/4", signin: "wide", viewer: "sam", status_id: "s2" };
async function started(/** @type {any} */ t, /** @type {any} */ card = {}, /** @type {any} */ change = {}) {
  const board = await moving(t, {}, { items: [fresh(card), { ...mine(5), ...standing(0) }], tasks: [], queued: "In progress", viewer: "sam", ...change });
  board.now.run ||= async () => {
    const task = work({ id: 46, issue: 29, state: "queued" });
    board.now.tasks = [task];
    Object.assign(board.now.items[0], { task, actions: ["move"] });
    return { id: 46, title: "Card 29" };
  };
  board.move(2);
  await board.settle();
  await board.answers[0]();
  return board;
}

test("a fresh card moved to the Status of queued work offers its run beside Undo: moving or cancelling queues nothing, confirming queues one task", async (t) => {
  const board = await started(t);
  assert.deepEqual(board.said.map(({ text, buttons }) => [text, buttons]), [[`Moved #29 to In progress. ${STATUS_ONLY}`, ["Undo", "Implement"]]]);
  assert.deepEqual([board.asked, board.runs], [[], []], "the move alone starts and asks nothing");
  await board.choose(board.said[0], "Implement");
  assert.deepEqual([board.asked.length, board.asked[0].modal, board.asked[0].buttons], [1, true, ["Implement #29"]]);
  assert.match(board.asked[0].text, /^Start a development task on solo\/notes #29\?/);
  await board.choose(board.asked[0], undefined);
  assert.deepEqual([board.runs, board.where(29), board.sent.length], [[], "In progress", 1]);

  const again = await started(t);
  await again.choose(again.said[0], "Implement");
  await again.choose(again.asked[0], "Implement #29");
  assert.deepEqual([again.runs, again.asked.length, again.said.at(-1).text], [[{ item: "PVTI_29", kind: "dev", offered }], 1, "Queued deck task #46 Card 29"]);

  const undone = await started(t);
  await undone.undo(undone.said[0]);
  await undone.answers[1]();
  assert.deepEqual([undone.where(29), undone.bar, undone.said.length, undone.asked, undone.runs], ["Ready", ["Moved #29 back to Ready"], 1, [], []]);
});

test("the run a move's notice offers asks before it takes an issue over", async (t) => {
  const taken = Object.assign(new Error("Assigned to kim"), { status: 409, body: { assignees: ["kim"] } });
  const board = await started(t, { assignees: ["kim"] }, { run: async (/** @type {any} */ body) => { if (!body.takeover) throw taken; return { id: 46, title: "Card 29" }; } });
  await board.choose(board.said[0], "Implement");
  await board.choose(board.asked[0], "Implement #29");
  assert.match(board.asked[1].text, /^#29 is assigned to kim\. Take it over\?/);
  await board.choose(board.asked[1], "Take it over");
  assert.deepEqual(board.runs, [{ item: "PVTI_29", kind: "dev", offered }, { item: "PVTI_29", kind: "dev", offered, takeover: ["kim"] }]);
});

test("a move's notice offers the run the card's drawer leads with, and none where one cannot be told to be allowed", async (t) => {
  const flow = fresh().flow;
  const offers = async (/** @type {any} */ card, /** @type {any} */ change = {}) => {
    const board = await started(t, card, change);
    assert.equal(board.said[0].buttons[0], "Undo");
    board.card(29).on.click(click);
    await board.settle();
    const lead = board.root.within().find((/** @type {any} */ node) => /^drawer-do-/.test(node.dataset.key || ""));
    return [board.said[0].buttons.slice(1).join(), lead ? lead.textContent.trim() : ""];
  };
  for (const [kind, label] of [["research", "Research"], ["implementation", "Implement"], ["spike", "Implement"], ["decision", "Decision"]]) {
    assert.deepEqual(await offers({ kind }), [label, label], kind);
  }
  const none = /** @type {[string, any, any?][]} */ ([
    ["a task works it", {}, { tasks: [work({ issue: 29 })] }], ["an open pull request works it", { prs: [{ number: 9, state: "OPEN" }] }],
    ["guarded", { flow: { ...flow, guarded: true } }], ["blocked", { flow: { ...flow, state: "blocked" } }], ["parked", { flow: { ...flow, state: "parked" } }],
    ["ready, with an open blocker", { flow: { ...flow, blockers: [{ repo: null, number: 5, state: "OPEN" }] } }],
    ["no label, with a blocker that has no ticket", { flow: { ...flow, state: "", untracked: ["A review"] } }],
    ["a Blocked by line the deck could not read", { blocked_by: null }], ["not an open ticket", { flow: null }], ["closed", { flow: { needs_owner: false } }],
    ["no kind", { labels: [] }], ["another kind", { kind: "chore" }], ["a run the deck does not allow", { actions: ["research", "move"] }],
    ["another Status for queued work", {}, { queued: "Ready" }], ["a Status the board lacks", {}, { queued: "Doing" }], ["a deck that names none", {}, { queued: undefined }]]);
  for (const [name, card, change] of none) assert.equal((await offers(card, change))[0], "", name);
  assert.equal((await offers({}, { queued: "in PROGRESS" }))[0], "Implement", "the deck finds the Status whatever its case");
  const refused = await moving(t, {}, { items: [fresh()], tasks: [], queued: "In progress" });
  refused.move(2);
  await refused.settle();
  await refused.answers[0]("GitHub refused the change");
  assert.deepEqual([refused.said, refused.errors.length], [[], 1]);
});

test("a move's old notice starts nothing once the card, its board or the sign-in is no longer as it was", async (t) => {
  const later = /** @type {[RegExp, (board: any) => Promise<any> | void][]} */ ([
    [/it has moved since/, (board) => { Object.assign(board.now.items[0], standing(3)); }], // on GitHub, and not read here yet
    [/it has moved since/, async (board) => { board.move(3); await board.settle(); }], // still on its way
    [/the board does not show it now/, (board) => { board.now.items.shift(); }],
    [/the sign-in for its board changed/, (board) => { board.now.signin = "narrow"; }],
    [/the sign-in for its board changed/, (board) => { board.now.viewer = "kim"; }],
    [/the deck could not read its board/, (board) => { board.now.unread = "GitHub did not answer"; }],
    [/the board no longer offers that run/, (board) => { board.now.tasks = [work({ issue: 29 })]; }],
    [/the board no longer offers that run/, (board) => { board.now.items[0].flow.guarded = true; }],
    [/the board no longer offers that run/, (board) => { board.now.items[0].labels = ["kind:research"]; }],
    [/the board no longer offers that run/, (board) => { board.now.queued = "Ready"; }],
    [/its tab no longer shows solo\/4/, (board) => board.host.send("solo/4", { command: "pick", key: "solo/5" })],
    [/its tab no longer shows solo\/4/, (board) => { board.dispose(); }]]);
  const boards = [{ key: "solo/4", title: "Lantern" }, { key: "solo/5", title: "Bare" }];
  for (const [why, change] of later) {
    const early = await started(t, {}, { boards });
    await change(early);
    await early.choose(early.said[0], "Implement");
    assert.match(early.said[1].text, new RegExp(`^#29 was not started: ${why.source}\\. No task was queued\\.$`));
    assert.deepEqual([early.asked, early.runs], [[], []], why.source);

    const late = await started(t, {}, { boards }); // while its question is open
    await late.choose(late.said[0], "Implement");
    await change(late);
    late.host.boardChanged("*");
    await late.settle();
    await late.choose(late.asked[0], "Implement #29");
    assert.match(late.said.at(-1).text, why);
    assert.deepEqual(late.runs, [], why.source);
  }
});

test("the deck's refusal of the run a move's notice offered is shown, and nothing is queued", async (t) => {
  // The board the deck answers with is its own copy, so the card still looks as it was offered.
  const refusal = Object.assign(new Error("Issue #29 is guarded: run it from its card"), { status: 409, body: {} });
  const board = await started(t, {}, { run: async () => { throw refusal; } });
  await board.choose(board.said[0], "Implement");
  await board.choose(board.asked[0], "Implement #29");
  assert.deepEqual([board.errors, board.said.length], [["#29 did not start: Issue #29 is guarded: run it from its card"], 1]);
});

test("two notices of one card, moved there twice, ask once and queue one task", async (t) => {
  const board = await started(t);
  board.move(1);
  await board.settle();
  await board.answers[1]();
  assert.deepEqual(board.said[1].buttons, ["Undo"], "another Status than that of queued work offers no run");
  board.move(2);
  await board.settle();
  await board.answers[2]();
  await board.choose(board.said[0], "Implement");
  await board.choose(board.said[2], "Implement");
  assert.equal(board.asked.length, 1);
  await board.choose(board.asked[0], "Implement #29");
  assert.equal(board.runs.length, 1);
});

// A board of the states a card can be in, as its lines say them: `line(n)` is one card's top line, title and status line.
const states = [
  { ...mine(1), title: "Ready to start", labels: ["kind:implementation"], priority: "Low", flow: { state: "ready", blockers: [], batch: true } },
  { ...mine(2), title: "A session asks", labels: ["kind:research"], priority: "Urgent", task: { id: 41, state: "working" } },
  { ...mine(3), title: "Tests run", priority: "Medium", size: "M", issue_type: "Bug", task: { id: 42, state: "testing" }, flow: { state: "ready", blockers: [], guarded: true },
    prs: [{ number: 90, state: "OPEN" }] },
  { ...mine(4), title: "Waits for others", priority: "High", flow: { state: "blocked", blockers: [{ number: 1, state: "OPEN" }, { number: 2, state: "OPEN" }, { number: 3, state: "OPEN" }] } },
  { ...mine(5), title: "Has its own run", flow: { state: "ready", blockers: [], guarded: true } },
  { ...mine(6), title: "Set aside", flow: { state: "parked", blockers: [] } },
  { ...mine(7), title: "Closed too early", state: "CLOSED" },
  { ...mine(8), title: "Has parts", sub: { total: 3, completed: 1 } }];
const stateFields = { status: day.fields.status, priority: { options: ["Urgent", "High", "Medium", "Low"].map((name, n) => ({ id: `p${n}`, name })) } };
const stateTasks = [work({ id: 41, waiting: true }), work({ id: 42, issue: 3, state: "testing", state_label: "Running tests" })];
async function carded(/** @type {any} */ t, /** @type {any} */ saved = {}, /** @type {any} */ project = {}, /** @type {any[]} */ rows = states, /** @type {any} */ wiring = {}, /** @type {any} */ fields = stateFields) {
  const answer = { ...soloBoard(...rows), fields };
  const board = await filtering(t, () => ({ ...answer, project: { ...answer.project, ...project } }), saved, { state: () => ({ tasks: stateTasks, projects: [], runner: {} }), ...wiring });
  const text = (/** @type {any} */ node) => (node ? node.textContent.replace(/\s+/g, " ").trim() : "");
  const part = (/** @type {number} */ number, /** @type {string} */ name) => board.at(`card-PVTI_${number}`).within().find((/** @type {any} */ node) => node.attributes.class === name);
  return { ...board, part, line: (/** @type {number} */ number) => ["bcard-top", "bcard-title", "bcard-status"].map((name) => text(part(number, name))),
           icons: (/** @type {number} */ number, /** @type {string} */ name) => part(number, name).within().map((/** @type {any} */ node) => /codicon-(\S+)/.exec(node.attributes.class || "")?.[1]).filter(Boolean) };
}

test("a card says its kind, priority and where it stands in words, each state beside an icon, and nothing for a priority it lacks", async (t) => {
  const board = await carded(t);
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 8].map(board.line), [
    ["#1 Implementation Low priority", "Ready to start", "Ready"],
    ["#2 Research Urgent priority", "A session asks", "Waits on you · task #41"],
    ["#3 Bug Medium priority", "Tests run", "Running tests · task #42 Guarded #90"],
    ["#4 High priority", "Waits for others", "Blocked by #1, #2 +1"],
    ["#5", "Has its own run", "Ready Guarded"],
    ["#6", "Set aside", "Parked"],
    ["#7", "Closed too early", "Closed"],
    ["#8 Epic", "Has parts", "1/3"]]);
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7].map((n) => board.icons(n, "bcard-status")), [["play"], ["question"], ["circle-filled", "shield", "git-pull-request"],
    ["circle-slash"], ["play", "shield"], ["debug-pause"], ["issue-closed"]]);
  assert.equal(new Set([1, 2, 3, 4].map((n) => board.icons(n, "bcard-top")[0])).size, 4, "each priority has a shape of its own");
  assert.ok(!board.root.within().some((node) => node.attributes.class === "card bcard" && node.within().some((/** @type {any} */ inner) => /\bchip\b/.test(inner.attributes.class || ""))));
});

test("a focused card's name says what its lines show, and its drawer still has the size, the type and the pull request", async (t) => {
  const board = await carded(t);
  const name = (/** @type {number} */ number) => board.at(`card-PVTI_${number}`).attributes["aria-label"];
  assert.equal(name(3), "#3 Tests run, Bug, Medium priority, Running tests · task #42, Guarded, pull request #90 open");
  assert.equal(name(4), "#4 Waits for others, High priority, Blocked by #1, #2 +1");
  assert.equal(name(8), "#8 Has parts, Epic, 1 of 3 sub-issues closed");
  board.at("card-PVTI_3").on.click();
  await board.settle();
  assert.match(board.root.textContent.replace(/\s+/g, " "), /Type Bug Priority Medium Size M/);
  assert.ok(board.at("drawer-pr-90"));
});

// A board that names an area field, whose cards are in the areas given: null is a card with none.
const LONG_AREA = "Documentation, tutorials and translated release notes";
const areaFields = { ...stateFields, area: { id: "a", name: "Area", options: ["Docs", "Engine", LONG_AREA].map((name, n) => ({ id: `a${n}`, name })) } };
const inAreas = (/** @type {any[]} */ rows, /** @type {(string | null)[]} */ ...areas) => rows.map((row, n) => ({ ...row, area: areas[n] || null }));
const areaChips = (/** @type {any} */ card) => card.within().filter((/** @type {any} */ node) => /\barea\b/.test(node.attributes.class || ""));

test("a card shows its area as one chip, with the whole name in its text, its title, its accessible name and the card's name, and none where it has none", async (t) => {
  const board = await carded(t, {}, {}, inAreas(states, "Engine", null, null, LONG_AREA), {}, areaFields);
  assert.deepEqual([1, 2, 4].map((n) => board.line(n)[0]), ["#1 Implementation Engine Low priority", "#2 Research Urgent priority", `#4 ${LONG_AREA} High priority`]);
  assert.deepEqual([1, 2, 4].map((n) => areaChips(board.at(`card-PVTI_${n}`)).map((/** @type {any} */ chip) => [chip.textContent, chip.attributes.title, chip.attributes["data-tone"]])),
    [[["Engine", "Engine", undefined]], [], [[LONG_AREA, LONG_AREA, undefined]]]);
  // A plain span takes no name of its own, so the chip has a role that does.
  const [long] = areaChips(board.at("card-PVTI_4"));
  assert.deepEqual([long.attributes.role, long.attributes["aria-label"]], ["group", LONG_AREA]);
  assert.equal(board.at("card-PVTI_1").attributes["aria-label"], "#1 Ready to start, Implementation, Engine area, Low priority, Ready");
  assert.equal(board.at("card-PVTI_2").attributes["aria-label"], "#2 A session asks, Research, Urgent priority, Waits on you · task #41");
});

test("the drawer lists a card's area after its priority, No area where it has none, and nothing on a board without the field", async (t) => {
  const facts = async (/** @type {any} */ board, /** @type {number} */ number) => {
    board.at(`card-PVTI_${number}`).on.click();
    await board.settle();
    return board.root.within().find((/** @type {any} */ node) => node.attributes.class === "facts").textContent.replace(/\s+/g, " ");
  };
  const board = await carded(t, {}, {}, inAreas(states, "Engine"), {}, areaFields);
  assert.match(await facts(board, 1), /Priority Low Area Engine +Assignees/);
  assert.match(await facts(board, 3), /Priority Medium Area No area +Size M/);
  assert.doesNotMatch(await facts(await carded(t), 3), /area/i);
});

test("a card keeps its area chip grouped by epic and by readiness", async (t) => {
  const under = { number: 8, title: "Has parts" };
  const rows = inAreas(states, "Engine").map((row) => (row.number === 1 ? { ...row, parent: under } : row));
  for (const filter of [{ group: "epic" }, { group: "epic", readiness: true }]) {
    const board = await carded(t, { filter }, {}, rows, {}, areaFields);
    assert.deepEqual(areaChips(board.at("card-PVTI_1")).map((/** @type {any} */ chip) => chip.textContent), ["Engine"], JSON.stringify(filter));
  }
});

// The bands a board shows: each one's name, its heading in words, and the numbers of its cards.
const areaIds = (/** @type {any[]} */ rows) => rows.map((row) => ({ ...row, area_id: (areaFields.area.options.find((o) => o.name === row.area) || { id: null }).id }));
const bandsOf = (/** @type {any} */ board) => board.root.within().filter((/** @type {any} */ node) => node.attributes.class === "lane").map((/** @type {any} */ lane) => [
  lane.attributes["aria-label"], lane.within().find((/** @type {any} */ node) => node.attributes.class === "lane-head").textContent.replace(/\s+/g, " ").trim(),
  lane.within().map((/** @type {any} */ node) => /^card-PVTI_(\d+)$/.exec(node.dataset.key || "")?.[1]).filter(Boolean).map(Number).sort()]);

test("Group by offers Area on a board that names the field, and the filter stays from Status to Epic to Area and back", async (t) => {
  const under = { number: 8, title: "Has parts" };
  const rows = areaIds(inAreas(states, "Engine", "Docs", "Docs", null, null, null, "Docs", "Engine")).map((row) => (row.number === 1 ? { ...row, parent: under } : row));
  const board = await carded(t, { filter: { kind: "implementation" } }, {}, rows, {}, areaFields);
  const offers = (/** @type {any} */ shown) => shown.at("view-group").children.map((/** @type {any} */ option) => option.textContent);
  assert.deepEqual(offers(board), ["Status", "Epic", "Area"]);
  const flat = columnsOf(board);
  await board.view("group", "epic");
  assert.deepEqual(bandsOf(board).map(([, , cards]) => cards), [[1]]);
  await board.view("group", "area");
  assert.deepEqual(bandsOf(board), [["Area: Engine", "Engine 1 open · 1 ready", [1]]]);
  assert.deepEqual([board.state().filter.group, board.state().filter.lanes, board.seen().applied.length], ["area", false, 1]);
  await board.press("filters-clear");
  assert.deepEqual(bandsOf(board), [["Area: Docs", "Docs 2 open · 2 working · 1 done", [2, 3, 7]], ["Area: Engine", "Engine 1 open · 1 ready", [1, 8]],
                                    ["Area: No area", "No area 3 open · 1 ready · 1 blocked", [4, 5, 6]]]);
  await board.view("readiness", true);
  assert.ok(columnsOf(board).includes("Working, 2 cards"));
  assert.equal(bandsOf(board)[0][1], "Docs 2 open · 2 working · 1 done", "the heading counts the same either way");
  const reopened = await carded(t, structuredClone(board.state()), {}, rows, {}, areaFields);
  assert.deepEqual([viewed(reopened), bandsOf(reopened)], [["area", true, true], bandsOf(board)], "a reload keeps the grouping");
  await board.choose("kind", "implementation");
  await board.view("group", "status");
  assert.deepEqual([columnsOf(board), board.at("view-readiness")], [flat, null]);

  const bare = await carded(t, { filter: { group: "area", readiness: true } }, {}, inAreas(states), {}, stateFields);
  assert.deepEqual([offers(bare), viewed(bare), bandsOf(bare)], [["Status", "Epic"], ["status", undefined, true], []]);
  assert.equal(bare.state().filter.group, "area", "it applies again once the board has the field");

  const same = await carded(t, { filter: { group: "area" } }, {}, inAreas(states), {}, { ...stateFields, area: stateFields.status });
  assert.deepEqual([offers(same), viewed(same)[0], bandsOf(same)], [["Status", "Epic"], "status", []], "an area field that is the Status field");
});

// A board that names an area field, beside solo/5, which has none. `tick` changes one of the filter's checkboxes, by the
// name of its area ("" is No area), `ticks` lists them, and `aside` is what the board says of the areas set aside.
async function areaTab(/** @type {any} */ t, /** @type {any} */ saved = {}, /** @type {any} */ now = { fields: areaFields }) {
  const rows = areaIds(inAreas(filterRows, "Docs", "Engine", "Docs", null));
  const bare = { ...soloBoard(privateRow(5, "Plain")), project: { key: "solo/5", title: "Bare", repos: ["solo/notes"] } };
  const board = await filtering(t, (route) => (route.endsWith("number=5") ? bare : { ...soloBoard(...rows), fields: now.fields }), saved);
  const boxes = () => board.keys("filter-area-").map(board.at);
  return { ...board,
           ticks: () => boxes().map((box) => `${box.parent.textContent.trim()}${box.checked ? " *" : ""}`),
           tick: async (/** @type {string} */ area) => {
             const box = board.at(`filter-area-${area}`);
             box.focus();
             box.checked = !box.checked;
             box.on.change();
             await board.settle();
           },
           aside: () => board.at("aside")?.parent.textContent.replace(/\s+/g, " ").trim() || "",
           reread: async (/** @type {any} */ fields) => { now.fields = fields; board.host.boardChanged("solo/4"); await board.settle(); },
           pick: async (/** @type {string} */ from, /** @type {string} */ to) => { await board.host.send(from, { command: "pick", key: to }); await board.settle(); } };
}

test("areas are ticked and unticked under Filters, each counted and removable, and Clear filters unticks them all", async (t) => {
  const board = await areaTab(t);
  await board.press("filters");
  assert.deepEqual(board.ticks(), ["Docs", "Engine", LONG_AREA, "No area"]);
  await board.tick("Docs");
  await board.tick("");
  assert.equal(focused, board.at("filter-area-"), "the focus stays on the checkbox through the render");
  assert.deepEqual(board.ticks(), ["Docs *", "Engine", LONG_AREA, "No area *"]);
  assert.deepEqual(board.seen(), { cards: [1, 3, 4], count: "3 of 4", applied: ["Area: Docs", "Area: No area"], button: "Filters 2", open: ["true", true] });
  assert.equal(columnsOf(board)[0], "Backlog, 3 cards");
  await board.tick("");
  assert.deepEqual([board.seen().cards, board.seen().applied], [[1, 3], ["Area: Docs"]]);
  await board.tick("Engine");
  board.escape(board.at("filter-area-Engine"));
  assert.deepEqual([board.seen().open, focused], [["false", false], board.at("filters")]);
  assert.deepEqual(board.seen().applied, ["Area: Docs", "Area: Engine"], "they show while the controls do not");
  await board.press("applied-area-Docs");
  assert.deepEqual([board.seen().cards, focused], [[2], board.at("applied-area-Engine")]);
  const again = await areaTab(t, structuredClone(board.state()));
  assert.deepEqual([again.seen().cards, again.seen().applied], [[2], ["Area: Engine"]], "a reload keeps them");
  await board.press("filters-clear");
  assert.deepEqual([board.seen().cards, board.seen().applied, [...board.state().filter.area]], [[1, 2, 3, 4], [], []]);
});

test("areas ticked before the board answers are all kept", async (t) => {
  const board = await areaTab(t);
  const post = board.webview.postMessage;
  const answers = /** @type {any[]} */ ([]);
  board.webview.postMessage = (/** @type {any} */ data) => answers.push(data);
  await board.tick("Docs");
  await board.tick("Engine");
  for (const answer of answers) post(answer);
  assert.deepEqual([board.seen().cards, board.seen().applied], [[1, 2, 3], ["Area: Docs", "Area: Engine"]]);
});

test("an area renamed on GitHub is set aside and named above the board, hides no card, and applies again under its name", async (t) => {
  const renamed = { ...areaFields, area: { ...areaFields.area, options: areaFields.area.options.map((o) => (o.name === "Docs" ? { ...o, name: "Guides" } : o)) } };
  const board = await areaTab(t, { filter: { area: ["Docs"] } });
  assert.deepEqual([board.seen().cards, board.aside()], [[1, 3], ""]);
  await board.reread(renamed);
  assert.deepEqual([board.seen().cards, board.seen().applied, board.seen().button], [[1, 2, 3, 4], [], "Filters"]);
  assert.match(board.aside(), /^This board has no area named "Docs" now, so the filter leaves it out\./);
  await board.tick("Engine");
  assert.deepEqual([board.seen().cards, board.seen().applied], [[2], ["Area: Engine"]]);
  await board.reread(areaFields);
  assert.deepEqual([board.seen().cards, board.seen().applied, board.aside()], [[1, 2, 3], ["Area: Docs", "Area: Engine"], ""]);
  await board.reread(renamed);
  await board.press("aside");
  assert.deepEqual([[...board.state().filter.area], board.aside(), focused], [["Engine"], "", board.at("filters")]);
});

test("a board without the area field has no Area filter and says that it is set aside, and it applies again on the way back", async (t) => {
  const board = await areaTab(t, { filter: { area: ["Docs", ""] } });
  assert.deepEqual(board.seen().cards, [1, 3, 4]);
  await board.pick("solo/4", "solo/5");
  assert.deepEqual([board.keys("filter-area"), board.seen().cards, board.seen().applied, board.seen().button], [[], [5], [], "Filters"]);
  assert.match(board.aside(), /^This board has no area field, so the area filter is set aside: "Docs", No area\./);
  await board.pick("solo/5", "solo/4");
  assert.deepEqual([board.seen().cards, board.seen().applied, board.aside()], [[1, 3, 4], ["Area: Docs", "Area: No area"], ""]);
  await board.pick("solo/4", "solo/5");
  await board.press("filters-clear");
  assert.deepEqual([board.aside(), board.at("filters-clear"), [...board.state().filter.area]], ["", null, []]);
});

test("an area named No area is told apart from the choice of cards with none, under Filters and among the selections", async (t) => {
  const taken = { ...areaFields, area: { ...areaFields.area, options: areaFields.area.options.map((o) => (o.name === "Engine" ? { ...o, name: "no area" } : o)) } };
  const board = await areaTab(t, {}, { fields: taken });
  assert.deepEqual(board.ticks(), ["Docs", "no area", LONG_AREA, "No area (not set)"]);
  await board.tick("no area");
  await board.tick("");
  assert.deepEqual(board.seen().applied, ["Area: no area", "Area: No area (not set)"]);
  assert.equal(board.at("applied-area-").attributes["aria-label"], "Remove filter Area: No area (not set)");
  await board.press("applied-area-");
  assert.deepEqual([[...board.state().filter.area], board.seen().applied], [["no area"], ["Area: no area"]]);
});

test("an area named No area with two spaces, which the board shows as one, is told apart too", async (t) => {
  const taken = { ...areaFields, area: { ...areaFields.area, options: areaFields.area.options.map((o) => (o.name === "Engine" ? { ...o, name: "No  area" } : o)) } };
  const board = await areaTab(t, { filter: { area: ["No  area", ""] } }, { fields: taken });
  await board.press("filters");
  assert.deepEqual(board.keys("filter-area-").map((key) => board.at(key).parent.attributes.title), ["Docs", "No  area", LONG_AREA, "No area (not set)"]);
  assert.equal(board.at("applied-area-").attributes["aria-label"], "Remove filter Area: No area (not set)");
  assert.deepEqual([...board.state().filter.area], ["No  area", ""], "the filter keeps the area's own name");
});

test("the names of the areas set aside take the keyboard's focus, so that the arrow keys scroll them, and keep it through a refresh", async (t) => {
  const board = await areaTab(t, { filter: { area: ["Gone"] } });
  const text = board.at("aside-text");
  assert.match(text.textContent, /no area named "Gone"/);
  assert.deepEqual([text.attributes.tabindex, text.attributes.role, text.attributes["aria-label"]], ["0", "group", "Left out of the filters"]);
  text.focus();
  await board.reread(areaFields);
  assert.deepEqual([focused === board.at("aside-text"), focused === text], [true, false]);
});

test("the applied selections are a list of their own, and Clear filters stays outside it", async (t) => {
  const board = await areaTab(t, { filter: { area: ["Docs", "Engine", ""] } });
  const list = board.at("applied-area-Docs").parent;
  assert.equal(list.attributes.class, "applied-chips");
  assert.equal(list.contains(board.at("filters-clear")), false);
});

test("Done in an area's band shows all its cards when asked, and its newest again", async (t) => {
  const rows = areaIds([1, 2, 3, 4, 5, 6].map((n) => ({ ...mine(n), status: "Done", status_id: "s4", state: "CLOSED", area: n < 6 ? "Docs" : "Engine" })));
  const board = await carded(t, { filter: { group: "area" } }, {}, rows, {}, { ...areaFields, status: { options: [{ id: "s4", name: "Done" }] } });
  const link = (/** @type {RegExp} */ says) => present(board.root.within().find((/** @type {any} */ node) => node.tag === "button" && says.test(node.textContent.trim())), `the button ${says}`);
  const shown = () => bandsOf(board).map(([, , cards]) => cards.length);
  assert.deepEqual(shown(), [3, 1]);
  link(/^Show all 5$/).on.click(click);
  await board.settle();
  assert.deepEqual(shown(), [5, 1]);
  link(/^Show the newest 3$/).on.click(click);
  await board.settle();
  assert.deepEqual(shown(), [3, 1]);
});

// The bands a board shows, by the text of their headings' names: whether each is expanded, by its toggle, and its cards.
const foldsOf = (/** @type {any} */ board) => Object.fromEntries(board.root.within().filter((/** @type {any} */ node) => node.attributes.class === "lane").map((/** @type {any} */ lane) => {
  const toggle = lane.within().find((/** @type {any} */ node) => (node.dataset.key || "").startsWith("band-"));
  return [lane.attributes["aria-label"].replace("Area: ", ""), [toggle.attributes["aria-expanded"], lane.within().map((/** @type {any} */ node) => /^card-PVTI_(\d+)$/.exec(node.dataset.key || "")?.[1]).filter(Boolean).join()]];
}));
const areasNow = () => areaIds(inAreas([mine(1), mine(2), mine(3)], "Docs", "Engine", null));

test("a collapsed band keeps its heading, counts and focus and shows no card, through a live update, a filter and a reload", async (t) => {
  let rows = areasNow();
  const open = (/** @type {any} */ saved) => filtering(t, () => ({ ...soloBoard(...rows), fields: areaFields }), saved);
  const board = await open({ filter: { group: "area" } });
  assert.deepEqual(foldsOf(board), { Docs: ["true", "1"], Engine: ["true", "2"], "No area": ["true", "3"] });
  const toggle = board.at("band-area:a0");
  assert.deepEqual([toggle.tag, toggle.attributes["aria-label"]], ["button", "Cards of Docs"]);
  toggle.focus();
  await board.press("band-area:a0");
  const folded = { Docs: ["false", ""], Engine: ["true", "2"], "No area": ["true", "3"] };
  assert.deepEqual(foldsOf(board), folded);
  assert.equal(focused, board.at("band-area:a0"), "the focus stays on the toggle");
  assert.equal(bandsOf(board)[0][1], "Docs 1 open");

  rows = [...rows, ...areaIds(inAreas([mine(4), mine(5)], "Docs", LONG_AREA))]; // a card more in it, and a band that is new
  board.host.boardChanged("solo/4");
  await board.settle();
  const grown = { ...folded, [LONG_AREA]: ["true", "5"] };
  assert.deepEqual(foldsOf(board), grown);
  assert.equal(bandsOf(board)[0][1], "Docs 2 open");
  assert.equal(focused, board.at("band-area:a0"));

  const search = async (/** @type {string} */ text) => {
    Object.assign(board.at("board-search"), { value: text }).on.input();
    board.timers.at(-1)?.();
    await board.settle();
  };
  await search("Card 2");
  assert.deepEqual(foldsOf(board), { Engine: ["true", "2"] });
  await search("");
  assert.deepEqual(foldsOf(board), grown);
  assert.deepEqual(foldsOf(await open(structuredClone(board.state()))), grown);
  await board.press("band-area:a0");
  assert.deepEqual(foldsOf(board).Docs, ["true", "1,4"]);
});

test("collapsed bands are the board's and the grouping's own, and those of a band that is gone are dropped from the tab's state", async (t) => {
  const under = { parent: { number: 8, title: "Engine", repo: "solo/notes" } };
  let rows = areasNow().map((row) => (row.number === 1 ? { ...row, ...under } : row));
  const saved = { filter: { group: "area" } };
  const board = await filtering(t, () => ({ ...soloBoard(...rows), fields: areaFields }), saved);
  const reread = async () => { board.host.boardChanged("solo/4"); await board.settle(); };
  const kept = (/** @type {any} */ shown) => structuredClone(shown.state().filter.collapsed);
  for (const key of ["band-area:a0", "band-area:a1"]) await board.press(key);
  await board.view("group", "epic");
  assert.deepEqual(foldsOf(board), { "Epic #8": ["true", "1"], "No epic": ["true", "2,3"] });
  await board.press("band-solo/notes#8");
  await board.press("band-none");
  const held = { epic: ["solo/notes#8", "none"], area: ["area:a0", "area:a1"] };
  assert.deepEqual(kept(board), { "solo/4": held });

  const pick = async (/** @type {string} */ key) => { board.at("board-pick").value = key; board.at("board-pick").on.change(); await board.settle(); };
  await pick("solo/5");
  assert.deepEqual(foldsOf(board), { "Epic #8": ["true", "1"], "No epic": ["true", "2,3"] }, "another board has none");
  await pick("solo/4");
  assert.deepEqual(foldsOf(board), { "Epic #8": ["false", ""], "No epic": ["false", ""] });

  rows = areasNow();
  await reread();
  assert.deepEqual(kept(board)["solo/4"], { ...held, epic: ["none"] });
  const reopened = await filtering(t, () => ({ ...soloBoard(...rows.slice(1)), fields: areaFields }), { filter: { group: "epic", collapsed: { "solo/4": held } } });
  assert.deepEqual(kept(reopened)["solo/4"].epic, ["none"], "also from a tab reopened after it went");
  rows = rows.map((row) => (row.number === 1 ? { ...row, ...under } : row));
  await reread();
  assert.deepEqual(foldsOf(board), { "Epic #8": ["true", "1"], "No epic": ["false", ""] }, "one that comes back is expanded");
});

test("Collapse all and Expand all are beside the grouping and act on the bands shown, and an epic's sub-epic keeps its own", async (t) => {
  const under = (/** @type {number} */ number) => ({ parent: { number, title: `Epic ${number}`, repo: "solo/notes" } });
  const rows = [mine(1, { sub: { total: 1, completed: 0 } }), mine(2, { ...under(1), sub: { total: 1, completed: 0 } }), mine(3, under(2)), mine(4, under(1)), mine(5)];
  const board = await filtering(t, () => soloBoard(...rows));
  assert.equal(board.at("bands-collapse"), null, "there is no band to collapse by Status");
  await board.view("group", "epic");
  const all = foldsOf(board);
  assert.deepEqual(all, { "Epic #1": ["true", "4"], "Epic #2": ["true", "3"], "No epic": ["true", "5"] });
  await board.press("band-solo/notes#1");
  assert.deepEqual(foldsOf(board), { ...all, "Epic #1": ["false", ""] });
  board.at("bands-collapse").focus();
  await board.press("bands-collapse");
  assert.deepEqual(foldsOf(board), { "Epic #1": ["false", ""], "Epic #2": ["false", ""], "No epic": ["false", ""] });
  assert.equal(focused, board.at("bands-collapse"));
  await board.choose("epic", "solo/notes#1");
  await board.press("bands-expand");
  await board.press("filters-clear");
  assert.deepEqual(foldsOf(board), { "Epic #1": ["true", "4"], "Epic #2": ["false", ""], "No epic": ["false", ""] }, "a band the filter hides stays as it was");
  await board.press("bands-expand");
  assert.deepEqual(foldsOf(board), all);
});

test("with every band of 2,000 cards collapsed the page holds no card, and nothing of one takes the keyboard's focus", async (t) => {
  const { rows, fields } = bigBoard(2000);
  for (const group of ["epic", "area"]) {
    const board = await filtering(t, () => ({ ...soloBoard(...rows), fields }), { filter: { group, finished: true } });
    const cards = () => board.root.within().filter((node) => /\bbcard\b/.test(node.attributes.class || "") || node.attributes.tabindex !== undefined).length;
    const heads = () => board.root.within().filter((node) => node.attributes.class === "lane-head").length;
    const before = heads();
    assert.ok(cards() > 100 && before >= 12, group);
    await board.press("bands-collapse");
    assert.deepEqual([cards(), heads()], [0, before], group);
  }
});

test("a card given an area whose band is collapsed leaves the focus on that band's toggle, and so does a drawer closed over one", async (t) => {
  const board = await banded(t);
  await board.press("band-area:a1");
  board.key(5);
  await board.pick("Engine");
  assert.deepEqual([board.at("card-PVTI_5"), board.focus()], [null, "band-area:a1"]);
  await board.answers[0]();
  await board.press("band-area:a1");
  board.at("card-PVTI_13").focus();
  board.pressKey("Enter");
  await board.settle();
  await board.press("band-area:a1");
  /** @type {any} */ (board.root.within().find((node) => /** @type {any} */ (node).id === "drawer-close")).on.click(click);
  assert.equal(board.focus(), "band-area:a1");
});

test("the arrow keys move between the cards drawn, and pass over a collapsed band", async (t) => {
  const review = { status: "Review", status_id: "s1" };
  const rows = areaIds(inAreas([mine(1), mine(2), mine(3, review), mine(4), mine(5)], "Docs", "Docs", "Docs", "Engine", null));
  const fields = { ...areaFields, status: { options: [{ id: "s0", name: "Backlog" }, { id: "s1", name: "Review" }] } };
  const board = await filtering(t, () => ({ ...soloBoard(...rows), fields }), { filter: { group: "area" } });
  const walk = (/** @type {string} */ from, /** @type {string[]} */ ...keys) => {
    board.at(`card-PVTI_${from}`).focus();
    return keys.map((key) => { board.pressKey(key); return Number(focused.dataset.key.replace("card-PVTI_", "")); });
  };
  assert.deepEqual(walk("1", "ArrowUp"), [1], "there is none above the first card of a column");
  assert.deepEqual(walk("1", "ArrowDown", "ArrowDown", "ArrowDown", "ArrowDown"), [2, 4, 5, 5], "a column goes on into the next band's");
  await board.press("band-area:a1");
  assert.deepEqual(walk("2", "ArrowDown", "ArrowUp"), [5, 2]);
  assert.deepEqual(walk("2", "ArrowRight", "ArrowRight", "ArrowLeft"), [3, 3, 1]);
  await board.view("group", "status");
  assert.deepEqual(walk("3", "ArrowLeft", "ArrowRight"), [1, 3]);
});

test("the tab's saved state keeps the collapsed bands of only so many boards, the ones collapsed last", async (t) => {
  const others = Object.fromEntries(Array.from({ length: 10 }, (_, n) => [`acme/${n + 1}`, { epic: ["none"], area: [] }]));
  const board = await filtering(t, () => ({ ...soloBoard(...areasNow()), fields: areaFields }), { filter: { group: "area", collapsed: others } });
  await board.press("band-area:a0");
  const kept = Object.keys(board.state().filter.collapsed);
  assert.deepEqual([kept.length, kept[0], kept.at(-1)], [10, "acme/2", "solo/4"]);
});

test("a band that goes while the board is grouped another way is dropped, and comes back expanded", async (t) => {
  const under = { parent: { number: 8, title: "Engine", repo: "solo/notes" } };
  let rows = areasNow().map((row) => (row.number === 1 ? { ...row, ...under } : row));
  const board = await filtering(t, () => ({ ...soloBoard(...rows), fields: areaFields }), { filter: { group: "epic" } });
  const reread = async () => { board.host.boardChanged("solo/4"); await board.settle(); };
  await board.press("band-solo/notes#8");
  await board.view("group", "area");
  rows = areasNow();
  await reread();
  assert.deepEqual(structuredClone(board.state().filter.collapsed), {});
  rows = rows.map((row) => (row.number === 1 ? { ...row, ...under } : row));
  await reread();
  await board.view("group", "epic");
  assert.deepEqual(foldsOf(board)["Epic #8"], ["true", "1"]);
});

test("Collapse all leaves no card on a board of more than a thousand bands", async (t) => {
  const rows = Array.from({ length: 1001 }, (_, n) => mine(n + 1, { parent: { number: 5000 + n, title: "Epic", repo: "solo/notes" } }));
  const board = await filtering(t, () => soloBoard(...rows), { filter: { group: "epic" } });
  await board.press("bands-collapse");
  assert.deepEqual(board.keys("card-"), []);
});

test("Collapse all leaves no card on a board that a new card has taken past 5,000 bands", async (t) => {
  let rows = Array.from({ length: 5000 }, (_, n) => mine(n + 1, { parent: { number: 10000 + n, title: "Epic", repo: "solo/notes" } }));
  const board = await filtering(t, () => soloBoard(...rows), { filter: { group: "epic" } });
  rows = [...rows, mine(5001)]; // under no epic, so No epic is one band more
  board.host.boardChanged("solo/4");
  await board.settle();
  await board.press("bands-collapse");
  assert.deepEqual([board.keys("card-"), board.state().filter.collapsed["solo/4"].epic.length], [[], 5001]);
});

test("a board that could not be read offers no Collapse all over another board's ungrouped cards", async (t) => {
  const displays = { "solo/5": { group: "epic" } };
  const globalState = { get: (/** @type {string} */ key) => (key === "finkydeck.boardDisplays" ? displays : undefined), update: async () => {} };
  const board = await filtering(t, (route) => {
    if (route.includes("5")) throw Object.assign(new Error("GitHub did not answer"), { status: 409, body: {} });
    return soloBoard(mine(1));
  }, {}, { globalState });
  board.at("board-pick").value = "solo/5";
  board.at("board-pick").on.change();
  await board.settle();
  assert.match(board.root.textContent, /GitHub did not answer/);
  assert.deepEqual([board.at("view-group").value, board.at("bands-collapse"), board.at("bands-expand")], ["epic", null, null]);
});

// What the page holds of an element, with its attributes in the order they were set.
const markup = (/** @type {any} */ node) => (typeof node === "string" ? node
  : `<${node.tag}${Object.entries(node.attributes).map(([name, value]) => ` ${name}="${value.replace(/\n/g, "&#10;")}"`).join("")}>${node.children.map(markup).join("")}</${node.tag}>`);

test("a board without an area field draws the cards of fixtures/board-cards.html, one to a line, to the byte", async (t) => {
  const saved = fs.readFileSync(path.join(__dirname, "fixtures", "board-cards.html"), "utf8").trimEnd().split(/\r?\n/);
  // As a deck from before areas answers, and as one does whose board names no area field.
  for (const [rows, fields] of [[states, stateFields], [inAreas(states), { ...stateFields, area: null }]]) {
    const board = await carded(t, {}, {}, /** @type {any[]} */ (rows), {}, fields);
    assert.deepEqual(states.map((row) => markup(board.at(`card-${row.item}`))), saved);
  }
});

// A board whose cards #5 (Docs) and #6 (no area) have an area, beside solo/5, which has no such field. The test answers
// each write; `chips(n)` is a card's area, and `pick(name)` chooses from the open menu.
async function triage(/** @type {any} */ t, /** @type {any} */ saved = {}) {
  const areas = ["Docs", "Engine", "Art"].map((name, n) => ({ id: `a${n}`, name }));
  const now = { fields: /** @type {any} */ ({ ...day.fields, area: { id: "a", name: "Area", options: areas } }),
                items: [{ ...mine(5), area: "Docs", area_id: "a0" }, { ...mine(6), area: null, area_id: null }] };
  const sent = /** @type {any[]} */ ([]), said = /** @type {any[]} */ ([]), errors = /** @type {string[]} */ ([]), bar = /** @type {string[]} */ ([]);
  const answers = /** @type {((refusal?: string) => Promise<void>)[]} */ ([]);
  Object.assign(vscode.window, {
    showInformationMessage: (/** @type {string} */ text, /** @type {string[]} */ ...buttons) => new Promise((choose) => said.push({ text, buttons, choose })),
    showErrorMessage: async (/** @type {string} */ text) => { errors.push(text); }, setStatusBarMessage: (/** @type {string} */ text) => bar.push(text),
  });
  const shown = tab("solo/4", async (method, route, body) => {
    if (route === "/api/boards") return { boards: [{ key: "solo/4", title: "Lantern" }, { key: "solo/5", title: "Bare" }], problems: [] };
    if (method === "GET") {
      return structuredClone(route.endsWith("number=5") ? { ...soloBoard(mine(7)), project: { key: "solo/5", title: "Bare", repos: ["solo/notes"] }, fields: { ...day.fields, area: null } }
        : { ...soloBoard(...now.items), fields: now.fields });
    }
    sent.push([route.replace("/api/board/", ""), body]);
    return new Promise((done, refuse) => answers.push(async (refusal) => {
      const row = /** @type {any} */ (now.items.find((r) => r.item === body.item)), from = row.status_id;
      const field = "status_id" in body ? "status" : route.replace("/api/board/", ""), id = body.status_id ?? body.option;
      const option = now.fields[field].options.find((/** @type {any} */ o) => o.id === id);
      // Where the area field is the Priority, a write of either changes both, as the deck answers it.
      const { area, priority } = now.fields;
      const names = field !== "status" && area?.id && area.id === priority?.id ? ["area", "priority"] : [field];
      if (refusal) refuse(new Error(refusal));
      else {
        for (const name of names) Object.assign(row, { [name]: option ? option.name : null, [`${name}_id`]: id });
        done({ row: structuredClone(row), ...(field === "status" && { from }) });
      }
      await shown.settle();
    }));
  }, saved, { state: () => ({ tasks: [], projects: [], runner: {} }) });
  t.after(shown.dispose);
  await shown.settle();
  const at = (/** @type {string} */ key) => /** @type {any} */ (shown.root.querySelector(`[data-key="${key}"]`));
  const choices = () => shown.body.within().filter((node) => /^menuitem/.test(node.attributes.role));
  const text = (/** @type {any} */ node) => node.textContent.trim();
  return { ...shown, now, sent, said, errors, bar, answers, at, text, focus: () => focused?.dataset.key,
           choices: () => choices().map((node) => `${text(node)}${node.attributes["aria-checked"] === "true" ? " *" : ""}`),
           chips: (/** @type {number} */ n) => areaChips(at(`card-PVTI_${n}`)).map(text).join(),
           key: (/** @type {number} */ n, /** @type {string} */ name = "a") => { at(`card-PVTI_${n}`).focus(); shown.pressKey(name); },
           press: async (/** @type {string} */ key) => { at(key).focus(); at(key).on.click(click); await shown.settle(); },
           pick: async (/** @type {string} */ name) => { choices().find((node) => text(node) === name)?.on.click(click); await shown.settle(); },
           // `from` is the area the card shows in the fixture, unless the test says the menu showed another.
           ask: (/** @type {any} */ message, n = 5) => { shown.host.send("solo/4", { item: `PVTI_${n}`, from: n === 5 ? "a0" : null, ...message }); },
           reread: async (/** @type {any} */ change) => { Object.assign(now, change); shown.host.boardChanged("solo/4"); await shown.settle(); },
           undo: async (/** @type {any} */ notice) => { notice.choose("Undo"); await shown.settle(); } };
}
const toArea = (/** @type {string | null} */ option, /** @type {string | null} */ from, n = 5) => ["area", { owner: "solo", number: 4, item: `PVTI_${n}`, option, from }];

test("A on a focused card opens its areas: the one chosen shows at once, and its notice's Undo puts the one before back", async (t) => {
  const board = await triage(t);
  board.key(5);
  assert.deepEqual(board.choices(), ["Docs *", "Engine", "Art", "No area"]);
  await board.pick("Engine");
  assert.deepEqual([board.chips(5), board.choices(), board.focus()], ["Engine", [], "card-PVTI_5"], "before GitHub answers");
  await board.answers[0]();
  assert.deepEqual(board.said.map(({ text, buttons }) => [text, buttons]), [["Set #5's area to Engine", ["Undo"]]]);
  await board.undo(board.said[0]);
  assert.equal(board.chips(5), "Docs");
  await board.answers[1]();
  assert.deepEqual(board.sent, [toArea("a1", "a0"), toArea("a0", "a1")]);
  assert.deepEqual([board.chips(5), board.bar, board.said.length], ["Docs", ["Set #5's area back to Docs"], 1]);
});

test("the drawer's Area opens the same menu, sets an area where there was none and clears it, and keeps the focus", async (t) => {
  const board = await triage(t);
  await board.press("card-PVTI_6");
  assert.deepEqual([board.text(board.at("drawer-area")), board.at("drawer-area").attributes["aria-label"]], ["No area", "Area: No area"]);
  await board.press("drawer-area");
  assert.deepEqual(board.choices(), ["Docs", "Engine", "Art", "No area *"]);
  await board.pick("Art");
  await board.answers[0]();
  assert.deepEqual([board.text(board.at("drawer-area")), board.focus()], ["Art", "drawer-area"]);
  await board.press("drawer-area");
  await board.pick("No area");
  await board.answers[1]();
  assert.deepEqual([board.text(board.at("drawer-area")), board.chips(6), board.said[1].text], ["No area", "", "Set #6's area to none"]);
  await board.press("drawer-area");
  await board.pick("No area"); // what it has already
  assert.deepEqual(board.sent, [toArea("a2", null, 6), toArea(null, "a2", 6)]);
});

test("a card given an area that the filter leaves out goes, and the focus with it to Filters", async (t) => {
  const board = await triage(t, { filter: { area: ["Docs"] } });
  board.key(5);
  await board.pick("Engine");
  assert.deepEqual([board.at("card-PVTI_5"), board.focus()], [null, "filters"]);
  await board.answers[0]();
  await board.undo(board.said[0]);
  assert.equal(board.chips(5), "Docs");
});

test("a refused area goes back to the one before, with the reason and no Undo", async (t) => {
  const board = await triage(t);
  board.ask({ command: "area", option: "a1" });
  await board.settle();
  assert.equal(board.chips(5), "Engine");
  await board.answers[0]("GitHub refused the change");
  assert.deepEqual([board.chips(5), board.errors, board.said], ["Docs", ["#5's area was not set: GitHub refused the change"], []]);
});

test("the writes of one card go one at a time, each area from the one before, and another card's do not wait", async (t) => {
  const board = await triage(t);
  for (const message of [{ command: "move", status_id: "s1" }, { command: "area", option: "a1" }, { command: "area", option: "a2" }, { command: "priority", option: "p0" }]) board.ask(message);
  board.ask({ command: "area", option: "a0" }, 6);
  await board.settle();
  assert.equal(board.chips(5), "Art");
  assert.deepEqual(board.sent, [["move", { item: "PVTI_5", status_id: "s1", from: "s0" }], toArea("a0", null, 6)]);
  await board.answers[0]();
  assert.deepEqual([board.chips(5), board.sent.length], ["Art", 3], "the move's answer has the area of before");
  for (const n of [2, 3, 4]) await board.answers[n]();
  assert.deepEqual(board.sent.slice(2), [toArea("a1", "a0"), toArea("a2", "a1"), ["priority", { item: "PVTI_5", option: "p0" }]]);
  assert.deepEqual(board.said.map(({ text }) => text), [`Moved #5 to Ready. ${STATUS_ONLY}`, "Set #5's area to Art", "Set #5's priority to Urgent"]);
  await board.undo(board.said[1]);
  await board.answers[5]();
  assert.deepEqual([board.sent.at(-1), board.chips(5)], [toArea("a0", "a2"), "Docs"]);
});

test("an area whose answer arrives after the tab switched boards changes nothing there, and its Undo writes nothing", async (t) => {
  const board = await triage(t);
  board.ask({ command: "area", option: "a1" });
  board.ask({ command: "area", option: "a2" });
  board.ask({ command: "pick", key: "solo/5", id: 1 });
  await board.settle();
  const before = markup(board.root);
  await board.answers[0]();
  await board.answers[1]();
  assert.deepEqual([markup(board.root), board.sent], [before, [toArea("a1", "a0"), toArea("a2", "a1")]]);
  assert.equal(board.said[0].text, "Set #5's area to Art");
  await board.undo(board.said[0]);
  assert.match(board.said[1].text, /^#5's area was not put back: this tab shows another board now\. Open solo\/4/);
  assert.equal(board.sent.length, 2);
});

test("an Undo of an area writes nothing once the card has another", async (t) => {
  const board = await triage(t);
  board.ask({ command: "area", option: "a1" });
  await board.settle();
  await board.answers[0]();
  await board.reread({ items: [{ ...board.now.items[0], area: "Art", area_id: "a2" }] });
  await board.undo(board.said[0]);
  assert.deepEqual([board.said[1].text, board.sent.length, board.chips(5)], ["#5's area was not put back: it has changed since. It stays as the board shows it.", 1, "Art"]);
});

test("a board without an area field offers no area on A or in the drawer, and a menu of them goes with the field", async (t) => {
  const board = await triage(t);
  board.key(5);
  assert.equal(board.choices().length, 4);
  await board.reread({ fields: { ...board.now.fields, area: { ...board.now.fields.area, options: [{ id: "b0", name: "Docs" }] } } });
  assert.deepEqual([board.choices(), board.focus()], [[], "card-PVTI_5"], "its choices are no longer the board's");
  await board.press("card-PVTI_5");
  board.at("drawer-area").focus();
  await board.reread({ fields: day.fields });
  assert.deepEqual([board.at("drawer-area"), board.focus()], [null, "drawer-more"]);
  board.key(5);
  assert.deepEqual(board.choices(), []);
  assert.doesNotMatch(board.root.textContent, /A sets its area/);
});

// A board grouped by area: #5, the oldest card in Done, is in Docs, and Engine's Done already shows as many newer cards
// as it can. `bandOf` names the band that draws a card.
async function banded(/** @type {any} */ t) {
  const board = await triage(t, { filter: { group: "area" } });
  const closed = (/** @type {number} */ n, /** @type {string} */ area, /** @type {string} */ id, /** @type {string} */ updated) =>
    mine(n, { state: "CLOSED", status: "Done", status_id: "s9", area, area_id: id, updated });
  await board.reread({ fields: { ...board.now.fields, status: { options: [...day.fields.status.options, { id: "s9", name: "Done" }] } },
                       items: [closed(5, "Docs", "a0", "2026-01-01T00:00:00Z"), ...[11, 12, 13].map((n) => closed(n, "Engine", "a1", `2026-02-${n}T00:00:00Z`))] });
  const bands = () => board.root.within().filter((node) => node.attributes.class === "lane");
  const bandOf = (/** @type {number} */ n) => bands().find((node) => node.contains(board.at(`card-PVTI_${n}`)))?.attributes["aria-label"];
  return { ...board, bandOf };
}

test("grouped by area, a Done card goes to its new band with the focus, past the cards that band's Done shows", async (t) => {
  const board = await banded(t);
  assert.match(board.bandOf(5) || "", /Docs/);
  board.key(5);
  await board.pick("Engine");
  assert.match(board.bandOf(5) || "", /Engine/);
  assert.equal(board.focus(), "card-PVTI_5");
  await board.answers[0]();
  assert.match(board.bandOf(5) || "", /Engine/);
  assert.equal(board.focus(), "card-PVTI_5");
});

test("grouped by area, a refused area puts the card back in its band with the focus", async (t) => {
  const board = await banded(t);
  board.key(5);
  await board.pick("Engine");
  await board.answers[0]("GitHub refused the change");
  assert.match(board.bandOf(5) || "", /Docs/);
  assert.equal(board.focus(), "card-PVTI_5");
});

// A board of three areas, with a card in Docs and one with none, and its add form. `made` is the deck's answer to a new issue.
async function addingTo(/** @type {any} */ t, /** @type {any} */ saved = {}, /** @type {any} */ fields = {}) {
  const area = { id: "a", name: "Area", options: ["Docs", "Engine", "Art"].map((name, n) => ({ id: `a${n}`, name })) };
  const now = { fields: { ...day.fields, area, ...fields }, made: { issue: { number: 40, url: "" }, row: null, task: null, problems: /** @type {string[]} */ ([]) },
                items: [mine(5, { area: "Docs", area_id: "a0" }), mine(6, { area: null, area_id: null })] };
  const sent = /** @type {any[]} */ ([]), asked = /** @type {string[]} */ ([]), said = /** @type {string[]} */ ([]);
  vscode.ProgressLocation = { Notification: 15 };
  Object.assign(vscode.window, { withProgress: (/** @type {any} */ _options, /** @type {() => any} */ run) => run(),
    showWarningMessage: async (/** @type {string} */ text, /** @type {any} */ options, /** @type {string} */ label) => {
      if (!options.modal) return void said.push(text);
      asked.push(options.detail);
      return label;
    },
    showInformationMessage: async (/** @type {string} */ text) => void said.push(text) });
  const shown = tab("solo/4", async (method, route, body) => {
    if (route === "/api/boards") return { boards: [], problems: [] };
    if (method === "GET") return structuredClone({ ...soloBoard(...now.items), fields: now.fields });
    sent.push([route, body]);
    return structuredClone(now.made);
  }, saved, { state: () => ({ tasks: [], projects: [{ repo: "solo/notes" }], runner: {} }) });
  t.after(shown.dispose);
  await shown.settle();
  const nodes = (/** @type {any} */ node = shown.root) => node.within();
  const labelled = (/** @type {RegExp} */ label) => nodes().filter((/** @type {any} */ node) => label.test(node.attributes["aria-label"] || ""));
  const control = (/** @type {string} */ name) => /** @type {any} */ (shown.root.querySelector(`#add-${name}`));
  return { ...shown, now, sent, asked, said, control,
           adds: () => labelled(/^Add an issue to /).map((/** @type {any} */ node) => node.attributes["aria-label"].slice(16)),
           // The band the form is drawn in, "" on a board of columns alone, and null where there is no form.
           formIn: () => { const [form] = labelled(/^New issue in /); return form ? labelled(/^Area: /).find((/** @type {any} */ node) => node.contains(form))?.attributes["aria-label"] || "" : null; },
           add: async (/** @type {string} */ place) => { labelled(/^Add an issue to /).find((/** @type {any} */ node) => node.attributes["aria-label"] === `Add an issue to ${place}`).on.click(click); await shown.settle(); },
           set: (/** @type {string} */ name, /** @type {string} */ value) => { control(name).value = value; control(name).on.input(); },
           submit: async () => { labelled(/^New issue in /)[0].on.submit({ preventDefault() {} }); await shown.settle(); },
           group: async (/** @type {any} */ filter) => { shown.host.send("solo/4", { command: "filter", filter }); await shown.settle(); },
           reread: async (/** @type {any} */ change) => { Object.assign(now, change); shown.host.boardChanged("solo/4"); await shown.settle(); } };
}

test("grouped by area, + in a band offers its area for the new issue, and the question names the one chosen", async (t) => {
  const board = await addingTo(t, { filter: { group: "area" } });
  assert.deepEqual(board.adds(), ["Backlog, Docs", "Ready, Docs", "Backlog, No area", "Ready, No area"]);
  await board.add("Ready, Docs");
  assert.deepEqual([board.formIn(), board.control("area").value], ["Area: Docs", "a0"]);
  assert.deepEqual(board.control("area").children.map((/** @type {any} */ option) => option.textContent), ["No area", "Docs", "Engine", "Art"]);
  board.set("title", "Explain the setup");
  await board.submit();
  assert.deepEqual(board.asked, ['"Explain the setup" goes in Ready on Lantern, in the area Docs.']);
  assert.deepEqual(board.sent.map(([route, body]) => [route, body.status, body.area]), [["/api/board/item", "s1", "a0"]]);
  assert.deepEqual([board.formIn(), board.said], [null, ["Created solo/notes#40"]]);

  await board.add("Backlog, No area");
  assert.deepEqual([board.formIn(), board.control("area").value], ["Area: No area", ""]);
  board.set("title", "Sort it later");
  board.now.made.problems = ["Its area was not set: GitHub did not answer"];
  await board.submit();
  assert.deepEqual([board.asked[1], board.sent[1][1].area], ['"Sort it later" goes in Backlog on Lantern.', null]);
  assert.equal(board.said[1], "Created solo/notes#40. Its area was not set: GitHub did not answer");

  await board.group({ readiness: true });
  assert.deepEqual(board.adds(), [], "a readiness column is no Status to add to");
  await board.group({ group: "epic", readiness: false });
  assert.deepEqual(board.adds(), []);
  await board.group({ group: "status" });
  await board.add("Backlog");
  assert.deepEqual([board.formIn(), board.control("area").value], ["", ""]);
});

test("the add form keeps its area and its place across a refresh, a reload and another grouping", async (t) => {
  const board = await addingTo(t, { filter: { group: "area" } });
  await board.add("Backlog, No area");
  const kept = () => [board.formIn(), board.control("title").value, board.control("area").value];
  board.set("title", "Draw the map");
  board.set("area", "a2");
  await board.reread({ items: [...board.now.items, mine(7, { area: "Art", area_id: "a2" })] });
  assert.deepEqual(kept(), ["Area: No area", "Draw the map", "a2"]);
  const reopened = await addingTo(t, structuredClone(board.state()));
  assert.deepEqual([reopened.formIn(), reopened.control("area").value], ["Area: No area", "a2"]);
  await board.reread({ items: [mine(5, { area: "Docs", area_id: "a0" })] }); // its band has no card left to be drawn for
  assert.deepEqual(kept(), ["Area: Docs", "Draw the map", "a2"]);
  await board.group({ group: "status" });
  assert.deepEqual(kept(), ["", "Draw the map", "a2"]);
  await board.group({ group: "area" });
  assert.deepEqual(kept(), ["Area: Docs", "Draw the map", "a2"]);
});

test("the add form is kept in a band you collapse, and never moves to a collapsed one", async (t) => {
  const board = await addingTo(t, { filter: { group: "area" } });
  const press = async (/** @type {string} */ key) => { /** @type {any} */ (board.root.querySelector(`[data-key="${key}"]`)).on.click(click); await board.settle(); };
  await board.reread({ items: [...board.now.items, mine(7, { area: "Art", area_id: "a2" })] });
  await board.add("Backlog, No area");
  board.set("title", "Draw the map");
  await press("band-area:");
  assert.deepEqual([board.formIn(), board.adds().includes("Backlog, No area")], [null, false]);
  await press("band-area:");
  assert.deepEqual([board.formIn(), board.control("title").value], ["Area: No area", "Draw the map"]);
  await press("band-area:a0");
  await board.reread({ items: board.now.items.filter((/** @type {any} */ row) => row.number !== 6) }); // no card is left in No area
  assert.deepEqual([board.formIn(), board.control("title").value], ["Area: Art", "Draw the map"]);
});

test("an area gone from the board since it was chosen is not left out in silence", async (t) => {
  const board = await addingTo(t);
  await board.add("Backlog");
  board.set("title", "Draw the map");
  board.set("area", "a2");
  await board.reread({ fields: { ...board.now.fields, area: { id: "a", name: "Area", options: [{ id: "a0", name: "Docs" }] } } });
  assert.deepEqual(board.control("area").children.map((/** @type {any} */ option) => [option.attributes.value, option.textContent]).at(-1), ["a2", "No longer on the board"]);
  await board.submit();
  assert.deepEqual([board.sent, board.control("area").attributes["aria-invalid"], board.control("area-error").textContent], [[], "true", "Choose one of the board's areas"]);
});

test("an area chosen before the board lost its area field is cleared by you, not left out in silence", async (t) => {
  const board = await addingTo(t);
  await board.add("Backlog");
  board.set("title", "Draw the map");
  board.set("area", "a2");
  await board.reread({ fields: { ...board.now.fields, area: null } });
  assert.deepEqual(board.control("area").children.map((/** @type {any} */ option) => [option.attributes.value, option.textContent]),
                   [["", "No area"], ["a2", "No longer on the board"]]);
  assert.equal(board.control("area").value, "a2");
  await board.submit();
  assert.deepEqual([board.sent, board.asked, board.control("area-error").textContent],
                   [[], [], "This board has no area field now: choose No area to create the issue without one"]);
  board.set("area", "");
  await board.submit();
  assert.deepEqual([board.asked, board.sent[0][1].area], [['"Draw the map" goes in Backlog on Lantern.'], null]);
});

test("the add form has no Area on a board without the field, or whose area field is its Status", async (t) => {
  const status = { ...day.fields.status, id: "s" };
  for (const fields of [{ area: null }, { status, area: status }]) {
    const board = await addingTo(t, {}, fields);
    await board.add("Backlog");
    assert.ok(board.control("title") && !board.control("area"));
    board.set("title", "Plain");
    await board.submit();
    assert.deepEqual([board.asked, board.sent[0][1].area], [['"Plain" goes in Backlog on Lantern.'], null]);
  }
});

test("the area sent as the one before is the one the menu showed, not one read since and not yet shown", async (t) => {
  const board = await triage(t);
  const { webview } = board.panel, deliver = webview.postMessage;
  webview.postMessage = () => true; // what the extension reads next is still on its way to the tab
  await board.reread({ items: [{ ...board.now.items[0], area: "Engine", area_id: "a1" }] });
  board.key(5);
  await board.pick("Art");
  webview.postMessage = deliver;
  assert.deepEqual(board.sent, [toArea("a2", "a0")]);
});

test("where the area field is the Priority, a change of either goes from what the other one set", async (t) => {
  const board = await triage(t);
  const field = { id: "p", name: "Priority", options: ["Urgent", "High", "Low"].map((name, n) => ({ id: `p${n}`, name })) };
  await board.reread({ fields: { ...board.now.fields, priority: field, area: field },
                       items: [{ ...mine(5), priority: "Urgent", priority_id: "p0", area: "Urgent", area_id: "p0" }] });
  board.ask({ command: "priority", option: "p1" });
  await board.settle();
  board.key(5);
  assert.deepEqual(board.choices(), ["Urgent", "High *", "Low", "No area"]);
  await board.pick("Low");
  assert.equal(board.sent.length, 1);
  await board.answers[0]();
  assert.deepEqual(board.sent[1], toArea("p2", "p1"));
  await board.answers[1]();
  assert.deepEqual(board.said.map(({ text }) => text), ["Set #5's area to Low"]);
  await board.undo(board.said[0]);
  assert.deepEqual(board.sent[2], toArea("p0", "p2"));
});

test("where the area field is the Priority, a refused Priority leaves the area's notice and its Undo as the area wrote them", async (t) => {
  const board = await triage(t);
  const field = { id: "p", name: "Priority", options: ["Urgent", "High", "Low"].map((name, n) => ({ id: `p${n}`, name })) };
  await board.reread({ fields: { ...board.now.fields, priority: field, area: field },
                       items: [{ ...mine(5), priority: "Urgent", priority_id: "p0", area: "Urgent", area_id: "p0" }] });
  board.ask({ command: "area", option: "p1", from: "p0" });
  board.ask({ command: "priority", option: "p2" });
  await board.settle();
  await board.answers[0]();
  await board.answers[1]("GitHub refused the change");
  assert.deepEqual(board.said.map(({ text }) => text), ["Set #5's area to High"]);
  await board.undo(board.said[0]);
  assert.deepEqual(board.sent[2], toArea("p0", "p1"));
});

test("a card names its repository where the board's cards come from several, with the owner where two share a name", async (t) => {
  const rows = [{ ...mine(1), repo: "solo/notes" }, { ...mine(2), number: 1, repo: "band/notes" }, { ...mine(3), number: 1, repo: "band/site" }];
  const named = ["#1 solo/notes", "#1 band/notes", "#1 site"];
  const tops = (/** @type {any} */ board) => [1, 2, 3].map((n) => board.line(n)[0]);
  // A project lists the repositories linked to it, and its cards can come from others.
  for (const repos of [[], ["solo/notes"], ["solo/notes", "band/notes", "band/site"]]) {
    assert.deepEqual(tops(await carded(t, {}, { repos }, rows)), named, repos.join());
  }
  const searched = await carded(t, { filter: { q: "Card 3" } }, { repos: [] }, rows);
  assert.equal(searched.line(3)[0], "#1 site", "a filter does not change what a card is named");
  assert.equal((await carded(t, {}, { repos: ["solo/notes", "band/site"] }, [rows[0]])).line(1)[0], "#1");
});

test("a task that waits on a usage limit is not said to work, and does not look as if it runs", async (t) => {
  const limited = [work({ id: 41, tone: "warn", status: "Rate limited: resets 5:30pm (UTC); the deck wakes it after the reset" }),
    work({ id: 42, issue: 3, state: "reviewing", state_label: "Codex reviewing", tone: "warn", review_hold: "usage limit" })];
  const board = await carded(t, {}, {}, states, { state: () => ({ tasks: limited, projects: [], runner: {} }) });
  assert.deepEqual([board.line(2)[2], board.line(3)[2]], ["Rate limited · task #41", "Review waits · task #42 Guarded #90"]);
  for (const n of [2, 3]) assert.equal(board.icons(n, "bcard-status")[0], "clock");
  for (const n of [2, 3]) assert.notEqual(board.at(`card-PVTI_${n}`).attributes["data-tone"], "run");
});

test("a card read before the deck's tasks says that a paused task waits, as it does after", async (t) => {
  /** @type {any} */
  let live = null;
  const rows = [{ ...mine(2), task: { id: 41, state: "working", state_label: "Working", waiting: false, rate_limited: true, review_hold: false } },
    { ...mine(3), task: { id: 42, state: "reviewing", state_label: "Codex reviewing", waiting: false, rate_limited: false, review_hold: true } }];
  const board = await carded(t, {}, {}, rows, { state: () => live });
  const said = () => [2, 3].map((n) => [board.line(n)[2], board.icons(n, "bcard-status")[0], board.at(`card-PVTI_${n}`).attributes["data-tone"]]);
  const paused = [["Rate limited · task #41", "clock", "idle"], ["Review waits · task #42", "clock", "idle"]];
  assert.deepEqual(said(), paused);
  live = { tasks: [work({ id: 41, tone: "warn" }), work({ id: 42, issue: 3, state: "reviewing", state_label: "Codex reviewing", tone: "warn", review_hold: "usage limit" })], projects: [], runner: {} };
  board.host.stateChanged();
  await board.settle();
  assert.deepEqual(said(), paused);
});

test("until the deck's tasks are read a card says its task as the board had it, then as the deck has it now", async (t) => {
  /** @type {any} */
  let live = null;
  const rows = [{ ...mine(2), task: { id: 41, state: "working", state_label: "Working", waiting: true } }, { ...mine(3), task: { id: 42, state: "testing", state_label: "Running tests" } }];
  const board = await carded(t, {}, {}, rows, { state: () => live });
  assert.deepEqual([board.line(2)[2], board.line(3)[2]], ["Waits on you · task #41", "Running tests · task #42"]);
  live = { tasks: [work({ id: 41 })], projects: [], runner: {} };
  board.host.stateChanged();
  await board.settle();
  assert.equal(board.line(2)[2], "Working · task #41");
  assert.doesNotMatch(board.line(3)[2], /#42/, "a task the deck no longer has is not shown");
});

test("a card with one state keeps its status on one line, and one with more may take two", async (t) => {
  const board = await carded(t);
  const single = (/** @type {number} */ number) => "data-single" in board.part(number, "bcard-status").attributes;
  assert.deepEqual([1, 2, 3, 4, 5, 6, 7, 8].map(single), [true, true, false, true, false, true, true, true]);
});

test("a board saved before Compact spacing existed is picked without it, from a tab that has it on", async (t) => {
  const { kept, globalState } = memento();
  await globalState.update("finkydeck.boardDisplays", { "solo/5": { group: "status", lanes: false, readiness: false, showDone: true } });
  const board = await filtering(t, () => finishedWork(), {}, { globalState });
  await board.view("compact", true);
  board.at("board-pick").value = "solo/5";
  board.at("board-pick").on.change();
  await board.settle();
  assert.equal(board.at("view-compact").checked, false);
  assert.equal(kept.get("finkydeck.boardDisplays")["solo/5"].compact, false);
});

test("Compact spacing changes no card, order or count, and is kept through a refresh, a reload and a new tab", async (t) => {
  const { globalState } = memento();
  const open = (/** @type {any} */ saved = {}) => carded(t, saved, {}, states, { globalState });
  const seen = (/** @type {any} */ board) => [board.keys("card-"), columnsOf(board), board.seen().count, [1, 2, 3, 4, 5, 6, 7, 8].map(board.line)];
  const compact = (/** @type {any} */ board) => [board.at("view-compact").checked, "data-compact" in board.root.within().find((/** @type {any} */ node) => node.tag === "main").attributes];
  const board = await open();
  const before = seen(board);
  assert.deepEqual(compact(board), [false, false]);
  board.at("view-compact").focus();
  await board.view("compact", true);
  assert.deepEqual([compact(board), seen(board), focused === board.at("view-compact")], [[true, true], before, true]);
  board.host.boardChanged("solo/4");
  await board.settle();
  await board.choose("priority", "High");
  await board.press("filters-clear");
  assert.deepEqual([compact(board), seen(board)], [[true, true], before]);
  assert.deepEqual(compact(await open(structuredClone(board.state()))), [true, true]);
  assert.deepEqual(compact(await open()), [true, true]);
  await board.view("compact", false);
  assert.deepEqual([compact(board), seen(board)], [[false, false], before]);
});

test("with compact spacing a card still drags, opens on Enter, offers its columns on M and moves with Alt and an arrow", async (t) => {
  const board = await moving(t, { filter: { compact: true } });
  assert.ok(board.root.within().some((node) => "data-compact" in node.attributes));
  board.fire(board.card(29), "dragstart");
  assert.deepEqual(board.targets(), ["Backlog", "In progress", "Done"]);
  board.fire(board.card(29), "dragend");
  const key = (/** @type {any} */ event) => { const card = board.card(29); card.on.keydown({ target: card, currentTarget: card, preventDefault() {}, ...event }); };
  key({ key: "m" });
  assert.equal(board.body.within().filter((node) => /^menuitem/.test(node.attributes.role)).length, 4);
  key({ key: "ArrowRight", altKey: true });
  await board.settle();
  assert.deepEqual([board.where(29), board.sent], ["In progress", [["/api/board/move", "PVTI_29", "s1", "s2"]]]);
  await board.answers[0]();
  key({ key: "Enter" });
  await board.settle();
  assert.equal(board.state().drawer, "PVTI_29");
});
