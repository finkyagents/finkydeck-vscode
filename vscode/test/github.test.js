// node --test vscode/test/*.test.js: the GitHub rows of the sidebar's Setup, from the deck's sign-in and its
// check of the App's access, one row per problem, each naming its fix.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const Module = require("node:module");
const model = require("../model");

// github.js requires("vscode"), which exists only inside VS Code: it gets a stand-in that keeps what it opens,
// copies and asks, and answers a question with `answer`.
/** @type {string[]} */
const opened = [];
/** @type {string[]} */
const copied = [];
/** @type {string[]} */
const asked = [];
/** @type {string[]} */
const failed = [];
/** @type {string[]} */
const ran = [];
/** @type {(message: string, ...rest: any[]) => string | undefined} */
let answer = () => undefined;
/** @type {(message: string, ...rest: any[]) => string | undefined} */
let warn = () => undefined;
/** @type {any[]} */
const boxes = []; // the options of each input box
/** @type {any[][]} */
const picks = []; // the items of each pick
/** @type {(items: any[]) => any} */
let pick = () => undefined;
/** @type {string | undefined | (() => Promise<string | undefined>)} */
let typed; // what the input box answers, or what it does while it is open
const vscode = {
  Uri: { parse: (/** @type {string} */ text) => ({ toString: () => text }) },
  env: { clipboard: { writeText: async (/** @type {string} */ text) => { copied.push(text); } },
         openExternal: async (/** @type {any} */ uri) => { opened.push(String(uri)); return true; } },
  window: { showInformationMessage: async (/** @type {string} */ message, /** @type {any[]} */ ...rest) => { asked.push(message); return answer(message, ...rest); },
            showWarningMessage: async (/** @type {string} */ message, /** @type {any[]} */ ...rest) => { asked.push(message); return warn(message, ...rest); },
            showInputBox: async (/** @type {any} */ options) => { boxes.push(options); return typeof typed === "function" ? typed() : typed; },
            showQuickPick: async (/** @type {any[]} */ items) => { picks.push(items); return pick(items); },
            showErrorMessage: async (/** @type {string} */ message) => { failed.push(message); return undefined; } },
  commands: { executeCommand: async (/** @type {string} */ command) => { ran.push(command); } },
};
const loader = /** @type {any} */ (Module);
const resolve = loader._resolveFilename;
loader._resolveFilename = function (/** @type {string} */ request, /** @type {unknown[]} */ ...rest) {
  return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
};
/** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
const githubHost = require("../github");

const NOW = 1_800_000_000;
const SIGNED = { signed_in: true, expires: NOW + 3600, refresh_expires: NOW + 86400, pending: null, error: "" };
const INSTALL = "https://github.com/apps/acme-finkydeck/installations/new";
const OTHER = "https://github.com/apps/other-deck/installations/new"; // another deck's App
const SETTINGS = "https://github.com/organizations/acme/settings/installations/42";
const row = (problem, extra = {}) => ({ project: "widgets", repo: "acme/widgets", owner: "acme", account: "Organization",
                                        problem, url: SETTINGS, ...extra });
const checked = (...projects) => ({ signed_in: true, expired: false, error: "", install: INSTALL, projects });
const rows = (signin, access, requested = {}) => model.githubModel(signin, access, requested, NOW).rows;

test("each problem the deck reports is one row that names its fix and opens the page to fix it", () => {
  const cases = [
    { problem: "not_installed", url: INSTALL, id: "acme", fix: /Fix: install your GitHub App on acme and give it acme\/widgets/ },
    { problem: "not_visible", url: INSTALL, id: "acme",
      fix: /Fix: install it on acme with acme\/widgets, or ask an owner of acme to install it or to add acme\/widgets to its installation/ },
    { problem: "not_selected", url: SETTINGS, id: "widgets", fix: /Fix: add acme\/widgets to the installation's repositories/ },
    { problem: "no_projects", url: SETTINGS, id: "acme", fix: /Fix: accept the App's requested permissions there, or ask an owner of acme to/ },
    { problem: "no_issue_fields", url: SETTINGS, id: "acme", fix: /Fix: accept the App's requested permissions there, or ask an owner of acme to/ },
  ];
  for (const { problem, url, id, fix } of cases) {
    const [shown] = rows(SIGNED, checked(row(problem)));
    assert.equal(shown.problem, problem);
    assert.match(shown.detail, fix, problem);
    // A repository's own problem is one row per project; an owner-wide one, one row per owner.
    assert.deepEqual([shown.action, shown.url, shown.id], ["githubOpen", url, `github-${problem}-${id}`], problem);
    assert.ok(shown.fix, problem);
  }
});

test("an installation without Issue fields names the permission, and how an App made before the deck asked for it gets it", () => {
  const [shown] = rows(SIGNED, checked(row("no_issue_fields")));
  assert.match(shown.label, /widgets: the GitHub App cannot read acme's issue fields/);
  assert.match(shown.detail, /lacks the organization's Issue fields permission \(read\), so its board shows no Priority/);
  assert.match(shown.detail, /An App made before the deck asked for it needs Issue fields: Read-only in the App's settings, under Permissions, first/);
  assert.equal(shown.fix, "Review permissions");
});

test("an organization the user said they asked for the App, which they still cannot see, waits for an owner's approval", () => {
  const asked = { "acme-finkydeck/acme": NOW - 3600 };
  const [shown] = rows(SIGNED, checked(row("not_visible", { url: "" })), asked);
  assert.equal(shown.problem, "approval_pending");
  assert.match(shown.label, /acme has not approved the GitHub App yet/);
  assert.match(shown.detail, /Fix: ask an owner of acme to approve the request in the organization's GitHub Apps settings/);
  assert.equal(shown.url, "https://github.com/organizations/acme/settings/installations");
  // A personal account has no one to approve, an owner installs at once, and a request older than 30 days is taken as not made.
  assert.equal(rows(SIGNED, checked(row("not_visible", { account: "User" })), asked)[0].problem, "not_visible");
  assert.equal(rows(SIGNED, checked(row("not_installed")), asked)[0].problem, "not_installed");
  assert.equal(rows(SIGNED, checked(row("not_visible")), { "acme-finkydeck/acme": NOW - 31 * 86400 })[0].problem, "not_visible");
  // A request is for one App: another App's, or one with no App named, waits for nothing.
  assert.equal(rows(SIGNED, { ...checked(row("not_visible")), install: OTHER }, asked)[0].problem, "not_visible");
  assert.equal(rows(SIGNED, { ...checked(row("not_visible")), install: "" }, asked)[0].problem, "not_visible");
});

test("an expired sign-in is one row whose fix signs in again, and hides the projects' rows", () => {
  const expired = { signed_in: false, expired: true, error: "GitHub refused the sign-in", install: "", projects: [] };
  const signedOut = { ...SIGNED, signed_in: false, expires: null, refresh_expires: null };
  const shown = rows(signedOut, expired);
  assert.equal(shown.length, 1);
  assert.deepEqual([shown[0].id, shown[0].label, shown[0].action], ["github-expired", "The GitHub sign-in expired", "githubSignIn"]);
  assert.match(shown[0].detail, /^GitHub refused the sign-in\. Fix: sign in to GitHub again\.$/);
  assert.deepEqual(rows({ ...SIGNED, refresh_expires: NOW - 1 }, checked())[0].id, "github-expired");
  // A check made before the sign-in ran out offers no fix of its own beside it.
  const earlier = checked(row("not_selected"), row("no_projects"));
  assert.deepEqual(rows({ ...SIGNED, refresh_expires: NOW - 1 }, earlier).map((r) => r.id), ["github-expired"]);
  assert.deepEqual(rows(SIGNED, { ...earlier, expired: true }).map((r) => r.id), ["github-expired"]);
});

test("signed out, Setup offers the sign-in; while a code waits, it shows the code and opens GitHub's page", () => {
  const out = rows({ signed_in: false, pending: null, error: "The code lapsed before it was entered" }, null);
  assert.deepEqual(out.map((r) => [r.id, r.action]), [["github-signin", "githubSignIn"]]);
  assert.match(out[0].detail, /^The code lapsed before it was entered\. Fix: sign in/);
  const pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: NOW + 600 };
  const [code] = rows({ signed_in: false, pending, error: "" }, null);
  assert.deepEqual([code.code, code.action, code.url], ["WDJB-MJHT", "githubOpen", "https://github.com/login/device"]);
  // A code that lapsed, or a page off github.com, is not shown.
  assert.equal(rows({ signed_in: false, pending: { ...pending, expires: NOW - 1 } }, null)[0].id, "github-signin");
  assert.equal(rows({ signed_in: false, pending: { ...pending, verification_uri: "https://example.com/device" } }, null)[0].id, "github-signin");
});

test("with no GitHub App set, Setup's first row offers to create one and the sign-in row waits for it", () => {
  const none = { signed_in: false, expires: null, refresh_expires: null, app: false, pending: null, error: "" };
  const shown = rows(none, null);
  assert.deepEqual(shown.map((r) => [r.id, r.label, r.action]),
                   [["github-app", "No GitHub App yet", "githubCreateApp"], ["github-signin", "Not signed in to GitHub", undefined]]);
  assert.equal(shown[0].fix, "Create GitHub App");
  assert.match(shown[0].detail, /Fix: create it on GitHub from here/);
  assert.deepEqual([shown[1].fix, shown[1].detail], ["", "Waits for the GitHub App above."]);
  // Nothing in Setup or the deck's menu asks the deck to start a sign-in that can only fail.
  const github = model.githubModel(none, null, {}, NOW);
  assert.deepEqual(model.sidebarMessage({ command: shown[0].action, id: shown[0].id }, { github: github.rows }), { command: "githubCreateApp" });
  const state = { runner: { slots: 1, in_use: 0, limits: {} }, deck: { version: "0.2.0" }, tasks: [], projects: [] };
  const side = model.sidebarModel({ state, offline: null, url: "http://127.0.0.1:8770", now: NOW, versions: {}, github });
  assert.deepEqual(side.github, { signedIn: false, app: false, known: true });
});

test("with no GitHub App set, a kept sign-in that ran out offers the App, not a sign-in again", () => {
  const app = (/** @type {any[]} */ shown) => shown.map((r) => [r.id, r.action, r.fix]);
  const waiting = [["github-app", "githubCreateApp", "Create GitHub App"], ["github-expired", undefined, ""]];
  assert.deepEqual(app(rows({ ...SIGNED, app: false, refresh_expires: NOW - 1 }, checked())), waiting);
  assert.deepEqual(app(rows({ ...SIGNED, app: false }, { ...checked(row("not_selected")), expired: true })), waiting);
  assert.equal(rows({ ...SIGNED, app: false, refresh_expires: NOW - 1 }, null)[1].detail, "Waits for the GitHub App above.");
  assert.equal(model.githubModel({ ...SIGNED, app: false }, checked(), {}, NOW).app, false);
});

test("once a GitHub App is set, the sign-in row offers the sign-in again", () => {
  for (const app of [true, undefined]) { // a deck that does not say has an App, as before it could
    const shown = rows({ signed_in: false, expires: null, refresh_expires: null, app, pending: null, error: "" }, null);
    assert.deepEqual(shown.map((r) => [r.id, r.action, r.fix]), [["github-signin", "githubSignIn", "Sign in to GitHub"]], String(app));
    assert.equal(model.githubModel({ signed_in: false, app }, null, {}, NOW).app, true);
  }
  // A sign-in that still holds keeps working with no App set: nothing needs signing in again.
  assert.deepEqual(rows({ ...SIGNED, app: false }, checked()), []);
});

test("a check that did not finish says why and offers it again; a check with nothing wrong adds no row", () => {
  assert.deepEqual(rows(SIGNED, { ...checked(), error: "Could not reach GitHub" }).map((r) => [r.id, r.action]),
                   [["github-unchecked", "githubCheck"]]);
  assert.deepEqual(rows(SIGNED, checked(row(""))), []);
  assert.deepEqual(model.githubModel(null, null, {}, NOW), { signedIn: false, app: true, known: false, rows: [] });
});

test("until the deck's sign-in is first read, the deck's menu offers no GitHub sign-in action", () => {
  const state = { runner: { slots: 1, in_use: 0, limits: {} }, deck: { version: "0.2.0" }, tasks: [], projects: [] };
  const side = (/** @type {any} */ github) => model.sidebarModel({ state, offline: null, url: "http://127.0.0.1:8770", now: NOW, versions: {}, github }).github;
  assert.equal(side(model.githubModel(null, null, {}, NOW)).known, false);
  assert.equal(side(null).known, false);
  assert.equal(side(model.githubModel({ signed_in: false, pending: null, error: "" }, null, {}, NOW)).known, true);
});

test("a row's link is only ever a github.com page; with no App name set, the install row opens Settings to pick one", () => {
  assert.equal(model.githubLink("https://github.com/login/device"), "https://github.com/login/device");
  for (const bad of ["http://github.com/x", "https://github.com.evil.test/", "https://github.com/a b", "javascript:alert(1)", 7]) {
    assert.equal(model.githubLink(bad), "", String(bad));
  }
  const [shown] = rows(SIGNED, { ...checked(row("not_installed")), install: "" });
  assert.deepEqual([shown.fix, shown.action, shown.url], ["Name the App in Settings", "openSettings", ""]);
  assert.match(shown.detail, /^Fix: install your GitHub App on acme and give it acme\/widgets\. /);
  assert.match(shown.detail, /set github_app_slug in Settings to your App's name, the last part of its github\.com\/apps\/ address/);
  assert.deepEqual(model.sidebarMessage({ command: shown.action, id: shown.id }, { github: [shown] }), { command: "openSettings" });
  const [moved] = rows(SIGNED, checked(row("not_selected", { url: "https://evil.test/settings" })));
  assert.deepEqual([moved.action, moved.url], [undefined, ""]);
});

test("the sidebar joins the GitHub rows to Setup while the deck runs, and opens only a row it showed", () => {
  const github = model.githubModel(SIGNED, checked(row("not_selected")), {}, NOW);
  const state = { runner: { slots: 1, in_use: 0, limits: {} }, deck: { version: "0.2.0" }, tasks: [], projects: [] };
  const shown = model.sidebarModel({ state, offline: null, url: "http://127.0.0.1:8770", now: NOW, versions: {}, github });
  assert.deepEqual(shown.deck.setup.map((r) => r.id), ["github-not_selected-widgets"]);
  assert.equal(shown.github.signedIn, true);
  const stopped = model.sidebarModel({ state: null, offline: "stopped", url: "http://127.0.0.1:8770", now: NOW, versions: {}, github });
  assert.deepEqual(stopped.deck.setup, []);
  const known = { github: github.rows };
  assert.deepEqual(model.sidebarMessage({ command: "githubOpen", id: "github-not_selected-widgets" }, known),
                   { command: "githubOpen", row: github.rows[0] });
  assert.equal(model.sidebarMessage({ command: "githubOpen", id: "github-other" }, known), null);
  assert.equal(model.sidebarMessage({ command: "githubOpen", id: "github-not_selected-widgets", url: "https://evil.test" }, { github: [] }), null);
  for (const command of ["githubSignIn", "githubSignOut", "githubCheck", "githubCreateApp"]) assert.deepEqual(model.sidebarMessage({ command }, known), { command });
});

// The host side, github.js, against a stand-in deck: `answers` by "METHOD route", each a value or a function of the deck.
function host(/** @type {Record<string, any>} */ answers, deck = () => "http://127.0.0.1:8770\n/home", runs = {}, signedIn = () => {}) {
  const store = /** @type {Record<string, any>} */ ({});
  const context = /** @type {any} */ ({ globalState: { get: (/** @type {string} */ key, /** @type {any} */ fallback) => store[key] ?? fallback,
                                                         update: async (/** @type {string} */ key, /** @type {any} */ value) => { store[key] = value; } } });
  /** @type {string[]} */
  const calls = [];
  const call = async (/** @type {string} */ method, /** @type {string} */ route, /** @type {any} */ sent, /** @type {any} */ { to = deck() } = {}) => {
    const key = `${method} ${route}`;
    calls.push(`${to} ${key}${sent === undefined ? "" : ` ${JSON.stringify(sent)}`}`);
    const got = answers[key];
    return typeof got === "function" ? got(to) : got;
  };
  /** @type {any[]} */
  const ran = []; // the deck commands run, with what each was given
  const run = (/** @type {string} */ name) => async (/** @type {any} */ given = undefined) => { ran.push(given === undefined || typeof given === "function" ? [name] : [name, given]); };
  const commands = { configSet: run("configSet"), reloadConfig: run("reloadConfig"), boardToken: run("boardToken"), boardSignOut: run("boardSignOut"), ...runs };
  return { github: githubHost.create(context, { call, here: async () => deck(), changed: () => {}, deck, commands, signedIn }), calls, store, ran };
}

test("Sign in shows the code, then copies it and opens GitHub's verification page", async () => {
  opened.length = copied.length = asked.length = 0;
  const pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: Date.now() / 1000 + 900 };
  const { github } = host({ "POST /api/signin": { signed_in: false, pending, error: "" } });
  answer = (_message, _options, ...choices) => choices[0];
  await github.signIn();
  assert.match(asked[0], /Enter WDJB-MJHT on GitHub/);
  assert.deepEqual([opened, copied], [["https://github.com/login/device"], ["WDJB-MJHT"]]);
});

test("with no GitHub App set, Sign in creates one instead of asking the deck, so no error shows", async () => {
  failed.length = ran.length = 0;
  const { github, calls } = host({ "GET /api/signin": { signed_in: false, app: false, pending: null, error: "" },
                                   "POST /api/signin": () => { throw new Error("Name the GitHub App to sign in with"); } });
  await github.read();
  await github.signIn();
  assert.deepEqual([calls.map((c) => c.split(" ").slice(1).join(" ")), ran, failed], [["GET /api/signin"], ["finkydeck.githubCreateApp"], []]);
});

test("Sign in asked for while the deck's sign-in is first read waits for that read, then creates the App with none", async () => {
  failed.length = ran.length = 0;
  let release = () => {};
  const gate = new Promise((done) => { release = () => done(undefined); });
  const { github, calls } = host({ "GET /api/signin": async () => { await gate; return { signed_in: false, app: false, pending: null, error: "" }; },
                                   "POST /api/signin": () => { throw new Error("Name the GitHub App to sign in with"); } });
  const first = github.read();
  const asked = github.signIn();
  release();
  await Promise.all([first, asked]);
  assert.deepEqual([calls.map((c) => c.split(" ").slice(1).join(" ")), ran, failed], [["GET /api/signin"], ["finkydeck.githubCreateApp"], []]);
  // With no read under way, Sign in reads the sign-in first.
  const alone = host({ "GET /api/signin": { signed_in: false, app: false, pending: null, error: "" },
                       "POST /api/signin": () => { throw new Error("Name the GitHub App to sign in with"); } });
  await alone.github.signIn();
  assert.deepEqual(alone.calls.map((c) => c.split(" ").slice(1).join(" ")), ["GET /api/signin"]);
  assert.deepEqual(failed, []);
});

test("with no GitHub App set and a kept sign-in that ran out, Sign in creates the App and asks the deck nothing", async () => {
  failed.length = ran.length = 0;
  const now = Date.now() / 1000;
  const { github, calls } = host({ "GET /api/signin": { ...SIGNED, app: false, expires: now - 60, refresh_expires: now - 1 },
                                   "POST /api/signin": () => { throw new Error("Name the GitHub App to sign in with"); } });
  await github.read();
  await github.signIn();
  assert.deepEqual([calls.filter((c) => c.includes("POST")), ran, failed], [[], ["finkydeck.githubCreateApp"], []]);
});

test("while no event stream runs, each read of the deck's state reads the sign-in again, so a cleared App shows", async () => {
  let app = true;
  const { github, calls } = host({ "GET /api/signin": () => ({ signed_in: false, app, pending: null, error: "" }) });
  await github.polled({ cameUp: true, live: false });
  assert.deepEqual(github.model().rows.map((r) => r.action), ["githubSignIn"]);
  app = false; // the client id was cleared, and no signin event says so
  await github.polled({ cameUp: false, live: false });
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-app", "github-signin"]);
  // With the stream up, its signin event says when the sign-in changes: once an App is set, a poll reads no more.
  app = true;
  await github.polled({ cameUp: false, live: true });
  const read = calls.length;
  await github.polled({ cameUp: false, live: true });
  assert.equal(calls.length, read);
});

test("the deck newly signed in tells the window once, so Setup is checked again with no terminal", async () => {
  let signed = false;
  let told = 0;
  const { github } = host({ "GET /api/signin": () => (signed ? SIGNED : { signed_in: false, app: true, pending: null, error: "" }),
                            "GET /api/signin/access": checked() }, undefined, {}, () => { told += 1; });
  await github.read();
  assert.equal(told, 0);
  signed = true;
  await github.read();
  assert.equal(told, 1);
  await github.read();
  assert.equal(told, 1);
});

test("opening the install page for an organization records a request only when the user says they sent one", async () => {
  opened.length = copied.length = asked.length = 0;
  const signed = { ...SIGNED, expires: Date.now() / 1000 + 3600, refresh_expires: Date.now() / 1000 + 86400 };
  const { github } = host({ "GET /api/signin": signed, "GET /api/signin/access": checked(row("not_visible", { url: "" })) });
  await github.read();
  const [shown] = github.model().rows;
  assert.deepEqual([shown.problem, shown.url, shown.action], ["not_visible", INSTALL, "githubOpen"]);
  answer = () => undefined; // the page was closed with no request sent
  await github.open(shown);
  assert.deepEqual(opened, [INSTALL]);
  assert.match(asked[0], /acme/);
  assert.deepEqual(github.model().rows.map((r) => [r.problem, r.url]), [["not_visible", INSTALL]]);
  answer = (_message, ...choices) => choices[0];
  await github.open(shown);
  assert.deepEqual(github.model().rows.map((r) => r.problem), ["approval_pending"]);
});

test("a remembered request is dropped once the user may install the App themselves, or an installation appears", () => {
  const other = { "other-deck/acme": NOW - 60, "other-deck/beta": NOW - 60 };
  const asked = { "acme-finkydeck/acme": NOW - 3600, "acme-finkydeck/beta": NOW - 3600, "acme-finkydeck/gone": NOW - 3600, ...other };
  const beta = row("", { owner: "beta", repo: "beta/x" });
  // An owner installs at once, and an installation the user sees needs no approval; an organization they still
  // cannot see keeps waiting, and one the check did not reach keeps what was said of it. Another App's requests
  // are not this check's to end.
  assert.deepEqual(model.githubRequested(asked, checked(row("not_installed", { owner: "Acme" }), beta, row("not_visible", { owner: "gone" }))),
                   { "acme-finkydeck/gone": NOW - 3600, ...other });
  assert.deepEqual(model.githubRequested(asked, checked(row("not_selected"), row("no_projects", { owner: "beta" }))),
                   { "acme-finkydeck/gone": NOW - 3600, ...other });
  // With no App named, the check cannot say whose request it would end.
  assert.deepEqual(model.githubRequested(asked, { ...checked(row("not_installed")), install: "" }), asked);
  assert.deepEqual(model.githubRequested(asked, checked()), asked);
  // A check that failed or ran out says nothing of any installation.
  assert.deepEqual(model.githubRequested(asked, { ...checked(row("not_installed")), error: "GitHub did not answer" }), asked);
  assert.deepEqual(model.githubRequested(asked, { ...checked(row("not_installed")), expired: true }), asked);
  assert.deepEqual(model.githubRequested(asked, null), asked);
});

test("an organization owner shown waiting for approval sees Install the App once the deck says they may install it", async () => {
  opened.length = copied.length = asked.length = 0;
  const signed = { ...SIGNED, expires: Date.now() / 1000 + 3600, refresh_expires: Date.now() / 1000 + 86400 };
  let access = checked(row("not_visible", { url: "" }));
  const { github, store } = host({ "GET /api/signin": signed, "GET /api/signin/access": () => access });
  await github.read();
  answer = (_message, ...choices) => choices[0];
  await github.open(github.model().rows[0]);
  assert.deepEqual(github.model().rows.map((r) => r.problem), ["approval_pending"]);
  access = checked(row("not_installed", { url: "" }));
  await github.check();
  assert.deepEqual(github.model().rows.map((r) => [r.problem, r.fix, r.url]), [["not_installed", "Install the App", INSTALL]]);
  assert.deepEqual(store[githubHost.REQUESTED], {});
  // The request is not remembered any more, so a later check that cannot see the App shows it not visible.
  access = checked(row("not_visible", { url: "" }));
  await github.check();
  assert.deepEqual(github.model().rows.map((r) => r.problem), ["not_visible"]);
});

test("a request for one deck's App waits on after another deck's App, on the same organization, is installed or may be", async () => {
  opened.length = copied.length = asked.length = 0;
  const signed = { ...SIGNED, expires: Date.now() / 1000 + 3600, refresh_expires: Date.now() / 1000 + 86400 };
  let deck = "http://127.0.0.1:8770\n/a";
  const answers = { "GET /api/signin": signed,
                    "GET /api/signin/access": (/** @type {string} */ at) => at.endsWith("/a") ? checked(row("not_visible", { url: "" }))
                                                                                         : { ...checked(row("not_installed", { url: "" })), install: OTHER } };
  const { github, store } = host(answers, () => deck);
  await github.read();
  answer = (_message, ...choices) => choices[0];
  await github.open(github.model().rows[0]);
  assert.deepEqual(github.model().rows.map((r) => r.problem), ["approval_pending"]);
  const said = { ...store[githubHost.REQUESTED] };
  deck = "http://127.0.0.1:8771\n/b";
  await github.read();
  assert.deepEqual(github.model().rows.map((r) => [r.problem, r.url]), [["not_installed", OTHER]]);
  answers["GET /api/signin/access"] = (/** @type {string} */ at) => at.endsWith("/a") ? checked(row("not_visible", { url: "" }))
                                                                                     : { ...checked(row("", { url: "" })), install: OTHER };
  await github.check();
  assert.deepEqual(store[githubHost.REQUESTED], said);
  deck = "http://127.0.0.1:8770\n/a";
  await github.read();
  assert.deepEqual(github.model().rows.map((r) => r.problem), ["approval_pending"]);
});

test("a window moved to another deck reads and checks that deck anew, and drops a late answer from the one before", async () => {
  let deck = "http://127.0.0.1:8770\n/a";
  /** @type {(value?: unknown) => void} */
  let release = () => {};
  let late = false;
  const signed = { ...SIGNED, expires: Date.now() / 1000 + 3600, refresh_expires: Date.now() / 1000 + 86400 };
  const access = (/** @type {string} */ which) => which.endsWith("/a")
    ? checked(row("not_selected", { project: "old" })) : checked(row("no_projects", { project: "new", owner: "beta" }));
  const { github, calls } = host({ "GET /api/signin": signed,
    "GET /api/signin/access": async (/** @type {string} */ which) => {
      if (late && which.endsWith("/a")) await new Promise((resolve) => { release = resolve; });
      return access(which);
    } }, () => deck);
  await github.read();
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-not_selected-old"]);
  deck = "http://127.0.0.1:8770\n/b";
  await github.read();
  assert.deepEqual(calls.filter((c) => c.endsWith("/api/signin/access")).map((c) => c.split(" ")[0].split("\n")[1]), ["/a", "/b"]);
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-no_projects-beta"]);
  // A check of the first deck answers only after the window moved on: it is not shown.
  deck = "http://127.0.0.1:8770\n/a";
  late = true;
  const checking = github.check();
  deck = "http://127.0.0.1:8770\n/b";
  release();
  await checking;
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-no_projects-beta"]);
});

test("Create GitHub App asks the deck for its one-shot page and opens it, for the account or an organization named", async () => {
  opened.length = failed.length = asked.length = 0;
  const none = { signed_in: false, app: false, pending: null, error: "" };
  const { github, calls } = host({ "GET /api/signin": none, "POST /api/app": { url: "http://127.0.0.1:53111/", expires: NOW } });
  typed = "";
  await github.createApp();
  typed = "acme";
  await github.createApp();
  assert.deepEqual(calls.filter((c) => c.includes("POST")).map((c) => c.split(" ").slice(1).join(" ")),
                   ["POST /api/app {}", 'POST /api/app {"org":"acme"}']);
  assert.deepEqual([opened, asked, failed], [["http://127.0.0.1:53111/", "http://127.0.0.1:53111/"], [], []]);
  typed = undefined; // the question was dismissed
  await github.createApp();
  assert.equal(calls.filter((c) => c.includes("POST")).length, 2);
  // Only the deck's own page on 127.0.0.1 is opened.
  const elsewhere = host({ "GET /api/signin": none, "POST /api/app": { url: "https://evil.test/" } });
  typed = "";
  await elsewhere.github.createApp();
  assert.equal(opened.length, 2);
});

test("an App already set is replaced only after the modal says so", async () => {
  opened.length = failed.length = asked.length = 0;
  const set = { signed_in: true, app: true, pending: null, error: "" };
  const { github, calls } = host({ "GET /api/signin": set, "GET /api/signin/access": checked(),
                                   "POST /api/app": { url: "http://127.0.0.1:53111/" } });
  typed = "";
  warn = () => undefined;
  await github.createApp();
  assert.deepEqual([calls.filter((c) => c.includes("POST")), opened], [[], []]);
  assert.match(asked[0], /Replace the deck's GitHub App/);
  warn = (_message, _options, ...choices) => choices[0];
  await github.createApp();
  assert.deepEqual(calls.filter((c) => c.includes("POST")).map((c) => c.split(" ").slice(2).join(" ")), ['/api/app {"replace":true}']);
  assert.deepEqual(opened, ["http://127.0.0.1:53111/"]);
  warn = () => undefined;
  // A refusal shows why.
  const refused = host({ "GET /api/signin": { ...set, app: false }, "POST /api/app": () => { throw new Error("The deck is stopping"); } });
  await refused.github.createApp();
  assert.deepEqual(failed, ["The GitHub App was not created: The deck is stopping"]);
});

test("an App set while the organization is asked for is not replaced unasked, and a deck changed meanwhile gets nothing", async () => {
  opened.length = failed.length = asked.length = 0;
  warn = (_message, _options, ...choices) => choices[0]; // a modal, had one been shown, would say replace
  const answers = { "GET /api/signin": { signed_in: false, app: false, pending: null, error: "" }, "GET /api/signin/access": checked(),
                    "POST /api/app": { url: "http://127.0.0.1:53111/" } };
  let deck = "http://127.0.0.1:8770\n/a";
  const { github, calls } = host(answers, () => deck);
  typed = async () => { // the deck learns of an App set in Settings while the box is open
    answers["GET /api/signin"] = { signed_in: false, app: true, pending: null, error: "" };
    await github.read();
    return "";
  };
  await github.createApp();
  assert.deepEqual([calls.filter((c) => c.includes("POST")).map((c) => c.split(" ").slice(1).join(" ")), asked],
                   [["POST /api/app {}"], []]);
  answers["GET /api/signin"] = { signed_in: false, app: false, pending: null, error: "" };
  await github.read();
  typed = async () => { deck = "http://127.0.0.1:8770\n/b"; return ""; };
  await github.createApp();
  assert.equal(calls.filter((c) => c.includes("POST")).length, 1);
  typed = "";
  warn = () => undefined;
});

// A personal account's own Projects board, which takes a sign-in of its own.
const own = (extra = {}) => ({ signed_in: false, private: false, app: true, expired: false, error: "", pending: null, ...extra });
const SOLO = { project: "notes, open", repo: "solo/notes, solo/open", owner: "solo", account: "User", url: "" };
const personal = checked(row("user_board", SOLO), row(""));
const boardRows = (/** @type {any} */ board, access = personal) => model.githubModel(SIGNED, access, {}, NOW, board).rows;
const posts = (/** @type {string[]} */ calls) => calls.filter((c) => c.includes("POST")).map((c) => c.split(" ").slice(1).join(" "));
const live = () => ({ ...SIGNED, expires: Date.now() / 1000 + 3600, refresh_expires: Date.now() / 1000 + 86400 });

test("only a personal account has the board's row, an offer that goes once signed in and comes back when GitHub ends it", () => {
  const [shown, ...more] = boardRows(own());
  assert.deepEqual([shown.id, shown.action, shown.optional, more], ["github-user_board-solo", "githubBoard", true, []]);
  assert.equal(shown.label, "notes, open: solo is a personal account");
  assert.match(shown.detail, /GitHub App cannot reach a Projects board that a personal account owns/);
  assert.deepEqual(boardRows(own(), checked(row(""))), []);
  assert.deepEqual(boardRows(null), []); // not read yet
  assert.deepEqual(boardRows(own({ signed_in: true })), []);
  const [again] = boardRows(own({ expired: true, error: "GitHub refused it" }));
  assert.deepEqual([again.fix, again.action, again.optional], ["Sign in again", "githubBoard", undefined]);
  assert.match(again.detail, /^GitHub refused it\. /);
  const [failed] = boardRows(own({ error: "GitHub gave a token with project and repo" }));
  assert.match(failed.detail, /^GitHub gave a token with project and repo\. /);
  // A wider sign-in that was not kept leaves the one before, and says why.
  const [kept] = boardRows(own({ signed_in: true, error: "GitHub gave a token with project" }));
  assert.deepEqual([kept.label, kept.optional, kept.action], ["The new sign-in for solo's Projects boards was not kept", true, "githubBoard"]);
  const pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: NOW + 600 };
  const [code] = boardRows(own({ pending }));
  assert.deepEqual([code.code, code.action, code.url], ["WDJB-MJHT", "githubOpen", "https://github.com/login/device"]);
  assert.deepEqual(model.sidebarMessage({ command: "githubOpen", id: code.id }, { github: [code] }), { command: "githubOpen", row: code });
  for (const command of ["githubBoard", "githubBoardSignOut"]) assert.deepEqual(model.sidebarMessage({ command }, {}), { command });
});

test("a personal account with no installation shown has the App's row and the board's, with what ended its sign-in", () => {
  const access = checked(row("not_installed", SOLO), row("user_board", SOLO));
  assert.deepEqual(boardRows(own(), access).map((r) => [r.id, r.fix]),
                   [["github-not_installed-solo", "Install the App"], ["github-user_board-solo", "Use its Projects board"]]);
  assert.deepEqual(boardRows(own({ expired: true, error: "GitHub refused it" }), access).map((r) => r.fix), ["Install the App", "Sign in again"]);
});

test("the deck's menu offers to sign out of the board only while signed in for it", () => {
  const state = { runner: { slots: 1, in_use: 0, limits: {} }, deck: { version: "0.2.0" }, tasks: [], projects: [] };
  const side = (/** @type {any} */ board) => model.sidebarModel({ state, offline: null, url: "http://127.0.0.1:8770", now: NOW, versions: {},
                                                                github: model.githubModel(SIGNED, personal, {}, NOW, board) }).github;
  assert.equal(side(own({ signed_in: true })).ownBoard, true);
  assert.equal(side(own()).ownBoard, undefined);
});

test("the board's sign-in is read only where a project's issues are in a personal account", async () => {
  const answers = { "GET /api/signin": live(), "GET /api/signin/access": checked(row("")), "GET /api/signin/board": own() };
  const { github, calls } = host(answers);
  await github.read();
  assert.ok(!calls.some((c) => c.endsWith("/api/signin/board")));
  answers["GET /api/signin/access"] = personal;
  await github.check();
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-user_board-solo"]);
  answers["GET /api/signin/board"] = own({ signed_in: true });
  await github.read(); // as the deck's signin event asks for
  assert.deepEqual(github.model().rows, []);
});

test("Sign in for this board asks what to cover, says what repo allows, and shows the code with Copy", async () => {
  opened.length = copied.length = asked.length = picks.length = 0;
  const pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: Date.now() / 1000 + 900 };
  const { github, calls } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own(),
                                   "POST /api/signin/board": own({ pending }) });
  await github.read();
  answer = (_message, ...choices) => choices.find((c) => typeof c === "string");
  pick = (items) => items[0];
  await github.board();
  assert.deepEqual(picks[0].map((i) => i.label), ["Sign in for this board", "Use a token instead", "Move the board to an organization"]);
  assert.deepEqual(picks[1].map((i) => i.label), ["Public repositories", "Public and private repositories"]);
  assert.match(picks[1][1].detail, /write access to the code of all your repositories.*no narrower classic scope/);
  assert.deepEqual(posts(calls), ['POST /api/signin/board {"private":false}']);
  assert.match(asked[0], /Enter WDJB-MJHT on GitHub/);
  assert.deepEqual([copied, opened], [["WDJB-MJHT"], ["https://github.com/login/device"]]);
  // From the line about blank items, the wider choice comes first.
  picks.length = 0;
  await github.board({ private: true });
  assert.equal(picks[1][0].label, "Public and private repositories");
  assert.equal(posts(calls).at(-1), 'POST /api/signin/board {"private":true}');
  pick = () => undefined; // dismissed: nothing is asked of the deck
  await github.board();
  assert.equal(posts(calls).length, 2);
});

test("with no OAuth App set, the steps and GitHub's page come first, and the client id goes through deck config set", async () => {
  opened.length = asked.length = boxes.length = picks.length = failed.length = 0;
  const { github, calls, ran: commands } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal,
    "GET /api/signin/board": own({ app: false }), "POST /api/signin/board": own() });
  await github.read();
  pick = (items) => items[0];
  answer = (_message, _options, ...choices) => choices[0];
  typed = " Ov23liAbc ";
  await github.board();
  assert.match(opened[0], /^https:\/\/github\.com\/settings\/applications\/new\?/);
  assert.match(asked[0], /OAuth App/);
  assert.deepEqual(commands, [["configSet", { scope: "deck", key: "github_oauth_client_id", value: "Ov23liAbc" }], ["reloadConfig"]]);
  assert.deepEqual(posts(calls), ['POST /api/signin/board {"private":false}']);
  assert.match(boxes[0].validateInput("0123456789abcdef0123456789abcdef01234567"), /client secret/);
  assert.equal(boxes[0].validateInput("Ov23liAbc"), null);
  assert.ok(boxes[0].validateInput("two words"));
  typed = undefined; // dismissed
  await github.board();
  assert.equal(commands.length, 2);
});

test("a window moved to another deck while the board's sign-in is set up writes nothing to either", async () => {
  const answers = { "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own({ app: false }), "POST /api/signin/board": own() };
  const one = "http://127.0.0.1:8770\n/home", other = "http://127.0.0.1:8770\n/elsewhere";
  let deck = one;
  for (const choice of [0, 1]) { // the OAuth App's client id, and a token
    failed.length = 0;
    deck = one;
    const moved = host(answers, () => deck);
    await moved.github.read();
    pick = (items) => items[choice];
    answer = (_message, _options, ...choices) => choices.at(-1);
    typed = async () => { deck = other; return "Ov23liAbc"; };
    await moved.github.board();
    assert.deepEqual([moved.ran, posts(moved.calls), failed], [[], [], []]);
  }
  // Moved once the command is asked for: the command is told which deck it is for, and the rest is left out.
  deck = one;
  /** @type {boolean[]} */
  const still = [];
  const late = host(answers, () => deck, { configSet: async (/** @type {any} */ _change, /** @type {() => boolean} */ stays) => {
    still.push(stays());
    deck = other;
    still.push(stays());
  } });
  await late.github.read();
  pick = (items) => items[0];
  typed = "Ov23liAbc";
  await late.github.board();
  assert.deepEqual([still, late.ran, posts(late.calls)], [[true, false], [], []]);
  typed = undefined;
});

test("a pasted token goes to the deck's command alone, from a password box, and no call, setting or message carries it", async () => {
  opened.length = asked.length = boxes.length = failed.length = copied.length = 0;
  const token = ["ghp", "Pasted".repeat(6)].join("_");
  const answers = { "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own({ app: false }),
                    "POST /api/signin/board": own({ signed_in: true, app: false }) };
  const { github, calls, store, ran: commands } = host(answers);
  await github.read();
  pick = (items) => items[1];
  answer = (_message, _options, ...choices) => choices.at(-1); // I have a token
  typed = token;
  await github.board();
  assert.equal(boxes[0].password, true);
  assert.deepEqual(commands, [["boardToken", token]]);
  assert.deepEqual(posts(calls), ['POST /api/signin/board {"changed":true}']);
  assert.deepEqual(github.model().rows, []);
  assert.ok(![calls, asked, opened, copied, failed, github.model()].some((seen) => JSON.stringify(seen).includes(token)) && !JSON.stringify(store).includes(token));
  const refused = host(answers, undefined, { boardToken: async () => { throw new Error(`it also has gist: ${token}`); } });
  await refused.github.read();
  await refused.github.board();
  assert.match(failed[0], /^The token was not kept: it also has gist/);
  assert.ok(!failed[0].includes(token));
  assert.deepEqual(posts(refused.calls), []);
  typed = undefined;
});

test("the deck told of a kept or dropped token is the one whose command it was, though the window moved on while it ran", async () => {
  const one = "http://127.0.0.1:8770\n/home", other = "http://127.0.0.1:9000\n/elsewhere";
  const answers = { "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own(), "POST /api/signin/board": own({ signed_in: true }) };
  let deck = one;
  const during = async () => { deck = other; };
  const { github, calls } = host(answers, () => deck, { boardToken: during, boardSignOut: during });
  pick = (items) => items[1];
  answer = (_message, _options, ...choices) => choices.at(-1);
  typed = "a-token";
  const told = `${one} POST /api/signin/board {"changed":true}`;
  await github.read();
  await github.board();
  assert.deepEqual(calls.filter((c) => c.includes("POST")), [told]);
  assert.equal(github.model().known, false); // and its answer is not shown for the deck the window is on
  deck = one;
  await github.forgetBoard();
  assert.deepEqual(calls.filter((c) => c.includes("POST")), [told, told]);
  typed = undefined;
});

test("the third choice says how to move the board and opens the account's projects", async () => {
  opened.length = asked.length = 0;
  const { github, calls } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own() });
  await github.read();
  pick = (items) => items[2];
  answer = (_message, _options, ...choices) => choices[0];
  await github.board();
  assert.deepEqual([opened, posts(calls)], [["https://github.com/solo?tab=projects"], []]);
  pick = () => undefined;
});

test("signing out of the board asks first, and Reset sign-in drops its token even while no deck answers", async () => {
  asked.length = failed.length = 0;
  const { github, calls } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own({ signed_in: true }),
                                   "POST /api/signout/board": own() });
  await github.read();
  warn = () => undefined;
  await github.boardSignOut();
  assert.deepEqual(posts(calls), []);
  warn = (_message, _options, ...choices) => choices[0];
  await github.boardSignOut();
  assert.deepEqual(posts(calls), ["POST /api/signout/board"]);
  assert.deepEqual(github.model().rows.map((r) => r.id), ["github-user_board-solo"]);
  warn = () => undefined;
  const stopped = host({ "POST /api/signin/board": () => { throw new Error("connect ECONNREFUSED"); } });
  await stopped.github.forgetBoard();
  assert.deepEqual(stopped.ran, [["boardSignOut"]]);
});

// When the App's access is checked again.
const checks = (/** @type {string[]} */ calls) => calls.filter((c) => c.endsWith("GET /api/signin/access")).length;
const back = async (/** @type {any} */ github) => { await github.focus(false); await github.focus(true); };
// A deck that says the App is not installed, until `installed` is called, and a clock the test moves.
async function notInstalled(/** @type {import("node:test").TestContext} */ t, problem = "not_installed") {
  let access = checked(row(problem, { url: problem === "not_selected" ? SETTINGS : "" }));
  let now = Date.now();
  t.mock.method(Date, "now", () => now);
  answer = () => undefined;
  const made = host({ "GET /api/signin": live(), "GET /api/signin/access": () => access });
  await made.github.read();
  assert.deepEqual([checks(made.calls), made.github.model().rows.map((/** @type {any} */ r) => r.problem)], [1, [problem]]);
  return { ...made, installed: () => { access = checked(row("")); }, later: (/** @type {number} */ seconds) => { now += seconds * 1000; } };
}

test("after a row opens GitHub, Setup's refresh or a signin event, the App's access is checked again and its row goes", async (t) => {
  const again = {
    focus: async (/** @type {any} */ github) => { await github.open(github.model().rows[0]); await back(github); },
    refresh: (/** @type {any} */ github) => github.recheck(),
    event: (/** @type {any} */ github) => github.heard(),
  };
  for (const [name, run] of Object.entries(again)) {
    await t.test(name, async (inner) => {
      const { github, calls, installed } = await notInstalled(inner);
      installed();
      await run(github);
      assert.deepEqual([checks(calls), github.model().rows], [2, []]);
      await back(github); // the page was opened once, and no row waits any more
      assert.equal(checks(calls), 2);
    });
  }
});

test("back from GitHub while a check from before runs, the App's access is checked once more after it", async () => {
  let access = checked(row("not_installed", { url: "" }));
  /** @type {(() => void)[]} */
  const held = [];
  let holding = false;
  answer = () => undefined;
  const { github, calls } = host({ "GET /api/signin": live(), "GET /api/signin/access": async () => {
    const said = access;
    if (holding) await new Promise((done) => { held.push(() => done(undefined)); });
    return said;
  } });
  const turn = () => new Promise((done) => setImmediate(done));
  await github.read();
  await github.open(github.model().rows[0]);
  await github.focus(false);
  holding = true;
  const early = github.recheck(); // GitHub is asked before the install
  await turn();
  access = checked(row(""));
  const returned = github.focus(true);
  const again = github.recheck(); // waits for the one that runs, as any other does
  await turn();
  assert.equal(checks(calls), 2);
  held[0]();
  await Promise.all([early, again]);
  await turn();
  assert.equal(checks(calls), 3);
  held[1]();
  await returned;
  assert.deepEqual(github.model().rows, []);
  await back(github);
  assert.equal(checks(calls), 3);

  // A check that began once the window was back is fresh, so it is the one check.
  access = checked(row("not_installed", { url: "" }));
  holding = false;
  await github.check();
  await github.open(github.model().rows[0]);
  await github.focus(false);
  holding = true;
  const fresh = github.focus(true, async () => { github.recheck(); return true; });
  await turn();
  held[2]();
  await fresh;
  assert.equal(checks(calls), 5);

  // So is one that has ended before the window asks.
  access = checked(row("not_installed", { url: "" }));
  holding = false;
  await github.check();
  await github.open(github.model().rows[0]);
  await github.focus(false);
  access = checked(row(""));
  await github.focus(true, async () => { await github.recheck(); return true; });
  assert.deepEqual([checks(calls), github.model().rows], [7, []]);
  await back(github);
  assert.equal(checks(calls), 7);
});

test("a page GitHub's row did not open, or a window that never lost the focus, checks nothing", async (t) => {
  const { github, calls } = await notInstalled(t);
  t.mock.method(vscode.env, "openExternal", async () => false); // VS Code asked, and the user cancelled
  await github.open(github.model().rows[0]);
  await back(github);
  assert.equal(checks(calls), 1);
  t.mock.method(vscode.env, "openExternal", async () => true);
  await github.open(github.model().rows[0]);
  await github.focus(true);
  assert.equal(checks(calls), 1);
  await github.focus(false);
  await github.focus(true, async () => false); // the deck does not answer: what it said last stays
  assert.equal(checks(calls), 1);
  await back(github);
  assert.equal(checks(calls), 2);
});

test("while a row waits for the App, focus alone checks again at most once a minute", async (t) => {
  for (const problem of ["not_installed", "not_visible", "not_selected"]) {
    await t.test(problem, async (inner) => {
      const { github, calls, later, installed } = await notInstalled(inner, problem);
      await back(github);
      assert.equal(checks(calls), 1);
      later(61);
      await back(github);
      await back(github);
      assert.equal(checks(calls), 2);
      later(61);
      installed();
      await back(github);
      assert.deepEqual([checks(calls), github.model().rows], [3, []]);
      later(61);
      await back(github);
      assert.equal(checks(calls), 3);
    });
  }
});

test("a check asked for while one runs waits for it and takes its answer; a new sign-in's is its own", async () => {
  let release = () => {};
  let held = false;
  let signed = true;
  let access = checked(row("not_installed", { url: "" }));
  const { github, calls } = host({ "GET /api/signin": () => (signed ? live() : { signed_in: false, app: true, pending: null, error: "" }),
    "GET /api/signin/access": async () => {
      const said = access;
      if (held) await new Promise((done) => { release = () => done(undefined); });
      return said;
    } });
  await github.read();
  held = true;
  const both = [github.recheck(), github.check(), github.heard()];
  await new Promise((done) => setImmediate(done));
  assert.equal(checks(calls), 2);
  release();
  await Promise.all(both);
  assert.equal(checks(calls), 2);
  // Signed out and in again while a check runs: its answer is the earlier sign-in's, and is not shown.
  const early = github.check();
  await new Promise((done) => setImmediate(done));
  const old = release;
  signed = false;
  await github.read();
  [signed, held, access] = [true, false, checked(row(""))];
  await github.read();
  assert.equal(checks(calls), 4);
  old();
  await early;
  assert.deepEqual(github.model().rows, []);
});

test("signed out, neither Setup's refresh, a signin event nor focus checks the App's access", async () => {
  const { github, calls } = host({ "GET /api/signin": { signed_in: false, app: true, pending: null, error: "" } });
  await github.read();
  await github.recheck();
  await github.heard();
  await back(github);
  assert.equal(checks(calls), 0);
});

test("the personal account's offer is absent once put away for that owner, and back once a sign-in there was ends", () => {
  const shown = (/** @type {any} */ board, /** @type {string[]} */ away) => model.githubModel(SIGNED, personal, {}, NOW, board, away).rows;
  const [offer] = shown(own(), []);
  assert.deepEqual(offer.also, { fix: "Keep the issues board", action: "githubKeepIssues" });
  assert.deepEqual(shown(own(), ["solo"]), []);
  assert.deepEqual(shown(own({ error: "GitHub gave a token with project" }), ["solo"]), []);
  assert.deepEqual(shown(own(), ["other"]).map((r) => r.id), ["github-user_board-solo"]);
  assert.deepEqual(shown(own({ expired: true, error: "GitHub refused it" }), ["solo"]).map((r) => r.fix), ["Sign in again"]);
  const pending = { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: NOW + 600 };
  assert.deepEqual(shown(own({ pending }), ["solo"]).map((r) => r.code), ["WDJB-MJHT"]);
  // Only a row that has the button takes it.
  const ask = { command: "githubKeepIssues", id: offer.id };
  assert.deepEqual(model.sidebarMessage(ask, { github: [offer] }), { command: "githubKeepIssues", row: offer });
  assert.equal(model.sidebarMessage(ask, { github: shown(own({ expired: true }), []) }), null);
  assert.equal(model.sidebarMessage(ask, { github: [] }), null);
});

test("the deck's menu keeps offering the account's own board while its row is put away, until signed in for it", () => {
  const state = { runner: { slots: 1, in_use: 0, limits: {} }, deck: { version: "0.2.0" }, tasks: [], projects: [] };
  const side = (/** @type {any} */ board, access = personal) => model.sidebarModel({ state, offline: null, url: "http://127.0.0.1:8770", now: NOW, versions: {},
    github: model.githubModel(SIGNED, access, {}, NOW, board, ["solo"]) }).github.offerBoard;
  assert.deepEqual([side(own()), side(own({ signed_in: true })), side(null), side(own(), checked(row("")))], [true, undefined, undefined, undefined]);
});

test("Keep the issues board is remembered for that deck and owner, until a sign-in for the board is started", async () => {
  let deck = "http://127.0.0.1:8770\n/a";
  const { github, store } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own(),
                                   "POST /api/signin/board": own({ error: "GitHub gave a token with project" }) }, () => deck);
  const ids = () => github.model().rows.map((/** @type {any} */ r) => r.id);
  await github.read();
  await github.keepIssues(github.model().rows[0]);
  assert.deepEqual(ids(), []);
  assert.equal(JSON.stringify(store).includes("solo"), true);
  await github.check();
  assert.deepEqual(ids(), []);
  deck = "http://127.0.0.1:8770\n/b";
  await github.read();
  assert.deepEqual(ids(), ["github-user_board-solo"]);
  deck = "http://127.0.0.1:8770\n/a";
  await github.read();
  assert.deepEqual(ids(), []);
  pick = (items) => items[0]; // from the deck's menu
  answer = () => undefined;
  await github.board();
  assert.deepEqual(ids(), ["github-user_board-solo"]); // so that why it failed is shown
  pick = () => undefined;
});

test("a sign-in for the board that GitHub gives no code for brings the put-away row back, with why", async () => {
  let kept = own();
  const { github } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": () => kept,
                            "POST /api/signin/board": () => { throw new Error("device_flow_disabled"); } });
  await github.read();
  await github.keepIssues(github.model().rows[0]);
  assert.deepEqual(github.model().rows, []);
  pick = (items) => items[0]; // from the deck's menu
  answer = () => undefined;
  await github.board();
  pick = () => undefined;
  assert.deepEqual(github.model().rows.map((/** @type {any} */ r) => r.id), ["github-user_board-solo"]);
  kept = own({ error: "GitHub's sign-in refused it: device_flow_disabled" }); // the deck kept it, and says so with a signin event
  await github.heard();
  assert.match(github.model().rows[0].detail, /device_flow_disabled/);
});

test("each text about a kept token names the store of the platform it is on", async (t) => {
  assert.deepEqual(["win32", "darwin"].map((platform) => model.tokenStore(platform)), ["Credential Manager", "the Keychain"]);
  const real = /** @type {PropertyDescriptor} */ (Object.getOwnPropertyDescriptor(process, "platform"));
  t.after(() => Object.defineProperty(process, "platform", real));
  for (const [platform, named, other] of [["win32", "Credential Manager", "Keychain"], ["darwin", "Keychain", "Credential Manager"]]) {
    Object.defineProperty(process, "platform", { ...real, value: platform });
    /** @type {string[]} */
    const said = [];
    boxes.length = 0;
    const { github } = host({ "GET /api/signin": live(), "GET /api/signin/access": personal, "GET /api/signin/board": own() });
    await github.read();
    warn = (_message, options) => { said.push(options.detail); return undefined; };
    answer = (_message, options, ...choices) => { said.push(options.detail); return choices.at(-1); };
    pick = (items) => items[1];
    typed = undefined;
    await github.signOut();
    await github.boardSignOut();
    await github.board();
    said.push(boxes[0].prompt);
    assert.equal(said.filter((text) => text.includes(named)).length, 3, platform);
    assert.ok(!said.some((text) => text.includes(other)), platform);
  }
  warn = answer = pick = () => undefined;
  // No other text of the extension names either: model.tokenStore is the one place.
  const folder = path.join(__dirname, "..");
  for (const file of [...fs.readdirSync(folder), ...fs.readdirSync(path.join(folder, "media")).map((name) => path.join("media", name))]) {
    if (!file.endsWith(".js")) continue;
    const code = fs.readFileSync(path.join(folder, file), "utf8").split("\n").map((line) => line.replace(/(^|\s)\/\/.*$/, ""));
    assert.deepEqual(code.filter((line) => /keychain|credential manager/i.test(line)).length, file === "model.js" ? 1 : 0, file);
  }
});
