import assert from "node:assert/strict";
import http from "node:http";
import test from "node:test";

import { ChannelHub } from "../gateway/src/channels.ts";
import { TelegramBridge } from "../gateway/src/telegram.ts";

test("E1: Telegram official Bot API approval round-trip, live-view link guard, and owner allow-list", async () => {
  const calls = [];
  const srv = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      calls.push({ url: req.url, body: JSON.parse(raw || "{}") });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ ok: true }));
    });
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const apiBase = `http://127.0.0.1:${srv.address().port}`;

  const approvals = [];
  const tg = new TelegramBridge(
    "fake-bot-tok",
    "12345",
    {
      onGoal: async () => {},
      onCommand: async () => "ok",
      onApproval: async (id, approved) => { approvals.push({ id, approved }); },
    },
    apiBase,
  );
  try {
    // Live-view link MUST reject URL containing token
    await assert.rejects(() => tg.sendLiveViewLink("https://aro.example.com/live?token=secret"));
    await tg.sendLiveViewLink("https://aro.example.com/live", "Live browser ready");
    assert.ok(calls.some((c) => c.url.endsWith("/sendMessage") && c.body.reply_markup?.inline_keyboard?.[0]?.[0]?.url === "https://aro.example.com/live"));

    // Approval request + unauthorized chat ignored + authorized callback succeeds
    await tg.sendApprovalRequest("req-1", "shell", "Delete file", { command: "rm x" });
    await tg.handleUpdate({ callback_query: { id: "cb-bad", message: { chat: { id: 99999 } }, data: "apr:1:req-1" } });
    assert.equal(approvals.length, 0);
    await tg.handleUpdate({ callback_query: { id: "cb-ok", message: { chat: { id: 12345 } }, data: "apr:1:req-1" } });
    assert.deepEqual(approvals, [{ id: "req-1", approved: true }]);
    assert.ok(calls.some((c) => c.url.endsWith("/answerCallbackQuery") && c.body.text === "Approved"));
  } finally {
    srv.close();
  }
});

test("E2: WhatsApp Cloud API sends only to allow-listed number (blocks mass/unapproved)", async () => {
  const hits = [];
  const srv = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      hits.push({ url: req.url, auth: req.headers.authorization, body: JSON.parse(raw || "{}") });
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ messages: [{ id: "wamid.1" }] }));
    });
  });
  await new Promise((r) => srv.listen(0, "127.0.0.1", r));
  const base = `http://127.0.0.1:${srv.address().port}`;

  process.env.WHATSAPP_TOKEN = "wa-test-tok";
  process.env.WHATSAPP_PHONE_ID = "100200300";
  process.env.WHATSAPP_OWNER_TO = "919876543210";
  process.env.WHATSAPP_ALLOWED_NUMBERS = "919876543210";
  process.env.WHATSAPP_API_BASE = base;

  const hub = new ChannelHub();
  try {
    const blocked = await hub.send("whatsapp", { text: "spam", target: "911111111111" });
    assert.equal(blocked.ok, false);
    assert.match(blocked.detail, /allow-list/i);
    assert.equal(hits.length, 0);

    const ok = await hub.send("whatsapp", { text: "Namaste owner", target: "919876543210" });
    assert.equal(ok.ok, true);
    assert.equal(hits.length, 1);
    assert.equal(hits[0].url, "/100200300/messages");
    assert.equal(hits[0].body.messaging_product, "whatsapp");
  } finally {
    delete process.env.WHATSAPP_TOKEN;
    delete process.env.WHATSAPP_PHONE_ID;
    delete process.env.WHATSAPP_OWNER_TO;
    delete process.env.WHATSAPP_ALLOWED_NUMBERS;
    delete process.env.WHATSAPP_API_BASE;
    srv.close();
  }
});
