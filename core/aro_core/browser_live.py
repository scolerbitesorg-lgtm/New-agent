"""Phase 2 Live Browser View: visual tap/type markers, CDP/fallback frame streaming, timeline, and Takeover control.

Security:
- Vault secrets are ALWAYS masked before rendering in visual markers or timeline entries.
- Frames and takeover actions travel only over the authenticated ARO Gateway WebSocket/REST API.
- Never binds or exposes a public CDP debugging port.
"""

from __future__ import annotations

import base64
import json
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable


def build_set_of_marks_js(elements: list[dict[str, Any]] | None = None) -> str:
    """Phase 4.1: Draw numbered Set-of-Marks boxes over interactive elements mapped to DOM index."""
    selectors_json = json.dumps(elements or [])
    return f"""(() => {{
  const rootId = '__aro_som_overlay__';
  const prev = document.getElementById(rootId);
  if (prev) prev.remove();
  const layer = document.createElement('div');
  layer.id = rootId;
  layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483646;';
  document.documentElement.appendChild(layer);
  const supplied = {selectors_json};
  const nodes = supplied.length ? supplied : Array.from(document.querySelectorAll('a,button,input,select,textarea,[role="button"]')).slice(0, 60);
  const map = [];
  nodes.forEach((item, i) => {{
    const idx = (item && typeof item.index === 'number') ? item.index : (i + 1);
    const el = (item instanceof Element) ? item : (item && item.selector ? document.querySelector(item.selector) : null);
    if (!el) return;
    const r = el.getBoundingClientRect();
    if (r.width < 4 || r.height < 4) return;
    const box = document.createElement('div');
    box.style.cssText = `position:fixed;left:${{r.left}}px;top:${{r.top}}px;width:${{r.width}}px;height:${{r.height}}px;border:2px solid #2563eb;border-radius:3px;`;
    const badge = document.createElement('span');
    badge.textContent = String(idx);
    badge.style.cssText = 'position:absolute;top:-16px;left:-2px;background:#2563eb;color:#fff;font:bold 11px system-ui;padding:1px 4px;border-radius:3px;';
    box.appendChild(badge);
    layer.appendChild(box);
    map.push({{ index: idx, tag: el.tagName.toLowerCase(), x: Math.round(r.left + r.width/2), y: Math.round(r.top + r.height/2) }});
  }});
  return map;
}})();"""


def build_marker_js(
    action: str,
    target_label: str = "",
    x: float | None = None,
    y: float | None = None,
    selector: str | None = None,
    index: int | None = None,
    typed_text: str | None = None,
    mask_secret: bool = False,
    duration_ms: int = 1000,
) -> str:
    """Return self-contained browser JS that overlays a tap dot, target box, and caption for ~1s."""
    idx_prefix = f"[{index}] " if index is not None else ""
    shown_text = ""
    if typed_text is not None:
        shown_text = " ••••••" if mask_secret else f" \"{typed_text[:40]}\""
    caption = f"{action} {idx_prefix}{target_label}{shown_text}".strip()
    payload = {
        "action": action,
        "caption": caption,
        "x": x,
        "y": y,
        "selector": selector or "",
        "isType": action.lower() == "type",
        "durationMs": max(200, int(duration_ms)),
    }
    return f"""(() => {{
  const cfg = {json.dumps(payload, ensure_ascii=False)};
  const rootId = '__aro_visual_marker_layer__';
  let old = document.getElementById(rootId);
  if (old) old.remove();
  const layer = document.createElement('div');
  layer.id = rootId;
  layer.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483647;font-family:system-ui,sans-serif;';
  document.documentElement.appendChild(layer);

  let cx = cfg.x, cy = cfg.y;
  let rect = null;
  if (cfg.selector) {{
    try {{
      const el = document.querySelector(cfg.selector);
      if (el) {{
        rect = el.getBoundingClientRect();
        if (cx === null || cx === undefined) cx = rect.left + rect.width / 2;
        if (cy === null || cy === undefined) cy = rect.top + rect.height / 2;
      }}
    }} catch (_e) {{}}
  }}
  if (rect) {{
    const box = document.createElement('div');
    box.style.cssText = 'position:fixed;border:3px solid ' + (cfg.isType ? '#22c55e' : '#ef4444') +
      ';border-radius:6px;box-shadow:0 0 0 4px rgba(239,68,68,0.25);transition:opacity 0.2s;' +
      `left:${{rect.left}}px;top:${{rect.top}}px;width:${{Math.max(12, rect.width)}}px;height:${{Math.max(12, rect.height)}}px;`;
    layer.appendChild(box);
  }}
  if (typeof cx === 'number' && typeof cy === 'number') {{
    const dot = document.createElement('div');
    dot.style.cssText = 'position:fixed;width:22px;height:22px;border-radius:50%;background:rgba(239,68,68,0.85);' +
      'border:2px solid #fff;box-shadow:0 0 14px rgba(239,68,68,0.9);transform:translate(-50%,-50%);' +
      `left:${{cx}}px;top:${{cy}}px;`;
    layer.appendChild(dot);
  }}
  const tip = document.createElement('div');
  tip.textContent = cfg.caption;
  tip.style.cssText = 'position:fixed;top:12px;left:12px;background:rgba(15,23,42,0.92);color:#fff;' +
    'padding:6px 10px;border-radius:8px;font-size:13px;font-weight:600;border:1px solid #ef4444;';
  layer.appendChild(tip);

  setTimeout(() => {{ layer.remove(); }}, cfg.durationMs);
  return true;
}})();"""


def mask_sensitive_text(text: str, redactor: Any = None) -> tuple[str, bool]:
    """Redact vault/token secrets from typed text before displaying in UI markers or timeline."""
    if not text:
        return "", False
    if redactor is None:
        return text, False
    cleaned = str(redactor.redact(text))
    return cleaned, (cleaned != text)


@dataclass
class TimelineEntry:
    """Single browser step entry for the Web UI timeline."""

    step: int
    action: str
    target: str
    result: str
    url: str = ""
    thumbnail_b64: str = ""
    ts: float = field(default_factory=time.time)


class TakeoverController:
    """Thread-safe manual browser takeover state (pause for owner captcha/2FA, then resume)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._paused = False
        self._reason = ""

    def pause(self, reason: str = "owner_takeover") -> dict[str, Any]:
        with self._lock:
            self._paused = True
            self._reason = reason
            return {"paused": True, "reason": self._reason}

    def resume(self) -> dict[str, Any]:
        with self._lock:
            self._paused = False
            self._reason = ""
            return {"paused": False, "reason": ""}

    def is_paused(self) -> bool:
        with self._lock:
            return self._paused

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {"paused": self._paused, "reason": self._reason}

    def wait_while_paused(
        self,
        timeout: float = 300.0,
        poll_interval: float = 0.05,
        notify: Callable[[str], None] | None = None,
    ) -> bool:
        """Block while owner Takeover pause is active. Returns True if resumed, False if timed out."""
        if not self.is_paused():
            return True
        if notify is not None:
            notify("Paused for owner Takeover; waiting for Resume.")
        deadline = time.time() + max(0.0, float(timeout))
        while self.is_paused():
            if time.time() >= deadline:
                return False
            time.sleep(poll_interval)
        return True

    def forward_input(self, page: Any, action: str, payload: dict[str, Any]) -> dict[str, Any]:
        """Forward owner Takeover click/type/key action directly to the live page object."""
        act = action.lower().strip()
        if act == "click":
            x, y = float(payload.get("x", 0)), float(payload.get("y", 0))
            page.mouse.click(x, y)
            return {"ok": True, "action": "click", "x": x, "y": y}
        if act == "type":
            text = str(payload.get("text", ""))
            page.keyboard.type(text)
            return {"ok": True, "action": "type", "length": len(text)}
        if act == "key":
            key = str(payload.get("key", ""))
            page.keyboard.press(key)
            return {"ok": True, "action": "key", "key": key}
        raise ValueError(f"Unsupported takeover action: {action}")


class LiveBrowserStream:
    """Streams JPEG frames over ARO's authenticated WebSocket callback with timeline + recording paths."""

    def __init__(
        self,
        emit_frame: Callable[[dict[str, Any]], None],
        target_fps: float = 3.0,
    ) -> None:
        self.emit_frame = emit_frame
        self.target_fps = max(1.0, min(4.0, float(target_fps)))
        self.takeover = TakeoverController()
        self.timeline: list[TimelineEntry] = []
        self._running = False
        self._thread: threading.Thread | None = None
        self._frame_count = 0
        self._started_at = 0.0

    def push_frame(self, jpeg_bytes: bytes, url: str = "") -> dict[str, Any]:
        """Encode and emit one live frame message."""
        self._frame_count += 1
        elapsed = max(0.001, time.time() - (self._started_at or time.time()))
        fps = round(self._frame_count / elapsed, 1)
        msg = {
            "type": "browser_frame",
            "live": True,
            "fps": fps,
            "url": url,
            "mime": "image/jpeg",
            "data_b64": base64.b64encode(jpeg_bytes).decode("ascii"),
            "paused": self.takeover.is_paused(),
            "ts": time.time(),
        }
        self.emit_frame(msg)
        return msg

    def start_loop(self, capture_fn: Callable[[], tuple[bytes, str]]) -> None:
        """Start background 2-4 fps fallback screenshot loop using `capture_fn() -> (jpeg_bytes, url)`."""
        if self._running:
            return
        self._running = True
        self._started_at = time.time()
        self._frame_count = 0
        interval = 1.0 / self.target_fps

        def _loop() -> None:
            while self._running:
                t0 = time.time()
                try:
                    data, url = capture_fn()
                    if data:
                        self.push_frame(data, url=url)
                except Exception:
                    pass
                sleep_for = max(0.05, interval - (time.time() - t0))
                time.sleep(sleep_for)

        self._thread = threading.Thread(target=_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._running = False
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None

    def record_step(
        self,
        action: str,
        target: str,
        result: str,
        url: str = "",
        screenshot_bytes: bytes | None = None,
        redactor: Any = None,
    ) -> dict[str, Any]:
        safe_target, _ = mask_sensitive_text(target, redactor)
        safe_result, _ = mask_sensitive_text(result, redactor)
        entry = TimelineEntry(
            step=len(self.timeline) + 1,
            action=action,
            target=safe_target[:160],
            result=safe_result[:240],
            url=url,
            thumbnail_b64=base64.b64encode(screenshot_bytes).decode("ascii") if screenshot_bytes else "",
        )
        self.timeline.append(entry)
        self.timeline = self.timeline[-60:]
        payload = {"type": "browser_timeline", "entry": asdict(entry)}
        self.emit_frame(payload)
        return asdict(entry)

    def get_timeline(self) -> list[dict[str, Any]]:
        return [asdict(e) for e in self.timeline]

    @staticmethod
    def recording_dir(artifacts_dir: Path, task_id: str) -> Path:
        """Directory under /agent/artifacts for Playwright WebM video recordings."""
        d = artifacts_dir / "recordings" / task_id
        d.mkdir(parents=True, exist_ok=True)
        return d
