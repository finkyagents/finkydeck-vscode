// npm test: the browser harness's stand-in for the extension host, run in node with just enough of a
// page around it: model.js and harness.js load as the harness pages load them, and each test sends the
// messages a view would send.
"use strict";

const test = require("node:test");
const { execFileSync } = require("node:child_process");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const root = path.join(__dirname, "..");
const harnessDir = path.join(__dirname, "harness");

function element() {
  return { className: "", dataset: {}, textContent: "", isConnected: false, classList: { add() {} },
           setAttribute() {}, append() {}, remove() {}, addEventListener() {} };
}

// One harness page: `view` as its script's data-view, `search` as its query, `files` as what fetch() finds.
function page(/** @type {string} */ view, search = "", /** @type {Record<string, any>} */ files = {}) {
  /** @type {any[]} */
  const toView = [];
  const document = { documentElement: element(), currentScript: { dataset: { view } }, body: element(),
                     querySelectorAll: () => [], createElement: element };
  /** @type {any} */
  const context = vm.createContext({
    document, location: { search }, URLSearchParams, console,
    setTimeout: (/** @type {() => void} */ run) => setImmediate(run),
    fetch: async (/** @type {string} */ url) => ({ json: async () => structuredClone(files[url]) }),
  });
  context.window = context;
  context.postMessage = (/** @type {any} */ message) => toView.push(message);
  for (const file of [path.join(harnessDir, "shim.js"), path.join(root, "model.js"), path.join(__dirname, "fixtures", "big-board.js"), path.join(harnessDir, "harness.js")]) {
    vm.runInContext(fs.readFileSync(file, "utf8"), context, { filename: file });
  }
  const api = context.acquireVsCodeApi();
  return { toView, harness: context.harness, send: (/** @type {any} */ message) => api.postMessage(message) };
}

// The cards in a posted board's columns: the message names each by its item.
const cardsIn = (/** @type {any} */ view) => view.columns.flatMap((/** @type {any} */ c) => c.rows.map((/** @type {string} */ item) => view.cards[item]));

// Waits until `done` holds, or five seconds pass. The harness answers through a chain of timers and
// promises, and a fixed short wait loses that race when the machine is busy.
async function until(/** @type {() => any} */ done) {
  const end = Date.now() + 5000;
  while (!done() && Date.now() < end) await new Promise((resolve) => setTimeout(resolve, 5));
}

test("the harness draws a saved board that has no Status field", async () => {
  const row = { item: "PVTI_9", type: "ISSUE", issue_id: "I_9", number: 9, repo: "acme/app", project: "app", title: "A card",
                state: "OPEN", status: null, status_id: null, priority: null, priority_id: null, size: null, iteration: null,
                assignees: [], labels: [], milestone: null, parent: null, sub: { total: 0, completed: 0 }, prs: [],
                updated: "2026-01-01T00:00:00Z", trusted: true, url: "https://github.com/acme/app/issues/9", body: "",
                task: null, actions: ["move"], flow: null };
  const answer = { items: [row], fields: { status: null, priority: null, size: null, iteration: null, workflows: [] },
                   project: { key: "acme/7", title: "Launch plan" }, viewer: "you" };
  const { toView, send } = page("board", "?data=zz-board.json", { "zz-board.json": answer });
  send({ command: "ready", filter: {} });
  await until(() => toView.some((m) => m.command === "board"));
  const board = toView.find((m) => m.command === "board");
  assert.ok(board, "the board is drawn");
  assert.equal(board.fields.status.length, 0, "the board has no Status columns to offer");
});

test("a board read without its Priority passes on the deck's notice of why", async () => {
  const notice = "The GitHub App's installation on acme lacks the organization's Issue fields permission (read).";
  const answer = { items: [], fields: { status: null, priority: null, size: null, iteration: null, workflows: [] },
                   project: { key: "acme/7", title: "Launch plan" }, viewer: "you", notice };
  const { toView, send } = page("board", "?data=zz-board.json", { "zz-board.json": answer });
  send({ command: "ready", filter: {} });
  await until(() => toView.some((m) => m.command === "board"));
  const board = toView.find((m) => m.command === "board");
  assert.equal(board.notice, notice);
  assert.equal(board.fields.priority.length, 0, "the board offers no Priority to set");
});

test("the harness moves a card to No status and acknowledges the move", async () => {
  const { toView, harness, send } = page("board");
  send({ command: "move", item: "PVTI_1", status_id: null });
  await until(() => harness.notices.length && toView.some((m) => m.command === "moved"));
  assert.ok(toView.some((m) => m.command === "moved" && m.item === "PVTI_1" && !m.error), "the move is acknowledged");
  assert.match(harness.notices.at(-1).text, /^Moved #3 to No status\. Only its Status changed/);
});

test("the harness ends quick moves of a card in one notice, and puts a refused one back", async () => {
  const last = (/** @type {any} */ board) => board.toView.filter((/** @type {any} */ m) => m.command === "board").at(-1)
    .view.columns.find((/** @type {any} */ c) => c.rows.includes("PVTI_14")).name;
  for (const [search, said, column] of [["", /^Moved #29 to In progress\./, "In progress"], ["?move=fail", /^#29 did not move/, "Ready"]]) {
    const board = page("board", String(search));
    board.send({ command: "ready", filter: {} });
    await until(() => board.toView.length);
    assert.equal(last(board), "Ready");
    board.send({ command: "move", item: "PVTI_14", status_id: "PVTSSF_o4" });
    board.send({ command: "move", item: "PVTI_14", status_id: "PVTSSF_o3" });
    await until(() => board.toView.filter((m) => m.command === "moved").length === 2 && board.harness.notices.length);
    assert.match(board.harness.notices.at(-1).text, /** @type {RegExp} */ (said));
    assert.deepEqual([last(board), board.harness.notices.length], [column, search ? 2 : 1]);
  }
});

test("the harness offers no Undo of quick moves that end where the card began", async () => {
  const { toView, harness, send } = page("board");
  send({ command: "ready", filter: {} });
  await until(() => toView.length);
  send({ command: "move", item: "PVTI_14", status_id: "PVTSSF_o4" });
  send({ command: "move", item: "PVTI_14", status_id: "PVTSSF_o2" });
  await until(() => toView.filter((m) => m.command === "moved").length === 2);
  assert.equal(harness.notices.filter((/** @type {any} */ n) => n.buttons.includes("Undo")).length, 0);
});

test("the harness's sidebar checks each message the way the extension does", async () => {
  const { harness, send } = page("sidebar");
  send({ command: "openTask", id: 999 });
  send({ command: "act", id: 41, action: "merge" });
  send({ command: "pickBoard", key: "someone/1" });
  send({ command: "unknown" });
  await until(() => harness.refused === 4);
  assert.deepEqual(Array.from(harness.notices, (/** @type {any} */ n) => n.text), [], "a message the extension refuses runs nothing");
  assert.equal(harness.refused, 4);
  send({ command: "openTask", id: 41 });
  await until(() => harness.notices.length);
  assert.equal(harness.notices.at(-1).text, "Runs openTask for task #41");
});

test("the harness's board has a card whose long repository name sits beside a deck task badge", async () => {
  const { toView, send } = page("board");
  send({ command: "ready", filter: {} });
  await until(() => toView.some((m) => m.command === "board"));
  const board = toView.find((m) => m.command === "board");
  assert.ok(board, "the board is drawn");
  assert.ok(board.project.repos.length > 1, "the board shows each card's repository");
  const rows = cardsIn(board.view);
  const long = rows.find((/** @type {any} */ r) => String(r.repo).split("/")[1].length > 30 && board.badges[r.item]);
  assert.ok(long, "a card with a long repository name has a task badge");
});

test("the harness's rate-limited task is not said to work on its card", async () => {
  const { toView, send } = page("board");
  send({ command: "ready", filter: {} });
  await until(() => toView.some((m) => m.command === "board"));
  const badge = Object.values(toView.find((m) => m.command === "board").badges).find((/** @type {any} */ b) => b.id === 45);
  assert.deepEqual([/** @type {any} */ (badge).label, /** @type {any} */ (badge).tone], ["Rate limited", "idle"]);
});

test("the harness's board has a title too long for its card, on one with no priority", async () => {
  const { toView, send } = page("board");
  send({ command: "ready", filter: {} });
  await until(() => toView.some((m) => m.command === "board"));
  const rows = cardsIn(toView.find((m) => m.command === "board").view);
  assert.ok(rows.some((/** @type {any} */ r) => r.title.length > 150 && !r.priority));
});

test("the harness's board opens the task on a card it began after the board was read, and refuses a second run", async () => {
  const { harness, send } = page("board");
  send({ command: "run", item: "PVTI_7", kind: "dev" });
  send({ command: "openTask", item: "PVTI_7" });
  await until(() => harness.notices.length);
  assert.deepEqual([harness.refused, harness.notices.at(-1).text], [1, "Runs openTask"]);
});

test("the harness's board shows the two cards that need you, and follows a task's flag", async () => {
  const { harness, toView, send } = page("board");
  const last = () => toView.filter((m) => m.command === "board").at(-1)?.view;
  const numbers = () => cardsIn(last()).map((/** @type {any} */ r) => r.number).sort();
  send({ command: "ready", filter: { needs: true } });
  await until(() => last());
  assert.deepEqual([last().needs, Array.from(numbers())], [2, [12, 18]]);
  harness.setTask(39, { needs_you: false });
  await until(() => last().needs !== 2);
  assert.deepEqual([last().needs, Array.from(numbers())], [1, [12]]);
});

test("the harness's board of 2,000 cards opens, searches and changes its grouping", async () => {
  const { toView, send } = page("board", "?cards=2000");
  const views = () => toView.filter((m) => m.command === "board").map((m) => m.view);
  send({ command: "ready", filter: {} });
  send({ command: "filter", filter: { q: "(1500)" } });
  send({ command: "filter", filter: { q: "", group: "epic" } });
  await until(() => views().length === 3);
  const [all, found, grouped] = views();
  assert.deepEqual([all.shown, all.lanes, found.shown, cardsIn(found)[0].number], [2000, null, 1, 1500]);
  assert.ok(grouped.lanes.length > 50 && grouped.folded, "it has many bands, and epics that are finished");
  assert.ok(all.needs, "some of its tasks need you");
});

test("the board timings give the size of the message the harness's board is sent", async () => {
  const printed = execFileSync(process.execPath, [path.join(__dirname, "board-timings.js"), "200"], { encoding: "utf8" });
  for (const [name, filter] of [["Status", {}], ["Epic", { group: "epic" }]]) {
    const { toView, send } = page("board", "?cards=200");
    send({ command: "ready", filter });
    await until(() => toView.length);
    const row = printed.split("\n").find((line) => line.includes(`'${name}'`)) || "";
    assert.equal(Number(row.split("│").at(-2)), Buffer.byteLength(JSON.stringify(toView[0])), name);
  }
});

test("the harness draws the task page", async () => {
  const { toView, send } = page("task");
  send({ command: "ready" });
  await until(() => toView.some((m) => m.command === "render"));
  const { task } = toView.find((m) => m.command === "render").page;
  assert.ok(task.run_notes.length && task.run_notes.length < task.notes.length, "it has notes on the run, and one that is not");
  assert.ok(task.run_notes.every((/** @type {string} */ note) => task.notes.includes(note)));
});

test("the harness's empty workspace has no usage to read, and takes no task or board it does not show", async () => {
  const { toView, harness, send } = page("sidebar", "?variant=empty");
  send({ command: "openTask", id: 41 });
  send({ command: "pickBoard", key: "acme/7" });
  send({ command: "openBoard", key: "acme/7" });
  send({ command: "ready" });
  await until(() => toView.some((m) => m.command === "state"));
  const { deck, boards } = toView.find((m) => m.command === "state").model;
  assert.equal(harness.refused, 3);
  assert.deepEqual([deck.limits.length, deck.codexHold, deck.hold, deck.waits, boards.length], [0, "", "", "", 0]);
});

test("the harness's sidebar can show tasks of three projects at work and queued, and follows a task's change", async () => {
  const { harness, toView, send } = page("sidebar", "?variant=projects");
  const last = (/** @type {string} */ id) => toView.at(-1).model.sections.find((/** @type {any} */ s) => s.id === id).tasks;
  send({ command: "ready" });
  await until(() => toView.length);
  for (const id of ["working", "queued"]) assert.equal(new Set(last(id).map((/** @type {any} */ t) => t.project)).size, 3, id);
  harness.setTask(43, { state: "queued" });
  await until(() => toView.length > 1);
  assert.equal(last("working").length, 2);
});

test("the harness's sidebar pauses and resumes its queue, and can show a deck that does not answer", async () => {
  for (const variant of ["", "?variant=empty"]) {
    const { toView, send } = page("sidebar", variant);
    const shown = () => toView.filter((m) => m.command === "state").map((m) => m.model.deck.paused);
    for (const command of ["ready", "pause", "resume"]) send({ command });
    await until(() => shown().length === 3);
    assert.deepEqual(shown(), [false, true, false], variant || "the default workspace");
  }
  const hung = page("sidebar", "?variant=unanswering");
  hung.send({ command: "ready" });
  await until(() => hung.toView.length);
  assert.equal(hung.toView[0].model.deck.status, "unanswering");
});
