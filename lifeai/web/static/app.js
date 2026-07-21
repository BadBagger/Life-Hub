const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

// ---- PWA install support ----------------------------------------------------
// Registering a service worker is one of Chrome's PWA installability
// criteria (alongside the manifest link in index.html) -- without it,
// "Add to Home Screen" on Android gives a plain bookmark shortcut instead
// of a standalone app icon with no browser chrome.
//
// Chrome only re-checks an installed service worker for updates
// occasionally (not on every load) -- an app under active development can
// easily ship several real fixes that never reach an already-installed
// device because of this. Two things compensate: reg.update() below forces
// an immediate check on every page load instead of waiting for the
// browser's own cadence, and the controllerchange listener reloads the
// page automatically the moment a new service worker actually takes over,
// so a fix reaches the device on its next load instead of needing a manual
// "clear site data" from the user.
if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker
      .register("/service-worker.js")
      .then((reg) => reg.update())
      .catch(() => {
        // Non-fatal -- the app still works fine as a regular page without it.
      });
  });

  let swRefreshing = false;
  navigator.serviceWorker.addEventListener("controllerchange", () => {
    if (swRefreshing) return;
    swRefreshing = true;
    location.reload();
  });
}

// ---- navigation ----------------------------------------------------------

function switchView(viewName) {
  const target = $(`#view-${viewName}`);
  if (!target) return false;
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === viewName));
  $$(".view").forEach((v) => v.classList.remove("active"));
  target.classList.add("active");
  if (viewName !== "chat") refreshDashboard();
  return true;
}

$$(".nav-item").forEach((btn) => {
  btn.addEventListener("click", () => switchView(btn.dataset.view));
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

function copyIcon() {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.innerHTML =
    '<rect x="9" y="9" width="12" height="12" rx="2" fill="none" stroke="currentColor" stroke-width="2"/>' +
    '<path d="M5 15V5a2 2 0 0 1 2-2h10" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>';
  return svg;
}

function copyButton(getText) {
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "msg-copy-btn";
  btn.setAttribute("aria-label", "Copy message");
  btn.title = "Copy message";
  btn.appendChild(copyIcon());

  btn.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(getText());
      btn.classList.add("copied");
      setTimeout(() => btn.classList.remove("copied"), 1200);
    } catch {
      // Clipboard API can fail (permissions, non-secure context) --
      // nothing useful to do but leave the button in its normal state.
    }
  });

  return btn;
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

  if (options.attachmentPreview) {
    const { kind, url, filename } = options.attachmentPreview;
    const chip = document.createElement("div");
    chip.className = "attachment-chip";
    if (kind === "image" && url) {
      const img = document.createElement("img");
      img.src = url;
      img.alt = "";
      chip.appendChild(img);
    }
    const name = document.createElement("span");
    name.textContent = filename;
    chip.appendChild(name);
    bubble.appendChild(chip);
  }

  const body = document.createElement("div");
  body.className = "msg-body";
  body.textContent = text;
  bubble.appendChild(body);

  const copyBtn = role === "user" || role === "assistant" ? copyButton(() => text) : null;

  if (role === "user") {
    row.append(...(copyBtn ? [copyBtn] : []), bubble, avatarFor(providerKey));
  } else if (role === "system-note") {
    row.appendChild(bubble);
  } else {
    row.append(avatarFor(providerKey), bubble, ...(copyBtn ? [copyBtn] : []));
  }

  chatLog.appendChild(row);
  chatLog.scrollTop = chatLog.scrollHeight;
  return row;
}

async function loadHistory(retriesLeft = 1) {
  try {
    const res = await fetch("/api/chat/history");

    // A 401 here means the session cookie is no longer valid (e.g. the PIN
    // was regenerated since this browser last logged in) -- the cleanest
    // recovery is just reloading, which re-runs the PIN gate and shows the
    // login screen properly, instead of surfacing a raw fetch/parse error.
    if (res.status === 401) {
      location.reload();
      return;
    }

    const data = await res.json();
    if (!res.ok || !Array.isArray(data.messages)) {
      throw new Error(data.detail || `Unexpected response (${res.status})`);
    }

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
    // One quiet retry after a short delay -- covers the common transient
    // case of loading the page during the ~1-6s window the server takes to
    // come up after a restart, without immediately showing an alarming
    // error for something that resolves itself a moment later.
    if (retriesLeft > 0) {
      setTimeout(() => loadHistory(retriesLeft - 1), 1500);
      return;
    }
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

// ---- voice input ------------------------------------------------------------

const micBtn = $("#micBtn");
const SpeechRecognitionImpl = window.SpeechRecognition || window.webkitSpeechRecognition;
let recognition = null;
let recognizing = false;

if (SpeechRecognitionImpl) {
  recognition = new SpeechRecognitionImpl();
  recognition.continuous = false;
  recognition.interimResults = false;
  recognition.lang = navigator.language || "en-US";

  recognition.addEventListener("result", (event) => {
    const transcript = Array.from(event.results)
      .map((r) => r[0].transcript)
      .join(" ")
      .trim();
    if (!transcript) return;
    chatInput.value = chatInput.value ? `${chatInput.value} ${transcript}` : transcript;
    chatInput.dispatchEvent(new Event("input"));
  });
  recognition.addEventListener("end", () => {
    recognizing = false;
    micBtn.classList.remove("recording");
  });
  recognition.addEventListener("error", () => {
    recognizing = false;
    micBtn.classList.remove("recording");
  });

  micBtn.addEventListener("click", () => {
    if (recognizing) {
      recognition.stop();
      return;
    }
    recognizing = true;
    micBtn.classList.add("recording");
    try {
      recognition.start();
    } catch {
      recognizing = false;
      micBtn.classList.remove("recording");
    }
  });
} else {
  // Web Speech API needs a secure context (HTTPS/localhost) and browser
  // support -- degrade to a disabled button with an explanation rather
  // than a mysteriously non-functional one.
  micBtn.disabled = true;
  micBtn.title = "Voice input isn't available (needs HTTPS and browser support)";
}

// ---- file/photo attachment --------------------------------------------------

const attachBtn = $("#attachBtn");
const attachInput = $("#attachInput");
const attachmentChip = $("#attachmentChip");
const attachmentThumb = $("#attachmentThumb");
const attachmentName = $("#attachmentName");
const attachmentRemove = $("#attachmentRemove");

let pendingAttachment = null; // {path, kind, mime_type, filename} from /api/upload
let pendingAttachmentPreviewUrl = null; // local object URL, for showing the image before/after send

function clearAttachment() {
  pendingAttachment = null;
  attachmentChip.hidden = true;
  attachmentThumb.hidden = true;
  attachmentThumb.removeAttribute("src");
  if (pendingAttachmentPreviewUrl) {
    URL.revokeObjectURL(pendingAttachmentPreviewUrl);
    pendingAttachmentPreviewUrl = null;
  }
}

attachBtn.addEventListener("click", () => attachInput.click());

attachInput.addEventListener("change", async () => {
  const file = attachInput.files[0];
  attachInput.value = ""; // allow re-selecting the same file later
  if (!file) return;

  clearAttachment();
  attachmentChip.hidden = false;
  attachmentName.textContent = `Uploading ${file.name}...`;

  const formData = new FormData();
  formData.append("file", file);

  try {
    const res = await fetch("/api/upload", { method: "POST", body: formData });
    if (!res.ok) {
      const err = await res.json().catch(() => ({}));
      throw new Error(err.detail || `Upload failed (${res.status})`);
    }
    pendingAttachment = await res.json();
    attachmentName.textContent = pendingAttachment.filename;
    if (pendingAttachment.kind === "image") {
      pendingAttachmentPreviewUrl = URL.createObjectURL(file);
      attachmentThumb.src = pendingAttachmentPreviewUrl;
      attachmentThumb.hidden = false;
    }
  } catch (err) {
    addMessage("error", "Attachment upload failed: " + err.message);
    clearAttachment();
  }
});

attachmentRemove.addEventListener("click", clearAttachment);

function startStatusIndicator() {
  // A small always-at-the-bottom ticker showing live progress ("[Routing to
  // Codex]", "[Claude] Waiting for response to start...") plus elapsed time
  // -- so a 10-60s Claude Code/Codex call shows what's actually happening
  // instead of either a frozen-looking silence or, worse, each transient
  // status line piling up as its own permanent chat bubble (that clutter
  // was the actual complaint this replaced: every routing/session/command
  // notice was staying in the log forever). Progress text lives ONLY here
  // and is discarded with the ticker -- only genuine reply content (the
  // "line" event, unmarked at the source) becomes a permanent message.
  const row = addMessage("system-note", "Working... 0s");
  const body = row.querySelector(".msg-body") || row;
  const startedAt = Date.now();
  let lastLine = "";

  const render = () => {
    const elapsed = Math.round((Date.now() - startedAt) / 1000);
    body.textContent = lastLine ? `${lastLine} (${elapsed}s)` : `Working... ${elapsed}s`;
  };
  const timer = setInterval(() => {
    render();
    chatLog.scrollTop = chatLog.scrollHeight;
  }, 1000);

  return {
    setLine(text) {
      lastLine = text;
      render();
      chatLog.scrollTop = chatLog.scrollHeight;
    },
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
  const attachment = pendingAttachment;
  if (!text && !attachment) return;

  addMessage("user", text, {
    attachmentPreview: attachment
      ? { kind: attachment.kind, url: pendingAttachmentPreviewUrl, filename: attachment.filename }
      : undefined,
  });
  chatInput.value = "";
  chatInput.style.height = "auto";
  chatSend.disabled = true;
  // Attachment preview URL now belongs to the message bubble that was just
  // rendered (its <img> already picked it up) -- don't revoke it, just stop
  // tracking it here so clearAttachment() below doesn't tear it down.
  pendingAttachmentPreviewUrl = null;
  clearAttachment();

  const status = startStatusIndicator();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, attachment: attachment || undefined }),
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

        if (event.type === "progress") {
          // Transient status ("[Routing to Codex]", "[Claude] Pasting
          // message...") -- shown live in the ticker only, never persisted.
          status.setLine(event.payload);
        } else if (event.type === "line") {
          // Unmarked at the source, so this IS actual reply content (for
          // relay-routed messages, that's the only way the answer arrives --
          // handle_user_message returns reply=None in that case). Must be
          // kept as a real message, not just flashed in the status row.
          //
          // event.payload carries {text, backend} rather than a bare string
          // specifically so this bubble's label is correct immediately --
          // "done" (which otherwise updates currentBackend) arrives *after*
          // this event, so without an explicit providerKey here the bubble
          // would render using whatever backend the *previous* turn had.
          const lineBackend = event.payload.backend;
          setBackend(lineBackend);
          addMessage("assistant", event.payload.text, {
            providerKey: providerKeyFrom(lineBackend, providerKeyFrom(event.payload.text, "internal")),
          });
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

// Supports the PWA manifest's "shortcuts" entries (long-press the home
// screen icon on Android): ?view=briefing jumps straight to a tab,
// ?mic=1 opens chat with voice input already listening -- as close to a
// press-and-ask home screen action as a web app can get without being
// the OS's designated assistant app, which isn't something a PWA can be.
function applyLaunchParams() {
  const params = new URLSearchParams(location.search);
  const view = params.get("view");
  if (view) switchView(view);

  if (params.get("mic") === "1" && recognition && !micBtn.disabled) {
    // Let the page finish settling before grabbing the mic.
    setTimeout(() => micBtn.click(), 300);
  }

  if (params.toString()) {
    history.replaceState(null, "", location.pathname);
  }
}

loadHistory();
refreshDashboard();
applyLaunchParams();
chatInput.focus();
