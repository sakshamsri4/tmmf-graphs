"""NSE wrapper — FREE shareholding + governance data via nsepython.

Caller passes an NSE symbol string (e.g. ``"NAM-INDIA"``, ``"BSE"``). Two
endpoints are wrapped, both fetched through :func:`nsepython.nsefetch`:

* **shareholding** — ``corporate-share-holdings-master`` returns a multi-quarter
  history of promoter % (``pr_and_prgrp``) and public % (``public_val``).
* **governance** — ``corporate-announcements`` returns recent corporate filings.

⚠️ nsepython's live-QUOTE endpoints (``nse_eq`` / ``nse_quote``) are HARD-403
blocked from this machine and are deliberately NOT used here.

The shareholding summary does **not** carry a granular FII/DII split — that lives
only in the linked XBRL attachment. ``fii_pct`` / ``dii_pct`` are therefore set to
``None`` rather than fabricated.

Usage (programmatic)::

    from tmmf.tools.nse_client import get_shareholding, get_governance
    sh = get_shareholding("NAM-INDIA")   # sh["promoter_pct"] == 71.93
    gov = get_governance("NAM-INDIA")    # gov["count"], gov["announcements"]
"""

from __future__ import annotations

from typing import Any, Optional
from urllib.parse import quote

from nsepython import nsefetch  # type: ignore[import-untyped]

_SHAREHOLDING_URL = (
    "https://www.nseindia.com/api/corporate-share-holdings-master"
    "?index=equities&symbol={sym}"
)
_ANNOUNCEMENTS_URL = (
    "https://www.nseindia.com/api/corporate-announcements"
    "?index=equities&symbol={sym}"
)


class NSEFetchError(Exception):
    pass


def _to_float(value: Any) -> Optional[float]:
    """Parse a numeric-ish value to float; return None on missing/garbage."""
    if value is None:
        return None
    try:
        return float(str(value).strip())
    except (TypeError, ValueError):
        return None


def _fetch(url: str) -> Any:
    """Call nsefetch defensively; raise NSEFetchError on empty/None or error."""
    try:
        payload = nsefetch(url)
    except Exception as exc:  # noqa: BLE001 — any nsefetch failure is a fetch error
        raise NSEFetchError(f"nsefetch failed for {url}: {exc}") from exc
    if not payload:
        raise NSEFetchError(f"nsefetch returned empty response for {url}")
    return payload


def _as_rows(payload: Any) -> list[dict[str, Any]]:
    """Normalise an nsefetch payload to a list of row dicts.

    The live endpoints return a bare list, but be defensive: a dict envelope
    wrapping the rows under ``data`` is also tolerated.
    """
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    if isinstance(payload, dict):
        rows = payload.get("data")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def get_shareholding(nse_sym: str) -> dict[str, Any]:
    """Latest promoter/public % plus a multi-quarter trend for ``nse_sym``.

    Returns keys ``promoter_pct``, ``fii_pct``, ``dii_pct``, ``public_pct``
    (latest quarter) and ``trend`` — a list of ``{quarter, promoter_pct,
    public_pct}`` newest-first.

    FII/DII are not in the summary feed, so ``fii_pct`` / ``dii_pct`` are always
    ``None`` (the data lives in the linked XBRL, not fabricated here).
    """
    payload = _fetch(_SHAREHOLDING_URL.format(sym=quote(nse_sym, safe="")))
    rows = _as_rows(payload)

    trend: list[dict[str, Any]] = []
    for row in rows:
        trend.append(
            {
                "quarter": row.get("date"),
                "promoter_pct": _to_float(row.get("pr_and_prgrp")),
                "public_pct": _to_float(row.get("public_val")),
            }
        )

    latest = trend[0] if trend else {}
    return {
        "promoter_pct": latest.get("promoter_pct"),
        "fii_pct": None,
        "dii_pct": None,
        "public_pct": latest.get("public_pct"),
        "trend": trend,
    }


def get_governance(nse_sym: str) -> dict[str, Any]:
    """Recent corporate announcements / governance filings for ``nse_sym``.

    Returns ``announcements`` — a list of ``{date, subject, attachment?}`` — and
    ``count`` (number of announcements parsed).
    """
    payload = _fetch(_ANNOUNCEMENTS_URL.format(sym=quote(nse_sym, safe="")))
    rows = _as_rows(payload)

    announcements: list[dict[str, Any]] = []
    for row in rows:
        item: dict[str, Any] = {
            "date": row.get("an_dt") or row.get("sort_date"),
            "subject": row.get("desc") or row.get("attchmntText"),
        }
        attachment = row.get("attchmntFile")
        if attachment:
            item["attachment"] = attachment
        announcements.append(item)

    return {"announcements": announcements, "count": len(announcements)}
