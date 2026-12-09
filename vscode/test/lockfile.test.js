// The development dependencies the lockfile installs stay above the versions with a published advisory.
// They come in only through the VS Code test runner, so package.json lifts them with overrides.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const lock = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package-lock.json"), "utf8"));

// The first version of each package past every advisory published against it.
const FLOORS = {
  diff: "8.0.3", // GHSA-73rr-hh4g-fpgx
  "serialize-javascript": "7.1.3", // GHSA-5c6j-r48x-rmvq, GHSA-qj8w-gfj5-8c6v, GHSA-m5mm-p8h7-m29v
  minimatch: "11.0.8", // GHSA-g3hv-75wg-m249, GHSA-c859-jr93-m5j4
  glob: "14.0.6", // GHSA-qxr8-q827-836c, GHSA-c6wh-w8c3-cv3g
};

// A version as its major, minor and patch numbers and its prerelease identifiers. Build metadata,
// after "+", plays no part in which version comes first.
function parse(version) {
  const [core, ...pre] = version.split("+")[0].split("-");
  return { numbers: core.split(".").map(Number), pre: pre.length ? pre.join("-").split(".") : [] };
}

// Orders two prerelease lists as Semantic Versioning does: a release (no list) after any prerelease,
// numeric identifiers by value and before alphanumeric ones, a shorter list before a longer one it begins.
function comparePre(a, b) {
  if (a.length === 0 || b.length === 0) return b.length - a.length;
  for (let i = 0; i < Math.min(a.length, b.length); i++) {
    if (a[i] === b[i]) continue;
    const [na, nb] = [/^\d+$/.test(a[i]), /^\d+$/.test(b[i])];
    if (na && nb) return Number(a[i]) - Number(b[i]);
    if (na !== nb) return na ? -1 : 1;
    return a[i] < b[i] ? -1 : 1;
  }
  return a.length - b.length;
}

function atLeast(version, floor) {
  const [a, b] = [parse(version), parse(floor)];
  for (let i = 0; i < 3; i++) {
    if (a.numbers[i] !== b.numbers[i]) return a.numbers[i] > b.numbers[i];
  }
  return comparePre(a.pre, b.pre) >= 0;
}

// Every copy the lockfile installs, nested ones included, as [where, version].
function installed(name) {
  return Object.entries(lock.packages)
    .filter(([where]) => where === `node_modules/${name}` || where.endsWith(`/node_modules/${name}`))
    .map(([where, entry]) => [where, entry.version]);
}

test("the comparison reads major, minor and patch as numbers", () => {
  assert.ok(atLeast("14.0.10", "14.0.6"));
  assert.ok(atLeast("11.0.8", "11.0.8"));
  assert.ok(!atLeast("10.2.6", "11.0.8"));
  assert.ok(!atLeast("7.1.3-beta.1", "7.1.4"));
});

test("a prerelease sorts below its release, and build metadata does not count", () => {
  assert.ok(!atLeast("7.1.3-beta.1", "7.1.3"));
  assert.ok(!atLeast("7.1.3-beta.1", "7.1.3-beta.2"));
  assert.ok(!atLeast("7.1.3-2", "7.1.3-10"));
  assert.ok(!atLeast("7.1.3-alpha", "7.1.3-alpha.1"));
  assert.ok(atLeast("7.1.3-rc.1", "7.1.3-beta.9"));
  assert.ok(atLeast("7.1.4-beta.1", "7.1.3"));
  assert.ok(atLeast("7.1.3+build.5", "7.1.3"));
});

for (const [name, floor] of Object.entries(FLOORS)) {
  test(`every ${name} the lockfile installs is ${floor} or later`, () => {
    const copies = installed(name);
    assert.ok(copies.length > 0, `the lockfile installs no ${name}`);
    const old = copies.filter(([, version]) => !atLeast(version, floor));
    assert.deepEqual(old, []);
  });
}
