/**
 * Live proof of the Telegram reply chain without messaging the owner.
 *
 *   Telegram update -> TelegramBridge.handleUpdate -> real ARO core (run_task, real LLM)
 *   -> outbound sendMessage (captured by a local stand-in for api.telegram.org)
 *
 * Run on a host with keys configured (the `aro` wrapper loads .env):
 *   node scripts/live_telegram_chain.mjs "Hii"
 */

import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { CoreClient } from "../gateway/src/core_client.ts";
import { TelegramBridge } from "../gateway/src/telegram.ts";

const repoRoot = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const goal = process.argv[2] || "Hii";
const ownerChatId = process.env.TELEGRAM_OWNER_CHAT_ID || "9170561451";

const calls = [];
const apiServer = http.createServer((req, res) => {
  let body = "";
  req.on("data", (chunk) => (body += chunk));
  req.on("end", () => {
    let parsed = {};
    try {
      parsed = JSON.parse(body || "{}");
    } catch {
      parsed = { raw: body };
    }
    calls.push({ method: String(req.url || "").split("/").pop(), body: parsed });
    res.writeHead(200, { "Content-Type": "application/json" });
    res.end(JSON.stringify({ ok: true, result: { message_id: calls.length } }));
  });
});
await new Promise((resolve) => apiServer.listen(0, "127.0.0.1", resolve));
const apiPort = apiServer.address().port;

const core = new CoreClient(repoRoot, process.env.ARO_HOME || path.join(repoRoot, "home"));
const ready = new Promise((resolve, reject) => {
  const timer = setTimeout(() => reject(new Error("core did not report ready in 60s")), 60000);
  core.on("event", (ev) => {
    if (ev?.type === "ready") {
      clearTimeout(timer);
      resolve();
    }
  });
});
core.start();
await ready;

let bridge;
bridge = new TelegramBridge(
  "test-token",
  ownerChatId,
  {
    onGoal: async (text) => {
      const res = await core.call("run_task", { goal: text }, 900000);
      const status = String(res?.status || "done").toUpperCase();
      const summary = String(res?.summary || "");
      await bridge.sendMessage(`[${status}] ${summary}`);
    },
    onCommand: async () => "Commands: /status, /upgrade, /rollback",
    onApproval: async () => {},
  },
  `http://127.0.0.1:${apiPort}`,
);

try {
  await bridge.handleUpdate({
    update_id: 900001,
    message: { chat: { id: Number(ownerChatId) }, text: goal },
  });
  const sent = calls.filter((c) => c.method === "sendMessage");
  assert.equal(sent.length, 1, "exactly one Telegram reply must be sent");
  const text = String(sent[0].body.text || "");
  assert.ok(text.startsWith("[DONE]"), `expected a DONE reply, got: ${text.slice(0, 200)}`);
  assert.ok(text.replace("[DONE]", "").trim().length > 0, "reply body must not be empty");
  console.log("TELEGRAM_CHAIN_OK");
  console.log("reply:", text.slice(0, 400));
} finally {
  bridge.stop();
  core.stop();
  await new Promise((resolve) => apiServer.close(resolve));
}
