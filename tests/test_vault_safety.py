"""Tests for SecretVault encryption, SecretRedactor, and Tirith safety policy."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.safety import evaluate_tool_call
from aro_core.vault import SecretRedactor, SecretVault


class TestVaultAndSafety(unittest.TestCase):
    def test_vault_roundtrip_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vault = SecretVault(Path(tmp), passphrase="owner-strong-passphrase")
            vault.set("GEMINI_API_KEY", "AIzaSySecretToken123456")
            self.assertEqual(vault.get("GEMINI_API_KEY"), "AIzaSySecretToken123456")
            self.assertEqual(vault.list_keys(), ["GEMINI_API_KEY"])

            redactor = SecretRedactor(vault)
            scrubbed = redactor.redact("Failed calling Gemini with key AIzaSySecretToken123456!")
            self.assertNotIn("AIzaSySecretToken123456", scrubbed)
            self.assertIn("[REDACTED]", scrubbed)

            # Wrong passphrase should fail MAC check
            bad_vault = SecretVault(Path(tmp), passphrase="wrong-passphrase")
            with self.assertRaises(ValueError):
                bad_vault.get("GEMINI_API_KEY")

    def test_safety_decisions(self) -> None:
        self.assertEqual(evaluate_tool_call("shell", {"command": "ls -la"}).decision, "allow")
        self.assertEqual(evaluate_tool_call("shell", {"command": "rm -rf /"}).decision, "block")
        self.assertEqual(evaluate_tool_call("shell", {"command": "rm -rf ./old_data"}).decision, "approve")
        self.assertEqual(
            evaluate_tool_call("http_request", {"method": "POST", "url": "https://api.stripe.com/v1/charges"}).decision,
            "approve",
        )
        self.assertEqual(evaluate_tool_call("send_external_message", {"to": "boss"}).decision, "approve")


if __name__ == "__main__":
    unittest.main()
