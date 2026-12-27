// Dev-only: lets model.js, a CommonJS module, load as a plain script in the harness pages.
window.module = { exports: {} };
// model.js asks Node which system it runs on. A page has no `process`; the made-up data has macOS paths.
window.process = { platform: "darwin" };
