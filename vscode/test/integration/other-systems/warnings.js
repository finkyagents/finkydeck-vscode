// Records every warning FinkyDeck shows, from before VS Code activates it.
// VS Code gives each extension its own `vscode` object, picked by where the requiring file lives. This file
// sits in FinkyDeck's folder, outside the helper extension in first/, so the `window` it wraps is
// FinkyDeck's own, the one its activation calls. The helper loads it at startup ("*"), which VS Code runs
// before any extension that waits for startup to finish, as FinkyDeck does; the test files load it again
// and, as Node keeps one copy of a module, read the same record.
"use strict";

const vscode = require("vscode");

const extension = vscode.extensions.getExtension("finkyagents.finkydeck");

const record = {
  /** @type {{ args: any[], at: number }[]} */
  shown: [],
  // Whether FinkyDeck had activated before this file was loaded, unseen: a record that started late
  // can't say how often activation warned.
  activeBefore: !extension || extension.isActive,
};

const show = vscode.window.showWarningMessage;
// The original still runs, so VS Code shows the warning as it would anywhere else.
vscode.window.showWarningMessage = /** @type {any} */ (function (/** @type {any[]} */ ...args) {
  record.shown.push({ args, at: Date.now() });
  return /** @type {any} */ (show).apply(this, args);
});

module.exports = record;
