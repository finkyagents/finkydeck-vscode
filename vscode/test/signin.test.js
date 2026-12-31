// node --test vscode/test/*.test.js: the window's sign-in (signin.js) and the redaction shared with the deck.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("crypto");
const { EventEmitter } = require("events");
const fs = require("fs");
const os = require("os");
const path = require("path");
const signin = require("../signin");
const model = require("../model");
const redactCases = require("./redact-cases");

const CASES = redactCases.load();

// A child_process.spawn that records what it was given and answers as `deck pair --json` would.
/** @param {any} [answer] */
function fakeSpawn(answer = { ok: true, label: "vscode-default", pairs: 1, removed: false }, code = 0) {
  const calls = [];
  const spawn = (command, args, options) => {
    /** @type {any} */
    const child = new EventEmitter();
    const call = { command, args, options, stdin: "" };
    calls.push(call);
    Object.assign(child, {
      stdout: new EventEmitter(), stderr: new EventEmitter(), kill: () => {},
      stdin: { end: (data) => {
        call.stdin = data;
        setImmediate(() => { child.stdout.emit("data", JSON.stringify(answer)); child.emit("close", code); });
      } },
    });
    return child;
  };
  return { spawn, calls };
}

function secrets() {
  const kept = new Map();
  return { kept, get: async (key) => kept.get(key), store: async (key, value) => { kept.set(key, value); }, delete: async (key) => { kept.delete(key); } };
}

const home = () => fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-signin-"));
const sha = (token) => crypto.createHash("sha256").update(token).digest("hex");
// A token.hash entry as `deck pair` writes it: scrypt with a fresh salt, its settings beside it.
const scrypted = (label, token, cost = { n: 16384, r: 8, p: 1 }) => {
  const salt = crypto.randomBytes(16);
  const hash = crypto.scryptSync(token, salt, 32, { N: cost.n, r: cost.r, p: cost.p }).toString("hex");
  return { label, scrypt: { ...cost, salt: salt.toString("hex"), hash }, paired: 1 };
};

test("a token is 32 random bytes in base64url, and each one is new", () => {
  const [a, b] = [signin.makeToken(), signin.makeToken()];
  assert.match(a, signin.TOKEN);
  assert.equal(a.length, 43);
  assert.notEqual(a, b);
  assert.equal(signin.digest("abc"), sha("abc"));
});

test("a pasted board token is on the command's standard input, never in its arguments or environment", async () => {
  const token = ["ghp", "Pasted".repeat(6)].join("_");
  const { spawn, calls } = fakeSpawn({ ok: true, private: false });
  await signin.boardToken({ spawn, python: "python3", cwd: "/runtime", env: { PATH: "/bin" }, token: ` ${token}\n` });
  assert.deepEqual(calls[0].args, ["-m", "deck", "board", "token", "--json"]);
  assert.equal(calls[0].stdin, `${token}\n`);
  assert.ok(!JSON.stringify([calls[0].args, calls[0].options]).includes(token));
  for (const bad of ["", "two words", "a\nb"]) {
    await assert.rejects(signin.boardToken({ spawn, python: "python3", cwd: "/", env: {}, token: bad }), /not a token/);
  }
  assert.equal(calls.length, 1);
  await signin.boardSignOut({ spawn, python: "python3", cwd: "/", env: {} });
  assert.deepEqual([calls[1].args.slice(2), calls[1].stdin], [["board", "signout", "--json"], ""]);
});

test("the label names the VS Code profile its global storage is in", () => {
  assert.equal(signin.profileLabel("/u/Code/User/globalStorage/finkyagents.finkydeck"), "vscode-default");
  assert.equal(signin.profileLabel("/u/Code/User/profiles/-6b1c2e3f/globalStorage/finkyagents.finkydeck"), "vscode--6b1c2e3f");
  assert.equal(signin.profileLabel("/u/Code/User/profiles/a b;c/globalStorage/x"), "vscode-a-b-c");
});

test("`deck pair` gets the token on standard input only: never in its arguments or environment", async () => {
  const token = signin.makeToken();
  const { spawn, calls } = fakeSpawn();
  const env = { ...process.env, FINKYDECK_HOME: "/tmp/home" };
  const answer = await signin.pair({ spawn, python: "/usr/bin/python3", cwd: "/deck", env, label: "vscode-default", token });
  assert.equal(answer.ok, true);
  const [call] = calls;
  assert.deepEqual([call.command, call.args], ["/usr/bin/python3", ["-m", "deck", "pair", "--label", "vscode-default", "--json"]]);
  assert.equal(call.stdin, `${token}\n`);
  const shaped = /[A-Za-z0-9_-]{43,}/;
  for (const arg of call.args) assert.ok(!arg.includes(token) && !shaped.test(arg), arg);
  for (const [key, value] of Object.entries(call.options.env)) assert.ok(!String(value).includes(token), key);
  assert.deepEqual(call.options.stdio, ["pipe", "pipe", "pipe"]);
  // What the deck refuses comes back as its reason; a label or token the deck would refuse never runs it.
  const refused = fakeSpawn({ ok: false, error: "4 clients are paired already" }, 1);
  await assert.rejects(signin.pair({ spawn: refused.spawn, python: "p", cwd: "/", env: {}, label: "vscode-x", token }), /4 clients/);
  await assert.rejects(signin.pair({ spawn, python: "p", cwd: "/", env: {}, label: "-x", token }), /label/);
  await assert.rejects(signin.pair({ spawn, python: "p", cwd: "/", env: {}, label: "vscode-x", token: "short" }), /token/);
  assert.equal(calls.length, 1);
});

test("ensure makes and keeps a token, pairs it once, and leaves a plaintext token file in the home unused", async (t) => {
  const deckHome = home();
  t.after(() => fs.rmSync(deckHome, { recursive: true, force: true }));
  const store = secrets();
  const paired = [];
  const pairWith = async (label, token) => {
    paired.push([label, token]);
    fs.writeFileSync(path.join(deckHome, "token.hash"), JSON.stringify({ pairs: [scrypted(label, token)] }));
  };
  // A token file in the deck's home is not this window's: it is never sent, and it is no reason to pair.
  const plaintext = "a-plaintext-token-file-left-in-the-deck-home";
  fs.writeFileSync(path.join(deckHome, "token"), `${plaintext}\n`);
  const s = signin.create({ secrets: store, home: () => deckHome, label: "vscode-default", pairWith, revokeWith: async () => {} });
  // Before pairing there is no token to sign in with.
  assert.deepEqual(await s.bearers(), []);
  assert.equal(await s.paired(), false);
  assert.deepEqual(await s.ensure(), { label: "vscode-default", paired: true });
  const [[label, token]] = paired;
  assert.equal(label, "vscode-default");
  assert.match(token, signin.TOKEN);
  assert.deepEqual(JSON.parse(store.kept.get(`${signin.KEY}:${deckHome}`)), { token, label });
  assert.deepEqual(await s.bearers(), [token]);
  assert.equal(await s.paired(), true);
  await s.ensure();
  assert.equal(paired.length, 1, "paired already: nothing to do");
  assert.equal(await s.repair(), false, "paired already: nothing to repair");
  assert.equal(paired.length, 1);
  assert.ok(!(await s.bearers()).includes(plaintext));
  assert.ok(fs.existsSync(path.join(deckHome, "token")), "signing in leaves the file alone");
  // The token is kept in SecretStorage only: no file in the deck's home holds it.
  for (const name of fs.readdirSync(deckHome)) assert.ok(!fs.readFileSync(path.join(deckHome, name), "utf8").includes(token), name);
});

test("repair pairs only when the home lacks this token, at most every 30 seconds; reset rotates", async (t) => {
  const deckHome = home();
  t.after(() => fs.rmSync(deckHome, { recursive: true, force: true }));
  const paired = [], revoked = [];
  const pairWith = async (label, token) => {
    paired.push(token);
    fs.writeFileSync(path.join(deckHome, "token.hash"), JSON.stringify({ pairs: [scrypted(label, token)] }));
  };
  const store = secrets();
  store.kept.set(`${signin.KEY}:${deckHome}`, JSON.stringify({ token: signin.makeToken(), label: "vscode-old" }));
  const s = signin.create({ secrets: store, home: () => deckHome, label: "vscode-default", pairWith, revokeWith: async (l) => revoked.push(l) });
  assert.equal(await s.repair(), true); // token.hash does not hold it
  assert.equal(await s.repair(), false); // too soon
  const [old] = await s.bearers();
  await s.reset();
  const [fresh] = await s.bearers();
  assert.notEqual(fresh, old);
  assert.equal(paired.at(-1), fresh);
  assert.deepEqual(revoked, ["vscode-old"]); // kept under another label: that label is revoked
  assert.equal(await signin.isPaired(deckHome, old), false);
  assert.equal(await signin.isPaired(deckHome, fresh), true);
  // Another window changed the secret: it is read again.
  store.kept.set(`${signin.KEY}:${deckHome}`, JSON.stringify({ token: signin.makeToken(), label: "vscode-default" }));
  s.forget();
  assert.notEqual((await s.bearers())[0], fresh);
});

test("a window that moves to another deck home while its token is read signs in with that home's token", async () => {
  const token = { one: signin.makeToken(), two: signin.makeToken() };
  let at = "/one";
  const store = secrets();
  store.kept.set(`${signin.KEY}:/one`, JSON.stringify({ token: token.one, label: "vscode-default" }));
  store.kept.set(`${signin.KEY}:/two`, JSON.stringify({ token: token.two, label: "vscode-default" }));
  const get = store.get;
  store.get = async (key) => {
    at = "/two"; // the setting changes before SecretStorage answers
    return get(key);
  };
  const s = signin.create({ secrets: store, home: () => at, label: "vscode-default", pairWith: async () => {}, revokeWith: async () => {} });
  assert.deepEqual(await s.bearers(), [token.two]);
  // Start in that moment pairs the token the new home has, and does not store another over it.
  at = "/one";
  s.forget();
  await s.ensure();
  assert.equal(JSON.parse(store.kept.get(`${signin.KEY}:/two`)).token, token.two);
});

test("isPaired checks a token against the deck's scrypt entries, and an older deck's sha256 ones", async (t) => {
  const deckHome = home();
  t.after(() => fs.rmSync(deckHome, { recursive: true, force: true }));
  const [token, older, wrong] = [signin.makeToken(), signin.makeToken(), signin.makeToken()];
  const write = (...pairs) => fs.writeFileSync(path.join(deckHome, "token.hash"), JSON.stringify({ pairs }));
  write(scrypted("vscode-default", token), { label: "vscode-old", sha256: sha(older), paired: 1 });
  assert.deepEqual(await Promise.all([token, older, wrong].map((x) => signin.isPaired(deckHome, x))), [true, true, false]);
  // Settings the deck would refuse are not run: a token.hash could ask scrypt for any amount of memory.
  for (const cost of [{ n: 2 ** 30, r: 8, p: 1 }, { n: 3000, r: 8, p: 1 }, { n: 16384, r: 0, p: 1 }, { n: 16384, r: 8, p: "1" }]) {
    const entry = scrypted("vscode-default", token);
    write({ ...entry, scrypt: { ...entry.scrypt, ...cost } });
    assert.equal(await signin.isPaired(deckHome, token), false, JSON.stringify(cost));
  }
  fs.writeFileSync(path.join(deckHome, "token.hash"), "not json");
  assert.equal(await signin.isPaired(deckHome, token), false);
});

test("a revoked profile is not paired again by itself: Start and repair ask with --unless-revoked, only Reset clears it", async (t) => {
  const deckHome = home();
  t.after(() => fs.rmSync(deckHome, { recursive: true, force: true }));
  // As the deck does: `deck pair --revoke` drops the hash and notes the label; --unless-revoked then refuses it.
  let revokedLabels = [];
  const asked = [];
  const pairWith = async (label, token, options) => {
    asked.push(options);
    if (options.unlessRevoked && revokedLabels.includes(label)) throw new Error(`The sign-in of ${label} was revoked`);
    revokedLabels = revokedLabels.filter((l) => l !== label);
    fs.writeFileSync(path.join(deckHome, "token.hash"), JSON.stringify({ pairs: [scrypted(label, token)], revoked: revokedLabels }));
  };
  const s = signin.create({ secrets: secrets(), home: () => deckHome, label: "vscode-default", pairWith, revokeWith: async () => {} });
  await s.ensure();
  assert.deepEqual(asked, [{ unlessRevoked: true }]);
  revokedLabels = ["vscode-default"];
  fs.writeFileSync(path.join(deckHome, "token.hash"), JSON.stringify({ pairs: [], revoked: revokedLabels }));
  await assert.rejects(s.repair(), /was revoked/);
  await assert.rejects(s.ensure(), /was revoked/);
  assert.equal(await s.paired(), false);
  assert.deepEqual(asked.slice(1), [{ unlessRevoked: true }, { unlessRevoked: true }]);
  await s.reset();
  assert.deepEqual(asked.at(-1), { unlessRevoked: false });
  assert.equal(await s.paired(), true);
  // The spawn: --unless-revoked goes before --json, and never with the token.
  const { spawn, calls } = fakeSpawn();
  const token = signin.makeToken();
  await signin.pair({ spawn, python: "p", cwd: "/", env: {}, label: "vscode-default", token, unlessRevoked: true });
  assert.deepEqual(calls[0].args, ["-m", "deck", "pair", "--label", "vscode-default", "--unless-revoked", "--json"]);
  assert.equal(calls[0].stdin, `${token}\n`);
});

test("model.redact redacts every shared case as deck/redact.py does, and leaves the clean texts alone", () => {
  assert.deepEqual([...new Set(CASES.cases.map((c) => c.kind))].sort(), [...model.REDACTION_KINDS].sort());
  for (const { kind, text, redacted } of CASES.cases) {
    assert.equal(model.redact(text), redacted, kind);
    assert.ok(redacted.includes(`«redacted:${kind}»`), kind);
    assert.equal(model.redact(redacted), redacted, `${kind}: redacting twice changes nothing`);
  }
  for (const text of CASES.clean) assert.equal(model.redact(text), text);
  const token = signin.makeToken();
  assert.equal(model.redact(`said ${token} once`, [token]), "said «redacted:deck-token» once");
  assert.equal(model.redact(undefined), undefined);
});
