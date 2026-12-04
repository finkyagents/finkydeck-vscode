// node --test vscode/test/*.test.js: the Settings tab's host side, settings.js, against a stand-in for
// the vscode module, which exists only inside VS Code.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const Module = require("node:module");
const manifest = JSON.parse(require("node:fs").readFileSync(require("node:path").join(__dirname, "..", "package.json"), "utf8"));

/** @type {[string, ...unknown[]][]} */
const executed = [];
const panel = {
  webview: { options: {}, html: "", cspSource: "vscode-resource:", asWebviewUri: (/** @type {any} */ uri) => uri,
             onDidReceiveMessage: () => ({ dispose() {} }), postMessage: async () => true },
  onDidDispose: () => ({ dispose() {} }), reveal() {}, dispose() {}, iconPath: null,
};
const vscode = {
  Uri: { joinPath: (/** @type {any} */ base, /** @type {string[]} */ ...parts) => ({ path: [base.path, ...parts].join("/") }) },
  ViewColumn: { Active: -1 },
  window: { createWebviewPanel: () => panel, registerWebviewPanelSerializer: () => ({ dispose() {} }) },
  commands: { executeCommand: async (/** @type {string} */ command, /** @type {unknown[]} */ ...args) => { executed.push([command, ...args]); } },
};

// settings.js and webview.js require("vscode"): they get the stand-in.
const loader = /** @type {any} */ (Module);
const resolve = loader._resolveFilename;
loader._resolveFilename = function (/** @type {string} */ request, /** @type {unknown[]} */ ...rest) {
  return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
};
/** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
const settings = require("../settings");

test("the Settings tab's button opens VS Code's Settings on this extension's own settings", async () => {
  const context = /** @type {any} */ ({ extensionUri: { path: "/ext" }, subscriptions: [] });
  const tab = settings.create(context, { deck: { started: () => null, running: () => false }, refresh: async () => {} });
  tab.open();
  await tab.send({ command: "openExtensionSettings" });
  assert.deepEqual(executed, [["workbench.action.openSettings", `@ext:${manifest.publisher}.${manifest.name}`]]);
  assert.equal(`${manifest.publisher}.${manifest.name}`, "finkyagents.finkydeck");
});
