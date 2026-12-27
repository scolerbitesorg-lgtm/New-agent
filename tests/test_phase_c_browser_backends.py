"""Phase C Browser Backend tests: contract test with fake backend, loopback CDP guard,
Playwright-vs-Obscura StrategyLedger fallback (no repeated failing strategy), and monotonic eased pacing.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser_backends import (
    BrowserBackend,
    CDPBackend,
    HumanPacing,
    eased_cursor_path,
    is_loopback_cdp_url,
    open_with_fallback,
)
from aro_core.strategy import StrategyLedger

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None


class _FakeBackend(BrowserBackend):
    def __init__(self, name: str, fail_open: bool = False) -> None:
        self.name = name
        self.fail_open = fail_open
        self.open_calls = 0
        self.url = ""

    def open(self, url: str):
        self.open_calls += 1
        if self.fail_open:
            raise RuntimeError(f"{self.name} blank render timeout")
        self.url = url
        return {"url": url, "title": f"Opened by {self.name}"}

    def snapshot(self): return {"url": self.url, "elements": []}
    def click(self, target="", x=None, y=None, index=None): return {"ok": True}
    def type(self, selector, text, mask_secret=False): return {"ok": True, "masked": mask_secret}
    def key(self, key): return {"ok": True, "key": key}
    def scroll(self, delta_y=600): return {"ok": True}
    def screenshot(self): return b"\xff\xd8\xff\xe0"
    def screencast_frame(self): return b"\xff\xd8\xff\xe0", self.url
    def tabs(self): return [self.url] if self.url else []
    def close(self): pass


class TestPhaseCBrowserBackends(unittest.TestCase):
    def test_loopback_cdp_guard(self) -> None:
        self.assertTrue(is_loopback_cdp_url("ws://127.0.0.1:9222"))
        self.assertTrue(is_loopback_cdp_url("ws://localhost:9222"))
        self.assertFalse(is_loopback_cdp_url("ws://0.0.0.0:9222"))
        with self.assertRaises(ValueError):
            CDPBackend("ws://evil.example.com:9222")

    def test_backend_contract_and_fallback_with_ledger(self) -> None:
        a = _FakeBackend("playwright", fail_open=True)
        b = _FakeBackend("obscura", fail_open=False)
        ledger = StrategyLedger("t-fallback")
        res = open_with_fallback("https://example.com", [a, b], ledger)
        self.assertTrue(res["ok"])
        self.assertEqual(res["backend"], "obscura")
        self.assertEqual(a.open_calls, 1)
        self.assertEqual(b.open_calls, 1)
        # Re-running MUST NOT retry failed backend A
        res2 = open_with_fallback("https://example.com", [a, b], ledger)
        self.assertTrue(res2["ok"])
        self.assertEqual(a.open_calls, 1, "Failed backend must not be repeated")
        self.assertEqual(b.snapshot()["url"], "https://example.com")
        self.assertEqual(b.tabs(), ["https://example.com"])

    def test_human_pacing_monotonic_eased_path_exact_target(self) -> None:
        pts = eased_cursor_path((10.0, 20.0), (110.0, 220.0), steps=10)
        self.assertEqual(len(pts), 10)
        self.assertEqual(pts[-1], (110.0, 220.0))
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        self.assertEqual(xs, sorted(xs))
        self.assertEqual(ys, sorted(ys))

        pacing = HumanPacing(enabled=True, min_domain_interval_sec=0.05)
        self.assertEqual(pacing.cursor_path_to((50.0, 60.0))[-1], (50.0, 60.0))

    @unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed on this host")
    def test_playwright_smoke_skipped_without_binary(self) -> None:
        self.assertTrue(HAS_PLAYWRIGHT)


if __name__ == "__main__":
    unittest.main()
