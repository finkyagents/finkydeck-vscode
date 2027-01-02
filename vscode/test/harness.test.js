// npm test: the browser harness's stand-in for the extension host, run in node (harness-page.js). Each test sends the
// messages a view would send.
"use strict";

const test = require("node:test");
const { execFileSync } = require("node:child_process");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { page } = require("./harness-page");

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

test("a saved board that names no area field has none, whatever the harness was asked to make up", async () => {
  const answer = { items: [], fields: { status: null, priority: null, size: null, iteration: null, workflows: [] },
                   project: { key: "acme/7", title: "Launch plan" }, viewer: "you" };
  for (const search of ["&areas=1", "&cards=2000"]) {
    const { toView, send } = page("board", `?data=zz-board.json${search}`, { "zz-board.json": answer });
    send({ command: "ready", filter: {} });
    await until(() => toView.some((m) => m.command === "board"));
    assert.equal(toView.find((m) => m.command === "board").view.area, false, search);
  }
});

test("the harness has a ticket in each place the Stands filter names, and issue types only when asked for them", async () => {
  const { toView, send } = page("board", "?types=1");
  const last = () => toView.filter((/** @type {any} */ m) => m.command === "board").at(-1).view;
  send({ command: "ready", filter: {} });
  await until(() => toView.length);
  assert.deepEqual(Array.from(last().values.type), ["Bug", "Feature"]);
  for (const stands of Array.from(last().values.stands)) {
    const before = toView.length;
    send({ command: "filter", filter: { stands: [stands] } });
    await until(() => toView.length > before);
    assert.ok(last().shown > 0 && last().shown < last().total, String(stands));
  }
  const plain = page("board");
  plain.send({ command: "ready", filter: {} });
  await until(() => plain.toView.length);
  assert.equal(plain.toView.at(-1).view.values.type.length, 0);
});

test("the harness's Run ready and Keep going say the filter hides a ticket that a move has finished", async () => {
  for (const search of ["?done=Shipped", "?done=Shipped&wait=60000"]) {
    const { toView, harness, send } = page("board", search);
    const views = () => toView.filter((/** @type {any} */ m) => m.command === "board");
    send({ command: "ready", filter: {} });
    await until(() => views().length);
    const first = views()[0];
    const cards = Object.values(first.view.cards);
    const moved = cards.find((/** @type {any} */ c) => c.number === 29);
    const epic = cards.find((/** @type {any} */ c) => c.sub.total && c.number === moved.parent.number && c.repo === moved.repo);
    send({ command: "move", item: moved.item, status_id: first.fields.status.find((/** @type {any} */ o) => o.name === "Shipped").id });
    await until(() => (search.includes("wait") ? views().length > 1 : harness.notices.length));
    send({ command: "filter", filter: { stands: ["ready"] } });
    await until(() => views().at(-1).view.filter.stands.length);
    for (const message of [{ command: "keepGoing", on: true }, { command: "runReady" }]) { // Run ready last: it queues the tickets
      const before = harness.notices.length;
      send({ ...message, item: epic.item });
      await until(() => harness.notices.length > before);
      assert.match(harness.notices[before]?.text || "", /#29 [^\n]*hidden by the filter/, `${search} ${message.command}`);
    }
  }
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

test("the harness offers a fresh card's run after a move to the Status of queued work, as the extension does", async () => {
  // #29 is fresh, #32 guarded, #28 blocked, and #18 has a task; ?queued= names another Status for queued work.
  for (const [search, item, buttons] of [["", "PVTI_14", ["Undo", "Implement"]], ["", "PVTI_15", ["Undo"]], ["", "PVTI_13", ["Undo"]], ["", "PVTI_4", ["Undo"]],
                                         ["?queued=Ready", "PVTI_14", ["Undo"]]]) {
    const { harness, send } = page("board", String(search));
    send({ command: "move", item, status_id: "PVTSSF_o3" });
    await until(() => harness.notices.length);
    assert.deepEqual(Array.from(harness.notices[0].buttons), buttons, `${search} ${item}`);
  }
});

test("the harness takes the Status of queued work from a saved board, and offers no run where it names none", async () => {
  const row = { item: "PVTI_9", type: "ISSUE", number: 9, repo: "acme/app", title: "A card", state: "OPEN", status: "Ready", status_id: "a",
                labels: ["kind:implementation"], blocked_by: [], prs: [], sub: { total: 0, completed: 0 }, task: null, actions: ["dev", "move"],
                flow: { state: "ready", blockers: [], untracked: [], guarded: false } };
  const options = [{ id: "a", name: "Ready" }, { id: "b", name: "Doing" }, { id: "c", name: "In progress" }];
  for (const [queued, status, buttons] of /** @type {const} */ ([["Doing", "b", ["Undo", "Implement"]], ["Doing", "c", ["Undo"]], [undefined, "c", ["Undo"]]])) {
    const answer = { items: [row], fields: { status: { options } }, project: { key: "acme/7", title: "Launch plan" }, viewer: "you", queued_status: queued };
    const { harness, send } = page("board", "?data=zz-board.json&queued=In%20progress", { "zz-board.json": answer });
    send({ command: "move", item: "PVTI_9", status_id: status });
    await until(() => harness.notices.length);
    assert.deepEqual(Array.from(harness.notices[0].buttons), buttons, `${queued} ${status}`);
  }
});

test("the harness's question before a notice's run waits for a choice, and Cancel or Escape queues nothing", async () => {
  for (const [choice, queued] of /** @type {const} */ ([["Implement #29", true], ["Cancel", false], ["Escape", false]])) {
    const { harness, send, body } = page("board");
    send({ command: "move", item: "PVTI_14", status_id: "PVTSSF_o3" });
    await until(() => harness.notices.length);
    const button = (/** @type {string} */ label) => body.children.at(-1).children.find((/** @type {any} */ c) => c.textContent === label);
    button("Implement").on.click();
    await until(() => harness.notices.length === 2);
    for (let turn = 0; turn < 20; turn++) await new Promise((resolve) => setImmediate(resolve));
    assert.equal(harness.notices.length, 2, "nothing is answered for you");
    assert.ok(button("Implement #29").focused, "the keyboard is on the question");
    if (choice === "Escape") body.children.at(-1).on.keydown({ key: "Escape", preventDefault() {} });
    else button(choice).on.click();
    for (let turn = 0; turn < 20; turn++) await new Promise((resolve) => setImmediate(resolve));
    assert.equal(harness.notices.some((/** @type {any} */ n) => n.text.startsWith("Queued deck task")), queued, choice);
  }
});

test("the harness sets a card's area with Undo, puts a refused one back, and keeps one for the board it was made on", async () => {
  const opened = async (/** @type {string} */ search) => {
    const board = page("board", search);
    const last = () => board.toView.filter((m) => m.command === "board").at(-1);
    board.send({ command: "ready", filter: {} });
    await until(last);
    return { ...board, last, area: () => last().view.cards.PVTI_14?.area, set: (/** @type {string | null} */ option) => board.send({ command: "area", item: "PVTI_14", option, from: last().view.cards.PVTI_14.area_id }),
             said: async (/** @type {number} */ n) => { await until(() => board.harness.notices.length >= n); return board.harness.notices.slice(-1)[0]; } };
  };
  const board = await opened("?areas=1");
  assert.equal(board.area(), null);
  const docs = board.last().fields.area.find((/** @type {any} */ o) => o.name === "Docs");
  board.set(docs.id);
  await until(() => board.area() === "Docs");
  const notice = await board.said(1);
  assert.deepEqual([notice.text, Array.from(notice.buttons)], ["Set #29's area to Docs", ["Undo"]]);

  const refused = await opened("?areas=1&area=fail");
  refused.set(docs.id);
  assert.equal((await refused.said(1)).text, "#29's area was not set: GitHub refused the change");
  await until(() => refused.area() === null); // the notice is up a turn before the board that puts the area back
  assert.equal(refused.area(), null);

  const switched = await opened("?areas=1");
  switched.set(docs.id);
  switched.send({ command: "pick", key: "acme/2", id: 1 });
  await until(() => switched.last().key === "acme/2");
  await switched.said(1);
  assert.deepEqual([switched.last().key, switched.last().view.area, switched.area()], ["acme/2", false, undefined]);
  switched.send({ command: "pick", key: "acme/7", id: 2 });
  await until(() => switched.last().key === "acme/7");
  assert.equal(switched.area(), "Docs");
});

test("the harness gives a new issue the area its form sends, and can make the issue without it", async () => {
  for (const [search, name, said] of [["?areas=1", "Docs", /^Created acme\/app#\d+$/], ["?areas=1&area=fail", null, /Its area was not set/]]) {
    const board = page("board", String(search));
    board.send({ command: "ready", filter: {} });
    await until(() => board.toView.length);
    const last = () => board.toView.filter((m) => m.command === "board").at(-1);
    const docs = last().fields.area.find((/** @type {any} */ o) => o.name === "Docs").id;
    board.send({ command: "create", form: { title: "Explain the setup", repo: "acme/app", kind: "dev", area: docs } });
    const made = () => Object.values(last().view.cards).find((/** @type {any} */ r) => r.title === "Explain the setup");
    await until(() => board.harness.notices.length > 1 && made()); // the notice is up a turn before the board with the new card
    assert.equal(made()?.area, name);
    assert.equal(board.harness.notices[0].text, 'Create an issue in acme/app?\n\n"Explain the setup" goes in No status on Launch plan, in the area Docs.');
    assert.match(board.harness.notices[1].text, /** @type {RegExp} */ (said));
  }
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

test("the harness's board has areas on request: a long one, a card without, and one beside a priority, kind, size and blocker", async () => {
  const shown = async (/** @type {string} */ search) => {
    const { toView, send } = page("board", search);
    send({ command: "ready", filter: {} });
    await until(() => toView.some((m) => m.command === "board"));
    const { view } = toView.find((m) => m.command === "board");
    return { area: view.area, rows: cardsIn(view) };
  };
  const { area, rows } = await shown("?areas=1");
  assert.equal(area, true);
  assert.ok(rows.some((/** @type {any} */ r) => r.area && r.area.length > 40) && rows.some((/** @type {any} */ r) => !r.area));
  assert.ok(rows.some((/** @type {any} */ r) => r.area && r.priority && r.kind && r.size && r.flow && r.flow.blockers.length));
  const plain = await shown("");
  assert.deepEqual([plain.area, plain.rows.filter((/** @type {any} */ r) => r.area).length], [false, 0]);
  const large = await shown("?cards=2000");
  assert.deepEqual([large.area, new Set(large.rows.map((/** @type {any} */ r) => r.area)).size], [true, 12]);
});

test("the harness's boards group by area, each card in the option it names, with No area last where a card has none", async () => {
  const grouped = async (/** @type {string} */ search) => {
    const { toView, send } = page("board", search);
    send({ command: "ready", filter: { group: "area" } });
    await until(() => toView.some((m) => m.command === "board"));
    const { view } = toView.find((m) => m.command === "board");
    for (const lane of view.lanes) {
      const cards = lane.columns.flatMap((/** @type {any} */ c) => c.rows.map((/** @type {string} */ item) => view.cards[item].area || "No area"));
      assert.deepEqual(Array.from(new Set(cards)), [lane.area.name]);
    }
    return Array.from(view.lanes, (/** @type {any} */ lane) => lane.area.name);
  };
  assert.deepEqual(await grouped("?areas=1"), ["Engine", "Docs", "Art", "Documentation, tutorials and translated release notes", "No area"]);
  assert.equal((await grouped("?cards=2000")).length, 12);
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

test("the harness keeps collapsed bands for the board they are of, and drops a band the board does not have", async () => {
  const { toView, send } = page("board", "?areas=1");
  const last = () => toView.filter((m) => m.command === "board").at(-1)?.view;
  send({ command: "ready", filter: { group: "area", collapsed: { "acme/7": { area: ["area:", "area:gone"] }, "acme/8": { area: ["area:"] } } } });
  await until(last);
  assert.deepEqual(Array.from(last().lanes, (/** @type {any} */ lane) => lane.collapsed), [false, false, false, false, true]);
  assert.deepEqual(JSON.parse(JSON.stringify(last().filter.collapsed)), { "acme/7": { epic: [], area: ["area:"] }, "acme/8": { epic: [], area: ["area:"] } });
});

test("the board timings give the size of the message the harness's board is sent", async () => {
  const printed = execFileSync(process.execPath, [path.join(__dirname, "board-timings.js"), "200"], { encoding: "utf8" });
  for (const [name, filter] of Object.entries({ Status: {}, Epic: { group: "epic" } })) {
    const { toView, send } = page("board", "?cards=200");
    send({ command: "ready", filter });
    await until(() => toView.length);
    const row = printed.split("\n").find((line) => line.includes(`│ ${name} `)) || "";
    // The harness's time of the last read has as many decimals as it happens to, so the sizes can differ by a few bytes.
    const off = Number(row.split("│").at(-2)) - Buffer.byteLength(JSON.stringify(toView[0]));
    assert.ok(Math.abs(off) < 8, `${name}: ${off}`);
  }
});

test("the board timings leave out a grouping the other model does not have, rather than wait for it", (t) => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "timings-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const older = fs.readFileSync(path.join(__dirname, "../model.js"), "utf8").replace('["status", "epic", "area"]', '["status", "epic"]');
  fs.writeFileSync(path.join(dir, "model.js"), older);
  const printed = execFileSync(process.execPath, [path.join(__dirname, "board-timings.js"), "20", path.join(dir, "model.js")], { encoding: "utf8", timeout: 60000 });
  assert.match(printed, /│ Epic /);
  assert.doesNotMatch(printed, /│ Area/);
  assert.match(printed, /Not in this model: Area, Area, by readiness/);
});

test("the board timings refuse a count the harness would answer with its own board", () => {
  for (const count of ["0", "-5", "many"]) {
    assert.throws(() => execFileSync(process.execPath, [path.join(__dirname, "board-timings.js"), count], { stdio: "pipe" }),
                  /a whole number of cards, 1 or more/, count);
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

test("the harness's Settings tab saves a board's area field, and None unsets it", async () => {
  const fixture = JSON.parse(require("node:fs").readFileSync(path.join(__dirname, "fixtures", "settings.json"), "utf8"));
  const { toView, send } = page("settings", "", { "../fixtures/settings.json": fixture });
  for (const [value, set, text] of [["Part", true, "Part"], [null, false, ""]]) {
    toView.length = 0;
    send({ command: "set", scope: "board_area", board: "acme/1", key: "field", value });
    await until(() => toView.length);
    const { fields } = toView[0].view.boardArea[0];
    assert.deepEqual([fields[0].set, fields[0].text], [set, text]);
  }
});
