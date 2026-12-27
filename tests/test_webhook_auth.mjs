import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { startGateway } from "../gateway/src/index.ts";

// Gateway refuses to start without an owner token; tests supply a fixed one.
process.env.ARO_GATEWAY_TOKEN = "test-gateway-token-0123456789abcdef";

function rawEd25519PubHex(publicKey) {
  const der = publicKey.export({ type: "spki", format: "der" });
  return der.subarray(der.length - 32).toString("hex");
}

test("Webhook authenticity: HMAC/Ed25519/shared-secret, fail-closed, replay, stale, oversize, spoof never reaches core", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-wh-auth-"));
  const savedEnv = {
    WHATSAPP_APP_SECRET: process.env.WHATSAPP_APP_SECRET,
    WHATSAPP_OWNER_TO: process.env.WHATSAPP_OWNER_TO,
    WHATSAPP_ALLOWED_NUMBERS: process.env.WHATSAPP_ALLOWED_NUMBERS,
    SLACK_SIGNING_SECRET: process.env.SLACK_SIGNING_SECRET,
    DISCORD_PUBLIC_KEY: process.env.DISCORD_PUBLIC_KEY,
    TEAMS_SHARED_SECRET: process.env.TEAMS_SHARED_SECRET,
  };

  delete process.env.WHATSAPP_APP_SECRET;
  delete process.env.SLACK_SIGNING_SECRET;
  delete process.env.DISCORD_PUBLIC_KEY;
  delete process.env.TEAMS_SHARED_SECRET;
  process.env.WHATSAPP_OWNER_TO = "919999000011";
  process.env.WHATSAPP_ALLOWED_NUMBERS = "919999000011";

  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  const coreCalls = [];
  const origCall = gw.core.call.bind(gw.core);
  gw.core.call = (cmd, payload, timeoutMs) => {
    coreCalls.push({ cmd, payload });
    return origCall(cmd, payload, timeoutMs);
  };

  try {
    await new Promise((resolve) => gw.server.once("listening", resolve));
    const base = `http://127.0.0.1:${gw.server.address().port}`;
    await new Promise((r) => setTimeout(r, 700));

    // 1. Unconfigured channels MUST return 403 (disabled) and never reach core
    for (const ep of ["/webhooks/whatsapp", "/webhooks/slack", "/webhooks/discord", "/webhooks/teams"]) {
      const r = await fetch(`${base}${ep}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ entry: [{ changes: [{ value: { messages: [{ from: "919999000011", text: { body: "/status" } }] } }] }] }),
      });
      assert.equal(r.status, 403, `Expected 403 disabled for unconfigured ${ep}`);
    }
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 0);

    // 2. WhatsApp: HMAC-SHA256 verification, spoof rejection, replay rejection, valid accepted
    const waSecret = "wa-test-secret-xyz";
    process.env.WHATSAPP_APP_SECRET = waSecret;
    const waPayload = JSON.stringify({
      entry: [{ changes: [{ value: { messages: [{ from: "919999000011", text: { body: "/status" } }] } }] }],
    });
    // Missing signature with spoofed owner sender_id -> 401, never reaches core
    let r = await fetch(`${base}/webhooks/whatsapp`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: waPayload,
    });
    assert.equal(r.status, 401);
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 0);
    // Wrong signature -> 401
    r = await fetch(`${base}/webhooks/whatsapp`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Hub-Signature-256": "sha256=" + "0".repeat(64) },
      body: waPayload,
    });
    assert.equal(r.status, 401);
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 0);
    // Valid signature -> 200 and reaches core
    const waSig = "sha256=" + crypto.createHmac("sha256", waSecret).update(waPayload).digest("hex");
    r = await fetch(`${base}/webhooks/whatsapp`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Hub-Signature-256": waSig },
      body: waPayload,
    });
    assert.equal(r.status, 200);
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 1);
    // Replay of identical signed WhatsApp payload -> idempotent 200 ACK, work NOT repeated
    r = await fetch(`${base}/webhooks/whatsapp`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Hub-Signature-256": waSig },
      body: waPayload,
    });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).duplicate, true);
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 1, "duplicate must not reach core again");

    // 3. Slack: v0 signing secret + 5-min timestamp freshness + replay
    const slackSecret = "slack-test-secret-abc";
    process.env.SLACK_SIGNING_SECRET = slackSecret;
    const slackBody = JSON.stringify({ type: "url_verification", challenge: "chal-ok" });
    const nowSec = Math.floor(Date.now() / 1000);
    const oldTs = String(nowSec - 600);
    const oldSig = "v0=" + crypto.createHmac("sha256", slackSecret).update(`v0:${oldTs}:${slackBody}`).digest("hex");
    // Stale > 5 min -> 401
    r = await fetch(`${base}/webhooks/slack`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Slack-Request-Timestamp": oldTs, "X-Slack-Signature": oldSig },
      body: slackBody,
    });
    assert.equal(r.status, 401);
    // Valid fresh Slack signature -> 200
    const ts = String(nowSec);
    const slSig = "v0=" + crypto.createHmac("sha256", slackSecret).update(`v0:${ts}:${slackBody}`).digest("hex");
    r = await fetch(`${base}/webhooks/slack`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Slack-Request-Timestamp": ts, "X-Slack-Signature": slSig },
      body: slackBody,
    });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).challenge, "chal-ok");
    // Replay -> 401
    r = await fetch(`${base}/webhooks/slack`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Slack-Request-Timestamp": ts, "X-Slack-Signature": slSig },
      body: slackBody,
    });
    assert.equal(r.status, 401);

    // 4. Discord: Ed25519 signature verification
    const { publicKey, privateKey } = crypto.generateKeyPairSync("ed25519");
    process.env.DISCORD_PUBLIC_KEY = rawEd25519PubHex(publicKey);
    const discBody = JSON.stringify({ type: 1 });
    const dTs = String(Math.floor(Date.now() / 1000));
    const badDiscSig = crypto.sign(null, Buffer.from(`${dTs}{"type":9}`), privateKey).toString("hex");
    r = await fetch(`${base}/webhooks/discord`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Signature-Timestamp": dTs, "X-Signature-Ed25519": badDiscSig },
      body: discBody,
    });
    assert.equal(r.status, 401);
    const goodDiscSig = crypto.sign(null, Buffer.from(`${dTs}${discBody}`), privateKey).toString("hex");
    r = await fetch(`${base}/webhooks/discord`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Signature-Timestamp": dTs, "X-Signature-Ed25519": goodDiscSig },
      body: discBody,
    });
    assert.equal(r.status, 200);
    assert.equal((await r.json()).type, 1);
    // Replay -> 401
    r = await fetch(`${base}/webhooks/discord`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Signature-Timestamp": dTs, "X-Signature-Ed25519": goodDiscSig },
      body: discBody,
    });
    assert.equal(r.status, 401);

    // 5. Teams: shared secret header + replay
    process.env.TEAMS_SHARED_SECRET = "teams-shared-999";
    const teamsBody = JSON.stringify({ text: "hello", from: { id: "stranger" } });
    // Missing -> 401
    r = await fetch(`${base}/webhooks/teams`, { method: "POST", headers: { "Content-Type": "application/json" }, body: teamsBody });
    assert.equal(r.status, 401);
    // Valid secret but sender not allow-listed -> reaches core and gets 403 sender blocked
    r = await fetch(`${base}/webhooks/teams`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-aro-webhook-secret": "teams-shared-999", "x-aro-webhook-nonce": "n-1" },
      body: teamsBody,
    });
    assert.equal(r.status, 403);
    assert.equal((await r.json()).error, "Sender blocked or awaiting pairing");
    // Replay same nonce -> 401
    r = await fetch(`${base}/webhooks/teams`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "x-aro-webhook-secret": "teams-shared-999", "x-aro-webhook-nonce": "n-1" },
      body: teamsBody,
    });
    assert.equal(r.status, 401);

    // 6. Oversize payload (> 256 KiB) -> 413
    const huge = JSON.stringify({ pad: "x".repeat(300 * 1024) });
    r = await fetch(`${base}/webhooks/whatsapp`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: huge,
    });
    assert.equal(r.status, 413);
  } finally {
    gw.stop();
    for (const [k, v] of Object.entries(savedEnv)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
});
