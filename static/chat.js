const $ = (id) => document.getElementById(id);
const messagesEl = $("messages"), traceEl = $("trace"), input = $("input"), sendBtn = $("send");
let conversationId = null, busy = false, totalTools = 0, totalTokens = 0;

function escapeHtml(s) {
  return s.replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// Tiny, safe markdown: escape first, then bold / inline code / bullet lists / paragraphs.
function renderMarkdown(text) {
  const blocks = escapeHtml(text).split(/\n{2,}/);
  return blocks.map((block) => {
    const lines = block.split("\n");
    const inline = (l) => l.replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`(.+?)`/g, "<code>$1</code>");
    if (lines.every((l) => /^\s*([-*]|\d+\.)\s+/.test(l))) {
      return "<ul>" + lines.map((l) => "<li>" + inline(l.replace(/^\s*([-*]|\d+\.)\s+/, "")) + "</li>").join("") + "</ul>";
    }
    return "<p>" + lines.map(inline).join("<br>") + "</p>";
  }).join("");
}

function addMessage(role, text) {
  const el = document.createElement("div");
  el.className = "msg " + role;
  if (role === "bot") el.innerHTML = renderMarkdown(text); else el.textContent = text;
  messagesEl.appendChild(el);
  messagesEl.scrollTop = messagesEl.scrollHeight;
  return el;
}

function addStep(ev) {
  if (traceEl.querySelector(".empty")) traceEl.innerHTML = "";
  const el = document.createElement("div");
  el.className = "step pending";
  el.id = "step-" + ev.id;
  let args = ev.arguments;
  try { args = JSON.stringify(JSON.parse(ev.arguments), null, 1); } catch (_) {}
  el.innerHTML = `<div class="name">${escapeHtml(ev.name)}</div><div class="args">${escapeHtml(args)}</div>`;
  traceEl.appendChild(el);
  traceEl.scrollTop = traceEl.scrollHeight;
}

function finishStep(ev) {
  const el = document.getElementById("step-" + ev.id);
  if (!el) return;
  el.className = "step " + (ev.ok ? "ok" : "fail");
  const res = document.createElement("div");
  res.className = "res";
  res.textContent = "→ " + JSON.stringify(ev.result, null, 1);
  el.appendChild(res);
  traceEl.scrollTop = traceEl.scrollHeight;
}

function setVerified(name) {
  const pill = $("verify-pill");
  pill.textContent = name ? "Verified: " + name : "Not verified";
  pill.className = "pill " + (name ? "ok" : "warn");
}

async function startConversation() {
  const res = await fetch("/api/conversations", { method: "POST" });
  const data = await res.json();
  conversationId = data.conversation_id;
  messagesEl.innerHTML = "";
  traceEl.innerHTML = '<div class="empty">Tool calls appear here as the agent works.</div>';
  totalTools = totalTokens = 0;
  $("s-tools").textContent = "0"; $("s-tokens").textContent = "0"; $("s-latency").textContent = "–";
  $("rating").hidden = true;
  $("suggestions").hidden = false;
  setVerified(null);
  addMessage("bot", data.greeting);
}

async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  busy = true; sendBtn.disabled = true;
  $("suggestions").hidden = true;
  addMessage("user", text);
  input.value = "";
  const typing = document.createElement("div");
  typing.className = "typing"; typing.textContent = "Nova is working…";
  messagesEl.appendChild(typing);

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ conversation_id: conversationId, message: text }),
    });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      if (res.status === 404) { await startConversation(); }
      throw new Error(err.detail || "Request failed (" + res.status + ")");
    }
    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      const parts = buffer.split("\n\n");
      buffer = parts.pop();
      for (const part of parts) {
        if (!part.startsWith("data: ")) continue;
        handleEvent(JSON.parse(part.slice(6)));
      }
    }
  } catch (e) {
    addMessage("err", e.message);
  } finally {
    typing.remove();
    busy = false; sendBtn.disabled = false;
    input.focus();
  }
}

function handleEvent(ev) {
  if (ev.type === "tool_call") addStep(ev);
  else if (ev.type === "tool_result") finishStep(ev);
  else if (ev.type === "message") { addMessage("bot", ev.content); $("rating").hidden = false; }
  else if (ev.type === "error") addMessage("err", ev.message);
  else if (ev.type === "done") {
    totalTools += ev.tool_calls; totalTokens += ev.tokens;
    $("s-tools").textContent = totalTools;
    $("s-tokens").textContent = totalTokens.toLocaleString();
    $("s-latency").textContent = (ev.latency_ms / 1000).toFixed(1) + "s";
    setVerified(ev.verified ? ev.customer : null);
  }
}

$("composer").addEventListener("submit", (e) => { e.preventDefault(); send(input.value); });
input.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); send(input.value); }
});
$("suggestions").addEventListener("click", (e) => { if (e.target.matches(".chip")) send(e.target.textContent); });
$("new-chat").addEventListener("click", startConversation);
$("rating").addEventListener("click", async (e) => {
  const r = e.target.dataset.r;
  if (!r) return;
  await fetch(`/api/conversations/${conversationId}/rating`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ rating: +r }),
  });
  $("rating").innerHTML = "Thanks for the feedback!";
});

fetch("/api/health").then((r) => r.json()).then((h) => {
  const pill = $("model-pill");
  pill.textContent = "model: " + h.model.split("/").pop();
  if (!h.llm_configured) { pill.textContent += " · no API key"; pill.className = "pill bad"; }
});
startConversation();
