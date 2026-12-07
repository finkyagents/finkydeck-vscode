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
  const el = (/** @type {string} */ tag, /** @type {any} */ props, /** @type {any[]} */ ...children) =>
    ({ tag, props: props || {}, children: children.flat(Infinity), addEventListener() {} });
  const vscode = { getState: () => saved, setState() {}, postMessage: (/** @type {any} */ message) => sent.push(message) };
  /** @type {any} */
  const context = vm.createContext({ document: { getElementById: (/** @type {string} */ id) => (id === "page" ? root : null), activeElement: null } });
  Object.assign(context, { window: context, DeckUI: { vscode, el, icon: () => null },
                           addEventListener: (/** @type {string} */ kind, /** @type {any} */ run) => { if (kind === "message") listen = run; } });
  vm.runInContext(fs.readFileSync(script, "utf8"), context, { filename: script });
  return {
    sent,
    show: (/** @type {any} */ page) => listen({ data: { command: "render", page } }),
    panel: () => root.shown.find((node) => node.props.role === "tabpanel"),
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
