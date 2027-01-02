// Dev-only (not shipped): a stand-in for VS Code around the deck's webviews (the sidebar, the board, the
// task page, the New task form and the Settings tab), so their look can be checked in a browser with
// Playwright. Each page names its view in this script's data-view. It sets the theme
// (?theme=dark|light|hc|hc-light), gives the page a fake acquireVsCodeApi, and answers the view's messages the way
// the extension host would: each view's messages pass the same check in the real model.js (loaded before
// this file, with a `module` shim) that the extension gives them, and the board is laid out with it too.
// ?variant= picks a made-up state (preview, paused, setup, stopped, slow, slow-start: slow since the window opened, polling, unanswering, empty, one-board, restart, github, github-app, github-access, github-board, github-board-ended,
// projects: the sidebar's tasks in three projects, missing: Claude Code in use but not installed; copilot: nothing but Copilot in use; hold: Claude's window full),
// ?task= shows another of the made-up tasks on the task page, by its number or one of held, answered, merged and gone
// (a question whose session is gone), ?modal=cancel answers modals with Cancel and ?move=fail, ?priority=fail and ?area=fail refuse those board writes (the last also a new issue's area).
// ?wait=<ms> is how long a board write takes, long enough to pick the other board meanwhile.
// ?areas=1 shows a board with an area field, ?types=1 one with issue types on some cards, ?cards=2000 a made-up one of that many cards, ?stale=1 a board GitHub no
// longer answers for, and
// ?state=<JSON> opens a view with the state VS Code kept for it (window.harness.state() gives it). window.harness.setTask(39, { needs_you: false }) changes a task under a board or the sidebar.
// Every message the view sends is kept in window.harness.sent; VS Code's notices and modals show as a box
// in the corner and are kept in window.harness.notices. Fixtures are made up: nothing here comes from a
// real project. The one exception is ?data=zz-<name>.json on the board or task page, a saved answer from a
// real deck, which .gitignore keeps out of git.
"use strict";

(function () {
  const model = window.module.exports;
  const params = new URLSearchParams(location.search);
  const theme = ["dark", "light", "hc", "hc-light"].includes(params.get("theme")) ? params.get("theme") : "dark";
  document.documentElement.classList.add(`theme-${theme}`);
  document.documentElement.dataset.theme = theme;
  const variant = params.get("variant") || "";
  const view = document.currentScript.dataset.view;
  const NOW = Date.now() / 1000;
  const iso = (secondsAgo) => new Date((NOW - secondsAgo) * 1000).toISOString();

  const harness = { sent: [], notices: [], view, theme };
  window.harness = harness;

  // "/" sends only to this page's own origin, which is where the view listens.
  const toView = (message) => setTimeout(() => window.postMessage(message, "/"), 0);

  // VS Code's notice, with its buttons. A modal is answered with its first button unless ?modal=cancel; one that
  // `waits` takes the keyboard and stays until a button is pressed, Cancel among them, or Escape.
  function notice(text, buttons = [], modal = false, waits = false) {
    harness.notices.push({ text, buttons, modal });
    document.querySelectorAll(".harness-notice").forEach((n) => n.remove());
    const box = document.createElement("div");
    box.className = "harness-notice";
    box.setAttribute("role", "status");
    box.dataset.modal = String(modal);
    const words = document.createElement("span");
    words.textContent = (modal ? "[modal] " : "") + text;
    box.append(words);
    return new Promise((resolve) => {
      const answer = (label) => { box.remove(); resolve(label); };
      const [first] = [...buttons, ...(waits ? ["Cancel"] : [])].map((label) => {
        const b = document.createElement("button");
        b.textContent = label;
        b.className = "btn secondary";
        b.addEventListener("click", () => answer(buttons.includes(label) ? label : undefined));
        box.append(b);
        return b;
      });
      document.body.append(box);
      if (waits) {
        box.addEventListener("keydown", (e) => { if (e.key === "Escape") { e.preventDefault(); answer(undefined); } });
        first.focus();
      } else if (modal) setTimeout(() => resolve(params.get("modal") === "cancel" ? undefined : buttons[0]), 50);
      setTimeout(() => { if (box.isConnected && !buttons.length) box.remove(); }, 6000);
    });
  }

  // --- Fixtures

  const clock = (seconds) => new Date(seconds * 1000).toTimeString().slice(0, 5);
  const task = (id, state, extra = {}) => ({
    id, state, title: `Task ${id}`, project: "app", kind: "dev", kind_label: "Development", status: state,
    state_label: state, tone: "neutral", needs_you: false, waiting: false, asked: "", last: "", actions: [], attachable: false,
    session_id: null, pr: null, issue: null, branch: `deck/${id}`, updated: NOW - id * 600, worktree: null, ...extra,
  });
  const tasks = [
    task(41, "working", { title: "Pick the auth provider for the mobile app", kind: "research", kind_label: "Research", waiting: true, needs_you: true, state_label: "Working",
                          status: "Claude needs your answer", tone: "warn", attachable: true, session_id: "5292589e", attach: ["claude", "attach", "5292589e"], issue: 12, updated: NOW - 120,
                          asked: variant === "preview" // a question with show-me views in its options' previews, as tools.questions() shows it
                            ? "Where should the rate-limit check sit? Today a request goes:\n\nhandle_request\n  authenticate\n  load_account\n  run_handler\n\n  - Before load_account: Cheapest: refused before any database read\n       handle_request\n         authenticate\n      +  check_rate_limit\n         load_account\n         run_handler\n\n  - Inside run_handler: Per endpoint limits, but each handler must call it\n       run_handler\n      +  check_rate_limit(endpoint)\n         handler(request)"
                            : "I compared three providers against the requirements in docs/auth.md.\n\nWhich should I write up as the recommendation: the hosted one (fastest to ship) or the self-hosted one (no per-user cost)?" }),
    task(39, "ready", { title: "Add rate limiting to the public API", state_label: "Ready for you", status: "Ready: tests pass and Codex approves", tone: "good", needs_you: true,
                        actions: ["accept", "revise", "reject"], worktree: "/tmp/app/.claude/worktrees/t39", issue: 18, updated: NOW - 1500 }),
    task(37, "pr_open", { title: "Retry failed webhook deliveries", status: "Pull request conflicts with its base", tone: "warn", needs_you: true, actions: ["resolve", "merge"],
                          pr: "https://github.com/acme/app/pull/88", updated: NOW - 5400 }),
    task(36, "pr_open", { title: "Link the runbook from the on-call page", status: "Pull request open, checks failing", tone: "warn", needs_you: true, actions: ["fix", "merge"],
                          pr: "https://github.com/acme/app/pull/87", updated: NOW - 6000 }),
    task(42, "working", { title: "Move the settings page to the new layout", status: "Working", tone: "active", attachable: true, session_id: "aa8b4bdc", issue: 21, updated: NOW - 300 }),
    task(45, "working", { title: "Refuse a record that carries an account identifier", state_label: "Working", status: "Rate limited: You've hit your 5-hour limit · resets 5:30pm (UTC); the deck wakes it after the reset", tone: "warn",
                          attachable: true, session_id: "b6cd3481", issue: 24, updated: NOW - 420 }),
    task(43, "reviewing", { title: "Cache the price feed for five minutes", status: "Codex reviewing, round 2", tone: "active", updated: NOW - 900 }),
    task(44, "queued", { title: "Write the onboarding email copy", kind: "research", kind_label: "Research", status: "Queued: every slot is in use", updated: NOW - 60 }),
    ...Array.from({ length: 34 }, (_, n) => task(35 - n, ["merged", "merged", "closed", "rejected"][n % 4], {
      title: ["Fix the login redirect loop", "Upgrade the date library", "Spec: Section B, Phase 1", "Research the export formats",
              "Remove the unused billing flag", "Tidy the error pages"][n % 6] + (n > 5 ? ` (${n})` : ""),
      status: ["Merged", "Merged", "Closed", "Rejected"][n % 4], state_label: ["Merged", "Merged", "Closed", "Rejected"][n % 4],
      updated: NOW - 86400 * (n + 1) })),
  ];
  const several = ["atlas", "Beacon", "Cartographers-of-the-northern-coastline"];
  if (variant === "projects") {
    tasks.push(...[46, 47, 48].map((id) => task(id, "queued", { title: `Write the release notes (${id})`, status: "Queued: every slot is in use" })));
    tasks.forEach((t, n) => Object.assign(t, { project: several[n % 3], ...(t.issue ? { title: `#${t.issue} T${t.id + 30} · ${t.title}` } : {}) }));
  }
  for (const t of tasks) if (t.state_label === t.state) t.state_label = t.status;
  const waits = (paused) => (paused ? "Paused: queued work starts after you resume the queue." : "Every slot is in use");
  const state = {
    tasks,
    projects: [{ name: "app", path: "/tmp/app", repo: "acme/app", workflows: { research: "", spec: "to-spec", decision: "decide" } },
               ...(variant === "projects" ? several.map((name) => ({ name, path: `/tmp/${name}`, repo: `acme/${name}`, workflows: {} })) : [])],
    deck: { pid: 48213, started: NOW - 3 * 3600 - 420, path: "~/.finkydeck/runtime/current", version: "0.5.0", managed: false },
    others: [{ id: "c0ffee12", name: "fix-typo", state: "running", kind: "interactive", cwd: "/tmp/docs-site" },
             { id: "beadfeed", name: "c0ffee", state: "idle", kind: "background", cwd: "/tmp/app" }],
    runner: { paused: variant === "paused", slots: 3, in_use: 2, idle: 1, hold: null, queue_reason: waits(variant === "paused"), error: "", windows: [],
              limits: { claude: [{ kind: "five_hour", used: 41, limit: 75, resets: NOW + 2 * 3600 }, { kind: "seven_day", used: 78, limit: 75, resets: NOW + 3 * 86400 }],
                        codex: [{ kind: "five_hour", used: 82, limit: 75, resets: NOW + 1500 }, { kind: "seven_day", used: 30, limit: 75, resets: NOW + 5 * 86400 }],
                        read_at: { claude: NOW - 200, codex: NOW - 2400 }, stale: { claude: false, codex: true },
                        hold: { codex: `Codex 5h window 82%, resets ${clock(NOW + 1500)}` }, error: { codex: "codex app-server did not answer in 15 s" },
                        labels: { claude: "Claude", codex: "Codex" }, unreported: { copilot: "Copilot" } } },
  };
  if (["missing", "copilot", "hold"].includes(variant)) {
    const none = { claude: [], codex: [], read_at: {}, stale: {}, hold: {}, error: {}, labels: {}, unreported: { copilot: "Copilot" } };
    Object.assign(state.runner, { queue_reason: "", hold: variant === "hold" ? `session window at 96% used; new work waits at 75% until it resets ${clock(NOW + 2 * 3600)}` : null,
      missing: variant === "missing" ? [{ name: "claude", label: "Claude Code", install: "brew install --cask claude-code" }] : [] },
      variant === "hold" ? {} : { limits: none });
  }
  const boardsAnswer = { boards: [{ key: "acme/7", title: "Launch plan", owner: "acme", number: 7 }, { key: "acme/2", title: "Operations", owner: "acme", number: 2 }], problems: [] };
  const setup = variant === "setup" || variant === "stopped"
    ? { report: { checks: [{ id: "gh-scope", label: "gh can read GitHub Projects", ok: false, fix: "gh auth refresh -s project", detail: "gh auth status shows no project scope." },
                           { id: "labels-widgets", label: "The deck could not read acme/widgets's labels, so it cannot tell whether acme/widgets has those it sets on issues.",
                             ok: false, fix: "python3 -m deck signin", detail: "FinkyDeck is not signed in to GitHub", action: { kind: "signin" } },
                           { id: "projects", label: "At least one project", ok: variant === "setup", fix: "Add workspace folder as project" },
                           { id: "agent-claude", label: "Agent claude: installed, 2.1.300, signed in; can work and review", ok: true, fix: "", version: "2.1.300", detail: "the deck's worker" },
                           { id: "agent-codex", label: "Agent codex: installed, version unknown, signed in; can review", ok: true, warn: true, fix: "run `codex --version` to see why it says no version", version: "", detail: "the deck's reviewer" },
                           { id: "agent-copilot", label: "Agent copilot: installed, 1.0.90, sign-in read for each project that runs it; can work and review", ok: false, fix: "copilot update", version: "1.0.90", detail: "`copilot` is 1.0.90, older than 1.0.104, the least the deck needs; project widgets's worker" }] } }
    : null;
  // github: a GitHub sign-in waiting for its code; github-app: no GitHub App set yet; github-access: signed in, with each problem the App can have.
  const settingsPage = (owner) => `https://github.com/organizations/${owner}/settings/installations/42`;
  const github = variant === "github"
    ? model.githubModel({ signed_in: false, pending: { user_code: "WDJB-MJHT", verification_uri: "https://github.com/login/device", expires: NOW + 900 } },
                        null, {}, NOW)
    : variant === "github-app" ? model.githubModel({ signed_in: false, app: false, pending: null, error: "" }, null, {}, NOW)
    : variant === "github-access"
      ? model.githubModel({ signed_in: true }, { install: "https://github.com/apps/example-app/installations/new", projects: [
        { project: "widgets", repo: "acme/widgets", owner: "acme", account: "Organization", problem: "not_selected", url: settingsPage("acme") },
        { project: "ops", repo: "beta/ops", owner: "beta", account: "Organization", problem: "no_projects", url: settingsPage("beta") },
        { project: "ops", repo: "beta/ops", owner: "beta", account: "Organization", problem: "no_issue_fields", url: settingsPage("beta") },
        { project: "site", repo: "gamma/site", owner: "gamma", account: "Organization", problem: "not_installed", url: "" },
        { project: "api", repo: "delta/api", owner: "delta", account: "Organization", problem: "not_visible", url: "" },
        { project: "docs", repo: "omega/docs", owner: "omega", account: "Organization", problem: "not_visible", url: "" }] }, { "example-app/delta": NOW - 600 }, NOW)
    // github-board: the offer to sign in for a personal account's own board; github-board-ended: GitHub refused that sign-in.
    : variant.startsWith("github-board")
      ? model.githubModel({ signed_in: true }, { projects: [{ project: "notes", repo: "solo/notes", owner: "solo", account: "User", problem: "user_board", url: "" }] }, {}, NOW,
                          variant === "github-board" ? { signed_in: false } : { signed_in: false, expired: true, error: "GitHub refused the sign-in for a personal account's board" })
      : undefined;

  // --- The sidebar

  // A deck with no project reads no agent's usage, so no window holds anything.
  function emptyWorkspace() {
    const limits = { claude: [], codex: [], read_at: {}, stale: {}, hold: {}, error: {}, labels: {}, unreported: {} };
    return { ...state, tasks: [], projects: [], others: [], runner: { ...state.runner, in_use: 0, idle: 0, hold: null, queue_reason: "", limits } };
  }

  // Read again after a command, as the empty workspace is a copy of the runner.
  const read = () => (["stopped", "unanswering", "slow-start"].includes(variant) ? null : variant === "empty" ? emptyWorkspace() : state);
  const listed = variant === "empty" ? { boards: [], problems: [] } : variant === "one-board" ? { ...boardsAnswer, boards: boardsAnswer.boards.slice(0, 1) } : boardsAnswer;

  function sidebarHost(raw) {
    const message = model.sidebarMessage(raw, { tasks: read()?.tasks ?? [], boards: listed, github: github ? github.rows : [] });
    if (!message) {
      harness.refused = (harness.refused || 0) + 1;
      return;
    }
    const queue = message.command === "pause" || message.command === "resume";
    if (queue) Object.assign(state.runner, { paused: message.command === "pause", queue_reason: waits(message.command === "pause") });
    if (message.command !== "ready" && message.command !== "pickBoard") {
      notice(`Runs ${message.command}${message.task ? ` for task #${message.task.id}` : ""}${message.key ? ` ${message.key}` : ""}`);
      if (!queue) return;
    }
    if (message.command === "pickBoard") board = message.key;
    postSidebar();
  }

  function postSidebar() {
    const live = read();
    toView({ command: "state", model: model.sidebarModel({
      state: live, offline: variant.startsWith("slow") ? "slow" : live ? null : variant === "unanswering" ? "error" : "stopped", error: "", url: "http://127.0.0.1:8770", now: NOW,
      versions: { extension: "0.5.0" }, setup, link: variant === "polling" ? "polling" : "live", boards: listed, board, github }) });
  }
  let board = "acme/7";

  // --- The board

  const S = { backlog: "PVTSSF_o1", ready: "PVTSSF_o2", progress: "PVTSSF_o3", review: "PVTSSF_o4", done: "PVTSSF_o5" };
  const LONG_AREA = "Documentation, tutorials and translated release notes";
  // Sound has no cards, as an option made for work not yet planned.
  const areas = ["Engine", "Docs", "Sound", "Art", LONG_AREA].map((name, n) => ({ id: `PVTSSF_a${n + 1}`, name }));
  const fields = {
    status: { id: "PVTSSF_status", name: "Status", options: [{ id: S.backlog, name: "Backlog" }, { id: S.ready, name: "Ready" },
              { id: S.progress, name: "In progress" }, { id: S.review, name: "In review" }, { id: S.done, name: "Done" }] },
    priority: { id: "IF_priority", name: "Priority", options: [{ id: "P0", name: "Urgent" }, { id: "P1", name: "High" }, { id: "P2", name: "Medium" }, { id: "P3", name: "Low" }] },
    area: params.get("areas") === "1" ? { id: "PVTSSF_area", name: "Area", options: areas } : null, size: null, iteration: null, workflows: [],
  };
  let itemNo = 0;
  const card = (number, title, status, extra = {}) => {
    const statusName = fields.status.options.find((o) => o.id === S[status]).name;
    const priority = extra.priority || null;
    const option = fields.priority.options.find((o) => o.name === priority);
    return {
      item: `PVTI_${++itemNo}`, type: "ISSUE", issue_id: `I_${number}`, number, repo: extra.repo || "acme/app", project: extra.repo === "acme/site" ? null : "app",
      title, state: status === "done" ? "CLOSED" : "OPEN", status: statusName, status_id: S[status], priority, priority_id: option ? option.id : null,
      size: extra.size || null, iteration: null, assignees: extra.assignees || [], labels: extra.labels || ["kind:implementation"], milestone: extra.milestone || null,
      parent: extra.parent || null, sub: extra.sub || { total: 0, completed: 0 }, prs: extra.prs || [], updated: iso(extra.ago || number * 3000),
      trusted: true, url: `https://github.com/${extra.repo || "acme/app"}/issues/${number}`,
      body: extra.body || "## Why\nUsers on slow networks see the spinner for too long.\n\n## Done when\n- the page loads in under 2 s on 3G\n- <script>alert('not run')</script> shows as text",
      blocked_by: [], task: null, actions: [...(extra.repo === "acme/site" ? [] : ["research", "dev"]), ...(extra.decision ? ["decision"] : []), "move", "priority"], ...(extra.more || {}),
      flow: extra.flow || (status === "done" || extra.sub || (extra.more || {}).state ? null : flow("", { why: `Issue #${number} is not labelled ready-for-agent` })),
    };
  };
  // Where a ticket stands, as the deck's flow says.
  const flow = (state, more = {}) => ({ state, guarded: false, blockers: [], untracked: [], batch: false, why: null, ...more });
  const epicA = { number: 3, title: "Accounts and sign-in" };
  const epicB = { number: 4, title: "Billing" };
  let rows = [
    card(3, "Accounts and sign-in", "progress", { labels: ["kind:research", "section:A"], sub: { total: 9, completed: 3 }, priority: "High", more: { actions: ["move", "priority"] } }),
    card(4, "Billing", "backlog", { labels: ["kind:research", "section:B"], sub: { total: 3, completed: 3 }, more: { actions: ["spec", "move", "priority"] } }),
    card(12, "Pick the auth provider for the mobile app", "progress", { labels: ["kind:research"], parent: epicA, priority: "Urgent", assignees: ["you"], ago: 120, more: { task: { id: 41, state: "working" }, actions: ["move", "priority"] } }),
    card(18, "Add rate limiting to the public API", "review", { parent: epicA, priority: "High", assignees: ["you"], size: "M", prs: [{ number: 90, state: "OPEN", url: "https://github.com/acme/app/pull/90" }], flow: flow("ready"), more: { task: { id: 39, state: "ready" }, actions: ["move", "priority"] } }),
    card(21, "Move the settings page to the new layout", "progress", { priority: "Medium", assignees: ["you", "kim-l"], more: { task: { id: 42, state: "working" }, actions: ["move", "priority"] } }),
    card(23, "Show the invoice history", "ready", { parent: epicB, priority: "High", milestone: "Beta" }),
    card(24, "Should trials need a card up front?", "ready", { labels: ["kind:decision"], parent: epicB, priority: "Urgent", decision: true, milestone: "Beta", flow: flow("", { needs_owner: true, why: "Issue #24 is not labelled ready-for-agent" }) }),
    card(25, "Explain the proration rules in the docs", "backlog", { labels: ["kind:research"], parent: epicB, priority: "Low" }),
    card(26, "Export the account data as CSV", "backlog", { priority: "Medium", milestone: "Beta", size: "S", labels: ["kind:implementation", "parked"], flow: flow("parked", { why: "Issue #26 is blocked or parked" }) }),
    // acme/site#3 is another epic than acme/app#3: the board keys an epic by its repository and number.
    card(3, "Marketing site refresh", "ready", { repo: "acme/site", labels: ["kind:research"], sub: { total: 1, completed: 0 }, more: { actions: ["move", "priority"] } }),
    card(27, "Rename the marketing site footer links", "backlog", { repo: "acme/site", priority: "Low",
                                                                   parent: { number: 3, title: "Marketing site refresh", repo: "acme/site" } }),
    // A long repository name beside a task badge: the name shortens, the badge stays inside the card.
    card(7, "Cache the price feed for five minutes", "review", { repo: "acme/customer-billing-dashboard-service", priority: "Medium",
                                                               more: { task: { id: 43, state: "reviewing" }, actions: ["move", "priority"] } }),
    card(28, "Password reset emails land in spam", "ready", { parent: epicA, priority: "Urgent", size: "M", assignees: ["kim-l"], labels: ["kind:implementation", "blocked"],
      flow: flow("blocked", { blockers: [{ number: 29, state: "OPEN" }, { number: 31, state: "CLOSED" }], untracked: ["Your own test sessions on the staging mail relay (owner-run, no ticket)"], why: "Issue #28 is blocked or parked" }),
      more: { actions: ["move", "priority"] } }),
    card(29, "Session timeout is too short on mobile", "ready", { parent: epicA, labels: ["kind:implementation", "ready-for-agent"], flow: flow("ready", { batch: true }) }),
    card(32, "Store the payment provider's API key in the keychain", "backlog", { parent: epicA, priority: "High", labels: ["kind:implementation", "ready-for-agent", "guarded"],
      flow: flow("ready", { guarded: true, why: "Issue #32 is guarded; run it from its card" }) }),
    card(33, "Show the signed-in devices on the account page", "backlog", { parent: epicA, priority: "Low", milestone: "1.0", labels: ["kind:implementation", "ready-for-agent"], flow: flow("ready", { batch: true }) }),
    card(34, "Sign out every device after a password change", "backlog", { parent: epicA, labels: ["kind:implementation", "blocked"],
      flow: flow("blocked", { blockers: [{ number: 33, state: "OPEN" }], why: "Issue #34 is blocked or parked" }) }),
    // Closed on GitHub, but a later pull request's link moved its card back: the epic's drawer flags it.
    card(31, "Lock the account after five failed sign-ins", "progress", { parent: epicA, ago: 90000, more: { state: "CLOSED" } }),
    // A title longer than its card shows, and no priority.
    card(36, "When a customer changes the billing address while an invoice is still open, keep the old address on that invoice, use the new one from the next, and say so in the confirmation email", "progress"),
    ...Array.from({ length: 24 }, (_, n) => card(100 + n, ["Fix the login redirect loop", "Upgrade the date library", "Tidy the error pages", "Remove the billing flag"][n % 4] + ` (${n + 1})`, "done",
      { ago: 86400 * (n + 1), prs: [{ number: 60 + n, state: "MERGED", url: `https://github.com/acme/app/pull/${60 + n}` }], assignees: n % 3 ? ["you"] : ["kim-l"], more: { actions: ["move", "priority"] } })),
  ];
  // Cards of several areas, one with a long name, and some with none, as on a board where not every ticket has been given one.
  if (fields.area) {
    for (const row of rows) {
      const option = areas.find((o) => o.name === [LONG_AREA, "Docs", "Engine", "Art", null][row.number % 5]);
      Object.assign(row, { area: option ? option.name : null, area_id: option ? option.id : null });
    }
  }
  // ?types=1: issue types on some cards, as a personal account's board reads them.
  if (params.has("types")) for (const row of rows) row.issue_type = row.sub.total ? null : ["Bug", "Feature", null][row.number % 3];
  if (variant === "empty") rows = []; // a new board: its columns, no cards
  // ?done=<name>: the completed column under another name, as a board and [board_status] can have it.
  const doneStatus = params.get("done") || "Done";
  // ?queued=<name>: the Status the deck says it sets on queued work; a saved board (?data=) says its own, or none.
  let queuedStatus = params.get("queued") || "In progress";
  Object.assign(fields.status.options.find((o) => o.id === S.done), { name: doneStatus });
  for (const row of rows) if (row.status_id === S.done) row.status = doneStatus;
  const project = { key: "acme/7", id: "PVT_x", owner: "acme", number: 7, title: "Launch plan", url: "https://github.com/orgs/acme/projects/7", closed: false,
                    repos: ["acme/app", "acme/site", "acme/customer-billing-dashboard-service"] };
  // ?cards=<n>: the made-up board of that many cards (fixtures/big-board.js), with a deck task on some of them.
  if (view === "board" && Number(params.get("cards")) > 0) {
    const big = model.bigBoard(Number(params.get("cards")));
    rows = big.rows;
    state.tasks = big.tasks;
    Object.assign(fields, big.fields);
  }
  let filter = {};
  const pending = new Map(); // "<field> <item>" -> the option on its way
  const areaSet = new Set(); // cards given an area, drawn in their band whatever its Done cuts
  const moving = new Map(); // "<field> <item>" -> { count: its writes under way, back: the option before the first of them }
  // A board need not have a Status field, and a card can have no status: as board.js reads them.
  const statusOptions = () => (fields.status ? fields.status.options : []);
  const nameOf = (field, id) => ((fields[field] ? fields[field].options : []).find((o) => o.id === id) || { name: null }).name;
  // ?data=zz-<name>.json beside this page: a GET /api/board answer saved from a deck, shown instead of the
  // made-up board. It is a real board's content: .gitignore keeps zz-*.json out of git.
  /** @type {unknown} what the saved answer says of a board read in part */
  let boardNotice = "";
  let boardPartial = false;
  // ?hidden=<n>: a personal account's board whose sign-in may not read n of its items.
  /** @type {any} */
  let boardHidden = { count: Number(params.get("hidden")) || 0, widen: true };
  const saved = view === "board" && /^zz-[\w.-]+\.json$/.test(params.get("data") || "") ? fetch(params.get("data")).then((r) => r.json()).then((answer) => {
    rows = answer.items;
    // A deck or a board without areas may not name the field at all: the made-up one must not stay.
    Object.assign(fields, { area: null }, answer.fields);
    Object.assign(project, answer.project);
    harness.viewer = answer.viewer;
    queuedStatus = answer.queued_status;
    boardNotice = answer.notice;
    boardPartial = answer.partial;
    boardHidden = answer.hidden;
  }) : Promise.resolve();

  // A queued task says why it waits itself, as in the deck's state.
  const badges = () => model.boardBadges(rows, state.tasks.map((t) => (t.state === "queued" ? { ...t, queue_reason: state.runner.queue_reason } : t)));
  // The rows as the board draws them, each write on its way shown as chosen.
  const shownRows = (worked) => model.workedRows(rows, worked).map((r) => {
    const lite = { ...r, body: undefined, kind: model.cardKind(r) };
    for (const field of ["status", "priority", "area"]) {
      const id = pending.get(`${field} ${r.item}`);
      if (id !== undefined) Object.assign(lite, { [`${field}_id`]: id, [field]: nameOf(field, id) });
    }
    return lite;
  });
  function postBoard() {
    const worked = badges();
    const shown = shownRows(worked);
    const laid = model.boardView(shown, filter, { fields, viewer: harness.viewer || "you", doneStatus, badges: worked, keep: areaSet, board: project.key, partial: boardPartial === true });
    filter = laid.filter;
    toView({
      command: "board", key: project.key, project, source: model.boardSource(project), boards: model.boardChoices(boardsAnswer), repos: model.createRepos(project, state.projects),
      viewer: harness.viewer || "you", fields: { status: statusOptions(), priority: fields.priority ? fields.priority.options : [], area: fields.area ? fields.area.options : [] },
      epics: model.epicOptions(rows),
      view: model.packBoard(laid), badges: worked,
      keepGoing, synced: NOW - 40, stale: params.has("stale"),
      error: params.has("stale") ? "GitHub did not answer: could not resolve host api.github.com" : "", problem: "", notice: typeof boardNotice === "string" ? boardNotice : "",
      hidden: model.boardHidden(boardHidden, boardPartial === true), partial: boardPartial === true,
    });
  }
  // Keep going, as the deck's keep_going answers it: epic item -> { since, log }.
  const keepGoing = {};

  // A card's field set as board.js sets it: shown at once, put back where it is refused, one notice with Undo at the end.
  async function setField(row, field, option, undo) {
    const at = `${field} ${row.item}`, id = `${field}_id`, key = project.key, name = nameOf(field, option);
    const move = field === "status", card = move ? `#${row.number}` : `#${row.number}'s ${field}`;
    const burst = moving.get(at) || { count: 0, back: row[id] || null };
    burst.count++;
    moving.set(at, burst);
    pending.set(at, option);
    if (field === "area") areaSet.add(row.item);
    postBoard();
    await new Promise((r) => setTimeout(r, Number(params.get("wait")) || 250));
    if (--burst.count === 0) {
      pending.delete(at);
      moving.delete(at);
    }
    const error = params.get(move ? "move" : field) === "fail" ? "GitHub refused the change" : "";
    if (!error) Object.assign(row, { [id]: option, [field]: name });
    postBoard();
    if (move) toView({ command: "moved", item: row.item, ...(error && { number: row.number, error }) });
    if (error) return notice(`${card} ${move ? "did not move" : "was not set"}: ${error}`);
    if (undo || burst.count || burst.back === option) return undefined;
    const offered = () => (move && project.key === key && !moving.has(at) ? model.movedRun(row.item, option, known()) : null);
    const run = offered(), buttons = ["Undo", ...(run ? [model.RUN_LABELS[run.kind]] : [])];
    const choice = await notice(move ? model.boardMoved(card, name || "No status") : `Set ${card} to ${name || "none"}`, buttons);
    if (run && choice === buttons[1]) {
      return offered() ? boardHost({ command: "run", item: row.item, kind: run.kind }, true) : notice(`${card} was not started: the board no longer offers that run. No task was queued.`);
    }
    if (choice !== "Undo") return undefined;
    if (project.key !== key) return notice(`${card} was not put back: this tab shows another board now. Open ${key} to change it.`);
    if (moving.has(at) || (row[id] || null) !== option) return notice(`${card} was not put back: it has changed since. It stays as the board shows it.`);
    return setField(row, field, burst.back, true);
  }

  // The board not shown: its cards and its area field. Operations has a card of its own and no such field.
  let shelved = { rows: [{ ...rows[0], item: "PVTI_ops", number: 1, title: "Renew the certificates", sub: { total: 0, completed: 0 }, area: null, area_id: null }], area: null };
  function pickBoard({ key, id }) {
    if (key !== project.key) {
      const other = shelved;
      shelved = { rows, area: fields.area };
      rows = other.rows;
      fields.area = other.area;
      Object.assign(project, { key, title: boardsAnswer.boards.find((b) => b.key === key).title });
      areaSet.clear();
    }
    toView({ command: "filter", key, id, filter });
    postBoard();
  }

  // What a message is checked against, and a move's notice.
  const known = () => ({ rows: model.workedRows(rows, badges()), shown: shownRows(badges()), doneStatus, fields, boards: boardsAnswer, key: project.key, repos: model.createRepos(project, state.projects), hidden: boardHidden, filter,
                         viewer: harness.viewer || "you", queued: queuedStatus });

  // `waits`: the question before a run waits for your choice.
  async function boardHost(raw, waits = false) {
    await saved;
    const message = model.boardMessage(raw, known());
    if (!message) {
      harness.refused = (harness.refused || 0) + 1;
      return;
    }
    if (message.row) message.row = rows.find((r) => r.item === message.row.item); // the harness's own, which a move changes
    switch (message.command) {
      case "ready": case "filter":
        filter = message.filter;
        areaSet.clear();
        return postBoard();
      case "refresh":
        return postBoard();
      case "detail":
        return toView({ command: "detail", row: { ...message.row, kind: model.cardKind(message.row) } });
      case "move":
        return setField(message.row, "status", message.statusId);
      case "priority": case "area":
        return setField(message.row, message.command, message.option);
      case "pick":
        return pickBoard(message);
      case "run": {
        const label = `${model.RUN_LABELS[message.kind]} #${message.row.number}`;
        const answer = await notice(model.boardRunConfirm(message.row, message.kind, undefined, [{ project: "app", path: "/tmp/app", repo: "acme/app" }]), [label], true, waits);
        if (answer === label) notice(`Queued deck task #45 ${message.row.title}`, ["Open"]);
        return undefined;
      }
      case "runReady": {
        const label = `Start ${message.tickets.length}`;
        if (await notice(model.boardReadyConfirm(message.row, message.tickets, "", message.beyond), [label], true) !== label) return undefined;
        message.tickets.forEach((t, n) => Object.assign(rows.find((r) => r.item === t.item), { task: { id: 50 + n, state: "queued" } }));
        postBoard();
        return notice(model.boardReadySummary({ started: message.tickets.map((t) => ({ issue: t.number })), skipped: [] }).text);
      }
      case "keepGoing": {
        if (message.on && await notice(model.keepGoingConfirm(message.row, 3, "", model.epicRun(message.row, known())), ["Keep going"], true) !== "Keep going") return undefined;
        if (message.on) keepGoing[message.row.item] = { since: NOW, log: [{ at: NOW - 30, text: "Started #29 as task #50" }] };
        else delete keepGoing[message.row.item];
        postBoard();
        return notice(`Keep going is ${message.on ? "on" : "off"} for #${message.row.number}.`);
      }
      case "spec":
        return notice(`Queued deck task #46 Spec: phase ${message.phase}`, ["Open"]);
      case "create": {
        if (!message.body) return toView({ command: "created", errors: message.errors });
        const { area, start } = message.body;
        const names = { status: nameOf("status", message.body.status) || "No status", board: project.title, area: area ? nameOf("area", area) : null };
        const places = start ? [{ project: "app", path: "/tmp/app", repo: "acme/app" }] : [];
        const answer = await notice(`Create an issue in ${message.body.repo}?\n\n${model.boardCreateConfirm(message.body, names, places)}`, ["Create issue"], true);
        if (answer !== "Create issue") return toView({ command: "created", cancelled: true });
        const status = Object.keys(S).find((k) => S[k] === message.body.status) || "backlog";
        const parent = rows.find((r) => r.item === message.body.parent);
        const option = fields.priority.options.find((o) => o.id === message.body.priority);
        rows.push(card(130 + itemNo, message.body.title, status, { labels: [model.KIND_LABELS[message.body.kind] || "kind:research"],
                                                                     parent: parent ? { number: parent.number, title: parent.title } : null,
                                                                     priority: option ? option.name : null, body: message.body.body, ago: 5 }));
        const failed = area && params.get("area") === "fail";
        Object.assign(rows.at(-1), { area: failed ? null : nameOf("area", area), area_id: failed ? null : area });
        postBoard();
        toView({ command: "created", ok: true });
        return notice(`Created ${message.body.repo}#${130 + itemNo - 1}${failed ? ". Its area was not set: GitHub refused the change" : ""}`, ["Open on GitHub"]);
      }
      default:
        return notice(`Runs ${message.command}`);
    }
  }

  // --- The task page and the form

  // The states of the task page that no task in the sidebar is in.
  const session = { attachable: true, session_id: "5292589e" };
  const pageTasks = {
    held: { ...tasks[1], ...session, state: "held", status: "Held: Claude Code is signed out", tone: "warn", actions: ["retry", "reject"] },
    answered: { ...tasks[1], ...session, state: "answered", status: "Answered", last: "The limiter already exists, so I changed nothing.", actions: ["close", "reject"] },
    merged: { ...tasks[2], state: "merged", status: "Merged", tone: "neutral", actions: [] },
    gone: { ...tasks[0], attachable: false, actions: ["reject"] },
    research: { ...tasks[2], kind_label: "Research", proposals: { round: 2, problem: "", items: [
      { title: "Keep each key's bucket in Redis", why: "Each server counts on its own, so a key gets its limit once per server.",
        change: "Move the token bucket to Redis, with a script that takes a token in one step.\n\nFall back to the bucket in memory while Redis is away.",
        acceptance: ["Two servers share one limit.", "A request is still answered while Redis is away."],
        files: ["src/limits.ts", "src/redis/a-module-with-a-long-name-that-has-to-wrap-on-a-narrow-page/token-bucket-script.lua"],
        size: "M", needs_owner: false, security_review: false, blocked_by: [], ticked: true },
      { title: "<img src=x onerror=alert(1)> Show the limit's use in the **dashboard**", why: "<script>alert(1)</script> stays text, and [so does a link](https://example.com).",
        change: "A chart per key.", acceptance: ["The chart shows the last hour."], files: [], size: "S", needs_owner: true, security_review: true,
        blocked_by: ["Keep each key's bucket in Redis", 42], ticked: false }] } },
    nolist: { ...tasks[2], kind_label: "Research", proposals: { round: 1, problem: "the session left no DECK_PROPOSALS.json", items: [] } },
  };
  const named = params.get("task") || "";
  const picked = (Object.hasOwn(pageTasks, named) && pageTasks[named]) || tasks.find((t) => String(t.id) === named) || tasks[variant === "preview" ? 0 : 1];
  const detail = {
    ...picked, session_id: picked.session_id || "77aa11bb", prompt: "Add rate limiting to the public API (issue #18).\n\nLimit each key to 100 requests a minute; answer 429 with Retry-After.",
    report: "# Rate limiting\n\nAdded a token bucket per API key in src/limits.ts, with a 429 and Retry-After when it is empty.\n\n<img src=x onerror=alert(1)> stays text.",
    review: { verdict: "APPROVE", round: 2, summary: "The limiter is correct; one note on the header." },
    agents: { worker: "Claude", reviewer: "Copilot", reviewed_by: "Copilot" }, findings_by: "Copilot",
    findings: [{ severity: "warning", file: "src/limits.ts", line: 41, claim: "Retry-After is sent in milliseconds", why_it_matters: "Clients read it as seconds and wait 1000x too long.", fix: "Divide by 1000 and round up." },
               { severity: "note", file: "/elsewhere/x.ts", line: 3, claim: "A file outside the worktree", why_it_matters: "Shown as text, not a link.", fix: null }],
    tests: { passed: true, round: 2, seconds: 14, command: "npm test", code: 0, output: "> app@1.0.0 test\n> node --test\n\n✔ limits (12ms)\nℹ pass 48\nℹ fail 0" },
    answers: [{ at: NOW - 7200, text: "Use the per-key limit, not per-IP." }], tickets: [],
    notes: ["Lines against the base after round 1: +62/\u22123 src · +91/\u22120 tests · +0/\u22120 test data · +4/\u22121 other",
      "Lines against the base after round 2: +48/\u22123 src · +91/\u22120 tests · +0/\u22120 test data · +4/\u22121 other",
      "Unblocked: #42, #48", "<b>A note</b> stays text", "Revision, round 2, Claude: requested sonnet at medium effort; observed claude-sonnet-5-5 at medium effort",
      "Recheck, round 2, Codex: requested gpt-6.2-sol at low effort; observed unknown",
      "Recorded tokens, from the worker transcripts available, helpers included: claude-opus-5-5 1.2M in (1.1M cached), 42k out; claude-sonnet-5-5 310k in (280k cached), 9k out; claude-opus-5-4 80k in (60k cached), 3k out"], tickets_task: 52,
    get run_notes() { return this.notes.filter((note) => /^(Lines against|Recorded tokens)|: requested /.test(note)); },
    attempts: [
      {"title": "Review, round 3", "at": 1796727000, "facts": [["Skipped", "a Resolve or Fix checks round is not reviewed"]]},
      {"title": "Check fix, round 3, Claude", "at": 1796726000, "facts": [["Requested", "opus at high effort"], ["Source", "model from models.dev, effort from worker.effort"], ["Observed", "unknown"], ["Profile", "Critical"], ["Escalation", "automatic, from sonnet at medium effort to opus at high effort; two failed test runs; usage 1.2M tokens"]]},
      {"title": "Recheck, round 2, Codex", "at": 1796723400, "facts": [["Requested", "gpt-6.2-sol at low effort"], ["Source", "model from reviewer.model, effort from reviewer.recheck_effort"], ["Observed", "unknown"]]},
      {"title": "Revision, round 2, Claude", "at": 1796721600, "facts": [["Requested", "sonnet at medium effort"], ["Source", "model from models.revise, effort from efforts.revise"], ["Observed", "claude-sonnet-5-5 at medium effort"]]},
      {"title": "Review, round 1, Codex", "at": 1796719800, "facts": [["Requested", "gpt-6.2-sol at high effort"], ["Source", "model from reviewer.model, effort from reviewer.effort"], ["Observed", "unknown"]]},
      {"title": "Development, round 1, Claude", "at": 1796718000, "facts": [["Requested", "opus at high effort"], ["Source", "model from models.dev, effort from worker.effort"], ["Observed", "claude-opus-5-5 at high effort"], ["Helpers", "Explore (3 sessions): claude-opus-5-4 at high effort"]]}],
    pulls: ["https://github.com/acme/app/pull/87", "javascript:alert(1)"],
  };
  const changes = { base: "4f2c9a1e7b3d55aa", files: [{ status: "M", path: "src/limits.ts", old_path: null, added: 48, removed: 3 },
    { status: "A", path: "src/limits.test.ts", old_path: null, added: 91, removed: 0 }, { status: "R", path: "docs/api/limits.md", old_path: "docs/limits.md", added: 4, removed: 1 },
    { status: "D", path: "src/old-throttle.ts", old_path: null, added: 0, removed: 37 }, { status: "M", path: "assets/logo.png", old_path: null, added: null, removed: null }] };

  // ?data=zz-<name>.json beside this page: a GET /api/task/<n> answer saved from a deck, shown instead of
  // the made-up task. It holds the task's prompt, report and answers: .gitignore keeps zz-*.json out of git.
  const savedTask = view === "task" && /^zz-[\w.-]+\.json$/.test(params.get("data") || "")
    ? fetch(params.get("data")).then((r) => r.json()).then((answer) => { for (const key of Object.keys(detail)) delete detail[key]; Object.assign(detail, answer); })
    : Promise.resolve();

  async function taskHost(raw) {
    await savedTask;
    const message = model.pageMessage(raw, { ...detail, changes: changes.files });
    if (!message) return;
    if (message.command === "ready" || message.command === "refresh") toView({ command: "render", page: model.taskPage(detail) });
    else if (message.command === "changes") toView({ command: "changes", request: message.request, answer: changes, items: changes.files.map((c) => ({ path: c.path, old_path: c.old_path, ...model.changeItem(c) })) });
    else if (message.command === "proposal") {
      detail.proposals.items[message.index].ticked = message.ticked;
      toView({ command: "render", page: model.taskPage(detail) });
    }
    else if (message.command === "log") toView({ command: "log", session: detail.session_id, text: "● Reading src/limits.ts\n● Writing the token bucket\n✔ Tests pass", cut: 0 });
    else notice(`Runs ${message.command}${message.action ? ` ${message.action}` : ""}`);
  }

  function formHost(raw) {
    const message = model.formMessage(raw);
    if (!message) return;
    if (message.command === "ready") toView({ command: "init", projects: state.projects.map((p) => ({ name: p.name, kinds: model.kindChoices(p), place: model.projectPlace(p) })), prefill: {}, sending: false });
    else if (message.command === "submit") {
      const { errors } = model.taskForm(message.form, state.projects);
      if (Object.keys(errors).length) toView({ command: "invalid", errors });
      else notice("Queued deck task #47", ["Open"]);
    } else notice("Closes the form");
  }

  // --- The Settings tab: a made-up `deck config get` answer, changed in memory the way `deck config set`
  // would change config.toml. Only whole-number ranges are checked here; the deck checks everything.

  let held = null;
  const settingsErrors = {};
  let restartKeys = variant === "restart" ? ["port"] : [];
  const heldRead = view === "settings" ? fetch("../fixtures/settings.json").then((r) => r.json()).then((data) => {
    held = variant === "empty" ? { ...data, values: { deck: {}, projects: {}, board_status: { "": {} } }, boards: [], exists: false } : data;
    if (variant === "restart") {
      held.values.deck.port = 8781;
      settingsErrors["deck::stage_minutes"] = "stage_minutes is a whole number from 1 to 1440";
    }
  }) : null;

  function postSettings() {
    toView({ command: "render", problem: "", view: model.settingsView(held, { restart: restartKeys, errors: settingsErrors, running: variant !== "stopped" }) });
  }

  async function settingsHost(raw) {
    await heldRead;
    const message = model.settingsMessage(raw, held);
    if (!message) return;
    const { command } = message;
    if (command === "ready" || command === "refresh") return postSettings();
    if (command === "set") {
      const { scope, key, value, project, board } = message.change;
      const item = held.schema.find((s) => s.scope === scope && s.key === key);
      const id = model.settingId(scope, project || board || "", key);
      if (key === "port" && !(await notice(`Change the deck's port to ${value}?`, ["Change port"], true))) return postSettings();
      if (item.type === "int" && value !== null && !(Number.isInteger(value) && value >= item.min && value <= item.max)) {
        settingsErrors[id] = `${key} is a whole number from ${item.min} to ${item.max}`;
        return postSettings();
      }
      delete settingsErrors[id];
      const table = scope === "deck" ? held.values.deck : scope === "project" ? held.values.projects[project]
        : ((held.values[scope] ||= {})[board || ""] ||= {});
      if (value === null) delete table[key];
      else table[key] = value;
      if (item.apply === "restart") restartKeys = [key];
      return postSettings();
    }
    if (command === "removeProject") {
      if (await notice(`Remove the project ${message.project} from the deck?`, ["Remove"], true)) delete held.values.projects[message.project];
      return postSettings();
    }
    if (command === "restart") restartKeys = [];
    notice({ browse: "Opens a folder picker", addProject: "Runs Add workspace folder as project", openExtensionSettings: "Opens VS Code settings: @ext:finkyagents.finkydeck",
             restart: "Restarts the deck" }[command] || command);
    if (command === "restart") postSettings();
  }

  const HOSTS = { sidebar: sidebarHost, board: boardHost, task: taskHost, form: formHost, settings: settingsHost };
  let kept = JSON.parse(params.get("state") || "null");
  window.acquireVsCodeApi = () => ({
    postMessage(message) {
      harness.sent.push(JSON.parse(JSON.stringify(message)));
      HOSTS[view](message);
    },
    getState: () => kept,
    setState: (next) => { kept = next; },
  });
  harness.state = () => kept;
  // A task changed on the deck, as a later read of /api/state brings it to the board or the sidebar.
  harness.setTask = (id, change) => { Object.assign(state.tasks.find((t) => t.id === id), change); (view === "sidebar" ? postSidebar : postBoard)(); };
})();
