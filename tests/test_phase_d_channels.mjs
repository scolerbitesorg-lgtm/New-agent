import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { chunkText } from "../gateway/src/channel_sdk.ts";
import { buildExtendedAdapters } from "../gateway/src/channels_extra.ts";
import { startGateway } from "../gateway/src/index.ts";

// Gateway refuses to start without an owner token; tests supply a fixed one.
process.env.ARO_GATEWAY_TOKEN = "test-gateway-token-0123456789abcdef";

test("Phase D: chunkText splits long replies cleanly", () => {
  const txt = ("word ".repeat(300)).trim();
  const parts = chunkText(txt, 200);
  assert.ok(parts.length >= 7);
  for (const p of parts) assert.ok(p.length <= 200);
});

test("Phase D: all 8 new ChannelAdapters fail closed, verify auth before core, reject spoof, and send chunked", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-ch-d-"));
  const received = [];
  const fakeOut = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      received.push({ url: req.url, body: raw });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end("{}");
    });
  });
  await new Promise((r) => fakeOut.listen(0, "127.0.0.1", r));
  const outBase = `http://127.0.0.1:${fakeOut.address().port}`;

  const envBackup = { ...process.env };
  const secretKeys = [
    "WEBCHAT_WEBHOOK_SECRET", "MATRIX_AS_TOKEN", "MATRIX_HOMESERVER", "MATTERMOST_WEBHOOK_TOKEN",
    "IRC_BRIDGE_SECRET", "GOOGLE_CHAT_VERIFICATION_TOKEN", "LINE_CHANNEL_SECRET", "NEXTCLOUD_TALK_SECRET",
    "TWITCH_EVENTSUB_SECRET",
  ];
  for (const k of secretKeys) delete process.env[k];

  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  const coreCalls = [];
  const origCall = gw.core.call.bind(gw.core);
  gw.core.call = (cmd, payload, timeoutMs) => {
    coreCalls.push({ cmd, payload });
    return origCall(cmd, payload, timeoutMs);
  };

  try {
    await new Promise((r) => gw.server.once("listening", r));
    const base = `http://127.0.0.1:${gw.server.address().port}`;
    const AUTH = { Authorization: `Bearer ${gw.token}` };
    await new Promise((r) => setTimeout(r, 700));

    // 1. ALL 8 adapters return 403 disabled when unconfigured and NEVER reach core
    const allIds = ["webchat", "matrix", "mattermost", "irc", "google_chat", "line", "nextcloud_talk", "twitch"];
    for (const id of allIds) {
      const r = await fetch(`${base}/webhooks/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: "spoof", sender_id: "owner" }),
      });
      assert.equal(r.status, 403, `Expected 403 for unconfigured ${id}`);
    }
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 0);

    // 2. Configure secrets & verify wrong/unsigned -> 401 (never reaches core), valid -> reaches core (403 sender not allow-listed)
    process.env.WEBCHAT_WEBHOOK_SECRET = "wc-sec";
    process.env.MATRIX_AS_TOKEN = "mx-tok";
    process.env.MATRIX_HOMESERVER = outBase;
    process.env.MATTERMOST_WEBHOOK_TOKEN = "mm-tok";
    process.env.MATTERMOST_INCOMING_WEBHOOK_URL = `${outBase}/mm`;
    process.env.IRC_BRIDGE_SECRET = "irc-sec";
    process.env.GOOGLE_CHAT_VERIFICATION_TOKEN = "gc-tok";
    process.env.LINE_CHANNEL_SECRET = "ln-sec";
    process.env.NEXTCLOUD_TALK_SECRET = "nc-sec";
    process.env.TWITCH_EVENTSUB_SECRET = "tw-sec";

    const bodies = {
      webchat: JSON.stringify({ sender_id: "u1", text: "hi" }),
      matrix: JSON.stringify({ sender: "@u1:ex", room_id: "!r:ex", content: { body: "hi" } }),
      mattermost: JSON.stringify({ user_id: "u1", text: "hi", channel_id: "c1" }),
      irc: JSON.stringify({ nick: "u1", text: "hi", channel: "#aro" }),
      google_chat: JSON.stringify({ message: { text: "hi", sender: { name: "u1" }, space: { name: "s1" } } }),
      line: JSON.stringify({ events: [{ type: "message", message: { text: "hi" }, source: { userId: "u1" } }] }),
      nextcloud_talk: JSON.stringify({ actor: { id: "u1" }, object: { content: "hi" }, target: { id: "rm1" } }),
      twitch: JSON.stringify({ event: { chatter_user_id: "u1", broadcaster_user_id: "b1", message: { text: "hi" } } }),
    };

    // Unsigned MUST return 401 and never reach core
    for (const id of allIds) {
      const r = await fetch(`${base}/webhooks/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: bodies[id],
      });
      assert.equal(r.status, 401, `Expected 401 for unsigned ${id}`);
    }
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 0);

    // Valid signatures pass auth, then get fail-closed 403 at channels_core allow-list (sender u1 not allowed)
    const nowIso = new Date().toISOString();
    const twId = "tw-msg-1";
    const validHeaders = {
      webchat: { "x-aro-webhook-secret": "wc-sec" },
      matrix: { Authorization: "Bearer mx-tok" },
      mattermost: { Authorization: "Token mm-tok" },
      irc: { "x-aro-webhook-secret": "irc-sec" },
      google_chat: { Authorization: "Bearer gc-tok" },
      line: { "x-line-signature": crypto.createHmac("sha256", "ln-sec").update(bodies.line).digest("base64") },
      nextcloud_talk: {
        "x-nextcloud-talk-random": "rnd123",
        "x-nextcloud-talk-signature": crypto.createHmac("sha256", "nc-sec").update("rnd123" + bodies.nextcloud_talk).digest("hex"),
      },
      twitch: {
        "twitch-eventsub-message-id": twId,
        "twitch-eventsub-message-timestamp": nowIso,
        "twitch-eventsub-message-signature": "sha256=" + crypto.createHmac("sha256", "tw-sec").update(twId + nowIso + bodies.twitch).digest("hex"),
      },
    };
    for (const id of allIds) {
      const r = await fetch(`${base}/webhooks/${id}`, {
        method: "POST",
        headers: { "Content-Type": "application/json", ...validHeaders[id] },
        body: bodies[id],
      });
      assert.equal(r.status, 403, `Expected allow-list 403 after valid auth for ${id}`);
      assert.equal((await r.json()).error, "Sender blocked or awaiting pairing");
    }
    assert.equal(coreCalls.filter((c) => c.cmd === "channel_inbound").length, 8);

    // Outbound chunked send through Mattermost adapter hits fake server
    const reg = buildExtendedAdapters();
    const mmRes = await reg.get("mattermost").send({ text: "x".repeat(4500), target: "c1" });
    assert.equal(mmRes.ok, true);
    assert.equal(mmRes.chunks, 2);
    assert.equal(received.length, 2);

    // /api/channels exposes extended adapters honestly
    const chList = await (await fetch(`${base}/api/channels`, { headers: AUTH })).json();
    assert.equal(chList.adapters.length, 8);
  } finally {
    gw.stop();
    fakeOut.close();
    for (const k of Object.keys(process.env)) {
      if (!(k in envBackup)) delete process.env[k];
    }
    Object.assign(process.env, envBackup);
  }
});
