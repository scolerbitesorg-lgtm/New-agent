"""A1 Vault backend tests: explicitly test both `stdlib` and `fernet` backends."""

from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.vault import SecretVault, _xor_stream

HAS_CRYPTOGRAPHY = importlib.util.find_spec("cryptography") is not None


def _write_v1_vault(vdir: Path, passphrase: str, secrets_map: dict[str, str]) -> None:
    vdir.mkdir(parents=True, exist_ok=True)
    old_key = hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), b"aro-vault-v1", 200_000)
    nonce = b"\x02" * 16
    enc_k = hashlib.sha256(old_key + b":enc").digest()
    mac_k = hashlib.sha256(old_key + b":mac").digest()
    ct = _xor_stream(json.dumps(secrets_map).encode("utf-8"), enc_k, nonce)
    mac = hmac.new(mac_k, nonce + ct, hashlib.sha256).digest()
    (vdir / "secrets.enc.json").write_text(
        json.dumps(
            {
                "v": "1",
                "n": base64.b64encode(nonce).decode("ascii"),
                "c": base64.b64encode(ct).decode("ascii"),
                "m": base64.b64encode(mac).decode("ascii"),
            }
        ),
        encoding="utf-8",
    )


class TestVaultBackends(unittest.TestCase):
    def _run_common_suite(self, backend: str, expected_prefix: str) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_VAULT_BACKEND": backend}, clear=False):
            vdir = Path(tmp) / "vault"
            kpath = Path(tmp) / "keys" / "master.key"
            v = SecretVault(vdir, passphrase="correct-passphrase", key_path=kpath)
            v.set("API_TOKEN", "tok-secret-12345")
            self.assertEqual(v.get("API_TOKEN"), "tok-secret-12345")
            env_data = json.loads((vdir / "secrets.enc.json").read_text(encoding="utf-8"))
            self.assertEqual(env_data["v"], expected_prefix)

            # Wrong key -> must raise ValueError("Vault authentication failed...")
            bad = SecretVault(vdir, passphrase="wrong-passphrase", key_path=kpath)
            with self.assertRaises(ValueError) as ctx:
                bad.get("API_TOKEN")
            self.assertIn("Vault authentication failed", str(ctx.exception))

            # Tampered ciphertext -> must raise ValueError("Vault authentication failed...")
            tampered_dir = Path(tmp) / "tampered"
            tv = SecretVault(tampered_dir, passphrase="correct-passphrase", key_path=kpath)
            tv.set("K", "V123456")
            raw = json.loads((tampered_dir / "secrets.enc.json").read_text(encoding="utf-8"))
            field = "t" if "t" in raw else "c"
            s = raw[field]
            # Flip a base64 character in the middle of the payload: changing one near the
            # end can land in padding bits and decode to identical bytes (a no-op "tamper").
            mid = len(s) // 2
            flip = "A" if s[mid] != "A" else "B"
            raw[field] = s[:mid] + flip + s[mid + 1:]
            (tampered_dir / "secrets.enc.json").write_text(json.dumps(raw), encoding="utf-8")
            with self.assertRaises(ValueError) as ctx2:
                tv.get("K")
            self.assertIn("Vault authentication failed", str(ctx2.exception))

            # v1 -> v2 migration
            v1_dir = Path(tmp) / "v1"
            _write_v1_vault(v1_dir, "legacy-pw", {"LEGACY": "migrated-ok"})
            mig = SecretVault(v1_dir, passphrase="legacy-pw", key_path=kpath)
            self.assertEqual(mig.get("LEGACY"), "migrated-ok")
            mig_env = json.loads((v1_dir / "secrets.enc.json").read_text(encoding="utf-8"))
            self.assertEqual(mig_env["v"], expected_prefix)

    def test_stdlib_backend_full_suite(self) -> None:
        self._run_common_suite("stdlib", "2-scrypt-etm")

    @unittest.skipUnless(HAS_CRYPTOGRAPHY, "cryptography package not installed on this host")
    def test_fernet_backend_full_suite(self) -> None:
        self._run_common_suite("fernet", "2-fernet")

    @unittest.skipUnless(HAS_CRYPTOGRAPHY, "cryptography package not installed on this host")
    def test_stdlib_to_fernet_migration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vdir = Path(tmp) / "mig"
            kpath = Path(tmp) / "keys" / "m.key"
            with patch.dict(os.environ, {"ARO_VAULT_BACKEND": "stdlib"}, clear=False):
                sv = SecretVault(vdir, passphrase="shared-pw", key_path=kpath)
                sv.set("MIG_KEY", "migrated-secret-value")
                self.assertEqual(json.loads((vdir / "secrets.enc.json").read_text(encoding="utf-8"))["v"], "2-scrypt-etm")

            with patch.dict(os.environ, {"ARO_VAULT_BACKEND": "fernet"}, clear=False):
                fv = SecretVault(vdir, passphrase="shared-pw", key_path=kpath)
                self.assertEqual(fv.get("MIG_KEY"), "migrated-secret-value")
                self.assertEqual(json.loads((vdir / "secrets.enc.json").read_text(encoding="utf-8"))["v"], "2-fernet")


if __name__ == "__main__":
    unittest.main()
