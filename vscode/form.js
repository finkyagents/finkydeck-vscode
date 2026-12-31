// The New task form, a webview, and New task from the editor's selection. It is checked in
// model.taskForm and sent as POST /api/task; the deck checks it again.
"use strict";

const vscode = require("vscode");
const model = require("./model");
const webview = require("./webview");

const VIEW_TYPE = "finkydeck.newTask";

function create(context, { call, state, refresh, openTask, startDeck }) {
  /** @type {vscode.WebviewPanel | undefined} */
  let panel;
  let pending = null; // a prefill for the form to take when it says it is ready
  const media = vscode.Uri.joinPath(context.extensionUri, "media");

  // The deck's projects, or nothing (with a notice) when there is no deck to queue on.
  function projects() {
    const now = state();
    if (now && Array.isArray(now.projects)) {
      if (!now.projects.length) vscode.window.showErrorMessage("The deck has no projects. Add one to its config.toml first.");
      return now.projects.length ? now.projects : null;
    }
    const message = now ? "This deck predates New task from VS Code; restart it to update." : "The deck is not running, so nothing can be queued.";
    vscode.window.showErrorMessage(message, ...(now ? [] : ["Start"])).then((choice) => choice === "Start" && startDeck());
    return null;
  }

  // Opens the form, or brings it forward with the prefill merged into what is typed there.
  function open(prefill = {}) {
    const known = projects();
    if (!known) return;
    pending = prefill;
    if (panel) {
      // A hidden webview loads again when revealed and asks for `pending` once it is ready.
      const visible = panel.visible;
      panel.reveal();
      if (visible) {
        post({ command: "prefill", prefill });
        pending = null;
      }
      return;
    }
    const own = vscode.window.createWebviewPanel(VIEW_TYPE, "New deck task", vscode.ViewColumn.Active, webview.options(media));
    // What this panel sent stays this panel's: its answer never lands in a later form, and while it is
    // being queued a reloaded webview cannot send it again.
    const form = { panel: own, disposed: false, sending: false };
    own.iconPath = webview.icon(media);
    own.webview.html = page(own.webview);
    own.webview.onDidReceiveMessage((message) => receive(form, message));
    own.onDidDispose(() => {
      form.disposed = true;
      if (panel === own) panel = undefined;
    });
    panel = own;
  }

  /** @param {any} message @param {{ panel: vscode.WebviewPanel, disposed: boolean }} [form] */
  function post(message, form = undefined) {
    const target = form ? (form.disposed ? undefined : form.panel) : panel;
    if (target) target.webview.postMessage(message);
  }

  function choices() {
    const now = state();
    return ((now && now.projects) || []).map((p) => ({ name: p.name, kinds: model.kindChoices(p), place: model.projectPlace(p) }));
  }

  async function receive(form, raw) {
    const message = model.formMessage(raw); // every message the webview may send, checked
    if (!message) return;
    if (message.command === "ready") {
      if (!state()) projects(); // says why the form has no project to choose, and offers Start
      post({ command: "init", projects: choices(), prefill: pending || {}, sending: form.sending }, form);
      pending = null;
    } else if (message.command === "cancel") {
      form.panel.dispose();
    } else if (!form.sending) {
      form.sending = true;
      try {
        const created = await queue(message.form);
        form.sending = false;
        if (!form.disposed) form.panel.dispose();
        vscode.window.showInformationMessage(`Queued deck task #${created.id} ${created.title}`, "Open")
          .then((choice) => choice === "Open" && openTask(created));
      } catch (error) {
        form.sending = false;
        const { fields } = model.errorFields(error);
        if (form.disposed && !fields) vscode.window.showErrorMessage(`The deck did not queue the task: ${model.messageOf(error)}`);
        post(fields ? { command: "invalid", errors: fields } : { command: "error", text: model.messageOf(error) }, form);
      }
    }
  }

  // Checks the form and queues it. Throws with `fields` for a field to fix, or with the deck's refusal.
  /** @returns {Promise<any>} */
  async function queue(form) {
    const { errors, body } = model.taskForm(form, state() ? state().projects : []);
    if (!body) throw Object.assign(new Error(Object.values(errors).join("; ")), { fields: errors });
    try {
      return await call("POST", "/api/task", body);
    } finally {
      await refresh();
    }
  }

  // New task from the editor (its selection) or the explorer (a file or folder).
  function fromSelection(uri) {
    const known = projects();
    if (!known) return;
    const editor = vscode.window.activeTextEditor;
    const target = uri instanceof vscode.Uri ? uri : editor && editor.document.uri;
    if (!target || target.scheme !== "file") {
      vscode.window.showErrorMessage("New task from selection works on a file saved on this computer.");
      return;
    }
    // Inside a project, the path as the new task's own worktree has it; outside every project, in full.
    const project = model.projectFor(target.fsPath, known);
    const where = { path: project ? model.checkoutPath(target.fsPath, project.path) : target.fsPath };
    if (editor && !editor.selection.isEmpty && editor.document.uri.toString() === target.toString()) {
      const { selection, document } = editor;
      // A selection that ends at the start of a line does not take that line.
      const end = selection.end.character === 0 && selection.end.line > selection.start.line ? selection.end.line - 1 : selection.end.line;
      Object.assign(where, { start: selection.start.line + 1, end: end + 1, text: document.getText(selection), language: document.languageId });
    }
    open({ project: project ? project.name : "", prompt: model.selectionPrompt(where) });
  }

  function page(view) {
    return webview.html(view, media, { title: "New deck task", styles: ["form.css"], scripts: ["form.js"], body: `<main>
<header class="head"><h1>New task</h1><p class="muted">Queue work for an agent session in one of your deck projects.</p></header>
<p class="callout error" id="alert" role="alert" hidden></p>
<div class="layout">
<form id="form" novalidate>
<div class="row">
<label class="field"><span>Project</span><select class="input" id="project" name="project" required aria-describedby="project-error"></select><span class="field-error" id="project-error"></span></label>
<label class="field"><span>Workflow</span><select class="input" id="kind" name="kind" aria-describedby="kind-note kind-error"></select><span class="note" id="kind-note"></span><span class="field-error" id="kind-error"></span></label>
</div>
<label class="field"><span>Title</span><input class="input" id="title" name="title" required maxlength="120" autocomplete="off" aria-describedby="title-error"><span class="field-error" id="title-error"></span></label>
<label class="field"><span>GitHub issue number <small>optional, for research and development</small></span>
<input class="input" id="issue" name="issue" inputmode="numeric" maxlength="10" autocomplete="off" aria-describedby="issue-error"><span class="field-error" id="issue-error"></span></label>
<label class="field"><span>What should the agent do?</span>
<textarea class="input" id="prompt" name="prompt" required rows="10" aria-describedby="prompt-error"></textarea><span class="field-error" id="prompt-error"></span></label>
<div class="buttons"><button class="btn" id="submit" type="submit">Add to queue</button>
<button class="btn secondary" id="cancel" type="button">Cancel</button><small class="muted">Ctrl+Enter or Cmd+Enter adds it too.</small></div>
</form>
<aside class="guide" aria-labelledby="guide-title"><h2 id="guide-title">Choose a workflow</h2>
<dl><dt>Research</dt><dd>Give a question, plan ID, or issue and the evidence you need.</dd>
<dt>Development</dt><dd>Describe one change and how to verify it.</dd>
<dt>Decision</dt><dd>Name one owner decision issue. The project's decision skill brings you a brief; you answer in its session, and your answer is recorded. Decision on a board card queues a Decision task for that issue once you confirm.</dd>
<dt>Spec</dt><dd>Name the part of the project's plan to specify, as a section letter and a phase from 0 to 6: <code>Section B, Phase 2</code>. The project's spec skill writes it. Write spec on a board epic queues a Spec task for the phase you pick.</dd>
<dt>Command</dt><dd>Send a prompt as written, such as a slash command like <code>/triage</code>.</dd></dl>
</aside></div></main>` });
  }

  return { open, fromSelection, queue, dispose: () => panel && panel.dispose() };
}

module.exports = { create, VIEW_TYPE };
