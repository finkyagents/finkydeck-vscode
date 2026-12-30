// The deck's GitHub sign-in from the sidebar's Setup. The deck runs GitHub's device flow and keeps the tokens in
// the system's store of secrets (model.tokenStore); this window only asks it to start, shows the code it is given, opens GitHub's page for it, and
// reads the sign-in again on the deck's `signin` event. Once signed in, it asks the deck whether the App reaches
// each project's repository, and model.githubModel turns each problem into one Setup row with its fix.
// What it read belongs to the deck it read it from, by URL and home: another deck's is not shown.
// No token of that sign-in passes through here: the deck's answers carry none.
// The Projects boards of a personal account take a sign-in of their own (board): the user's OAuth App, or a token they
// paste, which goes from the password box to `deck board token` on standard input and is kept nowhere here.
"use strict";

const vscode = require("vscode");
const model = require("./model");

const REQUESTED = "finkydeck.githubRequested"; // model.githubRequestKey -> when the user said they asked the owners for that App
const PUT_AWAY = "finkydeck.githubBoardPutAway"; // each deck and owner whose offer of a Projects board the user put away
const CHECK_AGAIN = 60000; // the least between a check and the next one that focus alone asks for
const CHECK_TIMEOUT = 90000; // the check reads every installation and a repository per project

const NEW_OAUTH_APP = "https://github.com/settings/applications/new?" +
  "oauth_application[name]=FinkyDeck+board&oauth_application[url]=https://github.com&oauth_application[callback_url]=http://127.0.0.1";
const NEW_TOKEN = "https://github.com/settings/tokens/new?description=FinkyDeck+board&scopes=project";
const OPEN = "Open GitHub";

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ call: (method: string, route: string, sent?: any, options?: { timeout?: number, to?: any }) => Promise<any>, here: () => Promise<any>,
 *           changed: () => void, deck: () => string, signedIn?: () => void,
 *           commands: { configSet: (change: any, still: () => boolean) => Promise<any>, reloadConfig: () => Promise<any>,
 *                       boardToken: (token: string, still: () => boolean) => Promise<any>, boardSignOut: (still: () => boolean) => Promise<any> } }} wiring
 *   deck: the deck calls go to now, as its URL and home; here: that deck, for a call's `to`; commands: the deck's command line, as daemon.js runs it, where
 *   `still` says whether the window is still on the deck a command is for; signedIn: the deck is newly read as signed in
 */
function create(context, { call, here, changed, deck, commands, signedIn = () => {} }) {
  let signin = /** @type {any} */ (null);
  let access = /** @type {any} */ (null);
  let own = /** @type {any} */ (null); // the sign-in for a personal account's boards, read only where a project has one
  let of = ""; // the deck these were read from
  let reading = /** @type {Promise<void> | null} */ (null);
  let readingOf = "";
  let last = { of: "", at: 0, running: /** @type {Promise<void> | null} */ (null) }; // the latest check: its deck, when it began, and itself until it ends
  let ended = 0; // how many checks have ended with an answer taken
  let openedOf = ""; // the deck a row opened a GitHub page for, until the window is back from it
  let away = false; // whether the window lost the focus

  // Whether an answer from `key`'s deck is still the window's to keep. What was read from an earlier deck is
  // dropped then, so the first answer from a new one starts afresh.
  function mine(key) {
    if (deck() !== key) return false;
    if (of !== key) [signin, access, own, of] = [null, null, null, key];
    return true;
  }

  // GET /api/signin, and the access check whenever the deck is newly signed in. A lapsed check stays shown
  // after the deck drops the sign-in, so Setup still says why. An answer that comes after the window moved
  // to another deck is dropped: that deck's own read follows.
  function read() {
    const key = deck();
    if (reading && readingOf === key) return reading;
    readingOf = key;
    const running = (async () => {
      const answer = await call("GET", "/api/signin").catch(() => null);
      if (!mine(key)) return;
      const was = Boolean(signin && signin.signed_in);
      signin = answer;
      if (was !== Boolean(signin && signin.signed_in)) last.running = null; // a check under way is the earlier sign-in's
      if (!signin || !signin.signed_in) access = access && access.expired ? access : null;
      changed();
      if (signin && signin.signed_in && !was) signedIn();
      if (signin && signin.signed_in && (!was || !access)) await check();
      else await readOwn();
    })().finally(() => { if (reading === running) reading = null; });
    reading = running;
    return running;
  }

  const personal = () => Boolean(access && Array.isArray(access.projects) && access.projects.some((r) => r && r.problem === "user_board"));

  async function readOwn() {
    if (!personal()) return;
    const key = deck();
    const answer = await call("GET", "/api/signin/board").catch(() => null);
    if (!mine(key)) return;
    own = answer;
    changed();
  }

  // One check at a time: one asked for while another runs waits for it and shows its answer.
  function check() {
    const key = deck();
    if (last.running && last.of === key) return last.running;
    const running = checkNow(key, () => last.running === running).finally(() => {
      if (last.running !== running) return;
      ended += 1;
      last.running = null;
    });
    last = { of: key, at: Date.now(), running };
    return running;
  }

  async function checkNow(key, latest) {
    let answer;
    try {
      answer = await call("GET", "/api/signin/access", undefined, { timeout: CHECK_TIMEOUT });
    } catch (error) {
      answer = { signed_in: true, expired: false, error: model.redact(model.messageOf(error)), projects: [] };
    }
    if (!latest() || !mine(key)) return;
    access = answer;
    // An owner who may install the App, or an installation that appeared, ends the wait for an owner's approval.
    const asked = context.globalState.get(REQUESTED, {});
    const kept = model.githubRequested(asked, answer);
    if (Object.keys(kept).length !== Object.keys(asked).length) await context.globalState.update(REQUESTED, kept);
    changed();
    await readOwn();
  }

  // Installing the App on GitHub tells the deck nothing, so its access is checked again when it may have changed:
  // on Setup's refresh (recheck), on the deck's signin event (heard), and as the window gets the focus back (focus).
  const signedInHere = () => of === deck() && Boolean(signin && signin.signed_in);
  const recheck = async () => { if (signedInHere()) await check(); };

  async function heard() {
    const before = ended;
    await read();
    if (ended === before) await recheck(); // the read may have run the check itself, or waited for one
  }

  const waits = () => Boolean(access && Array.isArray(access.projects) && access.projects.some((r) => r && model.INSTALL_PROBLEMS.has(r.problem)));

  // The window lost the focus or got it. Back from a page a row opened it checks once, and while a row waits for the App,
  // at most once in CHECK_AGAIN. A check that began before the window was back may have asked GitHub before the App was
  // installed, so the way back from a page waits for it and checks after it; one that began since, running or ended, is
  // the check it wants. `answers` says whether the deck does: with none to ask, what it said last stays.
  /** @param {boolean} focused @param {() => Promise<boolean>} [answers] */
  async function focus(focused, answers = async () => true) {
    const back = focused && away;
    away = !focused;
    const early = last;
    if (!back || !(await answers()) || !signedInHere()) return;
    const opened = openedOf === deck();
    if (opened) openedOf = "";
    const known = () => last.of === deck(); // whether the latest check was this deck's
    if (opened) {
      if (last === early && known()) await last.running;
      if (last !== early && known() && (last.running || access)) await last.running;
      else await recheck();
    } else if (waits() && (!known() || Date.now() - last.at >= CHECK_AGAIN)) await check();
  }

  // The offer of a personal account's own Projects board, put away with Keep the issues board, for this deck and that
  // owner. A sign-in for the board, started from the deck's menu, brings it back, so Setup can say why one failed.
  const awayOf = (key, owner) => `${key}\n${String(owner).toLowerCase()}`;
  const putAway = () => Object.keys(context.globalState.get(PUT_AWAY, {})).filter((one) => one.startsWith(`${deck()}\n`)).map((one) => one.slice(deck().length + 1));

  async function keepIssues(row) {
    await context.globalState.update(PUT_AWAY, { ...context.globalState.get(PUT_AWAY, {}), [awayOf(deck(), row.owner)]: true });
    changed();
  }

  async function offerAgain(key) {
    const kept = Object.entries(context.globalState.get(PUT_AWAY, {}));
    const others = kept.filter(([one]) => !one.startsWith(`${key}\n`));
    if (others.length !== kept.length) await context.globalState.update(PUT_AWAY, Object.fromEntries(others));
  }

  // With no App set the deck can only refuse a sign-in, so Sign in creates the App first.
  // Asked for before the deck's sign-in was first read, it waits for that read to know.
  async function signIn() {
    const key = deck();
    if (of !== key || !signin) await read();
    if (of === key && signin && signin.app === false) {
      await vscode.commands.executeCommand("finkydeck.githubCreateApp");
      return;
    }
    let answer;
    try {
      answer = await call("POST", "/api/signin");
    } catch (error) {
      vscode.window.showErrorMessage(`GitHub sign-in did not start: ${model.messageOf(error)}`);
      return;
    }
    if (mine(key)) [signin, access, last.running] = [answer, null, null];
    changed();
    await showCode(model.githubModel(answer, null, {}, Date.now() / 1000).rows.find((r) => r.code), "to sign the deck in");
  }

  // The code a sign-in waits for, copied as GitHub's page for it opens.
  async function showCode(row, why) {
    if (!row) return;
    const open = "Copy code and open GitHub";
    const chosen = await vscode.window.showInformationMessage(`Enter ${row.code} on GitHub ${why}.`,
      { modal: true, detail: `GitHub asks for it at ${row.url}. The deck waits for it and signs in by itself.` }, open);
    if (chosen !== open) return;
    await vscode.env.clipboard.writeText(row.code);
    await vscode.env.openExternal(vscode.Uri.parse(row.url));
  }

  // How to use the Projects boards of a personal account, which no GitHub App reaches. `private` puts the sign-in
  // that covers private repositories first, as the board's line about the items it cannot show asks for.
  async function board({ private: wider = false } = {}) {
    const key = deck();
    if (of !== key || !signin) await read();
    if (!own) { // asked for from the palette, with no project in a personal account yet
      const answer = await call("GET", "/api/signin/board").catch(() => null);
      if (mine(key)) own = answer;
    }
    const chosen = await vscode.window.showQuickPick([
      { label: "Sign in for this board", detail: "With an OAuth App of your own, which you create once on GitHub. The deck keeps and renews the sign-in.", run: signInBoard },
      { label: "Use a token instead", detail: "Paste a classic token with the project scope alone, or project and repo.", run: useToken },
      { label: "Move the board to an organization", detail: "The GitHub App reaches an organization's boards, so no other sign-in is needed.", run: moveBoard },
    ], { title: "A personal account's Projects board", placeHolder: "A GitHub App cannot reach it. How should the deck?" });
    if (chosen && deck() === key) await chosen.run(wider, key);
  }

  // A step on a GitHub page before the box that takes what it gave: whether to go on.
  async function stepOnGitHub(title, detail, url, ready) {
    const chosen = await vscode.window.showInformationMessage(title, { modal: true, detail }, OPEN, ready);
    if (chosen === OPEN) await vscode.env.openExternal(vscode.Uri.parse(url));
    return chosen === OPEN || chosen === ready;
  }

  async function signInBoard(wider, key) {
    if (!(own && own.app) && !(await nameOAuthApp(key))) return;
    const choices = [
      { label: "Public repositories", detail: "Asks GitHub for the project scope. Items from private repositories are counted, not shown.", private: false },
      { label: "Public and private repositories", private: true,
        detail: "Asks for project and repo. repo also gives write access to the code of all your repositories: GitHub has no narrower classic scope for private issues." },
    ];
    const scope = await vscode.window.showQuickPick(wider ? choices.reverse() : choices,
      { title: "What should the sign-in cover?", placeHolder: "The deck uses it for your Projects boards only", ignoreFocusOut: true });
    if (!scope || deck() !== key) return;
    await offerAgain(key); // a start GitHub refuses too: the deck keeps why, for the row to say
    if (deck() !== key) return;
    let answer;
    try {
      answer = await call("POST", "/api/signin/board", { private: scope.private });
    } catch (error) {
      changed();
      vscode.window.showErrorMessage(`The board's sign-in did not start: ${model.redact(model.messageOf(error))}`);
      return;
    }
    if (mine(key)) own = answer;
    changed();
    await showCode(model.boardCode(answer, Date.now() / 1000), "to sign the deck in for your Projects boards");
  }

  // The OAuth App's client id, kept in the config.toml of `key`'s deck, the one it was asked for: a window moved to another
  // deck meanwhile writes to neither. No client secret is asked for, and one pasted by mistake is refused.
  async function nameOAuthApp(key) {
    if (!(await stepOnGitHub("Create an OAuth App of your own for the board",
      "GitHub opens its new OAuth App page with the name and addresses filled in. Tick Enable Device Flow, press Register application, " +
      "then copy the Client ID and paste it in the next step. Make no client secret: the deck needs none.", NEW_OAUTH_APP, "I have a client ID"))) return false;
    const typed = await vscode.window.showInputBox({ title: "The OAuth App's Client ID", prompt: "It is not a secret, and is kept in the deck's settings (github_oauth_client_id)",
      ignoreFocusOut: true, validateInput: (text) => (/^[0-9a-f]{40}$/.test(text.trim()) ? "That looks like a client secret. Paste the Client ID"
        : /^[A-Za-z0-9._-]{1,64}$/.test(text.trim()) ? null : "Not a Client ID") });
    const still = () => deck() === key;
    if (!typed || !typed.trim() || !still()) return false;
    try {
      await commands.configSet({ scope: "deck", key: "github_oauth_client_id", value: typed.trim() }, still);
      if (!still()) return false;
      await commands.reloadConfig();
      return true;
    } catch (error) {
      vscode.window.showErrorMessage(`The Client ID was not saved: ${model.redact(model.messageOf(error))}`);
      return false;
    }
  }

  async function useToken(_wider, key) {
    if (!(await stepOnGitHub("Create a classic token for the board",
      "GitHub opens its new classic token page with the project scope ticked. Tick repo too only to show issues of private repositories: it also gives " +
      "write access to the code of all your repositories. The deck refuses a token with any other scope.", NEW_TOKEN, "I have a token"))) return;
    const token = await vscode.window.showInputBox({ title: "A classic token for your Projects boards", password: true, ignoreFocusOut: true,
      prompt: `The deck keeps it in ${model.tokenStore(process.platform)}, and VS Code keeps it nowhere` });
    if (!token || deck() !== key) return;
    const to = await reach();
    try {
      await commands.boardToken(token, () => deck() === key);
    } catch (error) {
      vscode.window.showErrorMessage(`The token was not kept: ${model.redact(model.messageOf(error))}`);
      return;
    }
    await offerAgain(key);
    await told(key, to);
  }

  // The deck the window is on, taken before a command that changes what it keeps; null when the window cannot sign in to it.
  const reach = () => here().catch(() => null);

  // `deck board` changed what is kept, in a process of its own: the running deck whose command that was, `to`, is told, and
  // reads the boards again. The window may be on another deck by now, whose own sign-in under way this would stop.
  async function told(key, to) {
    const answer = to && (await call("POST", "/api/signin/board", { changed: true }, { to }).catch(() => null));
    if (answer && mine(key)) own = answer;
    changed();
  }

  async function moveBoard() {
    const row = access && Array.isArray(access.projects) ? access.projects.find((r) => r && r.problem === "user_board") : null;
    const url = row ? model.githubLink(`https://github.com/${encodeURIComponent(row.owner)}?tab=projects`) : "";
    const chosen = await vscode.window.showInformationMessage("Move the board to an organization", { modal: true,
      detail: "On GitHub, open the board, choose Make a copy from its menu, and pick an organization that owns the issues repository of one of the " +
              "deck's projects. Then install the GitHub App there with write access to its Projects, and the board is in the picker." }, ...(url ? ["Open my projects"] : []));
    if (chosen && url) await vscode.env.openExternal(vscode.Uri.parse(url));
  }

  async function boardSignOut() {
    const label = "Sign out";
    const answer = await vscode.window.showWarningMessage("Sign the deck out of your personal account's Projects boards?",
      { modal: true, detail: `The deck drops the board's token from ${model.tokenStore(process.platform)}. The boards made of your repositories' issues stay.` }, label);
    if (answer !== label) return;
    const key = deck();
    try {
      const out = await call("POST", "/api/signout/board");
      if (mine(key)) own = out;
    } catch (error) {
      vscode.window.showErrorMessage(`The deck was not signed out of the board: ${model.redact(model.messageOf(error))}`);
    }
    changed();
  }

  // Reset sign-in drops the board's token too. The deck may not be running, so its command line does it.
  async function forgetBoard() {
    const key = deck();
    const to = await reach();
    try {
      await commands.boardSignOut(() => deck() === key);
    } catch (error) {
      vscode.window.showErrorMessage(`The sign-in for a personal account's board was not dropped: ${model.redact(model.messageOf(error))}`);
      return;
    }
    await told(key, to);
  }

  // The deck opens a one-shot page on 127.0.0.1 that posts the App's manifest to GitHub and takes the App back; it
  // keeps the App's key beside its tokens and names it in Settings, and its signin event then shows the sign-in row.
  // An App already set is replaced only once the user says so in the modal: an App the deck learns of later, while
  // the organization is asked for, is not, and the deck refuses to replace it. A window moved to another deck meanwhile
  // asks nothing of either.
  async function createApp() {
    const key = deck();
    if (of !== key || !signin) await read();
    const replace = "Replace the App";
    const replacing = of === key && Boolean(signin) && signin.app !== false;
    if (replacing && await vscode.window.showWarningMessage("Replace the deck's GitHub App?",
      { modal: true, detail: "The deck already signs in with a GitHub App. A new one takes its place in Settings, and the deck signs out of the old one." },
      replace) !== replace) return;
    const org = await vscode.window.showInputBox({ title: "Create GitHub App", prompt: "The organization to create it for; leave empty for your own account",
      validateInput: (text) => (!text || /^[A-Za-z0-9][A-Za-z0-9-]{0,38}$/.test(text) ? null : "Not an organization's name") });
    if (org === undefined || deck() !== key) return;
    let answer;
    try {
      answer = await call("POST", "/api/app", { ...(org ? { org } : {}), ...(replacing ? { replace: true } : {}) });
    } catch (error) {
      vscode.window.showErrorMessage(`The GitHub App was not created: ${model.redact(model.messageOf(error))}`);
      return;
    }
    if (answer && typeof answer.url === "string" && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/$/.test(answer.url)) {
      await vscode.env.openExternal(vscode.Uri.parse(answer.url));
    }
  }

  async function signOut() {
    const label = "Sign out";
    const answer = await vscode.window.showWarningMessage("Sign the deck out of GitHub?",
      { modal: true, detail: `The deck drops its GitHub tokens from ${model.tokenStore(process.platform)}. Its GitHub calls fail until you sign in again.` }, label);
    if (answer !== label) return;
    const key = deck();
    try {
      const out = await call("POST", "/api/signout");
      if (mine(key)) [signin, access, last.running] = [out, null, null];
    } catch (error) {
      vscode.window.showErrorMessage(`The deck was not signed out of GitHub: ${model.messageOf(error)}`);
    }
    changed();
  }

  // A row's page on github.com. GitHub tells a user's token nothing of an install request, so after the install
  // page for an organization the user cannot see an installation on, they are asked whether they sent one; only
  // a yes is remembered, for the row to say the install waits for the organization's approval.
  async function open(row) {
    const from = deck();
    if (row.code) await vscode.env.clipboard.writeText(row.code);
    if (await vscode.env.openExternal(vscode.Uri.parse(row.url))) openedOf = from;
    changed();
    // The row opened its App's install page, which names the App the request is for.
    const key = model.githubRequestKey(row.url, row.owner);
    if (row.problem !== "not_visible" || row.account !== "Organization" || !key) return;
    const sent = "I sent a request";
    const said = await vscode.window.showInformationMessage(
      `Did GitHub send your request for the App to the owners of ${row.owner}? Say so, and Setup shows it waiting for their approval.`, sent);
    if (said !== sent) return;
    const requested = { ...context.globalState.get(REQUESTED, {}), [key]: Date.now() / 1000 };
    await context.globalState.update(REQUESTED, requested);
    changed();
  }

  const pending = () => Boolean(of === deck() && ((signin && signin.pending) || (own && own.pending)));
  const shown = () => (of === deck() ? model.githubModel(signin, access, context.globalState.get(REQUESTED, {}), Date.now() / 1000, own, putAway())
                                     : model.githubModel(null, null, {}, 0));

  // What a read of the deck's state reads of the sign-in too: all of it when the deck comes up, while a code waits
  // or no App is set, and on every read while no event stream runs, as no signin event then says it changed.
  function polled({ cameUp, live }) {
    return cameUp || !live || pending() || !shown().app ? read() : undefined;
  }

  return {
    read, signIn, signOut, createApp, open, polled, pending, board, boardSignOut, forgetBoard, check, recheck, heard, focus, keepIssues,
    model: shown,
  };
}

module.exports = { create, REQUESTED };
