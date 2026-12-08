// node --test vscode/test/*.test.js: the board list board.js keeps, as GET /api/boards answers it.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("node:module");

// board.js requires("vscode"), which exists only inside VS Code: it gets a stand-in with what create() calls.
const vscode = {
  Uri: { joinPath: () => ({}) },
  window: { registerWebviewPanelSerializer: () => ({ dispose() {} }) },
  commands: { registerCommand: () => ({ dispose() {} }) },
};
const loader = /** @type {any} */ (Module);
const resolve = loader._resolveFilename;
loader._resolveFilename = function (/** @type {string} */ request, /** @type {unknown[]} */ ...rest) {
  return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
};
/** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
const boardHost = require("../board");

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
