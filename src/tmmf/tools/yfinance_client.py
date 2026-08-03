"""yfinance wrapper — thin typed layer over yfinance.Ticker for Indian stocks.

Caller always passes a Yahoo symbol string (e.g. "NAM-INDIA.NS"). The unique
value of this source over bselib is forward/analyst estimates
(consensus, target price, forward EPS) which Yahoo returns even for
thinly-covered Indian tickers.

⚠ Quirks (verified against real Indian tickers):
  - yfinance MISLABELS Indian promoter holding as "institution"/"insider" in
    its holder tables. This module deliberately exposes NO promoter/FII/DII
    split — that is bselib_client.get_holdings()'s job. Do not add it here.
  - `recommendationKey` is often "none" even when analysts cover the stock.
    It is still exposed, but the `.get_recommendations()` rows are the
    reliable consensus signal.
"""

from __future__ import annotations

from typing import Any, Optional, cast

import yfinance as yf  # type: ignore[import-untyped]


class YFinanceError(Exception):
    pass


def _ticker(yf_symbol: str) -> Any:
    """Return a yfinance.Ticker — raises YFinanceError if construction fails."""
    try:
        return yf.Ticker(yf_symbol)
    except Exception as exc:  # noqa: BLE001
        raise YFinanceError(f"yf.Ticker() failed for {yf_symbol}: {exc}") from exc


def _safe_info(tk: Any) -> dict[str, Any]:
    """Return .info as a dict — never raises, returns {} on any failure."""
    try:
        info = tk.info
    except Exception:  # noqa: BLE001
        return {}
    if not info:
        return {}
    return cast(dict[str, Any], info)


def _safe_statement(tk: Any, attr: str) -> Any:
    """Return a statement DataFrame (.financials / .balance_sheet / .cashflow).

    Returns None on any failure or when the frame is missing/empty.
    """
    try:
        df = getattr(tk, attr)
    except Exception:  # noqa: BLE001
        return None
    if df is None or getattr(df, "empty", True):
        return None
    return df


def _year_of(col: Any) -> Any:
    """Best-effort extract a calendar year from a statement column label."""
    year = getattr(col, "year", None)
    if year is not None:
        return year
    return str(col)


def _statement_rows(
    df: Any, field_map: dict[str, str]
) -> list[dict[str, Any]]:
    """Transpose a yfinance statement DataFrame into a list of per-year dicts.

    yfinance statements are oriented columns=period dates, index=line items.
    Each output row is {"year": <year>, <out_key>: <value or None>, ...} for
    every (out_key -> df-row-label) pair in field_map. Missing rows yield None.
    """
    if df is None or getattr(df, "empty", True):
        return []
    rows: list[dict[str, Any]] = []
    for col in df.columns:
        entry: dict[str, Any] = {"year": _year_of(col)}
        for out_key, row_label in field_map.items():
            value: Optional[float] = None
            if row_label in df.index:
                raw = df.loc[row_label, col]
                if raw is not None and not _is_nan(raw):
                    value = float(raw)
            entry[out_key] = value
        rows.append(entry)
    return rows


def _is_nan(value: Any) -> bool:
    """True if value is a float NaN (pandas missing cells), else False."""
    try:
        return bool(value != value)  # NaN != NaN
    except Exception:  # noqa: BLE001
        return False


def get_fundamentals(yf_symbol: str) -> dict[str, Any]:
    """Return current-snapshot fundamentals for a Yahoo symbol.

    Keys: cmp, market_cap, pe, pb, roe, operating_margin, net_margin,
    dividend_yield, trailing_eps, forward_eps.

    Raises YFinanceError only when the ticker is totally unresolved
    (empty .info AND all statements empty).
    """
    tk = _ticker(yf_symbol)
    info = _safe_info(tk)

    if not info:
        # Confirm the ticker is genuinely unresolved before raising.
        if all(
            _safe_statement(tk, attr) is None
            for attr in ("financials", "balance_sheet", "cashflow")
        ):
            raise YFinanceError(f"No yfinance data for {yf_symbol}")

    cmp = info.get("currentPrice")
    if cmp is None:
        cmp = info.get("regularMarketPrice")

    return {
        "cmp": cmp,
        "market_cap": info.get("marketCap"),
        "pe": info.get("trailingPE"),
        "pb": info.get("priceToBook"),
        "roe": info.get("returnOnEquity"),
        "operating_margin": info.get("operatingMargins"),
        "net_margin": info.get("profitMargins"),
        "dividend_yield": info.get("dividendYield"),
        "trailing_eps": info.get("trailingEps"),
        "forward_eps": info.get("forwardEps"),
    }


def get_statements(yf_symbol: str) -> dict[str, Any]:
    """Return ~5 annual columns of P&L, balance-sheet, and cash-flow lines.

    Keys:
      pl            list of {year, total_revenue, net_income}
      balance_sheet list of {year, total_debt, stockholders_equity}
      cashflow      list of {year, operating_cf, free_cf}

    Empty/missing statements yield empty lists. Raises YFinanceError only when
    the ticker is totally unresolved (empty .info AND all statements empty).
    """
    tk = _ticker(yf_symbol)
    financials = _safe_statement(tk, "financials")
    balance_sheet = _safe_statement(tk, "balance_sheet")
    cashflow = _safe_statement(tk, "cashflow")

    if financials is None and balance_sheet is None and cashflow is None:
        if not _safe_info(tk):
            raise YFinanceError(f"No yfinance data for {yf_symbol}")

    return {
        "pl": _statement_rows(
            financials,
            {"total_revenue": "Total Revenue", "net_income": "Net Income"},
        ),
        "balance_sheet": _statement_rows(
            balance_sheet,
            {
                "total_debt": "Total Debt",
                "stockholders_equity": "Stockholders Equity",
            },
        ),
        "cashflow": _statement_rows(
            cashflow,
            {
                "operating_cf": "Operating Cash Flow",
                "free_cf": "Free Cash Flow",
            },
        ),
    }


def _recommendation_rows(tk: Any) -> list[dict[str, Any]]:
    """Return .get_recommendations() rows as a list of dicts — [] on failure."""
    try:
        df = tk.get_recommendations()
    except Exception:  # noqa: BLE001
        return []
    if df is None or getattr(df, "empty", True):
        return []
    try:
        records = df.to_dict(orient="records")
    except Exception:  # noqa: BLE001
        return []
    return cast(list[dict[str, Any]], records)


def get_forward_estimates(yf_symbol: str) -> dict[str, Any]:
    """Return forward/analyst estimates — the unique value of this source.

    Keys: forward_eps, target_mean, target_low, target_high, num_analysts,
    recommendation_key, recommendations (list of dicts from
    .get_recommendations()).

    Works for thinly-covered tickers (num_analysts == 1). `recommendation_key`
    may be "none" even with analyst coverage; the `recommendations` rows are
    the reliable signal.

    Raises YFinanceError only when the ticker is totally unresolved (empty
    .info AND no recommendation rows).
    """
    tk = _ticker(yf_symbol)
    info = _safe_info(tk)
    recommendations = _recommendation_rows(tk)

    if not info and not recommendations:
        raise YFinanceError(f"No yfinance estimates for {yf_symbol}")

    return {
        "forward_eps": info.get("forwardEps"),
        "target_mean": info.get("targetMeanPrice"),
        "target_low": info.get("targetLowPrice"),
        "target_high": info.get("targetHighPrice"),
        "num_analysts": info.get("numberOfAnalystOpinions"),
        "recommendation_key": info.get("recommendationKey"),
        "recommendations": recommendations,
    }
