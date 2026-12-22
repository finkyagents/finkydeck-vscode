// The extension names an agent only by the label the deck sends with a task or a usage reading, so a role
// that runs on another agent is named for that agent: no agent's name is written into its strings.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const ROOT = path.join(__dirname, '..');
const NAMES = /\b(Claude|Codex|Copilot)\b/;
// A literal with a space in it is text a person reads, where even an agent's program name names the agent.
const NAMED = (text) => NAMES.test(text) || (/\s/.test(text) && /\b(claude|codex|copilot)\b/i.test(text));
const FILES = ['model.js', 'extension.js', 'form.js',
  ...fs.readdirSync(path.join(ROOT, 'media')).filter((name) => name.endsWith('.js')).map((name) => `media/${name}`)];

/** Every string and template literal part of a script, with its line; comments are not literals. */
function strings(name, text) {
  const source = ts.createSourceFile(name, text, ts.ScriptTarget.Latest, true);
  const found = [];
  const visit = (node) => {
    if (ts.isStringLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node) || ts.isTemplateHead(node)
        || ts.isTemplateMiddle(node) || ts.isTemplateTail(node)) {
      found.push([source.getLineAndCharacterOfPosition(node.getStart()).line + 1, node.text]);
    }
    ts.forEachChild(node, visit);
  };
  visit(source);
  return found;
}

for (const file of FILES) {
  test(`${file} names no agent in its strings`, () => {
    assert.deepEqual(strings(file, fs.readFileSync(path.join(ROOT, file), 'utf8')).filter(([, text]) => NAMED(text)), []);
  });
}

// The extension runs on Windows too, so what it says of the machine names no Mac.
const EVERY = [...fs.readdirSync(ROOT), ...fs.readdirSync(path.join(ROOT, 'media')).map((name) => `media/${name}`)]
  .filter((name) => name.endsWith('.js'));

for (const file of EVERY) {
  test(`${file} says "this computer", never "this Mac"`, () => {
    assert.deepEqual(strings(file, fs.readFileSync(path.join(ROOT, file), 'utf8')).filter(([, text]) => /this Mac/i.test(text)), []);
  });
}

test('the scan finds a program name in text a person reads, and not a key compared in code', () => {
  assert.deepEqual(['Reading claude logs', 'codex', 'claudeCommand', 'Codex'].map(NAMED), [true, false, false, true]);
});

test('the scan reads template parts and leaves comments out', () => {
  const script = "// Claude\nconst a = 'plain' + `head ${x} tail`; /* Codex */";
  assert.deepEqual(strings('scan.js', script).map(([, text]) => text), ['plain', 'head ', ' tail']);
});
