import crypto from "node:crypto";

export interface CronJob {
  id: string;
  name: string;
  intervalSec: number;
  goal: string;
  enabled: boolean;
  lastRunAt: number;
}

/** Built-in Heartbeat, Cron Scheduler, and Idle Self-Improvement trigger. */
export class CronScheduler {
  private jobs: Map<string, CronJob> = new Map();
  private timer: NodeJS.Timeout | null = null;
  private lastActivityAt = Date.now();
  private lastUpgradeAt = 0;
  private idleMinutes: number;
  private onRunGoal: (goal: string, source: string) => Promise<void>;
  private onIdleUpgrade: () => Promise<void>;
  private isBusy: () => boolean;

  constructor(opts: {
    idleMinutes: number;
    onRunGoal: (goal: string, source: string) => Promise<void>;
    onIdleUpgrade: () => Promise<void>;
    isBusy: () => boolean;
  }) {
    this.idleMinutes = Math.max(1, opts.idleMinutes);
    this.onRunGoal = opts.onRunGoal;
    this.onIdleUpgrade = opts.onIdleUpgrade;
    this.isBusy = opts.isBusy;
  }

  touchActivity(): void {
    this.lastActivityAt = Date.now();
  }

  addJob(name: string, intervalSec: number, goal: string): CronJob {
    const job: CronJob = {
      id: `cron-${crypto.randomUUID().slice(0, 8)}`,
      name,
      intervalSec: Math.max(10, intervalSec),
      goal,
      enabled: true,
      lastRunAt: 0,
    };
    this.jobs.set(job.id, job);
    return job;
  }

  removeJob(id: string): boolean {
    return this.jobs.delete(id);
  }

  listJobs(): CronJob[] {
    return Array.from(this.jobs.values());
  }

  start(): void {
    if (this.timer) return;
    this.timer = setInterval(() => void this.tick(), 15000);
  }

  stop(): void {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = null;
    }
  }

  private async tick(): Promise<void> {
    const now = Date.now();
    for (const job of this.jobs.values()) {
      if (!job.enabled) continue;
      if (now - job.lastRunAt >= job.intervalSec * 1000 && !this.isBusy()) {
        job.lastRunAt = now;
        this.touchActivity();
        await this.onRunGoal(job.goal, `cron:${job.name}`).catch(() => {});
      }
    }

    const idleMs = now - this.lastActivityAt;
    const upgradeCooldownMs = 30 * 60 * 1000;
    if (!this.isBusy() && idleMs >= this.idleMinutes * 60 * 1000 && now - this.lastUpgradeAt >= upgradeCooldownMs) {
      this.lastUpgradeAt = now;
      await this.onIdleUpgrade().catch(() => {});
    }
  }
}
