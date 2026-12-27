"""Research quality engine: DDG redirect unwrapper, junk filter, fact/date check, and anti-cop-out gate."""

from __future__ import annotations

import re
import time
import urllib.parse
from typing import Any

JUNK_DOMAINS = frozenset({
    "pinterest.com",
    "quora.com",
    "facebook.com",
    "instagram.com",
    "tiktok.com",
    "linkedin.com/pulse",
    "spam-example.invalid",
})

COP_OUT_PHRASES = (
    "khud check kar lo",
    "aap khud dekh lo",
    "check it yourself",
    "verify it yourself",
    "i cannot browse",
    "i don't have access to the internet",
    "cannot verify right now",
)

_GREETING_RE = re.compile(
    r"^\s*(?:hi|hello|hey|namaste|salam|yo|good\s+(?:morning|afternoon|evening)|kya\s+haal(?:\s+hai)?|kaise\s+ho)(?:\s+(?:bhai|bro|ji|aro|yaar|dost))?[!.?\s]*$",
    flags=re.I,
)
_BROWSER_RE = re.compile(
    r"\b(?:open|click|type|scroll|screenshot|login|sign\s*in|tab|browser|form|page|button|submit|captcha)\b",
    flags=re.I,
)
_CREATION_RE = re.compile(
    r"\b(?:create|build|write|generate|bnao|banao|likho|save|file|app|script|pdf|csv|xlsx|ics|report)\b",
    flags=re.I,
)
_RESEARCH_RE = re.compile(
    r"\b(?:research|compare|benchmark|stats|statistics|latest\s+news|khabar|kitna|price\s+of|market\s+share|release\s+date)\b",
    flags=re.I,
)


_SOURCES_REQ_RE = re.compile(
    r"\b(?:source|sources|cite|citation|link|links|url|urls|reference|references|official|verified)\b",
    flags=re.I,
)
_FRESHNESS_RE = re.compile(
    r"\b(?:latest|today|news|price|current|aaj|khabar|now|recent)\b",
    flags=re.I,
)


def wants_sources(goal: str) -> bool:
    """Return True only when the owner explicitly asked for sources, links, or citations."""
    return bool(_SOURCES_REQ_RE.search(goal or ""))


def is_freshness_query(query: str) -> bool:
    return bool(_FRESHNESS_RE.search(query or ""))


def append_freshness_year(query: str, year: int | None = None) -> str:
    """Append current year to freshness queries when no 4-digit year is already present."""
    q = (query or "").strip()
    if not q or not is_freshness_query(q) or re.search(r"\b20\d{2}\b", q):
        return q
    yr = year if year is not None else int(time.strftime("%Y"))
    return f"{q} {yr}"


def prefer_news_or_official(results: list[dict[str, str]], current_event: bool = False) -> list[dict[str, str]]:
    """For current events, rank news/official domains ahead of Wikipedia."""
    if not current_event:
        return results

    def _score(item: dict[str, str]) -> int:
        u = str(item.get("url", "")).lower()
        if "wikipedia.org" in u:
            return 2
        if any(k in u for k in ("reuters.", "apnews.", "bbc.", "thehindu.", "indianexpress.", ".gov", ".org", "docs.", "blog.")):
            return 0
        return 1

    return sorted(results, key=_score)


def classify_intent(goal: str) -> str:
    """Classify task intent so greetings and browser actions NEVER trigger research grounding."""
    text = (goal or "").strip()
    if _GREETING_RE.match(text):
        return "greeting"
    if _BROWSER_RE.search(text) and not _RESEARCH_RE.search(text):
        return "browser"
    if _RESEARCH_RE.search(text):
        return "research"
    if _CREATION_RE.search(text):
        return "creation"
    return "general"


def unwrap_ddg_url(href: str) -> str:
    """Decode DuckDuckGo redirect URLs (`//duckduckgo.com/l/?uddg=...`) to the real destination URL."""
    if not href:
        return ""
    if href.startswith("//"):
        href = "https:" + href
    parsed = urllib.parse.urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = urllib.parse.parse_qs(parsed.query)
        target = qs.get("uddg", [""])[0]
        if target:
            return urllib.parse.unquote(target)
    return href


def filter_junk_results(results: list[dict[str, str]]) -> list[dict[str, str]]:
    """Deduplicate search results, unwrap redirects, and drop spam/empty/low-signal links."""
    seen: set[str] = set()
    clean: list[dict[str, str]] = []
    for item in results:
        title = str(item.get("title", "")).strip()
        url = unwrap_ddg_url(str(item.get("url", "")).strip())
        if not title or len(title) < 3 or not url.startswith(("http://", "https://")):
            continue
        low_url = url.lower()
        if any(bad in low_url for bad in JUNK_DOMAINS):
            continue
        if low_url in seen:
            continue
        seen.add(low_url)
        entry: dict[str, str] = {"title": title, "url": url, "snippet": str(item.get("snippet", "")).strip()}
        if item.get("date"):
            entry["date"] = str(item["date"]).strip()
        clean.append(entry)
    return clean


def extract_numbers_and_dates(text: str) -> dict[str, list[str]]:
    """Extract numbers/metrics and dates from text for grounded verification."""
    dates = re.findall(
        r"\b(?:\d{4}-\d{2}-\d{2}|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4}|\b20\d{2}\b)\b",
        text,
        flags=re.I,
    )
    numbers = re.findall(r"(?:\$|₹|€|£)?\b\d[\d,]*(?:\.\d+)?%?\b", text)
    return {
        "dates": list(dict.fromkeys(dates))[:10],
        "numbers": list(dict.fromkeys(numbers))[:15],
    }


def validate_research_answer(answer: str, sources: list[str] | None = None, require_grounding: bool = True) -> dict[str, Any]:
    """Validate that a research answer is non-empty, grounded, explains before linking, and has no cop-out phrases."""
    text = (answer or "").strip()
    issues: list[str] = []
    min_len = 25 if require_grounding else 2
    if len(text) < min_len:
        issues.append("Answer is empty or too short.")
    low = text.lower()
    for phrase in COP_OUT_PHRASES:
        if phrase in low:
            issues.append(f"Disallowed cop-out phrase detected: '{phrase}'.")

    if require_grounding:
        urls = list(sources or []) + re.findall(r"https?://[^\s)\]]+", text)
        if not urls:
            issues.append("Missing source link(s) for factual answer.")
        facts = extract_numbers_and_dates(text)
        if not facts["numbers"] and not facts["dates"]:
            issues.append("Missing concrete number or date in research answer.")
        # Check explain-first-then-link (first URL should not be at index 0)
        first_url_pos = text.find("http")
        if first_url_pos == 0:
            issues.append("Explain findings first before placing links.")

    return {"ok": len(issues) == 0, "issues": issues}
