"""Phase graders for the researcher graph.

One function per Munger phase, each seeing only the evidence its question needs.
Pure functions over an evidence dict — no LangGraph import — so a wrong answer
can be reproduced and tested without building a graph.

`overall` is NOT asked of the model: it is a weighted function of the four
sub-scores, so a wrong total is always attributable to a named phase.
"""

from __future__ import annotations

import math
from typing import TypeVar

from pydantic import BaseModel

from tmmf.core import claude_client, llm
from tmmf.state import (
    QIDS,
    FinancialVerdict,
    ForensicAnswer,
    ForensicVerdict,
    MoatVerdict,
    MungerScore,
    PhaseOneVerdict,
    ValuationVerdict,
)

_SKILL = claude_client._SYSTEM_PROMPT   # researcher skill markdown as system prompt
_T = TypeVar("_T", bound=BaseModel)

__all__ = [
    "QIDS", "weighted_overall", "apply_veto", "grade_phase1",
    "grade_moat", "grade_financials", "grade_valuation", "grade_forensic",
    "compose_report",
]

# From the skill's Step 3 table, dropping Circle-of-Competence (it is the gate,
# not a weight) and Inversion (no node produces it), renormalised over 75.
_WEIGHTS = {
    "moat": 0.33,
    "financial_quality": 0.27,
    "management": 0.20,
    "valuation": 0.20,
}


def weighted_overall(
    moat: int,
    financial_quality: int,
    management: int,
    valuation: int,
    caution: bool = False,
) -> int:
    """Deterministic overall score, 1–10. `caution` = Phase-1 returned CAUTION."""
    total = (
        _WEIGHTS["moat"] * moat
        + _WEIGHTS["financial_quality"] * financial_quality
        + _WEIGHTS["management"] * management
        + _WEIGHTS["valuation"] * valuation
    )
    # Round-half-up, not Python's banker's rounding: `round(6.5) == 6` but
    # `round(7.5) == 8` would round the Watchlist/Deep-Dive boundary (7)
    # asymmetrically depending on which side of it a score lands on. This is a
    # deliberate choice, not the built-in default.
    rounded = math.floor(total + 0.5)
    return max(1, min(10, rounded - (1 if caution else 0)))


def apply_veto(score: MungerScore, forensic: ForensicVerdict) -> MungerScore:
    """Phase-4 forensic veto: any 🔴 caps overall ≤ 4 — a crook running a
    wonderful business is uninvestable at any price. ⚪ never vetoes (it lowers
    confidence, and is surfaced as a research gap instead)."""
    if not forensic.red_flag:
        return score
    return score.model_copy(update={"overall": min(score.overall, 4)})


def _slice(evidence: dict[str, str], *keys: str) -> str:
    """Only the evidence this phase's question needs — a smaller prompt is a
    cheaper prompt and a narrower blame radius when the answer is wrong."""
    return "\n\n".join(
        f"### {key.upper()}\n{evidence.get(key) or '(not fetched)'}" for key in keys
    )


def _ask(prompt: str, model: type[_T], task: str = "judge") -> _T:
    """One LLM call, validated into `model`. Raises on unparseable output —
    the calling node decides whether that is fatal."""
    return model.model_validate(llm.extract_json(llm.complete(prompt, task=task, system=_SKILL)))


def grade_phase1(ticker: str, company_name: str, evidence: dict[str, str]) -> PhaseOneVerdict:
    """Phase 1 — Circle of Competence gate. FAIL stops the research."""
    prompt = (
        f"Phase 1 (Circle of Competence) for {company_name} (NSE: {ticker}).\n\n"
        f"{_slice(evidence, 'screener', 'tijori', 'annual_report')}\n\n"
        "Can a rational, intelligent person understand this business in 10 minutes? "
        "Explain the revenue mechanism in two sentences and the failure mechanism in one. "
        "PASS = simple, understandable, predictable. CAUTION = understandable but with "
        "complex dependencies. FAIL = needs specialised knowledge to evaluate.\n"
        'Output ONLY JSON inside <json></json> with fields: "verdict" (PASS|CAUTION|FAIL), '
        '"business_model" (two sentences), "reason" (one sentence).'
    )
    return _ask(prompt, PhaseOneVerdict, task="summarize")


def grade_moat(ticker: str, company_name: str, evidence: dict[str, str]) -> MoatVerdict:
    """Phase 2 — why can a competitor not take this business?"""
    prompt = (
        f"Phase 2 (Business Quality & Moat) for {company_name} (NSE: {ticker}).\n\n"
        f"{_slice(evidence, 'screener', 'tijori')}\n\n"
        "Name exactly ONE primary moat type from: toll_bridge, brand, network_effect, "
        "switching_cost, cost_advantage, regulatory — or 'none' if you cannot name one "
        "in a single sentence. Pricing power = margins holding or expanding while volume "
        "grows. ROCE consistently >20% is a strong moat, 12–20% adequate, <12% weak.\n"
        'Output ONLY JSON inside <json></json> with fields: "moat_type", "pricing_power" '
        '(boolean), "score" (1-10), "evidence" (one or two sentences citing the numbers).'
    )
    return _ask(prompt, MoatVerdict)


def grade_financials(ticker: str, company_name: str, evidence: dict[str, str]) -> FinancialVerdict:
    """Phase 3 — is the reported profit actually cash?"""
    prompt = (
        f"Phase 3 (10-Year Financial Quality) for {company_name} (NSE: {ticker}).\n\n"
        f"{_slice(evidence, 'screener')}\n\n"
        "Judge cash-flow quality first: CFO/Operating Profit must exceed 0.7 consistently "
        "(>1.0 exceptional, <0.5 is a red flag that earnings may not be real cash). Count "
        "how many of the last 10 years had positive free cash flow. Then judge debt "
        "trajectory vs EBITDA and revenue/profit CAGR consistency.\n"
        "Use null for any figure the data does not support — never estimate one.\n"
        'Output ONLY JSON inside <json></json> with fields: "cfo_to_op_profit" (median '
        'ratio or null), "fcf_positive_years" (integer 0-10 or null), "score" (1-10 for '
        'financial quality), "growth_score" (1-10 for growth consistency), "evidence".'
    )
    return _ask(prompt, FinancialVerdict)


def grade_valuation(ticker: str, company_name: str, evidence: dict[str, str]) -> ValuationVerdict:
    """Phase 5 — am I overpaying?"""
    prompt = (
        f"Phase 5 (Valuation) for {company_name} (NSE: {ticker}).\n\n"
        f"{_slice(evidence, 'yfinance', 'screener')}\n\n"
        "PEG = PE ÷ 3-yr EPS growth (<0.5 extremely cheap, 0.5-1.0 cheap, 1.0-1.5 fair, "
        "1.5-2.0 expensive, >2.0 overpriced). FCF yield >5% excellent, <1% expensive. "
        "Then answer Munger's question explicitly: what must this business DO over the "
        "next five years for today's price to be justified? If that needs heroic "
        "assumptions, the price is wrong and the score is low.\n"
        "Use null for any multiple the data does not support — never estimate one.\n"
        'Output ONLY JSON inside <json></json> with fields: "pe", "peg", "fcf_yield" '
        '(numbers or null), "score" (1-10, where 10 = deeply undervalued), '
        '"what_must_happen" (one sentence).'
    )
    return _ask(prompt, ValuationVerdict)


_BATTERY = """\
A. Whose pocket does the cash flow into?
A1 managerial remuneration growing faster than profit, or >10% of PAT to promoter-directors
A2 related-party transactions siphoning value to promoter entities
A3 cash returned, or hoarded at low incremental ROIC
A4 dilution to insiders via cheap ESOP/warrants
A5 promoter pledging (>30% red, >10% amber)
A6 promoter's other companies competing for capital or siphoning value
B. Is the reported profit real?
B1 CFO persistently far below reported profit with no capex reason
B2 receivables/inventory outrunning sales
B3 contingent liabilities vs net worth (>50% red)
B4 auditor qualification or resignation
B5 profit mostly non-operating or aggressively capitalised
C. Durability & honesty
C1 promised vs delivered — last year's guidance vs actual
C2 what management deflected under analyst pushback
C3 proxy-advisory (IiAS/SES) AGAINST vote on remuneration/RPT/related appointment
"""


def grade_forensic(ticker: str, company_name: str, evidence: dict[str, str]) -> ForensicVerdict:
    """Phase 4 — the fixed 14-question forensic incentive battery. The only phase
    that can veto the others."""
    prompt = (
        f"Phase 4 (Management Quality — forensic incentive battery) for "
        f"{company_name} (NSE: {ticker}).\n\n"
        f"{_slice(evidence, 'invert_web', 'annual_report', 'shareholding', 'nse', 'concall')}\n\n"
        f"Grade EVERY question below:\n{_BATTERY}\n"
        "Grades: 'red' (a fraud-class finding), 'amber' (a concern), 'green' (clean), "
        "'unverified' (the evidence above does not answer it).\n"
        "HARD RULE: if the evidence does not answer a question, grade it 'unverified' — "
        "NEVER 'green'. Absence of evidence is not safety. Do not invent a finding to "
        "fill a question.\n"
        'Output ONLY JSON inside <json></json> with fields: "answers" (array of objects '
        'with "qid", "grade", "finding"), "score" (1-10 for management quality), '
        '"worst_finding" (the single worst finding, or "").'
    )
    return _ask(prompt, ForensicVerdict)


def compose_report(
    ticker: str,
    company_name: str,
    phase1: PhaseOneVerdict,
    moat: MoatVerdict,
    financials: FinancialVerdict,
    valuation: ValuationVerdict,
    forensic: ForensicVerdict,
) -> str:
    """Write the narrative report from verdicts that are already graded. This
    call produces PROSE ONLY — no score. The score is arithmetic (weighted_overall
    + apply_veto), so a bad sentence can never move the number."""
    reds = [a for a in forensic.answers if a.grade == "red"]
    ambers = [a for a in forensic.answers if a.grade == "amber"]
    findings = "\n".join(f"- {a.qid} [{a.grade}] {a.finding}" for a in reds + ambers) or "- none"

    prompt = (
        f"Write the Munger research report for {company_name} (NSE: {ticker}). "
        "These phases are ALREADY GRADED — do not re-score them, explain them.\n\n"
        f"Phase 1 gate: {phase1.verdict} — {phase1.business_model} ({phase1.reason})\n"
        f"Phase 2 moat: {moat.moat_type}, pricing power={moat.pricing_power}, "
        f"score {moat.score}/10 — {moat.evidence}\n"
        f"Phase 3 financials: CFO/operating profit {financials.cfo_to_op_profit}, "
        f"FCF-positive in {financials.fcf_positive_years}/10 years, score "
        f"{financials.score}/10, growth {financials.growth_score}/10 — {financials.evidence}\n"
        f"Phase 4 forensic: {len(reds)} red, {len(ambers)} amber, "
        f"{forensic.unverified_count} unverified. Findings:\n{findings}\n"
        f"Phase 5 valuation: PE {valuation.pe}, PEG {valuation.peg}, FCF yield "
        f"{valuation.fcf_yield}%, score {valuation.score}/10. For today's price to be "
        f"justified: {valuation.what_must_happen}\n\n"
        "Now write: (a) one paragraph per phase in Munger's voice — direct, "
        "unsentimental, data first then judgement; (b) Phase 6 Inversion — exactly 3 "
        "kill scenarios derived from THIS business model, each with Trigger, Mechanism, "
        "and a Watch line giving the measurable early-warning variable's current reading "
        "and direction (write 'no public number — <what>, unmonitored' if it cannot be "
        "measured; never invent a probability).\n"
        f"State plainly that {forensic.unverified_count} of 14 forensic questions could "
        "not be verified, and name them as research gaps. Output prose only — no JSON, "
        "no score. 800-1500 words."
    )
    return llm.complete(prompt, task="judge", system=_SKILL)
