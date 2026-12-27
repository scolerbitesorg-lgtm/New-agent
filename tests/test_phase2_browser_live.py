"""Phase 2 Live Browser View tests: marker JS, secret masking, WS frame protocol, timeline, takeover."""

from __future__ import annotations

import base64
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser_live import LiveBrowserStream, TakeoverController, build_marker_js, mask_sensitive_text


class _DummyRedactor:
    def redact(self, text: str) -> str:
        return text.replace("super-vault-pw", "[REDACTED]")


class TestPhase2BrowserLive(unittest.TestCase):
    def test_marker_js_click_and_secret_masked_type(self) -> None:
        js_click = build_marker_js("click", "Login", x=120, y=340, selector="#login-btn", index=7, duration_ms=1000)
        self.assertIn("click [7] Login", js_click)
        self.assertIn("120", js_click)
        self.assertIn("340", js_click)
        self.assertIn("__aro_visual_marker_layer__", js_click)
        self.assertIn("setTimeout", js_click)

        # Typing secret from vault MUST be masked in marker caption
        js_type = build_marker_js("type", "Password", selector="#pw", index=2, typed_text="my-secret", mask_secret=True)
        self.assertNotIn("my-secret", js_type)
        self.assertIn("••••••", js_type)

        masked, was_masked = mask_sensitive_text("pw=super-vault-pw", _DummyRedactor())
        self.assertTrue(was_masked)
        self.assertNotIn("super-vault-pw", masked)

    def test_ws_frame_protocol_timeline_and_takeover(self) -> None:
        emitted: list[dict] = []
        stream = LiveBrowserStream(emitted.append, target_fps=4.0)

        # Fake JPEG frame source
        fake_jpeg = b"\xff\xd8\xff\xe0FAKEJPEG"
        calls = 0

        def _capture():
            nonlocal calls
            calls += 1
            return fake_jpeg, "https://example.com"

        stream.start_loop(_capture)
        time.sleep(0.35)
        stream.stop()

        frames = [e for e in emitted if e["type"] == "browser_frame"]
        self.assertGreaterEqual(len(frames), 1)
        f0 = frames[0]
        self.assertTrue(f0["live"])
        self.assertEqual(f0["mime"], "image/jpeg")
        self.assertEqual(f0["url"], "https://example.com")
        self.assertEqual(base64.b64decode(f0["data_b64"]), fake_jpeg)
        self.assertGreater(f0["fps"], 0)

        # Takeover pause / resume state
        self.assertFalse(stream.takeover.is_paused())
        st_p = stream.takeover.pause("captcha")
        self.assertTrue(st_p["paused"])
        self.assertEqual(st_p["reason"], "captcha")
        st_r = stream.takeover.resume()
        self.assertFalse(st_r["paused"])

        # Timeline entry redacts secrets
        entry = stream.record_step("type", "password field super-vault-pw", "ok", url="https://example.com", screenshot_bytes=fake_jpeg, redactor=_DummyRedactor())
        self.assertNotIn("super-vault-pw", entry["target"])
        self.assertEqual(len(stream.get_timeline()), 1)

        with tempfile.TemporaryDirectory() as tmp:
            rec = LiveBrowserStream.recording_dir(Path(tmp), "task-rec-1")
            self.assertTrue(rec.is_dir())

    def test_takeover_wait_and_fake_page_forwarding(self) -> None:
        import threading

        class _Mouse:
            def __init__(self, log): self.log = log
            def click(self, x, y): self.log.append(("click", x, y))

        class _Keyboard:
            def __init__(self, log): self.log = log
            def type(self, text): self.log.append(("type", text))
            def press(self, key): self.log.append(("key", key))

        class _FakePage:
            def __init__(self):
                self.log = []
                self.mouse = _Mouse(self.log)
                self.keyboard = _Keyboard(self.log)

        tc = TakeoverController()
        page = _FakePage()
        tc.pause("captcha")
        self.assertEqual(tc.forward_input(page, "click", {"x": 42, "y": 99})["action"], "click")
        self.assertEqual(tc.forward_input(page, "type", {"text": "123456"})["length"], 6)
        self.assertEqual(tc.forward_input(page, "key", {"key": "Enter"})["key"], "Enter")
        self.assertEqual(page.log, [("click", 42.0, 99.0), ("type", "123456"), ("key", "Enter")])

        # wait_while_paused times out when still paused, succeeds when resumed
        notes = []
        self.assertFalse(tc.wait_while_paused(timeout=0.1, poll_interval=0.02, notify=notes.append))
        self.assertEqual(len(notes), 1)
        threading.Timer(0.08, tc.resume).start()
        self.assertTrue(tc.wait_while_paused(timeout=1.0, poll_interval=0.02))


if __name__ == "__main__":
    unittest.main()
