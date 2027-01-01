// activate() in extension.js against a stand-in for the vscode module, which a test outside VS Code can't
// load: what a window starts depends on vscode.env.remoteName and the settings, which a real test VS Code
// can't change once the extension is active.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const Module = require("node:module");
const childProcess = require("node:child_process");
const model = require("../model");
const manifest = require("../package.json");

const EXTENSION = path.join(__dirname, "..", "extension.js");
const PYTHON = "/test/python3";
const DEFAULTS = { url: "http://127.0.0.1:8770", home: "", pollSeconds: 30, notify: false, claudeCommand: "echo",
                   startTimeoutSeconds: 15, boardPollSeconds: 60, doneShown: 5, laneDoneShown: 5, python: "", deckDirectory: "" };

// A vscode module in which every member the test doesn't give a value is a callable stand-in that notes its
// name when called and returns another stand-in. `used` lists each call by name, in order. `answer` is the
// button a warning is answered with, `opened` holds each folder opened, `bar` is the status bar entry, and
// `views` holds what draws each sidebar view.
/** @param {{ remoteName: string | undefined, settings: Record<string, any>, answer?: string }} given */
function fakeVscode({ remoteName, settings, answer = undefined }) {
  /** @type {string[]} */
  const used = [];
  /** @type {string[]} */
  const commands = [];
  /** @type {Record<string, (...args: any[]) => any>} */
  const handlers = {}; // what each command runs
  /** @type {((state: { focused: boolean }) => void)[]} */
  const windows = []; // what listens to the window's focus
  /** @type {((event: { affectsConfiguration: (section: string) => boolean }) => void)[]} */
  const configured = []; // what listens to a change of the settings
  const shown = { warning: /** @type {string[]} */ ([]), error: /** @type {string[]} */ ([]), info: /** @type {string[]} */ ([]) };
  /** @type {any[][]} */
  const opened = [];
  const bar = { text: "", command: "", show() {}, dispose() {} };
  /** @type {Record<string, any>} */
  const views = {};
  /** @type {any[]} */
  const settingsShown = []; // each view the Settings tab was sent
  /** @type {{ receive: (message: unknown) => unknown, posted: any[] }[]} */
  const panels = []; // each webview panel opened: what hears its messages, and what it was sent
  /** @type {((event: { key: string }) => void)[]} */
  const stored = []; // what listens to a change of SecretStorage
  const disposable = () => ({ dispose() {} });
  /** @type {Record<string, any>} */
  const given = {
    "env.remoteName": remoteName,
    "window.onDidChangeWindowState": (/** @type {(state: { focused: boolean }) => void} */ listener) => {
      windows.push(listener);
      return disposable();
    },
    "workspace.onDidChangeConfiguration": (/** @type {(event: any) => void} */ listener) => {
      configured.push(listener);
      return disposable();
    },
    "window.createStatusBarItem": () => {
      used.push("window.createStatusBarItem");
      return bar;
    },
    "window.registerWebviewViewProvider": (/** @type {string} */ id, /** @type {any} */ provider) => {
      views[id] = provider;
      return disposable();
    },
    "window.createWebviewPanel": () => {
      const panel = { receive: /** @type {(message: unknown) => unknown} */ (() => undefined), posted: /** @type {any[]} */ ([]) };
      panels.push(panel);
      return { onDidDispose: disposable, reveal() {}, dispose() {}, webview: {
        cspSource: "", asWebviewUri: () => "",
        onDidReceiveMessage: (/** @type {(message: unknown) => unknown} */ listener) => {
          panel.receive = listener;
          return disposable();
        },
        postMessage: (/** @type {any} */ message) => {
          panel.posted.push(message);
          settingsShown.push(message.view);
        } } };
    },
    ExtensionMode: { Production: 1, Development: 2, Test: 3 },
    StatusBarAlignment: { Left: 1, Right: 2 },
    "workspace.getConfiguration": (/** @type {string} */ section) => {
      used.push("workspace.getConfiguration");
      return { get: (/** @type {string} */ key) => (section === "finkydeck" ? settings[key] : undefined), update: async () => {} };
    },
    "commands.registerCommand": (/** @type {string} */ name, /** @type {(...args: any[]) => any} */ handler) => {
      used.push("commands.registerCommand");
      commands.push(name);
      handlers[name] = handler;
      return disposable();
    },
    "window.withProgress": async (/** @type {unknown} */ _options, /** @type {() => unknown} */ task) => task(),
    "window.showWarningMessage": async (/** @type {string} */ message) => {
      used.push("window.showWarningMessage");
      shown.warning.push(message);
      return answer;
    },
    "window.showInformationMessage": async (/** @type {string} */ message) => {
      used.push("window.showInformationMessage");
      shown.info.push(message);
      return undefined;
    },
    "Uri.file": (/** @type {string} */ file) => ({ scheme: "file", file }),
    "commands.executeCommand": async (/** @type {string} */ name, /** @type {any[]} */ ...args) => {
      used.push("commands.executeCommand");
      if (name === "vscode.openFolder") opened.push(args);
      return handlers[name] ? handlers[name](...args) : undefined;
    },
    "window.showErrorMessage": async (/** @type {string} */ message) => {
      used.push("window.showErrorMessage");
      shown.error.push(message);
      return undefined;
    },
  };
  /** @param {string} name @returns {any} */
  function stand(name) {
    return new Proxy(function () {}, {
      get(_target, key) {
        if (typeof key === "symbol" || key === "then") return undefined;  // not a promise, not iterable
        const member = name ? `${name}.${key}` : key;
        return member in given ? given[member] : stand(member);
      },
      apply() {
        used.push(name);
        return stand(`${name}()`);
      },
      construct() {
        used.push(`new ${name}`);
        return stand(`new ${name}`);
      },
    });
  }
  return { vscode: stand(""), used, commands, shown, handlers, opened, windows, configured, bar, views, settingsShown, panels, stored };
}

// activate() on a fresh copy of the extension's modules, with `vscode` the fake and no network. Returns
// what it answered, and stops whatever it started. With `deck`, a deck that answers takes each path asked of it.
// With `secret`, the window's token is read from SecretStorage through it, and `sent` holds what each request carried.
/** @param {ReturnType<typeof fakeVscode>} fake @param {import("node:test").TestContext} t @param {string} [platform] @param {(route: string, request?: any) => Response} [deck] @param {(key: string) => Promise<string | undefined>} [secret] */
async function activate(fake, t, platform = "darwin", deck = undefined, secret = undefined) {
  const home = fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-activate-"));
  t.after(() => fs.rmSync(home, { recursive: true, force: true }));
  /** @type {string[]} */
  const fetched = [];
  /** @type {{ url: string, bearer: string | undefined }[]} */
  const sent = [];
  const restore = { load: /** @type {any} */ (Module)._load, fetch: globalThis.fetch, platform: process.env.FINKYDECK_TEST_PLATFORM,
                    home: process.env.FINKYDECK_HOME, token: process.env.FINKYDECK_TEST_TOKEN };
  /** @type {string[]} */
  const ran = [];
  // No process starts: a stopped deck makes the extension run `deck doctor`, which would reach GitHub.
  const refuse = (/** @type {string} */ file, /** @type {any} */ args) => {
    ran.push([file, ...(Array.isArray(args) ? args : [])].join(" "));
    return Object.assign(new Error(`${file} is not run in this test`), { code: "ENOENT" });
  };
  const processes = {
    ...childProcess,
    execFile: (/** @type {string} */ file, /** @type {any} */ args, /** @type {any[]} */ ...rest) => {
      const done = [args, ...rest].find((item) => typeof item === "function");
      if (file === PYTHON) { // a Python that is there, for the test that has the deck's doctor run
        ran.push([file, ...args].join(" "));
        process.nextTick(done, null, { stdout: args[0] === "-c" ? `3 12\n${PYTHON}\n` : JSON.stringify({ ok: true, checks: [] }), stderr: "" });
        return;
      }
      const error = refuse(file, args);
      if (done) process.nextTick(done, error);
    },
    spawn: (/** @type {string} */ file, /** @type {any} */ args) => { throw refuse(file, args); },
  };
  /** @type {any} */ (Module)._load = function (/** @type {string} */ request, /** @type {any[]} */ ...rest) {
    if (request === "vscode") return fake.vscode;
    if (request === "child_process" || request === "node:child_process") return processes;
    return restore.load.call(this, request, ...rest);
  };
  globalThis.fetch = /** @type {any} */ (async (/** @type {any} */ url, /** @type {any} */ init) => {
    fetched.push(String(url));
    sent.push({ url: String(url), bearer: init && init.headers && init.headers.Authorization });
    if (deck) return deck(new URL(String(url)).pathname, init);
    // As a stopped deck answers: nothing else follows, no pairing either.
    throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
  });
  // On that platform whatever runs the test: a test run alone reads FINKYDECK_TEST_PLATFORM.
  process.env.FINKYDECK_TEST_PLATFORM = platform;
  process.env.FINKYDECK_HOME = home;
  if (deck && !secret) process.env.FINKYDECK_TEST_TOKEN = "t".repeat(43);
  else delete process.env.FINKYDECK_TEST_TOKEN;
  // Each activation loads extension.js and its modules again, so none keeps state from an earlier one.
  const own = (/** @type {string} */ file) => path.dirname(file) === path.dirname(EXTENSION);
  for (const file of Object.keys(require.cache)) if (own(file)) delete require.cache[file];
  const context = {
    subscriptions: /** @type {{ dispose(): any }[]} */ ([]),
    extensionMode: 3,
    extension: { packageJSON: { version: "0.3.0" } },
    extensionPath: path.dirname(EXTENSION),
    extensionUri: { fsPath: path.dirname(EXTENSION) },
    globalStorageUri: { fsPath: path.join(home, "storage") },
    secrets: { get: secret || (async () => undefined), store: async () => {}, delete: async () => {}, onDidChange: (/** @type {(event: { key: string }) => void} */ listener) => {
      fake.stored.push(listener);
      return { dispose() {} };
    } },
    globalState: { get: (/** @type {string} */ _key, /** @type {any} */ fallback) => fallback, update: async () => {}, keys: () => [] },
    workspaceState: { get: () => undefined, update: async () => {}, keys: () => [] },
  };
  t.after(() => {
    for (const item of context.subscriptions) item.dispose();
    /** @type {any} */ (Module)._load = restore.load;
    globalThis.fetch = restore.fetch;
    for (const [key, value] of Object.entries({ FINKYDECK_TEST_PLATFORM: restore.platform, FINKYDECK_HOME: restore.home, FINKYDECK_TEST_TOKEN: restore.token })) {
      if (value === undefined) delete process.env[key];
      else process.env[key] = value;
    }
  });
  const answer = require(EXTENSION).activate(context);
  await new Promise((resolve) => setTimeout(resolve, 100));  // the first read and the event stream's first try
  return { answer, fetched, sent, ran, context };
}

test("in a remote window on macOS, activation says so once and starts no deck, sign-in or poll", async (t) => {
  const fake = fakeVscode({ remoteName: "ssh-remote", settings: DEFAULTS });
  const { answer, fetched, ran, context } = await activate(fake, t);
  assert.deepEqual(answer, { unsupported: model.REMOTE_WINDOW });
  assert.deepEqual(fake.shown.warning, [model.REMOTE_WINDOW]);
  // Only the command that says it again: no settings read, no status bar, sidebar, board or poll.
  assert.deepEqual(fake.commands, ["finkydeck.start"]);
  assert.deepEqual(fake.used, ["commands.registerCommand", "window.showWarningMessage"]);
  assert.equal(context.subscriptions.length, 1);
  assert.deepEqual(fetched, []);
  assert.deepEqual(ran, []);
});

test("in a local window on macOS, activation starts the deck's commands, which the remote one skipped", async (t) => {
  const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS });
  const { answer, fetched } = await activate(fake, t);
  assert.equal(answer.unsupported, undefined);
  assert.ok(fake.commands.includes("finkydeck.refresh") && fake.commands.includes("finkydeck.start"), fake.commands.join(" "));
  assert.ok(fake.used.includes("window.createStatusBarItem"));
  assert.deepEqual(fake.shown.warning, []);
  assert.ok(fetched.every((url) => url.startsWith("http://127.0.0.1:8770/")), fetched.join("\n"));
});

test("the deck's signin event, Setup's refresh and the way back from GitHub each check the App's access again", async (t) => {
  const encoder = new TextEncoder();
  let stream = /** @type {any} */ (null);
  const state = { tasks: [], projects: [], runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
  const access = { signed_in: true, expired: false, error: "", install: "https://github.com/apps/acme-finkydeck/installations/new",
                   projects: [{ project: "widgets", repo: "me/widgets", owner: "me", account: "User", problem: "not_installed", url: "" }] };
  /** @type {Record<string, any>} */
  const answers = { "/api/state": state, "/api/boards": { boards: [], problems: [] }, "/api/signin/access": access,
                    "/api/signin": { signed_in: true, app: true, expires: null, refresh_expires: null, pending: null, error: "" } };
  const fake = fakeVscode({ remoteName: undefined, settings: { ...DEFAULTS, python: PYTHON, deckDirectory: path.join(__dirname, "..", "..") } });
  const { answer, fetched, ran } = await activate(fake, t, "darwin", (route) => (route === "/api/events"
    ? new Response(new ReadableStream({ start(controller) { stream = controller; } }), { headers: { "content-type": "text/event-stream" } })
    : Response.json(answers[route] || {})));
  const checks = () => fetched.filter((url) => url.endsWith("/api/signin/access")).length;
  const settled = () => new Promise((resolve) => setTimeout(resolve, 400)); // past the stream's debounce
  await settled(); // the stream's first catch-up
  const steps = {
    event: () => stream.enqueue(encoder.encode("event: signin\ndata: 1\n\n")),
    refresh: () => answer.sidebarMessage({ command: "doctor" }),
    focus: async () => {
      await answer.sidebarMessage({ command: "githubOpen", id: answer.githubRows()[0].id });
      for (const focused of [false, true]) for (const listener of fake.windows) listener({ focused });
    },
  };
  for (const [name, step] of Object.entries(steps)) {
    const before = checks();
    await step();
    await settled();
    assert.equal(checks(), before + 1, name);
  }
  // Setup's refresh runs doctor too, which leaves the App's access to the one check above.
  assert.deepEqual(ran.filter((line) => line.includes(" doctor ")), [`${PYTHON} -m deck doctor --json --no-access`]);
  stream.close();
});

for (const [command, answer] of /** @type {const} */ ([["stop", undefined], ["stop", "Stop anyway"], ["restart", undefined], ["restart", "Stop anyway"]])) {
  test(`${command} from the sidebar asks before it cuts a busy deck's run short, and ${answer ? "goes on once confirmed" : "leaves it on Cancel"}`, async (t) => {
    const busy = [{ id: 7, state: "testing" }];
    const state = { tasks: [], projects: [], runner: { slots: 1, in_use: 1, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
    /** @type {any[]} */
    const shutdowns = [];
    let stopped = false;
    const fake = fakeVscode({ remoteName: undefined, settings: { ...DEFAULTS, python: PYTHON, deckDirectory: path.join(__dirname, "..", "..") }, answer });
    const { answer: extension } = await activate(fake, t, "darwin", (route, request) => {
      if (stopped) throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
      if (route !== "/api/shutdown") return Response.json(route === "/api/state" ? state : {});
      const sent = JSON.parse(request.body);
      shutdowns.push(sent);
      if (!sent.force) return Response.json({ busy }, { status: 409 });
      stopped = true;
      return Response.json({ managed: false });
    });
    await extension.sidebarMessage({ command });
    assert.deepEqual(fake.shown.warning, [model.stopWarning(busy)]);
    assert.deepEqual(shutdowns, answer ? [{}, { force: true }] : [{}]);
    // The test runs no process, so the Start half of a Restart gets as far as saying it could not.
    assert.equal(fake.shown.error.some((said) => said.startsWith("The deck did not start")), command === "restart" && Boolean(answer),
                 "only a confirmed Restart goes on to Start");
  });
}

// Pauses a deck whose 503 answer fails to be read with `thrown`, and gives what was shown as errors.
/** @param {import("node:test").TestContext} t @param {unknown} thrown */
async function pauseUnread(t, thrown) {
  const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS });
  await activate(fake, t, "darwin", (route) => (route === "/api/pause"
    ? /** @type {Response} */ (/** @type {unknown} */ ({ ok: false, status: 503, json: () => Promise.reject(thrown) }))
    : Response.json({}, { status: 404 })));
  await fake.handlers["finkydeck.pause"]();
  return fake.shown.error;
}

const FETCH = globalThis.fetch;

// One test each: an activation's mocks are undone when its test ends, so two in one test would not unwind.
for (const thrown of [undefined, null, "not JSON"]) {
  test(`an answer whose body cannot be read counts as empty when the reading threw ${JSON.stringify(thrown)}`, async (t) => {
    const shown = await pauseUnread(t, thrown);
    assert.ok(shown.includes("Deck: The deck answered 503"), shown.join("\n"));
  });
}

test("the activations before this one left fetch as they found it", () => assert.equal(globalThis.fetch, FETCH));

test("an answer whose body came too late is a timeout, also when its cause is a refused connection", async (t) => {
  const late = Object.assign(new Error("The body came too late"), { name: "TimeoutError", cause: { code: "ECONNREFUSED" } });
  const shown = await pauseUnread(t, late);
  assert.ok(shown.includes("Deck: The body came too late"), shown.join("\n"));
});

const POLL = manifest.contributes.configuration.properties["finkydeck.pollSeconds"].default;
const POLLS = /** @type {const} */ ([[undefined, POLL], ["often", POLL], ["40", POLL], [null, POLL], [{ toString: null }, POLL], [1, 5], [40, 40]]);
for (const [pollSeconds, seconds] of POLLS) {
  test(`a finkydeck.pollSeconds of ${JSON.stringify(pollSeconds)} reads the deck every ${seconds} seconds`, async (t) => {
    const every = t.mock.method(globalThis, "setInterval");
    await activate(fakeVscode({ remoteName: undefined, settings: { ...DEFAULTS, pollSeconds } }), t);
    const waits = every.mock.calls.map((call) => call.arguments[1]);
    assert.ok(waits.length > 0, "the poll is scheduled");
    assert.deepEqual([...new Set(waits)], [seconds * 1000]);
  });
}

for (const changed of /** @type {const} */ ([["home", "url"], ["url"], ["home"]])) {
  test(`when finkydeck.${changed.join(" and ")} changes while the token is read, no deck gets another one's token`, async (t) => {
    const tokens = { "/decks/one": "1".repeat(43), "/decks/two": "2".repeat(43) };
    const urls = { "/decks/one": "http://127.0.0.1:8770", "/decks/two": "http://127.0.0.1:8771" };
    const settings = { ...DEFAULTS, home: "/decks/one" };
    let reads = 0;
    const secret = async (/** @type {string} */ key) => {
      if (!reads++) { // the settings change before SecretStorage answers the window's first read
        if (changed.some((name) => name === "home")) settings.home = "/decks/two";
        if (changed.some((name) => name === "url")) settings.url = urls["/decks/two"];
      }
      const home = key.endsWith("/decks/two") ? "/decks/two" : "/decks/one";
      return JSON.stringify({ token: tokens[home], label: "vscode-default" });
    };
    const state = { tasks: [], projects: [], runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
    const fake = fakeVscode({ remoteName: undefined, settings });
    const { sent } = await activate(fake, t, "darwin", (route) => Response.json(route === "/api/state" ? state : {}), secret);
    assert.deepEqual([...sent], [], "the read under way when the settings changed sends nothing");
    await fake.handlers["finkydeck.refresh"]();
    const home = settings.home === "/decks/two" ? "/decks/two" : "/decks/one";
    assert.ok(sent.length, "the next read goes to the deck the settings name");
    for (const request of sent) {
      assert.ok(request.url.startsWith(`${settings.url}/`), request.url);
      assert.equal(request.bearer, `Bearer ${tokens[home]}`);
    }
  });
}

for (const changed of /** @type {const} */ (["url", "home"])) {
  test(`an action waiting for the token is not sent when finkydeck.${changed} changes and changes back`, async (t) => {
    const stored = JSON.stringify({ token: "1".repeat(43), label: "vscode-default" });
    const settings = { ...DEFAULTS, home: "/decks/one" };
    /** @type {((value: string) => void)[] | null} */
    let held = null; // the reads of SecretStorage it has yet to answer
    const secret = async () => held
      ? /** @type {Promise<string>} */ (new Promise((resolve) => /** @type {((value: string) => void)[]} */ (held).push(resolve)))
      : stored;
    const state = { tasks: [], projects: [], runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
    const fake = fakeVscode({ remoteName: undefined, settings, answer: "Accept" });
    /** @type {string[]} */
    const posted = [];
    await activate(fake, t, "darwin", (route, request) => {
      if (request && request.method === "POST") posted.push(route);
      return Response.json(route === "/api/state" ? state : {});
    }, secret);
    held = [];
    // Another window stored a sign-in, so this one reads SecretStorage again for what it sends next.
    for (const listener of fake.stored) listener({ key: "finkydeck.token:/decks/one" });
    await new Promise((resolve) => setTimeout(resolve, 20));
    const others = held.length;
    const accepting = fake.handlers["finkydeck.accept"]({ id: 7, branch: "deck/7", actions: ["accept"] });
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(held.length, others + 1, "the action is waiting for the token");
    const waiting = held;
    held = null;
    const before = settings[changed];
    for (const value of [changed === "url" ? "http://127.0.0.1:8771" : "/decks/two", before]) {
      settings[changed] = value;
      for (const listener of fake.configured) listener({ affectsConfiguration: (section) => `finkydeck.${changed}`.startsWith(section) });
    }
    for (const resolve of waiting) resolve(stored);
    await accepting;
    assert.deepEqual(posted, []);
    assert.deepEqual(fake.shown.error, ["Deck #7: The deck settings changed while the sign-in was read, so nothing was sent"]);
  });
}

test("a New task form that loads when the deck has gone says so, and still shows what was to be filled in", async (t) => {
  const state = { tasks: [], projects: [{ name: "app", path: "/src/app", workflows: {} }],
                  runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
  let stopped = false;
  const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS });
  await activate(fake, t, "darwin", (route) => {
    if (stopped) throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
    return Response.json(route === "/api/state" ? state : {});
  });
  await fake.handlers["finkydeck.newTask"]({ prompt: "Fix it" });
  const form = fake.panels[fake.panels.length - 1];
  stopped = true;
  await fake.handlers["finkydeck.refresh"]();
  fake.shown.error.length = 0;
  await form.receive({ command: "ready" });
  assert.deepEqual(fake.shown.error, ["The deck is not running, so nothing can be queued."]);
  assert.deepEqual(form.posted, [{ command: "init", projects: [], prefill: { prompt: "Fix it" }, sending: false }]);
});

test("ticks of proposals reach the deck one at a time, in order, and the page is drawn again once the last one is kept", async (t) => {
  const row = { id: 7, title: "Look", project: "fund", kind_label: "Research", status: "Ready", state: "ready", tone: "good", needs_you: true, actions: [], updated: 1 };
  const state = { tasks: [row], projects: [], runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
  const items = [{ title: "A", ticked: true }, { title: "B", ticked: true }];
  const detail = { ...row, proposals: { round: 1, problem: "", items } };
  /** @type {any[]} */
  const kept = [];
  let open = 0;
  const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS });
  const { answer } = await activate(fake, t, "darwin", /** @type {any} */ (async (/** @type {string} */ route, /** @type {any} */ request) => {
    if (route !== "/api/task/7/proposals") return Response.json(structuredClone(route === "/api/state" ? state : route === "/api/task/7" ? detail : {}));
    assert.equal(++open, 1, "one at a time");
    await new Promise((resolve) => setTimeout(resolve, 10));
    open -= 1;
    const sent = JSON.parse(request.body);
    kept.push(sent);
    if (sent.index === 1) return Response.json({ error: "No such proposal" }, { status: 409 });
    items[sent.index].ticked = sent.ticked;
    return Response.json({});
  }));
  await answer.sidebarMessage({ command: "openTask", id: 7 });
  const page = fake.panels[fake.panels.length - 1];
  await page.receive({ command: "ready" });
  const { render } = page.posted.at(-1);
  page.posted.length = 0;
  const tick = (/** @type {number} */ index, /** @type {boolean} */ ticked) => answer.pageMessage(7, { command: "proposal", round: 1, index, ticked, render });
  await Promise.all([tick(1, false), tick(0, false), tick(0, true), tick(0, false)]);
  assert.deepEqual(kept.map((sent) => [sent.round, sent.index, sent.ticked]), [[1, 1, false], [1, 0, false], [1, 0, true], [1, 0, false]]);
  assert.deepEqual(page.posted.map((message) => message.command), ["render", "problem"]);
  assert.deepEqual(page.posted[0].page.task.proposals.items.map((/** @type {any} */ item) => item.ticked), [false, true]);
  assert.match(page.posted[1].text, /No such proposal/);
});

// The task page of a research task whose list has two ticked proposals; `route` answers all but /api/state.
/** @param {import("node:test").TestContext} t @param {(route: string, request: any, items: any[], detail: () => Response) => Promise<any>} route */
async function proposalsPage(t, route) {
  const row = { id: 7, title: "Look", project: "fund", kind_label: "Research", status: "Ready", state: "ready", tone: "good", needs_you: true, actions: [], updated: 1 };
  const state = { tasks: [row], projects: [], runner: { slots: 1, in_use: 0, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
  const items = [{ title: "A", ticked: true }, { title: "B", ticked: true }];
  const settings = { ...DEFAULTS };
  const fake = fakeVscode({ remoteName: undefined, settings });
  const detail = () => Response.json(structuredClone({ ...row, proposals: { round: 1, problem: "", items } }));
  const { answer } = await activate(fake, t, "darwin", /** @type {any} */ (async (/** @type {string} */ path, /** @type {any} */ request) => {
    if (path === "/api/state") return Response.json(state);
    if (!path.startsWith("/api/task/7")) return Response.json({});
    return route(path, request, items, detail);
  }));
  await answer.sidebarMessage({ command: "openTask", id: 7 });
  const page = fake.panels[fake.panels.length - 1];
  await page.receive({ command: "ready" });
  const { render } = page.posted.at(-1);
  page.posted.length = 0;
  const tick = (/** @type {number} */ index) => answer.pageMessage(7, { command: "proposal", round: 1, index, ticked: false, render });
  const reopen = () => answer.sidebarMessage({ command: "openTask", id: 7 }); // an open page is read again
  return { fake, settings, page, tick, reopen };
}
const pause = () => new Promise((resolve) => setTimeout(resolve, 20));

test("ticks still queued when the deck settings change are not sent to the other deck", async (t) => {
  /** @type {any[]} */
  const kept = [];
  let release = () => {};
  const held = new Promise((resolve) => { release = () => resolve(undefined); });
  const look = await proposalsPage(t, async (path, request, items, detail) => {
    if (path !== "/api/task/7/proposals") return detail();
    kept.push(JSON.parse(request.body).index);
    await held;
    return Response.json({});
  });
  const ticks = [look.tick(0), look.tick(1)];
  await pause();
  look.settings.url = "http://127.0.0.1:8771";
  for (const listener of look.fake.configured) listener({ affectsConfiguration: (section) => "finkydeck.url".startsWith(section) });
  release();
  await Promise.all(ticks);
  assert.deepEqual(kept, [0]);
  assert.match(look.page.posted.find((message) => message.command === "problem").text, /settings changed/);
});

test("a tick made on the page of one deck does not change the task another deck has under that number", async (t) => {
  /** @type {any[]} */
  const kept = [];
  const look = await proposalsPage(t, async (path, request, items, detail) => {
    if (path !== "/api/task/7/proposals") return detail();
    kept.push(JSON.parse(request.body).index);
    return Response.json({});
  });
  look.settings.url = "http://127.0.0.1:8771";
  for (const listener of look.fake.configured) listener({ affectsConfiguration: (section) => "finkydeck.url".startsWith(section) });
  await pause(); // the sidebar has the other deck's tasks
  await look.reopen(); // the other deck's task is read, and its render has not reached the webview yet
  await pause();
  assert.equal(look.page.posted.at(-1).command, "render");
  await look.tick(0); // from the render of the first deck
  assert.deepEqual(kept, []);
});

test("a read of the task begun before a tick does not draw over the read made after it", async (t) => {
  let slow = false;
  let release = () => {};
  const look = await proposalsPage(t, async (path, request, items, detail) => {
    if (path === "/api/task/7/proposals") {
      items[JSON.parse(request.body).index].ticked = false;
      return Response.json({});
    }
    const answered = detail(); // what the deck held when it was asked
    if (slow) {
      slow = false;
      await new Promise((resolve) => { release = () => resolve(undefined); });
    }
    return answered;
  });
  slow = true;
  await look.reopen();
  await pause();
  await look.tick(0);
  release();
  await pause();
  const drawn = look.page.posted.filter((message) => message.command === "render").at(-1);
  assert.deepEqual(drawn.page.task.proposals.items.map((/** @type {any} */ item) => item.ticked), [false, true]);
});

for (const url of [null, 8770, ["http://127.0.0.1:8770"], { host: "127.0.0.1" }]) {
  test(`a finkydeck.url of ${JSON.stringify(url)} still activates, says once that it is refused, and sends nothing`, async (t) => {
    const fake = fakeVscode({ remoteName: undefined, settings: { ...DEFAULTS, url } });
    const { answer, fetched, ran } = await activate(fake, t);
    assert.equal(answer.unsupported, undefined);
    assert.ok(fake.commands.includes("finkydeck.refresh"));
    assert.deepEqual(ran, []);
    assert.deepEqual(fake.shown.error, [model.URL_REFUSED]);
    assert.deepEqual(fetched, []);
  });
}

// A deck whose reads of the state go as `reads.now` says, and what the sidebar was last sent.
/** @param {import("node:test").TestContext} t @param {"answers" | "late" | "refused" | "held"} now */
async function deckRead(t, now) {
  // A "held" read stays pending: `held` has what answers or times out each one.
  const reads = { now, count: 0, held: /** @type {((outcome: "answers" | "late") => void)[]} */ ([]) };
  const task = { id: 7, title: "Fix the login", project: "fund", kind_label: "Development", status: "Ready", state: "ready", tone: "good",
                 needs_you: true, actions: ["accept"], updated: 1 };
  const state = { tasks: [task], projects: [], runner: { slots: 3, in_use: 1, limits: {}, windows: [] }, deck: { version: "0.3.0", started: 1, pid: 1 } };
  const settings = { ...DEFAULTS };
  const fake = fakeVscode({ remoteName: undefined, settings });
  /** @type {any[]} */
  const sent = [];
  await activate(fake, t, "darwin", (route) => {
    if (reads.now === "refused") throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
    if (route !== "/api/state") return Response.json({}, { status: 404 });
    reads.count += 1;
    const late = () => new DOMException("The operation was aborted due to timeout", "TimeoutError");
    if (reads.now === "late") throw late();
    if (reads.now === "held") {
      return /** @type {any} */ (new Promise((resolve, reject) => reads.held.push((outcome) =>
        (outcome === "late" ? reject(late()) : resolve(Response.json(state))))));
    }
    return Response.json(state);
  });
  const nothing = () => ({ dispose() {} });
  /** @type {(message: any) => void} */
  let hear = () => {};
  fake.views["finkydeck.home"].resolveWebviewView({ onDidChangeVisibility: nothing, onDidDispose: nothing, webview: {
    cspSource: "", asWebviewUri: () => "", onDidReceiveMessage: (/** @type {any} */ heard) => { hear = heard; },
    postMessage: (/** @type {any} */ message) => sent.push(message.model) } });
  hear({ command: "ready" });
  // A setting changed as VS Code tells it.
  const set = (/** @type {"url" | "home"} */ key, /** @type {string} */ value) => {
    settings[key] = value;
    const changed = `finkydeck.${key}`;
    for (const listener of fake.configured) listener({ affectsConfiguration: (section) => changed === section || changed.startsWith(`${section}.`) });
  };
  return { fake, reads, set, shown: () => sent[sent.length - 1], refresh: () => fake.handlers["finkydeck.refresh"]() };
}

const listed = (/** @type {any} */ shown) => shown.sections.flatMap((/** @type {any} */ section) => section.tasks.map((/** @type {any} */ one) => one.id));

test("a state read that times out keeps the tasks, says the deck is slow, and is asked again by itself", async (t) => {
  const { fake, reads, shown, refresh } = await deckRead(t, "answers");
  assert.deepEqual([shown().deck.status, shown().deck.slow, listed(shown())], ["running", false, [7]]);
  reads.now = "late";
  await refresh();
  assert.deepEqual([shown().deck.status, shown().deck.slow, listed(shown())], ["running", true, [7]]);
  assert.match(fake.bar.text, /^\$\(watch\) Deck slow/);
  assert.notEqual(fake.bar.command, "finkydeck.start");
  const { count } = reads;
  reads.now = "answers"; // nobody presses Refresh, and the poll is 30 seconds away
  for (const end = Date.now() + 5000; shown().deck.slow && Date.now() < end;) await new Promise((resolve) => setTimeout(resolve, 20));
  assert.deepEqual([shown().deck.slow, reads.count > count, fake.bar.text], [false, true, "$(layers) Deck 1/3  $(bell) 1"]);
});

test("a refused connection still shows a stopped deck, right after a slow one too", async (t) => {
  const { fake, reads, shown, refresh } = await deckRead(t, "answers");
  for (const now of /** @type {const} */ (["late", "refused"])) {
    reads.now = now;
    await refresh();
  }
  assert.deepEqual([shown().deck.status, listed(shown())], ["stopped", []]);
  assert.deepEqual([fake.bar.text, fake.bar.command], ["$(debug-start) Deck stopped", "finkydeck.start"]);
});

test("a deck that has never answered in time is slow, not stopped, and another deck's tasks are not kept for it", async (t) => {
  const { fake, reads, set, shown, refresh } = await deckRead(t, "late");
  assert.deepEqual([shown().deck.status, listed(shown())], ["slow", []]);
  assert.notEqual(fake.bar.command, "finkydeck.start");
  reads.now = "answers";
  await refresh();
  assert.deepEqual(listed(shown()), [7]);
  reads.now = "late";
  set("url", "http://127.0.0.1:8771");
  await refresh();
  assert.deepEqual([shown().deck.status, listed(shown())], ["slow", []]);
});

for (const [key, value] of /** @type {const} */ ([["url", "http://127.0.0.1:8771"], ["home", "/test/other-home"]])) {
  for (const outcome of /** @type {const} */ (["late", "answers"])) {
    test(`a new finkydeck.${key} drops the tasks at once, and a pending read of the old deck that then ${outcome === "late" ? "times out" : "answers"} is not shown`, async (t) => {
      const { fake, reads, set, shown, refresh } = await deckRead(t, "answers");
      const until = async (/** @type {() => boolean} */ done) => {
        for (const end = Date.now() + 5000; !done() && Date.now() < end;) await new Promise((resolve) => setTimeout(resolve, 5));
      };
      reads.now = "held";
      const pending = refresh();
      await until(() => reads.held.length === 1);
      set(key, value);
      assert.deepEqual([listed(shown()), shown().deck.status, fake.bar.command], [[], "reading", "finkydeck.home.focus"]);
      reads.held[0](outcome);
      await until(() => reads.held.length === 2); // the new deck's read, which has not answered yet
      assert.deepEqual([listed(shown()), shown().deck.status], [[], "reading"]);
      reads.held[1]("answers");
      await pending;
      // The window is not paired with another deck home, so that deck's state is not read with the last one's token.
      assert.deepEqual([listed(shown()), shown().deck.status], key === "url" ? [[7], "running"] : [[], "unanswering"]);
    });
  }
}

test("a read still pending when the window has moved to another deck and back is not shown", async (t) => {
  const { reads, set, shown, refresh } = await deckRead(t, "answers");
  const until = async (/** @type {() => boolean} */ done) => {
    for (const end = Date.now() + 5000; !done() && Date.now() < end;) await new Promise((resolve) => setTimeout(resolve, 5));
  };
  reads.now = "held";
  const pending = refresh();
  await until(() => reads.held.length === 1);
  set("url", "http://127.0.0.1:8771");
  set("url", DEFAULTS.url);
  reads.held[0]("answers");
  await until(() => reads.held.length === 2);
  assert.deepEqual([reads.held.length, listed(shown()), shown().deck.status], [2, [], "reading"]);
  reads.held[1]("answers");
  await pending;
  assert.deepEqual(listed(shown()), [7]);
});

test("the Settings tab no longer says a deck runs once the window moves to one that does not answer", async (t) => {
  const { fake, reads, set, refresh } = await deckRead(t, "answers");
  fake.handlers["finkydeck.openSettings"]();
  await refresh();
  reads.now = "late";
  set("url", "http://127.0.0.1:8771");
  await refresh();
  assert.equal(fake.settingsShown.at(-1).running, false);
});

const OPEN = "Open in new window";

for (const [platform, worktree] of [["win32", "C:\\Users\\a\\proj\\.worktrees\\deck-1"], ["darwin", "/Users/a/proj/.worktrees/deck-1"]]) {
  test(`on ${platform} a task's worktree opens in a new window, once the warning is accepted`, async (t) => {
    const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS, answer: OPEN });
    await activate(fake, t, platform);
    await fake.handlers["finkydeck.openWorktree"]({ id: 1, worktree });
    await new Promise(setImmediate);
    assert.equal(fake.shown.warning.length, 1);
    assert.ok(fake.shown.warning[0].includes(worktree) && fake.shown.warning[0].includes("Restricted Mode"), fake.shown.warning[0]);
    assert.deepEqual(fake.opened, [[{ scheme: "file", file: worktree }, { forceNewWindow: true }]]);
  });

  test(`on ${platform} a worktree stays closed when the warning is dismissed`, async (t) => {
    const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS });
    await activate(fake, t, platform);
    await fake.handlers["finkydeck.openWorktree"]({ id: 1, worktree });
    await new Promise(setImmediate);
    assert.equal(fake.shown.warning.length, 1);
    assert.deepEqual(fake.opened, []);
  });
}

for (const [platform, worktree] of [["win32", "\\\\server\\share\\x"], ["win32", "proj\\deck-1"], ["win32", "/proj/deck-1"], ["darwin", "proj/deck-1"]]) {
  test(`on ${platform} a worktree at ${worktree} is not offered to open`, async (t) => {
    const fake = fakeVscode({ remoteName: undefined, settings: DEFAULTS, answer: OPEN });
    await activate(fake, t, platform);
    await fake.handlers["finkydeck.openWorktree"]({ id: 1, worktree });
    await new Promise(setImmediate);
    assert.deepEqual(fake.shown.info, ["That task has no worktree on this computer."]);
    assert.deepEqual([fake.shown.warning, fake.opened], [[], []]);
  });
}
