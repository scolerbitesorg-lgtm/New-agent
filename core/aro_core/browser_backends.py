"""Phase C Browser Backends: unified BrowserBackend interface (Playwright default, CDP/Obscura optional),
StrategyLedger fallback runner, and visual human pacing for live view clarity.

HARD LIMITS:
- NO stealth/anti-detect mode, NO fingerprint spoofing, NO proxy rotation, NO captcha bypass.
- CDP/Obscura endpoints must bind to 127.0.0.1 only and require a token.
- Human pacing is strictly for live-view readability and per-domain politeness — never bot-detection evasion.
"""

from __future__ import annotations

import os
import threading
import time
import urllib.parse
from abc import ABC, abstractmethod
from typing import Any

from aro_core.browser_live import LiveBrowserStream, TakeoverController, build_marker_js
from aro_core.strategy import StrategyLedger


def is_loopback_cdp_url(ws_url: str) -> bool:
    """Enforce hard limit: CDP endpoints must point to loopback only."""
    parsed = urllib.parse.urlparse(ws_url.strip())
    return parsed.scheme in ("ws", "wss", "http", "https") and (parsed.hostname in ("127.0.0.1", "localhost", "::1"))


def eased_cursor_path(
    start: tuple[float, float],
    target: tuple[float, float],
    steps: int = 12,
) -> list[tuple[float, float]]:
    """Deterministic cubic ease-out monotonic cursor path ending EXACTLY at target."""
    n = max(1, int(steps))
    x0, y0 = float(start[0]), float(start[1])
    x1, y1 = float(target[0]), float(target[1])
    pts: list[tuple[float, float]] = []
    for i in range(1, n + 1):
        t = i / n
        eased = 1.0 - (1.0 - t) ** 3  # monotonic [0 -> 1]
        pts.append((round(x0 + (x1 - x0) * eased, 2), round(y0 + (y1 - y0) * eased, 2)))
    pts[-1] = (x1, y1)  # Guarantee exact landing on target
    return pts


class HumanPacing:
    """Deterministic live-view pacing & per-domain politeness limiter (NO fingerprint randomization)."""

    def __init__(self, enabled: bool | None = None, min_domain_interval_sec: float = 0.5) -> None:
        env_val = os.environ.get("ARO_HUMAN_PACING", "on").strip().lower()
        self.enabled = enabled if enabled is not None else (env_val not in ("0", "off", "false", "no"))
        self.min_domain_interval_sec = max(0.0, float(min_domain_interval_sec))
        self._last_domain_hit: dict[str, float] = {}
        self._lock = threading.Lock()
        self._cursor: tuple[float, float] = (0.0, 0.0)

    def cursor_path_to(self, target: tuple[float, float], steps: int = 12) -> list[tuple[float, float]]:
        if not self.enabled:
            self._cursor = (float(target[0]), float(target[1]))
            return [self._cursor]
        path = eased_cursor_path(self._cursor, target, steps=steps)
        self._cursor = path[-1]
        return path

    def wait_domain_politeness(self, url: str) -> float:
        """Enforce minimum spacing per domain so the agent behaves politely."""
        if not self.enabled or self.min_domain_interval_sec <= 0:
            return 0.0
        domain = (urllib.parse.urlparse(url).hostname or "").lower()
        if not domain:
            return 0.0
        with self._lock:
            now = time.time()
            prev = self._last_domain_hit.get(domain, 0.0)
            wait = max(0.0, self.min_domain_interval_sec - (now - prev))
            self._last_domain_hit[domain] = now + wait
        if wait > 0:
            time.sleep(wait)
        return wait

    @staticmethod
    def typing_delay_sec() -> float:
        return 0.04


class BrowserBackend(ABC):
    """Contract shared by PlaywrightBackend, CDPBackend (Obscura), and test fakes."""

    name: str = "base"

    @abstractmethod
    def open(self, url: str) -> dict[str, Any]: ...
    @abstractmethod
    def snapshot(self) -> dict[str, Any]: ...
    @abstractmethod
    def click(self, target: str = "", x: float | None = None, y: float | None = None, index: int | None = None) -> dict[str, Any]: ...
    @abstractmethod
    def type(self, selector: str, text: str, mask_secret: bool = False) -> dict[str, Any]: ...
    @abstractmethod
    def key(self, key: str) -> dict[str, Any]: ...
    @abstractmethod
    def scroll(self, delta_y: int = 600) -> dict[str, Any]: ...
    @abstractmethod
    def screenshot(self) -> bytes: ...
    @abstractmethod
    def screencast_frame(self) -> tuple[bytes, str]: ...
    @abstractmethod
    def tabs(self) -> list[str]: ...
    @abstractmethod
    def close(self) -> None: ...


class PlaywrightBackend(BrowserBackend):
    """Default local Playwright Chromium backend with live markers, pacing, and Takeover."""

    name = "playwright"

    def __init__(
        self,
        pacing: HumanPacing | None = None,
        takeover: TakeoverController | None = None,
        live: LiveBrowserStream | None = None,
        on_page_change: Any = None,
    ) -> None:
        self.pacing = pacing or HumanPacing()
        self.takeover = takeover or TakeoverController()
        self.live = live
        self._on_page_change = on_page_change
        self._pw = None
        self._browser = None
        self._page = None

    def _ensure_page(self):
        if self._page is not None:
            return self._page
        from playwright.sync_api import sync_playwright  # type: ignore
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.launch(headless=True)
        self._page = self._browser.new_page(viewport={"width": 1280, "height": 720})
        if self._on_page_change is not None:
            self._on_page_change(self._page)
        return self._page

    def open(self, url: str) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        self.pacing.wait_domain_politeness(url)
        page = self._ensure_page()
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        if self.pacing.enabled:
            time.sleep(0.25)
        return {"backend": self.name, "url": page.url, "title": page.title()}

    def snapshot(self) -> dict[str, Any]:
        from aro_core.web_extract import dom_snapshot
        page = self._ensure_page()
        snap = dom_snapshot(page.content())
        return {"backend": self.name, "url": page.url, **snap}

    def click(self, target: str = "", x: float | None = None, y: float | None = None, index: int | None = None) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.evaluate(build_marker_js("click", target, x=x, y=y, selector=target or None, index=index))
        if x is not None and y is not None:
            for px, py in self.pacing.cursor_path_to((x, y)):
                page.mouse.move(px, py)
            page.mouse.click(x, y)
        elif target:
            page.click(target, timeout=10000)
        return {"ok": True, "backend": self.name, "action": "click", "target": target}

    def type(self, selector: str, text: str, mask_secret: bool = False) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.evaluate(build_marker_js("type", selector, selector=selector, typed_text=text, mask_secret=mask_secret))
        delay_ms = int(self.pacing.typing_delay_sec() * 1000) if self.pacing.enabled else 0
        page.fill(selector, "")
        page.type(selector, text, delay=delay_ms)
        return {"ok": True, "backend": self.name, "action": "type", "selector": selector, "masked": mask_secret}

    def key(self, key: str) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.keyboard.press(key)
        return {"ok": True, "backend": self.name, "key": key}

    def scroll(self, delta_y: int = 600) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.mouse.wheel(0, delta_y)
        return {"ok": True, "backend": self.name, "delta_y": delta_y}

    def screenshot(self) -> bytes:
        return self._ensure_page().screenshot(type="jpeg", quality=70)

    def screencast_frame(self) -> tuple[bytes, str]:
        page = self._ensure_page()
        return page.screenshot(type="jpeg", quality=60), page.url

    def tabs(self) -> list[str]:
        if self._browser is None or not self._browser.contexts:
            return []
        return [p.url for p in self._browser.contexts[0].pages]

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._pw is not None:
            self._pw.stop()
        self._page = self._browser = self._pw = None
        if self._on_page_change is not None:
            self._on_page_change(None)


class CDPBackend(BrowserBackend):
    """Connects over loopback CDP WebSocket to Obscura or Chromium (stealth mode ALWAYS OFF)."""

    name = "cdp"

    def __init__(
        self,
        cdp_url: str = "ws://127.0.0.1:9222",
        token: str = "",
        pacing: HumanPacing | None = None,
        takeover: TakeoverController | None = None,
        on_page_change: Any = None,
    ) -> None:
        if not is_loopback_cdp_url(cdp_url):
            raise ValueError(f"Refusing non-loopback CDP endpoint '{cdp_url}'. Bind to 127.0.0.1 only.")
        self.cdp_url = cdp_url.strip()
        self.token = token.strip()
        self.pacing = pacing or HumanPacing()
        self.takeover = takeover or TakeoverController()
        self._on_page_change = on_page_change
        self._pw = None
        self._browser = None
        self._page = None

    def _ensure_page(self):
        if self._page is not None:
            return self._page
        from playwright.sync_api import sync_playwright  # type: ignore
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else None
        self._pw = sync_playwright().start()
        self._browser = self._pw.chromium.connect_over_cdp(self.cdp_url, headers=headers)
        ctx = self._browser.contexts[0] if self._browser.contexts else self._browser.new_context()
        self._page = ctx.pages[0] if ctx.pages else ctx.new_page()
        if self._on_page_change is not None:
            self._on_page_change(self._page)
        return self._page

    def open(self, url: str) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        self.pacing.wait_domain_politeness(url)
        page = self._ensure_page()
        page.goto(url, wait_until="domcontentloaded", timeout=30000)
        return {"backend": self.name, "url": page.url, "title": page.title()}

    def snapshot(self) -> dict[str, Any]:
        from aro_core.web_extract import dom_snapshot
        page = self._ensure_page()
        return {"backend": self.name, "url": page.url, **dom_snapshot(page.content())}

    def click(self, target: str = "", x: float | None = None, y: float | None = None, index: int | None = None) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.evaluate(build_marker_js("click", target, x=x, y=y, selector=target or None, index=index))
        if x is not None and y is not None:
            for px, py in self.pacing.cursor_path_to((x, y)):
                page.mouse.move(px, py)
            page.mouse.click(x, y)
        elif target:
            page.click(target, timeout=10000)
        return {"ok": True, "backend": self.name, "target": target}

    def type(self, selector: str, text: str, mask_secret: bool = False) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        page = self._ensure_page()
        page.evaluate(build_marker_js("type", selector, selector=selector, typed_text=text, mask_secret=mask_secret))
        page.fill(selector, "")
        page.type(selector, text, delay=int(self.pacing.typing_delay_sec() * 1000) if self.pacing.enabled else 0)
        return {"ok": True, "backend": self.name, "selector": selector, "masked": mask_secret}

    def key(self, key: str) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        self._ensure_page().keyboard.press(key)
        return {"ok": True, "backend": self.name, "key": key}

    def scroll(self, delta_y: int = 600) -> dict[str, Any]:
        self.takeover.wait_while_paused()
        self._ensure_page().mouse.wheel(0, delta_y)
        return {"ok": True, "backend": self.name, "delta_y": delta_y}

    def screenshot(self) -> bytes:
        return self._ensure_page().screenshot(type="jpeg", quality=70)

    def screencast_frame(self) -> tuple[bytes, str]:
        page = self._ensure_page()
        return page.screenshot(type="jpeg", quality=60), page.url

    def tabs(self) -> list[str]:
        if self._browser is None or not self._browser.contexts:
            return []
        return [p.url for p in self._browser.contexts[0].pages]

    def close(self) -> None:
        if self._browser is not None:
            self._browser.close()
        if self._pw is not None:
            self._pw.stop()
        self._page = self._browser = self._pw = None
        if self._on_page_change is not None:
            self._on_page_change(None)


def resolve_browser_backend(mode: str | None = None) -> str:
    val = (mode or os.environ.get("ARO_BROWSER_BACKEND", "playwright")).strip().lower()
    if val in ("playwright", "obscura", "auto"):
        return val
    return "playwright"


def open_with_fallback(
    url: str,
    backends: list[BrowserBackend],
    ledger: StrategyLedger,
) -> dict[str, Any]:
    """Open URL across backends; record failures in StrategyLedger so a failed backend is never repeated."""
    errors: list[str] = []
    for be in backends:
        tool_key = f"browser_open:{be.name}"
        if ledger.has_failed(tool_key, {"url": url}):
            continue
        try:
            res = be.open(url)
            ledger.record(tool_key, {"url": url}, "ok", evidence=f"{be.name} opened {res.get('url', url)}")
            return {"ok": True, "backend": be.name, **res}
        except Exception as exc:
            msg = str(exc)
            errors.append(f"{be.name}: {msg}")
            ledger.record(tool_key, {"url": url}, "fail", error_msg=msg, strategy=f"try next browser backend")
    return {"ok": False, "error": "; ".join(errors) or "All browser backends exhausted"}
