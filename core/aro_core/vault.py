"""Encrypted secret vault (/agent/vault) and secret redaction engine."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path
from typing import Iterable

ENV_SECRET_KEYS = (
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "NVIDIA_API_KEY",
    "OPENROUTER_API_KEY",
    "TELEGRAM_BOT_TOKEN",
    "ARO_GATEWAY_TOKEN",
    "ARO_VAULT_KEY",
)


def _xor_stream(data: bytes, key: bytes, nonce: bytes) -> bytes:
    """Deterministic SHA-256 counter-mode stream cipher (pure-stdlib fallback)."""
    out = bytearray(len(data))
    offset = 0
    counter = 0
    while offset < len(data):
        block = hashlib.sha256(key + nonce + counter.to_bytes(8, "big")).digest()
        take = min(len(block), len(data) - offset)
        for i in range(take):
            out[offset + i] = data[offset + i] ^ block[i]
        offset += take
        counter += 1
    return bytes(out)


class SecretVault:
    """Authenticated secret storage (Fernet AES+HMAC when `cryptography` is installed, else scrypt+EtM).

    Stores auto-generated keyfile outside `vault_dir` (via `ARO_VAULT_KEY_PATH` or `~/.config/aro/vault.key`)
    so the key is never stored adjacent to `secrets.enc.json`. Auto-migrates legacy v1 vaults.
    """

    def __init__(self, vault_dir: Path, passphrase: str | None = None, key_path: Path | None = None) -> None:
        self.vault_dir = vault_dir
        self.vault_dir.mkdir(parents=True, exist_ok=True)
        self._store_path = self.vault_dir / "secrets.enc.json"
        self._legacy_key_path = self.vault_dir / ".master.key"
        self._key_path = self._resolve_key_path(key_path)
        self._passphrase = passphrase or os.environ.get("ARO_VAULT_KEY", "").strip()
        self._master_key = self._load_or_create_key(self._passphrase)
        self._backend_pref = os.environ.get("ARO_VAULT_BACKEND", "").strip().lower()
        self._fernet = self._init_fernet(self._master_key, self._backend_pref)
        self._key_forms: frozenset[str] = self._build_key_material_forms()

    @staticmethod
    def _forms_for_bytes(data: bytes) -> set[str]:
        if not data:
            return set()
        forms: set[str] = set()
        hx = data.hex()
        forms.add(hx)
        forms.add(hx.upper())
        b64 = base64.b64encode(data).decode("ascii")
        ub64 = base64.urlsafe_b64encode(data).decode("ascii")
        forms.update((b64, b64.rstrip("="), ub64, ub64.rstrip("=")))
        r = repr(data)
        forms.add(r)
        if len(r) > 3 and r.startswith(("b'", 'b"')) and r[-1] == r[1]:
            forms.add(r[2:-1])
        try:
            u8 = data.decode("utf-8")
            if len(u8) >= 6:
                forms.add(u8)
                forms.add(repr(u8))
        except UnicodeDecodeError:
            pass
        l1 = data.decode("latin-1")
        if len(l1) >= 6:
            forms.add(l1)
        return {f for f in forms if f and len(f) >= 6}

    def _build_key_material_forms(self) -> frozenset[str]:
        """Collect all encodings of master key, passphrase, and derived subkeys for redaction."""
        forms: set[str] = set()
        if self._passphrase and len(self._passphrase) >= 6:
            forms.add(self._passphrase)
            forms.add(repr(self._passphrase))
            forms.update(self._forms_for_bytes(self._passphrase.encode("utf-8")))
        enc_key = hashlib.sha256(self._master_key + b":enc").digest()
        mac_key = hashlib.sha256(self._master_key + b":mac").digest()
        for material in (self._master_key, enc_key, mac_key):
            forms.update(self._forms_for_bytes(material))
        return frozenset(forms)

    def key_material_forms(self) -> frozenset[str]:
        """Return precomputed raw/hex/base64/repr forms of vault key material (for SecretRedactor only)."""
        return self._key_forms

    def _resolve_key_path(self, explicit: Path | None) -> Path:
        if explicit is not None:
            return explicit
        env_kp = os.environ.get("ARO_VAULT_KEY_PATH", "").strip()
        if env_kp:
            return Path(env_kp).expanduser().resolve()
        # Store outside vault_dir using a stable hash of vault_dir so separate vaults never collide
        tag = hashlib.sha256(str(self.vault_dir.resolve()).encode("utf-8")).hexdigest()[:12]
        cfg_dir = Path.home() / ".config" / "aro"
        cfg_dir.mkdir(parents=True, exist_ok=True)
        return cfg_dir / f"vault-{tag}.key"

    @staticmethod
    def _derive_scrypt(passphrase: str, salt: bytes) -> bytes:
        return hashlib.scrypt(passphrase.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)

    @staticmethod
    def _init_fernet(key_bytes: bytes, backend_pref: str = ""):
        if backend_pref == "stdlib":
            return None
        try:
            from cryptography.fernet import Fernet  # type: ignore
            return Fernet(base64.urlsafe_b64encode(key_bytes))
        except ImportError as exc:
            if backend_pref == "fernet":
                raise RuntimeError("ARO_VAULT_BACKEND=fernet requested, but `cryptography` is not installed.") from exc
            return None
        except Exception:
            if backend_pref == "fernet":
                raise
            return None

    def _load_or_create_key(self, passphrase: str) -> bytes:
        if passphrase:
            return self._derive_scrypt(passphrase, b"aro-vault-v2-scrypt")
        if self._key_path.is_file():
            return base64.urlsafe_b64decode(self._key_path.read_bytes().strip())
        # Migrate legacy key out of vault_dir if present
        if self._legacy_key_path.is_file():
            raw = self._legacy_key_path.read_bytes().strip()
            key = base64.urlsafe_b64decode(raw)
            self._key_path.parent.mkdir(parents=True, exist_ok=True)
            self._key_path.write_bytes(raw)
            try:
                os.chmod(self._key_path, 0o600)
                self._legacy_key_path.unlink(missing_ok=True)
            except OSError:
                pass
            return key
        key = secrets.token_bytes(32)
        self._key_path.parent.mkdir(parents=True, exist_ok=True)
        self._key_path.write_bytes(base64.urlsafe_b64encode(key))
        try:
            os.chmod(self._key_path, 0o600)
        except OSError:
            pass
        return key

    def cipher_backend(self) -> str:
        return "fernet-aes-hmac" if self._fernet is not None else "stdlib-scrypt-etm"

    def _encrypt(self, plaintext: bytes) -> dict[str, str]:
        if self._fernet is not None:
            token = self._fernet.encrypt(plaintext).decode("ascii")
            return {"v": "2-fernet", "t": token}
        nonce = secrets.token_bytes(16)
        enc_key = hashlib.sha256(self._master_key + b":enc").digest()
        mac_key = hashlib.sha256(self._master_key + b":mac").digest()
        ciphertext = _xor_stream(plaintext, enc_key, nonce)
        mac = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
        return {
            "v": "2-scrypt-etm",
            "n": base64.b64encode(nonce).decode("ascii"),
            "c": base64.b64encode(ciphertext).decode("ascii"),
            "m": base64.b64encode(mac).decode("ascii"),
        }

    def _decrypt(self, payload: dict[str, str]) -> tuple[bytes, bool]:
        """Decrypt v2 or legacy v1 payload. Returns (plaintext, needs_migration)."""
        version = str(payload.get("v", "1"))
        if version == "2-fernet":
            if self._fernet is None:
                raise ValueError("Vault encrypted with Fernet; install `cryptography` (or unset ARO_VAULT_BACKEND=stdlib) to decrypt.")
            try:
                from cryptography.fernet import InvalidToken  # type: ignore
            except ImportError:
                InvalidToken = Exception  # type: ignore[assignment,misc]
            try:
                return self._fernet.decrypt(payload["t"].encode("ascii")), False
            except (InvalidToken, ValueError, TypeError) as exc:
                raise ValueError("Vault authentication failed: invalid key or tampered store") from exc

        nonce = base64.b64decode(payload["n"])
        ciphertext = base64.b64decode(payload["c"])
        mac = base64.b64decode(payload["m"])

        key = (
            hashlib.pbkdf2_hmac("sha256", self._passphrase.encode("utf-8"), b"aro-vault-v1", 200_000)
            if version == "1" and self._passphrase
            else self._master_key
        )
        enc_key = hashlib.sha256(key + b":enc").digest()
        mac_key = hashlib.sha256(key + b":mac").digest()
        expected = hmac.new(mac_key, nonce + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(mac, expected):
            raise ValueError("Vault authentication failed: invalid key or tampered store")
        needs_mig = version == "1" or (self._fernet is not None and version != "2-fernet")
        return _xor_stream(ciphertext, enc_key, nonce), needs_mig

    def _read_all(self) -> dict[str, str]:
        if not self._store_path.is_file():
            return {}
        raw = json.loads(self._store_path.read_text(encoding="utf-8"))
        data, needs_migration = self._decrypt(raw)
        parsed = json.loads(data.decode("utf-8"))
        if needs_migration:
            self._write_all(parsed)
        return parsed

    def _write_all(self, secrets_map: dict[str, str]) -> None:
        encoded = json.dumps(secrets_map, sort_keys=True).encode("utf-8")
        envelope = self._encrypt(encoded)
        self._store_path.write_text(json.dumps(envelope, indent=2), encoding="utf-8")
        try:
            os.chmod(self._store_path, 0o600)
        except OSError:
            pass

    def set(self, name: str, value: str) -> None:
        """Store or update a secret by name."""
        key = name.strip()
        if not key:
            raise ValueError("Secret name cannot be empty")
        data = self._read_all()
        data[key] = value
        self._write_all(data)

    def get(self, name: str) -> str | None:
        """Retrieve a secret by name, or None if missing."""
        return self._read_all().get(name.strip())

    def delete(self, name: str) -> bool:
        """Delete a secret by name; returns True if it existed."""
        data = self._read_all()
        if name.strip() not in data:
            return False
        del data[name.strip()]
        self._write_all(data)
        return True

    def list_keys(self) -> list[str]:
        """Return secret names only (never values)."""
        return sorted(self._read_all().keys())

    def all_values(self) -> list[str]:
        """Return non-empty secret values for redaction registration."""
        return [v for v in self._read_all().values() if v and len(v) >= 6]


class SecretRedactor:
    """Scrubs known secrets and token patterns from logs and chat outputs."""

    def __init__(self, vault: SecretVault | None = None) -> None:
        self._vault = vault
        self._extra: set[str] = set()

    def register(self, values: Iterable[str]) -> None:
        """Register additional sensitive strings for redaction."""
        for val in values:
            if val and len(val) >= 6:
                self._extra.add(val)

    def redact(self, text: str) -> str:
        """Replace all registered secrets and env API keys with [REDACTED]."""
        if not text:
            return text
        candidates = set(self._extra)
        for env_key in ENV_SECRET_KEYS:
            val = os.environ.get(env_key, "")
            if val and len(val) >= 6:
                candidates.add(val)
        if self._vault is not None:
            try:
                candidates.update(self._vault.all_values())
            except Exception:
                pass
            try:
                candidates.update(self._vault.key_material_forms())
            except Exception:
                pass
        result = text
        for secret in sorted(candidates, key=len, reverse=True):
            result = result.replace(secret, "[REDACTED]")
        # Scrub common token shapes even if not yet stored in vault
        import re as _re
        for pat in (
            r"\bAIza[0-9A-Za-z\-_]{20,}\b",
            r"\bsk-[0-9A-Za-z\-_]{20,}\b",
            r"\bgh[pousr]_[0-9A-Za-z]{20,}\b",
            r"\bxox[baprs]-[0-9A-Za-z\-]{16,}\b",
            r"\bgsk_[0-9A-Za-z]{20,}\b",
            r"\bnvapi-[0-9A-Za-z\-_]{20,}\b",
            r"(?i)(Bearer\s+)[0-9A-Za-z\-_\.]{20,}",
        ):
            result = _re.sub(pat, "[REDACTED]", result)
        return result
