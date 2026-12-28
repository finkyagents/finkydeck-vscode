// npm test: live.js's stream, reconnect and backoff, against fake responses (no deck, no VS Code).
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const live = require("../live");

const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

const timers = () => process.getActiveResourcesInfo().filter((kind) => kind === "Timeout").length;

/** The fake streams nothing has closed yet, each with what closes it.
 * @type {Set<() => void>} */
const unclosed = new Set();

// A link that has let go of everything by the end of its test. Either leftover fails the test: a stream
// still open has a reader waiting on it, and a watchdog still set holds the process for `quiet`, 45 s.
function connect(t, options) {
  const before = timers();
  const link = live.create(options);
  t.after(async () => {
    link.dispose();
    await wait(10);
    const left = { streams: unclosed.size, timers: timers() - before };
    for (const close of unclosed) close();
    assert.deepEqual(left, { streams: 0, timers: 0 });
  });
  return link;
}

// A Response whose body the test writes to, as the deck's stream would arrive. Aborting the request
// breaks the body, as it does for fetch, so whoever is reading it stops waiting.
function streamed() {
  /** @type {ReadableStreamDefaultController<Uint8Array>} */
  let control;
  const body = new ReadableStream({ start(c) { control = c; } });
  const response = new Response(body, { headers: { "Content-Type": "text/event-stream; charset=utf-8" } });
  const encoder = new TextEncoder();
  const end = () => { if (unclosed.delete(end)) control.close(); };
  unclosed.add(end);
  /** @param {AbortSignal} signal */
  const open = async (signal) => {
    signal.addEventListener("abort", () => { if (unclosed.delete(end)) control.error(signal.reason); });
    return response;
  };
  return { open, send: (text) => control.enqueue(encoder.encode(text)), end };
}

test("events are read as they stream and a burst asks for one read", async (t) => {
  const deck = streamed();
  const modes = [];
  let reads = 0;
  const heard = [];
  const link = connect(t, { open: deck.open, changed: (topics) => { reads++; heard.push(topics.sort()); },
                            linked: (m) => modes.push(m), debounce: 30 });
  link.start();
  await wait(10);
  assert.equal(link.mode, "live");
  deck.send(": connected\n\nevent: tasks\ndata: {\"rev\": 1}\n\nevent: sta");
  deck.send("tus\ndata: {\"rev\": 1}\n\n");
  await wait(60);
  assert.equal(reads, 1); // connecting, and both events, inside one debounce
  assert.deepEqual(heard, [["*", "status", "tasks"]]); // connecting may have missed anything: "*"
  deck.send(": ping\n\n");
  await wait(60);
  assert.equal(reads, 1); // a ping is no change
  deck.send("event: board:o/3\ndata: {\"rev\": 2}\n\n");
  await wait(60);
  assert.equal(reads, 2);
  assert.deepEqual(heard[1], ["board:o/3"]); // a board's topic names it, so only that board is read again
  link.dispose();
  assert.deepEqual(modes, ["live"]);
});

test("a stream that ends turns to polling and reconnects, backing off while nothing answers", async (t) => {
  const opened = [];
  let deck = streamed();
  const modes = [];
  const link = connect(t, {
    open: async (signal) => {
      opened.push(Date.now());
      if (opened.length === 1) return deck.open(signal);
      if (opened.length < 5) throw Object.assign(new TypeError("fetch failed"), { cause: { code: "ECONNREFUSED" } });
      deck = streamed();
      return deck.open(signal);
    },
    changed: () => {}, linked: (m) => modes.push(m), debounce: 1, first: 20, most: 50,
  });
  link.start();
  await wait(10);
  deck.end(); // the deck stopped
  await wait(250);
  assert.equal(opened.length, 5);
  const gaps = opened.slice(1).map((at, i) => at - opened[i]);
  assert.ok(gaps[1] >= 35 && gaps[2] >= 45 && gaps[3] >= 45, `backoff ${gaps}`); // 20, 40, then at most 50
  assert.deepEqual(modes, ["live", "polling", "live"]);
  link.dispose();
});

test("kick reconnects at once after a refused connection, but not after a deck that refused the stream", async (t) => {
  let opened = 0;
  let answer = "down";
  const link = connect(t, {
    open: async () => {
      opened++;
      if (answer === "down") throw new TypeError("fetch failed");
      return new Response(JSON.stringify({ error: "No such call" }), { status: 404, headers: { "Content-Type": "application/json" } });
    },
    changed: () => {}, linked: () => {}, first: 10000, most: 10000,
  });
  link.start();
  await wait(10);
  assert.equal(opened, 1);
  answer = "older deck";
  link.kick(); // the deck answered a poll
  await wait(10);
  assert.equal(opened, 2);
  link.kick(); // it has no /api/events: wait out the backoff instead
  await wait(10);
  assert.equal(opened, 2);
  assert.equal(link.mode, "polling");
  link.dispose();
});

test("a stream with nothing at all, not even a ping, is dropped and opened again", async (t) => {
  let opened = 0;
  const link = connect(t, { open: async (signal) => {
    opened++;
    return streamed().open(signal);
  }, changed: () => {}, linked: () => {}, quiet: 30, first: 5 });
  link.start();
  await wait(120);
  assert.ok(opened >= 2, `opened ${opened}`);
  link.dispose();
});

test("a stream that keeps opening and closing backs off rather than looping, even while the deck answers", async (t) => {
  let opened = 0;
  const link = connect(t, { open: async (signal) => {
    opened++;
    const deck = streamed();
    setTimeout(() => deck.end(), 1);
    return deck.open(signal);
  }, changed: () => {}, linked: () => link.kick(), first: 40, most: 1000 });
  link.start();
  await wait(200);
  assert.ok(opened <= 3, `opened ${opened}`); // 40, 80, 160 ms apart, not once per kick
  link.dispose();
});
