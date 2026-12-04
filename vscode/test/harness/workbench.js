// Dev-only: loads the sidebar and one other view (?main=board|task|form) in the theme asked for.
"use strict";
const params = new URLSearchParams(location.search);
const pass = new URLSearchParams({ theme: params.get("theme") || "dark", variant: params.get("variant") || "" });
document.getElementById("side").src = `sidebar.html?${pass}`;
document.getElementById("main").src = `${["board", "task", "form"].includes(params.get("main")) ? params.get("main") : "board"}.html?${pass}`;
