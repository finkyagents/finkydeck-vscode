// Dev-only: loads the sidebar and one other view (?main=board|task|form) in the theme asked for.
"use strict";
const params = new URLSearchParams(location.search);
const pass = new URLSearchParams({ theme: params.get("theme") || "dark", variant: params.get("variant") || "" });
document.getElementById("side").src = `sidebar.html?${pass}`;
// The page's name is taken from this list, never from the query, so the frame loads only a harness page.
const main = ["board", "task", "form"].find((name) => name === params.get("main")) || "board";
document.getElementById("main").src = `${main}.html?${pass}`;
