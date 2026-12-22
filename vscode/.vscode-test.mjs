// `npm run test:vscode`: the extension's tests inside a real VS Code (downloaded into .vscode-test/).
// VS Code gets a throwaway profile whose settings point the extension at a closed port, a temporary
// home, a fake sign-in token (stored in the test VS Code's SecretStorage at activation, as only a test run
// does), and `echo` in place of `claude`. Each test starts its own fake deck, so the live deck on :8770, its
// sign-in and Claude Code are never touched.
// A second VS Code runs the extension as if on another system (FINKYDECK_TEST_PLATFORM, read only in a
// test run), in a profile of its own, to check it starts nothing there. Its deck URL is a port opened here,
// before that VS Code launches, that writes down every request it gets, so a call at startup is seen too.
// A helper extension (test/integration/other-systems/first) starts before FinkyDeck there, to record the
// warnings its activation shows.
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { defineConfig } from "@vscode/test-cli";

// Only the runner outlives both VS Code processes and can remove their profiles once files are closed.
const scratch = fs.mkdtempSync(path.join(os.tmpdir(), "finkydeck-vscode-"));
process.once("exit", () => {
  // An error thrown here would end a run whose tests passed with exit code 1: a file Windows still holds is left.
  try {
    fs.rmSync(scratch, { recursive: true, force: true, maxRetries: 3 });
  } catch {
    // left for the system's own cleanup of its temporary folder
  }
});

// A throwaway home and profile, with the settings every run shares.
function profile(name, settings = {}) {
  const root = path.join(scratch, name);
  const home = path.join(root, "home");
  const userData = path.join(root, "user-data");
  fs.mkdirSync(home, { recursive: true });
  fs.mkdirSync(path.join(userData, "User"), { recursive: true });
  fs.writeFileSync(path.join(userData, "User", "settings.json"), JSON.stringify({
    "finkydeck.url": "http://127.0.0.1:9",
    "finkydeck.home": home,
    "finkydeck.claudeCommand": "echo",
    "finkydeck.notify": false,
    ...settings,
  }));
  return { home, launchArgs: [`--user-data-dir=${userData}`, "--disable-extensions"] };
}

// A deck URL that answers 404 to everything and appends each request, one line, to `calls`. It doesn't keep
// this process alive once the test VS Codes have exited.
async function recorder(calls) {
  fs.writeFileSync(calls, "");
  const server = http.createServer((req, res) => {
    fs.appendFileSync(calls, `${req.method} ${req.url}\n`);
    res.writeHead(404, { Connection: "close" });
    res.end();
  });
  await new Promise((resolve) => server.listen(0, "127.0.0.1", () => resolve(undefined)));
  server.unref();
  return `http://127.0.0.1:${server.address().port}`;
}

const mac = profile("macos");
const calls = path.join(scratch, "calls.log");
const recording = await recorder(calls);
// The shortest poll, so a poll that should not have been scheduled comes within the test's wait.
const other = profile("other", { "finkydeck.url": recording, "finkydeck.pollSeconds": 5 });
const token = `test-token-${"0".repeat(32)}`;

export default defineConfig([
  {
    label: "macos",
    files: "test/integration/*.test.js",
    launchArgs: mac.launchArgs,
    env: { FINKYDECK_HOME: mac.home, FINKYDECK_TEST_TOKEN: token },
    mocha: { ui: "bdd", timeout: 20000 },
  },
  {
    label: "other-systems",
    files: "test/integration/other-systems/*.test.js",
    extensionDevelopmentPath: [".", "test/integration/other-systems/first"],
    launchArgs: other.launchArgs,
    env: { FINKYDECK_HOME: other.home, FINKYDECK_TEST_TOKEN: token, FINKYDECK_TEST_PLATFORM: "linux",
           FINKYDECK_TEST_RECORDER: recording, FINKYDECK_TEST_CALLS: calls },
    mocha: { ui: "bdd", timeout: 20000 },
  },
]);
