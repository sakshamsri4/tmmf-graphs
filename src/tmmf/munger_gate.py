"""Charlie-Munger bare-minimum quality gate over a fundamentals JSON.

Turns SOIC's own "Quality Filters (all must pass)" — ROCE > 15%, FCF positive,
D/E < 0.5, stable promoter + nil pledge, no auditor/CFO exits, sane valuation —
into a pure, three-way scorer. Each check is **PASS / BORDERLINE / FAIL /
UNKNOWN**; the roll-up never lets missing data become a silent PASS, and a
governance red flag (auditor/CFO exit, SEBI enforcement) is disqualifying.

Input is the dict written by ``scripts/fetch_fundamentals.py`` to
``fundamentals-cache/<TICKER>.json``. No I/O — feed it a dict, get a
:class:`GateResult`. Thresholds are named constants for easy tuning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional

PASS = "PASS"
BORDERLINE = "BORDERLINE"
FAIL = "FAIL"
UNKNOWN = "UNKNOWN"

# ROCE (%)
ROCE_PASS = 15.0
ROCE_BORDER = 10.0
# D/E
DE_PASS = 0.5
DE_BORDER = 1.0
# Promoter stake fall over ~1yr (percentage points)
PROMOTER_FALL_FAIL = 5.0
PROMOTER_FALL_BORDER = 1.0
# PEG
PEG_PASS = 1.0
PEG_BORDER = 2.0
# PE sanity fallback (when PEG not computable)
PE_PASS = 30.0
PE_BORDER = 45.0
# Only announcements within this many months of the newest one count for the
# governance / pledge scan — an old CFO exit or one-off filing must not
# disqualify a company forever.
GOV_WINDOW_MONTHS = 18

# Core checks: if any of these is UNKNOWN, the verdict is capped at BORDERLINE.
_CORE = {"roce", "fcf", "debt"}

_PLEDGE_RE = re.compile(r"pledg", re.IGNORECASE)
_RESIGN_RE = re.compile(r"resign|cessation|stepp?ed down|removal", re.IGNORECASE)
_AUDITOR_RE = re.compile(r"auditor", re.IGNORECASE)
_OFFICER_RE = re.compile(
    r"\b(cfo|ceo|chief financial officer|chief executive officer|managing director)\b",
    re.IGNORECASE,
)
_SEBI_RE = re.compile(r"\bsebi\b", re.IGNORECASE)
# Strong enforcement language only. Deliberately excludes "prohibit"/"order"/
# "settlement"/"fine": routine filings like "Disclosure under SEBI (Prohibition
# of Insider Trading) Regulations" are NOT enforcement actions.
_ENFORCE_RE = re.compile(
    r"show[\s-]*cause|penalt|adjudicat|debar|ex[\s-]*parte|impound",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class CheckResult:
    name: str
    status: str
    detail: str
    value: Optional[float] = None


@dataclass
class GateResult:
    verdict: str
    checks: List[CheckResult]
    metrics: Dict[str, Any] = field(default_factory=dict)

    def reasons(self) -> str:
        """One-line human summary of every non-PASS check."""
        bits = [
            f"{c.name}:{c.status.lower()} ({c.detail})"
            for c in self.checks
            if c.status != PASS
        ]
        return "; ".join(bits) if bits else "all checks pass"


# ---------------------------------------------------------------------------
# Safe access helpers
# ---------------------------------------------------------------------------

def _get(d: Any, *path: str) -> Any:
    for key in path:
        if not isinstance(d, dict):
            return None
        d = d.get(key)
    return d


def _num(v: Any) -> Optional[float]:
    try:
        if v is None or isinstance(v, bool):
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def check_roce(f: Dict[str, Any]) -> CheckResult:
    roce = _num(_get(f, "screener", "ratios", "roce_pct"))
    if roce is None:
        return CheckResult("roce", UNKNOWN, "not available")
    if roce > ROCE_PASS:
        return CheckResult("roce", PASS, f"{roce:.1f}%", roce)
    if roce >= ROCE_BORDER:
        return CheckResult("roce", BORDERLINE, f"{roce:.1f}%", roce)
    return CheckResult("roce", FAIL, f"{roce:.1f}%", roce)


def check_fcf(f: Dict[str, Any]) -> CheckResult:
    rows = _get(f, "yfinance", "statements", "cashflow") or []
    triples = [
        (_num(r.get("year")), _num(r.get("free_cf")), _num(r.get("operating_cf")))
        for r in rows
        if isinstance(r, dict) and _num(r.get("free_cf")) is not None
    ]
    if not triples:
        return CheckResult("fcf", UNKNOWN, "not available")
    triples.sort(key=lambda t: (t[0] if t[0] is not None else -1))
    recent = [(fcf, cfo) for _, fcf, cfo in triples[-3:]]
    latest_fcf, latest_cfo = recent[-1]
    if latest_fcf is not None and latest_fcf < 0:
        # The fund's own rule: negative FCF in a capex year is acceptable IF
        # operating cash flow is positive — that's investment, not distress.
        if latest_cfo is not None and latest_cfo > 0:
            return CheckResult("fcf", BORDERLINE, "negative FCF but CFO+ (capex year)", latest_fcf)
        return CheckResult("fcf", FAIL, "latest FCF negative, CFO not positive", latest_fcf)
    if any(fcf is not None and fcf < 0 for fcf, _ in recent):
        return CheckResult("fcf", BORDERLINE, "lumpy (a negative year)", latest_fcf)
    return CheckResult("fcf", PASS, "positive", latest_fcf)


def _debt_equity(f: Dict[str, Any]) -> Optional[float]:
    rows = _get(f, "yfinance", "statements", "balance_sheet") or []
    dated = [r for r in rows if isinstance(r, dict) and _num(r.get("year")) is not None]
    if dated:
        latest = max(dated, key=lambda r: _num(r.get("year")) or -1)
        debt = _num(latest.get("total_debt"))
        equity = _num(latest.get("stockholders_equity"))
        if debt is not None and equity is not None and equity > 0:
            return debt / equity
    bs = _get(f, "screener", "balance_sheet") or []
    if bs and isinstance(bs[-1], dict):
        row = bs[-1]
        borrow = _num(row.get("borrowings"))
        eq = _num(row.get("equity_capital"))
        res = _num(row.get("reserves"))
        if borrow is not None and eq is not None and res is not None and (eq + res) > 0:
            return borrow / (eq + res)
    return None


def check_debt(f: Dict[str, Any]) -> CheckResult:
    de = _debt_equity(f)
    if de is None:
        return CheckResult("debt", UNKNOWN, "not available")
    if de < DE_PASS:
        return CheckResult("debt", PASS, f"D/E {de:.2f}", de)
    if de <= DE_BORDER:
        return CheckResult("debt", BORDERLINE, f"D/E {de:.2f}", de)
    return CheckResult("debt", FAIL, f"D/E {de:.2f}", de)


def _ann_date(raw: Any):
    """Parse an NSE announcement date like '26-Jun-2026 10:47:28' → date."""
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        return datetime.strptime(raw.split()[0], "%d-%b-%Y").date()
    except ValueError:
        return None


def _announcement_subjects(f: Dict[str, Any], months: Optional[int] = None) -> List[str]:
    """Announcement subjects. When ``months`` is set, keep only those within
    that window of the *newest* announcement (so stale caches still work and an
    old one-off event can't disqualify a company forever)."""
    anns = [a for a in (_get(f, "nse", "governance", "announcements") or []) if isinstance(a, dict)]
    if months is not None:
        dated = [(_ann_date(a.get("date")), a) for a in anns]
        parsed = [(d, a) for d, a in dated if d is not None]
        if parsed:
            newest = max(d for d, _ in parsed)
            cutoff_ordinal = newest.toordinal() - int(months * 30.44)
            anns = [a for d, a in parsed if d.toordinal() >= cutoff_ordinal]
    return [str(a.get("subject", "")) for a in anns]


def check_promoter(f: Dict[str, Any]) -> CheckResult:
    subjects = _announcement_subjects(f, months=GOV_WINDOW_MONTHS)
    if any(_PLEDGE_RE.search(s) for s in subjects):
        return CheckResult("promoter", FAIL, "recent pledge disclosed")

    series = _get(f, "screener", "shareholding", "promoter_pct_series") or []
    vals = [v for v in (_num(x) for x in series) if v is not None]
    if len(vals) < 2:
        trend = _get(f, "nse", "shareholding", "trend") or []
        tvals = [
            _num(t.get("promoter_pct"))
            for t in trend
            if isinstance(t, dict) and _num(t.get("promoter_pct")) is not None
        ]
        vals = list(reversed([v for v in tvals if v is not None]))  # oldest→newest
    if len(vals) < 2:
        return CheckResult("promoter", UNKNOWN, "no shareholding trend")

    newest = vals[-1]
    older = vals[-5] if len(vals) >= 5 else vals[0]  # ~1yr back if available
    fall = older - newest
    if fall > PROMOTER_FALL_FAIL:
        return CheckResult("promoter", FAIL, f"stake -{fall:.1f}pp", fall)
    if fall > PROMOTER_FALL_BORDER:
        return CheckResult("promoter", BORDERLINE, f"stake -{fall:.1f}pp", fall)
    return CheckResult("promoter", PASS, "stable, no pledge", fall)


def check_governance(f: Dict[str, Any]) -> CheckResult:
    subjects = _announcement_subjects(f, months=GOV_WINDOW_MONTHS)
    if not subjects:
        return CheckResult("governance", UNKNOWN, "no recent announcements")
    for s in subjects:
        if _RESIGN_RE.search(s) and _AUDITOR_RE.search(s):
            return CheckResult("governance", FAIL, "auditor exit")
        if _RESIGN_RE.search(s) and _OFFICER_RE.search(s):
            return CheckResult("governance", FAIL, "CFO/CEO/MD exit")
        if _SEBI_RE.search(s) and _ENFORCE_RE.search(s):
            return CheckResult("governance", FAIL, "SEBI enforcement")
    return CheckResult("governance", PASS, "no red flags")


def _pe(f: Dict[str, Any]) -> Optional[float]:
    return _num(_get(f, "yfinance", "fundamentals", "pe")) or _num(
        _get(f, "screener", "ratios", "stock_p_e")
    )


def _eps_cagr_3y(f: Dict[str, Any]) -> Optional[float]:
    rows = _get(f, "screener", "pl_10y") or []
    eps = [_num(r.get("eps")) for r in rows if isinstance(r, dict)]
    eps = [e for e in eps if e is not None]
    if len(eps) < 4:
        return None
    end, start = eps[-1], eps[-4]
    if start <= 0 or end <= 0:
        return None
    return ((end / start) ** (1 / 3) - 1) * 100


# Above this, PEG lies. Slater — who popularised the ratio — restricted it to
# 15–25% growers precisely because faster rates mean-revert and flatter it.
# BSE 2026-08-01: 124% 3-yr EPS CAGR made a 60x-earnings stock read as PEG 0.49.
PEG_MAX_CAGR = 30.0


def check_valuation(f: Dict[str, Any]) -> CheckResult:
    pe = _pe(f)
    cagr = _eps_cagr_3y(f)
    if pe is not None and cagr is not None and cagr > PEG_MAX_CAGR:
        # Fall back to the absolute PE rather than a flattering PEG.
        verdict = PASS if pe <= PE_PASS else (BORDERLINE if pe <= PE_BORDER else FAIL)
        return CheckResult(
            "valuation", verdict,
            f"PE {pe:.1f} (PEG skipped — {cagr:.0f}% EPS CAGR unsustainable)", pe,
        )
    if pe is not None and cagr is not None and cagr > 0:
        peg = pe / cagr
        if peg < PEG_PASS:
            return CheckResult("valuation", PASS, f"PEG {peg:.2f}", peg)
        if peg <= PEG_BORDER:
            return CheckResult("valuation", BORDERLINE, f"PEG {peg:.2f}", peg)
        return CheckResult("valuation", FAIL, f"PEG {peg:.2f}", peg)
    if pe is not None:
        if pe <= PE_PASS:
            return CheckResult("valuation", PASS, f"PE {pe:.1f} (no PEG)", pe)
        if pe <= PE_BORDER:
            return CheckResult("valuation", BORDERLINE, f"PE {pe:.1f} (no PEG)", pe)
        return CheckResult("valuation", FAIL, f"PE {pe:.1f} (no PEG)", pe)
    return CheckResult("valuation", UNKNOWN, "no PE")


# ---------------------------------------------------------------------------
# Roll-up
# ---------------------------------------------------------------------------

def _peg_metric(f: Dict[str, Any]) -> Optional[float]:
    """PEG, or None when the growth rate is too fast for the ratio to mean anything."""
    pe, cagr = _pe(f), _eps_cagr_3y(f)
    if pe is not None and cagr is not None and 0 < cagr <= PEG_MAX_CAGR:
        return pe / cagr
    return None


def evaluate(f: Dict[str, Any]) -> GateResult:
    """Run all six checks over a fundamentals dict and roll up the verdict.

    FAIL if any check fails (governance flags are disqualifying). Otherwise
    BORDERLINE if any core metric (ROCE/FCF/D/E) is missing or any check is
    BORDERLINE/UNKNOWN — missing data never yields a silent PASS. Else PASS.
    """
    checks = [
        check_roce(f),
        check_fcf(f),
        check_debt(f),
        check_promoter(f),
        check_governance(f),
        check_valuation(f),
    ]
    by_name = {c.name: c for c in checks}

    if any(c.status == FAIL for c in checks):
        verdict = FAIL
    elif any(by_name[n].status == UNKNOWN for n in _CORE):
        verdict = BORDERLINE
    elif any(c.status in (BORDERLINE, UNKNOWN) for c in checks):
        verdict = BORDERLINE
    else:
        verdict = PASS

    metrics = {
        "roce": by_name["roce"].value,
        "fcf_positive": by_name["fcf"].status == PASS,
        "debt_equity": by_name["debt"].value,
        "peg": _peg_metric(f),
        "pe": _pe(f),
    }
    return GateResult(verdict=verdict, checks=checks, metrics=metrics)
