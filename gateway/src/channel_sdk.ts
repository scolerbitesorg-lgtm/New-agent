import crypto from "node:crypto";
import type http from "node:http";
import { ReplayCache, verifyWebhookTimestamp, type VerifyResult } from "./webhook_auth.ts";

export interface ChannelCapabilities {
  text: boolean;
  media: boolean;
  threads: boolean;
  groups: boolean;
  reactions: boolean;
  edits: boolean;
  typing: boolean;
  maxTextLen: number;
}

export interface InboundMessage {
  channel: string;
  senderId: string;
  text: string;
  target?: string;
  isGroup?: boolean;
  groupId?: string;
  replyToBot?: string;
}

export interface OutboundMessage {
  text: string;
  target?: string;
}

export interface ChannelAdapter {
  id: string;
  transport: string;
  capabilities: ChannelCapabilities;
  isConfigured(): boolean;
  verifyInbound(req: http.IncomingMessage, rawBody: Buffer, replay: ReplayCache): VerifyResult;
  normalize(body: Record<string, unknown>, req: http.IncomingMessage): InboundMessage | null;
  send(msg: OutboundMessage): Promise<{ ok: boolean; channel: string; detail: string; chunks?: number }>;
  healthCheck(): { ok: boolean; configured: boolean; transport: string };
}

export function chunkText(text: string, maxLen: number): string[] {
  const clean = String(text || "");
  if (!clean) return [];
  const cap = Math.max(50, maxLen || 3500);
  if (clean.length <= cap) return [clean];
  const chunks: string[] = [];
  let rest = clean;
  while (rest.length > cap) {
    let cut = rest.lastIndexOf("\n", cap);
    if (cut < Math.floor(cap * 0.5)) cut = rest.lastIndexOf(" ", cap);
    if (cut < Math.floor(cap * 0.5)) cut = cap;
    chunks.push(rest.slice(0, cut).trimEnd());
    rest = rest.slice(cut).trimStart();
  }
  if (rest.length) chunks.push(rest);
  return chunks;
}

export function headerValue(req: http.IncomingMessage, name: string): string {
  const val = req.headers[name.toLowerCase()];
  if (Array.isArray(val)) return String(val[0] || "").trim();
  return String(val || "").trim();
}

export function timingSafeEqualStr(a: string, b: string): boolean {
  const ha = crypto.createHash("sha256").update(a).digest();
  const hb = crypto.createHash("sha256").update(b).digest();
  return crypto.timingSafeEqual(ha, hb);
}

export function timingSafeEqualHex(a: string, b: string): boolean {
  if (!a || !b || a.length !== b.length) return false;
  if (!/^[0-9a-fA-F]+$/.test(a) || !/^[0-9a-fA-F]+$/.test(b)) return false;
  return crypto.timingSafeEqual(Buffer.from(a, "hex"), Buffer.from(b, "hex"));
}

export class AdapterRegistry {
  private readonly adapters = new Map<string, ChannelAdapter>();

  register(adapter: ChannelAdapter): void {
    this.adapters.set(adapter.id.toLowerCase(), adapter);
  }

  get(id: string): ChannelAdapter | undefined {
    return this.adapters.get(String(id || "").toLowerCase());
  }

  list(): Array<{
    id: string;
    configured: boolean;
    transport: string;
    capabilities: ChannelCapabilities;
    status: string;
  }> {
    return Array.from(this.adapters.values()).map((a) => ({
      id: a.id,
      configured: a.isConfigured(),
      transport: a.transport,
      capabilities: a.capabilities,
      status: a.isConfigured() ? "configured" : "PARTIAL_NEEDS_KEY_OR_BIN",
    }));
  }
}

export { verifyWebhookTimestamp };
