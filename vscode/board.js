// The board: a GitHub Project as an editor tab, one WebviewPanel per board, brought forward when it is
// open already and reopened after a reload (a WebviewPanelSerializer). The deck reads and writes
// GitHub; this reads GET /api/board, lays it out with model.boardView and packs it with model.packBoard, and acts on the webview's
// messages once model.boardMessage has checked them against the board this panel holds. Moving a card
// and setting its Priority or its area ask nothing and offer Undo, and a move to the Status of queued work offers the
// card's Run too; Run and an epic's Run ready (they assign issues) and creating an issue ask first, with a modal.
"use strict";

const vscode = require("vscode");
const model = require("./model");
const webview = require("./webview");

const VIEW_TYPE = "finkydeck.board";
const PICKED = "finkydeck.board"; // the last board opened or picked, in globalState
const DISPLAYS = "finkydeck.boardDisplays"; // board -> its choices under View (model.boardDisplay), in globalState
// The fields of a card that its menus set, each by the deck's own route: what that is sent for the `option` chosen, on
// the board `key`, where the card held `from`.
const WRITES = {
  status: { route: "/api/board/move", body: ({ item, option, from }) => ({ item, status_id: option, from }) },
  priority: { route: "/api/board/priority", body: ({ item, option }) => ({ item, option }) },
  area: { route: "/api/board/area", body: ({ key, item, option, from }) => ({ owner: key.split("/")[0], number: Number(key.split("/")[1]), item, option, from }) },
};
const LIST_MS = 5 * 60 * 1000; // the board list is read again after this long

// finkydeck.boardPollSeconds: a visible board is read at least this often, which keeps the deck watching
// it; finkydeck.doneShown: how many of Done's newest cards show before "Show all"; and
// finkydeck.laneDoneShown: the same for each band's Done on a board grouped by epic or area.
function boardSettings() {
  const cfg = vscode.workspace.getConfiguration("finkydeck");
  const poll = Number(cfg.get("boardPollSeconds"));
  const done = Number(cfg.get("doneShown"));
  const lane = Number(cfg.get("laneDoneShown"));
  return { pollMs: Math.max(10, Number.isFinite(poll) ? poll : 60) * 1000,
           doneShown: Number.isInteger(done) && done > 0 ? done : model.DONE_SHOWN,
           laneDoneShown: Number.isInteger(lane) && lane > 0 ? lane : model.LANE_DONE_SHOWN };
}

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ call: (method: string, route: string, sent?: any, options?: any) => Promise<any>, state: () => any,
 *           openTask: (task: any) => void, attach: (id: any, session: any, cwd: any) => void, refresh: () => Promise<void>,
 *           changed: () => void }} wiring
 *   changed: the board list or the picked board changed, for the sidebar.
 */
function create(context, { call, state, openTask, attach, refresh, changed }) {
  const media = vscode.Uri.joinPath(context.extensionUri, "media");
  /** @type {Map<string, any>} key -> page */
  const pages = new Map();
  let listed = { answer: null, at: 0, error: "" };
  let listing = null;
  let relisting = null; // a forced read waiting for the one under way, which may have begun before what forced it

  // GET /api/boards, kept for LIST_MS. Never throws: a failure is kept as `error`. Forced, it is read again,
  // after any read under way ends.
  function list(force = false) {
    if (listing && force) return (relisting ||= listing.then(() => { relisting = null; return list(true); }));
    if (listing) return listing;
    if (!force && listed.answer && Date.now() - listed.at < LIST_MS) return Promise.resolve(listed);
    listing = (async () => {
      try {
        listed = { answer: await call("GET", "/api/boards", undefined, { timeout: 60000 }), at: Date.now(), error: "" };
      } catch (error) {
        listed = { answer: listed.answer, at: Date.now(), error: model.offlineReason(error) === "stopped" ? "" : `The deck could not list boards: ${model.messageOf(error)}` };
      } finally {
        listing = null;
      }
      changed();
      return listed;
    })();
    return listing;
  }

  function picked() {
    const choices = model.boardChoices(listed.answer);
    const kept = context.globalState.get(PICKED);
    return choices.some((b) => b.key === kept) ? String(kept) : choices.length ? choices[0].key : "";
  }

  async function pick(key) {
    await context.globalState.update(PICKED, key);
    changed();
  }

  // A board's choices under View outlive its tab: a new tab of it starts with them, and with no filter.
  const displays = () => ({ ...context.globalState.get(DISPLAYS) });
  async function keepDisplay(page) {
    const kept = displays(), now = model.boardDisplay(page.filter);
    if (JSON.stringify(kept[page.key]) !== JSON.stringify(now)) await context.globalState.update(DISPLAYS, { ...kept, [page.key]: now });
  }

  function title(page) {
    const board = model.boardChoices(listed.answer).find((b) => b.key === page.key);
    return `Board: ${page.data ? page.data.project.title : board ? board.title : page.key}`;
  }

  // The rows as the board draws them. A write on its way is shown as it was chosen, even if a read in between still
  // has the card as it was.
  function shownRows(page, badges) {
    const { data } = page;
    return model.workedRows(data.items, badges).map((row) => {
      const lite = { ...row, body: undefined, kind: model.cardKind(row) };
      for (const field of Object.keys(WRITES)) {
        const id = page.pending.get(cell(data, field, row.item));
        if (id !== undefined) Object.assign(lite, { [`${field}_id`]: id, [field]: optionName(data, field, id) });
      }
      return lite;
    });
  }

  // What a message is checked against: the rows this panel shows, and where an issue may be created.
  function known(page) {
    const data = page.data || { items: [], fields: {}, project: { repos: [] } };
    const now = state();
    const badges = badgesOf(data.items);
    return { rows: model.workedRows(data.items, badges), shown: page.data ? shownRows(page, badges) : [], fields: data.fields, filter: page.filter, viewer: data.viewer, doneStatus: data.done_status, boards: listed.answer, key: page.key, hidden: data.hidden, queued: data.queued_status,
             repos: model.createRepos(data.project, now ? now.projects : []) };
  }

  // The deck task that now works each card, from the latest state.
  function badgesOf(items) {
    const now = state();
    return model.boardBadges(items, now ? now.tasks : null);
  }

  function post(page, extra = {}) {
    if (page.disposed) return;
    if (!page.data) {
      if (page.problem) page.panel.webview.postMessage({ command: "problem", text: page.problem, unreadable: page.unreadable });
      return;
    }
    const { data } = page;
    const now = state();
    const badges = badgesOf(data.items);
    const rows = shownRows(page, badges);
    page.badges = JSON.stringify(badges);
    const view = model.boardView(rows, page.filter, { fields: data.fields, viewer: data.viewer, doneShown: boardSettings().doneShown, laneDoneShown: boardSettings().laneDoneShown, doneStatus: data.done_status, keepSkips: data.keep_skips, badges, keep: page.kept,
                                                      board: page.key, partial: data.partial === true });
    page.filter = view.filter; // without the collapsed bands that are gone from the board
    const options = (field) => (field ? field.options.map((o) => ({ id: o.id, name: o.name })) : []);
    page.panel.title = title(page);
    page.panel.webview.postMessage({
      command: "board", key: page.key, project: data.project, source: model.boardSource(data.project), boards: model.boardChoices(listed.answer),
      repos: model.createRepos(data.project, now ? now.projects : []), viewer: data.viewer || null,
      fields: { status: options(data.fields.status), priority: options(data.fields.priority), area: options(data.fields.area) },
      epics: model.epicOptions(data.items),
      view: model.packBoard(view), badges,
      keepGoing: data.keep_going && typeof data.keep_going === "object" ? data.keep_going : {},
      synced: data.synced, stale: Boolean(data.stale), error: data.error || "", problem: page.problem,
      notice: typeof data.notice === "string" ? data.notice : "",
      hidden: model.boardHidden(data.hidden, data.partial === true), partial: data.partial === true, ...extra,
    });
  }

  // The sign-in the board `key` was last read with, as the deck tells one from another (GET /api/board's signin), which
  // is null on a board that has none of its own. undefined once the deck has said that none reads the board.
  const readWith = (page, key) => page.signins.get(key);

  // That sign-in is another now, or none: a card read with the one before may be one it does not show. So no write is
  // still on its way here: one not sent yet is not sent, and what comes back for one that was is dropped (write, replace).
  function signedWith(page, signin) {
    if (page.signins.has(page.key) && readWith(page, page.key) !== signin) {
      page.pending.clear();
      page.moving.clear();
    }
    page.signins.set(page.key, signin);
  }

  // Reads the board again. A refusal keeps the board as shown, with the reason above it, unless the deck says that its
  // sign-in may no longer read the board: then nothing of it stays, here or in the page.
  async function load(page) {
    const mine = ++page.reads;
    try {
      const [owner, number] = page.key.split("/");
      const data = await call("GET", `/api/board?owner=${encodeURIComponent(owner)}&number=${encodeURIComponent(number)}`, undefined, { timeout: 120000 });
      if (mine !== page.reads || page.disposed) return;
      signedWith(page, data.signin ?? null);
      Object.assign(page, { data, problem: "", unreadable: false });
    } catch (error) {
      if (mine !== page.reads || page.disposed) return;
      const { body } = model.errorFields(error);
      page.problem = `The deck could not show board ${page.key}: ${model.messageOf(error)}`;
      page.unreadable = Boolean(body && body.unreadable === true);
      if (page.unreadable) {
        page.data = null;
        signedWith(page, undefined);
        page.panel.title = title(page);
      }
    }
    post(page);
    if (!page.problem) reloadEnded(page); // the answer may be older than the tasks: one can have ended on its way here
  }

  function setUp(panel, key, filter = displays()[key]) {
    const page = { key, panel, data: null, filter: model.boardFilter(filter), pending: new Map(), moving: new Map(), kept: new Set(), turns: new Map(), signins: new Map(), problem: "", unreadable: false,
                   reads: 0, disposed: false, badges: "", ended: "", timer: /** @type {NodeJS.Timeout | undefined} */ (undefined) };
    pages.set(key, page);
    panel.iconPath = webview.icon(media);
    panel.webview.options = webview.options(media);
    panel.webview.html = webview.html(panel.webview, media, {
      title: "Deck board", styles: ["board.css"], scripts: ["board.js"],
      body: '<div id="root" aria-busy="true"><p class="muted">Reading the board…</p></div>',
    });
    panel.webview.onDidReceiveMessage((raw) => receive(page, raw));
    page.timer = setInterval(() => panel.visible && load(page), boardSettings().pollMs);
    panel.onDidChangeViewState(() => panel.visible && load(page));
    panel.onDidDispose(() => {
      page.disposed = true;
      clearInterval(page.timer);
      if (pages.get(page.key) === page) pages.delete(page.key);
    });
    list();
    return page;
  }

  // Opens a board, or brings its tab forward. No key: the one last picked, or a choice of them.
  async function open(key) {
    if (typeof key !== "string" || !key) {
      await list();
      key = picked() || (await choose());
      if (!key) return;
    }
    if (!model.boardChoices(listed.answer).some((b) => b.key === key)) {
      await list(true);
      if (!model.boardChoices(listed.answer).some((b) => b.key === key)) {
        vscode.window.showErrorMessage(listed.error || `The deck lists no board ${key}.`);
        return;
      }
    }
    await pick(key);
    const known = pages.get(key);
    if (known) {
      known.panel.reveal();
      load(known);
      return;
    }
    const panel = vscode.window.createWebviewPanel(VIEW_TYPE, `Board: ${key}`, vscode.ViewColumn.Active, { ...webview.options(media), enableFindWidget: true });
    setUp(panel, key);
  }

  // FinkyDeck: Pick board: the boards the deck lists, then that one opens.
  async function choose() {
    await list(true);
    const choices = model.boardChoices(listed.answer);
    if (!choices.length) {
      vscode.window.showInformationMessage(listed.error || "No GitHub Project lists a repository of your deck projects.");
      return "";
    }
    const current = picked();
    /** @type {(vscode.QuickPickItem & { key: string })[]} */
    const items = choices.map((b) => ({ label: b.title, description: b.source, detail: b.key === current ? "Last opened" : undefined, key: b.key }));
    const chosen = await vscode.window.showQuickPick(items, { placeHolder: "Which board?" });
    return chosen ? chosen.key : "";
  }

  async function pickAndOpen() {
    const key = await choose();
    if (key) await open(key);
  }

  async function receive(page, raw) {
    const message = model.boardMessage(raw, known(page));
    if (!message) return undefined;
    switch (message.command) {
      case "ready":
        if (raw.filter) { // a new tab has none of its own; a restored one's View is this board's last
          page.filter = message.filter;
          keepDisplay(page);
        }
        if (page.data) post(page);
        return load(page);
      case "filter":
        page.filter = message.filter;
        page.kept.clear(); // what Done shows is chosen anew
        keepDisplay(page);
        return post(page);
      case "refresh":
        await list(true);
        await load(page);
        return refresh(); // after the board: an older read of the tasks must not override what it now allows
      case "pick": {
        const other = pages.get(message.key);
        if (other) {
          other.panel.reveal();
          return post(page); // this tab keeps its own board
        }
        pages.delete(page.key);
        page.key = message.key;
        [page.data, page.problem, page.unreadable] = [null, "", false];
        page.pending.clear(); // a write on its way still lands on its own board; its answer is not shown here
        page.kept.clear();
        pages.set(page.key, page);
        // The board picked opens with its own View choices, or the tab's when it has none, under the tab's
        // filters. The tab hears at once, so that its next change is not built on the other board's.
        const own = displays()[page.key]; // saved before a choice existed, it has that choice's default
        page.filter = model.boardFilter({ ...page.filter, ...(own ? model.boardDisplay(own) : {}) });
        keepDisplay(page);
        page.panel.webview.postMessage({ command: "filter", key: page.key, id: message.id, filter: page.filter });
        await pick(page.key);
        return load(page);
      }
      case "detail":
        return page.panel.webview.postMessage({ command: "detail", row: { ...message.row, kind: model.cardKind(message.row) } });
      case "move":
        return change(page, "status", message.row, message.statusId, true);
      case "priority":
      case "area":
        return change(page, message.command, message.row, message.option, true, message.from);
      case "run":
        return run(page, message.row, message.kind);
      case "runReady":
        return once(message.row, () => runReady(page, message.row, message.tickets, message.beyond));
      case "keepGoing":
        // Switching off is never held back by a question or a batch under way.
        return message.on ? once(message.row, () => keepGoing(page, message.row, true)) : keepGoing(page, message.row, false);
      case "spec":
        return spec(page, message.row, message.phase);
      case "create":
        return createIssue(page, message);
      case "openTask":
        return openTask({ id: message.row.task.id, title: "" });
      case "attach": {
        const now = state();
        const task = now && now.tasks.find((t) => t.id === message.row.task.id);
        if (task && task.attachable && model.validSession(task.session_id)) return attach(task.id, task.session_id, task.worktree);
        vscode.window.showInformationMessage(`Deck task #${message.row.task.id} has no session to attach to now.`);
        return undefined;
      }
      case "openUrl":
        return vscode.env.openExternal(vscode.Uri.parse(message.url));
      case "openProject": {
        const url = page.data && page.data.project.url;
        return /^https:\/\/github\.com\//.test(url || "") ? vscode.env.openExternal(vscode.Uri.parse(url)) : undefined;
      }
      case "addProject":
        return vscode.commands.executeCommand("finkydeck.addProject");
      case "widen":
        return vscode.commands.executeCommand("finkydeck.githubBoard", { private: true });
      default:
        return undefined;
    }
  }

  // A write's answer, applied to the board it was made on: the tab may show another board by now, or this one as another
  // sign-in than `signin`, the one at the write (readWith), reads it.
  function replace(page, key, row, signin) {
    if (!row || !page.data || page.key !== key || readWith(page, key) !== signin) return;
    const at = page.data.items.findIndex((r) => r.item === row.item);
    if (at >= 0) page.data.items[at] = row;
    else page.data.items.push(row);
  }

  const optionName = (data, field, id) => ((data && data.fields[field] ? data.fields[field].options : []).find((o) => o.id === id) || { name: null }).name;
  const statusName = (page, id) => optionName(page.data, "status", id) || "No status";

  const rowNow = (page, key, item) => (page.data && page.key === key ? page.data.items.find((r) => r.item === item) : null);

  // A field of a card, as page.pending and page.moving name it. A board's area field can be its Priority: the two
  // are then one field on GitHub, so their writes share a name, and each goes from what the other left.
  function cell(data, field, item) {
    const id = (name) => data?.fields[name]?.id;
    return `${field === "area" && id("area") && id("area") === id("priority") ? "priority" : field} ${item}`;
  }

  // Whether an Undo may still put a card's `field` back: the card is on the board the write was made on, nothing else is
  // being written to the field, and it still holds the option `set` by that write. Otherwise it says why not.
  function undoable(page, key, field, item, set, name) {
    if (page.disposed) return null;
    const now = rowNow(page, key, item);
    if (!now) {
      vscode.window.showInformationMessage(`${name} was not put back: ${page.key === key ? "the board does not show it now."
        : `this tab shows another board now. Open ${key} to change it.`}`);
      return null;
    }
    if (page.moving.has(cell(page.data, field, item)) || (now[`${field}_id`] || null) !== set) {
      vscode.window.showInformationMessage(`${name} was not put back: it has changed since. It stays as the board shows it.`);
      return null;
    }
    return now;
  }

  // What the notices of a write say: of a move, or of a Priority or an area, which have the card's name in them.
  function wording(field, row) {
    const card = `#${row.number || ""}`;
    if (field === "status") {
      return { name: card, failed: `${card} did not move`, done: (to) => model.boardMoved(card, to), back: (to) => `Moved ${card} back to ${to}` };
    }
    const name = `${row.number ? card : `"${row.title}"`}'s ${field}`;
    return { name, failed: `${name} was not set`, done: (to) => `Set ${name} to ${to}`, back: (to) => `Set ${name} back to ${to}` };
  }

  // Sets a card's `field` (one of WRITES) to an option, or to none: shown at once, then written; put back, with the
  // deck's reason, if it is refused. The writes of one card are sent one after another, whatever their fields, since the
  // answer to each is the whole card. Those of one field go each from what the one before left, so the last one wins.
  // Changes of a field made before the last one is written end in one notice. Its Undo puts back the option the deck had
  // for the field before the first of them, only while it still holds what the last one set. `seen` is the option the
  // menu showed, which can be older than the row the extension has read since.
  function change(page, field, row, option, offerUndo, seen = row[`${field}_id`]) {
    const { item } = row;
    const target = option || null;
    const at = cell(page.data, field, item);
    const shown = seen || null;
    if (!page.moving.has(at) && shown === target) return undefined;
    const key = page.key;
    const signin = readWith(page, key);
    const name = optionName(page.data, field, target);
    page.pending.set(at, target);
    // A card given another area stays drawn in its new band, where Done may cut it, so that it keeps the focus.
    if (at === cell(page.data, "area", item)) page.kept.add(item);
    post(page);
    // moving: cell -> { count: the writes not settled yet, held: the option the card has in the field, which starts as
    // the one it was shown with, landed: what its notice says, of the last write that went through }
    const queue = page.moving.get(at) || { count: 0, held: shown, landed: null };
    queue.count += 1;
    page.moving.set(at, queue);
    const turn = (page.turns.get(item) || Promise.resolve()).then(() => write(page, { key, signin, field, at, row, target, name, offerUndo, queue })).catch(() => undefined);
    page.turns.set(item, turn);
    return turn;
  }

  async function write(page, { key, signin, field, at, row, target, name, offerUndo, queue }) {
    const { item } = row;
    const { failed } = wording(field, row);
    // The page holds a move of its own until it hears of its end.
    const settled = (said = {}) => {
      post(page);
      if (field === "status" && !page.disposed) page.panel.webview.postMessage({ command: "moved", item, ...said });
    };
    // The last of the queued writes shows the card as the deck now has it.
    const settle = () => {
      queue.count -= 1;
      if (queue.count) return;
      if (page.moving.get(at) !== queue) return; // a sign-in since then ended this one, and a newer write may wait
      page.moving.delete(at);
      if (page.key === key) page.pending.delete(at);
      if (queue.landed && !page.disposed) landed(page, key, signin, row, queue.landed);
    };
    if (readWith(page, key) !== signin) {
      settle();
      settled();
      vscode.window.showErrorMessage(`${failed}: the sign-in for its board changed before it was sent.`);
      return;
    }
    const from = queue.held;
    if (from === target) {
      settle();
      settled();
      return;
    }
    try {
      const answer = await call("POST", WRITES[field].route, WRITES[field].body({ key, item, option: target, from }));
      replace(page, key, answer.row, signin);
      queue.held = answer.row ? answer.row[`${field}_id`] || null : target;
      // A move is named from the answer: a card moved to no Status still has a column on a personal account's board.
      const to = field !== "status" ? name || "none" : page.key === key ? statusName(page, queue.held) : "its new column";
      const back = queue.landed && queue.landed.offerUndo ? queue.landed.back : answer.from === undefined ? from : answer.from;
      // No notice, and so no Undo, of a card this tab may not show.
      if (readWith(page, key) === signin) queue.landed = { field, target, to, back, offerUndo };
      settle();
      settled();
    } catch (error) {
      settle();
      settled({ number: row.number, error: model.messageOf(error) });
      vscode.window.showErrorMessage(`${failed}: ${model.messageOf(error)}`);
    }
  }

  // Says what a card's writes to a field left in it, once the last of them is written. An Undo, and writes that end
  // where they began, leave nothing to undo. A fresh card moved to the Status of queued work can be run from its notice.
  function landed(page, key, signin, row, { field, target, to, back, offerUndo }) {
    const said = wording(field, row);
    if (!offerUndo || back === target) {
      vscode.window.setStatusBarMessage(said.back(to), 4000);
      return;
    }
    const offered = field === "status" && page.key === key ? model.movedRun(row.item, target, known(page)) : null;
    const start = offered ? [model.RUN_LABELS[offered.kind]] : [];
    const moved = { key, signin, viewer: page.data?.viewer, item: row.item, target, kind: offered?.kind, name: said.name };
    // Not awaited: the notice stays until it is dismissed, and the write is done already.
    vscode.window.showInformationMessage(said.done(to), "Undo", ...start).then((choice) => {
      if (choice && choice === start[0]) return void runMoved(page, moved);
      if (choice !== "Undo") return;
      const still = undoable(page, key, field, row.item, target, said.name);
      if (still) change(page, field, still, back, false);
    });
  }

  // The run a move's notice offered, while it may still start: this tab shows the board the move was made on, read with the
  // same sign-in, and the card is where the move put it and still offers that run. Otherwise it says why not.
  function runnable(page, { key, signin, viewer, item, target, kind, name }) {
    const gone = page.disposed || page.key !== key;
    const now = gone ? null : rowNow(page, key, item);
    const run = now ? model.movedRun(item, target, known(page)) : null;
    const why = gone ? `its tab no longer shows ${key}`
      : page.problem ? "the deck could not read its board"
      : readWith(page, key) !== signin || page.data.viewer !== viewer ? "the sign-in for its board changed"
      : !now ? "the board does not show it now"
      : page.moving.has(cell(page.data, "status", item)) || now.status_id !== target ? "it has moved since"
      : !run || run.kind !== kind ? "the board no longer offers that run" : "";
    if (!why) return run;
    vscode.window.showInformationMessage(`${name} was not started: ${why}. No task was queued.`);
    return null;
  }

  // The run chosen on a move's notice, which can be hours old: the board and the tasks are read again before its question,
  // the one the drawer's Run asks, and what they say is checked once more before each request.
  const runMoved = (page, moved) => once(moved, async () => {
    await load(page);
    await refresh();
    const now = runnable(page, moved);
    // What was read here is the deck's copy of the board, so the deck checks its fresh read of the card against this.
    const offered = { board: moved.key, signin: moved.signin ?? null, viewer: moved.viewer ?? null, status_id: moved.target };
    if (now) await run(page, now.row, now.kind, () => runnable(page, moved), offered);
  });

  function queued(created) {
    vscode.window.showInformationMessage(`Queued deck task #${created.id} ${created.title}`, "Open")
      .then((choice) => choice === "Open" && openTask(created));
  }

  // Run on a card assigns the issue on GitHub, so it asks first; someone else assigned asks again. `still` says, before
  // each request, whether it may still be sent; `offered` is what a move's notice offered the run on.
  /** @param {any} page @param {any} row @param {string} kind @param {() => any} [still] @param {Record<string, unknown>} [offered] */
  async function run(page, row, kind, still = () => true, offered = undefined) {
    const label = `${model.RUN_LABELS[kind]} #${row.number}`;
    const labels = page.data && page.data.kind_labels;
    const places = model.runDestinations(page.data, row.repo, kind);
    // A button for each place the task may work: the default first, then the private checkout. The place goes back as the
    // deck listed it, so the deck refuses it once it is another.
    const buttons = new Map([[label, places[0]], ...places.slice(1).map((place) => /** @type {[string, any]} */ ([`${label} in ${place.project}`, place]))]);
    const answer = await vscode.window.showWarningMessage(model.boardRunConfirm(row, kind, labels, places), { modal: true }, ...buttons.keys());
    if (!answer || !buttons.has(answer)) return;
    const destination = buttons.get(answer);
    let takeover;
    while (still()) {
      try {
        const created = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `${label}…` },
          () => call("POST", "/api/board/run", { item: row.item, kind, ...(offered ? { offered } : {}), ...(destination ? { destination } : {}), ...(takeover ? { takeover } : {}) }));
        queued(created);
        break;
      } catch (error) {
        const { status, body } = model.errorFields(error);
        const assignees = status === 409 && body && Array.isArray(body.assignees) ? body.assignees : null;
        if (assignees && assignees.length && !takeover) {
          const take = "Take it over";
          const again = await vscode.window.showWarningMessage(model.takeoverConfirm(row, assignees), { modal: true }, take);
          if (again !== take) break;
          takeover = assignees;
          continue;
        }
        vscode.window.showErrorMessage(`#${row.number} did not start: ${model.messageOf(error)}`);
        break;
      }
    }
    await refresh();
    await load(page);
  }

  // One Run ready or Keep going at a time for an epic, and one run from the move notices of a card, from its question until
  // the board is read again: another click on it meanwhile would ask about tickets that are being started.
  const asking = new Set();
  async function once(epic, work) {
    if (asking.has(epic.item)) return;
    asking.add(epic.item);
    await work().finally(() => asking.delete(epic.item));
  }

  // Run ready on an epic assigns every ticket it lists, so it asks first, naming them. The deck
  // checks each again and starts only those still ready; the notice names any it skipped.
  async function runReady(page, epic, tickets, beyond) {
    const label = `Start ${tickets.length}`;
    const answer = await vscode.window.showWarningMessage(model.boardReadyConfirm(epic, tickets, model.bulkPlaces(page.data, epic), beyond), { modal: true }, label);
    if (answer !== label) return;
    try {
      const done = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `Run ready on #${epic.number}…` },
        () => call("POST", "/api/board/run-ready", { epic: epic.item, items: tickets.map((t) => t.item) }, { timeout: 300000 }));
      const summary = model.boardReadySummary(done);
      (summary.started ? vscode.window.showInformationMessage : vscode.window.showWarningMessage)(summary.text);
    } catch (error) {
      vscode.window.showErrorMessage(`Run ready on #${epic.number} did not start: ${model.messageOf(error)}`);
    }
    await refresh();
    await load(page);
  }

  // Keep going on an epic: switching it on asks first, since from then on tickets start without a question;
  // switching it off asks nothing.
  async function keepGoing(page, epic, on) {
    if (on) {
      const now = state();
      const max = (now && now.runner && Number(now.runner.slots)) || "max_parallel";
      const label = "Keep going";
      const answer = await vscode.window.showWarningMessage(model.keepGoingConfirm(epic, max, model.bulkPlaces(page.data, epic), model.epicRun(epic, known(page), page.data.keep_skips)), { modal: true }, label);
      if (answer !== label) return;
    }
    try {
      await call("POST", "/api/board/keep-going", { epic: epic.item, on });
      vscode.window.showInformationMessage(on ? `Keep going is on for #${epic.number}.` : `Keep going is off for #${epic.number}.`);
    } catch (error) {
      vscode.window.showErrorMessage(`Keep going on #${epic.number} did not change: ${model.messageOf(error)}`);
    }
    await load(page);
  }

  async function spec(page, row, phase) {
    try {
      const created = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `Write spec, phase ${phase}, for #${row.number}…` },
        () => call("POST", "/api/board/spec", { item: row.item, phase }));
      queued(created);
    } catch (error) {
      vscode.window.showErrorMessage(`The spec of #${row.number} was not queued: ${model.messageOf(error)}`);
    }
    await refresh();
    await load(page);
  }

  // A new issue on GitHub: asks first. Once GitHub made it, the deck answers with it whatever else
  // failed, so it is never made twice.
  async function createIssue(page, message) {
    if (!message.body) {
      page.panel.webview.postMessage({ command: "created", errors: message.errors });
      return;
    }
    const body = message.body;
    const key = page.key;
    const signin = readWith(page, key);
    const status = statusName(page, body.status);
    const label = "Create issue";
    const places = body.start ? model.runDestinations(page.data, body.repo, body.start).slice(0, 1) : [];
    const area = body.area ? optionName(page.data, "area", body.area) : null;
    const detail = model.boardCreateConfirm(body, { status, board: page.data.project.title, area }, places);
    const answer = await vscode.window.showWarningMessage(`Create an issue in ${body.repo}?`, { modal: true, detail }, label);
    if (answer !== label) {
      page.panel.webview.postMessage({ command: "created", cancelled: true });
      return;
    }
    try {
      const made = await vscode.window.withProgress({ location: vscode.ProgressLocation.Notification, title: `Creating the issue in ${body.repo}…` },
        () => call("POST", "/api/board/item", { ...body, ...(places.length ? { destination: places[0] } : {}) }));
      replace(page, key, made.row, signin);
      post(page);
      if (page.key === key) page.panel.webview.postMessage({ command: "created", ok: true });
      const notes = [...(made.problems || []), made.start_error ? `It did not start: ${made.start_error}` : ""].filter(Boolean);
      const show = notes.length ? vscode.window.showWarningMessage : vscode.window.showInformationMessage;
      show(`Created ${body.repo}#${made.issue.number}${made.task ? ` and queued deck task #${made.task.id}` : ""}${notes.length ? `. ${notes.join(". ")}` : ""}`, "Open on GitHub")
        .then((choice) => choice && /^https:\/\/github\.com\//.test(made.issue.url || "") && vscode.env.openExternal(vscode.Uri.parse(made.issue.url)));
      if (made.task) await refresh();
    } catch (error) {
      page.panel.webview.postMessage({ command: "created", error: `The issue was not created: ${model.messageOf(error)}` });
    }
    await load(page);
  }

  // The deck said a board changed (event board:<key>), or anything changed ("*").
  function boardChanged(key) {
    for (const page of pages.values()) if (key === "*" || page.key === key) load(page);
  }

  // A task the board still names that has ended has it read again, once, so that a read that fails, or one that still
  // names it, is not repeated.
  function reloadEnded(page) {
    const now = state();
    const ended = model.endedTasks(page.data.items, now ? now.tasks : []).join();
    const news = ended && ended !== page.ended;
    page.ended = ended;
    if (news) load(page);
  }

  // A new read of /api/state: the deck badges, and the count of cards that need you, follow the tasks. Re-sent only when one changed.
  function stateChanged() {
    for (const page of pages.values()) {
      if (!page.data) continue;
      if (JSON.stringify(badgesOf(page.data.items)) !== page.badges) post(page);
      reloadEnded(page);
    }
  }

  context.subscriptions.push(vscode.window.registerWebviewPanelSerializer(VIEW_TYPE, {
    async deserializeWebviewPanel(panel, saved) {
      /** @type {any} */
      const kept = saved || {};
      const key = typeof kept.key === "string" ? kept.key : "";
      if (!key || pages.has(key)) {
        panel.dispose();
        return;
      }
      setUp(panel, key, kept.filter);
    },
  }));
  const add = (name, fn) => context.subscriptions.push(vscode.commands.registerCommand(name, fn));
  add("finkydeck.openBoard", (key) => open(typeof key === "string" ? key : ""));
  add("finkydeck.pickBoard", pickAndOpen);
  context.subscriptions.push({ dispose: () => [...pages.values()].forEach((p) => clearInterval(p.timer)) });

  // For the tests: what a board's webview would send, as if it sent it.
  function send(key, raw) {
    const page = pages.get(key);
    return page ? receive(page, raw) : Promise.resolve();
  }

  // finkydeck.boardPollSeconds or doneShown changed: each open board reads on its new schedule, and draws again.
  function settingsChanged() {
    for (const page of pages.values()) {
      clearInterval(page.timer);
      page.timer = setInterval(() => page.panel.visible && load(page), boardSettings().pollMs);
      post(page);
    }
  }

  return { list, picked, pick, open, boardChanged, stateChanged, settingsChanged, listed: () => listed, send };
}

module.exports = { create, VIEW_TYPE };
