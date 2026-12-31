// One live connection to the deck per VS Code window: GET /api/events, read as it streams. The deck
// sends `event: <topic>` when tasks, its status or the usage limits change; any event means "read
// /api/state again", coalesced so a burst costs one read. While the stream is down the window polls
// (extension.js), and this reconnects with a backoff from 1 s to 30 s. No `vscode` import.
"use strict";

const model = require("./model");

const BUFFER_LIMIT = 1_000_000; // a frame longer than this is not the deck's

/**
 * @param {{ open: (signal: AbortSignal) => Promise<Response>, changed: (topics: string[]) => void, linked: (mode: string) => void,
 *           debounce?: number, quiet?: number, first?: number, most?: number, steady?: number }} options
 *   open: starts the request; changed: read again, given the topics that changed since the last call ("*" is
 *   every topic: the stream has just opened, so anything may have changed); linked: "live" or "polling", on each change.
 *   quiet: with nothing for this long, not even a ping (every 15 s), the stream is taken for dead.
 *   steady: a stream up this long resets the backoff, so one that opens and closes again backs off too.
 */
function create({ open, changed, linked, debounce = 250, quiet = 45000, first = 1000, most = 30000, steady = 5000 }) {
  let mode = "polling";
  let stopped = true;
  let controller = /** @type {AbortController | null} */ (null);
  let delay = first;
  // Why the last stream ended: "unreachable" (nothing answered), "refused" (the deck answered, but not
  // with a stream: an older deck, the cap, a wrong token) or "ended" (it streamed, then stopped).
  let ended = "unreachable";
  let pending = /** @type {NodeJS.Timeout | null} */ (null);
  const topics = new Set(); // what changed since the last call of `changed`
  let backoff = /** @type {NodeJS.Timeout | undefined} */ (undefined);
  let wake = /** @type {(() => void) | null} */ (null);

  function setMode(next) {
    if (next === mode) return;
    mode = next;
    linked(mode);
  }

  function soon(names) {
    for (const name of names) topics.add(name);
    if (pending || stopped) return;
    pending = setTimeout(() => {
      pending = null;
      const changedNow = [...topics];
      topics.clear();
      if (!stopped) changed(changedNow);
    }, debounce);
  }

  async function once() {
    const abort = new AbortController();
    controller = abort;
    /** @type {NodeJS.Timeout | undefined} */
    let watchdog;
    const arm = () => {
      clearTimeout(watchdog);
      watchdog = setTimeout(() => abort.abort(), quiet);
    };
    try {
      arm();
      const response = await open(abort.signal);
      const type = String(response.headers.get("content-type") || "");
      if (!response.ok || !type.startsWith("text/event-stream") || !response.body) {
        ended = "refused";
        await response.body?.cancel().catch(() => {});
        return;
      }
      ended = "ended";
      setMode("live");
      soon(["*"]); // catch up on what changed while there was no stream
      const since = Date.now();
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        arm();
        const parsed = model.parseSse(buffer + decoder.decode(value, { stream: true }));
        buffer = parsed.rest.length > BUFFER_LIMIT ? "" : parsed.rest;
        if (parsed.events.length) soon(parsed.events.map((e) => e.event));
        if (Date.now() - since >= steady) delay = first;
      }
    } catch {
      if (mode !== "live") ended = "unreachable"; // nothing answered; a stream that broke has ended
    } finally {
      clearTimeout(watchdog);
      if (controller === abort) controller = null;
    }
  }

  async function run() {
    while (!stopped) {
      await once();
      if (stopped) break;
      setMode("polling");
      await new Promise((resolve) => {
        wake = () => resolve(undefined);
        backoff = setTimeout(wake, delay);
      });
      clearTimeout(backoff);
      wake = null;
      delay = Math.min(most, delay * 2);
    }
  }

  return {
    get mode() {
      return mode;
    },
    start() {
      if (!stopped) return;
      stopped = false;
      run();
    },
    // The deck answered a poll: if the stream is down because nothing listened, try again now rather
    // than at the end of the backoff. A deck that refused the stream, or ended it, keeps its backoff.
    kick() {
      if (mode === "live" || ended !== "unreachable" || !wake) return;
      delay = first;
      wake();
    },
    // The settings changed (another url or home): drop this stream and connect again at once.
    restart() {
      delay = first;
      if (controller) controller.abort();
      else if (wake) wake();
    },
    dispose() {
      stopped = true;
      if (pending) clearTimeout(pending);
      if (controller) controller.abort();
      if (wake) wake();
    },
  };
}

module.exports = { create };
