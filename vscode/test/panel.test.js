// npm test: the task page's script (media/panel.js) in node, on stand-ins for DeckUI and the page.
// Each element it draws is kept as a plain { tag, props, children } so a test can read what it shows.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const model = require("../model");

const script = path.join(__dirname, "..", "media", "panel.js");

// The task page with `saved` as its webview state; show() hands it a page as the extension does.
function taskPage(/** @type {any} */ saved) {
  /** @type {any} */
  let listen = null;
  /** @type {any[]} */
  const sent = [];
  const root = { /** @type {any[]} */ shown: [], replaceChildren(/** @type {any[]} */ ...nodes) { this.shown = nodes; }, setAttribute() {} };
  const el = (/** @type {string} */ tag, /** @type {any} */ props, /** @type {any[]} */ ...children) => ({
    tag, props: props || {}, children: children.flat(Infinity), /** @type {any} */ listeners: {},
    addEventListener(/** @type {string} */ kind, /** @type {any} */ run) { this.listeners[kind] = run; }, focus() {},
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
  const vscode = { getState: () => saved, setState() {}, postMessage: (/** @type {any} */ message) => sent.push(message) };
  /** @type {any} */
  const context = vm.createContext({ document: {
    getElementById: (/** @type {string} */ id) => (id === "page" ? root : find(root.shown, id)), activeElement: null } });
  Object.assign(context, { window: context, DeckUI: { vscode, el, icon: () => null },
                           addEventListener: (/** @type {string} */ kind, /** @type {any} */ run) => { if (kind === "message") listen = run; } });
  vm.runInContext(fs.readFileSync(script, "utf8"), context, { filename: script });
  return {
    sent,
    show: (/** @type {any} */ page) => listen({ data: { command: "render", page } }),
    log: (/** @type {any} */ answer) => listen({ data: { command: "log", ...answer } }),
    panel: () => root.shown.find((node) => node.props.role === "tabpanel"),
    tablist: () => root.shown.find((node) => node.props.role === "tablist"),
    key: (/** @type {string} */ key) => root.shown.find((node) => node.props.role === "tablist").listeners.keydown({ key, preventDefault() {} }),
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
