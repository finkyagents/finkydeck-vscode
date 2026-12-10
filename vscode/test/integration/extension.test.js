// npm run test:vscode: the extension inside a real VS Code, against a fake deck (see .vscode-test.mjs).
"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const os = require("node:os");
const path = require("node:path");
const vscode = require("vscode");

const ID = "finkyagents.finkydeck";
const BEARER = `Bearer ${process.env.FINKYDECK_TEST_TOKEN}`; // the fake token .vscode-test.mjs passes through SecretStorage

const task = {
  id: 1, title: "Fix the login", project: "fund", kind_label: "Development", status: "Claude needs your answer",
  state: "working", tone: "neutral", needs_you: true, waiting: true, asked: "Which provider?", actions: ["reject"],
  attachable: true, session_id: "5292589e", updated: 1, worktree: "", prompt: "Make login work",
  get attach() { return ["claude", "attach", this.session_id]; },  // what the deck sends for the session it names now
};
const state = {
  runner: { paused: false, slots: 3, in_use: 1, idle: 1, hold: null, queue_reason: "", error: "", windows: [] },
  tasks: [task],
  deck: { pid: 4242, started: 1, path: "/src/finkydeck", version: "0.2.0", managed: false },
  others: [],
  projects: [{ name: "fund", path: fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-fund-"))),
               workflows: { spec: "spec-phase" }, repo: "o/r" }],
};
// What GET /api/task/1 adds for the task page, and one changed file with both of its sides.
const detail = {
  ...task, report: "# Found\n\nThe login fails.", answers: [], tickets: [], tests: null, review: { verdict: "REVISE", round: 1, summary: "One gap." },
  findings: [{ severity: "warning", file: "src/login.ts", line: 2, claim: "Wrong provider", why_it_matters: "Breaks", fix: null }],
};
const change = { status: "M", path: "src/login.ts", old_path: null, added: 1, removed: 1 };
const added = { status: "A", path: "src/new.ts", old_path: null, added: 1, removed: 0 };
const deleted = { status: "D", path: "src/gone.ts", old_path: null, added: 0, removed: 1 };
const worktree = { login: "one\nnew two\n" }; // what the fake deck reads from the worktree; a session edits it
// A board, as GET /api/boards and GET /api/board return it: one issue card in Backlog.
const boardList = { boards: [{ key: "o/3", id: "PVT_1", owner: "o", number: 3, title: "Fund", url: "https://github.com/orgs/o/projects/3",
                               closed: false, repos: ["o/r"] }], problems: [] };
const cardRow = {
  item: "PVTI_1", type: "ISSUE", issue_id: "I_1", number: 7, repo: "o/r", project: "fund", title: "Fix the login", state: "OPEN",
  status: "Backlog", status_id: "s1", priority: null, priority_id: null, size: null, iteration: null, assignees: [], labels: ["kind:implementation"],
  milestone: null, parent: null, sub: { total: 0, completed: 0 }, prs: [], updated: "2026-11-22T00:00:00Z", trusted: true,
  url: "https://github.com/o/r/issues/7", body: "Why", board: "o/3", task: null, actions: ["research", "dev", "move", "priority"],
};
const boardAnswer = {
  project: boardList.boards[0], items: [cardRow], synced: 1, stale: false, error: "", viewer: "me",
  fields: { status: { id: "F", name: "Status", options: [{ id: "s1", name: "Backlog" }, { id: "s2", name: "Ready" }] },
            priority: null, size: null, iteration: null, workflows: [] },
};

// A stand-in for the deck's JSON interface that records every call. /api/shutdown answers, then
// closes the fake as the deck would, so nothing listens on its port afterwards. GET /api/events is
// kept apart, in `streams`: it stays open, and `push` sends an event down every open one.
function fakeDeck() {
  const calls = [];
  // The deck's GitHub sign-in: POST /api/signin gives a code to enter; a test signs it in as GitHub would.
  const signin = { signed_in: false, expires: null, refresh_expires: null, pending: null, error: "" };
  const access = { signed_in: true, expired: false, error: "", install: "https://github.com/apps/acme-finkydeck/installations/new",
                   projects: [{ project: "fund", repo: "o/r", owner: "o", account: "Organization", problem: "not_selected",
                                url: "https://github.com/organizations/o/settings/installations/42" }] };
  const moves = { open: 0, most: 0 };
  const streams = [];
  const open = new Set();
  const server = http.createServer((req, res) => {
    if (req.url === "/api/events") {
      streams.push({ auth: req.headers.authorization, host: req.headers.host });
      res.writeHead(200, { "Content-Type": "text/event-stream; charset=utf-8", "Cache-Control": "no-store" });
      res.write(": connected\n\n");
      open.add(res);
      res.on("close", () => open.delete(res));
      return;
    }
    let sent = "";
    req.on("data", (chunk) => { sent += chunk; });
    req.on("end", () => {
      calls.push({ method: req.method, url: req.url, auth: req.headers.authorization, host: req.headers.host, body: sent ? JSON.parse(sent) : undefined });
      const routes = {
        "GET /api/state": state,
        "GET /api/task/1": detail,
        "GET /api/task/1/changes": { base: "0123456789abcdef", files: [change, added, deleted], tests: null },
        "GET /api/task/1/file?side=base&path=src%2Flogin.ts": { text: "one\nold two\n", missing: false },
        "GET /api/task/1/file?side=work&path=src%2Flogin.ts": { text: worktree.login, missing: false },
        "GET /api/task/1/file?side=work&path=src%2Fnew.ts": { text: "fresh\n", missing: false },
        "GET /api/task/1/file?side=base&path=src%2Fgone.ts": { text: "old\n", missing: false },
        "GET /api/task/1/log": { text: `output of ${detail.session_id}` },
        "POST /api/pause": { paused: true },
        "POST /api/task/1/revise": { ...task, state: "queued" },
        "POST /api/config/reload": { applied: [{ scope: "deck", key: "max_parallel" }], restart: [] },
        "POST /api/shutdown": { stopping: true, pid: 4242, managed: false },
        "POST /api/task": { ...task, id: 2, state: "queued", title: "Queued from VS Code" },
        "GET /api/boards": boardList,
        "GET /api/board?owner=o&number=3": boardAnswer,
        "GET /api/signin": signin,
        "GET /api/signin/access": access,
      };
      if (req.method === "POST" && req.url === "/api/signin") {
        signin.pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: Date.now() / 1000 + 900 };
        routes["POST /api/signin"] = signin;
      }
      let body = routes[`${req.method} ${req.url}`];
      let status = body ? 200 : 404;
      if (req.method === "POST" && req.url === "/api/board/move") {
        // A slow deck that answers with the card where it was sent; `moves` counts the writes open at once.
        const { status_id: id, from } = JSON.parse(sent);
        const name = (boardAnswer.fields.status.options.find((o) => o.id === id) || { name: null }).name;
        moves.open += 1;
        moves.most = Math.max(moves.most, moves.open);
        setTimeout(() => {
          moves.open -= 1;
          res.writeHead(200, { "Content-Type": "application/json", Connection: "close" });
          res.end(JSON.stringify({ row: { ...cardRow, status_id: id, status: name }, from }));
        }, 150);
        return;
      }
      if (req.url === "/api/task" && JSON.parse(sent).title === "Taken") {
        [status, body] = [409, { error: "Task #1 is already working issue #7" }];  // as tasks.add refuses
      }
      res.writeHead(status, { "Content-Type": "application/json", Connection: "close" });
      res.end(JSON.stringify(body || { error: "not here" }));
      if (req.url === "/api/shutdown") {
        server.close();
        server.closeAllConnections();
      }
    });
  });
  return new Promise((resolve) => server.listen(0, "127.0.0.1", () => {
    const { port } = /** @type {import("node:net").AddressInfo} */ (server.address());
    resolve({
      calls, streams, open, moves, signin, url: `http://127.0.0.1:${port}`,
      push: (topic, rev) => { for (const res of open) res.write(`event: ${topic}\ndata: {"rev": ${rev}}\n\n`); },
      drop: () => { for (const res of open) res.destroy(); },
      close: () => { for (const res of open) res.destroy(); server.close(); },
    });
  }));
}

async function until(check, what) {
  for (let i = 0; i < 50; i++) {
    const found = check();
    if (found) return found;
    await new Promise((r) => setTimeout(r, 100));
  }
  assert.fail(`Timed out waiting for ${what}`);
}

describe("FinkyDeck extension", () => {
  let deck;

  before(async () => {
    deck = await fakeDeck();
    await vscode.extensions.getExtension(ID).activate();
    await vscode.workspace.getConfiguration("finkydeck").update("url", deck.url, vscode.ConfigurationTarget.Global);
  });

  after(() => deck && deck.close());

  it("registers every command package.json contributes", async () => {
    const contributed = vscode.extensions.getExtension(ID).packageJSON.contributes.commands.map((c) => c.command);
    const registered = new Set(await vscode.commands.getCommands(true));
    for (const command of contributed) assert.ok(registered.has(command), command);
    // The browser dashboard is gone, and with it every way into it.
    for (const command of ["finkydeck.openDashboard", "finkydeck.openInBrowser"]) assert.ok(!registered.has(command), command);
  });

  it("reads the deck's state signed in with the token from SecretStorage, never a file", async () => {
    await until(() => deck.calls.some((c) => c.url === "/api/state"), "GET /api/state");
    for (const call of deck.calls) assert.equal(call.auth, BEARER);
  });

  it("sends the owner's note, allows an empty note and cancels without posting", async () => {
    const original = vscode.window.showInputBox;
    const before = deck.calls.length;
    try {
      for (const note of ["Cover the empty file.", "", undefined]) {
        vscode.window.showInputBox = async () => note;
        await vscode.commands.executeCommand("finkydeck.revise", { id: 1 });
      }
    } finally {
      vscode.window.showInputBox = original;
    }
    const sent = deck.calls.slice(before).filter((c) => c.url === "/api/task/1/revise");
    assert.deepEqual(sent.map((c) => [c.method, c.body]), [["POST", { note: "Cover the empty file." }], ["POST", { note: "" }]]);
  });

  const pages = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs)
    .filter((t) => t.input instanceof vscode.TabInputWebview && t.input.viewType.endsWith("finkydeck.task"));

  it("hears the deck's events, reads its state again, and turns to polling while the stream is down", async () => {
    const { link } = vscode.extensions.getExtension(ID).exports;
    await until(() => link() === "live" && deck.open.size === 1, "a live event stream");
    assert.equal(deck.streams[0].auth, BEARER);
    const reads = () => deck.calls.filter((c) => c.url === "/api/state").length;
    const before = reads();
    deck.push("tasks", 1);
    deck.push("limits", 1); // the fake deck streams two events
    await until(() => reads() > before, "GET /api/state after the events");
    deck.drop(); // the deck went away
    await until(() => link() === "polling", "polling");
    await until(() => link() === "live" && deck.open.size === 1, "the stream again, after a backoff");
    assert.ok(deck.streams.length >= 2);
  });

  it("opens a task as one page, brought forward when it is opened again", async () => {
    await vscode.commands.executeCommand("finkydeck.openTask", task);
    await vscode.commands.executeCommand("finkydeck.openTask", { ...task, title: "Again" });
    await until(() => pages().length === 1, "one task page");
    assert.equal(pages()[0].label, "#1 Fix the login");
    await until(() => deck.calls.some((c) => c.method === "GET" && c.url === "/api/task/1"), "GET /api/task/1");
  });

  it("opens a change from the page as a diff whose two sides both come from the deck", async () => {
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    await pageMessage(1, { command: "ready" });
    await pageMessage(1, { command: "openChange", path: "src/login.ts" });  // not read yet: refused
    assert.ok(!vscode.window.tabGroups.all.flatMap((g) => g.tabs).some((t) => t.input instanceof vscode.TabInputTextDiff));
    await pageMessage(1, { command: "changes" });
    await pageMessage(1, { command: "openChange", path: "src/login.ts" });
    const diff = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).map((t) => t.input).find((i) => i instanceof vscode.TabInputTextDiff);
    await until(() => Boolean(diff()), "the diff editor");
    const { original, modified } = /** @type {vscode.TabInputTextDiff} */ (diff());
    assert.deepEqual([original.toString(), modified.toString()],
                     ["finkydeck-file:/1/base/src/login.ts", "finkydeck-file:/1/work/src/login.ts"]);
    assert.equal((await vscode.workspace.openTextDocument(original)).getText(), "one\nold two\n");
    assert.equal((await vscode.workspace.openTextDocument(modified)).getText(), "one\nnew two\n");
    const files = deck.calls.filter((c) => c.url.startsWith("/api/task/1/file"));
    assert.ok(files.length >= 2 && files.every((c) => c.auth === BEARER));
  });

  it("diffs an added or deleted file against an empty side the deck is not asked for", async () => {
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    const before = deck.calls.length;
    const diffs = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs).map((t) => t.input)
      .filter((i) => i instanceof vscode.TabInputTextDiff).map((i) => /** @type {vscode.TabInputTextDiff} */ (i));
    const opened = async (path) => {
      await pageMessage(1, { command: "openChange", path });
      await until(() => diffs().some((d) => d.modified.path.endsWith(path)), `the diff of ${path}`);
      const { original, modified } = diffs().find((d) => d.modified.path.endsWith(path));
      return [(await vscode.workspace.openTextDocument(original)).getText(), (await vscode.workspace.openTextDocument(modified)).getText(),
              original.path, modified.path];
    };
    assert.deepEqual(await opened("src/new.ts"), ["", "fresh\n", "/1/empty/src/new.ts", "/1/work/src/new.ts"]);
    assert.deepEqual(await opened("src/gone.ts"), ["old\n", "", "/1/base/src/gone.ts", "/1/empty/src/gone.ts"]);
    const asked = deck.calls.slice(before).filter((c) => c.url.startsWith("/api/task/1/file")).map((c) => c.url);
    assert.deepEqual(asked.sort(), ["/api/task/1/file?side=base&path=src%2Fgone.ts", "/api/task/1/file?side=work&path=src%2Fnew.ts"]);
  });

  it("reads an open diff again on either refresh, since a session edits files without the task moving", async () => {
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    const work = vscode.Uri.from({ scheme: "finkydeck-file", path: "/1/work/src/login.ts" });
    const doc = await vscode.workspace.openTextDocument(work);
    assert.equal(doc.getText(), "one\nnew two\n");
    worktree.login = "one\nnewer two\n";
    await pageMessage(1, { command: "changes", fresh: true });  // Reload in the page's Changes tab
    await until(() => doc.getText() === "one\nnewer two\n", "the page's Reload to read the diff again");
    worktree.login = "one\nnewest two\n";
    await pageMessage(1, { command: "refresh" });  // Refresh in the page's head
    await until(() => doc.getText() === "one\nnewest two\n", "the page's Refresh to read the diff again");
    worktree.login = "one\nnew two\n";
  });

  it("opens a finding's file:line in the worktree's copy, read through the deck", async () => {
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    await pageMessage(1, { command: "openFinding", index: 0 });
    await until(() => vscode.window.activeTextEditor?.document.uri.scheme === "finkydeck-file", "the finding's file");
    const editor = vscode.window.activeTextEditor;
    assert.equal(editor.document.uri.path, "/1/work/src/login.ts");
    assert.equal(editor.selection.active.line, 1);
  });

  it("refuses a file outside the worktree without asking the deck, and acts only as the task allows", async () => {
    const before = deck.calls.length;
    await assert.rejects(Promise.resolve(vscode.workspace.openTextDocument(
      vscode.Uri.from({ scheme: "finkydeck-file", path: "/1/work/../../etc/passwd" }))));
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    await pageMessage(1, { command: "act", action: "merge" });  // the deck allows only reject on this task
    await pageMessage(1, { command: "openFinding", index: 7 });
    assert.deepEqual(deck.calls.slice(before).filter((c) => c.url !== "/api/state"), []);
  });

  it("copies the report and reads the session output on request", async () => {
    const { pageMessage } = vscode.extensions.getExtension(ID).exports;
    await pageMessage(1, { command: "copyReport" });
    assert.equal(await vscode.env.clipboard.readText(), detail.report);
    const logs = () => deck.calls.filter((c) => c.method === "GET" && c.url === "/api/task/1/log").length;
    await pageMessage(1, { command: "log" });
    assert.equal(logs(), 1);
    await pageMessage(1, { command: "log" });  // the same session: shown from what was read
    assert.equal(logs(), 1);
    // A failing test or a Codex revision starts a new session on the task: its output is read afresh.
    const was = { session_id: detail.session_id, updated: detail.updated };
    Object.assign(detail, { session_id: "a1b2c3d4", updated: 2 });
    try {
      await pageMessage(1, { command: "refresh" });
      await pageMessage(1, { command: "log" });
      assert.equal(logs(), 2);
    } finally {
      Object.assign(detail, was);
      await pageMessage(1, { command: "refresh" });
    }
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
  });

  it("pauses the queue through the deck", async () => {
    await vscode.commands.executeCommand("finkydeck.pause");
    assert.ok(deck.calls.some((c) => c.method === "POST" && c.url === "/api/pause"));
  });

  it("attaches a sound session in a terminal and refuses anything else", async () => {
    const before = vscode.window.terminals.length;
    await vscode.commands.executeCommand("finkydeck.attach", { ...task, id: 2, session_id: "x; rm -rf ~" });
    assert.equal(vscode.window.terminals.length, before);
    await vscode.commands.executeCommand("finkydeck.attach", task);
    await until(() => vscode.window.terminals.some((t) => t.name === "Deck #1"), "the Deck #1 terminal");
  });

  it("attaches to the session the deck says the task runs in now, closing an earlier round's terminal", async () => {
    const terminals = () => vscode.window.terminals.filter((t) => t.name === "Deck #1");
    const earlier = task.session_id;
    try {
      await vscode.commands.executeCommand("finkydeck.attach", task);
      const first = await until(() => terminals()[0], "the Deck #1 terminal");
      await vscode.commands.executeCommand("finkydeck.attach", task);  // the same session: the same terminal
      assert.deepEqual(terminals(), [first]);
      task.session_id = "6ad1a447";  // a new round, in a new session
      // A notice from the earlier round still names its session: the deck's answer wins.
      await vscode.commands.executeCommand("finkydeck.attach", { ...task, session_id: earlier });
      const second = await until(() => terminals().find((t) => t !== first), "a new Deck #1 terminal");
      await until(() => !vscode.window.terminals.includes(first), "the earlier terminal closed");
      await vscode.commands.executeCommand("finkydeck.attach", { ...task, session_id: earlier });  // stale again: kept
      assert.deepEqual(terminals(), [second]);
      const tasks = state.tasks;
      state.tasks = /** @type {any} */ (null);  // a deck that can't be read: nothing to check the notice against
      try {
        await vscode.commands.executeCommand("finkydeck.attach", { ...task, session_id: earlier });
      } finally {
        state.tasks = tasks;
      }
      assert.deepEqual(terminals(), [second]);
      task.attachable = false;  // the task moved on: nothing to attach to, and the terminal stays
      await vscode.commands.executeCommand("finkydeck.attach", { ...task, attachable: true });
      assert.deepEqual(terminals(), [second]);
      // A notice from another deck home, for its own task #1 with its worktree elsewhere: not this task.
      for (const t of terminals()) t.dispose();
      await until(() => !terminals().length, "the Deck #1 terminals closed");
      task.attachable = true;
      await vscode.commands.executeCommand("finkydeck.attach", { ...task, session_id: earlier, worktree: "/elsewhere/deck-1" });
      assert.deepEqual(terminals(), []);
      // Asked in another deck home, even with this task's number and worktree: not this task either.
      await vscode.commands.executeCommand("finkydeck.attach", { ...task, home: "/another/deck-home" });
      assert.deepEqual(terminals(), []);
    } finally {
      Object.assign(task, { session_id: earlier, attachable: true });
      await vscode.commands.executeCommand("finkydeck.refresh");
    }
  });

  it("queues a task through POST /api/task once the form checks out, and passes on the deck's refusal", async () => {
    const { queueTask } = vscode.extensions.getExtension(ID).exports;
    const form = { project: "fund", kind: "dev", title: " Queued from VS Code ", prompt: "Do it", issue: "" };
    const created = await queueTask(form);
    assert.equal(created.id, 2);
    const posted = deck.calls.filter((c) => c.method === "POST" && c.url === "/api/task");
    assert.deepEqual(posted.map((c) => [c.body, c.auth]),
                     [[{ project: "fund", kind: "dev", title: "Queued from VS Code", prompt: "Do it" }, BEARER]]);
    await assert.rejects(queueTask({ ...form, kind: "decision" }), (/** @type {any} */ error) => Boolean(error.fields && error.fields.kind));
    await assert.rejects(queueTask({ ...form, title: "Taken" }), /already working issue #7/);
    assert.equal(deck.calls.filter((c) => c.url === "/api/task").length, 2);  // the invalid form was never sent
  });

  it("opens the New task form as one webview, from the palette and from a selection", async () => {
    await until(() => deck.calls.some((c) => c.url === "/api/state"), "GET /api/state");
    await vscode.commands.executeCommand("finkydeck.refresh");
    const forms = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs)
      .filter((t) => t.input instanceof vscode.TabInputWebview && t.input.viewType.endsWith("finkydeck.newTask"));
    await vscode.commands.executeCommand("finkydeck.newTask");
    await until(() => forms().length === 1, "the New task form");
    const file = path.join(state.projects[0].path, "login.ts");
    fs.writeFileSync(file, "one\ntwo\nthree\n");
    const editor = await vscode.window.showTextDocument(vscode.Uri.file(file));
    editor.selection = new vscode.Selection(1, 0, 2, 5);
    await vscode.commands.executeCommand("finkydeck.newTaskFromSelection");
    await until(() => forms().length === 1 && forms()[0].isActive, "the form brought forward");
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
  });

  it("draws the sidebar as one webview, and acts only on what its messages may ask", async () => {
    const { sidebarMessage, sidebarResolved } = vscode.extensions.getExtension(ID).exports;
    await vscode.commands.executeCommand("finkydeck.home.focus");
    await until(() => sidebarResolved(), "the sidebar's webview");
    await sidebarMessage({ command: "ready" });
    const before = deck.calls.length;
    await sidebarMessage({ command: "act", id: 1, action: "accept" });  // task #1 allows only reject
    await sidebarMessage({ command: "act", id: 99, action: "reject" });  // no such task
    await sidebarMessage({ command: "eval", code: "x" });
    assert.equal(deck.calls.slice(before).filter((c) => c.method === "POST").length, 0);
    await sidebarMessage({ command: "openTask", id: 1 });
    await until(() => pages().length === 1, "the task page opened from the sidebar");
    await sidebarMessage({ command: "pause" });
    assert.ok(deck.calls.some((c) => c.method === "POST" && c.url === "/api/pause"));
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
  });

  const boards = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs)
    .filter((t) => t.input instanceof vscode.TabInputWebview && t.input.viewType.endsWith("finkydeck.board"));

  it("opens a board as one tab, moves a card through the deck, and reads it again on its event", async () => {
    const { boardMessage } = vscode.extensions.getExtension(ID).exports;
    await vscode.commands.executeCommand("finkydeck.openBoard", "o/3");
    await vscode.commands.executeCommand("finkydeck.openBoard", "o/3");
    await until(() => boards().length === 1, "one board tab");
    await until(() => deck.calls.some((c) => c.url === "/api/board?owner=o&number=3"), "GET /api/board");
    assert.ok(deck.calls.some((c) => c.method === "GET" && c.url === "/api/boards"));
    await boardMessage("o/3", { command: "ready", filter: {} });
    await boardMessage("o/3", { command: "move", item: "PVTI_1", status_id: "s9" });  // not one of the board's columns
    await boardMessage("o/3", { command: "move", item: "PVTI_9", status_id: "s2" });  // not one of its cards
    assert.equal(deck.calls.filter((c) => c.url === "/api/board/move").length, 0);
    await boardMessage("o/3", { command: "move", item: "PVTI_1", status_id: "s2" });
    const moved = deck.calls.filter((c) => c.url === "/api/board/move");
    assert.deepEqual(moved.map((c) => [c.method, c.body]), [["POST", { item: "PVTI_1", status_id: "s2", from: "s1" }]]);
    const reads = () => deck.calls.filter((c) => c.url === "/api/board?owner=o&number=3").length;
    const before = reads();
    deck.push("board:o/3", 2);
    await until(() => reads() > before, "the board read again after its event");
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
  });

  it("writes quick moves of one card one after another, each from where the last one left it", async () => {
    const { boardMessage } = vscode.extensions.getExtension(ID).exports;
    await vscode.commands.executeCommand("finkydeck.openBoard", "o/3");
    await until(() => boards().length === 1, "one board tab");
    await boardMessage("o/3", { command: "ready", filter: {} });
    await until(() => deck.calls.some((c) => c.url === "/api/board?owner=o&number=3"), "GET /api/board");
    const before = deck.calls.filter((c) => c.url === "/api/board/move").length;
    await Promise.all([boardMessage("o/3", { command: "move", item: "PVTI_1", status_id: "s2" }),
                       boardMessage("o/3", { command: "move", item: "PVTI_1", status_id: "s1" })]);
    const moved = deck.calls.filter((c) => c.url === "/api/board/move").slice(before).map((c) => c.body);
    assert.deepEqual(moved, [{ item: "PVTI_1", status_id: "s2", from: "s1" }, { item: "PVTI_1", status_id: "s1", from: "s2" }]);
    assert.equal(deck.moves.most, 1);
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
  });

  it("signs the deck in to GitHub: shows the code, waits for the deck, then shows what keeps the App from a project", async () => {
    const { githubRows, sidebarMessage } = vscode.extensions.getExtension(ID).exports;
    await until(() => deck.calls.some((c) => c.method === "GET" && c.url === "/api/signin"), "GET /api/signin");
    assert.equal(githubRows()[0].action, "githubSignIn");
    const original = { ask: vscode.window.showInformationMessage, open: vscode.env.openExternal,
                       clipboard: Object.getOwnPropertyDescriptor(vscode.env, "clipboard") };
    const asked = [];
    const opened = [];
    const copied = [];
    // Stand-ins that take the prompt's offer, and keep the page and the code in place of a browser and the clipboard.
    // @ts-ignore
    vscode.window.showInformationMessage = async (message, options, ...choices) => { asked.push([message, options.detail]); return choices[0]; };
    // @ts-ignore
    vscode.env.openExternal = async (uri) => { opened.push(uri.toString(true)); return true; };
    Object.defineProperty(vscode.env, "clipboard", { configurable: true, get: () => ({ writeText: async (text) => { copied.push(text); } }) });
    try {
      await sidebarMessage({ command: "githubSignIn" });
    } finally {
      vscode.window.showInformationMessage = original.ask;
      // @ts-ignore
      vscode.env.openExternal = original.open;
      Object.defineProperty(vscode.env, "clipboard", /** @type {PropertyDescriptor} */ (original.clipboard));
    }
    assert.ok(deck.calls.some((c) => c.method === "POST" && c.url === "/api/signin"));
    assert.match(asked[0][0], /Enter WDJB-MJHT on GitHub/);
    assert.match(asked[0][1], /https:\/\/github\.com\/login\/device/);
    // GitHub's page opened, with the code to enter on it copied, while the deck still waits for it.
    assert.deepEqual([opened, copied, deck.signin.signed_in], [["https://github.com/login/device"], ["WDJB-MJHT"], false]);
    assert.deepEqual(githubRows().map((r) => [r.code, r.url]), [["WDJB-MJHT", "https://github.com/login/device"]]);
    Object.assign(deck.signin, { signed_in: true, pending: null, expires: Date.now() / 1000 + 3600 });  // the code was entered
    deck.push("signin", 1);
    await until(() => deck.calls.some((c) => c.url === "/api/signin/access"), "GET /api/signin/access");
    await until(() => githubRows().some((r) => r.problem === "not_selected"), "the row for a repository the App cannot see");
    const [row] = githubRows();
    assert.equal(row.url, "https://github.com/organizations/o/settings/installations/42");
    assert.match(row.detail, /Fix: add o\/r to the installation's repositories/);
    await sidebarMessage({ command: "githubOpen", id: "github-not_installed-fund" });  // not a row it shows: nothing opens
    for (const call of deck.calls) assert.equal(call.auth, BEARER);
  });

  it("checks the setup with the deck's own doctor, run by the Python 3.11+ it finds", async () => {
    // A development host carries no deck, so this runs the checkout's, in the test's home, which has no config.toml.
    /** @type {any} */
    const setup = await vscode.commands.executeCommand("finkydeck.doctor");
    assert.ok(setup && setup.report, JSON.stringify(setup));
    const { report } = setup;
    assert.equal(report.home, process.env.FINKYDECK_HOME);
    assert.equal(report.version, vscode.extensions.getExtension(ID).packageJSON.version);
    const byId = Object.fromEntries(report.checks.map((c) => [c.id, c]));
    assert.equal(byId.python.ok, true);
    // Windows's Python installs the py launcher, and no python3.
    assert.deepEqual([byId.config.ok, byId.config.fix], [false, `${process.platform === "win32" ? "py" : "python3"} -m deck init`]);
    assert.ok(!fs.existsSync(path.join(process.env.FINKYDECK_HOME, "config.toml")), "doctor writes nothing");
  });

  it("pairs through `deck pair` with the token on standard input, and leaves no file in the home holding it", async () => {
    const home = process.env.FINKYDECK_HOME;
    const token = process.env.FINKYDECK_TEST_TOKEN;
    const { pairNow } = vscode.extensions.getExtension(ID).exports;
    try {
      assert.deepEqual(await pairNow(), { label: "vscode-default", paired: true });
      const hashFile = path.join(home, "token.hash");
      assert.equal(fs.statSync(hashFile).mode & 0o777, 0o600);
      const [entry] = JSON.parse(fs.readFileSync(hashFile, "utf8")).pairs;
      assert.deepEqual([entry.label, entry.sha256], ["vscode-default", undefined]);
      const { n, r, p, salt, hash } = entry.scrypt;
      const crypto = require("node:crypto");
      assert.equal(crypto.scryptSync(token, Buffer.from(salt, "hex"), 32, { N: n, r, p }).toString("hex"), hash);
      const files = (dir) => fs.readdirSync(dir, { withFileTypes: true })
        .flatMap((e) => e.isDirectory() ? files(path.join(dir, e.name)) : [path.join(dir, e.name)]);
      for (const file of files(home)) assert.ok(!fs.readFileSync(file, "utf8").includes(token), file);
      // Paired already: a second call pairs nothing again, and the file is left as it was.
      const before = fs.statSync(hashFile).mtimeMs;
      await pairNow();
      assert.equal(fs.statSync(hashFile).mtimeMs, before);
    } finally {
      for (const name of ["token.hash", "config.lock"]) fs.rmSync(path.join(home, name), { force: true });
    }
  });

  it("opens Settings as one tab, saves a change through `deck config set` and has the deck reload it", async () => {
    const { settingsMessage, settingsHeld } = vscode.extensions.getExtension(ID).exports;
    const tabs = () => vscode.window.tabGroups.all.flatMap((g) => g.tabs)
      .filter((t) => t.input instanceof vscode.TabInputWebview && t.input.viewType.endsWith("finkydeck.settings"));
    await vscode.commands.executeCommand("finkydeck.openSettings");
    await until(() => tabs().length === 1, "the Settings tab");
    await vscode.commands.executeCommand("finkydeck.openSettings");
    await until(() => tabs().length === 1 && tabs()[0].isActive, "the Settings tab brought forward");
    // What the webview sends once drawn: the host reads config.toml with the checkout's deck, in the test's home.
    await settingsMessage({ command: "ready" });
    const held = settingsHeld();
    assert.ok(held && Array.isArray(held.schema) && held.schema.some((s) => s.key === "max_parallel"), JSON.stringify(held));
    assert.equal(held.path, path.join(process.env.FINKYDECK_HOME, "config.toml"));
    const reloads = () => deck.calls.filter((c) => c.method === "POST" && c.url === "/api/config/reload").length;
    const before = reloads();
    await settingsMessage({ command: "set", scope: "deck", key: "max_parallel", value: 5 });
    assert.equal(settingsHeld().values.deck.max_parallel, 5);
    assert.equal(reloads(), before + 1);
    assert.match(fs.readFileSync(path.join(process.env.FINKYDECK_HOME, "config.toml"), "utf8"), /\nmax_parallel = 5 /);
    // A value the schema refuses writes nothing and loads nothing; a key outside it is never sent.
    await settingsMessage({ command: "set", scope: "deck", key: "max_parallel", value: 99 });
    await settingsMessage({ command: "set", scope: "deck", key: "not_a_setting", value: 1 });
    // The port asks first; the test VS Code refuses to show a modal, so nothing is written.
    await assert.rejects(settingsMessage({ command: "set", scope: "deck", key: "port", value: 8790 }), /dialog/);
    assert.equal(settingsHeld().values.deck.max_parallel, 5);
    assert.equal(settingsHeld().values.deck.port, undefined);
    assert.equal(reloads(), before + 1);
    await vscode.commands.executeCommand("workbench.action.closeAllEditors");
    for (const name of ["config.toml", "config.toml.bak", "config.lock"]) fs.rmSync(path.join(process.env.FINKYDECK_HOME, name), { force: true });
  });

  it("does nothing on Start while the deck answers", async () => {
    const before = deck.calls.length;
    await vscode.commands.executeCommand("finkydeck.start");
    const made = deck.calls.slice(before).map((c) => `${c.method} ${c.url}`);
    assert.ok(made.length && made.every((c) => c === "GET /api/state"), made.join(", "));  // the probe and the refresh after
  });

  it("stops the deck through /api/shutdown and waits until its port is free", async () => {
    const stopping = await fakeDeck();
    const settings = vscode.workspace.getConfiguration("finkydeck");
    await settings.update("url", stopping.url, vscode.ConfigurationTarget.Global);
    try {
      await vscode.commands.executeCommand("finkydeck.stop");
      const asked = stopping.calls.filter((c) => c.url === "/api/shutdown");
      assert.deepEqual(asked.map((c) => [c.method, c.body, c.auth]), [["POST", {}, BEARER]]);
      await assert.rejects(fetch(`${stopping.url}/api/state`));  // nothing listens there now
    } finally {
      await settings.update("url", deck.url, vscode.ConfigurationTarget.Global);
    }
  });

  it("sends nothing, and no token, to a URL that is not a loopback one, says so once, and starts nothing", async () => {
    const settings = vscode.workspace.getConfiguration("finkydeck");
    // A fake deck of its own, which nothing has called: whatever it records came from the refused URL.
    // 127.1 is a short form the URL parser turns into 127.0.0.1, so a request would reach it and be
    // recorded; the extension must refuse it as written.
    const other = await fakeDeck();
    const elsewhere = other.url.replace("127.0.0.1", "127.1");
    const refused = "finkydeck.url must be http://127.0.0.1, http://[::1] or http://localhost with a port";
    const original = vscode.window.showErrorMessage;
    /** @type {string[]} */
    const errors = [];
    vscode.window.showErrorMessage = /** @type {any} */ (async (/** @type {string} */ message) => { errors.push(message); return undefined; });
    let calls = deck.calls.length;
    try {
      await settings.update("url", elsewhere, vscode.ConfigurationTarget.Global);
      await vscode.commands.executeCommand("finkydeck.refresh");
      await vscode.commands.executeCommand("finkydeck.pause");
      await vscode.commands.executeCommand("finkydeck.refresh");
      assert.equal(errors.filter((e) => e.startsWith(refused)).length, 1, errors.join("\n"));
      await vscode.commands.executeCommand("finkydeck.start");
      assert.equal(errors.filter((e) => e.startsWith(refused)).length, 2, errors.join("\n"));  // Start says it again
      await new Promise((resolve) => setTimeout(resolve, 1500));  // the event stream's first reconnect
      assert.deepEqual(other.calls, []);
      assert.deepEqual(other.streams, []);
    } finally {
      vscode.window.showErrorMessage = original;
      calls = deck.calls.length;
      await settings.update("url", deck.url, vscode.ConfigurationTarget.Global);
      other.close();
    }
    await until(() => deck.calls.length > calls, "a call once the URL is a loopback one again");
    for (const call of deck.calls.slice(calls)) assert.equal(call.auth, BEARER);
  });

  it("sends a localhost URL's calls to 127.0.0.1, with the Host header the deck answers", async () => {
    const settings = vscode.workspace.getConfiguration("finkydeck");
    const host = new URL(deck.url).host;  // 127.0.0.1:<port>
    const calls = deck.calls.length;
    const streams = deck.streams.length;
    try {
      await settings.update("url", deck.url.replace("127.0.0.1", "localhost"), vscode.ConfigurationTarget.Global);
      await vscode.commands.executeCommand("finkydeck.refresh");
      await until(() => deck.streams.length > streams, "the event stream again, for the new URL");
    } finally {
      await settings.update("url", deck.url, vscode.ConfigurationTarget.Global);
    }
    assert.ok(deck.calls.length > calls);
    for (const call of [...deck.calls.slice(calls), ...deck.streams.slice(streams)]) {
      assert.equal(call.host, host);
      assert.equal(call.auth, BEARER);
    }
  });
});
