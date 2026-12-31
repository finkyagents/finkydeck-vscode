// How long a big board takes to lay out, and how large the message the harness's board is sent is, in each grouping:
//   node vscode/test/board-timings.js [cards] [another model.js to measure in place of this one]
// The timings are the median of 101 runs, in milliseconds. No test asserts them, as they depend on the machine.
// The layout is timed alone; the message is the one a harness page posts to the board's webview, and its size in bytes.
"use strict";

const path = require("node:path");
const { bigBoard } = require("./fixtures/big-board");
const { page } = require("./harness-page");
const [cards = "2000", other = path.join(__dirname, "../model.js")] = process.argv.slice(2);
/** @type {any} */
const model = require(path.resolve(other));
// The harness shows its own made-up board for any other count, so the message would not be of the board laid out.
if (!(Number.isInteger(Number(cards)) && Number(cards) > 0)) {
  console.error(`board-timings.js takes a whole number of cards, 1 or more, not "${cards}".`);
  process.exit(1);
}

const { rows, tasks, fields } = bigBoard(Number(cards));
const timed = (/** @type {() => any} */ run) => {
  const took = Array.from({ length: 101 }, () => {
    const start = process.hrtime.bigint();
    run();
    return Number(process.hrtime.bigint() - start) / 1e6;
  });
  return Number(took.sort((a, b) => a - b)[50].toFixed(1));
};
const badges = model.boardBadges(rows, tasks);
const groupings = { "Status": {}, "Status, searching": { q: "tiles" }, "Epic": { group: "epic" }, "Epic, searching": { group: "epic", q: "tiles" },
                    "Epic, by readiness": { group: "epic", readiness: true }, "Epic, all shown": { group: "epic", finished: true },
                    "Area": { group: "area" }, "Area, by readiness": { group: "area", readiness: true } };
// The message a harness page sends its board for `filter`: the first one it posts, or none where the model refuses
// the filter, as an older one does a grouping it does not have.
async function sent(/** @type {any} */ filter) {
  const { toView, harness, send } = page("board", `?cards=${Number(cards)}`, {}, path.resolve(other));
  send({ command: "ready", filter });
  while (!toView.length && !harness.refused) await new Promise((resolve) => setImmediate(resolve));
  return toView[0];
}

(async () => {
  console.log(`${rows.length} cards, ${tasks.length} tasks. Badges: ${timed(() => model.boardBadges(rows, tasks))} ms`);
  const table = {};
  const refused = [];
  for (const [name, filter] of Object.entries(groupings)) {
    const message = await sent(filter);
    if (!message) {
      refused.push(name);
      continue;
    }
    table[name] = { "layout ms": timed(() => model.boardView(rows, filter, { fields, badges })), "to JSON ms": timed(() => JSON.stringify(message)),
                    "message bytes": Buffer.byteLength(JSON.stringify(message)) };
  }
  console.table(table);
  if (refused.length) console.log(`Not in this model: ${refused.join(", ")}`);
})();
