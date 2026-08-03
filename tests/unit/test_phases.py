from typing import Literal, Optional

import pytest
from pydantic import ValidationError

from tmmf.nodes import phases
from tmmf.state import (
    ForensicAnswer, ForensicVerdict, FinancialVerdict, MoatVerdict,
    MungerScore, ValuationVerdict,
)


def _forensic(grades: Optional[dict[str, Literal["red", "amber", "green", "unverified"]]] = None) -> ForensicVerdict:
    if grades is None:
        grades = {}
    answers = [
        ForensicAnswer(qid=q, grade=grades.get(q, "unverified"), finding="")
        for q in phases.QIDS
    ]
    return ForensicVerdict(answers=answers, score=6, worst_finding="")


class TestQids:
    def test_battery_has_fourteen_questions(self):
        assert len(phases.QIDS) == 14
        assert phases.QIDS[0] == "A1" and phases.QIDS[-1] == "C3"


class TestWeightedOverall:
    def test_weights_sum_to_one(self):
        # test_all_tens_is_ten / test_all_ones_is_one below pass under clamping
        # for ANY weights summing to >= 1.0 — this is the assertion that
        # actually pins the weight table down.
        assert sum(phases._WEIGHTS.values()) == pytest.approx(1.0)

    def test_exact_mid_range_case(self):
        # .33*9 + .27*5 + .20*5 + .20*5 = 6.32 -> round-half-up -> 6
        assert phases.weighted_overall(9, 5, 5, 5) == 6

    def test_all_tens_is_ten(self):
        assert phases.weighted_overall(10, 10, 10, 10) == 10

    def test_all_ones_is_one(self):
        assert phases.weighted_overall(1, 1, 1, 1) == 1

    def test_moat_carries_the_most_weight(self):
        high_moat = phases.weighted_overall(10, 4, 4, 4)
        high_valuation = phases.weighted_overall(4, 4, 4, 10)
        assert high_moat > high_valuation

    def test_caution_gate_docks_one_point(self):
        assert phases.weighted_overall(8, 8, 8, 8, caution=True) == 7

    def test_never_returns_below_one(self):
        assert phases.weighted_overall(1, 1, 1, 1, caution=True) == 1


class TestApplyVeto:
    def test_red_flag_caps_overall_at_four(self):
        score = MungerScore(overall=9, moat=9, financial_quality=9,
                            management=9, valuation=8, growth=8)
        out = phases.apply_veto(score, _forensic({"A2": "red"}))
        assert out.overall == 4

    def test_clean_battery_leaves_score_alone(self):
        score = MungerScore(overall=8, moat=8, financial_quality=8,
                            management=8, valuation=8, growth=7)
        out = phases.apply_veto(score, _forensic({q: "green" for q in phases.QIDS}))
        assert out.overall == 8

    def test_unverified_is_not_treated_as_green(self):
        clean = _forensic({q: "green" for q in phases.QIDS})
        blind = _forensic({})          # all 14 unverified
        assert clean.unverified_count == 0
        assert blind.unverified_count == 14
        assert not blind.red_flag      # ⚪ lowers confidence, it does not veto


class TestForensicVerdict:
    def test_missing_answers_are_backfilled_as_unverified(self):
        v = ForensicVerdict(
            answers=[ForensicAnswer(qid="A1", grade="green", finding="in line")],
            score=6, worst_finding="",
        )
        assert len(v.answers) == 14
        assert v.unverified_count == 13

    def test_unknown_qid_is_rejected(self):
        with pytest.raises(ValidationError):
            # Intentionally passes out-of-band qid "Z9" to verify pydantic rejects it at runtime
            ForensicAnswer(qid="Z9", grade="green", finding="")  # pyright: ignore[reportArgumentType]


class TestScoreValidation:
    def test_moat_score_must_be_1_to_10(self):
        with pytest.raises(ValidationError):
            MoatVerdict(moat_type="brand", pricing_power=True, score=0, evidence="")
        with pytest.raises(ValidationError):
            MoatVerdict(moat_type="brand", pricing_power=True, score=11, evidence="")
        # Happy path
        m = MoatVerdict(moat_type="brand", pricing_power=True, score=8, evidence="test")
        assert m.score == 8

    def test_financial_score_must_be_1_to_10(self):
        with pytest.raises(ValidationError):
            FinancialVerdict(cfo_to_op_profit=0.8, fcf_positive_years=5, score=0, growth_score=5, evidence="")
        with pytest.raises(ValidationError):
            FinancialVerdict(cfo_to_op_profit=0.8, fcf_positive_years=5, score=5, growth_score=11, evidence="")
        # Happy path
        f = FinancialVerdict(cfo_to_op_profit=0.8, fcf_positive_years=5, score=7, growth_score=6, evidence="test")
        assert f.score == 7 and f.growth_score == 6

    def test_valuation_score_must_be_1_to_10(self):
        with pytest.raises(ValidationError):
            ValuationVerdict(pe=15.0, peg=1.5, fcf_yield=0.05, score=0, what_must_happen="")
        with pytest.raises(ValidationError):
            ValuationVerdict(pe=15.0, peg=1.5, fcf_yield=0.05, score=11, what_must_happen="")
        # Happy path
        v = ValuationVerdict(pe=15.0, peg=1.5, fcf_yield=0.05, score=7, what_must_happen="growth")
        assert v.score == 7

    def test_forensic_score_must_be_1_to_10(self):
        with pytest.raises(ValidationError):
            ForensicVerdict(answers=[], score=0, worst_finding="")
        with pytest.raises(ValidationError):
            ForensicVerdict(answers=[], score=11, worst_finding="")
        # Happy path
        fv = ForensicVerdict(answers=[], score=8, worst_finding="")
        assert fv.score == 8


from unittest.mock import patch

from tmmf.state import PhaseOneVerdict


class TestGradePhaseOne:
    def test_parses_pass_verdict(self):
        payload = ('<json>{"verdict":"PASS","business_model":"Sells visa outsourcing to govts",'
                   '"reason":"Simple fee-per-application model"}</json>')
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_phase1("BLS", "BLS International", {"screener": "x" * 300})
        assert v.verdict == "PASS"
        assert "visa" in v.business_model

    def test_only_business_evidence_reaches_the_prompt(self):
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return '<json>{"verdict":"PASS","business_model":"b","reason":"r"}</json>'

        evidence = {"screener": "SCREENER_TEXT", "tijori": "TIJORI_TEXT",
                    "invert_web": "WEB_TEXT", "concall": "CONCALL_TEXT"}
        with patch("tmmf.nodes.phases.llm.complete", side_effect=fake_complete):
            phases.grade_phase1("BLS", "BLS International", evidence)
        assert "TIJORI_TEXT" in captured["prompt"]
        assert "WEB_TEXT" not in captured["prompt"]     # governance is Phase 4's job


class TestGraders:
    def test_moat_grader_parses_verdict(self):
        payload = ('<json>{"moat_type":"regulatory","pricing_power":true,"score":8,'
                   '"evidence":"Govt concession, ROCE median 22%"}</json>')
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_moat("BLS", "BLS International", {"screener": "s"})
        assert v.moat_type == "regulatory"
        assert v.score == 8

    def test_financials_grader_parses_cash_conversion(self):
        payload = ('<json>{"cfo_to_op_profit":0.94,"fcf_positive_years":9,"score":7,'
                   '"growth_score":6,"evidence":"CFO tracks profit"}</json>')
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_financials("BLS", "BLS International", {"screener": "s"})
        assert v.cfo_to_op_profit == 0.94
        assert v.fcf_positive_years == 9

    def test_valuation_grader_allows_missing_multiples(self):
        payload = ('<json>{"pe":61.0,"peg":null,"fcf_yield":1.2,"score":3,'
                   '"what_must_happen":"25% EPS CAGR for five years"}</json>')
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_valuation("BLS", "BLS International", {"yfinance": "y"})
        assert v.peg is None
        assert v.score == 3

    def test_valuation_sees_price_evidence_not_the_annual_report(self):
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return ('<json>{"pe":10.0,"peg":1.0,"fcf_yield":5.0,"score":7,'
                    '"what_must_happen":"hold margins"}</json>')

        evidence = {"yfinance": "YF_TEXT", "annual_report": "AR_TEXT"}
        with patch("tmmf.nodes.phases.llm.complete", side_effect=fake_complete):
            phases.grade_valuation("BLS", "BLS International", evidence)
        assert "YF_TEXT" in captured["prompt"]
        assert "AR_TEXT" not in captured["prompt"]


class TestGradeForensic:
    def test_red_answer_sets_red_flag(self):
        payload = ('<json>{"answers":[{"qid":"A2","grade":"red",'
                   '"finding":"Rising RPT flows to promoter entity"}],'
                   '"score":2,"worst_finding":"RPT siphoning"}</json>')
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_forensic("BLS", "BLS International", {"invert_web": "w"})
        assert v.red_flag
        assert v.unverified_count == 13      # the 13 unanswered backfill as ⚪

    def test_forensic_sees_web_and_annual_report(self):
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return '<json>{"answers":[],"score":5,"worst_finding":""}</json>'

        evidence = {"invert_web": "WEB_TEXT", "annual_report": "AR_TEXT",
                    "shareholding": "SH_TEXT", "yfinance": "YF_TEXT"}
        with patch("tmmf.nodes.phases.llm.complete", side_effect=fake_complete):
            phases.grade_forensic("BLS", "BLS International", evidence)
        for expected in ("WEB_TEXT", "AR_TEXT", "SH_TEXT"):
            assert expected in captured["prompt"]
        assert "YF_TEXT" not in captured["prompt"]

    def test_empty_battery_is_all_unverified_not_all_clean(self):
        payload = '<json>{"answers":[],"score":5,"worst_finding":""}</json>'
        with patch("tmmf.nodes.phases.llm.complete", return_value=payload):
            v = phases.grade_forensic("BLS", "BLS International", {})
        assert v.unverified_count == 14
        assert not v.red_flag


from typing import TypedDict

from tmmf.state import FinancialVerdict, MoatVerdict, PhaseOneVerdict, ValuationVerdict


class _Verdicts(TypedDict):
    phase1: PhaseOneVerdict
    moat: MoatVerdict
    financials: FinancialVerdict
    valuation: ValuationVerdict
    forensic: ForensicVerdict


def _verdicts() -> _Verdicts:
    return _Verdicts(
        phase1=PhaseOneVerdict(verdict="PASS", business_model="b", reason="r"),
        moat=MoatVerdict(moat_type="regulatory", pricing_power=True, score=8, evidence="e"),
        financials=FinancialVerdict(cfo_to_op_profit=0.94, fcf_positive_years=9,
                                    score=7, growth_score=6, evidence="e"),
        valuation=ValuationVerdict(pe=61.0, peg=2.8, fcf_yield=1.2, score=3,
                                   what_must_happen="25% CAGR"),
        forensic=_forensic({q: "green" for q in phases.QIDS}),
    )


class TestComposeReport:
    def test_report_carries_every_phase_verdict(self):
        with patch("tmmf.nodes.phases.llm.complete", return_value="THE REPORT"):
            out = phases.compose_report("BLS", "BLS International", **_verdicts())
        assert out == "THE REPORT"

    def test_prompt_contains_each_sub_score(self):
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return "report"

        with patch("tmmf.nodes.phases.llm.complete", side_effect=fake_complete):
            phases.compose_report("BLS", "BLS International", **_verdicts())
        assert "regulatory" in captured["prompt"]
        assert "0.94" in captured["prompt"]
        assert "25% CAGR" in captured["prompt"]
