import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import net from "node:net";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);

// The gateway refuses to start without an owner-supplied token. Prove the refusal
// first, then supply a token for the auth-behaviour tests.
delete process.env.ARO_GATEWAY_TOKEN;
delete process.env.WHATSAPP_APP_SECRET;
const TEST_TOKEN = "test-gateway-token-0123456789abcdef";
const { startGateway } = await import("../gateway/src/index.ts");
const { verifyWhatsAppWebhook, ReplayCache } = await import("../gateway/src/webhook_auth.ts");

function fakeReq(headers = {}) {
  return { headers: Object.fromEntries(Object.entries(headers).map(([k, v]) => [k.toLowerCase(), v])) };
}

test("1. Gateway REFUSES to start without ARO_GATEWAY_TOKEN, and /api, /ws and /preview refuse unauthenticated", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-sec-gw-"));

  assert.throws(
    () => startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome }),
    /ARO_GATEWAY_TOKEN is not set/,
    "blank token must refuse to start, not warn",
  );
  assert.throws(
    () => startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome, token: "short" }),
    /shorter than 16 characters/,
    "weak token must refuse to start",
  );

  process.env.ARO_GATEWAY_TOKEN = TEST_TOKEN;
  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  try {
    await new Promise((r) => gw.server.once("listening", r));
    const port = gw.server.address().port;
    const base = `http://127.0.0.1:${port}`;

    assert.equal(gw.token, TEST_TOKEN);

    const noAuth = await fetch(`${base}/api/status`);
    assert.equal(noAuth.status, 401, "unauthenticated /api/status must be refused");

    const badToken = await fetch(`${base}/api/status`, { headers: { Authorization: "Bearer nope" } });
    assert.equal(badToken.status, 401);

    const ok = await fetch(`${base}/api/health`, { headers: { Authorization: `Bearer ${gw.token}` } });
    assert.equal(ok.status, 200);

    const preview = await fetch(`${base}/preview/anything.md`);
    assert.equal(preview.status, 401, "unauthenticated /preview must be refused");

    // /ws upgrade without a credential must be rejected with 401
    const wsStatus = await new Promise((resolve, reject) => {
      const key = crypto.randomBytes(16).toString("base64");
      const sock = net.createConnection({ host: "127.0.0.1", port }, () => {
        sock.write(
          `GET /ws HTTP/1.1\r\nHost: 127.0.0.1:${port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n` +
            `Sec-WebSocket-Key: ${key}\r\nSec-WebSocket-Version: 13\r\n\r\n`,
        );
      });
      let buf = "";
      sock.on("data", (c) => {
        buf += c.toString("utf8");
        if (buf.includes("\r\n")) {
          sock.destroy();
          resolve(Number(buf.split(" ")[1]));
        }
      });
      sock.on("error", reject);
      setTimeout(() => {
        sock.destroy();
        reject(new Error("no response to unauthenticated WS upgrade"));
      }, 4000).unref();
    });
    assert.equal(wsStatus, 401);

    // The UI shell itself stays reachable (no data leaks without auth)
    const ui = await fetch(`${base}/`);
    assert.equal(ui.status, 200);
    const html = await ui.text();
    assert.ok(html.includes("render.js"), "UI must load the escaping render helpers");
    assert.match(ui.headers.get("content-security-policy") || "", /script-src 'self'/);
  } finally {
    gw.stop();
  }
});

test("2. Web UI render helpers escape tool/task output (no stored XSS)", () => {
  const R = require("../webui/render.js");
  const evil = `<img src=x onerror="alert(1)">`;
  assert.equal(R.esc(evil), "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;");

  const tasks = R.taskList([{ goal: evil, status: "running", task_id: evil, current_step: 1, depth: 0 }]);
  assert.ok(!tasks.includes("<img"), "task list must not contain live markup from the goal");
  assert.ok(tasks.includes("&lt;img"));

  const entry = R.timelineEntry({ step: 2, action: "click", target: `<script>steal()</script>`, result: evil, thumbnail_b64: `<svg onload=alert(1)>` });
  assert.ok(!entry.html.includes("<script>"));
  assert.ok(!entry.html.includes("<img"));
  assert.equal(entry.thumb, "", "non-base64 thumbnails must be dropped");

  const banner = R.approvalBanner({ tool: `<b>x</b>`, reason: evil });
  assert.ok(!banner.includes("<img"));
  assert.ok(banner.includes("&lt;b&gt;x&lt;/b&gt;"));

  // No unescaped interpolation of data into innerHTML remains in app.js
  const app = fs.readFileSync(new URL("../webui/app.js", import.meta.url), "utf8");
  const innerHtmlLines = app.split("\n").filter((l) => l.includes("innerHTML"));
  for (const line of innerHtmlLines) {
    assert.ok(
      !/\$\{(?!R\.esc|R\.|num|rendered)/.test(line),
      `innerHTML line interpolates an unescaped value: ${line.trim()}`,
    );
  }
});

test("3. /api/artifact serves only .png files inside the workspace artifacts dir", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-sec-art-"));
  const artifacts = path.join(tmpHome, "artifacts");
  fs.mkdirSync(artifacts, { recursive: true });
  const png = Buffer.from("89504e470d0a1a0a0000000d49484452", "hex");
  fs.writeFileSync(path.join(artifacts, "shot.png"), png);
  const outside = path.join(tmpHome, "outside.png");
  fs.writeFileSync(outside, png);
  try {
    fs.symlinkSync(outside, path.join(artifacts, "link.png"));
  } catch {
    /* symlinks may be unavailable; the direct path checks still run */
  }

  process.env.ARO_GATEWAY_TOKEN = TEST_TOKEN;
  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  try {
    await new Promise((r) => gw.server.once("listening", r));
    const base = `http://127.0.0.1:${gw.server.address().port}`;
    const AUTH = { Authorization: `Bearer ${gw.token}` };
    const get = (p) => fetch(`${base}${p}`, { headers: AUTH });

    const good = await get(`/api/artifact?path=${encodeURIComponent(path.join(artifacts, "shot.png"))}`);
    assert.equal(good.status, 200);
    assert.equal(good.headers.get("content-type"), "image/png");

    const passwd = await get(`/api/artifact?path=${encodeURIComponent("/etc/passwd")}`);
    assert.equal(passwd.status, 404, "/etc/passwd must never be served");

    const escaped = await get(`/api/artifact?path=${encodeURIComponent(outside)}`);
    assert.equal(escaped.status, 404, "png outside the artifacts dir must be refused");

    const viaLink = await get(`/api/artifact?path=${encodeURIComponent(path.join(artifacts, "link.png"))}`);
    assert.equal(viaLink.status, 404, "symlink escaping the artifacts dir must be refused");

    const traversal = await get(`/api/artifact?path=${encodeURIComponent(path.join(artifacts, "..", "outside.png"))}`);
    assert.equal(traversal.status, 404);
  } finally {
    gw.stop();
  }
});

test("4. WhatsApp retries are idempotent: authentic duplicate gets 200, work is not repeated", () => {
  const secret = "test-app-secret";
  const body = Buffer.from(JSON.stringify({ entry: [{ changes: [] }] }), "utf8");
  const sig = crypto.createHmac("sha256", secret).update(body).digest("hex");
  const hdrs = { "x-hub-signature-256": `sha256=${sig}` };
  const now = 1_800_000_000;

  const replay = new ReplayCache();
  const first = verifyWhatsAppWebhook(fakeReq(hdrs), body, replay, secret, now);
  assert.equal(first.ok, true);
  assert.equal(first.duplicate, undefined);

  const dup = verifyWhatsAppWebhook(fakeReq(hdrs), body, replay, secret, now);
  assert.equal(dup.ok, true, "an authentic retry must be acknowledged, never 401");
  assert.equal(dup.status, 200);
  assert.equal(dup.duplicate, true);

  // A different payload with a valid signature is not a duplicate
  const other = Buffer.from(JSON.stringify({ entry: [{ changes: [{ v: 2 }] }] }), "utf8");
  const otherSig = crypto.createHmac("sha256", secret).update(other).digest("hex");
  const fresh = verifyWhatsAppWebhook(fakeReq({ "x-hub-signature-256": `sha256=${otherSig}` }), other, replay, secret, now);
  assert.equal(fresh.ok, true);
  assert.equal(fresh.duplicate, undefined);

  // Forged signature is still rejected outright
  const forged = verifyWhatsAppWebhook(fakeReq({ "x-hub-signature-256": `sha256=${"0".repeat(64)}` }), body, replay, secret, now);
  assert.equal(forged.ok, false);
  assert.equal(forged.status, 401);
});

test("5. Session cookie carries an opaque session id, never the gateway token", async () => {
  const tmpHome = fs.mkdtempSync(path.join(os.tmpdir(), "aro-sec-cookie-"));
  process.env.ARO_GATEWAY_TOKEN = TEST_TOKEN;
  const gw = startGateway({ host: "127.0.0.1", port: 0, aroHome: tmpHome });
  try {
    await new Promise((r) => gw.server.once("listening", r));
    const base = `http://127.0.0.1:${gw.server.address().port}`;

    const bad = await fetch(`${base}/api/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: "wrong" }),
    });
    assert.equal(bad.status, 401);

    const login = await fetch(`${base}/api/login`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token: gw.token }),
    });
    assert.equal(login.status, 200);
    const cookie = login.headers.get("set-cookie") || "";
    assert.match(cookie, /aro_session=[0-9a-f]{64}/, "cookie must be a 256-bit session id");
    assert.ok(!cookie.includes(gw.token), "gateway token must never be stored in the cookie");
    assert.match(cookie, /HttpOnly/);
    assert.match(cookie, /SameSite=Strict/);
    const sid = cookie.match(/aro_session=([0-9a-f]{64})/)[1];

    const viaCookie = await fetch(`${base}/api/health`, { headers: { Cookie: `aro_session=${sid}` } });
    assert.equal(viaCookie.status, 200);

    const tokenAsCookie = await fetch(`${base}/api/health`, { headers: { Cookie: `aro_session=${gw.token}` } });
    assert.equal(tokenAsCookie.status, 401, "the raw token must not work as a session cookie");

    const forged = await fetch(`${base}/api/health`, { headers: { Cookie: `aro_session=${"0".repeat(64)}` } });
    assert.equal(forged.status, 401);
  } finally {
    gw.stop();
  }
});
