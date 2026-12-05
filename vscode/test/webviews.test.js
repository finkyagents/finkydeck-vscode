// npm test: the webviews' files as they sit on disk. The New task form's help says what the form
// accepts, the harness shows the same form VS Code does, and every harness page loads files that exist.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const model = require("../model");

const root = path.join(__dirname, "..");
const harness = path.join(__dirname, "harness");
const read = (/** @type {string} */ file) => fs.readFileSync(file, "utf8");

// The "Choose a workflow" box, as form.js writes it and as the harness's form.html copies it.
function guide(/** @type {string} */ text) {
  const found = /<aside class="guide"[\s\S]*?<\/aside>/.exec(text);
  assert.ok(found, "the form has its workflow guide");
  return found[0];
}

test("the harness's New task form shows the same workflow guide as the extension's", () => {
  assert.equal(guide(read(path.join(harness, "form.html"))), guide(read(path.join(root, "form.js"))));
});

test("the spec example in the form's guide is one the form accepts", () => {
  const spec = /<dt>Spec<\/dt><dd>([\s\S]*?)<\/dd>/.exec(guide(read(path.join(root, "form.js"))));
  assert.ok(spec, "the guide explains Spec");
  const examples = [...spec[1].matchAll(/<code>([^<]*)<\/code>/g)].map((m) => m[1]);
  assert.ok(examples.length, "the Spec help gives an example");
  const project = { name: "app", path: "/src/app", workflows: { spec: "write-spec" } };
  for (const prompt of examples) {
    const { errors } = model.taskForm({ project: "app", kind: "spec", title: "Spec", prompt }, [project]);
    assert.deepEqual(errors, {}, prompt);
  }
});

test("the form's Spec help says the board's Write spec queues the task, not that it fills in the form", () => {
  const spec = /<dt>Spec<\/dt><dd>([\s\S]*?)<\/dd>/.exec(guide(read(path.join(root, "form.js"))));
  assert.ok(spec, "the guide explains Spec");
  assert.doesNotMatch(spec[1], /fills this in/);
  assert.match(spec[1], /Write spec on a board epic queues/);
  // The board sends the phase straight to the deck; it never opens the form.
  assert.match(read(path.join(root, "board.js")), /call\("POST", "\/api\/board\/spec"/);
});

test("the form's Decision help says the board's Decision queues the task, not that it fills in the form", () => {
  const decision = /<dt>Decision<\/dt><dd>([\s\S]*?)<\/dd>/.exec(guide(read(path.join(root, "form.js"))));
  assert.ok(decision, "the guide explains Decision");
  assert.doesNotMatch(decision[1], /fills this in/);
  assert.match(decision[1], /Decision on a board card queues/);
  // After its confirm, the board starts the run with the deck; it never opens the form.
  assert.match(read(path.join(root, "board.js")), /call\("POST", "\/api\/board\/run"/);
});

test("every file a harness page loads is there", () => {
  const pages = fs.readdirSync(harness).filter((name) => name.endsWith(".html"));
  assert.ok(pages.length >= 6, "the harness has its pages");
  for (const page of pages) {
    const html = read(path.join(harness, page));
    const sources = [...html.matchAll(/(?:src|href)="([^"?#]+)"/g)].map((m) => m[1]);
    assert.ok(sources.length, page);
    for (const source of sources) assert.ok(fs.existsSync(path.join(harness, source)), `${page} loads ${source}`);
  }
});

test("every harness page denies <base> and form targets, as the extension's webviews do", () => {
  for (const page of fs.readdirSync(harness).filter((name) => name.endsWith(".html"))) {
    const found = /<meta http-equiv="Content-Security-Policy" content="([^"]*)">/.exec(read(path.join(harness, page)));
    assert.ok(found, `${page} sets a Content-Security-Policy`);
    const directives = found[1].split(";").map((part) => part.trim());
    for (const directive of ["default-src 'none'", "base-uri 'none'", "form-action 'none'"]) {
      assert.ok(directives.includes(directive), `${page} has ${directive}`);
    }
  }
});

test("the harness's saved deck answers stay out of git", () => {
  const ignored = read(path.join(root, "..", ".gitignore")).split("\n").map((line) => line.trim());
  assert.ok(ignored.includes("vscode/test/harness/zz-*.json"));
});
