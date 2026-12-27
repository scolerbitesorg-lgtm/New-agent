import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import crypto from "node:crypto";
import { EventEmitter } from "node:events";
import path from "node:path";

export interface CoreEvent {
  type: string;
  [key: string]: unknown;
}

interface PendingRpc {
  resolve: (value: unknown) => void;
  reject: (reason?: unknown) => void;
  timer: NodeJS.Timeout;
}

/** Supervises the Python ARO Core process over NDJSON stdio with auto-restart and crash recovery. */
export class CoreClient extends EventEmitter {
  private repoRoot: string;
  private aroHome: string;
  private proc: ChildProcessWithoutNullStreams | null = null;
  private pending: Map<string, PendingRpc> = new Map();
  private buffer = "";
  private stopping = false;
  private restartCount = 0;

  constructor(repoRoot: string, aroHome?: string) {
    super();
    this.repoRoot = repoRoot;
    this.aroHome = aroHome || process.env.ARO_HOME || "";
  }

  start(): void {
    this.stopping = false;
    this.spawnCore();
  }

  stop(): void {
    this.stopping = true;
    if (this.proc) {
      this.proc.kill("SIGTERM");
      this.proc = null;
    }
    for (const [id, item] of this.pending) {
      clearTimeout(item.timer);
      item.reject(new Error("CoreClient stopped"));
      this.pending.delete(id);
    }
  }

  private spawnCore(): void {
    const coreDir = path.join(this.repoRoot, "core");
    const maxDir = path.join(this.repoRoot, "max");
    const args = ["-m", "max_agent.server"];
    if (this.aroHome) {
      args.push("--home", this.aroHome);
    }

    const env = {
      ...process.env,
      PYTHONPATH: [coreDir, maxDir, process.env.PYTHONPATH].filter(Boolean).join(":"),
      PYTHONUNBUFFERED: "1",
    };

    const child = spawn("python3", args, { cwd: this.repoRoot, env });
    this.proc = child;
    this.buffer = "";

    child.stdout.on("data", (chunk: Buffer) => {
      this.buffer += chunk.toString("utf8");
      const lines = this.buffer.split("\n");
      this.buffer = lines.pop() ?? "";
      for (const raw of lines) {
        const line = raw.trim();
        if (!line) continue;
        try {
          const msg = JSON.parse(line) as CoreEvent;
          this.handleCoreMessage(msg);
        } catch {
          this.emit("event", { type: "terminal", text: line });
        }
      }
    });

    child.stderr.on("data", (chunk: Buffer) => {
      const text = chunk.toString("utf8").trim();
      if (text) {
        this.emit("event", { type: "terminal", text: `[core stderr] ${text}` });
      }
    });

    child.on("exit", (code) => {
      this.proc = null;
      this.emit("event", { type: "core_exit", code });
      if (!this.stopping) {
        this.restartCount += 1;
        const delayMs = Math.min(15000, 1000 * Math.pow(2, Math.min(this.restartCount - 1, 4)));
        setTimeout(() => {
          if (!this.stopping) {
            this.spawnCore();
            // Auto-resume interrupted tasks after crash/hang restart
            void this.call("resume", {}, 15000).catch(() => {});
          }
        }, delayMs);
      }
    });
  }

  private handleCoreMessage(msg: CoreEvent): void {
    if (msg.type === "ready") {
      this.restartCount = 0;
      this.emit("event", msg);
      return;
    }
    if (msg.type === "rpc_reply" && typeof msg.id === "string") {
      const entry = this.pending.get(msg.id);
      if (entry) {
        clearTimeout(entry.timer);
        this.pending.delete(msg.id);
        if (msg.ok) {
          entry.resolve(msg.data);
        } else {
          entry.reject(new Error(String(msg.error || "Core RPC error")));
        }
      }
      return;
    }
    this.emit("event", msg);
  }

  call<T = unknown>(cmd: string, params: Record<string, unknown> = {}, timeoutMs = 60000): Promise<T> {
    if (!this.proc || this.proc.killed) {
      return Promise.reject(new Error("ARO core process is not running"));
    }
    const id = crypto.randomUUID();
    const payload = JSON.stringify({ id, cmd, ...params }) + "\n";

    return new Promise<T>((resolve, reject) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        reject(new Error(`Core RPC timeout for '${cmd}'`));
      }, timeoutMs);
      this.pending.set(id, {
        resolve: resolve as (v: unknown) => void,
        reject,
        timer,
      });
      this.proc!.stdin.write(payload);
    });
  }
}
