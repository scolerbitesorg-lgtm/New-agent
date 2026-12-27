"""Phase 4 Repo Ingestion tests: MIT ingests + searchable card, no-license refused,
GPL refused, and wrapped capability staged as a tested plugin.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.config import AROConfig
from aro_core.memory import MemoryStore
from aro_core.plugins import PluginManager
from aro_core.repo_ingest import repo_ingest

MIT_TEXT = """MIT License

Copyright (c) 2026 Example Author

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction.
"""

GPL_TEXT = """GNU GENERAL PUBLIC LICENSE
Version 3, 29 June 2007
"""


class TestPhase4RepoIngest(unittest.TestCase):
    def test_mit_repo_ingests_and_card_is_searchable(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "tiny-mit-tool"
            src.mkdir()
            (src / "LICENSE").write_text(MIT_TEXT, encoding="utf-8")
            (src / "README.md").write_text("# Tiny MIT Tool\nConverts text slugs cleanly.\n", encoding="utf-8")
            (src / "main.py").write_text("def slugify(s): return s.lower().replace(' ', '-')\n", encoding="utf-8")
            (src / "tests").mkdir()

            cfg = AROConfig.load(Path(tmp) / "aro_home")
            mem = MemoryStore(cfg)
            try:
                res = repo_ingest(str(src), cfg, mem, owner_approved=True)
                self.assertTrue(res["ok"])
                self.assertEqual(res["license"]["license"], "MIT License")
                self.assertTrue(Path(res["provenance_file"]).is_file())
                self.assertIn("tiny-mit-tool", Path(res["provenance_file"]).read_text(encoding="utf-8"))
                hits = mem.search_memory("tiny-mit-tool slugify", limit=3)
                self.assertGreaterEqual(len(hits), 1)
                self.assertGreaterEqual(len(res["capabilities"]), 2)

                # Stage a wrapped plugin through Phase 3 flow
                pm = PluginManager(cfg)
                st = pm.create_staged_plugin(
                    "slugwrap", "1.0.0", "Wrapped slugify from tiny-mit-tool (MIT)",
                    "def run(args, ctx):\n    return {'slug': '-'.join(str(args.get('s','')).lower().split())}\n",
                    "import unittest\nfrom tool import run\nclass T(unittest.TestCase):\n    def test_s(self): self.assertEqual(run({'s': 'Hello ARO'}, None)['slug'], 'hello-aro')\n",
                )
                self.assertTrue(st["ok"])
                pm.approve_and_enable("slugwrap")
                with __import__("unittest.mock", fromlist=["patch"]).patch.dict(__import__("os").environ, {"ARO_PLUGIN_ALLOW_UNSAFE_FALLBACK": "1"}, clear=False):
                    self.assertEqual(pm.run_plugin("slugwrap", {"s": "Hello World"})["output"]["slug"], "hello-world")
            finally:
                mem.close()

    def test_no_license_and_gpl_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(Path(tmp) / "aro_home")
            mem = MemoryStore(cfg)
            try:
                no_lic = Path(tmp) / "unlicensed"
                no_lic.mkdir()
                (no_lic / "app.py").write_text("print('hi')\n", encoding="utf-8")
                r1 = repo_ingest(str(no_lic), cfg, mem, owner_approved=True)
                self.assertFalse(r1["ok"])
                self.assertEqual(r1["status"], "refused_license")
                self.assertEqual(r1["license"], "NONE")
                self.assertFalse((cfg.home / "repos" / "unlicensed").exists())

                gpl_repo = Path(tmp) / "gpl-repo"
                gpl_repo.mkdir()
                (gpl_repo / "LICENSE").write_text(GPL_TEXT, encoding="utf-8")
                r2 = repo_ingest(str(gpl_repo), cfg, mem, owner_approved=True)
                self.assertFalse(r2["ok"])
                self.assertEqual(r2["license"], "GPL")
                self.assertFalse((cfg.home / "repos" / "gpl-repo").exists())

                # Phase A3: URL scheme & local path restrictions
                for bad_url in ("file:///etc/passwd", "ext::sh -c id", "ssh://git@example.com/org/repo.git"):
                    rx = repo_ingest(bad_url, cfg, mem)
                    self.assertFalse(rx["ok"], f"Should reject {bad_url}")
                    self.assertEqual(rx["status"], "rejected_scheme")

                # Local path without owner approval -> refused
                r_unapproved = repo_ingest(str(no_lic), cfg, mem, owner_approved=False)
                self.assertFalse(r_unapproved["ok"])
                self.assertEqual(r_unapproved["status"], "approval_required")

                # Protected paths ALWAYS refused even if owner_approved=True
                for protected in (cfg.vault_dir, Path.home() / ".ssh", Path.home() / ".config"):
                    rp = repo_ingest(str(protected), cfg, mem, owner_approved=True)
                    self.assertFalse(rp["ok"], f"Should refuse protected path {protected}")
                    self.assertEqual(rp["status"], "rejected_path")
            finally:
                mem.close()


if __name__ == "__main__":
    unittest.main()
