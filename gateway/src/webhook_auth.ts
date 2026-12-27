import crypto from "node:crypto";
import type http from "node:http";

export const MAX_WEBHOOK_BYTES = 256 * 1024;
export const MAX_REPLAY_WINDOW_SEC = 300;
const MAX_NONCE_CACHE = 4096;

// Ed25519 raw 32-byte public key SPKI DER prefix (RFC 8410)
const ED25519_SPKI_PREFIX = Buffer.from("302a300506032b6570032100", "hex");

export class ReplayCache {
  private readonly seen = new Map<string, number>();

  checkAndMark(key: string, nowMs = Date.now(), ttlMs = MAX_REPLAY_WINDOW_SEC * 1000): boolean {
    this.prune(nowMs);
    if (this.seen.has(key)) return false;
    if (this.seen.size >= MAX_NONCE_CACHE) {
      const oldest = this.seen.keys().next().value;
      if (oldest !== undefined) this.seen.delete(oldest);
    }
    this.seen.set(key, nowMs + ttlMs);
    return true;
  }

  private prune(nowMs: number): void {
    for (const [k, exp] of this.seen) {
      if (exp <= nowMs) this.seen.delete(k);
    }
  }
}

export class PayloadTooLargeError extends Error {
  constructor(maxBytes: number) {
    super(`Webhook payload exceeds ${maxBytes} bytes`);
    this.name = "PayloadTooLargeError";
  }
}

export function readRawBody(req: http.IncomingMessage, maxBytes = MAX_WEBHOOK_BYTES): Promise<Buffer> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    let total = 0;
    let aborted = false;
    req.on("data", (chunk: Buffer) => {
      if (aborted) return;
      total += chunk.length;
      if (total > maxBytes) {
        aborted = true;
        reject(new PayloadTooLargeError(maxBytes));
        return;
      }
      chunks.push(chunk);
    });
    req.on("end", () => {
      if (!aborted) resolve(Buffer.concat(chunks));
    });
    req.on("error", (err) => {
      if (!aborted) reject(err);
    });
  });
}

function timingSafeEqHexOrUtf8(a: string, b: string, isHex = false): boolean {
  const bufA = Buffer.from(a, isHex ? "hex" : "utf8");
  const bufB = Buffer.from(b, isHex ? "hex" : "utf8");
  if (bufA.length === 0 || bufA.length !== bufB.length) return false;
  return crypto.timingSafeEqual(bufA, bufB);
}

function headerStr(req: http.IncomingMessage, name: string): string {
  const val = req.headers[name.toLowerCase()];
  if (Array.isArray(val)) return String(val[0] || "").trim();
  return String(val || "").trim();
}

export interface VerifyResult {
  ok: boolean;
  status: number;
  error?: string;
  /** Authentic but already-processed delivery: ACK idempotently, do not run the work twice. */
  duplicate?: boolean;
}

export function verifyWebhookTimestamp(tsRaw: string, nowSec = Math.floor(Date.now() / 1000)): boolean {
  if (!/^\d+$/.test(tsRaw)) return false;
  const ts = Number(tsRaw);
  if (!Number.isFinite(ts)) return false;
  return Math.abs(nowSec - ts) <= MAX_REPLAY_WINDOW_SEC;
}

export function verifyWhatsAppWebhook(
  req: http.IncomingMessage,
  rawBody: Buffer,
  replay: ReplayCache,
  secret = (process.env.WHATSAPP_APP_SECRET || "").trim(),
  nowSec = Math.floor(Date.now() / 1000),
): VerifyResult {
  if (!secret) {
    return { ok: false, status: 403, error: "WhatsApp inbound disabled: WHATSAPP_APP_SECRET not configured" };
  }
  const sigHeader = headerStr(req, "x-hub-signature-256");
  if (!sigHeader.startsWith("sha256=")) {
    return { ok: false, status: 401, error: "Missing or malformed X-Hub-Signature-256" };
  }
  const suppliedHex = sigHeader.slice("sha256=".length).toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(suppliedHex)) {
    return { ok: false, status: 401, error: "Invalid X-Hub-Signature-256 format" };
  }
  const expectedHex = crypto.createHmac("sha256", secret).update(rawBody).digest("hex");
  if (!timingSafeEqHexOrUtf8(suppliedHex, expectedHex, true)) {
    return { ok: false, status: 401, error: "Invalid WhatsApp webhook signature" };
  }
  // WhatsApp signs only the body and retries deliveries. After the signature proves the
  // payload is authentic, a duplicate is an idempotent ACK: 200 with duplicate=true so the
  // handler acknowledges without running the same work twice. It is never a 401.
  const bodyHash = crypto.createHash("sha256").update(rawBody).digest("hex");
  if (!replay.checkAndMark(`wa:${bodyHash}`)) {
    return { ok: true, status: 200, duplicate: true };
  }
  return { ok: true, status: 200 };
}

export function verifySlackWebhook(
  req: http.IncomingMessage,
  rawBody: Buffer,
  replay: ReplayCache,
  secret = (process.env.SLACK_SIGNING_SECRET || "").trim(),
  nowSec = Math.floor(Date.now() / 1000),
): VerifyResult {
  if (!secret) {
    return { ok: false, status: 403, error: "Slack inbound disabled: SLACK_SIGNING_SECRET not configured" };
  }
  const ts = headerStr(req, "x-slack-request-timestamp");
  const sigHeader = headerStr(req, "x-slack-signature");
  if (!ts || !sigHeader.startsWith("v0=")) {
    return { ok: false, status: 401, error: "Missing Slack signature or timestamp" };
  }
  if (!verifyWebhookTimestamp(ts, nowSec)) {
    return { ok: false, status: 401, error: "Slack request timestamp expired or invalid" };
  }
  const suppliedHex = sigHeader.slice("v0=".length).toLowerCase();
  if (!/^[0-9a-f]{64}$/.test(suppliedHex)) {
    return { ok: false, status: 401, error: "Invalid Slack signature format" };
  }
  const base = Buffer.concat([Buffer.from(`v0:${ts}:`, "utf8"), rawBody]);
  const expectedHex = crypto.createHmac("sha256", secret).update(base).digest("hex");
  if (!timingSafeEqHexOrUtf8(suppliedHex, expectedHex, true)) {
    return { ok: false, status: 401, error: "Invalid Slack signing secret signature" };
  }
  const nonce = `slack:${ts}:${suppliedHex}`;
  if (!replay.checkAndMark(nonce)) {
    return { ok: false, status: 401, error: "Replayed Slack webhook request" };
  }
  return { ok: true, status: 200 };
}

export function verifyDiscordWebhook(
  req: http.IncomingMessage,
  rawBody: Buffer,
  replay: ReplayCache,
  publicKeyHex = (process.env.DISCORD_PUBLIC_KEY || "").trim(),
  nowSec = Math.floor(Date.now() / 1000),
): VerifyResult {
  if (!publicKeyHex) {
    return { ok: false, status: 403, error: "Discord inbound disabled: DISCORD_PUBLIC_KEY not configured" };
  }
  const sigHex = headerStr(req, "x-signature-ed25519").toLowerCase();
  const ts = headerStr(req, "x-signature-timestamp");
  if (!sigHex || !ts || !/^[0-9a-f]{128}$/.test(sigHex)) {
    return { ok: false, status: 401, error: "Missing or malformed Discord Ed25519 signature headers" };
  }
  if (!verifyWebhookTimestamp(ts, nowSec)) {
    return { ok: false, status: 401, error: "Discord timestamp expired or invalid" };
  }
  if (!/^[0-9a-fA-F]{64}$/.test(publicKeyHex)) {
    return { ok: false, status: 403, error: "Discord inbound disabled: invalid DISCORD_PUBLIC_KEY" };
  }
  let valid = false;
  try {
    const spki = Buffer.concat([ED25519_SPKI_PREFIX, Buffer.from(publicKeyHex, "hex")]);
    const keyObj = crypto.createPublicKey({ key: spki, format: "der", type: "spki" });
    const msg = Buffer.concat([Buffer.from(ts, "utf8"), rawBody]);
    valid = crypto.verify(null, msg, keyObj, Buffer.from(sigHex, "hex"));
  } catch {
    valid = false;
  }
  if (!valid) {
    return { ok: false, status: 401, error: "Invalid Discord Ed25519 signature" };
  }
  if (!replay.checkAndMark(`discord:${ts}:${sigHex}`)) {
    return { ok: false, status: 401, error: "Replayed Discord webhook request" };
  }
  return { ok: true, status: 200 };
}

export function verifySharedSecretWebhook(
  req: http.IncomingMessage,
  rawBody: Buffer,
  replay: ReplayCache,
  channelName: string,
  secretEnvName: string,
  secret = (process.env[secretEnvName] || "").trim(),
  nowSec = Math.floor(Date.now() / 1000),
): VerifyResult {
  if (!secret) {
    return { ok: false, status: 403, error: `${channelName} inbound disabled: ${secretEnvName} not configured` };
  }
  const supplied = headerStr(req, "x-aro-webhook-secret");
  if (!supplied) {
    return { ok: false, status: 401, error: `Missing x-aro-webhook-secret for ${channelName}` };
  }
  const a = crypto.createHash("sha256").update(supplied).digest();
  const b = crypto.createHash("sha256").update(secret).digest();
  if (!crypto.timingSafeEqual(a, b)) {
    return { ok: false, status: 401, error: `Invalid shared secret for ${channelName}` };
  }
  const ts = headerStr(req, "x-aro-webhook-timestamp");
  if (ts && !verifyWebhookTimestamp(ts, nowSec)) {
    return { ok: false, status: 401, error: `${channelName} webhook timestamp expired or invalid` };
  }
  const nonce = headerStr(req, "x-aro-webhook-nonce");
  const replayKey = nonce
    ? `${channelName}:nonce:${nonce}`
    : `${channelName}:hash:${crypto.createHash("sha256").update(rawBody).digest("hex")}:${ts || "0"}`;
  if (!replay.checkAndMark(replayKey)) {
    return { ok: false, status: 401, error: `Replayed ${channelName} webhook request` };
  }
  return { ok: true, status: 200 };
}
