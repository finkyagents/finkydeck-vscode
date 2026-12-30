// npm test: the text of every view's code can be read in VS Code's own themes. The colours come from the
// stylesheets the views load and the harness's copy of the themes' variables, resolved the way a browser
// would: the most specific rule wins, a later one wins a tie, and a colour with alpha is laid over what is
// behind it. A selector that asks for a theme applies only where VS Code marks the page as that theme.
"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const media = path.join(__dirname, "..", "media");
const read = (/** @type {string} */ file) => fs.readFileSync(file, "utf8").replace(/\/\*[\s\S]*?\*\//g, "");
const themes = read(path.join(__dirname, "harness", "themes.css"));
const THEMES = { dark: "Dark Modern", light: "Light Modern", hc: "High Contrast", "hc-light": "High Contrast Light" };
const LEAST = 4.5;
// The kinds VS Code puts on a webview's <body> as classes, the first also as `data-vscode-theme-kind`.
/** @type {Record<string, string[]>} */
const KINDS = {
  dark: ["vscode-dark"], light: ["vscode-light"], hc: ["vscode-high-contrast"],
  "hc-light": ["vscode-high-contrast-light", "vscode-high-contrast"],
};

// Each view: its stylesheet, and the classes its code elements carry ("" for none).
const VIEWS = {
  sidebar: { sheet: "sidebar.css", classes: ["", "device-code"] },
  task: { sheet: "panel.css", classes: [""] },
  Settings: { sheet: "settings.css", classes: ["", "setting-key", "path"] },
  board: { sheet: "board.css", classes: [""] },
  "New task": { sheet: "form.css", classes: [""] },
};

// The selectors of a list. A comma inside `()` or `[]` belongs to one selector: cut there, the end of
// `:not(a, b)` would read as a selector that asks for `b`. A quoted string and an escaped character are
// taken whole: a bracket in one opens nothing, and counted it would join a selector to the next.
function selectorList(/** @type {string} */ selectors) {
  const list = [""];
  let depth = 0;
  for (const [part] of selectors.matchAll(/\\.|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[\s\S]/g)) {
    if (part === "(" || part === "[") depth++;
    if (part === ")" || part === "]") depth--;
    if (part === "," && depth === 0) list.push("");
    else list[list.length - 1] += part;
  }
  return list.map((selector) => selector.trim());
}

/** @returns {{ selector: string, set: Record<string, string> }[]} */
function rules(/** @type {string} */ css) {
  return [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].flatMap(([, selectors, body]) => {
    const set = Object.fromEntries(body.split(";").filter((line) => line.includes(":"))
      .map((line) => [line.slice(0, line.indexOf(":")).trim(), line.slice(line.indexOf(":") + 1).trim()]));
    return selectorList(selectors).map((selector) => ({ selector, set }));
  });
}

// Whether what a selector asks of the theme holds on the page of `theme`. A way of asking that is not read
// here fails the test: taken as no condition at all, it could hide what the page really shows.
function inTheme(/** @type {string} */ selector, /** @type {string} */ theme) {
  const one = String.raw`(?:\.(vscode-[\w-]+)|\[\s*data-vscode-theme-kind\s*=\s*["']?([\w-]+)["']?\s*\])`;
  const asked = new RegExp(String.raw`:not\(\s*${one}\s*\)|${one}`, "g");
  assert.doesNotMatch(selector.replace(asked, ""), /vscode|\(/, `a theme selector this test cannot read: ${selector}`);
  return [...selector.matchAll(asked)].every(([all, notName, notKind, name, kind]) =>
    (notName || name ? KINDS[theme].includes(notName || name) : KINDS[theme][0] === (notKind || kind)) !== all.startsWith(":not("));
}

// What the rules give a code element with `name` as its class, the background as `background-color`.
function codeStyle(/** @type {string} */ css, /** @type {string} */ name, /** @type {string} */ theme) {
  const last = (/** @type {string} */ selector) => selector.replace(/\[[^\]]*\]/g, "[]").split(/\s+/).at(-1) || "";
  const weight = (/** @type {string} */ selector) => (selector.match(/\.|\[/g) || []).length * 100 + (selector.replace(/\[[^\]]*\]/g, "[]").match(/(^|\s)[a-z]/g) || []).length;
  const wanted = ["code", ...(name ? [`.${name}`, `code.${name}`] : [])];
  /** @type {Record<string, string>} */
  const style = {};
  for (const { set } of rules(css).filter((rule) => wanted.includes(last(rule.selector)) && inTheme(rule.selector, theme))
    .sort((a, b) => weight(a.selector) - weight(b.selector))) {
    if (set.color) style.color = set.color;
    const background = set["background-color"] || set.background;
    if (background) style.background = background;
  }
  return style;
}

// The variables of one theme, with the kit's own (`--muted`, `--surface`) on top.
function variables(/** @type {string} */ theme, /** @type {string} */ kit) {
  const own = rules(themes).find((rule) => rule.selector === `html.theme-${theme}`);
  const root = rules(kit).find((rule) => rule.selector === ":root");
  assert.ok(own && root, `the harness has the ${theme} theme and the kit its variables`);
  return { ...own.set, ...root.set };
}

// A colour as [r, g, b, alpha], or null where the variable is unset and there is no fallback.
/** @returns {number[] | null} */
function colour(/** @type {string} */ value, /** @type {Record<string, string>} */ vars) {
  if (value === "none" || value === "transparent") return [0, 0, 0, 0];
  const used = /^var\((--[\w-]+)(?:,\s*(.+))?\)$/.exec(value);
  if (used) return used[1] in vars ? colour(vars[used[1]], vars) : used[2] ? colour(used[2], vars) : null;
  const hex = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(value);
  assert.ok(hex, `a colour this test can read: ${value}`);
  const parts = [0, 2, 4].map((at) => parseInt(hex[1].slice(at, at + 2), 16));
  return [...parts, hex[2] ? parseInt(hex[2], 16) / 255 : 1];
}

const over = (/** @type {number[]} */ top, /** @type {number[]} */ under) =>
  [...[0, 1, 2].map((i) => top[i] * top[3] + under[i] * (1 - top[3])), 1];

function luminance(/** @type {number[]} */ rgb) {
  const [r, g, b] = rgb.slice(0, 3).map((part) => part / 255)
    .map((part) => part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

function contrast(/** @type {number[]} */ a, /** @type {number[]} */ b) {
  const [light, dark] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (light + 0.05) / (dark + 0.05);
}

for (const [theme, title] of Object.entries(THEMES)) {
  test(`code is readable in every view in ${title}`, () => {
    const kit = read(path.join(media, "ui.css"));
    const vars = variables(theme, kit);
    for (const [view, { sheet, classes }] of Object.entries(VIEWS)) {
      for (const name of classes) {
        const style = codeStyle(themes + kit + read(path.join(media, sheet)), name, theme);
        // Code sits on the page itself, on a card, or on a callout.
        for (const behind of ["--vscode-editor-background", "--vscode-sideBar-background", "--surface", "--vscode-textBlockQuote-background"]) {
          const ground = colour(`var(${behind})`, vars);
          assert.ok(ground, `${title} sets ${behind}`);
          const back = over(colour(style.background, vars) || [0, 0, 0, 0], ground);
          const text = colour(style.color, vars);
          assert.ok(text, `${title} sets ${style.color}`);
          const ratio = contrast(over(text, back), back);
          assert.ok(ratio >= LEAST, `${view}: code${name && `.${name}`} on ${behind} is ${ratio.toFixed(2)}:1, under ${LEAST}:1`);
        }
      }
    }
  });
}

for (const [theme, title] of Object.entries(THEMES)) {
  test(`the sidebar's selected row is readable, and marked by more than its background, in ${title}`, () => {
    const vars = variables(theme, read(path.join(media, "ui.css")));
    const [row] = rules(read(path.join(media, "sidebar.css"))).filter(({ selector }) => selector === "[data-selected]");
    assert.ok(row, "a selected row has a style");
    const page = colour("var(--vscode-sideBar-background)", vars);
    assert.ok(page);
    const back = over(colour(row.set.background, vars) || [0, 0, 0, 0], page);
    for (const text of [row.set.color, row.set["--muted"]]) {
      const ratio = contrast(over(/** @type {number[]} */ (colour(text, vars)), back), back);
      assert.ok(ratio >= LEAST, `${text} is ${ratio.toFixed(2)}:1, under ${LEAST}:1`);
    }
    const edge = colour(row.set["border-left-color"], vars);
    assert.ok(edge && contrast(over(edge, back), back) >= 3, "its edge stands out from it");
  });
}

for (const [theme, title] of Object.entries(THEMES)) {
  test(`the lines over the sidebar's project groups can be seen, and told apart from each other and from a border, in ${title}`, () => {
    const vars = variables(theme, read(path.join(media, "ui.css")));
    const lines = rules(read(path.join(media, "sidebar.css"))).filter(({ selector }) => selector.startsWith(".group-line[data-colour="));
    const page = colour("var(--vscode-sideBar-background)", vars);
    assert.ok(page && lines.length >= 5, "a short list of colours");
    const drawn = lines.map(({ set }) => /** @type {number[]} */ (colour(set["border-color"], vars)));
    // Decoration, beside a heading that names the project: less than text needs is enough.
    for (const line of drawn) assert.ok(contrast(line, page) >= 2.5, `${line} is ${contrast(line, page).toFixed(2)}:1`);
    assert.equal(new Set([...drawn, colour("var(--line)", vars)].map(String)).size, lines.length + 1);
  });
}

test("code takes its text and its background from the same pair of the theme's colours", () => {
  for (const theme of Object.keys(THEMES)) {
    const style = codeStyle(read(path.join(media, "ui.css")), "", theme);
    assert.deepEqual(style, { color: "var(--vscode-textPreformat-foreground)", background: "var(--vscode-textPreformat-background)" });
  }
});

test("a rule for one theme colours code only in that theme", () => {
  const css = `code { background: #f2f2f2; }
    body.vscode-light code { color: #000000; }
    body[data-vscode-theme-kind="vscode-high-contrast-light"] code { color: #111111; }
    body:not(.vscode-high-contrast) code { background: #222222; }
    body[ data-vscode-theme-kind = "vscode-dark" ] code { color: #333333; }`;
  assert.deepEqual(codeStyle(css, "", "light"), { color: "#000000", background: "#222222" });
  assert.deepEqual(codeStyle(css, "", "hc"), { background: "#f2f2f2" });
  assert.deepEqual(codeStyle(css, "", "hc-light"), { color: "#111111", background: "#f2f2f2" });
  assert.deepEqual(codeStyle(css, "", "dark"), { color: "#333333", background: "#222222" });
});

test("a theme selector the test cannot read fails it", () => {
  for (const selector of ['body[data-vscode-theme-kind^="vscode-h"]', 'body[data-vscode-theme-id="Default Dark"]',
    'body[class*="vscode-light"]', "body:not(.vscode-light.vscode-dark)", "body:where(.vscode-light)",
    "body:not(.vscode-light, .vscode-high-contrast-light)"]) {
    assert.throws(() => codeStyle(`${selector} code { color: #000000; }`, "", "light"), /cannot read/, selector);
  }
});

test("a bracket that is quoted or escaped does not join two selectors", () => {
  for (const first of ['[data-key="["] span', "[data-key='('] span", '[data-key="\\"["] span', ".a\\[ span", ".a\\( span"]) {
    const css = `body.vscode-high-contrast-light code { color: #000000; }
      ${first}, code { color: #ffffff; }`;
    assert.deepEqual(codeStyle(css, "", "hc-light"), { color: "#000000" }, first);
  }
});
