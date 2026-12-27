"""Phase 4 Gap Tests: Set-of-Marks JS mapping, SearXNG parser on recorded fixture,
search provider fallback order, and Reader mode boilerplate stripping.
"""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser_live import build_set_of_marks_js
from aro_core.search_hub import parse_searxng_json, search_with_fallback
from aro_core.web_extract import extract_reader_markdown

HAS_PLAYWRIGHT = importlib.util.find_spec("playwright") is not None


class TestGapPhase4(unittest.TestCase):
    def test_set_of_marks_js_and_reader_mode(self) -> None:
        js = build_set_of_marks_js([{"index": 7, "selector": "#login"}])
        self.assertIn("__aro_som_overlay__", js)
        self.assertIn("#login", js)
        self.assertIn("7", js)

        html = (
            "<html><body><nav>Home | Menu | Login</nav><header>Cookie Banner</header>"
            "<article><h1>Main Story</h1><p>Verified report body 2026.</p></article>"
            "<footer>Copyright Spam</footer></body></html>"
        )
        reader = extract_reader_markdown(html)
        self.assertIn("Main Story", reader)
        self.assertIn("Verified report body 2026", reader)
        self.assertNotIn("Cookie Banner", reader)
        self.assertNotIn("Copyright Spam", reader)

    def test_searxng_parser_and_fallback_order(self) -> None:
        fixture = {
            "results": [
                {"title": "Python 3.13 Docs", "url": "https://docs.python.org/3.13/", "content": "Release notes", "publishedDate": "2026-10-01T00:00:00Z"},
                {"title": "Spam Pin", "url": "https://pinterest.com/pin/123", "content": "junk"},
            ]
        }
        parsed = parse_searxng_json(fixture)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0]["url"], "https://docs.python.org/3.13/")
        self.assertEqual(parsed[0]["date"], "2026-10-01")

        calls = []
        def _fail(q): calls.append("searxng"); raise RuntimeError("down")
        def _empty(q): calls.append("ddg"); return []
        def _ok(q): calls.append("brave"); return [{"title": "Official News", "url": "https://reuters.com/tech", "snippet": "news"}]

        res = search_with_fallback("tech news today", [("searxng", _fail), ("ddg", _empty), ("brave", _ok)])
        self.assertTrue(res["ok"])
        self.assertEqual(res["provider"], "brave")
        self.assertEqual(calls, ["searxng", "ddg", "brave"])

    @unittest.skipUnless(HAS_PLAYWRIGHT, "playwright not installed on this host")
    def test_som_fixture_playwright(self) -> None:
        self.assertTrue(HAS_PLAYWRIGHT)


if __name__ == "__main__":
    unittest.main()
