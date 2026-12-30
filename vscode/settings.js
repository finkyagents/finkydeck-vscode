// FinkyDeck: Settings, an editor tab (one WebviewPanel, finkydeck.settings, reopened after a reload by a
// serializer) that edits the deck's config.toml. The extension host reads and writes the file only
// through the deck's own `python -m deck config get|set|remove-project --json`, which checks every value
// against config.SCHEMA; a running deck then reads it again (POST /api/config/reload). The form is drawn
// from the schema `config get` returns, so a new setting needs no code here. A field saves on change
// with no modal; only the port and removing a project ask first. The extension's own settings stay in
// VS Code's Settings editor, which a button opens.
"use strict";

const vscode = require("vscode");
const model = require("./model");
const webview = require("./webview");

const VIEW_TYPE = "finkydeck.settings";
const EXTENSION_SETTINGS = "@ext:finkyagents.finkydeck";

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ deck: any, refresh: () => Promise<void> }} wiring
 *   deck: daemon.create's answer (configGet, configSet, configRemoveProject, reloadConfig, running, started).
 */
function create(context, { deck, refresh }) {
  const media = vscode.Uri.joinPath(context.extensionUri, "media");
  /** @type {{ panel: vscode.WebviewPanel, held: any, problem: string, errors: Record<string, string>, disposed: boolean } | null} */
  let page = null;
  // The settings that wait for the deck's next start, as its last reload named them, and which deck
  // process that was: a deck started since has them all.
  let restart = { started: /** @type {any} */ (null), keys: /** @type {string[]} */ ([]) };

  function open() {
    if (page) {
      page.panel.reveal();
      return;
    }
    setUp(vscode.window.createWebviewPanel(VIEW_TYPE, "FinkyDeck: Settings", vscode.ViewColumn.Active, webview.options(media)));
  }

  /** @param {vscode.WebviewPanel} panel */
  function setUp(panel) {
    const own = { panel, held: null, problem: "", errors: {}, disposed: false };
    page = own;
    panel.iconPath = webview.icon(media);
    panel.webview.options = webview.options(media);
    panel.webview.html = webview.html(panel.webview, media, {
      title: "FinkyDeck: Settings", styles: ["settings.css"], scripts: ["settings.js"],
      body: '<main id="root" aria-busy="true"><p class="muted">Reading config.toml…</p></main>',
    });
    panel.webview.onDidReceiveMessage((raw) => receive(own, raw));
    panel.onDidDispose(() => {
      own.disposed = true;
      if (page === own) page = null;
    });
  }

  function waiting() {
    if (restart.started !== deck.started()) restart = { started: deck.started(), keys: [] };
    return restart.keys;
  }

  function post(own) {
    if (own.disposed) return;
    own.panel.webview.postMessage({ command: "render", problem: own.problem,
                                    view: model.settingsView(own.held, { restart: waiting(), errors: own.errors, running: deck.running() }) });
  }

  async function load(own) {
    try {
      own.held = await deck.configGet();
      own.problem = "";
    } catch (error) {
      own.problem = `The deck's settings could not be read: ${model.messageOf(error)}`;
    }
    post(own);
  }

  // Every message is checked against the schema and values this panel holds before anything runs.
  async function receive(own, raw) {
    const message = model.settingsMessage(raw, own.held);
    if (!message) return;
    switch (message.command) {
      case "ready":
      case "refresh":
        return load(own);
      case "set":
        return save(own, message.change);
      case "browse":
        return browse(own, message.project);
      case "addProject":
        await vscode.commands.executeCommand("finkydeck.addProject");
        return load(own);
      case "removeProject":
        return removeProject(own, message.project);
      case "openExtensionSettings":
        return vscode.commands.executeCommand("workbench.action.openSettings", EXTENSION_SETTINGS);
      case "restart":
        return restartDeck(own);
      default:
        return undefined;
    }
  }

  // One setting: written by `deck config set`, then loaded by a running deck. A refusal shows on its field.
  async function save(own, change) {
    const id = model.settingId(change.scope, change.project || change.board || "", change.key);
    if (change.scope === "deck" && change.key === "port") {
      const port = change.value === null ? "its default" : String(change.value);
      const label = "Change port";
      const answer = await vscode.window.showWarningMessage(`Change the deck's port to ${port}?\n\n` + (deck.running()
        ? "The deck moves to it when it restarts. Restart from this tab, and finkydeck.url follows it."
        : "finkydeck.url follows it now, so the next Start serves on it."), { modal: true }, label);
      if (answer !== label) return post(own);
    }
    try {
      await deck.configSet(change);
      delete own.errors[id];
    } catch (error) {
      own.errors[id] = model.messageOf(error);
      return post(own);
    }
    // Start serves on finkydeck.url's port, so with the deck stopped the URL moves now; a running deck
    // keeps its port until the Restart bar moves both.
    if (change.scope === "deck" && change.key === "port" && !deck.running()) await followPort(own, change.value);
    await reloadDeck(own);
  }

  // finkydeck.url to the port config.toml now names (null: its default), when the URL is the deck's own
  // loopback form. Returns whether it moved.
  async function followPort(own, value) {
    const item = own.held && Array.isArray(own.held.schema) ? own.held.schema.find((s) => s.scope === "deck" && s.key === "port") : null;
    const port = Number.isInteger(value) ? value : item && Number.isInteger(item.default) ? item.default : 8770;
    const cfg = vscode.workspace.getConfiguration("finkydeck");
    const url = String(cfg.get("url") || "");
    if (!/^http:\/\/127\.0\.0\.1:\d+\/?$/.test(url) || model.portOf(url) === port) return false;
    await cfg.update("url", `http://127.0.0.1:${port}`, vscode.ConfigurationTarget.Global);
    return true;
  }

  async function reloadDeck(own) {
    try {
      const answer = await deck.reloadConfig();
      if (answer) restart = { started: deck.started(), keys: Array.isArray(answer.restart) ? answer.restart.filter((k) => typeof k === "string") : [] };
    } catch (error) {
      vscode.window.showWarningMessage(`Saved to config.toml, but the deck did not load it: ${model.messageOf(error)}`);
    }
    await load(own);
    await refresh();
  }

  // Browse: the host picks the folder, so the webview never sees the filesystem.
  async function browse(own, project) {
    const chosen = await vscode.window.showOpenDialog({ canSelectFolders: true, canSelectFiles: false, canSelectMany: false,
                                                        openLabel: "Use as the project's checkout", title: `Project ${project}: its git checkout` });
    if (!chosen || !chosen.length) return;
    if (chosen[0].scheme !== "file") {
      vscode.window.showErrorMessage("A project's checkout is a folder on this computer.");
      return;
    }
    await save(own, { scope: "project", project, key: "path", value: chosen[0].fsPath });
  }

  async function removeProject(own, project) {
    const label = "Remove";
    const answer = await vscode.window.showWarningMessage(`Remove the project ${project} from the deck?\n\nIts [projects.${project}] ` +
      "block leaves config.toml (kept in config.toml.bak). Its checkout, branches and finished tasks stay as they are.",
      { modal: true }, label);
    if (answer !== label) return;
    try {
      await deck.configRemoveProject(project);
    } catch (error) {
      vscode.window.showErrorMessage(`The project was not removed: ${model.messageOf(error)}`);
      return;
    }
    await reloadDeck(own);
  }

  // Restart to apply. A new port moves finkydeck.url with it, between the stop and the start, so the
  // extension finds the deck where it now listens.
  async function restartDeck(own) {
    const set = own.held && own.held.values && own.held.values.deck ? own.held.values.deck : {};
    if (!waiting().includes("port")) {
      await vscode.commands.executeCommand("finkydeck.restart");
    } else {
      await vscode.commands.executeCommand("finkydeck.stop");
      if (deck.running()) return post(own); // the stop was refused or cancelled
      await followPort(own, Number.isInteger(set.port) ? set.port : null);
      await vscode.commands.executeCommand("finkydeck.start");
    }
    post(own);
  }

  context.subscriptions.push(
    vscode.window.registerWebviewPanelSerializer(VIEW_TYPE, {
      async deserializeWebviewPanel(panel) {
        if (page) {
          panel.dispose();
          return;
        }
        setUp(panel);
      },
    }),
    { dispose: () => page && page.panel.dispose() },
  );

  // For the tests: what the webview would send, and what the panel holds.
  return { open, send: (raw) => page && receive(page, raw), held: () => page && page.held, stateChanged: () => page && post(page) };
}

module.exports = { create, VIEW_TYPE };
