// FinkyDeck in VS Code: the deck, its tasks and the usage limits in one sidebar, a GitHub Project as a
// board in an editor tab, the deck's config.toml as a Settings tab, a status bar entry, a notice when a task needs you, a page per task with its
// diffs, and Attach, the session's own command in a VS Code terminal. The deck itself keeps running on its own
// (python3 -m deck serve); this only reads its JSON interface and asks it to act. It hears what changed from the
// deck's event stream (live.js), and polls only while that is down.
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const vscode = require("vscode");
const model = require("./model");
const daemon = require("./daemon");
const form = require("./form");
const changesView = require("./changes");
const panel = require("./panel");
const live = require("./live");
const sidebar = require("./sidebar");
const boards = require("./board");
const settingsTab = require("./settings");
const signin = require("./signin");
const githubSignIn = require("./github");

const SEEN = "finkydeck.announced";
const ACTIONS = model.COMMAND_ACTIONS;

const SLOW_RETRY = 1000; // ms after a read of the state that timed out, before the next one
const POLL_SECONDS = 15; // finkydeck.pollSeconds' default, for a value that is no number
const LIVE_POLL_SECONDS = 60; // while the stream is up, a slow read anyway: uptime, and a safety net
/** @type {ReturnType<typeof signin.create>} */
let signIn; // the window's sign-in (signin.js), set up in activate before anything reads it
let ready = Promise.resolve(); // until the integration tests' token is stored, no call signs in
let refusedUrl = /** @type {unknown} */ (undefined); // the finkydeck.url last refused, so its notice shows once
let deckChanges = 0; // goes up when finkydeck.url or finkydeck.home changes

function settings() {
  const cfg = vscode.workspace.getConfiguration("finkydeck");
  const home = cfg.get("home") || process.env.FINKYDECK_HOME || path.join(os.homedir(), ".finkydeck");
  // settings.json can hold any JSON value here. This copy is only for messages and the port; every request
  // checks the setting itself through deckUrl(), which refuses whatever is not a loopback URL.
  const url = cfg.get("url");
  const poll = cfg.get("pollSeconds"); // not converted first: null would read as 0, and some objects cannot be
  return { url: typeof url === "string" ? url.replace(/\/+$/, "") : "", home: home.replace(/^~(?=$|\/)/, os.homedir()),
           poll: Math.max(5, typeof poll === "number" && Number.isFinite(poll) ? poll : POLL_SECONDS), notify: cfg.get("notify"), claude: cfg.get("claudeCommand") };
}

// The URL every request to the deck goes to, checked before each one: anything but a loopback URL with a
// port throws (code BAD_URL) and sends nothing, so the window's token never leaves this machine. The notice
// shows once for each refused value, not on every poll.
function deckUrl() {
  const raw = vscode.workspace.getConfiguration("finkydeck").get("url");
  const url = model.loopbackUrl(raw);
  if (url) {
    refusedUrl = undefined;
    return url;
  }
  if (raw !== refusedUrl) {
    refusedUrl = raw;
    vscode.window.showErrorMessage(model.URL_REFUSED);
  }
  throw Object.assign(new Error(model.URL_REFUSED), { code: "BAD_URL" });
}

// The deck's JSON interface, signed in with this window's token from SecretStorage (signin.js). A refusal
// keeps the deck's status and body on the error, for the 409 that names what Stop would cut short. Its text
// is redacted. `to` is a deck that here() gave, for a call that stays with it though the window has moved on.
/** @returns {Promise<any>} */
async function call(method, route, sent = undefined, { timeout = method === "GET" ? 8000 : 180000, to = undefined } = {}) {
  const { url, tokens } = to || (await here());
  for (let i = 0; ; i++) {
    /** @type {Record<string, string>} */
    const headers = { Authorization: `Bearer ${tokens[i]}` };
    if (sent !== undefined) headers["Content-Type"] = "application/json";
    const response = await fetch(url + route, {
      method, headers, body: sent === undefined ? undefined : JSON.stringify(sent),
      signal: AbortSignal.timeout(timeout),
    });
    if (response.status === 401 && i + 1 < tokens.length) continue; // refused before it did anything
    /** @type {any} */
    const body = await response.json().catch((/** @type {unknown} */ error) => {
      if (typeof error === "object" && error && "name" in error && error.name === "TimeoutError") throw error; // the answer began, and its end came too late
      return {};
    });
    if (!response.ok) {
      throw Object.assign(new Error(model.redact(body.error || `The deck answered ${response.status}`)), { status: response.status, body });
    }
    signIn.accepted(tokens[i]);
    return body;
  }
}

// The deck the window is on now, with what signs in to it. The settings may change while the token is read, and
// one deck's token must not go to another's URL: nothing is sent then, and the change brings a new read.
async function here() {
  const url = deckUrl(), { home } = settings(), changes = deckChanges;
  const tokens = await bearers();
  // The count catches a change that was undone while the token was read, which leaves both values as they were.
  if (deckChanges !== changes || deckUrl() !== url || settings().home !== home) {
    throw Object.assign(new Error("The deck settings changed while the sign-in was read, so nothing was sent"), { code: "MOVED" });
  }
  return { url, tokens };
}

/** @returns {Promise<string[]>} */
async function bearers() {
  await ready;
  const tokens = await signIn.bearers();
  if (!tokens.length) {
    throw Object.assign(new Error(`This window is not paired with the deck in ${settings().home} yet; Start pairs it`), { code: "NO_TOKEN" });
  }
  return tokens;
}

// GET /api/events, the deck's event stream, for live.js. No timeout: it stays open; live.js aborts it.
/** @param {AbortSignal} signal */
async function openEvents(signal) {
  const { url, tokens: [bearer] } = await here();
  return fetch(url + "/api/events", { headers: { Authorization: `Bearer ${bearer}`, Accept: "text/event-stream" }, signal });
}

// GET /api/state, checked to be the deck's. With no token yet, the port decides: refused is a stopped
// deck, while anything that answers is a deck started with another home, or not a deck.
/** @returns {Promise<any>} */
// A deck that refuses this window's sign-in, or one this window has no token for yet, gets paired once
// (at most every 30 s) and asked again: a second profile, or a token.hash removed by hand, pairs by itself.
async function readState(again = true) {
  let state;
  try {
    state = await call("GET", "/api/state");
  } catch (error) {
    const { code, status } = model.errorFields(error);
    if (code !== "NO_TOKEN" && status !== 401) throw error;
    if (code === "NO_TOKEN") {
      try {
        await fetch(deckUrl() + "/api/state", { signal: AbortSignal.timeout(3000) });
      } catch (reach) {
        if (model.offlineReason(reach) === "stopped") throw reach;
      }
    }
    let paired;
    try {
      paired = again && (await signIn.repair());
    } catch (problem) {
      throw Object.assign(new Error(model.redact(`${model.messageOf(error)}. Pairing failed: ${model.messageOf(problem)}`)), { status, code });
    }
    if (paired) return readState(false);
    if (status === 401 && (await signIn.paired())) {
      throw Object.assign(new Error(`The deck at ${settings().url} does not know this window's sign-in, though ${settings().home} ` +
        "pairs it: that deck runs with another home folder (finkydeck.home), or run FinkyDeck: Reset sign-in"), { status: 401 });
    }
    throw error;
  }
  if (!model.isState(state)) throw new Error(`${settings().url} answered, but not with the deck's state`);
  return state;
}

// On another system, or in a remote window, the deck can't serve this window: say so once, start nothing,
// and keep only Start, to say it again.
function unsupported(context, message) {
  const tell = () => {
    vscode.window.showWarningMessage(message);
    return message;
  };
  context.subscriptions.push(vscode.commands.registerCommand("finkydeck.start", tell));
  tell();
  return { unsupported: message };
}

function activate(context) {
  // A test run alone may name another system, to check what the extension does there.
  const test = context.extensionMode === vscode.ExtensionMode.Test;
  const platform = (test && process.env.FINKYDECK_TEST_PLATFORM) || process.platform;
  const refused = model.refusal({ platform, remote: vscode.env.remoteName });
  if (refused) return unsupported(context, refused);
  // The latest read of /api/state, or why there is none: "stopped", "slow", "unanswering" or, until the deck a
  // setting just named has been asked, "reading", and the error. A slow deck keeps the state it last gave.
  const current = { state: /** @type {any} */ (null), offline: /** @type {string | null} */ ("stopped"), problem: "" };
  const deck = daemon.create(context, { call, readState, settings, changed: () => side.update(), signIn: () => signIn });
  signIn = signin.create({ secrets: context.secrets, home: () => settings().home,
                           label: signin.profileLabel(context.globalStorageUri.fsPath),
                           pairWith: (label, token, options) => deck.pair(label, token, options), revokeWith: (label) => deck.revoke(label) });
  // The integration tests sign in with a fake token, passed through SecretStorage like any other. Only a
  // test run (ExtensionMode.Test, which an installed extension never is) takes it from the environment.
  const testToken = test ? process.env.FINKYDECK_TEST_TOKEN : undefined;
  ready = testToken ? signIn.store(testToken) : Promise.resolve();
  const newTask = form.create(context, { call, state: () => current.state, refresh: () => refresh(), openTask: (t) => openTask(t),
                                         startDeck: () => vscode.commands.executeCommand("finkydeck.start") });
  const changes = changesView.create(context, { call });
  const deckNamed = () => { const { url, home } = settings(); return `${url}\n${home}`; };
  const pages = panel.create(context, { call, deck: deckNamed, act: (name, task) => act(name, task),
                                        attach: (id, session, cwd) => attach(id, session, cwd), refresh: () => refresh(), changes });
  const board = boards.create(context, { call, state: () => current.state, openTask: (t) => openTask(t),
                                         attach: (id, session, cwd) => attach(id, session, cwd), refresh: () => refresh(),
                                         changed: () => side.update() });
  const config = settingsTab.create(context, { deck, refresh: () => refresh() });
  const github = githubSignIn.create(context, { call, here, changed: () => side.update(), signedIn: () => deck.signedIn(),
                                                deck: deckNamed,
                                                commands: { configSet: deck.configSet, reloadConfig: deck.reloadConfig,
                                                            boardToken: deck.boardToken, boardSignOut: deck.boardSignOut } });
  const side = sidebar.create(context, { snapshot, known: () => ({ tasks: current.state ? current.state.tasks : [], boards: board.listed().answer,
                                                                     setup: model.setupRows(deck.info().setup, { deck: model.deckStatus(current.state, current.offline) }),
                                                                     github: github.model().rows }),
                                         run: (message) => fromSidebar(message) });
  const bar = vscode.window.createStatusBarItem(vscode.StatusBarAlignment.Left, 50);
  bar.show();
  const terminals = new Map(); // deck home and task id -> {terminal, line}: the terminal and the attach command it typed
  const attaching = new Map(); // deck home and task id -> how many Attaches were asked for it, so only the latest acts
  let timer;
  let retry = /** @type {NodeJS.Timeout | undefined} */ (undefined); // the next read, after one that timed out
  let updates = {}; // task id -> updated, to refresh open task pages and diffs
  let reading = /** @type {Promise<void> | null} */ (null);
  let again = false;
  let disposed = false;
  let generation = 0; // goes up when the window moves to another deck, so a read begun before is dropped
  // Going live, the stream itself asks for a read; going back to polling, read now to show it. What each
  // topic reads again is model.heardReads'.
  const stream = live.create({ open: openEvents, changed: (topics) => heard(topics),
                               linked: (mode) => { schedule(); if (mode !== "live") refresh(); side.update(); } });

  function heard(topics) {
    const reads = model.heardReads(topics);
    if (reads.github) github.heard();
    if (reads.boards) board.list(true);
    if (reads.state) refresh();
    for (const key of reads.board) board.boardChanged(key);
  }

  // What the sidebar shows now.
  function snapshot() {
    const info = deck.info();
    const listed = board.listed();
    return model.sidebarModel({ state: current.state, offline: current.offline, error: current.problem, url: settings().url,
                                now: Date.now() / 1000, versions: info.versions, setup: info.setup,
                                link: current.state ? stream.mode : "", boards: listed.answer, board: board.picked(),
                                boardsError: listed.error, github: github.model() });
  }

  // A sidebar button, checked by model.sidebarMessage: the same commands as the palette, so their
  // questions come first.
  function fromSidebar(message) {
    switch (message.command) {
      case "openBoard":
        return board.open(message.key);
      case "pickBoard":
        return board.pick(message.key);
      case "openTask":
        return openTask(message.task);
      case "act":
        return act(message.action, message.task);
      case "attach":
        return attach(message.task.id, message.task.session_id, message.task.worktree);
      case "openPullRequest":
        return vscode.env.openExternal(vscode.Uri.parse(message.task.pr));
      case "openWorktree":
        return openWorktree(message.task);
      case "trustFolder":
        return deck.trustFolder(message.check);
      case "createLabels":
        return deck.createLabels(message.check);
      case "githubOpen":
        return github.open(message.row);
      case "githubKeepIssues":
        return github.keepIssues(message.row);
      case "doctor": // Setup's refresh: the App's rows are GitHub's to change, so they are read again too
        if (current.state) github.recheck();
        return vscode.commands.executeCommand("finkydeck.doctor");
      default:
        return vscode.commands.executeCommand(`finkydeck.${message.command}`);
    }
  }

  // One read of /api/state at a time: a call while one runs asks for one more read after it, which
  // the caller waits for too, so an action's own refresh still shows what it did.
  function refresh() {
    if (reading) {
      again = true;
      return reading;
    }
    reading = (async () => {
      do {
        again = false;
        await readOnce();
      } while (again);
    })().finally(() => { reading = null; });
    return reading;
  }

  async function readOnce() {
    let state = null, offline = null, problem = "";
    const asked = generation;
    clearTimeout(retry);
    try {
      state = await readState();
    } catch (error) {
      offline = model.offlineReason(error);
      problem = model.messageOf(error);
    }
    if (generation !== asked) { // the window has moved since: ask the deck it is on now
      again = !disposed;
      return;
    }
    if (offline === "slow" && !disposed) retry = setTimeout(refresh, SLOW_RETRY);
    if (offline === "slow" && current.state) {
      Object.assign(current, { offline, problem });
      side.update();
      showBar();
      return;
    }
    const cameUp = Boolean(state) && !current.state;
    const moved = Boolean(state) !== Boolean(current.state) || (state && current.state && state.deck.started !== current.state.deck.started);
    Object.assign(current, { state, offline, problem });
    deck.update(state, offline);
    if (state) stream.kick();
    if (cameUp) board.list(true);
    if (state) github.polled({ cameUp, live: stream.mode === "live" });
    side.update();
    board.stateChanged();
    if (moved) config.stateChanged(); // the deck started or stopped: what the tab says waits for a restart
    showBar();
    if (!state) return;
    vscode.commands.executeCommand("setContext", "finkydeck.paused", state.runner.paused);
    for (const task of state.tasks) {
      if (updates[task.id] !== undefined && updates[task.id] !== task.updated) {
        pages.moved(task.id);
        changes.moved(task.id);
      }
      updates[task.id] = task.updated;
    }
    announce(state);
  }

  // The window moved to another deck: nothing of the last one stays on screen for an action to act on, as every
  // deck home numbers its tasks from 1.
  function forget() {
    generation += 1;
    Object.assign(current, { state: null, offline: "reading", problem: "" });
    deck.update(null, "reading"); // the Settings tab asks it whether a deck runs
    side.update();
    board.stateChanged();
    config.stateChanged();
    showBar();
  }

  function showBar() {
    const shown = model.statusBar(current.state, current.offline || undefined, stream.mode);
    bar.text = shown.text;
    bar.tooltip = new vscode.MarkdownString(shown.tooltip);
    bar.command = shown.command;
  }

  // A notice when a task newly needs you. Every VS Code window runs this; the record of what was
  // announced is shared between them, and only the focused window speaks.
  function announce(state) {
    const recorded = context.globalState.get(SEEN);
    const seen = new Set(recorded || []);
    const fresh = model.announcements(state.tasks, seen);
    if (!fresh.length || (recorded && !vscode.window.state.focused)) return;
    for (const task of fresh) seen.add(model.seenKey(task));
    const live = new Set(state.tasks.map(model.seenKey));
    context.globalState.update(SEEN, [...seen].filter((key) => live.has(key)));
    if (!recorded || !settings().notify) return; // the first run only records what already waits
    const { home } = settings(); // a notice may be clicked after the window moved to another deck home
    for (const task of fresh) {
      const choices = [...(task.attachable && model.validSession(task.session_id) ? ["Attach"] : []), "Open"];
      vscode.window.showInformationMessage(`Deck #${task.id} ${task.title}: ${task.status}`, ...choices).then((choice) => {
        if (choice === "Attach") attach(task.id, task.session_id, task.worktree, home);
        if (choice === "Open") openTask(task);
      });
    }
  }

  async function attach(id, session, cwd, home = settings().home) {
    // Attach only to the session the deck names now, read once for this. A notice, page or card may carry
    // an earlier round's session, and attaching there would wake it in the task's worktree. Every deck
    // home numbers its tasks from 1, so a request is for the home it was made in, and its worktree must match.
    const key = `${home}\n${id}`;
    const asked = (attaching.get(key) || 0) + 1;
    attaching.set(key, asked);
    let fresh;
    try {
      fresh = await readState();
    } catch (error) {
      if (attaching.get(key) === asked) {
        vscode.window.showErrorMessage(`Deck #${id} was not attached: the deck could not be read. ${model.redact(model.messageOf(error))}`);
      }
      return;
    }
    if (attaching.get(key) !== asked) return; // a later Attach of the same task answers instead
    if (home !== settings().home) {
      vscode.window.showInformationMessage(`Deck #${id} was not attached: it belongs to another deck home than this window's.`);
      return;
    }
    const now = fresh.tasks.find((t) => String(t.id) === String(id) && (t.worktree || "") === (cwd || ""));
    if (!now || !now.attachable || !model.validSession(now.session_id)) {
      vscode.window.showInformationMessage(`Deck #${id} has no session to attach to now.`);
      return;
    }
    [session, cwd] = [now.session_id, now.worktree];
    // Typed into a terminal of the default profile, so quoted for the shell that profile runs.
    const line = model.attachLine(now, settings().claude, model.shellKind(vscode.env.shell, process.platform));
    if (!/^\d+$/.test(String(id)) || !model.validSession(session) || !line) {
      vscode.window.showErrorMessage("That is not a deck task and session id.");
      return;
    }
    const open = terminals.get(key);
    let terminal = open && open.terminal.exitStatus === undefined ? open.terminal : undefined;
    if (terminal && open.line !== line) {
      // A new round runs in a new session. Typing into the earlier round's terminal would wake that
      // session instead, which works on in the same worktree, out of the deck's sight.
      terminal.dispose();
      terminal = undefined;
    }
    if (!terminal) {
      terminal = vscode.window.createTerminal({
        ...model.attachTerminal(id, cwd && fs.existsSync(cwd) ? cwd : undefined, now.attach_env, platform), iconPath: new vscode.ThemeIcon("layers"),
      });
      terminals.set(key, { terminal, line });
      terminal.sendText(line);
    }
    terminal.show();
  }

  function openTask(task) {
    pages.open(task);
  }

  // The worktree as a folder of its own, in a new window: only on request, after saying what it lets in.
  async function openWorktree(task) {
    if (!task || !model.localPath(task.worktree, platform)) {
      vscode.window.showInformationMessage("That task has no worktree on this computer.");
      return;
    }
    const label = "Open in new window";
    const answer = await vscode.window.showWarningMessage(
      `Open task #${task.id}'s worktree in a new window?\n${task.worktree}\n\n` +
      "That lets VS Code and its extensions, git among them, read and run what the agent wrote, including " +
      "a .git the session could have changed. Keep it in Restricted Mode: don't trust the folder. If you " +
      "trusted the project folder it sits in, VS Code trusts this one too; use the task page and its diffs instead.",
      { modal: true }, label);
    if (answer === label) await vscode.commands.executeCommand("vscode.openFolder", vscode.Uri.file(task.worktree), { forceNewWindow: true });
  }

  // Commands from the palette have no task; ask for one that allows the action.
  async function pick(task, allows) {
    if (task && task.id) return task;
    const choices = (current.state ? current.state.tasks : []).filter(allows);
    if (!choices.length) {
      vscode.window.showInformationMessage("No deck task can do that right now.");
      return undefined;
    }
    /** @type {(vscode.QuickPickItem & { task: any })[]} */
    const items = choices.map((t) => ({ label: `#${t.id} ${t.title}`, description: t.status, task: t }));
    const chosen = await vscode.window.showQuickPick(items, { placeHolder: "Which task?" });
    return chosen && chosen.task;
  }

  async function act(name, task) {
    task = await pick(task, (t) => t.actions.includes(name));
    if (!task) return;
    const { label, confirm } = ACTIONS[name];
    let body;
    if (name === "revise") {
      const note = await vscode.window.showInputBox({
        title: `Send task #${task.id} back for one more round`,
        prompt: "What should change? Leave blank to pass on failed tests or findings alone.",
        validateInput: (value) => [...value.trim()].length > 4000 ? "Use at most 4,000 characters." : undefined,
      });
      if (note === undefined) return;
      body = { note };
    }
    if (confirm) {
      const answer = await vscode.window.showWarningMessage(confirm(task), { modal: true }, label);
      if (answer !== label) return;
    }
    try {
      await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `${label} task #${task.id}…` },
        () => call("POST", `/api/task/${task.id}/${name}`, body));
    } catch (error) {
      vscode.window.showErrorMessage(`Deck #${task.id}: ${model.messageOf(error)}`);
    }
    await refresh();
  }

  // The poll: every pollSeconds while there is no live stream, and only now and then while there is.
  function schedule() {
    clearInterval(timer);
    const seconds = stream.mode === "live" ? Math.max(LIVE_POLL_SECONDS, settings().poll) : settings().poll;
    timer = setInterval(refresh, seconds * 1000);
  }

  const register = (name, fn) => context.subscriptions.push(vscode.commands.registerCommand(name, fn));
  register("finkydeck.refresh", refresh);
  register("finkydeck.resetSignIn", async () => {
    const home = settings().home;
    const label = "Reset sign-in";
    const answer = await vscode.window.showWarningMessage(
      `Reset the deck's sign-in for ${home}?`,
      { modal: true, detail: "VS Code makes a new token, keeps it in its SecretStorage and pairs it with the deck, which keeps " +
                             "only its hash. The old token stops working at once, in every window of this profile. The deck's sign-in for a " +
                             "personal account's Projects board is dropped too, if there is one." }, label);
    if (answer !== label) return;
    try {
      await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: "Pairing with the deck…" },
        () => signIn.reset());
      vscode.window.showInformationMessage("The deck's sign-in was reset. The old token no longer signs in.");
      await github.forgetBoard();
    } catch (error) {
      vscode.window.showErrorMessage(`Deck: the sign-in was not reset: ${model.redact(model.messageOf(error))}`);
    }
    stream.restart();
    await refresh();
  });
  deck.register(refresh);
  register("finkydeck.githubSignIn", () => github.signIn());
  register("finkydeck.githubSignOut", () => github.signOut());
  register("finkydeck.githubBoard", (asked) => github.board({ private: Boolean(asked && asked.private === true) }));
  register("finkydeck.githubBoardSignOut", () => github.boardSignOut());
  register("finkydeck.githubCheck", () => github.check());
  register("finkydeck.githubCreateApp", () => github.createApp());
  register("finkydeck.openSettings", () => config.open());
  register("finkydeck.newTask", (prefill) => newTask.open(prefill && typeof prefill === "object" ? prefill : {}));
  register("finkydeck.newTaskFromSelection", (uri) => newTask.fromSelection(uri));
  register("finkydeck.openTask", async (task) => {
    task = await pick(task, () => true);
    if (task) openTask(task);
  });
  register("finkydeck.openWorktree", async (task) => {
    task = await pick(task, (t) => Boolean(t.worktree));
    if (task) openWorktree(task);
  });
  register("finkydeck.openPullRequest", async (task) => {
    task = await pick(task, (t) => Boolean(t.pr));
    if (task) vscode.env.openExternal(vscode.Uri.parse(task.pr));
  });
  register("finkydeck.attach", async (task) => {
    task = await pick(task, (t) => t.attachable && model.validSession(t.session_id));
    if (task) await attach(task.id, task.session_id, task.worktree, task.home);  // home: the deck home it came from, if not this one
  });
  for (const name of Object.keys(ACTIONS)) register(`finkydeck.${name}`, (task) => act(name, task));
  for (const name of ["pause", "resume"]) {
    register(`finkydeck.${name}`, async () => {
      try {
        await call("POST", `/api/${name}`);
      } catch (error) {
        vscode.window.showErrorMessage(`Deck: ${model.messageOf(error)}`);
      }
      await refresh();
    });
  }

  context.subscriptions.push(
    bar,
    vscode.window.onDidCloseTerminal((closed) => {
      for (const [key, open] of terminals) if (open.terminal === closed) terminals.delete(key);
    }),
    vscode.window.onDidChangeWindowState((state) => {
      const read = state.focused ? refresh() : undefined;
      github.focus(state.focused, async () => { await read; return Boolean(current.state); });
    }),
    context.secrets.onDidChange((event) => {
      if (event.key.startsWith(`${signin.KEY}:`)) {
        signIn.forget();
        stream.restart();
        refresh();
      }
    }),
    vscode.workspace.onDidChangeConfiguration((event) => {
      if (event.affectsConfiguration("finkydeck")) {
        schedule();
        const moved = event.affectsConfiguration("finkydeck.url") || event.affectsConfiguration("finkydeck.home");
        if (moved) {
          deckChanges += 1;
          forget();
        }
        refresh();
        if (moved) {
          stream.restart();
          github.read(); // another deck: its own sign-in and check, not the last one's
        }
        if (event.affectsConfiguration("finkydeck.boardPollSeconds") || event.affectsConfiguration("finkydeck.doneShown")
          || event.affectsConfiguration("finkydeck.laneDoneShown")) board.settingsChanged();
      }
    }),
    { dispose: () => { disposed = true; clearInterval(timer); clearTimeout(retry); stream.dispose(); } },
  );
  schedule();
  ready.then(() => {
    refresh();
    stream.start();
  });
  // For the tests: queue a task as the New task form does, and send what a task page's, the sidebar's or
  // a board's webview would.
  // pairNow pairs this window's token, as Start does, and says only that it did: never the token.
  return { queueTask: newTask.queue, pageMessage: pages.send, link: () => stream.mode, ready: () => ready,
           pairNow: () => signIn.ensure(),
           sidebarMessage: side.send, sidebarResolved: side.resolved, boardMessage: board.send, githubRows: () => github.model().rows,
           settingsMessage: config.send, settingsHeld: config.held };
}

function deactivate() {}

module.exports = { activate, deactivate };
