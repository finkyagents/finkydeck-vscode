// The deck's GitHub sign-in from the sidebar's Setup. The deck runs GitHub's device flow and keeps the tokens in
// the Keychain; this window only asks it to start, shows the code it is given, opens GitHub's page for it, and
// reads the sign-in again on the deck's `signin` event. Once signed in, it asks the deck whether the App reaches
// each project's repository, and model.githubModel turns each problem into one Setup row with its fix.
// What it read belongs to the deck it read it from, by URL and home: another deck's is not shown.
// No token passes through here: the deck's answers carry none.
"use strict";

const vscode = require("vscode");
const model = require("./model");

const REQUESTED = "finkydeck.githubRequested"; // model.githubRequestKey -> when the user said they asked the owners for that App
const CHECK_TIMEOUT = 90000; // the check reads every installation and a repository per project

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ call: (method: string, route: string, sent?: any, options?: { timeout?: number }) => Promise<any>,
 *           changed: () => void, deck: () => string }} wiring  deck: the deck calls go to now, as its URL and home
 */
function create(context, { call, changed, deck }) {
  let signin = /** @type {any} */ (null);
  let access = /** @type {any} */ (null);
  let of = ""; // the deck signin and access were read from
  let reading = /** @type {Promise<void> | null} */ (null);
  let readingOf = "";

  // Whether an answer from `key`'s deck is still the window's to keep. What was read from an earlier deck is
  // dropped then, so the first answer from a new one starts afresh.
  function mine(key) {
    if (deck() !== key) return false;
    if (of !== key) [signin, access, of] = [null, null, key];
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
      if (!signin || !signin.signed_in) access = access && access.expired ? access : null;
      changed();
      if (signin && signin.signed_in && (!was || !access)) await check();
    })().finally(() => { if (reading === running) reading = null; });
    reading = running;
    return running;
  }

  async function check() {
    const key = deck();
    let answer;
    try {
      answer = await call("GET", "/api/signin/access", undefined, { timeout: CHECK_TIMEOUT });
    } catch (error) {
      answer = { signed_in: true, expired: false, error: model.redact(error.message), projects: [] };
    }
    if (!mine(key)) return;
    access = answer;
    // An owner who may install the App, or an installation that appeared, ends the wait for an owner's approval.
    const asked = context.globalState.get(REQUESTED, {});
    const kept = model.githubRequested(asked, answer);
    if (Object.keys(kept).length !== Object.keys(asked).length) await context.globalState.update(REQUESTED, kept);
    changed();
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
      vscode.window.showErrorMessage(`GitHub sign-in did not start: ${error.message}`);
      return;
    }
    if (mine(key)) [signin, access] = [answer, null];
    changed();
    const row = model.githubModel(answer, null, {}, Date.now() / 1000).rows.find((r) => r.code);
    if (!row) return;
    const open = "Copy code and open GitHub";
    const chosen = await vscode.window.showInformationMessage(`Enter ${row.code} on GitHub to sign the deck in.`,
      { modal: true, detail: `GitHub asks for it at ${row.url}. The deck waits for it and signs in by itself.` }, open);
    if (chosen !== open) return;
    await vscode.env.clipboard.writeText(row.code);
    await vscode.env.openExternal(vscode.Uri.parse(row.url));
  }

  // The deck opens a one-shot page on 127.0.0.1 that posts the App's manifest to GitHub and takes the App back; it
  // keeps the App's key in the Keychain and names it in Settings, and its signin event then shows the sign-in row.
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
      vscode.window.showErrorMessage(`The GitHub App was not created: ${model.redact(error.message)}`);
      return;
    }
    if (answer && typeof answer.url === "string" && /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/$/.test(answer.url)) {
      await vscode.env.openExternal(vscode.Uri.parse(answer.url));
    }
  }

  async function signOut() {
    const label = "Sign out";
    const answer = await vscode.window.showWarningMessage("Sign the deck out of GitHub?",
      { modal: true, detail: "The deck drops its GitHub tokens from the Keychain. Its GitHub calls fail until you sign in again." }, label);
    if (answer !== label) return;
    const key = deck();
    try {
      const out = await call("POST", "/api/signout");
      if (mine(key)) [signin, access] = [out, null];
    } catch (error) {
      vscode.window.showErrorMessage(`The deck was not signed out of GitHub: ${error.message}`);
    }
    changed();
  }

  // A row's page on github.com. GitHub tells a user's token nothing of an install request, so after the install
  // page for an organization the user cannot see an installation on, they are asked whether they sent one; only
  // a yes is remembered, for the row to say the install waits for the organization's approval.
  async function open(row) {
    if (row.code) await vscode.env.clipboard.writeText(row.code);
    await vscode.env.openExternal(vscode.Uri.parse(row.url));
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

  const pending = () => Boolean(of === deck() && signin && signin.pending);
  const shown = () => (of === deck() ? model.githubModel(signin, access, context.globalState.get(REQUESTED, {}), Date.now() / 1000)
                                     : model.githubModel(null, null, {}, 0));

  // What a read of the deck's state reads of the sign-in too: all of it when the deck comes up, while a code waits
  // or no App is set, and on every read while no event stream runs, as no signin event then says it changed.
  function polled({ cameUp, live }) {
    return cameUp || !live || pending() || !shown().app ? read() : undefined;
  }

  return {
    read, signIn, signOut, createApp, open, polled, pending,
    check: async () => { await check(); },
    model: shown,
  };
}

module.exports = { create, REQUESTED };
