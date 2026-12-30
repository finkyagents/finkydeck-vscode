// How long a big board takes to lay out, and how large the message with it is, in each grouping:
//   node vscode/test/board-timings.js [cards] [another model.js to measure in place of this one]
// The timings are the median of 101 runs, in milliseconds. No test asserts them, as they depend on the machine.
"use strict";

const path = require("node:path");
const { bigBoard } = require("./fixtures/big-board");
const [cards = "2000", other = path.join(__dirname, "../model.js")] = process.argv.slice(2);
/** @type {any} */
const model = require(path.resolve(other));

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
// What a model packs a layout with for the webview; one from before it did sends the layout as it is.
const pack = model.packBoard || ((/** @type {any} */ view) => view);
const post = (/** @type {any} */ filter) => JSON.stringify({ view: pack(model.boardView(rows, filter, { fields, badges })), badges });
const groupings = { "Status": {}, "Status, searching": { q: "tiles" }, "Epic": { group: "epic" }, "Epic, searching": { group: "epic", q: "tiles" },
                    "Epic, by readiness": { group: "epic", readiness: true }, "Epic, all shown": { group: "epic", finished: true } };
console.log(`${rows.length} cards, ${tasks.length} tasks. Badges: ${timed(() => model.boardBadges(rows, tasks))} ms`);
console.table(Object.fromEntries(Object.entries(groupings).map(([name, filter]) => [name, {
  "layout ms": timed(() => model.boardView(rows, filter, { fields, badges })), "with packing ms": timed(() => post(filter)), "message kB": Math.round(post(filter).length / 1000) }])));
