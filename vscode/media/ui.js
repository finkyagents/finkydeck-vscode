// The deck's webview kit, shared by the sidebar, the board, the task page and the New task form. Plain
// DOM: el() sets text only with textContent (never innerHTML), so nothing the deck or GitHub sent is
// ever read as HTML. Loaded first; the view's own script uses window.DeckUI.
"use strict";

(function () {
  const vscode = acquireVsCodeApi();

  /**
   * An element. props: `class`, `text` (textContent), `on` ({ event: handler }), `style` ({ property:
   * value }, set through the CSSOM, which the CSP allows), `dataset`, and any other key as an attribute
   * (true sets it empty; false, null and undefined leave it out). Children are nodes or text.
   * @param {string} tag @param {Record<string, any> | null} [props] @param {...any} children
   */
  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (value === false || value === undefined || value === null) continue;
      if (key === "on") for (const [event, fn] of Object.entries(value)) node.addEventListener(event, fn);
      else if (key === "text") node.textContent = String(value);
      else if (key === "style") for (const [name, css] of Object.entries(value)) node.style.setProperty(name, String(css));
      else if (key === "dataset") for (const [name, data] of Object.entries(value)) node.dataset[name] = String(data);
      else node.setAttribute(key, value === true ? "" : String(value));
    }
    append(node, children);
    return node;
  }

  function append(node, children) {
    for (const child of children.flat(Infinity)) {
      if (child === null || child === undefined || child === false || child === "") continue;
      node.append(typeof child === "string" || typeof child === "number" ? document.createTextNode(String(child)) : child);
    }
    return node;
  }

  // A codicon. "sync~spin" spins, as in VS Code's own $(sync~spin).
  function icon(id, extra) {
    const [name, modifier] = String(id || "circle-large-outline").split("~");
    const safe = /^[a-z0-9-]+$/.test(name) ? name : "circle-large-outline";
    return el("span", { class: `codicon codicon-${safe}${modifier === "spin" ? " codicon-modifier-spin" : ""}${extra ? " " + extra : ""}`,
                        "aria-hidden": "true" });
  }

  // A button. kind: "" (primary), "secondary", "quiet", "icon" (icon only: label is its name), "link".
  function button(label, run, { kind = "secondary", icon: glyph, title, disabled, extra } = {}) {
    const cls = kind === "icon" ? "icon-btn" : kind === "link" ? "link-btn" : `btn${kind ? " " + kind : ""}`;
    return el("button", { type: "button", class: extra ? `${cls} ${extra}` : cls, disabled: Boolean(disabled),
                          title: title || (kind === "icon" ? label : null), "aria-label": kind === "icon" ? label : null,
                          on: { click: (event) => { event.stopPropagation(); run(event); } } },
      glyph ? icon(glyph) : null, kind === "icon" ? null : label);
  }

  // A usage meter: how much is used, and where new work waits.
  function meter(used, { limit = 100, label = "", tone, stale = false } = {}) {
    const value = Math.max(0, Math.min(100, Number(used) || 0));
    const bar = el("div", { class: "meter", role: "meter", "aria-valuemin": 0, "aria-valuemax": 100, "aria-valuenow": value,
                            "aria-label": label || null, "data-tone": tone || (value >= limit ? "bad" : value >= limit * 0.8 ? "ask" : "run"),
                            "data-stale": stale || null },
      el("div", { class: "meter-fill", style: { width: `${value}%` } }));
    if (limit < 100) bar.append(el("div", { class: "meter-stop", style: { left: `calc(${limit}% - 1px)` }, title: `New work waits at ${limit}%` }));
    return bar;
  }

  // How long ago: seconds since the epoch, or an ISO date. "now", "4m", "3h", "2d", then the date.
  function relTime(when, now = Date.now()) {
    const at = typeof when === "number" ? when * 1000 : Date.parse(String(when || ""));
    if (!Number.isFinite(at) || at <= 0) return "";
    const seconds = Math.max(0, (now - at) / 1000);
    if (seconds < 60) return "now";
    if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`;
    if (seconds < 86400) return `${Math.floor(seconds / 3600)}h ago`;
    if (seconds < 86400 * 14) return `${Math.floor(seconds / 86400)}d ago`;
    return new Date(at).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  }

  function fullTime(when) {
    const at = typeof when === "number" ? when * 1000 : Date.parse(String(when || ""));
    return Number.isFinite(at) && at > 0 ? new Date(at).toLocaleString() : "";
  }

  let openMenu = null;

  function closeMenu(focusBack = true) {
    if (!openMenu) return;
    const { node, anchor, onKey, onDown } = openMenu;
    openMenu = null;
    node.remove();
    document.removeEventListener("keydown", onKey, true);
    document.removeEventListener("mousedown", onDown, true);
    anchor.setAttribute("aria-expanded", "false");
    if (focusBack && anchor.isConnected) anchor.focus();
  }

  /**
   * A menu under `anchor`: items { label, id?, icon?, run, disabled?, checked?, separator? }. Arrows
   * move, Enter or Space chooses, Escape or a click outside closes it.
   * @param {HTMLElement} anchor @param {any[]} items @param {string} [label]
   */
  function menu(anchor, items, label) {
    closeMenu(false);
    const entries = [];
    const node = el("div", { class: "menu", role: "menu", "aria-label": label || null });
    for (const item of items) {
      if (item.separator) {
        node.append(el("div", { class: "menu-sep", role: "separator" }));
        continue;
      }
      const entry = el("button", { type: "button", id: item.id || null, role: item.checked === undefined ? "menuitem" : "menuitemradio",
                                   "aria-disabled": item.disabled ? "true" : null, "aria-checked": item.checked === undefined ? null : String(Boolean(item.checked)),
                                   tabindex: "-1",
                                   on: { click: (event) => {
                                     event.stopPropagation();
                                     if (item.disabled) return;
                                     closeMenu();
                                     item.run();
                                   } } },
        item.icon ? icon(item.icon) : null, el("span", { text: item.label }));
      entries.push(entry);
      node.append(entry);
    }
    document.body.append(node);
    const box = anchor.getBoundingClientRect();
    const width = node.offsetWidth, height = node.offsetHeight;
    const left = Math.max(8, Math.min(box.left, window.innerWidth - width - 8));
    const top = box.bottom + 2 + height > window.innerHeight - 8 ? Math.max(8, box.top - height - 2) : box.bottom + 2;
    node.style.setProperty("left", `${left}px`);
    node.style.setProperty("top", `${top}px`);
    anchor.setAttribute("aria-expanded", "true");
    const focusAt = (n) => {
      if (!entries.length) return;
      entries[(n + entries.length) % entries.length].focus();
    };
    const onKey = (event) => {
      const at = entries.indexOf(/** @type {any} */ (document.activeElement));
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeMenu(); }
      else if (event.key === "ArrowDown") { event.preventDefault(); focusAt(at + 1); }
      else if (event.key === "ArrowUp") { event.preventDefault(); focusAt(at - 1); }
      else if (event.key === "Home") { event.preventDefault(); focusAt(0); }
      else if (event.key === "End") { event.preventDefault(); focusAt(entries.length - 1); }
      // The menu is at the end of the page: Tab moves on from its button, not from where the menu was.
      else if (event.key === "Tab") closeMenu();
    };
    const onDown = (event) => { if (!node.contains(event.target) && event.target !== openMenu.anchor) closeMenu(false); };
    document.addEventListener("keydown", onKey, true);
    document.addEventListener("mousedown", onDown, true);
    openMenu = { node, anchor, onKey, onDown };
    focusAt(Math.max(0, items.filter((i) => !i.separator).findIndex((i) => i.checked)));
    return node;
  }

  let toastTimer = null;

  // A short notice inside the webview, with an optional button. VS Code's own notices are for what
  // the extension does (Moved, Undo); this is for what only the page knows.
  function toast(text, action) {
    document.querySelectorAll(".toast").forEach((n) => n.remove());
    clearTimeout(toastTimer);
    const node = el("div", { class: "toast", role: "status" }, el("span", { text }),
      action ? button(action.label, () => { node.remove(); action.run(); }, { kind: "secondary" }) : null);
    document.body.append(node);
    toastTimer = setTimeout(() => node.remove(), 5000);
    return node;
  }

  // View state, kept by VS Code while the webview is hidden or reloaded: merged, never replaced whole.
  function save(patch) {
    const next = { ...(vscode.getState() || {}), ...patch };
    vscode.setState(next);
    return next;
  }

  function load() {
    return vscode.getState() || {};
  }

  // A disclosure section: a heading button that shows and hides its body, remembered in the view state. `onClose`
  // is given the body while it still shows, and `onOpen` once it does.
  function section(id, title, { count, open = true, tools = [], body, tone, onClose, onOpen } = {}) {
    const kept = load().open || {};
    const shown = kept[id] === undefined ? open : Boolean(kept[id]);
    const content = el("div", { class: "section-body", id: `section-${id}`, hidden: !shown });
    append(content, [body]);
    const toggle = el("button", { type: "button", class: "section-toggle", "aria-expanded": String(shown), "aria-controls": `section-${id}`,
                                  on: { click: () => {
                                    const now = toggle.getAttribute("aria-expanded") !== "true";
                                    toggle.setAttribute("aria-expanded", String(now));
                                    if (!now) onClose?.(content);
                                    content.hidden = !now;
                                    if (now) onOpen?.(content);
                                    save({ open: { ...(load().open || {}), [id]: now } });
                                  } } },
      icon("chevron-right", "chevron"), el("span", { class: "section-title", text: title }),
      count === undefined ? null : el("span", { class: "count", "data-tone": tone || null, text: String(count) }));
    toggle.dataset.key = `section-${id}-toggle`;
    return el("section", { class: "section", "data-section": id },
      el("h2", { class: "section-head" }, toggle, tools.length ? el("span", { class: "section-tools" }, tools) : null), content);
  }

  const send = (command, extra) => vscode.postMessage({ command, ...(extra || {}) });

  // Whether the middle of `node` shows in the scrolling element around it that `panes` names.
  function inSight(node, panes) {
    const pane = node.closest(panes);
    if (!pane) return false;
    const box = node.getBoundingClientRect();
    const view = pane.getBoundingClientRect();
    const middle = (box.top + box.bottom) / 2;
    return middle >= view.top && middle <= view.bottom;
  }

  // The control that stands for `node` after a render: the one with its key; else the title of the task it acted on
  // (`data-task`); or, where a closed section hides that, the section's heading. Where the page draws none of these,
  // `otherwise` may name one.
  function successor(root, node, otherwise) {
    const keyed = (name) => (name ? root.querySelector(`[data-key="${CSS.escape(name)}"]`) : null);
    const { key, task } = node.dataset;
    const next = keyed(key) || keyed(task && `open-${task}`);
    const closed = next && next.closest("[hidden]");
    return (closed && keyed(`${closed.id}-toggle`)) || next || otherwise?.(node) || null;
  }

  // Re-render without losing the keyboard's place: the element focused before, or its successor. `panes`
  // selects the scrolling elements that outlive the render: they stay where they are scrolled, unless the render
  // moves the focused element out of sight. `otherwise` is successor()'s.
  function keepFocus(root, render, { panes = "", otherwise } = {}) {
    const active = /** @type {HTMLElement | null} */ (document.activeElement);
    const key = active && root.contains(active) ? active.dataset.key || active.id : "";
    const caret = active && "selectionStart" in active ? /** @type {any} */ (active).selectionStart : null;
    const seen = Boolean(key && panes) && inSight(active, panes);
    const keyed = (name) => root.querySelector(`[data-key="${CSS.escape(name)}"]`);
    render();
    // A menu left open belongs to its button's successor, which gets the focus back when the menu closes.
    const heir = openMenu && !openMenu.anchor.isConnected && openMenu.anchor.dataset.key ? keyed(openMenu.anchor.dataset.key) : null;
    if (heir) {
      openMenu.anchor = heir;
      heir.setAttribute("aria-expanded", "true");
    }
    if (!key) return;
    const again = /** @type {any} */ (successor(root, active, otherwise) || document.getElementById(key));
    if (again) {
      again.focus({ preventScroll: Boolean(panes) });
      if (seen && !inSight(again, panes)) again.scrollIntoView({ block: "nearest" });
      if (caret !== null && typeof again.setSelectionRange === "function") again.setSelectionRange(caret, caret);
    }
  }

  window.DeckUI = { vscode, el, append, icon, button, meter, relTime, fullTime, menu, closeMenu, toast, save, load, section, send, keepFocus, successor };
})();
