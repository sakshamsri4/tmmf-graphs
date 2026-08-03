"""Unit tests for src/tmmf/nodes/auditor.py — synthesise_audit and judge_audit.

The free-LLM seam (``tmmf.core.llm.complete``) is mocked; it returns a plain
string, so mocks return the reply text directly (no response object).
"""
from __future__ import annotations

import json
from unittest.mock import patch

import pytest

from tmmf.nodes.auditor import judge_audit, synthesise_audit
from tmmf.state import AuditVerdict


_VALID_AUDIT_JSON = json.dumps({
    "bias_flags": ["Recency bias", "Availability heuristic", "Lollapalooza"],
    "one_action": "Trim BSE to 20% of portfolio within 30 days.",
    "portfolio_health_score": 7,
})

_VALID_VERDICT_JSON = json.dumps({
    "quality": "Adequate",
    "score": 7,
    "proceed": True,
    "concerns": [],
})

_AUDIT_REPORT = (
    "## What's Working\nBSE is holding up well.\n"
    "## Blind Spots\nConcentration risk in financial sector.\n"
    "## Bias Flags\nRecency bias evident.\n"
    "## Inversion\nMarket liquidity crisis scenario.\n"
    "## Quality Spot Check\nBSE: 7.8/10.\n"
    "## One Thing\nTrim BSE to 20%.\n"
    f"<json>{_VALID_AUDIT_JSON}</json>"
)


# ---------------------------------------------------------------------------
# synthesise_audit
# ---------------------------------------------------------------------------

class TestSynthesiseAudit:
    def test_returns_report_bias_flags_action(self):
        with patch("tmmf.nodes.auditor.llm.complete", return_value=_AUDIT_REPORT):
            report, flags, action = synthesise_audit("holdings", "research", "macro")

        assert isinstance(report, str)
        assert len(flags) >= 2
        assert "Trim BSE" in action

    def test_passes_holdings_to_prompt(self):
        captured: list[str] = []

        def fake_complete(prompt, **kwargs):
            captured.append(prompt)
            return _AUDIT_REPORT

        with patch("tmmf.nodes.auditor.llm.complete", side_effect=fake_complete):
            synthesise_audit("BSE 7.8 holdings data", "research", "")

        assert "BSE 7.8 holdings data" in captured[0]

    def test_includes_macro_when_provided(self):
        captured: list[str] = []

        def fake_complete(prompt, **kwargs):
            captured.append(prompt)
            return _AUDIT_REPORT

        with patch("tmmf.nodes.auditor.llm.complete", side_effect=fake_complete):
            synthesise_audit("holdings", "research", "GDP growth 7%")

        assert "GDP growth 7%" in captured[0]

    def test_no_macro_section_when_empty(self):
        captured: list[str] = []

        def fake_complete(prompt, **kwargs):
            captured.append(prompt)
            return _AUDIT_REPORT

        with patch("tmmf.nodes.auditor.llm.complete", side_effect=fake_complete):
            synthesise_audit("holdings", "research", "")

        assert "Macro Context" not in captured[0]

    def test_raises_on_missing_json(self):
        with patch("tmmf.nodes.auditor.llm.complete", return_value="No JSON here"):
            with pytest.raises(ValueError, match="no JSON"):
                synthesise_audit("h", "r", "")


# ---------------------------------------------------------------------------
# judge_audit
# ---------------------------------------------------------------------------

class TestJudgeAudit:
    def test_returns_audit_verdict(self):
        response_text = f"Review done.\n<json>{_VALID_VERDICT_JSON}</json>"
        with patch("tmmf.nodes.auditor.llm.complete", return_value=response_text):
            verdict = judge_audit("full report here")

        assert isinstance(verdict, AuditVerdict)
        assert verdict.score == 7
        assert verdict.proceed is True
        assert verdict.quality == "Adequate"

    def test_passes_report_to_prompt(self):
        captured: list[str] = []

        def fake_complete(prompt, **kwargs):
            captured.append(prompt)
            return f"<json>{_VALID_VERDICT_JSON}</json>"

        with patch("tmmf.nodes.auditor.llm.complete", side_effect=fake_complete):
            judge_audit("my specific report text")

        assert "my specific report text" in captured[0]

    def test_weak_verdict_has_concerns(self):
        weak_json = json.dumps({
            "quality": "Weak",
            "score": 3,
            "proceed": False,
            "concerns": ["Insufficient bias evidence", "Kill scenarios too generic"],
        })
        with patch("tmmf.nodes.auditor.llm.complete", return_value=f"<json>{weak_json}</json>"):
            verdict = judge_audit("thin report")

        assert verdict.proceed is False
        assert len(verdict.concerns) == 2

    def test_raises_on_invalid_score(self):
        bad_json = json.dumps({"quality": "Adequate", "score": 15, "proceed": True, "concerns": []})
        with patch("tmmf.nodes.auditor.llm.complete", return_value=f"<json>{bad_json}</json>"):
            with pytest.raises(Exception):
                judge_audit("report")

    def test_raises_on_missing_json(self):
        with patch("tmmf.nodes.auditor.llm.complete", return_value="No JSON block"):
            with pytest.raises(ValueError, match="no JSON"):
                judge_audit("report")
