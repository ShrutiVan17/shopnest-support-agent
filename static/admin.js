const $ = (id) => document.getElementById(id);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const money = (n) => "$" + Number(n || 0).toFixed(2);
const pct = (n) => (n == null ? "–" : Math.round(n * 100) + "%");
const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" }) : "");
let token = localStorage.getItem("adminToken") || "";

async function api(path, opts = {}) {
  const res = await fetch(path, { ...opts, headers: { "X-Admin-Token": token, "Content-Type": "application/json" } });
  if (res.status === 401) { showLogin("Invalid token"); throw new Error("unauthorized"); }
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || res.statusText);
  return res.json();
}

function showLogin(msg = "") {
  $("login").hidden = false; $("dash").hidden = true; $("login-err").textContent = msg;
}

function table(el, headers, rows, rowHtml) {
  el.innerHTML = "<thead><tr>" + headers.map((h) => `<th class="${h.endsWith("$") ? "num" : ""}">${h.replace("$", "")}</th>`).join("") +
    "</tr></thead><tbody>" + (rows.length ? rows.map(rowHtml).join("") :
    `<tr><td colspan="${headers.length}" class="empty">Nothing here yet.</td></tr>`) + "</tbody>";
}

const statusPill = (s) => {
  const cls = { approved: "ok", closed: "ok", open: "warn", pending_review: "warn", rejected: "bad", urgent: "bad", high: "warn" }[s] || "";
  return `<span class="pill ${cls}">${esc(s.replace("_", " "))}</span>`;
};

async function load() {
  const [m, pending, tickets, convs, audit] = await Promise.all([
    api("/api/admin/metrics"), api("/api/admin/refunds?status=pending_review"),
    api("/api/admin/tickets"), api("/api/admin/conversations"), api("/api/admin/audit"),
  ]);
  $("login").hidden = true; $("dash").hidden = false;

  const kpis = [
    ["Conversations", m.conversations],
    ["Handled without a human", pct(m.automation_rate)],
    ["Escalation rate", pct(m.escalation_rate)],
    ["Avg reply time", m.avg_latency_ms ? (m.avg_latency_ms / 1000).toFixed(1) + "s" : "–"],
    ["Avg rating", m.avg_rating ? m.avg_rating + " / 5" : "–"],
    ["Refunded", money(m.refunded_usd)],
    ["Auto-approved refunds", m.refunds_auto_approved],
    ["Open tickets", m.open_tickets],
    ["Tokens used", m.tokens_used.toLocaleString()],
  ];
  $("kpis").innerHTML = kpis.map(([k, v]) => `<div class="kpi"><div class="v">${esc(v)}</div><div class="k">${k}</div></div>`).join("");

  const usage = Object.entries(m.tool_usage);
  const max = Math.max(1, ...usage.map(([, n]) => n));
  $("tool-usage").innerHTML = usage.length ? usage.map(([name, n]) =>
    `<div class="bar"><span class="name">${esc(name)}</span><div class="track"><div class="fill" style="width:${(n / max) * 100}%"></div></div><span class="n">${n}</span></div>`
  ).join("") : '<div class="empty">No tool calls yet.</div>';

  $("pending-count").textContent = pending.length;
  table($("refunds"), ["Order", "Customer", "Reason", "Amount$", ""], pending, (r) =>
    `<tr><td>${esc(r.order_id)}</td><td>${esc(r.customer)}</td><td>${esc(r.reason)}</td><td class="num">${money(r.amount)}</td>
     <td style="white-space:nowrap"><button class="btn ok small" data-refund="${r.id}" data-approve="1">Approve</button>
     <button class="btn bad small" data-refund="${r.id}" data-approve="0">Reject</button></td></tr>`);

  table($("tickets"), ["#", "Priority", "Category", "Customer", "Summary", "Created", "Status", ""], tickets, (t) =>
    `<tr><td>${t.id}</td><td>${statusPill(t.priority)}</td><td>${esc(t.category)}</td><td>${esc(t.customer || "unverified")}</td>
     <td>${esc(t.summary)}</td><td>${when(t.created_at)}</td><td>${statusPill(t.status)}</td>
     <td>${t.status === "open" ? `<button class="btn ghost small" data-ticket="${t.id}">Close</button>` : ""}</td></tr>`);

  table($("conversations"), ["Started", "Customer", "Msgs$", "Tools$", "Rating", "Escalated"], convs, (c) =>
    `<tr class="clickable" data-conv="${esc(c.id)}"><td>${when(c.started_at)}</td><td>${esc(c.customer || "unverified")}</td>
     <td class="num">${c.turns}</td><td class="num">${c.tool_calls}</td><td>${c.rating ?? "–"}</td><td>${c.escalated ? "yes" : ""}</td></tr>`);

  table($("audit"), ["Time", "Actor", "Action", "Detail"], audit, (a) =>
    `<tr><td>${when(a.at)}</td><td>${esc(a.actor)}</td><td>${esc(a.action)}</td><td>${esc(a.detail)}</td></tr>`);

  $("updated").textContent = "Updated " + new Date().toLocaleTimeString();
}

async function showTranscript(id) {
  const msgs = await api(`/api/admin/conversations/${id}/messages`);
  $("transcript-title").textContent = "Transcript · " + id;
  $("transcript").innerHTML = msgs.map((m) => m.role === "tool"
    ? `<div class="t-tool">⚙ ${esc(m.content)}</div>`
    : `<div class="msg ${m.role === "user" ? "user" : "bot"}" style="max-width:92%">${esc(m.content)}</div>`).join("");
}

document.addEventListener("click", async (e) => {
  const t = e.target;
  try {
    if (t.dataset.refund) {
      await api(`/api/admin/refunds/${t.dataset.refund}/decision`, { method: "POST", body: JSON.stringify({ approve: t.dataset.approve === "1" }) });
      await load();
    } else if (t.dataset.ticket) {
      await api(`/api/admin/tickets/${t.dataset.ticket}/close`, { method: "POST" });
      await load();
    } else if (t.closest("[data-conv]")) {
      await showTranscript(t.closest("[data-conv]").dataset.conv);
    }
  } catch (err) { if (err.message !== "unauthorized") alert(err.message); }
});

$("login-form").addEventListener("submit", (e) => {
  e.preventDefault();
  token = $("token").value.trim();
  localStorage.setItem("adminToken", token);
  load().catch(() => {});
});
$("refresh").addEventListener("click", () => load().catch(() => {}));
$("logout").addEventListener("click", () => { localStorage.removeItem("adminToken"); token = ""; showLogin(); });

$("reset-demo").addEventListener("click", async () => {
  if (!confirm("Restore the original demo orders? All conversations, refunds and tickets will be cleared.")) return;
  await api("/api/admin/reset-demo", { method: "POST" }).catch((e) => alert(e.message));
  await load().catch(() => {});
});

fetch("/api/health").then((r) => r.json()).then((h) => {
  if (!h.demo_admin_token) return;
  $("demo-hint").hidden = false;
  $("demo-hint").innerHTML = 'Live demo: use the token <code>' + esc(h.demo_admin_token) + "</code>";
  $("token").value = h.demo_admin_token;
});

if (token) load().catch(() => {}); else showLogin();
setInterval(() => { if (token && !$("dash").hidden) load().catch(() => {}); }, 15000);
