// The New task form inside its webview. Everything from the deck is set as text, never as HTML.
// The form is checked again in the extension (model.taskForm) and by the deck.
"use strict";

(function () {
  const vscode = window.DeckUI.vscode;
  const $ = (id) => /** @type {any} */ (document.getElementById(id));
  const FIELDS = ["project", "kind", "title", "issue", "prompt"];
  let projects = [];
  let busy = false;

  function values() {
    return Object.fromEntries(FIELDS.map((name) => [name, $(name).value]));
  }

  // What is sent: a Command takes no issue, so a number typed for another workflow stays behind.
  function sent() {
    const form = values();
    if (form.kind === "command") form.issue = "";
    return form;
  }

  function save() {
    vscode.setState({ form: values() });
  }

  function option(value, label, disabled) {
    const item = document.createElement("option");
    item.value = value;
    item.textContent = label;
    item.disabled = Boolean(disabled);
    return item;
  }

  // The workflows of the chosen project: those it has no skill for are disabled and say why.
  function fillKinds() {
    const select = $("kind");
    const was = select.value;
    const project = projects.find((p) => p.name === $("project").value);
    const kinds = project ? project.kinds : projects.length ? projects[0].kinds.map((k) => ({ ...k, enabled: true, note: "" })) : [];
    select.replaceChildren(...kinds.map((k) => option(k.kind, k.enabled ? k.label : `${k.label} (no skill)`, !k.enabled)));
    const keep = kinds.find((k) => k.kind === was && k.enabled);
    select.value = keep ? was : (kinds.find((k) => k.enabled) || { kind: "" }).kind;
    noteKind();
  }

  function noteKind() {
    const project = projects.find((p) => p.name === $("project").value);
    const chosen = project && project.kinds.find((k) => k.kind === $("kind").value);
    const missing = project ? project.kinds.filter((k) => !k.enabled).map((k) => k.kind) : [];
    $("kind-note").textContent = [project && project.place, chosen && chosen.note,
      missing.length ? `${project.name} names no ${missing.join(" or ")} skill, so ${missing.length > 1 ? "those are" : "that is"} off` : ""]
      .filter(Boolean).join(". ");
    $("issue").disabled = $("kind").value === "command";
  }

  function fill(form) {
    if (form.project !== undefined && projects.some((p) => p.name === form.project)) $("project").value = form.project;
    fillKinds();
    if (form.kind) $("kind").value = form.kind;
    for (const name of ["title", "issue"]) if (typeof form[name] === "string") $(name).value = form[name];
    if (typeof form.prompt === "string") $("prompt").value = form.prompt;
    noteKind();
  }

  // A prefill from the editor adds to what is typed: a project only when none is chosen, the prompt appended.
  function prefill(given) {
    const now = values();
    if (given.project && now.project && given.project !== now.project) {
      // The selection's path is relative to its own project; added here it would name a file of this one.
      alert(`That selection is in ${given.project}, and this draft is for ${now.project}. ` +
            "Queue or cancel this draft, then add the selection again.");
      return;
    }
    const form = {};
    if (given.project && !now.project) form.project = given.project;
    for (const name of ["kind", "title", "issue"]) if (given[name] && !now[name]) form[name] = given[name];
    if (given.prompt) form.prompt = now.prompt.trim() ? `${now.prompt.replace(/\s+$/, "")}\n\n${given.prompt}` : given.prompt;
    fill(form);
    save();
    $("prompt").focus();
  }

  function showErrors(errors) {
    for (const name of FIELDS) {
      const text = (errors && errors[name]) || "";
      $(`${name}-error`).textContent = text;
      $(name).setAttribute("aria-invalid", text ? "true" : "false");
    }
    const first = FIELDS.find((name) => errors && errors[name]);
    if (first) $(first).focus();
  }

  function alert(text) {
    $("alert").textContent = text || "";
    $("alert").hidden = !text;
  }

  function setBusy(now) {
    busy = now;
    $("submit").disabled = now;
    $("submit").textContent = now ? "Adding…" : "Add to queue";
  }

  function submit() {
    if (busy) return;
    alert("");
    showErrors({});
    setBusy(true);
    vscode.postMessage({ command: "submit", form: sent() });
  }

  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (message.command === "init") {
      projects = Array.isArray(message.projects) ? message.projects : [];
      const select = $("project");
      select.replaceChildren(option("", "Choose a project", false), ...projects.map((p) => option(p.name, p.name, false)));
      if (projects.length === 1) select.value = projects[0].name;
      const kept = (vscode.getState() || {}).form;
      fill(kept || {});
      if (message.prefill) prefill(message.prefill);
      if (message.sending) setBusy(true);  // still being queued from before this view was reloaded
      $(values().project ? "title" : "project").focus();
    } else if (message.command === "prefill") {
      prefill(message.prefill || {});
    } else if (message.command === "invalid") {
      setBusy(false);
      showErrors(message.errors);
    } else if (message.command === "error") {
      setBusy(false);
      alert(`The deck did not queue it: ${message.text}`);
    }
  });

  $("form").addEventListener("submit", (event) => {
    event.preventDefault();
    submit();
  });
  $("form").addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      submit();
    }
  });
  $("form").addEventListener("input", save);
  $("project").addEventListener("change", () => { fillKinds(); save(); });
  $("kind").addEventListener("change", () => { noteKind(); save(); });
  $("cancel").addEventListener("click", () => vscode.postMessage({ command: "cancel" }));
  vscode.postMessage({ command: "ready" });
})();
