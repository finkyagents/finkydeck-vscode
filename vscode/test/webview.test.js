// node --test vscode/test/*.test.js: the Content-Security-Policy every deck webview starts from, as
// webview.js writes it, against a stand-in for the vscode module, which exists only inside VS Code.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const path = require("node:path");

const vscode = {
  Uri: { joinPath: (/** @type {any} */ base, /** @type {string[]} */ ...parts) => ({ path: [base.path, ...parts].join("/") }) },
};
const loader = /** @type {any} */ (Module);
const resolve = loader._resolveFilename;
loader._resolveFilename = function (/** @type {string} */ request, /** @type {unknown[]} */ ...rest) {
  return request === "vscode" ? "vscode" : resolve.call(this, request, ...rest);
};
/** @type {any} */ (require.cache).vscode = { id: "vscode", filename: "vscode", loaded: true, exports: vscode };
const webview = require("../webview");

const view = /** @type {any} */ ({
  cspSource: "vscode-resource:",
  asWebviewUri: (/** @type {{ path: string }} */ uri) => ({ toString: () => `vscode-resource:${uri.path}` }),
});
const media = /** @type {any} */ ({ path: "/ext/media" });

// The page's policy as a map from directive to its sources.
function policy(/** @type {string} */ page) {
  const found = /<meta http-equiv="Content-Security-Policy" content="([^"]*)">/.exec(page);
  assert.ok(found, "the page sets a Content-Security-Policy");
  return new Map(found[1].split(";").map((part) => part.trim().split(/\s+/)).map(([name, ...sources]) => [name, sources.join(" ")]));
}

test("a webview's policy denies by default, and denies <base> and form targets, which default-src does not cover", () => {
  const csp = policy(webview.html(view, media, { title: "Deck", body: "<p>hi</p>" }));
  assert.equal(csp.get("default-src"), "'none'");
  assert.equal(csp.get("base-uri"), "'none'");
  assert.equal(csp.get("form-action"), "'none'");
});

test("a webview runs only scripts carrying its page's nonce, and every script tag carries it", () => {
  const page = webview.html(view, media, { title: "Deck", scripts: ["form.js"], body: "" });
  const script = policy(page).get("script-src") ?? "";
  const nonce = /^'nonce-([A-Za-z0-9+/=]+)'$/.exec(script);
  assert.ok(nonce, `scripts by nonce only, not ${script}`);
  // Any case: a page with <SCRIPT> runs it as well.
  const tags = [...page.matchAll(/<script\b[^>]*>/gi)].map((m) => m[0]);
  assert.equal(tags.length, 2);
  for (const tag of tags) assert.ok(tag.includes(`nonce="${nonce[1]}"`), tag);
});

// A form-action of 'none' blocks a form's native post; each webview form must handle its submit in
// script instead, so the policy never stops a form the views rely on.
test("every webview script that listens for a form's submit stops the browser posting it", () => {
  const scripts = path.join(__dirname, "..", "media");
  let forms = 0;
  for (const name of fs.readdirSync(scripts).filter((file) => file.endsWith(".js"))) {
    const text = fs.readFileSync(path.join(scripts, name), "utf8");
    for (const found of text.matchAll(/addEventListener\("submit", \((\w+)\) => \{([^}]*)/g)) {
      assert.match(found[2], new RegExp(`${found[1]}\\.preventDefault\\(\\)`), `${name} posts a form`);
      forms += 1;
    }
  }
  assert.ok(forms >= 2, "the New task form and the board's forms are found");
});

// VS Code draws a tab's icon as an image, where currentColor is always black: one file for both would vanish on a dark
// theme. The Activity Bar uses its file as a mask instead, so that one takes the theme's colour.
test("a tab's icon is the Activity Bar's mark in a colour of its own for light and for dark themes", () => {
  const files = path.join(__dirname, "..", "media");
  const drawn = (/** @type {string} */ name) => {
    const text = fs.readFileSync(path.join(files, name), "utf8");
    return { fill: /<svg\b[^>]*\bfill="([^"]+)"/.exec(text)?.[1], shape: text.replace(/(<svg\b[^>]*\bfill=")[^"]+/, "$1") };
  };
  const icon = /** @type {any} */ (webview.icon(media));
  assert.deepEqual(icon, { light: { path: "/ext/media/deck-light.svg" }, dark: { path: "/ext/media/deck-dark.svg" } });
  const [bar, light, dark] = ["deck.svg", "deck-light.svg", "deck-dark.svg"].map(drawn);
  assert.deepEqual([bar.fill, light.fill, dark.fill], ["currentColor", "#424242", "#C5C5C5"]);
  assert.deepEqual([light.shape, dark.shape], [bar.shape, bar.shape]);
});

test("each tab the extension opens takes that icon", () => {
  for (const name of ["board.js", "form.js", "panel.js", "settings.js"]) {
    const text = fs.readFileSync(path.join(__dirname, "..", name), "utf8");
    assert.deepEqual(text.match(/\.iconPath = .*/g), [".iconPath = webview.icon(media);"], name);
  }
});
