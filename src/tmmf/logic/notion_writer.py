"""Notion writer node for the LangGraph researcher pipeline.

Replaces the Sprint 3 stub in graphs/researcher.py.

Upsert contract (mirrors skills/munger-company-researcher.md Step 5):
  - Search for existing page by ticker in Munger Research Vault
  - If NOT found: create new page with all properties + 3-section content
  - If found:     update properties
                  + replace_page_content with new Munger Analysis section
                  + append one new row to Research Log table
"""
from __future__ import annotations

import datetime
import json
import logging
import re
from pathlib import Path

from tmmf.logic import munger_gate
from tmmf.state import MungerScore, ResearchState, ThesisVerdict
from tmmf.tools.notion import (
    MUNGER_DB_ID,
    NotionAPIError,
    append_page_content,
    create_page,
    get_page_content,
    get_page_url,
    replace_page_content,
    search_page,
    update_page_properties,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _decision(score: int) -> str:
    if score >= 7:
        return "Deep Dive"
    if score >= 5:
        return "Watchlist"
    return "Avoid"


def _conviction(score: int) -> str:
    if score >= 8:
        return "High"
    if score >= 6:
        return "Medium"
    return "Low"


_FUNDAMENTALS_CACHE = Path(__file__).resolve().parents[3] / "fundamentals-cache"


def _build_valuation_properties(ticker: str, cache_dir: Path | None = None) -> dict:
    """ROCE / PEG / FCF Yield / CMP, computed in code from the cached fundamentals.

    These used to be left untouched by every graph run, so a page kept whatever
    an older skill-run wrote (BSE was still carrying June's PEG 1.3 / CMP 3875
    on 01-Aug). `sync-notion.py` -> RESEARCH_INDEX.md -> the auditor's §7 buy
    gate all read them, so stale numbers gate real money.

    Deliberately NOT parsed out of the model's report: the same run put FCF at
    ₹25,885 Cr when the cashflow says ₹2,588.5 Cr. Arithmetic belongs in code.
    """
    path = (cache_dir or _FUNDAMENTALS_CACHE) / f"{ticker}.json"
    try:
        f = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}  # nothing cached is not an error — just nothing to write

    props: dict = {}
    roce = munger_gate.check_roce(f).value
    if roce is not None:
        props["ROCE"] = {"number": roce}

    cmp_ = munger_gate._num(munger_gate._get(f, "screener", "ratios", "current_price"))
    if cmp_ is not None:
        props["CMP"] = {"number": cmp_}

    # None above PEG_MAX_CAGR — a flattering PEG on a boom must not reach the gate.
    peg = munger_gate._peg_metric(f)
    if peg is not None:
        props["PEG"] = {"number": round(peg, 2)}

    fcf = munger_gate.check_fcf(f).value
    mcap_cr = munger_gate._num(munger_gate._get(f, "screener", "ratios", "market_cap"))
    if fcf is not None and mcap_cr:
        props["FCF Yield"] = {"number": round(fcf / 1e7 / mcap_cr * 100, 2)}

    return props


def _build_properties(
    ticker: str,
    company_name: str,
    score: MungerScore | None,
    thesis: ThesisVerdict | None,
    today: str,
    is_create: bool,
) -> dict:
    overall = score.overall if score else 0
    props: dict = {
        "Name": {"title": [{"text": {"content": company_name}}]},
        "Ticker": {"rich_text": [{"text": {"content": ticker}}]},
        "Date Researched": {"date": {"start": today}},
    }
    if score:
        props["Munger Score"] = {"number": overall}
        props["Status"] = {"select": {"name": _decision(overall)}}
        props["Conviction"] = {"select": {"name": _conviction(overall)}}
    if thesis:
        props["One Line Thesis"] = {"rich_text": [{"text": {"content": thesis.one_line[:2000]}}]}
        props["Kill Switch"] = {"rich_text": [{"text": {"content": thesis.kill_conditions[0][:2000]}}]}
    props.update(_build_valuation_properties(ticker))
    return props


def _build_new_page_content(
    ticker: str,
    synthesis_raw: str,
    score: MungerScore | None,
    thesis: ThesisVerdict | None,
    today: str,
) -> str:
    overall = score.overall if score else "N/A"
    decision = _decision(score.overall) if score else "N/A"

    munger_section = f"## Munger Analysis — {today}\n\n{synthesis_raw}"
    log_section = (
        "## Research Log\n\n"
        "| Date | Score | Decision | CMP | Notes |\n"
        "|------|-------|----------|-----|-------|\n"
        f"| {today} | {overall}/10 | {decision} | ₹N/A | Initial research |"
    )
    return f"{munger_section}\n\n---\n\n{log_section}"


def _build_update_content(
    existing_content: str,
    synthesis_raw: str,
    score: MungerScore | None,
    thesis: ThesisVerdict | None,
    today: str,
) -> str:
    """Rebuild page content: replace the Munger Analysis section, keep the Research Log."""
    overall = score.overall if score else "N/A"
    decision = _decision(score.overall) if score else "N/A"

    new_munger = f"## Munger Analysis — {today}\n\n{synthesis_raw}"

    # Extract existing Research Log (we'll append to it separately)
    log_match = re.search(r"(## Research Log.*)", existing_content, re.DOTALL)
    existing_log = log_match.group(1).strip() if log_match else (
        "## Research Log\n\n"
        "| Date | Score | Decision | CMP | Notes |\n"
        "|------|-------|----------|-----|-------|"
    )

    new_log_row = f"| {today} | {overall}/10 | {decision} | ₹N/A | Re-researched |"
    updated_log = f"{existing_log}\n{new_log_row}"

    return f"{new_munger}\n\n---\n\n{updated_log}"


# ---------------------------------------------------------------------------
# Main node
# ---------------------------------------------------------------------------

def write_research(state: ResearchState) -> dict:
    """LangGraph node — upsert research results to Munger Research Vault in Notion.

    Returns dict with notion_page_id and notion_page_url added to state.
    On failure: stores error in state["errors"] and returns gracefully.
    """
    ticker: str = state["ticker"]
    company_name: str = state.get("company_name", ticker)
    synthesis_raw: str = state.get("synthesis_raw", "")
    score: MungerScore | None = state.get("munger_score")
    thesis: ThesisVerdict | None = state.get("thesis")
    # NOTE: errors is Annotated[list[str], operator.add] — return ONLY this
    # node's new errors. notion_writer is terminal so the accumulated list here
    # never crashes a fan-in, but re-returning it duplicates the whole prior
    # history in the final state (mirrors the fix applied to the phase nodes).
    errors: list[str] = []
    today = datetime.date.today().isoformat()

    try:
        page_id = search_page(ticker, MUNGER_DB_ID, company_name=company_name)

        if page_id is None:
            # ── Create new page ─────────────────────────────────────────────
            logger.info("[%s] No existing page found — creating new.", ticker)
            properties = _build_properties(ticker, company_name, score, thesis, today, is_create=True)
            content = _build_new_page_content(ticker, synthesis_raw, score, thesis, today)
            page_id = create_page(MUNGER_DB_ID, properties, content)
            action = "created"
        else:
            # ── Update existing page ─────────────────────────────────────────
            logger.info("[%s] Found existing page %s — updating.", ticker, page_id)
            properties = _build_properties(ticker, company_name, score, thesis, today, is_create=False)
            update_page_properties(page_id, properties)

            # Never destroy a page's Munger Analysis + Research Log history for
            # want of content — an upstream node with nothing to say (a failed
            # narrative with no fallback set, or any other empty-string path)
            # must not blank out everything that came before it.
            if synthesis_raw:
                existing_content = get_page_content(page_id)
                content = _build_update_content(existing_content, synthesis_raw, score, thesis, today)
                replace_page_content(page_id, content)
            else:
                logger.warning(
                    "[%s] Empty synthesis_raw — skipping content replace to avoid "
                    "destroying existing page history.", ticker,
                )
            action = "updated"

        page_url = get_page_url(page_id)
        logger.info("[%s] Notion page %s: %s", ticker, action, page_url)
        print(f"\nResearch saved → Munger Research Vault → {company_name}")
        print(f"  {page_url}\n")
        return {"notion_page_id": page_id, "notion_page_url": page_url}

    except NotionAPIError as exc:
        msg = f"notion_writer: {exc}"
        errors.append(msg)
        logger.error("[%s] %s", ticker, msg)
        return {"errors": errors}
