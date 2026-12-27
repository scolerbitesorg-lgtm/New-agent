"""Playwright + Chromium browser pool (max 4 parallel isolated profiles + queue)."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable

from aro_core.config import AROConfig
from aro_core.web_extract import detect_captcha, dom_snapshot, page_to_markdown


class BrowserPool:
    """Manages up to max_browsers parallel Playwright persistent contexts with profile isolation."""

    def __init__(self, cfg: AROConfig, on_page_change: Callable[[Any], None] | None = None) -> None:
        self.cfg = cfg
        self.max_browsers = max(1, cfg.max_browsers)
        self._semaphore = threading.Semaphore(self.max_browsers)
        self._lock = threading.Lock()
        self._sessions: dict[str, dict[str, Any]] = {}
        self._latest_screenshot: Path | None = None
        self._on_page_change = on_page_change
        self.active_page: Any = None

    def set_page_listener(self, cb: Callable[[Any], None] | None) -> None:
        """Register callback notified whenever the active Playwright page attaches or detaches."""
        self._on_page_change = cb

    def _notify_active_page(self, page: Any) -> None:
        self.active_page = page
        if self._on_page_change is not None:
            try:
                self._on_page_change(page)
            except Exception:
                pass

    @staticmethod
    def is_available() -> bool:
        """Return True if playwright is importable in this Python environment."""
        try:
            import playwright.sync_api  # noqa: F401
            return True
        except Exception:
            return False

    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def latest_screenshot_path(self) -> str | None:
        if self._latest_screenshot and self._latest_screenshot.is_file():
            return str(self._latest_screenshot)
        return None

    def _ensure_session(self, profile: str) -> dict[str, Any]:
        with self._lock:
            if profile in self._sessions:
                return self._sessions[profile]

        if not self.is_available():
            raise RuntimeError(
                "Playwright is not installed in this environment. "
                "On Linux server run `pip install playwright && playwright install chromium` "
                "(or use `web_fetch` / `http_request` in Termux)."
            )

        acquired = self._semaphore.acquire(timeout=120)
        if not acquired:
            raise TimeoutError(f"Browser queue full ({self.max_browsers} active); timed out waiting for slot")

        try:
            from playwright.sync_api import sync_playwright  # type: ignore

            pw = sync_playwright().start()
            user_data_dir = self.cfg.profiles_dir / profile
            user_data_dir.mkdir(parents=True, exist_ok=True)
            context = pw.chromium.launch_persistent_context(
                user_data_dir=str(user_data_dir),
                headless=True,
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = context.pages[0] if context.pages else context.new_page()
            session = {"pw": pw, "context": context, "page": page, "profile": profile, "started_at": time.time()}
            with self._lock:
                self._sessions[profile] = session
            self._notify_active_page(page)
            return session
        except Exception:
            self._semaphore.release()
            raise

    def open_url(self, url: str, profile: str = "default", wait_until: str = "domcontentloaded") -> dict[str, Any]:
        """Navigate to URL in isolated profile, retrying once with full reload on failure."""
        session = self._ensure_session(profile)
        page = session["page"]
        try:
            page.goto(url, wait_until=wait_until, timeout=30000)
        except Exception:
            page.wait_for_timeout(1200)
            page.goto(url, wait_until="load", timeout=35000)
        shot = self.screenshot(profile=profile, name=f"{profile}_open")
        html_src = page.content()
        captcha, reason = detect_captcha(html_src, page.url)
        return {
            "url": page.url,
            "title": page.title(),
            "screenshot": shot,
            "captcha_required": captcha,
            "captcha_reason": reason,
        }

    def dom_snapshot(self, profile: str = "default") -> dict[str, Any]:
        """Return indexed interactive DOM elements ([1], [2]...) and Markdown for current page."""
        session = self._ensure_session(profile)
        page = session["page"]
        snap = dom_snapshot(page.content())
        return {"url": page.url, "title": page.title(), **snap}

    def to_markdown(self, profile: str = "default") -> dict[str, str]:
        """Convert current browser page into clean Markdown."""
        session = self._ensure_session(profile)
        page = session["page"]
        return {"url": page.url, "title": page.title(), "markdown": page_to_markdown(page.content())}

    def open_tabs(self, urls: list[str], profile: str = "default") -> list[dict[str, Any]]:
        """Open multiple URLs in parallel tabs inside the same isolated browser profile."""
        session = self._ensure_session(profile)
        ctx = session["context"]
        results: list[dict[str, Any]] = []
        for url in urls[:8]:
            tab = ctx.new_page()
            tab.goto(url, wait_until="domcontentloaded", timeout=30000)
            results.append({"url": tab.url, "title": tab.title()})
        return results

    def dismiss_popups(self, profile: str = "default") -> int:
        """Best-effort dismissal of common cookie/consent/modal overlays."""
        session = self._ensure_session(profile)
        page = session["page"]
        labels = ("Accept all", "Accept", "Agree", "Got it", "Close", "Dismiss", "OK")
        closed = 0
        for lbl in labels:
            try:
                btn = page.get_by_role("button", name=lbl, exact=False).first
                if btn.is_visible(timeout=400):
                    btn.click(timeout=1500)
                    closed += 1
            except Exception:
                continue
        return closed

    def vision_observation(self, profile: str = "default") -> dict[str, Any]:
        """Capture screenshot (base64 PNG) + indexed DOM snapshot for vision-capable models."""
        import base64

        snap = self.dom_snapshot(profile=profile)
        shot_path = self.screenshot(profile=profile, name=f"{profile}_vision")
        raw_png = Path(shot_path).read_bytes()
        return {
            **snap,
            "screenshot_path": shot_path,
            "screenshot_b64": base64.b64encode(raw_png).decode("ascii"),
        }

    @staticmethod
    def extract_otp_code(text: str) -> str | None:
        """Extract a 4-8 digit verification/OTP code from email body text."""
        import re

        m = re.search(r"(?:code|otp|pin|verification|passcode)[^0-9]{0,20}\b(\d{4,8})\b", text, flags=re.I)
        if m:
            return m.group(1)
        m2 = re.search(r"\b(\d{6})\b", text)
        return m2.group(1) if m2 else None

    def click(self, selector: str, profile: str = "default", x: int | None = None, y: int | None = None) -> dict[str, Any]:
        """Click using selector, text fallback, or coordinate fallback."""
        session = self._ensure_session(profile)
        page = session["page"]
        if x is not None and y is not None:
            page.mouse.click(x, y)
        else:
            try:
                page.locator(selector).first.click(timeout=8000)
            except Exception:
                page.get_by_text(selector, exact=False).first.click(timeout=8000)
        page.wait_for_timeout(500)
        shot = self.screenshot(profile=profile, name=f"{profile}_click")
        return {"url": page.url, "title": page.title(), "screenshot": shot}

    def type_text(self, selector: str, text: str, profile: str = "default", submit: bool = False) -> dict[str, Any]:
        """Fill an input element and optionally press Enter."""
        session = self._ensure_session(profile)
        page = session["page"]
        loc = page.locator(selector).first
        loc.fill(text, timeout=10000)
        if submit:
            loc.press("Enter")
            page.wait_for_timeout(800)
        shot = self.screenshot(profile=profile, name=f"{profile}_type")
        return {"url": page.url, "screenshot": shot}

    def scroll(self, delta_y: int = 700, profile: str = "default") -> dict[str, Any]:
        """Scroll current page vertically."""
        session = self._ensure_session(profile)
        page = session["page"]
        page.mouse.wheel(0, delta_y)
        page.wait_for_timeout(400)
        shot = self.screenshot(profile=profile, name=f"{profile}_scroll")
        return {"url": page.url, "screenshot": shot}

    def extract_text(self, selector: str = "body", profile: str = "default", max_chars: int = 8000) -> dict[str, Any]:
        """Extract visible text from page or element."""
        session = self._ensure_session(profile)
        page = session["page"]
        text = page.locator(selector).first.inner_text(timeout=8000)
        return {"url": page.url, "title": page.title(), "text": text[:max_chars]}

    def screenshot(self, profile: str = "default", name: str = "screen") -> str:
        """Capture PNG screenshot into /agent/artifacts and update latest pointer."""
        session = self._ensure_session(profile)
        page = session["page"]
        ts = int(time.time() * 1000)
        safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
        out = self.cfg.artifacts_dir / f"{safe_name}_{ts}.png"
        page.screenshot(path=str(out), full_page=False)
        self._latest_screenshot = out
        return str(out)

    def close_profile(self, profile: str = "default") -> bool:
        """Close an isolated browser context and free its semaphore slot."""
        with self._lock:
            session = self._sessions.pop(profile, None)
            remaining = next(iter(self._sessions.values()), None)
        if not session:
            return False
        try:
            session["context"].close()
            session["pw"].stop()
        finally:
            if session.get("page") is self.active_page:
                self._notify_active_page(remaining["page"] if remaining else None)
            self._semaphore.release()
        return True

    def close_all(self) -> None:
        """Close all open browser contexts."""
        with self._lock:
            profiles = list(self._sessions.keys())
        for p in profiles:
            self.close_profile(p)
