"""Unit tests for src/tmmf/graphs/auditor.py and src/tmmf/nodes/auditor.py

All external calls (Claude, Notion API, file I/O) are mocked.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from tmmf.graphs.auditor import (
    _merge_readers_node,
    audit_judge_node,
    audit_synthesis_node,
    build_auditor_graph,
    holdings_reader_node,
    macro_reader_node,
    make_audit_thread_id,
    portfolio_journal_writer,
    research_reader_node,
    route_after_audit_judge,
    route_readers,
)
from tmmf.state import AuditState, AuditVerdict

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_state(**overrides) -> dict:
    state: dict = {
        "holdings_raw": "# FUND_SNAPSHOT\n## Equity Holdings\n| BSE | BSE Ltd | ...",
        "research_summary": "# Research Vault Index\n| BSE | 7.8 | ...",
        "macro_context": "",
        "missing_files": [],
        "bias_flags": [],
        "audit_report": "",
        "portfolio_health_score": 0,
        "one_action": "",
        "audit_retry_count": 0,
        "errors": [],
    }
    state.update(overrides)
    return state


_VALID_VERDICT = AuditVerdict(quality="Adequate", score=7, proceed=True, concerns=[])
_WEAK_VERDICT = AuditVerdict(quality="Weak", score=3, proceed=False, concerns=["Thin analysis"])


# ---------------------------------------------------------------------------
# S4.2 — Reader nodes
# ---------------------------------------------------------------------------

class TestReaderNodes:
    def test_route_readers_returns_three_sends(self):
        from langgraph.types import Send
        sends = route_readers(_base_state())
        assert len(sends) == 3
        node_names = {s.node for s in sends}
        assert node_names == {"holdings_reader_node", "research_reader_node", "macro_reader_node"}

    def test_holdings_reader_returns_content(self, tmp_path):
        # read_holdings resolves _FUND_SNAPSHOT at call time — patch the module constant
        f = tmp_path / "FUND_SNAPSHOT.md"
        f.write_text("# FUND SNAPSHOT\nsome holdings")
        with patch("tmmf.nodes.auditor._FUND_SNAPSHOT", f):
            from tmmf.nodes.auditor import read_holdings as _rh
            assert "FUND SNAPSHOT" in _rh()
        # Also test via the graph node using a direct path arg
        from tmmf.nodes.auditor import read_holdings
        assert "FUND SNAPSHOT" in read_holdings(f)
        result = {"holdings_raw": read_holdings(f), "missing_files": []}
        assert "FUND SNAPSHOT" in result["holdings_raw"]
        assert result["missing_files"] == []

    def test_holdings_reader_missing_file(self, tmp_path):
        missing = tmp_path / "nonexistent.md"
        from tmmf.nodes.auditor import read_holdings
        assert read_holdings(missing) == "FILE_MISSING"
        # Via graph node
        with patch("tmmf.nodes.auditor._FUND_SNAPSHOT", missing):
            result = holdings_reader_node({})
        assert result["holdings_raw"] == ""
        assert "FUND_SNAPSHOT.md" in result["missing_files"]

    def test_research_reader_returns_content(self, tmp_path):
        f = tmp_path / "RESEARCH_INDEX.md"
        f.write_text("# Research Index\n11 companies")
        from tmmf.nodes.auditor import read_research_index
        assert "Research Index" in read_research_index(f)
        with patch("tmmf.nodes.auditor._RESEARCH_INDEX", f):
            result = research_reader_node({})
        assert "Research Index" in result["research_summary"]
        assert result["missing_files"] == []

    def test_research_reader_missing_file(self, tmp_path):
        missing = tmp_path / "nonexistent.md"
        from tmmf.nodes.auditor import read_research_index
        assert read_research_index(missing) == "FILE_MISSING"
        with patch("tmmf.nodes.auditor._RESEARCH_INDEX", missing):
            result = research_reader_node({})
        assert result["research_summary"] == ""
        assert "RESEARCH_INDEX.md" in result["missing_files"]

    def test_macro_reader_returns_empty_if_missing(self, tmp_path):
        missing = tmp_path / "nonexistent.md"
        from tmmf.nodes.auditor import read_macro_context
        assert read_macro_context(missing) == ""
        with patch("tmmf.nodes.auditor._MACRO_CONTEXT", missing):
            result = macro_reader_node({})
        assert result["macro_context"] == ""
        assert result["missing_files"] == []

    def test_macro_reader_returns_content_if_present(self, tmp_path):
        f = tmp_path / "MACRO_CONTEXT.md"
        f.write_text("# Macro\nGDP growth 7%")
        from tmmf.nodes.auditor import read_macro_context
        assert "GDP growth 7%" in read_macro_context(f)
        with patch("tmmf.nodes.auditor._MACRO_CONTEXT", f):
            result = macro_reader_node({})
        assert "GDP growth 7%" in result["macro_context"]

    def test_merge_readers_node_is_passthrough(self):
        result = _merge_readers_node(_base_state())
        assert result == {}


# ---------------------------------------------------------------------------
# S4.3 — audit_synthesis_node
# ---------------------------------------------------------------------------

_FULL_REPORT = (
    "## What's Working\nBSE holding up.\n"
    "## Blind Spots\nConcentration risk.\n"
    "## Bias Flags\nRecency bias.\n"
    "## Inversion\nMarket crash.\n"
    "## Quality Spot Check\nBSE: 7.8/10.\n"
    "## One Thing\nTrim BSE to 20%.\n"
    '<json>{"bias_flags": ["Recency bias", "Availability heuristic"], '
    '"one_action": "Trim BSE to 20%", "portfolio_health_score": 7}</json>'
)


class TestAuditSynthesisNode:
    # synthesise_audit is imported into tmmf.graphs.auditor — patch there, not in nodes
    def test_sets_audit_report(self):
        with patch("tmmf.graphs.auditor.synthesise_audit", return_value=(_FULL_REPORT, ["Recency bias"], "Trim BSE")):
            result = audit_synthesis_node(_base_state())
        assert "What's Working" in result["audit_report"]

    def test_sets_bias_flags(self):
        with patch("tmmf.graphs.auditor.synthesise_audit", return_value=(_FULL_REPORT, ["Recency bias", "Availability heuristic"], "Trim BSE")):
            result = audit_synthesis_node(_base_state())
        assert len(result["bias_flags"]) >= 1

    def test_sets_one_action(self):
        with patch("tmmf.graphs.auditor.synthesise_audit", return_value=(_FULL_REPORT, ["Recency bias"], "Trim BSE to 20%")):
            result = audit_synthesis_node(_base_state())
        assert result["one_action"] == "Trim BSE to 20%"

    def test_error_stored_on_exception(self):
        with patch("tmmf.graphs.auditor.synthesise_audit", side_effect=RuntimeError("API error")):
            result = audit_synthesis_node(_base_state())
        assert "audit_synthesis_node" in result["errors"][0]
        assert result["audit_report"] == ""

    def test_missing_required_file_skips_llm(self):
        state = _base_state(missing_files=["FUND_SNAPSHOT.md"])
        with patch("tmmf.graphs.auditor.synthesise_audit") as mock_fn:
            result = audit_synthesis_node(state)
        mock_fn.assert_not_called()
        assert "missing" in result["errors"][0]

    def test_missing_macro_context_does_not_block(self):
        with patch("tmmf.graphs.auditor.synthesise_audit", return_value=("report", [], "action")):
            state = _base_state(missing_files=["MACRO_CONTEXT.md"])
            result = audit_synthesis_node(state)
        assert result["audit_report"] == "report"


# ---------------------------------------------------------------------------
# S4.4 — audit_judge_node / route_after_audit_judge
# ---------------------------------------------------------------------------

class TestAuditJudgeNode:
    def test_returns_audit_verdict(self):
        # judge_audit is imported into tmmf.graphs.auditor — patch there
        with patch("tmmf.graphs.auditor.judge_audit", return_value=_VALID_VERDICT):
            result = audit_judge_node(_base_state(audit_report="full report here"))
        assert result["judge_verdict"] == _VALID_VERDICT
        assert result["portfolio_health_score"] == 7

    def test_no_report_returns_weak_verdict(self):
        result = audit_judge_node(_base_state(audit_report=""))
        assert result["portfolio_health_score"] == 1
        assert not result["judge_verdict"].proceed

    def test_exception_falls_back_to_score_5(self):
        with patch("tmmf.graphs.auditor.judge_audit", side_effect=RuntimeError("err")):
            result = audit_judge_node(_base_state(audit_report="report"))
        assert result["portfolio_health_score"] == 5
        assert result["judge_verdict"].proceed is True
        assert "audit_judge_node" in result["errors"][0]


class TestRouteAfterAuditJudge:
    def test_routes_to_writer_when_score_high(self):
        state = _base_state(judge_verdict=_VALID_VERDICT, audit_retry_count=0)
        assert route_after_audit_judge(state) == "portfolio_journal_writer"

    def test_routes_to_retry_when_score_low_first_time(self):
        state = _base_state(judge_verdict=_WEAK_VERDICT, audit_retry_count=0)
        assert route_after_audit_judge(state) == "audit_synthesis_node"

    def test_routes_to_writer_after_one_retry(self):
        state = _base_state(judge_verdict=_WEAK_VERDICT, audit_retry_count=1)
        assert route_after_audit_judge(state) == "portfolio_journal_writer"

    def test_routes_to_writer_when_no_verdict(self):
        state = _base_state(audit_retry_count=0)
        assert route_after_audit_judge(state) == "portfolio_journal_writer"


# ---------------------------------------------------------------------------
# portfolio_journal_writer
# ---------------------------------------------------------------------------

class TestPortfolioJournalWriter:
    def test_creates_page_when_not_found(self):
        state = _base_state(
            audit_report="full report",
            judge_verdict=_VALID_VERDICT,
            portfolio_health_score=7,
            one_action="Trim BSE to 20%",
            bias_flags=["Recency bias", "Availability heuristic"],
        )
        with (
            patch("tmmf.graphs.auditor._find_journal_entry", return_value=None),
            patch("tmmf.graphs.auditor.create_page", return_value="new-audit-page-id"),
            patch("tmmf.graphs.auditor.get_page_url", return_value="https://notion.so/audit"),
        ):
            result = portfolio_journal_writer(state)

        assert result["notion_page_id"] == "new-audit-page-id"
        assert result["notion_page_url"] == "https://notion.so/audit"

    def test_updates_page_when_already_exists(self):
        state = _base_state(
            audit_report="full report",
            judge_verdict=_VALID_VERDICT,
            portfolio_health_score=7,
            one_action="action",
            bias_flags=["bias1"],
        )
        with (
            patch("tmmf.graphs.auditor._find_journal_entry", return_value="existing-audit-id"),
            patch("tmmf.graphs.auditor.update_page_properties") as mock_update,
            patch("tmmf.graphs.auditor.replace_page_content") as mock_replace,
            patch("tmmf.graphs.auditor.get_page_url", return_value="https://notion.so/x"),
        ):
            result = portfolio_journal_writer(state)

        mock_update.assert_called_once()
        mock_replace.assert_called_once()
        assert result["notion_page_id"] == "existing-audit-id"

    def test_handles_notion_api_failure(self):
        from tmmf.tools.notion import NotionAPIError
        state = _base_state(audit_report="report")
        with (
            patch("tmmf.graphs.auditor._find_journal_entry", side_effect=NotionAPIError("err")),
        ):
            result = portfolio_journal_writer(state)

        assert "portfolio_journal_writer" in result["errors"][0]


# ---------------------------------------------------------------------------
# Build graph + thread ID
# ---------------------------------------------------------------------------

class TestBuildAuditorGraph:
    def test_build_auditor_graph_compiles_without_error(self):
        graph = build_auditor_graph()
        assert graph is not None

    def test_build_auditor_graph_interactive_compiles_without_error(self):
        graph = build_auditor_graph(interrupt_before_writer=True)
        assert graph is not None

    def test_make_audit_thread_id_format(self):
        import datetime
        thread_id = make_audit_thread_id()
        assert thread_id.startswith("audit_")
        date_part = thread_id[len("audit_"):]
        datetime.date.fromisoformat(date_part)


# ---------------------------------------------------------------------------
# run_audit.py — script-level smoke test
# ---------------------------------------------------------------------------

class TestRunAuditScript:
    def test_exits_with_error_if_fund_snapshot_missing(self, tmp_path, monkeypatch):
        """Script should exit with non-zero code when FUND_SNAPSHOT.md is missing."""
        script = Path(__file__).parents[2] / "scripts" / "run_audit.py"
        env = {"PATH": "/usr/bin:/bin", "PYTHONPATH": str(Path(__file__).parents[2] / "src")}
        result = subprocess.run(
            [sys.executable, str(script), "--dry-run", f"--vault-dir={tmp_path}"],
            capture_output=True,
            text=True,
            timeout=30,
            env=env,
        )
        assert result.returncode != 0
        assert "FUND_SNAPSHOT" in result.stderr or "FUND_SNAPSHOT" in result.stdout
