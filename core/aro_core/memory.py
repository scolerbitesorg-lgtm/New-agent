"""Hybrid Markdown + SQLite FTS5 memory engine and trajectory logger."""

from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any

from aro_core.config import AROConfig, MARKDOWN_CONFIG_FILES


class MemoryStore:
    """Persistent memory combining OpenClaw Markdown files and Hermes SQLite FTS5."""

    def __init__(self, cfg: AROConfig) -> None:
        self.cfg = cfg
        self.conn = sqlite3.connect(str(cfg.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        cur = self.conn.cursor()
        cur.executescript(
            """
            PRAGMA journal_mode=WAL;

            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                category TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                title,
                content,
                tags,
                content='memories',
                content_rowid='id'
            );

            CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
                INSERT INTO memories_fts(rowid, title, content, tags)
                VALUES (new.id, new.title, new.content, new.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, title, content, tags)
                VALUES ('delete', old.id, old.title, old.content, old.tags);
            END;

            CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
                INSERT INTO memories_fts(memories_fts, rowid, title, content, tags)
                VALUES ('delete', old.id, old.title, old.content, old.tags);
                INSERT INTO memories_fts(rowid, title, content, tags)
                VALUES (new.id, new.title, new.content, new.tags);
            END;

            CREATE TABLE IF NOT EXISTS tasks (
                task_id TEXT PRIMARY KEY,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                parent_id TEXT DEFAULT NULL,
                depth INTEGER DEFAULT 0,
                plan_json TEXT DEFAULT '[]',
                current_step INTEGER DEFAULT 0,
                result_summary TEXT DEFAULT '',
                error TEXT DEFAULT '',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS failure_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL,
                step_name TEXT NOT NULL,
                approach TEXT NOT NULL,
                error_msg TEXT NOT NULL,
                created_at REAL NOT NULL
            );

            CREATE TABLE IF NOT EXISTS memory_blocks (
                block_name TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                max_chars INTEGER DEFAULT 2000,
                updated_at REAL NOT NULL
            );
            """
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def read_markdown_configs(self) -> dict[str, str]:
        """Read OpenClaw-style Markdown configs from /agent/memory."""
        docs: dict[str, str] = {}
        for name in MARKDOWN_CONFIG_FILES:
            path = self.cfg.memory_dir / name
            if path.is_file():
                docs[name] = path.read_text(encoding="utf-8", errors="replace")
        return docs

    def build_persona_prompt(self, max_chars: int = 4500) -> str:
        """Assemble concise system prompt context from SOUL, AGENTS, USER, TOOLS, MEMORY, and self-edited blocks."""
        parts: list[str] = []
        for name, content in self.read_markdown_configs().items():
            trimmed = content.strip()
            if trimmed:
                parts.append(f"=== {name} ===\n{trimmed}")
        for blk in self.list_blocks():
            if blk["content"].strip():
                parts.append(f"=== BLOCK:{blk['block_name']} ===\n{blk['content'].strip()}")
        joined = "\n\n".join(parts)
        return joined[:max_chars]

    def set_block(self, block_name: str, content: str, max_chars: int = 2000) -> dict[str, Any]:
        """Create or overwrite a bounded self-editing memory block (Hermes/Letta style)."""
        key = block_name.strip().lower()
        if not key:
            raise ValueError("Block name cannot be empty")
        trimmed = content.strip()[:max_chars]
        now = time.time()
        self.conn.execute(
            """
            INSERT INTO memory_blocks (block_name, content, max_chars, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(block_name) DO UPDATE SET
                content=excluded.content,
                max_chars=excluded.max_chars,
                updated_at=excluded.updated_at
            """,
            (key, trimmed, max_chars, now),
        )
        self.conn.commit()
        return {"block_name": key, "chars": len(trimmed), "max_chars": max_chars}

    def get_block(self, block_name: str) -> str:
        row = self.conn.execute(
            "SELECT content FROM memory_blocks WHERE block_name = ?",
            (block_name.strip().lower(),),
        ).fetchone()
        return str(row["content"]) if row else ""

    def list_blocks(self) -> list[dict[str, Any]]:
        rows = self.conn.execute("SELECT block_name, content, max_chars, updated_at FROM memory_blocks ORDER BY block_name").fetchall()
        return [dict(r) for r in rows]

    def consolidate_memories(self) -> dict[str, int]:
        """Deduplicate identical memories and merge redundant entries into concise records."""
        rows = self.conn.execute("SELECT id, category, title, content, tags FROM memories ORDER BY updated_at DESC").fetchall()
        seen: set[tuple[str, str]] = set()
        removed = 0
        for r in rows:
            sig = (str(r["category"]).lower(), str(r["content"]).strip().lower())
            if sig in seen:
                self.conn.execute("DELETE FROM memories WHERE id = ?", (r["id"],))
                removed += 1
            else:
                seen.add(sig)
        self.conn.commit()
        return {"kept": len(seen), "deduplicated": removed}

    def save_memory(self, category: str, title: str, content: str, tags: str = "") -> int:
        """Insert a structured memory entry into SQLite + FTS5."""
        now = time.time()
        cur = self.conn.cursor()
        cur.execute(
            """
            INSERT INTO memories (category, title, content, tags, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (category.strip(), title.strip(), content.strip(), tags.strip(), now, now),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def search_memory(self, query: str, limit: int = 8) -> list[dict[str, Any]]:
        """Full-text search memories; falls back to LIKE if FTS syntax is invalid."""
        q = query.strip()
        if not q:
            return self.recent_memories(limit)
        cur = self.conn.cursor()
        try:
            # Quote tokens safely for FTS5
            tokens = [f'"{tok.replace(chr(34), "")}"' for tok in q.split() if tok.strip()]
            fts_query = " OR ".join(tokens) if tokens else f'"{q}"'
            rows = cur.execute(
                """
                SELECT m.id, m.category, m.title, m.content, m.tags, m.updated_at
                FROM memories_fts f
                JOIN memories m ON m.id = f.rowid
                WHERE memories_fts MATCH ?
                ORDER BY bm25(memories_fts)
                LIMIT ?
                """,
                (fts_query, limit),
            ).fetchall()
        except sqlite3.OperationalError:
            like = f"%{q}%"
            rows = cur.execute(
                """
                SELECT id, category, title, content, tags, updated_at
                FROM memories
                WHERE title LIKE ? OR content LIKE ? OR tags LIKE ?
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def recent_memories(self, limit: int = 10) -> list[dict[str, Any]]:
        """Return most recently updated memories."""
        rows = self.conn.execute(
            "SELECT id, category, title, content, tags, updated_at FROM memories ORDER BY updated_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def append_lesson(self, task_id: str, goal: str, lesson_lines: list[str]) -> None:
        """Record a concise 3-line lesson learned in MEMORY.md and SQLite."""
        cleaned = [line.strip() for line in lesson_lines if line.strip()][:3]
        if not cleaned:
            return
        body = "\n".join(f"- {line}" for line in cleaned)
        self.save_memory("lesson", f"Task {task_id}: {goal[:60]}", body, tags="lesson")

        mem_md = self.cfg.memory_dir / "MEMORY.md"
        stamp = time.strftime("%Y-%m-%d %H:%M")
        entry = f"\n### [{stamp}] {goal[:80]} (`{task_id}`)\n{body}\n"
        with mem_md.open("a", encoding="utf-8") as fh:
            fh.write(entry)

    def upsert_task(
        self,
        task_id: str,
        goal: str,
        status: str,
        parent_id: str | None = None,
        depth: int = 0,
        plan: list[str] | None = None,
        current_step: int = 0,
        result_summary: str = "",
        error: str = "",
    ) -> None:
        """Create or update task state for crash-safe resumption."""
        now = time.time()
        plan_json = json.dumps(plan or [])
        self.conn.execute(
            """
            INSERT INTO tasks (task_id, goal, status, parent_id, depth, plan_json, current_step, result_summary, error, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                status=excluded.status,
                plan_json=excluded.plan_json,
                current_step=excluded.current_step,
                result_summary=excluded.result_summary,
                error=excluded.error,
                updated_at=excluded.updated_at
            """,
            (task_id, goal, status, parent_id, depth, plan_json, current_step, result_summary, error, now, now),
        )
        self.conn.commit()

    def get_incomplete_tasks(self) -> list[dict[str, Any]]:
        """Return tasks interrupted mid-flight (running or paused) for crash recovery."""
        rows = self.conn.execute(
            "SELECT * FROM tasks WHERE status IN ('running', 'queued') ORDER BY updated_at ASC"
        ).fetchall()
        return [dict(r) for r in rows]

    def list_tasks(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return recent tasks ordered by newest first."""
        rows = self.conn.execute(
            "SELECT * FROM tasks ORDER BY updated_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def log_failure(self, task_id: str, step_name: str, approach: str, error_msg: str) -> None:
        """Log failed step & approach so the self-improvement loop can diagnose patterns."""
        self.conn.execute(
            """
            INSERT INTO failure_log (task_id, step_name, approach, error_msg, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (task_id, step_name, approach, error_msg[:1000], time.time()),
        )
        self.conn.commit()

    def recent_failures(self, limit: int = 25) -> list[dict[str, Any]]:
        """Return recent logged failures for idle self-improvement analysis."""
        rows = self.conn.execute(
            "SELECT * FROM failure_log ORDER BY created_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def export_trajectory(self, task_id: str, messages: list[dict[str, Any]]) -> Path:
        """Save task conversation trajectory in ShareGPT-compatible JSONL (Hermes/Atropos style)."""
        out_path = self.cfg.trajectories_dir / f"{task_id}.jsonl"
        convo = []
        for msg in messages:
            role = msg.get("role", "assistant")
            mapped = "human" if role == "user" else ("gpt" if role == "assistant" else "system")
            convo.append({"from": mapped, "value": str(msg.get("content", ""))})
        record = {"id": task_id, "conversations": convo, "timestamp": time.time()}
        with out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        return out_path
