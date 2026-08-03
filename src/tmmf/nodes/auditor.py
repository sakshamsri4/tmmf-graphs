"""Auditor functions for the LangGraph auditor pipeline.

Three pure-file reader functions + synthesis + judge.
No live API calls — all Kite/Notion data is pre-loaded into vault/ files
before the graph starts.
"""
from __future__ import annotations

from pathlib import Path

from tmmf.core import llm
from tmmf.state import AuditVerdict

_VAULT = Path(__file__).parents[3] / "vault"
_FUND_SNAPSHOT = _VAULT / "FUND_SNAPSHOT.md"
_RESEARCH_INDEX = _VAULT / "RESEARCH_INDEX.md"
_MACRO_CONTEXT = _VAULT / "MACRO_CONTEXT.md"


# ---------------------------------------------------------------------------
# S4.2 — Pure file readers
# ---------------------------------------------------------------------------

def read_holdings(path: Path | None = None) -> str:
    """Read FUND_SNAPSHOT.md. Returns content or FILE_MISSING marker.

    Path is resolved at call time (not import time) so tests can patch
    the module-level constant _FUND_SNAPSHOT.
    """
    p = path if path is not None else _FUND_SNAPSHOT
    if not p.exists():
        return "FILE_MISSING"
    return p.read_text(encoding="utf-8")


def read_research_index(path: Path | None = None) -> str:
    """Read RESEARCH_INDEX.md. Returns content or FILE_MISSING."""
    p = path if path is not None else _RESEARCH_INDEX
    if not p.exists():
        return "FILE_MISSING"
    return p.read_text(encoding="utf-8")


def read_macro_context(path: Path | None = None) -> str:
    """Read MACRO_CONTEXT.md. Returns content or empty string (optional file)."""
    p = path if path is not None else _MACRO_CONTEXT
    if not p.exists():
        return ""
    return p.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# S4.3 — Synthesis (6-section Munger audit)
# ---------------------------------------------------------------------------

_AUDIT_SECTIONS = [
    "What's Working",
    "Blind Spots",
    "Bias Flags",
    "Inversion",
    "Quality Spot Check",
    "One Thing",
]


def synthesise_audit(
    holdings: str,
    research: str,
    macro: str,
) -> tuple[str, list[str], str]:
    """Generate 6-section Munger portfolio audit with extended thinking.

    Returns:
        (full_report_md, bias_flags, one_action)
    """
    macro_section = f"\n\n### Macro Context\n{macro}" if macro else ""
    prompt = (
        "You are applying Charlie Munger's portfolio audit framework to this fund.\n\n"
        "### Portfolio Holdings (FUND_SNAPSHOT.md)\n"
        f"{holdings}\n\n"
        "### Research Index (RESEARCH_INDEX.md)\n"
        f"{research}"
        f"{macro_section}\n\n"
        "Write a complete Munger Portfolio Audit with exactly these 6 sections:\n"
        "1. What's Working\n"
        "2. Blind Spots\n"
        "3. Bias Flags (flag 3–5 specific biases evidenced by actual portfolio data)\n"
        "4. Inversion — What Kills This Portfolio\n"
        "5. Quality Spot Check (top 3 holdings by weight)\n"
        "6. One Thing (single highest-leverage action in the next 30 days)\n\n"
        "After the full audit, output ONLY a JSON object inside <json>…</json> tags with:\n"
        '"bias_flags": [list of 3–5 bias name strings], '
        '"one_action": "single action sentence", '
        '"portfolio_health_score": integer 1–10'
    )
    raw_text = llm.complete(prompt, task="judge")
    data = llm.extract_json(raw_text)
    assert isinstance(data, dict)

    bias_flags: list[str] = data.get("bias_flags", [])
    one_action: str = data.get("one_action", "")

    return raw_text, bias_flags, one_action


# ---------------------------------------------------------------------------
# S4.4 — Portfolio Health Judge
# ---------------------------------------------------------------------------

def judge_audit(report: str) -> AuditVerdict:
    """Score the audit report and decide whether to proceed to Notion write."""
    prompt = (
        "Review this Munger portfolio audit and provide a quality verdict.\n\n"
        f"{report}\n\n"
        "Output ONLY a JSON object inside <json>…</json> tags with:\n"
        '"quality": "Strong" | "Adequate" | "Weak", '
        '"score": integer 1–10, '
        '"proceed": boolean (true if score >= 5), '
        '"concerns": [list of strings — specific concerns if score < 7, else empty list]'
    )
    data = llm.extract_json(llm.complete(prompt, task="judge"))
    return AuditVerdict.model_validate(data)
