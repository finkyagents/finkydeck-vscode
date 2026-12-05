// npm run test:vscode, its second run: the extension in a VS Code that tells it it is not on macOS
// (FINKYDECK_TEST_PLATFORM in .vscode-test.mjs). It must say so once, start nothing and register only the
// command that says it again.
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const vscode = require("vscode");

const ID = "finkyagents.finkydeck";
const MESSAGE = "FinkyDeck runs on macOS in this release. Windows support is next.";

// A port that records whatever asks it anything, to show the extension never calls a deck.
function listener() {
  const calls = [];
  const server = http.createServer((req, res) => {
    calls.push(`${req.method} ${req.url}`);
    res.writeHead(404, { Connection: "close" });
    res.end();
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => {
    const { port } = /** @type {import("node:net").AddressInfo} */ (server.address());
    resolve({ calls, url: `http://127.0.0.1:${port}`, close: () => { server.closeAllConnections(); server.close(); } });
  }));
}

describe("FinkyDeck extension off macOS", () => {
  let deck;

  before(async () => {
    deck = await listener();
    await vscode.workspace.getConfiguration("finkydeck").update("url", deck.url, vscode.ConfigurationTarget.Global);
  });

  after(() => deck && deck.close());

  it("activates with the one message and nothing else in its exports", async () => {
    const extension = vscode.extensions.getExtension(ID);
    await extension.activate();
    assert.deepEqual(extension.exports, { unsupported: MESSAGE });
  });

  it("registers only the command that repeats the message", async () => {
    const contributed = vscode.extensions.getExtension(ID).packageJSON.contributes.commands.map((c) => c.command);
    const registered = new Set(await vscode.commands.getCommands(true));
    assert.deepEqual(contributed.filter((command) => registered.has(command)), ["finkydeck.start"]);
    assert.equal(await vscode.commands.executeCommand("finkydeck.start"), MESSAGE);
  });

  it("starts no deck, reads none and writes nothing in the deck home", async () => {
    await vscode.commands.executeCommand("finkydeck.start");
    await new Promise((resolve) => setTimeout(resolve, 1500));
    assert.deepEqual(deck.calls, []);
    assert.deepEqual(fs.readdirSync(process.env.FINKYDECK_HOME), []);
  });
});
