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

// One rule's declarations in a stylesheet, as written: `selector { ... }` on a line of its own.
function rule(/** @type {string} */ css, /** @type {string} */ selector) {
  const found = new RegExp(`^${selector.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")} \\{([^}]*)\\}`, "m").exec(css);
  assert.ok(found, `${selector} has a rule`);
  return found[1];
}

test("a board card's top line shortens a long repository name on a row of its own, and cuts neither kind nor priority", () => {
  const css = read(path.join(root, "media", "board.css"));
  const top = rule(css, ".bcard-top");
  // Only a flex line that wraps gives a long name its own row; without it the rules below squeeze the name to nothing.
  assert.match(top, /display: flex/);
  assert.match(top, /flex-wrap: wrap/);
  assert.match(top, /min-width: 0/, "the line is no wider than its card");
  const repo = rule(css, ".bcard-top .repo");
  assert.match(repo, /min-width: 0/, "the name can shrink below its text's width");
  assert.match(repo, /overflow: hidden/, "the name's overflow is cut off at the ellipsis");
  assert.match(repo, /text-overflow: ellipsis/);
  assert.match(repo, /white-space: nowrap/);
  assert.match(rule(css, ".bcard-top .priority"), /flex: none/, "the priority never shrinks");
  // The shortened name can still be read in full on hover, and in the card's drawer.
  assert.match(read(path.join(root, "media", "board.js")), /el\("span", \{ class: "repo", title: row\.repo,/);
});

test("a card's area is one short chip, cut at an ellipsis however long the name, in no colour of its own", () => {
  const area = rule(read(path.join(root, "media", "board.css")), ".bcard-top .area");
  // The kit's chip is a flex box, which would cut its text with no ellipsis.
  assert.match(area, /display: inline-block/);
  assert.match(area, /min-width: 0/);
  assert.match(area, /max-width: min\(100%, \d+em\)/);
  assert.doesNotMatch(area, /color|background/);
  const chip = rule(read(path.join(root, "media", "ui.css")), ".chip");
  for (const cut of [/overflow: hidden/, /text-overflow: ellipsis/, /white-space: nowrap/]) assert.match(chip, cut);
});

test("many applied selections, and many areas set aside, scroll rather than push the cards off the page", () => {
  const css = read(path.join(root, "media", "board.css"));
  for (const selector of [".applied-chips", ".aside-text"]) {
    const list = rule(css, selector);
    assert.match(list, /max-height: \d+px/, selector);
    assert.match(list, /overflow-y: auto/, selector);
  }
});

test("a card's one-line status cuts its state short and leaves out the pull request or people that do not fit", () => {
  const css = read(path.join(root, "media", "board.css"));
  const line = rule(css, ".bcard-status[data-single]");
  // A line that wraps inside a height of one row hides what did not fit beside the state.
  assert.match(line, /max-height:/);
  assert.match(line, /overflow: hidden/);
  const state = rule(css, ".bcard-status[data-single] .state span");
  assert.match(state, /white-space: nowrap/);
  assert.match(state, /text-overflow: ellipsis/);
});

test("compact spacing sets only distances, so that a card says the same in both", () => {
  const css = read(path.join(root, "media", "board.css"));
  const rules = [...css.matchAll(/^\.board\[data-compact\][^{]*\{([^}]*)\}/gm)].flatMap(([, body]) => body.split(";").map((line) => line.split(":")[0].trim()).filter(Boolean));
  assert.ok(rules.length);
  assert.deepEqual(rules.filter((name) => !/^(gap|padding|margin|margin-bottom|min-height|line-height)$/.test(name)), []);
});

test("the deck's notice about a board passes from the extension to the board, which shows it as a note, not an error", () => {
  assert.match(read(path.join(root, "board.js")), /notice: typeof data\.notice === "string" \? data\.notice : ""/);
  assert.match(read(path.join(harness, "harness.js")), /partial: boardPartial === true/);
  assert.match(read(path.join(harness, "harness.js")), /notice: typeof boardNotice === "string" \? boardNotice : ""/);
  assert.match(read(path.join(root, "media", "board.js")),
               /shown\.notice \? el\("div", \{ class: "callout notice", "data-tone": "ask", role: "status" \}, icon\("info"\), el\("p", \{ text: shown\.notice \}\)\) : null/);
});

test("the new-issue form offers Priority only on a board that has Priority options", () => {
  const board = read(path.join(root, "media", "board.js"));
  assert.match(board, /shown\.fields\.priority\.length\s*\?\s*field\("priority", "Priority", select\(\[\["", "None"\], \.\.\.shown\.fields\.priority\.map/);
  assert.equal((board.match(/field\("priority", "Priority"/g) || []).length, 1, "the form has one Priority selector");
});
