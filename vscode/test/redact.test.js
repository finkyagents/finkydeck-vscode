// node --test vscode/test/*.test.js: the redaction the extension shares with the deck (model.redact).
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const crypto = require("node:crypto");
const model = require("../model");
const redactCases = require("./redact-cases");

const CASES = redactCases.load();

test("model.redact redacts every shared case as deck/redact.py does, and leaves the clean texts alone", () => {
  assert.deepEqual([...new Set(CASES.cases.map((c) => c.kind))].sort(), [...model.REDACTION_KINDS].sort());
  for (const { kind, text, redacted } of CASES.cases) {
    assert.equal(model.redact(text), redacted, kind);
    assert.ok(redacted.includes(`«redacted:${kind}»`), kind);
    assert.equal(model.redact(redacted), redacted, `${kind}: redacting twice changes nothing`);
  }
  for (const text of CASES.clean) assert.equal(model.redact(text), text);
  const token = crypto.randomBytes(32).toString("base64url");
  assert.equal(model.redact(`said ${token} once`, [token]), "said «redacted:deck-token» once");
  assert.equal(model.redact(undefined), undefined);
});

test("a case text stored in pieces is read joined, and anything else in its place is refused", () => {
  assert.equal(redactCases.joined(["ab", "", "cd"]), "abcd");
  assert.equal(redactCases.joined("plain"), "plain");
  for (const bad of [null, 7, ["a", 1], { text: "a" }]) assert.throws(() => redactCases.joined(bad), TypeError, JSON.stringify(bad));
});

test("the case file holds no token-shaped value whole; the joined cases do", () => {
  const raw = require("node:fs").readFileSync(require("node:path").join(__dirname, "redact-cases.json"), "utf8");
  const shapes = [/BEGIN [A-Z ]*PRIVATE KEY/, /gh[pos]_[A-Za-z0-9]{20}/, /github_pat_\w{20}/, /sk-(ant-|proj-)?[A-Za-z0-9]{20}/,
                  /AKIA[A-Z0-9]{16}/, /xoxb-\d/, /AIza[\w-]{20}/, /eyJ[\w-]+\.eyJ/];
  const texts = CASES.cases.map((c) => c.text).join("\n");
  for (const shape of shapes) {
    assert.doesNotMatch(raw, shape);
    assert.match(texts, shape);
  }
});
