// Loads a harness page in node, with just enough of a page around it: model.js and harness.js as the harness pages
// load them. For harness.test.js, and for board-timings.js, which measures the messages a page is sent.
"use strict";

const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.join(__dirname, "..");
const harness = path.join(__dirname, "harness");

// It keeps what is appended and listened for, so that a test can press a notice's buttons.
function element() {
  const made = /** @type {any} */ ({ className: "", dataset: {}, textContent: "", isConnected: false, classList: { add() {} },
    children: [], on: {}, setAttribute() {}, remove() {}, focus() { made.focused = true; },
    append: (/** @type {any[]} */ ...more) => made.children.push(...more),
    addEventListener: (/** @type {string} */ name, /** @type {any} */ run) => { made.on[name] = run; } });
  return made;
}

/**
 * One harness page: `view` as its script's data-view, `search` as its query, `files` as what fetch() finds, `model`
 * the model.js it runs.
 * @param {string} view @param {string} [search] @param {Record<string, any>} [files] @param {string} [model]
 */
function page(view, search = "", files = {}, model = path.join(root, "model.js")) {
  /** @type {any[]} */
  const toView = [];
  const document = { documentElement: element(), currentScript: { dataset: { view } }, body: element(),
                     querySelectorAll: () => [], createElement: element };
  /** @type {any} */
  const context = vm.createContext({
    document, location: { search }, URLSearchParams, console,
    setTimeout: (/** @type {() => void} */ run) => setImmediate(run),
    fetch: async (/** @type {string} */ url) => ({ json: async () => structuredClone(files[url]) }),
  });
  context.window = context;
  context.postMessage = (/** @type {any} */ message) => toView.push(message);
  const run = (/** @type {string} */ file) => vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  run(path.join(harness, "shim.js"));
  run(model);
  // A model from before the message was packed sends the layout as it is.
  context.module.exports.packBoard ||= (/** @type {any} */ layout) => layout;
  run(path.join(__dirname, "fixtures/big-board.js"));
  run(path.join(harness, "harness.js"));
  const api = context.acquireVsCodeApi();
  return { toView, harness: context.harness, body: document.body, send: (/** @type {any} */ message) => api.postMessage(message) };
}

module.exports = { page };
