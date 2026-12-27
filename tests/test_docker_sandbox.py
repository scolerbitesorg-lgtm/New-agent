"""A3 Docker throwaway sandbox isolation tests (runs on Linux server; skips cleanly if Docker absent)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.browser import BrowserPool
from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.skills import SkillRegistry
from aro_core.tools import ToolContext, ToolExecutor
from aro_core.vault import SecretRedactor, SecretVault


def _docker_available() -> bool:
    if not shutil.which("docker"):
        return False
    try:
        r = subprocess.run(["docker", "info"], capture_output=True, timeout=5)
        return r.returncode == 0
    except Exception:
        return False


@unittest.skipUnless(_docker_available(), "Docker daemon not available on this host")
class TestDockerSandboxIsolation(unittest.TestCase):
    def _make_tools(self, tmp: str) -> tuple[ToolExecutor, MemoryStore, Path]:
        cfg = AROConfig.load(tmp)
        cfg.code_sandbox = "docker"
        mem = MemoryStore(cfg)
        vault = SecretVault(cfg.vault_dir, passphrase="test")
        redactor = SecretRedactor(vault)
        skills = SkillRegistry(cfg)
        browsers = BrowserPool(cfg)
        ctx = ToolContext(
            cfg=cfg,
            memory=mem,
            skills=skills,
            vault=vault,
            redactor=redactor,
            browsers=browsers,
            emit_event=lambda _: None,
        )
        return ToolExecutor(ctx), mem, cfg.artifacts_dir / "sandbox"

    def test_sandbox_blocks_shadow_write_network_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"ARO_CODE_SANDBOX": "docker"}, clear=False):
            outside_file = Path(tmp) / "host_victim.txt"
            outside_file.write_text("do-not-delete", encoding="utf-8")
            tools, mem, _ = self._make_tools(tmp)
            try:
                # Call _tool_code_run directly so Docker itself (not the AST speed bump) enforces isolation.
                # 1. Reading /etc/shadow must fail
                with self.assertRaises(RuntimeError):
                    tools._tool_code_run({"language": "python", "code": "open('/etc/shadow').read()"})

                # 2. Writing outside /work must fail (read-only rootfs)
                with self.assertRaises(RuntimeError):
                    tools._tool_code_run({"language": "python", "code": "open('/etc/escape.txt','w').write('x')"})

                # 3. Network access must fail (--network none)
                with self.assertRaises(RuntimeError):
                    tools._tool_code_run(
                        {"language": "python", "code": "import urllib.request; urllib.request.urlopen('https://example.com', timeout=3)"}
                    )

                # 4. Deleting host files outside /work must fail
                with self.assertRaises(RuntimeError):
                    tools._tool_code_run(
                        {"language": "python", "code": f"import os; os.remove({str(outside_file)!r})"}
                    )
                self.assertTrue(outside_file.is_file())
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
