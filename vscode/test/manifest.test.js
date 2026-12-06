// The parts of package.json that decide where the extension may run.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const manifest = JSON.parse(fs.readFileSync(path.join(__dirname, "..", "package.json"), "utf8"));

test("the extension runs on the machine of the VS Code window, never a remote one's extension host", () => {
  assert.deepEqual(manifest.extensionKind, ["ui"]);
});

test("an untrusted or virtual workspace does not run the extension", () => {
  assert.deepEqual(manifest.capabilities, { untrustedWorkspaces: { supported: false }, virtualWorkspaces: false });
});

test("the deck URL setting says it must be a loopback URL with a port", () => {
  const url = manifest.contributes.configuration.properties["finkydeck.url"];
  assert.equal(url.scope, "application");
  assert.equal(url.default, "http://127.0.0.1:8770");
  assert.match(url.description, /127\.0\.0\.1.*\[::1\].*localhost.*port/);
});
