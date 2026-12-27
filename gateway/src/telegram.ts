import fs from "node:fs";
import path from "node:path";

export interface TelegramCallbacks {
  onGoal: (goal: string) => Promise<void>;
  onCommand: (cmd: string) => Promise<string>;
  onApproval: (requestId: string, approved: boolean) => Promise<void>;
  onVoice?: (fileId: string) => Promise<void>;
}

/** Zero-dependency official Telegram Bot API bridge (messages, live-view links, screenshots, inline approvals). */
export class TelegramBridge {
  private token: string;
  private ownerChatId: string;
  private callbacks: TelegramCallbacks;
  private apiBase: string;
  private offset = 0;
  private running = false;

  constructor(token: string, ownerChatId: string, callbacks: TelegramCallbacks, apiBase?: string) {
    this.token = token.trim();
    this.ownerChatId = ownerChatId.trim();
    this.callbacks = callbacks;
    this.apiBase = (apiBase || process.env.TELEGRAM_API_BASE || "https://api.telegram.org").replace(/\/$/, "");
  }

  isEnabled(): boolean {
    return Boolean(this.token && this.ownerChatId);
  }

  start(): void {
    if (!this.isEnabled() || this.running) return;
    this.running = true;
    void this.pollLoop();
  }

  stop(): void {
    this.running = false;
  }

  private apiUrl(method: string): string {
    return `${this.apiBase}/bot${this.token}/${method}`;
  }

  async sendLiveViewLink(url: string, caption = "ARO Live Browser View"): Promise<void> {
    if (!this.isEnabled() || !url) return;
    if (/[?&](token|key|secret)=/i.test(url)) {
      throw new Error("Refusing to send Telegram live-view link containing a token/secret in the URL");
    }
    const markup = {
      inline_keyboard: [[{ text: "🔴 Open Live View", url }]],
    };
    await this.sendMessage(caption, markup);
  }

  async sendMessage(text: string, replyMarkup?: unknown): Promise<void> {
    if (!this.isEnabled()) return;
    const body: Record<string, unknown> = {
      chat_id: this.ownerChatId,
      text: text.slice(0, 4000),
    };
    if (replyMarkup) {
      body.reply_markup = replyMarkup;
    }
    await fetch(this.apiUrl("sendMessage"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).catch(() => {});
  }

  async sendApprovalRequest(
    requestId: string,
    tool: string,
    reason: string,
    args: unknown,
    liveViewUrl?: string,
  ): Promise<void> {
    const preview = JSON.stringify(args).slice(0, 300);
    const msg = `⚠️ ARO Needs Approval\nTool: ${tool}\nReason: ${reason}\nArgs: ${preview}`;
    const rows: Array<Array<Record<string, string>>> = [
      [
        { text: "✅ Approve", callback_data: `apr:1:${requestId}` },
        { text: "❌ Deny", callback_data: `apr:0:${requestId}` },
      ],
    ];
    if (liveViewUrl && !/[?&](token|key|secret)=/i.test(liveViewUrl)) {
      rows.push([{ text: "🔴 Open Live View", url: liveViewUrl }]);
    }
    await this.sendMessage(msg, { inline_keyboard: rows });
  }

  async sendScreenshot(filePath: string, caption = "ARO Screenshot"): Promise<void> {
    if (!this.isEnabled() || !filePath || !fs.existsSync(filePath)) return;
    try {
      const form = new FormData();
      form.append("chat_id", this.ownerChatId);
      form.append("caption", caption.slice(0, 900));
      const data = fs.readFileSync(filePath);
      const blob = new Blob([data], { type: "image/png" });
      form.append("photo", blob, path.basename(filePath));
      await fetch(this.apiUrl("sendPhoto"), { method: "POST", body: form });
    } catch {
      // Non-fatal
    }
  }

  async sendAudioFile(filePath: string, caption = "ARO Voice"): Promise<void> {
    if (!this.isEnabled() || !filePath || !fs.existsSync(filePath)) return;
    try {
      const form = new FormData();
      form.append("chat_id", this.ownerChatId);
      form.append("caption", caption.slice(0, 900));
      const data = fs.readFileSync(filePath);
      const blob = new Blob([data], { type: "audio/wav" });
      form.append("audio", blob, path.basename(filePath));
      await fetch(this.apiUrl("sendAudio"), { method: "POST", body: form });
    } catch {
      // Non-fatal
    }
  }

  private async pollLoop(): Promise<void> {
    while (this.running) {
      try {
        const res = await fetch(
          `${this.apiUrl("getUpdates")}?timeout=25&offset=${this.offset}`,
          { signal: AbortSignal.timeout(30000) },
        );
        const data = (await res.json()) as {
          ok: boolean;
          result?: Array<{
            update_id: number;
            message?: { chat?: { id: number }; text?: string };
            callback_query?: { id: string; message?: { chat?: { id: number } }; data?: string };
          }>;
        };
        if (data.ok && Array.isArray(data.result)) {
          for (const upd of data.result) {
            this.offset = upd.update_id + 1;
            await this.handleUpdate(upd);
          }
        }
      } catch {
        await new Promise((r) => setTimeout(r, 4000));
      }
    }
  }

  async handleUpdate(upd: {
    message?: { chat?: { id: number }; text?: string; voice?: { file_id?: string } };
    callback_query?: { id: string; message?: { chat?: { id: number } }; data?: string };
  }): Promise<void> {
    if (upd.callback_query?.data) {
      const chatId = String(upd.callback_query.message?.chat?.id ?? "");
      if (chatId !== this.ownerChatId) return;
      const parts = upd.callback_query.data.split(":");
      if (parts[0] === "apr" && parts.length === 3) {
        const approved = parts[1] === "1";
        await this.callbacks.onApproval(parts[2], approved);
        await fetch(this.apiUrl("answerCallbackQuery"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            callback_query_id: upd.callback_query.id,
            text: approved ? "Approved" : "Denied",
          }),
        }).catch(() => {});
      }
      return;
    }

    const msg = upd.message;
    if (!msg || String(msg.chat?.id ?? "") !== this.ownerChatId) return;
    if (msg.voice?.file_id && this.callbacks.onVoice) {
      await this.callbacks.onVoice(msg.voice.file_id);
      return;
    }
    if (!msg.text) return;
    const text = msg.text.trim();
    if (!text) return;
    if (text.startsWith("/")) {
      const reply = await this.callbacks.onCommand(text);
      await this.sendMessage(reply);
    } else {
      await this.callbacks.onGoal(text);
    }
  }
}
