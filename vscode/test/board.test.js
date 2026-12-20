// node --test vscode/test/*.test.js: the board list board.js keeps, as GET /api/boards answers it.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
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
  const context = /** @type {any} */ ({ extensionUri: {}, subscriptions: [], globalState: { get: () => undefined } });
  boardHost.create(context, { call, state: () => null, openTask() {}, attach() {}, refresh: async () => {}, changed() {} });
  await vscode.serializer.deserializeWebviewPanel(panel, { key: "solo/repo:notes" });
  await receive({ command: "ready", filter: {} });
  await receive({ command: "move", item: "I_5", status_id: ready.id });
  const text = await said;
  dispose();
  assert.deepEqual([moves, text], [[ready.id, null], "Moved #5 back to Backlog"]);
});
