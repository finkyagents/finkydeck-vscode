// The diffs of a task's work, opened from the Changes tab of its page. Both sides of a diff, and any worktree file a
// Codex finding points at, are read-only documents finkydeck-file:/<id>/<base|work>/<path>, read
// through the deck's GET /api/task/<id>/file; the missing side of an added or deleted file is
// finkydeck-file:/<id>/empty/<path>, empty without asking the deck. The extension never runs git
// and never opens the worktree as file://: the deck's git ignores the .git the session could write,
// and VS Code's git extension would not.
"use strict";

const vscode = require("vscode");
const model = require("./model");

class Files {
  constructor(call) {
    this.call = call;
    this.changed = new vscode.EventEmitter();
    this.onDidChange = this.changed.event;
  }

  // Throws on a refusal, so the editor shows the deck's reason rather than text that looks like the file.
  async provideTextDocumentContent(uri) {
    const where = model.parseFilePath(uri.path);
    if (!where) throw new Error(`${uri.toString()} is not a deck task's file`);
    if (where.side === "empty") return "";
    /** @type {any} */
    const answer = await this.call("GET", model.fileRoute(where.id, where.side, where.path));
    return typeof answer.text === "string" ? answer.text : "";
  }
}

function fileUri(id, side, path) {
  const where = model.filePath(id, side, path);
  if (!where) throw new Error("That is not a file inside the task's worktree");
  return vscode.Uri.from({ scheme: model.FILE_SCHEME, path: where });
}

function create(context, { call }) {
  const files = new Files(call);

  /** @returns {Promise<any>} */
  async function read(id) {
    return call("GET", `/api/task/${Number(id)}/changes`, undefined, { timeout: 60000 });
  }

  // The task's open documents are read again from the deck. A session edits files without the task's
  // `updated` changing, so the page's Refresh asks for this as well as a move.
  function reread(id) {
    for (const doc of vscode.workspace.textDocuments) {
      const where = doc.uri.scheme === model.FILE_SCHEME && model.parseFilePath(doc.uri.path);
      if (where && where.id === Number(id)) files.changed.fire(doc.uri);
    }
  }

  // VS Code's diff editor over the deck's two sides: the base commit, read by the deck's git, and the
  // worktree, read by the deck refusing links. Binary files and links have no text diff.
  async function openDiff(id, change) {
    if (!model.validTaskId(id) || !change || typeof change.path !== "string") return;
    if (change.added === null || change.added === undefined) {
      vscode.window.showInformationMessage(`${change.path} is binary, a link or too large, so it has no text diff here.`);
      return;
    }
    try {
      const { base, work } = model.diffSides(change);
      const left = fileUri(id, base.side, base.path);
      const right = fileUri(id, work.side, work.path);
      const name = change.path.slice(change.path.lastIndexOf("/") + 1);
      // A name that cannot be sent is refused here, not in the editor.
      for (const one of [base, work]) if (one.side !== "empty") model.fileRoute(id, one.side, one.path);
      await vscode.commands.executeCommand("vscode.diff", left, right, `${name} (#${id} base ↔ worktree)`, { preview: true });
    } catch (error) {
      vscode.window.showErrorMessage(`Deck #${id}: ${model.messageOf(error)}`);
    }
  }

  // The worktree's copy of a file, read-only, at a line.
  async function openAt(id, path, line) {
    try {
      model.fileRoute(id, "work", path);
      const doc = await vscode.workspace.openTextDocument(fileUri(id, "work", path));
      const at = new vscode.Position(Math.max(0, Math.min(line - 1, doc.lineCount - 1)), 0);
      await vscode.window.showTextDocument(doc, { preview: true, selection: new vscode.Range(at, at) });
    } catch (error) {
      vscode.window.showErrorMessage(`Deck #${id}: ${model.messageOf(error)}`);
    }
  }

  context.subscriptions.push(files.changed, vscode.workspace.registerTextDocumentContentProvider(model.FILE_SCHEME, files));
  return { moved: reread, reread, openDiff, openAt, read };
}

module.exports = { create };
