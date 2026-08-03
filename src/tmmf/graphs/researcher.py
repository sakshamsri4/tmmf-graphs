"""S3 — LangGraph StateGraph for the Munger researcher pipeline.

Graph topology:
    START
    → planner_node
    → [route_workers]  →  worker_node (parallel, one per plan step)
    → data_quality_judge_node
    → [route_after_judge]  →  phase1_gate_node  |  planner_node (retry)
    → [route_after_gate]   →  phase2_moat_node + phase3_financials_node
                            + phase4_forensic_node + phase5_valuation_node  (parallel)
                           |  notion_writer  (Phase-1 FAIL → rejection page)
    → compose_node   (narrative from the LLM; score from arithmetic)
    → thesis_judge_node
    → [route_after_thesis] →  notion_writer  |  compose_node (retry)
    → END

Durable checkpointing (SqliteSaver via tmmf.core.checkpoint): a run survives the
process, resumable via thread_id = "{ticker}_{YYYY-MM-DD}".
Human-in-the-loop: build_graph(interrupt_before_writer=True) compiles with
interrupt_before=["notion_writer"] so the caller can review before writing.
"""

from __future__ import annotations

import datetime

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from tmmf.core import trace
from tmmf.core.checkpoint import make_checkpointer
from tmmf.nodes.phases import (
    apply_veto,
    compose_report,
    grade_financials,
    grade_forensic,
    grade_moat,
    grade_phase1,
    grade_valuation,
    weighted_overall,
)
from tmmf.nodes.researcher import (
    fetch_annual_report_local,
    fetch_concall_local,
    fetch_invert_web,
    fetch_nse_announcements,
    fetch_screener,
    fetch_shareholding,
    fetch_tijori,
    fetch_yfinance,
    generate_thesis,
    plan_research,
    synthesise,
)
from tmmf.state import (
    DataQualityVerdict,
    FinancialVerdict,
    ForensicVerdict,
    MoatVerdict,
    MungerScore,
    PhaseOneVerdict,
    PlanStep,
    ResearchState,
    ValuationVerdict,
)
from typing import Any, TypedDict


class _WorkerInput(TypedDict):
    ticker: str
    source: str
    url: str
    cache_key: str

_THIN_THRESHOLD = 200  # chars below which a source is considered thin


# ---------------------------------------------------------------------------
# S3.1 — Planner node
# ---------------------------------------------------------------------------

@trace.traced("planner")
def planner_node(state: ResearchState) -> dict:
    """Call plan_research(); include gap context on retries. Always appends annual_report step."""
    ticker = state["ticker"]
    company_name = state["company_name"]
    data_quality = state.get("data_quality")

    if data_quality and data_quality.gaps:
        gap_str = ", ".join(data_quality.gaps)
        # Re-run planner with gap context injected via company_name field
        # so the underlying plan_research prompt knows what was missing.
        augmented_name = f"{company_name} [GAPS: {gap_str} — please focus on alternative sources]"
        plan = plan_research(ticker, augmented_name)
    else:
        plan = plan_research(ticker, company_name)

    # Fixed steps always run regardless of the planner's source picks.
    fixed = [
        PlanStep(
            source="yfinance",
            url=f"yfinance://{ticker}.NS",
            cache_key=f"{ticker.lower()}_yfinance",
            rationale="Valuation + forward/analyst estimates (Step 1B)",
        ),
        PlanStep(
            source="shareholding",
            url=f"nse://{ticker}/shareholding",
            cache_key=f"{ticker.lower()}_shareholding",
            rationale="Promoter/FII/DII + multi-quarter trend (Step 1B)",
        ),
        PlanStep(
            source="annual_report",
            url=f"local://annual-reports/{ticker}/",
            cache_key=f"{ticker.lower()}_annual_report",
            rationale="Local annual report markdown cache (Step 1H)",
        ),
        PlanStep(
            source="concall",
            url=f"local://concalls/{ticker}/",
            cache_key=f"{ticker.lower()}_concall",
            rationale="Local concall transcript markdown cache (Step 1I)",
        ),
        PlanStep(
            source="invert_web",
            url=f"websearch://{ticker}/invert",
            cache_key=f"{ticker.lower()}_invert_web",
            rationale="Governance / why-is-it-cheap web battery (Step 1L)",
        ),
    ]
    # De-dup: drop any planner step whose source is already a fixed step.
    fixed_sources = {s.source for s in fixed}
    plan = [s for s in plan if s.source not in fixed_sources]
    return {"plan": plan + fixed}


# ---------------------------------------------------------------------------
# S3.2 — Worker fan-out
# ---------------------------------------------------------------------------

def route_workers(state: ResearchState) -> list[Send]:
    """Return one Send per plan step — LangGraph executes them in parallel."""
    return [
        Send(
            "worker_node",
            {
                "ticker": state["ticker"],
                "source": step.source,
                "url": step.url,
                "cache_key": step.cache_key,
            },
        )
        for step in state["plan"]
    ]


@trace.traced("worker")
def worker_node(state: _WorkerInput) -> dict[str, Any]:
    """Fetch one data source. Receives the small Send dict, not full ResearchState.

    The fetch map is built at call time (not module-import time) so that
    unit-test patches on the module-level names take effect correctly.
    """
    source: str = state["source"]
    ticker: str = state["ticker"]
    fetch_map = {
        "screener": fetch_screener,
        "yfinance": fetch_yfinance,
        "shareholding": fetch_shareholding,
        "tijori": fetch_tijori,
        "nse": fetch_nse_announcements,
        "annual_report": fetch_annual_report_local,
        "concall": fetch_concall_local,
        "invert_web": fetch_invert_web,
    }
    fetch_fn = fetch_map.get(source)
    if fetch_fn is None:
        trace.event("fetch", source=source, chars=0, thin=True, error="unknown source")
        return {"evidence": {source: ""}}
    error = None
    try:
        content = fetch_fn(ticker)
    except Exception as exc:
        error = str(exc)
        content = f"FETCH_FAILED: {exc}"
    # Named per-source receipt: seven identical "worker" lines can't tell you
    # which source came back empty, and a thin source silently costs a whole
    # planner+refetch retry round.
    trace.event(
        "fetch", source=source, chars=len(content or ""),
        thin=_is_thin(content), error=error,
    )
    return {"evidence": {source: content}}


# ---------------------------------------------------------------------------
# S3.3 — Data Quality Judge
# ---------------------------------------------------------------------------

def _is_thin(content: str) -> bool:
    return not content or content.startswith("FETCH_FAILED") or len(content) < _THIN_THRESHOLD


@trace.traced("data_quality_judge")
def data_quality_judge_node(state: ResearchState) -> dict:
    """Heuristic judge — no Claude call, fast and deterministic."""
    evidence: dict[str, str] = state.get("evidence", {})
    retry_count: int = state.get("retry_count", 0)

    gaps = [source for source, content in evidence.items() if _is_thin(content)]

    # Fail open after 2 retries; proceed if fewer than 3 sources are thin
    proceed = len(gaps) < 3 or retry_count >= 2

    verdict = DataQualityVerdict(
        proceed=proceed,
        gaps=gaps,
        quality_summary=(
            f"{len(evidence) - len(gaps)}/{len(evidence)} sources adequate"
            + (f"; gaps: {', '.join(gaps)}" if gaps else "")
        ),
    )

    new_retry_count = retry_count if proceed else retry_count + 1
    return {"data_quality": verdict, "retry_count": new_retry_count}


def route_after_judge(state: ResearchState) -> str:
    verdict: DataQualityVerdict = state["data_quality"]
    retry_count: int = state.get("retry_count", 0)

    if verdict.proceed:
        return "phase1_gate_node"
    if retry_count < 2:
        return "planner_node"
    return "phase1_gate_node"  # fail open


@trace.traced("phase1_gate")
def phase1_gate_node(state: ResearchState) -> dict:
    """Phase 1 — the cheapest node in the graph. A FAIL here skips four LLM calls."""
    # NOTE: errors is Annotated[list[str], operator.add] — return ONLY this node's
    # new errors, never the accumulated state list, or a parallel superstep
    # re-appends the whole prior history once per branch.
    errors: list[str] = []
    try:
        verdict = grade_phase1(state["ticker"], state["company_name"], state.get("evidence", {}))
    except Exception as exc:  # noqa: BLE001
        # An unreadable gate is not a rejection — proceed, but docked.
        errors.append(f"phase1_gate_node: {exc}")
        verdict = PhaseOneVerdict(
            verdict="CAUTION", business_model="", reason=f"gate unavailable: {exc}"
        )
        return {"phase1": verdict, "errors": errors}

    result: dict = {"phase1": verdict, "errors": errors}
    if verdict.verdict == "FAIL":
        # route_after_gate sends this straight to notion_writer with no grader
        # output — give the writer real content (never destroy an existing
        # page's history for want of it) and a floor score (never leave a
        # stale high score sitting on a company we just judged un-analysable).
        result["synthesis_raw"] = (
            f"## REJECTED — Phase 1 (Circle of Competence) FAIL\n\n"
            f"{verdict.reason}\n\n{verdict.business_model}"
        )
        result["munger_score"] = MungerScore(
            overall=1, moat=1, financial_quality=1, management=1, valuation=1, growth=1
        )
    return result


_GRADERS = [
    "phase2_moat_node",
    "phase3_financials_node",
    "phase4_forensic_node",
    "phase5_valuation_node",
]


def route_after_gate(state: ResearchState):
    """FAIL → straight to the writer (rejection page). Otherwise fan out to all
    four graders — returning a list makes LangGraph run them in one superstep."""
    phase1: PhaseOneVerdict = state["phase1"]
    if phase1.verdict == "FAIL":
        return "notion_writer"
    return list(_GRADERS)


# A grader that dies returns a NEUTRAL 4, never a silent 10 — a failed phase must
# not look like a passing one. The error lands in state["errors"] and the trace.
@trace.traced("phase2_moat")
def phase2_moat_node(state: ResearchState) -> dict:
    errors: list[str] = []
    try:
        verdict = grade_moat(state["ticker"], state["company_name"], state.get("evidence", {}))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"phase2_moat_node: {exc}")
        verdict = MoatVerdict(moat_type="none", pricing_power=False, score=4,
                              evidence=f"grader unavailable: {exc}")
    return {"moat": verdict, "errors": errors}


@trace.traced("phase3_financials")
def phase3_financials_node(state: ResearchState) -> dict:
    errors: list[str] = []
    try:
        verdict = grade_financials(state["ticker"], state["company_name"], state.get("evidence", {}))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"phase3_financials_node: {exc}")
        verdict = FinancialVerdict(cfo_to_op_profit=None, fcf_positive_years=None, score=4,
                                   growth_score=4, evidence=f"grader unavailable: {exc}")
    return {"financials": verdict, "errors": errors}


@trace.traced("phase5_valuation")
def phase5_valuation_node(state: ResearchState) -> dict:
    errors: list[str] = []
    try:
        verdict = grade_valuation(state["ticker"], state["company_name"], state.get("evidence", {}))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"phase5_valuation_node: {exc}")
        verdict = ValuationVerdict(pe=None, peg=None, fcf_yield=None, score=4,
                                   what_must_happen=f"grader unavailable: {exc}")
    return {"valuation": verdict, "errors": errors}


@trace.traced("phase4_forensic")
def phase4_forensic_node(state: ResearchState) -> dict:
    """Phase 4 holds the veto, so its failure mode matters most: a dead battery
    grades every question ⚪ (unverified) — it never accuses, and never clears."""
    errors: list[str] = []
    try:
        verdict = grade_forensic(state["ticker"], state["company_name"], state.get("evidence", {}))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"phase4_forensic_node: {exc}")
        verdict = ForensicVerdict(answers=[], score=4,
                                  worst_finding=f"battery unavailable: {exc}")
    return {"forensic": verdict, "errors": errors}


@trace.traced("compose")
def compose_node(state: ResearchState) -> dict:
    """Narrative from the LLM; the SCORE from arithmetic. Separating them is the
    point of the split — a bad sentence can no longer move the number, and a bad
    number is always traceable to one named phase."""
    errors: list[str] = []
    phase1: PhaseOneVerdict = state["phase1"]
    moat: MoatVerdict = state["moat"]
    financials: FinancialVerdict = state["financials"]
    valuation: ValuationVerdict = state["valuation"]
    forensic: ForensicVerdict = state["forensic"]

    score = MungerScore(
        overall=weighted_overall(
            moat.score, financials.score, forensic.score, valuation.score,
            caution=phase1.verdict == "CAUTION",
        ),
        moat=moat.score,
        financial_quality=financials.score,
        management=forensic.score,
        valuation=valuation.score,
        growth=financials.growth_score,
    )
    score = apply_veto(score, forensic)
    # Per-phase attribution, persisted somewhere durable: a wrong score should
    # always be traceable to one named phase, not just visible in the SQLite
    # checkpoint. Recorded post-veto so `overall` here is the real, final one.
    trace.event(
        "phase_scores", moat=moat.score, financial=financials.score,
        management=forensic.score, valuation=valuation.score,
        unverified=forensic.unverified_count, overall=score.overall,
    )

    try:
        report = compose_report(
            state["ticker"], state["company_name"],
            phase1, moat, financials, valuation, forensic,
        )
    except Exception as exc:  # noqa: BLE001 — the score survives a failed narrative
        errors.append(f"compose_node: {exc}")
        report = (
            f"# {state['company_name']} ({state['ticker']})\n\n"
            f"Narrative generation failed: {exc}\n\n"
            f"Phase 1 {phase1.verdict} · moat {moat.moat_type} {moat.score}/10 · "
            f"financials {financials.score}/10 · management {forensic.score}/10 "
            f"({forensic.unverified_count}/14 unverified) · valuation {valuation.score}/10"
        )
    return {"synthesis_raw": report, "munger_score": score, "errors": errors}


# ---------------------------------------------------------------------------
# S3.4 — Synthesis node
# ---------------------------------------------------------------------------

@trace.traced("synthesis")
def synthesis_node(state: ResearchState) -> dict:
    """Run 7-phase Munger synthesis with extended thinking."""
    ticker = state["ticker"]
    company_name = state["company_name"]
    evidence: dict[str, str] = state.get("evidence", {})

    try:
        raw_text, score = synthesise(ticker, company_name, evidence)
        return {"synthesis_raw": raw_text, "munger_score": score}
    except Exception as exc:
        return {"errors": [f"synthesis_node: {exc}"], "synthesis_raw": "", "munger_score": None}


# ---------------------------------------------------------------------------
# S3.5 — Thesis Judge node + routing
# ---------------------------------------------------------------------------

@trace.traced("thesis_judge")
def thesis_judge_node(state: ResearchState) -> dict:
    """Generate falsifiable thesis; acts as the thesis judge.

    Increments synthesis_retry_count on every run (not just on failure) so the
    route_after_thesis -> compose_node retry loop is bounded: this node makes an
    LLM call, so an unfalsifiable thesis that never advanced the counter would
    retry forever. A falsifiable-on-first-pass thesis still routes straight to
    notion_writer regardless of the bumped count.
    """
    ticker = state["ticker"]
    synthesis_raw = state.get("synthesis_raw", "")
    synthesis_retry_count: int = state.get("synthesis_retry_count", 0)

    verdict = generate_thesis(ticker, synthesis_raw)
    return {"thesis": verdict, "synthesis_retry_count": synthesis_retry_count + 1}


def route_after_thesis(state: ResearchState) -> str:
    thesis = state.get("thesis")
    synthesis_retry_count: int = state.get("synthesis_retry_count", 0)

    # thesis_judge_node increments the counter on every run, BEFORE this router
    # sees the state — so a first pass always arrives here with count == 1, never
    # 0. Retry once (count == 1) then give up (count >= 2) so an unfalsifiable
    # thesis can never loop forever.
    if thesis and not thesis.falsifiable and synthesis_retry_count <= 1:
        return "compose_node"

    return "notion_writer"


# ---------------------------------------------------------------------------
# S4 — Notion writer (real upsert, replaces Sprint 3 stub)
# ---------------------------------------------------------------------------

from tmmf.nodes.notion_writer import write_research as _write_research  # noqa: E402

notion_writer = trace.wrap("notion_writer", _write_research)


# ---------------------------------------------------------------------------
# S3.6 — Build graph (with optional HITL interrupt)
# ---------------------------------------------------------------------------

def build_graph(interrupt_before_writer: bool = False):
    """Compile the researcher StateGraph.

    Args:
        interrupt_before_writer: If True, graph pauses before notion_writer so
            the caller can review score + thesis before committing to Notion.

    Returns:
        Compiled LangGraph StateGraph with durable (SQLite) checkpointing.
        Thread ID convention: "{ticker}_{YYYY-MM-DD}".
    """
    g = StateGraph(ResearchState)

    g.add_node("planner_node", planner_node)
    g.add_node("worker_node", worker_node)
    g.add_node("data_quality_judge_node", data_quality_judge_node)
    g.add_node("phase1_gate_node", phase1_gate_node)
    g.add_node("phase2_moat_node", phase2_moat_node)
    g.add_node("phase3_financials_node", phase3_financials_node)
    g.add_node("phase4_forensic_node", phase4_forensic_node)
    g.add_node("phase5_valuation_node", phase5_valuation_node)
    g.add_node("compose_node", compose_node)
    g.add_node("thesis_judge_node", thesis_judge_node)
    g.add_node("notion_writer", notion_writer)

    g.add_edge(START, "planner_node")
    g.add_conditional_edges("planner_node", route_workers, ["worker_node"])
    g.add_edge("worker_node", "data_quality_judge_node")
    g.add_conditional_edges(
        "data_quality_judge_node",
        route_after_judge,
        ["phase1_gate_node", "planner_node"],
    )
    g.add_conditional_edges(
        "phase1_gate_node",
        route_after_gate,
        _GRADERS + ["notion_writer"],
    )
    for grader in _GRADERS:
        g.add_edge(grader, "compose_node")
    g.add_edge("compose_node", "thesis_judge_node")
    g.add_conditional_edges(
        "thesis_judge_node",
        route_after_thesis,
        ["notion_writer", "compose_node"],
    )
    g.add_edge("notion_writer", END)

    checkpointer = make_checkpointer()
    if interrupt_before_writer:
        return g.compile(checkpointer=checkpointer, interrupt_before=["notion_writer"])
    return g.compile(checkpointer=checkpointer)


def make_thread_id(ticker: str) -> str:
    today = datetime.date.today().isoformat()
    return f"{ticker}_{today}"
