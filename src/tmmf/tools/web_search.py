"""Swappable, free web-search transport for the screening invert-gate.

ddgs (DuckDuckGo, no key) is the default; tavily is a fallback when ddgs
returns nothing and TAVILY_API_KEY is set. Mirrors free_llm_client: graceful
degradation, and — because "no news found" is itself a valid signal (→ the
caller marks the name UNCLEAR, never a bargain) — a total miss returns [] rather
than raising.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from typing import Optional

import requests
from ddgs import DDGS
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)
_TIMEOUT = 30
_RETRIES = 1      # DDG throttling is transient; one retry recovers most of it
_RETRY_WAIT = 2.0  # seconds


@dataclass(frozen=True)
class Hit:
    title: str
    url: str
    snippet: str


def _ddgs(query: str, k: int) -> list[Hit]:
    rows = DDGS().text(query, max_results=k)  # type: ignore[attr-defined]
    return [Hit(r.get("title", ""), r.get("href", ""), r.get("body", "")) for r in rows]


def _tavily(query: str, k: int) -> list[Hit]:
    key = os.getenv("TAVILY_API_KEY")
    resp = requests.post(
        "https://api.tavily.com/search",
        json={"api_key": key, "query": query, "max_results": k},
        timeout=_TIMEOUT,
    )
    resp.raise_for_status()
    results = resp.json().get("results", [])
    return [Hit(r.get("title", ""), r.get("url", ""), r.get("content", "")) for r in results]


def search(query: str, k: int = 5, backend: Optional[str] = None) -> list[Hit]:
    """Return up to ``k`` web hits for ``query``; [] on total failure (never raises)."""
    backend = backend or os.getenv("WEB_SEARCH_BACKEND") or "ddgs"
    fetch = _tavily if backend == "tavily" else _ddgs
    # DuckDuckGo throttles unauthenticated callers intermittently — the same
    # query fails then succeeds seconds later (it surfaces as an SSL-looking
    # "Unsupported protocol version" error). One retry recovers most of them.
    for attempt in range(_RETRIES + 1):
        try:
            hits = fetch(query, k)
            if hits:
                return hits
        except Exception as exc:  # noqa: BLE001 — degrade, don't abort the screen
            logger.warning("web_search: %s failed (%s)", backend, exc)
            if attempt < _RETRIES:
                time.sleep(_RETRY_WAIT)
                continue
        break
    # ponytail: single tavily fallback when the primary is empty/failed and a key exists
    if backend != "tavily" and os.getenv("TAVILY_API_KEY"):
        try:
            return _tavily(query, k)
        except Exception as exc:  # noqa: BLE001
            logger.warning("web_search: tavily fallback failed (%s)", exc)
    return []
