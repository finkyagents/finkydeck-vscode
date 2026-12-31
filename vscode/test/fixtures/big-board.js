// A made-up board of many cards, the same on every run: for the model's tests, the browser harness (?cards=2000) and
// board-timings.js. The harness loads it as a plain script after model.js and reads it from the same exports.
"use strict";

/**
 * A twentieth of the cards are epics, some of them under another, and half of all cards are done. Tasks work a few.
 * @param {number} [count] @param {{ epics?: number }} [shape] how many of the cards are epics
 */
function bigBoard(count = 2000, { epics = Math.ceil(count / 20) } = {}) {
  const areas = ["Docs", "Engine", "Art", "Sound", "Maps", "Quests", "Menus", "Saves", "Network", "Physics", "Builds", "Website"];
  const words = ["Tidy the loading screen", "Name the export formats", "Draw the winter tiles", "Cut the start-up time", "Explain the save slots"];
  const option = (id, name) => ({ id, name });
  const statuses = [option("big-s1", "Backlog"), option("big-s2", "Ready"), option("big-s3", "In progress"), option("big-s4", "In review"), option("big-s5", "Done")];
  const priorities = [option("big-p1", "Urgent"), option("big-p2", "High"), option("big-p3", "Medium"), option("big-p4", "Low")];
  const title = (n) => `${areas[n % areas.length]}: ${words[n % words.length]} (${n})`;
  // Epics are the first numbers, every tenth of them under the one before it. A ticket in twenty or so has no epic.
  const parentOf = (n) => (n <= epics ? (n % 10 === 0 ? n - 1 : 0) : n % (epics + Math.ceil(epics / 20)));
  const parents = Array.from({ length: count }, (_, i) => (parentOf(i + 1) <= epics ? parentOf(i + 1) : 0));
  const children = new Map();
  parents.forEach((parent, i) => children.set(parent, [...(children.get(parent) || []), i + 1]));
  const finished = (epic) => epic % 9 === 4; // an epic with every card done
  const statusOf = (n) => (n <= epics ? (finished(n) ? 4 : n % 5) : finished(parentOf(n)) ? 4 : Math.floor(n / 3) % 2 ? 4 : n % 4);
  const taskOf = (n) => (n > epics && statusOf(n) === 2 && n % 3 === 0 ? { id: 5000 + n, state: "working", state_label: "Working", waiting: false } : null);
  const flowOf = (n) => {
    if (statusOf(n) === 4 || n <= epics) return null;
    const blocker = n > epics + 7 && n % 3 === 0 ? n - 7 : 0;
    const ready = !blocker && n % 3 === 1;
    return { state: blocker ? "blocked" : ready ? "ready" : "", guarded: n % 50 === 0, batch: ready, untracked: [],
             blockers: blocker ? [{ number: blocker, state: statusOf(blocker) === 4 ? "CLOSED" : "OPEN" }] : [],
             why: ready ? null : blocker ? `Issue #${n} is blocked or parked` : `Issue #${n} is not labelled ready-for-agent` };
  };
  const rows = parents.map((parent, i) => {
    const n = i + 1, status = statuses[statusOf(n)], priority = priorities[n % 5] || null, under = children.get(n) || [];
    return {
      item: `PVTI_big${n}`, type: "ISSUE", issue_id: `I_big${n}`, number: n, repo: "acme/app", project: "app", title: title(n),
      state: status.name === "Done" ? "CLOSED" : "OPEN", status: status.name, status_id: status.id, priority: priority && priority.name, priority_id: priority && priority.id,
      size: null, iteration: null, assignees: n % 4 ? [] : ["you"], labels: ["kind:implementation"], milestone: n % 6 ? null : "Beta", area: areas[n % areas.length], area_id: `big-a${n % areas.length + 1}`,
      parent: parent ? { number: parent, title: title(parent), repo: "acme/app" } : null,
      sub: { total: under.length, completed: under.filter((child) => statusOf(child) === 4).length },
      prs: status.name === "Done" ? [{ number: count + n, state: "MERGED", url: `https://github.com/acme/app/pull/${count + n}` }] : [],
      updated: new Date(Date.UTC(2026, 0, 1) + n * 3600000).toISOString(), trusted: true, url: `https://github.com/acme/app/issues/${n}`,
      body: "Made up.", task: taskOf(n), actions: [...(status.name === "Done" ? [] : ["research", "dev"]), "move", "priority"], flow: flowOf(n),
    };
  });
  const tasks = rows.filter((row) => row.task).map((row) => ({ ...row.task, project: "app", issue: row.number, title: row.title, status: "Working", tone: "active", needs_you: row.number % 5 === 0,
                                                              actions: [], attachable: false, session_id: null }));
  return { rows, tasks, fields: { status: { id: "big-status", name: "Status", options: statuses }, priority: { id: "big-priority", name: "Priority", options: priorities },
                                 area: { id: "big-area", name: "Area", options: areas.map((name, i) => option(`big-a${i + 1}`, name)) } } };
}

module.exports.bigBoard = bigBoard;
