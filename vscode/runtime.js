// The deck the extension carries, in runtime/deck/, and the stable copy of it that the deck runs from:
// <deck home>/runtime/<version>/deck/, with runtime/current linking the version Start last ran (a
// symbolic link, or on Windows a directory junction, which needs no administrator). An
// extension update moves the extension's own folder, so the deck never runs from there. No `vscode`
// import, so `node --test` can check it against temporary folders.
"use strict";

const crypto = require("crypto");
const fs = require("fs");
const path = require("path");

const VERSION = /^[0-9]+\.[0-9]+\.[0-9]+$/;
const LEFTOVER = /^\.(tmp|old|current)-/; // what a copy or a link swap cut short leaves behind
const LEFTOVER_MS = 10 * 60 * 1000;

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

// The version folders to remove: all but `version` and the newest others, `keep` in all.
/** @param {string[]} names @param {string} version @param {number} keep */
function toRemove(names, version, keep = 2) {
  const others = names.filter((name) => VERSION.test(name) && name !== version).sort(compareVersions).reverse();
  return others.slice(Math.max(0, keep - 1));
}

// Point <root>/current at <root>/<version>. Elsewhere a new link is renamed over the old one, so current
// always names some version. Windows refuses that rename while current exists, so there the junction is
// removed and made again; Start does this only with the deck stopped. A junction holds an absolute path.
function pointCurrent(root, version, platform) {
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
    fs.symlinkSync(path.resolve(root, version), current, "junction");
    return current;
  }
  const link = path.join(root, scratchName("current", version));
  fs.symlinkSync(version, link);
  try {
    fs.renameSync(link, current); // replaces the old link in one step
  } catch (error) {
    fs.rmSync(link, { force: true });
    throw error;
  }
  return current;
}

// Copy the carried deck to <root>/<version> unless it is there already, and return that folder. A copy
// goes to a scratch folder first and is renamed into place, so a half-written copy is never run. With
// `start`, the deck is stopped and about to run: a copy that differs from the carried one (a rebuilt
// package of the same version) is replaced, runtime/current is pointed at this version (pointCurrent),
// and all but the two newest versions are removed. Without it, as for doctor, a copy in place is
// used as it is, since a running deck may be reading it.
/** @param {{ bundled: string, root: string, start?: boolean, keep?: number, now?: number, platform?: string }} options */
function prepare({ bundled, root, start = false, keep = 2, now = Date.now(), platform = process.platform }) {
  const version = bundledVersion(bundled);
  fs.mkdirSync(root, { recursive: true, mode: 0o700 });
  const target = path.join(root, version);
  const complete = fs.existsSync(path.join(target, "deck", "__main__.py"));
  if (!complete || (start && !same(bundled, target))) {
    const temp = path.join(root, scratchName("tmp", version));
    try {
      fs.cpSync(bundled, temp, { recursive: true });
      if (fs.existsSync(target)) {
        const old = path.join(root, scratchName("old", version));
        fs.renameSync(target, old);
        fs.rmSync(old, { recursive: true, force: true });
      }
      fs.renameSync(temp, target);
    } catch (error) {
      // Another window may have put the same copy in place first.
      if (!same(bundled, target)) throw error;
    } finally {
      fs.rmSync(temp, { recursive: true, force: true });
    }
  }
  const current = path.join(root, "current");
  if (start) {
    pointCurrent(root, version, platform);
    for (const name of toRemove(fs.readdirSync(root), version, keep)) fs.rmSync(path.join(root, name), { recursive: true, force: true });
    for (const name of fs.readdirSync(root).filter((n) => LEFTOVER.test(n))) {
      const at = path.join(root, name);
      try {
        const seen = fs.lstatSync(at);
        if (now - seen.mtimeMs <= LEFTOVER_MS) continue;
        if (seen.isSymbolicLink()) fs.unlinkSync(at); // rmSync takes a dangling link for nothing there
        else fs.rmSync(at, { recursive: true, force: true });
      } catch {
        // gone already
      }
    }
  }
  return { version, directory: target, current };
}

module.exports = { VERSION, bundledVersion, compareVersions, files, same, toRemove, prepare };
