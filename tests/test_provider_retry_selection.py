"""Tests: retry after throttling must re-hit the throttled provider, not the first N candidates.

Regression: three back-to-back Telegram runs exhausted the free Groq TPM. The first pass
throttled groq (429) while the dead OpenRouter keys failed with 402; the retry pass then
re-raced only the first two candidates (both 402) and the task died with
"All raced candidates failed: openrouter:... (HTTP 402)" even though groq would have
answered after a backoff. Retries now follow the candidates that actually throttled.
"""

from __future__ import annotations

import io
import os
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.router import ModelRouter, ProviderEndpoint, _is_retryable


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://example.com", code, "err", {}, io.BytesIO(b'{"error":"x"}'))


def _ep(name: str, tier: str = "fast") -> ProviderEndpoint:
    return ProviderEndpoint(
        name=name,
        kind="openai_compat",
        base_url="https://example.com/v1",
        model=f"{name}-model",
        env_key="FAKE_KEY",
        vault_key="fake",
        tier=tier,
    )


class TestRetryClassification(unittest.TestCase):
    def test_throttle_and_transient_are_retryable(self) -> None:
        for msg in ("groq (HTTP 413)", "groq (HTTP 429)", "groq (HTTP 500)", "read timed out"):
            self.assertTrue(_is_retryable(msg), msg)

    def test_auth_and_payment_are_not_retryable(self) -> None:
        for msg in ("openrouter (HTTP 402)", "groq (HTTP 401)", "groq (HTTP 403)"):
            self.assertFalse(_is_retryable(msg), msg)


class TestRetrySelection(unittest.TestCase):
    def setUp(self) -> None:
        self._env = patch.dict(os.environ, {"ARO_LLM_BACKOFF_SEC": "0"}, clear=False)
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()

    def test_race_retries_throttled_candidate_beyond_first_two(self) -> None:
        router = ModelRouter()
        candidates = [(_ep("dead-a"), "k1", "key1"), (_ep("dead-b"), "k2", "key2"), (_ep("groq"), "k3", "key3")]
        calls: list[str] = []
        groq_attempts = {"n": 0}

        def fake_invoke(ep, kid, key, messages, temperature, max_tokens, tools=None):
            calls.append(ep.name)
            if ep.name == "groq":
                groq_attempts["n"] += 1
                if groq_attempts["n"] == 1:
                    raise RuntimeError("groq (HTTP 429)")
                return {"provider": "groq", "model": ep.model, "content": "ok"}
            raise RuntimeError(f"{ep.name} (HTTP 402)")

        with (
            patch.object(router, "_candidate_calls", return_value=candidates),
            patch.object(router, "_invoke_single", side_effect=fake_invoke),
        ):
            res = router.race_chat([{"role": "user", "content": "hi"}], tier="fast", max_racers=3)
        self.assertEqual(res["content"], "ok")
        self.assertGreaterEqual(groq_attempts["n"], 2, f"groq was not retried: {calls}")

    def test_chat_does_not_retry_permanent_payment_errors(self) -> None:
        router = ModelRouter()
        candidates = [(_ep("dead-a"), "k1", "key1"), (_ep("dead-b"), "k2", "key2")]
        calls: list[str] = []

        def fake_invoke(ep, kid, key, messages, temperature, max_tokens, tools=None):
            calls.append(ep.name)
            raise RuntimeError(f"{ep.name} (HTTP 402)")

        with (
            patch.object(router, "_candidate_calls", return_value=candidates),
            patch.object(router, "_invoke_single", side_effect=fake_invoke),
        ):
            with self.assertRaises(RuntimeError):
                router.chat([{"role": "user", "content": "hi"}], tier="fast")
        self.assertEqual(calls, ["dead-a", "dead-b"], "402 candidates must not be retried")


if __name__ == "__main__":
    unittest.main()
