/* Max Web UI controller — real WebSocket streaming, collapsible agent steps,
 * reply-to context, task history replay, and full Workspace/Max controls.
 * All dynamic markup passes through window.AroRender (escaped) or textContent.
 */

const sidebar = document.getElementById("sidebar");
const drawer = document.getElementById("drawer");
const backdrop = document.getElementById("mobile-backdrop");
const chatScroll = document.getElementById("chat-scroll");
const streamEl = document.getElementById("stream");
const emptyState = document.getElementById("empty-state");
const chatTitle = document.getElementById("chat-title");
const termEl = document.getElementById("terminal-out");
const wsDot = document.getElementById("ws-dot");
const wsLabel = document.getElementById("ws-label");
const activeProvHint = document.getElementById("active-provider-hint");
const topMetrics = document.getElementById("top-metrics");
const approvalBanner = document.getElementById("approval-banner");
const browserImg = document.getElementById("browser-img");
const browserMeta = document.getElementById("browser-meta");
const authBanner = document.getElementById("auth-banner");
const authError = document.getElementById("auth-error");
const goalInput = document.getElementById("goal-input");
const btnSend = document.getElementById("btn-send");
const btnStop = document.getElementById("btn-stop");
const taskSearch = document.getElementById("task-search");

let markdownCache = {};
let allTasks = [];
let wsConnected = false;
let replyToMessage = "";
let activeTaskId = "";
let activeTurn = null;
let takeoverPaused = false;

function scrollChatBottom() {
  chatScroll.scrollTop = chatScroll.scrollHeight;
}

function setEmptyVisible(visible) {
  emptyState?.classList.toggle("hidden", !visible);
}

function setRunningState(running, taskId) {
  if (running && taskId) activeTaskId = taskId;
  if (!running) activeTaskId = "";
  btnStop?.classList.toggle("hidden", !running);
  if (btnSend) btnSend.textContent = running ? "Queue" : "Send";
}

function setReplyTo(text) {
  replyToMessage = String(text || "").trim().slice(0, 1200);
  const bar = document.getElementById("reply-to-bar");
  const label = document.getElementById("reply-to-text");
  if (!bar || !label) return;
  if (replyToMessage) {
    label.textContent = replyToMessage.slice(0, 110) + (replyToMessage.length > 110 ? "..." : "");
    bar.classList.remove("hidden");
    goalInput?.focus();
  } else {
    label.textContent = "";
    bar.classList.add("hidden");
  }
}

document.getElementById("reply-to-clear")?.addEventListener("click", () => setReplyTo(""));

function syncBackdrop() {
  const mobile = window.innerWidth <= 1024;
  const sidebarOpen = mobile && !sidebar.classList.contains("collapsed");
  const drawerOpen = mobile && !drawer.classList.contains("closed");
  backdrop?.classList.toggle("visible", sidebarOpen || drawerOpen);
}

function setDrawerTab(tabName) {
  document.querySelectorAll(".drawer-tab").forEach((b) => b.classList.remove("active"));
  document.querySelectorAll(".right-pane").forEach((p) => p.classList.remove("active"));
  document.querySelector(`.drawer-tab[data-right="${tabName}"]`)?.classList.add("active");
  document.getElementById(`right-${tabName}`)?.classList.add("active");
  if (tabName === "max") loadMaxPanel();
}

function openDrawer(tabName) {
  drawer.classList.remove("closed");
  if (tabName) setDrawerTab(tabName);
  syncBackdrop();
}

function closeDrawer() {
  drawer.classList.add("closed");
  syncBackdrop();
}

document.getElementById("btn-sidebar-open")?.addEventListener("click", () => {
  sidebar.classList.toggle("collapsed");
  syncBackdrop();
});
document.getElementById("btn-sidebar-close")?.addEventListener("click", () => {
  sidebar.classList.add("collapsed");
  syncBackdrop();
});
document.getElementById("btn-toggle-drawer")?.addEventListener("click", () => {
  drawer.classList.toggle("closed");
  if (!drawer.classList.contains("closed") && document.querySelector('.drawer-tab[data-right="max"]')?.classList.contains("active")) {
    loadMaxPanel();
  }
  syncBackdrop();
});
document.getElementById("btn-drawer-close")?.addEventListener("click", closeDrawer);
backdrop?.addEventListener("click", () => {
  closeDrawer();
  if (window.innerWidth <= 820) sidebar.classList.add("collapsed");
  syncBackdrop();
});

document.querySelectorAll(".drawer-tab").forEach((btn) => {
  btn.addEventListener("click", () => setDrawerTab(btn.getAttribute("data-right")));
});

document.querySelectorAll("[data-open-drawer]").forEach((btn) => {
  btn.addEventListener("click", () => {
    openDrawer(btn.getAttribute("data-open-drawer"));
    if (window.innerWidth <= 820) sidebar.classList.add("collapsed");
    syncBackdrop();
  });
});

if (window.innerWidth <= 820) {
  sidebar.classList.add("collapsed");
}

function appendTerminal(text) {
  if (!termEl) return;
  termEl.textContent += (termEl.textContent ? "\n" : "") + text;
  if (termEl.textContent.length > 24000) {
    termEl.textContent = termEl.textContent.slice(-18000);
  }
  termEl.scrollTop = termEl.scrollHeight;
}

function copyText(text, btn) {
  navigator.clipboard?.writeText(text).then(() => {
    const prev = btn.textContent;
    btn.textContent = "Copied";
    setTimeout(() => { btn.textContent = prev; }, 1200);
  }).catch(() => {});
}

function addUserMessage(text, replyTo = "") {
  setEmptyVisible(false);
  const turn = document.createElement("div");
  turn.className = "turn user";

  if (replyTo) {
    const quote = document.createElement("div");
    quote.className = "reply-quote";
    quote.textContent = `Replying to: ${replyTo}`;
    turn.appendChild(quote);
  }

  const bubble = document.createElement("div");
  bubble.className = "bubble-user";
  bubble.textContent = text;
  turn.appendChild(bubble);

  const actions = document.createElement("div");
  actions.className = "turn-actions";
  const replyBtn = document.createElement("button");
  replyBtn.type = "button";
  replyBtn.className = "action-link";
  replyBtn.textContent = "Reply";
  replyBtn.addEventListener("click", () => setReplyTo(text));
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "action-link";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", () => copyText(text, copyBtn));
  actions.append(replyBtn, copyBtn);
  turn.appendChild(actions);

  streamEl.appendChild(turn);
  scrollChatBottom();
}

function createAssistantTurn(taskId = "") {
  setEmptyVisible(false);
  const turn = document.createElement("div");
  turn.className = "turn assistant";

  const head = document.createElement("div");
  head.className = "assistant-head";
  const name = document.createElement("span");
  name.textContent = "Max";
  const meta = document.createElement("span");
  meta.className = "assistant-meta";
  meta.textContent = "Working...";
  head.append(name, meta);
  turn.appendChild(head);

  const stepsBlock = document.createElement("details");
  stepsBlock.className = "steps-block";
  const summary = document.createElement("summary");
  summary.className = "steps-summary";
  const sumLabel = document.createElement("span");
  sumLabel.className = "thinking-line";
  const spinner = document.createElement("span");
  spinner.className = "spinner";
  const sumText = document.createElement("span");
  sumText.textContent = "Working on task...";
  sumLabel.append(spinner, sumText);
  const sumCount = document.createElement("span");
  sumCount.className = "muted mono";
  sumCount.textContent = "0 steps";
  summary.append(sumLabel, sumCount);
  const stepsList = document.createElement("div");
  stepsList.className = "steps-list";
  stepsBlock.append(summary, stepsList);
  turn.appendChild(stepsBlock);

  const body = document.createElement("div");
  body.className = "assistant-body hidden";
  turn.appendChild(body);

  const proof = document.createElement("div");
  proof.className = "assistant-proof hidden";
  turn.appendChild(proof);

  const actions = document.createElement("div");
  actions.className = "turn-actions hidden";
  turn.appendChild(actions);

  streamEl.appendChild(turn);
  scrollChatBottom();

  return {
    taskId,
    stepCount: 0,
    el: turn,
    meta,
    spinner,
    sumText,
    sumCount,
    stepsBlock,
    stepsList,
    body,
    proof,
    actions,
  };
}

function appendStepToTurn(turn, text, statusCls = "") {
  if (!turn) return;
  turn.stepCount += 1;
  turn.sumCount.textContent = `${turn.stepCount} step${turn.stepCount === 1 ? "" : "s"}`;
  const row = document.createElement("div");
  row.className = `step-row ${statusCls}`;
  row.textContent = text;
  turn.stepsList.appendChild(row);
  turn.stepsList.scrollTop = turn.stepsList.scrollHeight;
  scrollChatBottom();
}

function finalizeAssistantTurn(turn, summaryText, status, proofObj) {
  if (!turn) return;
  turn.spinner.classList.add("hidden");
  const isOk = status === "done";
  turn.meta.textContent = isOk ? "Completed" : String(status || "Finished");
  turn.sumText.textContent = isOk ? "Steps completed" : `Stopped (${status || "failed"})`;
  turn.stepsBlock.open = false;

  const finalText = String(summaryText || "").trim() || "(No output returned)";
  turn.body.textContent = finalText;
  turn.body.classList.remove("hidden");
  if (!isOk) turn.body.classList.add("failed");

  const proofLines = [];
  if (proofObj && typeof proofObj === "object") {
    for (const key of ["sources", "files", "screenshots", "checks"]) {
      const arr = Array.isArray(proofObj[key]) ? proofObj[key] : [];
      if (arr.length) proofLines.push(`${key}: ${arr.slice(0, 6).join(", ")}`);
    }
  }
  if (proofLines.length) {
    turn.proof.textContent = proofLines.join("\n");
    turn.proof.classList.remove("hidden");
  }

  turn.actions.textContent = "";
  const replyBtn = document.createElement("button");
  replyBtn.type = "button";
  replyBtn.className = "action-link";
  replyBtn.textContent = "Reply";
  replyBtn.addEventListener("click", () => setReplyTo(finalText));
  const copyBtn = document.createElement("button");
  copyBtn.type = "button";
  copyBtn.className = "action-link";
  copyBtn.textContent = "Copy";
  copyBtn.addEventListener("click", () => copyText(finalText, copyBtn));
  turn.actions.append(replyBtn, copyBtn);
  turn.actions.classList.remove("hidden");
  scrollChatBottom();
}

function ensureActiveTurn(taskId = "") {
  if (!activeTurn || (taskId && activeTurn.taskId && activeTurn.taskId !== taskId)) {
    activeTurn = createAssistantTurn(taskId);
  } else if (taskId && !activeTurn.taskId) {
    activeTurn.taskId = taskId;
  }
  return activeTurn;
}

function addStaticAssistantMessage(text, metaText = "", isError = false) {
  setEmptyVisible(false);
  const turn = document.createElement("div");
  turn.className = "turn assistant";
  const head = document.createElement("div");
  head.className = "assistant-head";
  const name = document.createElement("span");
  name.textContent = "Max";
  head.appendChild(name);
  if (metaText) {
    const meta = document.createElement("span");
    meta.className = "assistant-meta";
    meta.textContent = metaText;
    head.appendChild(meta);
  }
  const body = document.createElement("div");
  body.className = `assistant-body${isError ? " failed" : ""}`;
  body.textContent = text;
  turn.append(head, body);
  streamEl.appendChild(turn);
  scrollChatBottom();
}

async function api(urlPath, opts = {}) {
  const res = await fetch(urlPath, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (res.status === 401 && urlPath !== "/api/login") {
    authBanner?.classList.remove("hidden");
    return { ok: false, status: 401 };
  }
  const data = await res.json().catch(() => ({ ok: false }));
  return { ...data, status: res.status };
}

function renderHistory() {
  const el = document.getElementById("history-list");
  if (!el) return;
  const q = (taskSearch?.value || "").trim().toLowerCase();
  const filtered = q
    ? allTasks.filter((t) => String(t.goal || "").toLowerCase().includes(q) || String(t.status || "").toLowerCase().includes(q))
    : allTasks;
  el.innerHTML = window.AroRender.historyItems(filtered);
  el.querySelectorAll(".history-item").forEach((btn) => {
    btn.addEventListener("click", () => {
      const tid = btn.getAttribute("data-task-id") || "";
      const goal = btn.getAttribute("data-task-goal") || tid;
      if (tid) openTaskTrace(tid, goal);
    });
  });
}

taskSearch?.addEventListener("input", renderHistory);

async function openTaskTrace(taskId, goalText) {
  streamEl.textContent = "";
  activeTurn = null;
  chatTitle.textContent = goalText.slice(0, 60) || taskId;
  addUserMessage(goalText);
  if (window.innerWidth <= 820) sidebar.classList.add("collapsed");
  syncBackdrop();

  const res = await api(`/api/trace?task_id=${encodeURIComponent(taskId)}`);
  if (!res.ok || !Array.isArray(res.events) || !res.events.length) {
    const taskRow = allTasks.find((t) => t.task_id === taskId);
    if (taskRow && taskRow.result_summary) {
      addStaticAssistantMessage(taskRow.result_summary, taskRow.status || "saved", taskRow.status === "failed");
    } else {
      addStaticAssistantMessage("No detailed trace file saved for this task.", taskId, false);
    }
    return;
  }

  const turn = createAssistantTurn(taskId);
  let finalEv = null;
  for (const ev of res.events) {
    if (ev.type === "tool_call") {
      appendStepToTurn(turn, `${ev.tool || "tool"} ${JSON.stringify(ev.args || {})}`);
    } else if (ev.type === "tool_result") {
      appendStepToTurn(turn, `${ev.ok ? "ok" : "error"} (${ev.tool || "tool"}): ${String(ev.ok ? ev.output || "" : ev.error || "").slice(0, 260)}`, ev.ok ? "ok" : "err");
    } else if (ev.type === "step") {
      appendStepToTurn(turn, `step: ${ev.tool || ev.action || "working"}`);
    } else if (ev.type === "task_end") {
      finalEv = ev;
    }
  }
  if (finalEv) {
    finalizeAssistantTurn(turn, finalEv.summary, finalEv.status, finalEv.proof);
  } else {
    const taskRow = allTasks.find((t) => t.task_id === taskId);
    finalizeAssistantTurn(turn, taskRow?.result_summary || "Trace loaded.", taskRow?.status || "done", null);
  }
}

async function refreshStatus() {
  const res = await api("/api/status");
  if (!res.ok) return false;
  authBanner?.classList.add("hidden");
  const d = res.data;
  const R = window.AroRender;

  topMetrics.innerHTML = R.metrics(d.health);
  allTasks = Array.isArray(d.tasks) ? d.tasks : [];
  renderHistory();

  document.getElementById("skill-list").innerHTML = R.skillList(d.skills);
  document.getElementById("vault-list").innerHTML = R.vaultList(d.vault_keys);
  document.getElementById("provider-list").innerHTML = R.providerList(d.providers);
  document.getElementById("cron-list").innerHTML = R.cronList(res.cron);
  document.getElementById("channel-list").innerHTML = R.channelList(res.channels);

  const configured = (d.providers || []).filter((p) => p.configured).length;
  if (activeProvHint) {
    activeProvHint.textContent = configured > 0 ? `${configured} route${configured === 1 ? "" : "s"}` : "No key";
  }

  const lensEl = document.getElementById("lens-list");
  if (lensEl && d.master) lensEl.innerHTML = R.lensList(d.master.lenses);
  const bbEl = document.getElementById("blackboard-list");
  if (bbEl && d.master) bbEl.innerHTML = R.blackboardList(d.master.recent_blackboard);

  if (d.latest_screenshot) {
    browserImg.src = `/api/artifact?t=${Date.now()}`;
    browserImg.classList.remove("hidden");
  }
  return true;
}

async function loadMarkdown() {
  const res = await api("/api/markdown");
  if (res.ok) {
    markdownCache = res.data || {};
    const sel = document.getElementById("md-select");
    document.getElementById("md-editor").value = markdownCache[sel.value] || "";
  }
}

async function loadMaxPanel() {
  const R = window.AroRender;
  const [invRes, prRes, auRes, pvRes] = await Promise.all([
    api("/api/max/inventory"),
    api("/api/max/prompt"),
    api("/api/max/audit?limit=20"),
    api("/api/max/providers"),
  ]);
  if (invRes.ok) {
    const el = document.getElementById("max-inventory");
    if (el) el.innerHTML = R.maxInventory(invRes.data);
  }
  if (prRes.ok && prRes.data) {
    const verEl = document.getElementById("max-prompt-version");
    const edEl = document.getElementById("max-prompt-editor");
    if (verEl) verEl.textContent = `v${prRes.data.version || "--"}`;
    if (edEl && document.activeElement !== edEl) edEl.value = prRes.data.content || "";
  }
  if (auRes.ok) {
    const el = document.getElementById("max-audit");
    if (el) el.innerHTML = R.maxAudit(auRes.data);
  }
  if (pvRes.ok) {
    const el = document.getElementById("max-prov-list");
    if (el) el.innerHTML = R.maxProviders(pvRes.data);
  }
}

function setStatusMsg(id, text) {
  const el = document.getElementById(id);
  if (el) el.textContent = text;
}

// Auto-resize composer textarea
function resizeComposer() {
  if (!goalInput) return;
  goalInput.style.height = "auto";
  goalInput.style.height = `${Math.min(180, Math.max(26, goalInput.scrollHeight))}px`;
}
goalInput?.addEventListener("input", resizeComposer);
goalInput?.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    document.getElementById("goal-form")?.requestSubmit();
  }
});

// New chat
document.getElementById("btn-new-chat")?.addEventListener("click", () => {
  streamEl.textContent = "";
  activeTurn = null;
  setReplyTo("");
  setEmptyVisible(true);
  chatTitle.textContent = "New conversation";
  goalInput?.focus();
  if (window.innerWidth <= 820) sidebar.classList.add("collapsed");
  syncBackdrop();
});

// Starter prompts
document.querySelectorAll(".starter-card").forEach((card) => {
  card.addEventListener("click", () => {
    const prompt = card.getAttribute("data-prompt") || "";
    if (!goalInput) return;
    goalInput.value = prompt;
    resizeComposer();
    goalInput.focus();
  });
});

// Submit task
document.getElementById("goal-form")?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const goal = (goalInput?.value || "").trim();
  if (!goal) return;
  const replyTo = replyToMessage;
  goalInput.value = "";
  resizeComposer();
  setReplyTo("");

  if (chatTitle.textContent === "New conversation") {
    chatTitle.textContent = goal.slice(0, 60);
  }
  addUserMessage(goal, replyTo);
  activeTurn = createAssistantTurn("");
  setRunningState(true, "");

  const r = await api("/api/task", {
    method: "POST",
    body: JSON.stringify({ goal, reply_to: replyTo }),
  });
  if (!r.ok) {
    finalizeAssistantTurn(activeTurn, r.error || "Could not queue task. Check sign-in token.", "failed", null);
    activeTurn = null;
    setRunningState(false, "");
  }
});

// Stop active task
btnStop?.addEventListener("click", async () => {
  if (!activeTaskId) return;
  await api("/api/stop", { method: "POST", body: JSON.stringify({ task_id: activeTaskId }) });
  if (activeTurn) appendStepToTurn(activeTurn, "Stop requested by owner.");
});

// Voice input
document.getElementById("btn-voice")?.addEventListener("click", () => {
  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRec) {
    addStaticAssistantMessage("Voice input is not supported in this browser. Please type your message.", "Notice", false);
    return;
  }
  const rec = new SpeechRec();
  rec.lang = "hi-IN";
  rec.onresult = (ev) => {
    const transcript = ev.results?.[0]?.[0]?.transcript || "";
    if (goalInput) {
      goalInput.value = (goalInput.value ? `${goalInput.value} ` : "") + transcript;
      resizeComposer();
      goalInput.focus();
    }
  };
  rec.start();
});

// Markdown config
document.getElementById("md-select")?.addEventListener("change", (e) => {
  document.getElementById("md-editor").value = markdownCache[e.target.value] || "";
});
document.getElementById("btn-save-md")?.addEventListener("click", async () => {
  const name = document.getElementById("md-select").value;
  const content = document.getElementById("md-editor").value;
  const r = await api("/api/markdown", { method: "POST", body: JSON.stringify({ name, content }) });
  if (r.ok) {
    markdownCache[name] = content;
    appendTerminal(`Saved ${name}`);
  }
});

// Vault secret
document.getElementById("btn-vault-set")?.addEventListener("click", async () => {
  const name = document.getElementById("vault-key").value.trim();
  const value = document.getElementById("vault-val").value;
  if (!name || !value) {
    setStatusMsg("prov-status-msg", "Both secret name and value are required.");
    return;
  }
  const r = await api("/api/vault", { method: "POST", body: JSON.stringify({ name, value }) });
  if (r.ok) {
    document.getElementById("vault-key").value = "";
    document.getElementById("vault-val").value = "";
    setStatusMsg("prov-status-msg", `Stored secret '${name}' encrypted in vault.`);
    refreshStatus();
  } else {
    setStatusMsg("prov-status-msg", r.error || "Failed to store secret.");
  }
});

// Dynamic provider
document.getElementById("btn-max-prov-add")?.addEventListener("click", async () => {
  const name = document.getElementById("max-prov-name")?.value.trim() || "";
  const base_url = document.getElementById("max-prov-url")?.value.trim() || "";
  const model = document.getElementById("max-prov-model")?.value.trim() || "";
  const api_key = document.getElementById("max-prov-key")?.value || "";
  if (!name || !base_url || !model) {
    setStatusMsg("prov-status-msg", "Name, Base URL, and Model are required.");
    return;
  }
  const r = await api("/api/max/provider", {
    method: "POST",
    body: JSON.stringify({ name, base_url, model, api_key }),
  });
  if (r.ok) {
    document.getElementById("max-prov-key").value = "";
    setStatusMsg("prov-status-msg", `Provider '${name}' saved (key encrypted in vault).`);
    loadMaxPanel();
    refreshStatus();
  } else {
    setStatusMsg("prov-status-msg", r.error || "Could not add provider.");
  }
});

// Cron
document.getElementById("btn-cron-add")?.addEventListener("click", async () => {
  const name = document.getElementById("cron-name").value.trim();
  const intervalSec = Number(document.getElementById("cron-sec").value || 3600);
  const goal = document.getElementById("cron-goal").value.trim();
  if (!goal) return;
  await api("/api/cron", { method: "POST", body: JSON.stringify({ name, intervalSec, goal }) });
  document.getElementById("cron-goal").value = "";
  refreshStatus();
});

// Max Brain actions
document.getElementById("btn-max-refresh")?.addEventListener("click", () => {
  loadMaxPanel();
  setStatusMsg("max-status-msg", "Refreshed self-inventory.");
});
document.getElementById("btn-max-save-prompt")?.addEventListener("click", async () => {
  const content = document.getElementById("max-prompt-editor")?.value || "";
  const reason = document.getElementById("max-prompt-reason")?.value.trim() || "Owner edit via Web UI";
  const r = await api("/api/max/prompt", { method: "POST", body: JSON.stringify({ content, reason, approved: false }) });
  if (r.ok && r.data?.new_version) {
    setStatusMsg("max-status-msg", `Saved v${r.data.new_version} (backup: ${r.data.snapshot}).`);
    document.getElementById("max-prompt-reason").value = "";
    loadMaxPanel();
  } else {
    setStatusMsg("max-status-msg", r.error || "Could not save prompt.");
  }
});
document.getElementById("btn-max-review")?.addEventListener("click", async () => {
  const r = await api("/api/max/review");
  if (r.ok) {
    const rvEl = document.getElementById("max-review");
    if (rvEl) rvEl.innerHTML = window.AroRender.maxReview(r.data);
    setStatusMsg("max-status-msg", `Self-review complete (${r.data?.proposals?.length || 0} note(s)).`);
  } else {
    setStatusMsg("max-status-msg", r.error || "Review failed.");
  }
});
document.getElementById("btn-max-dump")?.addEventListener("click", async () => {
  const r = await api("/api/max/memory/dump");
  if (r.ok && r.data) {
    const blob = new Blob([JSON.stringify(r.data, null, 2)], { type: "application/json" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `max-memory-dump-${Date.now()}.json`;
    a.click();
    URL.revokeObjectURL(url);
    setStatusMsg("max-status-msg", `Exported ${(r.data.memories || []).length} memories & ${(r.data.tasks || []).length} tasks.`);
  } else {
    setStatusMsg("max-status-msg", r.error || "Dump failed.");
  }
});

// Upgrade, rollback, refresh, clear log
document.getElementById("btn-refresh")?.addEventListener("click", () => {
  refreshStatus();
  if (!drawer.classList.contains("closed")) loadMaxPanel();
});
document.getElementById("btn-clear-term")?.addEventListener("click", () => {
  if (termEl) termEl.textContent = "";
});
document.getElementById("btn-upgrade")?.addEventListener("click", async () => {
  const r = await api("/api/upgrade", { method: "POST" });
  setStatusMsg("max-status-msg", `Upgrade: ${r.data?.status || "done"} ${r.data?.message || ""}`.trim());
});
document.getElementById("btn-rollback")?.addEventListener("click", async () => {
  const r = await api("/api/rollback", { method: "POST" });
  setStatusMsg("max-status-msg", `Rollback: ${r.data?.message || "done"}`);
});

// Browser takeover
document.getElementById("btn-takeover")?.addEventListener("click", async () => {
  const nextAction = takeoverPaused ? "resume" : "pause";
  const r = await api("/api/browser/takeover", { method: "POST", body: JSON.stringify({ action: nextAction }) });
  if (r.ok) {
    takeoverPaused = Boolean(r.paused);
    const btn = document.getElementById("btn-takeover");
    if (btn) btn.textContent = takeoverPaused ? "Resume" : "Takeover";
  }
});

function appendTimelineEntry(entry) {
  const ul = document.getElementById("browser-timeline");
  if (!ul || !entry) return;
  const li = document.createElement("li");
  const rendered = window.AroRender.timelineEntry(entry);
  const thumb = rendered.thumb;
  li.style.cursor = thumb ? "pointer" : "default";
  li.innerHTML = rendered.html;
  if (thumb) {
    li.addEventListener("click", () => {
      browserImg.src = thumb;
      browserImg.classList.remove("hidden");
    });
  }
  ul.prepend(li);
}

function showApproval(ev) {
  approvalBanner.classList.remove("hidden");
  approvalBanner.innerHTML = window.AroRender.approvalBanner(ev);
  document.getElementById("apr-yes").onclick = async () => {
    await api("/api/approval", { method: "POST", body: JSON.stringify({ request_id: ev.request_id, approved: true }) });
    approvalBanner.classList.add("hidden");
  };
  document.getElementById("apr-no").onclick = async () => {
    await api("/api/approval", { method: "POST", body: JSON.stringify({ request_id: ev.request_id, approved: false }) });
    approvalBanner.classList.add("hidden");
  };
}

function connectWs() {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  ws.onopen = () => {
    wsDot?.classList.add("online");
    if (wsLabel) wsLabel.textContent = "Connected";
  };
  ws.onclose = () => {
    wsDot?.classList.remove("online");
    if (wsLabel) wsLabel.textContent = "Reconnecting";
    setTimeout(connectWs, 3000);
  };
  ws.onmessage = (msg) => {
    let ev;
    try {
      ev = JSON.parse(msg.data);
    } catch {
      return;
    }

    if (ev.type === "task_start") {
      const t = ensureActiveTurn(ev.task_id || "");
      setRunningState(true, ev.task_id || "");
      t.sumText.textContent = "Planning...";
      appendStepToTurn(t, `Task started: ${ev.task_id || ""}`);
    } else if (ev.type === "step") {
      const label = ev.tool || ev.action || "working";
      const t = ensureActiveTurn(ev.task_id || "");
      t.sumText.textContent = `Working: ${label}`;
      appendStepToTurn(t, `step: ${label}`);
    } else if (ev.type === "tool_call") {
      const t = ensureActiveTurn(ev.task_id || "");
      t.sumText.textContent = `Running ${ev.tool || "tool"}...`;
      appendStepToTurn(t, `${ev.tool || "tool"} ${JSON.stringify(ev.args || {})}`);
    } else if (ev.type === "tool_result") {
      const t = ensureActiveTurn(ev.task_id || "");
      appendStepToTurn(t, `${ev.ok ? "ok" : "error"} (${ev.tool || "tool"}): ${String(ev.ok ? ev.output || "" : ev.error || "").slice(0, 320)}`, ev.ok ? "ok" : "err");
    } else if (ev.type === "lens_selected") {
      const t = ensureActiveTurn(ev.task_id || "");
      appendStepToTurn(t, `lens: ${ev.lens || ""} (lane: ${ev.lane || ""})`);
    } else if (ev.type === "review_verdict") {
      const t = ensureActiveTurn(ev.task_id || "");
      appendStepToTurn(t, `review: ${ev.ok ? "PASS" : "RETRY"} — ${ev.reason || ""}`, ev.ok ? "ok" : "err");
    } else if (ev.type === "task_end") {
      const t = ensureActiveTurn(ev.task_id || "");
      finalizeAssistantTurn(t, ev.summary, ev.status, ev.proof);
      activeTurn = null;
      setRunningState(false, "");
      refreshStatus();
    } else if (ev.type === "error") {
      if (activeTurn) {
        finalizeAssistantTurn(activeTurn, ev.error || "Task error", "failed", null);
        activeTurn = null;
        setRunningState(false, "");
      } else {
        addStaticAssistantMessage(String(ev.error || "Error"), "Error", true);
      }
    } else if (ev.type === "notify") {
      appendTerminal(`[notify] ${ev.message || ""}`);
      if (activeTurn) appendStepToTurn(activeTurn, `note: ${ev.message || ""}`);
    } else if (ev.type === "terminal") {
      appendTerminal(ev.text || "");
    } else if (ev.type === "browser") {
      browserMeta.textContent = `${ev.title || ""} — ${ev.url || ""}`;
      if (ev.screenshot) {
        browserImg.src = `/api/artifact?path=${encodeURIComponent(ev.screenshot)}&t=${Date.now()}`;
        browserImg.classList.remove("hidden");
      }
    } else if (ev.type === "browser_frame") {
      const badge = document.getElementById("live-badge");
      const fpsEl = document.getElementById("live-fps");
      if (badge) badge.textContent = ev.paused ? "Takeover" : "Live";
      if (fpsEl) fpsEl.textContent = `${ev.fps || 0} fps`;
      if (ev.url) browserMeta.textContent = ev.url;
      if (ev.data_b64) {
        const safeMime = /^image\/(png|jpeg|webp)$/.test(String(ev.mime || "")) ? ev.mime : "image/jpeg";
        browserImg.src = `data:${safeMime};base64,${ev.data_b64}`;
        browserImg.classList.remove("hidden");
      }
    } else if (ev.type === "browser_timeline") {
      appendTimelineEntry(ev.entry);
    } else if (ev.type === "browser_takeover") {
      takeoverPaused = Boolean(ev.paused);
      const btn = document.getElementById("btn-takeover");
      const badge = document.getElementById("live-badge");
      if (btn) btn.textContent = takeoverPaused ? "Resume" : "Takeover";
      if (badge) badge.textContent = takeoverPaused ? "Takeover" : "Live";
    } else if (ev.type === "approval_request") {
      showApproval(ev);
    } else if (ev.type === "blackboard_write") {
      const bbEl = document.getElementById("blackboard-list");
      if (bbEl) {
        const li = document.createElement("li");
        const strong = document.createElement("strong");
        strong.textContent = `[${ev.kind}] ${ev.key}`;
        const meta = document.createElement("span");
        meta.className = "muted";
        meta.textContent = ` ${ev.author || "master"} · ${ev.scope || "master"}`;
        const br = document.createElement("br");
        const body = document.createElement("span");
        body.className = "muted";
        body.textContent = String(ev.content || "").slice(0, 180);
        li.append(strong, meta, br, body);
        bbEl.prepend(li);
      }
    }
  };
}

// Auth sign-in
authBanner?.addEventListener("submit", async (e) => {
  e.preventDefault();
  const inp = document.getElementById("auth-token-input");
  const token = (inp?.value || "").trim();
  if (!token) return;
  if (authError) authError.textContent = "";
  const r = await api("/api/login", { method: "POST", body: JSON.stringify({ token }) });
  if (r.ok) {
    inp.value = "";
    authBanner.classList.add("hidden");
    const authed = await refreshStatus();
    if (authed) {
      loadMarkdown();
      loadMaxPanel();
      if (!wsConnected) {
        wsConnected = true;
        connectWs();
      }
    }
  } else if (authError) {
    authError.textContent = "Invalid token";
  }
});

// Boot
refreshStatus().then((authed) => {
  if (authed) {
    wsConnected = true;
    connectWs();
    loadMarkdown();
    loadMaxPanel();
  } else if (wsLabel) {
    wsLabel.textContent = "Sign in required";
  }
});

setInterval(async () => {
  if (!authBanner?.classList.contains("hidden")) return;
  await refreshStatus();
}, 15000);
