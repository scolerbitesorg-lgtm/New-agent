"""Phase A2 additional tools: vision, media, messaging, ask_user, todo, background processes,
browser extras, batch web extract, and multi-model consensus.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any

from aro_core.duplex_voice import detect_voice_engines
from aro_core.mcp import sanitize_untrusted_result
from aro_core.repo_ingest import _is_safe_https_host


def _assert_public_https_url(url: str) -> None:
    if not str(url or "").strip().lower().startswith("https://"):
        raise PermissionError(f"Only public https:// URLs are allowed: {url}")
    ok, reason = _is_safe_https_host(url)
    if not ok:
        raise PermissionError(f"SSRF check rejected URL: {reason}")
from aro_core.safety import evaluate_tool_call
from aro_core.web_extract import extract_reader_markdown

MAX_BG_PROCS = 4
MAX_EXTRACT_BATCH = 5
SEND_RATE_LIMIT_PER_MIN = 10


class BackgroundProcessPool:
    """Capped background process manager with scrubbed env, cwd jail, and owner visibility."""

    def __init__(self, max_procs: int = MAX_BG_PROCS) -> None:
        self.max_procs = max_procs
        self._lock = threading.Lock()
        self._procs: dict[str, dict[str, Any]] = {}

    def start(self, argv: list[str], cwd: Path, env: dict[str, str]) -> dict[str, Any]:
        with self._lock:
            running = sum(1 for p in self._procs.values() if p["proc"].poll() is None)
            if running >= self.max_procs:
                return {"ok": False, "error": f"Background process cap ({self.max_procs}) reached"}
            pid = f"proc-{uuid.uuid4().hex[:8]}"
            proc = subprocess.Popen(
                argv,
                cwd=str(cwd),
                env=env,
                shell=False,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            entry: dict[str, Any] = {
                "id": pid,
                "cmd": " ".join(argv)[:160],
                "cwd": str(cwd),
                "started_at": time.time(),
                "proc": proc,
                "stdout": [],
                "stderr": [],
            }

            def _drain(stream: Any, buf: list[str]) -> None:
                if stream is None:
                    return
                for line in stream:
                    buf.append(line)
                    if len(buf) > 200:
                        del buf[:-200]

            threading.Thread(target=_drain, args=(proc.stdout, entry["stdout"]), daemon=True).start()
            threading.Thread(target=_drain, args=(proc.stderr, entry["stderr"]), daemon=True).start()
            self._procs[pid] = entry
            return {"ok": True, "process_id": pid, "pid": proc.pid, "cmd": entry["cmd"]}

    def poll(self, process_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._procs.get(process_id)
            if not entry:
                return {"ok": False, "error": f"Unknown process_id: {process_id}"}
            rc = entry["proc"].poll()
            return {
                "ok": True,
                "process_id": process_id,
                "running": rc is None,
                "returncode": rc,
                "stdout": "".join(entry["stdout"])[-4000:],
                "stderr": "".join(entry["stderr"])[-2000:],
            }

    def kill(self, process_id: str) -> dict[str, Any]:
        with self._lock:
            entry = self._procs.get(process_id)
            if not entry:
                return {"ok": False, "error": f"Unknown process_id: {process_id}"}
            proc = entry["proc"]
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
            for pipe in (proc.stdout, proc.stderr):
                if pipe is not None:
                    try:
                        pipe.close()
                    except OSError:
                        pass
            return {"ok": True, "process_id": process_id, "returncode": proc.poll()}

    def list_all(self) -> list[dict[str, Any]]:
        with self._lock:
            return [
                {
                    "process_id": pid,
                    "cmd": e["cmd"],
                    "running": e["proc"].poll() is None,
                    "returncode": e["proc"].poll(),
                    "started_at": e["started_at"],
                }
                for pid, e in self._procs.items()
            ]


class OutboundSendGuard:
    """Per-target rate cap and first-use approval tracker for `send_message`."""

    def __init__(self, rate_per_min: int = SEND_RATE_LIMIT_PER_MIN) -> None:
        self.rate_per_min = rate_per_min
        self._lock = threading.Lock()
        self._approved_targets: set[str] = set()
        self._hits: dict[str, list[float]] = {}

    def check_target(self, channel: str, target: str) -> tuple[bool, bool, str]:
        """Returns (allowed, needs_first_use_approval, error)."""
        key = f"{channel.lower()}:{target}"
        now = time.time()
        with self._lock:
            hits = [t for t in self._hits.get(key, []) if now - t < 60.0]
            if len(hits) >= self.rate_per_min:
                self._hits[key] = hits
                return False, False, f"Rate limit ({self.rate_per_min}/min) reached for {key}"
            hits.append(now)
            self._hits[key] = hits
            needs_approval = key not in self._approved_targets
            return True, needs_approval, ""

    def mark_approved(self, channel: str, target: str) -> None:
        with self._lock:
            self._approved_targets.add(f"{channel.lower()}:{target}")


EXTRA_TOOL_DESCRIPTIONS: list[dict[str, str]] = [
    {"name": "vision_analyze", "args": '{"path": "", "url": "", "prompt": "Describe this image"}', "desc": "Analyze jailed image file or public https image URL with vision model."},
    {"name": "image_generate", "args": '{"prompt": "...", "path": ""}', "desc": "Generate image via optional configured provider (off by default)."},
    {"name": "text_to_speech", "args": '{"text": "...", "lang": "hi", "name": "tts"}', "desc": "Convert text to WAV audio (local espeak-ng/piper/edge-tts first)."},
    {"name": "transcribe_audio", "args": '{"path": "...", "lang": "hi"}', "desc": "Transcribe jailed audio file (local faster-whisper/whisper-cli first)."},
    {"name": "send_message", "args": '{"channel": "...", "target": "...", "text": "..."}', "desc": "Send message via configured channel adapter (allow-list, rate cap, first-use approval)."},
    {"name": "ask_user", "args": '{"question": "...", "options": []}', "desc": "Pause task with needs_input and ask owner one specific question."},
    {"name": "todo_manage", "args": '{"action": "list|add|done|remove|clear", "text": "", "id": ""}', "desc": "Persist and manage visible multi-step task checklist."},
    {"name": "process_start", "args": '{"command": "...", "cwd": ""}', "desc": "Start capped background process inside workspace cwd with scrubbed env."},
    {"name": "process_poll", "args": '{"process_id": "..."}', "desc": "Check status and recent output of background process."},
    {"name": "process_kill", "args": '{"process_id": "..."}', "desc": "Terminate a running background process."},
    {"name": "process_list", "args": '{}', "desc": "List managed background processes."},
    {"name": "browser_back", "args": '{"profile": "default"}', "desc": "Navigate browser back one page."},
    {"name": "browser_forward", "args": '{"profile": "default"}', "desc": "Navigate browser forward one page."},
    {"name": "browser_press_key", "args": '{"key": "Enter", "profile": "default"}', "desc": "Press a keyboard key in active browser page."},
    {"name": "browser_console_logs", "args": '{"profile": "default"}', "desc": "Return recent console logs from active browser page (untrusted)."},
    {"name": "browser_get_images", "args": '{"profile": "default"}', "desc": "Extract image URLs and alt text from active browser page."},
    {"name": "browser_annotated_screenshot", "args": '{"name": "som", "profile": "default"}', "desc": "Capture Set-of-Marks annotated screenshot with element boxes."},
    {"name": "web_extract_batch", "args": '{"urls": ["https://..."]}', "desc": "Batch extract clean Markdown from up to 5 public https URLs (SSRF-checked, untrusted)."},
    {"name": "consensus_query", "args": '{"prompt": "...", "models": []}', "desc": "Query multiple configured models and summarize consensus."},
]


def todo_manage(todo_path: Path, args: dict[str, Any]) -> dict[str, Any]:
    todo_path.parent.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = json.loads(todo_path.read_text(encoding="utf-8")) if todo_path.is_file() else []
    action = str(args.get("action", "list")).lower().strip()
    if action == "add":
        text = str(args.get("text", "")).strip()
        if not text:
            return {"ok": False, "error": "Missing todo text"}
        entry = {"id": f"t-{uuid.uuid4().hex[:6]}", "text": text[:240], "done": False, "created_at": time.time()}
        items.append(entry)
        todo_path.write_text(json.dumps(items[-50:], indent=2, ensure_ascii=False), encoding="utf-8")
        return {"ok": True, "item": entry, "todos": items[-50:]}
    if action == "done":
        tid = str(args.get("id", "")).strip()
        found = False
        for it in items:
            if it.get("id") == tid:
                it["done"] = True
                found = True
        todo_path.write_text(json.dumps(items, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"ok": found, "todos": items}
    if action == "remove":
        tid = str(args.get("id", "")).strip()
        nxt = [it for it in items if it.get("id") != tid]
        todo_path.write_text(json.dumps(nxt, indent=2, ensure_ascii=False), encoding="utf-8")
        return {"ok": len(nxt) != len(items), "todos": nxt}
    if action == "clear":
        todo_path.write_text("[]\n", encoding="utf-8")
        return {"ok": True, "todos": []}
    return {"ok": True, "todos": items}


def web_extract_batch(urls: list[str], fetcher: Any = None) -> dict[str, Any]:
    clean_urls = [str(u).strip() for u in (urls or []) if str(u).strip()][:MAX_EXTRACT_BATCH]
    if not clean_urls:
        return {"ok": False, "error": "No URLs provided"}
    results: list[dict[str, Any]] = []
    for u in clean_urls:
        try:
            _assert_public_https_url(u)
            if fetcher is not None:
                raw_html = str(fetcher(u))
            else:
                req = urllib.request.Request(u, headers={"User-Agent": "ARO/0.3"})
                with urllib.request.urlopen(req, timeout=15) as resp:
                    raw_html = resp.read(250_000).decode("utf-8", errors="replace")
            md = extract_reader_markdown(raw_html)[:4000]
            results.append({"url": u, "ok": True, "markdown": sanitize_untrusted_result(md, max_chars=4000)})
        except Exception as exc:
            results.append({"url": u, "ok": False, "error": str(exc)[:300]})
    return {"ok": any(r["ok"] for r in results), "count": len(results), "results": results}


def run_tts(text: str, lang: str, out_dir: Path, name: str = "tts") -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    safe = "".join(c for c in name if c.isalnum() or c in ("-", "_")) or "tts"
    out_path = out_dir / f"{safe}_{int(time.time())}.wav"
    msg = (text or "").strip()
    if not msg:
        return {"ok": False, "error": "Empty TTS text"}
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    if espeak:
        proc = subprocess.run([espeak, "-v", lang or "hi", "-w", str(out_path), msg], capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and out_path.is_file() and out_path.stat().st_size > 0:
            return {"ok": True, "engine": os.path.basename(espeak), "file": str(out_path), "bytes": out_path.stat().st_size}
    return {
        "ok": False,
        "status": "PARTIAL_NEEDS_KEY_OR_BIN",
        "engine": "none",
        "file": "",
        "error": "No local TTS binary available (install espeak-ng/piper/edge-tts).",
    }


def run_transcribe(audio_path: Path, lang: str = "hi") -> dict[str, Any]:
    engines = detect_voice_engines()
    if engines.get("stt_engine") == "whisper-cli":
        bin_name = shutil.which("whisper") or shutil.which("whisper-cli")
        if bin_name:
            proc = subprocess.run([bin_name, str(audio_path), "--language", lang], capture_output=True, text=True, timeout=60)
            if proc.returncode == 0:
                return {"ok": True, "engine": "whisper-cli", "text": proc.stdout.strip()[:4000]}
    return {
        "ok": False,
        "status": "PARTIAL_NEEDS_KEY_OR_BIN",
        "engine": engines.get("stt_engine", "none"),
        "error": "No local STT engine ready (install faster-whisper/whisper-cli or configure STT provider key).",
    }
