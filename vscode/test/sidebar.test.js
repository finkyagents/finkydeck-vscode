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
    this.value = "";
  }
  set textContent(text) { this.children = [text]; }
  get textContent() { return this.children.map((c) => (typeof c === "string" ? c : c.textContent)).join(" "); }
  setAttribute(/** @type {string} */ name, /** @type {string} */ value) { this.attributes[name] = value; }
  addEventListener() {}
  append(/** @type {any[]} */ ...nodes) { this.children.push(...nodes); }
  replaceChildren(/** @type {any[]} */ ...nodes) { this.children = nodes; }
  contains() { return false; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
}

// The rows of Done, as the sidebar draws them for these tasks of the deck.
function doneRows(/** @type {any[]} */ tasks) {
  const root = new Node("div");
  /** @type {any} */
  let toView;
  const context = vm.createContext({
    document: { createElement: (/** @type {string} */ tag) => new Node(tag), createTextNode: (/** @type {string} */ text) => text,
                activeElement: null, getElementById: () => root, body: new Node("body") },
    acquireVsCodeApi: () => ({ getState: () => ({}), setState() {}, postMessage() {} }),
    addEventListener: (/** @type {string} */ _name, /** @type {any} */ heard) => { toView = heard; }, CSS: { escape: String },
  });
  context.window = context;
  for (const file of ["ui.js", "sidebar.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "..", "media", file), "utf8"), context, { filename: file });
  }
  const sections = model.taskSections(tasks).map((section) => ({ ...section, tasks: section.tasks.map(model.taskCard) }));
  toView({ data: { command: "state", model: { deck: { status: "running", others: [], limits: [], advice: [], inUse: 0, slots: 1 },
                                              sections, boards: [], board: "", boardProblems: [], projects: 1 } } });
  const rows = (/** @type {any} */ node) => (!(node instanceof Node) ? []
    : node.attributes.class === "done-row" ? [node.textContent] : node.children.flatMap(rows));
  return rows(root);
}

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
