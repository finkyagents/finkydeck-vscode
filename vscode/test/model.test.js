// node --test vscode/test/*.test.js
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("child_process");
const fs = require("fs");
const os = require("os");
const path = require("path");
const model = require("../model");
const { present } = require("./present");
const { bigBoard } = require("./fixtures/big-board");

const task = (id, state, extra = {}) => ({
  id, state, title: `Task ${id}`, project: "fund", kind_label: "Development", status: state, tone: "neutral",
  needs_you: ["ready", "held", "pr_open", "answered"].includes(state) || Boolean(extra.waiting),
  waiting: false, actions: [], attachable: false, session_id: null, updated: id, ...extra,
});

test("sections put what blocks a session first, keep empty ones, and Done holds every finished task", () => {
  const tasks = [task(1, "pr_open"), task(2, "working", { waiting: true, needs_you: true }), task(3, "held"),
                 task(4, "working"), task(5, "reviewing"), task(6, "queued"), task(7, "merged")];
  const sections = model.taskSections(tasks);
  assert.deepEqual(sections.map((g) => g.id), ["needs", "working", "queued", "done"]);
  assert.deepEqual(sections[0].tasks.map((t) => t.id), [2, 3, 1]);
  assert.deepEqual(sections[1].tasks.map((t) => t.id), [5, 4]);
  assert.deepEqual(model.taskSections([task(6, "queued")]).map((g) => g.tasks.length), [0, 0, 1, 0]);
  const done = model.taskSections(Array.from({ length: 40 }, (_, i) => task(i + 1, "merged")))[3];
  assert.equal(done.tasks.length, 40);  // no cut at ten: the sidebar searches them
  assert.equal(done.tasks[0].id, 40);
});

test("a task the deck lints is working, with the icon of a check that runs", () => {
  const sections = model.taskSections([task(1, "linting"), task(2, "queued")]);
  assert.deepEqual(sections[1].tasks.map((t) => t.id), [1]);
  assert.deepEqual(model.taskCard(task(1, "linting")).icon, { id: "checklist", color: "charts.blue", rail: "run" });
  assert.equal(model.stopWarning([{ id: 3, state: "linting" }]),
               "#3 is running its lint command. Stopping cuts it short, and the deck runs it again after it starts. " +
               "Background sessions keep running and the deck picks them up again.");
});

test("a pull request that conflicts offers Resolve before Merge, and the sidebar acts on it", () => {
  const shown = task(1, "pr_open", { actions: ["resolve", "merge"], pr: "https://github.com/o/r/pull/7" });
  assert.deepEqual(model.taskCard(shown).actions, [{ name: "resolve", label: "Resolve", primary: true },
                                                   { name: "merge", label: "Merge", primary: true }]);
  const check = (message) => model.sidebarMessage(message, { tasks: [shown] });
  assert.equal(check({ command: "act", id: 1, action: "resolve" }).action, "resolve");
  assert.equal(check({ command: "act", id: 1, action: "retry" }), null);
});

test("a pull request with failing checks offers Fix checks before Merge", () => {
  const shown = task(1, "pr_open", { actions: ["fix", "merge"], pr: "https://github.com/o/r/pull/7" });
  assert.deepEqual(model.taskCard(shown).actions, [{ name: "fix", label: "Fix checks", primary: true },
                                                   { name: "merge", label: "Merge", primary: true }]);
  assert.equal(model.sidebarMessage({ command: "act", id: 1, action: "fix" }, { tasks: [shown] }).action, "fix");
  assert.equal(model.taskPage(shown).actions[0].label, "Fix failing checks");
});

test("ready work offers Send back between Accept and Reject", () => {
  const shown = task(1, "ready", { actions: ["accept", "revise", "reject"] });
  assert.deepEqual(model.taskCard(shown).actions.map((a) => [a.name, a.label, a.primary]),
                   [["accept", "Accept", true], ["revise", "Send back", false], ["reject", "Reject", false]]);
  assert.equal(model.sidebarMessage({ command: "act", id: 1, action: "revise" }, { tasks: [shown] }).action, "revise");
  assert.equal(model.taskPage(shown).actions[1].label, "Send back");
});

test("a sidebar card offers the deck's own actions, Attach only for a sound session, and keeps what was said short", () => {
  const card = model.taskCard(task(1, "ready", { actions: ["accept", "reject", "bogus"], attachable: true, session_id: "5292589e",
                                                 pr: "https://github.com/o/r/pull/9", worktree: "/w" }));
  assert.deepEqual(card.actions, [{ name: "accept", label: "Accept", primary: true }, { name: "reject", label: "Reject", primary: false }]);
  assert.deepEqual([card.attach, card.pr, card.worktree, card.icon.rail], [true, true, true, "good"]);
  assert.equal(model.taskCard(task(2, "working", { attachable: true, session_id: "x; rm -rf ~" })).attach, false);
  assert.equal(model.taskCard(task(3, "working", { pr: "javascript:alert(1)" })).pr, false);
  const asked = model.taskCard(task(4, "working", { waiting: true, asked: "x".repeat(2000) + "Which provider?" }));
  assert.ok(asked.said.startsWith("…") && asked.said.endsWith("Which provider?") && asked.said.length === 601);
  assert.equal(model.taskCard(task(5, "answered", { last: "Done." })).said, "Done.");
  assert.equal(model.taskCard(task(6, "working", { waiting: true })).icon.rail, "ask");
});

test("session ids that could not have come from claude --bg never reach a terminal", () => {
  for (const good of ["5292589e", "aa8b4bdc-739d-4a0e-8017-edcddd568696"]) assert.ok(model.validSession(good), good);
  for (const bad of ["", "a b", "$(id)", "x;y", "`x`", null, undefined, 5, "a".repeat(65)]) {
    assert.ok(!model.validSession(bad), String(bad));
  }
});

test("status bar shows slots, what needs you and the pause", () => {
  const runner = { paused: false, slots: 3, in_use: 1, idle: 1, hold: null, queue_reason: "", error: "", windows: [],
                   limits: { claude: [{ source: "claude", kind: "five_hour", model: null, used: 40, limit: 75, resets: null }],
                             labels: { claude: "Claude" } } };
  const state = { runner, tasks: [task(1, "ready"), task(2, "working")] };
  assert.equal(model.statusBar(state).text, "$(layers) Deck 1/3  $(bell) 1");
  assert.match(model.statusBar(state).tooltip, /1 waiting on you/);
  assert.match(model.statusBar(state).tooltip, /Claude 5h: 40% used$/);
  assert.equal(model.statusBar({ runner: { ...runner, paused: true }, tasks: [] }).text, "$(debug-pause) Deck paused");
  assert.equal(model.statusBar(state).command, "finkydeck.home.focus");
});

test("a stopped deck's status bar starts it; one that holds the port without answering points at the sidebar", () => {
  assert.deepEqual([model.statusBar(null).text, model.statusBar(null).command], ["$(debug-start) Deck stopped", "finkydeck.start"]);
  assert.deepEqual([model.statusBar(null, "unanswering").text, model.statusBar(null, "unanswering").command],
                   ["$(warning) Deck not answering", "finkydeck.home.focus"]);
  assert.deepEqual([model.statusBar(null, "slow").text, model.statusBar(null, "slow").command], ["$(watch) Deck slow", "finkydeck.home.focus"]);
});

test("only a refused connection means stopped, and a timeout slow; a missing token or anything else, not answering", () => {
  const refused = Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
  const noToken = Object.assign(new Error("There is no deck token"), { code: "NO_TOKEN" });
  const timedOut = Object.assign(new Error("The operation was aborted due to timeout"), { name: "TimeoutError" });
  assert.deepEqual([refused, noToken, timedOut, Object.assign(new Error("401"), { status: 401 })].map(model.offlineReason),
                   ["stopped", "unanswering", "slow", "unanswering"]);
  // A code that is no string does not hide the refusal in the cause.
  for (const code of [7, {}, true]) {
    assert.equal(model.offlineReason(Object.assign(new TypeError("fetch failed"), { code, cause: { code: "ECONNREFUSED" } })), "stopped");
  }
  for (const thrown of [undefined, null, "ECONNREFUSED", 7, { cause: null }, { cause: "ECONNREFUSED" }, { code: 7, name: 7 }]) {
    assert.equal(model.offlineReason(thrown), "unanswering");
  }
});

test("telling why a call failed reads no field of the failure but its code, cause and name", () => {
  const refused = { code: "ECONNREFUSED" };
  for (const field of ["status", "body", "fields", "stderr", "stdout"]) {
    Object.defineProperty(refused, field, { get: () => { throw new Error(`${field} was read`); } });
  }
  assert.equal(model.offlineReason(refused), "stopped");
  assert.equal(model.offlineReason({ cause: refused }), "stopped");
});

test("telling why a call failed reads a code once", () => {
  const once = () => {
    let reads = 0;
    return { get code() {
      if (reads++) throw new Error("code was read again");
      return "ECONNREFUSED";
    } };
  };
  assert.equal(model.offlineReason(once()), "stopped");
  assert.equal(model.offlineReason({ cause: once() }), "stopped");
});

test("only the deck's own state counts as an answer from the deck", () => {
  const runner = { slots: 3, in_use: 0, windows: [] };
  assert.ok(model.isState({ runner, tasks: [] }));
  for (const body of [{}, null, "<html>", [], { runner, tasks: {} }, { runner: { ...runner, slots: "3" }, tasks: [] },
                      { runner: { slots: 3, in_use: 0 }, tasks: [] }]) {
    assert.ok(!model.isState(body), JSON.stringify(body));
  }
});

test("the sidebar's deck shows the process, slots, quota, why work waits, errors and other sessions", () => {
  const runner = { paused: true, slots: 3, in_use: 2, idle: 1, hold: null, queue_reason: "Every slot is in use", error: "Hold: gh failed",
                   windows: [], limits: { claude: [{ source: "claude", kind: "five_hour", model: null, used: 41, limit: 75, resets: null },
                                                    { source: "claude", kind: "seven_day", model: null, used: 80, limit: 75, resets: null }],
                                       labels: { claude: "Claude" } } };
  const state = { runner, tasks: [], deck: { pid: 4242, started: 1000, path: "/src/finkydeck", version: "0.2.0", managed: false },
                  others: [{ id: "x1", name: "mine", state: "running", cwd: "/tmp/proj", kind: "interactive" }] };
  const deck = model.deckModel({ state, offline: null, url: "http://127.0.0.1:8770", now: 1000 + 7500,
                                 versions: { extension: "0.2.0", checkout: "0.2.0" }, link: "live" });
  assert.deepEqual([deck.status, deck.pid, deck.uptime, deck.version, deck.link], ["running", 4242, "2h 5m", "0.2.0", "live"]);
  assert.deepEqual([deck.slots, deck.inUse, deck.idle, deck.paused], [3, 2, 1, true]);
  assert.deepEqual(deck.limits.map((w) => [w.label, w.used, w.over]), [["Claude 5h", 41, false], ["Claude 7d", 80, true]]);
  assert.deepEqual([deck.waitsLabel, deck.waits, deck.loopError], ["Queue waits", "Every slot is in use", "Hold: gh failed"]);
  assert.deepEqual(deck.others.map((o) => [o.name, o.state, o.kind, o.folder]), [["mine", "running", "interactive", "proj"]]);
  assert.deepEqual(deck.advice, []);
  const stopped = model.deckModel({ state: null, offline: "stopped", url: "http://127.0.0.1:8770", now: 0, versions: {} });
  assert.deepEqual([stopped.status, stopped.url], ["stopped", "http://127.0.0.1:8770"]);
  assert.equal(model.deckModel({ state: null, offline: "unanswering", error: "timeout", url: "u", now: 0, versions: {} }).status, "unanswering");
  const old = model.deckModel({ state: { ...state, deck: { ...state.deck, version: "0.1.0" } }, offline: null, url: "u", now: 0,
                                versions: { extension: "0.2.0", checkout: "0.2.0" } });
  assert.deepEqual(old.advice.map((a) => [a.action, a.command]), [["restart", "restart"]]);
});

test("versions that part offer Restart for an older deck and Reinstall for an older extension", () => {
  for (const [version, reads] of [["0.12.0", true], ["0.13.1", true], ["1.0.0", true], ["0.11.0", false], ["0.9.9", false],
                                   ["", false], [undefined, false], [12, false]]) {
    assert.equal(model.readsTokenHash(version), reads, String(version));
  }
  assert.deepEqual(model.versionAdvice({ extension: "0.2.0", deck: "0.2.0", checkout: "0.2.0" }), []);
  assert.deepEqual(model.versionAdvice({ extension: "0.2.0", deck: "0.1.0", checkout: "0.2.0" }).map((a) => a.action), ["restart"]);
  assert.deepEqual(model.versionAdvice({ extension: "0.1.0", deck: "0.2.0", checkout: "0.2.0" }).map((a) => a.action), ["reinstall"]);
  assert.deepEqual(model.versionAdvice({ extension: "0.1.0", deck: "0.1.0", checkout: "0.2.0" }).map((a) => a.action), ["restart", "reinstall"]);
  assert.deepEqual(model.versionAdvice({ extension: "0.2.0", deck: undefined, checkout: undefined }).map((a) => a.action), ["manual"]);
  const older = { runner: { slots: 3, in_use: 0, windows: [] }, tasks: [], deck: { pid: 1, started: 0, version: "0.1.0" } };
  const deck = model.deckModel({ state: older, offline: null, url: "u", now: 0, versions: { extension: "0.2.0" } });
  assert.deepEqual(deck.advice.map((a) => [a.action, a.command]), [["restart", "restart"]]);
  // A deck from before the version report has no /api/shutdown either: it gets the steps, not a Restart that fails.
  const oldest = model.deckModel({ state: { runner: older.runner, tasks: [] }, offline: null, url: "u", now: 0, versions: { extension: "0.2.0" } });
  assert.deepEqual([oldest.advice[0].action, oldest.advice[0].command, oldest.advice[0].detail], ["manual", undefined, model.MANUAL_RESTART]);
  // The steps cover each way such a deck runs: a terminal, launchd, and in the background, by a checked pid.
  for (const step of ["Ctrl-C", "launchctl bootout", "lsof -nP -iTCP:", "ps -o command= -p", "-m deck serve", "kill <pid>"]) {
    assert.ok(model.MANUAL_RESTART.includes(step), step);
  }
});

test("Stop's question names what it cuts short and what it costs", () => {
  const text = model.stopWarning([{ id: 13, state: "reviewing", agents: { worker: "Claude", reviewer: "Copilot" } }]);
  assert.equal(text, "#13 is in Copilot review. Stopping cuts it short, and the deck runs it again after it starts, which costs " +
                     "another Copilot run. Background sessions keep running and the deck picks them up again.");
  assert.match(model.stopWarning([{ id: 3, state: "testing" }, { id: 4, state: "testing" }]),
               /^#3 is running its tests; #4 is running its tests\. Stopping cuts them short, and the deck runs them again after it starts\. /);
});

test("Force stop's question names no agent: the deck that would say which may not answer", () => {
  assert.equal(model.forceStopWarning(42), "Force stop the deck, pid 42? Reviews and test runs in it end, and the deck runs " +
                                           "them again after it starts. Background sessions keep running.");
});

test("Fix checks and Resolve start a new session on the project's worker now, which the task's agents may not name", () => {
  const task = { id: 7, branch: "deck/7", agents: { worker: "Claude", reviewer: "Codex", reviewed_by: "Codex" } };
  for (const name of ["fix", "resolve"]) {
    const text = model.COMMAND_ACTIONS[name].confirm(task);
    assert.match(text, /\? A new agent session /, name);
    assert.doesNotMatch(text, /Claude|Codex/, name);
  }
  assert.equal(model.COMMAND_ACTIONS.accept.confirm(task), "Accept task #7? This pushes deck/7 and opens a pull request.");
});

test("Force stop takes only a plain pid, and only a process running -m deck serve", () => {
  assert.deepEqual(["4242\n", " 77 ", "", "1", "12 13", "-5", "4242; rm", null].map(model.parsePid), [4242, 77, null, null, null, null, null, null]);
  for (const deck of ["/usr/bin/python3 -m deck serve", "python3 -m deck serve --port 8781", "/x/Python -m  deck serve"]) {
    assert.ok(model.isDeckServe(deck), deck);
  }
  for (const other of ["", "/bin/zsh", "python3 -m deck list", "python3 -m deckserve", "vim -m deck serveX", "vim -m deck serve",
                       "sh -c python3 -m deck serve", "python3 -m deck serve; rm -rf x", "/x/python3 -m deck serve --port 1 --x"]) {
    assert.ok(!model.isDeckServe(other), other);
  }
});

test("Force stop tells a process from a later one with its pid by start and command", () => {
  const seen = model.parseProcess("Sun Nov  2 14:18:47 2026     /usr/bin/python3 -m deck serve\n");
  assert.deepEqual(seen, { started: "Sun Nov 2 14:18:47 2026", command: "/usr/bin/python3 -m deck serve" });
  assert.ok(model.sameProcess(seen, model.parseProcess("Sun Nov 2 14:18:47 2026 /usr/bin/python3 -m deck serve")));
  assert.ok(!model.sameProcess(seen, model.parseProcess("Sun Nov  2 14:18:48 2026 /usr/bin/python3 -m deck serve")));
  assert.ok(!model.sameProcess(seen, null));
  assert.equal(model.parseProcess(""), null);
  assert.equal(model.launchdPid("gui/501/local.finkydeck = {\n\tstate = running\n\tpid = 4242\n}"), 4242);
  assert.equal(model.launchdPid("gui/501/local.finkydeck = {\n\tstate = not running\n}"), null);
});

test("on Windows Force stop knows the deck by the command line Windows keeps, quoted or not", () => {
  for (const deck of ['"C:\\Program Files\\Python312\\python.exe" -m deck serve', "C:\\Python312\\python.exe -m deck serve --port 8781",
                      "D:/Tools/Python313/Python.EXE -I -m deck serve", "python -m deck serve"]) {
    assert.ok(model.isDeckServe(deck, "win32"), deck);
  }
  for (const other of ['"C:\\Program Files\\Python312\\python.exe -m deck serve"', '"C:\\x\\python.exe" -m deck serve & del x',
                       "C:\\x\\cmd.exe /c python -m deck serve", '"C:\\x\\python.exe" -m deck list', "C:\\x\\pythonw.exe -m deck serve", ""]) {
    assert.ok(!model.isDeckServe(other, "win32"), other);
  }
  assert.ok(!model.isDeckServe('"C:\\Python312\\python.exe" -m deck serve'), "a quoted path is Windows's alone");
});

test("on Windows Force stop reads a process's start and command line from PowerShell", () => {
  const [, , , script] = model.windowsProcessQuery(4242);
  assert.deepEqual(model.windowsProcessQuery(4242).slice(0, 3), ["-NoProfile", "-NonInteractive", "-Command"]);
  assert.match(script, /Win32_Process -Filter "ProcessId=4242"/);
  assert.throws(() => model.windowsProcessQuery("1; Remove-Item x"));
  const seen = model.parseWindowsProcess('{"started":"2026-12-09T08:01:02.1234567Z","command":"C:\\\\Python312\\\\python.exe -m deck serve"}\r\n');
  assert.deepEqual(seen, { started: "2026-12-09T08:01:02.1234567Z", command: "C:\\Python312\\python.exe -m deck serve" });
  assert.ok(model.sameProcess(seen, model.parseWindowsProcess(JSON.stringify(seen))));
  for (const nothing of ["", " \r\n"]) assert.equal(model.parseWindowsProcess(nothing), null); // no such process
  // A query that failed is no proof either: it stops at its first error, and anything on stderr is one.
  assert.match(script, /Get-CimInstance Win32_Process -Filter "ProcessId=4242" -ErrorAction Stop;/);
  assert.throws(() => model.parseWindowsProcess("", "Get-CimInstance : Access denied\r\n"), /Access denied/);
  assert.equal(model.parseWindowsProcess("", " \r\n"), null);
  // A record it cannot read is no proof that the process is gone.
  for (const unread of ["null", "{}", '{"started":"2026-12-09T08:01:02Z","command":null}', '{"started":5,"command":"x"}', "not json"]) {
    assert.throws(() => model.parseWindowsProcess(unread), /could not read/, unread);
  }
});

test("on Windows a deck that went down without a Stop is started again, a few times at most", () => {
  const minute = 60000, now = 100 * minute;
  const decide = (given) => model.restartDecision({ platform: "win32", seen: 4242, pidFile: "4242\n", alive: false, ...given });
  assert.equal(decide({}), "restart");
  assert.equal(decide({ platform: "darwin" }), "forget"); // launchd keeps the deck running there, when asked to
  assert.equal(decide({ seen: null }), "forget"); // this window never saw it running, or was asked to stop it
  assert.equal(decide({ pidFile: null }), "forget"); // the deck stopped as asked, and removed its deck.pid
  assert.equal(decide({ pidFile: "5151\n" }), "forget"); // another deck, started since
  assert.equal(decide({ alive: true }), "wait"); // its process is still there: it may yet answer
  assert.ok(model.restartAllowed([], now));
  assert.ok(model.restartAllowed([now - 30 * minute, now - 9 * minute, now - minute], now));
  assert.ok(!model.restartAllowed([now - 9 * minute, now - 5 * minute, now - minute], now));
  assert.deepEqual(model.recentRestarts([now - 11 * minute, now - minute], now), [now - minute]);
  // The restarts every window shares, as restarts.json keeps them: anything else in it counts as none.
  assert.deepEqual(model.parseRestarts(JSON.stringify([now - minute, now])), [now - minute, now]);
  for (const nothing of [null, "", "not json", "{}", '["x", null]']) assert.deepEqual(model.parseRestarts(nothing), [], String(nothing));
});

test("uptime and port read plainly", () => {
  assert.deepEqual([5, 125, 7500, 200000].map(model.uptime), ["5s", "2m", "2h 5m", "2d 7h"]);
  assert.deepEqual(["http://127.0.0.1:8781", "http://127.0.0.1", "not a url"].map(model.portOf), [8781, null, null]);
});

test("a task is announced once per state it reaches that needs you", () => {
  const seen = new Set();
  const waiting = task(1, "working", { waiting: true, needs_you: true });
  assert.deepEqual(model.announcements([waiting, task(2, "working")], seen).map((t) => t.id), [1]);
  seen.add(model.seenKey(waiting));
  assert.deepEqual(model.announcements([waiting], seen), []);
  assert.deepEqual(model.announcements([task(1, "ready")], seen).map((t) => t.id), [1]);  // moved on, needs you again
});

test("fences cannot be closed by the text inside", () => {
  const fenced = model.fence("a ```` b");
  assert.ok(fenced.startsWith("`````text\n") && fenced.endsWith("\n`````"));
});

// Delegating work: the New task form, a task from the editor, the ISSUES view.

const projects = [
  { name: "fund", path: "/src/fund", workflows: { research: "research-section", spec: "spec-phase" }, issues: true },
  { name: "deck", path: "/src/fund/tools/deck", workflows: {}, issues: false },
];

test("the form's workflows a project has no skill for are disabled, and say why", () => {
  const fund = model.kindChoices(projects[0]);
  assert.deepEqual(fund.map((c) => [c.kind, c.enabled]),
                   [["research", true], ["dev", true], ["spec", true], ["decision", false], ["command", true]]);
  assert.equal(fund[0].note, "research-section skill");
  assert.equal(fund.find((c) => c.kind === "decision")?.note, "fund names no decision skill");
  assert.deepEqual(model.kindChoices(projects[1]).filter((c) => !c.enabled).map((c) => c.kind), ["spec", "decision"]);
});

test("the form is checked as the deck checks it, and sends only what the deck reads", () => {
  const good = { project: "fund", kind: "dev", title: "  Fix login ", prompt: " Make it work\n", issue: " 12 " };
  assert.deepEqual(model.taskForm(good, projects),
                   { errors: {}, body: { project: "fund", kind: "dev", title: "Fix login", prompt: "Make it work", issue: "12" } });
  assert.deepEqual(model.taskForm({ ...good, issue: "" }, projects).body,
                   { project: "fund", kind: "dev", title: "Fix login", prompt: "Make it work" });
  const errors = (form) => Object.keys(model.taskForm({ ...good, ...form }, projects).errors);
  assert.deepEqual(errors({ project: "elsewhere" }), ["project"]);
  assert.deepEqual(errors({ kind: "deploy" }), ["kind"]);
  assert.deepEqual(errors({ kind: "decision" }), ["kind"]);  // fund names no decision skill
  assert.deepEqual(errors({ title: "   " }), ["title"]);
  assert.deepEqual(errors({ title: "x".repeat(121) }), ["title"]);
  assert.deepEqual(errors({ prompt: "" }), ["prompt"]);
  assert.deepEqual(errors({ prompt: "--help" }), ["prompt"]);
  for (const issue of ["0", "-3", "1e3", "12345678901", "4 5"]) assert.deepEqual(errors({ issue }), ["issue"], issue);
  assert.deepEqual(errors({ kind: "command", prompt: "/triage", issue: "4" }), ["issue"]);
  assert.deepEqual(errors({ title: 5, prompt: ["x"] }), ["title", "prompt"]);  // only text counts
  // A spec by hand names its section and phase, which give the deck the spec's path (tasks.add).
  assert.deepEqual(errors({ kind: "spec", prompt: " section b , phase 3 " }), []);
  for (const prompt of ["Write the spec", "Section A", "Section A, Phase 7", "Section AB, Phase 1", "Section A, Phase 1 and 2"]) {
    assert.deepEqual(errors({ kind: "spec", prompt }), ["prompt"], prompt);
  }
  assert.deepEqual(model.specPrompt("section b, phase 06"), { section: "B", phase: 6 });
  assert.equal(model.taskForm(null, projects).body, null);
});

test("a file belongs to the deepest project whose path holds it", () => {
  assert.equal(model.projectFor("/src/fund/app/login.ts", projects).name, "fund");
  assert.equal(model.projectFor("/src/fund/tools/deck/web.py", projects).name, "deck");
  assert.equal(model.projectFor("/src/fund", projects).name, "fund");
  assert.equal(model.projectFor("/src/fund/", projects).name, "fund");
  assert.equal(model.projectFor("/src/fundraiser/x.ts", projects), null);
  assert.equal(model.projectFor("/elsewhere/x.ts", projects), null);
});

test("on Windows a file belongs to the project whose folder holds it, in any case and with either slash", () => {
  const projects = [{ name: "fund", path: "C:\\src\\fund" }, { name: "deck", path: "C:\\src\\fund\\tools\\deck\\" }];
  assert.equal(model.projectFor("c:\\src\\fund\\app\\login.ts", projects, "win32").name, "fund");
  assert.equal(model.projectFor("C:/SRC/fund/tools/deck/web.py", projects, "win32").name, "deck");
  assert.equal(model.projectFor("C:\\src\\fundraiser\\x.ts", projects, "win32"), null);
  assert.equal(model.projectFor("D:\\src\\fund\\x.ts", projects, "win32"), null);
  assert.equal(model.checkoutPath("c:\\src\\fund\\app\\login.ts", "C:\\src\\fund", "win32"), "app/login.ts");
  assert.equal(model.checkoutPath("C:\\src\\fund\\.claude\\worktrees\\deck-14\\app\\login.ts", "C:\\src\\fund\\", "win32"), "app/login.ts");
  assert.equal(model.checkoutPath("C:\\src\\fund\\.Claude\\WorkTrees\\deck-14\\App\\Login.ts", "C:\\src\\fund", "win32"), "App/Login.ts");
  assert.equal(model.checkoutPath("C:\\src\\fund", "C:\\src\\fund", "win32"), ".");
});

test("a file in a deck worktree is named as the new task's own checkout has it", () => {
  assert.equal(model.checkoutPath("/src/fund/app/login.ts", "/src/fund"), "app/login.ts");
  assert.equal(model.checkoutPath("/src/fund/.claude/worktrees/deck-14/app/login.ts", "/src/fund/"), "app/login.ts");
  assert.equal(model.checkoutPath("/src/fund/.claude/worktrees/deck-14", "/src/fund"), ".");
  assert.equal(model.checkoutPath("/src/fund/.claude/settings.json", "/src/fund"), ".claude/settings.json");
  assert.equal(model.checkoutPath("/src/fund", "/src/fund"), ".");
  assert.equal(model.checkoutPath("/src/fund/.Claude/worktrees/deck-14/x.ts", "/src/fund", "darwin"), ".Claude/worktrees/deck-14/x.ts");
});

test("a task from the editor names the file and the selected lines, with their text when short", () => {
  assert.equal(model.selectionPrompt({ path: "app/login.ts" }), "In `app/login.ts`:\n\n");
  assert.equal(model.selectionPrompt({ path: "app/login.ts", start: 3, end: 3, text: "x = 1", language: "typescript" }),
               "In `app/login.ts`, line 3:\n\n```typescript\nx = 1\n```\n\n");
  assert.match(model.selectionPrompt({ path: "a.md", start: 2, end: 9, text: "``` inside\n" }), /^In `a.md`, lines 2-9:\n\n````\n``` inside\n````/);
  assert.equal(model.selectionPrompt({ path: "a.js", start: 1, end: 400, text: "y".repeat(5000) }),
               "In `a.js`, lines 1-400 (5000 characters selected; read them there):\n\n");
  assert.ok(!model.selectionPrompt({ path: "-rf" }).startsWith("-"));
});

// The board: rows as GET /api/board returns them.
const fields = {
  status: { id: "F1", name: "Status", options: [{ id: "s-back", name: "Backlog" }, { id: "s-ready", name: "Ready" },
                                                { id: "s-prog", name: "In progress" }, { id: "s-done", name: "Done" }] },
  priority: { id: "P1", name: "Priority", options: [{ id: "p-urg", name: "Urgent" }, { id: "p-high", name: "High" }, { id: "p-low", name: "Low" }] },
};
// The bands of a grouped board, and the one with this key.
const lanesOf = (/** @type {ReturnType<typeof model.boardView>} */ view) => present(view.lanes, "the board's bands");
const laneOf = (/** @type {ReturnType<typeof model.boardView>} */ view, /** @type {string} */ key) => present(lanesOf(view).find((l) => l.key === key), `the band ${key}`);
const card = (number, extra = {}) => ({
  item: `PVTI_${number}`, type: "ISSUE", issue_id: `I_${number}`, number, repo: "o/fund", project: "fund", title: `Issue ${number}`,
  state: "OPEN", status: "Backlog", status_id: "s-back", priority: null, priority_id: null, size: null, iteration: null, assignees: [],
  labels: ["kind:research"], milestone: null, parent: null, sub: { total: 0, completed: 0 }, prs: [], updated: `2026-11-${String(10 + (number % 20)).padStart(2, "0")}T00:00:00Z`,
  trusted: true, url: `https://github.com/o/fund/issues/${number}`, body: "", task: null, actions: ["research", "dev", "move", "priority"], ...extra,
});

test("the board lays cards out by Status in board order, sorted by Priority, with No status first only when needed", () => {
  const rows = [card(1, { priority: "Low" }), card(2, { priority: "Urgent" }), card(3), card(4, { status_id: "s-prog", status: "In progress" })];
  const view = model.boardView(rows, {}, { fields });
  assert.deepEqual(view.columns.map((c) => [c.name, c.rows.map((r) => r.number)]),
                   [["Backlog", [2, 1, 3]], ["Ready", []], ["In progress", [4]], ["Done", []]]);
  const loose = model.boardView([...rows, card(5, { status_id: null, status: null })], {}, { fields });
  assert.deepEqual(loose.columns.map((c) => c.id), [null, "s-back", "s-ready", "s-prog", "s-done"]);
  assert.equal(loose.columns[0].name, "No status");
  assert.deepEqual([view.shown, view.total], [4, 4]);
});

test("a saved Priority filter is ignored while the board has no Priority to choose from, and applies again once it has", () => {
  const rows = [card(1, { priority: "High", priority_id: "p-high" }), card(2), card(3, { priority: "Low", priority_id: "p-low" })];
  const numbers = (view) => view.columns.flatMap((c) => c.rows.map((r) => r.number)).sort();
  const off = model.boardView(rows, { priority: "High" }, { fields: { status: fields.status, priority: null } });
  assert.deepEqual(numbers(off), [1, 2, 3]);
  assert.deepEqual(numbers(model.boardView(rows, { priority: "High" }, { fields })), [1]);
});

test("changing another filter while the board has no Priority keeps the saved Priority filter for when it returns", () => {
  const rows = [card(1, { priority: "High", priority_id: "p-high" }), card(2), card(3, { priority: "Low", priority_id: "p-low" })];
  const numbers = (view) => view.columns.flatMap((c) => c.rows.map((r) => r.number)).sort();
  const off = model.boardView(rows, { priority: "High" }, { fields: { status: fields.status, priority: null } });
  assert.deepEqual(off.filter.priority, ["High"], "the filter the webview saves and builds on still holds the Priority");
  // The webview builds each update from the filter it was shown: here it types a search, then groups by epic.
  const typed = model.boardView(rows, { ...off.filter, q: "Issue" }, { fields: { status: fields.status, priority: null } });
  const grouped = model.boardView(rows, { ...typed.filter, lanes: true }, { fields: { status: fields.status, priority: null } });
  assert.deepEqual(numbers(grouped), [1, 2, 3]);
  assert.deepEqual(numbers(model.boardView(rows, { ...grouped.filter, lanes: false }, { fields })), [1]);
});

test("switching the grouping while the board has no Priority keeps the saved Priority filter for when it returns", () => {
  const rows = [card(1, { priority: "High", priority_id: "p-high" }), card(2), card(3, { priority: "Low", priority_id: "p-low" })];
  const numbers = (view) => view.columns.flatMap((c) => c.rows.map((r) => r.number)).sort();
  const bare = { status: fields.status, priority: null };
  const off = model.boardView(rows, { priority: "High" }, { fields: bare });
  const grouped = model.boardView(rows, { ...off.filter, group: "epic" }, { fields: bare });
  assert.deepEqual(lanesOf(grouped).map((l) => l.key), ["none"]);
  const flat = model.boardView(rows, { ...grouped.filter, group: "status" }, { fields: bare });
  assert.equal(flat.lanes, null);
  assert.deepEqual(numbers(model.boardView(rows, flat.filter, { fields })), [1]);
});

test("Done shows its twenty newest unless asked for all", () => {
  const rows = Array.from({ length: 25 }, (_, i) => card(i + 1, { status_id: "s-done", status: "Done", updated: `2026-11-01T00:00:${String(i).padStart(2, "0")}Z` }));
  const done = model.boardView(rows, {}, { fields }).columns[3];
  assert.deepEqual([done.rows.length, done.more, done.total, done.rows[0].number], [20, 5, 25, 25]);
  const all = model.boardView(rows, { allDone: true }, { fields }).columns[3];
  assert.deepEqual([all.rows.length, all.more], [25, 0]);
});

test("board filters: search, me or unassigned, kind, priority, milestone and epic, and nothing unknown survives", () => {
  const rows = [card(1, { assignees: ["Sam"], milestone: "M1" }), card(2, { labels: ["kind:implementation"], priority: "High" }),
                card(3, { parent: { number: 9, title: "Epic" } }), card(9, { sub: { total: 2, completed: 1 }, labels: ["kind:research"] })];
  const numbers = (filter, viewer = /** @type {string | null} */ ("sam")) => model.boardView(rows, filter, { fields, viewer }).columns.flatMap((c) => c.rows.map((r) => r.number));
  assert.deepEqual(numbers({ q: "issue 2" }), [2]);
  assert.deepEqual(numbers({ q: "#3" }), [3]);
  assert.deepEqual(numbers({ assignee: "me" }), [1]);
  assert.deepEqual(numbers({ assignee: "me" }, null), []);  // with no login known, nobody is you
  assert.deepEqual(numbers({ assignee: "unassigned" }).sort(), [2, 3, 9]);
  assert.deepEqual(numbers({ kind: "implementation" }), [2]);
  assert.deepEqual(numbers({ kind: "epic" }), [9]);
  assert.deepEqual(numbers({ priority: "High" }), [2]);
  assert.deepEqual(numbers({ milestone: "M1" }), [1]);
  assert.deepEqual(numbers({ epic: "o/fund#9" }).sort(), [3, 9]);
  assert.deepEqual(model.boardFilter({ epic: "9" }).epic, []);  // a bare number names no one epic
  assert.deepEqual(model.boardFilter({ q: 5, assignee: "boss", epic: "x", lanes: "yes", extra: 1, laneDone: "o/fund#4", finished: 1, readiness: "on" }),
                   { q: "", assignee: "", status: [], stands: [], kind: [], type: [], priority: [], area: [], milestone: [], epic: [], lanes: false, allDone: false, laneDone: [], finished: false,
                     readiness: false, group: "status", showDone: true, compact: false, needs: false, collapsed: {} });
  assert.deepEqual(model.boardFilter({ laneDone: ["o/fund#4", "none", "o/fund#4", "4", 7, "<b>#1"] }).laneDone, ["o/fund#4", "none"]);
  const values = model.boardView(rows, {}, { fields }).values;
  assert.deepEqual([values.kind, values.priority, values.milestone, values.epic],
                   [["epic", "implementation", "research"], ["Urgent", "High", "Low"], ["M1"],
                    [{ key: "o/fund#9", repo: "o/fund", number: 9, title: "Epic", label: "#9" }]]);
});

test("a board's grouping is read from its value or from the on-off key saved before it, and both are written", () => {
  const read = (saved) => { const { group, lanes } = model.boardFilter(saved); return [group, lanes]; };
  for (const saved of [{ lanes: true }, { group: "epic" }, { group: "epic", lanes: false }]) assert.deepEqual(read(saved), ["epic", true], JSON.stringify(saved));
  for (const saved of [undefined, {}, { lanes: false }, { lanes: "yes" }, { group: "status" }, { group: "status", lanes: true }]) {
    assert.deepEqual(read(saved), ["status", false], JSON.stringify(saved));
  }
  // A value this build does not know falls back to the key beside it.
  assert.deepEqual([read({ group: "size" }), read({ group: "size", lanes: true }), read({ group: 1 })], [["status", false], ["epic", true], ["status", false]]);
  const written = model.boardFilter({ lanes: true, readiness: true });
  assert.deepEqual(model.boardFilter(JSON.parse(JSON.stringify(written))), written);
});

test("a board is laid out alike from either saved shape of its grouping", () => {
  const rows = [card(4, { sub: { total: 1, completed: 0 } }), card(3, { parent: { number: 4, title: "Engine" } }), card(2)];
  const view = (filter) => model.boardView(rows, filter, { fields });
  for (const readiness of [false, true]) {
    assert.deepEqual(view({ group: "epic", readiness }), view({ lanes: true, readiness }));
    assert.deepEqual(lanesOf(view({ group: "epic", readiness })).map((l) => l.key), ["o/fund#4", "none"]);
    assert.deepEqual(view({ group: "status", readiness }), view({ lanes: false, readiness }));
    assert.equal(view({ group: "status", readiness }).lanes, null);
  }
});

test("Show done is on unless a saved view turned it off, and off marks the completed columns hidden with their cards and limits intact", () => {
  for (const saved of [undefined, {}, { showDone: true }, { showDone: "no" }, { showDone: 0 }]) assert.equal(model.boardFilter(saved).showDone, true, JSON.stringify(saved));
  assert.equal(model.boardFilter({ showDone: false }).showDone, false);
  assert.deepEqual([undefined, "yes", 1, true].map((compact) => model.boardFilter({ compact }).compact), [false, false, false, true]);
  const done = { status_id: "s-done", status: "Done", state: "CLOSED" };
  const rows = [card(1, { sub: { total: 3, completed: 2 } }), card(2, { parent: { number: 1, title: "One" } }),
                ...[11, 12].map((n) => card(n, { ...done, parent: { number: 1, title: "One" } })),
                card(4, { sub: { total: 1, completed: 1 } }), card(41, { ...done, parent: { number: 4, title: "Four" } }), card(5, done)];
  const strip = (columns) => columns.map(({ hidden: _hidden, ...column }) => column);
  const hidden = (columns) => columns.filter((c) => c.hidden).map((c) => c.name);
  for (const readiness of [false, true]) {
    const view = (filter) => model.boardView(rows, { group: "epic", readiness, ...filter }, { fields, doneShown: 2, laneDoneShown: 1 });
    const all = view({}), open = view({ showDone: false });
    assert.deepEqual([hidden(all.columns), hidden(open.columns)], [[], ["Done"]]);
    assert.deepEqual(strip(open.columns), strip(all.columns));
    // An epic with open work keeps its band and progress; No epic, with a finished card alone, has nothing left to show.
    const [allLanes, openLanes] = [lanesOf(all), lanesOf(open)];
    assert.deepEqual([allLanes.map((l) => l.key), openLanes.map((l) => l.key)], [["o/fund#1", "none"], ["o/fund#1"]]);
    assert.deepEqual([openLanes[0].parent, strip(openLanes[0].columns), hidden(openLanes[0].columns)], [allLanes[0].parent, strip(allLanes[0].columns), ["Done"]]);
    // A finished epic stays folded, though the filter names it or finished ones were expanded.
    for (const filter of [{}, { finished: true }, { epic: "o/fund#4" }]) {
      const v = view({ showDone: false, ...filter });
      assert.deepEqual([v.folded, lanesOf(v).some((l) => l.finished)], [1, false], JSON.stringify(filter));
    }
    assert.deepEqual([open.subs, open.shown], [all.subs, all.shown]);
  }
});

test("with Done hidden, an open sub-epic whose tickets are all done stays a card in its parent's band", () => {
  const done = { status_id: "s-done", status: "Done", state: "CLOSED" };
  const head = (n, more = {}) => card(n, { sub: { total: 1, completed: 0 }, ...more });
  const under = (n) => ({ parent: { number: n, title: `Epic ${n}` } });
  const two = [head(1), head(2, under(1)), card(21, { ...done, ...under(2) })];
  const three = [head(1), head(2, under(1)), head(3, under(2)), card(31, { ...done, ...under(3) })];
  for (const readiness of [false, true]) {
    for (const [rows, bands] of [[two, [["o/fund#1", [2]]]], [three, [["o/fund#1", []], ["o/fund#2", [3]]]]]) {
      const view = (showDone) => model.boardView(rows, { group: "epic", readiness, showDone }, { fields });
      const seen = (v) => v.lanes.map((l) => [l.key, l.columns.filter((c) => !c.hidden).flatMap((c) => c.rows).map((r) => r.number)]);
      assert.deepEqual([seen(view(false)), view(false).folded], [bands, 1], `readiness ${readiness}`);
      // With Done shown the sub-epic's band folds as before, and it is not also a card.
      assert.ok(seen(view(true)).every(([, numbers]) => !numbers.length));
    }
  }
});

test("the completed column is the one the deck moves merged work to, or one named Done", () => {
  const status = (...names) => ({ ...fields, status: { options: names.map((name) => ({ id: `s-${name}`, name })) } });
  const completed = (names, doneStatus) => model.boardView([], {}, { fields: status(...names), doneStatus }).done;
  assert.deepEqual(completed(["Ready", "Shipped"], " shipped "), ["Shipped"]);
  assert.deepEqual(completed(["Ready", "Shipped", "Done"], "Shipped"), ["Shipped", "Done"]);
  assert.deepEqual(completed(["Ready", "done"], undefined), ["done"]);
  assert.deepEqual(completed(["Ready", "Shipped"], "Done"), []);
  const rows = Array.from({ length: 3 }, (_, n) => card(n + 1, { status_id: "s-Shipped", status: "Shipped" }));
  const [column] = model.boardView(rows, {}, { fields: status("Shipped"), doneShown: 2, doneStatus: "Shipped" }).columns;
  assert.deepEqual([column.rows.length, column.more], [2, 1]);
});

test("on a board of several repositories, epics with one number in two repositories stay two epics", () => {
  const rows = [card(1, { parent: { number: 7, title: "Fund seven", repo: "o/fund" } }),
                card(2, { repo: "o/site", parent: { number: 7, title: "Site seven", repo: "o/site" } }),
                card(3, { repo: "o/site", parent: { number: 7, title: "Site seven" } }),  // read before parents named a repository
                card(7, { sub: { total: 1, completed: 0 } }), card(17, { repo: "o/site", number: 7, item: "PVTI_s7", sub: { total: 2, completed: 1 } })];
  const view = model.boardView(rows, { lanes: true }, { fields });
  assert.deepEqual(view.values.epic.map((e) => [e.key, e.label, e.title]), [["o/fund#7", "fund#7", "Fund seven"], ["o/site#7", "site#7", "Site seven"]]);
  const numbers = (epic) => model.boardView(rows, { epic }, { fields }).columns.flatMap((c) => c.rows.map((r) => r.item)).sort();
  assert.deepEqual(numbers("o/fund#7"), ["PVTI_1", "PVTI_7"]);
  assert.deepEqual(numbers("o/site#7"), ["PVTI_2", "PVTI_3", "PVTI_s7"]);
  assert.deepEqual(lanesOf(view).map((l) => [l.key, l.parent && l.parent.label, l.parent && l.parent.sub]),
                   [["o/fund#7", "fund#7", { total: 1, completed: 0 }], ["o/site#7", "site#7", { total: 2, completed: 1 }]]);  // the epics head lanes: no "No epic"
  assert.deepEqual(model.epicOptions(rows).map((e) => [e.item, e.key, e.label]), [["PVTI_7", "o/fund#7", "fund#7"], ["PVTI_s7", "o/site#7", "site#7"]]);
});

test("an epic's drawer lists its sub-issues, even those the filter or Done's cut hides", () => {
  const rows = [card(9, { sub: { total: 5, completed: 2 } }),
                card(1, { parent: { number: 9, title: "Nine" }, status_id: "s-prog", status: "In progress" }),
                card(2, { parent: { number: 9, title: "Nine" }, state: "CLOSED", status_id: "s-done", status: "Done", updated: "2026-11-01T00:00:00Z" }),
                card(3, { parent: { number: 9, title: "Nine" }, state: "CLOSED", status_id: "s-prog", status: "In progress", updated: "2026-11-02T00:00:00Z" }),
                card(4, { parent: { number: 9, title: "Nine" }, labels: ["kind:decision"] }),
                card(5, { repo: "o/site", parent: { number: 9, title: "Site nine" } }),  // another epic with the same number
                card(6)];
  const view = model.boardView(rows, { kind: "decision" }, { fields });
  assert.deepEqual(Object.keys(view.subs), ["PVTI_9"]);
  const { epic, rows: subs, missing } = view.subs.PVTI_9;
  assert.equal(epic.number, 9);  // the epic itself, though the filter hides its card
  assert.deepEqual(subs.map((r) => [r.number, r.closedEarly]), [[4, false], [1, false], [3, true], [2, false]]);
  assert.equal(missing, 1);
  assert.deepEqual(model.boardView([card(9, { sub: { total: 1, completed: 0 } })], {}, { fields }).subs.PVTI_9.rows, []);
  // A board whose merge sets "Shipped": a closed issue there is where it belongs, and one in Done is not.
  const shipped = [card(9, { sub: { total: 2, completed: 2 } }),
                   card(1, { parent: { number: 9 }, state: "CLOSED", status_id: "s-ship", status: "Shipped" }),
                   card(2, { parent: { number: 9 }, state: "CLOSED", status_id: "s-done", status: "Done" })];
  const early = (doneStatus) => model.boardView(shipped, {}, { fields, doneStatus }).subs.PVTI_9.rows.map((r) => [r.number, r.closedEarly]).sort();
  assert.deepEqual(early("Shipped"), [[1, false], [2, true]]);
  assert.deepEqual(early("shipped"), [[1, false], [2, true]]);
  assert.deepEqual(early(undefined), [[1, true], [2, false]]);  // none named: Done
});

test("an empty board still has its Status columns, so the first issue can be added", () => {
  const view = model.boardView([], {}, { fields });
  assert.deepEqual([view.total, view.columns.map((c) => c.name)], [0, ["Backlog", "Ready", "In progress", "Done"]]);
});

test("swimlanes split each column by parent epic, epics first by number, then the cards with none", () => {
  const rows = [card(1, { parent: { number: 9, title: "Nine" } }), card(2), card(3, { parent: { number: 4, title: "Four" }, status_id: "s-prog" }),
                card(4, { sub: { total: 3, completed: 1 } })];
  const lanes = lanesOf(model.boardView(rows, { lanes: true }, { fields }));
  assert.deepEqual(lanes.map((l) => [l.key, l.parent && l.parent.title]), [["o/fund#4", "Four"], ["o/fund#9", "Nine"], ["none", null]]);
  assert.deepEqual(lanes[0].parent.sub, { total: 3, completed: 1 });  // the epic's own progress, from its card
  assert.deepEqual(lanes[0].columns.map((c) => c.rows.map((r) => r.number)), [[], [], [3], []]);
  assert.equal(lanes[0].parent.item, "PVTI_4");  // its header opens the epic's drawer
  assert.deepEqual(lanes[2].columns[0].rows.map((r) => r.number), [2]);  // epic 4 heads its lane, so it is not also a card
  assert.equal(model.boardView(rows, {}, { fields }).lanes, null);
});

test("swimlanes are built from every card: each lane's Done shows its newest few, and finished epics fold", () => {
  const done = { status_id: "s-done", status: "Done", state: "CLOSED" };
  const day = (n) => `2026-10-${String(n).padStart(2, "0")}T00:00:00Z`;
  const rows = [
    card(1, { sub: { total: 6, completed: 5 } }), card(2, { sub: { total: 2, completed: 2 } }),
    // Epic 1: five old Done cards and one open; epic 2: two recent Done cards only.
    ...[11, 12, 13, 14, 15].map((n) => card(n, { ...done, parent: { number: 1, title: "One" }, updated: day(n - 10) })),
    card(16, { parent: { number: 1, title: "One" } }),
    ...[21, 22].map((n) => card(n, { ...done, parent: { number: 2, title: "Two" }, updated: day(n) })),
    // Epic 3 is a sub-epic of 1: its own card is Done, its child is open, so it keeps 1 open too.
    card(3, { ...done, parent: { number: 1, title: "One" }, sub: { total: 1, completed: 0 }, updated: day(30) }),
    card(31, { parent: { number: 3, title: "Three" } }),
  ];
  const view = (filter, extra = {}) => model.boardView(rows, { lanes: true, ...filter }, { fields, doneShown: 2, ...extra });
  // Done's board-wide cut (2 newest) no longer decides which lanes there are, or what is in them.
  const v = view({});
  const lanes = lanesOf(v);
  assert.deepEqual(lanes.map((l) => [l.key, l.depth, l.finished]), [["o/fund#1", 0, false], ["o/fund#3", 1, false]]);
  assert.equal(v.folded, 1);  // epic 2: every card in Done
  const doneOf = (lane) => lane.columns.find((c) => c.done);
  assert.deepEqual([doneOf(lanes[0]).rows.map((r) => r.number), doneOf(lanes[0]).total, doneOf(lanes[0]).more], [[15, 14, 13], 5, 2]);
  assert.ok(!lanes[0].columns.flatMap((c) => c.rows).some((r) => r.number === 3));  // epic 3 heads its own lane
  assert.deepEqual(doneOf(lanesOf(view({ laneDone: ["o/fund#1"] }))[0]).rows.length, 5);  // Show all, for that lane alone
  assert.deepEqual(doneOf(lanesOf(view({}, { laneDoneShown: 1 }))[0]).rows.map((r) => r.number), [15]);
  const all = view({ finished: true });
  assert.deepEqual([all.folded, lanesOf(all).map((l) => [l.key, l.finished])],
                   [0, [["o/fund#1", false], ["o/fund#3", false], ["o/fund#2", true]]]);
  // A filter naming one epic shows it, finished or not.
  assert.deepEqual(lanesOf(view({ epic: "o/fund#2" })).map((l) => [l.key, l.finished]), [["o/fund#2", true]]);
  assert.equal(view({ epic: "o/fund#2" }).folded, 0);
  // The flat board keeps Done's cut, and sends no full list.
  const flat = present(model.boardView(rows, {}, { fields, doneShown: 2 }).columns.find((c) => c.done), "the Done column");
  assert.deepEqual([flat.rows.length, flat.more, "all" in flat], [2, 6, false]);
});

test("swimlanes: a parent with only a sub-epic keeps its lane, No epic never folds, and a search does not fold an open epic", () => {
  const done = { status_id: "s-done", status: "Done", state: "CLOSED" };
  // Epic 1's only child is epic 2, whose child is open: lane 1 has no cards of its own but stays, above lane 2.
  const nested = [card(1, { sub: { total: 1, completed: 0 } }), card(2, { parent: { number: 1, title: "One" }, sub: { total: 1, completed: 0 } }),
                  card(21, { parent: { number: 2, title: "Two" } })];
  assert.deepEqual(lanesOf(model.boardView(nested, { lanes: true }, { fields })).map((l) => [l.key, l.depth, l.finished]),
                   [["o/fund#1", 0, false], ["o/fund#2", 1, false]]);
  // One unparented Done card and no epics: it is in No epic, not behind a fold for an epic that does not exist.
  const loose = model.boardView([card(5, done)], { lanes: true }, { fields });
  assert.deepEqual([loose.folded, lanesOf(loose).map((l) => [l.key, l.finished])], [0, [["none", false]]]);
  assert.equal(lanesOf(model.boardView([card(5, done), card(6, done), card(7, done), card(8, done)], { lanes: true }, { fields }))[0]
    .columns.find((c) => c.done).rows.length, 3);  // its Done still shows only its newest few
  // A search matching only a Done child of an epic with open work still shows it.
  const busy = [card(9, { sub: { total: 2, completed: 1 } }), card(31, { ...done, parent: { number: 9, title: "Nine" } }),
                card(32, { parent: { number: 9, title: "Nine" } })];
  const found = model.boardView(busy, { lanes: true, q: "#31" }, { fields });
  assert.deepEqual([found.folded, lanesOf(found).map((l) => [l.key, l.finished, l.columns.flatMap((c) => c.rows).map((r) => r.number)])],
                   [0, [["o/fund#9", false, [31]]]]);
});

test("a card's deck badge follows the open task working it", () => {
  const rows = [card(1), card(2), card(3), card(4, { task: { id: 8, state: "queued" } })];
  const tasks = [task(5, "working", { issue: 1 }), task(6, "working", { issue: 2, waiting: true }), task(7, "ready", { issue: 3 }),
                 task(8, "queued"), task(9, "merged", { issue: 2 })];
  const badges = model.boardBadges(rows, tasks.map((t) => ({ ...t, state_label: t.state })));
  assert.deepEqual(Object.fromEntries(Object.entries(badges).map(([item, b]) => [item, [b.id, b.tone]])),
                   { PVTI_1: [5, "run"], PVTI_2: [6, "ask"], PVTI_3: [7, "good"], PVTI_4: [8, "idle"] });
  assert.equal(badges.PVTI_2.label, "Waits on you");
  assert.deepEqual(model.boardBadges([card(1, { project: null })], [task(5, "working", { issue: 1 })]), {});
});

// Cards #12 and #18 have a task that needs you; #24's waits for a usage limit; #7 is in two repositories, each worked by a
// deck project of its own, and only site's needs you; #30 names a task the deck no longer has open.
const needing = () => {
  const epic = { number: 3, title: "Accounts" };
  const rows = [card(3, { sub: { total: 2, completed: 0 } }), card(12, { parent: epic, labels: ["kind:research"] }), card(18, { parent: epic, labels: ["kind:implementation"] }),
                card(24), card(7), card(7, { item: "PVTI_site7", repo: "o/site", project: "site" }), card(30, { task: { id: 99, state: "ready", waiting: true } })];
  const tasks = [task(41, "working", { issue: 12, waiting: true }), task(39, "ready", { issue: 18 }),
                 task(45, "working", { issue: 24, status: "Rate limited: resets 5:30pm", tone: "warn" }), task(50, "working", { issue: 7 }),
                 task(51, "held", { issue: 7, project: "site" })];
  return { rows, tasks };
};

test("a card needs you only as its own live task does", () => {
  const { rows, tasks } = needing();
  const needs = (/** @type {any[]} */ now) => Object.entries(model.boardBadges(rows, now)).filter(([, b]) => b.needs).map(([item]) => item);
  assert.deepEqual(needs(tasks), ["PVTI_12", "PVTI_18", "PVTI_site7"]);
  assert.deepEqual(needs([]), []);
  // The flag decides, not the state beside it: the badge changes with it alone.
  const calm = tasks.map((t) => (t.id === 39 ? { ...t, needs_you: false } : t));
  assert.deepEqual(needs(calm), ["PVTI_12", "PVTI_site7"]);
  assert.deepEqual([model.needsYou({ needs_you: true }), model.needsYou({ state: "ready" }), model.needsYou(null)], [true, false, false]);
});

test("the board counts the cards that need you among those the other filters match, and shows only them when asked", () => {
  const { rows, tasks } = needing();
  const badges = model.boardBadges(rows, tasks);
  const before = structuredClone({ rows, tasks });
  const cards = (/** @type {any[]} */ columns) => columns.flatMap((c) => c.rows.map((/** @type {any} */ r) => r.item)).sort();
  const view = (/** @type {any} */ filter) => model.boardView(rows, filter, { fields, badges });
  const seen = (/** @type {any} */ filter) => { const v = view(filter); return [v.needs, v.shown, cards(v.columns)]; };
  assert.deepEqual([view({}).needs, view({}).shown], [3, 7]);
  assert.deepEqual(seen({ needs: true }), [3, 3, ["PVTI_12", "PVTI_18", "PVTI_site7"]]);
  assert.deepEqual([view({ epic: "o/fund#3" }).needs, view({ epic: "o/fund#3" }).shown], [2, 3]);
  assert.deepEqual(seen({ needs: true, epic: "o/fund#3" }), [2, 2, ["PVTI_12", "PVTI_18"]]);
  assert.deepEqual(seen({ needs: true, epic: "o/fund#3", kind: "research" }), [1, 1, ["PVTI_12"]]);
  assert.deepEqual(seen({ needs: true, q: "#18" }), [1, 1, ["PVTI_18"]]);
  assert.deepEqual(seen({ needs: true, q: "#24" }), [0, 0, []]);
  for (const readiness of [false, true]) {
    const banded = view({ needs: true, group: "epic", readiness });
    assert.deepEqual([banded.needs, lanesOf(banded).map((l) => [l.key, cards(l.columns)])], [3, [["o/fund#3", ["PVTI_12", "PVTI_18"]], ["none", ["PVTI_site7"]]]]);
  }
  assert.deepEqual({ rows, tasks }, before);
  assert.deepEqual([model.boardView(rows, {}, { fields }).needs, model.boardFilter({ needs: "yes" }).needs, model.boardFilter({ needs: true }).needs], [0, false, true]);
});

test("showing only what needs you changes no epic's batch, but marks the tickets it hides", () => {
  const parent = { number: 1, title: "Engine" };
  const ready = { state: "ready", blockers: [], batch: true, why: null };
  const rows = [card(1, { sub: { total: 2, completed: 0 } }), card(2, { parent, flow: ready }), card(3, { parent, flow: ready })];
  const run = (/** @type {any} */ filter) => model.boardView(rows, filter, { fields, badges: {} }).subs.PVTI_1.run;
  const plain = run({}), only = run({ needs: true });
  assert.deepEqual(only.batch.map((/** @type {any} */ t) => [t.item, t.note]), [["PVTI_2", "hidden by the filter"], ["PVTI_3", "hidden by the filter"]]);
  const bare = (/** @type {any} */ r) => ({ ...r, batch: r.batch.map((/** @type {any} */ t) => t.item), keep: r.keep.map((/** @type {any} */ t) => t.item) });
  assert.deepEqual(bare(only), bare(plain));
});

test("a badge says why its task waits and whether its session opens, and a card a task works allows no other run", () => {
  const rows = [card(1, { actions: ["research", "dev", "decision", "spec", "move", "priority"] }), card(2)];
  const badge = (/** @type {any} */ extra) => model.boardBadges(rows, [task(5, "queued", { issue: 1, status: "Queued", queue_reason: "Paused", ...extra })]).PVTI_1;
  assert.deepEqual([badge({}).status, badge({}).wait, badge({}).attach], ["Queued", "Paused", false]);
  assert.deepEqual([badge({ state: "working" }).wait, badge({ attachable: true, session_id: "b6cd3481" }).attach], ["", true]);
  assert.equal(badge({ attachable: true, session_id: "$(id)" }).attach, false);
  const [worked, free] = model.workedRows(rows, { PVTI_1: badge({}) });
  assert.deepEqual([worked.task, worked.actions, free], [{ id: 5, state: "queued" }, ["move", "priority"], rows[1]]);
});

test("a board's webview may move, prioritise and run only its own cards, as they allow, with the board's options", () => {
  const rows = [card(1), card(2, { actions: [], task: { id: 3, state: "working" } }), card(3, { actions: ["spec", "move"], prs: [{ number: 7, state: "OPEN", url: "https://github.com/o/fund/pull/7" }] })];
  const board = { rows, fields, key: "o/3", repos: ["o/fund"], boards: { boards: [{ key: "o/3", title: "Fund" }, { key: "o/4", title: "Ops", closed: true }] } };
  const check = (message) => model.boardMessage(message, board);
  assert.equal(check({ command: "move", item: "PVTI_1", status_id: "s-ready" }).statusId, "s-ready");
  assert.equal(check({ command: "move", item: "PVTI_1", status_id: null }).statusId, null);
  assert.equal(check({ command: "move", item: "PVTI_1", status_id: "s-other" }), null);  // not this board's
  assert.equal(check({ command: "move", item: "PVTI_2", status_id: "s-ready" }), null);  // the card does not allow it
  assert.equal(check({ command: "move", item: "PVTI_99", status_id: "s-ready" }), null);  // not on this board
  assert.equal(check({ command: "priority", item: "PVTI_1", option: "p-high" }).option, "p-high");
  assert.equal(check({ command: "priority", item: "PVTI_1", option: "s-ready" }), null);
  const area = (/** @type {any} */ option, item = "PVTI_2", /** @type {Record<string, unknown>} */ held = { ...fields, area: { options: [{ id: "a-docs", name: "Docs" }] } }) =>
    model.boardMessage({ command: "area", item, option, from: null }, { ...board, fields: held });
  assert.deepEqual([area("a-docs").option, area("a-docs").row.item, area(null).option], ["a-docs", "PVTI_2", null]);  // whatever the card's actions
  for (const option of ["s-ready", "p-high", undefined, 1]) assert.equal(area(option), null, String(option));  // not one of its areas
  assert.equal(area("a-docs", "PVTI_99"), null);  // not on this board
  const from = (/** @type {any} */ sent) => model.boardMessage({ command: "area", item: "PVTI_2", option: null, from: sent }, { ...board, fields: { ...fields, area: { options: [] } } });
  assert.equal(from("a-gone").from, "a-gone");  // the area the menu showed, which the deck compares
  for (const sent of [undefined, 1, {}]) assert.equal(from(sent), null, String(sent));
  for (const option of ["a-docs", null]) assert.equal(area(option, "PVTI_1", { ...fields, area: null }), null);  // a board without the field
  assert.equal(check({ command: "run", item: "PVTI_1", kind: "dev" }).kind, "dev");
  assert.equal(check({ command: "run", item: "PVTI_1", kind: "decision" }), null);
  assert.equal(check({ command: "spec", item: "PVTI_3", phase: 2 }).phase, 2);
  assert.equal(check({ command: "spec", item: "PVTI_3", phase: 7 }), null);
  assert.equal(check({ command: "spec", item: "PVTI_1", phase: 2 }), null);
  assert.equal(check({ command: "openTask", item: "PVTI_2" }).row.task.id, 3);
  assert.equal(check({ command: "openTask", item: "PVTI_1" }), null);
  assert.equal(check({ command: "openUrl", item: "PVTI_3", pr: 7 }).url, "https://github.com/o/fund/pull/7");
  assert.equal(check({ command: "openUrl", item: "PVTI_3", pr: 8 }), null);
  assert.equal(check({ command: "openUrl", item: "PVTI_1" }).url, "https://github.com/o/fund/issues/1");
  assert.equal(model.boardMessage({ command: "openUrl", item: "PVTI_1" }, { ...board, rows: [card(1, { url: "javascript:x" })] }), null);
  assert.deepEqual(check({ command: "pick", key: "o/3" }), { command: "pick", key: "o/3" });
  assert.equal(check({ command: "pick", key: "o/4" }), null);  // closed boards are not offered
  assert.equal(check({ command: "filter", filter: { lanes: true } }).filter.lanes, true);
  assert.equal(check({ command: "filter", filter: { group: "epic" } }).filter.group, "epic");
  assert.equal(check({ command: "filter", filter: { lanes: true } }).filter.group, "epic");
  for (const group of ["size", "", "Epic", null, true, ["epic"]]) assert.equal(check({ command: "filter", filter: { group, lanes: true } }), null, String(group));
  for (const group of ["size", "", "Epic", null, true, ["epic"]]) assert.equal(check({ command: "ready", filter: { group, lanes: true } }), null, String(group));
  assert.equal(check({ command: "ready", filter: { lanes: true } }).filter.group, "epic");
  assert.equal(check({ command: "ready", filter: {} }).filter.group, "status");
  assert.equal(check({ command: "detail", item: "PVTI_1" }).row.number, 1);
  for (const bad of [null, "move", { command: "eval" }, { command: "move" }]) assert.equal(check(bad), null);
});

test("the add form takes an area the board has, and none on a board without the field", () => {
  const area = { id: "f-area", name: "Area", options: [{ id: "a-docs", name: "Docs" }] };
  const made = (/** @type {any} */ form, /** @type {any} */ more) => model.boardCreate({ title: "New", repo: "o/fund", ...form }, { rows: [], fields: { ...fields, ...more }, repos: ["o/fund"], key: "o/3" });
  assert.equal(made({ area: "a-docs" }, { area }).body.area, "a-docs");
  assert.equal(made({ area: "" }, { area }).body.area, null);
  for (const [chosen, more] of /** @type {[string, any][]} */ ([["a-gone", { area }], ["s-ready", { area }], ["a-docs", { area: null }], ["s-ready", { area: { ...fields.status, id: "f" }, status: { ...fields.status, id: "f" } }]])) {
    const { errors, body } = made({ area: chosen }, more);
    assert.deepEqual([Object.keys(errors), body], [["area"], null], chosen);
  }
  // The area field can be the board's Priority: two answers for one field are refused, as the deck refuses them.
  const both = { priority: { ...fields.priority, id: "f-p" }, area: { ...fields.priority, id: "f-p" } };
  assert.match(made({ area: "p-high", priority: "p-low" }, both).errors.area, /same field/);
  assert.equal(made({ area: "p-high", priority: "p-high" }, both).body.area, "p-high");
  assert.equal(made({ area: "p-high" }, both).body.priority, null);
});

test("the add form is checked as the deck checks it, and sends only what the deck reads", () => {
  const rows = [card(9, { sub: { total: 2, completed: 0 } })];
  const ok = model.boardCreate({ title: " New one ", repo: "O/Fund", kind: "", priority: "p-high", parent: "PVTI_9", status: "s-ready", start: "dev", body: "Why" },
                               { rows, fields, repos: ["o/fund"], key: "o/3" });
  assert.deepEqual(ok.body, { owner: "o", number: 3, repo: "o/fund", title: "New one", body: "Why", kind: "dev", priority: "p-high",
                              area: null, parent: "PVTI_9", status: "s-ready", start: "dev" });
  const bad = model.boardCreate({ title: "", repo: "x/y", kind: "spec", priority: "s-ready", parent: "PVTI_1", status: "p-high", start: "decision" },
                                { rows, fields, repos: ["o/fund"], key: "o/3" });
  assert.equal(bad.body, null);
  assert.deepEqual(Object.keys(bad.errors).sort(), ["kind", "parent", "priority", "repo", "start", "status", "title"]);
  assert.match(model.boardCreate({ title: "x" }, { rows, fields, repos: [], key: "o/3" }).errors.repo, /No deck project/);
  assert.deepEqual(model.createRepos({ repos: ["o/fund", "o/other"] }, [{ repo: "O/fund" }, { repo: "" }]), ["o/fund"]);
  // A public project's issues live in its issues_repo: that one is offered, its own repository is not.
  assert.deepEqual(model.createRepos({ repos: ["o/code", "o/models"] }, [{ repo: "o/code", issues: "o/models" }]), ["o/models"]);
  const sent = model.boardMessage({ command: "create", form: { title: "" } }, { rows, fields, repos: ["o/fund"], key: "o/3" });
  assert.deepEqual([sent.command, Boolean(sent.errors.title), sent.body], ["create", true, undefined]);
});

test("Run on a card says what it changes on GitHub; a takeover names who is unassigned", () => {
  const row = card(12, { title: "Login", labels: ["kind:research"] });
  assert.match(model.boardRunConfirm(row, "research"), /^Start a research task on o\/fund #12\?\nLogin\n\nThis assigns the issue to you on GitHub, moves its card/);
  // The deck's own labels, from config.toml's [labels], come with the board.
  assert.match(model.boardRunConfirm(row, "dev", { research: "type:research", dev: "type:build", decision: "type:decision" }), /labels it type:build/);
  assert.match(model.boardRunConfirm(row, "dev"), /labels it kind:implementation/);
  assert.match(model.takeoverConfirm(row, ["kim"]), /assigned to kim\. Take it over\?\n\nkim is unassigned/);
  assert.equal(model.cardKind(card(1, { labels: [] })), "");
});

const code = { project: "app", path: "/src/app", repo: "o/app" }, plans = { project: "plans", path: "/src/plans", repo: "o/fund" };

test("Run says where the work and its pull request go, and what a choice of the private checkout does", () => {
  const data = { items: [], destinations: { "o/fund": { dev: [code, plans], research: [plans, { project: "x" }] } } };
  assert.deepEqual(model.runDestinations(data, "O/Fund", "dev"), [code, plans]);
  assert.deepEqual(model.runDestinations(data, "o/fund", "research"), [plans]); // one that is not whole is not offered
  for (const old of [null, {}, { destinations: { "o/fund": { dev: "app" } } }]) assert.deepEqual(model.runDestinations(old, "o/fund", "dev"), []);
  const split = model.boardRunConfirm(card(12), "dev", undefined, [code, plans]);
  assert.match(split, /works in app \(\/src\/app\) and opens its pull request in o\/app\./);
  assert.match(split, /choose plans \(\/src\/plans\), with its pull request in o\/fund.*labelled guarded/);
  const one = model.boardRunConfirm(card(12), "research", undefined, [plans]);
  assert.match(one, /works in plans \(\/src\/plans\)/);
  assert.doesNotMatch(one, /choose/);
  assert.match(model.boardRunConfirm(card(12), "dev"), /This deck does not say where the task works/); // an older deck
});

test("Run ready and Keep going say where every ticket goes and how to keep one out", () => {
  const epic = card(30, { sub: { total: 2, completed: 0 } });
  const data = { items: [epic, ticket(31, flow("ready")), ticket(32, flow("ready"), { repo: "o/other" })],
                 destinations: { "o/fund": { dev: [code, plans] }, "o/other": { dev: [{ ...code, project: "other", repo: "o/other" }] } } };
  const where = model.bulkPlaces(data, epic);
  for (const asked of [model.boardReadyConfirm(epic, [], where), model.keepGoingConfirm(epic, 3, where)]) {
    assert.match(asked, /app \(\/src\/app\), pull requests in o\/app\nother \(\/src\/app\), pull requests in o\/other/);
    assert.match(asked, /belongs in the private checkout.*guarded label/);
  }
  assert.doesNotMatch(model.bulkPlaces({ ...data, items: [ticket(32, flow("ready"), { repo: "o/other" })] }, epic), /private checkout/);
  assert.match(model.bulkPlaces({ items: [] }, epic), /does not say where/);
});

test("the New task form names the checkout, the pull request's repository and whose issue a number is", () => {
  assert.equal(model.projectPlace({ name: "app", path: "/src/app", repo: "o/app", issues: "o/fund" }),
               "Works in /src/app, pull request in o/app, issue number of o/fund");
  assert.equal(model.projectPlace({ name: "app", path: "/src/app", repo: "", issues: "" }), "Works in /src/app");
});

// A ticket as the deck's flow describes it, under epic #30.
const flow = (state, extra = {}) => ({ state, guarded: false, blockers: [], untracked: [], batch: false, ...extra });
const ticket = (number, f, extra = {}) => card(number, { labels: ["kind:implementation"], parent: { number: 30, title: "Phase 0", repo: "o/fund" },
                                                        flow: f, ...extra });

test("a column puts ready tickets first, blocked ones by fewest open blockers, then parked; Done stays newest first", () => {
  const rows = [
    ticket(1, flow("blocked", { blockers: [{ number: 2, state: "OPEN" }, { number: 3, state: "OPEN" }] }), { priority: "Urgent" }),
    ticket(2, flow("ready")),
    ticket(3, flow("blocked", { blockers: [{ number: 2, state: "OPEN" }, { number: 9, state: "CLOSED" }] })),
    ticket(4, flow("parked"), { priority: "Urgent" }),
    ticket(5, null, { priority: "Urgent" }),  // no flow
    ticket(6, flow("", {}), { priority: "Low" }),
    ticket(7, flow("blocked", { untracked: ["Section D work"] }), { priority: "Urgent" }),
    // Labelled ready, but its line still names a blocker not closed on this board: it stands as blocked.
    ticket(10, flow("ready", { blockers: [{ repo: null, number: 12, state: null }] }), { priority: "Urgent" }),
  ];
  const column = model.boardView(rows, {}, { fields }).columns[0].rows;
  assert.deepEqual(column.map((r) => r.number), [2, 5, 6, 10, 7, 3, 1, 4]);
  assert.deepEqual(column.map((r) => r.standing), ["ready", undefined, "", "blocked", "blocked", "blocked", "blocked", "parked"]);
  const done = [ticket(8, flow("ready"), { status_id: "s-done", status: "Done" }), card(9, { status_id: "s-done", status: "Done" })];
  assert.deepEqual(model.boardView(done, {}, { fields }).columns[3].rows.map((r) => r.number), [9, 8]);
  // The drawer links each blocker to its card, filter or not, in its own repository when the line names one.
  const site = card(4, { repo: "O/Site", item: "PVTI_s4", title: "Site 4" });
  const linked = [...rows, site, ticket(11, flow("blocked", { blockers: [{ repo: "o/site", number: 4, state: "OPEN" }] }))];
  assert.deepEqual(model.boardView(linked, { q: "#7" }, { fields }).blockers, {
    "o/fund#2": { item: "PVTI_2", title: "Issue 2" }, "o/fund#3": { item: "PVTI_3", title: "Issue 3" }, "o/site#4": { item: "PVTI_s4", title: "Site 4" } });
});

test("a ticket blocked by an issue the deck cannot read stands as blocked and waits elsewhere", () => {
  const rows = [card(30, { labels: ["kind:implementation"], sub: { total: 1, completed: 0 } }), ticket(31, flow("ready", { unreadable: 1 }))];
  assert.equal(model.boardView(rows, {}, { fields }).columns[0].rows.find((r) => r.number === 31).standing, "blocked");
  const lane = laneOf(model.boardView(rows, { lanes: true, readiness: true }, { fields, laneDoneShown: 3 }), "o/fund#30");
  assert.deepEqual(lane.columns.filter((c) => c.rows.some((r) => r.number === 31)).map((c) => c.id), ["readiness:elsewhere"]);
});

test("by readiness, a ticket waits elsewhere on a linked blocker GitHub calls open though its card looks done", () => {
  const epic = card(30, { labels: ["kind:implementation"], sub: { total: 4, completed: 2 } });
  const done = { status: "Done", status_id: "s-done" };
  const waits = (/** @type {number} */ number, /** @type {string[]} */ sources) =>
    ticket(number, flow("blocked", { blockers: [{ repo: null, number: number + 10, state: "OPEN", sources }] }));
  const rows = [epic, waits(31, ["github"]), waits(32, ["line", "github"]),
    ticket(41, null, { ...done, state: "CLOSED" }),            // read before it was reopened
    ticket(42, flow(""), done)];                               // open, and moved to Done by hand
  const lane = laneOf(model.boardView(rows, { lanes: true, readiness: true }, { fields, laneDoneShown: 3 }), "o/fund#30");
  const inColumn = (/** @type {string} */ id) => lane.columns.find((c) => c.id === `readiness:${id}`)?.rows.map((r) => r.number);
  assert.deepEqual([inColumn("elsewhere"), inColumn("next")], [[31, 32], undefined]);
});

test("by readiness, an epic's band has columns for what works, can start, starts next, later, or waits elsewhere", () => {
  const epic = card(30, { labels: ["kind:implementation"], sub: { total: 9, completed: 1 } });
  const b = (number, state = /** @type {string | null} */ ("OPEN"), repo = null) => ({ repo, number, state });
  const rows = [epic,
    ticket(31, flow("ready", { batch: true })),                                                   // Ready
    ticket(32, flow("ready"), { task: { id: 7, state: "working" } }),                             // Working
    ticket(33, flow("blocked", { blockers: [b(31), b(32)] }), { priority: "Urgent" }),             // Next: both can go now
    ticket(34, flow("blocked", { blockers: [b(33)] })),                                           // Later: after 33
    ticket(35, flow("blocked", { blockers: [b(31), b(12, null)] })),                              // elsewhere: #12 is not on the board
    ticket(36, flow("blocked", { untracked: ["Section D work"] })),                               // elsewhere: no ticket
    ticket(37, flow("blocked", { blockers: [b(9, "CLOSED")] })),                                  // label lags: its blocker closed
    ticket(38, flow("parked")),
    ticket(39, flow("", {})),                                                                     // no readiness label
    ticket(40, flow("blocked", { blockers: [b(41)] })), ticket(41, flow("blocked", { blockers: [b(40)] })),  // a loop
    ticket(42, null, { state: "CLOSED", status_id: "s-done", status: "Done" }),
    ticket(43, flow("ready", { blockers: [b(34)] })),                                             // labelled ready, waits on 34
    ticket(44, flow("blocked", { blockers: [b(61)] })),                                           // waits on a ready ticket of another epic
    ticket(45, flow("blocked", { blockers: [b(43)] })), ticket(46, flow("blocked", { blockers: [b(45)] })),
    ticket(47, flow("blocked", { blockers: [b(46)] })),                                           // six rounds: Later
    card(61, { parent: { number: 60, repo: "o/fund" }, flow: flow("ready", { batch: true }) }),
    ticket(48, flow("blocked", { blockers: [b(38)] })),                                           // waits on a parked one
    ticket(49, flow("blocked", { blockers: [b(39)] })),                                           // waits on an untriaged one
    ticket(50, flow("", { blockers: [b(31)] })),                                                  // no label, open blockers: not triaged
    ticket(51, flow("ready"), { prs: [{ number: 88, state: "OPEN", url: "u" }] }),                // worked outside the deck
  ];
  const lane = laneOf(model.boardView(rows, { lanes: true, readiness: true }, { fields, laneDoneShown: 3 }), "o/fund#30");
  assert.deepEqual(lane.columns.map((c) => [c.id, c.name, c.rows.map((r) => r.number)]), [
    ["readiness:working", "Working", [32, 51]], ["readiness:ready", "Ready", [31]], ["readiness:next", "Next", [33, 37, 44]],
    ["readiness:round3", "Round 3", [34]], ["readiness:round4", "Round 4", [43]], ["readiness:round5", "Round 5", [45]],
    ["readiness:later", "Later", [46, 47]], ["readiness:elsewhere", "Waits elsewhere", [36, 40, 41, 48, 49, 35]],
    ["readiness:open", "Not triaged", [39, 50]], ["readiness:parked", "Parked", [38]], ["readiness:done", "Done", [42]]]);
  assert.equal(lane.tickets.ready, 1);  // #51's open pull request means someone works it: not counted ready
  // By readiness, an epic whose only card is closed is finished, whatever Status the card still has.
  const closedEarly = [card(70, { sub: { total: 1, completed: 1 } }),
                       ticket(71, null, { state: "CLOSED", parent: { number: 70, repo: "o/fund" } })];
  assert.deepEqual(model.boardView(closedEarly, { lanes: true, readiness: true }, { fields }).lanes, []);
  assert.equal(model.boardView(closedEarly, { lanes: true, readiness: true }, { fields }).folded, 1);
  assert.equal(model.boardView(closedEarly, { lanes: true }, { fields }).folded, 0);  // by Status it is still in Backlog
  assert.ok(lane.columns.every((c) => String(c.id).startsWith("readiness:")));  // the webview drops nothing in them
  // Without Group by epic, or for No epic, the columns are the Status ones.
  assert.equal(model.boardView(rows, { readiness: true }, { fields }).lanes, null);
  const loose = lanesOf(model.boardView([card(5)], { lanes: true, readiness: true }, { fields }))[0];
  assert.deepEqual(loose.columns.map((c) => c.id), ["s-back", "s-ready", "s-prog", "s-done"]);
});

test("Keep going switches on or off for an epic of this board only, and says first what it will do", () => {
  const epic = card(30, { labels: ["kind:implementation"], sub: { total: 2, completed: 0 }, title: "Phase 0" });
  const board = { rows: [epic, ticket(31, flow("ready", { batch: true }))], fields };
  assert.deepEqual(model.boardMessage({ command: "keepGoing", item: "PVTI_30", on: true }, board), { command: "keepGoing", row: epic, on: true });
  assert.equal(model.boardMessage({ command: "keepGoing", item: "PVTI_30", on: false }, board).on, false);
  for (const bad of [{ item: "PVTI_31", on: true }, { item: "PVTI_30", on: "yes" }, { item: "PVTI_30" }, { item: "PVTI_99", on: true }]) {
    assert.equal(model.boardMessage({ command: "keepGoing", ...bad }, board), null, JSON.stringify(bad));
  }
  const asked = model.keepGoingConfirm(epic, 3);
  assert.match(asked, /^Keep going on o\/fund #30\?\nPhase 0\n\nFrom now on the deck starts this epic's ready tickets by itself/);
  assert.match(asked, /keeping at most 3 of them queued or working/);
  assert.match(asked, /you still accept and merge every pull request/);
});

test("an epic says what its next batch holds and why each other ticket waits, the same grouped or not and whatever the filter hides", () => {
  const epic = card(30, { sub: { total: 9, completed: 1 }, milestone: "Later" });
  const blocked = ticket(33, flow("blocked", { why: "Issue #33 is blocked or parked", blockers: [{ repo: null, number: 31, state: "OPEN" }] }));
  const rows = [epic,
    ticket(31, flow("ready", { batch: true, why: null }), { milestone: "Beta" }),
    ticket(32, flow("ready", { guarded: true, why: "Issue #32 is guarded; run it from its card" }), { milestone: "Beta" }), blocked,
    ticket(34, flow("ready", { why: "Issue #34 still waits on o/site#7", blockers: [{ repo: "o/site", number: 7, state: null }] })),
    ticket(35, flow("ready", { batch: true, why: null })),  // in no milestone, so the filter hides it
    ticket(36, flow("ready", { batch: true, why: null }), { task: { id: 8, state: "working" } }),  // started since the board was read
    ticket(37, flow("ready", { why: "Issue #37 is not an implementation ticket; run it from its card" }), { labels: ["kind:decision"] }),
    ticket(38, flow("ready")),  // a deck that gives no reason
    ticket(39, null, { sub: { total: 2, completed: 0 } }), ticket(40, null, { state: "CLOSED" })];
  const view = (/** @type {any[]} */ now, filter = {}) => model.boardView(now, filter, { fields }).subs.PVTI_30.run;
  const run = view(rows, { milestone: "Beta" });
  assert.deepEqual(run, view(rows, { milestone: "Beta", group: "epic" }));
  assert.deepEqual(run.batch.map((t) => [t.number, t.note]), [[31, ""], [35, "hidden by the filter, no milestone"]]);
  assert.deepEqual(view(rows).batch.map((t) => t.note), ["milestone Beta", "no milestone"]);  // set apart from the epic's own
  assert.deepEqual(run.left.map((t) => t.why), [
    "Issue #32 is guarded; run it from its card", "Issue #33 is blocked or parked", "Issue #34 still waits on o/site#7",
    "Task #8 is already working issue #36", "Issue #37 is not an implementation ticket; run it from its card",
    "The deck gives no reason. Restart it if it is older than the extension.", "Issue #39 is an epic; start its tickets from its own card"]);
  // A filter the board has no choice for hides nothing, so it is not said to.
  const bare = model.boardView(rows, { priority: "High" }, { fields: { status: fields.status } }).subs.PVTI_30.run;
  assert.deepEqual(bare.batch, view(rows).batch);

  const board = { rows, fields, filter: { milestone: "Beta" } };
  const sent = model.boardMessage({ command: "runReady", item: "PVTI_30" }, board);
  assert.deepEqual(sent.tickets, run.batch);
  const ask = model.boardReadyConfirm(epic, sent.tickets, "", sent.beyond);
  assert.match(ask, /\n#31 Issue 31\n#35 Issue 35 \(hidden by the filter, no milestone\)\n\n.*whatever the board's filter shows; it hides 1 of them\./);
  assert.match(model.keepGoingConfirm(epic, 3, "", model.epicRun(epic, board)), /Ready now:\n#31 Issue 31\n#35 Issue 35 \(hidden.*\n\n.*whole epic, whatever the board's filter shows/);

  // The batch merges: what it held back is the next one, and with nothing left to start, nothing is taken.
  const merged = rows.map((r) => (r === blocked ? ticket(33, flow("ready", { batch: true, why: null }))
    : [31, 35].includes(r.number) ? { ...r, state: "CLOSED", flow: null } : r));
  assert.deepEqual(view(merged).batch.map((t) => t.number), [33]);
  const none = merged.filter((r) => r.number !== 33);
  assert.equal(model.boardMessage({ command: "runReady", item: "PVTI_30" }, { rows: none, fields }), null);
  assert.match(model.keepGoingConfirm(epic, 3, "", model.epicRun(epic, { rows: none, fields })), /No ticket can start now/);
  const many = [epic, ...Array.from({ length: 60 }, (_, n) => ticket(100 + n, flow("ready", { batch: true })))];
  assert.deepEqual([view(many).batch.length, view(many).beyond], [50, 10]);
});

test("tickets of two repositories that share a number are cut at Run ready's cap the same whatever order the board holds them in", () => {
  const epic = card(30, { sub: { total: 51, completed: 0 } });
  const twin = (/** @type {string} */ repo, /** @type {string} */ item) => ticket(200, flow("ready", { batch: true }), { repo, item, parent: { number: 30, title: "Phase 0", repo: "o/fund" } });
  const rows = [epic, ...Array.from({ length: 49 }, (_, n) => ticket(100 + n, flow("ready", { batch: true }))), twin("o/web", "PVTI_A"), twin("o/api", "PVTI_B")];
  for (const held of [rows, [...rows].reverse()]) {
    const shown = model.boardView(held, {}, { fields }).subs.PVTI_30.run.batch.map((t) => t.item);
    const sent = model.boardMessage({ command: "runReady", item: "PVTI_30" }, { rows: held, fields }).tickets.map((t) => t.item);
    assert.deepEqual(sent, shown);
    assert.deepEqual([shown.length, shown.at(-1)], [50, "PVTI_B"]); // o/api before o/web
  }
});

// A board with an area field of four options in an order of their own, and cards in the options `areas` gives by id.
const areaBoard = { ...fields, area: { id: "A1", name: "Area", options: [["a-eng", "Engine"], ["a-docs", "Docs"], ["a-art", "Art"], ["a-web", "Website"]].map(([id, name]) => ({ id, name })) } };
const placed = (/** @type {string | null} */ id, /** @type {any} */ row) => ({ ...row, area_id: id, area: id && (areaBoard.area.options.find((o) => o.id === id) || { name: "Gone" }).name });
const finishedCard = { status_id: "s-done", status: "Done", state: "CLOSED" };
const byArea = (/** @type {any[]} */ rows, /** @type {any} */ filter = {}, /** @type {any} */ context = {}) => /** @type {any} */ (
  model.boardView(rows, { group: "area", ...filter }, { fields: areaBoard, ...context }));
const bands = (/** @type {any} */ view) => view.lanes.map((/** @type {any} */ l) => [l.area.name, l.columns.filter((/** @type {any} */ c) => !c.hidden).flatMap((/** @type {any} */ c) => c.rows).map((/** @type {any} */ r) => r.number)]);

test("by area, bands follow the field's own order with No area last, and no card is lost or an empty band shown", () => {
  const rows = [placed("a-docs", card(1)), placed(null, card(2)), placed("a-eng", card(3, { status_id: "s-prog" })), placed("a-deleted", card(4)), placed("a-docs", card(5)),
                placed("a-art", card(6, finishedCard)), card(7)]; // #7 as a deck that sends no area has it
  const view = byArea(rows);
  assert.deepEqual(bands(view), [["Engine", [3]], ["Docs", [5, 1]], ["Art", [6]], ["No area", [7, 4, 2]]]);
  assert.deepEqual(view.lanes[0].columns.map((/** @type {any} */ c) => c.name), ["Backlog", "Ready", "In progress", "Done"]);
  assert.equal(view.folded, 0, "an area is never finished: it does not fold");
  // Filters come first: a band they leave nothing in goes, and so does one with nothing outside a hidden Done.
  assert.deepEqual(bands(byArea(rows, { q: "#5" })), [["Docs", [5]]]);
  assert.deepEqual(bands(byArea(rows, { showDone: false })), [["Engine", [3]], ["Docs", [5, 1]], ["No area", [7, 4, 2]]]);
  assert.deepEqual(byArea([]).lanes, []);
  // Every option of the field deleted, or none made yet: all the cards are in No area.
  assert.deepEqual(bands(byArea(rows, {}, { fields: { ...fields, area: { id: "A1", name: "Area", options: [] } } })), [["No area", [7, 5, 4, 2, 1, 3, 6]]]);
});

// "" in the filter's areas is No area.
const areaRows = [placed("a-docs", card(1)), placed(null, card(2)), placed("a-eng", card(3, { labels: ["kind:implementation"], parent: { number: 9, title: "Epic" } })),
                  placed("a-deleted", card(4)), placed("a-docs", card(5, { parent: { number: 9, title: "Epic" } })), placed("a-art", card(6)), card(7)];
const keeps = (/** @type {any} */ filter, /** @type {any} */ boardFields = areaBoard) => model.boardView(areaRows, filter, { fields: boardFields }).columns
  .flatMap((c) => c.rows.map((r) => r.number)).sort();

test("the area filter keeps the cards of any area in it, No area among them, and adds to the other filters", () => {
  assert.deepEqual([[], ["Docs"], ["Docs", "Engine"], [""], ["", "Art"]].map((area) => keeps({ area })),
                   [[1, 2, 3, 4, 5, 6, 7], [1, 5], [1, 3, 5], [2, 4, 7], [2, 4, 6, 7]], "a card whose option was deleted is in No area, as in the bands");
  const both = ["Docs", "Engine"];
  assert.deepEqual([{ q: "#5" }, { epic: "o/fund#9" }, { kind: "implementation" }, { q: "#1", kind: "implementation" }].map((other) => keeps({ area: both, ...other })),
                   [[5], [3, 5], [3], []]);
  const view = byArea(areaRows, { area: ["Docs", ""] });
  assert.deepEqual([bands(view), view.columns[0].total, view.shown, view.total], [[["Docs", [5, 1]], ["No area", [7, 4, 2]]], 5, 5, 7]);
  assert.deepEqual([view.values.area, model.boardView(areaRows, {}, { fields }).values.area], [["Engine", "Docs", "Art", "Website"], []]);
});

test("an area the board no longer offers is left out of the filter but kept in it, so a renamed one hides no card by itself", () => {
  const renamed = { ...areaBoard, area: { ...areaBoard.area, options: areaBoard.area.options.map((o) => (o.name === "Docs" ? { ...o, name: "Guides" } : o)) } };
  const all = [1, 2, 3, 4, 5, 6, 7];
  assert.deepEqual([["Docs"], ["Docs", "Engine"], ["Guides"], ["Docs", ""]].map((area) => keeps({ area }, renamed)), [all, [3], [1, 5], [2, 4, 7]],
                   "a card read before the rename is told by its option, not by the name it was read with");
  assert.deepEqual([["Docs"], [""], ["Docs", ""]].map((area) => keeps({ area }, fields)), [all, all, all], "a board with no area field");
  assert.deepEqual(model.boardView(areaRows, { area: ["Docs", "Engine"] }, { fields: renamed }).filter.area, ["Docs", "Engine"]);
  assert.deepEqual([keeps({ area: [""] }, { ...areaBoard, area: { ...areaBoard.area, options: [] } })], [all], "a field with no options has every card in No area");
});

test("the area filter is read from a tab's state as a list of names", () => {
  const read = (/** @type {any} */ area) => model.boardFilter({ area });
  assert.deepEqual([undefined, null, "Docs", { 0: "Docs" }, ["Docs", "", 7, null, "Docs", ["Art"]]].map((area) => read(area).area), [[], [], [], [], ["Docs", ""]]);
  const long = "a".repeat(300);
  assert.deepEqual(read([long]).area, [long], "a name is not cut short: it would then match no option");
  assert.equal("area" in model.boardDisplay({ area: ["Docs"] }), false, "it is no choice of the View");
  const sent = (/** @type {any} */ filter) => /** @type {any} */ (model.boardMessage({ command: "filter", filter }, { rows: [], fields: areaBoard, filter: { area: ["Docs"], q: "x" } })).filter;
  assert.deepEqual([sent({ q: "" }).area, sent({ area: ["Docs", ""] }).area, sent({ area: [] }).area, sent({ area: [""] }).q], [["Docs"], ["Docs", ""], [], "x"]);
});

test("an epic's batch says which tickets the area filter hides", () => {
  const ready = { flow: { state: "ready", blockers: [], batch: true, why: null }, parent: { number: 9, title: "Epic" } };
  const epic = card(9, { sub: { total: 2, completed: 0 } });
  const rows = [epic, placed("a-docs", card(1, ready)), placed("a-eng", card(2, ready))];
  const board = { rows, fields: areaBoard, filter: { area: ["Docs"] } };
  assert.deepEqual(/** @type {any} */ (model.boardMessage({ command: "runReady", item: epic.item }, board)).tickets.map((/** @type {any} */ t) => [t.number, t.note]),
                   [[1, ""], [2, "hidden by the filter"]]);
});

// Cards for the filters that take several values. Docs, Engine and Art are the areas; #1 and #2 are epics, #2 under #1.
const under = (/** @type {number} */ number) => ({ parent: { number, title: `Epic ${number}` } });
const listRows = [
  placed("a-docs", card(1, { sub: { total: 2, completed: 0 }, milestone: "Beta" })),
  placed("a-eng", card(2, { sub: { total: 1, completed: 0 }, ...under(1), priority: "High", priority_id: "p-high" })),
  placed("a-docs", card(3, { ...under(1), milestone: "Beta", priority: "Urgent", priority_id: "p-urg", status: "Ready", status_id: "s-ready" })),
  placed("a-eng", card(4, { ...under(2), milestone: "1.0", labels: ["kind:implementation"], priority: "High", priority_id: "p-high", issue_type: "Bug" })),
  placed("a-art", card(5, { labels: ["kind:decision"], milestone: "1.0", priority: "Low", priority_id: "p-low", issue_type: "Feature" })),
  placed(null, card(6, { type: "PULL_REQUEST", labels: [], status: null, status_id: null }))];
const lists = (/** @type {any} */ filter, rows = listRows, /** @type {any} */ boardFields = areaBoard) => model.boardView(rows, filter, { fields: boardFields })
  .columns.flatMap((c) => c.rows.map((r) => r.number)).sort();
const everyCard = [1, 2, 3, 4, 5, 6];

for (const [key, one, several, none] of /** @type {[string, [string, number[]], [string[], number[]], number[]][]} */ ([
  ["status", ["Ready", [3]], [["Ready", "Backlog"], [1, 2, 3, 4, 5]], [6]],
  ["kind", ["implementation", [4]], [["implementation", "epic"], [1, 2, 4]], [6]],
  ["type", ["Bug", [4]], [["Bug", "Feature"], [4, 5]], [1, 2, 3, 6]],
  ["priority", ["High", [2, 4]], [["High", "Low"], [2, 4, 5]], [1, 6]],
  ["milestone", ["Beta", [1, 3]], [["Beta", "1.0"], [1, 3, 4, 5]], [2, 6]],
  // An epic is in its own choice, so it is not among the cards with no epic, as it is not in that band.
  ["epic", ["o/fund#1", [1, 2, 3]], [["o/fund#1", "o/fund#2"], [1, 2, 3, 4]], [5, 6]],
])) {
  test(`the ${key} filter takes one value, several, the cards with none, and the single string an older tab saved`, () => {
    assert.deepEqual([lists({ [key]: [] }), lists({ [key]: "" }), lists({ [key]: [one[0]] }), lists({ [key]: one[0] }), lists({ [key]: several[0] })],
                     [everyCard, everyCard, one[1], one[1], several[1]]);
    assert.deepEqual([lists({ [key]: [""] }), lists({ [key]: ["", one[0]] })], [none, [...none, ...one[1]].sort()]);
    const read = (/** @type {any} */ value) => /** @type {any} */ (model.boardFilter({ [key]: value }))[key];
    assert.deepEqual([read(one[0]), read(""), read(undefined), read({ 0: one[0] }), read([one[0], "", 7, null, one[0]])], [[one[0]], [], [], [], [one[0], ""]]);
    const sent = /** @type {any} */ (model.boardMessage({ command: "filter", filter: { [key]: several[0] } }, { rows: [], fields, filter: { q: "x", [key]: one[0] } })).filter;
    assert.deepEqual([sent[key], sent.q], [several[0], "x"]);
  });

  test(`a ${key} that left the board hides no card by itself, and stays in the filter for when it is back`, () => {
    const gone = key === "epic" ? "o/site#9" : "Gone";
    assert.deepEqual([[gone], [gone, one[0]], [gone, ""]].map((held) => lists({ [key]: held })), [everyCard, one[1], none]);
    assert.deepEqual(/** @type {any} */ (model.boardView(listRows, { [key]: [gone, one[0]] }, { fields: areaBoard }).filter)[key], [gone, one[0]]);
  });
}

test("the five filters that take several values narrow together: any value within one, and every one of them", () => {
  const all = { kind: ["epic", "implementation", "research"], priority: ["High", "Urgent"], area: ["Engine", "Docs"], milestone: ["Beta", "1.0"], epic: ["o/fund#1", "o/fund#2"] };
  assert.deepEqual(lists(all), [3, 4]);
  for (const [key, value] of Object.entries({ kind: "research", priority: "Urgent", area: "Docs", milestone: "Beta", epic: "o/fund#1" })) assert.deepEqual(lists({ ...all, [key]: [value] }), [3], key);
  assert.deepEqual(lists({ ...all, milestone: [""] }), [2]);
  assert.deepEqual(lists({ ...all, q: "#4" }), [4]);
  assert.deepEqual(lists({ kind: [""], priority: [""], area: [""], milestone: [""], epic: [""] }), [6]);
});

test("a card read before its priority was renamed is told by its option, and one whose option is gone has no priority", () => {
  const options = [{ id: "p-urg", name: "Urgent" }, { id: "p-high", name: "Soon" }];
  const renamed = { ...areaBoard, priority: { ...fields.priority, options } };
  assert.deepEqual([["Soon"], ["High"], [""]].map((priority) => lists({ priority }, listRows, renamed)), [[2, 4], everyCard, [1, 5, 6]]);
});

test("a Status left out of the filter keeps its column, empty, in its place and under its name", () => {
  const shown = (/** @type {any} */ filter) => model.boardView(listRows, filter, { fields: areaBoard }).columns.map((c) => [c.name, c.total, c.rows.map((r) => r.number).sort()]);
  assert.deepEqual(shown({ status: ["Ready"] }), [["No status", 0, []], ["Backlog", 0, []], ["Ready", 1, [3]], ["In progress", 0, []], ["Done", 0, []]]);
  assert.deepEqual(shown({ status: ["Backlog"], area: ["Docs"] }).map(([, total]) => total), [0, 1, 0, 0, 0]);
  // A card is told by its option, as its column is: not by the name it was read with, nor by an option now gone.
  const options = [{ id: "s-back", name: "Later" }, { id: "s-prog", name: "In progress" }];
  const renamed = { ...fields, status: { ...fields.status, options } };
  assert.deepEqual([["Later"], [""], ["Backlog"]].map((status) => lists({ status }, listRows, renamed)), [[1, 2, 4, 5], [3, 6], everyCard]);
});

test("Type is offered only where some card has one, and Stands on every board", () => {
  const values = (/** @type {any[]} */ rows) => model.boardView(rows, {}, { fields }).values;
  assert.deepEqual([values(listRows).type, values([card(1), card(2, { issue_type: null })]).type], [["Bug", "Feature"], []]);
  assert.deepEqual(values([]).stands, ["ready", "blocked", "parked", "guarded", "owner", "untriaged"]);
});

// A ticket in each place, in areas Docs (odd) and Engine (even), then cards that are no open ticket: an epic, a closed issue and a pull request.
const openOn = (/** @type {any[]} */ ...numbers) => ({ blockers: numbers.map((number) => ({ number, state: "OPEN" })) });
const standRows = [
  flow("ready"), flow("ready", openOn(1)), flow("blocked", openOn(1)), flow("parked"), flow("ready", { guarded: true }), flow("", { needs_owner: true }), flow(""),
  flow("blocked", { needs_owner: true, guarded: true }), flow("parked", { blockers: [{ number: 1, state: "OPEN", sources: ["github"] }] }), flow("ready", { unreadable: 1 }),
].map((f, n) => placed(n % 2 ? "a-eng" : "a-docs", card(n + 1, { flow: f, ...under(90) }))).concat([
  placed("a-docs", card(11, { ...under(90), flow: flow(""), task: { id: 7, state: "working" } })),
  placed("a-eng", card(12, { ...under(90), flow: flow("ready"), prs: [{ number: 80, state: "OPEN" }] })),
  placed("a-docs", card(90, { sub: { total: 12, completed: 0 }, flow: null })), card(91, { ...finishedCard, flow: { needs_owner: false } }), card(92, { type: "PULL_REQUEST", flow: null })]);
const stand = (/** @type {any} */ filter) => lists(filter, standRows).sort((a, b) => a - b);

test("Stands keeps the tickets that stand there as their cards say, and no epic, closed issue or pull request", () => {
  const each = ["ready", "blocked", "parked", "guarded", "owner", "untriaged"].map((stands) => [stands, stand({ stands: [stands] })]);
  // #2 and #10 are labelled ready and still wait. #11 and #12 are worked already: neither is to triage or to start.
  assert.deepEqual(each, [["ready", [1, 5]], ["blocked", [2, 3, 8, 10]], ["parked", [4, 9]], ["guarded", [5, 8]], ["owner", [6, 8]], ["untriaged", [6, 7]]]);
  assert.deepEqual([stand({ stands: ["ready", "parked"] }), stand({ stands: [] }).length], [[1, 4, 5, 9], standRows.length]);
});

test("a ticket whose Status says it is worked or Done is not ready, blocked, parked or to triage", () => {
  const moved = [{ status_id: "s-prog", status: "In progress" }, { status_id: "s-done", status: "Done" }];
  const places = [flow("ready", { batch: true }), flow("blocked", openOn(1)), flow("parked"), flow("")];
  const rows = [card(90, { sub: { total: 9, completed: 0 }, flow: null }),
    ...moved.flatMap((status, at) => places.map((f, n) => card(10 * at + n + 1, { ...under(90), ...status, flow: f }))),
    card(21, { ...under(90), ...moved[1], flow: flow("ready", { guarded: true, needs_owner: true }) })];
  const kept = (/** @type {string} */ stands) => lists({ stands: [stands] }, rows).sort((a, b) => a - b);
  assert.deepEqual(["ready", "blocked", "parked", "untriaged", "guarded", "owner"].map(kept), [[], [], [], [], [21], [21]]);
  for (const stands of ["ready", "blocked", "parked", "untriaged"]) {
    const view = model.boardView(rows, { group: "epic", readiness: true, showDone: true, stands: [stands] }, { fields });
    assert.deepEqual(view.lanes, [], stands);
  }
  // The column a merge sets is Done by whatever name, for the cards and for what an epic's batch says is hidden.
  const shipped = { ...fields, status: { ...fields.status, options: [...fields.status.options, { id: "s-ship", name: "Shipped" }] } };
  const done = [rows[0], card(1, { ...under(90), status_id: "s-ship", status: "Shipped", flow: flow("ready", { batch: true }) })];
  const view = model.boardView(done, { stands: ["ready"] }, { fields: shipped, doneStatus: "Shipped" });
  assert.deepEqual(view.columns.flatMap((c) => c.rows), []);
  assert.equal(view.subs.PVTI_90.run.batch[0].note, "hidden by the filter");
  const run = model.epicRun(done[0], { rows: done, fields: shipped, filter: { stands: ["ready"] }, doneStatus: "Shipped" });
  assert.equal(run.batch[0].note, "hidden by the filter");
});

test("Status, Stands and Type narrow with the area and with each other", () => {
  const rows = standRows.map((row) => ({ ...row, issue_type: row.number % 3 ? "Bug" : "Feature", ...(row.number > 5 && row.number < 11 ? { status: "Ready", status_id: "s-ready" } : {}) }));
  const kept = (/** @type {any} */ filter) => lists(filter, rows).sort((a, b) => a - b);
  assert.deepEqual([{ stands: ["blocked"] }, { status: ["Ready"] }, { type: ["Feature"] }].map((filter) => kept({ area: ["Engine"], ...filter })), [[2, 8, 10], [6, 8, 10], [6, 12]]);
  assert.deepEqual([kept({ stands: ["blocked"], status: ["Ready"] }), kept({ stands: ["blocked"], type: ["Feature"] }), kept({ stands: ["untriaged"], status: ["Ready"], type: ["Bug"], area: ["Docs"] })], [[8, 10], [3], [7]]);
});

test("by readiness, a Stands filter leaves the cards it keeps in the columns they had, and only those columns", () => {
  const columns = (/** @type {any} */ filter) => laneOf(model.boardView(standRows, { group: "epic", readiness: true, ...filter }, { fields: areaBoard }), "o/fund#90")
    .columns.map((c) => [c.name, c.rows.map((r) => r.number).sort((a, b) => a - b)]);
  assert.deepEqual(columns({}), [["Working", [11, 12]], ["Ready", [1, 5]], ["Next", [2, 3, 8]], ["Waits elsewhere", [10]], ["Not triaged", [6, 7]], ["Parked", [4, 9]]]);
  assert.deepEqual([["ready"], ["blocked"], ["parked"], ["untriaged"], ["guarded"], ["owner"]].map((stands) => columns({ stands })),
                   [[["Ready", [1, 5]]], [["Next", [2, 3, 8]], ["Waits elsewhere", [10]]], [["Parked", [4, 9]]], [["Not triaged", [6, 7]]],
                    [["Ready", [5]], ["Next", [8]]], [["Next", [8]], ["Not triaged", [6]]]]);
});

test("a tab saved before Status, Stands and Type were filters loads with none of them, and an unknown place is dropped", () => {
  const old = { q: "Issue", kind: ["research"], priority: "High", area: ["Docs"], group: "epic" };
  const { status, stands, type, kind, priority } = model.boardFilter(old);
  assert.deepEqual([status, stands, type, kind, priority], [[], [], [], ["research"], ["High"]]);
  const sent = (/** @type {any} */ filter) => /** @type {any} */ (model.boardMessage({ command: "ready", filter }, { rows: [], fields })).filter;
  assert.deepEqual([sent(old).stands, sent({ stands: ["ready", "", "elsewhere", 7, "ready"] }).stands, sent({ status: ["Ready", ""], type: "Bug" }).status], [[], ["ready"], ["Ready", ""]]);
});

test("an epic's batch says which tickets the Stands filter hides", () => {
  const rows = [card(1, { sub: { total: 2, completed: 0 } }), ...[2, 3].map((n) => card(n, { ...under(1), flow: flow("ready", { batch: true, guarded: n === 3 }) }))];
  const run = model.boardView(rows, { stands: ["guarded"] }, { fields }).subs.PVTI_1.run;
  assert.deepEqual(run.batch.map((/** @type {any} */ t) => [t.number, t.note]), [[2, "hidden by the filter"], [3, ""]]);
});

test("an epic's drawer lists all its sub-issues whatever the filters hide, and notes the milestones none of them is for", () => {
  const ready = { flow: flow("ready", { batch: true }), labels: ["kind:implementation"] };
  const rows = [card(1, { sub: { total: 4, completed: 0 }, milestone: "1.0" }), ...["Beta", "1.0", "Later", null].map((milestone, n) => card(n + 2, { ...under(1), ...ready, milestone }))];
  const sub = (/** @type {any} */ filter) => model.boardView(rows, filter, { fields: areaBoard }).subs.PVTI_1;
  const notes = (/** @type {any} */ filter) => sub(filter).run.batch.map((/** @type {any} */ t) => t.note);
  const hiding = { kind: ["epic"], priority: ["High", ""], area: [""], milestone: ["Later"], epic: ["o/fund#1", ""] };
  assert.deepEqual([lists(hiding, rows), sub(hiding).rows.map((r) => r.number)], [[], [2, 3, 4, 5]]);
  assert.deepEqual(notes({ milestone: ["Beta", "1.0"] }), ["", "", "hidden by the filter, milestone Later", "hidden by the filter, no milestone"]);
  assert.deepEqual(notes({ milestone: ["Beta", ""] }), ["", "hidden by the filter, milestone 1.0", "hidden by the filter, milestone Later", ""]);
  assert.deepEqual(notes({ milestone: ["Gone"] }), notes({}), "one that left the board is not what the tickets are compared with");
});

test("an epic whose last sub-issue left the board is still a choice of the Epic filter, and no card with no epic", () => {
  // o/fund#1 still counts its sub-issue on GitHub, but that ticket is on the board no more.
  const rows = [card(1, { sub: { total: 1, completed: 0 } }), card(2, { sub: { total: 1, completed: 0 } }), card(3, under(2)), card(4)];
  assert.deepEqual([["o/fund#1"], [""]].map((epic) => lists({ epic }, rows)), [[1], [4]]);
  const { epic } = model.boardView(rows, {}, { fields: areaBoard }).values;
  assert.deepEqual(epic.map((/** @type {any} */ e) => [e.key, e.label, e.title]), [["o/fund#1", "#1", "Issue 1"], ["o/fund#2", "#2", "Epic 2"]]);
});

test("every epic a board can offer stays ticked and applied, the first ticked too", () => {
  const rows = Array.from({ length: 501 }, (_, n) => card(n + 1000, under(n + 1)));
  const epic = rows.map((_, n) => `o/fund#${n + 1}`);
  const view = model.boardView(rows, { epic }, { fields });
  assert.deepEqual([view.filter.epic.length, view.shown], [501, 501]);
});

test("the epics ticked on other boards do not push a board's own out of the tab's filter", () => {
  const rows = [card(1, under(1)), card(2)];
  // A tab carries its ticks from board to board: after this board's one, 4,000 on each of two others and 2,002 on a third.
  const epic = ["o/fund#1", ...Array.from({ length: 10002 }, (_, n) => `o/other#${n + 1}`)];
  const message = model.boardMessage({ command: "filter", filter: { epic } }, { rows, fields, filter: {} });
  const view = model.boardView(rows, message.filter, { fields });
  assert.deepEqual([view.filter.epic.length, view.shown], [10003, 1]);
});

test("finished epics fold unless the filter names an epic that the board has", () => {
  const rows = [card(1, { sub: { total: 1, completed: 1 } }), card(3, { ...under(1), ...finishedCard }), card(4)];
  const folded = (/** @type {any} */ epic) => model.boardView(rows, { group: "epic", epic }, { fields }).folded;
  assert.deepEqual([[], ["o/site#9"], ["o/fund#1"]].map(folded), [1, 1, 0]);
});

test("a board without an area field is not grouped by area, and a saved choice of it waits for one that has it", () => {
  const rows = [card(1), card(2, { status_id: "s-prog" })];
  const view = model.boardView(rows, { group: "area", readiness: true }, { fields });
  assert.deepEqual([view.lanes, view.filter.group], [null, "area"]);
  assert.deepEqual(view.columns, model.boardView(rows, {}, { fields }).columns);
  assert.deepEqual(model.boardDisplay({ group: "area" }).lanes, false, "an older build opens it by Status");
  assert.equal(/** @type {any} */ (model.boardMessage({ command: "filter", filter: { group: "area" } }, { rows, fields })).filter.group, "area");
});

test("a board whose area field is its Status field is not grouped by area", () => {
  const rows = [card(1), card(2, { status_id: "s-prog" })];
  const same = { ...fields, area: fields.status };
  const view = model.boardView(rows, { group: "area" }, { fields: same });
  assert.deepEqual([view.lanes, view.byArea, view.area, view.filter.group], [null, false, true, "area"]);
  assert.deepEqual(view.columns, model.boardView(rows, {}, { fields: same }).columns);
  assert.equal(byArea(rows).byArea, true);
});

test("an area's heading counts issues alone: a pull request or a draft is a card in the band and no ticket", () => {
  const rows = [card(1), card(2, { type: "PULL_REQUEST", state: "MERGED", status: "Done", status_id: "s-done" }),
                card(3, { type: "PULL_REQUEST" }), card(4, { type: "DRAFT_ISSUE" })].map((row) => placed("a-eng", row));
  for (const readiness of [false, true]) {
    const [engine] = byArea(rows, { readiness }).lanes;
    assert.deepEqual(engine.area.counts, { open: 1, ready: 0, working: 0, blocked: 0, done: 0 }, `readiness ${readiness}`);
    assert.equal(engine.columns.reduce((/** @type {number} */ n, /** @type {any} */ c) => n + c.rows.length, 0), 4);
  }
});

test("an epic is a card in the band of its own area, under none of its tickets' areas, and is not counted in the heading", () => {
  const blockedBy = (/** @type {number} */ number) => flow("blocked", { blockers: [{ number, state: "OPEN" }] });
  const parent = { number: 1, title: "One" };
  const rows = [placed("a-art", card(1, { sub: { total: 7, completed: 2 } })), placed("a-eng", card(9, { parent, sub: { total: 1, completed: 1 }, ...finishedCard })),
                placed("a-eng", card(2, { parent, flow: flow("ready") })), placed("a-eng", card(3, { parent, flow: blockedBy(2) })),
                placed("a-eng", card(4, { flow: flow("ready"), task: { id: 7, state: "working" } })), placed("a-eng", card(5, { flow: blockedBy(99), status: "In progress", status_id: "s-prog" })),
                placed("a-eng", card(6, { flow: flow("") })), placed("a-eng", card(7, finishedCard)), placed("a-eng", card(8, { state: "CLOSED" }))];
  for (const readiness of [false, true]) {
    const [engine, art] = byArea(rows, { readiness }).lanes;
    // A closed issue is done whatever its Status, and one in progress is worked, though something still blocks it.
    assert.deepEqual(engine.area, { name: "Engine", counts: { open: 5, ready: 1, working: 2, blocked: 1, done: 2 } }, `readiness ${readiness}`);
    assert.deepEqual([art.area.name, Object.values(art.area.counts), art.columns.flatMap((/** @type {any} */ c) => c.rows).map((/** @type {any} */ r) => r.number)], ["Art", [0, 0, 0, 0, 0], [1]]);
    assert.ok(engine.columns.some((/** @type {any} */ c) => c.rows.some((/** @type {any} */ r) => r.number === 9)), "a sub-epic is a card too");
  }
});

test("an area's band by readiness counts rounds over the whole board, in No area too", () => {
  const after = (/** @type {number} */ number) => flow("blocked", { blockers: [{ number, state: "OPEN" }] });
  const rows = [placed("a-eng", card(1, { flow: flow("ready") })), placed("a-docs", card(2, { flow: after(1) })), placed("a-art", card(3, { flow: after(2) })),
                placed(null, card(4, { flow: after(3) }))];
  const columns = (/** @type {any} */ view) => view.lanes.map((/** @type {any} */ l) => [l.area.name, l.columns.map((/** @type {any} */ c) => c.name)]);
  assert.deepEqual(columns(byArea(rows, { readiness: true })), [["Engine", ["Ready"]], ["Docs", ["Next"]], ["Art", ["Round 3"]], ["No area", ["Round 4"]]]);
  assert.deepEqual(columns(byArea(rows, { readiness: true, q: "#4" })), [["No area", ["Round 4"]]], "a blocker the search hides still counts");
});

test("Done in an area's band shows its three newest until that band alone is shown whole", () => {
  const rows = ["a-eng", "a-docs", null].flatMap((id, band) => [1, 2, 3, 4, 5].map((n) => placed(id, card(band * 5 + n, finishedCard))));
  const done = (/** @type {any} */ view) => view.lanes.map((/** @type {any} */ l) => l.columns.at(-1)).map((/** @type {any} */ c) => [c.rows.map((/** @type {any} */ r) => r.number), c.more, c.total]);
  for (const readiness of [false, true]) {
    const view = byArea(rows, { readiness });
    assert.deepEqual(done(view), [[[5, 4, 3], 2, 5], [[10, 9, 8], 2, 5], [[15, 14, 13], 2, 5]]);
    assert.equal(view.lanes[0].area.counts.done, 5);
    for (const lane of [0, 2]) {
      const open = done(byArea(rows, { readiness, laneDone: [view.lanes[lane].key] })); // as Show all sends it
      assert.deepEqual(open.map(([shown]) => shown.length), [0, 1, 2].map((n) => (n === lane ? 5 : 3)));
    }
    assert.deepEqual(done(byArea(rows, { readiness }, { laneDoneShown: 1 })).map(([shown]) => shown.length), [1, 1, 1]);
  }
});

test("the collapsed bands of a saved filter are read for each board and grouping, only as band keys, and only so many", () => {
  const read = (/** @type {any} */ collapsed) => /** @type {any} */ (model.boardFilter({ collapsed }).collapsed);
  const held = { "acme/7": { epic: ["o/fund#4", "none"], area: ["area:a-eng", "area:"] }, "solo/repo:notes": { epic: ["none"], area: [] } };
  assert.deepEqual(read(held), held);
  for (const none of [undefined, null, "acme/7", 7, [held], { "acme/7": null }, { "acme/7": { epic: "none" } }, { "not a board": { epic: ["none"] } }]) {
    assert.deepEqual(read(none), {}, JSON.stringify(none));
  }
  assert.deepEqual(read({ "acme/7": { epic: ["none", "none", 4, "4", "<b>#1", "o/fund#4"], size: ["none"] } }), { "acme/7": { epic: ["none", "o/fund#4"], area: [] } });
  // Past the limits, the bands and the boards collapsed last are kept: a toggle still takes effect.
  // A board is read up to 5,000 items, and a card created since can add a band: those are all kept too.
  const many = Array.from({ length: 12000 }, (_, n) => `o/fund#${n + 1}`);
  assert.equal(read({ "acme/7": { epic: many.slice(0, 5001) } })["acme/7"].epic.length, 5001);
  const kept = read({ "acme/7": { epic: many } })["acme/7"].epic;
  assert.deepEqual([kept.length, kept.at(-1)], [10000, "o/fund#12000"]);
  const boards = Object.keys(read(Object.fromEntries(many.map((_, n) => [`acme/${n + 1}`, { epic: ["none"] }]))));
  assert.deepEqual([boards.length, boards.at(-1)], [10, "acme/12000"]);
});

test("a band collapsed on this board as it is grouped is marked so with its cards kept, and any other is expanded", () => {
  const under = { parent: { number: 1, title: "One" } };
  const rows = [placed("a-eng", card(1, { sub: { total: 1, completed: 0 } })), placed("a-docs", card(2, under)), placed(null, card(3))];
  const collapsed = { "acme/7": { epic: ["none"], area: ["area:a-docs", "area:"] }, "acme/8": { epic: ["o/fund#1"], area: ["area:a-eng"] } };
  const lanes = (/** @type {string} */ group, /** @type {string} */ board, /** @type {any} */ filter = {}) => /** @type {any} */ (
    model.boardView(rows, { group, collapsed, ...filter }, { fields: areaBoard, board })).lanes.map((/** @type {any} */ l) => [l.key, l.collapsed]);
  assert.deepEqual(lanes("epic", "acme/7"), [["o/fund#1", false], ["none", true]]);
  assert.deepEqual(lanes("epic", "acme/8"), [["o/fund#1", true], ["none", false]]);
  assert.deepEqual(lanes("area", "acme/7"), [["area:a-eng", false], ["area:a-docs", true], ["area:", true]]);
  assert.deepEqual(lanes("area", "acme/9"), [["area:a-eng", false], ["area:a-docs", false], ["area:", false]]);
  assert.deepEqual(lanes("area", "acme/7", { readiness: true, q: "#2" }), [["area:a-docs", true]]);
  assert.deepEqual(bands(byArea(rows, { collapsed }, { board: "acme/7" })), bands(byArea(rows)), "their cards are still sent, to be opened from a link");
});

test("a band gone from a board read whole is dropped from the saved filter, however it is grouped; one the filter hides is kept", () => {
  const under = (/** @type {number} */ number) => ({ parent: { number, title: `Epic ${number}` } });
  const rows = [placed("a-eng", card(2, under(1))), placed("a-docs", card(3, under(9)))];
  const held = { epic: ["o/fund#1", "o/fund#5", "o/fund#9", "none"], area: ["area:a-eng", "area:a-gone", "area:"] };
  const other = { epic: ["o/fund#5"], area: ["area:a-gone"] };
  const kept = (/** @type {any} */ filter, /** @type {any} */ context = {}) => /** @type {any} */ (model.boardView(rows, { collapsed: { "acme/7": held, "acme/8": other }, ...filter },
    { fields: areaBoard, board: "acme/7", ...context })).filter.collapsed;
  const left = { epic: ["o/fund#1", "o/fund#9", "none"], area: ["area:a-eng", "area:"] };
  for (const group of ["epic", "area", "status"]) assert.deepEqual(kept({ group, q: "#2" }), { "acme/7": left, "acme/8": other }, group);
  const all = { "acme/7": held, "acme/8": other };
  assert.deepEqual(kept({ group: "epic" }, { partial: true }), all, "an epic may be among the cards not read");
  assert.deepEqual(kept({ group: "area" }, { fields }), { "acme/7": { ...held, epic: left.epic }, "acme/8": other }, "a board whose area field is not read, or gone for now");
});

const GROUPINGS = [{}, { group: "epic" }, { group: "epic", readiness: true }, { group: "epic", showDone: false }, { group: "epic", finished: true, q: "tiles" },
                   { group: "area" }, { group: "area", readiness: true }];

// How many elements `run` reads of all the arrays it goes through, with a loop or an array's own method. One that stops
// early counts whole.
function elementsRead(/** @type {() => void} */ run) {
  const own = /** @type {any} */ (Array.prototype);
  const names = [Symbol.iterator, "filter", "find", "findIndex", "some", "every", "map", "flatMap", "forEach", "reduce", "includes", "indexOf"];
  const kept = names.map((name) => own[name]);
  let read = 0;
  names.forEach((name, i) => { own[name] = function (/** @type {any[]} */ ...args) { read += this.length; return kept[i].apply(this, args); }; });
  try { run(); } finally { for (let i = 0; i < names.length; i++) own[names[i]] = kept[i]; }
  return read;
}

test("a board of 2,000 cards is laid out without reading them all again for each band, column, epic or task", () => {
  for (const epics of [20, 400]) {
    const { rows, fields: big, tasks } = bigBoard(2000, { epics });
    /** @type {any} */
    let badges;
    // Measured at under 2 a card; each card against each task is over 100.
    assert.ok(elementsRead(() => { badges = model.boardBadges(rows, tasks); }) < 10 * rows.length, `badges, ${epics} epics`);
    for (const filter of GROUPINGS) {
      const read = elementsRead(() => model.boardView(rows, filter, { fields: big, badges }));
      // Measured at 47 to 116 a card, no more with more epics; all cards again for each of 400 epics is over 2,000.
      assert.ok(read < 150 * rows.length, `${JSON.stringify(filter)}, ${epics} epics: ${read / rows.length} a card`);
    }
  }
});

test("a board of 2,000 cards is laid out without reading them all again for each Status column", () => {
  const { rows, fields: big } = bigBoard();
  // Columns with no cards in them: what is read for each must not grow with the board's cards.
  const options = [...big.status.options, ...Array.from({ length: 200 }, (_, i) => ({ id: `spare-${i}`, name: `Spare ${i}` }))];
  const wide = { ...big, status: { ...big.status, options } };
  for (const filter of GROUPINGS) {
    const read = elementsRead(() => model.boardView(rows, filter, { fields: wide }));
    // Measured at 54 to 116 a card. All cards again for each of 200 columns is 200 more, and so is each band's.
    assert.ok(read < 150 * rows.length, `${JSON.stringify(filter)}: ${read / rows.length} a card`);
  }
});

test("each band of a board of 2,000 cards holds its own epic's cards, in the order of the board's columns", () => {
  const { rows, fields: big } = bigBoard();
  const view = model.boardView(rows, { group: "epic", finished: true, allDone: true, laneDone: ["none"] }, { fields: big, laneDoneShown: 2000 });
  const heads = new Set(lanesOf(view).map((l) => l.key));
  assert.ok(heads.size > 50);
  for (const lane of lanesOf(view)) {
    lane.columns.forEach((column, i) => assert.deepEqual(column.rows.map((r) => r.number), view.columns[i].rows
      .filter((r) => (r.parent ? `acme/app#${r.parent.number}` : "none") === lane.key && !heads.has(`acme/app#${r.number}`)).map((r) => r.number), `${lane.key} ${column.name}`));
  }
});

test("the message of a layout carries each card once, however many places show it, within its size", () => {
  const { rows, fields: big } = bigBoard();
  for (const filter of GROUPINGS) {
    const view = model.boardView(rows, filter, { fields: big });
    const packed = model.packBoard(view), sent = JSON.stringify(packed);
    const urls = sent.match(/"https:\/\/github\.com\/acme\/app\/issues\/\d+"/g) || [];
    assert.deepEqual([urls.length, new Set(urls).size], [Object.keys(packed.cards).length, Object.keys(packed.cards).length], JSON.stringify(filter));
    // Measured at under 1.0 kB a card; a card in every place that shows it takes the board grouped by epic to 1.8 kB.
    assert.ok(sent.length < 1200 * rows.length, `${JSON.stringify(filter)}: ${sent.length}`);
    const items = (/** @type {any[]} */ columns) => columns.map((c) => c.rows.map((/** @type {any} */ r) => r.item));
    assert.deepEqual(packed.columns.map((c) => c.rows), items(view.columns));
    assert.deepEqual(packed.lanes && packed.lanes.map((l) => l.columns.map((/** @type {any} */ c) => c.rows)), view.lanes && view.lanes.map((l) => items(l.columns)));
  }
});

test("a packed layout tells which sub-issues closed early, and holds a card that only its epic's list shows", () => {
  const under = { number: 1, title: "Docs" };
  const rows = [card(1, { sub: { total: 2, completed: 1 } }), card(2, { parent: under, state: "CLOSED" }), card(3, { parent: under })];
  const { cards, columns, subs } = model.packBoard(model.boardView(rows, { q: "Issue 1" }, { fields }));
  assert.deepEqual([columns.flatMap((c) => c.rows), subs.PVTI_1.rows, subs.PVTI_1.early], [["PVTI_1"], ["PVTI_3", "PVTI_2"], ["PVTI_2"]]);
  assert.deepEqual([cards.PVTI_1, cards.PVTI_2, cards.PVTI_3], rows);
});

test("a card's task is the one its row names, else the first open one on its issue in its project", () => {
  const rows = [card(1, { task: { id: 9, state: "working" } }), card(2), card(3, { project: null }), card(4, { task: { id: 6, state: "working" } })];
  const tasks = [task(6, "merged", { issue: 4 }), task(7, "working", { issue: 1 }), task(8, "working", { issue: 2, project: "web" }), task(9, "queued"),
                 task(10, "held", { issue: 2 }), task(11, "working", { issue: 2 }), task(12, "working", { issue: 3 }), task(13, "ready", { issue: 4 })];
  assert.deepEqual(Object.entries(model.boardBadges(rows, tasks)).map(([item, b]) => [item, b.id]), [["PVTI_1", 9], ["PVTI_2", 10], ["PVTI_4", 13]]);
});

test("an epic's band counts its tickets and lists the ones Run ready starts; the message takes only those", () => {
  const epic = card(30, { labels: ["kind:implementation"], sub: { total: 6, completed: 0 } });
  const rows = [epic,
    ticket(31, flow("ready", { batch: true })),
    ticket(32, flow("ready", { guarded: true })),
    ticket(33, flow("blocked", { guarded: true, blockers: [{ number: 31, state: "OPEN" }] })),
    ticket(34, flow("ready", { batch: true }), { task: { id: 4, state: "working" } }),  // being worked already
    ticket(35, flow("ready", { batch: true })),
    card(36, { parent: { number: 99, repo: "o/fund" }, flow: flow("ready", { batch: true }) }),  // another epic
    ticket(37, flow("ready", { blockers: [{ repo: null, number: 31, state: "OPEN" }] }))];  // labelled ready, still waits
  const view = model.boardView(rows, { lanes: true, q: "#33" }, { fields });
  const lane = laneOf(view, "o/fund#30");
  // From every card under the epic, not only those the search shows; #37 counts as blocked, not ready.
  const { left, ...counts } = lane.tickets;
  assert.deepEqual(left.map((t) => t.number), [32, 33, 34, 37]);
  assert.deepEqual(counts, { ready: 3, blocked: 2, guarded: 2, running: 1,
                                   batch: [{ item: "PVTI_31", number: 31, title: "Issue 31" }, { item: "PVTI_35", number: 35, title: "Issue 35" }] });
  const other = laneOf(model.boardView(rows, { lanes: true }, { fields }), "o/fund#99");
  assert.equal(other.tickets, null);  // its epic is not on this board
  const board = { rows, fields };
  const sent = model.boardMessage({ command: "runReady", item: "PVTI_30" }, board);
  assert.deepEqual([sent.command, sent.row.number, sent.tickets.map((t) => t.number)], ["runReady", 30, [31, 35]]);
  assert.equal(model.boardMessage({ command: "runReady", item: "PVTI_31" }, board), null);  // not an epic
  assert.equal(model.boardMessage({ command: "runReady", item: "PVTI_30" }, { rows: rows.map((r) => ({ ...r, flow: null })), fields }), null);
  const many = [epic, ...Array.from({ length: 60 }, (_, n) => ticket(100 + n, flow("ready", { batch: true })))];
  assert.equal(model.boardMessage({ command: "runReady", item: "PVTI_30" }, { rows: many, fields }).tickets.length, 50);

  const asked = model.boardReadyConfirm(epic, sent.tickets);
  assert.match(asked, /^Start 2 ready tickets of o\/fund #30\?\nIssue 30\n\n#31 Issue 31\n#35 Issue 35\n\nThese are all the epic's tickets that can start now, whatever the board's filter shows\./);
  assert.match(asked, /one batch.*later.*Keep going\.\n\nEach is assigned to you on GitHub/);
  assert.match(asked, /Guarded tickets, spikes and decisions are left to their own Run/);
  assert.match(model.boardReadyConfirm(epic, many.slice(1, 51).map((r) => ({ number: r.number, title: r.title })), "", 10),
               /\nand 38 more: #112, .*#149\n\nThese are the first 50 of the epic's tickets that can start now, .*The other 10 wait for another Run ready/);
  assert.deepEqual(model.boardReadySummary({ started: [{ issue: 31 }], skipped: [{ number: 35, reason: "Issue #35 is guarded; run it from its card" }] }),
                   { started: 1, text: "Queued 1 ticket: #31. Skipped 1: #35: Issue #35 is guarded; run it from its card" });
  assert.deepEqual(model.boardReadySummary({ started: [], skipped: [] }), { started: 0, text: "No ticket was queued." });
  assert.equal(model.boardReadySummary(null).started, 0);
  // Run on a guarded card says so.
  assert.match(model.boardRunConfirm(rows[2], "dev"), /It is guarded: it reaches risk limits, a broker, credentials or capital/);
  assert.doesNotMatch(model.boardRunConfirm(rows[1], "dev"), /guarded/);
});

test("the sidebar's messages act only on tasks in the state, as they allow, and boards the deck listed", () => {
  const tasks = [task(1, "ready", { actions: ["accept"], attachable: true, session_id: "5292589e", pr: "https://github.com/o/r/pull/1", worktree: "/w" }),
                 task(2, "working", { attachable: true, session_id: "bad id" })];
  const known = { tasks, boards: { boards: [{ key: "o/3", title: "Fund" }] } };
  const check = (message) => model.sidebarMessage(message, known);
  assert.equal(check({ command: "act", id: 1, action: "accept" }).task.id, 1);
  assert.equal(check({ command: "act", id: 1, action: "merge" }), null);
  assert.equal(check({ command: "act", id: 3, action: "accept" }), null);
  assert.equal(check({ command: "attach", id: 1 }).command, "attach");
  assert.equal(check({ command: "attach", id: 2 }), null);
  assert.equal(check({ command: "openPullRequest", id: 2 }), null);
  assert.equal(check({ command: "openWorktree", id: 1 }).task.worktree, "/w");
  assert.deepEqual(check({ command: "openBoard", key: "o/3" }), { command: "openBoard", key: "o/3" });
  assert.deepEqual(check({ command: "openBoard" }), { command: "openBoard", key: "" });
  assert.equal(check({ command: "pickBoard", key: "x/1" }), null);
  for (const command of ["start", "stop", "restart", "forceStop", "pause", "resume", "newTask", "doctor", "addProject"]) {
    assert.deepEqual(check({ command, id: 1 }), { command });
  }
  for (const bad of [null, { command: "eval" }, { command: "openTask", id: "1; rm" }]) assert.equal(check(bad), null);
  assert.ok(model.SIDEBAR_COMMANDS.has("openTask") && !model.SIDEBAR_COMMANDS.has("move"));
  assert.deepEqual(model.formMessage({ command: "submit", form: { title: "x" } }), { command: "submit", form: { title: "x" } });
  assert.equal(model.formMessage({ command: "submit" }), null);
  assert.equal(model.formMessage({ command: "post" }), null);
});

test("the sidebar's snapshot keeps the picked board only while the deck lists it", () => {
  const state = { runner: { slots: 2, in_use: 0, windows: [], paused: false }, tasks: [task(1, "ready")], deck: { pid: 1, started: 0, version: "0.9.0" },
                  others: [], projects: [{ name: "fund" }] };
  const boards = { boards: [{ key: "o/3", title: "Fund", owner: "o", number: 3 }, { key: "o/2", title: "Ops", owner: "o", number: 2 }], problems: ["x: no access"] };
  const shown = model.sidebarModel({ state, offline: null, url: "u", now: 0, versions: { extension: "0.9.0" }, boards, board: "o/2" });
  assert.deepEqual([shown.board, shown.boards.length, shown.needs, shown.projects], ["o/2", 2, 1, 1]);
  assert.deepEqual(shown.projectNames, state.projects.map((/** @type {any} */ p) => p.name));
  assert.deepEqual(shown.boardProblems, ["x: no access"]);
  assert.equal(model.sidebarModel({ state, offline: null, url: "u", now: 0, versions: {}, boards, board: "o/9" }).board, "o/3");
  const stopped = model.sidebarModel({ state: null, offline: "stopped", url: "u", now: 0, versions: {}, boards: null, boardsError: "down" });
  assert.deepEqual([stopped.sections, stopped.board, stopped.boardProblems], [[], "", ["down"]]);
});

test("a board counts the items its sign-in may not read, and offers the wider sign-in where that would show them", () => {
  assert.deepEqual(model.boardHidden({ count: 3, widen: true }), { text: "3 items from private repositories can't be shown", widen: true });
  assert.deepEqual(model.boardHidden({ count: 1, widen: false }), { text: "1 item from a private repository can't be shown", widen: false });
  assert.equal(model.boardHidden({ count: 3, widen: true }, true)?.text, "At least 3 items from private repositories can't be shown");
  for (const none of [null, undefined, { count: 0, widen: true }, { count: "3" }]) assert.equal(model.boardHidden(none), null);
  const board = (/** @type {any} */ hidden) => ({ rows: [], fields: {}, hidden });
  assert.deepEqual(model.boardMessage({ command: "widen" }, board({ count: 3, widen: true })), { command: "widen" });
  assert.equal(model.boardMessage({ command: "widen" }, board({ count: 3, widen: false })), null);
  assert.equal(model.boardMessage({ command: "widen" }, board(null)), null);
});

test("a personal account's board is named by its repository, and its cards are made and moved as a Project's are", () => {
  const listed = { problems: ["acme: no access"], boards: [
    { key: "acme/7", title: "App", owner: "acme", number: 7, repos: ["acme/app"] },
    { key: "solo/repo:notes", title: "Notes", owner: "Solo", number: "repo:notes", repos: ["Solo/Notes"] }] };
  assert.deepEqual(model.boardChoices(listed).map((b) => [b.key, b.source]), [["acme/7", "acme #7"], ["solo/repo:notes", "Issues of Solo/Notes"]]);
  assert.equal(model.boardSource({ owner: "solo", number: "repo:notes", repos: [] }), "Issues of solo/notes");
  assert.deepEqual(model.boardProblems(listed, "slow"), ["acme: no access", "slow"]);
  assert.deepEqual(model.boardProblems(null), []);
  const made = (key) => model.boardCreate({ title: "New", repo: "solo/notes" }, { rows: [], fields: {}, repos: ["solo/notes"], key }).body;
  assert.deepEqual([made("solo/repo:notes").owner, made("solo/repo:notes").number, made("acme/7").number], ["solo", "repo:notes", 7]);
  const boards = model.settingsView({ schema: [], values: { board_status: { "solo/repo:notes": {}, "solo/notes": {} } } }).boardStatus.boards;
  assert.deepEqual(boards.map((b) => b.key), ["solo/repo:notes"]);
});

test("a sign-in or sign-out reads the board list again, with the GitHub rows", () => {
  assert.deepEqual(model.heardReads(["signin"]), { github: true, boards: true, state: true, board: [] });
  assert.deepEqual(model.heardReads(["*"]), { github: true, boards: true, state: true, board: ["*"] });
  assert.deepEqual(model.heardReads(["board:acme/1", "board:acme/2"]), { github: false, boards: false, state: false, board: ["acme/1", "acme/2"] });
  assert.deepEqual(model.heardReads(["boards"]), { github: false, boards: true, state: true, board: [] });
  assert.deepEqual(model.heardReads(["status"]), { github: false, boards: false, state: true, board: [] });
});

const detail = (extra = {}) => task(14, "working", {
  prompt: "Fix it", report: "", findings: [], answers: [], tickets: [], worktree: "/src/fund/.claude/worktrees/t14", ...extra });

test("a task page opens on what needs you, and has a tab only for what the task holds", () => {
  const keys = (t) => model.taskTabs(t).map((tab) => tab.key);
  assert.deepEqual(keys(detail()), ["changes", "brief"]);
  assert.deepEqual(keys(detail({ waiting: true, asked: "Which?", session_id: "id0", report: "# R",
                                 review: { verdict: "REVISE" }, tests: { passed: false, round: 1 } })),
                   ["question", "report", "findings", "changes", "tests", "session", "brief"]);
  assert.equal(model.taskTabs(detail({ state: "answered", last: "Done." }))[0].label, "Last message");
  // The tab names the agent whose findings the page shows, as the deck sends it: a later round's findings can come
  // from another agent than the saved verdict.
  const agents = { worker: "Copilot", reviewer: "Copilot", reviewed_by: "Claude" };
  assert.equal(model.taskTabs(detail({ review: { verdict: "APPROVED" }, agents, findings_by: "Claude" }))[0].label, "Claude findings");
  assert.equal(model.taskTabs(detail({ review: { verdict: "APPROVED" }, findings: [{ claim: "Wrong" }], agents, findings_by: "Copilot" }))[0].label,
               "Copilot findings");
  assert.equal(model.taskTabs(detail({ review: { verdict: "APPROVED" }, agents: { worker: "Copilot", reviewer: "Claude", reviewed_by: "" }, findings_by: "" }))[0].label,
               "Findings");
  assert.deepEqual(keys(detail({ worktree: null, attempts: [{ title: "Development, round 1, Claude", facts: [] }] })), ["attempts", "brief"]);
  assert.deepEqual(keys(detail({ worktree: null, attempts: [] })), ["brief"]);  // a task from before attempts were kept
  assert.deepEqual(keys(detail({ worktree: null, waiting: true, asked: "" })), ["brief"]);  // a question with no text has no tab
});

test("the page offers only the deck's own actions, Attach only for a sound session, and only https pull requests", () => {
  const page = model.taskPage(detail({ actions: ["accept", "reject", "drop"], attachable: true, session_id: "x; rm",
                                       pr: "javascript:alert(1)" }));
  assert.deepEqual(page.actions.map((a) => [a.name, a.primary]), [["accept", true], ["reject", false]]);
  assert.equal(page.pr, "");
  const found = model.taskPage(detail({ findings: [{ file: "a.py", line: 2 }, { file: "/etc/passwd", line: 1 }] }));
  assert.deepEqual(found.places, [{ path: "a.py", line: 2 }, null]);
  const sound = model.taskPage(detail({ attachable: true, session_id: "5292589e", pr: "https://github.com/o/r/pull/9" }));
  assert.deepEqual(sound.actions.map((a) => a.name), ["attach"]);
  assert.equal(sound.pr, "https://github.com/o/r/pull/9");
  assert.deepEqual([sound.pulls, sound.ticketsTask], [[], null]);
  // A command task's own pull requests, and the task Cut tickets queued, are places the page can go.
  const linked = model.taskPage(detail({ pr: "https://github.com/o/r/pull/9", tickets_task: 7,
    pulls: ["https://github.com/o/r/pull/9", "https://github.com/o/r/pull/12", "https://github.com/o/r/pull/12",
            "https://example.com/x", "javascript:alert(1)", "http://github.com/o/r/pull/3", "https://a b", 5] }));
  assert.deepEqual(linked.pulls, [{ url: "https://github.com/o/r/pull/12", label: "Pull request #12" }]);
  assert.equal(linked.ticketsTask, 7);
  assert.equal(model.taskPage(detail({ tickets_task: "7; rm" })).ticketsTask, null);
});

test("the page puts at most two actions in its row, what blocks the task first, and never Reject", () => {
  const row = (state, actions, extra = {}) => {
    const page = model.taskPage(detail({ state, actions, ...extra }));
    const names = (list) => list.map((a) => (a.primary ? a.name.toUpperCase() : a.name)).join(" ");
    return [names(page.actions.filter((a) => a.direct)), names(page.actions.filter((a) => !a.direct))];
  };
  const session = { attachable: true, session_id: "5292589e" };
  assert.deepEqual(row("ready", ["accept", "revise", "reject"], session), ["ACCEPT revise", "attach reject"]);
  assert.deepEqual(row("pr_open", ["merge"]), ["MERGE", ""]);
  assert.deepEqual(row("pr_open", ["fix", "merge"]), ["FIX merge", ""]);
  assert.deepEqual(row("pr_open", ["resolve", "merge"]), ["RESOLVE merge", ""]);
  assert.deepEqual(row("pr_open", ["resolve", "fix", "merge"]), ["RESOLVE fix", "merge"]);
  assert.deepEqual(row("held", ["retry", "reject"], session), ["RETRY attach", "reject"]);
  assert.deepEqual(row("answered", ["close", "reject"], session), ["CLOSE attach", "reject"]);
  assert.deepEqual(row("merged", ["cut"]), ["CUT", ""]);
  assert.deepEqual(row("merged", []), ["", ""]);
  for (const name of Object.keys(model.TASK_ACTIONS)) assert.equal(model.taskPage(detail({ actions: [name] })).actions.length, 1, name);
  assert.deepEqual(row("working", ["reject"], session), ["attach", "reject"]);
  assert.deepEqual(row("working", ["reject"], { ...session, waiting: true }), ["ATTACH", "reject"]);
  assert.deepEqual(row("working", ["reject"], { ...session, waiting: true, attachable: false }), ["", "reject"]);
});

test("a pull request link is offered and opened only when it is a GitHub pull request", () => {
  const good = "https://github.com/acme/app/pull/87";
  const bad = ["https://gitlab.com/acme/app/pull/87", "https://github.com.evil.example/acme/app/pull/87",
    "https://evil.example/github.com/acme/app/pull/87", "http://github.com/acme/app/pull/87", "https://github.com/acme/app/issues/87",
    "https://github.com/acme/app/pull/87/files", "https://github.com/acme/app/pull/87?x=1", "https://github.com/acme/app/pull/87#top",
    "https://github.com/acme/app/pull/0", "https://github.com/acme/app/pull/x", "https://github.com/acme/../pull/87",
    "https://github.com/acme/app/pull/87 ", " https://github.com/acme/app/pull/87", "https://github.com/acme/app/pull/87\n",
    "https://github.com/acme/a pp/pull/87", "https://github.com/acme/app/pull/87\nhttps://evil.example/", "https://user@github.com/acme/app/pull/87",
    "https://github.com:8443/acme/app/pull/87", "https://GITHUB.com/acme/app/pull/87", "https://github.com/acme/app/pull/87/../../../x"];
  const card = (pr) => model.sidebarMessage({ command: "openPullRequest", id: 1 }, { tasks: [task(1, "ready", { pr })] });
  const shown = model.taskPage(detail({ pr: good, pulls: [good] }));
  assert.equal(shown.pr, good);
  assert.deepEqual(shown.pulls, []);  // its own pr has its own link
  assert.equal(model.taskCard(task(1, "ready", { pr: good })).pr, true);
  assert.equal(card(good).task.pr, good);
  assert.deepEqual(model.pageMessage({ command: "openPullRequest" }, detail({ pr: good })), { command: "openPullRequest" });
  const other = detail({ pulls: [good] });
  assert.deepEqual(model.taskPage(other).pulls, [{ url: good, label: "Pull request #87" }]);
  assert.deepEqual(model.pageMessage({ command: "openPullRequest", url: good }, other), { command: "openPullRequest", url: good });
  for (const url of bad) {
    const page = model.taskPage(detail({ pr: url, pulls: [url] }));
    assert.deepEqual([page.pr, page.pulls], ["", []], url);
    assert.equal(model.taskCard(task(1, "ready", { pr: url })).pr, false, url);
    assert.equal(card(url), null, url);
    assert.equal(model.pageMessage({ command: "openPullRequest" }, detail({ pr: url })), null, url);
    assert.equal(model.pageMessage({ command: "openPullRequest", url }, detail({ pulls: [url] })), null, url);
  }
});

test("worktree paths stay inside the worktree, as the deck's file route checks them", () => {
  for (const good of ["a.py", "src/a.py", "./src/a.py", ".github/x.yml", "a b/c+d.ts"]) assert.ok(model.worktreePath(good), good);
  assert.equal(model.worktreePath("./src/a.py"), "src/a.py");
  for (const bad of ["", "/etc/passwd", "../x", "a/../../x", "a//b", "a/./b", "a/", "a\0b", ".", 7, null]) {
    assert.equal(model.worktreePath(bad), null, String(bad));
  }
});

test("on Windows a worktree path has no drive letter, no colon and no backslash", () => {
  for (const good of ["a.py", "src/a.py", "./src/a.py"]) assert.ok(model.worktreePath(good, "win32"), good);
  for (const bad of ["C:\\Windows\\x", "C:/Windows/x", "c:x", "src/c:x", "src/x.py:12", "src:s/x.py", "\\x", "\\\\server\\share\\x", "a\\..\\b", "a/..\\..\\b", "a\\b", "/x", "../x"]) {
    assert.equal(model.worktreePath(bad, "win32"), null, bad);
  }
  // On macOS a backslash and a colon are characters a file's name may hold.
  for (const name of ["a\\b", "c:x", "src/x.py:12"]) assert.equal(model.worktreePath(name, "darwin"), name);
});

test("a full local path is one from / on macOS, and one on a drive on Windows, never a network share", () => {
  for (const good of ["C:\\Users\\a\\proj", "c:/Users/a", "D:\\"]) {
    assert.equal(model.localPath(good, "win32"), true, good);
    assert.equal(model.localPath(good, "darwin"), false, good);
  }
  for (const bad of ["\\\\server\\share\\x", "//server/share/x", "\\\\?\\C:\\x", "/Users/a", "\\x", "C:", "C:x", "a\\b", "", null, 7]) {
    assert.equal(model.localPath(bad, "win32"), false, String(bad));
  }
  assert.equal(model.localPath("/Users/a", "darwin"), true);
  for (const bad of ["a/b", "~/a", "", undefined]) assert.equal(model.localPath(bad, "darwin"), false, String(bad));
});

test("a finding's file:line points into the worktree, or nowhere", () => {
  const root = "/src/fund/.claude/worktrees/t14";
  assert.deepEqual(model.findingPlace({ file: "deck/web.py", line: 12 }, root, "darwin"), { path: "deck/web.py", line: 12 });
  assert.deepEqual(model.findingPlace({ file: `${root}/deck/web.py`, line: null }, root, "darwin"), { path: "deck/web.py", line: 1 });
  assert.equal(model.findingPlace({ file: "/etc/passwd", line: 1 }, root, "darwin"), null);
  assert.equal(model.findingPlace({ file: `${root}-evil/x.py`, line: 1 }, root, "darwin"), null);
  assert.equal(model.findingPlace({ file: "../x.py", line: 1 }, root, "darwin"), null);
  assert.equal(model.findingPlace({ file: null, line: 3 }, root, "darwin"), null);
});

test("on Windows a finding's full path is matched to the worktree in any case and with either slash", () => {
  const root = "C:\\Users\\a\\proj\\.worktrees\\deck-1";
  const at = (file, worktree = root) => model.findingPlace({ file, line: 3 }, worktree, "win32");
  for (const file of ["c:/Users/a/proj/.worktrees/deck-1/src/x.py", `${root}\\src\\x.py`, "C:\\USERS\\A\\proj/.worktrees\\Deck-1/src/x.py",
                      "src/x.py", "src\\x.py", ".\\src\\x.py"]) {
    assert.deepEqual(at(file), { path: "src/x.py", line: 3 }, file);
  }
  assert.deepEqual(at("c:/users/a/proj/.worktrees/deck-1/Src/X.py"), { path: "Src/X.py", line: 3 });  // the name as the reviewer gave it
  for (const file of ["C:\\Windows\\x", `${root}-evil\\x.py`, `${root}\\..\\x.py`, root, "..\\x.py", "\\x.py", "C:x.py",
                      "src/x.py:12", "src\\x.py:s", `${root}\\src\\x.py:12`,
                      "D:\\Users\\a\\proj\\.worktrees\\deck-1\\x.py", "\\\\server\\share\\x.py"]) {
    assert.equal(at(file), null, file);
  }
  assert.equal(at("C:\\x.py", "C:\\"), null);
  assert.equal(at("\\\\server\\share\\x.py", "\\\\server\\share"), null);
});

test("diff documents name a task, a side and a worktree path, and nothing else", () => {
  assert.equal(model.filePath(14, "base", "src/a.py"), "/14/base/src/a.py");
  assert.deepEqual(model.parseFilePath("/14/work/src/a.py"), { id: 14, side: "work", path: "src/a.py" });
  assert.deepEqual(model.parseFilePath("/14/empty/src/a.py"), { id: 14, side: "empty", path: "src/a.py" });
  assert.throws(() => model.fileRoute(14, "empty", "src/a.py"), /inside the task's worktree/);  // never asked of the deck
  for (const bad of ["/14/head/a.py", "/x/work/a.py", "/14/work/../a.py", "/14/work//etc/passwd", "/0/work/a.py", "/14/work/"]) {
    assert.equal(model.parseFilePath(bad), null, bad);
  }
  assert.equal(model.filePath("1; rm", "work", "a.py"), null);
  assert.equal(model.fileRoute(14, "work", "a b/c+d.ts"), "/api/task/14/file?side=work&path=a%20b%2Fc%2Bd.ts");
  assert.throws(() => model.fileRoute(14, "work", "../x"), /inside the task's worktree/);
  assert.throws(() => model.fileRoute(14, "work", "caf\udce9.txt"), /not UTF-8/);
});

test("a rename diffs its old path against its new one, and binary files say they have no text diff", () => {
  const base = (path) => ({ side: "base", path });
  const work = (path) => ({ side: "work", path });
  const empty = (path) => ({ side: "empty", path });
  assert.deepEqual(model.diffSides({ status: "R", path: "b.py", old_path: "a.py" }), { base: base("a.py"), work: work("b.py") });
  assert.deepEqual(model.diffSides({ status: "C", path: "b.py", old_path: "a.py" }), { base: base("a.py"), work: work("b.py") });
  assert.deepEqual(model.diffSides({ status: "M", path: "a.py", old_path: null }), { base: base("a.py"), work: work("a.py") });
  // An added or deleted file's missing side is empty, not read: at that path there may now be a directory.
  assert.deepEqual(model.diffSides({ status: "A", path: "a.py", old_path: null }), { base: empty("a.py"), work: work("a.py") });
  assert.deepEqual(model.diffSides({ status: "D", path: "a.py", old_path: null }), { base: base("a.py"), work: empty("a.py") });
  const text = model.changeItem({ status: "M", path: "deck/web.py", old_path: null, added: 4, removed: 1 });
  assert.deepEqual([text.label, text.description, text.text, text.icon.id], ["web.py", "deck · +4 −1", true, "diff-modified"]);
  const binary = model.changeItem({ status: "A", path: "logo.png", old_path: null, added: null, removed: null });
  assert.equal(binary.text, false);
  assert.match(binary.description, /binary/);
});

test("the ticket's title is checked before GitHub is asked", () => {
  assert.deepEqual(model.ticketTitle("  Add login  "), { title: "Add login" });
  assert.match(model.ticketTitle("  ").error || "", /title/);
  assert.match(model.ticketTitle("x".repeat(121)).error || "", /120/);
  assert.match(model.ticketTitle(5).error || "", /title/);
});

test("a page's webview may send only known commands, about its own task's actions, files and findings", () => {
  const shown = detail({ actions: ["reject"], findings: [{ file: "a.py", line: 2 }, { file: "/etc/passwd", line: 1 }],
                         changes: [{ status: "M", path: "a.py" }], tickets: [{ url: "u", task: 15 }] });
  assert.deepEqual(model.pageMessage({ command: "ready" }, null), { command: "ready" });
  assert.equal(model.pageMessage({ command: "act", action: "reject" }, null), null);  // no task yet
  assert.deepEqual(model.pageMessage({ command: "act", action: "reject" }, shown), { command: "act", action: "reject" });
  assert.equal(model.pageMessage({ command: "act", action: "merge" }, shown), null);  // not allowed now
  assert.equal(model.pageMessage({ command: "act", action: "constructor" }, shown), null);
  assert.equal(model.pageMessage({ command: "eval", code: "x" }, shown), null);
  assert.deepEqual(model.pageMessage({ command: "changes", request: 2 }, shown), { command: "changes", fresh: false, request: 2 });
  assert.deepEqual(model.pageMessage({ command: "changes", request: "2" }, shown), { command: "changes", fresh: false });
  assert.equal(model.pageMessage({ command: "openInBrowser" }, shown), null);  // there is no dashboard to open
  assert.equal(model.pageMessage("ready", shown), null);
  assert.deepEqual(model.pageMessage({ command: "openChange", path: "a.py" }, shown).change, { status: "M", path: "a.py" });
  assert.equal(model.pageMessage({ command: "openChange", path: "../a.py" }, shown), null);
  assert.equal(model.pageMessage({ command: "openChange", path: "b.py" }, shown), null);  // not one of its changes
  assert.deepEqual(model.pageMessage({ command: "openFinding", index: 0 }, shown), { command: "openFinding", path: "a.py", line: 2 });
  assert.equal(model.pageMessage({ command: "openFinding", index: 1 }, shown), null);
  assert.equal(model.pageMessage({ command: "openFinding", index: "0" }, shown), null);
  assert.deepEqual(model.pageMessage({ command: "openTicketTask", id: 15 }, shown), { command: "openTicketTask", id: 15 });
  assert.equal(model.pageMessage({ command: "openTicketTask", id: 16 }, shown), null);
  const cut = detail({ tickets_task: 16, pulls: ["https://github.com/o/r/pull/12"] });
  assert.deepEqual(model.pageMessage({ command: "openTicketTask", id: 16 }, cut), { command: "openTicketTask", id: 16 });
  assert.equal(model.pageMessage({ command: "openTicketTask", id: "16" }, cut), null);
  assert.equal(model.pageMessage({ command: "openPullRequest" }, cut), null);  // it has no pr of its own
  assert.deepEqual(model.pageMessage({ command: "openPullRequest", url: "https://github.com/o/r/pull/12" }, cut),
                   { command: "openPullRequest", url: "https://github.com/o/r/pull/12" });
  assert.equal(model.pageMessage({ command: "openPullRequest", url: "https://evil.example/" }, cut), null);  // not one of its own
  assert.deepEqual(model.pageMessage({ command: "log", fresh: "yes" }, shown), { command: "log", fresh: false });
  assert.deepEqual(model.pageMessage({ command: "ticket", title: "T" }, shown), { command: "ticket", title: "T" });
  assert.equal(model.pageMessage({ command: "ticket", title: {} }, shown), null);
});

test("a task with no report has the Report tab while it has a list of proposals, or why there is none", () => {
  for (const problem of ["", "the session left no file"]) {
    const tabs = model.taskTabs(detail({ report: "", proposals: { round: 1, problem, items: [] } }));
    assert.ok(tabs.some((tab) => tab.key === "report"), problem || "an empty list");
  }
  for (const proposals of [undefined, null]) assert.ok(!model.taskTabs(detail({ report: "", proposals })).some((tab) => tab.key === "report"));
});

test("a page's webview may tick only a proposal of the list its task has now", () => {
  const shown = detail({ proposals: { round: 2, problem: "", items: [{ title: "A", ticked: true }, { title: "B", ticked: true }] } });
  const sent = { command: "proposal", round: 2, index: 1, ticked: false, render: 3 };
  assert.deepEqual(model.pageMessage({ ...sent, more: 1 }, shown), sent);
  for (const wrong of [{ round: 1 }, { round: "2" }, { index: 2 }, { index: -1 }, { index: "1" }, { index: 0.5 }, { ticked: "no" }, { ticked: undefined }, { render: "3" }, { render: undefined }]) {
    assert.equal(model.pageMessage({ ...sent, ...wrong }, shown), null, JSON.stringify(wrong));
  }
  for (const proposals of [undefined, null, { round: 2, problem: "no list", items: [] }]) assert.equal(model.pageMessage(sent, detail({ proposals })), null);
});

test("long session output keeps its end", () => {
  assert.deepEqual(model.logTail("short"), { text: "short", cut: 0 });
  const long = model.logTail("a" + "b".repeat(model.LOG_LIMIT));
  assert.equal(long.cut, 1);
  assert.equal(long.text.length, model.LOG_LIMIT);
  assert.deepEqual(model.logTail(undefined), { text: "", cut: 0 });
  assert.equal(model.logSession({ session_id: "5292589e" }), "5292589e");
  for (const task of [null, {}, { session_id: null }, { session_id: 7 }]) assert.equal(model.logSession(task), "");
});

test("a carried deck is updated by installing a newer package, so only Restart is offered", () => {
  const advice = model.versionAdvice({ extension: "0.6.0", deck: "0.5.1", checkout: undefined });
  assert.deepEqual(advice, [{ action: "restart", text: "The deck runs 0.5.1; this extension ships 0.6.0" }]);
  assert.deepEqual(model.versionAdvice({ extension: "0.6.0", deck: "0.6.0", checkout: undefined }), []);
});

// Each candidate as one line, the command and its arguments, to compare lists at a glance.
const lines = (candidates) => candidates.map(({ command, args }) => [command, ...args].join(" "));

test("Python is looked for in the setting, versioned names, Homebrew, uv's folder and last python3", () => {
  assert.deepEqual(lines(model.pythonCandidates("~/py/bin/python3", "darwin", "/opt/me/")), [
    "~/py/bin/python3", "python3.14", "python3.13", "python3.12", "python3.11", "/opt/homebrew/bin/python3",
    "/usr/local/bin/python3", "/opt/me/.local/bin/python3", "python3"]);
  const linux = lines(model.pythonCandidates("", "linux", "/home/a"));
  assert.equal(linux[0], "python3.14");
  assert.ok(!linux.includes("/opt/homebrew/bin/python3"));
  assert.equal(lines(model.pythonCandidates("python3", "darwin", "")).filter((c) => c === "python3").length, 1);
  assert.ok(model.pythonCandidates("", "darwin", "").every((c) => Array.isArray(c.args) && !c.args.length));
  assert.deepEqual(model.parsePythonProbe("3 12\n/opt/homebrew/bin/python3.12\n"),
                   { major: 3, minor: 12, executable: "/opt/homebrew/bin/python3.12", ok: true });
  assert.equal(model.parsePythonProbe("3 9\n/usr/bin/python3\n")?.ok, false);
  assert.equal(model.parsePythonProbe("4 0\n/x/python4")?.ok, true);
  for (const bad of ["", "3.12\n/x", "3 12\nrelative/python", "Python 3.12.1", null]) assert.equal(model.parsePythonProbe(bad), null, String(bad));
  assert.ok(model.PYTHON_PROBE.includes("sys.version_info[:2]"));
});

test("the deck's PATH gains the tool folders that exist, after the ones it had, each once", () => {
  const all = () => true;
  const launchd = "/usr/bin:/bin:/usr/sbin:/sbin";
  assert.equal(model.deckPath(launchd, "darwin", "/opt/me/", [], all),
               `${launchd}:/opt/me/.local/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin`);
  assert.equal(model.deckPath(launchd, "linux", "/opt/me", [], all), `${launchd}:/opt/me/.local/bin:/usr/local/bin`);
  assert.equal(model.deckPath(launchd, "darwin", "/opt/me", [], (folder) => folder === "/opt/homebrew/bin"), `${launchd}:/opt/homebrew/bin`);
  // One that has them is left as it is, in its own order, a slash at the end or an empty entry included.
  const full = "/opt/homebrew/bin/:/usr/local/bin::/opt/homebrew/sbin:/opt/me/.local/bin:/usr/bin";
  assert.equal(model.deckPath(full, "darwin", "/opt/me", [], all), full);
  // With no PATH at all, the system's folders are still searched first.
  for (const none of [undefined, ""]) assert.equal(model.deckPath(none, "linux", "", [], all), `${launchd}:/usr/local/bin`);
  for (const path of ["C:\\Windows;C:\\bin", undefined]) assert.equal(model.deckPath(path, "win32", "C:\\Users\\me", ["/x"], all), path);
});

test("the folders finkydeck.path names come after the PATH's own and before the usual ones", () => {
  const added = (/** @type {any} */ extra, /** @type {(folder: string) => boolean} */ exists = () => true) => model.deckPath("/usr/bin:/usr/local/bin", "linux", "/opt/me", extra, exists);
  assert.equal(added(["~/.asdf/shims/", "/opt/node/bin", "/opt/node/bin", "/usr/bin"]),
               "/usr/bin:/usr/local/bin:/opt/me/.asdf/shims:/opt/node/bin:/opt/me/.local/bin");
  assert.equal(added(["/gone"], (folder) => folder !== "/gone"), "/usr/bin:/usr/local/bin:/opt/me/.local/bin");
  // A relative folder would depend on where a command runs, and a colon would name two.
  for (const bad of [["bin", "./bin", "~other/bin", "/a:/b", "", 7, null], "/opt/bin", undefined, null]) {
    assert.equal(added(bad), "/usr/bin:/usr/local/bin:/opt/me/.local/bin", String(bad));
  }
});

test("on Windows, Python is looked for through the py launcher, python.exe on PATH, then python.org's install folders", () => {
  const home = "C:\\Users\\me\\";
  const found = model.pythonCandidates("D:\\py\\python.exe", "win32", home, { LOCALAPPDATA: "C:\\Users\\me\\AppData\\Local", ProgramFiles: "C:\\Program Files" });
  assert.deepEqual(found.slice(0, 6), [
    { command: "D:\\py\\python.exe", args: [] },
    { command: "py", args: ["-3.14"] }, { command: "py", args: ["-3.13"] }, { command: "py", args: ["-3.12"] }, { command: "py", args: ["-3.11"] },
    { command: "python.exe", args: [] }]);
  assert.deepEqual(lines(found.slice(6)), [
    "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python314\\python.exe",
    "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python313\\python.exe",
    "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python312\\python.exe",
    "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python311\\python.exe",
    "C:\\Program Files\\Python314\\python.exe", "C:\\Program Files\\Python313\\python.exe",
    "C:\\Program Files\\Python312\\python.exe", "C:\\Program Files\\Python311\\python.exe"]);
  // No POSIX names on Windows: python3.14 and python3 are not what python.org installs there.
  assert.ok(!lines(found).some((line) => line.startsWith("python3") || line.startsWith("/")));
  // Without the environment, the per-user folder is under the home folder, and Program Files on C:.
  const bare = lines(model.pythonCandidates("", "win32", home));
  assert.equal(bare[0], "py -3.14");
  assert.ok(bare.includes("C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python312\\python.exe"));
  assert.ok(bare.includes("C:\\Program Files\\Python311\\python.exe"));
  // The probe gives back Windows' own path for the interpreter it ran.
  assert.deepEqual(model.parsePythonProbe("3 13\r\nC:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python313\\python.exe\r\n"),
                   { major: 3, minor: 13, executable: "C:\\Users\\me\\AppData\\Local\\Programs\\Python\\Python313\\python.exe", ok: true });
  for (const bad of ["3 12\nC:python.exe", "3 12\n\\python.exe", "3 12\n1:\\x", "3 12\n\\\\server\\python.exe", "3 12\n\\\\server"]) {
    assert.equal(model.parsePythonProbe(bad), null, bad);
  }
  // One on a network share is absolute too, as finkydeck.python may name it.
  assert.deepEqual(model.parsePythonProbe("3 12\r\n\\\\files\\tools\\Python312\\python.exe\r\n"),
                   { major: 3, minor: 12, executable: "\\\\files\\tools\\Python312\\python.exe", ok: true });
  assert.equal(model.setupRows({ missing: true, platform: "win32" })[0].fix, "winget install Python.Python.3.12");
  assert.match(model.setupRows({ missing: true, platform: "win32" })[0].detail, /py -3\.14/);
  assert.doesNotMatch(model.setupRows({ missing: true, platform: "win32" })[0].detail, /Homebrew/);
});

// The Python this machine runs the tests with, or null when there is none on PATH.
function localPython() {
  for (const name of process.platform === "win32" ? ["python"] : ["python3"]) {
    try {
      execFileSync(name, ["-c", "pass"], { stdio: "ignore", timeout: 10000 });
      return name;
    } catch {
      // not this one
    }
  }
  return null;
}

test("the probe prints the interpreter's path as UTF-8 whatever its stdout's own encoding", { skip: !localPython() && "no Python on PATH" }, () => {
  // Python on Windows writes to a pipe in the ANSI code page; cp1252 stands in for it here, under a user's
  // folder whose name is not ASCII. Both names of the interpreter are set, as the probe prints the one under a virtual
  // environment on Windows.
  const where = "C:\\Users\\Jos\u00e9\\AppData\\Local\\Programs\\Python\\Python313\\python.exe";
  const env = { ...process.env, PYTHONIOENCODING: "cp1252", PYTHONUTF8: "0" };
  const printed = execFileSync(present(localPython(), "a Python on PATH"), ["-c", `import sys;sys.executable=sys._base_executable=${JSON.stringify(where)};${model.PYTHON_PROBE}`],
                               { env, encoding: "utf8", timeout: 10000 });
  assert.equal(model.parsePythonProbe(printed)?.executable, where);
});

test("a project name is the folder's, made a bare TOML key", () => {
  assert.equal(model.projectName("Acme Widgets!"), "acme-widgets");
  assert.equal(model.projectName("_web.site_"), "web-site");
  assert.equal(model.projectNameProblem("web-site"), null);
  for (const bad of ["", "-x", "a b", "a.b", "x".repeat(65)]) assert.ok(model.projectNameProblem(bad), bad);
});

test("Setup lists each failing check with its fix, and nothing once all pass", () => {
  const report = { ok: false, checks: [
    { id: "python", label: "Python 3.12.1", ok: true, fix: "" },
    { id: "tool-codex", label: "codex on PATH", ok: false, fix: "brew install --cask codex", detail: "/usr/bin:/bin" },
    { id: "projects", label: "At least one project", ok: false, fix: "FinkyDeck: Add workspace folder as project, or python3 -m deck add-project <path>" },
  ] };
  assert.deepEqual(model.setupRows({ report }).map((c) => [c.id, c.label, c.fix, c.detail, c.action]), [
    ["tool-codex", "codex on PATH", "brew install --cask codex", "/usr/bin:/bin", undefined],
    ["projects", "At least one project", "Add workspace folder as project", "", "addProject"]]);
  assert.deepEqual(model.setupRows({ report: { ok: true, checks: [report.checks[0]] } }), []);
  assert.deepEqual(model.setupRows(null), []);
  assert.equal(model.setupRows({ missing: true, platform: "darwin" })[0].fix, "brew install python@3.12");
  assert.equal(model.setupRows({ missing: true, platform: "linux" })[0].fix, "Install Python 3.11 or newer");
  assert.deepEqual(["detail", "action", "fix"].map((key) => model.setupRows({ error: "Traceback" })[0][key]), ["Traceback", "doctor", "Check setup"]);
  // Setup shows whether the deck runs or not.
  assert.equal(model.deckModel({ state: null, offline: "stopped", url: "u", now: 0, versions: {}, setup: { report } }).setup.length, 2);
  const running = model.deckModel({ state: { runner: { slots: 3, in_use: 0, windows: [] }, tasks: [], deck: { pid: 2, started: 0, version: "0.6.0" } },
                                    offline: null, url: "u", now: 0, versions: { extension: "0.6.0" }, setup: { report } });
  assert.equal(running.setup.length, 2);
});

test("Setup shows an agent too old for the deck with its update command as text to copy, not a button or a deck line", () => {
  const old = { id: "agent-copilot", label: "Agent copilot: installed, 1.0.90, signed in; can work and review", ok: false,
                fix: "winget upgrade GitHub.Copilot", detail: "`copilot` is 1.0.90, older than 1.0.104, the least the deck needs" };
  const [row] = model.setupRows({ report: { ok: false, checks: [old] } }, { deck: "running" });
  assert.deepEqual([row.id, row.label, row.fix, row.detail, row.action, row.optional],
                   [old.id, old.label, old.fix, old.detail, undefined, undefined]);
});

test("Setup shows each installed agent's version: too old for a role is an error, unread is a warning, and one that passes counts as neither", () => {
  const agent = (name, version, rest) => ({ id: `agent-${name}`, label: `Agent ${name}: installed, ${version || "version unknown"}, signed in`,
                                            fix: "", detail: "", version, ...rest });
  const claude = agent("claude", "2.1.300", { ok: true });
  const codex = agent("codex", "", { ok: true, warn: true, fix: "run `codex --version` to see why it says no version" });
  const copilot = agent("copilot", "1.0.90", { ok: false, fix: "copilot update" });
  const shown = (...checks) => model.setupRows({ report: { checks } });
  const rows = shown(claude, codex, copilot);
  assert.deepEqual(rows.map((r) => [r.label, r.fix, r.optional, r.passing]), [
    [codex.label, codex.fix, true, undefined], [copilot.label, "copilot update", undefined, undefined], [claude.label, "", true, true]]);
  assert.equal(model.setupNotice(rows), `Deck setup: ${copilot.label}. See Setup in the FinkyDeck sidebar.`);
  assert.equal(model.setupNotice(shown(claude, codex)), "");
  assert.deepEqual(shown({ id: "agent-codex", label: "Agent codex: not installed; can review", ok: true, fix: "" }), []);
});

test("Setup shows a warning doctor marks optional as an optional row with its fix and why, and no other warning", () => {
  const copilot = { id: "copilot-signin-demo", label: "Project demo: Copilot CLI signed in", ok: true, warn: true, fix: "copilot login",
                    detail: "The deck cannot tell: it cannot ask Windows Credential Manager", optional: true };
  const report = { ok: true, checks: [
    { id: "python", label: "Python 3.12.1", ok: true, fix: "" },
    copilot,
    { id: "github-signin", label: "Signed in to GitHub with the App", ok: true, warn: true, fix: "python3 -m deck signin" },
    { id: "warn-demo-permission_mode", label: "Project demo: bypassPermissions", ok: true, warn: true, fix: "choose another" },
  ] };
  const rows = model.setupRows({ report });
  assert.deepEqual(rows.map((r) => [r.id, r.label, r.fix, r.detail, r.optional]),
                   [[copilot.id, copilot.label, "copilot login", copilot.detail, true]]);
  // It is an offer, not a gap: Check setup's notice still says everything is in place.
  assert.equal(model.setupNotice(rows), "");
  const failing = { id: "tool-codex", label: "codex on PATH", ok: false, fix: "brew install --cask codex" };
  const both = model.setupRows({ report: { ok: false, checks: [copilot, failing] } });
  assert.equal(model.setupNotice(both), "Deck setup: codex on PATH. See Setup in the FinkyDeck sidebar.");
  assert.deepEqual(both.map((r) => Boolean(r.optional)), [true, false]);
});

test("a project's setup gaps offer Trust folder and Create labels, and the sidebar acts only on a row Setup lists", () => {
  const report = { ok: false, checks: [
    { id: "trust-web-1", label: "Claude Code does not trust /work/shared yet.", ok: false, fix: "cd /work/shared && claude",
      action: { kind: "trust", folder: "/work/shared" } },
    { id: "labels-web", label: "o/web lacks the label parked.", ok: false, fix: "python3 -m deck labels web",
      action: { kind: "labels", project: "web", repo: "o/web", labels: ["parked"] } },
    { id: "trust-web-2", label: "Claude Code does not trust shared yet.", ok: false, fix: "cd shared && claude",
      action: { kind: "trust", folder: "shared" } },
  ] };
  const rows = model.setupRows({ report });
  assert.deepEqual(rows.map((c) => [c.fix, c.action]), [["Trust folder", "trustFolder"], ["Create labels", "createLabels"],
                                                         ["cd shared && claude", undefined]]);
  assert.deepEqual([rows[0].folder, rows[1].project, rows[1].repo, rows[1].labels], ["/work/shared", "web", "o/web", ["parked"]]);
  const known = { tasks: [], setup: rows };
  assert.equal(model.sidebarMessage({ command: "trustFolder", id: "trust-web-1" }, known).check.folder, "/work/shared");
  assert.equal(model.sidebarMessage({ command: "createLabels", id: "labels-web" }, known).check.project, "web");
  assert.equal(model.sidebarMessage({ command: "createLabels", id: "trust-web-1" }, known), null);
  assert.equal(model.sidebarMessage({ command: "trustFolder", id: "trust-web-2" }, known), null);
  // A Windows folder is absolute too, so it gets the button rather than a cd line for a POSIX shell.
  const windows = model.setupRows({ report: { ok: false, checks: [{ id: "trust-web-0", label: "Not trusted", ok: false,
    fix: "cd 'C:\\work\\web' && claude", action: { kind: "trust", folder: "C:\\work\\web" } }] } });
  assert.deepEqual([windows[0].fix, windows[0].action, windows[0].folder], ["Trust folder", "trustFolder", "C:\\work\\web"]);
  for (const folder of ["C:work", "\\\\server\\share", "1:\\x"]) {
    assert.equal(model.setupRows({ report: { checks: [{ id: "t", label: "x", ok: false, fix: "f", action: { kind: "trust", folder } }] } })[0].action,
                 undefined, folder);
  }  // Create labels asks the deck for what its confirm showed: that repository, those labels.
  assert.deepEqual(model.labelsCommand(rows[1]), ["labels", "web", "--repo=o/web", "--label=parked", "--json"]);
});

// The label check of a project whose issues repository's labels the deck could not read, as doctor reports it: for
// lack of a sign-in, or because GitHub refused a signed-in read.
const UNREAD = "The deck could not read o/web's labels, so it cannot tell whether o/web has those it sets on issues.";
const unreadLabels = (deckLine, kind, detail) => ({ ok: false, checks: [{ id: "labels-web", label: UNREAD, ok: false,
  fix: kind === "signin" ? `${deckLine} signin` : `${deckLine} doctor`, detail, action: { kind } }] });
const NOW_SECONDS = 1_800_000_000;
const DECK_STATES = ["running", "stopped", "unanswering"];
const RUNNING = { runner: { slots: 3, in_use: 0, windows: [] }, tasks: [], deck: { pid: 2, started: 0, version: "0.6.0" } };

test("labels unread for lack of a sign-in offer Sign in to GitHub while the deck runs, and Start the deck first while it does not", () => {
  for (const deckLine of ["python3 -m deck", "py -m deck"]) {
    const report = unreadLabels(deckLine, "signin", "FinkyDeck is not signed in to GitHub");
    const [running] = model.deckModel({ state: RUNNING, offline: null, url: "u", now: 0, versions: { extension: "0.6.0" }, setup: { report } }).setup;
    assert.deepEqual([running.label, running.fix, running.action], [UNREAD, "Sign in to GitHub", "githubSignIn"]);
    assert.match(running.detail, /not signed in to GitHub/);
    const [stopped] = model.deckModel({ state: null, offline: "stopped", url: "u", now: 0, versions: {}, setup: { report } }).setup;
    // A sign-in asks the deck, so with none answering it could only fail: Start comes first.
    assert.deepEqual([stopped.fix, stopped.action], ["Start the deck", "start"]);
    assert.match(stopped.detail, /^Start the deck first, then sign in to GitHub/);
    assert.deepEqual(model.setupRows({ report }, { deck: "running" }).map((r) => r.action), ["githubSignIn"]);
    assert.deepEqual(model.setupRows({ report }).map((r) => r.action), ["start"]);
    for (const deck of DECK_STATES) {
      for (const row of model.setupRows({ report }, { deck })) {
        assert.doesNotMatch(`${row.fix}\n${row.detail}`, /-m deck/);
      }
    }
  }
});

// A deck that does not answer may be something else on its port or a finkydeck.url that cannot be used: Start refuses
// either, so Setup offers neither Start nor a fix that needs the deck, and does not guess which of the two it is.
test("with the deck not answering, Setup offers neither Start nor a sign-in, and does not say its port is held", () => {
  const signin = unreadLabels("py -m deck", "signin", "FinkyDeck is not signed in to GitHub");
  const init = { ok: false, checks: [{ id: "config", label: "Settings in /h/config.toml", ok: false, fix: "py -m deck init",
                                       detail: "there is no config.toml", action: { kind: "init" } }] };
  for (const report of [signin, init]) {
    const [row] = model.deckModel({ state: null, offline: "unanswering", url: "u", now: 0, versions: {}, setup: { report } }).setup;
    assert.equal(row.action, undefined, row.id);
    assert.equal(row.fix, "", row.id);
    assert.match(row.detail, /^The deck does not answer at finkydeck\.url/, row.id);
    assert.doesNotMatch(row.detail, /holds|port/, row.id);
    assert.doesNotMatch(row.detail, /-m deck/, row.id);
  }
});

test("labels GitHub refused to read for a signed-in deck offer Check setup again, with GitHub's words as the detail", () => {
  const said = "GitHub refused GET /repos/o/web/labels (401): Bad credentials";
  for (const deckLine of ["python3 -m deck", "py -m deck"]) {
    for (const deck of DECK_STATES) {
      const [row] = model.setupRows({ report: unreadLabels(deckLine, "recheck", said) }, { deck });
      assert.deepEqual([row.label, row.fix, row.action, row.detail], [UNREAD, "Check setup", "doctor", said]);
    }
  }
});

test("no config.toml offers Start the deck, which writes it, or the Settings tab while a deck runs", () => {
  const report = { ok: false, checks: [{ id: "config", label: "Settings in /h/config.toml", ok: false, fix: "py -m deck init",
                                         detail: "there is no config.toml", action: { kind: "init" } }] };
  const [stopped] = model.setupRows({ report });
  assert.deepEqual([stopped.fix, stopped.action], ["Start the deck", "start"]);
  assert.match(stopped.detail, /writes a config\.toml/);
  const [running] = model.setupRows({ report }, { deck: "running" });
  assert.deepEqual([running.fix, running.action], ["Open settings", "openSettings"]);
});

// Every check `deck doctor --json` can fail, on macOS and on Windows, with the fix it gives.
function everyFailingCheck(deckLine, install) {
  const fail = (id, fix, action, detail = "") => ({ id, label: `Check ${id}`, ok: false, fix, detail, ...(action ? { action } : {}) });
  return [
    fail("python", install.python), fail("tool-git", install.git, null, "no git on the deck's PATH"),
    fail("config", `${deckLine} init`, { kind: "init" }, "there is no config.toml"),
    fail("config", "fix /h/config.toml", null, "Expected '=' after a key"),
    fail("projects", `FinkyDeck: Add workspace folder as project, or ${deckLine} add-project <path>`),
    fail("project-web", "clone it to /w/web, or remove [projects.web] from /h/config.toml"),
    fail("project-web", "git -C /w/web remote add origin https://github.com/OWNER/NAME.git", null, "its origin remote is not on github.com"),
    fail("sandbox-web", "remove test and prepare under [projects.web] in /h/config.toml"),
    fail("trust-web-0", "cd /w/web && claude", { kind: "trust", folder: "/w/web" }),
    fail("trust-web-1", "correct add_dirs under [projects.web] in /h/config.toml"),
    fail("labels-web", `${deckLine} signin`, { kind: "signin" }, "FinkyDeck is not signed in to GitHub"),
    fail("labels-web", `${deckLine} doctor`, { kind: "recheck" }, "GitHub refused GET /repos/o/web/labels (403): Forbidden"),
    fail("labels-web", `${deckLine} labels web`, { kind: "labels", project: "web", repo: "o/web", labels: ["parked"] }),
    fail("skills-path-web", "correct skills_path or base under [projects.web], or the deck's, in /h/config.toml"),
    fail("skills-read-web", "let the user the deck runs as read that folder, then run doctor again"),
    fail("skill-web-dev", "correct workflows.dev under [projects.web] in /h/config.toml, or add the skill"),
    fail("copilot-signin-web", "copilot login"),
    // A check a newer or older deck words with its own command line, which the installed extension cannot run.
    fail("future", `${deckLine} something`, { kind: "unknown" }, `the deck says: sign in with: ${deckLine} signin`),
  ];
}

test("no Setup row built from any failing check doctor can return shows a deck command line", () => {
  const platforms = [["python3 -m deck", { python: "brew install python@3.12", git: "xcode-select --install" }],
                     ["py -m deck", { python: "winget install Python.Python.3.12", git: "winget install Git.Git" }]];
  for (const [deckLine, install] of platforms) {
    const checks = everyFailingCheck(deckLine, install);
    for (const deck of DECK_STATES) {
      const rows = model.setupRows({ report: { ok: false, checks } }, { deck });
      assert.equal(rows.length, checks.length);
      for (const row of rows) {
        assert.doesNotMatch(row.fix, /-m deck/, `${row.id} ${deckLine}`);
        assert.doesNotMatch(row.detail, /-m deck/, `${row.id} ${deckLine}`);
      }
    }
  }
});

// The deck's own words for a sign-in it cannot use end with the command line that signs in again in a terminal.
const KEYCHAIN_NOT_OURS = (deckLine) => `The Keychain's finkydeck.github item is not the deck's: sign in with: ${deckLine} signin`;

test("a diagnostic loses only its deck command line in Setup, not the words that say what is wrong", () => {
  for (const deckLine of ["python3 -m deck", "py -m deck"]) {
    const [row] = model.setupRows({ report: unreadLabels(deckLine, "recheck", KEYCHAIN_NOT_OURS(deckLine)) });
    assert.equal(row.detail, "The Keychain's finkydeck.github item is not the deck's");
    const [dropped] = model.setupRows({ report: unreadLabels(deckLine, "recheck",
      `Bad credentials. The GitHub sign-in was dropped; sign in with: ${deckLine} signin`) });
    assert.equal(dropped.detail, "Bad credentials. The GitHub sign-in was dropped");
  }
});

test("the GitHub rows Setup shows keep the deck's words for a sign-in and drop its command line", () => {
  for (const deckLine of ["python3 -m deck", "py -m deck"]) {
    const again = `sign in with: ${deckLine} signin`;
    const expired = model.githubModel({ signed_in: true, app: true }, { expired: true, error: `The GitHub sign-in lapsed; ${again}` }, {}, NOW_SECONDS);
    assert.deepEqual([expired.rows[0].id, expired.rows[0].detail], ["github-expired", "The GitHub sign-in lapsed. Fix: sign in to GitHub again."]);
    const out = model.githubModel({ signed_in: false, app: true, error: KEYCHAIN_NOT_OURS(deckLine) }, null, {}, NOW_SECONDS);
    assert.equal(out.rows[0].detail, "The Keychain's finkydeck.github item is not the deck's. Fix: sign in, then enter the code GitHub asks for.");
    const unchecked = model.githubModel({ signed_in: true, app: true }, { error: `GitHub refused the sign-in; ${again}` }, {}, NOW_SECONDS);
    assert.equal(unchecked.rows[0].detail, "GitHub refused the sign-in. Fix: check again once GitHub answers.");
    const own = model.githubModel({ signed_in: true, app: true },
                                  { projects: [{ project: "web", owner: "me", account: "User", problem: "user_board" }] }, {}, NOW_SECONDS,
                                  { signed_in: false, expired: true, error: `GitHub refused the sign-in for a personal account's board; sign in for the board with: ${deckLine} board signin` });
    for (const row of [...expired.rows, ...out.rows, ...unchecked.rows, ...own.rows]) assert.doesNotMatch(row.detail, /-m deck/, row.id);
    assert.match(own.rows[0].detail, /^GitHub refused the sign-in for a personal account's board\. /);
  }
});

test("the setup notice names the first row and points to Setup, adding the fix only when it is a button's name", () => {
  const notice = (checks, running = false) => model.setupNotice(model.setupRows({ report: { ok: false, checks } }, { deck: running ? "running" : "stopped" }));
  assert.equal(notice(unreadLabels("py -m deck", "signin", "x").checks),
               `Deck setup: ${UNREAD.replace(/\.$/, "")}. Fix it with Start the deck under Setup in the FinkyDeck sidebar.`);
  assert.equal(notice(unreadLabels("py -m deck", "signin", "x").checks, true),
               `Deck setup: ${UNREAD.replace(/\.$/, "")}. Fix it with Sign in to GitHub under Setup in the FinkyDeck sidebar.`);
  assert.equal(notice([{ id: "tool-codex", label: "codex on PATH", ok: false, fix: "brew install --cask codex" }]),
               "Deck setup: codex on PATH. See Setup in the FinkyDeck sidebar.");
  assert.equal(model.setupNotice([]), "");
});

test("a sign-in is followed by a fresh Setup check only while Setup holds a row the sign-in fixes", () => {
  assert.equal(model.setupWantsSignIn({ report: unreadLabels("py -m deck", "signin", "x") }), true);
  assert.equal(model.setupWantsSignIn({ report: unreadLabels("py -m deck", "recheck", "x") }), false);
  assert.equal(model.setupWantsSignIn({ report: { ok: true, checks: [{ id: "labels-web", ok: true, action: {} }] } }), false);
  for (const none of [null, { missing: true }, { error: "Traceback" }, { report: {} }]) assert.equal(model.setupWantsSignIn(none), false);
});

test("a held task's sidebar card lists Retry as a button beside its reason", () => {
  const card = model.taskCard(task(1, "held", { status: "Held: the deck lacks a label", actions: ["retry", "reject"] }));
  assert.deepEqual(card.actions.filter((a) => a.primary).map((a) => a.label), ["Retry"]);
  assert.equal(model.taskCard(task(2, "ready", { actions: ["accept", "retry"] })).actions[1].primary, false);
});

test("the LaunchAgent's WorkingDirectory is read from the plist deck install writes", () => {
  const plist = `<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
	<key>Label</key>
	<string>local.finkydeck</string>
	<key>WorkingDirectory</key>
	<string>/opt/R&amp;D/finkydeck</string>
</dict>
</plist>`;
  assert.equal(model.plistWorkingDirectory(plist), "/opt/R&D/finkydeck");
  assert.equal(model.plistWorkingDirectory(plist.replace("R&amp;D", "team-&#x1F680;")), "/opt/team-\u{1F680}/finkydeck");
  assert.equal(model.plistWorkingDirectory("<plist><dict></dict></plist>"), null);
  assert.equal(model.plistWorkingDirectory(undefined), null);
});

test("parseSse returns whole frames, counts pings and keeps a frame cut between chunks", () => {
  const first = model.parseSse(': connected\n\nevent: tasks\ndata: {"rev": 1}\n\n: ping\n\nevent: lim');
  assert.deepEqual(first.events, [{ event: "tasks", data: '{"rev": 1}' }]);
  assert.equal(first.comments, 2);
  assert.equal(first.rest, "event: lim");
  const second = model.parseSse(first.rest + 'its\r\ndata: {"rev": 2}\r\n\r\ndata: a\ndata:b\n\nevent: empty\n\n');
  assert.deepEqual(second.events, [{ event: "limits", data: '{"rev": 2}' }, { event: "message", data: "a\nb" }]);
  assert.equal(second.rest, "");
  assert.deepEqual(model.parseSse("event: x\ndata: 1\n"), { events: [], comments: 0, rest: "event: x\ndata: 1\n" });
});

const limits = {
  claude: [{ source: "claude", kind: "five_hour", model: null, used: 41, limit: 75, resets: 1000 + 3600 },
           { source: "claude", kind: "seven_day", model: null, used: 80, limit: 75, resets: 1000 + 3 * 86400 },
           { source: "claude", kind: "seven_day_fable", model: "Fable", used: 0, limit: 75, resets: null }],
  codex: [{ source: "codex", kind: "five_hour", model: null, used: 82, limit: 75, resets: 1000 + 600 },
          { source: "codex", kind: "seven_day", used: "?", limit: 75, resets: null }],
  read_at: { claude: 900, codex: 800 }, stale: { claude: false, codex: true },
  hold: { claude: null, codex: "Codex 5h window 82%, resets 15:05" }, error: { claude: "", codex: "`codex app-server` refused" },
  labels: { claude: "Claude", codex: "Codex" },
};

test("limit rows name both sources' windows, with reset times, the stop and staleness", () => {
  const rows = model.limitRows(limits, 1000);
  assert.deepEqual(rows.map((r) => [r.id, r.label, r.used, r.over, r.stale]), [
    ["limit-claude-five_hour", "Claude 5h", 41, false, false], ["limit-claude-seven_day", "Claude 7d", 80, true, false],
    ["limit-claude-seven_day_fable", "Claude 7d Fable", 0, false, false], ["limit-codex-five_hour", "Codex 5h", 82, true, true]]);
  assert.match(rows[0].resets, /^\d\d:\d\d$/);
  assert.match(rows[1].resets, /^(Sun|Mon|Tue|Wed|Thu|Fri|Sat) \d\d:\d\d$/);
  assert.equal(rows[2].resets, "");
  assert.deepEqual(model.limitRows(undefined, 0), []);
  assert.equal(model.windowName("seven_day_claude_opus"), "7d Claude Opus");
});

test("limit rows take each source's label from the deck, and an agent that reports no usage reads not reported, never 0%", () => {
  const named = { ...limits, labels: { claude: "Claude Code", codex: "Codex CLI" }, unreported: { copilot: "Copilot" } };
  const rows = model.limitRows(named, 1000);
  const last = rows[rows.length - 1];
  assert.deepEqual([last.id, last.label, last.agent, last.used, last.reported, last.over], ["limit-copilot", "Copilot", "Copilot", null, false, false]);
  assert.ok(rows.slice(0, -1).every((r) => r.reported && Number.isFinite(r.used)));
  assert.deepEqual([rows[0].label, rows[3].label, rows[3].agent], ["Claude Code 5h", "Codex CLI 5h", "Codex CLI"]);
  const runner = { paused: false, slots: 3, in_use: 0, idle: 0, hold: null, queue_reason: "", error: "", windows: [], limits: named };
  assert.match(model.statusBar({ runner, tasks: [] }).tooltip, /Copilot: usage not reported/);
  assert.doesNotMatch(model.statusBar({ runner, tasks: [] }).tooltip, /Copilot.*0%/);
  const deck = model.deckModel({ state: { runner, tasks: [] }, offline: null, url: "u", now: 1000, versions: {} });
  assert.equal(deck.limits[deck.limits.length - 1].reported, false);
  assert.deepEqual([deck.codexWaits, deck.codexHold], ["Codex CLI reviews wait", "Codex 5h window 82%, resets 15:05"]);
  assert.match(model.statusBar({ runner, tasks: [] }).tooltip, /Codex CLI reviews wait: /);
});

const deckOf = (runner, setup = /** @type {Parameters<typeof model.setupRows>[0]} */ (null)) => model.deckModel({ state: { runner, tasks: [] }, offline: null, url: "u", now: 1000, versions: {}, setup });
const idle = { paused: false, slots: 3, in_use: 0, idle: 0, hold: null, queue_reason: "", error: "", windows: [] };

test("nothing in use or held leaves the sidebar no line at the top", () => {
  const unread = { claude: [], codex: [], read_at: {}, stale: {}, hold: {}, error: {}, labels: {}, unreported: { copilot: "Copilot" } };
  const deck = deckOf({ ...idle, missing: [], limits: unread });
  assert.deepEqual([deck.waits, deck.codexHold, deck.setup], ["", "", []]);
  assert.deepEqual(deck.limits.map((w) => [w.label, w.note]), [["Copilot", "usage not reported"]]);
});

test("a usage hold is labelled with the agent it is for", () => {
  const deck = deckOf({ ...idle, hold: "session window at 96% used; new work waits at 75%", limits });
  assert.deepEqual([deck.waitsLabel, deck.waits], ["Claude usage", "session window at 96% used; new work waits at 75%"]);
  assert.match(model.statusBar({ runner: { ...idle, hold: "session window at 96% used", limits }, tasks: [] }).tooltip, /Claude usage: session window at 96%/);
  assert.equal(deckOf({ ...idle, hold: "Full" }).waitsLabel, "Usage");  // a deck that names no agent
});

test("Usage limits has a row for each agent in use, one with no reading yet too", () => {
  const deck = deckOf({ ...idle, limits: { ...limits, claude: [], read_at: { claude: null, codex: 800 }, stale: { claude: true, codex: true },
                                           error: { claude: "Claude usage report unavailable" }, unreported: { copilot: "Copilot" } } });
  assert.deepEqual(deck.limits.map((w) => [w.id, w.label, w.reported, w.note]),
                   [["limit-claude", "Claude", false, "no usage reading"], ["limit-codex-five_hour", "Codex 5h", true, ""],
                    ["limit-copilot", "Copilot", false, "usage not reported"]]);
  assert.equal(deck.limits[0].why, "Claude usage report unavailable");
});

test("an agent in use that is not installed is a Setup row with its install command", () => {
  const missing = [{ name: "claude", label: "Claude Code", install: "brew install --cask claude-code" }, { name: 5 }, null];
  const report = { checks: [{ id: "agent-claude", label: "Agent claude: installed, 2.1.300", ok: true, fix: "", version: "2.1.300" },
                            { id: "agent-codex", label: "Agent codex: installed, 0.99.0", ok: true, fix: "", version: "0.99.0" }] };
  const deck = deckOf({ ...idle, missing }, { report });
  assert.deepEqual(deck.setup.map((r) => [r.id, r.label, r.fix, r.optional, r.holds]),
                   [["agent-claude", "Claude Code is not installed", "brew install --cask claude-code", true, true],
                    ["agent-codex", "Agent codex: installed, 0.99.0", "", true, undefined]]); // the running deck's word, not an older check's
  assert.equal(deck.waits, "");
  assert.deepEqual(deckOf({ ...idle, missing: "x" }).setup, []);
});

test("the folders searched for a missing agent are kept for Check setup and are in no row of the sidebar", () => {
  const report = { checks: [{ id: "agent-claude", label: "Agent claude: not installed; can work and review", ok: true, warn: true,
                              fix: "brew install --cask claude-code", detail: "demo worker", searched: ["/opt/one", "/opt/two"] },
                            { id: "agent-codex", label: "Agent codex: not installed", ok: true, searched: "x" }, null] };
  const missing = [{ name: "claude", label: "Claude Code", install: "brew install --cask claude-code" }];
  for (const live of [missing, []]) {  // the running deck's own row, or the check's alone
    assert.doesNotMatch(JSON.stringify(deckOf({ ...idle, missing: live }, { report })), /\/opt\//);
  }
  assert.deepEqual(model.searchedFor({ report }), [{ label: "Agent claude: not installed; can work and review", fix: "brew install --cask claude-code",
                                                   folders: ["/opt/one", "/opt/two"] }]);
  assert.deepEqual([model.searchedFor(null), model.searchedFor({ error: "Traceback" })], [[], []]);
  // The running deck's word on an agent takes the place of the check's, whose own PATH may differ; the check's others stay.
  const codex = { id: "agent-codex", label: "Agent codex: not installed", fix: "npm i -g @openai/codex", searched: ["/opt/one"] };
  assert.deepEqual(model.searchedFor({ report: { checks: [...report.checks, codex] } }, missing, ["/bin"]),
                   [{ label: "Claude Code is not installed", fix: "brew install --cask claude-code", folders: ["/bin"] },
                    { label: "Agent codex: not installed", fix: "npm i -g @openai/codex", folders: ["/opt/one"] }]);
});

test("a deck that sends no labels has its sources shown by its own keys, and no agent named for them", () => {
  const { labels, ...bare } = limits;
  const rows = model.limitRows(bare, 1000);
  // The key tells the rows apart; it is no agent's name, so a tooltip about reviews names none.
  assert.deepEqual([labels.codex, rows[0].label, rows[3].label, rows[3].agent], ["Codex", "claude 5h", "codex 5h", ""]);
  assert.deepEqual([rows[0].waits, rows[3].waits], ["New work waits", "New reviews wait"]);
  assert.equal(model.limitRows(limits, 1000)[3].waits, "New Codex reviews wait");
  const runner = { paused: false, slots: 3, in_use: 0, idle: 0, hold: null, queue_reason: "", error: "", windows: [], limits: bare };
  assert.equal(model.deckModel({ state: { runner, tasks: [] }, offline: null, url: "u", now: 1000, versions: {} }).codexWaits, "Reviews wait");
  assert.match(model.statusBar({ runner, tasks: [] }).tooltip, /\nReviews wait: Codex 5h window/);
});

test("the sidebar's limits and the status bar show runner.limits, the Codex hold, and whether updates are live", () => {
  const runner = { paused: false, slots: 3, in_use: 0, idle: 0, hold: null, queue_reason: "", error: "", windows: [], limits };
  const state = { runner, tasks: [], deck: { pid: 7, started: 0, version: "0.7.0", managed: false }, others: [] };
  const deck = model.deckModel({ state, offline: null, url: "u", now: 1000, versions: { extension: "0.7.0" }, link: "live" });
  assert.deepEqual(deck.limits.map((w) => w.id), ["limit-claude-five_hour", "limit-claude-seven_day", "limit-claude-seven_day_fable", "limit-codex-five_hour"]);
  assert.equal(deck.link, "live");
  assert.deepEqual([deck.limits[1].over, deck.limits[3].stale, deck.limits[3].why], [true, true, "`codex app-server` refused"]);
  assert.match(deck.limits[3].read, /^\d\d:\d\d$/);
  assert.equal(deck.codexHold, "Codex 5h window 82%, resets 15:05");
  assert.equal(model.deckModel({ state, offline: null, url: "u", now: 1000, versions: { extension: "0.7.0" }, link: "polling" }).link, "polling");
  const tip = model.statusBar(state, null, "polling", 1000).tooltip;
  assert.match(tip, /Claude 7d: 80% used, resets \w{3} \d\d:\d\d/);
  assert.match(tip, /Codex 5h: 82% used, resets \d\d:\d\d \(stale\)/);
  assert.match(tip, /Codex reviews wait: Codex 5h window 82%/);
  assert.match(tip, /Polling: no live connection/);
  assert.match(model.statusBar(state, null, "live", 1000).tooltip, /Live: the deck tells VS Code what changed/);
});

test("a runner without runner.limits shows no limit rows, whatever its older runner.windows holds", () => {
  const windows = [{ kind: "session", used: 41, limit: 75, resets: "Sun 14:00" }, { kind: "weekly_all", used: 80, limit: 75, resets: "" }];
  const runner = { paused: false, slots: 3, in_use: 0, idle: 0, hold: null, queue_reason: "", error: "", windows };
  const state = { runner, tasks: [], deck: { pid: 7, started: 0, version: "0.7.0", managed: false }, others: [] };
  assert.deepEqual(model.deckModel({ state, offline: null, url: "u", now: 1000, versions: { extension: "0.7.0" }, link: "live" }).limits, []);
  assert.doesNotMatch(model.statusBar(state, null, "live", 1000).tooltip, /% used/);
});

// The Settings tab: config get's answer, as the made-up fixture holds it (tests/test_config.py keeps its
// schema the deck's own).
const held = JSON.parse(require("node:fs").readFileSync(require("node:path").join(__dirname, "fixtures", "settings.json"), "utf8"));

test("the Settings tab is drawn from the schema: every setting once, with its value, default and error", () => {
  const view = model.settingsView(held, { restart: ["port"], errors: { "deck::max_parallel": "max_parallel is a whole number from 1 to 20" }, running: true });
  const deckFields = view.deck.flatMap((g) => g.fields);
  assert.deepEqual(view.deck.map((g) => g.title), ["Work", "Roles", "Agents", "GitHub", "Timing", "Notices", "Board", "Labels"]);
  assert.equal(deckFields.length, held.schema.filter((s) => s.scope === "deck").length);
  const max = deckFields.find((f) => f.key === "max_parallel");
  assert.deepEqual([max.text, max.set, max.placeholder, max.min, max.max, max.error, max.type],
                   ["4", true, "3", 1, 20, "max_parallel is a whole number from 1 to 20", "int"]);
  const port = deckFields.find((f) => f.key === "port");
  assert.deepEqual([port.set, port.text, port.placeholder, port.apply], [false, "8770", "8770", "restart"]);
  const night = deckFields.find((f) => f.key === "night");
  assert.deepEqual([night.set, night.text, night.defaultText, night.placeholder], [true, "", "20:00-08:00", "(empty)"]); // set to empty: off
  assert.equal(deckFields.find((f) => f.key === "labels.blocked").label, "Blocked");
  assert.deepEqual([view.restart, view.running, view.path], [["port"], true, "/opt/deck-home/config.toml"]);
  // One card per project, its path apart (Browse sets it), every other project setting in it.
  assert.deepEqual(view.projects.map((p) => [p.name, p.path]), [["app", "/tmp/app"], ["docs", "/tmp/docs-site"]]);
  const app = Object.fromEntries(view.projects[0].fields.map((f) => [f.key, f]));
  assert.ok(!app.path);
  assert.deepEqual([app.merge_method.text, app.merge_method.choices, app["workflows.spec"].text], ["rebase", ["squash", "merge", "rebase"], "to-spec"]);
  // Each role is drawn for the deck and for each project; an empty reviewer agent is no review, and says so.
  assert.deepEqual([app["reviewer.agent"].text, app["reviewer.model"].text, app["worker.agent"].choices, app["worker.agent"].group],
                   ["copilot", "gpt-6.2-sol", ["", "claude", "copilot"], "Roles"]);
  const docsReviewer = view.projects[1].fields.find((f) => f.key === "reviewer.agent");
  assert.deepEqual([docsReviewer.set, docsReviewer.text, docsReviewer.placeholder], [true, "", "(empty)"]);
  assert.equal(deckFields.find((f) => f.key === "worker.model").text, "opus");
  // Where an empty value is not the same as unset, the field offers it as an action of its own.
  const deckReviewer = deckFields.find((f) => f.key === "reviewer.agent");
  assert.deepEqual([deckReviewer.set, deckReviewer.empty, app["worker.model"].empty, app["reviewer.recheck_effort"].empty, deckFields.find((f) => f.key === "worker.model").empty],
                   [false, "No review", "The agent's default", "Same as effort", ""]);
  assert.equal(deckFields.find((f) => f.key === "agents.copilot.command").placeholder, "copilot");
  assert.equal(app.sandbox_read.type, "list");
  assert.deepEqual([app.test.placeholder, app.base.placeholder], ["e.g. make test", "origin/main"]); // an example says so
  // Board status: for every board, then each board the deck read, its choices its Status options.
  assert.deepEqual(view.boardStatus.all.map((f) => [f.key, f.text, f.set]),
                   [["queued", "In progress", false], ["accepted", "In review", false], ["merged", "Shipped", true]]);
  assert.deepEqual(view.boardStatus.boards.map((b) => [b.key, b.title]), [["acme/1", "App roadmap"], ["acme/2", "Ops"]]);
  const queued = view.boardStatus.boards[0].fields[0];
  assert.deepEqual([queued.type, queued.text, queued.choices], ["choice", "Doing", ["", "Backlog", "Ready", "Doing", "In review", "Shipped"]]);
  assert.equal(view.boardStatus.boards[1].fields[0].id, "board_status:acme/2:queued");
  // A config that could not be read draws an empty form, with the problem.
  assert.equal(model.settingsView({ ...held, exists: false }).exists, false);
  assert.deepEqual(model.settingsView(null), { path: "", running: false, exists: true, problems: [], restart: [], deck: [], projects: [],
                                               boardStatus: { all: [], boards: [] }, boardArea: [] });
});

// The one field of a board in the Settings tab's Board area.
const areaField = (answer, key) => present(model.settingsView(answer).boardArea.find((b) => b.key === key), `the board ${key}`).fields[0];

test("Board area offers each Projects board its single-select fields, but its Status, Priority and Size", () => {
  assert.deepEqual(model.settingsView(held).boardArea.map((b) => [b.key, b.title]), [["acme/1", "App roadmap"], ["acme/2", "Ops"], ["acme/3", "acme/3"]]);
  const part = areaField(held, "acme/1");
  assert.deepEqual([part.id, part.type, part.choices, part.set, part.text], ["board_area:acme/1:field", "choice", ["", "Part", "Platform"], false, ""]);
  // Renamed in the deck's settings, the three are left out by the names they have there.
  const deck = { "board_fields.status": "Stage", "board_fields.priority": "Urgency", "board_fields.size": "Effort" };
  const renamed = { ...held, values: { ...held.values, deck }, boards: [{ key: "Acme/1", title: "", statuses: [], selects: ["Stage", "Urgency", "Effort", "Size", "Part"] }] };
  assert.deepEqual(areaField(renamed, "acme/1").choices, ["", "Size", "Part"]);
  // A personal account's board of a repository's issues has no fields, even where config.toml names one for it.
  const issues = { ...held, values: { board_area: { "solo/repo:notes": { field: "Part" } } }, boards: [{ key: "solo/repo:notes", title: "Notes", statuses: [], selects: [] }] };
  assert.deepEqual(model.settingsView(issues).boardArea, []);
  assert.deepEqual(model.settingsView(issues).boardStatus.boards.map((b) => b.key), ["solo/repo:notes"]);
  // A board with no other field has only None to choose, and its help says why.
  const bare = areaField({ ...held, boards: [{ key: "acme/1", title: "", statuses: [], selects: ["Status", "Size"] }] }, "acme/1");
  assert.deepEqual([bare.type, bare.choices], ["choice", [""]]);
  assert.match(bare.help, /has no single-select field to choose/);
});

test("Board area shows a saved field the board no longer has as such, and keeps it", () => {
  const gone = areaField(held, "acme/2");
  assert.deepEqual([gone.type, gone.choices, gone.set, gone.text, gone.gone], ["choice", ["", "Team", "Topic"], true, "Topic", "Topic"]);
  assert.match(gone.warning, /no single-select field named "Topic"/);
  // One of the three that are not offered is still the board's: it shows as saved, and cannot be chosen.
  const size = areaField({ ...held, values: { board_area: { "acme/1": { field: "Size" } } } }, "acme/1");
  assert.deepEqual([size.choices, size.text, size.gone, size.unavailable], [["", "Part", "Platform", "Size"], "Size", "", "Size"]);
  assert.match(size.warning, /"Size".*cannot hold the area/);
  // Nor can it where the board has no field of that name.
  const absent = { ...held, values: { board_area: { "acme/1": { field: "Priority" } } },
                   boards: [{ key: "acme/1", title: "", statuses: [], selects: ["Status", "Part"] }] };
  const priority = areaField(absent, "acme/1");
  assert.deepEqual([priority.choices, priority.text, priority.gone, priority.unavailable], [["", "Part", "Priority"], "Priority", "", "Priority"]);
  assert.match(priority.warning, /"Priority".*cannot hold the area/);
  assert.equal(model.settingsMessage({ command: "set", scope: "board_area", board: "acme/1", key: "field", value: "Priority" }, absent), null);
  const kept = areaField({ ...held, values: { board_area: { "acme/1": { field: "Part" } } } }, "acme/1");
  assert.deepEqual([kept.choices, kept.text, kept.gone, kept.warning], [["", "Part", "Platform"], "Part", "", ""]);
});

test("Board area lists a Projects board that only Board status names, before the deck has read it", () => {
  const answer = { ...held, boards: [], values: { board_status: { "": { merged: "Done" }, "Acme/7": { queued: "Doing" }, "solo/repo:notes": { queued: "Doing" } } } };
  assert.deepEqual(model.settingsView(answer).boardArea.map((b) => b.key), ["acme/7"]);
  assert.equal(areaField(answer, "acme/7").type, "str");
  assert.equal(model.settingsMessage({ command: "set", scope: "board_area", board: "acme/7", key: "field", value: "Part" }, answer).change.value, "Part");
});

test("Board area gives a board whose fields the deck has not read a text box with a hint", () => {
  const older = { ...held, boards: [{ key: "acme/1", title: "App", statuses: ["Ready"], selects: null }] };
  for (const [answer, key, text] of [[held, "acme/3", "Part"], [older, "acme/1", ""]]) {
    const field = areaField(answer, key);
    assert.deepEqual([field.type, field.choices, field.text, field.gone, field.warning], ["str", undefined, text, "", ""], key);
    assert.match(field.help, /has not read this board's fields yet/);
  }
});

// The Settings tab's fields of a project called web, by key, under a deck and a project that set these.
const webFields = (deck, web) => {
  const view = model.settingsView({ ...held, values: { deck, projects: { web: { path: "/tmp/web", ...web } }, board_status: {} } });
  return Object.fromEntries(view.projects[0].fields.map((f) => [f.key, f]));
};

test("a project's unset worker and reviewer read as the deck's own, not as the schema's default", () => {
  const copilot = { "worker.agent": "copilot", "reviewer.agent": "copilot" };
  const unset = webFields(copilot, {});
  for (const key of ["worker.agent", "reviewer.agent"]) {
    assert.deepEqual([unset[key].set, unset[key].text, unset[key].defaultText, unset[key].deckText, unset[key].placeholder],
                     [false, "copilot", "copilot", "copilot", "The deck's (copilot)"], key);
  }
  // The list starts with an entry for the deck's, so that the agent the deck uses can be chosen as well.
  assert.deepEqual(unset["worker.agent"].choices, ["", "claude", "copilot"]);
  // Set, a field shows the project's own value, the same as the deck's or not, and Reset names the deck's.
  for (const agent of ["claude", "copilot"]) {
    const own = webFields(copilot, { "worker.agent": agent, "reviewer.agent": agent });
    for (const key of ["worker.agent", "reviewer.agent"]) {
      assert.deepEqual([own[key].set, own[key].text, own[key].deckText], [true, agent, "copilot"], `${key} ${agent}`);
    }
  }
  // A deck that sets neither runs the schema's default, and the project with it.
  const plain = webFields({}, {});
  assert.deepEqual([plain["worker.agent"].deckText, plain["reviewer.agent"].deckText], ["claude", "codex"]);
});

test("a project's unset reviewer under a deck with its review off reads as no review", () => {
  const off = { "reviewer.agent": "" };
  const unset = webFields(off, {})["reviewer.agent"];
  assert.deepEqual([unset.set, unset.text, unset.deckText, unset.placeholder], [false, "", "No review", "The deck's (No review)"]);
  const own = webFields(off, { "reviewer.agent": "codex" })["reviewer.agent"];
  assert.deepEqual([own.set, own.text, own.deckText], [true, "codex", "No review"]);
  // Emptied, the field is no review of the project's own, whatever the deck's is; a model goes back to unset.
  assert.deepEqual([unset.emptyUnsets, webFields({ "worker.model": "opus" }, {})["worker.model"].emptyUnsets], [false, true]);
});

test("only a project's two agent fields show the deck's value; every other setting reads as before", () => {
  const deck = { "worker.agent": "copilot", "reviewer.agent": "copilot", "worker.model": "opus", "reviewer.effort": "high",
                 "agents.codex.command": "/opt/bin/codex", skills_path: "~/skills" };
  const fields = webFields(deck, {});
  assert.deepEqual(Object.values(fields).filter((f) => f.deckText).map((f) => f.key), ["worker.agent", "reviewer.agent"]);
  assert.deepEqual(["worker.model", "reviewer.effort", "agents.codex.command", "skills_path"].map((key) => [fields[key].text, fields[key].placeholder]),
                   [["", "e.g. opus"], ["", "e.g. high"], ["", ""], ["", "e.g. ~/dev-skills/widgets"]]);
});

test("the Settings tab warns under a permission mode of bypassPermissions, and under no other", () => {
  const sentence = "bypassPermissions lets a session run any command with no prompt";
  const mode = (view, name) => view.projects.find((p) => p.name === name).fields.find((f) => f.key === "permission_mode");
  const view = model.settingsView(held);
  assert.deepEqual([mode(view, "docs").text, mode(view, "docs").warning], ["bypassPermissions", sentence]);
  assert.deepEqual([mode(view, "app").text, mode(view, "app").warning], ["auto", ""]); // unset: the default, auto
  for (const choice of ["auto", "acceptEdits", "default", "plan", "dontAsk", "bypassPermissions"]) {
    const projects = { ...held.values.projects, docs: { ...held.values.projects.docs, permission_mode: choice } };
    const shown = mode(model.settingsView({ ...held, values: { ...held.values, projects } }), "docs");
    assert.equal(shown.warning, choice === "bypassPermissions" ? sentence : "", choice);
  }
  // Every other field, and a schema that names no warning, carries none.
  const fields = [...view.deck.flatMap((g) => g.fields), ...view.projects.flatMap((p) => p.fields)];
  assert.deepEqual(fields.filter((f) => f.warning).map((f) => f.id), ["project:docs:permission_mode"]);
  const plain = held.schema.map((s) => ({ ...s, warn: undefined }));
  assert.equal(mode(model.settingsView({ ...held, schema: plain }), "docs").warning, "");
  const odd = held.schema.map((s) => (s.key === "permission_mode" ? { ...s, warn: ["bypassPermissions"] } : s));
  assert.equal(mode(model.settingsView({ ...held, schema: odd }), "docs").warning, "");
});

test("settingsMessage lets through only keys of the schema, projects config.toml has and boards the tab shows", () => {
  const set = (extra) => model.settingsMessage({ command: "set", ...extra }, held);
  assert.deepEqual(set({ scope: "deck", key: "max_parallel", value: 5 }),
                   { command: "set", change: { scope: "deck", key: "max_parallel", value: 5 } });
  assert.deepEqual(set({ scope: "deck", key: "max_parallel", value: "five" }).change.value, "five"); // the deck explains the refusal
  assert.deepEqual(set({ scope: "deck", key: "labels.blocked", value: null }).change, { scope: "deck", key: "labels.blocked", value: null });
  assert.deepEqual(set({ scope: "project", project: "app", key: "merge_method", value: "merge" }).change,
                   { scope: "project", project: "app", key: "merge_method", value: "merge" });
  assert.deepEqual(set({ scope: "board_status", board: "ACME/1", key: "queued", value: "Ready" }).change,
                   { scope: "board_status", key: "queued", value: "Ready", board: "acme/1" });
  assert.deepEqual(set({ scope: "board_status", key: "merged", value: "Done" }).change, { scope: "board_status", key: "merged", value: "Done" });
  assert.deepEqual(set({ scope: "project", project: "app", key: "sandbox_read", value: ["~/x"] }).change.value, ["~/x"]);
  // An area field: one the board's list offers or the one saved for it, or any name while its fields are not read.
  const area = (board, value) => set({ scope: "board_area", board, key: "field", value });
  assert.deepEqual(area("ACME/1", "Part").change, { scope: "board_area", key: "field", value: "Part", board: "acme/1" });
  for (const [board, value] of [["acme/1", null], ["acme/2", "Topic"], ["acme/2", null], ["acme/3", "Track"]]) assert.equal(area(board, value).change.value, value);
  for (const [board, value] of [["acme/1", "Topic"], ["acme/1", "Status"], ["acme/1", "Size"], ["acme/1", true], ["acme/3", 5], ["acme/3", ["Part"]],
                                ["acme/9", "Part"], ["", "Part"], [undefined, "Part"], ["solo/repo:notes", "Part"]]) {
    assert.equal(area(board, value), null, `${board} ${value}`);
  }
  // A saved Status, Priority or Size field is no choice to send again.
  const reserved = { ...held, values: { ...held.values, board_area: { "acme/1": { field: "Status" } } } };
  assert.equal(model.settingsMessage({ command: "set", scope: "board_area", board: "acme/1", key: "field", value: "Status" }, reserved), null);
  assert.equal(set({ scope: "board_status", board: "acme/3", key: "queued", value: "x" }), null); // named for its area alone
  for (const bad of [
    { scope: "deck", key: "nope", value: 1 }, { scope: "deck", key: "max_parallel" }, { scope: "deck", key: "__proto__", value: 1 },
    { scope: "deck", key: "max_parallel", value: { a: 1 } }, { scope: "deck", key: "max_parallel", value: "x".repeat(2001) },
    { scope: "deck", key: "max_parallel", value: Infinity }, { scope: "deck", key: "max_parallel", value: 1, project: "app" },
    { scope: "deck", key: "queued", value: "x" }, { scope: "project", key: "test", value: "make" },
    { scope: "project", project: "ghost", key: "test", value: "make" }, { scope: "project", project: "app", key: "path", value: "/etc" },
    { scope: "project", project: "app", key: "sandbox_read", value: [1] }, { scope: "board_status", board: "acme/9", key: "queued", value: "x" },
    { scope: "board_status", board: "acme", key: "queued", value: "x" }, { scope: "board_status", key: "queued", value: "x", project: "app" },
    { scope: "everything", key: "port", value: 8771 }, { scope: "deck", key: "port", value: 1, board: "acme/1" },
  ]) assert.equal(set(bad), null, JSON.stringify(bad));
  assert.deepEqual(model.settingsMessage({ command: "browse", project: "docs" }, held), { command: "browse", project: "docs" });
  assert.deepEqual(model.settingsMessage({ command: "removeProject", project: "app" }, held), { command: "removeProject", project: "app" });
  assert.equal(model.settingsMessage({ command: "removeProject", project: "ghost" }, held), null);
  assert.equal(model.settingsMessage({ command: "browse" }, held), null);
  for (const command of ["ready", "refresh", "addProject", "openExtensionSettings", "restart"]) {
    assert.deepEqual(model.settingsMessage({ command, project: "x" }, held), { command });
  }
  for (const raw of [null, "set", { command: "deleteConfig" }, { command: "toString" }]) assert.equal(model.settingsMessage(raw, held), null);
  assert.equal(model.settingsMessage({ command: "set", scope: "deck", key: "max_parallel", value: 5 }, null), null); // nothing read yet
});

test("settingInput turns a field's text into the value set sends", () => {
  assert.deepEqual(["7", " 7 ", "seven", "", "-1"].map((t) => model.settingInput("int", t)), [7, 7, "seven", null, -1]);
  assert.deepEqual(model.settingInput("list", "~/a\n\n ~/b \n"), ["~/a", "~/b"]);
  assert.equal(model.settingInput("list", " \n"), null);
  assert.deepEqual([model.settingInput("str", ""), model.settingInput("str", "x y"), model.settingInput("bool", true)], [null, "x y", true]);
  assert.equal(model.settingInput("str", "", false), ""); // emptied, where the default is not: night = "" turns the rule off
  assert.equal(model.settingInput("int", "", false), null);
});

// The Settings webview script carries settingInput as its own input(); this holds them to one body. The
// script lives in media/, so the check runs where that folder is present.
const settingsScript = require("node:path").join(__dirname, "..", "media", "settings.js");
test("the Settings webview turns a field's text into a value as settingInput does",
     { skip: !require("node:fs").existsSync(settingsScript) && "media/settings.js is not here" }, () => {
  // A function's body as written, without its indent: from its line to the brace that closes it.
  const body = (text, name) => {
    const start = text.indexOf(`function ${name}(`);
    assert.ok(start > 0, name);
    const indent = text.slice(text.lastIndexOf("\n", start) + 1, start);
    const end = text.indexOf(`\n${indent}}\n`, start);
    return text.slice(text.indexOf("{", start), end).replace(/^ +/gm, "");
  };
  const fs = require("node:fs");
  assert.equal(body(fs.readFileSync(settingsScript, "utf8"), "input"),
               body(fs.readFileSync(require.resolve("../model.js"), "utf8"), "settingInput"));
});

// The Settings webview's script, run on stand-ins for DeckUI and the page, drawing one config get answer.
// Every node, button and message is kept, to be read or pressed.
function drawSettings(answer) {
  const sent = [];
  const buttons = [];
  const nodes = [];
  /** @type {any} */
  let listen = null;
  const el = (tag, props = {}, ...children) => {
    const node = { tag, props, children: children.flat(), value: "", on: {}, addEventListener: (kind, run) => { node.on[kind] = run; } };
    nodes.push(node);
    return node;
  };
  const ui = { el, append() {}, icon: () => el("i"), section: () => el("section"), keepFocus: (_root, draw) => draw(),
               send: (command, body = {}) => sent.push({ command, ...body }),
               button: (label, run, props = {}) => { buttons.push({ label, run, title: props.title }); return el("button"); } };
  const root = { removeAttribute() {}, replaceChildren() {}, append() {} };
  const page = require("node:vm").createContext({ document: { getElementById: () => root }, Map });
  Object.assign(page, { window: page, DeckUI: ui, addEventListener: (_kind, run) => { listen = run; } });
  require("node:vm").runInContext(require("node:fs").readFileSync(settingsScript, "utf8"), page);
  const render = (given, extra = {}) => listen({ data: { command: "render", view: model.settingsView(given, extra) } });
  render(answer);
  sent.length = 0;
  return { sent, buttons, render, control: (id) => nodes.slice().reverse().find((n) => n.props.id === id) };
}
const noScript = { skip: !require("node:fs").existsSync(settingsScript) && "media/settings.js is not here" };

test("the Settings webview's empty action sets a field to empty text, where Reset unsets it", noScript, () => {
  const { sent, buttons } = drawSettings(held);
  const press = (label, key, where) => {
    const found = buttons.filter((b) => b.label === label);
    for (const b of found) b.run();
    const hit = sent.filter((m) => m.command === "set" && m.key === key && m.project === where);
    sent.length = 0;
    return [found.length > 0, hit.map((m) => m.value)];
  };
  // The deck's reviewer agent is unset: No review sets it empty, and it has no Reset.
  assert.deepEqual(press("No review", "reviewer.agent", undefined), [true, [""]]);
  // A project's reviewer agent already empty offers no No review, only Reset, which unsets it.
  assert.deepEqual(press("Reset", "reviewer.agent", "docs"), [true, [null]]);
  assert.equal(buttons.filter((b) => b.label === "No review").length, 2); // the deck's and the app's, not the docs'
});

test("the Settings webview offers a project the deck's agent and each agent by name, and Reset names the deck's", noScript, () => {
  const draw = (deck, web) => drawSettings({ ...held, values: { deck, projects: { web: { path: "/tmp/web", ...web } }, board_status: {} } });
  const options = (page, id) => page.control(id).children.map((o) => [o.props.value, o.props.text, o.props.selected]);
  const pick = (page, id, value, kind = "change") => {
    const control = page.control(id);
    control.value = value;
    control.on[kind]();
    return page.sent.splice(0).map((m) => m.value);
  };
  const copilot = { "worker.agent": "copilot", "reviewer.agent": "copilot" };
  const worker = "project:web:worker.agent";
  const unset = draw(copilot, {});
  assert.deepEqual(options(unset, worker), [["", "The deck's (copilot)", true], ["claude", "claude", false], ["copilot", "copilot", false]]);
  assert.deepEqual([pick(unset, worker, "copilot"), pick(unset, worker, "claude"), pick(unset, worker, "")], [["copilot"], ["claude"], [null]]);
  assert.equal(unset.control("project:web:reviewer.agent").props.placeholder, "The deck's (copilot)");
  assert.deepEqual(pick(unset, "project:web:reviewer.agent", "copilot"), ["copilot"]);
  // The deck's own list has no such entry, and marks its default.
  assert.deepEqual(options(unset, "deck::worker.agent"), [["claude", "claude (default)", false], ["copilot", "copilot", true]]);
  const own = draw(copilot, { "worker.agent": "copilot", "reviewer.agent": "codex" });
  assert.deepEqual(options(own, worker).filter((o) => o[2]), [["copilot", "copilot", true]]);
  const back = own.buttons.filter((b) => b.label === "Reset" && b.title === "Back to the deck's, copilot");
  for (const b of back) b.run();
  assert.deepEqual(own.sent.map((m) => [m.project, m.key, m.value]), [["web", "worker.agent", null], ["web", "reviewer.agent", null]]);
  // With the deck's review off, an emptied reviewer is still set to none, and an emptied model unset.
  const off = draw({ "reviewer.agent": "", "worker.model": "opus" }, { "reviewer.agent": "codex", "worker.model": "sonnet" });
  assert.deepEqual([pick(off, "project:web:reviewer.agent", ""), pick(off, "project:web:worker.model", "")], [[""], [null]]);
  assert.ok(off.buttons.some((b) => b.title === "Back to the deck's, No review"));
});

test("the Settings webview draws a board's area field as a list with None, and as a text box until its fields are read", noScript, () => {
  const page = drawSettings(held);
  const options = (id) => page.control(id).children.map((o) => [o.props.value, o.props.text, o.props.selected]);
  assert.deepEqual(options("board_area:acme/1:field"), [["", "None", true], ["Part", "Part", false], ["Platform", "Platform", false]]);
  assert.deepEqual(options("board_area:acme/2:field"), [["", "None", false], ["Team", "Team", false], ["Topic", "Topic (not on the board)", true]]);
  const box = page.control("board_area:acme/3:field");
  assert.deepEqual([box.tag, box.value], ["input", "Part"]);
  const pick = (id, value) => {
    page.control(id).value = value;
    page.control(id).on.change();
    return page.sent.pop();
  };
  assert.deepEqual(pick("board_area:acme/1:field", "Part"), { command: "set", scope: "board_area", key: "field", value: "Part", board: "acme/1" });
  assert.equal(pick("board_area:acme/2:field", "").value, null);
  assert.ok(page.control("board_area:acme/1:field").children.every((o) => !o.props.disabled)); // None too
  // A name typed but not sent when the board's fields arrive was not saved, even one the list offers.
  for (const typed of ["Par", "Platform"]) {
    const unread = drawSettings(held);
    const text = unread.control("board_area:acme/3:field");
    text.value = typed;
    text.on.input();
    unread.render({ ...held, boards: [...held.boards, { key: "acme/3", title: "Site", statuses: [], selects: ["Status", "Part", "Platform"] }] });
    assert.deepEqual(unread.control("board_area:acme/3:field").children.map((o) => o.props.selected), [false, true, false], typed);
  }
});

test("the Settings webview shows a saved reserved area field as one that cannot be chosen", noScript, () => {
  const page = drawSettings({ ...held, values: { ...held.values, board_area: { "acme/1": { field: "Status" } } } });
  const last = page.control("board_area:acme/1:field").children.at(-1).props;
  assert.deepEqual([last.value, last.text, last.selected, last.disabled], ["Status", "Status (not offered)", true, true]);
});

test("the Settings webview keeps an area field's refused text beside its error", noScript, () => {
  const page = drawSettings(held);
  const id = "board_area:acme/3:field";
  page.control(id).value = "x".repeat(101);
  page.control(id).on.change();
  page.render(held, { errors: { [id]: "field is at most 100 characters" } });
  assert.equal(page.control(id).value, "x".repeat(101));
});

test("a card's kind comes from the deck's labels, and Done shows finkydeck.doneShown cards", () => {
  assert.equal(model.cardKind({ kind: "implementation", labels: ["type:build"] }), "implementation");
  assert.equal(model.cardKind({ kind: "", labels: ["kind:research"] }), ""); // the deck says: none of its kind labels
  assert.equal(model.cardKind({ kind: "<b>", labels: [] }), "");
  assert.equal(model.cardKind({ labels: ["kind:spike"] }), "spike"); // no kind: its kind: label
  const fields = { status: { options: [{ id: "d", name: "Done" }] } };
  const rows = Array.from({ length: 9 }, (_, n) => ({ item: `PVTI_${n}`, status_id: "d", updated: `2026-11-0${n + 1}`, labels: [] }));
  const done = (extra) => model.boardView(rows, {}, { fields, ...extra }).columns[0];
  assert.deepEqual([done({ doneShown: 4 }).rows.length, done({ doneShown: 4 }).more, done({ doneShown: 4 }).shown], [4, 5, 4]);
  assert.deepEqual([done({}).rows.length, done({}).more, done({}).shown], [9, 0, 20]);
  assert.equal(done({ doneShown: 0 }).shown, 20);
});

test("the Attach terminal is created hidden, so no environment activation is typed into it", () => {
  assert.deepEqual(model.attachTerminal(7, "/w"), { name: "Deck #7", cwd: "/w", hideFromUser: true });
});

test("the Attach terminal is given the Copilot home the deck's turns ran with, and nothing else of the task's", () => {
  assert.deepEqual(model.attachTerminal(7, "/w", { COPILOT_HOME: "/srv/work/.copilot" }, "darwin"),
                   { name: "Deck #7", cwd: "/w", hideFromUser: true, env: { COPILOT_HOME: "/srv/work/.copilot" } });
  for (const env of [undefined, null, {}, "COPILOT_HOME=/x", { COPILOT_HOME: "relative" }, { COPILOT_HOME: 5 },
                     { COPILOT_HOME: "/x\nid" }, { COPILOT_GITHUB_TOKEN: "gho_x" }, { COPILOT_HOME: "/x", PATH: "/tmp" }]) {
    assert.deepEqual(model.attachTerminal(7, "/w", env, "darwin"), { name: "Deck #7", cwd: "/w", hideFromUser: true }, JSON.stringify(env));
  }
});

test("on Windows the Attach terminal is given a Copilot home on a drive, and none on a network share", () => {
  const home = "C:\\Users\\a\\.copilot";
  assert.deepEqual(model.attachTerminal(7, "C:\\w", { COPILOT_HOME: home }, "win32"),
                   { name: "Deck #7", cwd: "C:\\w", hideFromUser: true, env: { COPILOT_HOME: home } });
  for (const bad of ["\\\\server\\share\\.copilot", "/srv/.copilot", ".copilot", "C:\\x\nid"]) {
    assert.deepEqual(model.attachTerminal(7, "C:\\w", { COPILOT_HOME: bad }, "win32"), { name: "Deck #7", cwd: "C:\\w", hideFromUser: true }, bad);
  }
});

test("the Attach terminal is given the skill folders the deck's turns ran with, beside their Copilot home", () => {
  const skills = "/srv/deck/tasks/7/deck-skills/.claude/skills,~/mine";
  assert.deepEqual(model.attachTerminal(7, "/w", { COPILOT_HOME: "/srv/work/.copilot", COPILOT_SKILLS_DIRS: skills }, "darwin"),
                   { name: "Deck #7", cwd: "/w", hideFromUser: true,
                     env: { COPILOT_HOME: "/srv/work/.copilot", COPILOT_SKILLS_DIRS: skills } });
  assert.deepEqual(model.attachTerminal(7, "/w", { COPILOT_HOME: "/x", COPILOT_SKILLS_DIRS: "/y", PATH: "/tmp" }, "darwin"),
                   { name: "Deck #7", cwd: "/w", hideFromUser: true }, "a key the deck never sends");
});

test("a skill folder list the Attach terminal cannot take leaves it the Copilot home that reopens the session", () => {
  for (const skills of ["/x\nid", 5, "", "/" + "a".repeat(32768)]) {
    assert.deepEqual(model.attachTerminal(7, "/w", { COPILOT_HOME: "/srv/work/.copilot", COPILOT_SKILLS_DIRS: skills }, "darwin"),
                     { name: "Deck #7", cwd: "/w", hideFromUser: true, env: { COPILOT_HOME: "/srv/work/.copilot" } },
                     JSON.stringify(skills));
  }
  assert.deepEqual(model.attachTerminal(7, "/w", { COPILOT_HOME: "relative", COPILOT_SKILLS_DIRS: "/y" }, "darwin"),
                   { name: "Deck #7", cwd: "/w", hideFromUser: true, env: { COPILOT_SKILLS_DIRS: "/y" } });
});

test("Attach types only the deck's attach command, every word of it checked like a session id", () => {
  const id = "aa8b4bdc-739d-4a0e-8017-edcddd568696";
  assert.equal(model.attachLine({ attach: ["claude", "attach", id] }, "/opt/bin/claude"), `/opt/bin/claude attach ${id}`);
  // Copilot's own session as the deck gives it: typed as it is, never as this window's Claude command.
  assert.equal(model.attachLine({ attach: ["copilot", "--disable-builtin-mcps", "--resume", id] }, "/opt/bin/claude"),
               `copilot --disable-builtin-mcps --resume ${id}`);
  for (const attach of [undefined, null, "claude attach x", [], ["claude"], ["claude", "attach", "x; rm -rf ~"], ["claude", "attach", "$(id)"],
                        ["claude", "attach", "a b"], ["claude", "attach", "-x"], ["-claude", "attach", id], ["/bin/sh", "-c", "id"],
                        ["claude", "attach", "a".repeat(65)], ["claude", "attach", 5], Array(9).fill("x")]) {
    assert.equal(model.attachLine({ attach }, "claude"), null, JSON.stringify(attach));
  }
});

test("each shell gets an attach line it reads as one program and its words", () => {
  const id = "aa8b4bdc-739d-4a0e-8017-edcddd568696";
  const task = { attach: ["claude", "attach", id] };
  // A plain command or path is typed as it is, in every shell.
  for (const shell of ["posix", "powershell", "cmd"]) {
    assert.equal(model.attachLine(task, "claude", shell), `claude attach ${id}`, shell);
    assert.equal(model.attachLine({ attach: ["copilot", "--resume", id] }, "claude", shell), `copilot --resume ${id}`, shell);
  }
  assert.equal(model.attachLine(task, "C:\\tools\\claude.exe", "powershell"), `C:\\tools\\claude.exe attach ${id}`);
  assert.equal(model.attachLine(task, "~/bin/claude", "posix"), `~/bin/claude attach ${id}`);
  // A path with a space is quoted the way that shell quotes; PowerShell needs & to run a quoted string.
  assert.equal(model.attachLine(task, "C:\\Program Files\\claude.exe", "powershell"), `& 'C:\\Program Files\\claude.exe' attach ${id}`);
  assert.equal(model.attachLine(task, "C:\\it's here\\claude.exe", "powershell"), `& 'C:\\it''s here\\claude.exe' attach ${id}`);
  assert.equal(model.attachLine(task, "C:\\Program Files\\claude.exe", "cmd"), `"C:\\Program Files\\claude.exe" attach ${id}`);
  assert.equal(model.attachLine(task, "/My Apps/claude", "posix"), `'/My Apps/claude' attach ${id}`);
  assert.equal(model.attachLine(task, "/it's/claude", "posix"), `'/it'\\''s/claude' attach ${id}`);
  // Git Bash runs a word as a path only when it holds a /, and takes a backslash as an escape: a Windows
  // path is given there with forward slashes, which it accepts.
  assert.equal(model.attachLine(task, "C:\\tools\\claude.exe", "posix"), `'C:/tools/claude.exe' attach ${id}`);
  assert.equal(model.attachLine(task, "C:\\Program Files\\claude.exe", "posix"), `'C:/Program Files/claude.exe' attach ${id}`);
  // Nothing that cmd would expand, and no line break in any shell.
  for (const claude of ["%TEMP%\\claude.exe", "a\"b", "x!y"]) assert.equal(model.attachLine(task, claude, "cmd"), null, claude);
  for (const shell of ["posix", "powershell", "cmd"]) {
    for (const claude of ["claude\nrm", "claude\r", "", "\0"]) assert.equal(model.attachLine(task, claude, shell), null, `${shell} ${JSON.stringify(claude)}`);
  }
  // PowerShell takes curly quotes as quotes too: each is doubled.
  assert.equal(model.attachLine(task, "C:\\a \u2019b\\c.exe", "powershell"), `& 'C:\\a \u2019\u2019b\\c.exe' attach ${id}`);
});

test("a POSIX shell runs a Windows program's attach line as that program, not as a name to look up on PATH",
     { skip: process.platform === "win32" && "a drive path is run here by Git Bash, on the Windows check" }, (t) => {
  // C: is an ordinary folder name here, so the line runs relative to the folder that holds it, as a path.
  const folder = fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-attach-"));
  t.after(() => fs.rmSync(folder, { recursive: true, force: true }));
  fs.mkdirSync(path.join(folder, "C:", "Program Files"), { recursive: true });
  const program = path.join(folder, "C:", "Program Files", "claude.exe");
  fs.writeFileSync(program, "#!/bin/sh\nprintf '%s\\n' ran \"$@\"\n", { mode: 0o755 });
  const id = "aa8b4bdc-739d-4a0e-8017-edcddd568696";
  const line = present(model.attachLine({ attach: ["claude", "attach", id] }, "C:\\Program Files\\claude.exe", "posix"), "the attach line");
  const out = execFileSync("/bin/sh", ["-c", line], { cwd: folder, encoding: "utf8", env: { PATH: "/usr/bin:/bin" } });
  assert.deepEqual(out.trim().split("\n"), ["ran", "attach", id]);
});

test("the attach terminal's shell is read from its path, and defaults to the platform's", () => {
  const kinds = {
    "C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe": "powershell",
    "C:\\Program Files\\PowerShell\\7\\pwsh.exe": "powershell", "/usr/local/bin/pwsh": "powershell",
    "C:\\Windows\\System32\\cmd.exe": "cmd", "C:\\WINDOWS\\system32\\CMD.EXE": "cmd",
    "C:\\Program Files\\Git\\bin\\bash.exe": "posix", "/bin/zsh": "posix", "/opt/homebrew/bin/fish": "posix",
  };
  for (const [shell, kind] of Object.entries(kinds)) assert.equal(model.shellKind(shell, "win32"), kind, shell);
  assert.equal(model.shellKind("", "win32"), "powershell");
  assert.equal(model.shellKind(undefined, "darwin"), "posix");
  assert.equal(model.shellKind("/bin/bash", "darwin"), "posix");
});

test("macOS and Windows run the deck, and elsewhere the extension says what the deck itself says", () => {
  for (const platform of ["darwin", "win32"]) assert.equal(model.runsHere(platform), true, platform);
  for (const platform of ["linux", "freebsd", "cygwin", "", undefined]) assert.equal(model.runsHere(platform), false, String(platform));
  assert.equal(model.UNSUPPORTED, "FinkyDeck runs on macOS and Windows in this release. Linux and WSL are not supported.");
  const main = require("node:fs").readFileSync(require("node:path").join(__dirname, "..", "..", "deck", "__main__.py"), "utf8");
  assert.ok(main.includes(`sys.exit("${model.UNSUPPORTED}")`));
});

test("the extension starts nothing off macOS and Windows or in a remote window, and says which", () => {
  for (const platform of ["darwin", "win32"]) {
    assert.equal(model.refusal({ platform, remote: undefined }), null, platform);
    assert.equal(model.refusal({ platform, remote: "" }), null, platform);
    // A Windows window on a WSL folder is a remote window: its folders are on Linux.
    for (const remote of ["ssh-remote", "wsl", "dev-container", "codespaces"]) {
      assert.equal(model.refusal({ platform, remote }), model.REMOTE_WINDOW, `${platform} ${remote}`);
    }
  }
  assert.equal(model.refusal({ platform: "linux", remote: undefined }), model.UNSUPPORTED);
  assert.equal(model.refusal({ platform: "linux", remote: "ssh-remote" }), model.UNSUPPORTED);
  assert.match(model.REMOTE_WINDOW, /local window/);
});

test("the deck's URL is taken only as a loopback address with a port", () => {
  const taken = {
    "http://127.0.0.1:8770": "http://127.0.0.1:8770",
    "http://127.0.0.1:8770/": "http://127.0.0.1:8770",
    "http://127.0.0.1:8781//": "http://127.0.0.1:8781",
    "http://[::1]:8770": "http://[::1]:8770",
    // Sent as 127.0.0.1: no resolver picks where the token goes, and the deck takes only that Host header.
    "http://localhost:8770/": "http://127.0.0.1:8770",
    "http://localhost:8781": "http://127.0.0.1:8781",
    "http://127.0.0.1:1": "http://127.0.0.1:1",
    "http://127.0.0.1:65535": "http://127.0.0.1:65535",
  };
  for (const [url, base] of Object.entries(taken)) assert.equal(model.loopbackUrl(url), base, url);
  const refused = [
    "http://127.0.0.1", "http://localhost", "http://[::1]", "http://127.0.0.1:", "http://127.0.0.1:0", "http://127.0.0.1:65536",
    "http://127.0.0.1:123456", "https://127.0.0.1:8770", "HTTP://127.0.0.1:8770", "ws://127.0.0.1:8770",
    "http://deck.example.com:8770", "http://10.0.0.5:8770", "http://0.0.0.0:8770", "http://127.0.0.2:8770",
    "http://127.1:8770", "http://0x7f000001:8770", "http://[::ffff:127.0.0.1]:8770", "http://[0:0:0:0:0:0:0:1]:8770",
    "http://127.0.0.1.example.com:8770", "http://localhost.example.com:8770", "http://example.com:8770#@127.0.0.1:8770",
    "http://user:pass@127.0.0.1:8770", "http://127.0.0.1:8770@example.com", "http://127.0.0.1:8770/api",
    "http://127.0.0.1:8770?to=example.com", "http://127.0.0.1:8770#x", " http://127.0.0.1:8770", "http://127.0.0.1:8770 ",
    "http://127.0.0.1:8770\n", "//127.0.0.1:8770", "127.0.0.1:8770", "", undefined, null, 8770,
  ];
  for (const url of refused) assert.equal(model.loopbackUrl(url), null, JSON.stringify(url));
  assert.match(model.URL_REFUSED, /^finkydeck\.url must be http:\/\/127\.0\.0\.1, http:\/\/\[::1\] or http:\/\/localhost with a port/);
});

test("any thrown value has a message to show", () => {
  assert.equal(model.messageOf(new Error("the deck said no")), "the deck said no");
  assert.equal(model.messageOf(new Error("")), "");
  assert.equal(model.messageOf({ message: "not an Error, but it says why" }), "not an Error, but it says why");
  assert.equal(model.messageOf("a thrown string"), "a thrown string");
  for (const thrown of [{ code: "EPERM" }, { message: 7 }, Object.create(null), undefined, null, "", 7]) {
    assert.equal(model.messageOf(thrown), "unknown error");
  }
});

test("a caught value's fields are read only when they are what their name says", () => {
  const refused = Object.assign(new Error("busy"), { code: "EBUSY", status: 409, body: { busy: ["#1"] }, fields: { title: "Say what" }, stderr: "no\n", stdout: "{}" });
  assert.deepEqual(model.errorFields(refused),
    { code: "EBUSY", status: 409, body: { busy: ["#1"] }, fields: { title: "Say what" }, stderr: "no\n", stdout: "{}" });
  const none = { code: undefined, status: undefined, body: undefined, fields: undefined, stderr: undefined, stdout: undefined };
  assert.deepEqual(model.errorFields({ code: 1, status: "409", body: "busy", fields: null }), none);
  assert.deepEqual(model.errorFields({ stderr: Object.create(null), stdout: 7 }), none);
  for (const thrown of [undefined, null, "EBUSY", 7]) assert.deepEqual(model.errorFields(thrown), {});
});
