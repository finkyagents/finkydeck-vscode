// The deck's GitHub sign-in from the sidebar's Setup. The deck runs GitHub's device flow and keeps the tokens in
// the Keychain; this window only asks it to start, shows the code it is given, opens GitHub's page for it, and
// reads the sign-in again on the deck's `signin` event. Once signed in, it asks the deck whether the App reaches
// each project's repository, and model.githubModel turns each problem into one Setup row with its fix.
// No token passes through here: the deck's answers carry none.
"use strict";

const vscode = require("vscode");
const model = require("./model");

const REQUESTED = "finkydeck.githubRequested"; // lower-case owner -> when this profile opened its install page
const CHECK_TIMEOUT = 90000; // the check reads every installation and a repository per project

/**
 * @param {vscode.ExtensionContext} context
 * @param {{ call: (method: string, route: string, sent?: any, options?: { timeout?: number }) => Promise<any>,
 *           changed: () => void }} wiring
 */
function create(context, { call, changed }) {
  let signin = /** @type {any} */ (null);
  let access = /** @type {any} */ (null);
  let reading = /** @type {Promise<void> | null} */ (null);

  // GET /api/signin, and the access check whenever the deck is newly signed in. A lapsed check stays shown
  // after the deck drops the sign-in, so Setup still says why.
  function read() {
    reading = reading || (async () => {
      const was = Boolean(signin && signin.signed_in);
      try {
        signin = await call("GET", "/api/signin");
      } catch {
        signin = null;
      }
      if (!signin || !signin.signed_in) access = access && access.expired ? access : null;
      changed();
      if (signin && signin.signed_in && (!was || !access)) await check();
    })().finally(() => { reading = null; });
    return reading;
  }

  async function check() {
    try {
      access = await call("GET", "/api/signin/access", undefined, { timeout: CHECK_TIMEOUT });
    } catch (error) {
      access = { signed_in: true, expired: false, error: model.redact(error.message), projects: [] };
    }
    changed();
  }

  async function signIn() {
    let answer;
    try {
      answer = await call("POST", "/api/signin");
    } catch (error) {
      vscode.window.showErrorMessage(`GitHub sign-in did not start: ${error.message}`);
      return;
    }
    signin = answer;
    access = null;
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

  async function signOut() {
    const label = "Sign out";
    const answer = await vscode.window.showWarningMessage("Sign the deck out of GitHub?",
      { modal: true, detail: "The deck drops its GitHub tokens from the Keychain. Its GitHub calls fail until you sign in again." }, label);
    if (answer !== label) return;
    try {
      signin = await call("POST", "/api/signout");
      access = null;
    } catch (error) {
      vscode.window.showErrorMessage(`The deck was not signed out of GitHub: ${error.message}`);
    }
    changed();
  }

  // A row's page on github.com. Opening the install page for an organization is remembered, so the row can say
  // later that the install waits for the organization's approval.
  async function open(row) {
    if (row.problem === "not_installed" && row.account === "Organization") {
      const requested = { ...context.globalState.get(REQUESTED, {}), [row.owner.toLowerCase()]: Date.now() / 1000 };
      await context.globalState.update(REQUESTED, requested);
    }
    if (row.code) await vscode.env.clipboard.writeText(row.code);
    await vscode.env.openExternal(vscode.Uri.parse(row.url));
    changed();
  }

  return {
    read, signIn, signOut, open,
    check: async () => { await check(); },
    pending: () => Boolean(signin && signin.pending),
    model: () => model.githubModel(signin, access, context.globalState.get(REQUESTED, {}), Date.now() / 1000),
  };
}

module.exports = { create, REQUESTED };
