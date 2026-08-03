"""Unit tests for src/tmmf/nodes/notion_writer.py

All Notion API calls are mocked — no live network traffic.
"""
from __future__ import annotations

import datetime
from typing import cast
from unittest.mock import MagicMock, call, patch

import pytest
import requests

from tmmf.nodes.notion_writer import (
    _build_properties,
    _conviction,
    _decision,
    write_research,
)
from tmmf.state import MungerScore, ResearchState, ThesisVerdict

# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

_SCORE = MungerScore(overall=7, moat=8, financial_quality=7, management=6, valuation=7, growth=6)
_THESIS = ThesisVerdict(
    one_line="BLS will compound at 20% via government outsourcing moat.",
    kill_conditions=[
        "ROCE drops below 15% for two consecutive quarters",
        "Government contract concentration exceeds 70%",
        "Promoter pledging exceeds 20%",
    ],
    falsifiable=True,
    holding_period="3–5 years",
)

_BASE_STATE: dict = {
    "ticker": "BLS",
    "company_name": "BLS International",
    "synthesis_raw": "## Phase 1\nCircle of competence: PASS\n\n## Phase 2\nMoat: Switching Cost + Regulatory",
    "munger_score": _SCORE,
    "thesis": _THESIS,
    "errors": [],
}


def _state(**overrides) -> ResearchState:
    # TypedDict schema declares the eventual full shape, not what a caller
    # must supply up front — cast to match, same pattern as
    # test_graph_researcher.py's _base_state.
    s = dict(_BASE_STATE)
    s.update(overrides)
    return cast(ResearchState, s)


# ---------------------------------------------------------------------------
# _decision / _conviction helpers
# ---------------------------------------------------------------------------

class TestDecisionConviction:
    def test_decision_deep_dive_at_7(self):
        assert _decision(7) == "Deep Dive"

    def test_decision_deep_dive_at_10(self):
        assert _decision(10) == "Deep Dive"

    def test_decision_watchlist_at_5(self):
        assert _decision(5) == "Watchlist"

    def test_decision_watchlist_at_6(self):
        assert _decision(6) == "Watchlist"

    def test_decision_avoid_at_4(self):
        assert _decision(4) == "Avoid"

    def test_decision_avoid_at_1(self):
        assert _decision(1) == "Avoid"

    def test_conviction_high_at_8(self):
        assert _conviction(8) == "High"

    def test_conviction_medium_at_7(self):
        assert _conviction(7) == "Medium"

    def test_conviction_medium_at_6(self):
        assert _conviction(6) == "Medium"

    def test_conviction_low_at_5(self):
        assert _conviction(5) == "Low"


# ---------------------------------------------------------------------------
# _build_properties
# ---------------------------------------------------------------------------

class TestBuildProperties:
    def test_has_name_and_ticker(self):
        props = _build_properties("BLS", "BLS International", _SCORE, _THESIS, "2026-05-16", True)
        assert props["Name"]["title"][0]["text"]["content"] == "BLS International"
        assert props["Ticker"]["rich_text"][0]["text"]["content"] == "BLS"

    def test_has_munger_score(self):
        props = _build_properties("BLS", "BLS International", _SCORE, _THESIS, "2026-05-16", True)
        assert props["Munger Score"]["number"] == 7

    def test_no_score_no_munger_score_key(self):
        props = _build_properties("BLS", "BLS International", None, None, "2026-05-16", True)
        assert "Munger Score" not in props

    def test_has_one_line_thesis(self):
        props = _build_properties("BLS", "BLS International", _SCORE, _THESIS, "2026-05-16", True)
        assert "BLS will compound" in props["One Line Thesis"]["rich_text"][0]["text"]["content"]

    def test_has_kill_switch(self):
        props = _build_properties("BLS", "BLS International", _SCORE, _THESIS, "2026-05-16", True)
        kill = props["Kill Switch"]["rich_text"][0]["text"]["content"]
        assert "ROCE" in kill


# ---------------------------------------------------------------------------
# write_research — create path
# ---------------------------------------------------------------------------

class TestWriteResearchCreate:
    def test_creates_page_when_not_found(self):
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None) as mock_search,
            patch("tmmf.nodes.notion_writer.create_page", return_value="new-page-id") as mock_create,
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/xxx"),
        ):
            result = write_research(_state())

        from tmmf.tools.notion import MUNGER_DB_ID
        mock_search.assert_called_once_with("BLS", MUNGER_DB_ID, company_name="BLS International")
        mock_create.assert_called_once()
        assert result["notion_page_id"] == "new-page-id"

    def test_returns_page_url(self):
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="new-page-id"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/xxx"),
        ):
            result = write_research(_state())

        assert result["notion_page_url"] == "https://notion.so/xxx"

    def test_create_content_has_two_sections(self):
        captured_content: list[str] = []

        def fake_create(db_id, properties, content_md):
            captured_content.append(content_md)
            return "pid"

        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", side_effect=fake_create),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            write_research(_state())

        content = captured_content[0]
        assert "## Munger Analysis" in content
        assert "## Research Log" in content

    def test_create_content_includes_synthesis(self):
        captured: list[str] = []

        def fake_create(db_id, properties, content_md):
            captured.append(content_md)
            return "pid"

        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", side_effect=fake_create),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            write_research(_state())

        assert "Circle of competence: PASS" in captured[0]

# ---------------------------------------------------------------------------
# write_research — update path
# ---------------------------------------------------------------------------

class TestWriteResearchUpdate:
    def test_updates_page_when_found(self):
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value="existing-page-id"),
            patch("tmmf.nodes.notion_writer.update_page_properties") as mock_update,
            patch("tmmf.nodes.notion_writer.get_page_content", return_value="## Munger Analysis\nold\n---\n## Research Log\n| Date | Score | Decision | CMP | Notes |\n|------|-------|----------|-----|-------|"),
            patch("tmmf.nodes.notion_writer.replace_page_content") as mock_replace,
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/xxx"),
        ):
            result = write_research(_state())

        mock_update.assert_called_once()
        mock_replace.assert_called_once()
        assert result["notion_page_id"] == "existing-page-id"

    def test_update_appends_log_row(self):
        captured_content: list[str] = []

        def fake_replace(page_id, content_md):
            captured_content.append(content_md)

        existing = (
            "## Munger Analysis\nold\n---\n"
            "## Research Log\n| Date | Score | Decision | CMP | Notes |\n|---|---|---|---|---|\n"
            "| 2026-03-01 | 6/10 | Watchlist | ₹N/A | Initial research |"
        )
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value="pid"),
            patch("tmmf.nodes.notion_writer.update_page_properties"),
            patch("tmmf.nodes.notion_writer.get_page_content", return_value=existing),
            patch("tmmf.nodes.notion_writer.replace_page_content", side_effect=fake_replace),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            write_research(_state())

        content = captured_content[0]
        today = datetime.date.today().isoformat()
        assert today in content
        assert "Re-researched" in content
        # Old row still present
        assert "2026-03-01" in content

    def test_empty_synthesis_raw_never_replaces_content(self):
        """A Phase-1 FAIL (or any node with nothing to say) must not blank out
        an existing page's Munger Analysis + Research Log history."""
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value="existing-page-id"),
            patch("tmmf.nodes.notion_writer.update_page_properties") as mock_update,
            patch("tmmf.nodes.notion_writer.get_page_content") as mock_get_content,
            patch("tmmf.nodes.notion_writer.replace_page_content") as mock_replace,
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/xxx"),
        ):
            result = write_research(_state(synthesis_raw=""))

        mock_update.assert_called_once()   # properties still refresh
        mock_get_content.assert_not_called()
        mock_replace.assert_not_called()   # but content is never touched
        assert result["notion_page_id"] == "existing-page-id"


# ---------------------------------------------------------------------------
# write_research — error handling
# ---------------------------------------------------------------------------

class TestWriteResearchErrors:
    def test_handles_notion_api_failure_on_search(self):
        from tmmf.tools.notion import NotionAPIError

        with patch("tmmf.nodes.notion_writer.search_page", side_effect=NotionAPIError("503")):
            result = write_research(_state())

        assert "notion_writer" in result["errors"][0]
        assert "notion_page_id" not in result

    def test_handles_notion_api_failure_on_create(self):
        from tmmf.tools.notion import NotionAPIError

        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", side_effect=NotionAPIError("timeout")),
        ):
            result = write_research(_state())

        assert len(result["errors"]) == 1

    def test_returns_only_its_own_new_error(self):
        # errors is Annotated[list[str], operator.add] — a node must return only
        # its own new errors; LangGraph's reducer appends them to prior state.
        # Re-returning the accumulated list here would double-count under the
        # reducer, exactly the bug the phase nodes were already fixed for.
        from tmmf.tools.notion import NotionAPIError

        state = _state(errors=["prior error"])
        with patch("tmmf.nodes.notion_writer.search_page", side_effect=NotionAPIError("err")):
            result = write_research(state)

        assert result["errors"] == ["notion_writer: err"]

    def test_works_without_score_or_thesis(self):
        with (
            patch("tmmf.nodes.notion_writer.search_page", return_value=None),
            patch("tmmf.nodes.notion_writer.create_page", return_value="pid"),
            patch("tmmf.nodes.notion_writer.get_page_url", return_value="https://notion.so/x"),
        ):
            result = write_research(_state(munger_score=None, thesis=None))

        assert result["notion_page_id"] == "pid"


# --- valuation properties must come from code, never from the model's prose --
# 2026-08-01: a BSE research run refreshed score/thesis but left PEG/FCF/CMP at
# their June values, because _build_properties never wrote them. sync-notion.py
# -> RESEARCH_INDEX.md -> the auditor's SS7 buy gate all read those numbers.

class TestValuationProperties:
    @staticmethod
    def _fundamentals(tmp_path, ticker="BSE"):
        import json
        (tmp_path / f"{ticker}.json").write_text(json.dumps({
            "screener": {
                "ratios": {"roce_pct": 58.0, "current_price": 3664.0, "market_cap": 149234.0},
                "pl_10y": [{"eps": 20.0}, {"eps": 24.0}, {"eps": 28.8}, {"eps": 34.56}],
            },
            "yfinance": {
                "fundamentals": {"pe": 30.0, "market_cap": 1492340000000.0},
                "statements": {"cashflow": [{"free_cf": 25890000000.0}]},
            },
        }))
        return tmp_path

    def test_writes_roce_peg_cmp_and_fcf_yield(self, tmp_path):
        from tmmf.nodes import notion_writer as w

        props = w._build_valuation_properties("BSE", cache_dir=self._fundamentals(tmp_path))

        assert props["ROCE"]["number"] == 58.0
        assert props["CMP"]["number"] == 3664.0
        assert round(props["PEG"]["number"], 1) == 1.5          # PE 30 / 20% CAGR
        assert round(props["FCF Yield"]["number"], 1) == 1.7    # 2589cr / 149234cr

    def test_omits_peg_when_growth_is_unsustainable(self, tmp_path):
        """A 0.49 PEG on 124% growth must never reach the buy gate."""
        import json
        from tmmf.nodes import notion_writer as w

        d = self._fundamentals(tmp_path)
        blob = json.loads((d / "BSE.json").read_text())
        blob["screener"]["pl_10y"] = [{"eps": 5.43}, {"eps": 19.17}, {"eps": 32.65}, {"eps": 61.31}]
        (d / "BSE.json").write_text(json.dumps(blob))

        props = w._build_valuation_properties("BSE", cache_dir=d)

        assert "PEG" not in props
        assert props["ROCE"]["number"] == 58.0   # the rest still written

    def test_returns_empty_when_no_cache_file(self, tmp_path):
        """No fundamentals cached is not an error — just nothing to write."""
        from tmmf.nodes import notion_writer as w

        assert w._build_valuation_properties("NOSUCH", cache_dir=tmp_path) == {}
