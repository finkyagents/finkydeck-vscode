// ESLint for the extension. `npm run check` runs it after tsc.
// The extension host and its tests are CommonJS on Node. The webview scripts (media/) and the
// browser harness are classic scripts in a page, where text from the deck or GitHub must never be
// written as HTML: no-unsanitized refuses innerHTML, outerHTML, insertAdjacentHTML and document.write.
const js = require('@eslint/js');
const globals = require('globals');
const noUnsanitized = require('eslint-plugin-no-unsanitized');

const WEBVIEW = ['media/**/*.js', 'test/harness/**/*.js'];

// no-unsanitized finds a sink only by its name as an identifier, and checks only the first argument
// of document.write. These refuse the forms it lets through: a sink named by a quoted string, and
// anything but a literal after the first argument of document.write or writeln.
/** @param {string} names a regex alternation @returns {string[]} the two ways to quote a computed key */
const quoted = (names) => [
  `[property.value=/^(${names})$/]`,
  `[property.quasis.0.value.cooked=/^(${names})$/]`,
];
const HIDDEN_WRITES = [
  ...quoted('innerHTML|outerHTML').map((key) => ({
    selector: `AssignmentExpression > MemberExpression.left[computed=true]${key}`,
    message: 'Writing HTML through a quoted property name is refused; use textContent.',
  })),
  ...quoted('insertAdjacentHTML|write|writeln').map((key) => ({
    selector: `CallExpression > MemberExpression.callee[computed=true]${key}`,
    message: 'Calling an HTML-writing method by a quoted name is refused; build nodes instead.',
  })),
  {
    selector:
      "CallExpression[callee.object.name='document'][callee.property.name=/^write(ln)?$/]" +
      ' > .arguments:not(:first-child):not(Literal)',
    message: 'document.write takes only literal text after its first argument.',
  },
];

module.exports = [
  // The test VS Code is downloaded into .vscode-test/; out/ is build output.
  { ignores: ['.vscode-test/', 'out/'] },
  js.configs.recommended,
  {
    rules: {
      // `{ dropped, ...rest }` is how the model copies an object without a key.
      'no-unused-vars': ['error', { ignoreRestSiblings: true }],
      // A command's error is redacted into a new Error on purpose; its cause would keep what was removed.
      'preserve-caught-error': 'off',
    },
  },
  {
    files: ['**/*.js'],
    ignores: WEBVIEW,
    languageOptions: { sourceType: 'commonjs', globals: { ...globals.node } },
  },
  {
    files: ['**/*.mjs'],
    languageOptions: { sourceType: 'module', globals: { ...globals.node } },
  },
  {
    files: ['test/integration/**/*.js'],
    languageOptions: { globals: { ...globals.mocha } },
  },
  {
    files: WEBVIEW,
    plugins: { 'no-unsanitized': noUnsanitized },
    languageOptions: {
      sourceType: 'script',
      globals: { ...globals.browser, acquireVsCodeApi: 'readonly' },
    },
    rules: {
      'no-unsanitized/method': 'error',
      'no-unsanitized/property': 'error',
      'no-restricted-syntax': ['error', ...HIDDEN_WRITES],
    },
  },
];
