// The deck process from VS Code: Start, Stop, Restart, Force stop, Show log, Reinstall, Check setup
// and Add workspace folder as project, and what the sidebar shows of it (versions and Setup). The deck stays a daemon of its own; started
// from here it outlives VS Code. On Windows, which has no launchd, a window that saw it running starts it again
// when it ends without a Stop. It runs either from the copy of the deck this extension carries (see
// runtime.js), or, when finkydeck.deckDirectory is set or this is a development host, from a checkout.
"use strict";

const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawn, execFile } = require("child_process");
const { promisify } = require("util");
const vscode = require("vscode");
const model = require("./model");
const runtime = require("./runtime");
const signin = require("./signin");

// Every process here starts with windowsHide: VS Code has no console, so on Windows each would open a window of its own.
const runFile = promisify(execFile);
const run = (/** @type {string} */ command, /** @type {string[]} */ args, options = {}) => runFile(command, args, { ...options, windowsHide: true });
const LABEL = "local.finkydeck"; // the LaunchAgent `python3 -m deck install` writes
const MANAGED = "finkydeck.managed"; // + home and url: whether that deck, last seen, was started by launchd
const PYTHON = "finkydeck.pythonFound"; // + the finkydeck.python setting: the Python 3.11+ found for it
const WINDOWS = process.platform === "win32";
const MOVED = "The window moved to another deck, so nothing was changed";
const stays = () => true; // a command for whichever deck the window is on as it runs
const REVIVE_WAIT = 5000; // ms a window waits before it starts a deck again: a Force stop elsewhere removes deck.pid by then

// Why a command failed: what it printed to stderr, or else the error's own message.
const commandError = (/** @type {unknown} */ error) => (model.errorFields(error).stderr || model.messageOf(error)).trim();

// finkydeck.startTimeoutSeconds: how long Start and Stop wait for the deck to answer, or to let go of its port.
function startSeconds() {
  const seconds = Number(vscode.workspace.getConfiguration("finkydeck").get("startTimeoutSeconds"));
  return Math.max(5, Number.isFinite(seconds) ? seconds : 15);
}

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ call: any, readState: any, settings: any, changed: () => void, signIn: () => any }} wiring  changed: what info()
 *   returns changed; signIn: the window's sign-in (signin.js), which Start pairs
 */
function create(context, { call, readState, settings, changed, signIn }) {
  let working = false; // one Start, Stop or Restart at a time
  /** @type {{ state: any, offline: string | null }} */
  let last = { state: null, offline: null }; // the latest read of /api/state
  let setup = null; // the latest Setup check: { report } from `deck doctor --json`, { missing } or { error }
  let checking = null; // the Setup check running now
  let checkedStopped = false; // the Setup check runs by itself once, the first time the deck is seen stopped
  let watched = null; // the pid of the deck this window last saw running and was not asked to stop
  let ending = null; // { deck, pid }: the deck last seen running, by managedKey, which Start waits for once it stops
  let began = NaN; // when this window's own process did (startedAt)
  let reviving = false;
  let unattended = false; // Start runs for revive: its error notices are shown, not waited on
  let refreshView = () => {};

  // Which deck Start runs. A set finkydeck.deckDirectory is a checkout (`python3 -m deck vscode --checkout`
  // writes this one into the package it installs). Otherwise the deck this extension carries, copied to
  // <home>/runtime. A development host carries none and runs the checkout it is in.
  function where() {
    const cfg = vscode.workspace.getConfiguration("finkydeck");
    const home = settings().home;
    const bundled = path.join(context.extensionPath, "runtime");
    const own = path.dirname(context.extensionPath);
    const setting = expand(cfg.get("deckDirectory"));
    let mode = "none", directory = "";
    if (setting) [mode, directory] = ["checkout", setting];
    else if (fs.existsSync(path.join(bundled, "deck", "__main__.py"))) [mode, directory] = ["bundled", path.join(home, "runtime", "current")];
    else if (fs.existsSync(path.join(own, "deck", "__main__.py"))) [mode, directory] = ["checkout", own];
    return { home, mode, directory, bundled, root: path.join(home, "runtime"), python: expand(cfg.get("python")),
             log: path.join(home, "deck.log") };
  }

  // The folder that holds the deck's code. Bundled, the copy in <home>/runtime: for Start, the one this extension
  // carries, with runtime/current pointed at it and older versions removed; otherwise the version's own
  // folder, used as it is. Throws with what to do when there is no deck to run.
  async function deckFolder(start = false) {
    const { mode, directory, bundled, root } = where();
    if (mode === "bundled") return (await runtime.prepare({ bundled, root, start })).directory;
    if (mode === "checkout" && fs.existsSync(path.join(directory, "deck", "__main__.py"))) return directory;
    throw new Error(mode === "checkout"
      ? `There is no deck in ${directory}. Set finkydeck.deckDirectory to a finkydeck-vscode checkout, or clear it to run the deck this extension carries.`
      : "This extension carries no deck. Set finkydeck.deckDirectory to a finkydeck-vscode checkout.");
  }

  function deckEnv() {
    const env = { ...process.env, PYTHONDONTWRITEBYTECODE: "1" };
    // Windows may spell the variable Path, and a PATH beside it would be a second one.
    if (WINDOWS) return env;
    const extra = vscode.workspace.getConfiguration("finkydeck").get("path");
    return { ...env, PATH: model.deckPath(process.env.PATH, process.platform, os.homedir(), extra, isFolder) };
  }

  // Where `python -m deck` runs, and how it finds the code in `directory`. It runs in the deck's home: Windows
  // renames no folder that is a program's working folder, and what the deck starts may outlive it. The code comes
  // from PYTHONPATH alone, and PYTHONSAFEPATH keeps Python from loading a module out of the home. Your own PYTHONPATH,
  // whose empty or relative folders would name some in the home, goes beside them: the deck, which needs none of it,
  // puts it back before it starts anything (deck/__main__.py). Python splits PYTHONPATH at every delimiter, so a copy
  // in the home is named from there, whatever the home is called. A checkout with one in its path has no name
  // to give: Python runs in it and finds the code there, which a PYTHONSAFEPATH of yours would forbid, so that is
  // emptied, and no Start replaces a checkout.
  /** @param {string} home @param {string} directory @returns {{ cwd: string, env: Record<string, string> }} */
  function runsIn(home, directory) {
    const cwd = path.resolve(home), code = path.resolve(directory);
    fs.mkdirSync(cwd, { recursive: true, mode: 0o700 });
    const named = code.startsWith(cwd + path.sep) ? path.relative(cwd, code) : code;
    if (named.includes(path.delimiter)) return { cwd: code, env: { FINKYDECK_HOME: cwd, PYTHONSAFEPATH: "" } };
    const yours = process.env.PYTHONPATH;
    return { cwd, env: { FINKYDECK_HOME: cwd, PYTHONPATH: named, PYTHONSAFEPATH: "1", ...(yours ? { FINKYDECK_PYTHONPATH: yours } : {}) } };
  }

  // The options a deck command is started with. The home and settings are read at once, as the window may move to
  // another deck while a held copy is waited for.
  async function deckOptions(start = false) {
    const { home } = where();
    const base = deckEnv();
    const { cwd, env } = runsIn(home, await deckFolder(start));
    return { cwd, env: { ...base, ...env } };
  }

  // The first Python 3.11 or newer among model.pythonCandidates, as its own full path (for the py
  // launcher, the interpreter it chose). Kept per finkydeck.python value, and checked again before each use.
  /** @returns {Promise<string | null>} */
  async function findPython() {
    const { python } = where();
    const key = `${PYTHON}:${python}`;
    const tryOne = async (/** @type {string} */ command, /** @type {string[]} */ args = []) => {
      try {
        const probe = model.parsePythonProbe((await run(command, [...args, "-c", model.PYTHON_PROBE], { timeout: 10000 })).stdout);
        return probe && probe.ok ? probe.executable : null;
      } catch {
        return null;
      }
    };
    const kept = context.globalState.get(key);
    const known = typeof kept === "string" && kept ? await tryOne(kept) : null;
    if (known) return known;
    const windows = { LOCALAPPDATA: process.env.LOCALAPPDATA, ProgramFiles: process.env.ProgramFiles };
    for (const { command, args } of model.pythonCandidates(python, process.platform, os.homedir(), windows)) {
      const found = await tryOne(command, args);
      if (found) {
        await context.globalState.update(key, found);
        return found;
      }
    }
    await context.globalState.update(key, undefined);
    return null;
  }

  // `python -m deck <args>`, with the Python found, in the deck's home. `still` says whether the window is
  // still on the deck the command is for: asked once Python is found, as the home is read right after.
  /** @returns {Promise<{ stdout: string, stderr: string }>} */
  async function deckCommand(args, { start = false, timeout = 60000, still = stays } = {}) {
    const python = await findPython();
    if (!still()) throw new Error(MOVED);
    if (!python) throw Object.assign(new Error(`There is no Python 3.11 or newer. Install one (${model.pythonInstall(process.platform)}), or set finkydeck.python.`), { code: "NO_PYTHON" });
    return run(python, ["-m", "deck", ...args], { ...(await deckOptions(start)), timeout });
  }

  // A deck command that signin.js makes, such as `deck pair` with the token on standard input only, and `deck pair --revoke`.
  async function pairCommand(make, options, still = stays) {
    const python = await findPython();
    if (!still()) throw new Error(MOVED);
    if (!python) throw new Error(`There is no Python 3.11 or newer to pair with the deck. Install one (${model.pythonInstall(process.platform)}), or set finkydeck.python.`);
    return make({ spawn, python, ...(await deckOptions()), ...options });
  }
  const pair = (label, token, { unlessRevoked = false } = {}) => pairCommand(signin.pair, { label, token, unlessRevoked });
  const revoke = (label) => pairCommand(signin.revoke, { label });
  // `deck board token`, with the token on standard input only, and `deck board signout`: for github.js.
  const boardToken = (token, still = stays) => pairCommand(signin.boardToken, { token }, still);
  const boardSignOut = (still = stays) => pairCommand(signin.boardSignOut, {}, still);

  // `deck doctor --json`, shown as the sidebar's Setup checklist. The App's access is left out: github.js asks the
  // running deck for it, for rows of its own, and one refresh should not have GitHub asked twice. A checkout from before
  // --no-access refuses it, and is asked for the report without it.
  const doctorReport = () => deckCommand(["doctor", "--json", "--no-access"]).catch((error) => {
    if (!/unrecognized arguments: --no-access/.test(model.errorFields(error).stderr || "")) throw error;
    return deckCommand(["doctor", "--json"]);
  });

  function checkSetup() {
    if (!checking) {
      checking = (async () => {
        try {
          const { stdout } = await doctorReport();
          setup = { report: JSON.parse(stdout) };
        } catch (error) {
          setup = model.errorFields(error).code === "NO_PYTHON" ? { missing: true, platform: process.platform } : { error: model.redact(commandError(error)).slice(0, 400) };
        } finally {
          checking = null;
        }
        changed();
        return setup;
      })();
    }
    return checking;
  }

  // Kept per deck, so what one deck said about launchd never leads Start or Force stop at another.
  function managedKey() {
    const { home, url } = settings();
    return `${MANAGED}:${home}|${url}`;
  }

  function checkoutVersion(directory) {
    try {
      return JSON.parse(fs.readFileSync(path.join(directory, "vscode", "package.json"), "utf8")).version;
    } catch {
      return undefined;
    }
  }

  // Called with each read of /api/state: the state, or why there is none.
  function update(state, offline) {
    if (state && state.deck) context.globalState.update(managedKey(), Boolean(state.deck.managed));
    if (state && state.deck && Number.isSafeInteger(state.deck.pid) && !working) watched = state.deck.pid;
    if (state && state.deck && Number.isSafeInteger(state.deck.pid)) ending = { deck: managedKey(), pid: state.deck.pid };
    if (offline === "stopped" && watched && WINDOWS && !working && !reviving) revive();
    last = { state, offline };
    vscode.commands.executeCommand("setContext", "finkydeck.deck", state ? "running" : offline);
    if (offline === "stopped" && !checkedStopped) {
      checkedStopped = true;
      checkSetup();
    }
  }

  // What the sidebar shows of the deck process: the versions to compare, and the latest Setup check.
  function info() {
    const { mode, directory } = where();
    // Reinstall applies to a checkout only; a carried deck is updated by installing a newer package.
    return { versions: { extension: context.extension.packageJSON.version, checkout: mode === "checkout" ? checkoutVersion(directory) : undefined },
             setup };
  }

  // Whether the deck answers now, and if not, why.
  async function probe() {
    try {
      return { state: await readState() };
    } catch (error) {
      return { offline: model.offlineReason(error), error };
    }
  }

  async function waitFor(check, seconds) {
    for (const until = Date.now() + seconds * 1000; Date.now() < until;) {
      if (await check()) return true;
      await new Promise((resolve) => setTimeout(resolve, 500));
    }
    return check();
  }

  function lastLogLine(log) {
    try {
      const lines = fs.readFileSync(log, "utf8").trim().split("\n");
      return model.redact(lines[lines.length - 1]).slice(0, 300);
    } catch {
      return "";
    }
  }

  async function failed(message, log) {
    const line = lastLogLine(log);
    message = model.redact(message);
    const shown = vscode.window.showErrorMessage(line ? `${message} The log ends: ${line}` : message, "Show log")
      .then((choice) => { if (choice === "Show log") showLog(); });
    // A Start that revive ran returns at once, so the window goes on watching the deck while the notice waits.
    if (!unattended) await shown;
  }

  // Whether the deck runs, as Start says then: true when it does, false when Start cannot help, null when it is stopped.
  async function running() {
    const now = await probe();
    if (now.state) {
      vscode.window.showInformationMessage("The deck is already running.");
      return true;
    }
    if (model.errorFields(now.error).code === "BAD_URL") {
      vscode.window.showErrorMessage(model.messageOf(now.error)); // a deck started for that URL could not be reached
      return false;
    }
    if (now.offline !== "stopped") {
      vscode.window.showErrorMessage(`Something holds ${settings().url} but does not answer as the deck ` +
        `(${model.messageOf(now.error)}). Use Force stop if it is a deck that hangs.`);
      return false;
    }
    return null;
  }

  // When the process that has `pid` now began, in ms, or NaN when that cannot be told: for runtime.claim. This window's
  // own is asked for once.
  async function startedAt(pid) {
    if (pid === process.pid && began) return began;
    try {
      const now = await processOf(pid);
      const at = now ? Date.parse(WINDOWS ? now.started : `${now.started} UTC`) : NaN;
      if (pid === process.pid) began = at;
      return at;
    } catch {
      return NaN;
    }
  }

  // Start the deck, one window at a time: another window's Start may be about to run the copy this one would replace.
  // Returns whether the deck runs.
  async function start() {
    const at = where();
    const answers = await running(); // first, as a deck that answered only after its Start gave up still has the claim
    if (answers !== null) return answers;
    const claim = at.mode === "bundled" ? await runtime.claim(at.root, startSeconds() * 1000, startedAt) : { release: async () => true, hand: async () => true, keep: async () => true };
    if (!claim) {
      vscode.window.showErrorMessage("The deck did not start: an earlier Start, here or in another window, is not over yet. Start again in a moment.");
      return false;
    }
    /** @type {{ runs: boolean, why?: string, pid?: number | null, named?: boolean }} */
    let started = { runs: false };
    try {
      started = await launch(at, claim);
    } finally {
      const { pid, named } = started;
      if (!pid) claim.release(); // before a notice that waits for an answer
      else if (!named) waitFor(() => !alive(pid), Infinity).then(claim.release); // the claim names this window, not that deck
    }
    if (started.why) await failed(started.why, at.log);
    return started.runs;
  }

  // Start's work, for the deck that `at` (where) named as the claim was taken: whether the deck runs, or why not, for Start to
  // say with the log's end, unless it is said here. `pid`: a deck that has not answered yet and still runs, whose claim stays,
  // and `named`: whether the claim names it.
  /** @param {ReturnType<typeof where>} at
   *  @param {{ hand: (pid: number, ended?: () => boolean) => Promise<boolean>, keep: (ms: number) => Promise<boolean> }} claim
   *  @returns {Promise<{ runs: boolean, why?: string, pid?: number | null, named?: boolean }>} */
  async function launch(at, claim) {
    const { home, log, mode } = at;
    const not = (/** @type {string | undefined} */ why = undefined) => ({ runs: false, why });
    const answers = await running();
    if (answers !== null) return { runs: answers };
    const managed = context.globalState.get(managedKey());
    const python = await findPython();
    if (!python) {
      setup = { missing: true, platform: process.platform };
      changed();
      vscode.window.showErrorMessage("The deck needs Python 3.11 or newer, and none was found. Install one " +
        `(${model.pythonInstall(process.platform)}), or set finkydeck.python to one.`);
      return not();
    }
    if (!(await ended())) return not();
    let options;
    try {
      const now = where(); // a copy is replaced only under the claim, which a checkout has none of
      if (now.mode !== at.mode || now.root !== at.root || now.directory !== at.directory) throw new Error(MOVED);
      options = await deckOptions(true);
    } catch (error) {
      vscode.window.showErrorMessage(`The deck did not start: ${model.messageOf(error)}`);
      return not();
    }
    // Pair this window first: the deck signs in no one without.
    try {
      await signIn().ensure();
    } catch (error) {
      return not(`The deck did not start: pairing with it failed: ${model.messageOf(error)}`);
    }
    // serve needs a config.toml, under launchd as when started here: `deck init` writes a commented one, and
    // leaves one already there alone.
    fs.mkdirSync(home, { recursive: true, mode: 0o700 });
    const port = model.portOf(settings().url);
    try {
      await run(python, ["-m", "deck", "init", ...(port ? ["--port", String(port)] : [])], { ...options, timeout: 30000 });
    } catch (error) {
      return not(`\`deck init\` failed: ${commandError(error)}`);
    }
    // The deck, started here or by launchd, outlives a window that closes before the claim names it: until then the
    // claim holds by itself for as long as Start and its stopping of an unnamed deck may take.
    if (!(await claim.keep((startSeconds() + 15) * 1000))) {
      return not(`The deck did not start: its claim could not be written in ${path.join(at.root, "starts")}. Start again in a moment.`);
    }
    let exited = null, pid = null, named = true;
    if (managed) {
      // KeepAlive keeps a launchd deck running; Stop unloaded its agent, so load it again. One that
      // `deck install` wrote from a checkout would start that checkout's deck again, so with the carried
      // deck, offer to write it anew from the runtime copy: `deck install` there starts runtime/current.
      const plist = path.join(os.homedir(), "Library", "LaunchAgents", `${LABEL}.plist`);
      let starts = null;
      try {
        starts = model.plistWorkingDirectory(fs.readFileSync(plist, "utf8"));
      } catch {
        // no plist: launchctl says so below
      }
      const current = path.join(home, "runtime", "current");
      let switched = false;
      if (mode === "bundled" && starts && path.resolve(starts) !== path.resolve(current)) {
        const choice = await vscode.window.showWarningMessage(
          `The deck's LaunchAgent starts the deck in ${starts}, not the one this extension carries. Switch it to ${current}?`,
          { modal: true, detail: "Switch rewrites ~/Library/LaunchAgents/local.finkydeck.plist with `deck install` from the " +
                                 "runtime copy, so the deck starts at login from there. Keep it starts the deck it ran before." },
          "Switch", "Keep");
        if (choice === "Switch") {
          try {
            await run(python, ["-m", "deck", "install"], { ...options, timeout: 60000 });
            switched = true;
          } catch (error) {
            return not(`\`deck install\` failed: ${commandError(error)}`);
          }
        }
      }
      if (!switched) {
        try {
          await run("launchctl", ["bootstrap", `gui/${os.userInfo().uid}`, plist], { timeout: 30000 });
        } catch (error) {
          return not(`launchctl could not load ${plist}: ${commandError(error)}`);
        }
      }
    } else {
      const out = fs.openSync(log, "a", 0o600);
      let child;
      try {
        // Detached, the deck has no console on Windows; what it starts gets one with no window (deck/system.py).
        child = spawn(python, ["-m", "deck", "serve", ...(port ? ["--port", String(port)] : [])], {
          ...options, detached: true, stdio: ["ignore", out, out], windowsHide: true,
        });
        child.on("error", (error) => { exited = error.message; });
        child.on("exit", (code, signal) => { exited = `it exited with ${signal || `code ${code}`}`; });
        child.unref();
        pid = child.pid || null;
      } finally {
        fs.closeSync(out);
      }
      // From now on it reads the copy, though this window closes. One that the claim cannot name must not outlive the window.
      named = !pid || await claim.hand(pid, () => exited !== null);
      if (!named && exited === null && !(await probe()).state) {
        child.kill();
        const ends = await waitFor(() => exited !== null, 10);
        return { ...not(`The deck did not start: its pid could not be written in ${path.join(at.root, "starts")}, so it was stopped` +
                        (ends ? ". Start again in a moment." : `, but pid ${pid} is still ending. End that process yourself if it stays, then Start again.`)),
                 pid: ends ? null : pid, named };
      }
    }
    const seconds = startSeconds();
    const up = await waitFor(async () => exited !== null || Boolean((await probe()).state), seconds);
    checkSetup();
    if (up && exited === null) return { runs: true };
    if (exited) return not(`The deck did not start: ${exited}.`);
    if (managed) pid = await launchdPid();
    if (managed && pid) named = await claim.hand(pid);
    return { ...not(`The deck did not answer within ${seconds} seconds (finkydeck.startTimeoutSeconds).` +
                    (pid ? ` It still runs, as pid ${pid}, and may answer later; end that process yourself if it does not, then Start again.` : "")), pid, named };
  }

  // Whether the deck this window last saw has ended. It lets go of its port before it does, and until then may hold
  // what Start replaces. Waits for it, and says so when it stays. A pid that another program has since is no deck.
  async function ended() {
    if (!ending || ending.deck !== managedKey() || !alive(ending.pid)) return true;
    const { pid } = ending;
    const isDeck = async () => {
      try {
        const now = await processOf(pid);
        return Boolean(now && model.isDeckServe(now.command, process.platform));
      } catch {
        return true; // it runs, and what it is could not be told
      }
    };
    if (!(await isDeck()) || await waitFor(() => !alive(pid), startSeconds())) return true;
    vscode.window.showErrorMessage(`The deck did not start: the one that stopped, pid ${pid}, is still ending. Start again in a moment, ` +
                                   "or end that process yourself if it stays.");
    return false;
  }

  function readText(file) {
    try {
      return fs.readFileSync(file, "utf8");
    } catch {
      return null;
    }
  }

  // Start again the deck this window saw running, when it went down without a Stop (model.restartDecision).
  async function revive() {
    reviving = true;
    try {
      await new Promise((resolve) => setTimeout(resolve, REVIVE_WAIT));
      if (working || (await probe()).offline !== "stopped") return;
      const { home } = where();
      const file = path.join(home, "deck.pid");
      const pidFile = readText(file), pid = model.parsePid(pidFile);
      const decision = model.restartDecision({ platform: process.platform, seen: watched, pidFile, alive: Boolean(pid && alive(pid)) });
      if (decision === "wait") return;
      const gone = watched;
      watched = null;
      let taken = null;
      try {
        taken = decision === "restart" ? take(file, gone, "restart") : null;
      } catch {
        // held open elsewhere: this window did not take it, so it starts nothing
      }
      if (!taken) return;
      fs.rmSync(taken, { force: true });
      // Only the window that took deck.pid gets here, so the restarts every window counts change one window at a time.
      const history = path.join(home, "restarts.json"), now = Date.now();
      const restarts = model.recentRestarts(model.parseRestarts(readText(history)), now);
      if (!model.restartAllowed(restarts, now)) {
        const choice = await vscode.window.showErrorMessage(`The deck stopped ${model.RESTARTS} times in ${model.RESTART_MINUTES} ` +
          "minutes without a Stop, so it was not started again. Its log may say why; Start starts it.", "Show log");
        if (choice === "Show log") showLog();
        return;
      }
      writeText(history, JSON.stringify([...restarts, now]));
      working = true;
      unattended = true;
      try {
        await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification,
                                           title: "The deck stopped without a Stop; starting it again…" }, start);
      } finally {
        working = false;
        unattended = false;
        // Watch the deck it started from its deck.pid, not from the view's next read: one that goes down before
        // that read, or as Start waits for it, is started again too, as often as the count allows.
        watched = model.parsePid(readText(file));
        await refreshView();
      }
    } catch (error) {
      vscode.window.showErrorMessage(`Deck: ${model.redact(model.messageOf(error))}`);
    } finally {
      reviving = false;
    }
  }

  // A file written whole or not at all, as another window may read it at any time.
  function writeText(file, text) {
    const temp = `${file}.${process.pid}.tmp`;
    fs.writeFileSync(temp, text, { mode: 0o600 });
    fs.renameSync(temp, file);
  }

  // Take deck.pid away while it still names `pid`: of the windows that would start that deck again, and the one
  // that force stops it, only the one that took it goes on. One a new deck wrote since is put back. Returns the
  // file it is kept in meanwhile, `why` in its name, or null when another window or the deck has it. Throws when
  // it is there and could not be moved, as while another program holds it open on Windows.
  function take(file, pid, why) {
    const taken = `${file}.${process.pid}.${why}`;
    try {
      fs.renameSync(file, taken);
    } catch (error) {
      if (model.errorFields(error).code === "ENOENT") return null;
      throw error;
    }
    if (model.parsePid(readText(taken)) === pid) return taken;
    putBack(taken, file);
    return null;
  }

  function putBack(taken, file) {
    try {
      fs.copyFileSync(taken, file, fs.constants.COPYFILE_EXCL);
    } catch {
      // the deck that wrote it has written another since
    }
    fs.rmSync(taken, { force: true });
  }

  // Asks the deck to stop. Returns whether it is stopped.
  async function stop() {
    watched = null;
    // A window that has not read the deck yet, as just after a reload, has its pid from deck.pid, which goes as it stops.
    const pid = model.parsePid(readText(path.join(where().home, "deck.pid")));
    if (pid) ending = { deck: managedKey(), pid };
    let answer;
    try {
      answer = await call("POST", "/api/shutdown", {});
    } catch (error) {
      const { status, body } = model.errorFields(error);
      if (status === 409 && body && Array.isArray(body.busy)) {
        const choice = await vscode.window.showWarningMessage(model.stopWarning(body.busy), { modal: true }, "Stop anyway");
        if (choice !== "Stop anyway") return false;
        answer = await call("POST", "/api/shutdown", { force: true });
      } else if (model.offlineReason(error) === "stopped") {
        return true;
      } else if (status === 404) {
        vscode.window.showErrorMessage(model.MANUAL_RESTART);
        return false;
      } else {
        vscode.window.showErrorMessage(`The deck did not stop: ${model.messageOf(error)}. Force stop ends it by its pid.`);
        return false;
      }
    }
    // A deck under launchd unloads its own agent as it stops, so KeepAlive does not start it again.
    if (answer && typeof answer.managed === "boolean") context.globalState.update(managedKey(), answer.managed);
    if (await waitFor(async () => (await probe()).offline === "stopped", startSeconds())) return true;
    vscode.window.showErrorMessage(`The deck said it would stop but still holds ${settings().url}. Try Force stop.`);
    return false;
  }

  // For a deck that does not answer: by the pid in deck.pid, once ps shows it is `-m deck serve`. The pid
  // is signalled only while ps shows the very process that was asked about: the same start and command.
  async function forceStop() {
    const { home } = where();
    watched = null;
    let pid = null;
    try {
      pid = model.parsePid(fs.readFileSync(path.join(home, "deck.pid"), "utf8"));
    } catch {
      // no pid file
    }
    if (!pid) {
      vscode.window.showErrorMessage(`There is no deck.pid in ${home}, so there is no deck to stop by its pid.`);
      return false;
    }
    const seen = await lookUp(pid);
    if (seen === undefined) return false;
    if (!seen) {
      vscode.window.showInformationMessage(`The deck's pid ${pid} is not running.`);
      return true;
    }
    if (!model.isDeckServe(seen.command, process.platform)) {
      vscode.window.showErrorMessage(`pid ${pid} from deck.pid is not the deck now (it runs ${seen.command.slice(0, 120)}); nothing was stopped.`);
      return false;
    }
    const choice = await vscode.window.showWarningMessage(model.forceStopWarning(pid), { modal: true }, "Force stop");
    if (choice !== "Force stop") return false;
    const still = async () => {
      const now = await lookUp(pid);
      if (now === undefined) return false;
      if (model.sameProcess(seen, now)) return true;
      vscode.window.showErrorMessage(`pid ${pid} is no longer the deck you were asked about; nothing more was stopped.`);
      return false;
    };
    if (!(await still())) return false;
    // Take deck.pid before the signal, which on Windows ends the deck at once, before it can remove deck.pid
    // itself: no window takes that deck for one that went down without a Stop and starts it again. It is put
    // back if the deck outlives Force stop. When it is gone already, the deck is ending, or went down and
    // another window took it to start a new one, which Force stop leaves alone: it signals only this process.
    // One that is there and could not be taken would be left naming a deck Force stop ended, which a window
    // that saw that deck running would start again: Force stop signals nothing then.
    const file = path.join(home, "deck.pid");
    let taken;
    try {
      taken = take(file, pid, "stop");
    } catch (error) {
      vscode.window.showErrorMessage(`Could not take ${file} before stopping the deck (${model.redact(model.messageOf(error)).slice(0, 200)}); ` +
                                     "nothing was stopped. Try Force stop again.");
      return false;
    }
    let stopped = false;
    try {
      stopped = await end(pid, still);
    } finally {
      if (taken && stopped) fs.rmSync(taken, { force: true });
      else if (taken) putBack(taken, file);
    }
    if (stopped) await reap();
    return stopped;
  }

  // Signal the deck Force stop checked; `still` checks it again before Kill. Returns whether it ended.
  async function end(pid, still) {
    try {
      // Under launchd, KeepAlive would start a killed deck again: unload its agent, but only when it is this deck's.
      // Windows ends the process at once, whatever the signal, so the deck removes no deck.pid there (take).
      if (!WINDOWS && (await launchdPid()) === pid) {
        await run("launchctl", ["bootout", `gui/${os.userInfo().uid}/${LABEL}`], { timeout: 30000 });
        context.globalState.update(managedKey(), true);
      } else {
        process.kill(pid, "SIGTERM");
      }
    } catch (error) {
      vscode.window.showErrorMessage(`Could not stop pid ${pid}: ${model.redact(commandError(error))}`);
      return false;
    }
    if (!(await waitFor(() => !alive(pid), 10))) {
      const kill = await vscode.window.showWarningMessage(`The deck, pid ${pid}, did not stop within 10 seconds.`, { modal: true }, "Kill");
      if (kill !== "Kill" || !(await still())) return false;
      process.kill(pid, "SIGKILL");
      if (!(await waitFor(() => !alive(pid), 5))) return false;
    }
    return true;
  }

  // processOf for Force stop: undefined, once it has said so, when what runs as the pid could not be told.
  async function lookUp(pid) {
    try {
      return await processOf(pid);
    } catch (error) {
      vscode.window.showErrorMessage(`Could not tell whether pid ${pid} is the deck: ${model.redact(model.messageOf(error)).slice(0, 300)}. ` +
                                     "Nothing was stopped.");
      return undefined;
    }
  }

  // A deck killed, or stopped by launchd after its grace, leaves its reviews and test runs running in
  // process groups of their own. `deck reap` ends them; a deck also does when it starts.
  async function reap() {
    try {
      await deckCommand(["reap"], { timeout: 30000 });
    } catch (error) {
      vscode.window.showWarningMessage(`The deck stopped, but \`deck reap\` failed: ${model.redact(commandError(error))}. ` +
        "The deck ends what it left running when it next starts.");
    }
  }

  // What runs as `pid`, or null when nothing does. On Windows a lookup that fails, or a record it cannot read,
  // throws: either is no proof that the process is gone.
  /** @returns {Promise<{ started: string, command: string } | null>} */
  async function processOf(pid) {
    if (WINDOWS) {
      const shown = await run("powershell.exe", model.windowsProcessQuery(pid), { timeout: 20000 });
      return model.parseWindowsProcess(shown.stdout, shown.stderr);
    }
    try {
      const shown = await run("ps", ["-o", "lstart=,command=", "-p", String(pid)], { timeout: 5000, env: { ...process.env, LC_ALL: "C", TZ: "UTC" } });
      return model.parseProcess(shown.stdout);
    } catch {
      return null; // ps exits 1 when there is no such process
    }
  }

  async function launchdPid() {
    try {
      return model.launchdPid((await run("launchctl", ["print", `gui/${os.userInfo().uid}/${LABEL}`], { timeout: 10000 })).stdout);
    } catch {
      return null; // not loaded
    }
  }

  function alive(pid) {
    try {
      process.kill(pid, 0);
      return true;
    } catch (error) {
      return model.errorFields(error).code === "EPERM";
    }
  }

  function showLog() {
    const { log } = where();
    if (!fs.existsSync(log)) {
      vscode.window.showInformationMessage(`There is no deck log at ${log} yet.`);
      return;
    }
    vscode.workspace.openTextDocument(vscode.Uri.file(log)).then((doc) => vscode.window.showTextDocument(doc, { preview: true }));
  }

  // python3 -m deck vscode --checkout from the checkout, run directly, with no shell line to build.
  async function reinstall() {
    const { mode, directory, home } = where();
    if (mode !== "checkout") {
      vscode.window.showInformationMessage("This extension carries its own deck. To update it, install the newer " +
        ".vsix (code --install-extension finkydeck-<version>.vsix), reload the window and Restart the deck.");
      return;
    }
    const python = await findPython();
    if (!python) {
      vscode.window.showErrorMessage("There is no Python 3.11 or newer to run `deck vscode` with. Set finkydeck.python.");
      return;
    }
    vscode.window.createTerminal({ name: "Deck: reinstall extension", ...runsIn(home, directory), shellPath: python,
                                   shellArgs: ["-m", "deck", "vscode", "--checkout"],
                                   iconPath: new vscode.ThemeIcon("extensions") }).show();
  }

  // Check setup's notice, with a button that lists the folders searched for each agent it did not find.
  async function offerSearched(notice, unfound) {
    const show = "Show folders searched";
    unfound = unfound.filter((agent) => agent.folders.length);
    if (!unfound.length) return void vscode.window.showWarningMessage(notice);
    if (await vscode.window.showWarningMessage(notice, show) !== show) return;
    vscode.window.showInformationMessage("Folders the deck searched", { modal: true,
      detail: unfound.map((agent) => [agent.label, ...agent.folders].join("\n")).join("\n\n") });
  }

  // The agents the running deck does not find now and the folders it searches, whose PATH may be another than this
  // window's: under launchd, say. Both from one answer, never the sidebar's last read, which may be from before the deck
  // started, reloaded or stopped. Neither from a deck that does not answer: the window's own check then stands alone.
  async function deckSearched() {
    try {
      const { missing, folders } = await call("GET", "/api/searched");
      return { missing, folders: Array.isArray(folders) ? folders.map(String) : [] };
    } catch {
      return { missing: [], folders: [] };
    }
  }

  // FinkyDeck: Check setup. Returns the report, for the tests.
  async function doctor() {
    await checkSetup();
    const { missing, folders } = await deckSearched();
    const notice = model.setupNotice(model.setupRows(setup, { deck: model.deckStatus(last.state, last.offline) }));
    const unfound = model.searchedFor(setup, missing, folders);
    if (unfound.length) offerSearched(notice || `Deck setup: ${unfound[0].label}. Install it with \`${unfound[0].fix}\`.`, unfound);
    else if (notice) vscode.window.showWarningMessage(notice);
    else vscode.window.showInformationMessage("Deck setup: everything the deck needs is in place.");
    return setup;
  }

  // The deck newly signed in to GitHub: Setup is checked again when its latest check holds a row the sign-in fixes,
  // so the row goes without a terminal. A check under way when the sign-in came may have read the labels before it,
  // and then asked about the sign-in after it, so its rows name no sign-in as their fix: it is always checked again.
  async function signedIn() {
    const overtaken = checking;
    if (overtaken) await overtaken;
    return overtaken || model.setupWantsSignIn(setup) ? checkSetup() : null;
  }

  // Setup's Trust folder: a terminal in the folder running claude, so you accept its trust prompt
  // yourself. The deck never writes Claude Code's trust record.
  function trustFolder(check) {
    if (!fs.existsSync(check.folder)) {
      vscode.window.showErrorMessage(`${check.folder} is not a folder on this computer.`);
      return;
    }
    const terminal = vscode.window.createTerminal({ name: "Trust folder for Claude Code", cwd: check.folder,
                                                    iconPath: new vscode.ThemeIcon("shield") });
    terminal.sendText("claude");
    terminal.show();
    vscode.window.showInformationMessage(`Accept Claude Code's trust prompt for ${check.folder}, then Check setup again.`);
  }

  // Setup's Create labels: after a confirm, `deck labels` creates the labels it showed that the project's
  // issues repository still lacks, in the repository it showed, then Setup is checked again.
  async function createLabels(check) {
    const go = await vscode.window.showWarningMessage(`Create ${check.labels.join(", ")} in ${check.repo}?`,
                                                      { modal: true, detail: "The deck sets these labels on issues." }, "Create labels");
    if (go !== "Create labels") return null;
    let made = null;
    try {
      made = JSON.parse((await deckCommand(model.labelsCommand(check))).stdout);
      vscode.window.showInformationMessage(made.created.length ? `Created in ${made.repo}: ${made.created.join(", ")}.`
                                                               : `${made.repo} has every label the deck sets.`);
    } catch (error) {
      vscode.window.showErrorMessage(`The labels were not created: ${model.redact(commandError(error)).slice(0, 400)}`);
    }
    await checkSetup();
    return made;
  }

  // config.toml through the deck's own `deck config`: get, set and remove-project, with --json. A refusal
  // throws with the deck's reason as its message. The deck need not be running.
  /** @returns {Promise<any>} */
  async function config(args, still = stays) {
    try {
      return JSON.parse((await deckCommand(["config", ...args, "--json"], { still })).stdout);
    } catch (error) {
      /** @type {any} */
      let said = null;
      try {
        said = JSON.parse(model.errorFields(error).stdout || "");
      } catch {
        // not the deck's JSON: the command did not run
      }
      if (said && said.ok === false && typeof said.error === "string") throw Object.assign(new Error(said.error), { refused: true });
      throw new Error(model.redact(commandError(error)).slice(0, 400) || "deck config did not run");
    }
  }
  const configGet = () => config(["get"]);
  const configSet = (change, still = stays) => config(["set", JSON.stringify(change)], still);
  const configRemoveProject = (name) => config(["remove-project", name]);

  // A running deck reads config.toml again (POST /api/config/reload): {applied, restart}, or null when it
  // is not running.
  /** @returns {Promise<any>} */
  async function reloadConfig() {
    if (!last.state) return null;
    try {
      return await call("POST", "/api/config/reload", {});
    } catch (error) {
      if (model.offlineReason(error) === "stopped") return null;
      throw error;
    }
  }

  // FinkyDeck: Add workspace folder as project: `deck add-project`, then a running deck reads its
  // config again, which takes the new project at once.
  /** @param {any} given */
  async function addProject(given) {
    let folder = given instanceof vscode.Uri ? given : undefined;
    if (!folder) {
      const open = vscode.workspace.workspaceFolders || [];
      const picked = open.length === 1 ? open[0] : open.length ? await vscode.window.showWorkspaceFolderPick({
        placeHolder: "The folder to add to the deck as a project" }) : undefined;
      folder = picked ? picked.uri : (await vscode.window.showOpenDialog({
        canSelectFolders: true, canSelectFiles: false, canSelectMany: false, openLabel: "Add as project" }) || [])[0];
    }
    if (!folder) return null;
    if (folder.scheme !== "file") {
      vscode.window.showErrorMessage("Only a folder on this computer can be a deck project.");
      return null;
    }
    const name = await vscode.window.showInputBox({ title: "Add as a deck project", prompt: `The project name for ${folder.fsPath}`,
                                                    value: model.projectName(path.basename(folder.fsPath)),
                                                    validateInput: (value) => model.projectNameProblem(value) });
    if (!name) return null;
    /** @type {any} */
    let added;
    try {
      added = JSON.parse((await deckCommand(["add-project", folder.fsPath, "--name", name, "--json"])).stdout);
    } catch (error) {
      vscode.window.showErrorMessage(`The project was not added: ${model.redact(commandError(error))}`);
      return null;
    }
    checkSetup();
    const place = added.repo ? `on GitHub as ${added.repo}` : "with no GitHub remote, so it can take tasks but not issues";
    let reloaded;
    try {
      reloaded = await reloadConfig();
    } catch (error) {
      vscode.window.showWarningMessage(`Added the project ${added.name}, but the deck did not load it: ${model.messageOf(error)}`);
      return added;
    }
    vscode.window.showInformationMessage(`Added the project ${added.name} (${added.path}), ${place}. ` +
      (reloaded ? "The deck took it." : "Start the deck to use it."));
    changed();
    return added;
  }

  // Only one of Start, Stop, Restart and Force stop runs at a time, each with a notice while it does.
  function guarded(title, fn, after) {
    return async () => {
      if (working) {
        vscode.window.showInformationMessage("The deck is already starting or stopping.");
        return;
      }
      working = true;
      try {
        await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title }, fn);
      } catch (error) {
        vscode.window.showErrorMessage(`Deck: ${model.redact(model.messageOf(error))}`);
      } finally {
        working = false;
        await after();
      }
    };
  }

  function register(refresh) {
    refreshView = refresh;
    const add = (name, fn) => context.subscriptions.push(vscode.commands.registerCommand(name, fn));
    add("finkydeck.start", guarded("Starting the deck…", start, refresh));
    add("finkydeck.stop", guarded("Stopping the deck…", stop, refresh));
    add("finkydeck.restart", guarded("Restarting the deck…", async () => (await stop()) && start(), refresh));
    add("finkydeck.forceStop", guarded("Force stopping the deck…", forceStop, refresh));
    add("finkydeck.showLog", showLog);
    add("finkydeck.reinstall", reinstall);
    add("finkydeck.doctor", doctor);
    add("finkydeck.addProject", addProject);
  }

  return { update, register, info, signedIn, pair, revoke, boardToken, boardSignOut, probe, stop, start, trustFolder, createLabels, configGet, configSet, configRemoveProject, reloadConfig, running: () => Boolean(last.state),
           started: () => (last.state && last.state.deck ? last.state.deck.started : null) };
}

function isFolder(folder) {
  try {
    return fs.statSync(folder).isDirectory();
  } catch {
    return false;
  }
}

function expand(value) {
  return value ? String(value).replace(/^~(?=$|\/)/, os.homedir()) : "";
}

module.exports = { create };
