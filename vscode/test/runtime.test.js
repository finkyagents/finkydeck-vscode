// node --test vscode/test/*.test.js: the copy of the carried deck that the deck runs from.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { spawn, spawnSync } = require("child_process");
const runtime = require("../runtime");

function carried(t, version, text = "print('deck')\n") {
  const bundled = fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-bundled-"));
  t.after(() => fs.rmSync(bundled, { recursive: true, force: true }));
  fs.mkdirSync(path.join(bundled, "deck"));
  fs.writeFileSync(path.join(bundled, "deck", "__main__.py"), text);
  fs.writeFileSync(path.join(bundled, "deck", "findings.schema.json"), "{}\n");
  fs.writeFileSync(path.join(bundled, "deck", "VERSION"), `${version}\n`);
  return bundled;
}

// What current holds for a version: a symbolic link's relative path, or on Windows a junction's absolute one.
const linked = (root, version, platform) => platform === "win32" ? path.join(root, version) : version;

// Windows makes a symbolic link only for an administrator or in Developer Mode, so its own run checks the
// junction alone; every other system checks both, as a junction there is an ordinary symbolic link.
for (const platform of ["darwin", "win32"]) {
  const skip = process.platform === "win32" && platform !== "win32" && "a symbolic link needs Developer Mode here";
  test(`the carried deck is copied once per version, linked as current, and two versions are kept (${platform})`, { skip }, async (t) => {
    await keepsTwo(t, platform);
  });
}

async function keepsTwo(t, platform) {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  // Without start, as for doctor: a copy, but no link and nothing removed.
  const first = await runtime.prepare({ bundled: carried(t, "0.6.0"), root, platform });
  assert.deepEqual([first.version, first.directory], ["0.6.0", path.join(root, "0.6.0")]);
  assert.ok(fs.existsSync(path.join(root, "0.6.0", "deck", "__main__.py")));
  assert.ok(!fs.existsSync(path.join(root, "current")));
  for (const version of ["0.6.1", "0.10.0"]) {
    const done = await runtime.prepare({ bundled: carried(t, version), root, start: true, platform });
    assert.equal(fs.readlinkSync(done.current), linked(root, version, platform));
    assert.equal(fs.realpathSync(path.join(done.current, "deck")), fs.realpathSync(path.join(root, version, "deck")));
  }
  // 0.10.0 is newer than 0.6.1, which is newer than 0.6.0: the oldest went.
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.10.0", "0.6.1", "current"]);
  // Going back keeps the version asked for and the newest other one.
  await runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, platform });
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.10.0", "0.6.0", "current"]);
  assert.equal(fs.readlinkSync(path.join(root, "current")), linked(root, "0.6.0", platform));
  assert.deepEqual(fs.readdirSync(root).filter((n) => n.startsWith(".")), []);
}

test("a rebuilt package of the same version replaces the copy only when the deck is about to start", async (t) => {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  const rebuilt = carried(t, "0.6.0", "new\n");
  const main = path.join(root, "0.6.0", "deck", "__main__.py");
  await runtime.prepare({ bundled: rebuilt, root }); // a running deck may be reading the copy: left alone
  assert.equal(fs.readFileSync(main, "utf8"), "old\n");
  await runtime.prepare({ bundled: rebuilt, root, start: true });
  assert.equal(fs.readFileSync(main, "utf8"), "new\n");
  assert.ok(runtime.same(rebuilt, path.join(root, "0.6.0")));
  // A half-written copy is never used: one missing __main__.py is copied again.
  fs.rmSync(main);
  await runtime.prepare({ bundled: rebuilt, root });
  assert.equal(fs.readFileSync(main, "utf8"), "new\n");
});

test("what a cut-short copy left is removed once it is old, and a bad VERSION is refused", async (t) => {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  fs.mkdirSync(path.join(root, ".tmp-0.6.0-1-abcd"), { recursive: true });
  // A link a cut-short Start left: a junction on Windows, which makes one without Developer Mode.
  if (process.platform === "win32") fs.symlinkSync(path.join(root, "0.5.0"), path.join(root, ".current-0.5.0-1-abcd"), "junction");
  else fs.symlinkSync("0.5.0", path.join(root, ".current-0.5.0-1-abcd"));
  await runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, now: Date.now() });
  assert.equal(fs.readdirSync(root).filter((n) => n.startsWith(".")).length, 2); // too new to be someone else's leftover
  await runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, now: Date.now() + 11 * 60 * 1000 });
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "current"]);
  await assert.rejects(runtime.prepare({ bundled: carried(t, "../evil"), root }), /not a version/);
  assert.deepEqual(runtime.toRemove(["0.5.0", "current", "0.4.9", "0.6.0", "notes"], "0.6.0"), ["0.4.9"]);
  assert.deepEqual(runtime.toRemove(["0.5.0", "0.6.0"], "0.6.0", 1), ["0.5.0"]);
});

test("on Windows, current is a junction to the version's folder, removed and made again rather than renamed over", async (t) => {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  // Windows refuses to rename onto a link that exists, as it refuses any rename onto current here.
  const rename = fs.renameSync;
  t.mock.method(fs, "renameSync", (from, to) => {
    if (path.basename(String(to)) === "current" && fs.existsSync(to)) throw Object.assign(new Error("EPERM: operation not permitted"), { code: "EPERM" });
    return rename(from, to);
  });
  const made = [];
  const symlink = fs.symlinkSync;
  t.mock.method(fs, "symlinkSync", (target, at, type) => {
    made.push(type);
    return symlink(target, at, type);
  });
  for (const version of ["0.6.0", "0.6.1", "0.6.0"]) {
    const done = await runtime.prepare({ bundled: carried(t, version), root, start: true, platform: "win32" });
    // A junction holds an absolute path: Windows resolves no relative one.
    assert.equal(fs.readlinkSync(done.current), path.join(root, version));
    assert.equal(fs.realpathSync(path.join(done.current, "deck")), fs.realpathSync(path.join(root, version, "deck")));
  }
  assert.deepEqual(made, ["junction", "junction", "junction"]);
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "0.6.1", "current"]);
  // A real folder named current is not the link this made: it is left alone, and Start says so.
  fs.unlinkSync(path.join(root, "current"));
  fs.mkdirSync(path.join(root, "current", "keep"), { recursive: true });
  await assert.rejects(runtime.prepare({ bundled: carried(t, "0.6.1"), root, start: true, platform: "win32" }), /current/);
  assert.ok(fs.existsSync(path.join(root, "current", "keep")));
});

function runtimeRoot(t) {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  return root;
}

const main = (folder) => fs.readFileSync(path.join(folder, "deck", "__main__.py"), "utf8");

// Windows as it refuses to rename a folder that a program uses: `held` says, by its path, whether one does now.
function holding(t, held, code = "EBUSY") {
  const rename = fs.renameSync;
  t.mock.method(fs, "renameSync", (from, to) => {
    if (held(String(from))) throw Object.assign(new Error(`${code}: resource busy or locked, rename '${from}' -> '${to}'`), { code });
    return rename(from, to);
  });
}

for (const code of ["EBUSY", "EPERM"]) {
  test(`a copy held for a moment is replaced once it is let go (${code})`, async (t) => {
    const root = runtimeRoot(t);
    await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
    let refusals = 1;
    holding(t, (from) => path.basename(from) === "0.6.0" && refusals-- > 0, code);
    const done = await runtime.prepare({ bundled: carried(t, "0.6.0", "new\n"), root, start: true });
    assert.equal(done.directory, path.join(root, "0.6.0"));
    assert.equal(main(done.current), "new\n");
    assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "current"]);
  });
}

test("a copy that stays held is left where it is: the new one lands beside it, and the held one goes on a later start", async (t) => {
  const root = runtimeRoot(t);
  await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  let held = true;
  holding(t, (from) => held && path.basename(from) === "0.6.0");
  const rebuilt = carried(t, "0.6.0", "new\n");
  const done = await runtime.prepare({ bundled: rebuilt, root, start: true, retryMs: 20 });
  assert.match(path.basename(done.directory), /^0\.6\.0-[0-9a-f]{8}$/);
  assert.equal(fs.realpathSync(done.current), fs.realpathSync(done.directory));
  assert.deepEqual([main(done.directory), main(path.join(root, "0.6.0"))], ["new\n", "old\n"]);
  // A command, and another start while it is held, use the copy beside it rather than make a third.
  assert.equal((await runtime.prepare({ bundled: rebuilt, root })).directory, done.directory);
  assert.equal((await runtime.prepare({ bundled: rebuilt, root, start: true, retryMs: 20 })).directory, done.directory);
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", path.basename(done.directory), "current"].sort());
  held = false;
  await runtime.prepare({ bundled: rebuilt, root, start: true });
  assert.deepEqual(fs.readdirSync(root).sort(), [path.basename(done.directory), "current"]);
  // The next build goes to the version's own folder again, and the copy beside it goes.
  const next = await runtime.prepare({ bundled: carried(t, "0.6.0", "newer\n"), root, start: true });
  assert.deepEqual([next.directory, main(next.current)], [path.join(root, "0.6.0"), "newer\n"]);
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "current"]);
});

test("a held folder of an older version fails no start, stays whole, and goes on the next start", async (t) => {
  const root = runtimeRoot(t);
  for (const version of ["0.6.0", "0.6.1"]) await runtime.prepare({ bundled: carried(t, version), root, start: true });
  let held = true;
  holding(t, (from) => held && path.basename(from) === "0.6.0");
  const newest = carried(t, "0.6.2");
  assert.equal((await runtime.prepare({ bundled: newest, root, start: true })).version, "0.6.2");
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "0.6.1", "0.6.2", "current"]);
  assert.ok(fs.existsSync(path.join(root, "0.6.0", "deck", "__main__.py")));
  held = false;
  await runtime.prepare({ bundled: newest, root, start: true });
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.1", "0.6.2", "current"]);
});

test("what was moved aside and cannot be deleted yet fails no start", async (t) => {
  const root = runtimeRoot(t);
  await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  const remove = fs.rmSync;
  t.mock.method(fs, "rmSync", (at, options) => {
    if (path.basename(String(at)).startsWith(".old-")) throw Object.assign(new Error("EBUSY: resource busy or locked, rmdir"), { code: "EBUSY" });
    return remove(at, options);
  });
  const done = await runtime.prepare({ bundled: carried(t, "0.6.0", "new\n"), root, start: true });
  assert.deepEqual([done.directory, main(done.current)], [path.join(root, "0.6.0"), "new\n"]);
});

test("a rename that fails with no error code is not taken for a held folder: it is not tried again", async (t) => {
  const root = runtimeRoot(t);
  let tries = 0;
  t.mock.method(fs, "renameSync", () => { tries += 1; throw new Error("no code"); });
  await assert.rejects(runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true }), /^Error: no code$/);
  assert.equal(tries, 1);
});

test("when no copy can be put in place, the error names the folder and what holds it, and the old copy stays", async (t) => {
  const root = runtimeRoot(t);
  await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  holding(t, (from) => path.basename(from).startsWith(".tmp-")); // the new copy itself is held, as by a virus scanner
  await assert.rejects(runtime.prepare({ bundled: carried(t, "0.6.0", "new\n"), root, start: true, retryMs: 20 }), (/** @type {Error} */ error) => {
    assert.ok(error.message.includes(path.join(root, "0.6.0")), error.message);
    assert.match(error.message, /a program still uses it/);
    assert.doesNotMatch(error.message, /EBUSY|rename|\.old-|\.tmp-/);
    return true;
  });
  assert.equal(main(path.join(root, "0.6.0")), "old\n");
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "current"]);
});

const GONE = 999999999; // a pid no process has

// The claims under <root> that hold a pid: all but those given back.
const claims = (/** @type {string} */ root) => fs.readdirSync(path.join(root, "starts"))
  .map((name) => fs.readFileSync(path.join(root, "starts", name), "utf8").trim()).filter(Boolean);

test("one Start at a time has the copies: another waits for it, and none can give back a later one's claim", async (t) => {
  const root = runtimeRoot(t);
  const first = await runtime.claim(root, 0);
  assert.ok(first);
  assert.equal(await runtime.claim(root, 0), null);
  const waiting = runtime.claim(root, 5000);
  first.release();
  const second = await waiting;
  assert.ok(second);
  first.release();
  assert.equal(await runtime.claim(root, 0), null);
  second.release();
  assert.deepEqual(claims(root), []);
  for (let turn = 0; turn < 5; turn++) (await runtime.claim(root, 0))?.release();
  assert.ok(fs.readdirSync(path.join(root, "starts")).length <= 2); // they do not pile up
});

test("a claim lasts as long as the deck it was handed to, and no longer than the process that made it", async (t) => {
  const root = runtimeRoot(t);
  const child = spawn(process.execPath, ["-e", "setInterval(() => {}, 1000)"], { stdio: "ignore" });
  const ended = new Promise((resolve) => child.on("exit", resolve));
  try {
    const first = await runtime.claim(root, 0);
    first?.hand(Number(child.pid));
    assert.equal(await runtime.claim(root, 0), null);
  } finally {
    child.kill();
    await ended;
  }
  const next = await runtime.claim(root, 0);
  assert.ok(next);
  next.hand(GONE);
  assert.ok(await runtime.claim(root, 0));
});

test("a claim kept for a deck about to start outlasts its window, for as long as it was kept", async (t) => {
  for (const [ms, over] of [[60 * 1000, false], [0, true]]) {
    const root = runtimeRoot(t);
    const window = `require(${JSON.stringify(require.resolve("../runtime"))}).claim(${JSON.stringify(root)}, 0)
      .then((claim) => claim.keep(${ms})).then((kept) => process.exit(kept ? 0 : 1));`;
    assert.equal(spawnSync(process.execPath, ["-e", window]).status, 0);
    assert.equal(Boolean(await runtime.claim(root, 0)), over);
  }
});

test("a lookup that answers after the deck ended names no process as that deck's", async (t) => {
  const root = runtimeRoot(t);
  let ended = false;
  /** @type {(began: number) => void} */
  let answer = () => {};
  const claim = await runtime.claim(root, 0, (pid) => (pid === process.pid ? Promise.resolve(NaN) : new Promise((resolve) => { answer = resolve; })));
  assert.equal(await claim?.hand(process.ppid, () => ended), true);
  ended = true;
  answer(Date.now()); // of whatever has the pid by now
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(claims(root), [`${process.pid}\n${process.ppid}`]);
});

// A claim an hour old, whose pid a process has that began when `began` says.
/** @param {string} root @param {number} pid */
async function oldClaim(root, pid) {
  (await runtime.claim(root, 0))?.hand(pid);
  const hour = Date.now() / 1000 - 3600;
  for (const name of fs.readdirSync(path.join(root, "starts"))) fs.utimesSync(path.join(root, "starts", name), hour, hour);
}

test("an old claim counts while its own process runs, and not once another process has its pid", async (t) => {
  const root = runtimeRoot(t);
  await oldClaim(root, process.pid);
  for (const began of [Date.now() - 2 * 3600 * 1000, NaN]) assert.equal(await runtime.claim(root, 0, async () => began), null);
  assert.ok(await runtime.claim(root, 0, async () => Date.now() - 60 * 1000));
});

// Which process has a pid is told by when it began, not by how long ago the claim was written.
test("a claim whose pid another process got at once is over, for a window and for the deck it was handed to", async (t) => {
  const began = Date.now() - 3600 * 1000, reused = async () => Date.now() + 10 * 1000;
  for (const handed of [false, true]) {
    const root = runtimeRoot(t);
    const claim = await runtime.claim(root, 0, async () => began);
    if (handed) {
      assert.equal(await claim?.hand(process.ppid), true);
      await new Promise((resolve) => setImmediate(resolve)); // when the deck began is written once it is known
    }
    assert.deepEqual(claims(root)[0].split("\n").pop(), `${handed ? process.ppid : process.pid} ${began}`);
    assert.equal(await runtime.claim(root, 0, async () => began), null);
    assert.equal(await runtime.claim(root, 0), null); // when it began cannot be told: it counts as the claim's
    // Even one that began before the claim was written, as after the clock was set back, is another process.
    assert.ok(await runtime.claim(root, 0, handed ? reused : async () => began - 60 * 1000));
  }
  // A claim that does not say when its process began was written while that one ran: a later one is another.
  const root = runtimeRoot(t);
  await runtime.claim(root, 0);
  assert.ok(await runtime.claim(root, 0, reused));
});

test("a Start that waits for another asks only once when that one's process began", async (t) => {
  const root = runtimeRoot(t);
  await (await runtime.claim(root, 0))?.hand(process.ppid);
  /** @type {number[]} */
  const asked = [];
  assert.equal(await runtime.claim(root, 700, async (pid) => {
    asked.push(pid);
    return NaN;
  }), null);
  assert.deepEqual(asked, [process.pid, process.ppid]);
});

// Windows as it refuses to write a file that another program reads: `refused` says whether one does now.
/** @param {import("node:test").TestContext} t @param {"appendFileSync" | "truncateSync"} name @param {() => boolean} refused */
function refusing(t, name, refused) {
  const change = /** @type {Function} */ (fs[name]);
  t.mock.method(fs, name, (/** @type {any[]} */ ...args) => {
    if (refused()) throw Object.assign(new Error("EBUSY: resource busy or locked, open"), { code: "EBUSY" });
    return change(...args);
  });
}

test("a claim that cannot be handed over at first names the deck soon after, and one that never can says so and stays", async (t) => {
  const root = runtimeRoot(t);
  let refusals = 2;
  refusing(t, "appendFileSync", () => refusals-- > 0);
  const claim = await runtime.claim(root, 0);
  assert.equal(await claim?.hand(process.ppid), true);
  assert.deepEqual(claims(root), [`${process.pid}\n${process.ppid}`]);

  const held = runtimeRoot(t);
  const stays = await runtime.claim(held, 0);
  refusals = Infinity;
  assert.equal(await stays?.hand(GONE), false);
  assert.deepEqual(claims(held), [String(process.pid)]);
  assert.equal(await runtime.claim(held, 0), null);
});

test("a claim that cannot be given back at first is given back once it can be", async (t) => {
  const root = runtimeRoot(t);
  let refusals = 2;
  refusing(t, "truncateSync", () => refusals-- > 0);
  (await runtime.claim(root, 0))?.release();
  assert.equal(await runtime.claim(root, 0), null);
  assert.ok(await runtime.claim(root, 5000));
});

test("of the windows that find a claim over at the same time, one takes the copies, and its claim stays", async (t) => {
  const root = runtimeRoot(t);
  await oldClaim(root, process.pid);
  // The second reads the old claim, and before it goes on the first takes over from it.
  let first = null, asked = 0;
  assert.equal(await runtime.claim(root, 0, async () => {
    if (asked++) first ||= await runtime.claim(root, 0, async () => Date.now()); // the first question is on itself
    return Date.now();
  }), null);
  assert.ok(first);
  assert.equal(await runtime.claim(root, 0), null); // nor does a third find a place in between
  assert.deepEqual(claims(root).slice(-1).map((text) => text.split(" ")[0]), [String(process.pid)]);

  // One that goes on only after several others came and went finds the number it wanted free again: it takes nothing.
  const late = runtimeRoot(t);
  await oldClaim(late, process.pid);
  let last = null;
  asked = 0;
  assert.equal(await runtime.claim(late, 0, async () => {
    if (asked++ && !last) {
      const began = async () => Date.now();
      for (let turn = 0; turn < 3; turn++) (await runtime.claim(late, 0, began))?.release();
      last = await runtime.claim(late, 0);
    }
    return Date.now();
  }), null);
  assert.ok(last);
  assert.equal(await runtime.claim(late, 0), null);
});

// Real processes, each of which takes over from a window that is gone, ends as one, and so on.
test("processes that keep taking over from ones that ended never have the copies at the same time", async (t) => {
  const root = runtimeRoot(t);
  (await runtime.claim(root, 0))?.hand(GONE);
  const script = `
    const fs = require("fs"), runtime = require(${JSON.stringify(require.resolve("../runtime"))});
    const [root, alone] = process.argv.slice(1);
    (async () => {
      for (let turn = 0; turn < 8; turn++) {
        const claim = await runtime.claim(root, 60000);
        fs.mkdirSync(alone); // throws when another has the copies too
        await new Promise((resolve) => setTimeout(resolve, 2));
        fs.rmdirSync(alone);
        if (turn % 2) claim.release();
        else claim.hand(${GONE});
      }
    })();`;
  const codes = await Promise.all(Array.from({ length: 6 }, () => new Promise((resolve) => {
    spawn(process.execPath, ["-e", script, root, path.join(path.dirname(root), "alone")], { stdio: ["ignore", "ignore", "inherit"] }).on("exit", resolve);
  })));
  assert.deepEqual(codes, [0, 0, 0, 0, 0, 0]);
});

// On Windows itself the folder cannot be renamed while that process runs; elsewhere it can. Both start the new copy.
test("a rebuilt copy is started though another process has its working folder inside the old one", async (t) => {
  const root = runtimeRoot(t);
  await runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  const holder = spawn(process.execPath, ["-e", "process.stdout.write('here'); setInterval(() => {}, 1000)"],
                       { cwd: path.join(root, "0.6.0", "deck"), stdio: ["ignore", "pipe", "inherit"] });
  const gone = new Promise((resolve) => holder.on("exit", resolve));
  try {
    await new Promise((resolve) => holder.stdout.once("data", resolve));
    const done = await runtime.prepare({ bundled: carried(t, "0.6.0", "new\n"), root, start: true, retryMs: 300 });
    assert.equal(main(done.current), "new\n");
    assert.equal(done.directory === path.join(root, "0.6.0"), process.platform !== "win32");
  } finally {
    holder.kill();
    await gone; // before its working folder is removed
  }
});
