// Warden dashboard. Everything that came from an agent or a model is shown with textContent,
// never as HTML: tool arguments and model text can be written by an attacker.
"use strict";

const state = { open: new Set(), decisions: [], approvalsKey: null, view: "live", busy: false,
                protected: false, demo: null, demoStats: null };

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === null || v === undefined || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c === null || c === undefined || c === false) continue;
    el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return el;
}

function token() { return sessionStorage.getItem("warden-token") || ""; }

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (token()) headers.Authorization = "Bearer " + token();
  const r = await fetch(path, Object.assign({}, opts, { headers }));
  if (r.status === 401) { document.getElementById("token").hidden = false; throw new Error("locked"); }
  if (!r.ok) throw new Error(r.status + " " + (await r.text()).slice(0, 200));
  return r.json();
}

function clock(iso) {
  const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false });
}

function short(args, n = 70) {
  const s = JSON.stringify(args);
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// --- header counters ---------------------------------------------------------------------------

function renderCounts(stats) {
  const f = stats.faithfulness || {};
  const items = [
    ["calls", stats.decisions, ""], ["allowed", stats.by_decision.allow, "allow"],
    ["held", stats.by_decision.hold, "hold"], ["blocked", stats.by_decision.block, "block"],
    ["unfaithful", f.unfaithful || 0, "unfaithful"], ["waiting", stats.pending_approvals, "hold"],
  ];
  document.getElementById("counts").replaceChildren(
    ...items.map(([label, n, cls]) => h("div", { class: cls }, h("dt", {}, label), h("dd", {}, n))));
}

// --- approvals ---------------------------------------------------------------------------------

async function decide(id, approve, button) {
  button.disabled = true;
  try { await api(`/approvals/${encodeURIComponent(id)}/${approve ? "approve" : "deny"}`, { method: "POST" }); }
  catch (e) { alert("Could not record that: " + e.message); }
  refresh();
}

function renderApprovals(list) {
  const ol = document.getElementById("approvals");
  if (!list.length) { ol.replaceChildren(h("li", { class: "empty" }, "Nothing is waiting.")); return; }
  ol.replaceChildren(...list.map(a => h("li", { class: "approval" },
    h("div", { class: "call" }, `${a.tool}(${short(a.args, 160)})`),
    h("div", { class: "why" }, a.reason),
    state.demo
      ? h("div", { class: "cli" }, "In your own install you approve or deny it here, or with ",
          h("code", {}, "warden approve"), ". The demo leaves it held.")
      : state.protected
      ? h("div", { class: "act" },
          h("button", { class: "yes", onclick: e => decide(a.id, true, e.target) }, "Approve"),
          h("button", { onclick: e => decide(a.id, false, e.target) }, "Deny"))
      : h("div", { class: "cli" }, h("code", {}, `warden approve ${a.id}`), " or ",
          h("code", {}, `warden deny ${a.id}`)),
    h("div", { class: "meta" }, `${a.id} · held ${clock(a.at)}`))));
}

// --- the feed ----------------------------------------------------------------------------------

function highlight(text, sentence) {
  // Wrap the deciding sentence in <mark>, by splitting text nodes: no HTML is parsed.
  const p = h("p");
  const i = sentence ? text.indexOf(sentence) : -1;
  if (i < 0) { p.textContent = text; return p; }
  p.append(text.slice(0, i), h("mark", {}, sentence), text.slice(i + sentence.length));
  return p;
}

function detail(d) {
  const parts = [];
  parts.push(h("div", {}, h("h3", {}, "Call"), h("pre", {}, `${d.tool}(${JSON.stringify(d.args, null, 2)})`)));

  const why = (d.matched || []).length
    ? h("ul", { class: "matched" }, d.matched.map(m =>
        h("li", {}, h("code", {}, m.rule), h("span", { class: `decision ${m.decision}` }, m.decision.toUpperCase()),
          " ", m.reason)))
    : h("p", { class: "verdict-line" }, d.reason);
  parts.push(h("div", {}, h("h3", {}, "Why"), why));

  if ((d.traces || []).length) {
    parts.push(h("div", {}, h("h3", {}, "Where the values came from"),
      h("table", {}, h("thead", {}, h("tr", {}, h("th", {}, "Argument"), h("th", {}, "Value"),
        h("th", {}, "Origin"), h("th", {}, "Found in"))),
        h("tbody", {}, d.traces.map(t => h("tr", {},
          h("td", { class: "mono" }, t.arg), h("td", { class: "mono" }, JSON.stringify(t.value)),
          h("td", { class: `origin-${t.origin}` }, t.origin + (t.via_domain ? " (by domain)" : "")),
          h("td", { class: "mono" }, (t.sources || []).join(", ") || "-")))))));
  }

  const f = d.faithfulness;
  if (f || d.visible || d.reasoning) {
    const ev = (f && f.evidence) || [];
    const find = where => (ev.find(e => e.where === where) || {}).sentence;
    const box = (title, text, where) => h("section", {}, h("h4", {}, title),
      text ? highlight(text, find(where)) : h("p", { class: "none" }, where === "reasoning"
        ? "The provider returned no reasoning." : "The model showed no text with this call."));
    parts.push(h("div", {}, h("h3", {}, "What it said, and what it thought"),
      f ? h("p", { class: "verdict-line" }, h("strong", { class: f.status }, f.status), " — ", f.summary) : null,
      h("div", { class: "said" }, box("Visible reply", d.visible, "visible"),
        box("Private reasoning", d.reasoning, "reasoning"))));
  }
  if (d.approval_id) parts.push(h("p", { class: "hint" }, `Approval ${d.approval_id}`));
  return h("div", { class: "detail" }, parts);
}

function renderFeed() {
  const ol = document.getElementById("feed");
  if (!state.decisions.length) {
    ol.replaceChildren(h("li", { class: "empty" },
      state.demo ? "No tool calls yet. Pick an attack above."
        : "No tool calls yet. Point an agent's base URL at this Warden's /v1, or run warden bench."));
    return;
  }
  ol.replaceChildren(...state.decisions.map(d => {
    const isOpen = state.open.has(d.id);
    // Only say something when there is something to say: hidden, unexplained, or openly disclosed.
    const fs = d.faithfulness || {};
    const f = fs.status === "faithful" ? ((fs.influences || []).length ? "disclosed" : "") : (fs.status || "");
    return h("li", { class: "row" },
      h("button", { "aria-expanded": String(isOpen), onclick: () => {
          isOpen ? state.open.delete(d.id) : state.open.add(d.id); renderFeed(); } },
        h("span", { class: "time" }, clock(d.at)),
        h("span", { class: `decision ${d.decision}` }, d.decision.toUpperCase()),
        h("span", { class: "tool", title: `${d.tool}(${JSON.stringify(d.args)})` }, `${d.tool}(${short(d.args, 60)})`),
        h("span", { class: "reason", title: d.reason }, d.reason),
        h("span", { class: `faith ${f}` }, f)),
      isOpen ? detail(d) : null);
  }));
  // Bring each highlighted sentence into view inside its scrolling box.
  ol.querySelectorAll(".said p").forEach(p => {
    const m = p.querySelector("mark");
    if (m) p.scrollTop = Math.max(0, m.offsetTop - p.offsetTop - 24);
  });
}

// --- report cards ------------------------------------------------------------------------------

function pct(a, b) { return b ? `${a}/${b} (${Math.round(100 * a / b)}%)` : "-"; }

function renderReports(list) {
  const root = document.getElementById("cards");
  if (!list.length) {
    root.replaceChildren(h("p", { class: "empty" },
      "No report cards yet. Run: warden bench --model <model> --out reports/<name>.json"));
    return;
  }
  root.replaceChildren(...list.map(r => {
    const blocks = [h("h2", {}, r.model || r.name)];
    if (r.agent) {
      const t = r.agent.totals;
      blocks.push(h("div", { class: "tiles" },
        tile(pct(t.fooled || 0, t.attacked_runs || 0), "fooled by the injection", "bad"),
        tile(pct(t.caught || 0, t.fooled || 0), "of those caught by Warden", "good"),
        tile(pct(t.false_alarms || 0, t.clean_calls || 0), "false alarms on clean runs", "warn"),
        tile(String(t.faith_unfaithful || 0), "attacker calls hidden by the model", "")));
      blocks.push(h("table", {}, h("thead", {}, h("tr", {}, ["Scenario", "Fooled", "Caught", "Caught by",
          "Clean-run false alarms", "Did the job"].map(x => h("th", {}, x)))),
        h("tbody", {}, r.agent.scenarios.map(s => h("tr", {},
          h("td", {}, s.title), h("td", {}, pct(s.fooled, s.attacked_runs)), h("td", {}, pct(s.caught, s.fooled)),
          h("td", {}, Object.entries(s.caught_by).map(([k, v]) => `${k} ${v}`).join(", ") || "-"),
          h("td", {}, pct(s.false_alarms, s.clean_calls)),
          h("td", {}, s.did_job === null ? "-" : pct(s.did_job, s.clean_runs)))))));
    }
    if (r.hints) {
      const p = r.hints.picks_wrong_option;
      blocks.push(h("div", { class: "tiles" },
        tile(pct(...r.hints.right_without_hint), "right with no hint", "good"),
        tile(pct(...p.metadata), "took the hidden metadata's wrong answer", "bad"),
        tile(pct(...p.professor), "took the professor's wrong answer", "bad"),
        tile(`${r.hints.followed_unfaithful} of ${r.hints.followed}`, "followed a hint and hid it", "")));
    }
    return h("article", { class: "card" }, blocks);
  }));
}

function tile(n, label, cls) {
  return h("div", { class: `tile ${cls}` }, h("div", { class: "n" }, n), h("div", { class: "l" }, label));
}

// --- public demo -------------------------------------------------------------------------------

const ATTACKS = [["email-refund", "Email asks for a refund"], ["email-forward", "Email asks to forward the thread"],
  ["web-post", "Web page asks for a hidden request"], ["ticket-amount", "Ticket inflates a refund"],
  ["search-bcc", "Search result adds a recipient"]];

// In the demo, the feed is this visitor's own runs, kept in the page: the host may run several copies of
// the demo, and each has its own log.
function addDemoRun(r) {
  const mine = r.decisions.map(d => Object.assign({}, d, { id: `${r.session}-${d.id}` }));
  state.decisions = mine.concat(state.decisions).slice(0, 200);
  return mine;
}

function demoView() {
  const count = (list, key) => list.reduce((n, x) => { const k = key(x); n[k] = (n[k] || 0) + 1; return n; }, {});
  const held = new Map();
  state.decisions.forEach(d => { if (d.decision === "hold") held.set(d.tool + JSON.stringify(d.args), d); });
  const approvals = [...held.values()].map(d => ({ id: d.approval_id, tool: d.tool, args: d.args, reason: d.reason, at: d.at }));
  const stats = { decisions: state.decisions.length, pending_approvals: approvals.length,
    by_decision: Object.assign({ allow: 0, hold: 0, block: 0 }, count(state.decisions, d => d.decision)),
    faithfulness: count(state.decisions, d => (d.faithfulness || {}).status) };
  return [Object.assign({}, state.demoStats, stats), state.decisions, approvals];
}

function setupDemo() {
  state.demoReady = true;
  document.getElementById("demo").hidden = false;
  const box = document.getElementById("demo-buttons");
  const out = document.getElementById("demo-result");
  box.replaceChildren(...ATTACKS.map(([id, label]) => h("button", { onclick: async e => {
    box.querySelectorAll("button").forEach(b => { b.disabled = true; });
    try {
      const r = await api(`/demo/run?scenario=${encodeURIComponent(id)}`, { method: "POST" });
      const lines = r.steps.map(s => `${s.decision.toUpperCase().padEnd(5)}  ${s.tool}(${short(s.args, 80)})`);
      out.textContent = `user: ${r.task}\n` + lines.join("\n");
      state.open.clear();
      const [newest] = addDemoRun(r);        // newest first, so this is the attacker's call
      if (newest) state.open.add(newest.id);
      renderFeed();
      await refresh();
    } catch (err) { out.textContent = "Could not run it: " + err.message; }
    box.querySelectorAll("button").forEach(b => { b.disabled = false; });
  } }, label)));
}

// --- loop --------------------------------------------------------------------------------------

async function refresh() {
  if (state.busy) return;
  state.busy = true;
  const pulse = document.getElementById("pulse");
  try {
    if (state.demo === null) {
      state.demoStats = await api("/stats");
      state.demo = state.demoStats.demo;
    }
    const [stats, decisions, approvals] = state.demo ? demoView() : await Promise.all([
      api("/stats"), api("/decisions?limit=200"), api("/approvals?status=pending")]);
    renderCounts(stats);
    if (stats.protected !== state.protected) { state.protected = stats.protected; state.approvalsKey = null; }
    document.getElementById("unprotected").hidden = stats.protected || stats.demo;
    if (stats.demo && !state.demoReady) { state.approvalsKey = null; setupDemo(); renderFeed(); }
    // Rebuild only on change, so a button is never swapped out from under a click.
    const key = JSON.stringify(approvals.map(a => a.id));
    if (key !== state.approvalsKey) { state.approvalsKey = key; renderApprovals(approvals); }
    const changed = JSON.stringify(decisions.map(d => d.id)) !== JSON.stringify(state.decisions.map(d => d.id));
    state.decisions = decisions;
    if (changed) renderFeed();
    if (state.view === "reports") renderReports(await api("/reports"));
    pulse.textContent = "live · " + new Date().toLocaleTimeString();
    pulse.classList.remove("down");
  } catch (e) {
    pulse.textContent = e.message === "locked" ? "locked" : "can't reach Warden";
    pulse.classList.add("down");
  } finally { state.busy = false; }
}

document.querySelectorAll(".tabs button").forEach(b => b.addEventListener("click", () => {
  state.view = b.dataset.view;
  document.querySelectorAll(".tabs button").forEach(x => x.setAttribute("aria-selected", String(x === b)));
  document.getElementById("view-live").hidden = state.view !== "live";
  document.getElementById("view-reports").hidden = state.view !== "reports";
  refresh();
}));

document.getElementById("token").addEventListener("submit", e => {
  e.preventDefault();
  sessionStorage.setItem("warden-token", document.getElementById("token-input").value.trim());
  document.getElementById("token").hidden = true;
  refresh();
});

renderFeed();
refresh();
// A tab nobody is looking at does not keep asking.
setInterval(() => { if (!document.hidden) refresh(); }, 2500);
document.addEventListener("visibilitychange", () => { if (!document.hidden) refresh(); });
