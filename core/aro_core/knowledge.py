"""Phase 1.7 Project Knowledge Base / Document Q&A with chunk citations & untrusted wrapping."""

from __future__ import annotations

import mimetypes
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from aro_core.computer import extract_document
from aro_core.mcp import sanitize_untrusted_result
from aro_core.web_extract import extract_reader_markdown

DEFAULT_MAX_BYTES = 5 * 1024 * 1024  # 5 MB


def chunk_text(text: str, chunk_size: int = 500, overlap: int = 80) -> list[str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    step = max(50, chunk_size - overlap)
    while start < len(clean):
        chunks.append(clean[start : start + chunk_size])
        start += step
    return chunks


class KnowledgeStore:
    """SQLite FTS5 chunk index for project documents with exact source/chunk citations."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(
            """
            PRAGMA journal_mode=WAL;
            CREATE TABLE IF NOT EXISTS kb_chunks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source TEXT NOT NULL,
                mime TEXT NOT NULL,
                chunk_idx INTEGER NOT NULL,
                text TEXT NOT NULL,
                ts REAL NOT NULL
            );
            CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
                text, source, content='kb_chunks', content_rowid='id'
            );
            CREATE TRIGGER IF NOT EXISTS kb_ai AFTER INSERT ON kb_chunks BEGIN
                INSERT INTO kb_fts(rowid, text, source) VALUES (new.id, new.text, new.source);
            END;
            """
        )
        self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def ingest_text(self, source: str, text: str, mime: str = "text/plain", chunk_size: int = 500) -> dict[str, Any]:
        chunks = chunk_text(text, chunk_size=chunk_size)
        if not chunks:
            return {"ok": False, "error": "No extractable text"}
        with self._lock:
            for idx, ch in enumerate(chunks):
                self._conn.execute(
                    "INSERT INTO kb_chunks (source, mime, chunk_idx, text, ts) VALUES (?, ?, ?, ?, ?)",
                    (source, mime, idx, ch, time.time()),
                )
            self._conn.commit()
        return {"ok": True, "source": source, "mime": mime, "chunks_added": len(chunks)}

    def ingest_file(self, path: Path, max_bytes: int = DEFAULT_MAX_BYTES) -> dict[str, Any]:
        p = Path(path).expanduser()
        if not p.is_file():
            return {"ok": False, "error": f"File not found: {p}"}
        if p.stat().st_size > max_bytes:
            return {"ok": False, "error": f"File exceeds max size ({max_bytes} bytes)"}
        mime = mimetypes.guess_type(str(p))[0] or "text/plain"
        ext = p.suffix.lower()
        if ext in (".html", ".htm"):
            text = extract_reader_markdown(p.read_text(encoding="utf-8", errors="replace"))
        elif ext in (".pdf", ".csv", ".xlsx"):
            doc = extract_document(p)
            text = doc.get("text") or str(doc.get("rows", ""))
        else:
            text = p.read_text(encoding="utf-8", errors="replace")
        return self.ingest_text(str(p.name), text, mime=mime)

    def ingest_url(self, url: str, max_bytes: int = DEFAULT_MAX_BYTES) -> dict[str, Any]:
        """Fetch an https:// URL into the KB after DNS SSRF checks, using boilerplate-stripped Reader mode."""
        import urllib.request
        from aro_core.repo_ingest import _is_safe_https_host

        u = (url or "").strip()
        if not u.lower().startswith("https://"):
            return {"ok": False, "status": "rejected_scheme", "error": "Only https:// URLs are allowed for KB ingestion"}
        ip_ok, ip_reason = _is_safe_https_host(u)
        if not ip_ok:
            return {"ok": False, "status": "rejected_ip", "error": ip_reason}
        req = urllib.request.Request(u, headers={"User-Agent": "ARO-Agent/0.3"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                return {"ok": False, "error": f"URL body exceeds max size ({max_bytes} bytes)"}
            ctype = (resp.headers.get("Content-Type") or "text/plain").lower()
            text = raw.decode("utf-8", errors="replace")
        if "html" in ctype:
            text = extract_reader_markdown(text)
        return self.ingest_text(u, text, mime=ctype.split(";")[0].strip())

    def query(self, question: str, top_k: int = 4) -> list[dict[str, Any]]:
        tokens = [re.sub(r"[^a-zA-Z0-9]", "", t) for t in (question or "").split()]
        tokens = [t for t in tokens if len(t) >= 2]
        if not tokens:
            return []
        fts_q = " OR ".join(tokens[:12])
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT c.source, c.chunk_idx, c.text, bm25(kb_fts) AS rank
                FROM kb_fts
                JOIN kb_chunks c ON c.id = kb_fts.rowid
                WHERE kb_fts MATCH ?
                ORDER BY rank
                LIMIT ?
                """,
                (fts_q, top_k),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            safe_txt = sanitize_untrusted_result(str(r["text"]))
            out.append({
                "source": r["source"],
                "chunk_idx": int(r["chunk_idx"]),
                "citation": f"[{r['source']}#chunk-{r['chunk_idx']}]",
                "text": safe_txt,
            })
        return out

    def answer_with_citations(self, question: str, top_k: int = 3) -> dict[str, Any]:
        hits = self.query(question, top_k=top_k)
        if not hits:
            return {"ok": True, "answer": "No matching knowledge chunks found.", "citations": []}
        answer_lines = [f"{h['citation']} {h['text']}" for h in hits]
        return {
            "ok": True,
            "answer": "\n".join(answer_lines),
            "citations": [{"source": h["source"], "chunk_idx": h["chunk_idx"], "citation": h["citation"]} for h in hits],
        }
