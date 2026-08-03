import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

_CACHE_DIR = Path(__file__).parents[3] / "apify-cache"

load_dotenv()

_ACTOR_ID = "apify~rag-web-browser"
_BASE = "https://api.apify.com/v2"

_BAD_SIGNATURES = (
    "docuclipper",
    "docclipper",
    "captcha",
    "access denied",
    "robot",
    "cloudflare",
    "verify you are human",
    "enable javascript",
    "just a moment",
)
_MIN_CONTENT_LEN = 500

_force_refresh: bool = False


class ApifyFetchError(Exception):
    pass


def _is_bad_content(content: str) -> bool:
    """Return True if content is too short or matches a known redirect/captcha signature."""
    if len(content) < _MIN_CONTENT_LEN:
        return True
    lower = content.lower()
    return any(sig in lower for sig in _BAD_SIGNATURES)


def set_force_refresh(val: bool) -> None:
    """When True, fetch_and_cache() skips the cache read and always re-fetches."""
    global _force_refresh
    _force_refresh = val


def fetch_url(url: str, query: str = "extract all financial data", timeout_secs: int = 60) -> str:
    token = os.getenv("APIFY_TOKEN")
    if not token:
        raise ApifyFetchError("APIFY_TOKEN not set in environment")

    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}

    # 1. Start actor run
    resp = requests.post(
        f"{_BASE}/acts/{_ACTOR_ID}/runs",
        json={"startUrls": [{"url": url}], "query": query},
        headers=headers,
        timeout=30,
    )
    resp.raise_for_status()
    run_id = resp.json()["data"]["id"]

    # 2. Poll until SUCCEEDED or timeout
    deadline = time.monotonic() + timeout_secs
    while True:
        if time.monotonic() > deadline:
            raise ApifyFetchError(f"Timeout after {timeout_secs}s waiting for run {run_id}")

        time.sleep(3)

        status_resp = requests.get(
            f"{_BASE}/actor-runs/{run_id}",
            headers=headers,
            timeout=15,
        )
        status_resp.raise_for_status()
        status = status_resp.json()["data"]["status"]

        if status == "SUCCEEDED":
            break
        if status == "FAILED":
            raise ApifyFetchError(f"Actor run {run_id} failed")

    # 3. Fetch dataset items
    items_resp = requests.get(
        f"{_BASE}/actor-runs/{run_id}/dataset/items",
        headers=headers,
        timeout=15,
    )
    items_resp.raise_for_status()
    items = items_resp.json()

    if not items:
        raise ApifyFetchError(f"Empty dataset for run {run_id}")

    # 4. Return LLM-ready content — actor may use "markdown", "text", or "content"
    item = items[0]
    for key in ("markdown", "text", "content"):
        if key in item and item[key]:
            return item[key]
    raise ApifyFetchError(f"No text content in dataset item. Keys: {list(item.keys())}")


def fetch_and_cache(
    url: str,
    cache_key: str,
    max_age_days: int = 7,
    query: str = "extract all financial data",
    timeout_secs: int = 60,
) -> tuple[str, bool]:
    _CACHE_DIR.mkdir(exist_ok=True)
    cache_file = _CACHE_DIR / f"{cache_key}.md"

    if not _force_refresh and cache_file.exists():
        age_days = (time.time() - cache_file.stat().st_mtime) / 86400
        if age_days < max_age_days:
            cached = cache_file.read_text(encoding="utf-8")
            if not _is_bad_content(cached):
                print(f"✓ cache hit  — {cache_file.relative_to(_CACHE_DIR.parent)} ({age_days:.0f}d old)")
                return cached, True
            # Bad content in cache — delete and re-fetch
            cache_file.unlink()
            print(f"⚠ bad cache  — {cache_key} (redirect/captcha), re-fetching")

    print(f"↓ fetching   — {url} ...")
    content = fetch_url(url, query=query, timeout_secs=timeout_secs)
    if _is_bad_content(content):
        raise ApifyFetchError(
            f"Bad content from {url} (len={len(content)}, likely redirect or captcha). "
            "Not caching. Try again later or check the URL."
        )
    cache_file.write_text(content, encoding="utf-8")
    print(f"✓ cached     — {cache_file.relative_to(_CACHE_DIR.parent)}")
    return content, False
