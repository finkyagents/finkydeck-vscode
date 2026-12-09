// daemon.js as on Windows, against a stand-in for the vscode module: which window starts again a deck that went
// down without a Stop. No process starts: Start itself is left out, and only its notice is seen.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");

// Before daemon.js loads: it reads the platform once.
Object.defineProperty(process, "platform", { value: "win32" });

const GONE = 999999999; // a pid no process has
const DOWN = Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });

/** @param {import("node:test").TestContext} t @param {number} count */
function windows(t, count) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-daemon-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  /** @type {string[]} */
  const notices = [];
  const vscode = {
    ProgressLocation: { Notification: 15 },
    workspace: { getConfiguration: () => ({ get: () => "" }) },
    commands: { executeCommand: async () => {} },
    window: {
      withProgress: async (/** @type {{ title: string }} */ { title }) => { notices.push(title); },
      showErrorMessage: async (/** @type {string} */ message) => { notices.push(message); },
    },
  };
  const load = /** @type {any} */ (Module)._load;
  /** @type {any} */ (Module)._load = function (/** @type {string} */ request, /** @type {any[]} */ ...rest) {
    return request === "vscode" ? vscode : load.call(this, request, ...rest);
  };
  t.after(() => { /** @type {any} */ (Module)._load = load; });
  delete require.cache[require.resolve("../daemon")]; // loaded again, so it takes this stand-in
  const { create } = require("../daemon");
  const context = { extensionPath: home, globalState: { get: () => undefined, update: async () => {} } };
  const wiring = { call: async () => ({}), readState: async () => { throw DOWN; }, changed: () => {}, signIn: () => ({}),
                   settings: () => ({ home, url: "http://127.0.0.1:8770" }) };
  return { home, notices, decks: Array.from({ length: count }, () => create(/** @type {any} */ (context), wiring)) };
}

/** @param {import("node:test").TestContext} t @param {any[]} decks */
async function goesDown(t, decks) {
  for (const deck of decks) deck.update({ deck: { pid: GONE } }, null);
  for (const deck of decks) deck.update(null, "stopped");
  t.mock.timers.tick(5000);
  for (let turn = 0; turn < 20; turn++) await new Promise((resolve) => setImmediate(resolve));
}

test("of the windows that saw the deck go down without a Stop, one starts it again", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, decks } = windows(t, 2);
  fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
  await goesDown(t, decks);
  assert.deepEqual(notices, ["The deck stopped without a Stop; starting it again…"]);
  assert.deepEqual(fs.readdirSync(home), []); // deck.pid was taken, and nothing left beside it
});

test("a deck that stopped as asked, or that another deck replaced, is not started again", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, decks } = windows(t, 1);
  await goesDown(t, decks); // no deck.pid: the deck removed it as it stopped
  fs.writeFileSync(path.join(home, "deck.pid"), "4242\n");
  await goesDown(t, decks);
  assert.deepEqual(notices, []);
  assert.equal(fs.readFileSync(path.join(home, "deck.pid"), "utf8"), "4242\n");
});

test("a deck that keeps going down is started again three times in ten minutes, then left stopped", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, decks } = windows(t, 1);
  for (let time = 0; time < 4; time++) {
    fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
    await goesDown(t, decks);
  }
  assert.equal(notices.length, 4);
  assert.match(notices[3], /^The deck stopped 3 times in 10 minutes without a Stop, so it was not started again/);
});
