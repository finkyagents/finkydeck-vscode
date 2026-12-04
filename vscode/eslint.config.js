// ESLint for the extension. `npm run check` runs it after tsc.
// The extension host and its tests are CommonJS on Node. The webview scripts (media/) and the
// browser harness are classic scripts in a page, where text from the deck or GitHub must never be
// written as HTML: no-unsanitized refuses innerHTML, outerHTML, insertAdjacentHTML and document.write.
const js = require('@eslint/js');
const globals = require('globals');
const noUnsanitized = require('eslint-plugin-no-unsanitized');

const WEBVIEW = ['media/**/*.js', 'test/harness/**/*.js'];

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
    },
  },
];
