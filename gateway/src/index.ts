import crypto from "node:crypto";
import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { fileURLToPath } from "node:url";

import { buildAgentCard, ChannelHub, speakLocal } from "./channels.ts";
import { buildExtendedAdapters } from "./channels_extra.ts";
import { CoreClient } from "./core_client.ts";
import { CronScheduler } from "./cron.ts";
import { TelegramBridge } from "./telegram.ts";
import {
  PayloadTooLargeError,
  readRawBody,
  ReplayCache,
  verifyDiscordWebhook,
  verifySharedSecretWebhook,
  verifySlackWebhook,
  verifyWhatsAppWebhook,
} from "./webhook_auth.ts";
import { WebSocketHub } from "./ws.ts";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const REPO_ROOT = path.resolve(__dirname, "../..");
const WEBUI_DIR = path.join(REPO_ROOT, "webui");

function loadDotenv(envPath: string): void {
  if (!fs.existsSync(envPath)) return;
  for (const raw of fs.readFileSync(envPath, "utf8").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || !line.includes("=")) continue;
    const idx = line.indexOf("=");
    const key = line.slice(0, idx).trim();
    const val = line.slice(idx + 1).trim().replace(/^["']|["']$/g, "");
    if (key && !(key in process.env)) {
      process.env[key] = val;
    }
  }
}

loadDotenv(path.join(REPO_ROOT, ".env"));

const HOST = process.env.ARO_HOST || "127.0.0.1";
const PORT = Number(process.env.ARO_PORT || "18789");
// Fail-closed: the gateway refuses to start without an owner-supplied token.
// Resolved inside startGateway so tests and embedders can pass one per instance.
let GATEWAY_TOKEN = "";
const MIN_TOKEN_LEN = 16;
const SESSION_TTL_MS = 7 * 24 * 60 * 60 * 1000;
const sessions = new Map<string, number>();
const IDLE_MINUTES = Number(process.env.ARO_IDLE_UPGRADE_MINUTES || "15");
const CSP_POLICY =
  "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; " +
  "connect-src 'self' ws: wss:; object-src 'none'; base-uri 'none'";

const MIME_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".json": "application/json; charset=utf-8",
  ".png": "image/png",
  ".svg": "image/svg+xml",
};

function readJsonBody(req: http.IncomingMessage): Promise<Record<string, unknown>> {
  return new Promise((resolve, reject) => {
    let raw = "";
    req.on("data", (chunk: Buffer) => {
      raw += chunk.toString("utf8");
      if (raw.length > 2_000_000) reject(new Error("Payload too large"));
    });
    req.on("end", () => {
      if (!raw.trim()) return resolve({});
      try {
        resolve(JSON.parse(raw) as Record<string, unknown>);
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

function sendJson(res: http.ServerResponse, status: number, data: unknown): void {
  res.writeHead(status, { "Content-Type": "application/json; charset=utf-8" });
  res.end(JSON.stringify(data));
}

function parseCookies(header: string | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  if (!header) return out;
  for (const part of header.split(";")) {
    const idx = part.indexOf("=");
    if (idx > 0) {
      out[part.slice(0, idx).trim()] = decodeURIComponent(part.slice(idx + 1).trim());
    }
  }
  return out;
}

function tokenEq(a: string, b: string): boolean {
  const ba = Buffer.from(a, "utf8");
  const bb = Buffer.from(b, "utf8");
  if (ba.length === 0 || ba.length !== bb.length) return false;
  return crypto.timingSafeEqual(ba, bb);
}

function createSession(): string {
  const now = Date.now();
  for (const [k, exp] of sessions) {
    if (exp <= now) sessions.delete(k);
  }
  if (sessions.size >= 64) {
    const oldest = sessions.keys().next().value;
    if (oldest !== undefined) sessions.delete(oldest);
  }
  const sid = crypto.randomBytes(32).toString("hex");
  sessions.set(sid, now + SESSION_TTL_MS);
  return sid;
}

function validSession(sid: string | undefined): boolean {
  if (!sid) return false;
  const exp = sessions.get(sid);
  if (exp === undefined) return false;
  if (exp <= Date.now()) {
    sessions.delete(sid);
    return false;
  }
  return true;
}

function isAuthorized(req: http.IncomingMessage): boolean {
  const auth = req.headers.authorization || "";
  if (auth.startsWith("Bearer ") && tokenEq(auth.slice("Bearer ".length).trim(), GATEWAY_TOKEN)) return true;
  // Never accept tokens in URL query strings — Authorization header or HttpOnly session cookie only.
  // The cookie carries an opaque server-side session id, never the gateway token itself.
  const cookies = parseCookies(req.headers.cookie);
  return validSession(cookies.aro_session);
}

/** Resolve a path and return it only when it is a real file inside `root` (symlinks included). */
function resolveInside(root: string, candidate: string): string | null {
  if (!candidate) return null;
  let realRoot: string;
  try {
    realRoot = fs.realpathSync(path.resolve(root));
  } catch {
    return null;
  }
  let realTarget: string;
  try {
    realTarget = fs.realpathSync(path.resolve(candidate));
  } catch {
    return null;
  }
  if (realTarget !== realRoot && !realTarget.startsWith(realRoot + path.sep)) return null;
  try {
    if (!fs.statSync(realTarget).isFile()) return null;
  } catch {
    return null;
  }
  return realTarget;
}

export function startGateway(opts?: { host?: string; port?: number; aroHome?: string; token?: string }) {
  const host = opts?.host || HOST;
  const port = opts?.port ?? PORT;
  const isLoopback = host === "127.0.0.1" || host === "localhost" || host === "::1";
  const configuredToken = String(opts?.token ?? process.env.ARO_GATEWAY_TOKEN ?? "").trim();
  if (!configuredToken) {
    throw new Error(
      "Refusing to start ARO Gateway: ARO_GATEWAY_TOKEN is not set. " +
        "Set it in .env (for example `openssl rand -hex 24`) so /api, /ws and /preview are never open.",
    );
  }
  if (configuredToken.length < MIN_TOKEN_LEN) {
    throw new Error(
      `Refusing to start ARO Gateway: ARO_GATEWAY_TOKEN is shorter than ${MIN_TOKEN_LEN} characters. ` +
        "Use a random token such as `openssl rand -hex 24`.",
    );
  }
  GATEWAY_TOKEN = configuredToken;
  const core = new CoreClient(REPO_ROOT, opts?.aroHome);
  const wsHub = new WebSocketHub();
  const channels = new ChannelHub();
  const extendedAdapters = buildExtendedAdapters();
  const webhookReplay = new ReplayCache();
  let activeTasks = 0;

  // Per-IP sliding-window rate limiter for task, approval, login, and A2A endpoints
  const rateBuckets: Map<string, number[]> = new Map();
  function allowRate(req: http.IncomingMessage, bucket: string, maxReqs: number, windowMs: number): boolean {
    const ip = req.socket.remoteAddress || "local";
    const key = `${ip}:${bucket}`;
    const now = Date.now();
    const hits = (rateBuckets.get(key) || []).filter((ts) => now - ts < windowMs);
    if (hits.length >= maxReqs) {
      rateBuckets.set(key, hits);
      return false;
    }
    hits.push(now);
    rateBuckets.set(key, hits);
    return true;
  }

  const cron = new CronScheduler({
    idleMinutes: IDLE_MINUTES,
    isBusy: () => activeTasks > 0,
    onRunGoal: async (goal) => {
      await runTask(goal);
    },
    onIdleUpgrade: async () => {
      const res = await core.call("upgrade", {}, 120000);
      wsHub.broadcast({ type: "upgrade_result", data: res });
    },
  });

  const telegram = new TelegramBridge(
    process.env.TELEGRAM_BOT_TOKEN || "",
    process.env.TELEGRAM_OWNER_CHAT_ID || "",
    {
      onGoal: async (goal) => {
        const res = (await runTask(goal)) as { status?: string; summary?: string };
        await telegram.sendMessage(`[${String(res.status || "done").toUpperCase()}] ${res.summary || ""}`);
      },
      onCommand: async (cmd) => {
        if (cmd === "/status") {
          const st = await core.call("status");
          return JSON.stringify(st, null, 2).slice(0, 3800);
        }
        if (cmd === "/upgrade") {
          const res = await core.call("upgrade", {}, 120000);
          return JSON.stringify(res, null, 2);
        }
        if (cmd === "/rollback") {
          const res = await core.call("rollback");
          return JSON.stringify(res, null, 2);
        }
        return "Commands: /status, /upgrade, /rollback, or send any task directly.";
      },
      onApproval: async (requestId, approved) => {
        await core.call("resolve_approval", { request_id: requestId, approved });
      },
    },
  );

  async function runTask(goal: string, replyTo = ""): Promise<unknown> {
    cron.touchActivity();
    activeTasks += 1;
    try {
      return await core.call("run_task", { goal, reply_to: replyTo }, 960_000);
    } finally {
      activeTasks = Math.max(0, activeTasks - 1);
      cron.touchActivity();
    }
  }

  function pushApproverStatus(): void {
    const via: string[] = [];
    if (wsHub.size() > 0) via.push("ws");
    if (telegram.isEnabled()) via.push("telegram");
    void core.call("set_approver_status", { connected: via.length > 0, via }).catch(() => {});
  }

  wsHub.onChange = () => pushApproverStatus();

  core.on("event", (ev: Record<string, unknown>) => {
    wsHub.broadcast(ev);
    if (ev.type === "ready") {
      pushApproverStatus();
      return;
    }
    if (ev.type === "notify") {
      void telegram.sendMessage(String(ev.message || ""));
      if (typeof ev.screenshot === "string" && ev.screenshot) {
        void telegram.sendScreenshot(ev.screenshot, String(ev.message || "ARO"));
      }
    } else if (ev.type === "approval_request") {
      void telegram.sendApprovalRequest(
        String(ev.request_id || ""),
        String(ev.tool || ""),
        String(ev.reason || ""),
        ev.args,
      );
    }
  });

  const server = http.createServer(async (req, res) => {
    const reqUrl = new URL(req.url || "/", `http://${req.headers.host || "localhost"}`);
    const pathname = reqUrl.pathname;

    if (pathname === "/.well-known/agent.json" && req.method === "GET") {
      return sendJson(res, 200, buildAgentCard(`http://${req.headers.host || `${host}:${port}`}`));
    }

    if (pathname === "/a2a" && req.method === "POST") {
      if (!isAuthorized(req)) return sendJson(res, 401, { error: "Unauthorized" });
      try {
        const rpc = await readJsonBody(req);
        const method = String(rpc.method || "");
        const params = (rpc.params || {}) as Record<string, unknown>;
        if (method === "tasks/send") {
          const goal = String(params.goal || params.message || "").trim();
          const result = await runTask(goal);
          return sendJson(res, 200, { jsonrpc: "2.0", id: rpc.id ?? null, result });
        }
        return sendJson(res, 400, { jsonrpc: "2.0", id: rpc.id ?? null, error: { code: -32601, message: `Unknown method: ${method}` } });
      } catch (err) {
        return sendJson(res, 500, { error: err instanceof Error ? err.message : String(err) });
      }
    }

    // Phone-friendly Deliverable Preview Link (/preview/<filename>)
    if (pathname.startsWith("/preview/") && req.method === "GET") {
      if (!isAuthorized(req)) {
        return sendJson(res, 401, { error: "Unauthorized" });
      }
      const rawName = decodeURIComponent(pathname.slice("/preview/".length));
      const cleanName = path.basename(rawName);
      const st = (await core.call("status")) as { home?: string };
      const artifactsDir = path.join(path.resolve(st.home || opts?.aroHome || process.cwd()), "artifacts");
      const target = resolveInside(artifactsDir, path.join(artifactsDir, cleanName));
      if (!target) {
        res.writeHead(404);
        res.end("Preview not found");
        return;
      }
      const ext = path.extname(target).toLowerCase();
      if (ext === ".md") {
        const md = fs.readFileSync(target, "utf8").replace(/[&<>]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;" }[c]!));
        res.writeHead(200, {
          "Content-Type": "text/html; charset=utf-8",
          "Content-Security-Policy": CSP_POLICY,
          "X-Content-Type-Options": "nosniff",
        });
        res.end(`<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><style>body{font-family:system-ui;background:#0b0f14;color:#e6edf3;padding:16px;line-height:1.6}pre{white-space:pre-wrap;background:#121821;padding:14px;border-radius:8px}</style></head><body><h3>${cleanName}</h3><pre>${md}</pre></body></html>`);
        return;
      }
      const previewMime: Record<string, string> = {
        ".html": "text/html; charset=utf-8",
        ".pdf": "application/pdf",
        ".png": "image/png",
        ".wav": "audio/wav",
        ".mp3": "audio/mpeg",
        ".ogg": "audio/ogg",
        ".csv": "text/plain; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".json": "application/json; charset=utf-8",
      };
      res.writeHead(200, { "Content-Type": previewMime[ext] || "application/octet-stream" });
      fs.createReadStream(target).pipe(res);
      return;
    }

    // Bidirectional Channel Webhooks (WhatsApp, Slack, Discord)
    if (pathname === "/webhooks/whatsapp" && req.method === "GET") {
      const mode = reqUrl.searchParams.get("hub.mode");
      const token = reqUrl.searchParams.get("hub.verify_token");
      const challenge = reqUrl.searchParams.get("hub.challenge") || "";
      if (mode === "subscribe" && token && token === (process.env.WHATSAPP_VERIFY_TOKEN || "")) {
        res.writeHead(200, { "Content-Type": "text/plain" });
        res.end(challenge);
        return;
      }
      return sendJson(res, 403, { error: "Verification failed" });
    }
    if (pathname === "/webhooks/whatsapp" && req.method === "POST") {
      let rawBody: Buffer;
      try {
        rawBody = await readRawBody(req);
      } catch (err) {
        return sendJson(res, err instanceof PayloadTooLargeError ? 413 : 400, { error: String(err instanceof Error ? err.message : err) });
      }
      const auth = verifyWhatsAppWebhook(req, rawBody, webhookReplay);
      if (!auth.ok) return sendJson(res, auth.status, { ok: false, error: auth.error });
      if (auth.duplicate) {
        // Authentic retry of an already-handled delivery: acknowledge, do not re-run it.
        return sendJson(res, 200, { ok: true, duplicate: true });
      }
      let body: Record<string, unknown>;
      try {
        body = rawBody.length ? (JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>) : {};
      } catch {
        return sendJson(res, 400, { ok: false, error: "Invalid JSON payload" });
      }
      const entry = (body.entry as Array<{ changes?: Array<{ value?: { messages?: Array<{ from?: string; text?: { body?: string } }> } }> }>) || [];
      const msg = entry[0]?.changes?.[0]?.value?.messages?.[0];
      const text = msg?.text?.body?.trim() || "";
      const from = msg?.from || "";
      if (text && from) {
        const gate = (await core.call("channel_inbound", { channel: "whatsapp", sender_id: from, text }).catch(() => ({ accepted: false }))) as { accepted?: boolean; slash?: boolean; reply?: string };
        if (gate.slash && gate.reply) {
          await channels.send("whatsapp", { text: gate.reply, target: from }).catch(() => {});
        } else if (gate.accepted) {
          void runTask(text).then(async (out) => {
            const summary = String((out as { summary?: string })?.summary || "");
            if (summary) await channels.send("whatsapp", { text: summary, target: from });
          }).catch(() => {});
        } else {
          return sendJson(res, 403, { ok: false, error: "Sender blocked or awaiting pairing" });
        }
      }
      return sendJson(res, 200, { ok: true, received: Boolean(text) });
    }
    if (pathname === "/webhooks/slack" && req.method === "POST") {
      let rawBody: Buffer;
      try {
        rawBody = await readRawBody(req);
      } catch (err) {
        return sendJson(res, err instanceof PayloadTooLargeError ? 413 : 400, { error: String(err instanceof Error ? err.message : err) });
      }
      const auth = verifySlackWebhook(req, rawBody, webhookReplay);
      if (!auth.ok) return sendJson(res, auth.status, { ok: false, error: auth.error });
      let body: Record<string, unknown>;
      try {
        body = rawBody.length ? (JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>) : {};
      } catch {
        return sendJson(res, 400, { ok: false, error: "Invalid JSON payload" });
      }
      if (body.type === "url_verification") {
        return sendJson(res, 200, { challenge: body.challenge });
      }
      const ev = (body.event || {}) as { type?: string; text?: string; user?: string; channel?: string; bot_id?: string };
      if (ev.type === "message" && ev.text && !ev.bot_id) {
        const sender = String(ev.user || "");
        const gate = (await core.call("channel_inbound", { channel: "slack", sender_id: sender, text: ev.text, is_group: true }).catch(() => ({ accepted: false }))) as { accepted?: boolean; slash?: boolean; reply?: string };
        if (gate.slash && gate.reply) {
          await channels.send("slack", { text: gate.reply, target: ev.channel }).catch(() => {});
        } else if (gate.accepted) {
          void runTask(ev.text).then(async (out) => {
            const summary = String((out as { summary?: string })?.summary || "");
            if (summary) await channels.send("slack", { text: summary, target: ev.channel });
          }).catch(() => {});
        } else {
          return sendJson(res, 403, { ok: false, error: "Sender blocked or awaiting pairing" });
        }
      }
      return sendJson(res, 200, { ok: true, accepted: Boolean(ev.text && !ev.bot_id), channel: ev.channel || "" });
    }
    if (pathname === "/webhooks/discord" && req.method === "POST") {
      let rawBody: Buffer;
      try {
        rawBody = await readRawBody(req);
      } catch (err) {
        return sendJson(res, err instanceof PayloadTooLargeError ? 413 : 400, { error: String(err instanceof Error ? err.message : err) });
      }
      const auth = verifyDiscordWebhook(req, rawBody, webhookReplay);
      if (!auth.ok) return sendJson(res, auth.status, { ok: false, error: auth.error });
      let body: Record<string, unknown>;
      try {
        body = rawBody.length ? (JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>) : {};
      } catch {
        return sendJson(res, 400, { ok: false, error: "Invalid JSON payload" });
      }
      if (body.type === 1) return sendJson(res, 200, { type: 1 }); // Discord PING
      const content = String(body.content || "").trim();
      const channelId = String(body.channel_id || "").trim();
      const sender = String((body.author as { id?: string } | undefined)?.id || "");
      if (content) {
        const gate = (await core.call("channel_inbound", { channel: "discord", sender_id: sender, text: content, is_group: true }).catch(() => ({ accepted: false }))) as { accepted?: boolean; slash?: boolean; reply?: string };
        if (gate.slash && gate.reply) {
          await channels.send("discord", { text: gate.reply, target: channelId || undefined }).catch(() => {});
        } else if (gate.accepted) {
          void runTask(content).then(async (out) => {
            const summary = String((out as { summary?: string })?.summary || "");
            if (summary) await channels.send("discord", { text: summary, target: channelId || undefined });
          }).catch(() => {});
        } else {
          return sendJson(res, 403, { ok: false, error: "Sender blocked or awaiting pairing" });
        }
      }
      return sendJson(res, 200, { ok: true, accepted: Boolean(content), channel_id: channelId });
    }
    if (pathname === "/webhooks/teams" && req.method === "POST") {
      let rawBody: Buffer;
      try {
        rawBody = await readRawBody(req);
      } catch (err) {
        return sendJson(res, err instanceof PayloadTooLargeError ? 413 : 400, { error: String(err instanceof Error ? err.message : err) });
      }
      const auth = verifySharedSecretWebhook(req, rawBody, webhookReplay, "teams", "TEAMS_SHARED_SECRET");
      if (!auth.ok) return sendJson(res, auth.status, { ok: false, error: auth.error });
      let body: Record<string, unknown>;
      try {
        body = rawBody.length ? (JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>) : {};
      } catch {
        return sendJson(res, 400, { ok: false, error: "Invalid JSON payload" });
      }
      const text = String(body.text || "").trim();
      const sender = String((body.from as { id?: string } | undefined)?.id || "");
      const serviceUrl = String(body.serviceUrl || "");
      const convId = String((body.conversation as { id?: string } | undefined)?.id || "");
      const replyUrl = serviceUrl && convId ? `${serviceUrl.replace(/\/$/, "")}/v3/conversations/${convId}/activities` : undefined;
      if (text) {
        const gate = (await core.call("channel_inbound", { channel: "teams", sender_id: sender, text }).catch(() => ({ accepted: false }))) as { accepted?: boolean; slash?: boolean; reply?: string };
        if (gate.slash && gate.reply) {
          await channels.send("teams", { text: gate.reply, target: replyUrl }).catch(() => {});
        } else if (gate.accepted) {
          void runTask(text).then(async (out) => {
            const summary = String((out as { summary?: string })?.summary || "");
            if (summary) await channels.send("teams", { text: summary, target: replyUrl });
          }).catch(() => {});
        } else {
          return sendJson(res, 403, { ok: false, error: "Sender blocked or awaiting pairing" });
        }
      }
      return sendJson(res, 200, { ok: true, accepted: Boolean(text), conversation_id: convId });
    }

    // Generic authenticated webhook pipeline for Phase D3 ChannelAdapter plugins
    if (pathname.startsWith("/webhooks/") && req.method === "POST") {
      const chId = pathname.slice("/webhooks/".length).toLowerCase();
      const adapter = extendedAdapters.get(chId);
      if (adapter) {
        let rawBody: Buffer;
        try {
          rawBody = await readRawBody(req);
        } catch (err) {
          return sendJson(res, err instanceof PayloadTooLargeError ? 413 : 400, { error: String(err instanceof Error ? err.message : err) });
        }
        const auth = adapter.verifyInbound(req, rawBody, webhookReplay);
        if (!auth.ok) return sendJson(res, auth.status, { ok: false, error: auth.error });
        let body: Record<string, unknown>;
        try {
          body = rawBody.length ? (JSON.parse(rawBody.toString("utf8")) as Record<string, unknown>) : {};
        } catch {
          return sendJson(res, 400, { ok: false, error: "Invalid JSON payload" });
        }
        const msg = adapter.normalize(body, req);
        if (!msg) return sendJson(res, 200, { ok: true, accepted: false });
        const gate = (await core.call("channel_inbound", {
          channel: msg.channel,
          sender_id: msg.senderId,
          text: msg.text,
          is_group: Boolean(msg.isGroup),
          group_id: msg.groupId || "",
          reply_to_bot: msg.replyToBot || "",
        }).catch(() => ({ accepted: false }))) as { accepted?: boolean; slash?: boolean; reply?: string };
        if (gate.slash && gate.reply) {
          await adapter.send({ text: gate.reply, target: msg.target }).catch(() => {});
          return sendJson(res, 200, { ok: true, slash: true });
        }
        if (!gate.accepted) {
          return sendJson(res, 403, { ok: false, error: "Sender blocked or awaiting pairing" });
        }
        return sendJson(res, 200, { ok: true, accepted: true, channel: msg.channel });
      }
    }

    if (pathname === "/api/login" && req.method === "POST") {
      try {
        if (!allowRate(req, "login", 10, 60_000)) {
          return sendJson(res, 429, { error: "Too many login attempts; retry shortly" });
        }
        const body = await readJsonBody(req);
        const supplied = String(body.token || "");
        if (tokenEq(supplied, GATEWAY_TOKEN)) {
          const sid = createSession();
          res.writeHead(200, {
            "Content-Type": "application/json; charset=utf-8",
            "Set-Cookie": `aro_session=${sid}; HttpOnly; SameSite=Strict; Path=/`,
          });
          res.end(JSON.stringify({ ok: true }));
          return;
        }
        return sendJson(res, 401, { error: "Invalid token" });
      } catch (err) {
        return sendJson(res, 400, { error: err instanceof Error ? err.message : String(err) });
      }
    }

    if (pathname.startsWith("/api/")) {
      if (!isAuthorized(req)) {
        return sendJson(res, 401, { error: "Unauthorized" });
      }
      try {
        if (pathname === "/api/health" && req.method === "GET") {
          return sendJson(res, 200, { ok: true, wsClients: wsHub.size(), activeTasks });
        }
        if (pathname === "/api/status" && req.method === "GET") {
          const data = await core.call("status");
          return sendJson(res, 200, { ok: true, data, cron: cron.listJobs(), channels: channels.listChannels() });
        }
        if (pathname === "/api/channels" && req.method === "GET") {
          return sendJson(res, 200, { ok: true, channels: channels.listChannels(), adapters: extendedAdapters.list() });
        }
        if (pathname === "/api/channels/send" && req.method === "POST") {
          const body = await readJsonBody(req);
          const out = await channels.send(String(body.channel || ""), {
            text: String(body.text || ""),
            target: body.target ? String(body.target) : undefined,
          });
          return sendJson(res, out.ok ? 200 : 400, out);
        }
        if (pathname === "/api/voice/speak" && req.method === "POST") {
          const body = await readJsonBody(req);
          const st = (await core.call("status")) as { home?: string };
          const artifactsDir = path.join(st.home || opts?.aroHome || "", "artifacts");
          const outName = `voice_${Date.now()}.wav`;
          const outPath = path.join(artifactsDir, outName);
          const out = speakLocal(String(body.text || ""), String(body.lang || "hi"), outPath);
          return sendJson(res, 200, {
            ok: true,
            ...out,
            preview_url: out.file ? `/preview/${outName}` : "",
          });
        }
        if (pathname === "/api/task" && req.method === "POST") {
          if (!allowRate(req, "task", 20, 60_000)) {
            res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "10" });
            res.end(JSON.stringify({ error: "Too many task requests; retry shortly" }));
            return;
          }
          const body = await readJsonBody(req);
          const goal = String(body.goal || "").trim();
          const replyTo = typeof body.reply_to === "string" ? body.reply_to.trim().slice(0, 1200) : "";
          if (!goal) return sendJson(res, 400, { error: "Missing goal" });
          void runTask(goal, replyTo).catch((err) => wsHub.broadcast({ type: "error", error: String(err) }));
          return sendJson(res, 202, { ok: true, queued: true });
        }
        if (pathname === "/api/stop" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("stop", { task_id: String(body.task_id || "") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/steer" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("steer", {
            task_id: String(body.task_id || ""),
            message: String(body.message || ""),
          });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/approval" && req.method === "POST") {
          if (!allowRate(req, "approval", 15, 60_000)) {
            res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "10" });
            res.end(JSON.stringify({ error: "Too many approval requests; retry shortly" }));
            return;
          }
          const body = await readJsonBody(req);
          const data = await core.call("resolve_approval", {
            request_id: body.request_id,
            approved: Boolean(body.approved),
          });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/markdown" && req.method === "GET") {
          const data = await core.call("read_markdown");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/markdown" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("write_markdown", body);
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/vault" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("vault_set", body);
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/cron" && req.method === "POST") {
          const body = await readJsonBody(req);
          if (body.deleteId) {
            return sendJson(res, 200, { ok: true, removed: cron.removeJob(String(body.deleteId)) });
          }
          if (body.schedule_text) {
            const data = await core.call("cron_propose", {
              schedule_text: String(body.schedule_text),
              delivery_target: String(body.delivery_target || "webui"),
            });
            return sendJson(res, 200, { ok: true, data });
          }
          if (body.confirmId) {
            const data = await core.call("cron_confirm", { job_id: String(body.confirmId) });
            return sendJson(res, 200, { ok: true, data });
          }
          const job = cron.addJob(
            String(body.name || "Scheduled Task"),
            Number(body.intervalSec || 3600),
            String(body.goal || ""),
          );
          return sendJson(res, 200, { ok: true, job });
        }
        if (pathname === "/api/cron" && req.method === "GET") {
          const data = await core.call("cron_list");
          return sendJson(res, 200, { ok: true, jobs: data, legacy_interval: cron.listJobs() });
        }
        if (pathname === "/api/projects" && req.method === "GET") {
          const data = await core.call("project_list");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/projects" && req.method === "POST") {
          const body = await readJsonBody(req);
          const action = String(body.action || "create").toLowerCase();
          const data = await core.call(action === "use" ? "project_use" : "project_create", {
            name: String(body.name || ""),
            model_preset: String(body.model_preset || ""),
          });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/kb/query" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("kb_query", { query: String(body.query || "") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/session_search" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("session_search", { query: String(body.query || "") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/usage" && req.method === "GET") {
          const data = await core.call("usage");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/memory/nudges" && req.method === "GET") {
          const data = await core.call("memory_nudges", { action: "list" });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/memory/nudges" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("memory_nudges", { action: String(body.action || "list") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/rules" && req.method === "GET") {
          const data = await core.call("rules_pending");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/rules" && req.method === "POST") {
          const body = await readJsonBody(req);
          const action = String(body.action || "").toLowerCase();
          if (action === "approve") {
            const data = await core.call("rule_approve", { rule_id: String(body.rule_id || "") });
            return sendJson(res, 200, { ok: true, data });
          }
          if (action === "reject") {
            const data = await core.call("rule_reject", { rule_id: String(body.rule_id || "") });
            return sendJson(res, 200, { ok: true, data });
          }
          return sendJson(res, 400, { ok: false, error: "Use action=approve or action=reject" });
        }
        if (pathname === "/api/tools" && req.method === "GET") {
          const data = await core.call("tools_list");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/tools" && req.method === "POST") {
          const body = await readJsonBody(req);
          const action = String(body.action || "").toLowerCase();
          if (action === "enable" || action === "disable") {
            const data = await core.call(action === "enable" ? "tools_enable" : "tools_disable", {
              toolset: String(body.toolset || ""),
              scope: String(body.scope || "global"),
              name: String(body.name || ""),
            });
            return sendJson(res, 200, { ok: true, data });
          }
          return sendJson(res, 400, { ok: false, error: "Use action=enable or action=disable" });
        }
        if (pathname === "/api/trace" && req.method === "GET") {
          const tid = path.basename(reqUrl.searchParams.get("task_id") || "");
          const st = (await core.call("status")) as { home?: string };
          const traceFile = path.join(st.home || opts?.aroHome || "", "trace", `${tid}.jsonl`);
          if (!tid || !fs.existsSync(traceFile)) {
            return sendJson(res, 404, { ok: false, error: "Trace not found" });
          }
          const lines = fs.readFileSync(traceFile, "utf8").split(/\r?\n/).filter(Boolean).map((l) => {
            try { return JSON.parse(l); } catch { return { raw: l }; }
          });
          return sendJson(res, 200, { ok: true, task_id: tid, events: lines });
        }
        if (pathname === "/api/bots" && req.method === "GET") {
          const data = await core.call("bots_list");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/bots" && req.method === "POST") {
          const body = await readJsonBody(req);
          const action = String(body.action || "create").toLowerCase();
          if (action === "enable" || action === "disable") {
            const data = await core.call("bot_toggle", { name: String(body.name || ""), enabled: action === "enable" });
            return sendJson(res, 200, { ok: true, data });
          }
          const data = await core.call("bot_create", {
            name: String(body.name || ""),
            persona: String(body.persona || ""),
            model_preset: String(body.model_preset || ""),
            toolsets: Array.isArray(body.toolsets) ? body.toolsets : undefined,
          });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/voice/status" && req.method === "GET") {
          const data = await core.call("voice_status");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/blackboard" && req.method === "GET") {
          const data = await core.call("blackboard_read", {
            goal_id: reqUrl.searchParams.get("goal_id") || "",
            kind: reqUrl.searchParams.get("kind") || "",
            scope: reqUrl.searchParams.get("scope") || "",
            limit: Number(reqUrl.searchParams.get("limit") || "40"),
          });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/dag" && req.method === "POST") {
          if (!allowRate(req, "task", 20, 60_000)) {
            res.writeHead(429, { "Content-Type": "application/json", "Retry-After": "10" });
            res.end(JSON.stringify({ error: "Too many task requests; retry shortly" }));
            return;
          }
          const body = await readJsonBody(req);
          const nodes = Array.isArray(body.nodes) ? body.nodes : [];
          if (!nodes.length) return sendJson(res, 400, { error: "Missing nodes array" });
          const data = await core.call("run_dag", {
            goal_id: String(body.goal_id || ""),
            nodes,
            max_llm_calls: Number(body.max_llm_calls || 24),
            max_parallel: Number(body.max_parallel || 3),
            require_tests_passed: Boolean(body.require_tests_passed),
          }, 960_000);
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/inventory" && req.method === "GET") {
          const data = await core.call("max_inventory");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/prompt" && req.method === "GET") {
          const data = await core.call("max_prompt_read");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/prompt" && req.method === "POST") {
          const body = await readJsonBody(req);
          const content = String(body.content || "");
          if (!content.trim()) return sendJson(res, 400, { ok: false, error: "Prompt content cannot be empty" });
          try {
            const data = await core.call("max_prompt_edit", {
              content,
              reason: String(body.reason || "Owner edit via Web UI"),
              approved: Boolean(body.approved),
            });
            return sendJson(res, 200, { ok: true, data });
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            return sendJson(res, msg.toLowerCase().includes("approval") ? 403 : 400, { ok: false, error: msg });
          }
        }
        if (pathname === "/api/max/audit" && req.method === "GET") {
          const limit = Math.min(200, Math.max(1, Number(reqUrl.searchParams.get("limit") || "25") || 25));
          const data = await core.call("max_audit", { limit });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/review" && req.method === "GET") {
          const data = await core.call("max_review");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/providers" && req.method === "GET") {
          const data = await core.call("max_provider_list");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/provider" && req.method === "POST") {
          const body = await readJsonBody(req);
          try {
            const data = await core.call("max_provider_add", {
              name: String(body.name || ""),
              base_url: String(body.base_url || ""),
              model: String(body.model || ""),
              api_key: String(body.api_key || ""),
              kind: String(body.kind || "openai_compat"),
              tier: String(body.tier || "fast"),
              env_key: String(body.env_key || ""),
              allow_local: Boolean(body.allow_local),
            });
            return sendJson(res, 200, { ok: true, data });
          } catch (err) {
            return sendJson(res, 400, { ok: false, error: err instanceof Error ? err.message : String(err) });
          }
        }
        if (pathname === "/api/max/provider/remove" && req.method === "POST") {
          const body = await readJsonBody(req);
          try {
            const data = await core.call("max_provider_remove", {
              name: String(body.name || ""),
              approved: Boolean(body.approved),
            });
            return sendJson(res, 200, { ok: true, data });
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            return sendJson(res, msg.toLowerCase().includes("approval") ? 403 : 400, { ok: false, error: msg });
          }
        }
        if (pathname === "/api/max/memory/dump" && req.method === "GET") {
          const data = await core.call("max_memory_dump");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/max/memory/delete" && req.method === "POST") {
          const body = await readJsonBody(req);
          try {
            const data = await core.call("max_memory_delete", {
              target: body.target ?? "",
              approved: Boolean(body.approved),
            });
            return sendJson(res, 200, { ok: true, data });
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            return sendJson(res, msg.toLowerCase().includes("approval") ? 403 : 400, { ok: false, error: msg });
          }
        }
        if (pathname === "/api/max/repo/absorb" && req.method === "POST") {
          const body = await readJsonBody(req);
          const source = String(body.source || "").trim();
          if (!source) return sendJson(res, 400, { ok: false, error: "Missing source URL or path" });
          try {
            const data = await core.call(
              "max_repo_absorb",
              {
                source,
                name: body.name ? String(body.name) : "",
                owner_approved: Boolean(body.owner_approved),
              },
              180_000,
            );
            return sendJson(res, 200, { ok: true, data });
          } catch (err) {
            const msg = err instanceof Error ? err.message : String(err);
            return sendJson(res, msg.toLowerCase().includes("approval") ? 403 : 400, { ok: false, error: msg });
          }
        }
        if (pathname === "/api/upgrade" && req.method === "POST") {
          const data = await core.call("upgrade", {}, 120000);
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/rollback" && req.method === "POST") {
          const data = await core.call("rollback");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/browser/takeover" && req.method === "POST") {
          const body = await readJsonBody(req);
          const action = String(body.action || "pause").toLowerCase() === "resume" ? "resume" : "pause";
          const data = await core.call("browser_takeover", { action, reason: body.reason || "owner_takeover" });
          return sendJson(res, 200, { ok: true, ...(data as object) });
        }
        if (pathname === "/api/browser/click" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("browser_click", { x: body.x, y: body.y });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/browser/type" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("browser_type", { text: String(body.text || "") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/browser/key" && req.method === "POST") {
          const body = await readJsonBody(req);
          const data = await core.call("browser_key", { key: String(body.key || "") });
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/browser/timeline" && req.method === "GET") {
          const data = await core.call("browser_timeline");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/heal/diagnose" && req.method === "GET") {
          const data = await core.call("heal_diagnose");
          return sendJson(res, 200, { ok: true, data });
        }
        if (pathname === "/api/artifact" && req.method === "GET") {
          const st = (await core.call("status")) as { latest_screenshot?: string; home?: string };
          const home = path.resolve(st.home || opts?.aroHome || process.cwd());
          const artifactsDir = path.join(home, "artifacts");
          const requested = reqUrl.searchParams.get("path") || st.latest_screenshot || "";
          const resolved = resolveInside(artifactsDir, requested);
          if (!resolved || path.extname(resolved).toLowerCase() !== ".png") {
            return sendJson(res, 404, { error: "No screenshot available" });
          }
          res.writeHead(200, { "Content-Type": "image/png", "X-Content-Type-Options": "nosniff" });
          fs.createReadStream(resolved).pipe(res);
          return;
        }
        return sendJson(res, 404, { error: "Unknown API route" });
      } catch (err) {
        return sendJson(res, 500, { error: err instanceof Error ? err.message : String(err) });
      }
    }

    // Serve Agent Zero-style Web UI static files
    const relPath = pathname === "/" ? "index.html" : pathname.replace(/^\/+/, "");
    const safePath = path.normalize(path.join(WEBUI_DIR, relPath));
    if (!safePath.startsWith(WEBUI_DIR) || !fs.existsSync(safePath) || fs.statSync(safePath).isDirectory()) {
      res.writeHead(404);
      res.end("Not Found");
      return;
    }
    const ext = path.extname(safePath);
    const headers: Record<string, string> = {
      "Content-Type": MIME_TYPES[ext] || "application/octet-stream",
      "X-Content-Type-Options": "nosniff",
    };
    if (ext === ".html") headers["Content-Security-Policy"] = CSP_POLICY;
    res.writeHead(200, headers);
    fs.createReadStream(safePath).pipe(res);
  });

  server.on("upgrade", (req, socket) => {
    const u = new URL(req.url || "/", "http://localhost");
    if (u.pathname === "/ws" && isAuthorized(req)) {
      wsHub.handleUpgrade(req, socket);
    } else {
      socket.write("HTTP/1.1 401 Unauthorized\r\n\r\n");
      socket.destroy();
    }
  });

  core.start();
  cron.start();
  telegram.start();

  server.listen(port, host, () => {
    console.log(`ARO Gateway listening at http://${host}:${port}`);
  });

  return {
    token: GATEWAY_TOKEN,
    server,
    core,
    cron,
    telegram,
    stop: () => {
      cron.stop();
      telegram.stop();
      core.stop();
      server.close();
    },
  };
}

if (import.meta.url === `file://${process.argv[1]}`) {
  const gw = startGateway();
  process.on("SIGINT", () => {
    gw.stop();
    process.exit(0);
  });
  process.on("SIGTERM", () => {
    gw.stop();
    process.exit(0);
  });
}
