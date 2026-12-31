// daemon.js as on Windows, against stand-ins for the vscode module, PowerShell and the process table: which window
// starts again a deck that went down without a Stop, and how Force stop ends one. No process starts: Start itself
// is left out, and only its notice is seen, with what a deck it started would write; or Start runs, with a Python
// that only answers its probe and a deck that only writes its deck.pid and exits.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");
const { spawnSync } = require("node:child_process");
const { EventEmitter } = require("node:events");
const { present } = require("./present");

const SYSTEM = process.platform;
// Before daemon.js loads: it reads the platform once.
Object.defineProperty(process, "platform", { value: "win32" });

const GONE = 999999999; // a pid no process has
const NEXT = 999999998; // the deck started in its place, which goes down too
const HUNG = 999999997; // a deck that runs, and no longer answers
const CHILD = 999999996; // the deck Start spawns, which runs only while a test has it in `live`
const DOWN = Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
const REVIVING = "The deck stopped without a Stop; starting it again…";
const PYTHON = "C:\\Python312\\python.exe";
const DECK = { started: "2026-12-09T08:01:02.1234567Z", command: "C:\\Python312\\python.exe -m deck serve" };

/**
 * Windows of one deck home, each its own daemon.js, as VS Code windows are.
 * @param {import("node:test").TestContext} t @param {number} count
 * @param {{ starts?: (home: string) => void, powershell?: (pid: number) => Promise<string | { stdout: string, stderr: string }>,
 *           serve?: (home: string, child: EventEmitter) => void, unanswered?: boolean, managed?: boolean, kept?: string,
 *           doctor?: (args: string[]) => Promise<string>, path?: string[], carried?: string, named?: string,
 *           state?: () => object | null, stays?: boolean,
 *           call?: (method: string, route: string) => Promise<any> }} [given]
 *   starts: what a deck started again leaves behind; powershell: what the lookup of a pid prints; serve: Start runs,
 *   and this is what the deck it spawns does; unanswered: no one answers an error notice that offers a button;
 *   managed: the deck was last seen started by launchd; kept: the Python an earlier version found; doctor: what
 *   `deck doctor --json` prints, when it does; path: the finkydeck.path setting; carried: the extension carries a deck 0.6.0 whose
 *   __main__.py holds this, and runs that one; named: what the home's and the checkout's names hold; state: what the
 *   deck answers, once it does; stays: the deck Start spawned does not end when it is told to;
 *   call: what the running deck answers
 */
function windows(t, count, given = {}) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), `finkydeck-daemon-${given.named || ""}`));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  // The checkout Start runs the deck from, and the Python it runs it with.
  const checkout = fs.mkdtempSync(path.join(os.tmpdir(), `finkydeck-checkout-${given.named || ""}`));
  t.after(() => fs.rmSync(checkout, { recursive: true, force: true }));
  const extension = given.carried === undefined ? home : fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-extension-"));
  if (given.carried !== undefined) {
    t.after(() => fs.rmSync(extension, { recursive: true, force: true }));
    copyOf(path.join(extension, "runtime"), given.carried);
  }
  fs.mkdirSync(path.join(checkout, "deck"));
  fs.writeFileSync(path.join(checkout, "deck", "__main__.py"), "");
  /** @type {Record<string, string | string[]>} */
  const configured = given.serve || given.doctor ? { deckDirectory: given.carried === undefined ? checkout : "", python: PYTHON, path: given.path || [] } : {};
  /** @type {string[]} */
  const notices = [];
  /** @type {Set<number>} */
  const live = new Set();
  /** @type {[number, string][]} */
  const signals = [];
  /** @type {Record<string, Function>[]} */
  const commands = [];
  /** @type {string[][]} */
  const ran = []; // the deck commands Python ran
  /** @type {[string, NodeJS.ProcessEnv][]} */
  const envs = []; // the environment of each, and of the deck Start spawned, by its command
  /** @type {{ command: string, args: string[], options: any }[]} */
  const started = []; // every process started, and how
  /** @type {any[]} */
  const terminals = []; // the options of every terminal opened
  const vscode = {
    ThemeIcon: class {},
    ProgressLocation: { Notification: 15 },
    workspace: { getConfiguration: () => ({ get: (/** @type {string} */ key) => configured[key] || "" }) },
    commands: { executeCommand: async () => {}, registerCommand: (/** @type {string} */ name, /** @type {Function} */ fn) => {
      commands[commands.length - 1][name] = fn;
      return { dispose() {} };
    } },
    window: {
      createTerminal: (/** @type {any} */ options) => {
        terminals.push(options);
        return { show() {} };
      },
      withProgress: async (/** @type {{ title: string }} */ { title }, /** @type {Function} */ task) => {
        notices.push(title);
        return title === REVIVING && !given.serve ? given.starts && given.starts(home) : task();
      },
      showErrorMessage: (/** @type {string} */ message, /** @type {string[]} */ ...buttons) => {
        notices.push(message);
        return given.unanswered && buttons.length ? new Promise(() => {}) : Promise.resolve(undefined);
      },
      showInformationMessage: async (/** @type {string} */ message, /** @type {any} */ options) => {
        notices.push(options && options.detail ? `${message}\n${options.detail}` : message);
      },
      // A modal's own button is pressed, as by someone who means it.
      showWarningMessage: async (/** @type {string} */ message, /** @type {any[]} */ ...rest) => {
        notices.push(message);
        return rest.find((item) => typeof item === "string");
      },
    },
  };
  const powershell = given.powershell || (async (/** @type {number} */ pid) => (live.has(pid) ? JSON.stringify(DECK) : ""));
  const real = require("child_process");
  const childProcess = { ...real, execFile: (/** @type {string} */ command, /** @type {string[]} */ args, /** @type {any} */ options,
                                            /** @type {(error: Error | null, out?: object) => void} */ done) => {
    started.push({ command, args, options });
    if (command === PYTHON && args[0] === "-m") {
      ran.push(args);
      envs.push([args[2], options.env]);
    }
    if (command === PYTHON && args[2] === "doctor" && given.doctor) {
      return given.doctor(args).then((stdout) => done(null, { stdout, stderr: "" }), done);
    }
    if (command === PYTHON || command === given.kept) return done(null, { stdout: args[0] === "-c" ? `3 12\r\n${PYTHON}\r\n` : "{}", stderr: "" });
    if (command !== "powershell.exe") return done(Object.assign(new Error(`${command} is not here`), { code: "ENOENT" }));
    powershell(Number(present(/ProcessId=([0-9]+)/.exec(args[3]), "the pid asked for")[1]))
      .then((shown) => done(null, typeof shown === "string" ? { stdout: shown, stderr: "" } : shown), done);
  }, spawn: (/** @type {string} */ command, /** @type {string[]} */ args, /** @type {any} */ options) => {
    started.push({ command, args, options });
    envs.push([args[2], options.env]);
    const child = Object.assign(new EventEmitter(), { unref() {}, pid: CHILD, kill() {
      signals.push([CHILD, "SIGTERM"]);
      if (given.stays) return;
      live.delete(CHILD);
      child.emit("exit", null, "SIGTERM");
    } });
    setImmediate(() => given.serve && given.serve(home, child));
    return child;
  } };
  const load = /** @type {any} */ (Module)._load;
  /** @type {any} */ (Module)._load = function (/** @type {string} */ request, /** @type {any[]} */ ...rest) {
    if (request === "vscode") return vscode;
    return request === "child_process" ? childProcess : load.call(this, request, ...rest);
  };
  t.after(() => { /** @type {any} */ (Module)._load = load; });
  t.mock.method(process, "kill", (/** @type {number} */ pid, /** @type {string | number} */ signal) => {
    if (!live.has(pid)) throw Object.assign(new Error("kill ESRCH"), { code: "ESRCH" });
    if (signal !== 0) signals.push([pid, String(signal)]);
    return true;
  });
  delete require.cache[require.resolve("../daemon")]; // loaded again, so it takes these stand-ins
  const { create } = require("../daemon");
  const wiring = { call: given.call || (async () => ({})), readState: async () => {
    const state = given.state && given.state();
    if (state) return state;
    throw DOWN;
  }, changed: () => {}, signIn: () => ({ ensure: async () => {} }),
                   settings: () => ({ home, url: "http://127.0.0.1:8770" }) };
  const decks = Array.from({ length: count }, () => {
    commands.push({});
    const context = { extensionPath: extension, extension: { packageJSON: { version: "0.3.0" } }, subscriptions: [],
                      globalState: { get: (/** @type {string} */ key) => (given.managed && key.startsWith("finkydeck.managed:") ? true
                                                                       : key.startsWith("finkydeck.pythonFound:") ? given.kept : undefined),
                                     update: async () => {} } };
    const deck = create(/** @type {any} */ (context), wiring);
    deck.register(async () => {});
    return { ...deck, commands: commands[commands.length - 1] };
  });
  return { home, checkout, configured, notices, live, signals, decks, commands: ran, envs, started, terminals };
}

// A deck 0.6.0 in `folder`, whose __main__.py holds `text`.
/** @param {string} folder @param {string} text */
function copyOf(folder, text) {
  fs.mkdirSync(path.join(folder, "deck"), { recursive: true });
  fs.writeFileSync(path.join(folder, "deck", "VERSION"), "0.6.0\n");
  fs.writeFileSync(path.join(folder, "deck", "__main__.py"), text);
}

async function settle() {
  for (let turn = 0; turn < 20; turn++) await new Promise((resolve) => setImmediate(resolve));
}

test("no process is started with a window: not the deck, a deck command, nor the Python looked for", async (t) => {
  const { notices, decks: [deck], started } = windows(t, 1, { serve: (_home, child) => child.emit("exit", 1, null) });
  assert.equal(await deck.start(), false);
  assert.ok(notices.some((notice) => notice.startsWith("The deck did not start: it exited")), notices.join("\n"));
  await settle(); // the Setup check Start began
  const python = started.filter(({ command }) => command === PYTHON).map(({ args }) => (args[0] === "-c" ? "probe" : args[2]));
  assert.deepEqual([...new Set(python)].sort(), ["doctor", "init", "probe", "serve"]);
  for (const { command, args, options } of started) assert.equal(options.windowsHide, true, `${command} ${args.join(" ")}`);
  const serve = started.find(({ args }) => args[2] === "serve");
  assert.equal(serve && serve.options.detached, true); // it still outlives VS Code
});

test("a Python kept from before runs the deck under the path it gives for itself now", async (t) => {
  const { decks: [deck], started } = windows(t, 1, { serve: () => {}, kept: "C:\\venv\\Scripts\\python.exe" });
  await deck.configSet({}, () => true);
  assert.deepEqual(started.map(({ command }) => command), ["C:\\venv\\Scripts\\python.exe", PYTHON]);
});

/** @param {import("node:test").TestContext} t @param {any[]} decks */
async function goesDown(t, decks, pid = GONE) {
  for (const deck of decks) deck.update({ deck: { pid } }, null);
  for (const deck of decks) deck.update(null, "stopped");
  t.mock.timers.tick(5000);
  await settle();
}

test("a command bound to one deck does not run once the window has moved to another while Python is looked for", async (t) => {
  const { decks: [deck], commands } = windows(t, 1, { serve: () => {} });
  const change = { scope: "deck", key: "github_oauth_client_id", value: "Ov23liAbc" };
  await deck.configSet(change, () => true);
  assert.deepEqual(commands, [["-m", "deck", "config", "set", JSON.stringify(change), "--json"]]);
  const moved = () => false;
  await assert.rejects(deck.boardSignOut(moved), /moved to another deck/);
  await assert.rejects(deck.configSet(change, moved), /moved to another deck/);
  await assert.rejects(deck.boardToken("a-token", moved), /moved to another deck/);
  assert.equal(commands.length, 1);
});

test("of the windows that saw the deck go down without a Stop, one starts it again", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, decks } = windows(t, 2);
  fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
  await goesDown(t, decks);
  assert.deepEqual(notices, [REVIVING]);
  assert.deepEqual(fs.readdirSync(home), ["restarts.json"]); // deck.pid was taken, and nothing left beside it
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

test("the three restarts in ten minutes are counted across every window of the deck", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, decks } = windows(t, 2);
  for (let time = 0; time < 4; time++) {
    fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
    await goesDown(t, decks);
  }
  assert.deepEqual(notices.slice(0, 3), [REVIVING, REVIVING, REVIVING]);
  assert.equal(notices.length, 4, notices.join("\n"));
  assert.match(notices[3], /^The deck stopped 3 times in 10 minutes without a Stop, so it was not started again/);
});

test("a deck started again that goes down before the view reads it is started again too", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  // It answered as Start waited for it, wrote its deck.pid, and went down before the view read the deck again.
  const { home, notices, decks: [deck] } = windows(t, 1, { starts: (home) => fs.writeFileSync(path.join(home, "deck.pid"), `${NEXT}\n`) });
  fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
  await goesDown(t, [deck]);
  deck.update(null, "stopped");
  t.mock.timers.tick(5000);
  await settle();
  assert.deepEqual(notices, [REVIVING, REVIVING]);
});

test("Force stop takes deck.pid before it ends the deck, so no other window starts that deck again", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  const { home, notices, live, signals, decks: [stopping, other] } = windows(t, 2);
  live.add(HUNG);
  fs.writeFileSync(path.join(home, "deck.pid"), `${HUNG}\n`);
  for (const deck of [stopping, other]) deck.update({ deck: { pid: HUNG } }, null);
  other.update(null, "stopped"); // the deck no longer takes connections: the other window looks again in five seconds
  t.mock.timers.tick(4800);
  const done = stopping.commands["finkydeck.forceStop"]();
  await settle(); // signalled, and waiting for it to go
  assert.deepEqual(signals, [[HUNG, "SIGTERM"]]);
  live.delete(HUNG);
  t.mock.timers.tick(200); // the other window looks while Force stop has yet to see it gone
  await settle();
  t.mock.timers.tick(500);
  await settle();
  await done;
  assert.ok(!notices.includes(REVIVING), notices.join("\n"));
  assert.ok(!fs.existsSync(path.join(home, "deck.pid")));
  assert.deepEqual(fs.readdirSync(home), []);
});

test("a deck Start started again that writes its deck.pid and exits is started again, though no one answers Start's error", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { home, notices, decks: [deck] } = windows(t, 1, { unanswered: true, serve: (home, child) => {
    fs.writeFileSync(path.join(home, "deck.pid"), `${NEXT}\n`);
    child.emit("exit", 1, null);
  } });
  fs.writeFileSync(path.join(home, "deck.pid"), `${GONE}\n`);
  await goesDown(t, [deck]);
  t.mock.timers.tick(500); // Start looks again, and sees the deck it spawned has exited
  await settle();
  assert.ok(notices.some((notice) => notice.startsWith("The deck did not start: it exited with code 1.")), notices.join("\n"));
  deck.update(null, "stopped");
  t.mock.timers.tick(5000);
  await settle();
  assert.deepEqual(notices.filter((notice) => notice === REVIVING), [REVIVING, REVIVING], notices.join("\n"));
});

test("Force stop that cannot take deck.pid signals nothing, so no window starts again the deck it ended", async (t) => {
  const { home, notices, live, signals, decks: [deck] } = windows(t, 1);
  live.add(HUNG);
  fs.writeFileSync(path.join(home, "deck.pid"), `${HUNG}\n`);
  const rename = fs.renameSync;
  t.mock.method(fs, "renameSync", (/** @type {string} */ from, /** @type {string} */ to) => {
    if (path.basename(from) === "deck.pid") throw Object.assign(new Error("EBUSY: resource busy or locked, rename"), { code: "EBUSY" });
    return rename(from, to);
  });
  assert.equal(await deck.commands["finkydeck.forceStop"](), undefined);
  assert.deepEqual(signals, []);
  assert.ok(notices.some((notice) => /^Could not take .*deck\.pid.*nothing was stopped/.test(notice)), notices.join("\n"));
  assert.equal(fs.readFileSync(path.join(home, "deck.pid"), "utf8"), `${HUNG}\n`);
});

test("Force stop that cannot end the deck leaves deck.pid as it was", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] }); // it waits ten seconds, then five more after Kill
  const { home, notices, live, decks: [deck] } = windows(t, 1);
  live.add(HUNG);
  fs.writeFileSync(path.join(home, "deck.pid"), `${HUNG}\n`);
  const done = deck.commands["finkydeck.forceStop"]();
  await settle();
  for (let wait = 0; wait < 40; wait++) {
    t.mock.timers.tick(500);
    await settle();
  }
  await done;
  assert.ok(notices.some((notice) => notice.startsWith(`The deck, pid ${HUNG}, did not stop`)), notices.join("\n"));
  assert.equal(fs.readFileSync(path.join(home, "deck.pid"), "utf8"), `${HUNG}\n`);
  assert.deepEqual(fs.readdirSync(home), ["deck.pid"]);
});

test("Force stop signals nothing when PowerShell cannot say what runs as the pid", async (t) => {
  /** @type {[string, () => Promise<string | { stdout: string, stderr: string }>][]} */
  const lookups = [
    ["the lookup fails", async () => { throw Object.assign(new Error("Command failed: powershell.exe"), { killed: true, signal: "SIGTERM" }); }],
    ["the record has no command line", async () => JSON.stringify({ ...DECK, command: null })],
    ["the query reports an error and prints nothing", async () => ({ stdout: "", stderr: "Get-CimInstance : Access denied\r\n" })],
  ];
  for (const [why, powershell] of lookups) {
    await t.test(why, async (t) => {
      const { home, notices, live, signals, decks: [deck] } = windows(t, 1, { powershell });
      live.add(HUNG);
      fs.writeFileSync(path.join(home, "deck.pid"), `${HUNG}\n`);
      await deck.commands["finkydeck.forceStop"]();
      assert.deepEqual(signals, []);
      assert.ok(!notices.some((notice) => /is not running/.test(notice)), notices.join("\n"));
      assert.ok(notices.some((notice) => notice.startsWith(`Could not tell whether pid ${HUNG} is the deck`)), notices.join("\n"));
      assert.equal(fs.readFileSync(path.join(home, "deck.pid"), "utf8"), `${HUNG}\n`);
    });
  }
});

test("Force stop says a pid PowerShell finds no process for is not running", async (t) => {
  const { home, notices, signals, decks: [deck] } = windows(t, 1);
  fs.writeFileSync(path.join(home, "deck.pid"), `${HUNG}\n`); // no such process
  await deck.commands["finkydeck.forceStop"]();
  assert.deepEqual(signals, []);
  assert.ok(notices.includes(`The deck's pid ${HUNG} is not running.`), notices.join("\n"));
});

test("Start writes a missing config.toml before it loads a launchd deck's agent, as before it starts one itself", async (t) => {
  const { notices, decks: [deck], commands } = windows(t, 1, { serve: () => {}, managed: true });
  assert.equal(await deck.start(), false); // there is no launchctl here
  assert.deepEqual(commands, [["-m", "deck", "init", "--port", "8770"]]);
  assert.ok(notices.some((notice) => notice.startsWith("launchctl could not load")), notices.join("\n"));
});

test("Check setup says an agent is missing and shows the folders searched for it when asked", async (t) => {
  const report = { ok: true, checks: [{ id: "agent-claude", label: "Agent claude: not installed", ok: true, warn: true,
                                        fix: "brew install --cask claude-code", detail: "demo worker", searched: ["/opt/one", "/opt/two"] }] };
  const { decks: [deck], notices } = windows(t, 1, { doctor: async () => JSON.stringify(report) });
  await deck.commands["finkydeck.doctor"]();
  await settle();
  assert.deepEqual(notices, ["Deck setup: Agent claude: not installed. Install it with `brew install --cask claude-code`.",
                             "Folders the deck searched\nAgent claude: not installed\n/opt/one\n/opt/two"]);
});

// The running deck's own word on the agents it does not find; its state, as the sidebar last read it; and the window's doctor.
const CLAUDE = { name: "claude", label: "Claude Code", install: "brew install --cask claude-code" };
const runs = (/** @type {object[]} */ ...missing) => ({ deck: { pid: 4242 }, runner: { missing } });
const FOUND = { ok: true, checks: [{ id: "agent-claude", label: "Agent claude: installed, 9.9.9", ok: true, fix: "", version: "9.9.9" }] };
const UNFOUND = { ok: true, checks: [{ id: "agent-claude", label: "Agent claude: not installed", ok: true, warn: true,
                                       fix: CLAUDE.install, detail: "demo worker", searched: ["/opt/one"] }] };
const IN_PLACE = "Deck setup: everything the deck needs is in place.";

for (const [when, state, offline] of /** @type {[string, any, string | null][]} */ ([
  ["as the sidebar last read it", runs(CLAUDE), null], ["though the sidebar's last read is from before", runs(), null],
  ["though the sidebar has not read it since it started", null, "stopped"]])) {
  test(`Check setup names an agent only the running deck does not find, with the folders that deck searched, ${when}`, async (t) => {
    /** @type {string[]} */
    const asked = [];
    const { decks: [deck], notices } = windows(t, 1, { doctor: async () => JSON.stringify(FOUND), call: async (method, route) => {
      asked.push(`${method} ${route}`);
      return { missing: [CLAUDE], folders: ["/usr/bin", "/bin"] };
    } });
    deck.update(state, offline);
    await deck.commands["finkydeck.doctor"]();
    await settle();
    assert.deepEqual(asked, ["GET /api/searched"]);
    assert.deepEqual(notices, ["Deck setup: Claude Code is not installed. Install it with `brew install --cask claude-code`.",
                               "Folders the deck searched\nClaude Code is not installed\n/usr/bin\n/bin"]);
  });
}

test("Check setup does not name an agent the running deck has found since the sidebar's last read", async (t) => {
  const { decks: [deck], notices } = windows(t, 1, { doctor: async () => JSON.stringify(FOUND),
                                                     call: async () => ({ missing: [], folders: ["/usr/bin"] }) });
  deck.update(runs(CLAUDE), null);
  await deck.commands["finkydeck.doctor"]();
  await settle();
  assert.deepEqual(notices, [IN_PLACE]);
});

test("Check setup goes by the window's own check once the deck is down, whatever the deck last said", async (t) => {
  for (const [report, said] of /** @type {[object, string[]][]} */ ([
    [UNFOUND, ["Deck setup: Agent claude: not installed. Install it with `brew install --cask claude-code`.",
               "Folders the deck searched\nAgent claude: not installed\n/opt/one"]],
    [FOUND, [IN_PLACE]]])) {
    const { decks: [deck], notices } = windows(t, 1, { doctor: async () => JSON.stringify(report), call: async () => { throw DOWN; } });
    deck.update(runs(CLAUDE), null);
    await deck.commands["finkydeck.doctor"]();
    await settle();
    assert.deepEqual(notices, said);
  }
});

test("a checkout whose doctor does not know --no-access still has its whole report shown, and any other failure is said", async (t) => {
  const report = { ok: false, checks: [{ id: "config", label: "Settings", ok: false, fix: "fix it" }] };
  const usage = "usage: deck [-h] {serve,doctor} ...\ndeck: error: unrecognized arguments: --no-access\n";
  const { decks: [deck], commands } = windows(t, 1, { doctor: async (args) => {
    if (args.includes("--no-access")) throw Object.assign(new Error("Command failed"), { code: 2, stderr: usage });
    return JSON.stringify(report);
  } });
  deck.update(null, "stopped");
  await settle();
  assert.deepEqual(deck.info().setup, { report });
  assert.deepEqual(commands, [["-m", "deck", "doctor", "--json", "--no-access"], ["-m", "deck", "doctor", "--json"]]);

  const broken = windows(t, 1, { doctor: async () => { throw Object.assign(new Error("Command failed"), { stderr: "Traceback" }); } });
  broken.decks[0].update(null, "stopped");
  await settle();
  assert.deepEqual([broken.decks[0].info().setup, broken.commands.length], [{ error: "Traceback" }, 1]);
});

test("a Setup check that fails with no output to read says why it failed", async (t) => {
  const failures = [
    [() => { throw undefined; }, "unknown error"],
    [async () => { throw Object.assign(new Error("Command failed"), { stderr: Object.create(null), stdout: Object.create(null) }); }, "Command failed"],
  ];
  for (const [doctor, said] of /** @type {[() => Promise<string>, string][]} */ (failures)) {
    const { decks: [deck] } = windows(t, 1, { doctor });
    deck.update(null, "stopped");
    await settle();
    assert.deepEqual(deck.info().setup, { error: said });
  }
});

test("a sign-in while a Setup check runs is followed by a fresh check, so a row read before the sign-in goes", async (t) => {
  /** @type {((stdout: string) => void)[]} */
  const doctors = [];
  const { decks: [deck] } = windows(t, 1, { doctor: () => new Promise((resolve) => { doctors.push(resolve); }) });
  deck.update(null, "stopped"); // a stopped deck has Setup checked
  await settle();
  assert.equal(doctors.length, 1);
  const signedIn = deck.signedIn();
  doctors[0](JSON.stringify({ ok: false, checks: [{ id: "labels-web", label: "unread", ok: false, fix: "", action: { kind: "signin" } }] }));
  await settle();
  assert.equal(doctors.length, 2);
  doctors[1](JSON.stringify({ ok: true, checks: [] }));
  assert.deepEqual(await signedIn, { report: { ok: true, checks: [] } });
});

// doctor reads the labels before it asks whether the deck is signed in: a check the sign-in overtook between the two
// reports the read GitHub refused as one to check again, not as one a sign-in fixes, and still is not kept.
test("a sign-in while a Setup check runs is followed by a fresh check, whatever fix the overtaken check names", async (t) => {
  /** @type {((stdout: string) => void)[]} */
  const doctors = [];
  const { decks: [deck] } = windows(t, 1, { doctor: () => new Promise((resolve) => { doctors.push(resolve); }) });
  deck.update(null, "stopped");
  await settle();
  assert.equal(doctors.length, 1);
  const signedIn = deck.signedIn();
  doctors[0](JSON.stringify({ ok: false, checks: [{ id: "labels-web", label: "unread", ok: false, fix: "", detail: "GitHub refused it (401)",
                                                    action: { kind: "recheck" } }] }));
  await settle();
  assert.equal(doctors.length, 2);
  doctors[1](JSON.stringify({ ok: true, checks: [] }));
  assert.deepEqual(await signedIn, { report: { ok: true, checks: [] } });
});

// Start and Check setup in a window of `platform` whose own PATH is `own`: the PATH each deck command got.
/** @param {import("node:test").TestContext} t @param {string} platform @param {string} own */
async function pathsGiven(t, platform, own) {
  const before = process.env.PATH;
  Object.defineProperty(process, "platform", { value: platform });
  t.after(() => {
    Object.defineProperty(process, "platform", { value: "win32" });
    process.env.PATH = before;
  });
  const { decks: [deck], envs } = windows(t, 1, { path: ["~/tools"], doctor: async () => JSON.stringify({ ok: true, checks: [] }),
                                                 serve: (_home, child) => child.emit("exit", 1, null) });
  const there = ["/opt/me/tools", "/opt/me/.local/bin", "/opt/homebrew/bin"];
  const stat = fs.statSync;
  t.mock.method(os, "homedir", () => "/opt/me");
  t.mock.method(fs, "statSync", (/** @type {string} */ file, /** @type {any} */ ...rest) => {
    if (there.includes(file)) return { isDirectory: () => true };
    if (file === "/opt/homebrew/sbin") return { isDirectory: () => false }; // a file by that name is no folder of tools
    if (file === "/usr/local/bin") throw Object.assign(new Error("ENOENT"), { code: "ENOENT" });
    return stat(file, ...rest);
  });
  process.env.PATH = own;
  assert.equal(await deck.start(), false); // the deck it spawned exits at once
  await settle();
  return envs.map(([name, env]) => [name, env.PATH]);
}

test("the deck, and the check of its setup, get the app's PATH with the tool folders after it", async (t) => {
  const path = "/usr/bin:/bin:/opt/me/tools:/opt/me/.local/bin:/opt/homebrew/bin";
  assert.deepEqual(await pathsGiven(t, "darwin", "/usr/bin:/bin"), [["init", path], ["serve", path], ["doctor", path]]);
});

test("on Windows the deck gets the app's PATH as it is", async (t) => {
  const path = "C:\\Windows;C:\\bin";
  assert.deepEqual(await pathsGiven(t, "win32", path), [["init", path], ["serve", path], ["doctor", path]]);
});

for (const platform of ["darwin", "win32"]) {
  test(`the deck and each deck command run in the deck's home and find the code by its path (${platform})`, async (t) => {
    const before = process.env.PYTHONPATH;
    Object.defineProperty(process, "platform", { value: platform });
    t.after(() => {
      Object.defineProperty(process, "platform", { value: "win32" });
      if (before === undefined) delete process.env.PYTHONPATH;
      else process.env.PYTHONPATH = before;
    });
    delete process.env.PYTHONPATH;
    const { home, checkout, decks: [deck], started, terminals } = windows(t, 1, { serve: (_home, child) => child.emit("exit", 1, null) });
    assert.equal(await deck.start(), false);
    await settle();
    await deck.commands["finkydeck.reinstall"]();
    const python = started.filter(({ args }) => args[1] === "deck");
    assert.deepEqual([...new Set(python.map(({ args }) => args[2]))].sort(), ["doctor", "init", "serve"]);
    const given = [...python.map(({ options }) => options), ...terminals];
    assert.equal(terminals.length, 1);
    for (const { cwd, env } of given) {
      assert.deepEqual([cwd, env.FINKYDECK_HOME, env.PYTHONPATH, env.PYTHONSAFEPATH], [home, home, checkout, "1"]);
    }
    // Your own goes beside it, for the deck to put back: an empty or relative folder there would name one in the home.
    const yours = ["", ".", "/opt/me/lib"].join(path.delimiter);
    process.env.PYTHONPATH = yours;
    await deck.configGet();
    const { env } = started[started.length - 1].options;
    assert.deepEqual([env.PYTHONPATH, env.FINKYDECK_PYTHONPATH], [checkout, yours]);
  });
}

test("Reinstall opens its terminal in a home that is not there yet, having made it", async (t) => {
  const { home, decks: [deck], terminals } = windows(t, 1, { serve: () => {} });
  fs.rmSync(home, { recursive: true });
  await deck.commands["finkydeck.reinstall"]();
  assert.deepEqual(terminals.map(({ cwd }) => cwd), [home]);
  assert.ok(fs.statSync(home).isDirectory());
});

// The folder a deck command finds its code in, as Python reads PYTHONPATH.
/** @param {any} options */
function codeOf({ cwd, env }) {
  const folders = env.PYTHONPATH.split(path.delimiter);
  assert.equal(folders.length, 1, env.PYTHONPATH);
  return path.resolve(cwd, folders[0]);
}

test("a home or a checkout whose name holds what separates the folders of a PYTHONPATH still has its code found", async (t) => {
  const named = `a${path.delimiter}b-`;
  const exits = (/** @type {string} */ _home, /** @type {EventEmitter} */ child) => child.emit("exit", 1, null);
  const bundled = windows(t, 1, { named, carried: "new\n", serve: exits });
  assert.equal(await bundled.decks[0].start(), false);
  await settle();
  const deck = bundled.started.filter(({ args }) => args[1] === "deck");
  assert.ok(deck.length);
  for (const { options } of deck) {
    assert.deepEqual([options.cwd, codeOf(options)], [bundled.home, path.join(bundled.home, "runtime", "0.6.0")]);
  }
  const checkout = windows(t, 1, { named, serve: exits });
  await checkout.decks[0].configGet();
  const { cwd, env } = checkout.started[checkout.started.length - 1].options;
  // No PYTHONPATH can name it, so Python runs in it, where -m finds the code.
  assert.deepEqual([cwd, env.FINKYDECK_HOME], [checkout.checkout, checkout.home]);
});

test("a checkout that no PYTHONPATH can name is found by Python though VS Code was given PYTHONSAFEPATH", async (t) => {
  const before = process.env.PYTHONSAFEPATH;
  t.after(() => {
    if (before === undefined) delete process.env.PYTHONSAFEPATH;
    else process.env.PYTHONSAFEPATH = before;
  });
  process.env.PYTHONSAFEPATH = "1";
  const { checkout, decks: [deck], started, terminals } = windows(t, 1, { named: `a${path.delimiter}b-`, serve: () => {} });
  fs.writeFileSync(path.join(checkout, "deck", "__main__.py"), "print('found')\n");
  await deck.configGet();
  const { options } = started[started.length - 1];
  await deck.commands["finkydeck.reinstall"]();
  const given = [options, { ...terminals[0], env: { ...process.env, ...terminals[0].env } }];
  Object.defineProperty(process, "platform", { value: SYSTEM }); // Python runs here for real
  t.after(() => Object.defineProperty(process, "platform", { value: "win32" }));
  for (const { cwd, env } of given) {
    const done = spawnSync(SYSTEM === "win32" ? "python" : "python3", ["-m", "deck"], { cwd, env, encoding: "utf8" });
    assert.deepEqual([done.stdout.trim(), done.stderr], ["found", ""]);
  }
});

// A home whose runtime/0.6.0 is an older build, and which a program holds, as Windows refuses to rename it then.
/** @param {import("node:test").TestContext} t @param {string} home */
function heldCopy(t, home) {
  const held = path.join(home, "runtime", "0.6.0");
  copyOf(held, "old\n");
  const rename = fs.renameSync;
  t.mock.method(fs, "renameSync", (/** @type {string} */ from, /** @type {string} */ to) => {
    if (from === held) throw Object.assign(new Error("EBUSY: resource busy or locked, rename"), { code: "EBUSY" });
    return rename(from, to);
  });
  return held;
}

const mainOf = (/** @type {string} */ folder) => fs.readFileSync(path.join(folder, "deck", "__main__.py"), "utf8");

/** @param {import("node:test").TestContext} t @param {Promise<any>} done */
async function ticking(t, done) {
  let over = false;
  done.finally(() => { over = true; });
  for (let wait = 0; wait < 200 && !over; wait++) {
    await settle();
    t.mock.timers.tick(100);
  }
  return done;
}

test("Start runs the rebuilt deck the extension carries from beside the old copy, while a program holds that", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  let up = false;
  const { home, decks: [deck], started } = windows(t, 1, { carried: "new\n", serve: () => { up = true; }, state: () => (up ? { deck: {} } : null) });
  const held = heldCopy(t, home);
  assert.equal(await ticking(t, deck.start()), true);
  const ran = started.filter(({ args }) => ["init", "serve"].includes(args[2]));
  assert.deepEqual(ran.map(({ args }) => args[2]), ["init", "serve"]);
  for (const { options } of ran) {
    assert.match(path.basename(codeOf(options)), /^0\.6\.0-[0-9a-f]{8}$/);
    assert.equal(mainOf(codeOf(options)), "new\n");
  }
  assert.equal(mainOf(held), "old\n");
});

for (const runs of [true, false]) {
  test(`two windows that Start at once beside a held copy run one copy, which stays (the first deck ${runs ? "runs" : "exits"})`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
    let up = false;
    const { home, notices, decks, started } = windows(t, 2, { carried: "new\n", state: () => (up ? { deck: {} } : null), serve: (_home, child) => {
      if (runs) up = true;
      else child.emit("exit", 1, null);
    } });
    heldCopy(t, home);
    assert.deepEqual(await ticking(t, Promise.all(decks.map((deck) => deck.start()))), [runs, runs]);
    const served = started.filter(({ args }) => args[2] === "serve").map(({ options }) => codeOf(options));
    assert.equal(served.length, runs ? 1 : 2);
    assert.equal(notices.includes("The deck is already running."), runs);
    assert.equal(new Set(served).size, 1);
    assert.equal(mainOf(served[0]), "new\n");
    assert.deepEqual(fs.readdirSync(path.join(home, "runtime")).sort(), ["0.6.0", path.basename(served[0]), "current", "starts"].sort());
  });
}

test("a deck that did not answer in time keeps its copy from every Start until it has ended", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  let up = false;
  const { home, notices, live, decks, started } = windows(t, 2, { carried: "new\n", serve: () => live.add(CHILD), state: () => (up ? { deck: {} } : null) });
  const served = () => started.filter(({ args }) => args[2] === "serve").length;
  assert.equal(await ticking(t, decks[0].start()), false);
  assert.ok(notices.some((notice) => /did not answer within/.test(notice) && notice.includes(`pid ${CHILD}`)), notices.join("\n"));
  const copy = path.join(home, "runtime", "0.6.0");
  fs.writeFileSync(path.join(copy, "deck", "__main__.py"), "in use\n"); // which a Start would replace
  for (const deck of decks) assert.equal(await ticking(t, deck.start()), false);
  assert.ok(notices.some((notice) => /an earlier Start.* is not over yet/.test(notice)), notices.join("\n"));
  assert.deepEqual([served(), mainOf(copy)], [1, "in use\n"]);
  up = true; // it answers after all: a Start says so at once
  assert.equal(await decks[1].start(), true);
  up = false;
  live.delete(CHILD);
  await ticking(t, decks[1].start());
  assert.deepEqual([served(), mainOf(copy)], [2, "new\n"]);
});

test("a deck that did not answer has its copy kept by its own process alone, not by a later one with its pid", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: Date.now() });
  let began = DECK.started;
  const { live, decks, started } = windows(t, 2, { carried: "new\n", serve: () => live.add(CHILD),
    powershell: async (pid) => (pid === CHILD ? JSON.stringify({ ...DECK, started: began }) : "") });
  const served = () => started.filter(({ args }) => args[2] === "serve").length;
  for (const deck of decks) assert.equal(await ticking(t, deck.start()), false);
  assert.equal(served(), 1);
  began = "2026-12-09T08:01:03.1234567Z";
  await ticking(t, decks[1].start());
  assert.equal(served(), 2);
});

for (const stays of [false, true]) {
  test(`a deck whose claim cannot be written is stopped, and its copy kept until it has ended (it ${stays ? "stays" : "ends"})`, async (t) => {
    t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
    const { home, notices, live, signals, decks, started } = windows(t, 2, { carried: "new\n", serve: () => live.add(CHILD), stays });
    const append = fs.appendFileSync;
    let refused = true;
    t.mock.method(fs, "appendFileSync", (/** @type {any[]} */ ...args) => {
      if (refused && String(args[1]).startsWith(`${CHILD}`)) throw Object.assign(new Error("EBUSY: resource busy or locked, open"), { code: "EBUSY" });
      return /** @type {Function} */ (append)(...args);
    });
    const served = () => started.filter(({ args }) => args[2] === "serve").length;
    assert.equal(await ticking(t, decks[0].start()), false);
    assert.deepEqual(signals, [[CHILD, "SIGTERM"]]);
    assert.ok(notices.some((notice) => notice.includes("could not be written") && notice.includes(path.join(home, "runtime", "starts"))), notices.join("\n"));
    refused = false;
    if (stays) {
      assert.equal(await ticking(t, decks[1].start()), false);
      assert.equal(served(), 1);
      live.delete(CHILD);
    }
    await ticking(t, decks[1].start());
    assert.equal(served(), 2);
  });
}

test("the claim outlasts the window from before the deck is started, and no deck starts when it cannot", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  let kept = "", atSpawn = "";
  const { home, notices, decks: [deck], started } = windows(t, 1, { carried: "new\n",
    serve: (_home, child) => { atSpawn = kept; child.emit("exit", 1, null); } });
  const append = fs.appendFileSync;
  let refused = false;
  t.mock.method(fs, "appendFileSync", (/** @type {any[]} */ ...args) => {
    if (refused) throw Object.assign(new Error("EBUSY: resource busy or locked, open"), { code: "EBUSY" });
    if (!String(args[1]).startsWith(`${CHILD}`)) kept = String(args[1]);
    return /** @type {Function} */ (append)(...args);
  });
  const served = () => started.filter(({ args }) => args[2] === "serve").length;
  assert.equal(await ticking(t, deck.start()), false);
  const [pid, , until] = atSpawn.split(" ").map(Number);
  assert.equal(pid, process.pid);
  assert.ok(until > Date.now(), atSpawn);
  refused = true;
  assert.equal(await ticking(t, deck.start()), false);
  assert.equal(served(), 1);
  const starts = path.join(home, "runtime", "starts");
  assert.ok(notices.some((notice) => notice.includes("could not be written") && notice.includes(starts)), notices.join("\n"));
});

test("a lookup of a deck that has ended does not make the next process with its pid the claim's", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now: Date.now() });
  /** @type {((shown: string) => void)[]} */
  const lookups = [];
  /** @type {EventEmitter[]} */
  const children = [];
  let reused = "";
  const { live, decks, started } = windows(t, 2, { carried: "new\n",
    serve: (_home, child) => { children.push(child); live.add(CHILD); },
    powershell: (pid) => (pid !== CHILD ? Promise.resolve("") : reused ? Promise.resolve(reused) : new Promise((resolve) => lookups.push(resolve))) });
  const served = () => started.filter(({ args }) => args[2] === "serve").length;
  assert.equal(await ticking(t, decks[0].start()), false);
  children[0].emit("exit", 1, null); // and another process has its pid
  reused = JSON.stringify({ ...DECK, started: new Date().toISOString() });
  lookups[0](reused);
  await settle();
  await ticking(t, decks[1].start());
  assert.equal(served(), 2);
});

test("a Start whose settings change from a checkout to the carried deck meanwhile makes no copy without the claim", async (t) => {
  const { home, checkout, configured, notices, decks: [deck], started } = windows(t, 1, { carried: "new\n", serve: (_home, child) => child.emit("exit", 1, null) });
  configured.deckDirectory = checkout;
  const done = deck.start();
  configured.deckDirectory = "";
  assert.equal(await done, false);
  assert.ok(notices.some((notice) => /nothing was changed/.test(notice)), notices.join("\n"));
  assert.ok(!fs.existsSync(path.join(home, "runtime")));
  assert.deepEqual(started.filter(({ args }) => args[1] === "deck"), []);
});

test("Start waits until the old deck's process has ended, not only until its port is free", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { live, decks: [deck], started } = windows(t, 1, { serve: (_home, child) => child.emit("exit", 1, null) });
  live.add(HUNG);
  deck.update({ deck: { pid: HUNG } }, null);
  assert.equal(await deck.stop(), true); // nothing answers at its URL any more
  const done = deck.start();
  await settle();
  t.mock.timers.tick(500);
  await settle();
  assert.deepEqual(started.filter(({ args }) => args[1] === "deck"), []);
  live.delete(HUNG);
  for (let wait = 0; wait < 3; wait++) {
    t.mock.timers.tick(500);
    await settle();
  }
  await done;
  assert.ok(started.some(({ args }) => args[2] === "serve"));
});

test("Start says so when the old deck does not end, and does not wait for another program that has its pid now", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const { live, notices, decks: [deck], started } = windows(t, 1, { serve: (_home, child) => child.emit("exit", 1, null) });
  live.add(HUNG);
  deck.update({ deck: { pid: HUNG } }, null);
  const done = deck.start();
  for (let wait = 0; wait < 35; wait++) {
    await settle();
    t.mock.timers.tick(500);
  }
  assert.equal(await done, false);
  assert.ok(notices.some((notice) => notice.includes(`pid ${HUNG}`) && /still ending/.test(notice)), notices.join("\n"));
  assert.deepEqual(started.filter(({ args }) => args[1] === "deck"), []);

  const other = windows(t, 1, { serve: (_home, child) => child.emit("exit", 1, null),
                                powershell: async () => JSON.stringify({ ...DECK, command: "C:\\Windows\\notepad.exe" }) });
  other.live.add(HUNG);
  other.decks[0].update({ deck: { pid: HUNG } }, null);
  const start = other.decks[0].start();
  await settle();
  t.mock.timers.tick(500);
  await settle();
  await start;
  assert.ok(other.started.some(({ args }) => args[2] === "serve"));
});
