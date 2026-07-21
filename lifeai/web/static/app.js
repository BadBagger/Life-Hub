const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// ---- navigation ----------------------------------------------------------

$$(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => {
    $$(".nav-item").forEach((b) => b.classList.remove("active"));
    $$(".view").forEach((v) => v.classList.remove("active"));
    btn.classList.add("active");
    $(`#view-${btn.dataset.view}`).classList.add("active");
    if (btn.dataset.view !== "chat") refreshDashboard();
  });
});

// ---- chat -----------------------------------------------------------------

const chatLog = $("#chatLog");
const chatForm = $("#chatForm");
const chatInput = $("#chatInput");
const chatSend = $("#chatSend");

function addMessage(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  chatLog.appendChild(div);
  chatLog.scrollTop = chatLog.scrollHeight;
  return div;
}

async function loadHistory() {
  try {
    const res = await fetch("/api/chat/history");
    const data = await res.json();
    chatLog.innerHTML = "";
    for (const m of data.messages) {
      if (m.role === "user" || m.role === "assistant") addMessage(m.role, m.content || "");
    }
    setBackend(data.backend);
  } catch (e) {
    addMessage("error", "Could not load chat history: " + e);
  }
}

function setBackend(backend) {
  const el = $("#backendLabel");
  el.textContent = backend && backend !== "internal" ? `→ ${backend}` : "";
}

chatInput.addEventListener("input", () => {
  chatInput.style.height = "auto";
  chatInput.style.height = Math.min(chatInput.scrollHeight, 140) + "px";
});

chatInput.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    chatForm.requestSubmit();
  }
});

chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = chatInput.value.trim();
  if (!text) return;

  addMessage("user", text);
  chatInput.value = "";
  chatInput.style.height = "auto";
  chatSend.disabled = true;

  const thinking = addMessage("system-note", "…");

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });
    thinking.remove();

    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      addMessage("error", err.detail || `Error ${res.status}`);
      return;
    }

    const data = await res.json();
    setBackend(data.backend);

    if (data.reply) {
      addMessage("assistant", data.reply);
    }
    for (const line of data.lines || []) {
      addMessage("assistant", line);
    }
    $("#providerLabel").textContent = data.provider_label || "";
  } catch (err) {
    thinking.remove();
    addMessage("error", "Request failed: " + err);
  } finally {
    chatSend.disabled = false;
    chatInput.focus();
  }
});

// ---- dashboard --------------------------------------------------------------

function fmtDate(iso) {
  if (!iso) return "";
  return iso.slice(0, 10);
}

function renderList(el, items, renderer) {
  el.innerHTML = "";
  el.classList.toggle("empty", items.length === 0);
  for (const item of items) el.appendChild(renderer(item));
}

function li(children) {
  const el = document.createElement("li");
  if (typeof children === "string") el.textContent = children;
  else el.append(...children);
  return el;
}

function span(text, cls) {
  const el = document.createElement("span");
  if (cls) el.className = cls;
  el.textContent = text;
  return el;
}

function actionButton(label, onClick) {
  const btn = document.createElement("button");
  btn.textContent = label;
  btn.addEventListener("click", onClick);
  return btn;
}

async function refreshDashboard() {
  const res = await fetch("/api/dashboard");
  const data = await res.json();

  $("#providerLabel").textContent = data.provider_label || data.provider_error || "no provider";

  renderList($("#fridgeList"), data.fridge, (item) =>
    li([
      span(`${item.name}${item.quantity ? " (" + item.quantity + (item.unit ? " " + item.unit : "") + ")" : ""}`),
      span(item.expires_on ? "expires " + fmtDate(item.expires_on) : "", "item-meta"),
      actionButton("Consume", () => consumeFridge(item.id)),
    ])
  );

  renderList($("#cleanList"), data.cleaning, (item) =>
    li([
      span(`${item.name}${item.area ? " — " + item.area : ""}`),
      span("due " + fmtDate(item.next_due_at), "item-meta"),
      actionButton("Done", () => doneClean(item.id)),
    ])
  );

  renderList($("#workList"), data.work.filter((w) => w.status === "open"), (item) =>
    li([
      span(item.title),
      span(item.due_at ? "due " + fmtDate(item.due_at) : "", "item-meta"),
      actionButton("Done", () => doneWork(item.id)),
    ])
  );

  renderList($("#briefExpiring"), data.briefing.expiring_soon, (item) =>
    li([span(item.name), span(fmtDate(item.expires_on), "item-meta")])
  );
  renderList($("#briefCleaning"), data.briefing.cleaning_overdue, (item) =>
    li([span(item.name), span("due " + fmtDate(item.next_due_at), "item-meta")])
  );
  renderList($("#briefWork"), data.briefing.work_due_soon, (item) =>
    li([span(item.title), span(item.due_at ? fmtDate(item.due_at) : "", "item-meta")])
  );
}

async function consumeFridge(id) {
  await fetch(`/api/fridge/${id}/consume`, { method: "POST" });
  refreshDashboard();
}
async function doneClean(id) {
  await fetch(`/api/clean/${id}/done`, { method: "POST" });
  refreshDashboard();
}
async function doneWork(id) {
  await fetch(`/api/work/${id}/done`, { method: "POST" });
  refreshDashboard();
}

$("#fridgeForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  await fetch("/api/fridge", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: f.get("name"),
      quantity: parseFloat(f.get("quantity")) || 1,
      unit: f.get("unit") || "",
      expires_on: f.get("expires_on") || null,
    }),
  });
  e.target.reset();
  refreshDashboard();
});

$("#cleanForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  await fetch("/api/clean", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      name: f.get("name"),
      area: f.get("area") || "",
      frequency_days: parseInt(f.get("frequency_days"), 10),
    }),
  });
  e.target.reset();
  refreshDashboard();
});

$("#workForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  await fetch("/api/work", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: f.get("title"),
      due_at: f.get("due_at") || null,
    }),
  });
  e.target.reset();
  refreshDashboard();
});

// ---- boot -------------------------------------------------------------------

loadHistory();
refreshDashboard();
chatInput.focus();
