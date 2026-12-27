"""System self-checks: RAM, CPU, disk monitoring, cache cleanup, log rotation."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from aro_core.config import AROConfig


@dataclass
class HealthReport:
    """Snapshot of host RAM, CPU load, disk usage, and remedial actions taken."""

    ram_total_mb: int
    ram_available_mb: int
    ram_used_pct: float
    disk_free_gb: float
    disk_used_pct: float
    load_1m: float
    actions_taken: list[str]

    def to_dict(self) -> dict:
        return {
            "ram_total_mb": self.ram_total_mb,
            "ram_available_mb": self.ram_available_mb,
            "ram_used_pct": round(self.ram_used_pct, 1),
            "disk_free_gb": round(self.disk_free_gb, 2),
            "disk_used_pct": round(self.disk_used_pct, 1),
            "load_1m": round(self.load_1m, 2),
            "actions_taken": self.actions_taken,
        }


def _read_linux_memory_mb() -> tuple[int, int]:
    """Read MemTotal and MemAvailable from /proc/meminfo without external dependencies."""
    try:
        import psutil  # type: ignore

        vm = psutil.virtual_memory()
        return int(vm.total / (1024 * 1024)), int(vm.available / (1024 * 1024))
    except Exception:
        pass

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        vals: dict[str, int] = {}
        for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split(":")
            if len(parts) == 2:
                num = parts[1].strip().split()[0]
                if num.isdigit():
                    vals[parts[0]] = int(num) // 1024
        total = vals.get("MemTotal", 0)
        avail = vals.get("MemAvailable", vals.get("MemFree", 0))
        if total > 0:
            return total, avail
    return 0, 0


def _read_load_1m() -> float:
    try:
        return float(os.getloadavg()[0])
    except (OSError, AttributeError):
        return 0.0


def rotate_large_logs(logs_dir: Path, max_bytes: int = 5 * 1024 * 1024, keep: int = 3) -> list[str]:
    """Rotate any log file exceeding max_bytes."""
    rotated: list[str] = []
    if not logs_dir.is_dir():
        return rotated
    for log_file in logs_dir.glob("*.jsonl"):
        try:
            if log_file.stat().st_size > max_bytes:
                stamp = time.strftime("%Y%m%d-%H%M%S")
                archived = log_file.with_name(f"{log_file.stem}.{stamp}.jsonl")
                log_file.rename(archived)
                rotated.append(f"Rotated {log_file.name}")
                archives = sorted(logs_dir.glob(f"{log_file.stem}.*.jsonl"))
                for old in archives[:-keep]:
                    old.unlink(missing_ok=True)
        except OSError:
            continue
    return rotated


def cleanup_stale_artifacts(artifacts_dir: Path, max_age_hours: int = 72) -> list[str]:
    """Remove old temporary screenshots/downloads when disk space gets tight."""
    actions: list[str] = []
    cutoff = time.time() - (max_age_hours * 3600)
    removed = 0
    if artifacts_dir.is_dir():
        for item in artifacts_dir.rglob("*"):
            if item.is_file():
                try:
                    if item.stat().st_mtime < cutoff:
                        item.unlink()
                        removed += 1
                except OSError:
                    pass
    if removed:
        actions.append(f"Cleaned {removed} stale artifact(s)")
    return actions


def kill_stuck_browsers() -> list[str]:
    """Terminate orphaned headless chromium processes if RAM is critically low."""
    actions: list[str] = []
    try:
        out = subprocess.check_output(["pgrep", "-f", "chromium.*--headless"], text=True, stderr=subprocess.DEVNULL)
        pids = [int(p.strip()) for p in out.splitlines() if p.strip().isdigit()]
        for pid in pids:
            try:
                os.kill(pid, signal.SIGTERM)
                actions.append(f"Terminated headless browser PID {pid}")
            except OSError:
                pass
    except Exception:
        pass
    return actions


def run_self_check(cfg: AROConfig, auto_remediate: bool = True) -> HealthReport:
    """Inspect system health and automatically reclaim resources if thresholds are crossed."""
    total_mb, avail_mb = _read_linux_memory_mb()
    used_pct = ((total_mb - avail_mb) / total_mb * 100.0) if total_mb > 0 else 0.0
    usage = shutil.disk_usage(cfg.home)
    disk_free_gb = usage.free / (1024 ** 3)
    disk_used_pct = (usage.used / usage.total * 100.0) if usage.total > 0 else 0.0
    load_1m = _read_load_1m()

    actions: list[str] = []
    if auto_remediate:
        actions.extend(rotate_large_logs(cfg.logs_dir))
        if used_pct >= 88.0:
            actions.extend(kill_stuck_browsers())
        if disk_used_pct >= 90.0 or disk_free_gb < 1.5:
            actions.extend(cleanup_stale_artifacts(cfg.artifacts_dir, max_age_hours=24))

    return HealthReport(
        ram_total_mb=total_mb,
        ram_available_mb=avail_mb,
        ram_used_pct=used_pct,
        disk_free_gb=disk_free_gb,
        disk_used_pct=disk_used_pct,
        load_1m=load_1m,
        actions_taken=actions,
    )
