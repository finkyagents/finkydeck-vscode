// Test only, in the off-macOS run: VS Code starts this extension ("*") before FinkyDeck, which waits for
// startup to finish, so the warnings FinkyDeck's activation shows are recorded (see ../warnings.js).
"use strict";

function activate() {
  require("../warnings.js");
}

module.exports = { activate };
