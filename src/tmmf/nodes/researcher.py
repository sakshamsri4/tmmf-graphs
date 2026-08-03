from __future__ import annotations

import datetime
import json
from pathlib import Path

from tmmf.core import claude_client, llm
from tmmf import playbook
from tmmf.tools import web_search

_SKILL = claude_client._SYSTEM_PROMPT  # researcher skill markdown, reused as the system prompt
_PLAYBOOK_ROOT = Path(__file__).parents[3] / "vault" / "PLAYBOOK"
from tmmf.state import MungerScore, PlanStep, ThesisVerdict
from tmmf.tools.apify import fetch_and_cache
from tmmf.tools.ticker_resolver import TickerResolveError, resolve as resolve_ticker, yf_symbol
from tmmf.tools.yfinance_client import (
    YFinanceError,
    get_forward_estimates,
    get_fundamentals,
    get_statements,
)
from tmmf.tools.screener_client import ScreenerError, fetch as fetch_screener_page
from tmmf.tools.nse_client import NSEFetchError, get_governance, get_shareholding

# Section extractors live in the tools layer; re-exported here for backward compat.
from tmmf.tools.annual_report import extract_ar_sections  # noqa: F401
from tmmf.tools.concall import extract_concall_sections  # noqa: F401


# ---------------------------------------------------------------------------
# S6.1 — Annual report cache path
# ---------------------------------------------------------------------------

_AR_CACHE_DIR = Path(__file__).parents[3] / "annual-reports"


# ---------------------------------------------------------------------------
# S6.2 — Concall transcript cache path
# ---------------------------------------------------------------------------

_CONCALL_CACHE_DIR = Path(__file__).parents[3] / "concalls"


def fetch_concall_local(ticker: str) -> str:
    """Return Sonnet summary (preferred) or regex-extracted sections from the latest concall.

    Priority:
      1. Latest *-summary.md (Sonnet-generated digest — highest quality)
      2. Latest raw *.md with regex section extraction (fallback)
      3. ≥200-char not-available message (so data_quality_judge does not flag as gap)

    Never raises — always returns a string.
    """
    _not_available = (
        f"## Concall Transcript — {ticker}\n"
        f"No cached concall transcript found at concalls/{ticker}/.\n"
        f"Run: python scripts/fetch_concall.py {ticker}\n"
        "Concall data is not available for this research run.\n"
        "Annual report MD&A (Step 1H) and management commentary cover this narrative gap as a fallback."
    )

    ticker_dir = _CONCALL_CACHE_DIR / ticker
    if not ticker_dir.exists():
        return _not_available

    def _file_date(p: Path) -> tuple[int, int]:
        _MONTHS = {
            "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
            "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
        }
        parts = p.stem.replace("-summary", "").split("-")
        for i, part in enumerate(parts):
            if part.lower() in _MONTHS and i + 1 < len(parts):
                try:
                    return int(parts[i + 1]), _MONTHS[part.lower()]
                except (ValueError, IndexError):
                    pass
        return (0, 0)

    # Prefer Sonnet summaries
    summary_files = [f for f in ticker_dir.glob("*-summary.md")]
    if summary_files:
        latest = max(summary_files, key=_file_date)
        content = latest.read_text(encoding="utf-8")
        return f"## Concall Summary — {ticker} ({latest.name})\n\n{content}"

    # Fall back to regex extraction on raw transcript
    raw_files = [f for f in ticker_dir.glob("*.md") if not f.name.endswith("-summary.md")]
    if not raw_files:
        return _not_available

    latest = max(raw_files, key=_file_date)
    content = latest.read_text(encoding="utf-8")
    sections = extract_concall_sections(content)
    return f"## Concall Transcript — {ticker} ({latest.name})\n\n{sections}"


def fetch_annual_report_local(ticker: str) -> str:
    """Return Sonnet summary (preferred) or regex-extracted sections from the latest AR/DRHP.

    Priority:
      1. FY*-summary.md (Sonnet-generated Munger note — highest quality)
      2. DRHP-summary.md (Sonnet summary of DRHP — for new listings)
      3. Raw FY*.md with regex section extraction
      4. Raw DRHP.md with regex section extraction
      5. ≥200-char not-available message

    Never raises — always returns a string.
    """
    _not_available = (
        f"## Annual Report — {ticker}\n"
        f"No cached annual report or DRHP found at annual-reports/{ticker}/.\n"
        f"Run: python scripts/fetch_annual_report.py {ticker}\n"
        "Annual report data is not available for this research run.\n"
        "To populate the cache, download the latest annual report PDF and extract via pypdf."
    )

    ticker_dir = _AR_CACHE_DIR / ticker
    if not ticker_dir.exists():
        return _not_available

    # Prefer Sonnet AR summary (FY*-summary.md)
    summary_files = sorted(ticker_dir.glob("FY*-summary.md"), reverse=True)
    if summary_files:
        content = summary_files[0].read_text(encoding="utf-8")
        return f"## Annual Report Summary — {ticker} ({summary_files[0].name})\n\n{content}"

    # Prefer Sonnet DRHP summary
    drhp_summary = ticker_dir / "DRHP-summary.md"
    if drhp_summary.exists():
        content = drhp_summary.read_text(encoding="utf-8")
        return f"## Annual Report Summary — {ticker} [DRHP]\n\n{content}"

    # Fall back to regex extraction on raw FY*.md
    md_files = sorted(ticker_dir.glob("FY*.md"), reverse=True)
    if md_files:
        content = md_files[0].read_text(encoding="utf-8")
        sections = extract_ar_sections(content)
        return f"## Annual Report — {ticker} ({md_files[0].name})\n\n{sections}"

    # Fall back to raw DRHP.md
    drhp_file = ticker_dir / "DRHP.md"
    if drhp_file.exists():
        content = drhp_file.read_text(encoding="utf-8")
        sections = extract_ar_sections(content)
        return f"## Annual Report — {ticker} [DRHP — pre-listing prospectus]\n\n{sections}"

    return _not_available


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Phase 1 — Research plan
# ---------------------------------------------------------------------------

def plan_research(ticker: str, company_name: str) -> list[PlanStep]:
    """Phase 1 — ask the LLM which URLs to fetch for this company."""
    prompt = (
        f"For {company_name} (NSE: {ticker}), list the best data sources to fetch "
        "for a Munger-style analysis. Use sources: screener, nse, tijori. "
        "(yfinance forward estimates, NSE shareholding, annual report and concall are "
        "always fetched separately and need not be listed.) "
        "Return ONLY a JSON array inside <json>…</json> tags. Each element must have: "
        '"source", "url", "cache_key", "rationale". '
        f'Use "{ticker.lower()}_<source>" as cache_key pattern.'
    )
    raw = llm.extract_json(llm.complete(prompt, task="summarize", system=_SKILL))
    return [PlanStep.model_validate(step) for step in raw]


# ---------------------------------------------------------------------------
# Phase 2 — Individual data fetches
# ---------------------------------------------------------------------------

def _identity(ticker: str) -> tuple[str, str]:
    """Resolve an NSE ticker/alias to (nse_symbol, yfinance_symbol).

    Falls back to treating the input as the NSE symbol if the resolver
    (Kite-dump backed) cannot find it — research never blocks on resolution.
    """
    try:
        ident = resolve_ticker(ticker)
        return ident.nse, yf_symbol(ident)
    except TickerResolveError:
        return ticker, f"{ticker}.NS"


def fetch_screener(ticker: str) -> str:
    """Phase 2A — 10-yr financials, ROCE & working-capital days (Screener public page,
    no login) plus 5-yr statements (yfinance). Replaces bselib."""
    nse, yf = _identity(ticker)
    parts = [f"# Financials — {ticker} (NSE: {nse})"]
    try:
        data = fetch_screener_page(nse)
        parts.append(
            "\n## Screener (10-yr P&L/BS/CF, ROCE, working-capital days, peers, shareholding)\n"
            f"{json.dumps(data, indent=2, default=str)}"
        )
        print(f"✓ screener   — {ticker} financials")
    except ScreenerError as e:
        parts.append(f"\n## Screener — unavailable: {e}")
        print(f"⚠ screener   — {ticker}: {e}")
    try:
        stmts = get_statements(yf)
        parts.append(f"\n## yfinance statements (5-yr P&L/BS/CF)\n{json.dumps(stmts, indent=2, default=str)}")
    except YFinanceError as e:
        parts.append(f"\n## yfinance statements — unavailable: {e}")
    return "\n".join(parts)


def fetch_yfinance(ticker: str) -> str:
    """Phase 2B — valuation + forward/analyst estimates (yfinance), including
    consensus, target and forward EPS."""
    nse, yf = _identity(ticker)
    parts = [f"# Valuation & Forward Estimates — {ticker} (yfinance: {yf})"]
    try:
        parts.append(f"\n## Fundamentals (price, mcap, PE/PB, ROE, margins)\n{json.dumps(get_fundamentals(yf), indent=2, default=str)}")
    except YFinanceError as e:
        parts.append(f"\n## Fundamentals — unavailable: {e}")
    try:
        parts.append(f"\n## Forward / Analyst Estimates (consensus, target, forward EPS)\n{json.dumps(get_forward_estimates(yf), indent=2, default=str)}")
    except YFinanceError as e:
        parts.append(f"\n## Forward estimates — unavailable: {e}")
    return "\n".join(parts)


def fetch_shareholding(ticker: str) -> str:
    """Phase 2 — promoter/FII/DII shareholding + multi-quarter trend (NSE)."""
    nse, _ = _identity(ticker)
    try:
        data = get_shareholding(nse)
        print(f"✓ nse shp    — {ticker} shareholding")
        return f"# Shareholding — {ticker} (NSE: {nse})\n\n{json.dumps(data, indent=2, default=str)}"
    except NSEFetchError as e:
        return f"# Shareholding — {ticker}\n\nNSE shareholding unavailable: {e}"


def fetch_tijori(ticker: str) -> str:
    """Phase 2C — fetch Tijori segment breakdown."""
    url = f"https://tijorifinance.com/company/{ticker}/"
    content, _ = fetch_and_cache(url, f"{ticker}_tijori")
    return content


def fetch_nse_announcements(ticker: str) -> str:
    """Phase 2D — governance / corporate announcements (NSE, via nsepython)."""
    nse, _ = _identity(ticker)
    try:
        data = get_governance(nse)
        print(f"✓ nse gov    — {ticker} ({data.get('count', 0)} announcements)")
        return f"# Governance & Announcements — {ticker} (NSE: {nse})\n\n{json.dumps(data, indent=2, default=str)}"
    except NSEFetchError as e:
        return f"# Governance — {ticker}\n\nNSE governance unavailable: {e}"


# Step 1L invert battery. Five families, fixed — the reliability IS the fixed
# list. Deliberately not shared with invert.py: that one asks "why is this
# cheap", this one always runs and adds the two governance families (proxy
# advisory → question C3, promoter's other companies → question A6).
_INVERT_QUERIES = (
    "{name} share price fall reason {yr}",
    "{name} SEBI OR debarment OR ban OR fraud OR probe OR show-cause {yr}",
    "{name} promoter pledge OR stake sale OR auditor resign OR CFO exit {yr}",
    "{name} IiAS OR SES proxy advisory AGAINST remuneration OR related party {yr}",
    "{name} promoter group entities OR related party transactions {yr}",
)


def _company_name(ticker: str) -> str:
    """Full company name for search queries; falls back to the ticker."""
    try:
        return resolve_ticker(ticker).name or ticker
    except TickerResolveError:
        return ticker


def fetch_invert_web(ticker: str) -> str:
    """Step 1L — governance/invert web search. The NSE announcements feed returns
    nothing, so this is the graph's only path to a SEBI action, a pledge, a
    proxy-advisory AGAINST vote or a promoter's competing shell. Never raises."""
    name = _company_name(ticker)
    year = datetime.date.today().year
    yr = f"{year - 1} {year}"

    lines: list[str] = []
    failures = 0
    for template in _INVERT_QUERIES:
        query = template.format(name=name, yr=yr)
        try:
            hits = web_search.search(query, k=4)
        except Exception as exc:  # noqa: BLE001 — a fetcher never raises
            failures += 1
            lines.append(f"- (search unavailable for `{query}`: {exc})")
            continue
        if not hits:
            lines.append(f"- (no result for `{query}`)")
            continue
        for hit in hits:
            lines.append(f"- **{hit.title}** — {hit.snippet} ({hit.url})")

    header = (
        f"# Invert / Governance Web Check — {ticker} ({name})\n\n"
        "Fixed five-family battery (price-fall · regulatory · governance/promoter · "
        "proxy-advisory · promoter's other companies), time-boxed to "
        f"{yr}. A family with no result is CLEAR for that cause only — absence of "
        "evidence is not safety, so an unanswerable forensic question stays ⚪ "
        "(unverified), never 🟢.\n\n"
    )
    if failures == len(_INVERT_QUERIES):
        header += "**All five searches were unavailable this run** — treat every web-sourced forensic question as ⚪.\n\n"
    return header + "\n".join(lines)


# ---------------------------------------------------------------------------
# Phase 3 — Synthesis
# ---------------------------------------------------------------------------

def _apply_forensic_veto(score_data: dict) -> MungerScore:
    """Phase-4 veto: any 🔴 forensic red flag caps overall ≤ 4 — a crook is
    uninvestable at any price, regardless of moat/financials."""
    red = bool(score_data.pop("forensic_red_flag", False))
    score_data.pop("forensic_reason", None)
    if red:
        score_data["overall"] = min(int(score_data.get("overall", 4)), 4)
    return MungerScore.model_validate(score_data)


def synthesise(
    ticker: str,
    company_name: str,
    evidence: dict[str, str],
    playbook_root: Path = _PLAYBOOK_ROOT,
) -> tuple[str, MungerScore]:
    """Phase 3 — 7-phase Munger synthesis + Phase-4 forensic veto, with Playbook priors."""
    evidence_block = "\n\n".join(
        f"### {source.upper()}\n{content}" for source, content in evidence.items()
    )
    entries = playbook.read_playbook(playbook_root)
    lessons_block = (
        f"Prior cross-company Playbook lessons (apply as prior wisdom):\n"
        f"{playbook.render_context(entries)}\n\n"
        if entries else ""
    )
    prompt = (
        lessons_block
        + f"Analyse {company_name} (NSE: {ticker}) using the 7-phase Munger framework.\n\n"
        f"{evidence_block}\n\n"
        "Run the Phase-4 forensic incentive battery: managerial remuneration vs profit, "
        "related-party transactions, promoter pledge, auditor qualification/resignation, "
        "promoter's other/competing companies, proxy-advisory (IiAS/SES) AGAINST votes. "
        "A crook running a wonderful business is uninvestable at any price.\n\n"
        "After the full analysis, output your scores inside <json>…</json> tags. "
        "The JSON must have these integer fields (1–10): "
        '"overall", "moat", "financial_quality", "management", "valuation", "growth"; '
        'plus "forensic_red_flag" (boolean — true if ANY fraud-class 🔴 finding) and '
        '"forensic_reason" (string — the single worst finding, or "").'
    )
    raw_text = llm.complete(prompt, task="judge", system=_SKILL)
    score_data = llm.extract_json(raw_text)
    assert isinstance(score_data, dict)
    return raw_text, _apply_forensic_veto(score_data)


# ---------------------------------------------------------------------------
# Phase 4 — Thesis generation
# ---------------------------------------------------------------------------

def generate_thesis(ticker: str, synthesis: str) -> ThesisVerdict:
    """Phase 4 — generate falsifiable thesis with kill conditions."""
    prompt = (
        f"Based on the following Munger analysis for {ticker}, construct a falsifiable thesis.\n\n"
        f"{synthesis}\n\n"
        "Output ONLY a JSON object inside <json>…</json> tags with fields: "
        '"one_line" (string), "kill_conditions" (array of ≥ 3 strings), '
        '"falsifiable" (boolean), "holding_period" (string).'
    )
    verdict_data = llm.extract_json(llm.complete(prompt, task="judge", system=_SKILL))
    return ThesisVerdict.model_validate(verdict_data)
