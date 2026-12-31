// npm run test:vscode, its second run: the extension in a VS Code that tells it it is on Linux
// (FINKYDECK_TEST_PLATFORM in .vscode-test.mjs). It must show its warning once on activation and once for
// each Start, start nothing, call no deck and register only the command that says it again.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const vscode = require("vscode");
const { present } = require("../../present");
const warnings = require("./warnings.js");

const ID = "finkyagents.finkydeck";
const MESSAGE = "FinkyDeck runs on macOS and Windows in this release. Linux and WSL are not supported.";
// The profile's pollSeconds is 5: two polls' time, and some, with nothing asked of the deck.
const QUIET_MS = 12000;

const extension = () => present(vscode.extensions.getExtension(ID), `the extension ${ID}`);
const shown = () => warnings.shown.map((warning) => warning.args);

describe("FinkyDeck extension on Linux", () => {
  it("shows the warning once on activation", async () => {
    assert.equal(warnings.activeBefore, false, "the warnings were recorded from before FinkyDeck activated");
    await extension().activate();
    assert.deepEqual(shown(), [[MESSAGE]]);
    assert.deepEqual(extension().exports, { unsupported: MESSAGE });
  });

  it("shows it once more for each Start", async () => {
    assert.equal(await vscode.commands.executeCommand("finkydeck.start"), MESSAGE);
    assert.deepEqual(shown(), [[MESSAGE], [MESSAGE]]);
  });

  it("registers only the command that repeats the warning", async () => {
    const contributed = extension().packageJSON.contributes.commands.map((c) => c.command);
    const registered = new Set(await vscode.commands.getCommands(true));
    assert.deepEqual(contributed.filter((command) => registered.has(command)), ["finkydeck.start"]);
  });

  it("calls no deck, from launch to two polls after Start, and writes nothing in the deck home", async function () {
    this.timeout(QUIET_MS + 10000);
    // The URL is the recording port .vscode-test.mjs opened before VS Code started.
    assert.equal(vscode.workspace.getConfiguration("finkydeck").get("url"), process.env.FINKYDECK_TEST_RECORDER);
    const last = warnings.shown[warnings.shown.length - 1].at;
    await new Promise((resolve) => setTimeout(resolve, Math.max(0, last + QUIET_MS - Date.now())));
    assert.equal(fs.readFileSync(present(process.env.FINKYDECK_TEST_CALLS, "FINKYDECK_TEST_CALLS"), "utf8"), "");
    assert.deepEqual(fs.readdirSync(present(process.env.FINKYDECK_HOME, "FINKYDECK_HOME")), []);
    assert.deepEqual(shown(), [[MESSAGE], [MESSAGE]]);
  });
});
