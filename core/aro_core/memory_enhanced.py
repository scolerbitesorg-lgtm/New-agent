"""Phase 1 Enhanced Memory: session_search, hybrid BM25/importance/recency ranking
with optional fastembed/sentence-transformers backend, AI-filtered loading, memory nudges,
and local-only editable UserModel.
"""

from __future__ import annotations

import importlib.util
import json
import math
import re
import time
from pathlib import Path
from typing import Any, Callable

from aro_core.memory import MemoryStore

_STOPWORDS = frozenset({
    "the", "a", "an", "in", "of", "on", "for", "to", "and", "or", "is", "are", "was", "were", "be",
    "we", "did", "what", "how", "about", "that", "this", "with", "at", "by", "from", "it",
})


def _tokenize(text: str) -> list[str]:
    return [t for t in re.sub(r"[^a-z0-9\s]", " ", (text or "").lower()).split() if t and t not in _STOPWORDS]


def detect_embedding_backend() -> str:
    """Detect optional local embedding library; degrades cleanly to pure-stdlib BM25."""
    if importlib.util.find_spec("fastembed") is not None:
        return "fastembed"
    if importlib.util.find_spec("sentence_transformers") is not None:
        return "sentence_transformers"
    return "stdlib-bm25"


def _bm25_score(query_tokens: list[str], doc_tokens: list[str], avgdl: float, df_map: dict[str, int], total_docs: int) -> float:
    if not query_tokens or not doc_tokens:
        return 0.0
    k1, b = 1.5, 0.75
    dl = len(doc_tokens)
    tf_map: dict[str, int] = {}
    for t in doc_tokens:
        tf_map[t] = tf_map.get(t, 0) + 1
    score = 0.0
    for qt in set(query_tokens):
        tf = tf_map.get(qt, 0)
        if tf == 0:
            continue
        df = df_map.get(qt, 0)
        idf = math.log(1.0 + (total_docs - df + 0.5) / (df + 0.5))
        denom = tf + k1 * (1.0 - b + b * (dl / max(1.0, avgdl)))
        score += idf * ((tf * (k1 + 1.0)) / denom)
    return score


def hybrid_rank_memories(
    query: str,
    entries: list[dict[str, Any]],
    *,
    now: float | None = None,
    half_life_days: float = 30.0,
    limit: int = 8,
    vector_fn: Callable[[str, str], float] | None = None,
) -> list[dict[str, Any]]:
    """Rank memories using BM25 + optional vector cosine + importance + exponential time decay."""
    if not entries:
        return []
    ts_now = time.time() if now is None else now
    q_toks = _tokenize(query)
    doc_tok_lists = [_tokenize(f"{e.get('title', '')} {e.get('content', '')} {e.get('tags', '')}") for e in entries]
    avgdl = sum(len(d) for d in doc_tok_lists) / max(1, len(doc_tok_lists))
    df_map: dict[str, int] = {}
    for d in doc_tok_lists:
        for tok in set(d):
            df_map[tok] = df_map.get(tok, 0) + 1

    scored: list[tuple[float, dict[str, Any]]] = []
    for e, dtoks in zip(entries, doc_tok_lists):
        bm25 = _bm25_score(q_toks, dtoks, avgdl, df_map, len(entries))
        imp = max(0.1, min(2.0, float(e.get("importance", 1.0))))
        updated = float(e.get("updated_at") or e.get("created_at") or ts_now)
        age_days = max(0.0, (ts_now - updated) / 86400.0)
        decay = 0.5 ** (age_days / max(1.0, half_life_days))
        vec = float(vector_fn(query, f"{e.get('title', '')} {e.get('content', '')}")) if vector_fn else 0.0
        total = (bm25 * 1.0 + vec * 2.0) * imp * (0.4 + 0.6 * decay)
        if total > 0 or not q_toks:
            scored.append((round(total, 4), {**e, "hybrid_score": round(total, 4)}))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:limit]]


def consolidate_hybrid_memories(
    entries: list[dict[str, Any]],
    *,
    now: float | None = None,
    expire_days: float = 90.0,
) -> dict[str, Any]:
    """Dedupe near-identical memories, merge complementary facts, and expire stale low-importance items."""
    ts_now = time.time() if now is None else now
    kept: list[dict[str, Any]] = []
    expired = 0
    merged = 0
    seen_sigs: dict[str, dict[str, Any]] = {}

    for e in entries:
        imp = float(e.get("importance", 1.0))
        updated = float(e.get("updated_at") or e.get("created_at") or ts_now)
        if imp < 0.5 and ((ts_now - updated) / 86400.0) > expire_days:
            expired += 1
            continue
        sig = " ".join(sorted(set(_tokenize(f"{e.get('title', '')} {e.get('tags', '')}"))))
        if sig and sig in seen_sigs:
            existing = seen_sigs[sig]
            if str(e.get("content", "")) not in str(existing.get("content", "")):
                existing["content"] = f"{existing.get('content', '')}; {e.get('content', '')}".strip("; ")
                existing["importance"] = max(float(existing.get("importance", 1.0)), imp)
            merged += 1
        else:
            copy_e = dict(e)
            if sig:
                seen_sigs[sig] = copy_e
            kept.append(copy_e)
    return {"kept": kept, "merged": merged, "expired": expired}


def session_search(
    memory: MemoryStore,
    query: str,
    summarizer: Callable[[str, list[dict[str, Any]]], str] | None = None,
    limit: int = 5,
) -> dict[str, Any]:
    """Search past tasks/conversations & memories, returning a concise recap."""
    q_toks = set(_tokenize(query))
    tasks = memory.list_tasks(100)
    candidates: list[dict[str, Any]] = []
    for t in tasks:
        text = f"{t.get('goal', '')} {t.get('result_summary', '')}"
        toks = set(_tokenize(text))
        overlap = len(q_toks & toks)
        if overlap > 0:
            candidates.append({
                "kind": "task",
                "id": t.get("task_id"),
                "title": str(t.get("goal", ""))[:120],
                "content": str(t.get("result_summary", ""))[:400],
                "score": overlap,
                "status": t.get("status", ""),
            })
    for m in memory.search_memory(query, limit=limit):
        candidates.append({
            "kind": "memory",
            "id": m.get("id"),
            "title": m.get("title", ""),
            "content": str(m.get("content", ""))[:400],
            "score": 1,
        })
    candidates.sort(key=lambda x: x["score"], reverse=True)
    top = candidates[:limit]
    if summarizer is not None and top:
        recap = summarizer(query, top)
    elif top:
        recap = " | ".join(f"{c['title']}: {c['content'][:120]}" for c in top[:3])
    else:
        recap = f"No past sessions matched '{query}'."
    return {"query": query, "matches": top, "recap": recap}


def ai_filter_memories(
    candidates: list[dict[str, Any]],
    goal: str,
    *,
    token_budget: int = 400,
    filter_fn: Callable[[str, list[dict[str, Any]]], list[dict[str, Any]]] | None = None,
    redactor: Any = None,
) -> list[dict[str, Any]]:
    """Filter top-N memories to the most relevant few within strict token budget; never inject secrets."""
    chosen = filter_fn(goal, candidates) if filter_fn is not None else hybrid_rank_memories(goal, candidates, limit=6)
    char_budget = max(80, int(token_budget) * 4)
    used = 0
    out: list[dict[str, Any]] = []
    for item in chosen:
        title = str(item.get("title", ""))
        content = str(item.get("content", ""))
        if redactor is not None:
            title = redactor.redact(title)
            content = redactor.redact(content)
        # Skip entries containing detected secret markers
        if "[REDACTED]" in content and len(content) <= 20:
            continue
        cost = len(title) + len(content) + 16
        if used + cost > char_budget and out:
            break
        out.append({**item, "title": title, "content": content})
        used += cost
    return out


def propose_memory_nudges(goal: str, summary: str, tools_executed: list[str]) -> list[dict[str, Any]]:
    """Propose 1-3 short reviewable memory entries after a task completes."""
    nudges: list[dict[str, Any]] = []
    clean_goal = (goal or "").strip()[:120]
    clean_sum = (summary or "").strip()[:220]
    if clean_sum:
        nudges.append({
            "category": "task_lesson",
            "title": clean_goal or "Recent task",
            "content": clean_sum,
            "importance": 1.0,
            "reviewable": True,
        })
    if tools_executed:
        uniq = list(dict.fromkeys(tools_executed))[:5]
        nudges.append({
            "category": "workflow",
            "title": f"Tools used for: {clean_goal[:60]}",
            "content": f"Successful tool sequence: {' -> '.join(uniq)}",
            "importance": 0.8,
            "reviewable": True,
        })
    return nudges[:3]


class UserModel:
    """Compact local-only editable owner profile with forget support (no cloud service)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save(self, data: dict[str, dict[str, Any]]) -> None:
        self.path.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False), encoding="utf-8")

    def set_fact(self, key: str, value: str, source: str = "owner_stated") -> dict[str, Any]:
        clean_k = key.strip().lower()
        data = self._load()
        data[clean_k] = {"value": value.strip(), "source": source, "updated_at": time.time()}
        self._save(data)
        return {"key": clean_k, **data[clean_k]}

    def list_facts(self) -> dict[str, dict[str, Any]]:
        return self._load()

    def forget(self, key: str) -> bool:
        clean_k = key.strip().lower()
        data = self._load()
        if clean_k not in data:
            return False
        del data[clean_k]
        self._save(data)
        return True

    def forget_all(self) -> None:
        self._save({})
