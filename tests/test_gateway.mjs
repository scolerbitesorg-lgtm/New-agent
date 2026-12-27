import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { startGateway } from "../gateway/src/index.ts";

// Gateway refuses to start without an owner token; tests supply a fixed one.
process.env.ARO_GATEWAY_TOKEN = "test-gateway-token-0123456789abcdef";

test("Gateway boots Python core bridge and serves Web UI + REST APIs", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-gw-test-"));
  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });

  try {
    await new Promise((resolve) => gw.server.once("listening", resolve));
    const addr = gw.server.address();
    assert.ok(addr && typeof addr === "object");
    const base = `http://127.0.0.1:${addr.port}`;
    const AUTH = { Authorization: `Bearer ${gw.token}` };
    const af = (p, o = {}) => fetch(`${base}${p}`, { ...o, headers: { ...(o.headers || {}), ...AUTH } });

    // Wait briefly for Python bridge ready
    await new Promise((r) => setTimeout(r, 700));

    const uiRes = await af(`/`);
    assert.equal(uiRes.status, 200);
    const html = await uiRes.text();
    assert.ok(html.includes("ARO"));

    const healthRes = await af(`/api/health`);
    assert.equal(healthRes.status, 200);
    const health = await healthRes.json();
    assert.equal(health.ok, true);

    const statusRes = await af(`/api/status`);
    assert.equal(statusRes.status, 200);
    const status = await statusRes.json();
    assert.equal(status.ok, true);
    assert.equal(status.data.max_browsers, 4);

    const vaultRes = await af(`/api/vault`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "TEST_KEY", value: "super-secret-value" }),
    });
    assert.equal(vaultRes.status, 200);
    const vaultJson = await vaultRes.json();
    assert.ok(vaultJson.data.keys.includes("TEST_KEY"));

    const cronRes = await af(`/api/cron`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: "Ping", intervalSec: 60, goal: "Check status" }),
    });
    assert.equal(cronRes.status, 200);
    const cronJson = await cronRes.json();
    assert.equal(cronJson.job.name, "Ping");

    const cardRes = await af(`/.well-known/agent.json`);
    assert.equal(cardRes.status, 200);
    const card = await cardRes.json();
    assert.equal(card.name, "ARO");

    const chRes = await af(`/api/channels`);
    assert.equal(chRes.status, 200);
    const chJson = await chRes.json();
    assert.ok(chJson.channels.some((c) => c.name === "whatsapp"));

    const steerRes = await af(`/api/steer`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: "task-demo", message: "Switch to Hindi" }),
    });
    assert.equal(steerRes.status, 200);

    const voiceRes = await af(`/api/voice/speak`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: "Namaste bhai, ARO Hindi voice live hai.", lang: "hi" }),
    });
    assert.equal(voiceRes.status, 200);
    const voiceJson = await voiceRes.json();
    if (voiceJson.engine === "none" || !voiceJson.bytes) {
      // P7: skip cleanly when no TTS binary is installed instead of failing
      console.log("SKIP voice WAV check: no local TTS binary installed");
    } else {
      assert.equal(voiceJson.ok, true);
      assert.ok(voiceJson.bytes > 1000, "Expected real WAV audio bytes");
      const wavPrev = await af(`${voiceJson.preview_url}`);
      assert.equal(wavPrev.status, 200);
      assert.equal(wavPrev.headers.get("content-type"), "audio/wav");
    }

    // P8b & P9: Real HTTP -> Node Gateway -> Python Core RPC wiring
    const toPause = await af(`/api/browser/takeover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "pause", reason: "test" }),
    });
    assert.equal(toPause.status, 200);
    assert.equal((await toPause.json()).paused, true);

    const toResume = await af(`/api/browser/takeover`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action: "resume" }),
    });
    assert.equal(toResume.status, 200);
    assert.equal((await toResume.json()).paused, false);

    const tlRes = await af(`/api/browser/timeline`);
    assert.equal(tlRes.status, 200);
    assert.equal((await tlRes.json()).ok, true);

    const healRes = await af(`/api/heal/diagnose`);
    assert.equal(healRes.status, 200);
    assert.equal((await healRes.json()).ok, true);

    // Deliverable preview route (.md rendered as mobile HTML)
    const mdFile = path.join(tmpHome, "artifacts", "demo_note.md");
    fs.mkdirSync(path.dirname(mdFile), { recursive: true });
    fs.writeFileSync(mdFile, "# Preview Title\nBody text");
    const prevRes = await af(`/preview/demo_note.md`);
    assert.equal(prevRes.status, 200);
    const prevHtml = await prevRes.text();
    assert.ok(prevHtml.includes("Preview Title"));

    // Owner stop endpoint
    const stopRes = await af(`/api/stop`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ task_id: "task-demo" }),
    });
    assert.equal(stopRes.status, 200);

    // Unconfigured webhooks MUST fail closed (403 disabled) without secrets/keys
    const slackRes = await af(`/webhooks/slack`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: "url_verification", challenge: "abc123" }),
    });
    assert.equal(slackRes.status, 403, "Expected fail-closed 403 for unconfigured Slack webhook");

    const discordRes = await af(`/webhooks/discord`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ type: 1 }),
    });
    assert.equal(discordRes.status, 403, "Expected fail-closed 403 for unconfigured Discord webhook");

    // MS Teams webhook MUST fail-closed (403) when unconfigured
    const teamsRes = await af(`/webhooks/teams`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text: "hello aro", serviceUrl: "http://127.0.0.1:9", conversation: { id: "conv-1" } }),
    });
    assert.equal(teamsRes.status, 403, "Expected fail-closed 403 for unconfigured Teams webhook");

    // Wired Gap-Closure HTTP -> Core RPC endpoints
    const cronProp = await af(`/api/cron`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ schedule_text: "every weekday 9am send summary on telegram" }),
    });
    assert.equal(cronProp.status, 200);
    const cronPropJson = await cronProp.json();
    assert.equal(cronPropJson.data.job.status, "pending_confirmation");

    const usageRes = await af(`/api/usage`);
    assert.equal(usageRes.status, 200);
    assert.equal((await usageRes.json()).ok, true);

    const projRes = await af(`/api/projects`);
    assert.equal(projRes.status, 200);
    assert.equal((await projRes.json()).ok, true);

    const nudgesRes = await af(`/api/memory/nudges`);
    assert.equal(nudgesRes.status, 200);
    assert.equal((await nudgesRes.json()).ok, true);

    const voiceStRes = await af(`/api/voice/status`);
    assert.equal(voiceStRes.status, 200);
    assert.equal((await voiceStRes.json()).ok, true);

    // Non-loopback host bind without a token must be refused (blank token is refused everywhere)
    assert.throws(() => startGateway({ host: "0.0.0.0", port: 0, aroHome: tmpHome, token: "" }), /ARO_GATEWAY_TOKEN/);

    // Rate limiting on /api/approval (15/min -> 16th returns 429 with Retry-After)
    let hit429 = false;
    let retryAfter = "";
    for (let i = 0; i < 16; i += 1) {
      const r = await af(`/api/approval`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ request_id: `req-${i}`, approved: false }),
      });
      if (r.status === 429) {
        hit429 = true;
        retryAfter = r.headers.get("retry-after") || "";
        break;
      }
    }
    assert.equal(hit429, true, "Expected /api/approval to rate-limit after 15 requests/min");
    assert.ok(Number(retryAfter) > 0, "Expected Retry-After header on 429");
  } finally {
    gw.stop();
    fs.rmSync(tmpHome, { recursive: true, force: true });
  }
});
