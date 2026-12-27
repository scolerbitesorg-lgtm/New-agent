/** Phase D3: Official-API / Open-Protocol Channel Adapters implementing ChannelAdapter contract.
 *  Zero unofficial / personal-account clients. Every inbound MUST authenticate; unconfigured => 403.
 */

import crypto from "node:crypto";
import type http from "node:http";
import {
  AdapterRegistry,
  chunkText,
  headerValue,
  timingSafeEqualHex,
  timingSafeEqualStr,
  verifyWebhookTimestamp,
  type ChannelAdapter,
  type OutboundMessage,
} from "./channel_sdk.ts";
import { ReplayCache, verifySharedSecretWebhook, type VerifyResult } from "./webhook_auth.ts";

function makeBaseCaps(maxTextLen: number, overrides?: Partial<ChannelAdapter["capabilities"]>): ChannelAdapter["capabilities"] {
  return {
    text: true,
    media: false,
    threads: false,
    groups: true,
    reactions: false,
    edits: false,
    typing: false,
    maxTextLen,
    ...overrides,
  };
}

async function postChunkedJson(
  channel: string,
  url: string,
  headers: Record<string, string>,
  text: string,
  maxLen: number,
  buildBody: (chunk: string) => unknown,
): Promise<{ ok: boolean; channel: string; detail: string; chunks: number }> {
  const parts = chunkText(text, maxLen);
  for (const part of parts) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...headers },
      body: JSON.stringify(buildBody(part)),
    });
    if (!r.ok) return { ok: false, channel, detail: `HTTP ${r.status}`, chunks: parts.length };
  }
  return { ok: true, channel, detail: "HTTP 200", chunks: parts.length };
}

export function buildExtendedAdapters(): AdapterRegistry {
  const reg = new AdapterRegistry();

  // 1. WebChat widget endpoint (authenticated shared secret)
  reg.register({
    id: "webchat",
    transport: "authenticated-webhook",
    capabilities: makeBaseCaps(4000, { media: true, threads: true, typing: true }),
    isConfigured: () => Boolean((process.env.WEBCHAT_WEBHOOK_SECRET || "").trim()),
    verifyInbound: (req, raw, replay) => verifySharedSecretWebhook(req, raw, replay, "webchat", "WEBCHAT_WEBHOOK_SECRET"),
    normalize: (body) => {
      const text = String(body.text || "").trim();
      const senderId = String(body.sender_id || "").trim();
      return text && senderId ? { channel: "webchat", senderId, text, target: String(body.session_id || senderId) } : null;
    },
    send: async (msg: OutboundMessage) => ({ ok: true, channel: "webchat", detail: "queued", chunks: chunkText(msg.text, 4000).length }),
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.WEBCHAT_WEBHOOK_SECRET || "").trim()), transport: "authenticated-webhook" }),
  });

  // 2. Matrix (official Client-Server API / Appservice bearer token)
  reg.register({
    id: "matrix",
    transport: "matrix-cs-api",
    capabilities: makeBaseCaps(4000, { media: true, threads: true, reactions: true, edits: true, typing: true }),
    isConfigured: () => Boolean((process.env.MATRIX_AS_TOKEN || "").trim() && (process.env.MATRIX_HOMESERVER || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const tok = (process.env.MATRIX_AS_TOKEN || "").trim();
      if (!tok) return { ok: false, status: 403, error: "Matrix inbound disabled: MATRIX_AS_TOKEN not configured" };
      const auth = headerValue(req, "authorization");
      const supplied = auth.startsWith("Bearer ") ? auth.slice(7).trim() : headerValue(req, "x-aro-webhook-secret");
      if (!supplied || !timingSafeEqualStr(supplied, tok)) return { ok: false, status: 401, error: "Invalid Matrix bearer token" };
      const hash = crypto.createHash("sha256").update(raw).digest("hex");
      if (!replay.checkAndMark(`matrix:${hash}`)) return { ok: false, status: 401, error: "Replayed Matrix event" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const sender = String(body.sender || "").trim();
      const text = String((body.content as { body?: string } | undefined)?.body || body.text || "").trim();
      const room = String(body.room_id || "").trim();
      return sender && text ? { channel: "matrix", senderId: sender, text, target: room, isGroup: Boolean(room) } : null;
    },
    send: async (msg: OutboundMessage) => {
      const hs = (process.env.MATRIX_HOMESERVER || "").replace(/\/$/, "");
      const tok = (process.env.MATRIX_ACCESS_TOKEN || process.env.MATRIX_AS_TOKEN || "").trim();
      if (!hs || !tok || !msg.target) return { ok: false, channel: "matrix", detail: "MATRIX_HOMESERVER/token/room missing" };
      const txn = `aro_${Date.now()}`;
      return postChunkedJson(
        "matrix",
        `${hs}/_matrix/client/v3/rooms/${encodeURIComponent(msg.target)}/send/m.room.message/${txn}`,
        { Authorization: `Bearer ${tok}` },
        msg.text,
        4000,
        (chunk) => ({ msgtype: "m.text", body: chunk }),
      );
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.MATRIX_AS_TOKEN || "").trim()), transport: "matrix-cs-api" }),
  });

  // 3. Mattermost (official outgoing webhook token + REST/incoming webhook)
  reg.register({
    id: "mattermost",
    transport: "mattermost-webhook-rest",
    capabilities: makeBaseCaps(4000, { threads: true, reactions: true }),
    isConfigured: () => Boolean((process.env.MATTERMOST_WEBHOOK_TOKEN || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const secret = (process.env.MATTERMOST_WEBHOOK_TOKEN || "").trim();
      if (!secret) return { ok: false, status: 403, error: "Mattermost inbound disabled: MATTERMOST_WEBHOOK_TOKEN not configured" };
      const auth = headerValue(req, "authorization");
      const supplied = auth.startsWith("Token ") ? auth.slice(6).trim() : headerValue(req, "x-mattermost-token");
      if (!supplied || !timingSafeEqualStr(supplied, secret)) return { ok: false, status: 401, error: "Invalid Mattermost webhook token" };
      const hash = crypto.createHash("sha256").update(raw).digest("hex");
      if (!replay.checkAndMark(`mm:${hash}`)) return { ok: false, status: 401, error: "Replayed Mattermost payload" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const text = String(body.text || "").trim();
      const sender = String(body.user_id || body.user_name || "").trim();
      return text && sender ? { channel: "mattermost", senderId: sender, text, target: String(body.channel_id || "") } : null;
    },
    send: async (msg: OutboundMessage) => {
      const hook = (process.env.MATTERMOST_INCOMING_WEBHOOK_URL || "").trim();
      if (!hook) return { ok: false, channel: "mattermost", detail: "MATTERMOST_INCOMING_WEBHOOK_URL missing" };
      return postChunkedJson("mattermost", hook, {}, msg.text, 4000, (chunk) => ({ text: chunk, channel_id: msg.target }));
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.MATTERMOST_WEBHOOK_TOKEN || "").trim()), transport: "mattermost-webhook-rest" }),
  });

  // 4. IRC (TLS socket bridge config; inbound webhook authenticated by shared secret)
  reg.register({
    id: "irc",
    transport: "irc-tls-bridge",
    capabilities: makeBaseCaps(400, { groups: true }),
    isConfigured: () => Boolean((process.env.IRC_BRIDGE_SECRET || "").trim()),
    verifyInbound: (req, raw, replay) => verifySharedSecretWebhook(req, raw, replay, "irc", "IRC_BRIDGE_SECRET"),
    normalize: (body) => {
      const text = String(body.text || "").trim();
      const sender = String(body.nick || body.sender_id || "").trim();
      return text && sender ? { channel: "irc", senderId: sender, text, target: String(body.channel || sender), isGroup: String(body.channel || "").startsWith("#") } : null;
    },
    send: async (msg: OutboundMessage) => {
      const hook = (process.env.IRC_BRIDGE_OUTBOUND_URL || "").trim();
      if (!hook) return { ok: false, channel: "irc", detail: "IRC_BRIDGE_OUTBOUND_URL missing" };
      return postChunkedJson("irc", hook, {}, msg.text, 400, (chunk) => ({ target: msg.target, text: chunk }));
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.IRC_BRIDGE_SECRET || "").trim()), transport: "irc-tls-bridge" }),
  });

  // 5. Google Chat (official Space webhook + verification token)
  reg.register({
    id: "google_chat",
    transport: "google-chat-webhook",
    capabilities: makeBaseCaps(4096, { threads: true }),
    isConfigured: () => Boolean((process.env.GOOGLE_CHAT_VERIFICATION_TOKEN || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const tok = (process.env.GOOGLE_CHAT_VERIFICATION_TOKEN || "").trim();
      if (!tok) return { ok: false, status: 403, error: "Google Chat inbound disabled: GOOGLE_CHAT_VERIFICATION_TOKEN not configured" };
      const auth = headerValue(req, "authorization");
      const supplied = auth.startsWith("Bearer ") ? auth.slice(7).trim() : headerValue(req, "x-aro-webhook-secret");
      if (!supplied || !timingSafeEqualStr(supplied, tok)) return { ok: false, status: 401, error: "Invalid Google Chat token" };
      const hash = crypto.createHash("sha256").update(raw).digest("hex");
      if (!replay.checkAndMark(`gchat:${hash}`)) return { ok: false, status: 401, error: "Replayed Google Chat event" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const msg = (body.message || {}) as { text?: string; sender?: { name?: string }; space?: { name?: string } };
      const text = String(msg.text || body.text || "").trim();
      const sender = String(msg.sender?.name || body.sender_id || "").trim();
      return text && sender ? { channel: "google_chat", senderId: sender, text, target: String(msg.space?.name || "") } : null;
    },
    send: async (msg: OutboundMessage) => {
      const hook = (process.env.GOOGLE_CHAT_WEBHOOK_URL || "").trim();
      if (!hook) return { ok: false, channel: "google_chat", detail: "GOOGLE_CHAT_WEBHOOK_URL missing" };
      return postChunkedJson("google_chat", hook, {}, msg.text, 4096, (chunk) => ({ text: chunk }));
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.GOOGLE_CHAT_VERIFICATION_TOKEN || "").trim()), transport: "google-chat-webhook" }),
  });

  // 6. LINE Messaging API (official x-line-signature HMAC-SHA256 base64)
  reg.register({
    id: "line",
    transport: "line-messaging-api",
    capabilities: makeBaseCaps(5000, { media: true }),
    isConfigured: () => Boolean((process.env.LINE_CHANNEL_SECRET || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const secret = (process.env.LINE_CHANNEL_SECRET || "").trim();
      if (!secret) return { ok: false, status: 403, error: "LINE inbound disabled: LINE_CHANNEL_SECRET not configured" };
      const sig = headerValue(req, "x-line-signature");
      if (!sig) return { ok: false, status: 401, error: "Missing x-line-signature" };
      const expected = crypto.createHmac("sha256", secret).update(raw).digest("base64");
      if (!timingSafeEqualStr(sig, expected)) return { ok: false, status: 401, error: "Invalid LINE signature" };
      const hash = crypto.createHash("sha256").update(raw).digest("hex");
      if (!replay.checkAndMark(`line:${hash}`)) return { ok: false, status: 401, error: "Replayed LINE event" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const ev = ((body.events as Array<{ type?: string; message?: { text?: string }; source?: { userId?: string; groupId?: string } }>) || [])[0];
      if (!ev || ev.type !== "message") return null;
      const text = String(ev.message?.text || "").trim();
      const sender = String(ev.source?.userId || "").trim();
      return text && sender ? { channel: "line", senderId: sender, text, target: ev.source?.groupId || sender, isGroup: Boolean(ev.source?.groupId) } : null;
    },
    send: async (msg: OutboundMessage) => {
      const tok = (process.env.LINE_CHANNEL_ACCESS_TOKEN || "").trim();
      const base = (process.env.LINE_API_BASE || "https://api.line.me").replace(/\/$/, "");
      if (!tok || !msg.target) return { ok: false, channel: "line", detail: "LINE_CHANNEL_ACCESS_TOKEN/target missing" };
      return postChunkedJson(
        "line",
        `${base}/v2/bot/message/push`,
        { Authorization: `Bearer ${tok}` },
        msg.text,
        5000,
        (chunk) => ({ to: msg.target, messages: [{ type: "text", text: chunk }] }),
      );
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.LINE_CHANNEL_SECRET || "").trim()), transport: "line-messaging-api" }),
  });

  // 7. Nextcloud Talk (official bot HMAC-SHA256 over random + rawBody)
  reg.register({
    id: "nextcloud_talk",
    transport: "nextcloud-talk-bot",
    capabilities: makeBaseCaps(3200, { threads: true, reactions: true }),
    isConfigured: () => Boolean((process.env.NEXTCLOUD_TALK_SECRET || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const secret = (process.env.NEXTCLOUD_TALK_SECRET || "").trim();
      if (!secret) return { ok: false, status: 403, error: "Nextcloud Talk inbound disabled: NEXTCLOUD_TALK_SECRET not configured" };
      const rand = headerValue(req, "x-nextcloud-talk-random");
      const sig = headerValue(req, "x-nextcloud-talk-signature").toLowerCase();
      if (!rand || !sig) return { ok: false, status: 401, error: "Missing Nextcloud Talk signature headers" };
      const expected = crypto.createHmac("sha256", secret).update(Buffer.concat([Buffer.from(rand, "utf8"), raw])).digest("hex");
      if (!timingSafeEqualHex(sig, expected)) return { ok: false, status: 401, error: "Invalid Nextcloud Talk signature" };
      if (!replay.checkAndMark(`nct:${rand}:${sig}`)) return { ok: false, status: 401, error: "Replayed Nextcloud Talk request" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const text = String((body.object as { content?: string } | undefined)?.content || body.text || "").trim();
      const sender = String((body.actor as { id?: string } | undefined)?.id || body.sender_id || "").trim();
      const target = String((body.target as { id?: string } | undefined)?.id || "");
      return text && sender ? { channel: "nextcloud_talk", senderId: sender, text, target, isGroup: Boolean(target) } : null;
    },
    send: async (msg: OutboundMessage) => {
      const base = (process.env.NEXTCLOUD_TALK_BASE_URL || "").replace(/\/$/, "");
      const secret = (process.env.NEXTCLOUD_TALK_SECRET || "").trim();
      if (!base || !secret || !msg.target) return { ok: false, channel: "nextcloud_talk", detail: "Nextcloud Talk base URL/room missing" };
      return postChunkedJson(
        "nextcloud_talk",
        `${base}/ocs/v2.php/apps/spreed/api/v1/bot/${encodeURIComponent(msg.target)}/message`,
        { "OCS-APIRequest": "true" },
        msg.text,
        3200,
        (chunk) => ({ message: chunk }),
      );
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.NEXTCLOUD_TALK_SECRET || "").trim()), transport: "nextcloud-talk-bot" }),
  });

  // 8. Twitch EventSub (official HMAC-SHA256 sha256=<hex> over id + timestamp + rawBody)
  reg.register({
    id: "twitch",
    transport: "twitch-eventsub",
    capabilities: makeBaseCaps(500, { groups: true }),
    isConfigured: () => Boolean((process.env.TWITCH_EVENTSUB_SECRET || "").trim()),
    verifyInbound: (req, raw, replay): VerifyResult => {
      const secret = (process.env.TWITCH_EVENTSUB_SECRET || "").trim();
      if (!secret) return { ok: false, status: 403, error: "Twitch inbound disabled: TWITCH_EVENTSUB_SECRET not configured" };
      const msgId = headerValue(req, "twitch-eventsub-message-id");
      const tsRaw = headerValue(req, "twitch-eventsub-message-timestamp");
      const sigHeader = headerValue(req, "twitch-eventsub-message-signature");
      if (!msgId || !tsRaw || !sigHeader.startsWith("sha256=")) {
        return { ok: false, status: 401, error: "Missing Twitch EventSub signature headers" };
      }
      const tsSec = Math.floor(Date.parse(tsRaw) / 1000);
      if (!Number.isFinite(tsSec) || Math.abs(Math.floor(Date.now() / 1000) - tsSec) > 600) {
        return { ok: false, status: 401, error: "Twitch EventSub timestamp expired or invalid" };
      }
      const suppliedHex = sigHeader.slice(7).toLowerCase();
      const hmacMsg = Buffer.concat([Buffer.from(msgId + tsRaw, "utf8"), raw]);
      const expectedHex = crypto.createHmac("sha256", secret).update(hmacMsg).digest("hex");
      if (!timingSafeEqualHex(suppliedHex, expectedHex)) return { ok: false, status: 401, error: "Invalid Twitch EventSub signature" };
      if (!replay.checkAndMark(`twitch:${msgId}`)) return { ok: false, status: 401, error: "Replayed Twitch EventSub message" };
      return { ok: true, status: 200 };
    },
    normalize: (body) => {
      const ev = (body.event || {}) as { chatter_user_id?: string; message?: { text?: string }; broadcaster_user_id?: string };
      const text = String(ev.message?.text || body.text || "").trim();
      const sender = String(ev.chatter_user_id || body.sender_id || "").trim();
      return text && sender ? { channel: "twitch", senderId: sender, text, target: String(ev.broadcaster_user_id || ""), isGroup: true } : null;
    },
    send: async (msg: OutboundMessage) => {
      const hook = (process.env.TWITCH_HELIX_BASE || "").trim();
      const tok = (process.env.TWITCH_BOT_TOKEN || "").trim();
      if (!hook || !tok || !msg.target) return { ok: false, channel: "twitch", detail: "TWITCH_HELIX_BASE/token/target missing" };
      return postChunkedJson(
        "twitch",
        `${hook.replace(/\/$/, "")}/chat/messages`,
        { Authorization: `Bearer ${tok}` },
        msg.text,
        500,
        (chunk) => ({ broadcaster_id: msg.target, message: chunk }),
      );
    },
    healthCheck: () => ({ ok: true, configured: Boolean((process.env.TWITCH_EVENTSUB_SECRET || "").trim()), transport: "twitch-eventsub" }),
  });

  return reg;
}
