import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";

import { startGateway } from "../gateway/src/index.ts";

// Gateway refuses to start without an owner token; tests supply a fixed one.
process.env.ARO_GATEWAY_TOKEN = "test-gateway-token-0123456789abcdef";

function connectWs(port, token = "") {
  return new Promise((resolve, reject) => {
    const key = crypto.randomBytes(16).toString("base64");
    const socket = net.createConnection({ host: "127.0.0.1", port }, () => {
      socket.write(
        `GET /ws HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nAuthorization: Bearer ${token}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: ${key}\r\nSec-WebSocket-Version: 13\r\n\r\n`,
      );
    });
    let upgraded = false;
    let buf = Buffer.alloc(0);
    const events = [];
    const waiters = [];
    const pushEvent = (ev) => {
      events.push(ev);
      for (let i = waiters.length - 1; i >= 0; i--) {
        if (waiters[i].pred(ev)) {
          const w = waiters.splice(i, 1)[0];
          w.resolve(ev);
        }
      }
    };
    socket.on("data", (chunk) => {
      buf = Buffer.concat([buf, chunk]);
      if (!upgraded) {
        const idx = buf.indexOf("\r\n\r\n");
        if (idx === -1) return;
        upgraded = true;
        buf = buf.subarray(idx + 4);
        resolve({
          socket,
          events,
          waitForEvent: (pred, timeoutMs = 8000) => {
            const hit = events.find(pred);
            if (hit) return Promise.resolve(hit);
            return new Promise((res, rej) => {
              const t = setTimeout(() => rej(new Error("WS waitForEvent timeout")), timeoutMs);
              waiters.push({
                pred,
                resolve: (ev) => {
                  clearTimeout(t);
                  res(ev);
                },
              });
            });
          },
          close: () => {
            socket.destroy();
          },
        });
      }
      while (buf.length >= 2) {
        const b1 = buf[1];
        let len = b1 & 0x7f;
        let off = 2;
        if (len === 126) {
          if (buf.length < 4) return;
          len = buf.readUInt16BE(2);
          off = 4;
        } else if (len === 127) {
          if (buf.length < 10) return;
          len = Number(buf.readBigUInt64BE(2));
          off = 10;
        }
        if (buf.length < off + len) return;
        const payload = buf.subarray(off, off + len).toString("utf8");
        buf = buf.subarray(off + len);
        try {
          pushEvent(JSON.parse(payload));
        } catch {
          // ignore non-JSON frames
        }
      }
    });
    socket.on("error", reject);
  });
}

function startFakeOpenAI(turnHandler) {
  const srv = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      const body = JSON.parse(raw || "{}");
      const content = turnHandler(body.messages || []);
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ choices: [{ message: { content } }] }));
    });
  });
  return new Promise((resolve) => srv.listen(0, "127.0.0.1", () => resolve(srv)));
}

test("Fix 1: Gateway approver wiring (a) no client fast-deny (b) WS approve (c) WS deny->alt (d) WS disconnect cancels", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-apr-ws-"));
  let phase = "a";
  const llm = await startFakeOpenAI((messages) => {
    const joined = messages.map((m) => String(m.content || "")).join("\n");
    if (joined.includes("needs owner approval") || joined.includes("no approver")) {
      return JSON.stringify({ action: "finish", summary: "DENIED_ALT_DONE" });
    }
    if (joined.includes("Tool 'shell' succeeded")) {
      return JSON.stringify({ action: "finish", summary: "APPROVED_EXEC_DONE" });
    }
    // Use python3 (requires owner approval when not AST-allowed or bash -c)
    return JSON.stringify({ action: "tool", tool: "shell", args: { command: "rm -f non_existent_demo_file" } });
  });

  const savedCustom = process.env.ARO_CUSTOM_PROVIDERS_JSON;
  const savedKey = process.env.FAKE_LLM_KEY;
  const savedTgTok = process.env.TELEGRAM_BOT_TOKEN;
  const savedTgChat = process.env.TELEGRAM_OWNER_CHAT_ID;
  delete process.env.TELEGRAM_BOT_TOKEN;
  delete process.env.TELEGRAM_OWNER_CHAT_ID;
  process.env.FAKE_LLM_KEY = "sk-fake-local";
  process.env.ARO_CUSTOM_PROVIDERS_JSON = JSON.stringify([
    { name: "fakelocal", base_url: `http://127.0.0.1:${llm.address().port}/v1`, model: "m1", env_key: "FAKE_LLM_KEY", tier: "fast" },
    { name: "fakelocal_h", base_url: `http://127.0.0.1:${llm.address().port}/v1`, model: "m1", env_key: "FAKE_LLM_KEY", tier: "heavy" },
  ]);

  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  try {
    await new Promise((r) => gw.server.once("listening", r));
    const port = gw.server.address().port;
    const base = `http://127.0.0.1:${port}`;
    const af = (p, o = {}) => fetch(`${base}${p}`, { ...o, headers: { ...(o.headers || {}), Authorization: `Bearer ${gw.token}` } });
    await new Promise((r) => setTimeout(r, 800));
    await gw.core.call("status"); // warm up SQLite/skills/self_check before timing fast-deny

    // (a) No WS/Telegram approver -> approval denied in under 3s!
    const t0 = Date.now();
    const resA = await gw.core.call("run_task", { goal: "Run phase a" }, 15000);
    assert.ok(Date.now() - t0 < 5000, `Expected fast deny <5s (vs 120s hang), took ${Date.now() - t0}ms`);
    assert.equal(resA.summary, "DENIED_ALT_DONE");

    // (b) Connect WS client -> approval_request arrives -> POST /api/approval approve -> continues!
    const ws1 = await connectWs(port, gw.token);
    await new Promise((r) => setTimeout(r, 200));
    const pB = gw.core.call("run_task", { goal: "Run phase b" }, 15000);
    const reqEvB = await ws1.waitForEvent((e) => e.type === "approval_request");
    const aprB = await af(`/api/approval`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: reqEvB.request_id, approved: true }),
    });
    assert.equal(aprB.status, 200);
    const resB = await pB;
    assert.equal(resB.summary, "APPROVED_EXEC_DONE");

    // (c) Deny -> agent pivots to alternative
    const pC = gw.core.call("run_task", { goal: "Run phase c" }, 15000);
    const reqEvC = await ws1.waitForEvent((e) => e.type === "approval_request" && e.request_id !== reqEvB.request_id);
    await af(`/api/approval`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ request_id: reqEvC.request_id, approved: false }),
    });
    const resC = await pC;
    assert.equal(resC.summary, "DENIED_ALT_DONE");

    // (d) Disconnect WS client during wait -> resolves denied immediately!
    const pD = gw.core.call("run_task", { goal: "Run phase d" }, 15000);
    await ws1.waitForEvent((e) => e.type === "approval_request" && e.request_id !== reqEvB.request_id && e.request_id !== reqEvC.request_id);
    const tD = Date.now();
    ws1.close();
    const resD = await pD;
    assert.ok(Date.now() - tD < 3000, `Disconnect cancel too slow: ${Date.now() - tD}ms`);
    assert.equal(resD.summary, "DENIED_ALT_DONE");
    void phase;
  } finally {
    gw.stop();
    llm.close();
    if (savedCustom === undefined) delete process.env.ARO_CUSTOM_PROVIDERS_JSON;
    else process.env.ARO_CUSTOM_PROVIDERS_JSON = savedCustom;
    if (savedKey === undefined) delete process.env.FAKE_LLM_KEY;
    else process.env.FAKE_LLM_KEY = savedKey;
    if (savedTgTok !== undefined) process.env.TELEGRAM_BOT_TOKEN = savedTgTok;
    if (savedTgChat !== undefined) process.env.TELEGRAM_OWNER_CHAT_ID = savedTgChat;
  }
});

test("Fix 1: Telegram approver path with fake Bot API server approves round-trip", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-apr-tg-"));
  let sentReqId = "";
  let sentCallback = false;
  const tgSrv = http.createServer((req, res) => {
    let raw = "";
    req.on("data", (c) => (raw += c));
    req.on("end", () => {
      res.writeHead(200, { "Content-Type": "application/json" });
      if (req.url.includes("/sendMessage")) {
        const b = JSON.parse(raw || "{}");
        const cb = b?.reply_markup?.inline_keyboard?.[0]?.[0]?.callback_data || "";
        if (cb.startsWith("apr:1:")) sentReqId = cb.slice(6);
        res.end(JSON.stringify({ ok: true, result: {} }));
        return;
      }
      if (req.url.includes("/getUpdates")) {
        if (sentReqId && !sentCallback) {
          sentCallback = true;
          res.end(JSON.stringify({
            ok: true,
            result: [{
              update_id: 1,
              callback_query: { id: "cb1", from: { id: 777 }, message: { chat: { id: 777 } }, data: `apr:1:${sentReqId}` },
            }],
          }));
          return;
        }
        res.end(JSON.stringify({ ok: true, result: [] }));
        return;
      }
      res.end(JSON.stringify({ ok: true, result: {} }));
    });
  });
  await new Promise((r) => tgSrv.listen(0, "127.0.0.1", r));

  const llm = await startFakeOpenAI((messages) => {
    const joined = messages.map((m) => String(m.content || "")).join("\n");
    if (joined.includes("Tool 'shell' succeeded")) return JSON.stringify({ action: "finish", summary: "TG_APPROVED_DONE" });
    if (joined.includes("needs owner approval")) return JSON.stringify({ action: "finish", summary: "TG_DENIED" });
    return JSON.stringify({ action: "tool", tool: "shell", args: { command: "rm -f non_existent_tg_file" } });
  });

  const envBak = {
    TELEGRAM_API_BASE: process.env.TELEGRAM_API_BASE,
    TELEGRAM_BOT_TOKEN: process.env.TELEGRAM_BOT_TOKEN,
    TELEGRAM_OWNER_CHAT_ID: process.env.TELEGRAM_OWNER_CHAT_ID,
    FAKE_LLM_KEY: process.env.FAKE_LLM_KEY,
    ARO_CUSTOM_PROVIDERS_JSON: process.env.ARO_CUSTOM_PROVIDERS_JSON,
  };
  process.env.TELEGRAM_API_BASE = `http://127.0.0.1:${tgSrv.address().port}`;
  process.env.TELEGRAM_BOT_TOKEN = "123:fake";
  process.env.TELEGRAM_OWNER_CHAT_ID = "777";
  process.env.FAKE_LLM_KEY = "sk-fake-local";
  process.env.ARO_CUSTOM_PROVIDERS_JSON = JSON.stringify([
    { name: "fakelocal", base_url: `http://127.0.0.1:${llm.address().port}/v1`, model: "m1", env_key: "FAKE_LLM_KEY", tier: "fast" },
    { name: "fakelocal_h", base_url: `http://127.0.0.1:${llm.address().port}/v1`, model: "m1", env_key: "FAKE_LLM_KEY", tier: "heavy" },
  ]);

  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  try {
    await new Promise((r) => gw.server.once("listening", r));
    await new Promise((r) => setTimeout(r, 900));
    const res = await gw.core.call("run_task", { goal: "Run telegram approval" }, 15000);
    assert.equal(res.summary, "TG_APPROVED_DONE");
    assert.ok(sentReqId.startsWith("apr-"), "Expected approval button sent to fake Telegram");
  } finally {
    gw.stop();
    tgSrv.close();
    llm.close();
    for (const [k, v] of Object.entries(envBak)) {
      if (v === undefined) delete process.env[k];
      else process.env[k] = v;
    }
  }
});
