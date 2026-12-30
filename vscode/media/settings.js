// The Settings tab's webview: draws the fields model.settingsView laid out from the deck's schema, and
// sends one `set` per change. It never reads or writes config.toml itself, nor the filesystem: Browse,
// Add workspace folder and Remove are the extension host's. Every text goes in with textContent (el()).
"use strict";

(function () {
  const { el, append, button, icon, section, send, keepFocus } = window.DeckUI;
  const root = /** @type {HTMLElement} */ (document.getElementById("root"));
  let view = null;
  let problem = "";
  const drafts = new Map(); // field id -> the text last sent, kept while the deck refuses it
  // field id -> text typed but not sent yet (a field sends on change, as it loses focus). A render for
  // another field's save keeps it, so typing on while that save runs loses nothing.
  const dirty = new Map();

  // What a field's text is as a value: a copy of model.settingInput, which the unit tests check.
  function input(type, text, emptyDefault = true) {
    if (type === "bool") return Boolean(text);
    const raw = typeof text === "string" ? text : "";
    if (type === "list") {
      const items = raw.split("\n").map((s) => s.trim()).filter(Boolean);
      return items.length ? items : null;
    }
    if (raw.trim() === "") return type === "str" && !emptyDefault ? "" : null;
    if (type === "int") return /^-?[0-9]+$/.test(raw.trim()) ? Number(raw.trim()) : raw;
    return raw;
  }

  function where(field) {
    return field.scope === "project" ? { project: field.where } : field.where ? { board: field.where } : {};
  }

  function change(field, value, text) {
    dirty.delete(field.id);
    drafts.set(field.id, text);
    send("set", { scope: field.scope, key: field.key, value, ...where(field) });
  }

  function control(field) {
    const described = `${field.id}-help ${field.warning ? `${field.id}-warning ` : ""}${field.id}-error`;
    const common = { id: field.id, "data-key": field.id, "aria-describedby": described, "aria-invalid": field.error ? "true" : null };
    // A choice is sent as it is picked, so text waiting here was typed while the field was a text box: never saved.
    if (field.type === "choice") dirty.delete(field.id);
    const draft = dirty.has(field.id) ? dirty.get(field.id) : field.error && drafts.has(field.id) ? drafts.get(field.id) : null;
    if (field.type === "bool") {
      const box = el("input", { ...common, type: "checkbox", class: "check", checked: field.checked,
                                on: { change: () => change(field, box.checked, String(box.checked)) } });
      return box;
    }
    if (field.type === "choice") {
      // Unset, a list with an entry for the default shows that entry, even when the default is one of the options too.
      const byDefault = field.choices.includes("");
      // Text refused while this field was still a text box may be none of the options: show what is saved.
      const shown = field.choices.includes(draft) ? draft : !field.set && byDefault ? "" : field.text;
      const unset = field.deckText ? `The deck's (${field.deckText})` : field.defaultText ? `Default (${field.defaultText})` : "None";
      const select = el("select", { ...common, class: "input" },
        field.choices.map((choice) => el("option", { value: choice, selected: shown === choice, disabled: choice !== "" && choice === field.unavailable,
                                                     text: choice === "" ? unset : choice === field.gone ? `${choice} (not on the board)`
                                                       : choice === field.unavailable ? `${choice} (not offered)`
                                                       : choice === field.defaultText && !byDefault ? `${choice} (default)` : choice })));
      select.addEventListener("change", () => change(field, select.value === "" ? null : select.value, select.value));
      return select;
    }
    if (field.type === "list") {
      const area = el("textarea", { ...common, class: "input", rows: 3, placeholder: field.placeholder || "One folder a line", spellcheck: "false" });
      area.value = draft ?? (field.set ? field.text : "");
      area.addEventListener("input", () => dirty.set(field.id, area.value));
      area.addEventListener("change", () => change(field, input("list", area.value), area.value));
      return area;
    }
    const box = el("input", { ...common, class: "input", type: "text", spellcheck: "false", autocomplete: "off",
                              inputmode: field.type === "int" ? "numeric" : null, placeholder: field.placeholder });
    box.value = draft ?? (field.set ? field.text : "");
    box.addEventListener("input", () => dirty.set(field.id, box.value));
    box.addEventListener("change", () => change(field, input(field.type, box.value, field.emptyUnsets), box.value));
    box.addEventListener("keydown", (event) => { if (event.key === "Enter") box.blur(); });
    return box;
  }

  function fieldNode(field) {
    const reset = field.set ? button("Reset", () => { drafts.delete(field.id); dirty.delete(field.id); send("set", { scope: field.scope, key: field.key, value: null, ...where(field) }); },
                                     { kind: "link", title: field.deckText ? `Back to the deck's, ${field.deckText}` : `Back to the default, ${field.defaultText || "empty"}` }) : null;
    // Reset unsets a field (null); this sets it to empty text, which for some fields means something else.
    const empty = field.empty && !(field.set && field.text === "") ? button(field.empty, () => { drafts.delete(field.id); dirty.delete(field.id); send("set", { scope: field.scope, key: field.key, value: "", ...where(field) }); },
                                                                         { kind: "link", title: `Set ${field.key} to empty: ${field.empty}` }) : null;
    const range = field.type === "int" && field.min !== undefined ? ` ${field.min} to ${field.max}.` : "";
    return el("div", { class: "setting", "data-type": field.type, "data-set": field.set || null },
      el("div", { class: "setting-head" },
        el("label", { for: field.id, class: "setting-label", text: field.label }),
        el("code", { class: "setting-key", text: field.key }),
        field.apply === "restart" ? el("span", { class: "chip", "data-tone": "ask", text: "restart" }) : null,
        empty, reset),
      el("p", { class: "setting-help muted", id: `${field.id}-help`, text: `${field.help}.${range}` }),
      control(field),
      field.warning ? el("p", { class: "callout setting-warning", id: `${field.id}-warning` }, icon("warning"), el("span", { text: `${field.warning}.` })) : null,
      el("p", { class: "field-error", id: `${field.id}-error`, role: field.error ? "alert" : null, text: field.error }));
  }

  function grid(fields) {
    return el("div", { class: "settings-grid" }, fields.map(fieldNode));
  }

  function deckSections() {
    return view.deck.map((group) => section(`deck-${group.title.toLowerCase().replace(/[^a-z0-9]+/g, "-")}`, group.title, { body: grid(group.fields) }));
  }

  function projectCard(project) {
    const groups = [];
    for (const field of project.fields) {
      let group = groups.find((g) => g.title === field.group);
      if (!group) groups.push(group = { title: field.group, fields: [] });
      group.fields.push(field);
    }
    const pathId = `project:${project.name}:path`;
    return el("article", { class: "project", "aria-labelledby": `project-${project.name}` },
      el("header", { class: "project-head" },
        el("h3", { id: `project-${project.name}` }, icon("repo"), el("span", { text: project.name })),
        button("Remove", () => send("removeProject", { project: project.name }), { kind: "secondary", icon: "trash", title: `Remove the project ${project.name}` })),
      el("div", { class: "project-path" },
        el("span", { class: "setting-label", text: "Checkout" }),
        el("code", { class: "path", title: project.path, text: project.path || "(no path)" }),
        Object.assign(button("Browse…", () => send("browse", { project: project.name }), { kind: "secondary", icon: "folder-opened" }),
                      { id: pathId })),
      project.pathError ? el("p", { class: "field-error", role: "alert", text: project.pathError }) : null,
      groups.map((group) => el("div", { class: "project-group" }, el("h4", { text: group.title }), grid(group.fields))));
  }

  function projectsSection() {
    const add = button("Add workspace folder", () => send("addProject"), { kind: "", icon: "new-folder" });
    const body = view.projects.length ? view.projects.map(projectCard)
      : el("p", { class: "muted" }, "No projects yet. A project is a git checkout the deck works in; add one from a workspace folder.");
    return section("projects", "Projects", { count: view.projects.length, body: [el("div", { class: "row-tools" }, add), body] });
  }

  function boardCard(board, id, note = null) {
    return el("article", { class: "project", "aria-labelledby": id },
      el("header", { class: "project-head" },
        el("h3", { id }, icon("project"), el("span", { text: board.title }), el("code", { class: "setting-key", text: board.key }))),
      note, grid(board.fields));
  }

  function areaSection() {
    const cards = view.boardArea.map((board) => boardCard(board, `area-${board.key}`));
    return section("board-area", "Board area", { body: [
      el("p", { class: "muted lead" }, "The field that holds a ticket's area, such as Docs, Engine or Art. Each Projects board names its own, or none."),
      cards.length ? cards : el("p", { class: "muted" }, "Open a Projects board once, and its single-select fields show here to choose from."),
    ] });
  }

  function boardSection() {
    const { all, boards } = view.boardStatus;
    const cards = boards.map((board) => boardCard(board, `board-${board.key}`, board.known ? null
      : el("p", { class: "muted" }, "The deck has not read this board yet; open it once to choose from its Status options.")));
    return section("board-status", "Board status", { body: [
      el("p", { class: "muted lead" }, "The Status a task sets on its board card as it moves on. Every board uses these, unless one sets its own below."),
      el("div", { class: "project" }, el("h3", {}, icon("globe"), el("span", { text: "All boards" })), grid(all)),
      cards.length ? cards : el("p", { class: "muted" }, "Open a board once, and its Status options show here to choose from."),
    ] });
  }

  function extensionSection() {
    return section("extension", "Extension", { body: el("div", { class: "project" },
      el("p", {}, "Where the deck serves, its home folder, the Python and agent commands, how often the sidebar and boards read, and notices are VS Code settings of the extension."),
      el("div", { class: "row-tools" }, button("Open VS Code settings", () => send("openExtensionSettings"), { kind: "secondary", icon: "settings-gear" }))) });
  }

  function draw() {
    root.removeAttribute("aria-busy");
    root.replaceChildren();
    if (!view) {
      root.append(el("p", { class: problem ? "callout error" : "muted", role: problem ? "alert" : null, text: problem || "Reading config.toml…" }));
      return;
    }
    append(root, [
      el("header", { class: "head" },
        el("div", {}, el("h1", { text: "FinkyDeck settings" }),
          el("p", { class: "muted" }, "Saved to ", el("code", { text: view.path || "config.toml" }),
            " as you change a field. Comments you write in that file by hand are not kept.")),
        el("div", { class: "head-tools" }, button("Read config.toml again", () => send("refresh"), { kind: "icon", icon: "refresh" }))),
      problem ? el("p", { class: "callout error", role: "alert" }, icon("error"), el("span", { text: problem })) : null,
      view.restart.length ? el("div", { class: "callout restart", role: "status" }, icon("debug-restart"),
        el("span", { text: `Restart the deck to apply ${view.restart.join(", ")}.` }),
        button("Restart now", () => send("restart"), { kind: "" })) : null,
      view.running ? null : el("p", { class: "callout" }, icon("info"), el("span", { text: "The deck is not running: it reads these when it starts." })),
      view.exists ? null : el("p", { class: "callout" }, icon("info"), el("span", { text: "There is no config.toml yet. Your first change here writes it, with every other setting at its default." })),
      view.problems.length ? el("div", { class: "callout error", role: "alert" }, icon("warning"),
        el("div", {}, el("p", { text: "config.toml has problems the deck refuses to start with:" }),
          el("ul", { class: "problems" }, view.problems.map((p) => el("li", { text: p }))))) : null,
      el("h2", { class: "part", text: "Deck" }), deckSections(),
      projectsSection(), boardSection(), areaSection(), extensionSection()]);
  }

  window.addEventListener("message", (event) => {
    const message = event.data;
    if (!message || message.command !== "render") return;
    view = message.view && typeof message.view === "object" ? message.view : null;
    problem = typeof message.problem === "string" ? message.problem : "";
    if (view) for (const id of [...drafts.keys()]) if (!findError(id)) drafts.delete(id);
    keepFocus(root, draw);
  });

  function findError(id) {
    const fields = [...view.deck.flatMap((g) => g.fields), ...view.projects.flatMap((p) => p.fields),
                    ...view.boardStatus.all, ...[...view.boardStatus.boards, ...view.boardArea].flatMap((b) => b.fields)];
    const found = fields.find((f) => f.id === id);
    return found ? found.error : "";
  }

  send("ready");
})();
