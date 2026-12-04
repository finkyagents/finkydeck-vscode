// The deck's sign-in, on VS Code's side. The extension makes the token (32 random bytes, base64url) and
// keeps it only in memory and in VS Code's SecretStorage, which the OS keychain protects. The deck keeps
// only its sha256, in <home>/token.hash, under this profile's label: `python -m deck pair` puts it there,
// reading the token on standard input, never from its arguments or environment. The token never goes to
// settings, globalState, a log, an Output channel or a webview.
// No `vscode` import: SecretStorage and the pair command are passed in, so `node --test` can check it.
"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const KEY = "finkydeck.token"; // + ":" + the deck's home: a token per deck home
const TOKEN = /^[A-Za-z0-9_-]{43,128}$/; // what the deck pairs
const LABEL = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/;
const REPAIR_MS = 30000; // a refused sign-in pairs again at most this often

function makeToken() {
  return crypto.randomBytes(32).toString("base64url");
}

function digest(token) {
  return crypto.createHash("sha256").update(token).digest("hex");
}

// This VS Code profile, as the label its token is paired under: the folder its global storage is in
// (…/User/globalStorage/<extension> for the default profile, …/User/profiles/<id>/globalStorage/<extension>).
/** @param {string} globalStorage */
function profileLabel(globalStorage) {
  const folder = path.basename(path.dirname(path.dirname(globalStorage)));
  return `vscode-${folder === "User" ? "default" : folder}`.replace(/[^A-Za-z0-9_.-]/g, "-").slice(0, 64);
}

// The hashes <home>/token.hash pairs; none when there is no such file or it cannot be read. Not secret.
/** @param {string} home @returns {string[]} */
function pairedHashes(home) {
  try {
    /** @type {any} */
    const parsed = JSON.parse(fs.readFileSync(path.join(home, "token.hash"), "utf8"));
    return Array.isArray(parsed.pairs) ? parsed.pairs.filter((p) => p && typeof p.sha256 === "string").map((p) => p.sha256) : [];
  } catch {
    return [];
  }
}

/** @param {string} home @param {string} token */
function isPaired(home, token) {
  return pairedHashes(home).includes(digest(token));
}

// `python -m deck pair --label <label> --json` with the token on standard input. Its arguments and
// environment are the caller's and carry no token: the test checks the spawn. Resolves the deck's answer.
// unlessRevoked (the extension pairing by itself) adds --unless-revoked: the deck then refuses a label that
// `deck pair --revoke` dropped. Only Reset sign-in, which the owner asks for, pairs without it.
/**
 * @param {{ spawn: any, python: string, cwd: string, env: Record<string, string | undefined>, label: string,
 *           token: string, unlessRevoked?: boolean, timeout?: number }} options
 * @returns {Promise<any>}
 */
function pair({ spawn, python, cwd, env, label, token, unlessRevoked = false, timeout = 30000 }) {
  if (!LABEL.test(label)) return Promise.reject(new Error(`${label} is not a label the deck pairs`));
  if (!TOKEN.test(token)) return Promise.reject(new Error("That is not a token the deck pairs"));
  const args = ["pair", "--label", label, ...(unlessRevoked ? ["--unless-revoked"] : []), "--json"];
  return command({ spawn, python, cwd, env, timeout, args, input: `${token}\n` });
}

/** @param {{ spawn: any, python: string, cwd: string, env: Record<string, string | undefined>, label: string, timeout?: number }} options */
function revoke({ spawn, python, cwd, env, label, timeout = 30000 }) {
  if (!LABEL.test(label)) return Promise.reject(new Error(`${label} is not a label the deck pairs`));
  return command({ spawn, python, cwd, env, timeout, args: ["pair", "--revoke", label, "--json"], input: "" });
}

/** @returns {Promise<any>} */
function command({ spawn, python, cwd, env, timeout, args, input }) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, ["-m", "deck", ...args], { cwd, env, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
    let out = "", err = "";
    const timer = setTimeout(() => child.kill("SIGKILL"), timeout);
    child.stdout.on("data", (chunk) => { out += chunk; });
    child.stderr.on("data", (chunk) => { err += chunk; });
    child.on("error", (error) => { clearTimeout(timer); reject(error); });
    child.on("close", (code) => {
      clearTimeout(timer);
      /** @type {any} */
      let said = null;
      try {
        said = JSON.parse(out);
      } catch {
        // not the deck's JSON: the command did not run
      }
      if (code === 0 && said && said.ok) resolve(said);
      else reject(new Error(said && typeof said.error === "string" ? said.error
                            : `\`deck ${args[0]}\` failed: ${(err || out).trim().slice(-400) || `exit code ${code}`}`));
    });
    child.stdin.end(input);
  });
}

/**
 * The window's sign-in.
 * @param {{ secrets: { get: (key: string) => Thenable<string | undefined>, store: (key: string, value: string) => Thenable<void>,
 *           delete: (key: string) => Thenable<void> },
 *           home: () => string, label: string, pairWith: (label: string, token: string, options: { unlessRevoked: boolean }) => Promise<any>,
 *           revokeWith: (label: string) => Promise<any> }} wiring
 */
function create({ secrets, home, label, pairWith, revokeWith }) {
  /** @type {Map<string, { token: string, label: string } | null>} */
  const cache = new Map();
  let worked = null; // the bearer the deck last accepted
  let repaired = 0;

  /** @returns {Promise<{ token: string, label: string } | null>} */
  async function stored() {
    const at = home();
    if (!cache.has(at)) {
      /** @type {any} */
      let entry = null;
      try {
        entry = JSON.parse((await secrets.get(`${KEY}:${at}`)) || "null");
      } catch {
        entry = null;
      }
      cache.set(at, entry && typeof entry.token === "string" && /^[A-Za-z0-9_-]{8,128}$/.test(entry.token)
        && typeof entry.label === "string" && LABEL.test(entry.label) ? { token: entry.token, label: entry.label } : null);
    }
    return cache.get(home());
  }

  async function save(entry) {
    await secrets.store(`${KEY}:${home()}`, JSON.stringify(entry));
    cache.set(home(), entry);
  }

  // The tokens to sign in with: this window's, when it has one.
  /** @returns {Promise<string[]>} */
  async function bearers() {
    const entry = await stored();
    const found = [entry && entry.token].filter(Boolean);
    if (worked && found.includes(worked)) return [worked, ...found.filter((t) => t !== worked)];
    return [...new Set(found)];
  }

  // This window's token, made and kept if there is none, paired with the deck's home unless it already is.
  // It runs at Start, or when the deck refuses every token this window has. Neither was asked for, so a profile
  // whose sign-in `deck pair --revoke` took away is refused: only Reset sign-in pairs it again.
  async function ensure() {
    let entry = await stored();
    if (!entry) {
      entry = { token: makeToken(), label };
      await save(entry);
    }
    if (!isPaired(home(), entry.token)) await pairWith(entry.label, entry.token, { unlessRevoked: true });
    return { label: entry.label, paired: true };
  }

  // After a refusal: pair again when the deck's home does not hold this window's token, at most every
  // REPAIR_MS. Returns whether it paired, so the caller tries once more.
  async function repair() {
    if (Date.now() - repaired < REPAIR_MS) return false;
    repaired = Date.now();
    const entry = await stored();
    if (entry && isPaired(home(), entry.token)) return false;
    await ensure();
    return true;
  }

  // Reset sign-in: a new token, paired under this profile's label, which replaces the old hash at once and
  // clears a revocation, since the owner asked for it. A token kept under another label (an older build's)
  // has that label revoked.
  async function reset() {
    const old = await stored();
    const entry = { token: makeToken(), label };
    await pairWith(entry.label, entry.token, { unlessRevoked: false });
    await save(entry);
    worked = null;
    if (old && old.label !== entry.label) {
      try {
        await revokeWith(old.label);
      } catch {
        // not paired any more: nothing to revoke
      }
    }
    return { label: entry.label };
  }

  return {
    bearers, ensure, repair, reset,
    // Store a given token, as the integration tests do with their fake one.
    store: (token) => save({ token, label }),
    accepted: (token) => { worked = token; },
    // Another window changed the secret: read it again on the next call.
    forget: () => { cache.clear(); worked = null; },
    // Whether this window's token is in the deck home's token.hash. Not secret.
    paired: async () => { const entry = await stored(); return Boolean(entry && isPaired(home(), entry.token)); },
  };
}

module.exports = { create, pair, revoke, profileLabel, pairedHashes, isPaired, digest, makeToken, KEY, TOKEN };
