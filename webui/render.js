/* Max Web UI render helpers.
 *
 * Everything here returns HTML strings built ONLY from escaped values, so tool output,
 * task goals, channel names and approval reasons coming from the agent (or from an LLM
 * reading untrusted pages) can never become live markup. Loaded in the browser before
 * app.js and imported by tests under Node.
 */
(function (root, factory) {
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  if (root) root.AroRender = api;
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  const ESCAPES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;", "`": "&#96;" };

  function esc(value) {
    return String(value === undefined || value === null ? "" : value).replace(/[&<>"'`]/g, (c) => ESCAPES[c]);
  }

  function num(value, fallback) {
    const n = Number(value);
    return Number.isFinite(n) ? n : fallback;
  }

  function metrics(health) {
    const h = health || {};
    return (
      `<span>RAM: ${num(h.ram_used_pct, 0)}% (${num(h.ram_available_mb, 0)} MB free)</span>` +
      `<span>\u00b7 Disk: ${num(h.disk_free_gb, 0)} GB free</span>`
    );
  }

  function taskList(tasks, activeBrowsers, maxBrowsers) {
    const rows = (tasks || [])
      .map((t) => {
        const prefix = t.parent_id ? "\u21b3 " : "";
        const goalText = String(t.goal || "").trim() || String(t.task_id || "Untitled task");
        return (
          `<li>` +
          `<button type="button" class="history-item" data-task-id="${esc(t.task_id)}" data-task-goal="${esc(goalText)}">` +
          `<span class="history-title">${esc(prefix)}${esc(goalText.slice(0, 80))}</span>` +
          `<span class="history-meta">${esc(t.status)} \u00b7 step ${num(t.current_step, 0)}</span>` +
          `</button>` +
          `</li>`
        );
      })
      .join("");
    if (activeBrowsers !== undefined && maxBrowsers !== undefined) {
      return `<li><span class="muted">Browsers: ${num(activeBrowsers, 0)}/${num(maxBrowsers, 0)}</span></li>` + rows;
    }
    return rows;
  }

  function historyItems(tasks) {
    if (!tasks || !tasks.length) {
      return `<li style="padding:10px 12px;"><span class="muted">No conversations yet.</span></li>`;
    }
    return tasks
      .map((t) => {
        const prefix = t.parent_id ? "\u21b3 " : "";
        const goalText = String(t.goal || "").trim() || String(t.task_id || "Untitled task");
        return (
          `<li>` +
          `<button type="button" class="history-item" data-task-id="${esc(t.task_id)}" data-task-goal="${esc(goalText)}">` +
          `<span class="history-title">${esc(prefix)}${esc(goalText.slice(0, 68))}</span>` +
          `<span class="history-meta">${esc(t.status)} \u00b7 step ${num(t.current_step, 0)}</span>` +
          `</button>` +
          `</li>`
        );
      })
      .join("");
  }

  function skillList(skills) {
    if (!skills || !skills.length) {
      return `<li><span class="muted">No skills loaded.</span></li>`;
    }
    return skills
      .map(
        (s) =>
          `<li><strong>${esc(s.name)}</strong> <span class="muted">${s.safe ? "verified" : "review"}</span><br>` +
          `<span class="muted">${esc(s.description)}</span></li>`,
      )
      .join("");
  }

  function vaultList(keys) {
    if (!keys || !keys.length) {
      return `<li><span class="muted">No secrets stored yet.</span></li>`;
    }
    return keys.map((k) => `<li class="mono">${esc(k)}</li>`).join("");
  }

  function providerList(providers) {
    const list = providers || [];
    if (!list.length) {
      return `<li><span class="muted">No providers reported.</span></li>`;
    }
    const configured = list.filter((p) => p.configured);
    const shown = configured.length ? configured : list.slice(0, 20);
    const header = `<li><span class="muted">${num(configured.length, 0)} configured of ${num(list.length, 0)} total routes</span></li>`;
    return (
      header +
      shown
        .map((p) => {
          const state = !p.configured ? "unconfigured" : num(p.cooldown_sec, 0) > 0 ? `cooldown ${num(p.cooldown_sec, 0)}s` : "ready";
          return `<li><strong>${esc(p.model)}</strong><br><span class="muted">${esc(p.name)} \u00b7 ${esc(p.tier)} \u00b7 ${esc(state)}</span></li>`;
        })
        .join("")
    );
  }

  function cronList(jobs) {
    if (!jobs || !jobs.length) {
      return `<li><span class="muted">No scheduled jobs.</span></li>`;
    }
    return jobs
      .map((c) => `<li><strong>${esc(c.name)}</strong> <span class="muted mono">${num(c.intervalSec, 0)}s</span><br><span class="muted">${esc(c.goal)}</span></li>`)
      .join("");
  }

  function channelList(channels) {
    if (!channels || !channels.length) {
      return `<li><span class="muted">No channels reported.</span></li>`;
    }
    return channels
      .map((c) => `<li><strong>${esc(c.name)}</strong> <span class="muted">${c.configured ? "configured" : "not configured"} \u00b7 ${esc(c.transport)}</span></li>`)
      .join("");
  }

  function timelineEntry(entry) {
    const thumb = typeof entry.thumbnail_b64 === "string" && /^[A-Za-z0-9+/=]+$/.test(entry.thumbnail_b64)
      ? `data:image/jpeg;base64,${entry.thumbnail_b64}`
      : "";
    const html =
      `<strong>#${num(entry.step, 0)} ${esc(entry.action)}</strong> ${esc(entry.target || "")}<br>` +
      `<span class="muted">${esc(entry.result || "")}</span>`;
    return { html, thumb };
  }

  function approvalBanner(ev) {
    return (
      `<div><strong>Approval needed (${esc(ev.tool)}):</strong> ${esc(ev.reason)}</div>` +
      `<div class="btn-row">` +
      `<button type="button" class="btn primary" id="apr-yes">Approve</button>` +
      `<button type="button" class="btn danger" id="apr-no">Deny</button></div>`
    );
  }

  function lensList(lenses) {
    if (!lenses || !lenses.length) {
      return `<li><span class="muted">No lenses active.</span></li>`;
    }
    return lenses
      .map(
        (l) =>
          `<li><strong>${esc(l.name)}</strong> <span class="muted">${esc(l.tier)} \u00b7 ${num(l.tools_count, 0)} tools</span></li>`,
      )
      .join("");
  }

  function blackboardList(entries) {
    if (!entries || !entries.length) {
      return `<li><span class="muted">No blackboard evidence recorded yet.</span></li>`;
    }
    return entries
      .slice()
      .reverse()
      .map(
        (e) =>
          `<li><strong>[${esc(e.kind)}] ${esc(e.key)}</strong> <span class="muted">${esc(e.author)} \u00b7 ${esc(e.scope || "master")}</span><br>` +
          `<span class="muted">${esc(String(e.content || "").slice(0, 180))}</span></li>`,
      )
      .join("");
  }

  function maxInventory(inv) {
    if (!inv || !inv.identity) {
      return `<li><span class="muted">Inventory unavailable.</span></li>`;
    }
    const mem = inv.memory || {};
    const caps = inv.capabilities || {};
    const capItems = Object.keys(caps)
      .map((k) => {
        const c = caps[k] || {};
        return `<li><strong>${esc(k)}</strong> <span class="muted">${c.available ? "ready" : "unavailable"} \u00b7 ${esc(c.detail || "")}</span></li>`;
      })
      .join("");
    return (
      `<li><strong>${esc(inv.identity.name)}</strong> <span class="muted">${esc(inv.identity.family)} \u00b7 Owner: ${esc(inv.identity.owner)} \u00b7 Prompt v${esc(inv.prompt?.version || "?")}</span></li>` +
      `<li><strong>Tools &amp; Skills</strong><br><span class="muted">${num(inv.tools?.total, 0)} tools across ${num(inv.tools?.toolsets_count, 0)} toolsets \u00b7 ${num(inv.skills?.count, 0)} skills \u00b7 ${num(inv.plugins?.count, 0)} plugins</span></li>` +
      `<li><strong>Providers</strong><br><span class="muted">${num(inv.providers?.configured_routes, 0)} configured of ${num(inv.providers?.total_catalog_routes, 0)} \u00b7 ${num((inv.providers?.custom_providers || []).length, 0)} custom dynamic</span></li>` +
      `<li><strong>Memory</strong><br><span class="muted">${num(mem.memories, 0)} entries \u00b7 ${num(mem.tasks, 0)} tasks \u00b7 ${num(mem.lessons, 0)} lessons \u00b7 ${num(mem.blackboard_entries, 0)} blackboard</span></li>` +
      `<li><strong>Audit Chain</strong><br><span class="muted">${inv.audit?.ok ? "Intact" : "Broken"} \u00b7 ${num(inv.audit?.entries, 0)} entries</span></li>` +
      capItems
    );
  }

  function maxAudit(audit) {
    const v = audit?.verify || {};
    const header = `<li><strong>Integrity:</strong> <span class="muted">${v.ok ? "Intact" : "Broken"} \u00b7 ${num(v.entries, 0)} entries</span></li>`;
    const rows = (audit?.tail || [])
      .slice()
      .reverse()
      .map(
        (e) =>
          `<li><strong>#${num(e.seq, 0)} ${esc(e.kind)}</strong><br>` +
          `<span class="muted">${esc(e.reason || e.provider || e.tool || e.status || e.boundary || "")}</span></li>`,
      )
      .join("");
    return header + rows;
  }

  function maxReview(review) {
    if (!review) return `<li><span class="muted">Run Self-Review to inspect live diagnostics.</span></li>`;
    return (review.proposals || [])
      .map(
        (p) =>
          `<li><strong>${esc(p.area)}</strong> <span class="muted">${esc(p.severity)}</span><br>` +
          `<span class="muted">${esc(p.finding)} \u2014 ${esc(p.action)}</span></li>`,
      )
      .join("");
  }

  function maxProviders(list) {
    if (!list || !list.length) {
      return `<li><span class="muted">No custom dynamic providers added yet.</span></li>`;
    }
    return list
      .map(
        (p) =>
          `<li><strong>${esc(p.name)}</strong> <span class="muted">${esc(p.tier)} \u00b7 ${p.has_key ? "key stored" : "no key"}</span><br>` +
          `<span class="muted">${esc(p.model)} \u00b7 ${esc(p.base_url)}</span></li>`,
      )
      .join("");
  }

  return {
    esc,
    metrics,
    taskList,
    historyItems,
    skillList,
    vaultList,
    providerList,
    cronList,
    channelList,
    timelineEntry,
    approvalBanner,
    lensList,
    blackboardList,
    maxInventory,
    maxAudit,
    maxReview,
    maxProviders,
  };
});
