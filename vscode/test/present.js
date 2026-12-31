// A value a test is about to read, once it is known to be there.
"use strict";

const assert = require("node:assert/strict");

// `value`, unless it is null or undefined: then the test fails and names `what` is missing.
/** @template T @param {T} value @param {string} what @returns {NonNullable<T>} */
function present(value, what) {
  if (value === null || value === undefined) throw new assert.AssertionError({ message: `${what} is missing`, actual: value });
  return value;
}

module.exports = { present };
