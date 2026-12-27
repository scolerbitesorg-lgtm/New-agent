import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import { ChannelHub } from "../gateway/src/channels.ts";

test("ChannelHub sends outbound replies over real HTTP to Discord, Slack, and Teams endpoints", async () => {
  const received = [];
  const srv = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      received.push({ url: req.url, auth: req.headers.authorization, body: JSON.parse(raw || "{}") });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
    });
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${srv.address().port}`;

  process.env.DISCORD_BOT_TOKEN = "disc-test-token";
  process.env.DISCORD_API_BASE = base;
  process.env.SLACK_BOT_TOKEN = "slack-test-token";
  process.env.SLACK_API_BASE = base;

  const hub = new ChannelHub();
  try {
    const d = await hub.send("discord", { text: "Namaste Discord", target: "chan-99" });
    assert.equal(d.ok, true);
    const s = await hub.send("slack", { text: "Namaste Slack", target: "C12345" });
    assert.equal(s.ok, true);
    const t = await hub.send("teams", { text: "Namaste Teams", target: `${base}/v3/conversations/c1/activities` });
    assert.equal(t.ok, true);

    assert.equal(received.length, 3);
    assert.equal(received[0].url, "/channels/chan-99/messages");
    assert.equal(received[0].auth, "Bot disc-test-token");
    assert.equal(received[1].url, "/chat.postMessage");
    assert.equal(received[1].body.channel, "C12345");
    assert.equal(received[2].url, "/v3/conversations/c1/activities");
    assert.equal(received[2].body.text, "Namaste Teams");
  } finally {
    delete process.env.DISCORD_BOT_TOKEN;
    delete process.env.DISCORD_API_BASE;
    delete process.env.SLACK_BOT_TOKEN;
    delete process.env.SLACK_API_BASE;
    srv.close();
  }
});
