// `npm run test:vscode`: the extension's tests inside a real VS Code (downloaded into .vscode-test/).
// VS Code gets a throwaway profile whose settings point the extension at a closed port, a temporary
// home, a fake sign-in token (stored in the test VS Code's SecretStorage at activation, as only a test run
// does), and `echo` in place of `claude`. Each test starts its own fake deck, so the live deck on :8770, its
// sign-in and Claude Code are never touched.
// A second VS Code runs the extension as if on another system (FINKYDECK_TEST_PLATFORM, read only in a
// test run), in a profile of its own, to check it starts nothing there.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { defineConfig } from "@vscode/test-cli";

// A throwaway home and profile, with the settings every run shares.
function profile(name) {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), `finkydeck-vscode-${name}-`));
  const home = path.join(root, "home");
  const userData = path.join(root, "user-data");
  fs.mkdirSync(home);
  fs.mkdirSync(path.join(userData, "User"), { recursive: true });
  fs.writeFileSync(path.join(userData, "User", "settings.json"), JSON.stringify({
    "finkydeck.url": "http://127.0.0.1:9",
    "finkydeck.home": home,
    "finkydeck.claudeCommand": "echo",
    "finkydeck.notify": false,
  }));
  return { home, launchArgs: [`--user-data-dir=${userData}`, "--disable-extensions"] };
}

const mac = profile("macos");
const other = profile("other");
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
    launchArgs: other.launchArgs,
    env: { FINKYDECK_HOME: other.home, FINKYDECK_TEST_TOKEN: token, FINKYDECK_TEST_PLATFORM: "win32" },
    mocha: { ui: "bdd", timeout: 20000 },
  },
]);
