const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// ---- PWA install support ----------------------------------------------------
// Registering a service worker is one of Chrome's PWA installability
// criteria (alongside the manifest link in index.html) -- without it,
// "Add to Home Screen" on Android gives a plain bookmark shortcut instead
// of a standalone app icon with no browser chrome.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/service-worker.js").catch(() => {
      // Non-fatal -- the app still works fine as a regular page without it.
    });
  });
}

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

const PROVIDERS = {
  internal: { label: "Life Hub", initials: "LH", image: "/static/assets/life-hub-bot.png" },
  // Codex has no distinct public mark of its own (verified against Simple
  // Icons) -- it's an OpenAI product, so it reuses the OpenAI mark, same as
  // Codex's own real-world branding does.
  codex: { label: "Codex", initials: "Cx", image: "/static/assets/openai.svg" },
  claude: { label: "Claude", initials: "Cl", image: "/static/assets/claude.svg" },
  homemind: { label: "HomeMind", initials: "Hm", image: "/static/assets/life-hub-bot.png" },
  openai: { label: "OpenAI", initials: "Ai", image: "/static/assets/openai.svg" },
  user: { label: "You", initials: "You" },
};

let currentBackend = "internal";
let currentProviderLabel = "";

function providerKeyFrom(value, fallback = "internal") {
  const text = String(value || "").toLowerCase();
  if (text.includes("codex")) return "codex";
  if (text.includes("claude")) return "claude";
  if (text.includes("homemind")) return "homemind";
  if (text.includes("openai") || text.includes("gpt")) return "openai";
  return fallback;
}

function setActiveAgent(providerKey) {
  $$(".agent-pill").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.agent === providerKey);
  });
}

function avatarFor(providerKey) {
  const provider = PROVIDERS[providerKey] || PROVIDERS.internal;
  const avatar = document.createElement("div");
  avatar.className = `avatar avatar-${providerKey}`;
  avatar.setAttribute("aria-hidden", "true");

  if (provider.image) {
    const img = document.createElement("img");
    img.src = provider.image;
    img.alt = "";
    if (provider.image.endsWith(".svg")) img.classList.add("brand-icon");
    avatar.appendChild(img);
  } else {
    avatar.textContent = provider.initials;
  }

  return avatar;
}

function addMessage(role, text, options = {}) {
  const fallbackProvider = providerKeyFrom(currentBackend, providerKeyFrom(currentProviderLabel, "internal"));
  const providerKey = role === "user" ? "user" : options.providerKey || providerKeyFrom(text, fallbackProvider);
  const provider = PROVIDERS[providerKey] || PROVIDERS.internal;

  const row = document.createElement("div");
  row.className = `msg-row ${role} provider-${providerKey}`;

  const bubble = document.createElement("div");
  bubble.className = `msg ${role}`;

  if (role !== "user" && role !== "system-note") {
    const label = document.createElement("div");
    label.className = "msg-label";
    label.textContent = provider.label;
    bubble.appendChild(label);
  }

  const body = document.createElement("div");
  body.className = "msg-body";
  body.textContent = text;
  bubble.appendChild(body);

  if (role === "user") {
    row.append(bubble, avatarFor(providerKey));
  } else if (role === "system-note") {
    row.appendChild(bubble);
  } else {
    row.append(avatarFor(providerKey), bubble);
  }

  chatLog.appendChild(row);
  chatLog.scrollTop = chatLog.scrollHeight;
  return row;
}

async function loadHistory() {
  try {
    const res = await fetch("/api/chat/history");
    const data = await res.json();
    chatLog.innerHTML = "";
    setBackend(data.backend);
    for (const m of data.messages) {
      if (m.role === "user" || m.role === "assistant") {
        addMessage(m.role, m.content || "", {
          providerKey: providerKeyFrom(data.backend, "internal"),
        });
      }
    }
  } catch (e) {
    addMessage("error", "Could not load chat history: " + e);
  }
}

function setBackend(backend) {
  currentBackend = backend || "internal";
  const providerKey = providerKeyFrom(currentBackend, providerKeyFrom(currentProviderLabel, "internal"));
  setActiveAgent(providerKey);
  const el = $("#backendLabel");
  el.textContent = backend && backend !== "internal" ? `-> ${backend}` : "";
}

function setProviderLabel(label) {
  currentProviderLabel = label || "";
  $("#providerLabel").textContent = currentProviderLabel;
  if (!currentBackend || currentBackend === "internal") {
    setActiveAgent(providerKeyFrom(currentProviderLabel, "internal"));
  }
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

function startStatusIndicator() {
  // A small always-at-the-bottom ticker showing just elapsed time, so a
  // 10-60s Claude Code/Codex call doesn't look like the app has frozen.
  // Deliberately does NOT show progress-line content itself -- each "line"
  // event from the backend is appended as its own permanent chat message
  // (see the submit handler below), since for relay-routed messages
  // (Claude Code/Codex/HomeMind) that IS the actual reply text, not just
  // bookkeeping -- it must stay in the log, not get discarded when this
  // indicator is removed.
  const row = addMessage("system-note", "Working... 0s");
  const body = row.querySelector(".msg-body") || row;
  const startedAt = Date.now();

  const render = () => {
    const elapsed = Math.round((Date.now() - startedAt) / 1000);
    body.textContent = `Working... ${elapsed}s`;
  };
  const timer = setInterval(() => {
    render();
    chatLog.scrollTop = chatLog.scrollHeight;
  }, 1000);

  return {
    pin() {
      // Re-append to move it after whatever message was just added, so it
      // stays visually pinned at the bottom of the log while lines stream in.
      chatLog.appendChild(row);
      chatLog.scrollTop = chatLog.scrollHeight;
    },
    stop() {
      clearInterval(timer);
      row.remove();
    },
  };
}

function renderChatResponse(data) {
  setBackend(data.backend);
  const replyProvider = providerKeyFrom(
    data.backend,
    providerKeyFrom(data.provider_label, "internal")
  );
  if (data.reply) {
    addMessage("assistant", data.reply, { providerKey: replyProvider });
  }
  for (const line of data.lines || []) {
    addMessage("assistant", line);
  }
  setProviderLabel(data.provider_label || "");
}

chatForm.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = chatInput.value.trim();
  if (!text) return;

  addMessage("user", text);
  chatInput.value = "";
  chatInput.style.height = "auto";
  chatSend.disabled = true;

  const status = startStatusIndicator();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text }),
    });

    if (!res.ok || !res.body) {
      status.stop();
      const err = await res.json().catch(() => ({}));
      addMessage("error", err.detail || `Error ${res.status}`);
      return;
    }

    const contentType = res.headers.get("content-type") || "";
    if (contentType.includes("application/json")) {
      const data = await res.json();
      status.stop();
      renderChatResponse(data);
      return;
    }

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let finished = false;

    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });

      // SSE frames are separated by a blank line; each frame's payload is
      // on a "data: ..." line.
      let boundary;
      while ((boundary = buffer.indexOf("\n\n")) !== -1) {
        const frame = buffer.slice(0, boundary);
        buffer = buffer.slice(boundary + 2);
        const dataLine = frame.split("\n").find((l) => l.startsWith("data: "));
        if (!dataLine) continue;

        const event = JSON.parse(dataLine.slice(6));

        if (event.type === "line") {
          // For relay-routed messages (Claude Code/Codex/HomeMind) this IS
          // the actual reply content, not just bookkeeping -- must be kept
          // as a real message, not just flashed in a transient status row.
          addMessage("assistant", event.payload);
          status.pin();
        } else if (event.type === "error") {
          status.stop();
          addMessage("error", event.payload);
          finished = true;
        } else if (event.type === "done") {
          status.stop();
          renderChatResponse(event.payload);
          finished = true;
        }
      }
      if (finished) break;
    }

    if (!finished) status.stop();
  } catch (err) {
    status.stop();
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

  setProviderLabel(data.provider_label || data.provider_error || "no provider");

  renderList($("#fridgeList"), data.fridge, (item) =>
    li([
      span(`${item.name}${item.quantity ? " (" + item.quantity + (item.unit ? " " + item.unit : "") + ")" : ""}`),
      span(item.expires_on ? "expires " + fmtDate(item.expires_on) : "", "item-meta"),
      actionButton("Consume", () => consumeFridge(item.id)),
    ])
  );

  renderList($("#cleanList"), data.cleaning, (item) =>
    li([
      span(`${item.name}${item.area ? " - " + item.area : ""}`),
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
