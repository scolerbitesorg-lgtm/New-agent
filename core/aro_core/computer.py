"""Computer & document intelligence: PDF/XLSX/CSV/text extraction and desktop controller."""

from __future__ import annotations

import csv
import io
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path
from typing import Any


def read_xlsx_rows(path: Path, max_rows: int = 200) -> list[list[str]]:
    """Pure-stdlib .xlsx reader using zipfile + XML ElementTree (zero external dependencies)."""
    rows: list[list[str]] = []
    with zipfile.ZipFile(path, "r") as zf:
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in zf.namelist():
            root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in root.iter():
                if si.tag.endswith("}si") or si.tag == "si":
                    text_parts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
                    shared_strings.append("".join(text_parts))

        sheet_names = sorted(n for n in zf.namelist() if n.startswith("xl/worksheets/sheet") and n.endswith(".xml"))
        if not sheet_names:
            return rows

        sheet_root = ET.fromstring(zf.read(sheet_names[0]))
        for row_el in sheet_root.iter():
            if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                continue
            vals: list[str] = []
            for cell in row_el:
                if not (cell.tag.endswith("}c") or cell.tag == "c"):
                    continue
                ctype = cell.attrib.get("t", "")
                val_text = ""
                for child in cell:
                    if child.tag.endswith("}v") or child.tag == "v":
                        raw = child.text or ""
                        if ctype == "s" and raw.isdigit() and int(raw) < len(shared_strings):
                            val_text = shared_strings[int(raw)]
                        else:
                            val_text = raw
                    elif child.tag.endswith("}is") or child.tag == "is":
                        val_text = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t") or t.tag == "t")
                vals.append(val_text)
            rows.append(vals)
            if len(rows) >= max_rows:
                break
    return rows


def extract_document(path: Path, max_chars: int = 12000) -> dict[str, Any]:
    """Extract readable text/rows from PDF, XLSX, CSV, JSON, HTML, or Markdown files."""
    if not path.is_file():
        raise FileNotFoundError(f"Document not found: {path}")
    ext = path.suffix.lower()

    if ext == ".xlsx":
        rows = read_xlsx_rows(path)
        preview = "\n".join(" | ".join(r) for r in rows)
        return {"format": "xlsx", "rows_count": len(rows), "text": preview[:max_chars]}

    if ext in (".csv", ".tsv"):
        delim = "\t" if ext == ".tsv" else ","
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            reader = list(csv.reader(fh, delimiter=delim))
        preview = "\n".join(" | ".join(r) for r in reader[:200])
        return {"format": ext.lstrip("."), "rows_count": len(reader), "text": preview[:max_chars]}

    if ext == ".pdf":
        # Try pypdf -> pdftotext -> pure-stdlib PDF text extractor
        try:
            import pypdf  # type: ignore

            reader = pypdf.PdfReader(str(path))
            text = "\n".join((p.extract_text() or "") for p in reader.pages)
            return {"format": "pdf", "pages": len(reader.pages), "text": text[:max_chars]}
        except Exception:
            pass
        if shutil.which("pdftotext"):
            proc = subprocess.run(["pdftotext", str(path), "-"], text=True, capture_output=True, timeout=30)
            if proc.returncode == 0:
                return {"format": "pdf", "text": proc.stdout[:max_chars]}
        # Pure-stdlib PDF extractor: handles both uncompressed and /FlateDecode zlib-compressed streams
        raw_bytes = path.read_bytes()
        chunks: list[bytes] = [raw_bytes]
        for match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw_bytes, flags=re.S):
            stream_data = match.group(1)
            try:
                chunks.append(zlib.decompress(stream_data))
            except zlib.error:
                continue
        text_hits: list[bytes] = []
        for chunk in chunks:
            text_hits.extend(re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", chunk))
        if text_hits:
            decoded = "\n".join(
                t.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\").decode("latin-1", errors="replace")
                for t in text_hits
            )
            extractor = "stdlib-flate" if len(chunks) > 1 else "stdlib-bt"
            return {"format": "pdf", "extractor": extractor, "text": decoded[:max_chars]}
        raise RuntimeError("Unsupported PDF stream encoding; install `pypdf` or `poppler-utils` (`pdftotext`).")

    if ext == ".json":
        obj = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        return {"format": "json", "text": json.dumps(obj, indent=2, ensure_ascii=False)[:max_chars]}

    text = path.read_text(encoding="utf-8", errors="replace")
    return {"format": ext.lstrip(".") or "text", "text": text[:max_chars]}


def write_csv_file(path: Path, headers: list[str], rows: list[list[Any]]) -> str:
    """Write structured tabular data to CSV."""
    path.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    writer = csv.writer(buf)
    if headers:
        writer.writerow(headers)
    writer.writerows(rows)
    path.write_text(buf.getvalue(), encoding="utf-8")
    return str(path)


def _pdf_escape(text: str) -> str:
    safe = text.encode("latin-1", errors="replace").decode("latin-1")
    return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_pdf(path: Path, title: str, lines: list[str]) -> str:
    """Write a valid single/multi-line PDF 1.4 document using pure Python stdlib (no dependencies)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    content_lines = [
        "BT",
        "/F1 16 Tf",
        "50 780 Td",
        f"({_pdf_escape(title)}) Tj",
        "/F1 11 Tf",
        "0 -26 Td",
    ]
    for line in lines[:52]:
        content_lines.append(f"({_pdf_escape(line[:95])}) Tj")
        content_lines.append("0 -14 Td")
    content_lines.append("ET")
    stream_bytes = "\n".join(content_lines).encode("latin-1")

    objects = [
        b"1 0 obj << /Type /Catalog /Pages 2 0 R >> endobj\n",
        b"2 0 obj << /Type /Pages /Kids [3 0 R] /Count 1 >> endobj\n",
        b"3 0 obj << /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >> endobj\n",
        f"4 0 obj << /Length {len(stream_bytes)} >> stream\n".encode("ascii") + stream_bytes + b"\nendstream endobj\n",
        b"5 0 obj << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> endobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)
    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(offsets)}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    buf.extend(
        f"trailer << /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode("ascii")
    )
    path.write_bytes(bytes(buf))
    return str(path)


def desktop_capabilities() -> dict[str, Any]:
    """Inspect Linux desktop automation availability (Xvfb, xdotool, scrot, noVNC)."""
    return {
        "display": bool(__import__("os").environ.get("DISPLAY")),
        "xvfb": bool(shutil.which("Xvfb")),
        "xdotool": bool(shutil.which("xdotool")),
        "scrot": bool(shutil.which("scrot")),
        "novnc": Path("/usr/share/novnc").exists(),
    }
