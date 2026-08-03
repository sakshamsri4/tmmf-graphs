"""BSE wrapper — thin typed layer over bselib.BSE().

Caller always passes an NSE ticker string. BSE script codes are
auto-discovered via bselib and cached in vault/BSE_CODE_MAP.json.

Responses are cached in bselib-cache/ with per-function TTLs (days).
"""

import json
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, cast

from bselib.bse import BSE as _BSE  # type: ignore[import-untyped]

_BSE_CODE_MAP_PATH = Path(__file__).parents[3] / "vault" / "BSE_CODE_MAP.json"

_CACHE_DIR = Path(__file__).parents[3] / "bselib-cache"

_TTL: dict[str, int] = {
    "get_annual_report_links": 30,
}


class BSEFetchError(Exception):
    pass


def _load_code_map() -> dict[str, str]:
    """Load BSE_CODE_MAP.json — returns {} if missing or corrupt."""
    if not _BSE_CODE_MAP_PATH.exists():
        return {}
    try:
        with _BSE_CODE_MAP_PATH.open(encoding="utf-8") as fh:
            return cast(dict[str, str], json.load(fh))
    except json.JSONDecodeError:
        return {}


def _save_code_map(code_map: dict[str, str]) -> None:
    """Persist code_map to BSE_CODE_MAP.json via atomic temp-file replace."""
    _BSE_CODE_MAP_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_BSE_CODE_MAP_PATH.parent,
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            json.dump(code_map, fh, indent=2)
        tmp.replace(_BSE_CODE_MAP_PATH)
    except Exception:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def _read_cache(ticker: str, fn_key: str) -> Optional[Any]:
    """Return cached value if present and within TTL, else None."""
    p = _CACHE_DIR / ticker / f"{fn_key}.json"
    if not p.exists():
        return None
    age_days = (time.time() - p.stat().st_mtime) / 86400
    if age_days >= _TTL.get(fn_key, 7):
        return None
    try:
        return cast(Any, json.loads(p.read_text(encoding="utf-8")))
    except json.JSONDecodeError:
        return None


def _write_cache(ticker: str, fn_key: str, data: Any) -> None:
    """Write data to bselib-cache/<ticker>/ as JSON via atomic temp-file replace."""
    (_CACHE_DIR / ticker).mkdir(parents=True, exist_ok=True)
    tmp: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_CACHE_DIR / ticker,
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            json.dump(data, fh, indent=2)
        tmp.replace(_CACHE_DIR / ticker / f"{fn_key}.json")
    except Exception:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def get_bse_code(ticker: str) -> str:
    """Return the BSE script code for an NSE ticker.

    Checks vault/BSE_CODE_MAP.json first. On a cache miss, calls
    bselib.BSE().script(ticker), picks the best match, writes the
    result back to the cache file, and returns the code.

    Raises BSEFetchError when bselib returns no results.
    """
    code_map = _load_code_map()
    if ticker in code_map:
        return code_map[ticker]

    try:
        results = cast(list[dict[str, Any]], _BSE().script(ticker))
    except Exception as exc:
        raise BSEFetchError(f"bselib.script() failed for {ticker}: {exc}") from exc

    # bselib.script() is typed as a list but returns a dict (e.g. an error/empty
    # payload) for unmatched tickers — guard so that surfaces as a graceful
    # BSEFetchError instead of a KeyError on results[0] below.
    if not isinstance(results, list) or not results:
        raise BSEFetchError(f"No BSE match for {ticker}")

    # Prefer the entry whose scripId matches the ticker exactly (case-insensitive)
    ticker_upper = ticker.upper()
    match: dict[str, Any] = next(
        (r for r in results if str(r.get("scripId", "")).upper() == ticker_upper),
        results[0],
    )
    code_val = match.get("scripCode")
    if not code_val:
        raise BSEFetchError(f"BSE result for {ticker} missing 'scripCode': {match}")
    code = str(code_val)

    code_map[ticker] = code
    _save_code_map(code_map)
    return code


def get_annual_report_links(ticker: str) -> list[dict[str, Any]]:
    """Return annual report links for the last 5 years.

    Each dict contains at minimum {year, link}.
    Raises BSEFetchError on any failure.
    """
    cached = _read_cache(ticker, "get_annual_report_links")
    if cached is not None:
        return cast(list[dict[str, Any]], cached)
    code = get_bse_code(ticker)
    try:
        result = cast(list[dict[str, Any]], _BSE().annual_reports(code))
    except Exception as exc:
        raise BSEFetchError(f"annual_reports failed for {ticker} (code={code}): {exc}") from exc
    try:
        _write_cache(ticker, "get_annual_report_links", result)
    except Exception as cache_exc:  # noqa: BLE001
        print(f"⚠ cache write failed for {ticker}/get_annual_report_links: {cache_exc}")
    return result
