from __future__ import annotations

import operator
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, field_validator, model_validator


# The planner prompt asks for these exact values, but free models answer with
# prose ("Screener.in", "NSE Corporate Announcements"). worker_node looks the
# label up in its fetch_map, misses, and silently stores an empty string — so a
# company gets scored with whole sources missing and the only symptom is a
# worker that returns in 0ms. Normalise here, at the parse boundary, so every
# caller is fixed at once. Order matters: the more specific key must win, since
# "NSE shareholding" is the shareholding fetcher, not the announcements one.
_SOURCE_ALIASES = (
    ("screener", "screener"),
    ("tijori", "tijori"),
    ("concall", "concall"),
    ("annual report", "annual_report"),
    ("annual_report", "annual_report"),
    ("shareholding", "shareholding"),
    ("yfinance", "yfinance"),
    ("nse", "nse"),
)


def normalize_source(label: str) -> str:
    """Map a planner's source label to a fetchable key; leave unknowns alone."""
    lowered = label.lower()
    for needle, canonical in _SOURCE_ALIASES:
        if needle in lowered:
            return canonical
    return label


class PlanStep(BaseModel):
    source: str      # "screener" | "tijori" | "nse" (normalised on input)
    url: str
    cache_key: str
    rationale: str

    @field_validator("source")
    @classmethod
    def canonical_source(cls, v: str) -> str:
        return normalize_source(v)


class MungerScore(BaseModel):
    overall: int
    moat: int
    financial_quality: int
    management: int
    valuation: int
    growth: int

    @field_validator("overall", "moat", "financial_quality", "management", "valuation", "growth")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v


# The Phase-4 forensic battery — fixed 14 questions. A: whose pocket the cash
# flows into. B: is the reported profit real. C: durability & honesty.
# Tuple of 14 discrete Literal types (not tuple[str, ...]) to allow the backfill_unanswered
# validator to construct ForensicAnswer(qid=q, ...) without type errors in pyright.
QIDS: tuple[
    Literal["A1"], Literal["A2"], Literal["A3"], Literal["A4"], Literal["A5"], Literal["A6"],
    Literal["B1"], Literal["B2"], Literal["B3"], Literal["B4"], Literal["B5"],
    Literal["C1"], Literal["C2"], Literal["C3"],
] = (
    "A1", "A2", "A3", "A4", "A5", "A6",
    "B1", "B2", "B3", "B4", "B5",
    "C1", "C2", "C3",
)


class PhaseOneVerdict(BaseModel):
    verdict: Literal["PASS", "CAUTION", "FAIL"]
    business_model: str
    reason: str


class MoatVerdict(BaseModel):
    moat_type: Literal[
        "toll_bridge", "brand", "network_effect",
        "switching_cost", "cost_advantage", "regulatory", "none",
    ]
    pricing_power: bool
    score: int
    evidence: str

    @field_validator("score")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v


class FinancialVerdict(BaseModel):
    cfo_to_op_profit: float | None
    fcf_positive_years: int | None
    score: int
    growth_score: int
    evidence: str

    @field_validator("score", "growth_score")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v


class ValuationVerdict(BaseModel):
    pe: float | None
    peg: float | None
    fcf_yield: float | None
    score: int
    what_must_happen: str

    @field_validator("score")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v


class ForensicAnswer(BaseModel):
    qid: Literal[
        "A1", "A2", "A3", "A4", "A5", "A6",
        "B1", "B2", "B3", "B4", "B5",
        "C1", "C2", "C3",
    ]
    grade: Literal["red", "amber", "green", "unverified"]
    finding: str


class ForensicVerdict(BaseModel):
    answers: list[ForensicAnswer]
    score: int
    worst_finding: str

    @field_validator("score")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v

    @model_validator(mode="after")
    def backfill_unanswered(self) -> "ForensicVerdict":
        """A question the model skipped is ⚪, never absent — a silently dropped
        question would read as a clean battery."""
        seen = {a.qid: a for a in self.answers}
        self.answers = [
            seen.get(q, ForensicAnswer(qid=q, grade="unverified", finding="not verified"))
            for q in QIDS
        ]
        return self

    @property
    def red_flag(self) -> bool:
        return any(a.grade == "red" for a in self.answers)

    @property
    def amber_count(self) -> int:
        return sum(1 for a in self.answers if a.grade == "amber")

    @property
    def unverified_count(self) -> int:
        return sum(1 for a in self.answers if a.grade == "unverified")


class ThesisVerdict(BaseModel):
    one_line: str
    kill_conditions: list[str]
    falsifiable: bool
    holding_period: str

    @field_validator("kill_conditions")
    @classmethod
    def require_three(cls, v: list[str]) -> list[str]:
        if len(v) < 3:
            raise ValueError(f"Need ≥ 3 kill conditions, got {len(v)}")
        return v


class DataQualityVerdict(BaseModel):
    proceed: bool
    gaps: list[str]       # source names that are thin or failed
    quality_summary: str


class AuditVerdict(BaseModel):
    quality: str          # "Strong" | "Adequate" | "Weak"
    score: int            # 1–10
    proceed: bool
    concerns: list[str]

    @field_validator("score")
    @classmethod
    def in_range(cls, v: int) -> int:
        if not 1 <= v <= 10:
            raise ValueError(f"Score must be 1–10, got {v}")
        return v


class AuditState(TypedDict):
    # Inputs (file contents resolved by run_audit.py before graph starts)
    holdings_raw: str          # contents of vault/FUND_SNAPSHOT.md
    research_summary: str      # contents of vault/RESEARCH_INDEX.md
    macro_context: str         # contents of vault/MACRO_CONTEXT.md (empty string if missing)
    # Flags for missing files (set by reader nodes)
    missing_files: Annotated[list[str], operator.add]
    # Processing
    bias_flags: list[str]
    audit_report: str
    portfolio_health_score: int
    judge_verdict: AuditVerdict
    one_action: str
    audit_retry_count: int
    # Error tracking
    errors: list[str]


class ResearchState(TypedDict):
    # Input
    ticker: str
    company_name: str
    # Phase 1 — Planner
    plan: list[PlanStep]
    # Phase 2 — Workers (merged across parallel instances via operator.or_)
    evidence: Annotated[dict[str, str], operator.or_]
    # Data Quality Judge
    data_quality: DataQualityVerdict
    retry_count: int                # planner retries after judge blocks
    # Phase 1 — Circle of Competence gate
    phase1: PhaseOneVerdict
    # Phases 2/3/5 — parallel graders
    moat: MoatVerdict
    financials: FinancialVerdict
    valuation: ValuationVerdict
    # Phase 4 — forensic incentive battery (holds the veto)
    forensic: ForensicVerdict
    # Phase 3 — Synthesis
    synthesis_raw: str
    munger_score: MungerScore
    # Phase 4 — Thesis Judge
    thesis: ThesisVerdict
    synthesis_retry_count: int      # synthesis retries after thesis judge
    # Error tracking (reducer: parallel graders each append their own errors in
    # the same superstep — a plain list has no reducer and LangGraph raises
    # InvalidUpdateError on concurrent writes to it)
    errors: Annotated[list[str], operator.add]
