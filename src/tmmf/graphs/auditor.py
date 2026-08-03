"""S4 — LangGraph StateGraph for the Munger portfolio auditor.

Graph topology:
    START
    → [route_readers]  →  holdings_reader_node   (parallel via Send)
                       →  research_reader_node
                       →  macro_reader_node
    → audit_synthesis_node
    → audit_judge_node
    → [route_after_audit_judge]  →  portfolio_journal_writer  (score >= 5)
                                 →  audit_synthesis_node      (retry, score < 5)
    → END

All reader nodes are pure file reads — no live Kite or Notion MCP calls.
Kite/Notion data must be synced to vault/ files *before* invoking the graph.

Thread ID convention: "audit_{YYYY-MM-DD}".
"""
from __future__ import annotations

import datetime
import logging
from typing import cast

from tmmf.core.checkpoint import make_checkpointer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from tmmf.core import trace
from tmmf.nodes.auditor import (
    judge_audit,
    read_holdings,
    read_macro_context,
    read_research_index,
    synthesise_audit,
)
from tmmf.state import AuditState, AuditVerdict
from tmmf.tools.notion import (
    PORTFOLIO_JOURNAL_DB_ID,
    NotionAPIError,
    create_page,
    get_page_url,
    search_page,
    update_page_properties,
    replace_page_content,
    get_page_content,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# S4.2 — Parallel data readers
# ---------------------------------------------------------------------------

def route_readers(_state: AuditState) -> list[Send]:
    """Fan out to three parallel file-reader nodes."""
    return [
        Send("holdings_reader_node", {}),
        Send("research_reader_node", {}),
        Send("macro_reader_node", {}),
    ]


@trace.traced("holdings_reader")
def holdings_reader_node(_input: dict) -> dict:
    """Read FUND_SNAPSHOT.md into state."""
    content = read_holdings()
    if content == "FILE_MISSING":
        return {"holdings_raw": "", "missing_files": ["FUND_SNAPSHOT.md"]}
    return {"holdings_raw": content, "missing_files": []}


@trace.traced("research_reader")
def research_reader_node(_input: dict) -> dict:
    """Read RESEARCH_INDEX.md into state."""
    content = read_research_index()
    if content == "FILE_MISSING":
        return {"research_summary": "", "missing_files": ["RESEARCH_INDEX.md"]}
    return {"research_summary": content, "missing_files": []}


@trace.traced("macro_reader")
def macro_reader_node(_input: dict) -> dict:
    """Read MACRO_CONTEXT.md (optional — empty string if missing)."""
    content = read_macro_context()
    return {"macro_context": content, "missing_files": []}


# ---------------------------------------------------------------------------
# Merge gate — after parallel readers, check for missing required files
# ---------------------------------------------------------------------------

def _merge_readers_node(state: AuditState) -> dict:
    # Sync point: ensures all three parallel readers complete before synthesis starts.
    return {}


# ---------------------------------------------------------------------------
# S4.3 — Audit synthesis node
# ---------------------------------------------------------------------------

@trace.traced("audit_synthesis")
def audit_synthesis_node(state: AuditState) -> dict:
    holdings: str = state.get("holdings_raw", "")
    research: str = state.get("research_summary", "")
    macro: str = state.get("macro_context", "")
    missing: list[str] = state.get("missing_files", [])
    errors: list[str] = cast(list[str], state.get("errors") or [])

    required_missing = [f for f in missing if f != "MACRO_CONTEXT.md"]
    if required_missing:
        msg = f"audit_synthesis: required files missing: {required_missing}"
        errors.append(msg)
        return {"errors": errors, "audit_report": "", "bias_flags": [], "one_action": ""}

    try:
        report, bias_flags, one_action = synthesise_audit(holdings, research, macro)
        return {
            "audit_report": report,
            "bias_flags": bias_flags,
            "one_action": one_action,
        }
    except Exception as exc:
        msg = f"audit_synthesis_node: {exc}"
        errors.append(msg)
        return {"errors": errors, "audit_report": "", "bias_flags": [], "one_action": ""}


# ---------------------------------------------------------------------------
# S4.4 — Audit Judge node + routing
# ---------------------------------------------------------------------------

@trace.traced("audit_judge")
def audit_judge_node(state: AuditState) -> dict:
    report: str = state.get("audit_report", "")
    errors: list[str] = cast(list[str], state.get("errors") or [])

    if not report:
        verdict = AuditVerdict(quality="Weak", score=1, proceed=False, concerns=["No report generated"])
        return {"judge_verdict": verdict, "portfolio_health_score": 1}

    try:
        verdict = judge_audit(report)
        return {"judge_verdict": verdict, "portfolio_health_score": verdict.score}
    except Exception as exc:
        errors.append(f"audit_judge_node: {exc}")
        verdict = AuditVerdict(quality="Weak", score=5, proceed=True, concerns=[str(exc)])
        return {"errors": errors, "judge_verdict": verdict, "portfolio_health_score": 5}


def route_after_audit_judge(state: AuditState) -> str:
    verdict: AuditVerdict | None = state.get("judge_verdict")
    retry_count: int = state.get("audit_retry_count", 0)

    if verdict and not verdict.proceed and retry_count < 1:
        return "audit_synthesis_node"
    return "portfolio_journal_writer"


# ---------------------------------------------------------------------------
# Portfolio Journal writer
# ---------------------------------------------------------------------------

_JOURNAL_PAGE_TITLE_PREFIX = "Munger Audit —"


def _build_journal_properties(state: AuditState, today: str) -> dict:
    score = state.get("portfolio_health_score", 0)
    one_action = (state.get("one_action") or "")[:2000]
    bias_count = len(state.get("bias_flags") or [])

    return {
        "Name": {"title": [{"text": {"content": f"Munger Audit — {today}"}}]},
        "Date": {"date": {"start": today}},
        "One Thing": {"rich_text": [{"text": {"content": one_action}}]},
        "Bias Count": {"number": bias_count},
        "Tag": {"select": {"name": "Munger Audit"}},
    }


@trace.traced("portfolio_journal_writer")
def portfolio_journal_writer(state: AuditState) -> dict:
    """Write (or update) the Portfolio Journal entry for today's audit."""
    import pathlib

    today = datetime.date.today().isoformat()
    report: str = state.get("audit_report", "")
    errors: list[str] = cast(list[str], state.get("errors") or [])

    # Always write locally first — report is never lost even if Notion fails
    reports_dir = pathlib.Path("vault/audit-reports")
    reports_dir.mkdir(parents=True, exist_ok=True)
    local_path = reports_dir / f"audit-{today}.md"
    local_path.write_text(report, encoding="utf-8")
    logger.info("Audit report saved locally: %s", local_path)

    try:
        properties = _build_journal_properties(state, today)

        # Search for today's entry (avoid duplicates)
        existing_id = _find_journal_entry(today)
        if existing_id:
            update_page_properties(existing_id, properties)
            replace_page_content(existing_id, report)
            page_id = existing_id
            action = "updated"
        else:
            page_id = create_page(PORTFOLIO_JOURNAL_DB_ID, properties, report)
            action = "created"

        page_url = get_page_url(page_id)
        logger.info("Portfolio Journal %s: %s", action, page_url)
        print(f"\nReport saved → Portfolio Journal → Munger Audit — {today}")
        print(f"  {page_url}\n")
        return {"notion_page_id": page_id, "notion_page_url": page_url}

    except NotionAPIError as exc:
        msg = f"portfolio_journal_writer: {exc}"
        errors.append(msg)
        logger.error(msg)
        return {"errors": errors}


def _find_journal_entry(today: str) -> str | None:
    """Search Portfolio Journal for an entry titled 'Munger Audit — {today}'."""
    try:
        import os, requests as req
        token = os.getenv("NOTION_TOKEN")
        if not token:
            return None

        from tmmf.tools.notion import NOTION_VERSION, _BASE, _raise_for_status
        headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        }
        resp = req.post(
            f"{_BASE}/databases/{PORTFOLIO_JOURNAL_DB_ID}/query",
            headers=headers,
            json={
                "filter": {
                    "property": "Name",
                    "title": {"equals": f"Munger Audit — {today}"},
                },
                "page_size": 1,
            },
            timeout=20,
        )
        _raise_for_status(resp)
        results = resp.json().get("results", [])
        return results[0]["id"] if results else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# Build graph
# ---------------------------------------------------------------------------

def build_auditor_graph(interrupt_before_writer: bool = False):
    """Compile the auditor StateGraph.

    Args:
        interrupt_before_writer: If True, pause before writing to Notion so
            the user can review the audit report first.

    Returns:
        Compiled LangGraph StateGraph with durable (SQLite) checkpointing.
    """
    g = StateGraph(AuditState)

    g.add_node("holdings_reader_node", holdings_reader_node)
    g.add_node("research_reader_node", research_reader_node)
    g.add_node("macro_reader_node", macro_reader_node)
    g.add_node("_merge_readers_node", _merge_readers_node)
    g.add_node("audit_synthesis_node", audit_synthesis_node)
    g.add_node("audit_judge_node", audit_judge_node)
    g.add_node("portfolio_journal_writer", portfolio_journal_writer)

    # Parallel readers
    g.add_conditional_edges(START, route_readers, ["holdings_reader_node", "research_reader_node", "macro_reader_node"])
    g.add_edge("holdings_reader_node", "_merge_readers_node")
    g.add_edge("research_reader_node", "_merge_readers_node")
    g.add_edge("macro_reader_node", "_merge_readers_node")
    g.add_edge("_merge_readers_node", "audit_synthesis_node")
    g.add_edge("audit_synthesis_node", "audit_judge_node")
    g.add_conditional_edges(
        "audit_judge_node",
        route_after_audit_judge,
        ["portfolio_journal_writer", "audit_synthesis_node"],
    )
    g.add_edge("portfolio_journal_writer", END)

    checkpointer = make_checkpointer()
    if interrupt_before_writer:
        return g.compile(checkpointer=checkpointer, interrupt_before=["portfolio_journal_writer"])
    return g.compile(checkpointer=checkpointer)


def make_audit_thread_id() -> str:
    today = datetime.date.today().isoformat()
    return f"audit_{today}"
