// The lint config: webview scripts may not write HTML from a string, and each part of the
// extension lints against the globals of the place it runs.
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const { ESLint } = require('eslint');

const eslint = new ESLint({ cwd: path.join(__dirname, '..') });

/** @param {string} code @param {string} filePath @returns {Promise<string[]>} the rules it breaks */
async function rules(code, filePath) {
  const [result] = await eslint.lintText(code, { filePath, warnIgnored: true });
  return result.messages.map((m) => m.ruleId || m.message);
}

/** @param {string} code @param {string} filePath @returns {Promise<string[][]>} each rule it breaks, with its severity */
async function findings(code, filePath) {
  const [result] = await eslint.lintText(code, { filePath, warnIgnored: true });
  return result.messages.map((m) => [m.ruleId || m.message, m.severity === 2 ? 'error' : 'warning']);
}

// Webview scripts are classic scripts: each wraps itself in a function, as these do.
const UNSAFE = [
  ['document.body.innerHTML = x;', 'no-unsanitized/property'],
  ['document.body.outerHTML = x;', 'no-unsanitized/property'],
  ["document.body.insertAdjacentHTML('beforeend', x);", 'no-unsanitized/method'],
  ['document.write(x);', 'no-unsanitized/method'],
  // A quoted name hides the write from no-unsanitized, which looks for the name as an identifier.
  ["document.body['innerHTML'] = x;", 'no-restricted-syntax'],
  ['document.body["outerHTML"] += x;', 'no-restricted-syntax'],
  ['document.body[`innerHTML`] = x;', 'no-restricted-syntax'],
  ["document.body['insertAdjacentHTML']('beforeend', x);", 'no-restricted-syntax'],
  ["document['write'](x);", 'no-restricted-syntax'],
  // no-unsanitized checks only the first argument of document.write and writeln.
  ["document.write('<p>', x);", 'no-restricted-syntax'],
  ["document.writeln('<p>', '</p>', x);", 'no-restricted-syntax'],
];

for (const [line, rule] of UNSAFE) {
  test(`a webview script may not run ${line}`, async () => {
    const code = `(function (x) { ${line} })(window.name);\n`;
    assert.deepEqual(await findings(code, 'media/scratch.js'), [[rule, 'error']]);
  });
}

test('a webview script may still write fixed text with document.write', async () => {
  const code = "(function () { document.write('<p>', 'fixed</p>'); })();\n";
  assert.deepEqual(await rules(code, 'media/scratch.js'), []);
});

test('a webview script may write text, with the browser and webview globals', async () => {
  const code = '"use strict";\n(function () { const vscode = acquireVsCodeApi(); document.body.textContent = String(vscode.getState()); })();\n';
  assert.deepEqual(await rules(code, 'media/scratch.js'), []);
});

test('the browser harness lints as a webview script', async () => {
  const code = '(function (x) { document.body.innerHTML = x; })(window.name);\n';
  assert.deepEqual(await findings(code, 'test/harness/scratch.js'), [['no-unsanitized/property', 'error']]);
});

test('an extension file has the Node and CommonJS globals, and not the browser ones', async () => {
  const code = "const fs = require('node:fs');\nmodule.exports = { read: () => fs.readFileSync(__filename, 'utf8') };\n";
  assert.deepEqual(await rules(code, 'scratch.js'), []);
  assert.deepEqual(await rules('module.exports = () => document.title;\n', 'scratch.js'), ['no-undef']);
});

test('the recommended rules apply to the extension and its tests', async () => {
  assert.deepEqual(await rules('const unused = 1;\n', 'scratch.js'), ['no-unused-vars']);
  assert.deepEqual(await rules('const unused = 1;\n', 'test/scratch.test.js'), ['no-unused-vars']);
});
