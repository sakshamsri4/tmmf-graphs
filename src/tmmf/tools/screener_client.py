"""Screener.in wrapper — parses the PUBLIC company page (no login).

The public screener.in company page is the best free source for 10-year
financials, ROCE/ROE, working-capital days, and the peer-comparison table.

Caller passes an NSE ticker. The page is fetched with a browser User-Agent at
``https://www.screener.in/company/{SYM}/consolidated/`` (falling back to
``/company/{SYM}/`` when the consolidated page lacks the financial tables),
parsed with BeautifulSoup, and the structured result cached in
``screener-cache/<SYM>.json`` with a 7-day TTL.

Mirrors the caching pattern in ``bselib_client`` (atomic temp-file replace).
"""

from __future__ import annotations

import json
import re
import tempfile
import time
from pathlib import Path
from typing import Any, Optional, cast

import requests
from bs4 import BeautifulSoup, Tag

_CACHE_DIR = Path(__file__).parents[3] / "screener-cache"

_TTL_DAYS = 7

_BASE = "https://www.screener.in"

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    )
}

# Financial-statement sections we expect on a populated company page. Used both
# to decide whether the consolidated page is "good enough" and to drive parsing.
_FINANCIAL_SECTION_IDS = ("profit-loss", "balance-sheet", "cash-flow", "ratios")


class ScreenerError(Exception):
    pass


# ---------------------------------------------------------------------------
# Cache helpers (mirror bselib_client._read_cache / _write_cache)
# ---------------------------------------------------------------------------

def _read_cache(sym: str) -> Optional[Any]:
    """Return cached value if present and within TTL, else None."""
    p = _CACHE_DIR / f"{sym}.json"
    if not p.exists():
        return None
    age_days = (time.time() - p.stat().st_mtime) / 86400
    if age_days >= _TTL_DAYS:
        return None
    try:
        return cast(Any, json.loads(p.read_text(encoding="utf-8")))
    except json.JSONDecodeError:
        return None


def _write_cache(sym: str, data: Any) -> None:
    """Write data to screener-cache/<sym>.json via atomic temp-file replace."""
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_CACHE_DIR,
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            json.dump(data, fh, indent=2)
        tmp.replace(_CACHE_DIR / f"{sym}.json")
    except Exception:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


# ---------------------------------------------------------------------------
# Parsing helpers
# ---------------------------------------------------------------------------

def _slug(text: str) -> str:
    """Normalise a label into a snake_case key.

    e.g. "ROCE %" -> "roce_pct", "Working Capital Days" -> "working_capital_days",
    "Stock P/E" -> "stock_pe".  Trailing '+' expander markers are dropped.
    """
    t = text.strip().rstrip("+").strip()
    t = t.replace("%", " pct ").replace("/", " ")
    t = re.sub(r"[^0-9a-zA-Z]+", " ", t).strip().lower()
    return re.sub(r"\s+", "_", t)


def _num(text: str) -> Optional[float]:
    """Parse a screener numeric cell to float; None if not numeric.

    Handles commas, %, ₹, leading '-', and empty cells.
    """
    if text is None:
        return None
    cleaned = text.replace(",", "").replace("%", "").replace("₹", "").strip()
    if not cleaned or cleaned in {"-", "—"}:
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _has_financial_tables(soup: BeautifulSoup) -> bool:
    """True if the page exposes at least one financial-statement table."""
    for sid in _FINANCIAL_SECTION_IDS:
        sec = soup.find("section", id=sid)
        if isinstance(sec, Tag) and sec.find("table") is not None:
            return True
    return False


def _is_populated(parsed: dict[str, Any]) -> bool:
    """True if a parse carries real financial data (not just empty table shells).

    Some companies (e.g. Page Industries, Honeywell, most banks/insurers) report
    no *consolidated* financials, so screener's consolidated page renders the
    section/table structure with blank value cells. That parses without error to
    empty ratios and all-None P&L rows — this guards against treating such a
    hollow page as usable, so ``fetch`` falls back to the standalone page.
    """
    if parsed.get("ratios"):
        return True
    for row in parsed.get("pl_10y") or []:
        if isinstance(row, dict) and any(
            isinstance(v, (int, float)) for k, v in row.items() if k != "year"
        ):
            return True
    return False


def _parse_top_ratios(soup: BeautifulSoup) -> dict[str, Any]:
    """Parse the top ratios card (#top-ratios) — ROCE, ROE, P/E, book value, etc."""
    out: dict[str, Any] = {}
    card = soup.find(id="top-ratios")
    if not isinstance(card, Tag):
        return out
    for li in card.find_all("li"):
        name_el = li.find(class_="name")
        if name_el is None:
            continue
        key = _slug(name_el.get_text(strip=True))
        if not key:
            continue
        nums = li.find_all(class_="number")
        if not nums:
            continue
        # Most rows have one number; "High / Low" has two — keep the first.
        val = _num(nums[0].get_text(strip=True))
        if val is not None:
            out[key] = val
    return out


def _parse_statement_table(soup: BeautifulSoup, section_id: str) -> tuple[list[str], dict[str, list[Optional[float]]]]:
    """Parse a financial-statement table into (year_headers, {row_label: [values]}).

    Returns ([], {}) when the section or its table is absent.
    """
    sec = soup.find("section", id=section_id)
    if not isinstance(sec, Tag):
        return [], {}
    table = sec.find("table")
    if not isinstance(table, Tag):
        return [], {}

    rows = table.find_all("tr")
    if not rows:
        return [], {}

    header_cells = rows[0].find_all(["th", "td"])
    # First header cell is the (empty) label column.
    years = [c.get_text(strip=True) for c in header_cells[1:]]

    data: dict[str, list[Optional[float]]] = {}
    for tr in rows[1:]:
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        label = _slug(cells[0].get_text(strip=True))
        if not label:
            continue
        data[label] = [_num(c.get_text(strip=True)) for c in cells[1:]]
    return years, data


def _rows_by_year(years: list[str], data: dict[str, list[Optional[float]]], field_map: dict[str, str]) -> list[dict[str, Any]]:
    """Pivot a statement table to a per-year list of dicts.

    field_map maps output-key -> row-label (slugged). Years/values whose every
    mapped field is missing are still emitted with year + Nones so callers see
    the full column set.
    """
    out: list[dict[str, Any]] = []
    for i, year in enumerate(years):
        row: dict[str, Any] = {"year": year}
        for out_key, row_label in field_map.items():
            vals = data.get(row_label)
            row[out_key] = vals[i] if vals is not None and i < len(vals) else None
        out.append(row)
    return out


def _parse_shareholding(soup: BeautifulSoup) -> dict[str, Any]:
    """Parse the shareholding section — latest promoter/FII/DII/public + quarterly columns."""
    out: dict[str, Any] = {}
    sec = soup.find("section", id="shareholding")
    if not isinstance(sec, Tag):
        return out
    table = sec.find("table")
    if not isinstance(table, Tag):
        return out

    rows = table.find_all("tr")
    if not rows:
        return out

    quarters = [c.get_text(strip=True) for c in rows[0].find_all(["th", "td"])[1:]]
    out["quarters"] = quarters

    label_to_key = {
        "promoters": "promoter_pct",
        "fiis": "fii_pct",
        "diis": "dii_pct",
        "public": "public_pct",
        "government": "government_pct",
        "no_of_shareholders": "no_of_shareholders",
    }
    for tr in rows[1:]:
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        label = _slug(cells[0].get_text(strip=True))
        key = label_to_key.get(label)
        if key is None:
            continue
        series = [_num(c.get_text(strip=True)) for c in cells[1:]]
        out[f"{key}_series"] = series
        # Latest (last) non-None value as the headline figure.
        latest = next((v for v in reversed(series) if v is not None), None)
        if latest is not None:
            out[key] = latest
    return out


def _parse_peers(soup: BeautifulSoup) -> list[dict[str, Any]]:
    """Parse the peer-comparison table (#peers).

    Returns [] when the table is absent (it is AJAX-loaded on the live site, so
    the static page often lacks it — that is expected, not an error).
    """
    sec = soup.find("section", id="peers")
    if not isinstance(sec, Tag):
        return []
    table = sec.find("table")
    if not isinstance(table, Tag):
        return []

    head = table.find("thead")
    if isinstance(head, Tag):
        header_cells = head.find_all(["th", "td"])
        body = table.find("tbody")
        body_rows = body.find_all("tr") if isinstance(body, Tag) else []
    else:
        all_rows = table.find_all("tr")
        header_cells = all_rows[0].find_all(["th", "td"]) if all_rows else []
        body_rows = all_rows[1:]

    headers = [_slug(c.get_text(strip=True)) for c in header_cells]
    if not headers:
        return []

    peers: list[dict[str, Any]] = []
    for tr in body_rows:
        cells = tr.find_all(["th", "td"])
        if not cells:
            continue
        row: dict[str, Any] = {}
        for idx, cell in enumerate(cells):
            if idx >= len(headers):
                break
            key = headers[idx] or f"col_{idx}"
            text = cell.get_text(strip=True)
            num = _num(text)
            row[key] = text if num is None else num
        if row:
            peers.append(row)
    return peers


def _parse(html: str) -> dict[str, Any]:
    """Parse a screener company-page HTML string into the structured dict.

    Raises ScreenerError if no financial tables are present.
    """
    soup = BeautifulSoup(html, "html.parser")
    if not _has_financial_tables(soup):
        raise ScreenerError("page has no parseable financial tables")

    h1 = soup.find("h1")
    name = h1.get_text(strip=True) if isinstance(h1, Tag) else ""

    ratios = _parse_top_ratios(soup)
    # The top card labels ROCE/ROE without a '%', so normalise to *_pct keys.
    for bare, pct in (("roce", "roce_pct"), ("roe", "roe_pct")):
        if bare in ratios and pct not in ratios:
            ratios[pct] = ratios.pop(bare)
    # Merge working-capital / debtor days etc. from the ratios statement section.
    ratio_years, ratio_data = _parse_statement_table(soup, "ratios")
    for row_label, out_key in (
        ("debtor_days", "debtor_days"),
        ("inventory_days", "inventory_days"),
        ("days_payable", "days_payable"),
        ("cash_conversion_cycle", "cash_conversion_cycle_days"),
        ("working_capital_days", "working_capital_days"),
        ("roce_pct", "roce_pct"),
    ):
        series = ratio_data.get(row_label)
        if series:
            latest = next((v for v in reversed(series) if v is not None), None)
            # Don't clobber the headline top-card ROCE with the statement value.
            if latest is not None and out_key not in ratios:
                ratios[out_key] = latest
    # OPM% from the P&L section (latest year), exposed as opm_pct.
    pl_years, pl_data = _parse_statement_table(soup, "profit-loss")
    opm_series = pl_data.get("opm_pct") or pl_data.get("opm")
    if opm_series:
        latest_opm = next((v for v in reversed(opm_series) if v is not None), None)
        if latest_opm is not None:
            ratios["opm_pct"] = latest_opm

    pl_10y = _rows_by_year(
        pl_years,
        pl_data,
        {
            "sales": "sales",
            "op_profit": "operating_profit",
            "opm_pct": "opm_pct",
            "net_profit": "net_profit",
            "eps": "eps_in_rs",
        },
    )

    bs_years, bs_data = _parse_statement_table(soup, "balance-sheet")
    balance_sheet = _rows_by_year(
        bs_years,
        bs_data,
        {
            "equity_capital": "equity_capital",
            "reserves": "reserves",
            "borrowings": "borrowings",
            "total_assets": "total_assets",
        },
    )

    cf_years, cf_data = _parse_statement_table(soup, "cash-flow")
    cashflow = _rows_by_year(
        cf_years,
        cf_data,
        {
            "cfo": "cash_from_operating_activity",
            "cfi": "cash_from_investing_activity",
            "cff": "cash_from_financing_activity",
            "net": "net_cash_flow",
        },
    )

    return {
        "name": name,
        "ratios": ratios,
        "pl_10y": pl_10y,
        "balance_sheet": balance_sheet,
        "cashflow": cashflow,
        "peers": _parse_peers(soup),
        "shareholding": _parse_shareholding(soup),
    }


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def fetch(nse_sym: str, refresh: bool = False) -> dict:
    """Fetch and parse the public screener.in company page for an NSE ticker.

    Tries ``/company/{SYM}/consolidated/`` first; if that page lacks the
    financial tables, falls back to ``/company/{SYM}/`` (standalone). Results
    are cached in ``screener-cache/<SYM>.json`` for 7 days; ``refresh=True``
    bypasses the cache.

    Returns a dict with keys: name, ratios, pl_10y, balance_sheet, cashflow,
    peers, shareholding.

    Raises ScreenerError if the page 404s or has no parseable financial tables.
    """
    sym = nse_sym.strip().upper()

    if not refresh:
        cached = _read_cache(sym)
        if cached is not None:
            return cast(dict, cached)

    urls = [
        f"{_BASE}/company/{sym}/consolidated/",
        f"{_BASE}/company/{sym}/",
    ]

    last_err: Optional[Exception] = None
    parsed: Optional[dict[str, Any]] = None
    fallback: Optional[dict[str, Any]] = None  # richest non-populated parse seen
    fallback_score = -1
    for url in urls:
        try:
            resp = requests.get(url, headers=_HEADERS, timeout=30)
        except Exception as exc:  # network error — try next URL
            last_err = exc
            continue
        if resp.status_code == 404:
            last_err = ScreenerError(f"{url} returned 404")
            continue
        if resp.status_code != 200:
            last_err = ScreenerError(f"{url} returned HTTP {resp.status_code}")
            continue
        try:
            candidate = _parse(resp.text)
        except ScreenerError as exc:
            last_err = exc
            continue
        if _is_populated(candidate):
            parsed = candidate  # real data — use it and stop (consolidated wins when good)
            break
        # Hollow shell (e.g. a company with no consolidated financials): keep the
        # richest one as a fallback and try the next URL (standalone) for real data.
        score = len(candidate.get("ratios", {})) + len(candidate.get("pl_10y", []))
        if score > fallback_score:
            fallback, fallback_score = candidate, score

    if parsed is None:
        parsed = fallback  # every page was a shell — return the best we got
    if parsed is None:
        raise ScreenerError(
            f"could not fetch parseable screener page for {sym}: {last_err}"
        )

    try:
        _write_cache(sym, parsed)
    except Exception as cache_exc:  # noqa: BLE001
        print(f"⚠ cache write failed for {sym}: {cache_exc}")
    return parsed
