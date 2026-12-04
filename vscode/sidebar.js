// The FinkyDeck sidebar: one webview view (finkydeck.home) in place of the Deck, Tasks, Issues and
// Changes trees. The extension host draws nothing here: it sends the webview a snapshot
// (model.sidebarModel) after each read of the deck, and runs the existing commands for the buttons,
// each message checked first (model.sidebarMessage). The view keeps no context while hidden; it draws
// again from its saved state and the next snapshot.
"use strict";

const vscode = require("vscode");
const model = require("./model");
const webview = require("./webview");

const VIEW_ID = "finkydeck.home";

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ snapshot: () => any, known: () => { tasks: any[], boards: any }, run: (message: any) => any }} wiring
 *   snapshot: the sidebarModel of now; known: what a message is checked against; run: acts on a checked message.
 */
function create(context, { snapshot, known, run }) {
  const media = vscode.Uri.joinPath(context.extensionUri, "media");
  /** @type {vscode.WebviewView | null} */
  let view = null;
  let ready = false;

  function post() {
    if (!view || !ready) return;
    const shown = snapshot();
    view.webview.postMessage({ command: "state", model: shown });
    view.badge = shown.needs ? { value: shown.needs, tooltip: `${shown.needs} task${shown.needs > 1 ? "s" : ""} need you` } : undefined;
  }

  /** @type {vscode.WebviewViewProvider} */
  const provider = {
    resolveWebviewView(resolved) {
      view = resolved;
      ready = false;
      resolved.webview.options = webview.options(media);
      resolved.webview.html = webview.html(resolved.webview, media, {
        title: "FinkyDeck", styles: ["sidebar.css"], scripts: ["sidebar.js"],
        body: '<main id="root" aria-busy="true"><p class="muted">Reading the deck…</p></main>',
      });
      resolved.webview.onDidReceiveMessage((raw) => receive(raw));
      resolved.onDidChangeVisibility(() => resolved.visible && post());
      resolved.onDidDispose(() => {
        if (view === resolved) view = null;
      });
    },
  };

  function receive(raw) {
    const message = model.sidebarMessage(raw, known());
    if (!message) return undefined;
    if (message.command === "ready") {
      ready = true;
      post();
      return undefined;
    }
    return run(message);
  }

  context.subscriptions.push(vscode.window.registerWebviewViewProvider(VIEW_ID, provider));
  // For the tests: what the webview would send, and whether it has been drawn.
  return { update: post, send: receive, resolved: () => Boolean(view) };
}

module.exports = { create, VIEW_ID };
