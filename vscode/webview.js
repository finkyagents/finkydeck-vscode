// The HTML every deck webview starts from: a CSP that allows only the extension's own media/ files
// (styles, the codicon font) and scripts carrying this page's nonce, with no <base> and no form
// target, then the shared kit (ui.css, codicon.css, ui.js) ahead of the view's own files.
"use strict";

const crypto = require("crypto");
const vscode = require("vscode");

// The options every deck webview is created with: scripts on, and nothing but media/ to load.
function options(media) {
  return { enableScripts: true, localResourceRoots: [media] };
}

// The icon of every deck webview's tab, one file for light themes and one for dark. VS Code draws it as an image,
// where the currentColor of the Activity Bar's deck.svg is always black.
function icon(media) {
  return { light: vscode.Uri.joinPath(media, "deck-light.svg"), dark: vscode.Uri.joinPath(media, "deck-dark.svg") };
}

/**
 * @param {vscode.Webview} webview @param {vscode.Uri} media
 * @param {{ title: string, styles?: string[], scripts?: string[], body: string }} page
 *   body is fixed markup written here, never text from the deck.
 */
function html(webview, media, { title, styles = [], scripts = [], body }) {
  const nonce = crypto.randomBytes(16).toString("base64");
  const asset = (name) => webview.asWebviewUri(vscode.Uri.joinPath(media, name)).toString();
  // default-src does not cover base-uri or form-action, so both are denied here by name: no <base>
  // can redirect the page's relative URLs, and no form posts anywhere; forms are handled in script.
  const csp = [`default-src 'none'`, `base-uri 'none'`, `form-action 'none'`, `style-src ${webview.cspSource}`,
               `font-src ${webview.cspSource}`, `img-src ${webview.cspSource}`, `script-src 'nonce-${nonce}'`].join("; ");
  const links = ["codicon.css", "ui.css", ...styles].map((name) => `<link rel="stylesheet" href="${asset(name)}">`).join("\n");
  const tags = ["ui.js", ...scripts].map((name) => `<script nonce="${nonce}" src="${asset(name)}"></script>`).join("\n");
  return `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="${csp}">
<meta name="viewport" content="width=device-width, initial-scale=1">
${links}
<title>${title}</title></head>
<body>${body}
${tags}
</body></html>`;
}

module.exports = { options, icon, html };
