/** Unified Multi-Channel Hub (Discord, Slack, WhatsApp, Teams, iMessage, Email) + Voice + A2A Card.
 *  Adapted from OpenClaw (`openclaw/openclaw`, MIT) channel adapter architecture.
 */

import { spawnSync } from "node:child_process";
import fs from "node:fs";
import path from "node:path";

export interface ChannelStatus {
  name: string;
  configured: boolean;
  transport: string;
}

export interface OutboundPayload {
  text: string;
  target?: string;
}

export class ChannelHub {
  listChannels(): ChannelStatus[] {
    return [
      { name: "telegram", configured: Boolean(process.env.TELEGRAM_BOT_TOKEN && process.env.TELEGRAM_OWNER_CHAT_ID), transport: "bot-polling" },
      { name: "discord", configured: Boolean(process.env.DISCORD_WEBHOOK_URL || process.env.DISCORD_BOT_TOKEN), transport: "webhook/rest" },
      { name: "slack", configured: Boolean(process.env.SLACK_WEBHOOK_URL || process.env.SLACK_BOT_TOKEN), transport: "webhook/rest" },
      { name: "whatsapp", configured: Boolean(process.env.WHATSAPP_TOKEN && process.env.WHATSAPP_PHONE_ID), transport: "meta-cloud-api" },
      { name: "teams", configured: Boolean(process.env.TEAMS_WEBHOOK_URL), transport: "incoming-webhook" },
      { name: "imessage", configured: Boolean(process.env.BLUEBUBBLES_URL || process.platform === "darwin"), transport: "bluebubbles/applescript" },
      { name: "email", configured: Boolean(process.env.SMTP_HOST && process.env.SMTP_USER), transport: "smtp/imap" },
      { name: "webui", configured: true, transport: "http+websocket" },
    ];
  }

  async send(channel: string, payload: OutboundPayload): Promise<{ ok: boolean; channel: string; detail: string }> {
    const ch = channel.toLowerCase();
    const text = payload.text.slice(0, 3500);

    if (ch === "discord") {
      if (process.env.DISCORD_BOT_TOKEN && payload.target) {
        const apiBase = (process.env.DISCORD_API_BASE || "https://discord.com/api/v10").replace(/\/$/, "");
        const r = await fetch(`${apiBase}/channels/${payload.target}/messages`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bot ${process.env.DISCORD_BOT_TOKEN}`,
          },
          body: JSON.stringify({ content: text }),
        });
        return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
      }
      if (process.env.DISCORD_WEBHOOK_URL) {
        const r = await fetch(process.env.DISCORD_WEBHOOK_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ content: text }),
        });
        return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
      }
    }

    if (ch === "slack") {
      if (process.env.SLACK_BOT_TOKEN && payload.target) {
        const apiBase = (process.env.SLACK_API_BASE || "https://slack.com/api").replace(/\/$/, "");
        const r = await fetch(`${apiBase}/chat.postMessage`, {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            Authorization: `Bearer ${process.env.SLACK_BOT_TOKEN}`,
          },
          body: JSON.stringify({ channel: payload.target, text }),
        });
        return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
      }
      if (process.env.SLACK_WEBHOOK_URL) {
        const r = await fetch(process.env.SLACK_WEBHOOK_URL, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text }),
        });
        return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
      }
    }

    if (ch === "teams" && (payload.target?.startsWith("http") || process.env.TEAMS_WEBHOOK_URL)) {
      const targetUrl = payload.target?.startsWith("http") ? payload.target : process.env.TEAMS_WEBHOOK_URL!;
      const r = await fetch(targetUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ type: "message", text }),
      });
      return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
    }

    if (ch === "whatsapp" && process.env.WHATSAPP_TOKEN && process.env.WHATSAPP_PHONE_ID) {
      const to = (payload.target || process.env.WHATSAPP_OWNER_TO || "").replace(/[^\d]/g, "");
      const allowRaw = process.env.WHATSAPP_ALLOWED_NUMBERS || process.env.WHATSAPP_OWNER_TO || "";
      const allowed = new Set(allowRaw.split(",").map((n) => n.replace(/[^\d]/g, "")).filter(Boolean));
      if (!to || (allowed.size > 0 && !allowed.has(to))) {
        return { ok: false, channel: ch, detail: "WhatsApp recipient not on owner allow-list (no mass messaging allowed)" };
      }
      const apiBase = (process.env.WHATSAPP_API_BASE || "https://graph.facebook.com/v21.0").replace(/\/$/, "");
      const r = await fetch(`${apiBase}/${process.env.WHATSAPP_PHONE_ID}/messages`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Authorization: `Bearer ${process.env.WHATSAPP_TOKEN}`,
        },
        body: JSON.stringify({
          messaging_product: "whatsapp",
          to,
          type: "text",
          text: { body: text },
        }),
      });
      return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
    }

    if (ch === "imessage" && process.env.BLUEBUBBLES_URL) {
      const r = await fetch(`${process.env.BLUEBUBBLES_URL.replace(/\/$/, "")}/api/v1/message/text`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          chatGuid: payload.target || "",
          message: text,
          password: process.env.BLUEBUBBLES_PASSWORD || "",
        }),
      });
      return { ok: r.ok, channel: ch, detail: `HTTP ${r.status}` };
    }

    return { ok: false, channel: ch, detail: `Channel '${ch}' is not configured in environment` };
  }
}

/** Synthesize speech locally: prefers natural neural Hindi (`edge-tts` hi-IN-SwaraNeural) -> `piper` -> `espeak-ng` -> `espeak`. */
export function speakLocal(
  text: string,
  lang = "hi",
  outWavPath?: string,
): { ok: boolean; engine: string; natural: boolean; file: string; bytes: number; ms: number } {
  const t0 = performance.now();
  const clean = text.slice(0, 600);

  // 1) Neural natural Hindi/English voice via edge-tts (if installed)
  if (outWavPath && spawnSync("which", ["edge-tts"], { encoding: "utf8" }).status === 0) {
    fs.mkdirSync(path.dirname(outWavPath), { recursive: true });
    const voice = lang.startsWith("hi") ? "hi-IN-SwaraNeural" : "en-IN-NeerjaNeural";
    const mp3Path = outWavPath.replace(/\.wav$/i, ".mp3");
    const res = spawnSync("edge-tts", ["--voice", voice, "--text", clean, "--write-media", mp3Path], {
      encoding: "utf8",
      timeout: 25000,
    });
    if (res.status === 0 && fs.existsSync(mp3Path) && fs.statSync(mp3Path).size > 500) {
      return {
        ok: true,
        engine: `edge-tts:${voice}`,
        natural: true,
        file: mp3Path,
        bytes: fs.statSync(mp3Path).size,
        ms: Math.round((performance.now() - t0) * 10) / 10,
      };
    }
  }

  // 1b) Offline natural neural TTS via piper (if installed + PIPER_MODEL set)
  const piperModel = process.env.PIPER_MODEL || "";
  if (outWavPath && piperModel && fs.existsSync(piperModel) && spawnSync("which", ["piper"], { encoding: "utf8" }).status === 0) {
    fs.mkdirSync(path.dirname(outWavPath), { recursive: true });
    const res = spawnSync("piper", ["--model", piperModel, "--output_file", outWavPath], {
      input: clean,
      encoding: "utf8",
      timeout: 25000,
    });
    if (res.status === 0 && fs.existsSync(outWavPath) && fs.statSync(outWavPath).size > 44) {
      return {
        ok: true,
        engine: "piper",
        natural: true,
        file: outWavPath,
        bytes: fs.statSync(outWavPath).size,
        ms: Math.round((performance.now() - t0) * 10) / 10,
      };
    }
  }

  // 2) Offline espeak-ng / espeak fallback
  for (const bin of ["espeak-ng", "espeak"]) {
    const check = spawnSync("which", [bin], { encoding: "utf8" });
    if (check.status === 0) {
      if (outWavPath) {
        fs.mkdirSync(path.dirname(outWavPath), { recursive: true });
        const res = spawnSync(bin, ["-v", lang, "-w", outWavPath, clean], { encoding: "utf8", timeout: 20000 });
        const exists = res.status === 0 && fs.existsSync(outWavPath);
        const bytes = exists ? fs.statSync(outWavPath).size : 0;
        return {
          ok: exists && bytes > 44,
          engine: bin,
          natural: false,
          file: exists ? outWavPath : "",
          bytes,
          ms: Math.round((performance.now() - t0) * 10) / 10,
        };
      }
      const res = spawnSync(bin, ["-v", lang, clean], { encoding: "utf8", timeout: 15000 });
      return {
        ok: res.status === 0,
        engine: bin,
        natural: false,
        file: "",
        bytes: 0,
        ms: Math.round((performance.now() - t0) * 10) / 10,
      };
    }
  }
  return { ok: false, engine: "browser-speech-synthesis", natural: false, file: "", bytes: 0, ms: Math.round((performance.now() - t0) * 10) / 10 };
}

/** Build A2A /.well-known/agent.json discovery card. */
export function buildAgentCard(baseUrl: string): Record<string, unknown> {
  return {
    name: "ARO",
    description: "Autonomous Resilient Operator uniting Hermes, OpenClaw, and Agent Zero",
    url: `${baseUrl}/a2a`,
    version: "0.2.0",
    capabilities: { streaming: true, pushNotifications: true, multiAgent: true },
    skills: [
      { id: "autonomous-task", name: "Autonomous Task Execution" },
      { id: "research-swarm", name: "Parallel Research Swarm" },
      { id: "coding-worktree", name: "Repo Map & Sandboxed Coding" },
    ],
  };
}
