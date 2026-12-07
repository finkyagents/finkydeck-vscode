// node --test vscode/test/*.test.js: the GitHub rows of the sidebar's Setup, from the deck's sign-in and its
// check of the App's access, one row per problem, each naming its fix.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const model = require("../model");

const NOW = 1_800_000_000;
const SIGNED = { signed_in: true, expires: NOW + 3600, refresh_expires: NOW + 86400, pending: null, error: "" };
const INSTALL = "https://github.com/apps/finkydeck/installations/new";
const SETTINGS = "https://github.com/organizations/acme/settings/installations/42";
const row = (problem, extra = {}) => ({ project: "widgets", repo: "acme/widgets", owner: "acme", account: "Organization",
                                        problem, url: SETTINGS, ...extra });
const checked = (...projects) => ({ signed_in: true, expired: false, error: "", install: INSTALL, projects });
const rows = (signin, access, requested = {}) => model.githubModel(signin, access, requested, NOW).rows;

test("each problem the deck reports is one row that names its fix and opens the page to fix it", () => {
  const cases = [
    { problem: "not_installed", url: INSTALL, fix: /Fix: install FinkyDeck's GitHub App on acme and give it acme\/widgets/ },
    { problem: "not_selected", url: SETTINGS, fix: /Fix: add acme\/widgets to the installation's repositories/ },
    { problem: "no_projects", url: SETTINGS, fix: /Fix: accept the App's requested permissions there, or ask an owner of acme to/ },
  ];
  for (const { problem, url, fix } of cases) {
    const [shown] = rows(SIGNED, checked(row(problem)));
    assert.equal(shown.problem, problem);
    assert.match(shown.detail, fix, problem);
    assert.deepEqual([shown.action, shown.url, shown.id], ["githubOpen", url, `github-${problem}-widgets`], problem);
    assert.ok(shown.fix, problem);
  }
});

test("an organization this profile sent to the install page, still without the App, waits for an owner's approval", () => {
  const asked = { acme: NOW - 3600 };
  const [shown] = rows(SIGNED, checked(row("not_installed")), asked);
  assert.equal(shown.problem, "approval_pending");
  assert.match(shown.label, /acme has not approved the GitHub App yet/);
  assert.match(shown.detail, /Fix: ask an owner of acme to approve the request in the organization's GitHub Apps settings/);
  assert.equal(shown.url, "https://github.com/organizations/acme/settings/installations");
  // A personal account has no one to approve; a request older than 30 days is taken as not made.
  assert.equal(rows(SIGNED, checked(row("not_installed", { account: "User" })), asked)[0].problem, "not_installed");
  assert.equal(rows(SIGNED, checked(row("not_installed")), { acme: NOW - 31 * 86400 })[0].problem, "not_installed");
});

test("a personal account's board names what still works, and offers no page to open", () => {
  const [shown] = rows(SIGNED, checked(row("user_board", { account: "User", url: "https://github.com/settings/installations/7" })));
  assert.match(shown.label, /acme is a personal account/);
  assert.match(shown.detail, /Fix: keep the board in an organization; tasks still run from the issues of acme\/widgets/);
  assert.equal(shown.fix, "");
  assert.equal(shown.action, undefined);
});

test("an expired sign-in is one row whose fix signs in again, and hides the projects' rows", () => {
  const expired = { signed_in: false, expired: true, error: "GitHub refused the sign-in", install: "", projects: [] };
  const signedOut = { ...SIGNED, signed_in: false, expires: null, refresh_expires: null };
  const shown = rows(signedOut, expired);
  assert.equal(shown.length, 1);
  assert.deepEqual([shown[0].id, shown[0].label, shown[0].action], ["github-expired", "The GitHub sign-in expired", "githubSignIn"]);
  assert.match(shown[0].detail, /^GitHub refused the sign-in\. Fix: sign in to GitHub again\.$/);
  assert.deepEqual(rows({ ...SIGNED, refresh_expires: NOW - 1 }, checked())[0].id, "github-expired");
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

test("a check that did not finish says why and offers it again; a check with nothing wrong adds no row", () => {
  assert.deepEqual(rows(SIGNED, { ...checked(), error: "Could not reach GitHub" }).map((r) => [r.id, r.action]),
                   [["github-unchecked", "githubCheck"]]);
  assert.deepEqual(rows(SIGNED, checked(row(""))), []);
  assert.deepEqual(model.githubModel(null, null, {}, NOW), { signedIn: false, rows: [] });
});

test("a row's link is only ever a github.com page; with no App name set, the install row opens Settings to pick one", () => {
  assert.equal(model.githubLink("https://github.com/login/device"), "https://github.com/login/device");
  for (const bad of ["http://github.com/x", "https://github.com.evil.test/", "https://github.com/a b", "javascript:alert(1)", 7]) {
    assert.equal(model.githubLink(bad), "", String(bad));
  }
  const [shown] = rows(SIGNED, { ...checked(row("not_installed")), install: "" });
  assert.deepEqual([shown.fix, shown.action, shown.url], ["Name the App in Settings", "openSettings", ""]);
  assert.match(shown.detail, /^Fix: install FinkyDeck's GitHub App on acme and give it acme\/widgets\. /);
  assert.match(shown.detail, /set github_app_slug in Settings to the App's name, such as finkydeck/);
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
  for (const command of ["githubSignIn", "githubSignOut", "githubCheck"]) assert.deepEqual(model.sidebarMessage({ command }, known), { command });
});
