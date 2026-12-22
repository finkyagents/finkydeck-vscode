// node --test vscode/test/*.test.js: the copy of the carried deck that the deck runs from.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("fs");
const os = require("os");
const path = require("path");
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
  test(`the carried deck is copied once per version, linked as current, and two versions are kept (${platform})`, { skip }, (t) => {
    keepsTwo(t, platform);
  });
}

function keepsTwo(t, platform) {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  // Without start, as for doctor: a copy, but no link and nothing removed.
  const first = runtime.prepare({ bundled: carried(t, "0.6.0"), root, platform });
  assert.deepEqual([first.version, first.directory], ["0.6.0", path.join(root, "0.6.0")]);
  assert.ok(fs.existsSync(path.join(root, "0.6.0", "deck", "__main__.py")));
  assert.ok(!fs.existsSync(path.join(root, "current")));
  for (const version of ["0.6.1", "0.10.0"]) {
    const done = runtime.prepare({ bundled: carried(t, version), root, start: true, platform });
    assert.equal(fs.readlinkSync(done.current), linked(root, version, platform));
    assert.equal(fs.realpathSync(path.join(done.current, "deck")), fs.realpathSync(path.join(root, version, "deck")));
  }
  // 0.10.0 is newer than 0.6.1, which is newer than 0.6.0: the oldest went.
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.10.0", "0.6.1", "current"]);
  // Going back keeps the version asked for and the newest other one.
  runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, platform });
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.10.0", "0.6.0", "current"]);
  assert.equal(fs.readlinkSync(path.join(root, "current")), linked(root, "0.6.0", platform));
  assert.deepEqual(fs.readdirSync(root).filter((n) => n.startsWith(".")), []);
}

test("a rebuilt package of the same version replaces the copy only when the deck is about to start", (t) => {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  runtime.prepare({ bundled: carried(t, "0.6.0", "old\n"), root, start: true });
  const rebuilt = carried(t, "0.6.0", "new\n");
  const main = path.join(root, "0.6.0", "deck", "__main__.py");
  runtime.prepare({ bundled: rebuilt, root }); // a running deck may be reading the copy: left alone
  assert.equal(fs.readFileSync(main, "utf8"), "old\n");
  runtime.prepare({ bundled: rebuilt, root, start: true });
  assert.equal(fs.readFileSync(main, "utf8"), "new\n");
  assert.ok(runtime.same(rebuilt, path.join(root, "0.6.0")));
  // A half-written copy is never used: one missing __main__.py is copied again.
  fs.rmSync(main);
  runtime.prepare({ bundled: rebuilt, root });
  assert.equal(fs.readFileSync(main, "utf8"), "new\n");
});

test("what a cut-short copy left is removed once it is old, and a bad VERSION is refused", (t) => {
  const root = path.join(fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-home-")), "runtime");
  t.after(() => fs.rmSync(path.dirname(root), { recursive: true, force: true }));
  fs.mkdirSync(path.join(root, ".tmp-0.6.0-1-abcd"), { recursive: true });
  // A link a cut-short Start left: a junction on Windows, which makes one without Developer Mode.
  if (process.platform === "win32") fs.symlinkSync(path.join(root, "0.5.0"), path.join(root, ".current-0.5.0-1-abcd"), "junction");
  else fs.symlinkSync("0.5.0", path.join(root, ".current-0.5.0-1-abcd"));
  runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, now: Date.now() });
  assert.equal(fs.readdirSync(root).filter((n) => n.startsWith(".")).length, 2); // too new to be someone else's leftover
  runtime.prepare({ bundled: carried(t, "0.6.0"), root, start: true, now: Date.now() + 11 * 60 * 1000 });
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "current"]);
  assert.throws(() => runtime.prepare({ bundled: carried(t, "../evil"), root }), /not a version/);
  assert.deepEqual(runtime.toRemove(["0.5.0", "current", "0.4.9", "0.6.0", "notes"], "0.6.0"), ["0.4.9"]);
  assert.deepEqual(runtime.toRemove(["0.5.0", "0.6.0"], "0.6.0", 1), ["0.5.0"]);
});

test("on Windows, current is a junction to the version's folder, removed and made again rather than renamed over", (t) => {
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
    const done = runtime.prepare({ bundled: carried(t, version), root, start: true, platform: "win32" });
    // A junction holds an absolute path: Windows resolves no relative one.
    assert.equal(fs.readlinkSync(done.current), path.join(root, version));
    assert.equal(fs.realpathSync(path.join(done.current, "deck")), fs.realpathSync(path.join(root, version, "deck")));
  }
  assert.deepEqual(made, ["junction", "junction", "junction"]);
  assert.deepEqual(fs.readdirSync(root).sort(), ["0.6.0", "0.6.1", "current"]);
  // A real folder named current is not the link this made: it is left alone, and Start says so.
  fs.unlinkSync(path.join(root, "current"));
  fs.mkdirSync(path.join(root, "current", "keep"), { recursive: true });
  assert.throws(() => runtime.prepare({ bundled: carried(t, "0.6.1"), root, start: true, platform: "win32" }), /current/);
  assert.ok(fs.existsSync(path.join(root, "current", "keep")));
});
