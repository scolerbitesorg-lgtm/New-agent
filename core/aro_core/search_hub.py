"""Phase 4.3 Pluggable Web Search Hub: SearXNG (first choice when configured) -> DuckDuckGo
-> optional keyed Brave / Tavily / Exa, with automatic fallback, dedup, and freshness year.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from typing import Any, Callable

from aro_core.research import append_freshness_year, filter_junk_results, is_freshness_query, prefer_news_or_official


def parse_searxng_json(data: dict[str, Any]) -> list[dict[str, str]]:
    """Parse a SearXNG `/search?format=json` response into normalized ARO result dicts."""
    out: list[dict[str, str]] = []
    for item in data.get("results") or []:
        entry: dict[str, str] = {
            "title": str(item.get("title", "")).strip(),
            "url": str(item.get("url", "")).strip(),
            "snippet": str(item.get("content", "")).strip(),
        }
        pub = item.get("publishedDate") or item.get("pubdate")
        if pub:
            entry["date"] = str(pub)[:10]
        out.append(entry)
    return filter_junk_results(out)


def search_with_fallback(
    query: str,
    providers: list[tuple[str, Callable[[str], list[dict[str, str]]]]],
    limit: int = 8,
) -> dict[str, Any]:
    """Run search providers in priority order; fall back cleanly on error/empty results."""
    eff_query = append_freshness_year(query)
    fresh = is_freshness_query(eff_query)
    errors: list[str] = []
    for name, fn in providers:
        try:
            raw = fn(eff_query)
            cleaned = prefer_news_or_official(filter_junk_results(raw), current_event=fresh)[:limit]
            if cleaned:
                return {"ok": True, "provider": name, "query": eff_query, "results": cleaned, "errors": errors}
            errors.append(f"{name}: empty")
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return {"ok": False, "provider": "", "query": eff_query, "results": [], "errors": errors}


def build_default_search_providers(vault: Any = None) -> list[tuple[str, Callable[[str], list[dict[str, str]]]]]:
    """Build ordered provider list: SearXNG -> DuckDuckGo -> keyed Brave/Tavily/Exa."""
    providers: list[tuple[str, Callable[[str], list[dict[str, str]]]]] = []

    searx_url = os.environ.get("SEARXNG_URL", "").strip().rstrip("/")
    if searx_url:
        def _searx(q: str) -> list[dict[str, str]]:
            url = f"{searx_url}/search?q={urllib.parse.quote_plus(q)}&format=json"
            with urllib.request.urlopen(url, timeout=10) as resp:
                return parse_searxng_json(json.loads(resp.read().decode("utf-8", errors="replace")))
        providers.append(("searxng", _searx))

    def _ddg(q: str) -> list[dict[str, str]]:
        import html, re
        url = f"https://html.duckduckgo.com/html/?q={urllib.parse.quote_plus(q)}"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (ARO Agent)"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            body = resp.read().decode("utf-8", errors="replace")
        matches = re.findall(r'<a[^>]*class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', body, flags=re.S | re.I)
        return [{"title": re.sub(r"<[^>]+>", "", html.unescape(t)).strip(), "url": html.unescape(h)} for h, t in matches[:12]]
    providers.append(("duckduckgo", _ddg))

    brave_key = os.environ.get("BRAVE_API_KEY", "").strip() or (vault.get("BRAVE_API_KEY") if vault else "") or ""
    if brave_key:
        def _brave(q: str) -> list[dict[str, str]]:
            url = f"https://api.search.brave.com/res/v1/web/search?q={urllib.parse.quote_plus(q)}&count=8"
            req = urllib.request.Request(url, headers={"Accept": "application/json", "X-Subscription-Token": brave_key})
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("description", "")} for i in (data.get("web", {}).get("results") or [])]
        providers.append(("brave", _brave))

    tavily_key = os.environ.get("TAVILY_API_KEY", "").strip() or (vault.get("TAVILY_API_KEY") if vault else "") or ""
    if tavily_key:
        def _tavily(q: str) -> list[dict[str, str]]:
            body = json.dumps({"api_key": tavily_key, "query": q, "max_results": 8}).encode("utf-8")
            req = urllib.request.Request("https://api.tavily.com/search", data=body, headers={"Content-Type": "application/json"}, method="POST")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("content", "")} for i in (data.get("results") or [])]
        providers.append(("tavily", _tavily))

    exa_key = os.environ.get("EXA_API_KEY", "").strip() or (vault.get("EXA_API_KEY") if vault else "") or ""
    if exa_key:
        def _exa(q: str) -> list[dict[str, str]]:
            body = json.dumps({"query": q, "numResults": 8}).encode("utf-8")
            req = urllib.request.Request("https://api.exa.ai/search", data=body, headers={"Content-Type": "application/json", "x-api-key": exa_key}, method="POST")
            with urllib.request.urlopen(req, timeout=12) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return [{"title": i.get("title", ""), "url": i.get("url", ""), "snippet": i.get("text", "")[:240], "date": str(i.get("publishedDate", ""))[:10]} for i in (data.get("results") or [])]
        providers.append(("exa", _exa))

    return providers
