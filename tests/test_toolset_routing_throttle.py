"""Tests: toolset routing shrinks the LLM payload; groq max_tokens cap; 413 trim retry; 429 backoff retry."""

from __future__ import annotations

import io
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.router import ModelRouter
from aro_core.tools import TOOL_DESCRIPTIONS
from aro_core.toolsets import TOOLSET_TOOLS, get_tool_meta, select_toolsets_for_goal


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.com", code, "err", {}, io.BytesIO(b'{"error":"x"}'))


class TestToolsetRouting(unittest.TestCase):
    def test_core_kept_and_selection_capped(self) -> None:
        available = sorted(TOOLSET_TOOLS)
        picked = select_toolsets_for_goal("write a file with the meeting notes", available)
        self.assertIn("core", picked)
        self.assertIn("files", picked)
        self.assertLessEqual(len(picked), 4)

    def test_fallback_when_goal_has_no_keywords(self) -> None:
        picked = select_toolsets_for_goal("do the thing", sorted(TOOLSET_TOOLS))
        self.assertIn("core", picked)
        self.assertGreaterEqual(len(picked), 2)

    def test_selected_toolsets_shrink_tool_surface(self) -> None:
        available = sorted(TOOLSET_TOOLS)
        picked = set(select_toolsets_for_goal("fetch a web page and save it to a file", available))
        kept = [d for d in TOOL_DESCRIPTIONS if get_tool_meta(d["name"]).toolset in picked]
        self.assertLess(len(kept), len(TOOL_DESCRIPTIONS))
        self.assertLessEqual(len(kept), 25)


    def test_routing_can_be_disabled(self) -> None:
        from aro_core.agent import AROAgent
        from aro_core.config import AROConfig
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            agent = AROAgent(cfg, router=ModelRouter())
            try:
                with patch.dict(os.environ, {"ARO_TOOLSET_ROUTING": "0"}, clear=False):
                    self.assertIsNone(agent._select_toolset_names("write a file"))
                with patch.dict(os.environ, {"ARO_TOOLSET_ROUTING": "1", "ARO_TOOLSET_CLASSIFIER": "0"}, clear=False):
                    picked = agent._select_toolset_names("write a file")
                    self.assertIsInstance(picked, list)
                    self.assertIn("core", picked)
            finally:
                agent.close()


class TestProviderThrottle(unittest.TestCase):
    def setUp(self) -> None:
        self._env = patch.dict(
            os.environ,
            {"GROQ_API_KEY": "fake-groq", "OPENROUTER_API_KEY": "", "ARO_LLM_BACKOFF_SEC": "0"},
            clear=False,
        )
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()
    def _router(self) -> ModelRouter:
        return ModelRouter()

    def test_groq_max_tokens_capped(self) -> None:
        router = self._router()
        seen: dict[str, int] = {}

        def fake_call(ep, key, messages, temperature, max_tokens, tools=None):
            seen["max_tokens"] = max_tokens
            return ("ok", [])

        with patch.object(router, "_call_openai_compat", side_effect=fake_call):
            router.chat([{"role": "user", "content": "hi"}], tier="fast", max_tokens=4000)
        self.assertLessEqual(seen["max_tokens"], 1500)

    def test_413_retries_with_trimmed_payload(self) -> None:
        router = self._router()
        calls: list[dict[str, int]] = []

        def fake_call(ep, key, messages, temperature, max_tokens, tools=None):
            calls.append({"tools": len(tools or []), "chars": sum(len(m["content"]) for m in messages)})
            if len(calls) == 1:
                raise _http_error(413)
            return ("ok", [])

        big_tools = [{"name": f"t{i}", "description": "d", "parameters": {}} for i in range(20)]
        big_msgs = [{"role": "system", "content": "x" * 30000}, {"role": "user", "content": "hi"}]
        with (
            patch.object(router, "_call_openai_compat", side_effect=fake_call),
            patch.dict(os.environ, {"ARO_LLM_BACKOFF_SEC": "0"}),
        ):
            res = router.chat(big_msgs, tier="fast", tools=big_tools)
        self.assertEqual(res["content"], "ok")
        self.assertGreaterEqual(len(calls), 2)
        self.assertLess(calls[1]["tools"], calls[0]["tools"])
        self.assertLess(calls[1]["chars"], calls[0]["chars"])

    def test_429_backoff_then_success(self) -> None:
        router = self._router()
        calls: list[str] = []

        def fake_call(ep, key, messages, temperature, max_tokens, tools=None):
            calls.append(ep.name)
            if len(calls) <= 2:
                raise _http_error(429)
            return ("ok", [])

        with (
            patch.object(router, "_call_openai_compat", side_effect=fake_call),
            patch.dict(os.environ, {"ARO_LLM_BACKOFF_SEC": "0"}),
        ):
            res = router.chat([{"role": "user", "content": "hi"}], tier="fast")
        self.assertEqual(res["content"], "ok")
        self.assertGreaterEqual(len(calls), 3)


if __name__ == "__main__":
    unittest.main()
