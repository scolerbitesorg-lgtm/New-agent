"""Phase P3-P8 tests: DOM snapshot, Page->Markdown, CAPTCHA detection, XLSX/CSV/RepoMap/MultiEdit, ResearchSwarm, Backup/Restore."""

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "core"))

from aro_core.backup import create_backup, restore_backup
from aro_core.coding import apply_multi_file_edits, build_repo_map, preview_multi_file_diff
from aro_core.computer import desktop_capabilities, extract_document, write_csv_file
from aro_core.config import AROConfig
from aro_core.crew import RoleCrew
from aro_core.web_extract import detect_captcha, dom_snapshot, page_to_markdown


class TestP3ToP8(unittest.TestCase):
    def test_dom_snapshot_markdown_and_captcha_detection(self) -> None:
        sample_html = """
        <html><body>
          <h1>Welcome to ARO</h1>
          <p>Autonomous research portal.</p>
          <a id="docs-link" href="https://example.org/docs">Read Docs</a>
          <input name="email" placeholder="Email" />
          <button aria-label="Submit Form">Submit</button>
        </body></html>
        """
        snap = dom_snapshot(sample_html)
        self.assertEqual(len(snap["elements"]), 3)
        self.assertEqual(snap["elements"][0]["selector"], "#docs-link")
        self.assertIn("# Welcome to ARO", snap["markdown"])
        self.assertIn("[Read Docs](https://example.org/docs)", page_to_markdown(sample_html))

        cap, reason = detect_captcha('<div class="cf-turnstile" data-sitekey="x"></div>', "https://example.com")
        self.assertTrue(cap)
        self.assertIn("cf-turnstile", reason)
        self.assertFalse(detect_captcha("<html><body>Normal page</body></html>")[0])

    def test_documents_csv_and_xlsx_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            csv_path = p / "sales.csv"
            write_csv_file(csv_path, ["item", "qty"], [["apple", 3], ["mango", 5]])
            csv_doc = extract_document(csv_path)
            self.assertEqual(csv_doc["rows_count"], 3)
            self.assertIn("mango", csv_doc["text"])

            # Create a minimal valid .xlsx archive and verify pure-stdlib extraction
            xlsx_path = p / "sheet.xlsx"
            with zipfile.ZipFile(xlsx_path, "w") as zf:
                zf.writestr(
                    "xl/sharedStrings.xml",
                    '<?xml version="1.0"?><sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><si><t>City</t></si><si><t>Delhi</t></si></sst>',
                )
                zf.writestr(
                    "xl/worksheets/sheet1.xml",
                    '<?xml version="1.0"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row><row r="2"><c r="A2" t="s"><v>1</v></c></row></sheetData></worksheet>',
                )
            xlsx_doc = extract_document(xlsx_path)
            self.assertEqual(xlsx_doc["format"], "xlsx")
            self.assertIn("Delhi", xlsx_doc["text"])

            caps = desktop_capabilities()
            self.assertIn("xvfb", caps)

    def test_repo_map_and_multi_file_diff_apply(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            f1 = repo / "alpha.py"
            f2 = repo / "beta.ts"
            f1.write_text("class Engine:\n    def run(self):\n        return 1\n", encoding="utf-8")
            f2.write_text("export function greet() { return 'hi'; }\n", encoding="utf-8")

            rmap = build_repo_map(repo)
            self.assertIn("class Engine(run)", rmap)
            self.assertIn("greet", rmap)

            edits = [
                {"path": str(f1), "target": "return 1", "replacement": "return 42"},
                {"path": str(f2), "target": "'hi'", "replacement": "'namaste'"},
            ]
            diff = preview_multi_file_diff(edits)
            self.assertIn("-        return 1", diff)
            self.assertIn("+        return 42", diff)

            applied = apply_multi_file_edits(edits, backup_dir=repo / ".bak")
            self.assertEqual(len(applied["applied_files"]), 2)
            self.assertIn("return 42", f1.read_text(encoding="utf-8"))
            self.assertTrue((repo / ".bak" / "alpha.py.bak").is_file())

    def test_research_swarm_and_backup_restore(self) -> None:
        crew = RoleCrew(lambda role, goal: {"role": role, "finding": f"Verified: {goal[:35]}"})
        swarm = crew.research_swarm("ARO benchmarks", ["Angle A", "Angle B"])
        self.assertEqual(len(swarm), 2)
        self.assertTrue(all(v["ok"] for v in swarm.values()))

        with tempfile.TemporaryDirectory() as tmp:
            cfg = AROConfig.load(tmp)
            (cfg.memory_dir / "USER.md").write_text("Owner prefers Hinglish\n", encoding="utf-8")
            b_info = create_backup(cfg)
            archive = Path(b_info["archive"])
            self.assertTrue(archive.is_file())

            # Mutate USER.md and verify restore brings original content back
            (cfg.memory_dir / "USER.md").write_text("CORRUPTED", encoding="utf-8")
            r_info = restore_backup(cfg, archive)
            self.assertGreater(r_info["restored_files"], 0)
            self.assertEqual((cfg.memory_dir / "USER.md").read_text(encoding="utf-8"), "Owner prefers Hinglish\n")


if __name__ == "__main__":
    unittest.main()
