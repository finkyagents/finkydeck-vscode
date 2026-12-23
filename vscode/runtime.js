// The deck the extension carries, in runtime/deck/, and the stable copy of it that the deck runs from:
// <deck home>/runtime/<version>/deck/, or <version>-<random>/ beside it while a program holds that folder (place),
// with runtime/current linking the version Start last ran (a
// symbolic link, or on Windows a directory junction, which needs no administrator). An
// extension update moves the extension's own folder, so the deck never runs from there. No `vscode`
// import, so `node --test` can check it against temporary folders.
"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const VERSION = /^[0-9]+\.[0-9]+\.[0-9]+$/;
// A copy's folder: its version, and for one put beside a held folder a name of its own after it.
const COPY = /^([0-9]+\.[0-9]+\.[0-9]+)(-[0-9a-f]{8})?$/;
// How Windows refuses to rename a folder that is a program's working folder, or that holds a file a program has open.
const HELD = ["EBUSY", "EPERM"];
const RETRY_MS = 3000; // how long a held folder is tried again: a virus scanner, say, soon lets go
const RETRY_EVERY = 200;
const LEFTOVER = /^\.(tmp|old|current)-/; // what a copy or a link swap cut short leaves behind
const LEFTOVER_MS = 10 * 60 * 1000;
const CLAIM = "starting"; // <root>/starting: which window's Start has the copies now (claim)

// The version runtime/deck/VERSION names.
function bundledVersion(bundled) {
  const version = fs.readFileSync(path.join(bundled, "deck", "VERSION"), "utf8").trim();
  if (!VERSION.test(version)) throw new Error(`${bundled}/deck/VERSION holds ${JSON.stringify(version.slice(0, 40))}, not a version`);
  return version;
}

function compareVersions(a, b) {
  const [x, y] = [a, b].map((v) => v.split(".").map(Number));
  return x[0] - y[0] || x[1] - y[1] || x[2] - y[2];
}

// Every file under a folder, as relative paths, sorted.
function files(folder, under = "") {
  return fs.readdirSync(path.join(folder, under), { withFileTypes: true })
    .flatMap((entry) => entry.isDirectory() ? files(folder, path.join(under, entry.name))
                                            : entry.isFile() ? [path.join(under, entry.name)] : ["?" + entry.name])
    .sort();
}

// Whether two folders hold the same files with the same bytes. The deck is a few hundred KB.
function same(a, b) {
  try {
    const [left, right] = [files(a), files(b)];
    return left.length === right.length && left.every((name, i) => name === right[i]
      && fs.readFileSync(path.join(a, name)).equals(fs.readFileSync(path.join(b, name))));
  } catch {
    return false;
  }
}

function scratchName(kind, version) {
  return `.${kind}-${version}-${process.pid}-${crypto.randomBytes(4).toString("hex")}`;
}

function versionOf(name) {
  const found = COPY.exec(name);
  return found ? found[1] : null;
}

// The copies' folders to remove once `chosen` is the one in use: every other copy of its version, and all but the
// newest other ones, so that `keep` stay in all.
/** @param {string[]} names @param {string} chosen @param {number} keep */
function toRemove(names, chosen, keep = 2) {
  const copies = names.filter((name) => versionOf(name) && name !== chosen);
  const others = copies.filter((name) => versionOf(name) !== versionOf(chosen))
    .sort((a, b) => compareVersions(versionOf(a), versionOf(b))).reverse();
  return [...copies.filter((name) => !others.includes(name)), ...others.slice(Math.max(0, keep - 1))];
}

// Rename a folder, trying again for `retryMs` while a program holds it.
async function move(from, to, retryMs) {
  for (const until = Date.now() + retryMs; ;) {
    try {
      return fs.renameSync(from, to);
    } catch (error) {
      if (!HELD.includes(error.code) || Date.now() >= until) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, Math.min(RETRY_EVERY, retryMs)));
  }
}

// Delete a scratch folder. What is held stays, and a later start removes it as a leftover.
function discard(folder) {
  try {
    fs.rmSync(folder, { recursive: true, force: true });
  } catch {
    // held
  }
}

// Remove a copy's folder. It is renamed first, which Windows refuses while a program holds anything in it: then it
// stays whole for a later start, rather than half deleted.
function remove(root, name) {
  const old = path.join(root, scratchName("old", name));
  try {
    fs.renameSync(path.join(root, name), old);
  } catch {
    return;
  }
  discard(old);
}

// Put `temp` in place as `target`, and what was there away. The old folder goes back when the new one cannot follow it.
async function replace(root, temp, target, retryMs) {
  if (!fs.existsSync(target)) return move(temp, target, retryMs);
  const old = path.join(root, scratchName("old", path.basename(target)));
  await move(target, old, retryMs);
  try {
    await move(temp, target, retryMs);
  } catch (error) {
    try {
      fs.renameSync(old, target);
    } catch {
      // another window put a copy there, or the old one is held now: a later start removes it as a leftover
    }
    throw error;
  }
  discard(old);
}

// Copy the carried deck to <root>/<version>, or beside it when a program holds that folder, and return the copy's
// name. It goes to a scratch folder first and is renamed into place, so a half-written copy is never run.
async function place(bundled, root, version, retryMs) {
  const target = path.join(root, version);
  const temp = path.join(root, scratchName("tmp", version));
  try {
    fs.cpSync(bundled, temp, { recursive: true });
    try {
      await replace(root, temp, target, retryMs);
      return version;
    } catch (error) {
      if (same(bundled, target)) return version; // another window put the same copy in place first
      if (!HELD.includes(error.code)) throw error;
    }
    const beside = `${version}-${crypto.randomBytes(4).toString("hex")}`;
    try {
      await move(temp, path.join(root, beside), retryMs);
      return beside;
    } catch (error) {
      if (!HELD.includes(error.code)) throw error;
      throw new Error(`the deck's folder ${target} could not be replaced, because a program still uses it. ` +
                      "Close the terminals and programs that use it, or restart the computer, then Start again.", { cause: error });
    }
  } finally {
    discard(temp);
  }
}

// The copy of `version` that is there to use, by its folder's name, or null. For a start, one that holds what the
// extension carries; else the one current names, or any whole one, since a running deck may be reading it.
function placed(bundled, root, version, start) {
  const copies = fs.readdirSync(root).filter((name) => versionOf(name) === version).sort(); // <version> itself comes first
  if (start) return copies.find((name) => same(bundled, path.join(root, name))) || null;
  const whole = copies.filter((name) => fs.existsSync(path.join(root, name, "deck", "__main__.py")));
  let used = "";
  try {
    used = path.basename(fs.realpathSync(path.join(root, "current")));
  } catch {
    // no start has linked one yet
  }
  return whole.includes(used) ? used : whole[0] || null;
}

// Point <root>/current at the copy <root>/<name>. Elsewhere a new link is renamed over the old one, so current
// always names some copy. Windows refuses that rename while current exists, so there the junction is
// removed and made again; Start does this only with the deck stopped. A junction holds an absolute path.
function pointCurrent(root, name, platform) {
  const current = path.join(root, "current");
  if (platform === "win32") {
    let seen = null;
    try {
      seen = fs.lstatSync(current);
    } catch {
      // nothing there yet
    }
    if (seen && !seen.isSymbolicLink()) throw new Error(`${current} is not the link FinkyDeck makes. Remove it, then Start again.`);
    if (seen) fs.unlinkSync(current); // removes the junction, never what it points at
    fs.symlinkSync(path.resolve(root, name), current, "junction");
    return current;
  }
  const link = path.join(root, scratchName("current", name));
  fs.symlinkSync(name, link);
  try {
    fs.renameSync(link, current); // replaces the old link in one step
  } catch (error) {
    fs.rmSync(link, { force: true });
    throw error;
  }
  return current;
}

// What a claim holds, and whether the window that made it is gone: its process has ended, or it is too old to be a
// Start's, as its pid may be another program's by now. Null when there is no claim.
function claimed(file) {
  try {
    const text = fs.readFileSync(file, "utf8"), pid = Number.parseInt(text, 10);
    let gone = Date.now() - fs.statSync(file).mtimeMs > LEFTOVER_MS;
    if (!gone && pid && pid !== process.pid) {
      try {
        process.kill(pid, 0);
      } catch (error) {
        gone = error.code === "ESRCH";
      }
    }
    return { text, gone };
  } catch {
    return null;
  }
}

// Take the copies under <root> for one Start, from before it picks one until its deck runs or has failed: a Start in
// another window would replace or remove the copy this one is about to run. Waits up to `waitMs` for that one.
// Returns what gives them back, or null when the other Start still has them.
/** @param {string} root @param {number} waitMs @returns {Promise<(() => void) | null>} */
async function claim(root, waitMs) {
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const file = path.join(root, CLAIM);
  const mine = `${process.pid} ${crypto.randomBytes(8).toString("hex")}\n`;
  for (const until = Date.now() + waitMs; ;) {
    try {
      fs.writeFileSync(file, mine, { flag: "wx", mode: 0o600 });
      return () => {
        const now = claimed(file);
        if (now && now.text === mine) discard(file);
      };
    } catch (error) {
      const seen = claimed(file);
      if (seen && seen.gone && dropClaim(root, file, seen.text)) continue;
      if (seen && Date.now() >= until) return null;
      // Windows refuses a claim that is just being removed. Any other refusal is no other window's doing.
      if (!seen && error.code !== "EEXIST" && (!HELD.includes(error.code) || Date.now() >= until)) throw error;
    }
    await new Promise((resolve) => setTimeout(resolve, RETRY_EVERY));
  }
}

// Remove the claim of a window that is gone. It is moved aside first: when another window did the same and has made
// its own claim since, that one is put back.
function dropClaim(root, file, text) {
  const aside = path.join(root, scratchName("old", CLAIM));
  try {
    fs.renameSync(file, aside);
    if (fs.readFileSync(aside, "utf8") !== text) fs.copyFileSync(aside, file, fs.constants.COPYFILE_EXCL);
  } catch {
    return false; // another window has it
  } finally {
    discard(aside);
  }
  return true;
}

// The carried deck's copy under <root>, made unless it is there already (place), and its folder. With `start`, the
// deck is stopped and about to run: a copy that differs from the carried one (a rebuilt package of the same
// version) is replaced, runtime/current is pointed at the copy (pointCurrent), and all but the copy and the newest
// other version are removed, a held one on a later start. The caller holds the claim then. Without it, as for doctor, a copy in place is used as
// it is, since a running deck may be reading it.
/** @param {{ bundled: string, root: string, start?: boolean, keep?: number, now?: number, platform?: string, retryMs?: number }} options */
async function prepare({ bundled, root, start = false, keep = 2, now = Date.now(), platform = process.platform, retryMs = RETRY_MS }) {
  const version = bundledVersion(bundled);
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const name = placed(bundled, root, version, start) || await place(bundled, root, version, retryMs);
  const current = path.join(root, "current");
  if (start) {
    pointCurrent(root, name, platform);
    for (const other of toRemove(fs.readdirSync(root), name, keep)) remove(root, other);
    for (const name of fs.readdirSync(root).filter((n) => LEFTOVER.test(n))) {
      const at = path.join(root, name);
      try {
        const seen = fs.lstatSync(at);
        if (now - seen.mtimeMs <= LEFTOVER_MS) continue;
        if (seen.isSymbolicLink()) fs.unlinkSync(at); // rmSync takes a dangling link for nothing there
        else fs.rmSync(at, { recursive: true, force: true });
      } catch {
        // gone already, or held: the next start tries again
      }
    }
  }
  return { version, directory: path.join(root, name), current };
}

module.exports = { VERSION, bundledVersion, compareVersions, files, same, toRemove, claim, prepare };
