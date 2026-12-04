// The redaction cases both suites share, from redact-cases.json. A text stored as a list of pieces is
// joined here, so the file never holds a token-shaped value whole.
"use strict";

const fs = require("node:fs");
const path = require("node:path");

/** @typedef {{ kind: string, text: string, redacted: string }} RedactCase */

/** @param {unknown} value @returns {string} */
function joined(value) {
  if (typeof value === "string") return value;
  if (Array.isArray(value) && value.every((piece) => typeof piece === "string")) return value.join("");
  throw new TypeError(`a redact case text is a string or a list of strings, not ${JSON.stringify(value)}`);
}

/** @returns {{ cases: RedactCase[], clean: string[] }} */
function load(file = path.join(__dirname, "redact-cases.json")) {
  const raw = JSON.parse(fs.readFileSync(file, "utf8"));
  return {
    cases: raw.cases.map((c) => ({ kind: c.kind, text: joined(c.text), redacted: joined(c.redacted) })),
    clean: raw.clean.map(joined),
  };
}

module.exports = { joined, load };
