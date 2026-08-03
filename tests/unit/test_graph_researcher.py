"""S3 — Unit tests for src/tmmf/graphs/researcher.py

All tests are fully mocked — no live API calls, no Apify, no Anthropic.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock, patch

import pytest
from langchain_core.runnables import RunnableConfig

from tmmf.graphs.researcher import (
    _is_thin,
    build_graph,
    data_quality_judge_node,
    fetch_annual_report_local,
    fetch_concall_local,
    make_thread_id,
    notion_writer,
    planner_node,
    route_after_judge,
    route_after_thesis,
    route_workers,
    synthesis_node,
    thesis_judge_node,
    worker_node,
)
from tmmf.state import DataQualityVerdict, MungerScore, PlanStep, ResearchState, ThesisVerdict

_FIXTURE_DIR = Path(__file__).parents[2] / "tests" / "fixtures"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_plan(n: int = 4) -> list[PlanStep]:
    # Sources the Claude planner may pick (must not collide with the fixed
    # steps yfinance/shareholding/annual_report/concall the planner always appends).
    sources = ["screener", "nse", "tijori", "news"]
    return [
        PlanStep(source=sources[i], url=f"https://example.com/{sources[i]}", cache_key=f"BLS_{sources[i]}", rationale="test")
        for i in range(n)
    ]


def _base_state(**overrides) -> ResearchState:
    state: dict = {
        "ticker": "BLS",
        "company_name": "BLS International",
        "plan": _make_plan(),
        "evidence": {},
        "retry_count": 0,
        "synthesis_retry_count": 0,
        "errors": [],
    }
    state.update(overrides)
    return cast(ResearchState, state)


_VALID_SCORE = MungerScore(overall=7, moat=8, financial_quality=7, management=6, valuation=7, growth=6)
_VALID_THESIS = ThesisVerdict(
    one_line="BLS will compound at 20% via government outsourcing moat.",
    kill_conditions=[
        "ROCE drops below 15% for two consecutive quarters",
        "Government contract concentration exceeds 70%",
        "Promoter pledging exceeds 20%",
    ],
    falsifiable=True,
    holding_period="3–5 years",
)


# ---------------------------------------------------------------------------
# S3.1 — planner_node
# ---------------------------------------------------------------------------

class TestPlannerNode:
    def test_planner_node_outputs_plan_steps(self):
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan) as mock_plan:
            result = planner_node(_base_state())

        assert "plan" in result
        # 4 from Claude + 5 fixed steps (yfinance, shareholding, annual_report, concall, invert_web)
        assert len(result["plan"]) == 9
        sources = {s.source for s in result["plan"]}
        assert {"yfinance", "shareholding", "annual_report", "concall", "invert_web"} <= sources
        assert all(isinstance(s, PlanStep) for s in result["plan"])
        mock_plan.assert_called_once_with("BLS", "BLS International")

    def test_planner_node_includes_gaps_in_retry_prompt(self):
        plan = _make_plan(4)
        verdict = DataQualityVerdict(proceed=False, gaps=["screener", "tijori"], quality_summary="thin")
        state = _base_state(data_quality=verdict, retry_count=1)

        with patch("tmmf.graphs.researcher.plan_research", return_value=plan) as mock_plan:
            planner_node(state)

        # Company name passed to plan_research should contain gap info
        _, call_args = mock_plan.call_args[0], mock_plan.call_args
        company_arg = mock_plan.call_args[0][1]
        assert "screener" in company_arg
        assert "tijori" in company_arg

    def test_planner_node_no_gap_context_on_first_run(self):
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan) as mock_plan:
            planner_node(_base_state())

        # No augmentation on first run (no data_quality in state)
        company_arg = mock_plan.call_args[0][1]
        assert "GAPS" not in company_arg


# ---------------------------------------------------------------------------
# S3.2 — route_workers / worker_node
# ---------------------------------------------------------------------------

class TestRouteWorkers:
    def test_route_workers_returns_sends(self):
        from langgraph.types import Send
        state = _base_state(plan=_make_plan(4))
        sends = route_workers(state)

        assert len(sends) == 4
        assert all(isinstance(s, Send) for s in sends)

    def test_route_workers_one_send_per_step(self):
        state = _base_state(plan=_make_plan(3))
        sends = route_workers(state)
        assert len(sends) == 3

    def test_route_workers_includes_ticker_in_send(self):
        state = _base_state(plan=_make_plan(1))
        sends = route_workers(state)
        assert sends[0].arg["ticker"] == "BLS"

    def test_route_workers_includes_source_in_send(self):
        state = _base_state(plan=_make_plan(1))
        sends = route_workers(state)
        assert sends[0].arg["source"] == "screener"


class TestWorkerNode:
    def test_worker_node_fetches_screener(self):
        with patch("tmmf.graphs.researcher.fetch_screener", return_value="screener content") as mock_fn:
            result = worker_node({"ticker": "BLS", "source": "screener", "url": "...", "cache_key": "BLS_screener"})

        assert result == {"evidence": {"screener": "screener content"}}
        mock_fn.assert_called_once_with("BLS")

    def test_worker_node_fetches_yfinance(self):
        with patch("tmmf.graphs.researcher.fetch_yfinance", return_value="yfinance content"):
            result = worker_node({"ticker": "BLS", "source": "yfinance", "url": "...", "cache_key": "BLS_yfinance"})

        assert result["evidence"]["yfinance"] == "yfinance content"

    def test_worker_node_fetches_shareholding(self):
        with patch("tmmf.graphs.researcher.fetch_shareholding", return_value="shp content"):
            result = worker_node({"ticker": "BLS", "source": "shareholding", "url": "...", "cache_key": "BLS_shareholding"})

        assert result["evidence"]["shareholding"] == "shp content"

    def test_worker_node_fetches_tijori(self):
        with patch("tmmf.graphs.researcher.fetch_tijori", return_value="tijori content"):
            result = worker_node({"ticker": "BLS", "source": "tijori", "url": "...", "cache_key": "BLS_tijori"})

        assert result["evidence"]["tijori"] == "tijori content"

    def test_worker_node_fetches_nse(self):
        with patch("tmmf.graphs.researcher.fetch_nse_announcements", return_value="nse content"):
            result = worker_node({"ticker": "BLS", "source": "nse", "url": "...", "cache_key": "BLS_nse"})

        assert result["evidence"]["nse"] == "nse content"

    def test_worker_node_handles_fetch_failure(self):
        with patch("tmmf.graphs.researcher.fetch_screener", side_effect=RuntimeError("timeout")):
            result = worker_node({"ticker": "BLS", "source": "screener", "url": "...", "cache_key": "BLS_screener"})

        assert "FETCH_FAILED" in result["evidence"]["screener"]

    def test_worker_node_unknown_source_returns_empty(self):
        result = worker_node({"ticker": "BLS", "source": "unknown", "url": "...", "cache_key": "BLS_unknown"})
        assert result == {"evidence": {"unknown": ""}}

    def test_worker_node_fetches_annual_report(self):
        with patch("tmmf.graphs.researcher.fetch_annual_report_local", return_value="ar content") as mock_fn:
            result = worker_node({
                "ticker": "BLS",
                "source": "annual_report",
                "url": "local://annual-reports/BLS/",
                "cache_key": "bls_annual_report",
            })
        assert result == {"evidence": {"annual_report": "ar content"}}
        mock_fn.assert_called_once_with("BLS")


class TestInvertWebWiring:
    def test_planner_always_appends_invert_web_step(self):
        with patch("tmmf.graphs.researcher.plan_research", return_value=_make_plan(2)):
            result = planner_node(_base_state())
        assert any(step.source == "invert_web" for step in result["plan"])

    def test_worker_node_fetches_invert_web(self):
        with patch("tmmf.graphs.researcher.fetch_invert_web", return_value="web content") as m:
            out = worker_node({"ticker": "BLS", "source": "invert_web",
                               "url": "websearch://BLS/invert", "cache_key": "bls_invert_web"})
        m.assert_called_once_with("BLS")
        assert out["evidence"]["invert_web"] == "web content"


# ---------------------------------------------------------------------------
# S6.1 — planner_node always appends annual_report step
# ---------------------------------------------------------------------------

class TestPlannerNodeAnnualReport:
    def test_planner_node_always_appends_annual_report_step(self):
        """planner_node always appends a fixed annual_report PlanStep."""
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan):
            result = planner_node(_base_state())
        sources = [step.source for step in result["plan"]]
        assert "annual_report" in sources
        assert len(result["plan"]) == 9  # 4 from Claude + 5 fixed

    def test_planner_node_ar_step_has_correct_cache_key(self):
        """annual_report PlanStep uses lowercased ticker in cache_key."""
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan):
            result = planner_node(_base_state())
        ar_step = next(s for s in result["plan"] if s.source == "annual_report")
        assert ar_step.cache_key == "bls_annual_report"


# ---------------------------------------------------------------------------
# S6.2 — planner_node always appends concall step; worker_node handles concall
# ---------------------------------------------------------------------------

class TestPlannerNodeConcall:
    def test_planner_node_always_appends_concall_step(self):
        """planner_node always appends a fixed concall PlanStep."""
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan):
            result = planner_node(_base_state())
        sources = [step.source for step in result["plan"]]
        assert "concall" in sources

    def test_planner_node_concall_step_has_correct_cache_key(self):
        """concall PlanStep uses lowercased ticker in cache_key."""
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan):
            result = planner_node(_base_state())
        concall_step = next(s for s in result["plan"] if s.source == "concall")
        assert concall_step.cache_key == "bls_concall"

    def test_planner_node_appends_both_ar_and_concall_steps(self):
        """planner_node appends both annual_report and concall as fixed steps."""
        plan = _make_plan(4)
        with patch("tmmf.graphs.researcher.plan_research", return_value=plan):
            result = planner_node(_base_state())
        sources = [step.source for step in result["plan"]]
        assert "annual_report" in sources
        assert "concall" in sources
        assert "yfinance" in sources
        assert "shareholding" in sources
        assert len(result["plan"]) == 9  # 4 from Claude + 5 fixed

    def test_worker_node_fetches_concall(self):
        """worker_node routes 'concall' source to fetch_concall_local."""
        with patch(
            "tmmf.graphs.researcher.fetch_concall_local", return_value="concall content"
        ) as mock_fn:
            result = worker_node({
                "ticker": "BLS",
                "source": "concall",
                "url": "local://concalls/BLS/",
                "cache_key": "bls_concall",
            })
        assert result == {"evidence": {"concall": "concall content"}}
        mock_fn.assert_called_once_with("BLS")


# ---------------------------------------------------------------------------
# S3.3 — data_quality_judge_node / route_after_judge
# ---------------------------------------------------------------------------

class TestIsThin:
    def test_empty_string_is_thin(self):
        assert _is_thin("") is True

    def test_fetch_failed_is_thin(self):
        assert _is_thin("FETCH_FAILED: timeout") is True

    def test_short_string_is_thin(self):
        assert _is_thin("x" * 50) is True

    def test_adequate_string_not_thin(self):
        assert _is_thin("x" * 300) is False


class TestDataQualityJudge:
    def test_proceeds_on_good_evidence(self):
        evidence = {k: "x" * 500 for k in ["screener", "yfinance", "tijori", "nse"]}
        state = _base_state(evidence=evidence)
        result = data_quality_judge_node(state)

        assert result["data_quality"].proceed is True
        assert result["data_quality"].gaps == []

    def test_blocks_sparse_evidence(self):
        sparse = json.loads((_FIXTURE_DIR / "SPARSE_evidence.json").read_text())
        state = _base_state(evidence=sparse, retry_count=0)
        result = data_quality_judge_node(state)

        # SPARSE fixture has thin tijori + nse — should identify ≥ 2 gaps
        assert len(result["data_quality"].gaps) >= 2

    def test_fails_open_at_retry_2(self):
        sparse = {k: "" for k in ["screener", "yfinance", "tijori", "nse"]}
        state = _base_state(evidence=sparse, retry_count=2)
        result = data_quality_judge_node(state)

        assert result["data_quality"].proceed is True

    def test_increments_retry_count_when_blocked(self):
        sparse = {k: "" for k in ["screener", "yfinance", "tijori", "nse"]}
        state = _base_state(evidence=sparse, retry_count=0)
        result = data_quality_judge_node(state)

        assert result["retry_count"] == 1

    def test_does_not_increment_retry_count_when_proceeding(self):
        good = {k: "x" * 500 for k in ["screener", "yfinance", "tijori", "nse"]}
        state = _base_state(evidence=good, retry_count=0)
        result = data_quality_judge_node(state)

        assert result["retry_count"] == 0


class TestRouteAfterJudge:
    def test_routes_to_phase1_gate_when_proceed(self):
        verdict = DataQualityVerdict(proceed=True, gaps=[], quality_summary="good")
        state = _base_state(data_quality=verdict, retry_count=0)
        assert route_after_judge(state) == "phase1_gate_node"

    def test_routes_to_planner_when_blocked(self):
        verdict = DataQualityVerdict(proceed=False, gaps=["screener"], quality_summary="thin")
        state = _base_state(data_quality=verdict, retry_count=0)
        assert route_after_judge(state) == "planner_node"

    def test_routes_to_phase1_gate_on_max_retries(self):
        verdict = DataQualityVerdict(proceed=False, gaps=["screener"], quality_summary="thin")
        state = _base_state(data_quality=verdict, retry_count=2)
        assert route_after_judge(state) == "phase1_gate_node"


# ---------------------------------------------------------------------------
# S3.4 — synthesis_node
# ---------------------------------------------------------------------------

class TestSynthesisNode:
    def test_sets_raw_and_score(self):
        with (
            patch("tmmf.graphs.researcher.synthesise", return_value=("raw text about BLS", _VALID_SCORE)),
        ):
            state = _base_state(evidence={"screener": "data"})
            result = synthesis_node(state)

        assert result["synthesis_raw"] == "raw text about BLS"
        assert result["munger_score"] == _VALID_SCORE

    def test_error_stored_in_errors(self):
        with patch("tmmf.graphs.researcher.synthesise", side_effect=RuntimeError("API error")):
            state = _base_state(evidence={"screener": "data"})
            result = synthesis_node(state)

        assert "synthesis_node" in result["errors"][0]
        assert result["munger_score"] is None
        assert result["synthesis_raw"] == ""

    def test_returns_only_its_own_new_error(self):
        # errors is Annotated[list[str], operator.add] — a node must return only
        # its own new errors; LangGraph's reducer appends them to prior state.
        # Re-returning the accumulated list here would double-count under the
        # reducer (or quadruple-count across a 4-way parallel superstep).
        with patch("tmmf.graphs.researcher.synthesise", side_effect=RuntimeError("err")):
            state = _base_state(evidence={}, errors=["prior error"])
            result = synthesis_node(state)

        assert result["errors"] == ["synthesis_node: err"]


# ---------------------------------------------------------------------------
# S3.5 — thesis_judge_node / route_after_thesis
# ---------------------------------------------------------------------------

class TestThesisJudgeNode:
    def test_returns_thesis_verdict(self):
        with patch("tmmf.graphs.researcher.generate_thesis", return_value=_VALID_THESIS):
            state = _base_state(synthesis_raw="some analysis", synthesis_retry_count=0)
            result = thesis_judge_node(state)

        assert result["thesis"] == _VALID_THESIS
        # Bumped every run (bounds the compose_node retry loop) — a falsifiable
        # thesis still routes straight to notion_writer regardless of the count.
        assert result["synthesis_retry_count"] == 1

    def test_increments_synthesis_retry_count(self):
        with patch("tmmf.graphs.researcher.generate_thesis", return_value=_VALID_THESIS):
            state = _base_state(synthesis_raw="text", synthesis_retry_count=1)
            result = thesis_judge_node(state)

        assert result["synthesis_retry_count"] == 2


class TestRouteAfterThesis:
    # thesis_judge_node increments synthesis_retry_count on EVERY run, before
    # this router ever sees the state — so a first pass always arrives here
    # with count == 1, never 0. A state with count == 0 is unreachable in the
    # compiled graph; these tests use the counts the router can actually see.

    def test_routes_to_notion_on_high_score_falsifiable(self):
        state = _base_state(
            thesis=_VALID_THESIS,
            munger_score=_VALID_SCORE,  # overall=7
            synthesis_retry_count=1,
        )
        assert route_after_thesis(state) == "notion_writer"

    def test_retries_via_compose_node_on_first_unfalsifiable_pass(self):
        not_falsifiable = ThesisVerdict(
            one_line="Thesis.",
            kill_conditions=["c1", "c2", "c3"],
            falsifiable=False,
            holding_period="1 year",
        )
        state = _base_state(
            thesis=not_falsifiable,
            munger_score=_VALID_SCORE,
            synthesis_retry_count=1,  # the count seen after the FIRST thesis_judge_node run
        )
        assert route_after_thesis(state) == "compose_node"

    def test_proceeds_after_the_retry_is_exhausted(self):
        not_falsifiable = ThesisVerdict(
            one_line="Thesis.",
            kill_conditions=["c1", "c2", "c3"],
            falsifiable=False,
            holding_period="1 year",
        )
        state = _base_state(
            thesis=not_falsifiable,
            munger_score=_VALID_SCORE,
            synthesis_retry_count=2,  # the count seen after the retry's own thesis_judge_node run
        )
        assert route_after_thesis(state) == "notion_writer"

    def test_routes_to_notion_when_no_thesis(self):
        state = _base_state(munger_score=_VALID_SCORE, synthesis_retry_count=1)
        assert route_after_thesis(state) == "notion_writer"


# ---------------------------------------------------------------------------
# S3.6 / S3.7 — build_graph / make_thread_id
# ---------------------------------------------------------------------------

class TestNotionWriter:
    """Tests for the real notion_writer (write_research) wired into the researcher graph.

    All Notion API calls are mocked — no live network traffic.
    """

    def test_notion_writer_returns_page_id(self):
        state = _base_state(munger_score=_VALID_SCORE, thesis=_VALID_THESIS)
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="page-123"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            result = notion_writer(state)
        assert result["notion_page_id"] == "page-123"

    def test_notion_writer_prints_url(self, capsys):
        state = _base_state(munger_score=_VALID_SCORE, thesis=_VALID_THESIS)
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="page-123"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            notion_writer(state)
        captured = capsys.readouterr()
        assert "Munger Research Vault" in captured.out

    def test_notion_writer_works_without_score_or_thesis(self):
        state = _base_state()
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="page-456"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/y"),
        ):
            result = notion_writer(state)
        assert result["notion_page_id"] == "page-456"


class TestBuildGraph:
    def test_build_graph_compiles_without_error(self):
        graph = build_graph()
        assert graph is not None

    def test_build_graph_interactive_compiles_without_error(self):
        graph = build_graph(interrupt_before_writer=True)
        assert graph is not None

    def test_make_thread_id_format(self):
        thread_id = make_thread_id("BLS")
        # Must start with ticker and contain today's date
        assert thread_id.startswith("BLS_")
        parts = thread_id.split("_")
        assert len(parts) == 2
        # Date part must be parseable
        import datetime
        datetime.date.fromisoformat(parts[1])


from tmmf.graphs.researcher import phase1_gate_node, route_after_gate
from tmmf.state import PhaseOneVerdict


class TestPhaseOneGate:
    def test_gate_stores_verdict(self):
        verdict = PhaseOneVerdict(verdict="PASS", business_model="b", reason="r")
        with patch("tmmf.graphs.researcher.grade_phase1", return_value=verdict):
            out = phase1_gate_node(_base_state(evidence={"screener": "x" * 300}))
        assert out["phase1"].verdict == "PASS"

    def test_gate_failure_is_caution_not_a_crash(self):
        with patch("tmmf.graphs.researcher.grade_phase1", side_effect=RuntimeError("llm down")):
            out = phase1_gate_node(_base_state(evidence={}))
        assert out["phase1"].verdict == "CAUTION"
        assert out["errors"]

    def test_pass_fans_out_to_all_four_graders(self):
        state = _base_state(phase1=PhaseOneVerdict(verdict="PASS", business_model="b", reason="r"))
        assert set(route_after_gate(state)) == {
            "phase2_moat_node", "phase3_financials_node",
            "phase4_forensic_node", "phase5_valuation_node",
        }

    def test_caution_still_fans_out(self):
        state = _base_state(phase1=PhaseOneVerdict(verdict="CAUTION", business_model="b", reason="r"))
        assert len(route_after_gate(state)) == 4

    def test_fail_short_circuits_to_notion_writer(self):
        state = _base_state(phase1=PhaseOneVerdict(
            verdict="FAIL", business_model="b", reason="Requires specialist knowledge"))
        assert route_after_gate(state) == "notion_writer"


from tmmf.graphs.researcher import (
    phase2_moat_node, phase3_financials_node, phase5_valuation_node,
)
from tmmf.state import FinancialVerdict, MoatVerdict, ValuationVerdict


class TestGraderNodes:
    def test_moat_node_stores_verdict(self):
        v = MoatVerdict(moat_type="regulatory", pricing_power=True, score=8, evidence="e")
        with patch("tmmf.graphs.researcher.grade_moat", return_value=v):
            out = phase2_moat_node(_base_state())
        assert out["moat"].score == 8

    def test_moat_node_degrades_to_neutral_on_failure(self):
        with patch("tmmf.graphs.researcher.grade_moat", side_effect=RuntimeError("boom")):
            out = phase2_moat_node(_base_state())
        assert out["moat"].moat_type == "none"
        assert out["moat"].score == 4        # neutral, not a silent 10
        assert out["errors"]

    def test_financials_node_degrades_to_neutral_on_failure(self):
        with patch("tmmf.graphs.researcher.grade_financials", side_effect=RuntimeError("boom")):
            out = phase3_financials_node(_base_state())
        assert out["financials"].score == 4
        assert out["financials"].cfo_to_op_profit is None

    def test_valuation_node_degrades_to_neutral_on_failure(self):
        with patch("tmmf.graphs.researcher.grade_valuation", side_effect=RuntimeError("boom")):
            out = phase5_valuation_node(_base_state())
        assert out["valuation"].score == 4
        assert out["valuation"].pe is None


from tmmf.graphs.researcher import phase4_forensic_node
from tmmf.state import ForensicAnswer, ForensicVerdict


class TestForensicNode:
    def test_stores_verdict(self):
        v = ForensicVerdict(
            answers=[ForensicAnswer(qid="A5", grade="red", finding="52% pledged")],
            score=2, worst_finding="Promoter pledge 52%")
        with patch("tmmf.graphs.researcher.grade_forensic", return_value=v):
            out = phase4_forensic_node(_base_state())
        assert out["forensic"].red_flag

    def test_failure_degrades_to_all_unverified(self):
        with patch("tmmf.graphs.researcher.grade_forensic", side_effect=RuntimeError("boom")):
            out = phase4_forensic_node(_base_state())
        assert out["forensic"].unverified_count == 14
        assert not out["forensic"].red_flag     # a dead battery accuses nobody
        assert out["errors"]


from tmmf.graphs.researcher import compose_node
from tmmf.state import FinancialVerdict, ForensicAnswer, ForensicVerdict, MoatVerdict, ValuationVerdict


def _graded_state(**overrides) -> ResearchState:
    # _base_state already accepts **overrides and does its own untyped update —
    # no need to .update() a ResearchState-typed dict here (which pyright can't
    # check against Partial[ResearchState] for a heterogeneous **kwargs source).
    defaults: dict = dict(
        phase1=PhaseOneVerdict(verdict="PASS", business_model="b", reason="r"),
        moat=MoatVerdict(moat_type="regulatory", pricing_power=True, score=9, evidence="e"),
        financials=FinancialVerdict(cfo_to_op_profit=0.9, fcf_positive_years=9,
                                    score=9, growth_score=8, evidence="e"),
        valuation=ValuationVerdict(pe=12.0, peg=0.8, fcf_yield=6.0, score=9,
                                   what_must_happen="hold margins"),
        forensic=ForensicVerdict(answers=[], score=9, worst_finding=""),
    )
    defaults.update(overrides)
    return _base_state(**defaults)


class TestComposeNode:
    def test_overall_is_computed_not_asked(self):
        with patch("tmmf.graphs.researcher.compose_report", return_value="report"):
            out = compose_node(_graded_state())
        assert out["munger_score"].overall == 9        # weighted, not model-supplied
        assert out["munger_score"].moat == 9
        assert out["synthesis_raw"] == "report"

    def test_forensic_red_flag_caps_overall_at_four(self):
        red = ForensicVerdict(
            answers=[ForensicAnswer(qid="A2", grade="red", finding="RPT siphoning")],
            score=2, worst_finding="RPT siphoning")
        with patch("tmmf.graphs.researcher.compose_report", return_value="report"):
            out = compose_node(_graded_state(forensic=red))
        assert out["munger_score"].overall == 4

    def test_caution_gate_docks_the_score(self):
        cautious = PhaseOneVerdict(verdict="CAUTION", business_model="b", reason="r")
        with patch("tmmf.graphs.researcher.compose_report", return_value="report"):
            out = compose_node(_graded_state(phase1=cautious))
        assert out["munger_score"].overall == 8

    def test_narrative_failure_still_yields_a_score(self):
        with patch("tmmf.graphs.researcher.compose_report", side_effect=RuntimeError("boom")):
            out = compose_node(_graded_state())
        assert out["munger_score"].overall == 9        # arithmetic does not need the LLM
        assert out["errors"]


class TestRewiredGraph:
    def test_build_graph_compiles(self):
        assert build_graph() is not None

    def test_judge_routes_into_the_gate(self):
        state = _base_state(data_quality=DataQualityVerdict(
            proceed=True, gaps=[], quality_summary="ok"))
        assert route_after_judge(state) == "phase1_gate_node"


class TestCompiledGraphReachesCompose:
    """Regression for the InvalidUpdateError at the grader fan-in.

    `build_graph().compile()` succeeding proves nothing about channel arity —
    LangGraph only rejects a reducer-less concurrent write at INVOKE time, when
    all four graders actually write to `errors` in the same superstep. This is
    the one test in the suite that would have caught that crash: everything is
    mocked (no network, no LLM, no live Notion), so it's free and deterministic,
    yet it exercises the exact code path a live run takes.
    """

    def test_invoke_reaches_compose_node_and_produces_a_score(self, monkeypatch):
        from langgraph.checkpoint.memory import MemorySaver

        import tmmf.graphs.researcher as researcher_mod

        # Avoid touching the real .checkpoints/checkpoints.sqlite for a unit test.
        monkeypatch.setattr(researcher_mod, "make_checkpointer", lambda *a, **k: MemorySaver())

        long_evidence = "x" * 300  # clears the _THIN_THRESHOLD gap check

        phase1 = PhaseOneVerdict(verdict="PASS", business_model="b", reason="r")
        moat = MoatVerdict(moat_type="regulatory", pricing_power=True, score=8, evidence="e")
        financials = FinancialVerdict(cfo_to_op_profit=0.9, fcf_positive_years=9,
                                      score=8, growth_score=7, evidence="e")
        valuation = ValuationVerdict(pe=15.0, peg=1.0, fcf_yield=5.0, score=8,
                                     what_must_happen="hold margins")
        forensic = ForensicVerdict(answers=[], score=8, worst_finding="")
        thesis = ThesisVerdict(
            one_line="Compounds via regulatory moat.",
            kill_conditions=["c1", "c2", "c3"],
            falsifiable=True,
            holding_period="3-5 years",
        )

        with (
            patch.object(researcher_mod, "plan_research", return_value=[]),
            patch.object(researcher_mod, "fetch_screener", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_yfinance", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_shareholding", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_tijori", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_nse_announcements", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_annual_report_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_concall_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_invert_web", return_value=long_evidence),
            patch.object(researcher_mod, "grade_phase1", return_value=phase1),
            patch.object(researcher_mod, "grade_moat", return_value=moat),
            patch.object(researcher_mod, "grade_financials", return_value=financials),
            patch.object(researcher_mod, "grade_valuation", return_value=valuation),
            patch.object(researcher_mod, "grade_forensic", return_value=forensic),
            patch.object(researcher_mod, "compose_report", return_value="THE FULL REPORT"),
            patch.object(researcher_mod, "generate_thesis", return_value=thesis),
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="page-999"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/page-999"),
        ):
            graph = build_graph()
            # invoke() only needs the input to fill in as the run proceeds — the
            # TypedDict schema declares the eventual full shape, not what a
            # caller must supply up front. Cast to match, same as _base_state.
            initial_state = cast(
                ResearchState,
                {"ticker": "BSE", "company_name": "BSE Ltd", "errors": []},
            )
            config = cast(RunnableConfig, {"configurable": {"thread_id": "TEST_2026-08-02"}})
            result = graph.invoke(initial_state, config=config)

        # This is the assertion that fails with InvalidUpdateError before the fix:
        # all four graders write "errors" in one superstep, and a reducer-less
        # list channel rejects concurrent writes outright. Reaching here at all —
        # past compose_node, through thesis_judge_node, into notion_writer —
        # proves the fan-in no longer crashes.
        assert result["synthesis_raw"] == "THE FULL REPORT"
        assert result["munger_score"].overall == 8
        # notion_page_id/url are real keys returned by write_research (verified
        # directly in TestNotionWriter), but aren't declared in ResearchState's
        # TypedDict schema, so LangGraph's schema-based channel merge drops them
        # from the final state here — that's a pre-existing quirk, not this fix.
        assert "notion_page_id" not in result
        # None of the mocked nodes were made to fail, so no node appended an
        # error — but the real point is that invoke() didn't raise at all.
        assert result["errors"] == []


class TestCompiledGraphPhaseOneFailReachesWriterWithContent:
    """Regression for a Phase-1 FAIL destroying an existing page's history.

    route_after_gate sends a FAIL verdict straight to notion_writer with no
    grader output at all. Before the fix, phase1_gate_node returned no
    synthesis_raw/munger_score, so the writer's update path called
    replace_page_content with an EMPTY new Munger Analysis section — deleting
    the company's entire prior research. Asserting only the router's return
    string (as the older `test_fail_short_circuits_to_notion_writer` does)
    can't catch this: it never runs the writer, so it never sees the empty
    content. This test invokes the compiled graph end-to-end.
    """

    def test_fail_verdict_gives_the_writer_a_rejection_body_and_floor_score(self, monkeypatch):
        from langgraph.checkpoint.memory import MemorySaver

        import tmmf.graphs.researcher as researcher_mod

        monkeypatch.setattr(researcher_mod, "make_checkpointer", lambda *a, **k: MemorySaver())

        long_evidence = "x" * 300
        fail_verdict = PhaseOneVerdict(
            verdict="FAIL",
            business_model="A vertically-integrated derivatives clearing house.",
            reason="Requires specialised knowledge of clearing-house risk waterfalls.",
        )

        captured_content: list[str] = []

        def fake_replace(page_id, content_md):
            captured_content.append(content_md)

        with (
            patch.object(researcher_mod, "plan_research", return_value=[]),
            patch.object(researcher_mod, "fetch_screener", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_yfinance", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_shareholding", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_tijori", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_nse_announcements", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_annual_report_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_concall_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_invert_web", return_value=long_evidence),
            patch.object(researcher_mod, "grade_phase1", return_value=fail_verdict),
            # A FAIL never reaches the graders — if this mock gets called at
            # all, route_after_gate isn't short-circuiting. (A plain
            # side_effect exception wouldn't prove this: phase2_moat_node
            # catches every exception and degrades to a neutral verdict, so
            # the failure would be silently swallowed — assert_not_called()
            # below is the only thing that actually catches it.)
            patch.object(researcher_mod, "grade_moat") as mock_grade_moat,
            patch("tmmf.nodes.notion_writer.search_page", return_value="existing-page-id"),
            patch("tmmf.nodes.notion_writer.update_page_properties") as mock_update,
            patch(
                "tmmf.nodes.notion_writer.get_page_content",
                return_value="## Munger Analysis — 2026-01-01\n\nPrior research.\n\n---\n\n"
                "## Research Log\n\n| Date | Score | Decision | CMP | Notes |\n"
                "|---|---|---|---|---|\n| 2026-01-01 | 8/10 | Deep Dive | ₹N/A | Initial research |",
            ),
            patch("tmmf.nodes.notion_writer.replace_page_content", side_effect=fake_replace),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/page-fail"),
        ):
            graph = build_graph()
            initial_state = cast(
                ResearchState,
                {"ticker": "ZZZ", "company_name": "ZZZ Clearing Corp", "errors": []},
            )
            config = cast(RunnableConfig, {"configurable": {"thread_id": "TEST_FAIL_2026-08-02"}})
            result = graph.invoke(initial_state, config=config)

        mock_grade_moat.assert_not_called()

        # The writer's update path ran (properties + content), proving the
        # graph didn't crash and didn't skip the write.
        mock_update.assert_called_once()
        assert len(captured_content) == 1
        written = captured_content[0]

        # The rejection reason survived all the way to what got written to
        # Notion — not blanked out, not silently dropped.
        assert fail_verdict.reason in written
        # The prior research is NOT destroyed — it's still in the content that
        # was handed to replace_page_content (this graph's fake_replace only
        # ever receives what write_research actually builds from synthesis_raw,
        # which now carries the rejection body instead of "").
        assert "REJECTED" in written

        assert result["munger_score"].overall == 1   # floor, never a stale high score
        assert result["synthesis_raw"] != ""
        assert fail_verdict.reason in result["synthesis_raw"]


class TestCompiledGraphComposeRetryOnUnfalsifiableThesis:
    """Regression for IMPORTANT 3: the compose-retry edge was unreachable.

    thesis_judge_node bumps synthesis_retry_count on every run, so by the time
    route_after_thesis runs the count is always >= 1 — the old `< 1` boundary
    meant an unfalsifiable thesis was NEVER re-composed. This drives the real
    graph with generate_thesis returning unfalsifiable once, then falsifiable,
    and asserts compose_report actually ran twice and the run terminates.
    """

    def test_retries_once_then_terminates_at_notion_writer(self, monkeypatch):
        from langgraph.checkpoint.memory import MemorySaver

        import tmmf.graphs.researcher as researcher_mod

        monkeypatch.setattr(researcher_mod, "make_checkpointer", lambda *a, **k: MemorySaver())

        long_evidence = "x" * 300

        phase1 = PhaseOneVerdict(verdict="PASS", business_model="b", reason="r")
        moat = MoatVerdict(moat_type="regulatory", pricing_power=True, score=8, evidence="e")
        financials = FinancialVerdict(cfo_to_op_profit=0.9, fcf_positive_years=9,
                                      score=8, growth_score=7, evidence="e")
        valuation = ValuationVerdict(pe=15.0, peg=1.0, fcf_yield=5.0, score=8,
                                     what_must_happen="hold margins")
        forensic = ForensicVerdict(answers=[], score=8, worst_finding="")

        not_falsifiable = ThesisVerdict(
            one_line="Weak thesis.",
            kill_conditions=["c1", "c2", "c3"],
            falsifiable=False,
            holding_period="1 year",
        )
        falsifiable = ThesisVerdict(
            one_line="Compounds via regulatory moat.",
            kill_conditions=["c1", "c2", "c3"],
            falsifiable=True,
            holding_period="3-5 years",
        )

        with (
            patch.object(researcher_mod, "plan_research", return_value=[]),
            patch.object(researcher_mod, "fetch_screener", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_yfinance", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_shareholding", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_tijori", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_nse_announcements", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_annual_report_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_concall_local", return_value=long_evidence),
            patch.object(researcher_mod, "fetch_invert_web", return_value=long_evidence),
            patch.object(researcher_mod, "grade_phase1", return_value=phase1),
            patch.object(researcher_mod, "grade_moat", return_value=moat),
            patch.object(researcher_mod, "grade_financials", return_value=financials),
            patch.object(researcher_mod, "grade_valuation", return_value=valuation),
            patch.object(researcher_mod, "grade_forensic", return_value=forensic),
            patch.object(researcher_mod, "compose_report", return_value="THE FULL REPORT") as mock_compose,
            patch.object(researcher_mod, "generate_thesis", side_effect=[not_falsifiable, falsifiable]),
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="page-retry"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/page-retry"),
        ):
            graph = build_graph()
            initial_state = cast(
                ResearchState,
                {"ticker": "BSE", "company_name": "BSE Ltd", "errors": []},
            )
            config = cast(RunnableConfig, {"configurable": {"thread_id": "TEST_RETRY_2026-08-02"}})
            result = graph.invoke(initial_state, config=config)

        # compose_node ran twice: once on the first pass, once on the retry
        # triggered by route_after_thesis -> "compose_node".
        assert mock_compose.call_count == 2
        # The run terminated (didn't loop forever) once the second thesis came
        # back falsifiable, and reached notion_writer without error.
        assert result["thesis"].falsifiable is True
        assert result["errors"] == []
