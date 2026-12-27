"""DOM snapshot indexer, HTML-to-Markdown converter, and CAPTCHA detector (no bypass/stealth)."""

from __future__ import annotations

import html
import re
from html.parser import HTMLParser
from typing import Any

CAPTCHA_SIGNALS: tuple[str, ...] = (
    "cf-turnstile",
    "challenges.cloudflare.com",
    "g-recaptcha",
    "recaptcha/api.js",
    "hcaptcha.com/1/api.js",
    "h-captcha",
    "verify you are human",
    "are you a robot",
    "unusual traffic from your computer network",
    "altcha",
)


def detect_captcha(content: str, url: str = "") -> tuple[bool, str]:
    """Detect anti-bot / CAPTCHA gates so ARO can pause and ask the owner to complete it manually."""
    hay = f"{url}\n{content}".lower()
    for sig in CAPTCHA_SIGNALS:
        if sig in hay:
            return True, f"Detected human-verification gate ('{sig}'). Pausing for owner action."
    return False, ""


class _DOMIndexer(HTMLParser):
    """Extracts interactive elements with numeric [id] handles and clean Markdown text."""

    INTERACTIVE_TAGS = frozenset({"a", "button", "input", "select", "textarea"})
    SKIP_TAGS = frozenset({"script", "style", "noscript", "svg"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self.elements: list[dict[str, Any]] = []
        self._md_parts: list[str] = []
        self._active_interactive: dict[str, Any] | None = None
        self._heading_level = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        if t in ("h1", "h2", "h3", "h4"):
            self._heading_level = int(t[1])
            self._md_parts.append(f"\n{'#' * self._heading_level} ")
        elif t == "li":
            self._md_parts.append("\n- ")
        elif t in ("p", "div", "br", "tr"):
            self._md_parts.append("\n")

        if t in self.INTERACTIVE_TAGS:
            idx = len(self.elements) + 1
            elem = {
                "id": idx,
                "tag": t,
                "type": attr_map.get("type", ""),
                "name": attr_map.get("name", ""),
                "href": attr_map.get("href", ""),
                "placeholder": attr_map.get("placeholder", ""),
                "aria_label": attr_map.get("aria-label", ""),
                "text": "",
                "selector": self._build_selector(t, attr_map),
            }
            self.elements.append(elem)
            if t in ("a", "button"):
                self._active_interactive = elem

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in self.SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if t in ("h1", "h2", "h3", "h4"):
            self._heading_level = 0
            self._md_parts.append("\n")
        if self._active_interactive is not None and t == self._active_interactive["tag"]:
            elem = self._active_interactive
            label = elem["text"].strip() or elem["aria_label"]
            if t == "a" and elem["href"]:
                self._md_parts.append(f" [{label or elem['href']}]({elem['href']}) ")
            self._active_interactive = None

    def handle_data(self, data: str) -> None:
        if self._skip_depth > 0:
            return
        cleaned = re.sub(r"\s+", " ", data)
        if not cleaned.strip():
            return
        if self._active_interactive is not None:
            self._active_interactive["text"] += (" " + cleaned.strip()).strip()
        else:
            self._md_parts.append(cleaned)

    @staticmethod
    def _build_selector(tag: str, attrs: dict[str, str]) -> str:
        if attrs.get("id"):
            return f"#{attrs['id']}"
        if attrs.get("name"):
            return f"{tag}[name='{attrs['name']}']"
        if attrs.get("aria-label"):
            return f"{tag}[aria-label='{attrs['aria-label']}']"
        if attrs.get("href") and tag == "a":
            return f"a[href='{attrs['href']}']"
        return tag


def dom_snapshot(raw_html: str) -> dict[str, Any]:
    """Parse HTML into indexed interactive elements ([1], [2]...) and Markdown."""
    parser = _DOMIndexer()
    parser.feed(raw_html)
    parser.close()
    md = html.unescape("".join(parser._md_parts))
    md = re.sub(r"\n{3,}", "\n\n", md).strip()
    return {
        "elements": parser.elements[:120],
        "markdown": md[:12000],
    }


def page_to_markdown(raw_html: str) -> str:
    """Convert an HTML page into clean Markdown."""
    return dom_snapshot(raw_html)["markdown"]


def extract_reader_markdown(raw_html: str, max_chars: int = 12000) -> str:
    """Phase 4.4 Reader mode: strip nav/footer/aside/header/script/style boilerplate for clean RAG ingestion."""
    cleaned = re.sub(
        r"<(script|style|nav|footer|aside|header|noscript|svg|form)[^>]*>.*?</\1>",
        " ",
        raw_html or "",
        flags=re.S | re.I,
    )
    article = re.search(r"<(article|main)[^>]*>(.*?)</\1>", cleaned, flags=re.S | re.I)
    if article:
        cleaned = article.group(2)
    return page_to_markdown(cleaned)[:max_chars]
