// The task page: one webview per task, opened from the sidebar, a notice or the board, and brought forward when it
// is already open. It shows the status and the deck's actions, then tabs: the question or last message,
// the report (with the tickets it proposes and Create ticket), Codex findings, the changes, the tests, the session output and the
// brief. The webview only displays: every message it sends is checked (model.pageMessage) and the task
// it acts on is the panel's own.
"use strict";

const vscode = require("vscode");
const model = require("./model");
const webview = require("./webview");

const VIEW_TYPE = "finkydeck.task";

function create(context, { call, deck, act, attach, refresh, changes }) {
  /** @type {Map<number, { id: number, panel: vscode.WebviewPanel, detail: any, files: any, reads: number, log: any, disposed: boolean, sending: boolean, loads: number, from: string, drawn: number, ticks: number, ticked: Promise<unknown>, refused: string }>} */
  const pages = new Map();
  const media = vscode.Uri.joinPath(context.extensionUri, "media");

  function post(page, message) {
    if (!page.disposed) page.panel.webview.postMessage(message);
  }

  // `render` stands for the deck the task was read from; a tick made on the page hands it back.
  function render(page) {
    post(page, { command: "render", page: model.taskPage(page.detail), render: page.drawn });
  }

  // Reads the task again and shows it. A refusal keeps what was shown, with the reason above it.
  async function load(page) {
    const turn = ++page.loads;
    try {
      const before = page.detail;
      const from = deck();
      const detail = await call("GET", `/api/task/${page.id}`);
      // A later read answers for this one, and one made while ticks are on their way may not have them all.
      if (turn !== page.loads || page.ticks) return;
      page.detail = detail;
      if (from !== page.from) page.drawn += 1;
      page.from = from;
      if (!before || before.updated !== page.detail.updated) {
        page.files = null; // the task moved: its changes are read again,
        page.reads += 1; // and a read begun before is dropped
      }
      if (page.log && page.log.session !== model.logSession(page.detail)) page.log = null; // a new session: its own output
      page.panel.title = `#${page.id} ${page.detail.title}`;
      render(page);
    } catch (error) {
      if (turn !== page.loads) return;
      post(page, { command: "problem", text: `The deck could not show task #${page.id}: ${model.messageOf(error)}` });
    }
  }

  function open(task) {
    if (!task || !model.validTaskId(task.id)) {
      vscode.window.showErrorMessage("That is not a deck task.");
      return;
    }
    const id = Number(task.id);
    const known = pages.get(id);
    if (known) {
      known.panel.reveal();
      load(known);
      return;
    }
    const panel = vscode.window.createWebviewPanel(VIEW_TYPE, `#${id} ${task.title || ""}`.trim(), vscode.ViewColumn.Active, {
      ...webview.options(media), enableFindWidget: true,
    });
    const page = { id, panel, detail: null, files: null, reads: 0, log: null, disposed: false, sending: false, loads: 0, from: "", drawn: 0, ticks: 0, ticked: Promise.resolve(), refused: "" };
    pages.set(id, page);
    panel.iconPath = webview.icon(media);
    panel.webview.html = webview.html(panel.webview, media, {
      title: "Deck task", styles: ["panel.css"], scripts: ["panel.js"],
      body: '<main id="page" aria-busy="true"><p class="muted">Reading the task…</p></main>',
    });
    panel.webview.onDidReceiveMessage((message) => receive(page, message));
    panel.onDidDispose(() => {
      page.disposed = true;
      pages.delete(id);
    });
  }

  // The task moved (its `updated` changed): its page, if open, shows it again.
  function moved(id) {
    const page = pages.get(Number(id));
    if (page) load(page);
  }

  async function receive(page, raw) {
    const message = model.pageMessage(raw, page.detail && { ...page.detail, changes: page.files && page.files.files });
    if (!message) return;
    const task = page.detail;
    switch (message.command) {
      case "ready":
        if (task) render(page);
        else await load(page);
        return;
      case "act":
        await act(message.action, task);
        return load(page);
      case "attach":
        if (task && task.attachable && model.validSession(task.session_id)) attach(task.id, task.session_id, task.worktree);
        return undefined;
      case "ticket":
        return ticket(page, message.title);
      case "proposal":
        // A render of the deck the page was on before names that deck's task, not this one's of the same number.
        return message.render === page.drawn ? tick(page, message) : undefined;
      case "copyReport":
        if (task && task.report) {
          await vscode.env.clipboard.writeText(task.report);
          vscode.window.setStatusBarMessage(`Copied the report of task #${page.id}`, 3000);
        }
        return undefined;
      case "changes":
        return sendChanges(page, message.fresh, message.request);
      case "log":
        return sendLog(page, message.fresh);
      case "openChange":
        return changes.openDiff(page.id, message.change);
      case "openFinding":
        return changes.openAt(page.id, message.path, message.line);
      case "openTicketTask":
        return open({ id: message.id, title: "" });
      case "openWorktree":
        return vscode.commands.executeCommand("finkydeck.openWorktree", task);
      case "openPullRequest": {
        // pageMessage passed a url only if it is one of this task's linked pull requests.
        const pr = message.url || (task && model.taskPage(task).pr);
        return pr ? vscode.env.openExternal(vscode.Uri.parse(pr)) : undefined;
      }
      case "refresh":
        changes.reread(page.id); // a session edits files without the task moving: its open diffs too
        return load(page);
      default:
        return undefined;
    }
  }

  // A click on a file is checked against the kept list, so a read that ends after a later request, or after the
  // task moved, is dropped: it neither replaces that list nor is shown.
  async function sendChanges(page, fresh, request) {
    if (fresh) changes.reread(page.id); // a session edits files without the task moving: open diffs too
    const turn = ++page.reads;
    let answer = fresh ? null : page.files;
    if (!answer) {
      try {
        answer = await changes.read(page.id);
      } catch (error) {
        if (turn !== page.reads) return undefined;
        page.files = null;
        return post(page, { command: "changes", request, error: model.messageOf(error) });
      }
      if (turn !== page.reads) return undefined;
      page.files = answer;
    }
    return post(page, { command: "changes", request, answer,
                        items: answer.files.map((change) => ({ path: change.path, old_path: change.old_path, ...model.changeItem(change) })) });
  }

  // The output is kept per session: a failing test or a Codex revision starts a new one on the same
  // task. An answer for a session the task has left is dropped; the page asks again for the new one.
  async function sendLog(page, fresh) {
    const session = model.logSession(page.detail);
    if (!page.log || page.log.session !== session || fresh) {
      post(page, { command: "log", session, loading: true });
      try {
        const tail = model.logTail((await call("GET", `/api/task/${page.id}/log`, undefined, { timeout: 60000 })).text);
        if (model.logSession(page.detail) !== session) return undefined;
        page.log = { session, ...tail };
      } catch (error) {
        if (model.logSession(page.detail) !== session) return undefined;
        page.log = null;
        return post(page, { command: "log", session, error: model.messageOf(error) });
      }
    }
    return post(page, { command: "log", ...page.log });
  }

  // Ticks are sent one at a time, so that the deck keeps the last. The page shows each at once, and is drawn from the
  // deck's answer again after the last one on its way, which also takes back a tick the deck refused. A tick goes only
  // to the deck the task was read from: another's task of this number is not the one shown.
  async function tick(page, { round, index, ticked }) {
    page.ticks += 1;
    page.detail.proposals.items[index].ticked = ticked; // for a page made again meanwhile
    const { from } = page;
    const send = () => {
      if (deck() !== from) throw new Error("the deck settings changed, so nothing was sent");
      return call("POST", `/api/task/${page.id}/proposals`, { round, index, ticked });
    };
    page.ticked = page.ticked.then(send)
      .catch((error) => { page.refused = `The deck did not keep that choice: ${model.messageOf(error)}`; });
    await page.ticked;
    page.ticks -= 1;
    if (page.ticks) return;
    const { refused } = page;
    page.refused = "";
    await load(page);
    if (refused) post(page, { command: "problem", text: refused });
  }

  // Create ticket and queue development: a GitHub issue from the report, so it asks first.
  async function ticket(page, title) {
    const checked = model.ticketTitle(title);
    if (!checked.title) return post(page, { command: "ticketDone", error: checked.error });
    if (page.sending) return undefined; // the one in flight answers the page
    if (!page.detail || !page.detail.report) return post(page, { command: "ticketDone", error: "This task has no report to make a ticket from" });
    const label = "Create ticket";
    const answer = await vscode.window.showWarningMessage(
      `Open a GitHub issue in ${page.detail.project} titled "${checked.title}" from task #${page.id}'s report, and queue its development?`,
      { modal: true }, label);
    if (answer !== label) return post(page, { command: "ticketDone", cancelled: true });
    page.sending = true;
    try {
      await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `Creating the ticket for task #${page.id}…` },
        () => call("POST", `/api/task/${page.id}/ticket`, { title: checked.title }));
      post(page, { command: "ticketDone", ok: true });
    } catch (error) {
      post(page, { command: "ticketDone", error: model.messageOf(error) });
    } finally {
      page.sending = false;
    }
    await refresh();
    return load(page);
  }

  // For the tests: what a page's webview would send, as if it sent it.
  function send(id, message) {
    const page = pages.get(Number(id));
    return page ? receive(page, message) : Promise.resolve();
  }

  return { open, moved, send, dispose: () => [...pages.values()].forEach((p) => p.panel.dispose()) };
}

module.exports = { create, VIEW_TYPE };
