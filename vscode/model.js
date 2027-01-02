// What the extension shows, worked out from the deck's /api/state, without touching VS Code.
// Kept apart from extension.js so it can be tested with plain `node --test`.
"use strict";

const FINISHED = new Set(["merged", "rejected", "closed"]);
const CHECKING = new Set(["linting", "testing", "reviewing"]);

// Whether a task needs a person, by the deck's own flag: the one rule behind every count, notice and filter of such tasks.
const needsYou = (task) => Boolean(task && task.needs_you);

// The sidebar's task sections, in the order the work needs you. Done holds every finished task, newest
// first: the sidebar searches it rather than cutting it short.
function taskSections(tasks) {
  const byUpdate = (a, b) => (b.updated || 0) - (a.updated || 0);
  const needs = tasks.filter(needsYou).sort((a, b) => urgency(a) - urgency(b) || byUpdate(a, b));
  const working = tasks.filter((t) => !needsYou(t) && (t.state === "working" || CHECKING.has(t.state))).sort(byUpdate);
  const queued = tasks.filter((t) => t.state === "queued").sort((a, b) => a.id - b.id);
  const done = tasks.filter((t) => FINISHED.has(t.state)).sort(byUpdate);
  return [
    { id: "needs", label: "Needs you", tasks: needs },
    { id: "working", label: "Working", tasks: working },
    { id: "queued", label: "Queued", tasks: queued },
    { id: "done", label: "Done", tasks: done },
  ];
}

// A question blocks a session, so it comes first; then held work, replies, work to accept, open PRs.
function urgency(task) {
  if (task.waiting) return 0;
  return { held: 1, answered: 2, ready: 3, pr_open: 4 }[task.state] ?? 5;
}

// A codicon and a theme colour for each state. `rail` names the ui.css state colour of the card's edge.
function icon(task) {
  if (task.waiting) return { id: "bell-dot", color: "charts.yellow", rail: "ask" };
  return {
    queued: { id: "clock", rail: "idle" },
    working: { id: "sync~spin", color: "charts.blue", rail: "run" },
    linting: { id: "checklist", color: "charts.blue", rail: "run" },
    testing: { id: "beaker", color: "charts.blue", rail: "run" },
    reviewing: { id: "eye", color: "charts.blue", rail: "run" },
    held: { id: "warning", color: "charts.yellow", rail: "ask" },
    answered: { id: "comment-discussion", color: "charts.green", rail: "ask" },
    ready: { id: task.tone === "warn" ? "check" : "pass", color: task.tone === "warn" ? "charts.yellow" : "charts.green", rail: "good" },
    pr_open: { id: "git-pull-request", color: "charts.purple", rail: "pr" },
    merged: { id: "git-merge", color: "charts.green", rail: "done" },
    rejected: { id: "circle-slash", rail: "done" },
    closed: { id: "circle-large-outline", rail: "done" },
  }[task.state] || { id: "circle-large-outline", rail: "idle" };
}

// Session ids as `claude --bg` prints them. Anything else never reaches a terminal.
function validSession(id) {
  return typeof id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(id);
}

// The line Attach types into its terminal: the command the deck gives for the task's session, such as
// `claude attach <id>` or a turn-based agent's own resume command. The shell reads it, so each word must be
// a program's name, a flag or a session id, with the id last; Claude Code runs as this window's setting names,
// quoted for `shell` (a shellKind) as one program when it is more than a plain name or path.
function attachLine(task, claude, shell = "posix") {
  const words = task && task.attach;
  if (!Array.isArray(words) || words.length < 2 || words.length > 8) return null;
  if (!words.every((word) => typeof word === "string")) return null;
  const [program, ...rest] = words;
  if (!/^[a-z][a-z0-9_-]{0,63}$/.test(program) || !/^[A-Za-z0-9_][A-Za-z0-9_-]{0,63}$/.test(rest[rest.length - 1])) return null;
  if (!rest.every((word) => /^(?:--?[a-z][a-z0-9-]{0,63}|[A-Za-z0-9_][A-Za-z0-9_-]{0,63})$/.test(word))) return null;
  const head = program === "claude" ? shellProgram(claude, shell) : program;
  return head ? [head, ...rest].join(" ") : null;
}

// The kind of shell a terminal runs, from its executable's path (VS Code's env.shell): "powershell" for
// pwsh and Windows PowerShell, "cmd", and "posix" for the rest (bash, Git Bash, zsh, fish). With no path,
// the platform's default terminal: PowerShell on Windows.
/** @param {unknown} shellPath @param {string} platform @returns {"posix" | "powershell" | "cmd"} */
function shellKind(shellPath, platform) {
  const name = String(shellPath || "").replace(/^.*[\\/]/s, "").toLowerCase().replace(/\.exe$/, "");
  if (!name) return platform === "win32" ? "powershell" : "posix";
  if (name === "pwsh" || name === "powershell") return "powershell";
  return name === "cmd" ? "cmd" : "posix";
}

// Each shell's characters a program's path may hold unquoted. A POSIX shell takes a backslash as an escape,
// so a Windows path is quoted there; PowerShell and cmd take it as a path separator.
const PLAIN_PROGRAM = { posix: /^[A-Za-z0-9_./~+-]+$/, powershell: /^[A-Za-z0-9_./\\:+-]+$/, cmd: /^[A-Za-z0-9_./\\:+-]+$/ };

// A program's path as one word that `shell` runs, or null when it cannot be typed safely there: a control
// character in any shell, and in cmd a " or the % and ! it expands even inside quotes. A POSIX shell (Git
// Bash) runs a word as a path only when it holds a /, so a Windows drive path is given there with forward
// slashes, which Git Bash accepts.
/** @param {unknown} program @param {string} shell @returns {string | null} */
function shellProgram(program, shell) {
  let text = typeof program === "string" ? program : "";
  if (shell === "posix" && /^[A-Za-z]:\\/.test(text)) text = text.replace(/\\/g, "/");
  if (!text || [...text].some((c) => c < " " || c === "\u007f") || !PLAIN_PROGRAM[shell]) return null;
  if (PLAIN_PROGRAM[shell].test(text)) return text;
  // PowerShell runs a quoted string only after &, and takes the curly single quotes as quotes too.
  if (shell === "powershell") return `& '${text.replace(/['\u2018\u2019\u201a\u201b]/g, "$&$&")}'`;
  if (shell === "cmd") return /["%!]/.test(text) ? null : `"${text}"`;
  return `'${text.replace(/'/g, "'\\''")}'`;
}

// The Attach terminal's options. hideFromUser keeps the Python Environments extension from typing
// `source .../activate` into it, which could land in Claude's input; show() still brings it up. `env` is the
// task's attach_env: only the Copilot home the deck's turns ran with is taken, as an absolute path, so
// `--resume` looks in the session store that holds the session, and the folders those turns loaded the
// stage's skill from, a comma-separated list, which the terminal's cwd, the worktree, reads as the turns did.
// Each is taken on its own, so a list the terminal cannot take still leaves it the home that reopens the session.
/** @param {any} id @param {string | undefined} cwd @param {any} [env] @param {string} [platform] */
function attachTerminal(id, cwd, env, platform = process.platform) {
  const plain = (text, most) => typeof text === "string" && text.length > 0 && text.length <= most &&
    ![...text].some((ch) => ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127);
  const keys = env && typeof env === "object" ? Object.keys(env) : [];
  const known = keys.every((key) => key === "COPILOT_HOME" || key === "COPILOT_SKILLS_DIRS");
  const taken = {
    ...(known && plain(env?.COPILOT_HOME, 4096) && localPath(env.COPILOT_HOME, platform) ? { COPILOT_HOME: env.COPILOT_HOME } : {}),
    ...(known && plain(env?.COPILOT_SKILLS_DIRS, 32768) ? { COPILOT_SKILLS_DIRS: env.COPILOT_SKILLS_DIRS } : {}),
  };
  return { name: `Deck #${id}`, cwd, hideFromUser: true, ...(Object.keys(taken).length ? { env: taken } : {}) };
}

function needsCount(state) {
  return state.tasks.filter(needsYou).length;
}

// The status bar entry: slots in use, what needs you, and whether the queue is paused. With no state,
// `offline` says why: "stopped" (nothing listens, so a click starts the deck), "slow", "reading" (a deck not asked
// yet) or "unanswering". With a state
// and "slow", the state is the last one the deck gave, as its answer to the latest read came too late.
const SLOW = "The deck is running but did not answer in time. VS Code keeps asking.";

/** @param {any} state @param {string | null} [offline] @param {string} [link] @param {number} [now] */
function statusBar(state, offline = "stopped", link = "", now = Date.now() / 1000) {
  if (!state && offline === "stopped") {
    return { text: "$(debug-start) Deck stopped", command: "finkydeck.start",
             tooltip: "FinkyDeck is not running. Click to start it." };
  }
  if (!state && offline === "reading") return { text: "$(sync) Deck", command: "finkydeck.home.focus", tooltip: "Asking the deck." };
  if (!state && offline === "slow") return { text: "$(watch) Deck slow", command: "finkydeck.home.focus", tooltip: SLOW };
  if (!state) {
    return { text: "$(warning) Deck not answering", command: "finkydeck.home.focus",
             tooltip: "FinkyDeck's port is open but it does not answer. See the FinkyDeck sidebar." };
  }
  const { runner } = state;
  const needs = needsCount(state);
  const slow = offline === "slow";
  const head = slow ? `$(watch) Deck slow ${runner.in_use}/${runner.slots}`
    : runner.paused ? "$(debug-pause) Deck paused" : `$(layers) Deck ${runner.in_use}/${runner.slots}`;
  const lines = [
    slow ? `${SLOW} This is what it last said.` : "",
    `**${runner.in_use} of ${runner.slots}** slots in use` + (runner.idle ? `, ${runner.idle} waiting on you` : ""),
    runner.paused ? "New work is paused." : "",
    runner.queue_reason || (runner.hold ? `${holdLabel(runner.limits)}: ${runner.hold}` : ""),
    ...limitRows(runner.limits, now).map((w) => !w.reported ? `${w.label}: ${w.note}`
      : `${w.label}: ${w.used}% used` + (w.resets ? `, resets ${w.resets}` : "") + (w.stale ? " (stale)" : "")),
    runner.limits && runner.limits.hold && runner.limits.hold.codex ? `${reviewsWait(runner.limits)}: ${runner.limits.hold.codex}` : "",
    runner.error ? `Loop error: ${runner.error}` : "",
    link === "live" ? "Live: the deck tells VS Code what changed" : link === "polling" ? "Polling: no live connection to the deck" : "",
  ].filter(Boolean);
  return { text: head + (needs ? `  $(bell) ${needs}` : "") + (runner.error ? "  $(warning)" : ""),
           tooltip: lines.join("\n\n"), command: "finkydeck.home.focus" };
}

// Which tasks to announce: each time a task newly needs you, once per state it reaches.
function announcements(tasks, seen) {
  return tasks.filter((t) => needsYou(t) && !seen.has(seenKey(t)));
}

function seenKey(task) {
  return `${task.id}:${task.state}:${task.waiting ? "waiting" : ""}:${task.round || ""}`;
}

// A fenced block that the text inside cannot close.
function fence(text, language = "text") {
  const longest = Math.max(2, ...((text || "").match(/`+/g) || []).map((run) => run.length));
  const marks = "`".repeat(longest + 1);
  return `${marks}${language}\n${text || ""}\n${marks}`;
}

// The deck process: what the DECK view shows and what Start, Stop and Force stop check.

// Why a call to the deck failed: nothing listens (stopped), something took the connection and let the time run out
// (slow), or it gives no good answer. Only a refused connection means stopped: on this machine a closed port refuses
// at once, so a call that times out had one that is open. A missing token says nothing about the port: the caller
// checks the port itself (extension.js readState).
/** @param {unknown} error */
function offlineReason(error) {
  const thrown = typeof error === "object" && error ? error : {};
  // Only what decides the answer is read: reading another field could throw and hide the failure.
  const codeOf = (/** @type {unknown} */ value) => {
    const code = typeof value === "object" && value && "code" in value ? value.code : "";
    return typeof code === "string" ? code : "";
  };
  const code = codeOf(thrown) || codeOf("cause" in thrown ? thrown.cause : undefined);
  return code === "ECONNREFUSED" ? "stopped" : "name" in thrown && thrown.name === "TimeoutError" ? "slow" : "unanswering";
}

// What to show for a caught value: JavaScript can throw anything, not only an Error.
/** @param {unknown} error @returns {string} */
function messageOf(error) {
  if (typeof error === "string" && error) return error;
  if (typeof error === "object" && error && "message" in error && typeof error.message === "string") return error.message;
  return "unknown error";
}

// The fields the extension reads from a caught value: the system's or its own `code`, the deck's `status` and `body`, a
// form's `fields`, a command's output. One of another type than its reader expects is left out.
/** @param {unknown} error
 *  @returns {{ code?: string, status?: number, body?: Record<string, unknown>, fields?: Record<string, unknown>, stderr?: string, stdout?: string }} */
function errorFields(error) {
  if (typeof error !== "object" || !error) return {};
  /** @type {{ code?: unknown, status?: unknown, body?: unknown, fields?: unknown, stderr?: unknown, stdout?: unknown }} */
  const { code, status, body, fields, stderr, stdout } = error;
  const record = (/** @type {unknown} */ value) => (value && typeof value === "object" ? /** @type {Record<string, unknown>} */ (value) : undefined);
  const text = (/** @type {unknown} */ value) => (typeof value === "string" ? value : undefined);
  return {
    code: text(code), status: typeof status === "number" ? status : undefined,
    body: record(body), fields: record(fields), stderr: text(stderr), stdout: text(stdout),
  };
}

// Whether a 200 from /api/state is the deck's state: what the views read, not an empty or foreign answer.
function isState(body) {
  const runner = body && typeof body === "object" ? body.runner : null;
  return Boolean(runner && typeof runner === "object" && Array.isArray(body.tasks) && Array.isArray(runner.windows)
                 && Number.isFinite(runner.slots) && Number.isFinite(runner.in_use));
}

// A deck from before pid and version reports also has no /api/shutdown and no deck.pid: Stop, Restart
// and Force stop cannot reach it, so it is stopped where it runs.
const MANUAL_RESTART = "This deck predates Stop and Restart from VS Code. Stop it where it runs: Ctrl-C in its terminal, " +
  "or `launchctl bootout gui/$(id -u)/local.finkydeck` if `python3 -m deck install` started it. If it runs in the " +
  "background (`nohup … &`), find its pid with `lsof -nP -iTCP:<port> -sTCP:LISTEN`, check that " +
  "`ps -o command= -p <pid>` shows `-m deck serve`, then `kill <pid>`; not `pkill`. Then Start it here.";

// The window names of runner.limits: five_hour, seven_day and seven_day_<model>.
const WINDOWS = { five_hour: "5h", seven_day: "7d" };

function windowName(kind, model) {
  const name = String(kind || "");
  if (name.startsWith("seven_day_")) {
    return `7d ${model || name.slice("seven_day_".length).replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())}`;
  }
  return WINDOWS[name] || name.replace(/_/g, " ");
}

const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

// When a window resets, in local time: 15:05 within a day, Sat 15:05 after.
function resetText(stamp, now) {
  if (!Number.isFinite(stamp)) return "";
  const at = new Date(stamp * 1000);
  const time = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  return stamp - now < 86400 ? time : `${DAYS[at.getDay()]} ${time}`;
}

// How a usage source is named: the label the deck sends for its agent, or "" from a deck that sends none, where
// a row shows the source by the deck's own key for it, which tells the rows apart but names no agent in a sentence.
function sourceLabel(limits, source) {
  const label = limits && limits.labels && limits.labels[source];
  return typeof label === "string" ? label : "";
}

// The heading over a hold on reviews, named for the reviewer's agent where the deck labels it.
function reviewsWait(limits) {
  const agent = sourceLabel(limits, "codex");
  return agent ? `${agent} reviews wait` : "Reviews wait";
}

// The heading over runner.hold, a hold on new work by Claude's usage.
function holdLabel(limits) {
  const agent = sourceLabel(limits, "claude");
  return agent ? `${agent} usage` : "Usage";
}

/**
 * @typedef {{ id: string, source: string, kind: string, label: string, agent: string, waits: string, used: number | null, limit: number,
 *             resets: string, stale: boolean, over: boolean, readAt: number | null, reported: boolean, note: string }} LimitRow
 */

// runner.limits as one row per window, Claude's first: "Claude 5h", 41% of the 75% where work waits. An agent
// the deck labels, one in use, that has no window read yet has one row saying so.
// Then one row for each agent a role runs on that reports no usage: its usage is not reported, never 0%.
/** @returns {LimitRow[]} */
function limitRows(limits, now) {
  if (!limits || typeof limits !== "object") return [];
  /** @type {LimitRow[]} */
  const rows = [];
  const unread = (source, agent, stale, note) => rows.push({ id: `limit-${source}`, source, kind: "", label: agent || source, agent, waits: "",
                                                             used: null, limit: 100, resets: "", stale, over: false, readAt: null, reported: false, note });
  for (const source of ["claude", "codex"]) {
    const before = rows.length;
    const windows = Array.isArray(limits[source]) ? limits[source] : [];
    const stale = Boolean(limits.stale && limits.stale[source]);
    const readAt = limits.read_at && Number.isFinite(limits.read_at[source]) ? limits.read_at[source] : null;
    for (const w of windows) {
      if (!w || typeof w.kind !== "string" || !Number.isFinite(w.used)) continue;
      const limit = Number.isFinite(w.limit) ? w.limit : 100;
      const agent = sourceLabel(limits, source);
      rows.push({ id: `limit-${source}-${w.kind}`, source, kind: w.kind, label: `${agent || source} ${windowName(w.kind, w.model)}`, agent,
                  waits: source === "codex" ? (agent ? `New ${agent} reviews wait` : "New reviews wait") : "New work waits",
                  used: w.used, limit, resets: resetText(w.resets, now), stale, over: w.used >= limit, readAt, reported: true, note: "" });
    }
    if (rows.length === before && sourceLabel(limits, source)) unread(source, sourceLabel(limits, source), stale, "no usage reading");
  }
  const unreported = limits.unreported && typeof limits.unreported === "object" ? limits.unreported : {};
  for (const source of Object.keys(unreported)) {
    const agent = typeof unreported[source] === "string" && unreported[source] ? unreported[source] : sourceLabel(limits, source);
    unread(source, agent, false, "usage not reported");
  }
  return rows;
}

function uptime(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const d = Math.floor(s / 86400), h = Math.floor(s / 3600) % 24, m = Math.floor(s / 60) % 60;
  if (d) return `${d}d ${h}h`;
  if (h) return `${h}h ${m}m`;
  return m ? `${m}m` : `${s}s`;
}

// What to offer when versions part: the deck was started before a pull or an update (Restart), or the
// installed extension is older than the checkout (Reinstall). `checkout` is vscode/package.json's version
// in the checkout Start runs; an extension that carries its own deck has none, and only Restart applies.
/** @param {{ extension?: string, deck?: string, checkout?: string }} versions */
function versionAdvice({ extension, deck, checkout }) {
  const advice = [];
  if (deck === undefined) advice.push({ action: "manual", text: "The deck predates its version report; restart it by hand" });
  else if (checkout ? deck !== checkout : deck !== extension) {
    advice.push({ action: "restart", text: checkout ? `The deck runs ${deck || "an unknown version"}; the checkout is ${checkout}`
                                                    : `The deck runs ${deck || "an unknown version"}; this extension ships ${extension}` });
  }
  if (checkout && checkout !== extension) {
    advice.push({ action: "reinstall", text: `This extension is ${extension}; the checkout has ${checkout}` });
  }
  return advice;
}

// Whether a deck of this version signs in with token.hash, as 0.12 and later do. One before it accepts
// only the plaintext token it read from its home at startup, and pairing removes that file.
/** @param {unknown} version */
function readsTokenHash(version) {
  const found = /^(\d+)\.(\d+)/.exec(typeof version === "string" ? version : "");
  return found !== null && (Number(found[1]) > 0 || Number(found[2]) >= 12);
}

// The deck runs on macOS and Windows in this release: its process, login and credential calls are theirs.
// Elsewhere, Linux and WSL among them, the extension says so and starts nothing. The words are the deck's own
// refusal in deck/__main__.py.
const UNSUPPORTED = "FinkyDeck runs on macOS and Windows in this release. Linux and WSL are not supported.";

/** @param {unknown} platform process.platform */
function runsHere(platform) {
  return platform === "darwin" || platform === "win32";
}

// In a remote window the workspace's folders are on another machine than the deck and its worktrees, so
// what the extension would pair, start and open there would not be the deck's.
const REMOTE_WINDOW = "FinkyDeck works only in a local window: this window's folders are on another machine " +
  "than the deck. Open a local window to use it.";

// Why the extension starts nothing in this window, or null when it runs: the system first, then the window.
/** @param {{ platform: unknown, remote: unknown }} where remote: vscode.env.remoteName */
function refusal({ platform, remote }) {
  if (!runsHere(platform)) return UNSUPPORTED;
  return remote ? REMOTE_WINDOW : null;
}

// Every call to the deck carries this window's bearer token, so the token goes wherever finkydeck.url
// points. Only the loopback address, by one of its three usual names, with a port and nothing else (no
// user, path, query or https) is taken. The check is on the text as written: a form the URL parser would
// turn into loopback (127.1, 0x7f000001) is refused too, so what the setting says is where calls go.
const LOOPBACK_URL = /^http:\/\/(127\.0\.0\.1|\[::1\]|localhost):([0-9]{1,5})\/*$/;
const URL_REFUSED = "finkydeck.url must be http://127.0.0.1, http://[::1] or http://localhost with a port, such as " +
  "http://127.0.0.1:8770. FinkyDeck sends the deck nothing, and its sign-in nowhere, until it is.";

// The deck's base URL, "http://<host>:<port>", or null when the setting is not a loopback URL. localhost is
// sent as 127.0.0.1: the name goes through the system's resolver, which a hosts file can point elsewhere,
// and the deck answers only a Host header of 127.0.0.1:<port>.
/** @param {unknown} url @returns {string | null} */
function loopbackUrl(url) {
  const found = typeof url === "string" ? LOOPBACK_URL.exec(url) : null;
  const port = found ? Number(found[2]) : 0;
  const host = found && found[1] === "localhost" ? "127.0.0.1" : found && found[1];
  return found && port >= 1 && port <= 65535 ? `http://${host}:${port}` : null;
}

const PYTHON_VERSIONS = ["3.14", "3.13", "3.12", "3.11"];

// Where Start looks for a Python 3.11 or newer, in order, each as a command and its arguments: the
// finkydeck.python setting, then on Windows the py launcher for each version, python.exe on PATH and
// python.org's per-user and all-users install folders; elsewhere versioned names on PATH, the usual install
// folders (Homebrew, then uv's ~/.local/bin), and last python3, which on a Mac is often the system's 3.9.
/** @param {string} setting @param {string} platform @param {string} home
 *  @param {{ LOCALAPPDATA?: string, ProgramFiles?: string }} [env] Windows' folders, when it names them
 *  @returns {{ command: string, args: string[] }[]} */
function pythonCandidates(setting, platform, home, env = {}) {
  /** @type {(string | string[])[]} */
  const listed = [setting];
  if (platform === "win32") {
    const folder = (/** @type {string} */ value) => value.replace(/[\\/]+$/, "");
    const local = env.LOCALAPPDATA ? folder(env.LOCALAPPDATA) : home ? `${folder(home)}\\AppData\\Local` : "";
    const programs = folder(env.ProgramFiles || "C:\\Program Files");
    const numbered = PYTHON_VERSIONS.map((v) => v.replace(".", ""));
    listed.push(...PYTHON_VERSIONS.map((v) => ["py", `-${v}`]), "python.exe");
    if (local) listed.push(...numbered.map((n) => `${local}\\Programs\\Python\\Python${n}\\python.exe`));
    listed.push(...numbered.map((n) => `${programs}\\Python${n}\\python.exe`));
  } else {
    listed.push(...PYTHON_VERSIONS.map((v) => `python${v}`));
    if (platform === "darwin") listed.push("/opt/homebrew/bin/python3");
    listed.push("/usr/local/bin/python3");
    if (home) listed.push(`${home.replace(/\/+$/, "")}/.local/bin/python3`);
    listed.push("python3");
  }
  const seen = new Set();
  return listed.filter(Boolean).map((one) => Array.isArray(one) ? { command: one[0], args: one.slice(1) } : { command: one, args: [] })
    .filter(({ command, args }) => {
      const key = [command, ...args].join("\0");
      return !seen.has(key) && Boolean(seen.add(key));
    });
}

const LAUNCHD_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"; // what launchd gives an app

// The PATH the deck starts with, from the app's own: VS Code opened from the Dock, or at login, has launchd's, without
// the folders a shell profile adds and the agents are installed in. Those `extra` names (finkydeck.path) come
// first, then the usual ones, each once and only when `exists` says it is a folder. All go after the entries already
// there, so none hides a command the app finds today. Windows gives an app the user's own PATH, so there it is
// left as it is. The user's shell is not asked for its PATH: a profile can be slow, or wait for an answer.
/** @param {string | undefined} own @param {string} platform @param {string} home @param {unknown} extra
 *  @param {(folder: string) => boolean} exists @returns {string | undefined} */
function deckPath(own, platform, home, extra, exists) {
  if (platform === "win32") return own;
  const plain = (/** @type {string} */ folder) => folder.replace(/(?<=.)\/+$/, "");
  const start = own || LAUNCHD_PATH;
  const named = (Array.isArray(extra) ? extra : []).filter((folder) => typeof folder === "string")
    .map((folder) => (home ? folder.replace(/^~(?=$|\/)/, () => plain(home)) : folder))
    .filter((folder) => folder.startsWith("/") && !folder.includes(":"));
  const usual = [...(home ? [`${plain(home)}/.local/bin`] : []),
                 ...(platform === "darwin" ? ["/opt/homebrew/bin", "/opt/homebrew/sbin"] : []), "/usr/local/bin"];
  const there = new Set(start.split(":").map(plain));
  const added = [...new Set([...named, ...usual].map(plain))].filter((folder) => !there.has(folder) && exists(folder));
  return [start, ...added].join(":");
}

// Run as `<python> -c PYTHON_PROBE`: its major and minor version, then the interpreter's own path. In UTF-8,
// which the extension reads, since Python on Windows otherwise writes to a pipe in the ANSI code page. There a virtual
// environment's python.exe starts the interpreter under it in a console window that no flag of ours hides, so it is
// that interpreter's path: the deck needs no packages.
const PYTHON_PROBE = "import sys;sys.stdout.reconfigure(encoding='utf-8');print(*sys.version_info[:2]);print(sys.platform=='win32' and getattr(sys,'_base_executable',None) or sys.executable)";
const PYTHON_MIN = [3, 11];

// What PYTHON_PROBE printed, or null for anything else: the path must be absolute, a POSIX one, one on a
// Windows drive or, unlike localPath, one on a network share (\\server\share\...), where a Python may well be
// installed. `ok` once it is PYTHON_MIN or newer.
function parsePythonProbe(text) {
  const found = /^\s*(\d+) (\d+)\r?\n((?:\/|[A-Za-z]:\\|\\\\[^\\\r\n]+\\[^\\\r\n]+\\)[^\r\n]*?)\s*$/.exec(String(text || ""));
  if (!found) return null;
  const major = Number(found[1]), minor = Number(found[2]);
  return { major, minor, executable: found[3],
           ok: major > PYTHON_MIN[0] || (major === PYTHON_MIN[0] && minor >= PYTHON_MIN[1]) };
}

// The WorkingDirectory in a LaunchAgent plist as plistlib writes it (XML), or null.
function plistWorkingDirectory(text) {
  const found = /<key>WorkingDirectory<\/key>\s*<string>([^<]*)<\/string>/.exec(String(text || ""));
  if (!found) return null;
  const named = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'" };
  return found[1].replace(/&(amp|lt|gt|quot|apos|#x([0-9A-Fa-f]+)|#([0-9]+));/g, (_, name, hex, dec) =>
    hex ? String.fromCodePoint(parseInt(hex, 16)) : dec ? String.fromCodePoint(Number(dec)) : named[name]);
}

// A project name as `deck add-project` takes it: a bare TOML key, defaulting to the folder's name.
function projectName(folder) {
  return String(folder || "").toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^[-_]+|[-_]+$/g, "").slice(0, 64);
}

function projectNameProblem(name) {
  return /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(String(name || "")) ? null
    : "Letters, digits, - and _, starting with a letter or digit";
}

// How to install a Python the deck can run, for when there is none to run `deck doctor` with. Every other
// install hint comes from doctor, which picks it for the platform it runs on.
const PYTHON_INSTALL = { darwin: "brew install python@3.12", win32: "winget install Python.Python.3.12" };
function pythonInstall(platform) {
  return PYTHON_INSTALL[platform] || "Install Python 3.11 or newer";
}

// A setup gap whose fix needs the deck to answer, such as a sign-in, offers Start first while it is stopped. A deck
// that does not answer may be something else on its port or a finkydeck.url that cannot be used; Start refuses
// either, so such a gap offers no button, and its words do not guess which it is.
const START_FIRST = { action: "start", fix: "Start the deck" };
const UNANSWERED = "The deck does not answer at finkydeck.url";

// A setup gap the extension fixes itself: Trust folder opens a terminal running claude there, so you accept
// its prompt; Create labels runs `deck labels` after a confirm; Sign in to GitHub asks the running deck to sign
// in; Check setup reads doctor again; Start writes a missing config.toml before it starts the deck. Each takes
// only what it needs from the check, or null when the check does not carry it in the shape expected.
/** @param {any} action @param {string} detail @param {string} deck @returns {any} */
function setupFix(action, detail, deck) {
  if (!action || typeof action !== "object") return null;
  if (action.kind === "signin") {
    const why = detail ? ` ${detail}.` : "";
    if (deck === "running") return { action: "githubSignIn", fix: "Sign in to GitHub" };
    return deck === "stopped" ? { ...START_FIRST, detail: `Start the deck first, then sign in to GitHub from here.${why}` }
      : { fix: "", detail: `${UNANSWERED}. Once it answers, sign in to GitHub from here.${why}` };
  }
  if (action.kind === "recheck") return { action: "doctor", fix: "Check setup" };
  if (action.kind === "init") {
    if (deck === "running") return { action: "openSettings", fix: "Open settings" };
    const writes = "Start writes a config.toml with every setting commented, then starts the deck.";
    return deck === "stopped" ? { ...START_FIRST, detail: writes } : { fix: "", detail: `${UNANSWERED}, so Start is not offered. Once it is: ${writes}` };
  }
  // In either system's form, not this platform's: doctor ran on this machine, and trustFolder checks the folder exists.
  if (action.kind === "trust" && typeof action.folder === "string" && /^(?:\/|[A-Za-z]:[\\/])/.test(action.folder) && !action.folder.includes("\0")) {
    return { action: "trustFolder", fix: "Trust folder", folder: action.folder };
  }
  if (action.kind === "labels" && !projectNameProblem(action.project) && typeof action.repo === "string"
      && Array.isArray(action.labels) && action.labels.length && action.labels.every((l) => typeof l === "string")) {
    return { action: "createLabels", fix: "Create labels", project: action.project, repo: action.repo, labels: action.labels };
  }
  return null;
}

// The `deck labels` arguments for a Create labels row: the repository and labels its confirm showed, so the
// deck creates nothing else, even if config.toml changed since Setup was checked.
/** @param {any} check A Create labels row of setupRows. @returns {string[]} */
function labelsCommand(check) {
  return ["labels", check.project, `--repo=${check.repo}`, ...check.labels.map((label) => `--label=${label}`), "--json"];
}

// A deck command line as doctor words it for a terminal. The installed extension runs its deck from
// <deck home>/runtime/current, so the line works only there or in a checkout, and Setup never shows one.
const DECK_LINE = /\S*\s-m deck\b/;

// The deck ends a message with how to fix it in a terminal, such as "; sign in with: python3 -m deck signin".
const WITH_DECK_LINE = /[;:,]?\s*[^;:,]*\bwith:\s*`?\S*\s-m deck\b[^;]*$/;

// A message without its deck command lines, keeping the words that say what is wrong: the trailing "… with: <line>"
// goes, then any other clause, as split at "; " or ". ", that holds one. A dot inside a word, as in a Keychain
// item's name, splits nothing.
/** @param {string} text */
function withoutDeckLines(text) {
  return text.replace(WITH_DECK_LINE, "").split(/(?<=[;.])\s+/).filter((clause) => !DECK_LINE.test(clause))
    .join(" ").trim().replace(/[\s;:,]+$/, "");
}

// An error the deck sent, as the start of a row's detail: its own words, without a deck command line.
/** @param {any} error */
function saidFirst(error) {
  const said = error ? withoutDeckLines(String(error)).replace(/\.$/, "") : "";
  return said ? `${said}. ` : "";
}

/** Whether the deck answers ("running"), nothing holds its port ("stopped"), or something that is not the deck does.
 *  @param {any} state @param {string | null | undefined} offline */
function deckStatus(state, offline) {
  return state ? "running" : offline === "stopped" ? "stopped" : "unanswering";
}

// `deck doctor --json`'s report as the sidebar's Setup checklist: one row per failing check, with its fix, and one
// per passing check doctor marks optional, a warning Setup lists as an offer, or gives an agent's version. Such an
// agent with nothing to fix is `passing`, and comes after the rest.
// `missing` is set when no Python 3.11 or newer was found, so doctor could not run. A row whose fix is a
// command of the extension names it in `action`, a SIDEBAR_COMMANDS entry, and its fix is that button's name.
// `deck` is deckStatus's word for the deck, which decides whether a fix that asks it, or Start, can be offered.
/** @param {{ report?: any, missing?: boolean, platform?: string, error?: string } | null} setup
 *  @param {{ deck?: string }} [options]
 *  @returns {{ id: string, label: string, fix: string, detail: string, action?: string, folder?: string,
 *              project?: string, repo?: string, labels?: string[], optional?: boolean, passing?: boolean }[]} */
function setupRows(setup, { deck = "stopped" } = {}) {
  if (!setup) return [];
  /** @type {any[]} */
  let failing;
  if (setup.missing) {
    const looked = setup.platform === "win32"
      ? "None of py -3.14 … -3.11, python.exe on PATH, or python.org's install folders is 3.11 or newer. "
      : "None of python3.14 … python3.11, Homebrew's or uv's python3, or python3 is 3.11 or newer. ";
    failing = [{ id: "python", label: "Python 3.11 or newer", fix: pythonInstall(setup.platform),
                 detail: looked + "Set finkydeck.python to one that is." }];
  } else if (setup.error) {
    failing = [{ id: "doctor", label: "Setup check did not run", fix: "Check setup", detail: setup.error }];
  } else {
    const checks = setup.report && Array.isArray(setup.report.checks) ? setup.report.checks : [];
    failing = checks.filter((c) => c && typeof c.label === "string" && (!c.ok || c.optional === true || typeof c.version === "string"));
  }
  const rows = failing.map((c) => (!c.ok ? setupRow(c, deck)
    : { ...setupRow(c, deck), optional: true, ...(c.warn ? {} : { passing: true }) }));
  return [...rows.filter((row) => !row.passing), ...rows.filter((row) => row.passing)];
}

const OWN_FIXES = { projects: { action: "addProject", fix: "Add workspace folder as project" }, doctor: { action: "doctor", fix: "Check setup" } };

function setupRow(c, deck) {
  const detail = withoutDeckLines(String(c.detail || ""));
  const row = { id: String(c.id).replace(/[^A-Za-z0-9_-]/g, "-"), label: c.label, fix: String(c.fix || ""), detail,
                ...(Object.hasOwn(OWN_FIXES, c.id) ? OWN_FIXES[c.id] : {}), ...setupFix(c.action, detail, deck) };
  // A command line no button stands for is left out: the label still says what is wrong.
  return row.action || !DECK_LINE.test(row.fix) ? row : { ...row, fix: "" };
}

// The notice Check setup shows for the first row that is not optional: what is wrong, and where Setup is. It names the fix only when
// the fix is a button there; any other fix is shown in Setup itself.
/** @param {{ label: string, fix: string, action?: string, optional?: boolean }[]} rows */
function setupNotice(rows) {
  const [first] = rows.filter((row) => !row.optional);
  if (!first) return "";
  const where = "under Setup in the FinkyDeck sidebar.";
  return `Deck setup: ${first.label.replace(/\.$/, "")}. ${first.action && first.fix ? `Fix it with ${first.fix} ${where}` : "See Setup in the FinkyDeck sidebar."}`;
}

// The agents a role runs that were not found, each with the folders searched: those the running deck misses
// (`missing`), in its own `folders`, then any other the latest Setup check did not find, in the check's, whose PATH
// may differ. The sidebar never shows the folders, dozens at times: Check setup's notice offers them.
/** @returns {{ label: string, fix: string, folders: string[] }[]} */
function searchedFor(setup, missing = [], folders = []) {
  const absent = missingRows(missing);
  const checks = setup && setup.report && Array.isArray(setup.report.checks) ? setup.report.checks : [];
  return [...absent.map((row) => ({ label: row.label, fix: row.fix, folders })),
          ...checks.filter((c) => c && typeof c.label === "string" && Array.isArray(c.searched) && !absent.some((row) => row.id === c.id))
            .map((c) => ({ label: c.label, fix: String(c.fix || ""), folders: c.searched.map(String) }))];
}

// Whether the latest Setup check holds a check a GitHub sign-in fixes, so a sign-in is followed by a fresh check.
function setupWantsSignIn(setup) {
  const checks = setup && setup.report && Array.isArray(setup.report.checks) ? setup.report.checks : [];
  return checks.some((c) => c && !c.ok && c.action && c.action.kind === "signin");
}

// The agents the projects run that the deck does not find installed, as Setup rows. The running deck says so on
// every read, so its row takes the place of the one an earlier check has for the agent. `holds` marks a row that
// stops only the tasks that need it.
/** @returns {{ id: string, label: string, fix: string, detail: string, action?: string, optional?: boolean, passing?: boolean, holds?: boolean }[]} */
function missingRows(missing) {
  return (Array.isArray(missing) ? missing : []).filter((a) => a && typeof a.name === "string" && typeof a.label === "string")
    .map((a) => ({ id: `agent-${a.name}`, label: `${a.label} is not installed`, fix: String(a.install || ""), detail: "", optional: true, holds: true }));
}

// The deck's own section of the sidebar: whether it runs, its slots, what to update, Setup, the usage
// limits, why work waits, and the agents' sessions it did not start. `offline` is null while it answers, and "slow"
// beside a state that is the last one it gave.
/**
 * @param {{ state: any, offline: string | null, error?: string, url: string, now: number,
 *           versions: { extension?: string, checkout?: string }, setup?: any, link?: string }} input
 */
function deckModel({ state, offline, error, url, now, versions, setup, link }) {
  const fix = setupRows(setup, { deck: deckStatus(state, offline) });
  if (!state) {
    return { status: offline === "stopped" || offline === "slow" || offline === "reading" ? offline : "unanswering", url, error: error || "", setup: fix,
             advice: [], limits: [], others: [] };
  }
  const { runner, deck } = state;
  const absent = missingRows(runner.missing);
  const checks = fix.filter((row) => !absent.some((a) => a.id === row.id));
  const how = {
    manual: { label: "Restart by hand", detail: MANUAL_RESTART },
    restart: { label: "Restart to update", command: "restart" },
    reinstall: { label: "Reinstall extension", command: "reinstall" },
  };
  const advice = versionAdvice({ ...versions, deck: deck ? deck.version : undefined })
    .map((item) => ({ action: item.action, text: item.text, ...how[item.action] }));
  const limits = limitRows(runner.limits, now).map((w) => ({
    ...w, read: w.readAt ? resetText(w.readAt, now) : "",
    why: w.stale ? (runner.limits.error && runner.limits.error[w.source]) || "no fresh reading" : "" }));
  return {
    status: "running", slow: offline === "slow", url, error: "", link: link || "", advice, limits,
    setup: [...checks.filter((row) => !row.passing), ...absent, ...checks.filter((row) => row.passing)],
    pid: deck ? deck.pid : null, version: deck ? deck.version || "" : "", path: deck ? deck.path || "" : "",
    uptime: deck && Number.isFinite(deck.started) ? uptime(now - deck.started) : "", managed: Boolean(deck && deck.managed),
    slots: runner.slots, inUse: runner.in_use, idle: runner.idle || 0, paused: Boolean(runner.paused),
    codexHold: (runner.limits && runner.limits.hold && runner.limits.hold.codex) || "",
    codexWaits: reviewsWait(runner.limits),
    waits: runner.queue_reason || runner.hold || "", waitsLabel: runner.queue_reason ? "Queue waits" : holdLabel(runner.limits),
    // The hold beside another reason the queue waits for. A reason that is the hold says it already, without its full stop.
    hold: runner.queue_reason && runner.hold && !runner.queue_reason.includes(runner.hold.replace(/\.$/, "")) ? runner.hold : "",
    holdLabel: holdLabel(runner.limits),
    loopError: runner.error || "",
    others: (state.others || []).map((o) => ({ id: String(o.id), name: o.name || String(o.id), state: o.state || "", kind: o.kind || "",
                                              folder: String(o.cwd || "").split("/").pop(), cwd: o.cwd || "" })),
  };
}

// Server-Sent Events: the frames complete in `buffer` ({ event, data }; a frame with no data is not
// an event), how many comments (pings) came, and the text after the last frame, for the next chunk.
/** @param {string} buffer */
function parseSse(buffer) {
  const events = [];
  let comments = 0;
  const parts = String(buffer).replace(/\r\n/g, "\n").split("\n\n");
  const rest = parts.pop() || "";
  for (const part of parts) {
    let event = "";
    const data = [];
    for (const line of part.split("\n")) {
      if (!line) continue;
      if (line.startsWith(":")) {
        comments++;
        continue;
      }
      const colon = line.indexOf(":");
      const field = colon < 0 ? line : line.slice(0, colon);
      const value = colon < 0 ? "" : line.slice(colon + 1).replace(/^ /, "");
      if (field === "event") event = value;
      else if (field === "data") data.push(value);
    }
    if (data.length) events.push({ event: event || "message", data: data.join("\n") });
  }
  return { events, comments, rest };
}

// The task commands VS Code registers, each with the question it asks first. Fix checks and Resolve start a new
// session on the worker the project names now, which need not be the one the task ran on, so they name none.
const COMMAND_ACTIONS = {
  accept: { label: "Accept", confirm: (t) => `Accept task #${t.id}? This pushes ${t.branch} and opens a pull request.` },
  merge: { label: "Merge", confirm: (t) => `Merge the pull request of task #${t.id}?\n${t.pr}` },
  reject: { label: "Reject", confirm: (t) => `Reject task #${t.id}? Its session is stopped and its worktree removed, uncommitted changes included. The branch stays.` },
  close: { label: "Close", confirm: (t) => `Close task #${t.id}? Its worktree is removed; the deck refuses while it holds uncommitted changes.` },
  cut: { label: "Cut tickets", confirm: (t) => `Cut tickets from task #${t.id}'s spec? The tickets skill publishes them to GitHub.` },
  retry: { label: "Retry" },
  revise: { label: "Send back" },
  fix: { label: "Fix checks", confirm: (t) => `Fix the failing checks of task #${t.id}? A new agent session reads the failed jobs' logs and fixes ${t.branch} in its worktree. The project's tests check it, no reviewer checks it, and Accept pushes it to the same pull request.` },
  resolve: { label: "Resolve", confirm: (t) => `Resolve the merge conflicts of task #${t.id}? A new agent session merges the base into ${t.branch} in its worktree. The project's tests check it, no reviewer checks it again, and Accept pushes it to the same pull request.` },
};

// The 409 from /api/shutdown, as the question before Stop anyway.
function stopWarning(busy) {
  const reviewer = (t) => (t.agents && t.agents.reviewer ? `${t.agents.reviewer} ` : "");
  const doing = { linting: "running its lint command", testing: "running its tests" };
  const named = busy.map((t) => `#${t.id} is ${t.state === "reviewing" ? `in ${reviewer(t)}review` : doing[t.state] || "running its tests"}`);
  const review = busy.find((t) => t.state === "reviewing");
  const costs = review ? `, which costs another ${reviewer(review)}run` : "";
  return `${named.join("; ")}. Stopping cuts ${busy.length > 1 ? "them" : "it"} short, and the deck runs ` +
         `${busy.length > 1 ? "them" : "it"} again after it starts${costs}. ` +
         "Background sessions keep running and the deck picks them up again.";
}

// The question before Force stop, which is asked when the deck may not answer, so it cannot say which agents run.
function forceStopWarning(pid) {
  return `Force stop the deck, pid ${pid}? Reviews and test runs in it end, and the deck runs them again after it starts. ` +
         "Background sessions keep running.";
}

// deck.pid: one pid and nothing else.
function parsePid(text) {
  const found = /^\s*([0-9]{1,9})\s*$/.exec(String(text || ""));
  return found && Number(found[1]) > 1 ? Number(found[1]) : null;
}

// The command line of a deck: a Python, given only its own flags, running `-m deck serve` with at most a
// port, so Force stop never ends another program that has the pid since. Windows keeps the line the deck was
// started with: python.exe by a path of either slash, quoted when it holds a space.
const DECK_SERVE = String.raw`(\s+-[A-Za-z]+)*\s+-m\s+deck\s+serve(\s+--port\s+[0-9]+)?$`;
const POSIX_PYTHON = String.raw`^(\S*\/)?[Pp]ython[0-9.]*`;
const WINDOWS_PYTHON = String.raw`^("([^"]*[\\/])?[Pp]ython[0-9.]*(\.[Ee][Xx][Ee])?"|([^\s"]*[\\/])?[Pp]ython[0-9.]*(\.[Ee][Xx][Ee])?)`;
function isDeckServe(command, platform = "darwin") {
  return new RegExp((platform === "win32" ? WINDOWS_PYTHON : POSIX_PYTHON) + DECK_SERVE).test(String(command || "").trim());
}

// Windows has no ps: Windows PowerShell reads the process from Win32_Process, as one line of JSON with its
// start, to the tenth of a microsecond, and its command line, in UTF-8. Nothing when there is no such process.
// A query that fails stops there, rather than going on to print nothing as if there were none.
function windowsProcessQuery(pid) {
  if (!Number.isSafeInteger(pid) || pid <= 0) throw new Error(`Not a pid: ${pid}`);
  return ["-NoProfile", "-NonInteractive", "-Command",
          "[Console]::OutputEncoding = [Text.Encoding]::UTF8; " +
          `$p = Get-CimInstance Win32_Process -Filter "ProcessId=${pid}" -ErrorAction Stop; ` +
          "if ($p) { @{ started = $p.CreationDate.ToUniversalTime().ToString('o'); command = $p.CommandLine } | ConvertTo-Json -Compress }"];
}

// What windowsProcessQuery printed, as parseProcess gives it; null when it printed nothing and reported no
// error: there is no such process. An error on `errors`, its stderr, or anything else it cannot read, such as a
// process whose command line Windows does not show, throws: it is no proof that the process is gone, so Force
// stop neither signals it nor says it is not running.
function parseWindowsProcess(text, errors = "") {
  const failed = String(errors || "").trim();
  if (failed) throw new Error(`PowerShell reported: ${failed.split(/\r?\n/)[0]}`);
  const shown = String(text || "").trim();
  if (!shown) return null;
  let found;
  try {
    found = JSON.parse(shown);
  } catch {
    found = null;
  }
  const ok = found && typeof found.started === "string" && /^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$/.test(found.started)
             && typeof found.command === "string" && found.command.trim();
  if (!ok) throw new Error("PowerShell's record of the process could not read its start and command line");
  return { started: found.started, command: found.command.trim() };
}

// Windows has no launchd to start again a deck that ended without a Stop, so a VS Code window that saw it
// running does. `seen`: the pid of the deck this window last saw running and was not asked to stop; `pidFile`:
// deck.pid's text now, null when there is none. A deck that stopped as asked removed its deck.pid, and Force
// stop takes it away before it signals; one that names another pid is a deck started since. A window that
// starts it again first takes deck.pid away, so only one window does. "restart", "wait" while its process is
// still there, or "forget".
function restartDecision({ platform, seen, pidFile, alive }) {
  if (platform !== "win32" || !seen || parsePid(pidFile) !== seen) return "forget";
  return alive ? "wait" : "restart";
}

// At most RESTARTS times in RESTART_MINUTES, counted across every window of the deck: `restarts` are the times
// in ms it was started again, as restarts.json in its home keeps them (parseRestarts).
const RESTARTS = 3;
const RESTART_MINUTES = 10;
function restartAllowed(restarts, now) {
  return recentRestarts(restarts, now).length < RESTARTS;
}

function recentRestarts(restarts, now) {
  return restarts.filter((at) => now - at < RESTART_MINUTES * 60000);
}

/** @param {string | null} text @returns {number[]} */
function parseRestarts(text) {
  let found;
  try {
    found = JSON.parse(String(text));
  } catch {
    return [];
  }
  return Array.isArray(found) ? found.filter((at) => Number.isFinite(at)) : [];
}

// `LC_ALL=C ps -o lstart=,command= -p <pid>`: when the process started, to the second, and its command
// line. The pair tells a process from a later one given the same pid.
function parseProcess(text) {
  const found = /^([A-Z][a-z]{2} [A-Z][a-z]{2} +[0-9]{1,2} [0-9]{2}:[0-9]{2}:[0-9]{2} [0-9]{4})\s+(\S.*)$/
    .exec(String(text || "").trim());
  return found ? { started: found[1].replace(/ +/g, " "), command: found[2].trim() } : null;
}

function sameProcess(a, b) {
  return Boolean(a && b && a.started === b.started && a.command === b.command);
}

// The pid in `launchctl print gui/<uid>/local.finkydeck`, or null when launchd runs nothing for it.
function launchdPid(text) {
  const found = /^\s*pid = ([0-9]+)\s*$/m.exec(String(text || ""));
  return found ? Number(found[1]) : null;
}

// The port in the deck's url, for `deck serve --port`, so Start brings the deck up where the extension looks.
function portOf(url) {
  try {
    const parsed = new URL(url);
    return parsed.port ? Number(parsed.port) : null;
  } catch {
    return null;
  }
}

// Delegating work: the New task form, a task from the editor, and the ISSUES view.

// The deck's workflows, as tasks.KINDS and web.KINDS name them. Spec and decision have no brief of the
// deck's own: a project runs them only when its workflows name a skill (tasks.NEEDS_SKILL).
const KINDS = { research: "Research", dev: "Development", spec: "Spec", decision: "Decision", command: "Command" };
const NEEDS_SKILL = new Set(["spec", "decision"]);
const TITLE_LIMIT = 120;

// The form's workflow choices for one project from state.projects, each enabled or not, and why not.
function kindChoices(project) {
  const flows = (project && project.workflows) || {};
  return Object.entries(KINDS).map(([kind, label]) => {
    const enabled = !NEEDS_SKILL.has(kind) || Boolean(flows[kind]);
    return { kind, label, enabled, note: enabled ? (flows[kind] ? `${flows[kind]} skill` : "") : `${project ? project.name : "This project"} names no ${kind} skill` };
  });
}

// Where a project's tasks work, for the form: its checkout, the repository of the pull request and, when issues live in
// another, whose issue a number is.
function projectPlace(p) {
  const issues = p.issues && p.issues !== p.repo ? `, issue number of ${p.issues}` : "";
  return `Works in ${p.path}${p.repo ? `, pull request in ${p.repo}` : ""}${issues}`;
}

// The New task form, checked as the deck checks it (tasks.add and web.issue_number), so a mistake is
// shown at its field before anything is sent. Returns the field errors and the body for POST /api/task.
/** @returns {{ errors: Record<string, string>, body: any }} */
function taskForm(form, projects) {
  const text = (key) => (form && typeof form[key] === "string" ? form[key] : "");
  /** @type {Record<string, string>} */
  const errors = {};
  const project = (projects || []).find((p) => p.name === text("project"));
  const kind = text("kind");
  const title = text("title").trim();
  const prompt = text("prompt").trim();
  const issue = text("issue").trim();
  if (!project) errors.project = "Choose a project";
  if (!Object.hasOwn(KINDS, kind)) errors.kind = "Choose a workflow";
  else if (project && !kindChoices(project).some((c) => c.kind === kind && c.enabled)) errors.kind = `${project.name} names no ${kind} skill under workflows`;
  if (!title) errors.title = "Give the task a title";
  else if (title.length > TITLE_LIMIT) errors.title = `Keep the title to ${TITLE_LIMIT} characters`;
  if (!prompt) errors.prompt = "Say what the agent should do";
  else if (prompt.startsWith("-")) errors.prompt = "A prompt cannot start with '-'; the agent would read it as an option";
  else if (kind === "spec" && !specPrompt(prompt)) {
    errors.prompt = "A spec names one section and one phase from 0 to 6, such as 'Section A, Phase 1'";
  }
  if (issue && kind === "command") errors.issue = "A command takes no issue number";
  else if (issue && (!/^[0-9]{1,10}$/.test(issue) || !Number(issue))) errors.issue = "Enter a positive GitHub issue number, or leave it blank";
  const body = Object.keys(errors).length ? null : { project: project.name, kind, title, prompt, ...(issue ? { issue } : {}) };
  return { errors, body };
}

// The section and phase a hand-queued spec names, as tasks.add reads them, or null.
function specPrompt(prompt) {
  const named = /^section\s+([a-z])\s*,\s*phase\s+([0-9]+)$/i.exec(String(prompt || "").trim());
  return named && Number(named[2]) <= 6 ? { section: named[1].toUpperCase(), phase: Number(named[2]) } : null;
}

function trimSlash(p) {
  return String(p || "").replace(/\/+$/, "") || "/";
}

// Whether a path is a full one on this machine: from / on macOS, on a drive on Windows. A network share
// (\\server\share) is another machine's, and opening it would sign this one in there.
/** @param {unknown} value @param {string} platform @returns {boolean} */
function localPath(value, platform = process.platform) {
  return typeof value === "string" && (platform === "win32" ? /^[A-Za-z]:[\\/]/ : /^\//).test(value);
}

// A full path's place below a folder, with forward slashes: "" for the folder itself, null outside it.
// Windows takes either slash and any case, and the place keeps the case it was given in.
/** @param {unknown} file @param {unknown} folder @param {string} platform @returns {string | null} */
function below(file, folder, platform) {
  const windows = platform === "win32";
  const plain = (/** @type {unknown} */ p) => trimSlash(windows ? String(p || "").replace(/\\/g, "/") : p);
  const same = (/** @type {string} */ a, /** @type {string} */ b) => (windows ? a.toLowerCase() === b.toLowerCase() : a === b);
  const target = plain(file), root = plain(folder);
  if (same(target, root)) return "";
  const start = root === "/" ? root : `${root}/`;
  return same(target.slice(0, start.length), start) ? target.slice(start.length) : null;
}

// The deck project a file or folder belongs to: the one whose path holds it, the deepest when paths nest.
function projectFor(file, projects, platform = process.platform) {
  let found = null;
  let nearest = Infinity;  // the length of the file's place in the project found: the shortest is the deepest project's
  for (const project of projects || []) {
    const place = below(file, project.path, platform);
    if (place !== null && place.length < nearest) [found, nearest] = [project, place.length];
  }
  return found;
}

// A file's path as a new task's agent finds it in its own worktree: relative to the project, or to the
// deck worktree (.claude/worktrees/<name>/) holding it, which is another task's checkout of the same project.
// Windows may give those folders' names in another case.
function checkoutPath(file, root, platform = process.platform) {
  const relative = below(file, root, platform) || "";
  const checkout = platform === "win32" ? /^\.claude\/worktrees\/[^/]+(\/|$)/i : /^\.claude\/worktrees\/[^/]+(\/|$)/;
  return relative.replace(checkout, "") || ".";
}

const SELECTION_LIMIT = 4000;

// The prompt a task from the editor starts with: the file, relative to the project so the agent reads its
// own worktree's copy, the selected lines (1-based, inclusive) and, when short enough, their text.
/** @param {{ path: string, start?: number, end?: number, text?: string, language?: string }} where */
function selectionPrompt({ path, start, end, text, language }) {
  const lines = start ? (end && end !== start ? `, lines ${start}-${end}` : `, line ${start}`) : "";
  const head = `In \`${path}\`${lines}`;
  if (!text || !text.trim()) return `${head}:\n\n`;
  if (text.length > SELECTION_LIMIT) return `${head} (${text.length} characters selected; read them there):\n\n`;
  return `${head}:\n\n${fence(text.replace(/\n$/, ""), language || "")}\n\n`;
}

// The New task form's webview may send only these (form.js checks each against them).
const FORM_COMMANDS = new Set(["ready", "submit", "cancel"]);

/** @returns {any} */
function formMessage(message) {
  if (!message || typeof message !== "object" || !FORM_COMMANDS.has(message.command)) return null;
  if (message.command !== "submit") return { command: message.command };
  return message.form && typeof message.form === "object" ? { command: "submit", form: message.form } : null;
}

// The sidebar (sidebar.js and media/sidebar.js): one snapshot of everything it shows, and the messages
// its webview may send.

const SAID_LIMIT = 600;

// A pull request on github.com, and nothing else: the links a task carries come from its session,
// which may have read hostile text, so a button never opens another site, scheme or GitHub page.
// The owner and repository take the characters GitHub allows; a repository of only dots is refused.
const PULL_REQUEST = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?!\.+\/)[A-Za-z0-9._-]{1,100}\/pull\/([1-9][0-9]{0,8})$/;

// The url as given when it is a GitHub pull request, else "".
function pullRequest(url) {
  return typeof url === "string" && PULL_REQUEST.test(url) ? url : "";
}

// One task as a sidebar card: what it is, where it stands, what it last said, and the buttons it may show.
function taskCard(task) {
  const said = task.waiting ? task.asked : task.state === "answered" ? task.last : "";
  return {
    id: task.id, title: task.title || "", project: task.project || "", kind: task.kind_label || "", status: task.status || "",
    tone: task.tone || "neutral", state: task.state, stateLabel: task.state_label || task.state, waiting: Boolean(task.waiting),
    updated: task.updated || 0, issue: task.issue || null, icon: icon(task),
    said: typeof said === "string" ? (said.length > SAID_LIMIT ? "…" + said.slice(-SAID_LIMIT) : said) : "",
    actions: (task.actions || []).filter((name) => Object.hasOwn(TASK_ACTIONS, name))
      // A held card's status is its reason, and Retry is what clears it: a button beside it, not in More.
      .map((name) => ({ name, label: TASK_ACTIONS[name].short, primary: TASK_ACTIONS[name].primary || (name === "retry" && task.state === "held") })),
    attach: Boolean(task.attachable && validSession(task.session_id)),
    pr: Boolean(pullRequest(task.pr)), worktree: Boolean(task.worktree),
  };
}

// GitHub in the sidebar's Setup: the deck's sign-in (GET /api/signin) and what keeps the App from each project's
// repository or board (GET /api/signin/access), one row per problem, each naming its fix. A user's token does not
// see an install request that an organization's owners have yet to approve, so an organization the user said they
// sent a request to (`requested`: githubRequestKey -> epoch seconds), where they still see no installation, reads
// as waiting for that approval, for REQUEST_DAYS, or until githubRequested drops it.
const REQUEST_DAYS = 30;
/** @param {unknown} url @returns {string} the URL if it is a page on github.com, else "" */
function githubLink(url) {
  return typeof url === "string" && url.length <= 512 && /^https:\/\/github\.com\/[^\s"'<>\\]*$/.test(url) ? url : "";
}

/**
 * Where a request is remembered: the App, by the name in its install page, and the organization, both lower-case.
 * Decks can sign in with different Apps, and a request to install one says nothing of another. With no install
 * page there is no App to name, and no key.
 * @param {unknown} install the App's install page @param {unknown} owner @returns {string}
 */
function githubRequestKey(install, owner) {
  const app = /^https:\/\/github\.com\/apps\/([^/?#]+)\//.exec(githubLink(install));
  return app && typeof owner === "string" && owner ? `${app[1]}/${owner}`.toLowerCase() : "";
}

/** @param {string} platform process.platform @returns {string} where the deck keeps its GitHub tokens there, as every text names it */
const tokenStore = (platform) => (platform === "win32" ? "Credential Manager" : "the Keychain");

// The problems that installing the App, or choosing its repositories, on GitHub ends.
const INSTALL_PROBLEMS = new Set(["not_installed", "not_visible", "not_selected"]);

/** @type {Record<string, (row: any, install: string) => { label: string, detail: string, fix: string, url?: string, action?: string }>} */
const GITHUB_PROBLEMS = {
  // The App's name is the user's to set (github_app_slug): with none, the row opens Settings and proposes one.
  not_installed: (r, install) => ({
    label: `${r.project}: the GitHub App is not installed on ${r.owner}`, fix: install ? "Install the App" : "Name the App in Settings",
    url: install, ...(install ? {} : { action: "openSettings" }),
    detail: `Fix: install your GitHub App on ${r.owner} and give it ${r.repo}.` +
            (install ? "" : " For an install button here, set github_app_slug in Settings to your App's name, the last part of its github.com/apps/ address.") }),
  not_visible: (r, install) => ({
    label: `${r.project}: you can see no installation of the GitHub App on ${r.owner}`,
    fix: install ? "Install or request the App" : "Name the App in Settings", url: install, ...(install ? {} : { action: "openSettings" }),
    detail: `It is not installed there, or its installation gives you no repository. Fix: install it on ${r.owner} with ${r.repo}, ` +
            `or ask an owner of ${r.owner} to install it or to add ${r.repo} to its installation.` +
            (install ? "" : " For an install button here, set github_app_slug in Settings to your App's name, the last part of its github.com/apps/ address.") }),
  approval_pending: (r) => ({
    label: `${r.project}: ${r.owner} has not approved the GitHub App yet`, fix: "Open the organization's apps",
    url: `https://github.com/organizations/${encodeURIComponent(r.owner)}/settings/installations`,
    detail: `Your request to install it waits for an owner of ${r.owner}. Fix: ask an owner of ${r.owner} to approve the request in the organization's GitHub Apps settings.` }),
  not_selected: (r) => ({
    label: `${r.project}: the GitHub App cannot see ${r.repo}`, fix: "Choose repositories", url: r.url,
    detail: `It is installed on ${r.owner} for selected repositories only. Fix: add ${r.repo} to the installation's repositories.` }),
  no_projects: (r) => ({
    label: `${r.project}: the GitHub App cannot change ${r.owner}'s boards`, fix: "Review permissions", url: r.url,
    detail: `The installation on ${r.owner} lacks write access to Projects. Fix: accept the App's requested permissions there, or ask an owner of ${r.owner} to.` }),
  no_issue_fields: (r) => ({
    label: `${r.project}: the GitHub App cannot read ${r.owner}'s issue fields`, fix: "Review permissions", url: r.url,
    detail: `The installation on ${r.owner} lacks the organization's Issue fields permission (read), so its board shows no Priority. ` +
            `Fix: accept the App's requested permissions there, or ask an owner of ${r.owner} to. An App made before the deck asked ` +
            "for it needs Issue fields: Read-only in the App's settings, under Permissions, first; GitHub then asks the installation to accept it." }),
};

// The row that shows the code a sign-in waits for, or null when none does.
function codeRow(signin, now, id, what) {
  const pending = signin.pending || {};
  const uri = githubLink(pending.verification_uri);
  if (typeof pending.user_code !== "string" || !/^[A-Z0-9-]{1,16}$/.test(pending.user_code) || !uri || !(Number(pending.expires) > now)) return null;
  return { id, label: "Enter this code on GitHub", code: pending.user_code, fix: "Open GitHub", action: "githubOpen", url: uri,
           detail: `Fix: open GitHub and enter the code to sign the deck in${what}. The deck waits for it.` };
}

/** @param {any} own POST /api/signin/board @param {number} now The code its sign-in waits for, as a row. */
const boardCode = (own, now) => codeRow(own || {}, now, "github-board-code", " for your Projects boards");

// A personal account's own Projects boards take a sign-in of their own (GET /api/signin/board, `own`). The row is an
// offer, as the issues of the account's repositories make a board without it, until GitHub ends a sign-in there was.
// An offer the user put away for that owner (`putAway`) is not made again.
function ownBoardRow(r, own, now, putAway) {
  if (!own || typeof own !== "object") return null;
  const code = boardCode(own, now);
  if (code) return code;
  if (own.signed_in && !own.error) return null;
  const row = { id: `github-user_board-${r.owner}`.replace(/[^A-Za-z0-9_-]/g, "-"), action: "githubBoard", problem: "user_board", owner: r.owner,
                account: String(r.account || "") };
  const why = saidFirst(own.error);
  if (own.signed_in) { // a wider one asked for since, say: the one before still works
    return { ...row, optional: true, label: `The new sign-in for ${r.owner}'s Projects boards was not kept`, fix: "Sign in again",
             detail: `${why}The deck keeps the sign-in it had.` };
  }
  if (own.expired) {
    return { ...row, label: `The sign-in for ${r.owner}'s Projects boards ended`, fix: "Sign in again",
             detail: `${why}Fix: sign in again, or paste a token. Until then the board is made of the repository's issues.` };
  }
  if (putAway.includes(r.owner.toLowerCase())) return null;
  return { ...row, optional: true, label: `${r.project}: ${r.owner} is a personal account`, fix: "Use its Projects board",
           also: { fix: "Keep the issues board", action: "githubKeepIssues" },
           detail: `${why}A GitHub App cannot reach a Projects board that a personal account owns, so its board is made of the ` +
                   "repository's issues. To use the account's own Projects boards, sign in for them, paste a token, or move the board to an organization." };
}

function signInRow(signin, access, now) {
  const code = codeRow(signin, now, "github-code", "");
  if (code) return code;
  const lapsing = signin.signed_in && Number(signin.refresh_expires) > 0 && signin.refresh_expires <= now;
  if ((access && access.expired) || lapsing) { // a check made before then offers no fix beside it
    return { id: "github-expired", label: "The GitHub sign-in expired", fix: "Sign in again", action: "githubSignIn",
             detail: `${saidFirst(access && access.error)}Fix: sign in to GitHub again.` };
  }
  if (!signin.signed_in) {
    return { id: "github-signin", label: "Not signed in to GitHub", fix: "Sign in to GitHub", action: "githubSignIn",
             detail: `${saidFirst(signin.error)}Fix: sign in, then enter the code GitHub asks for.` };
  }
  if (access && access.error) {
    return { id: "github-unchecked", label: "The GitHub App's access was not checked", fix: "Check again", action: "githubCheck",
             detail: `${saidFirst(access.error)}Fix: check again once GitHub answers.` };
  }
  return null;
}

// With no GitHub App set, a sign-in can only fail: Setup offers the App first, and the sign-in waits for it. Its
// fix has the deck create the App on GitHub. A kept sign-in that ran out waits too.
const NO_APP = { id: "github-app", label: "No GitHub App yet", fix: "Create GitHub App", action: "githubCreateApp",
                 detail: "The deck signs in to GitHub with your account's own GitHub App, and none is set. " +
                         "Fix: create it on GitHub from here, tick Enable Device Flow in its settings, then install it." };

function noAppRows(first) {
  const expired = first && first.id === "github-expired";
  return [{ ...NO_APP }, { id: expired ? first.id : "github-signin", label: expired ? first.label : "Not signed in to GitHub",
                          fix: "", detail: "Waits for the GitHub App above." }];
}

/**
 * The GitHub rows of Setup: the sign-in's, then one for each project the App cannot serve. `app` is false only
 * when the deck says no App is set; a deck that does not say is taken to have one. `known` is false until the
 * deck's sign-in has been read, when nothing can say whether a sign-in could start.
 * @param {any} signin GET /api/signin @param {any} access GET /api/signin/access
 * @param {Record<string, number>} requested @param {number} now @param {any} [own] GET /api/signin/board
 * @param {string[]} [putAway] the owners, in lower case, whose offer of a Projects board the user put away on this deck
 * @returns {{ signedIn: boolean, app: boolean, known: boolean, ownBoard?: boolean, offerBoard?: boolean, rows: { id: string, label: string, detail: string, fix: string,
 *             action?: string, url?: string, code?: string, optional?: boolean, problem?: string, owner?: string, account?: string,
 *             also?: { fix: string, action: string } }[] }}
 */
function githubModel(signin, access, requested, now, own, putAway = []) {
  if (!signin || typeof signin !== "object") return { signedIn: false, app: true, known: false, rows: [] };
  const [signedIn, app] = [Boolean(signin.signed_in), signin.app !== false];
  const first = signInRow(signin, access, now);
  if (!app && (!signedIn || (first && first.action === "githubSignIn"))) return { signedIn, app, known: true, rows: noAppRows(first) };
  /** @type {any[]} */
  const rows = first ? [first] : [];
  const expired = first && first.id === "github-expired";
  const projects = signin.signed_in && !expired && access && Array.isArray(access.projects) ? access.projects : [];
  for (const r of projects) {
    if (r && r.problem === "user_board" && typeof r.owner === "string") {
      const board = ownBoardRow(r, own, now, putAway);
      if (board && !rows.some((shown) => shown.id === board.id)) rows.push(board);
      continue;
    }
    if (!r || typeof r !== "object" || typeof r.owner !== "string" || !Object.hasOwn(GITHUB_PROBLEMS, r.problem)) continue;
    const key = githubRequestKey(access.install, r.owner);
    const asked = r.problem === "not_visible" && r.account === "Organization" && Boolean(key) &&
                  Number((requested || {})[key]) > now - REQUEST_DAYS * 86400;
    const problem = asked ? "approval_pending" : r.problem;
    const shown = GITHUB_PROBLEMS[problem](r, githubLink(access.install));
    const url = githubLink(shown.url);
    // not_selected is a repository's own problem; the deck answers the others once for each owner.
    const of = problem === "not_selected" ? String(r.project) : r.owner;
    rows.push({ ...shown, id: `github-${problem}-${of}`.replace(/[^A-Za-z0-9_-]/g, "-"), url,
                ...(url ? { action: "githubOpen" } : shown.action ? {} : { fix: "" }), problem, owner: r.owner, account: String(r.account || "") });
  }
  const offerBoard = Boolean(own) && !own.signed_in && projects.some((r) => r && r.problem === "user_board");
  return { signedIn, app, known: true, ...(own && own.signed_in ? { ownBoard: true } : {}), ...(offerBoard ? { offerBoard } : {}), rows };
}

/**
 * The install requests still worth remembering after a check of the App's access: an organization the deck says the
 * user may install the App on (not_installed), or where they now see an installation, needs no owner's approval, so
 * its request for that App is dropped; requests for other Apps stay. A check that failed or ran out says nothing of
 * installations and drops none.
 * @param {Record<string, number>} requested githubRequestKey -> epoch seconds @param {any} access GET /api/signin/access
 * @returns {Record<string, number>}
 */
function githubRequested(requested, access) {
  const kept = { ...(requested || {}) };
  if (!access || access.error || access.expired || !Array.isArray(access.projects)) return kept;
  for (const r of access.projects) {
    const key = r && r.problem !== "not_visible" ? githubRequestKey(access.install, r.owner) : "";
    if (key) delete kept[key];
  }
  return kept;
}

/**
 * What the Board section says is wrong: the problems of GET /api/boards, then why it could not list.
 * @param {any} boards GET /api/boards @param {string} [error] @returns {string[]}
 */
function boardProblems(boards, error) {
  return [...(boards && Array.isArray(boards.problems) ? boards.problems.map(String) : []), ...(error ? [error] : [])];
}

/**
 * What a change the deck announced has the extension read again: a sign-in that changed changes what the GitHub rows
 * and the board list say, so both are read again; `boards` reads the board list, a board topic that board, and any
 * other topic the state.
 * @param {string[]} topics @returns {{ github: boolean, boards: boolean, state: boolean, board: string[] }}
 */
function heardReads(topics) {
  const all = topics.includes("*");
  const signin = all || topics.includes("signin");
  return { github: signin, boards: signin || topics.includes("boards"), state: all || topics.some((topic) => !topic.startsWith("board:")),
           board: all ? ["*"] : topics.filter((topic) => topic.startsWith("board:")).map((topic) => topic.slice("board:".length)) };
}

// The boards a picker offers: the open ones from GET /api/boards.
function boardChoices(answer) {
  const listed = answer && Array.isArray(answer.boards) ? answer.boards : [];
  return listed.filter((b) => b && !b.closed && typeof b.key === "string")
    .map((b) => ({ key: b.key, title: String(b.title || b.key), source: boardSource(b) }));
}

// What a board says of the items its sign-in may not read, from GET /api/board's `hidden`, and whether a sign-in that
// covers private repositories would show them; null when there are none. On a board read in part (`partial`) more may
// lie past what was read.
/** @param {any} hidden @param {boolean} [partial] @returns {{ text: string, widen: boolean } | null} */
function boardHidden(hidden, partial) {
  const count = hidden && Number.isInteger(hidden.count) ? hidden.count : 0;
  if (count < 1) return null;
  const items = count === 1 ? "1 item from a private repository" : `${count} items from private repositories`;
  return { text: `${partial ? "At least " : ""}${items} can't be shown`,
           widen: hidden.widen === true };
}

// Where a board's cards come from: a GitHub Project, "acme #7", or the issues of a personal account's repository,
// whose board's number is repo:<name>.
function boardSource(project) {
  const { owner = "", number = "", repos } = project || {};
  if (!String(number).startsWith("repo:")) return `${owner} #${number}`;
  return `Issues of ${Array.isArray(repos) && repos[0] ? repos[0] : `${owner}/${String(number).slice("repo:".length)}`}`;
}

/**
 * The sidebar's snapshot: the deck, its task sections as cards, and the board picker.
 * @param {Parameters<typeof deckModel>[0] & { boards?: any, board?: string, boardsError?: string,
 *          github?: ReturnType<typeof githubModel> }} input
 */
function sidebarModel(input) {
  const { state, boards, board, boardsError, github } = input;
  const choices = boardChoices(boards);
  const deck = deckModel(input);
  const signedIn = state && github ? github : { signedIn: false, app: true, known: false, rows: [] };
  return {
    deck: { ...deck, setup: [...deck.setup, ...signedIn.rows] },
    github: { signedIn: signedIn.signedIn, app: signedIn.app !== false, known: Boolean(signedIn.known),
              ...(signedIn.ownBoard ? { ownBoard: true } : {}), ...(signedIn.offerBoard ? { offerBoard: true } : {}) },
    sections: state ? taskSections(state.tasks).map((section) => ({ ...section, tasks: section.tasks.map(taskCard) })) : [],
    needs: state ? needsCount(state) : 0,
    boards: choices,
    board: choices.some((b) => b.key === board) ? board : choices.length ? choices[0].key : "",
    boardProblems: boardProblems(boards, boardsError),
    projects: state && Array.isArray(state.projects) ? state.projects.length : 0,
    projectNames: state && Array.isArray(state.projects) ? state.projects.map((p) => p.name) : [],
  };
}

const SIDEBAR_COMMANDS = new Set(["ready", "start", "stop", "restart", "forceStop", "showLog", "doctor", "addProject", "reinstall", "openSettings",
  "pause", "resume", "refresh", "newTask", "openBoard", "pickBoard", "openTask", "act", "attach", "openPullRequest", "openWorktree",
  "trustFolder", "createLabels", "githubSignIn", "githubSignOut", "githubCheck", "githubOpen", "githubCreateApp",
  "githubBoard", "githubBoardSignOut", "githubKeepIssues"]);
const TASK_COMMANDS = new Set(["openTask", "act", "attach", "openPullRequest", "openWorktree"]);

// A message from the sidebar's webview, checked: a task it names must be in the state the extension
// read, and allow what is asked of it; a board must be one the deck listed. Returns the message as
// used, with the task itself, or null.
/** @param {{ tasks?: any[], boards?: any, setup?: any[], github?: any[] }} known @returns {any} */
function sidebarMessage(message, known) {
  if (!message || typeof message !== "object" || !SIDEBAR_COMMANDS.has(message.command)) return null;
  const { command } = message;
  if (command === "githubOpen") {
    const row = (known.github || []).find((r) => r.id === message.id && githubLink(r.url));
    return row ? { command, row } : null;
  }
  if (command === "githubKeepIssues") {
    const row = (known.github || []).find((r) => r.id === message.id && r.also && r.also.action === command);
    return row ? { command, row } : null;
  }
  if (command === "trustFolder" || command === "createLabels") {
    const check = (known.setup || []).find((row) => row.action === command && row.id === message.id);
    return check ? { command, check } : null;
  }
  if (command === "openBoard" || command === "pickBoard") {
    const key = typeof message.key === "string" ? message.key : "";
    if (!key) return command === "openBoard" ? { command, key: "" } : null;
    return boardChoices(known.boards).some((b) => b.key === key) ? { command, key } : null;
  }
  if (!TASK_COMMANDS.has(command)) return { command };
  const task = validTaskId(message.id) ? (known.tasks || []).find((t) => t.id === Number(message.id)) : null;
  if (!task) return null;
  if (command === "act") {
    return typeof message.action === "string" && Object.hasOwn(TASK_ACTIONS, message.action)
      && (task.actions || []).includes(message.action) ? { command, task, action: message.action } : null;
  }
  if (command === "attach") return task.attachable && validSession(task.session_id) ? { command, task } : null;
  if (command === "openPullRequest") return pullRequest(task.pr) ? { command, task } : null;
  if (command === "openWorktree") return task.worktree ? { command, task } : null;
  return { command, task };
}

// The board (board.js and media/board.js): GitHub Project items as GET /api/board returns them.

const RUN_KINDS = ["research", "dev", "decision"];
const RUN_LABELS = { research: "Research", dev: "Implement", decision: "Decision" };
// The labels Run puts on a card by default; the deck's own, from config.toml's [labels], come with the board.
const KIND_LABELS = { research: "kind:research", dev: "kind:implementation", decision: "kind:decision" };
const BOARD_TITLE_LIMIT = 256;
const BOARD_BODY_LIMIT = 65536;
const DONE_SHOWN = 20; // the finkydeck.doneShown setting's default
const LANE_DONE_SHOWN = 3; // the finkydeck.laneDoneShown setting's default
const PHASES = [0, 1, 2, 3, 4, 5, 6];

// What a card is: an epic (it has sub-issues), or which kind label it carries, as the deck read it from
// its [labels] (research, implementation, spike or decision). A row without a kind is named by its
// kind: label.
function cardKind(row) {
  if (row && row.sub && row.sub.total) return "epic";
  if (row && typeof row.kind === "string") return /^[a-z]{1,20}$/.test(row.kind) ? row.kind : "";
  const label = ((row && row.labels) || []).find((l) => typeof l === "string" && l.startsWith("kind:"));
  return label ? label.slice("kind:".length) : "";
}

const ASSIGNEES = ["", "me", "unassigned"];
const EPIC_KEY = /^[A-Za-z0-9_.-]{1,100}\/[A-Za-z0-9_.-]{1,100}#[0-9]{1,10}$/;

// An epic is named by its repository and number, "owner/repo#7": on a board of several repositories,
// org/a#7 and org/b#7 are two epics. A parent read before the deck named its repository is taken to be
// in the card's own repository.
function epicOf(row) {
  if (!row || !row.parent || !Number.isInteger(row.parent.number)) return "";
  const repo = row.parent.repo || row.repo;
  return repo ? `${repo}#${row.parent.number}` : "";
}
const ownKey = (row) => (row && row.repo && Number.isInteger(row.number) ? `${row.repo}#${row.number}` : "");

// The rows under each key, in the order they came, and the first row of each key. What lays a board out reads these
// rather than all its cards again for each column, band or epic.
/** @template T, K @param {T[]} rows @param {(row: T) => K} keyOf @returns {Map<K, T[]>} */
function groupBy(rows, keyOf) {
  const groups = new Map();
  for (const row of rows) {
    const key = keyOf(row), group = groups.get(key);
    if (group) group.push(row);
    else groups.set(key, [row]);
  }
  return groups;
}
/** @template T, K @param {T[]} rows @param {(row: T) => K} keyOf @returns {Map<K, T>} */
function firstBy(rows, keyOf) {
  const first = new Map();
  for (const row of rows) if (!first.has(keyOf(row))) first.set(keyOf(row), row);
  return first;
}

// How an epic is named on the board: "#7" while every card is in one repository, "app#7" when not.
function epicLabel(repo, number, many) {
  return many ? `${String(repo).split("/").pop()}#${number}` : `#${number}`;
}
const manyRepos = (rows) => new Set(rows.flatMap((row) => [row.repo, row.parent && row.parent.repo]).filter(Boolean)
  .map((r) => String(r).toLowerCase())).size > 1;

// The epics a new issue can go under: the issues on this board with sub-issues.
function epicOptions(rows) {
  const all = Array.isArray(rows) ? rows : [];
  const many = manyRepos(all);
  return all.filter((row) => row.type === "ISSUE" && row.sub && row.sub.total && ownKey(row))
    .map((row) => ({ item: row.item, key: ownKey(row), repo: row.repo, number: row.number, title: row.title,
                     label: epicLabel(row.repo, row.number, many) }))
    .sort((a, b) => a.key.localeCompare(b.key, "en", { numeric: true }));
}

// What the board's cards are grouped by: "status", its columns alone; "epic", a band of columns per parent epic; or
// "area", a band per option of the board's area field.
const GROUPS = ["status", "epic", "area"];
// An area's band is named by its option's id, and No area's by none, so neither is taken for an epic's or No epic's.
const AREA = "area:";
const LANE_KEY = new RegExp(`^${AREA}[\\w-]{0,100}$|^none$|${EPIC_KEY.source}`);
const laneKeys = (raw) => [...new Set((Array.isArray(raw) ? raw : []).filter((key) => typeof key === "string" && LANE_KEY.test(key)))];

// The bands collapsed on each board, by its key, and in each grouping that has bands. Of too many, the ones collapsed
// last are kept, so that a toggle always takes effect. They are the board's own, as No epic and No area are named alike
// on every board.
// A board is read up to 5,000 items, but a card created since can add a band before the next full read, so twice that
// many are kept.
const COLLAPSED_BANDS = 10000, COLLAPSED_BOARDS = 10;
/** @returns {Record<string, { epic: string[], area: string[] }>} */
function collapsedBands(raw) {
  const own = (held, group) => laneKeys(held && held[group]).slice(-COLLAPSED_BANDS);
  return Object.fromEntries(Object.entries(raw && typeof raw === "object" ? raw : {}).filter(([board]) => BOARD_KEY.test(board))
    .map(([board, held]) => /** @type {[string, { epic: string[], area: string[] }]} */ ([board, { epic: own(held, "epic"), area: own(held, "area") }]))
    .filter(([, { epic, area }]) => epic.length || area.length).slice(-COLLAPSED_BOARDS));
}

// The board's filters that take several values. Each holds a list, with "" for the cards that have none: no area, no epic.
// `stands` names places of STANDS, and has no "": a card in none of them is no open ticket, or one already worked.
const LISTS = ["status", "stands", "kind", "type", "priority", "area", "milestone", "epic"];
// A value is not cut short, as a part of a name would match none. Nor is a list cut to a count: a tab carries its filters
// from board to board, so a cut would drop a value ticked on another board.
const namesIn = (raw) => [...new Set((Array.isArray(raw) ? raw : []).filter((name) => typeof name === "string"))];

// The board's filter as kept in the webview's state: only known keys, short text. An older build kept one kind, priority,
// milestone and epic, each as a string, "" for any: that is read as a list of one, or of none. It kept the grouping as
// `lanes`, on or off: that is read where no `group` says better, and still written, so that a tab saved by this build
// opens grouped the same in that one.
function boardFilter(raw) {
  const text = (key) => (raw && typeof raw[key] === "string" ? raw[key].trim().slice(0, 200) : "");
  const list = (key) => namesIn(raw && (raw[key] && typeof raw[key] === "string" ? [raw[key]] : raw[key]));
  const group = raw && GROUPS.includes(raw.group) ? raw.group : raw && raw.lanes === true ? "epic" : "status";
  return { q: text("q"), assignee: ASSIGNEES.includes(text("assignee")) ? text("assignee") : "",
           status: list("status"), stands: list("stands").filter((place) => Object.hasOwn(STANDS, place)), kind: list("kind"), type: list("type"),
           priority: list("priority"), area: namesIn(raw && raw.area), milestone: list("milestone"), epic: list("epic").filter((key) => !key || EPIC_KEY.test(key)),
           group, lanes: group === "epic", allDone: Boolean(raw && raw.allDone === true),
           laneDone: laneKeys(raw && raw.laneDone).slice(0, 100), collapsed: collapsedBands(raw && raw.collapsed),
           finished: Boolean(raw && raw.finished === true), readiness: Boolean(raw && raw.readiness === true),
           showDone: !(raw && raw.showDone === false), compact: Boolean(raw && raw.compact === true), needs: Boolean(raw && raw.needs === true) };
}

// The part of a board's filter that lays the cards out rather than choosing among them: the choices under View.
function boardDisplay(filter) {
  const { group, lanes, readiness, showDone, compact } = boardFilter(filter);
  return { group, lanes, readiness, showDone, compact };
}

function keepsCard(row, f, viewer) {
  const me = String(viewer || "").toLowerCase();
  const assignees = (row.assignees || []).map((a) => String(a).toLowerCase());
  return (!f.q || `#${row.number || ""} ${row.title || ""}`.toLowerCase().includes(f.q.toLowerCase()))
    && (f.assignee !== "me" || (Boolean(me) && assignees.includes(me)))
    && (f.assignee !== "unassigned" || !assignees.length)
    && f.matches.every((matches) => matches(row));
}

// Whether the board can be grouped by area, and a new issue given one. A field that is also the Status cannot: a move in
// a band would change the card's band with its Status.
const groupsByArea = (fields) => Boolean(fields && fields.area && fields.area.id !== (fields.status || {}).id);

const epicCards = (rows) => rows.filter((row) => row.sub && row.sub.total && ownKey(row));

// The values this board has for each filter that takes several, beside "" for none.
/** @param {any[]} rows @param {any} fields @returns {{ status: string[], stands: string[], kind: string[], type: string[], priority: string[], area: string[], milestone: string[], epic: string[] }} */
function filterValues(rows, fields) {
  const distinct = (pick) => [...new Set(rows.map(pick).filter(Boolean))].sort();
  const names = (field) => [...new Set(((field && field.options) || []).map((o) => o.name))];
  // An epic is also one by its own card, though none of its sub-issues is on the board.
  const epic = [...new Set([...distinct(epicOf), ...epicCards(rows).map(ownKey)])].sort();
  // Every place, whether or not a ticket stands there now: one set aside when its last ticket left would show every card.
  return { status: names(fields && fields.status), stands: Object.keys(STANDS), kind: distinct(cardKind), type: distinct((row) => row.issue_type), priority: names(fields && fields.priority), area: names(fields && fields.area), milestone: distinct((row) => row.milestone), epic };
}

// A ticket someone works already: a deck task, or an open pull request made in or outside the deck.
const worked = (row) => Boolean(row.task) || (row.prs || []).some((p) => p && p.state === "OPEN");
// Worked, or its Status says so: By readiness has it under Working.
const working = (row) => worked(row) || /progress|review/i.test(String(row.status || ""));

// Whether a Status column is a Done one, by its name.
const isDoneName = (name, doneStatus) => ["done", mergedStatus(doneStatus)].includes(String(name || "").trim().toLowerCase());

// The places of STANDS that By readiness has columns for. It puts a finished or working card under Done or Working,
// so such a card stands in none of them; Guarded and Waits for the owner say what label it has, whatever its column.
const SCHEDULED = ["ready", "blocked", "parked", "untriaged"];

// The part of a saved filter that applies to a board with these `values`: a value it does not have, such as a renamed
// area or a milestone its last card has left, would hide cards with nothing to say why, so it is set aside, and
// media/board.js names it above the board. So is grouping by area on a board that cannot group by it. `matches` has a test
// of a card for each list in force: the card has one of its values, or none of the board's where the list has "".
function filterInForce(saved, values, fields, doneStatus) {
  const named = (field) => new Map(((field && field.options) || []).map((o) => [o.id, o.name]));
  const areas = named(fields && fields.area), priorities = named(fields && fields.priority), statuses = named(fields && fields.status);
  // A card is told by its option's id, as the name it was read with may be from before a rename. An epic is in its own
  // choice, beside its parent's.
  const unscheduled = (row) => working(row) || row.state === "CLOSED" || row.state === "MERGED" || isDoneName(statuses.get(row.status_id), doneStatus);
  const stands = (row) => Object.keys(STANDS).filter((place) => STANDS[place](row) && !(SCHEDULED.includes(place) && unscheduled(row)));
  const read = { status: (row) => [statuses.get(row.status_id)], stands,
                 kind: (row) => [cardKind(row)], type: (row) => [row.issue_type], priority: (row) => [priorities.get(row.priority_id) || row.priority], area: (row) => [areas.get(row.area_id)],
                 milestone: (row) => [row.milestone], epic: (row) => [epicOf(row), ownKey(row)] };
  /** @type {Record<string, string[]>} */
  const lists = {};
  const matches = [];
  for (const key of LISTS) {
    const known = new Set(values[key]);
    const none = known.size > 0 || Boolean(key === "area" && fields && fields.area);
    const wanted = new Set(saved[key].filter((value) => (value ? known.has(value) : none)));
    lists[key] = [...wanted];
    const holds = (row) => {
      const own = read[key](row).filter((value) => known.has(value));
      return own.length ? own.some((value) => wanted.has(value)) : wanted.has("");
    };
    if (wanted.size) matches.push(holds);
  }
  return { ...saved, ...lists, matches, ...(saved.group === "area" && !groupsByArea(fields) ? { group: "status" } : {}) };
}

const newestFirst = (a, b) => String(b.updated || "").localeCompare(String(a.updated || ""));

// Where an open ticket stands, as the deck read it (row.flow): ready ones first in a column, then the
// rest, then blocked ones with the fewest open blockers first, then parked. A row without a flow ranks with the rest.
// A closed issue's flow says only needs_owner, and has no state: it is not an open ticket's.
const flowOf = (row) => (row && row.flow && typeof row.flow.state === "string" ? row.flow : null);
const openBlockers = (row) => {
  const flow = flowOf(row);
  if (!flow) return 0;
  return (flow.blockers || []).filter((b) => b && b.state !== "CLOSED").length + (flow.untracked || []).length + (flow.unreadable || 0);
};
// Where a ticket stands for the board: its label's state, except that one labelled ready whose Blocked by
// line or links on GitHub still name a blocker not known to be closed, or work with no ticket, stands as
// blocked, as Run ready treats it. "" for a ticket with none of the labels, null for anything that is not an open ticket.
function standing(row) {
  const flow = flowOf(row);
  if (!flow) return null;
  return flow.state === "ready" && openBlockers(row) ? "blocked" : String(flow.state || "");
}
function flowRank(row) {
  const state = standing(row);
  return state === "ready" ? 0 : state === "blocked" ? 2 : state === "parked" ? 3 : 1;
}

// What an epic's band says about its open tickets, from every card under it whatever the filter hides:
// how many are ready (and not yet worked), blocked, guarded and worked by a deck task, and `batch`, the
// tickets Run ready would start (the deck's flow.batch, none a task works yet), and `left`, the open sub-issues it
// would not, each with the deck's reason (flow.why).
// The places the Stands filter names, each with its test of a card. A ticket can be in several, and a card that is no open
// ticket is in none. Ready says that it can start, as on its card: not once someone works it.
/** @type {Record<string, (row: any) => boolean>} */
const STANDS = {
  ready: (row) => standing(row) === "ready" && !worked(row),
  blocked: (row) => standing(row) === "blocked",
  parked: (row) => standing(row) === "parked",
  guarded: (row) => Boolean(flowOf(row) && flowOf(row).guarded),
  owner: (row) => Boolean(flowOf(row) && flowOf(row).needs_owner),
  untriaged: (row) => standing(row) === "",
};

// By number, then repository and item: tickets of two repositories can share a number, and Run ready's cap must cut
// them the same whatever order the rows came in.
const textOrder = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
const ticketOrder = (a, b) => a.number - b.number || textOrder(String(a.repo), String(b.repo)) || textOrder(a.item, b.item);

function laneTickets(rows) {
  const open = rows.filter((row) => flowOf(row));
  const starts = (row) => Boolean(flowOf(row)) && flowOf(row).batch === true && !worked(row);
  return {
    ready: open.filter(STANDS.ready).length,
    blocked: open.filter(STANDS.blocked).length,
    guarded: open.filter(STANDS.guarded).length,
    running: rows.filter((row) => row.task).length,
    batch: open.filter(starts)
      .sort(ticketOrder).map((row) => ({ item: row.item, number: row.number, title: String(row.title || "") })),
    left: rows.filter((row) => row.type === "ISSUE" && !["CLOSED", "MERGED"].includes(row.state) && !starts(row))
      .sort(ticketOrder).map((row) => ({ item: row.item, number: row.number, title: String(row.title || ""), why: whyNot(row) })),
  };
}

// The deck's reason, unless a task started since the board was read, or the sub-issue has its own, which has no flow.
function whyNot(row) {
  if (row.task) return `Task #${row.task.id} is already working issue #${row.number}`;
  if (row.sub && row.sub.total) return `Issue #${row.number} is an epic; start its tickets from its own card`;
  return (flowOf(row) && flowOf(row).why) || "The deck gives no reason. Restart it if it is older than the extension.";
}

// What Run ready on an epic starts: `batch`, at most READY_MOST tickets, `beyond`, how many more wait for another press,
// and `left` as laneTickets has it. The batch is the whole epic's, so each ticket's `note` says when the filter `f`
// hides it, and its milestone when that is not one filtered by or, without such a filter, the epic's. `keep` is
// every ticket Keep going has to start, uncapped: all that can start but those in `skips`, the items it never starts,
// which `batch` marks `skipped`. `unknown` says the deck cannot tell which those are (`skips` is null); `long`, that
// the batch is more than a question names.
/** @param {any} epic @param {any[]} children @param {any} f @param {string | null} [viewer] @param {string[] | null} [skips] @param {any[]} [drawn] */
function runOf(epic, children, f, viewer, skips = [], drawn = children) {
  const { batch, left } = laneTickets(children);
  const milestones = f.milestone.length ? f.milestone : [epic.milestone].filter(Boolean);
  // No ticket here has a task, so none needs you: a board showing only what does hides them all.
  const note = (row) => [!f.needs && keepsCard(row, f, viewer) ? "" : "hidden by the filter",
                         !milestones.length || milestones.includes(row.milestone || "") ? "" : row.milestone ? `milestone ${row.milestone}` : "no milestone"].filter(Boolean).join(", ");
  const skipped = new Set(skips || []), byItem = firstBy(drawn, (row) => row.item);
  const noted = batch.map((t) => ({ ...t, note: note(byItem.get(t.item)), ...(skipped.has(t.item) ? { skipped: true } : {}) }));
  const offered = noted.slice(0, READY_MOST);
  return { batch: offered, beyond: Math.max(0, batch.length - READY_MOST), keep: noted.filter((t) => !t.skipped), unknown: skips === null, left,
           long: offered.length > NAMED_MOST };
}

/**
 * runOf for an epic of the board a panel holds: `rows` as the deck last read them, which say what can start, and
 * `shown` as the board draws them, with the writes still on their way, which say what the filter hides.
 * @param {any} epic @param {{ rows?: any[], shown?: any[], fields?: any, filter?: any, viewer?: string | null, doneStatus?: string }} board @param {string[] | null} [skips]
 */
function epicRun(epic, { rows, shown = rows, fields, filter, viewer, doneStatus }, skips) {
  const [all, key] = [rows || [], ownKey(epic)];
  const under = key && epic.sub && epic.sub.total ? all.filter((r) => epicOf(r) === key) : [];
  return runOf(epic, under, filterInForce(boardFilter(filter), filterValues(shown || [], fields), fields, doneStatus), viewer, skips, shown);
}

// Grouped by epic or area and By readiness, a band has these columns in place of the Status ones, each
// shown only when it holds a card: what a deck task or an open pull request works; what can start (Ready);
// what can start once tickets now ready or working close (Next); then each later round, as long as its
// blockers' blockers go (Round 3 to 5, then Later); what waits on an issue not on this board or on work
// with no ticket or a linked issue the deck cannot read (Waits elsewhere); open issues with no readiness label; parked ones; and Done. A blocker
// under another epic, or in another area, counts like one of this band.
const READINESS = [["working", "Working"], ["ready", "Ready"], ["next", "Next"], ["round3", "Round 3"], ["round4", "Round 4"],
                   ["round5", "Round 5"], ["later", "Later"], ["elsewhere", "Waits elsewhere"], ["open", "Not triaged"],
                   ["parked", "Parked"], ["done", "Done"]];

// Which READINESS column each card goes in: (row) -> key, and `rounds(row)`, how many rounds of tickets
// must close before it can start. `rows` is every card on the board, whatever the filter hides, so a
// blocker the search leaves out, or one under another epic, still counts; `isDone` says whether a card is
// finished (closed, or in the board's Done).
function readinessOf(rows, isDone) {
  const byKey = new Map(rows.map((row) => [ownKey(row).toLowerCase(), row]));
  /** @type {Map<string, number>} */
  const levels = new Map();
  // How many rounds of tickets must close before this one can start: 0 when it is worked or ready;
  // Infinity when it is not scheduled at all: parked, with no readiness label, not a ticket (an epic), or
  // waiting on such a one, on an issue not on this board or that cannot be read, on work with no ticket, or on a
  // loop of blockers.
  const level = (row, seen) => {
    if (levels.has(row.item)) return /** @type {number} */ (levels.get(row.item));
    const flow = flowOf(row);
    let found = 0;
    if (seen.has(row.item)) return Infinity;
    if (working(row) || standing(row) === "ready") found = 0;
    else if (!flow || standing(row) !== "blocked") found = Infinity;
    else {
      if ((flow.untracked || []).length || flow.unreadable) found = Infinity;
      for (const b of flow.blockers || []) {
        if (!b || b.state === "CLOSED") continue;
        const target = byKey.get(blockerKey(row, b));
        // A linked blocker still OPEN holds the ticket though its card looks done: the card may be the older read.
        if (target && isDone(target) && !(b.state === "OPEN" && (b.sources || []).includes("github"))) continue;
        found = Math.max(found, target ? level(target, new Set([...seen, row.item])) + 1 : Infinity);
      }
    }
    levels.set(row.item, found);
    return found;
  };
  const place = (row) => {
    if (isDone(row)) return "done";
    if (working(row)) return "working";
    const state = standing(row);
    if (state === "parked") return "parked";
    if (state === "ready") return "ready";
    if (state !== "blocked") return "open";  // no readiness label (or not a ticket): not triaged
    const rounds = level(row, new Set());
    if (rounds === Infinity) return "elsewhere";
    if (rounds >= 5) return "later";
    if (rounds >= 2) return `round${rounds + 1}`;
    return "next";  // its blockers are ready or worked now, or closed and its label not moved yet
  };
  return Object.assign(place, { rounds: (row) => level(row, new Set()) });
}

const byKey = (a, b) => a.localeCompare(b, "en", { numeric: true });

// One column of a band with its cards, a Done one cut to its `cap` newest unless the band is `open` (Show all), and
// `hidden` while Show done is off.
function bandColumn(column, cards, { cap, open, showDone, keep }) {
  const rows = column.done && !open ? cards.filter((row, at) => at < cap || keep?.has(row.item)) : cards;
  return { ...column, hidden: column.done && !showDone, total: cards.length, more: cards.length - rows.length, shown: cap, open, rows };
}

/**
 * The cards split into bands by a key: one band per key in `order`, then "none" for the cards without one.
 * `keyOf` is a card's key ("" for none), `heading` what a key's band is headed by, and `holds` whether a card
 * is shown in its band at all. `columnsOf` lays out one band's cards, which keep the order of `cards`.
 * @param {any[]} cards
 * @param {{ keyOf: (row: any) => string, order: string[], heading: (key: string) => any, holds: (row: any) => boolean }} grouping
 * @param {(key: string, cards: any[]) => any[]} columnsOf
 */
function bandsBy(cards, { keyOf, order, heading, holds }, columnsOf) {
  const held = groupBy(cards.filter(holds), keyOf);
  const band = (key) => ({ key: key || "none", parent: key ? heading(key) : null, columns: columnsOf(key, held.get(key) || []) });
  return [...order, ...(held.has("") ? [""] : [])].map(band);
}

// The epics that head a band, each sub-epic after its parent: `order`, and `under`, the epic each one's band
// goes under ("" for none). `byOwn` is each card by its own key.
function epicOrder(cards, byOwn) {
  const heads = [...new Set(cards.map(epicOf).filter(Boolean))].sort(byKey);
  const known = new Set(heads);
  const under = new Map(heads.map((key) => {
    const up = epicOf(byOwn.get(key));
    return [key, known.has(up) && up !== key ? up : ""];
  }));
  const below = groupBy(heads, (key) => under.get(key));
  const order = new Set();
  const place = (parent) => (below.get(parent) || []).forEach((key) => { order.add(key); place(key); });
  place("");
  for (const key of heads) order.add(key);  // the ones not placed yet are a loop of parents
  return { order: [...order], under };
}

// Whether an epic still has open work: (key) -> true when a card under it, or under a sub-epic, is not finished.
// It is read from every card, by parent in `children`, not only those the filter shows: a search that matches one
// Done card must not fold away an epic that still has open work.
function epicOpen(children, finished) {
  const open = (key, seen) => (children.get(key) || []).some((row) => {
    const own = ownKey(row);
    return !finished(row) || (children.has(own) && !seen.has(own) && open(own, new Set([...seen, key])));
  });
  return (key) => open(key, new Set());
}

// A band's cards in READINESS columns, each in Priority order (`rank`), then fewest open blockers, then
// number; Done newest first.
function readinessColumns(cards, { place, rank, band }) {
  const placed = groupBy(cards, place);
  return READINESS.map(([id, name]) => {
    const done = id === "done";
    const rows = (placed.get(id) || []).sort(done ? newestFirst
      : (a, b) => rank(a) - rank(b) || openBlockers(a) - openBlockers(b) || (a.number || 0) - (b.number || 0));
    return bandColumn({ id: `readiness:${id}`, name, readiness: id, done }, rows, band);
  }).filter((column) => column.total);
}

// The bands to show, in order: open epics, then finished ones, which `fold` leaves out and counts in `folded`. An open
// epic whose only cards here are in a hidden column has no band.
function foldEpics(bands, under, fold) {
  // A band with no cards of its own is kept while a sub-epic's band under it has some, so the parent's
  // heading and drawer stay above it. (Only a loop of parents leaves bands with nothing to show.)
  const byId = new Map(bands.map((band) => [band.key, band]));
  const below = groupBy([...under.keys()], (key) => under.get(key));
  const shows = (id, seen, holds) => {
    const band = byId.get(id);
    if (!band || seen.has(id)) return false;
    return band.columns.some(holds) || (below.get(id) || []).some((key) => shows(key, new Set([...seen, id]), holds));
  };
  const finished = bands.filter((band) => band.finished && shows(band.key, new Set(), (c) => c.total));
  const open = bands.filter((band) => !band.finished && shows(band.key, new Set(), (c) => c.total && !c.hidden));
  return { lanes: [...open, ...(fold ? [] : finished)], folded: fold ? finished.length : 0 };
}

// How far each band is indented: under its parent's band only when that one is shown in the same group, above it.
function indentEpics(lanes, under) {
  const above = new Map();
  for (const lane of lanes) {
    const parent = above.get(under.get(lane.key));
    lane.depth = parent && parent.finished === lane.finished ? Math.min(parent.depth + 1, 3) : 0;
    above.set(lane.key, lane);
  }
}

// How a board's cards go into the columns of a band, whatever its bands are. `f` is the filter; `columns`, `columnOf`
// and `rank` are boardView's. `cards` are those the filter shows, in the order of the columns; `inDone` and `isDone` say
// whether a card is in a Done column, or is that or closed; `place` is its READINESS column over the whole board; and
// `columnsOf` lays out one band's cards. No epic (no key) keeps the Status columns.
function bandLayout(all, f, { columns, columnOf, rank, cap, keep }) {
  const doneIds = new Set(columns.filter((c) => c.done).map((c) => c.id));
  const inDone = (row) => doneIds.has(columnOf(row));
  const isDone = (row) => row.state === "CLOSED" || row.state === "MERGED" || inDone(row);
  const place = readinessOf(all, isDone);
  const columnsOf = (key, mine) => {
    const band = { cap, keep, open: f.laneDone.includes(key || "none"), showDone: f.showDone };
    if (f.readiness && key) return readinessColumns(mine, { place, rank, band });
    const byColumn = groupBy(mine, columnOf);
    return columns.map(({ id, name, done }) => bandColumn({ id, name, done }, byColumn.get(id) || [], band));
  };
  return { cards: columns.flatMap((c) => c.all), inDone, isDone, place, columnsOf };
}

// What an area's heading counts of the issues in its band, epics aside (a pull request or a draft is no ticket): those done (closed, or in Done), and the open
// ones, each of them at most once as worked, ready to start or blocked.
function areaCounts(cards, place) {
  const counts = { open: 0, ready: 0, working: 0, blocked: 0, done: 0 };
  for (const row of cards) {
    if (row.type !== "ISSUE" || cardKind(row) === "epic") continue;
    const at = place(row);
    counts[at === "done" ? "done" : "open"]++;
    if (at === "working" || at === "ready") counts[at]++;
    else if (at !== "done" && standing(row) === "blocked") counts.blocked++;
  }
  return counts;
}

// Grouped by area: a band per option of the board's area field, in the field's own order, then No area, which also has
// the cards whose option the field no longer has. Each has its name and counts in `area`; one with no card to show is
// left out. An epic is a card in the band of its own area. `layout` is what boardView gives bandLayout.
function areaBands(all, f, area, layout) {
  const { cards, place, columnsOf } = bandLayout(all, f, layout);
  const names = new Map([...((area && area.options) || []).map((o) => [AREA + o.id, o.name]), [AREA, "No area"]]);
  const keyOf = (row) => (names.has(AREA + row.area_id) ? AREA + row.area_id : AREA);
  const held = groupBy(cards, keyOf);
  const heading = (key) => ({ name: names.get(key), counts: areaCounts(held.get(key) || [], place) });
  const bands = bandsBy(cards, { keyOf, order: [...names.keys()], heading, holds: () => true }, columnsOf);
  const lanes = bands.filter((band) => band.columns.some((c) => c.total && !c.hidden))
    .map(({ parent, ...band }) => ({ ...band, parent: null, area: parent, depth: 0, finished: false, tickets: null }));
  return { lanes, folded: 0 };
}

// Grouped by epic: a band per parent epic with its progress and its open tickets' counts, and No epic last. An
// epic that heads a band is not also a card. `f` is the filter; `children`, `epics` and `layout` are boardView's.
function epicBands(all, f, { children, epics }, layout) {
  const { cards, inDone, isDone, columnsOf } = bandLayout(all, f, layout);
  const { order, under } = epicOrder(cards, firstBy(all, ownKey));
  // By readiness, a card is finished by its Done column's rule (closed, or in Done); else by Status.
  const finished = f.readiness ? isDone : inDone;
  const isOpen = epicOpen(children, finished);
  // With Done hidden a finished epic's band is folded away, so a sub-epic whose own card is still open stays a card
  // in its parent's band.
  const folded = (row) => !f.showDone && !finished(row) && !isOpen(ownKey(row));
  const holds = (row) => !under.has(ownKey(row)) || (Boolean(under.get(ownKey(row))) && folded(row));
  const epicRows = firstBy(all.filter((row) => row.sub && row.sub.total), ownKey);
  const heading = (key) => {
    const epic = epicRows.get(key);
    return { ...epics.get(key), item: epic ? epic.item : null, sub: epic ? epic.sub : null };
  };
  const bands = bandsBy(cards, { keyOf: epicOf, order, heading, holds }, columnsOf).map((band) => ({
    ...band, area: null, depth: 0,
    finished: band.parent ? !isOpen(band.key) : false,  // No epic is not an epic: it never folds
    tickets: band.parent && band.parent.item ? laneTickets(children.get(band.key) || []) : null,
  }));
  const shown = foldEpics(bands, under, !f.showDone || (!f.finished && !f.epic.length));
  indentEpics(shown.lanes, under);
  return shown;
}

// Marks the bands in `lanes` that the filter `f` has collapsed on `board`. `bands` names, by grouping, every band the board
// has, shown or not, or null where that is not known. Returns the filter to keep: without the keys of bands that are gone,
// however the board is grouped now, so that one that comes back is expanded.
function foldBands(lanes, f, board, bands) {
  const own = f.collapsed[board];
  const closed = new Set(own && own[f.group]);
  for (const lane of lanes || []) lane.collapsed = closed.has(lane.key);
  if (!own) return f.collapsed;
  const still = (group) => {
    const known = bands[group] && new Set(bands[group]);
    return known ? own[group].filter((key) => known.has(key)) : own[group];
  };
  return collapsedBands({ ...f.collapsed, [board]: { epic: still("epic"), area: still("area") } });
}

/**
 * The board as columns, one per Status option in board order (and "No status" first when a card has
 * none), with the filter applied. Cards sort by Priority, then the newest; Done shows its `doneShown`
 * newest (finkydeck.doneShown) unless allDone. Grouped by epic, each column is split by parent epic too, from
 * all the cards, not Done's cut: each lane's Done shows its `laneDoneShown` newest unless its key is in
 * laneDone; an epic that heads a lane is not also a card; and a lane with nothing outside Done is folded
 * away (counted in `folded`) unless `finished`, or the filter has epics. Grouped by area, the lanes are the
 * area field's options (areaBands), with the same cut of Done, and none is folded.
 * `doneStatus` is the Status a merge sets on this board (the deck's done_status), where a closed issue belongs: its
 * column is a Done one, as is one named Done. `done` names them. With showDone off they are still sent, `hidden`, so
 * that a card in one can be opened from a link, and finished lanes stay folded.
 * `badges` is boardBadges' for these rows. `needs` counts the cards whose task needs you among those the other filters
 * match, whether or not the filter's own `needs` then shows only them.
 * `area` says whether the board has an area field, so that its cards' areas are shown, and `byArea` whether it can be
 * grouped by them.
 * `board` is the board's key, by which the filter has its collapsed bands: such a lane is `collapsed`, with its cards
 * still sent, so that one can be opened from a link. `bands` names every epic's and every area's band, whatever the filter
 * hides and however it is grouped: null for areas the board cannot group by, and for both on a board read in `partial`,
 * whose other cards may have more. `keeps` is how many collapsed bands and boards are kept.
 * @param {any[]} rows @param {any} filter
 * @param {{ fields?: any, viewer?: string | null, doneShown?: number, laneDoneShown?: number, doneStatus?: string, keepSkips?: string[] | null, badges?: Record<string, { needs: boolean }>, keep?: Set<string>, board?: string, partial?: boolean }} context
 * A card in `keep` is drawn in its band whatever that band's Done cuts.
 */
function boardView(rows, filter, { fields, viewer, doneShown = DONE_SHOWN, laneDoneShown = LANE_DONE_SHOWN, doneStatus, keepSkips, badges = {}, keep, board = "", partial = false } = {}) {
  const cap = Number.isInteger(doneShown) && doneShown > 0 ? doneShown : DONE_SHOWN;
  const laneCap = Number.isInteger(laneDoneShown) && laneDoneShown > 0 ? laneDoneShown : LANE_DONE_SHOWN;
  // Each open ticket carries `standing` for the webview, which has no model of its own.
  const all = (Array.isArray(rows) ? rows : []).map((row) => (flowOf(row) ? { ...row, standing: standing(row) } : row));
  const statuses = (fields && fields.status && fields.status.options) || [];
  const priorities = ((fields && fields.priority && fields.priority.options) || []).map((o) => o.name);
  const many = manyRepos(all);
  const children = groupBy(all.filter(epicOf), epicOf);
  const epics = new Map([...children].map(([key, [{ parent }]]) => {
    const repo = key.slice(0, key.lastIndexOf("#"));
    return [key, { key, repo, number: parent.number, title: String(parent.title || ""), label: epicLabel(repo, parent.number, many) }];
  }));
  const distinct = (pick) => [...new Set(all.map(pick).filter(Boolean))].sort();
  const offered = filterValues(all, fields);
  const childless = epicCards(all).filter((row) => !epics.has(ownKey(row)))
    .map((row) => ({ key: ownKey(row), repo: row.repo, number: row.number, title: String(row.title || ""), label: epicLabel(row.repo, row.number, many) }));
  const values = { ...offered, epic: [...epics.values(), ...childless].sort((a, b) => byKey(a.key, b.key)) };
  // The filter handed back is the saved one, which the webview builds each change on, so a selection set aside here
  // comes back with the choices.
  const saved = boardFilter(filter);
  const f = filterInForce(saved, offered, fields, doneStatus);
  const known = new Set(statuses.map((o) => o.id));
  const matched = all.filter((row) => keepsCard(row, f, viewer));
  const needing = matched.filter((row) => badges[row.item] && badges[row.item].needs);
  const shown = f.needs ? needing : matched;
  const rank = (row) => (priorities.includes(row.priority) ? priorities.indexOf(row.priority) : priorities.length);
  const columnOf = (row) => (known.has(row.status_id) ? row.status_id : null);
  const named = [...(all.some((row) => !known.has(row.status_id)) ? [{ id: null, name: "No status" }] : []),
                 ...statuses.map((o) => ({ id: o.id, name: o.name }))];
  const byColumn = groupBy(shown, columnOf);
  const columns = named.map((column) => {
    const done = column.id !== null && isDoneName(column.name, doneStatus);
    const cards = (byColumn.get(column.id) || [])
      .sort(done ? newestFirst : (a, b) => flowRank(a) - flowRank(b) || openBlockers(a) - openBlockers(b)
        || rank(a) - rank(b) || newestFirst(a, b));
    const cut = done && !f.allDone && cards.length > cap;
    return { id: column.id, name: column.name, done, hidden: done && !f.showDone, total: cards.length, more: cut ? cards.length - cap : 0, shown: cap,
             rows: cut ? cards.slice(0, cap) : cards, all: cards };
  });
  const layout = { columns, columnOf, rank, cap: laneCap, keep };
  const { lanes, folded } = f.group === "epic" ? epicBands(all, f, { children, epics }, layout)
    : f.group === "area" ? areaBands(all, f, fields.area, layout) : { lanes: null, folded: 0 };
  const bands = {
    epic: partial ? null : [...epics.keys(), "none"],
    area: partial || !groupsByArea(fields) ? null : [...(fields.area.options || []).map((o) => AREA + o.id), AREA],
  };
  const collapsed = foldBands(lanes, f, board, bands);
  return {
    filter: { ...saved, collapsed }, bands, keeps: { bands: COLLAPSED_BANDS, boards: COLLAPSED_BOARDS }, columns: columns.map(({ all: _all, ...column }) => column), lanes, folded, done: columns.filter((c) => c.done).map((c) => c.name), subs: subIssues(all, children, statuses, doneStatus, f, viewer, keepSkips),
    blockers: blockerCards(all), repos: distinct((row) => row.repo), needs: needing.length, shown: shown.length, total: all.length, values,
    area: Boolean(fields && fields.area), byArea: groupsByArea(fields),
  };
}

// The cards a Blocked by line names, for the drawer's links: "owner/repo#n" -> { item, title }, whatever the
// filter hides. A blocker is an issue of the ticket's own repository.
function blockerCards(all) {
  const wanted = new Set(all.flatMap((row) => ((flowOf(row) || {}).blockers || [])
    .filter((b) => b && Number.isInteger(b.number) && (b.repo || row.repo)).map((b) => blockerKey(row, b))));
  /** @type {Record<string, { item: string, title: string }>} */
  const cards = {};
  for (const row of all) {
    const key = ownKey(row).toLowerCase();
    if (wanted.has(key)) cards[key] = { item: row.item, title: String(row.title || "") };
  }
  return cards;
}
// A blocker as "owner/repo#n", lowercased: its own repository when the Blocked by line named one, else the ticket's.
const blockerKey = (row, b) => `${String(b.repo || row.repo || "").toLowerCase()}#${b.number}`;

// The Status a merge sets, lowercased: "done" from a deck that does not send it.
const mergedStatus = (name) => ((typeof name === "string" && name.trim()) || "Done").toLowerCase();

// Each epic's sub-issues on this board, for its drawer: epic item id -> { epic, rows }, whatever the filter
// or Done's cut hides, so a click on one opens its card. Open ones first, in Status order, then by number;
// closed ones last, newest first. `children` is the cards under each epic's key. `missing` counts the sub-issues
// GitHub has that are not on this board.
// `closedEarly` marks a closed issue whose card is not in `doneStatus` (the board's merged Status, "Done"
// from a deck that does not send it): a Status a pull request's link moved back.
function subIssues(all, children, statuses, doneStatus, f, viewer, skips) {
  const done = mergedStatus(doneStatus);
  const order = new Map((statuses || []).map((o, i) => [o.id, i]));
  const isClosed = (row) => row.state === "CLOSED" || row.state === "MERGED";
  /** @type {Record<string, { epic: any, rows: any[], missing: number, run: any }>} `run` is runOf's */
  const subs = {};
  for (const epic of all) {
    const key = ownKey(epic);
    if (!key || !epic.sub || !epic.sub.total) continue;
    const rows = (children.get(key) || []).slice().sort((a, b) => Number(isClosed(a)) - Number(isClosed(b))
      || (isClosed(a) ? newestFirst(a, b) : (order.get(a.status_id) ?? -1) - (order.get(b.status_id) ?? -1) || a.number - b.number));
    subs[epic.item] = { epic, run: runOf(epic, rows, f, viewer, skips), missing: Math.max(0, epic.sub.total - rows.length),
                        rows: rows.map((row) => ({ ...row, closedEarly: isClosed(row) && String(row.status || "").toLowerCase() !== done })) };
  }
  return subs;
}

/**
 * A layout as the message to the webview carries it: each card once, in `cards` by its item, and its item alone in each
 * place that shows it, for media/board.js to put back. An epic's sub-issues name in `early` those closed early.
 * @param {ReturnType<typeof boardView>} view
 */
function packBoard(view) {
  /** @type {Record<string, any>} */
  const cards = {};
  const items = (rows) => rows.map((row) => {
    cards[row.item] ??= row;
    return row.item;
  });
  const packed = (columns) => columns.map((column) => ({ ...column, rows: items(column.rows) }));
  const columns = packed(view.columns), lanes = view.lanes && view.lanes.map((lane) => ({ ...lane, columns: packed(lane.columns) }));
  const subs = Object.fromEntries(Object.entries(view.subs).map(([item, { epic, rows, ...sub }]) => {
    items([epic]);
    const early = rows.filter((row) => row.closedEarly).map((row) => row.item);
    return [item, { ...sub, early, rows: items(rows.map(({ closedEarly: _early, ...row }) => row)) }];
  }));
  return { ...view, cards, columns, lanes, subs };
}

// What a task that looks busy waits for, or "". The deck warns about a working task only while it waits on a usage
// limit or on you; the task a board row was read with says the limit itself, as it has no tone.
function pausedLabel(task) {
  if (task.waiting) return "";
  if (task.state === "working" && (task.tone === "warn" || task.rate_limited)) return "Rate limited";
  return task.state === "reviewing" && task.review_hold ? "Review waits" : "";
}

// Which open deck task works each card, from the latest /api/state, so a card's badge follows the
// task without reading the board again: item id -> { id, state, label, tone, ... }. tone is ui.css's:
// "run" (a pulse), "ask" (it waits on you), "good" (ready or a PR open), "idle" (queued). For the drawer, `status`
// is the deck's line on where the task stands, with why it waits and until when; `wait`, what the queue waits for
// while the task is in the queue (its own queue_reason); `attach`, whether its session can be opened now; `needs`,
// whether it needs you, which its tone does not say. `tasks` is null until the deck's are read: a card's task is then
// the one the board was read with.
function boardBadges(rows, tasks) {
  /** @type {Record<string, { id: number, state: string, label: string, tone: string, status: string, wait: string, waiting: boolean, attach: boolean, needs: boolean }>} */
  const badges = {};
  const open = (tasks || []).filter((t) => !FINISHED.has(t.state));
  const byId = firstBy(open, (t) => t.id);
  const byIssue = new Map([...groupBy(open, (t) => t.project)].map(([project, own]) => [project, firstBy(own, (t) => t.issue)]));
  for (const row of rows || []) {
    const task = !tasks ? row.task : (row.task && byId.get(row.task.id)) || (row.project && byIssue.get(row.project)?.get(row.number));
    if (!task) continue;
    const paused = pausedLabel(task);
    const tone = task.waiting || ["held", "answered"].includes(task.state) ? "ask"
      : paused ? "idle" : task.state === "working" || CHECKING.has(task.state) ? "run"
        : ["ready", "pr_open"].includes(task.state) ? "good" : "idle";
    const label = task.waiting ? "Waits on you" : paused || task.state_label || task.state;
    badges[row.item] = { id: task.id, state: task.state, label, tone, status: task.status || label, wait: (task.state === "queued" && task.queue_reason) || "",
                         waiting: Boolean(task.waiting), attach: Boolean(task.attachable && validSession(task.session_id)), needs: needsYou(task) };
  }
  return badges;
}

// The tasks the board's rows name that have ended since it was read: each row's actions are still the ones the deck
// allowed with that task open, so only reading the board again says what it allows now.
function endedTasks(rows, tasks) {
  const ended = new Set((tasks || []).filter((t) => FINISHED.has(t.state)).map((t) => t.id));
  return rows.filter((row) => row.task && ended.has(row.task.id)).map((row) => row.task.id);
}

// The rows with the deck task that now works each card, by its badge: one started since the board was read counts before
// it is read again. The deck starts no second task on such a card, so the runs and the spec its row allowed go.
function workedRows(rows, badges) {
  return rows.map((row) => {
    const badge = badges[row.item];
    if (!badge) return row;
    return { ...row, task: row.task && row.task.id === badge.id ? row.task : { id: badge.id, state: badge.state },
             actions: (row.actions || []).filter((name) => name !== "spec" && !RUN_KINDS.includes(name)) };
  });
}

// The repositories a card may be created in: the board's, whose issues a deck project works. A public
// project's issues live in its issues_repo (p.issues), never in its own repository.
function createRepos(project, projects) {
  const ours = new Set((projects || []).map((p) => String(p.issues || p.repo || "").toLowerCase()).filter(Boolean));
  return ((project && project.repos) || []).filter((repo) => ours.has(String(repo).toLowerCase()));
}

const optionIds = (field) => new Set(((field && field.options) || []).map((o) => o.id));

// The question before a new issue is made: `body` is boardCreate's, `names` its column, the board's title and the area
// chosen, if any, and `places` where the run it starts would work.
/** @param {any} body @param {{ status: string, board: string, area: string | null }} names @param {any[]} places */
function boardCreateConfirm(body, { status, board, area }, places) {
  return `"${body.title}" goes in ${status} on ${board}${area ? `, in the area ${area}` : ""}` +
    (body.start ? `, and then runs as ${RUN_LABELS[body.start].toLowerCase()}: that assigns it to you and queues its task.${runPlaces(places)}` : ".");
}

// The add form, checked as the deck checks it (board.create): field errors, or the body for POST /api/board/item.
/** @param {any} form @param {{ rows: any[], fields: any, repos: string[], key: string }} context
 *  @returns {{ errors: Record<string, string>, body: any }} */
function boardCreate(form, { rows, fields, repos, key }) {
  const text = (name) => (form && typeof form[name] === "string" ? form[name] : "");
  /** @type {Record<string, string>} */
  const errors = {};
  const title = text("title").trim();
  const repo = (repos || []).find((r) => r.toLowerCase() === text("repo").toLowerCase());
  if (!title) errors.title = "Give the issue a title";
  else if (title.length > BOARD_TITLE_LIMIT) errors.title = `Keep the title to ${BOARD_TITLE_LIMIT} characters`;
  if (!repo) errors.repo = (repos || []).length ? "Choose a repository" : "No deck project works a repository on this board";
  if (text("body").length > BOARD_BODY_LIMIT) errors.body = `Keep the description to ${BOARD_BODY_LIMIT.toLocaleString("en")} characters`;
  if (text("kind") && !RUN_KINDS.includes(text("kind"))) errors.kind = "Choose research, implementation or decision";
  if (text("priority") && !optionIds(fields && fields.priority).has(text("priority"))) errors.priority = "Choose one of the board's priorities";
  if (text("status") && !optionIds(fields && fields.status).has(text("status"))) errors.status = "Choose one of the board's columns";
  if (text("area") && !groupsByArea(fields)) errors.area = "This board has no area field now: choose No area to create the issue without one";
  else if (text("area") && !optionIds(fields.area).has(text("area"))) errors.area = "Choose one of the board's areas";
  // A personal account's board can name its Priority field as its area field, which holds one option for both.
  else if (text("area") && text("priority") && fields.priority && fields.area.id === fields.priority.id && text("area") !== text("priority")) {
    errors.area = "Area and Priority are the same field on this board: choose the same in both, or in one";
  }
  const parent = text("parent") ? (rows || []).find((r) => r.item === text("parent") && r.type === "ISSUE") : null;
  if (text("parent") && !parent) errors.parent = "Choose an epic on this board";
  if (!["", "research", "dev"].includes(text("start"))) errors.start = "Start it as research or implementation, or not now";
  const [owner, number] = String(key || "").split("/");
  const body = Object.keys(errors).length ? null : {
    owner, number: /^[0-9]+$/.test(number) ? Number(number) : number, repo, title, body: text("body"), kind: text("kind") || text("start"),
    priority: text("priority") || null, parent: parent ? parent.item : null, status: text("status") || null, area: text("area") || null, start: text("start"),
  };
  return { errors, body };
}

const BOARD_COMMANDS = new Set(["ready", "refresh", "filter", "pick", "detail", "move", "priority", "area", "run", "runReady", "keepGoing", "spec", "create", "openTask",
  "attach", "openUrl", "openProject", "addProject", "widen"]);

function patched(filter, patch) {
  const { group, ...rest } = filter || {};
  // `lanes` alone says the grouping too, so the filter's own `group` must not override it.
  return { ...rest, group: patch && patch.lanes !== undefined ? undefined : group, ...patch };
}

// A message from a board's webview, checked against the board the panel holds: an item must be one of
// its rows and allow what is asked, an option one of its fields', a board one the deck listed.
/** @param {{ rows: any[], fields: any, boards?: any, repos?: string[], key?: string, hidden?: any, filter?: any, viewer?: any }} board @returns {any} */
function boardMessage(message, board) {
  if (!message || typeof message !== "object" || !BOARD_COMMANDS.has(message.command)) return null;
  const { command } = message;
  if (command === "ready" || command === "filter") {
    const group = message.filter ? message.filter.group : undefined;
    if (group !== undefined && !GROUPS.includes(group)) return null;
    // "ready" sends a tab's whole filter; "filter" only what changed, which goes over the panel's own.
    return { command, filter: boardFilter(command === "ready" ? message.filter : patched(board.filter, message.filter)) };
  }
  if (["refresh", "addProject", "openProject"].includes(command)) return { command };
  if (command === "widen") return (boardHidden(board.hidden) || { widen: false }).widen ? { command } : null;
  if (command === "pick") {
    if (typeof message.key !== "string" || !boardChoices(board.boards).some((b) => b.key === message.key)) return null;
    return { command, key: message.key, ...(Number.isInteger(message.id) && { id: message.id }) }; // the reply names the pick by it
  }
  if (command === "create") {
    const { errors, body } = boardCreate(message.form, { rows: board.rows, fields: board.fields, repos: board.repos || [], key: board.key || "" });
    return body ? { command, body } : { command, errors };
  }
  const row = typeof message.item === "string" ? (board.rows || []).find((r) => r.item === message.item) : null;
  if (!row) return null;
  const allows = (name) => (row.actions || []).includes(name);
  const fields = board.fields || {};
  if (command === "move") {
    const id = message.status_id;
    return allows("move") && (id === null || (typeof id === "string" && optionIds(fields.status).has(id)))
      ? { command, row, statusId: id } : null;
  }
  if (command === "priority" || command === "area") {
    const id = message.option;
    // Any card of a board with an area field can have an area: the deck lists no action for it.
    return (command === "area" ? fields.area : allows("priority")) && (id === null || (typeof id === "string" && optionIds(fields[command]).has(id)))
      // An area goes with the one the menu showed, which the deck compares with the card's.
      && (command !== "area" || message.from === null || typeof message.from === "string")
      ? { command, row, option: id, ...(command === "area" && { from: message.from }) } : null;
  }
  if (command === "run") return RUN_KINDS.includes(message.kind) && allows(message.kind) ? { command, row, kind: message.kind } : null;
  if (command === "runReady") {
    // An epic's Run ready: the tickets under it the deck says it starts, from the rows the panel holds.
    const { batch, beyond } = epicRun(row, board);
    return batch.length ? { command, row, tickets: batch, beyond } : null;
  }
  if (command === "keepGoing") {
    // An epic's Keep going switch: on or off, for an epic on this board only.
    return row.sub && row.sub.total && typeof message.on === "boolean" ? { command, row, on: message.on } : null;
  }
  if (command === "spec") return allows("spec") && PHASES.includes(message.phase) ? { command, row, phase: message.phase } : null;
  if (command === "detail") return { command, row };
  if (command === "openTask" || command === "attach") return row.task && validTaskId(row.task.id) ? { command, row } : null;
  // openUrl: the issue's own page, or one of its pull requests, on GitHub only.
  const pr = Number.isInteger(message.pr) ? (row.prs || []).find((p) => p.number === message.pr) : null;
  const url = message.pr === undefined ? row.url : pr ? pr.url : "";
  return /^https:\/\/github\.com\//.test(url || "") ? { command, url } : null;
}

// The run a card's drawer leads with, by the kind the card carries.
const KIND_RUNS = { research: "research", implementation: "dev", spike: "dev", decision: "decision" };

// The run to offer on the card `item` after a move to the Status option `status`, as the message its drawer would send,
// or null. Only where the move did what a Run does to the Status (`queued`, the deck's queued_status), and only for a
// fresh ticket: of a known kind, neither guarded, blocked nor parked, and worked by no task or open pull request. What
// the deck does not say, such as a Blocked by line it could not read, counts against it.
/** @param {string} item @param {string | null} status @param {any} board what boardMessage takes, and `queued` @returns {any} */
function movedRun(item, status, board) {
  const wanted = typeof board.queued === "string" ? board.queued.toLowerCase() : "";
  const queued = ((board.fields.status && board.fields.status.options) || []).find((o) => o.name.toLowerCase() === wanted);
  const row = board.rows.find((r) => r.item === item);
  if (!queued || queued.id !== status || !row || row.status_id !== status) return null;
  const flow = flowOf(row);
  const stands = standing(row);
  if (!flow || flow.guarded || worked(row) || stands === "blocked" || stands === "parked") return null;
  if (openBlockers(row) || !Array.isArray(row.blocked_by)) return null;
  return boardMessage({ command: "run", item, kind: KIND_RUNS[cardKind(row)] }, board);
}

// Where a Run of `kind` on `repo`'s issues may work, as the deck listed it with the board: [{ project, path, repo }],
// the default first. Empty from a deck that lists none, which then takes no choice either.
function runDestinations(data, repo, kind) {
  const kinds = ((data && data.destinations) || {})[String(repo || "").toLowerCase()];
  const listed = kinds && kinds[kind];
  return (Array.isArray(listed) ? listed : []).filter((d) => d && [d.project, d.path, d.repo].every((part) => typeof part === "string"));
}

const NO_PLACE = "\n\nThis deck does not say where the task works. Restart it if it is older than the extension.";

/** @param {any[]} places */
function runPlaces(places) {
  const [first, ...others] = places;
  if (!first) return NO_PLACE;
  const opens = (d) => (d.repo ? ` its pull request in ${d.repo}` : " no pull request: its project names no GitHub repository");
  return `\n\nIt works in ${first.project} (${first.path}) and opens${opens(first)}.` + others.map((d) =>
    `\n\nIf the change belongs in the private checkout, choose ${d.project} (${d.path}), with${opens(d)}. The issue is then ` +
    "labelled guarded, so that Run ready and Keep going leave it alone.").join("");
}

// Where an epic's tickets work when Run ready or Keep going starts them: always the default, one line for each.
function bulkPlaces(data, epic) {
  const under = ((data && data.items) || []).filter((r) => epicOf(r) === ownKey(epic));
  const places = [...new Set((under.length ? under : [epic]).map((r) => r.repo))].map((repo) => runDestinations(data, repo, "dev")).filter((p) => p.length);
  if (!places.length) return NO_PLACE;
  const lines = new Set(places.map(([d]) => `${d.project} (${d.path}), pull requests in ${d.repo || "no GitHub repository"}`));
  return `\n\nThey work in:\n${[...lines].join("\n")}` + (places.some((p) => p.length > 1)
    ? "\n\nGive a ticket whose change belongs in the private checkout the guarded label first, and run it from its card." : "");
}

// The notice after a move. Dropped in In progress or Done, a card can look started or shipped; only its Status was set.
const boardMoved = (name, column) => `Moved ${name} to ${column}. Only its Status changed: no task was started, accepted or merged.`;

// The question before Run on a card: it assigns the issue, may relabel it, and moves it. `labels` is the
// board's kind_labels, the deck's own label for each kind, and `places` its runDestinations.
function boardRunConfirm(row, kind, labels = KIND_LABELS, places = []) {
  const label = (labels && typeof labels[kind] === "string" && labels[kind]) || KIND_LABELS[kind];
  const relabel = (row.labels || []).includes(label) ? "" : `, labels it ${label}`;
  const guarded = flowOf(row) && flowOf(row).guarded
    ? "\n\nIt is guarded: it reaches risk limits, a broker, credentials or capital, or belongs in the private checkout. Review its pull request on its own." : "";
  return `Start a ${KINDS[kind].toLowerCase()} task on ${row.repo} #${row.number}?\n${row.title}\n\n` +
         `This assigns the issue to you on GitHub${relabel}, moves its card to the Status set for queued work ` +
         `(In progress unless FinkyDeck: Settings changes it) and queues a ${KINDS[kind]} task.${runPlaces(places)}${guarded}`;
}

// The question before Run ready on an epic: it starts each ticket listed, as its own Run would.
const READY_MOST = 50; // web.READY_MOST, the tickets one Run ready may name
const NAMED_MOST = 12; // the tickets a question names with their titles: a longer dialog may not fit the screen
function batchLines(tickets) {
  const rest = tickets.slice(NAMED_MOST).map((t) => `#${t.number}`);
  return [...tickets.slice(0, NAMED_MOST).map((t) => `#${t.number} ${t.title}${t.note ? ` (${t.note})` : ""}`),
          ...(rest.length ? [`and ${rest.length} more: ${rest.join(", ")}`] : [])].join("\n");
}
function boardReadyConfirm(epic, tickets, where = "", beyond = 0) {
  const hidden = tickets.filter((t) => /^hidden/.test(t.note || "")).length;
  const scope = `${beyond ? `These are the first ${tickets.length} of the epic's tickets that` : "These are all the epic's tickets that"} can start now, ` +
    `whatever the board's filter shows${hidden ? `; it hides ${hidden} of them` : ""}. ${beyond ? `The other ${beyond} wait for another Run ready. ` : ""}` +
    "They start as one batch: a ticket that becomes ready later waits for another Run ready, or for Keep going.";
  return `Start ${tickets.length} ready ticket${tickets.length === 1 ? "" : "s"} of ${epic.repo} #${epic.number}?\n${epic.title}\n\n` +
         `${batchLines(tickets)}\n\n${scope}\n\nEach is assigned to you on GitHub, moved to the Status set for queued work and ` +
         "queued as a Development task; at most max_parallel run at once, the rest wait. Guarded tickets, spikes and " +
         "decisions are left to their own Run. One that no longer qualifies, or that someone else took, is skipped." + where;
}

// The question before Keep going is switched on: from then on the deck starts this epic's ready tickets
// by itself, with no question each time. `run` is epicRun's: its `keep` is what there is to start now.
/** @param {any} epic @param {any} max @param {string} [where] @param {any} [run] */
function keepGoingConfirm(epic, max, where = "", run = { keep: [], unknown: false }) {
  const unread = run.unknown ? "The deck cannot read its task history, so Keep going starts nothing until it can. It then leaves out " +
    "each ticket that already had a deck task.\n" : "";
  const head = run.unknown ? "Ready now, but Keep going may leave some out:" : "Ready now:";
  const now = unread + (run.keep.length ? `${head}\n${batchLines(run.keep)}` : "No ticket can start now.");
  return `Keep going on ${epic.repo} #${epic.number}?\n${epic.title}\n\n` +
         "From now on the deck starts this epic's ready tickets by itself, as Run ready would, without asking each time: " +
         `it assigns each to you and queues it as a Development task, keeping at most ${max} of them queued or working. ` +
         "A ticket waiting for your review does not count, and you still accept and merge every pull request. Guarded " +
         "tickets, spikes and decisions are left to their own Run. Nothing starts while the deck is paused. Switch it " +
         `off on the epic's card, drawer or band.\n\n${now}\n\nIt covers the whole epic, whatever the board's filter shows, ` +
         "tickets added to it later included. It never starts one that already had a deck task." + where;
}

// What Run ready did, for the notice after it.
function boardReadySummary(answer) {
  const started = (answer && Array.isArray(answer.started) ? answer.started : []);
  const skipped = (answer && Array.isArray(answer.skipped) ? answer.skipped : []);
  const head = started.length ? `Queued ${started.length} ticket${started.length === 1 ? "" : "s"}: ${started.map((t) => `#${t.issue}`).join(", ")}.`
    : "No ticket was queued.";
  const why = skipped.slice(0, 5).map((s) => (Number.isInteger(s.number) ? `#${s.number}: ` : "") + String(s.reason || "skipped"));
  return { started: started.length, text: [head, ...(why.length ? [`Skipped ${skipped.length}: ${why.join("; ")}${skipped.length > why.length ? "; …" : ""}`] : [])].join(" ") };
}

// The question after the deck answered 409: someone else is assigned.
function takeoverConfirm(row, assignees) {
  const who = assignees.join(", ");
  return `#${row.number} is assigned to ${who}. Take it over?\n\n${assignees.length > 1 ? "They are" : `${who} is`} unassigned and you are assigned.`;
}

// The task page (a webview), from GET /api/task/<id> and /api/task/<id>/changes.

// The deck's per-task actions as web.allowed names them, and which of them the page shows as primary.
const TASK_ACTIONS = {
  cut: { label: "Cut tickets", short: "Cut tickets", primary: true },
  accept: { label: "Accept: open pull request", short: "Accept", primary: true },
  revise: { label: "Send back", short: "Send back", primary: false },
  resolve: { label: "Resolve merge conflicts", short: "Resolve", primary: true },
  fix: { label: "Fix failing checks", short: "Fix checks", primary: true },
  merge: { label: "Merge pull request", short: "Merge", primary: true },
  retry: { label: "Retry", short: "Retry", primary: false },
  close: { label: "Close task", short: "Close", primary: true },
  reject: { label: "Reject, keep branch", short: "Reject", primary: false },
};

// The page's row of decisions, from what the deck allows now, the likeliest first: what a waiting session needs, then
// what blocks a pull request ahead of merging it. The first DIRECT_ACTIONS are buttons and the others are in the More
// menu, where Reject always is. Only the first is emphasized, so that one choice stands out.
const ROW_ORDER = ["resolve", "fix", "accept", "retry", "close", "cut", "merge", "revise"];
const DIRECT_ACTIONS = 2;

function rowActions(task) {
  const attach = task.attachable && validSession(task.session_id) ? ["attach"] : [];
  const allowed = ROW_ORDER.filter((name) => (task.actions || []).includes(name));
  const row = task.waiting ? [...attach, ...allowed] : [...allowed, ...attach];
  const main = (name) => (name === "attach" ? Boolean(task.waiting) : name === "retry" || TASK_ACTIONS[name].primary);
  return [...row, ...(task.actions || []).filter((name) => name === "reject")].map((name, n) => ({
    name, label: name === "attach" ? "Attach in terminal" : TASK_ACTIONS[name].label,
    direct: n < DIRECT_ACTIONS && name !== "reject", primary: n === 0 && main(name),
  }));
}

function validTaskId(id) {
  return /^[0-9]{1,9}$/.test(String(id)) && Number(id) > 0;
}

// The tickets a research task proposes, as the deck sent them; none for a task or a deck without any.
function proposalsOf(task) {
  return task.proposals && Array.isArray(task.proposals.items) ? task.proposals.items : [];
}

// The tabs a task's page has, in order, and the one it opens on: the question while one waits, then
// the report, then the findings. The brief is always there.
function taskTabs(task) {
  const tabs = [];
  if (task.waiting && task.asked) tabs.push({ key: "question", label: "Question" });
  else if (task.state === "answered" && task.last) tabs.push({ key: "question", label: "Last message" });
  if (task.report || task.proposals) tabs.push({ key: "report", label: "Report" });
  if ((task.findings && task.findings.length) || task.review) tabs.push({ key: "findings", label: task.findings_by ? `${task.findings_by} findings` : "Findings" });
  if (task.worktree) tabs.push({ key: "changes", label: "Changes" });
  if (task.tests) tabs.push({ key: "tests", label: "Tests" });
  if (task.session_id) tabs.push({ key: "session", label: "Session output" });
  if (Array.isArray(task.attempts) && task.attempts.length) tabs.push({ key: "attempts", label: "Attempts" });
  tabs.push({ key: "brief", label: "Brief and your answers" });
  return tabs;
}

// What the page's webview is given: the task as the deck sent it, the actions it may offer, and the tabs.
function taskPage(task) {
  return {
    task,
    tabs: taskTabs(task),
    actions: rowActions(task),
    pr: pullRequest(task.pr),
    prLabel: pullLabel(task.pr),
    // Where else the page can go, each from the task's own data: pull requests its session linked
    // (a command task opens its own), and the task Cut tickets queued.
    pulls: linkedPulls(task),
    ticketsTask: validTaskId(task.tickets_task) ? Number(task.tickets_task) : null,
    worktree: Boolean(task.worktree),
    // Where each finding opens in the worktree, or null: the page links only these.
    places: (task.findings || []).map((finding) => findingPlace(finding, task.worktree)),
  };
}

function pullLabel(url) {
  const found = PULL_REQUEST.exec(pullRequest(url));
  return found ? `Pull request #${found[1]}` : "";
}

// The GitHub pull requests a task's session linked, other than its own pr, each with a label.
function linkedPulls(task) {
  const urls = Array.isArray(task.pulls) ? task.pulls.filter((url) => pullRequest(url) && url !== task.pr) : [];
  return [...new Set(urls)].map((url) => ({ url, label: pullLabel(url) }));
}

// A path inside a worktree, as the deck's file route takes it (tasks.parts_of): relative, no '..',
// no empty or '.' parts, no NUL. It is git's path, with forward slashes on every system, so on Windows a
// backslash, which would split a part there, and a colon, which names a drive or a file's other stream
// (system.path_in), are refused too. Returns the path with './' prefixes dropped, or null.
function worktreePath(value, platform = process.platform) {
  if (typeof value !== "string" || !value || value.length > 4096 || value.includes("\0") || value.startsWith("/")) return null;
  if (platform === "win32" && /[:\\]/.test(value)) return null;
  const parts = value.split("/").filter((part, n) => !(part === "." && n === 0));
  if (!parts.length || parts.some((part) => !part || part === "." || part === "..")) return null;
  return parts.join("/");
}

// Where a Codex finding points, as a worktree path and a 1-based line, or null. Codex may name the
// file from the worktree's top or by its full path inside the worktree, on Windows with either slash.
function findingPlace(finding, worktree, platform = process.platform) {
  if (!finding || typeof finding.file !== "string") return null;
  let file = finding.file.trim();
  if (localPath(file, platform)) {
    // A whole disk is no worktree.
    if (!localPath(worktree, platform) || /^([A-Za-z]:)?[\\/]+$/.test(worktree)) return null;
    file = below(file, worktree, platform) || "";
  } else if (platform === "win32") {
    file = file.replace(/\\/g, "/");
  }
  const where = worktreePath(file, platform);
  if (!where) return null;
  const line = Number.isInteger(finding.line) && finding.line > 0 ? finding.line : 1;
  return { path: where, line };
}

// The read-only documents both sides of a diff come from: finkydeck-file:/<id>/<base|work>/<path>.
// The side "empty" is the missing side of an added or deleted file: empty text, never asked of the deck.
const FILE_SCHEME = "finkydeck-file";
const FILE_SIDES = ["base", "work", "empty"];

function filePath(id, side, path) {
  const where = worktreePath(path);
  if (!validTaskId(id) || !FILE_SIDES.includes(side) || !where) return null;
  return `/${Number(id)}/${side}/${where}`;
}

function parseFilePath(uriPath) {
  const found = /^\/([0-9]{1,9})\/(base|work|empty)\/(.+)$/.exec(String(uriPath || ""));
  const where = found && worktreePath(found[3]);
  return where && validTaskId(found[1]) ? { id: Number(found[1]), side: found[2], path: where } : null;
}

// The deck route for one side of a file. Throws for a path that cannot be sent: not UTF-8 (git
// kept its bytes, which JSON carries as lone surrogates), or not inside the worktree.
function fileRoute(id, side, path) {
  const where = worktreePath(path);
  if (!where || side === "empty" || !filePath(id, side, path)) throw new Error("That is not a file inside the task's worktree");
  let encoded;
  try {
    encoded = encodeURIComponent(where);
  } catch {
    throw new Error("That file's name is not UTF-8, so VS Code can't open it; open the worktree in a new window to see it");
  }
  return `/api/task/${Number(id)}/file?side=${side}&path=${encoded}`;
}

// The two sides of a changed file, each { side, path }: the base side has the old path of a rename or
// copy. An added file has no base and a deleted one no worktree copy, so that side is empty rather than
// read: at that path the deck may now find a directory (a file replaced by one, or the reverse).
function diffSides(change) {
  const base = { side: "base", path: change.old_path || change.path };
  const work = { side: "work", path: change.path };
  if (change.status === "A") return { base: { side: "empty", path: change.path }, work };
  if (change.status === "D") return { base, work: { side: "empty", path: change.path } };
  return { base, work };
}

const CHANGE_STATUS = {
  A: { word: "added", icon: "diff-added", color: "gitDecoration.addedResourceForeground" },
  M: { word: "modified", icon: "diff-modified", color: "gitDecoration.modifiedResourceForeground" },
  D: { word: "deleted", icon: "diff-removed", color: "gitDecoration.deletedResourceForeground" },
  R: { word: "renamed", icon: "diff-renamed", color: "gitDecoration.renamedResourceForeground" },
  C: { word: "copied", icon: "diff-added", color: "gitDecoration.addedResourceForeground" },
  T: { word: "type changed", icon: "diff-modified", color: "gitDecoration.modifiedResourceForeground" },
};

// One changed file, as the page's Changes tab lists it. A file with no line counts
// is binary, a link or too large: listed, but it has no text diff.
function changeItem(change) {
  const status = CHANGE_STATUS[change.status] || { word: change.status, icon: "diff", color: undefined };
  const cut = change.path.lastIndexOf("/");
  const name = change.path.slice(cut + 1);
  const folder = cut > 0 ? change.path.slice(0, cut) : "";
  const text = change.added !== null && change.added !== undefined;
  const counts = text ? `+${change.added} −${change.removed || 0}` : "binary or not a plain file";
  const description = [folder, change.old_path ? `from ${change.old_path}` : "", counts].filter(Boolean).join(" · ");
  return { label: name, description, text, status: status.word, counts,
           tooltip: `${change.path}\n${status.word}${change.old_path ? ` from ${change.old_path}` : ""}\n${counts}`,
           icon: { id: status.icon, color: status.color } };
}

function ticketTitle(value) {
  const title = typeof value === "string" ? value.trim() : "";
  if (!title) return { error: "Give the ticket a title" };
  if (title.length > TITLE_LIMIT) return { error: `Keep the title to ${TITLE_LIMIT} characters` };
  return { title };
}

// The messages a task page's webview may send, each checked before anything acts on it. The page's
// task id is the panel's own, never the webview's. Returns the message as used, or null.
const PAGE_COMMANDS = new Set(["ready", "refresh", "act", "attach", "ticket", "copyReport", "log", "changes", "openChange",
  "openFinding", "openTicketTask", "openWorktree", "openPullRequest", "proposal"]);

/** @returns {any} */
function pageMessage(message, task) {
  if (!message || typeof message !== "object" || !PAGE_COMMANDS.has(message.command)) return null;
  const { command } = message;
  if (command === "ready") return { command };
  if (!task) return null; // nothing acts before the page has its task
  if (command === "act") {
    return typeof message.action === "string" && Object.hasOwn(TASK_ACTIONS, message.action)
      && (task.actions || []).includes(message.action) ? { command, action: message.action } : null;
  }
  if (command === "ticket") return typeof message.title === "string" ? { command, title: message.title } : null;
  if (command === "changes" || command === "log") {
    const request = Number.isSafeInteger(message.request) ? { request: message.request } : {};
    return { command, fresh: message.fresh === true, ...request };
  }
  if (command === "openChange") {
    const where = worktreePath(message.path);
    const change = where && (task.changes || []).find((c) => c.path === where);
    return change ? { command, change } : null;
  }
  if (command === "openFinding") {
    const index = message.index;
    const finding = Number.isInteger(index) && index >= 0 ? (task.findings || [])[index] : null;
    const place = finding && findingPlace(finding, task.worktree);
    return place ? { command, ...place } : null;
  }
  if (command === "proposal") {
    const { round, index, ticked, render } = message;
    const held = Number.isInteger(index) && index >= 0 && index < proposalsOf(task).length && task.proposals.round === round;
    return held && typeof ticked === "boolean" && Number.isSafeInteger(render) ? { command, round, index, ticked, render } : null;
  }
  if (command === "openTicketTask") {
    const made = (task.tickets || []).find((t) => t && validTaskId(t.task) && Number(t.task) === message.id);
    if (made) return { command, id: Number(made.task) };
    const cut = taskPage(task).ticketsTask;
    return cut !== null && cut === message.id ? { command, id: cut } : null;
  }
  if (command === "openPullRequest") {
    // No url: the task's own pr. A url: one of the pull requests its session linked, and nothing else.
    if (message.url === undefined) return pullRequest(task.pr) ? { command } : null;
    const linked = taskPage(task).pulls.find((p) => p.url === message.url);
    return linked ? { command, url: linked.url } : null;
  }
  return { command };
}

const LOG_LIMIT = 400000;

// The session a task's output is read for: a failing test or a Codex revision starts a new one.
function logSession(task) {
  return (task && typeof task.session_id === "string" && task.session_id) || "";
}

// The session output for the page: its last LOG_LIMIT characters, and whether it was cut.
// The Settings tab (settings.js and media/settings.js): config.toml, read and written by the deck's own
// `deck config get|set|remove-project`. `held` is the last `config get` answer: {schema, values, path,
// problems, boards}. The form is drawn from its schema, so a new setting needs no code here.

const SETTINGS_COMMANDS = new Set(["ready", "set", "browse", "addProject", "removeProject", "openExtensionSettings", "restart", "refresh"]);
const SETTING_SCOPES = ["deck", "project", "board_status", "board_area"];
const BOARD_KEY = /^[A-Za-z0-9][A-Za-z0-9-]{0,38}\/(?:[1-9][0-9]{0,8}|repo:[A-Za-z0-9._-]{1,100})$/;

/** @returns {any} */
function settingOf(held, scope, key) {
  const schema = held && Array.isArray(held.schema) ? held.schema : [];
  return SETTING_SCOPES.includes(scope) && typeof key === "string" ? schema.find((s) => s && s.scope === scope && s.key === key) || null : null;
}

// A value as the tab may send it: null (back to the default), or a bounded string, number, boolean or
// list of strings. The deck checks it against the schema; this only keeps out what no setting takes.
function settingShape(value) {
  if (value === null || typeof value === "boolean") return true;
  if (typeof value === "number") return Number.isFinite(value);
  if (typeof value === "string") return value.length <= 2000;
  return Array.isArray(value) && value.length <= 50 && value.every((v) => typeof v === "string" && v.length <= 1024);
}

// The boards the tab may set a Board status or a Board area for (`scope`): those the deck has cached, and those
// config.toml already names there, or for an area under Board status too. A board of a repository's issues has no
// fields, so none can hold an area.
function settingBoards(held, scope) {
  const keys = new Set();
  const add = (key) => { if (BOARD_KEY.test(key) && !(scope === "board_area" && key.includes("/repo:"))) keys.add(key.toLowerCase()); };
  for (const b of (held && Array.isArray(held.boards) ? held.boards : [])) if (b) add(String(b.key));
  for (const table of scope === "board_area" ? ["board_status", "board_area"] : [scope]) {
    const named = held && held.values && held.values[table];
    if (named && typeof named === "object") Object.keys(named).forEach(add);
  }
  return [...keys];
}

// What a board's area field can be: `offered`, its single-select fields but those the deck's settings name as its
// Status, Priority and Size, or null while the deck has not read them; `saved`, the one config.toml names;
// `unavailable`, that one when it is one of those three names; and `gone`, that one when it is not and the board
// has no such field.
function areaFields(held, key) {
  const board = (Array.isArray(held.boards) ? held.boards : []).find((b) => b && String(b.key).toLowerCase() === key);
  const set = ((held.values && held.values.board_area) || {})[key];
  const saved = set && typeof set.field === "string" ? set.field : "";
  if (!board || !Array.isArray(board.selects)) return { offered: null, saved, gone: "", unavailable: "" };
  const deck = (held.values && held.values.deck) || {};
  const taken = ["status", "priority", "size"].map((name) => `board_fields.${name}`)
    .map((name) => (Object.hasOwn(deck, name) ? deck[name] : settingOf(held, "deck", name)?.default));
  const names = board.selects.filter((name) => typeof name === "string");
  const unavailable = saved && taken.includes(saved) ? saved : "";
  return { offered: names.filter((name) => !taken.includes(name)), saved, unavailable,
           gone: saved && !unavailable && !names.includes(saved) ? saved : "" };
}

// Whether the tab may send this as a board's area field: null for none, one offered or the one gone from the board,
// or any text where it draws a text box.
function areaValue(held, key, value) {
  const { offered, gone } = areaFields(held, key);
  return value === null || (typeof value === "string" && (!offered || value === gone || offered.includes(value)));
}

// A message from the Settings tab, checked against the schema and values this panel holds: a key of
// its scope, a project config.toml has, a board the tab shows, an area field that board's list offers. A
// project's path is set only through Browse, which the extension host runs. Returns the message as used, or null.
/** @returns {any} */
function settingsMessage(message, held) {
  if (!message || typeof message !== "object" || !SETTINGS_COMMANDS.has(message.command)) return null;
  const { command } = message;
  const projects = held && held.values && held.values.projects && typeof held.values.projects === "object" ? Object.keys(held.values.projects) : [];
  const project = typeof message.project === "string" && projects.includes(message.project) ? message.project : null;
  if (command === "browse" || command === "removeProject") return project ? { command, project } : null;
  if (command !== "set") return { command };
  const item = settingOf(held, message.scope, message.key);
  if (!item || item.key === "path" || !Object.hasOwn(message, "value") || !settingShape(message.value)) return null;
  const change = { scope: item.scope, key: item.key, value: message.value };
  if (item.scope === "project") {
    if (!project) return null;
    change.project = project;
  } else if (message.project !== undefined) return null;
  if (item.scope === "board_status" || item.scope === "board_area") {
    const board = message.board === undefined || message.board === "" ? "" : String(message.board).toLowerCase();
    if (board ? !settingBoards(held, item.scope).includes(board) : item.scope === "board_area") return null;
    if (item.scope === "board_area" && !areaValue(held, board, message.value)) return null;
    if (board) change.board = board;
  } else if (message.board !== undefined) return null;
  return { command, change };
}

// The id of one field of the tab, the same in the host and the webview.
function settingId(scope, where, key) {
  return `${scope}:${where || ""}:${key}`;
}

function settingLabel(key) {
  const last = String(key).replace(/^.*\./s, "").replace(/_/g, " ");
  return last.charAt(0).toUpperCase() + last.slice(1);
}

// What a setting's value risks, from the schema's warn ({value: sentence}); "" when it names none.
function settingWarning(item, value) {
  const warn = item.warn && typeof item.warn === "object" && !Array.isArray(item.warn) ? item.warn : {};
  return typeof value === "string" && Object.hasOwn(warn, value) && typeof warn[value] === "string" ? warn[value] : "";
}

// A value as its field shows it: lists one item a line, numbers as text.
function settingText(item, value) {
  if (value === undefined || value === null) return "";
  if (item.type === "list") return Array.isArray(value) ? value.join("\n") : "";
  if (item.type === "bool") return value ? "true" : "false";
  return String(value);
}

// What a project that names no agent for a role runs on: the deck's agent, or the deck's default.
// undefined for every other setting.
function deckAgent(schema, deck, item) {
  if (item.scope !== "project" || !["worker.agent", "reviewer.agent"].includes(item.key)) return undefined;
  if (Object.hasOwn(deck, item.key)) return deck[item.key];
  return schema.find((s) => s.scope === "deck" && s.key === item.key)?.default;
}

/**
 * The Settings tab as fields, drawn from the schema: the deck's own by group, one card per project, and
 * the Board status for every board and for each board the deck knows, and the Board area of each of those that is a
 * Projects board. Each field carries its value as
 * text, whether config.toml sets it, its default as a placeholder, the error `set` gave it, the
 * warning its value carries, such as a permission mode of bypassPermissions, and what an empty value
 * means where that is not unset, such as no review. A project's agent fields have the deck's agent as
 * their default, and deckText says it in words.
 * @param {any} held @param {{ restart?: string[], errors?: Record<string, string>, running?: boolean }} [extra]
 */
function settingsView(held, { restart = [], errors = {}, running = false } = {}) {
  const schema = held && Array.isArray(held.schema) ? held.schema.filter((s) => s && typeof s.key === "string") : [];
  const values = (held && held.values) || {};
  const field = (item, set, where, options) => {
    const has = Boolean(set) && Object.hasOwn(set, item.key);
    const fromDeck = deckAgent(schema, values.deck || {}, item);
    const byDefault = fromDeck === undefined ? item.default : fromDeck;
    const value = has ? set[item.key] : byDefault;
    const defaultText = settingText(item, byDefault);
    const empty = typeof item.empty === "string" ? item.empty : "";
    const deckText = fromDeck === undefined ? "" : defaultText || empty;
    const choices = options || (Array.isArray(item.choices) ? item.choices.map(String) : undefined);
    const id = settingId(item.scope, where, item.key);
    return { id, scope: item.scope, where: where || "", key: item.key, label: settingLabel(item.key), type: options ? "choice" : item.type,
             help: String(item.help || ""), group: String(item.group || ""), apply: item.apply === "restart" ? "restart" : "live",
             set: has, text: settingText(item, value),
             placeholder: has && value === "" ? "(empty)" : deckText ? `The deck's (${deckText})`
               : item.example ? `e.g. ${settingText(item, item.example)}` : defaultText,
             checked: item.type === "bool" ? Boolean(value) : undefined,
             // An entry of its own for the deck's value: a list sends nothing when the option it shows is chosen again.
             choices: choices && deckText ? ["", ...choices] : choices,
             defaultText, deckText, emptyUnsets: settingText(item, item.default) === "", min: item.min, max: item.max, error: errors[id] || "",
             warning: settingWarning(item, value), empty };
  };
  const groups = [];
  for (const item of schema.filter((s) => s.scope === "deck")) {
    const title = String(item.group || "Deck");
    let group = groups.find((g) => g.title === title);
    if (!group) groups.push(group = { title, fields: [] });
    group.fields.push(field(item, values.deck || {}, ""));
  }
  const projects = Object.entries(values.projects || {}).map(([name, set]) => ({
    name, path: typeof set.path === "string" ? set.path : "", pathError: errors[settingId("project", name, "path")] || "",
    fields: schema.filter((s) => s.scope === "project" && s.key !== "path").map((item) => field(item, set, name)),
  }));
  const statusItems = schema.filter((s) => s.scope === "board_status");
  const status = values.board_status || {};
  const cached = new Map((held && Array.isArray(held.boards) ? held.boards : []).map((b) => [String(b.key).toLowerCase(), b]));
  const titled = (key) => String((cached.get(key) || {}).title || key);
  const boards = settingBoards(held, "board_status").sort().map((key) => {
    const known = cached.get(key);
    const options = known && Array.isArray(known.statuses) ? known.statuses.filter((n) => typeof n === "string") : [];
    return { key, title: titled(key), known: Boolean(known),
             fields: statusItems.map((item) => field(item, status[key] || {}, key, ["", ...new Set([...options, ...((status[key] || {})[item.key] ? [status[key][item.key]] : [])])])) };
  });
  const boardArea = settingBoards(held, "board_area").sort().map((key) => {
    const { offered, saved, gone, unavailable } = areaFields(held, key);
    const hint = !offered ? ". The deck has not read this board's fields yet: open the board once to choose one of them here, or type its name as on GitHub"
      : offered.length ? "" : ". This board has no single-select field to choose; add one on GitHub first";
    const choices = offered && ["", ...new Set([...offered, ...(saved ? [saved] : [])])];
    const warning = gone ? `The board has no single-select field named "${gone}", so it shows no area. It stays set until you change it`
      : unavailable ? `"${unavailable}" is named as the Status, Priority or Size field, which cannot hold the area. Choose another field, or None` : "";
    const fields = schema.filter((s) => s.scope === "board_area").map((item) => ({
      ...field({ ...item, help: `${item.help}${hint}` }, (values.board_area || {})[key], key, choices), gone, unavailable, warning }));
    return { key, title: titled(key), fields };
  });
  return {
    path: held && typeof held.path === "string" ? held.path : "", running: Boolean(running), exists: !held || held.exists !== false,
    problems: (held && Array.isArray(held.problems) ? held.problems : []).map(String),
    restart: restart.filter((k) => typeof k === "string"), deck: groups, projects,
    boardStatus: { all: statusItems.map((item) => field(item, status[""] || {}, "")), boards }, boardArea,
  };
}

// What one field's typed text is as a value to send: a number for a number field (when it is one; the
// deck explains a refusal otherwise), a list for a list. An emptied number or list goes back to the
// default (null); an emptied text field is empty text, unless its default is empty too (Reset goes back
// to a default). The webview carries a copy, which the unit tests compare.
function settingInput(type, text, emptyDefault = true) {
  if (type === "bool") return Boolean(text);
  const raw = typeof text === "string" ? text : "";
  if (type === "list") {
    const items = raw.split("\n").map((s) => s.trim()).filter(Boolean);
    return items.length ? items : null;
  }
  if (raw.trim() === "") return type === "str" && !emptyDefault ? "" : null;
  if (type === "int") return /^-?[0-9]+$/.test(raw.trim()) ? Number(raw.trim()) : raw;
  return raw;
}

function logTail(text) {
  const all = typeof text === "string" ? text : "";
  return all.length > LOG_LIMIT ? { text: all.slice(-LOG_LIMIT), cut: all.length - LOG_LIMIT } : { text: all, cut: 0 };
}

// Secrets out of what the extension shows: the same (kind, pattern) list as deck/redact.py, each replaced
// with «redacted:<kind>». Both are checked against the fake cases in test/redact-cases.json, so a pattern
// added there is added here, with a case of its own. A pattern with a group redacts only the group.
const REDACTIONS = [
  ["private-key", "-----BEGIN[A-Z0-9 ]{0,40} PRIVATE KEY-----[\\s\\S]*?(?:-----END[A-Z0-9 ]{0,40} PRIVATE KEY-----|$)", ""],
  ["github", "\\b(?:gh[pousr]_[A-Za-z0-9]{20,255}|github_pat_[A-Za-z0-9_]{20,255})", ""],
  ["anthropic", "\\bsk-ant-[A-Za-z0-9_-]{20,}", ""],
  ["openai", "\\bsk-(?:proj-)?[A-Za-z0-9_-]{20,}", ""],
  ["aws", "\\b(?:AKIA|ASIA)[0-9A-Z]{16}\\b", ""],
  ["slack", "\\bxox[abprs]-[A-Za-z0-9-]{10,}", ""],
  ["google", "\\bAIza[0-9A-Za-z_-]{35}", ""],
  ["jwt", "\\beyJ[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}\\.[A-Za-z0-9_-]{8,}", ""],
  ["bearer", "\\bbearer\\s+([A-Za-z0-9._~+/-]{16,}=*)", "i"],
  ["authorization", "\\bauthorization\\s*[:=]\\s*(?:basic|token|digest)\\s+([A-Za-z0-9._~+/=-]{8,})", "i"],
  ["url-credentials", "\\b[a-z][a-z0-9+.-]*://[A-Za-z0-9._~%+-]+:([A-Za-z0-9._~%!$&'*+,;=-]+)@", "i"],
  ["assignment", "\\b[A-Za-z0-9_]*(?:password|passwd|secret|token|api_?key)[A-Za-z0-9_]*=[\"']?([A-Za-z0-9_\\-+/.~%]{6,})", "i"],
];
// The d flag gives each group's place, so only the secret is replaced. Built with RegExp, not literals.
const REDACTING = REDACTIONS.map(([kind, source, flags]) => ({ kind, pattern: new RegExp(source, `gd${flags}`) }));
const REDACTION_KINDS = REDACTIONS.map(([kind]) => kind);

// The text with every secret shape replaced, and each of `known` (the window's own token) too.
/** @param {any} text @param {string[]} [known] */
function redact(text, known = []) {
  if (typeof text !== "string" || !text) return text;
  for (const { kind, pattern } of REDACTING) {
    const mark = `«redacted:${kind}»`;
    let out = "", last = 0;
    pattern.lastIndex = 0;
    for (let found = pattern.exec(text); found; found = pattern.exec(text)) {
      /** @type {any} */
      const indices = found.indices;
      const [start, end] = indices.length > 1 && indices[1] ? indices[1] : indices[0];
      out += text.slice(last, start) + mark;
      last = end;
      if (found[0] === "") pattern.lastIndex++;
    }
    text = out + text.slice(last);
  }
  for (const secret of known) {
    if (typeof secret === "string" && secret.length >= 8) text = text.split(secret).join("«redacted:deck-token»");
  }
  return text;
}

module.exports = {
  readsTokenHash, UNSUPPORTED, runsHere, REMOTE_WINDOW, refusal, URL_REFUSED, loopbackUrl,
  REDACTION_KINDS, redact,
  taskSections, icon, validSession, attachLine, shellKind, attachTerminal, needsCount, statusBar, announcements, seenKey, fence,
  offlineReason, messageOf, errorFields, isState, MANUAL_RESTART, windowName, resetText, limitRows, parseSse, uptime, versionAdvice, deckModel, stopWarning, forceStopWarning, COMMAND_ACTIONS, parsePid,
  pythonCandidates, deckPath, PYTHON_PROBE, PYTHON_MIN, parsePythonProbe, projectName, projectNameProblem, pythonInstall, deckStatus, setupRows, setupNotice, searchedFor, setupWantsSignIn, labelsCommand, plistWorkingDirectory,
  isDeckServe, parseProcess, sameProcess, launchdPid, portOf, windowsProcessQuery, parseWindowsProcess, restartDecision, restartAllowed, recentRestarts, parseRestarts,
  RESTARTS, RESTART_MINUTES,
  KINDS, kindChoices, projectPlace, taskForm, specPrompt, localPath, projectFor, checkoutPath, selectionPrompt, FORM_COMMANDS, formMessage,
  taskCard, boardChoices, boardSource, boardHidden, boardProblems, heardReads, sidebarModel, SIDEBAR_COMMANDS, sidebarMessage, githubLink, GITHUB_PROBLEMS, INSTALL_PROBLEMS, tokenStore, githubModel, boardCode, githubRequestKey, githubRequested,
  RUN_KINDS, RUN_LABELS, KIND_LABELS, PHASES, DONE_SHOWN, LANE_DONE_SHOWN, cardKind, needsYou, boardFilter, boardDisplay, boardView, packBoard, epicOf, epicOptions, boardBadges, endedTasks, workedRows, createRepos, boardCreate, boardCreateConfirm,
  READINESS, readinessOf, BOARD_COMMANDS, boardMessage, boardMoved, movedRun, runDestinations, runPlaces, bulkPlaces, boardRunConfirm, boardReadyConfirm, boardReadySummary, keepGoingConfirm, epicRun, laneTickets, takeoverConfirm,
  TASK_ACTIONS, validTaskId, taskTabs, taskPage, worktreePath, findingPlace, FILE_SCHEME, filePath, parseFilePath, fileRoute,
  diffSides, changeItem, ticketTitle, PAGE_COMMANDS, pageMessage, LOG_LIMIT, logSession, logTail,
  SETTINGS_COMMANDS, settingsMessage, settingsView, settingId, settingInput, settingBoards,
};
