"""Ticker / company-name → unified identity resolver.

Resolves an NSE trading symbol *or* a company name to a single
``Identity`` (NSE symbol, BSE scrip code, ISIN, canonical name) using two
FREE, no-auth public sources:

* the Zerodha Kite instruments dump (``api.kite.trade/instruments``) — gives
  the NSE trading symbol and, where it exists, the matching BSE scrip code
  (the ``exchange_token`` of the BSE-segment row), and
* the NSE equity list (``EQUITY_L.csv``) — gives the ISIN.

This replaces the wrong/incomplete bselib ``BSE_CODE_MAP`` for the analyst:
bselib's fuzzy ``script()`` lookup mis-resolved some queries (e.g. "BSE" →
SBI Cards). Here every resolution is validated against the company name so a
mismatched code is never stored.

Resolved identities are cached in ``vault/TICKER_IDENTITY.json`` (keyed by the
upper-cased, alias-resolved NSE symbol). The Kite dump itself is cached as a
CSV in ``vault/.cache/kite_instruments.csv`` with a short TTL.
"""

from __future__ import annotations

import csv
import json
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional, cast

import requests

_IDENTITY_PATH = Path(__file__).parents[3] / "vault" / "TICKER_IDENTITY.json"
_KITE_CACHE = Path(__file__).parents[3] / "vault" / ".cache" / "kite_instruments.csv"
_KITE_TTL_DAYS = 1

_KITE_URL = "https://api.kite.trade/instruments"
_NSE_EQUITY_URL = "https://archives.nseindia.com/content/equities/EQUITY_L.csv"

# The vault uses "TFS" for Travel Food Services; Kite/NSE list it as TRAVELFOOD.
_ALIASES = {"TFS": "TRAVELFOOD"}

_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


@dataclass(frozen=True)
class Identity:
    nse: str  # NSE trading symbol, e.g. "NAM-INDIA"
    bse: Optional[str]  # BSE scrip code as str, or None if not BSE-listed
    isin: Optional[str]
    name: str


class TickerResolveError(Exception):
    pass


def _http_get(url: str) -> str:
    """Fetch ``url`` with a browser User-Agent and return the body text.

    The single network boundary for this module — patched in tests.
    """
    resp = requests.get(url, headers={"User-Agent": _UA}, timeout=30)
    resp.raise_for_status()
    return resp.text


def _load_identity_map() -> dict[str, dict[str, Any]]:
    """Load TICKER_IDENTITY.json — returns {} if missing or corrupt."""
    if not _IDENTITY_PATH.exists():
        return {}
    try:
        with _IDENTITY_PATH.open(encoding="utf-8") as fh:
            return cast(dict[str, dict[str, Any]], json.load(fh))
    except json.JSONDecodeError:
        return {}


def _save_identity_map(identity_map: dict[str, dict[str, Any]]) -> None:
    """Persist identity_map to TICKER_IDENTITY.json via atomic temp-file replace."""
    _IDENTITY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=_IDENTITY_PATH.parent,
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp = Path(fh.name)
            json.dump(identity_map, fh, indent=2)
        tmp.replace(_IDENTITY_PATH)
    except Exception:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        raise


def _load_kite_csv() -> str:
    """Return the Kite instruments CSV text, re-downloading only if stale.

    Caches to ``_KITE_CACHE``; re-downloads only when the file is missing or
    older than ``_KITE_TTL_DAYS``.
    """
    fresh = (
        _KITE_CACHE.exists()
        and (time.time() - _KITE_CACHE.stat().st_mtime) / 86400 < _KITE_TTL_DAYS
    )
    if fresh:
        try:
            return _KITE_CACHE.read_text(encoding="utf-8")
        except OSError:
            pass  # fall through to re-download

    text = _http_get(_KITE_URL)
    try:
        _KITE_CACHE.parent.mkdir(parents=True, exist_ok=True)
        tmp: Optional[Path] = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=_KITE_CACHE.parent,
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp = Path(fh.name)
                fh.write(text)
            tmp.replace(_KITE_CACHE)
        except Exception:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
            raise
    except OSError:
        pass  # cache write is best-effort; resolution can proceed in memory
    return text


def _names_match(query: str, name: str) -> bool:
    """True when a name-style query genuinely refers to ``name``.

    Stricter than the token-overlap fallback used for recall: this validates a
    candidate before its code is stored, guarding against the BSE→SBI-Cards
    class of bug (a single generic token matching an unrelated company). It
    passes only on a direct substring relationship, or when a *majority* of the
    query's significant tokens appear in the candidate name.
    """
    q = query.upper().strip()
    n = name.upper().strip()
    if not q or not n:
        return False
    if q in n or n in q:
        return True
    q_tokens = {t for t in q.replace("-", " ").split() if len(t) > 2}
    if not q_tokens:
        return False
    hits = sum(1 for tok in q_tokens if tok in n)
    return hits * 2 > len(q_tokens)


def _resolve_from_kite(query: str) -> tuple[str, Optional[str], str]:
    """Resolve ``query`` against the Kite dump → (nse_symbol, bse_code, name).

    Matches an NSE-segment EQ row by exact trading symbol first, then falls
    back to a company-name substring match. The BSE code is the
    ``exchange_token`` of the BSE-segment row sharing the same NSE trading
    symbol (None when the company is not BSE-listed, e.g. BSE Ltd).
    """
    q = query.upper().strip()
    rows = list(csv.DictReader(_load_kite_csv().splitlines()))

    eq_rows = [
        r
        for r in rows
        if (r.get("instrument_type") or "").upper() == "EQ"
        and (r.get("segment") or "").upper() in ("NSE", "BSE")
    ]

    # 1. exact trading-symbol match on an NSE row
    nse_row: Optional[dict[str, str]] = next(
        (
            r
            for r in eq_rows
            if (r.get("segment") or "").upper() == "NSE"
            and (r.get("tradingsymbol") or "").upper() == q
        ),
        None,
    )

    matched_by_name = False
    if nse_row is None:
        # 2. fallback: token-overlap company-name match on an NSE row. Broad on
        #    recall (any significant token) — the strict _names_match check
        #    below then rejects spurious single-token hits.
        q_tokens = {t for t in q.replace("-", " ").split() if len(t) > 2}
        nse_row = next(
            (
                r
                for r in eq_rows
                if (r.get("segment") or "").upper() == "NSE"
                and any(tok in (r.get("name") or "").upper() for tok in q_tokens)
            ),
            None,
        )
        matched_by_name = nse_row is not None

    if nse_row is None:
        raise TickerResolveError(f"No NSE equity row matched query {query!r}")

    nse_symbol = (nse_row.get("tradingsymbol") or "").strip()
    nse_name = (nse_row.get("name") or "").strip()

    # Validate name-based matches so a mismatched code is never stored
    # (prevents the BSE→SBI-Cards class of bug).
    if matched_by_name and not _names_match(query, nse_name):
        raise TickerResolveError(
            f"Resolved NSE row name {nse_name!r} does not match query {query!r}"
        )

    # BSE code = exchange_token of the BSE-segment EQ row with the same symbol.
    bse_row = next(
        (
            r
            for r in eq_rows
            if (r.get("segment") or "").upper() == "BSE"
            and (r.get("tradingsymbol") or "").upper() == nse_symbol.upper()
        ),
        None,
    )
    bse_code = (bse_row.get("exchange_token") or "").strip() if bse_row else None
    return nse_symbol, (bse_code or None), nse_name


def resolve_bse_by_name(query: str) -> Optional[str]:
    """Resolve a company *name* to its BSE trading symbol via the Kite dump.

    The NSE-first ``resolve`` raises for genuinely BSE-only names (e.g. Concord
    Control Systems → ``CNCRD``, no NSE listing). This fallback searches the
    BSE-segment EQ rows so such names get a real ticker for the watchlist
    instead of vanishing. Conservative: a candidate must pass ``_names_match``
    (majority of query tokens, or a substring relationship) so a stray generic
    token never returns a wrong symbol. Returns None on no confident match.
    """
    q = query.upper().strip()
    q_tokens = {t for t in q.replace("-", " ").split() if len(t) > 2}
    if not q_tokens:
        return None
    try:
        rows = list(csv.DictReader(_load_kite_csv().splitlines()))
    except Exception:
        return None
    for r in rows:
        if (r.get("instrument_type") or "").upper() != "EQ":
            continue
        if (r.get("segment") or "").upper() != "BSE":
            continue
        name = (r.get("name") or "").upper()
        if any(tok in name for tok in q_tokens) and _names_match(query, name):
            sym = (r.get("tradingsymbol") or "").strip()
            return sym or None
    return None


def _resolve_isin(nse_symbol: str) -> Optional[str]:
    """Look up the ISIN for ``nse_symbol`` from NSE EQUITY_L.csv.

    Tolerates any failure (network/parse) → returns None.
    """
    try:
        text = _http_get(_NSE_EQUITY_URL)
    except Exception:
        return None
    try:
        for raw in csv.DictReader(text.splitlines()):
            # NSE CSV headers carry stray spaces; normalise keys.
            row = {(k or "").strip().upper(): (v or "").strip() for k, v in raw.items()}
            if row.get("SYMBOL", "").upper() == nse_symbol.upper():
                isin = row.get("ISIN NUMBER", "")
                return isin or None
    except Exception:
        return None
    return None


def resolve(query: str) -> Identity:
    """Resolve an NSE ticker or company name to an ``Identity``.

    Checks ``vault/TICKER_IDENTITY.json`` first (keyed by the alias-resolved,
    upper-cased NSE symbol). On a miss, resolves via the Kite dump + NSE list,
    persists the result, and returns it.

    Raises ``TickerResolveError`` when nothing matches.
    """
    key = _ALIASES.get(query.upper().strip(), query.upper().strip())

    identity_map = _load_identity_map()
    cached = identity_map.get(key)
    if cached is not None:
        return Identity(
            nse=cast(str, cached["nse"]),
            bse=cast(Optional[str], cached.get("bse")),
            isin=cast(Optional[str], cached.get("isin")),
            name=cast(str, cached["name"]),
        )

    nse_symbol, bse_code, name = _resolve_from_kite(key)
    isin = _resolve_isin(nse_symbol)
    identity = Identity(nse=nse_symbol, bse=bse_code, isin=isin, name=name)

    identity_map[nse_symbol.upper()] = asdict(identity)
    _save_identity_map(identity_map)
    return identity


def yf_symbol(identity: Identity) -> str:
    """Return the Yahoo Finance symbol for an identity, e.g. ``NAM-INDIA.NS``."""
    return f"{identity.nse}.NS"
