from __future__ import annotations

import json
from pathlib import Path
from typing import Union
from unittest.mock import patch

import pytest
from pydantic import ValidationError

from tmmf.nodes.researcher import (
    _apply_forensic_veto,
    _identity,
    extract_ar_sections,
    extract_concall_sections,
    fetch_annual_report_local,
    fetch_concall_local,
    fetch_invert_web,
    fetch_nse_announcements,
    fetch_screener,
    fetch_shareholding,
    fetch_tijori,
    fetch_yfinance,
    generate_thesis,
    synthesise,
)
from tmmf.state import MungerScore, ThesisVerdict
from tmmf.tools.nse_client import NSEFetchError
from tmmf.tools.screener_client import ScreenerError
from tmmf.tools.ticker_resolver import Identity, TickerResolveError
from tmmf.tools.yfinance_client import YFinanceError

_FIXTURE_DIR = Path(__file__).parents[2] / "tests" / "fixtures"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _reply(text: str) -> str:
    """The raw LLM reply text — what the ``llm.complete`` seam returns."""
    return text


def _json_block(data: Union[dict, list]) -> str:
    return f"<json>{json.dumps(data)}</json>"


_VALID_SCORE = {
    "overall": 7,
    "moat": 8,
    "financial_quality": 7,
    "management": 6,
    "valuation": 7,
    "growth": 6,
}

_VALID_THESIS = {
    "one_line": "DIXON will compound at 20% via contract manufacturing moat.",
    "kill_conditions": [
        "ROCE drops below 15% for two consecutive quarters",
        "Promoter pledging exceeds 20%",
        "A single customer exceeds 40% of revenue",
    ],
    "falsifiable": True,
    "holding_period": "3–5 years",
}


# ---------------------------------------------------------------------------
# fetch_screener tests
# ---------------------------------------------------------------------------

_IDENT = ("NAM-INDIA", "NAM-INDIA.NS")


class TestIdentity:
    def test_identity_resolves(self):
        ident = Identity(nse="NAM-INDIA", bse="540767", isin="INE298J01013", name="N")
        with patch("tmmf.nodes.researcher.resolve_ticker", return_value=ident):
            nse, yf = _identity("NAM-INDIA")
        assert nse == "NAM-INDIA"
        assert yf == "NAM-INDIA.NS"

    def test_identity_falls_back_on_resolve_error(self):
        with patch("tmmf.nodes.researcher.resolve_ticker", side_effect=TickerResolveError("x")):
            nse, yf = _identity("FOO")
        assert nse == "FOO"
        assert yf == "FOO.NS"


class TestFetchScreener:
    def test_combines_screener_and_yfinance(self):
        """fetch_screener merges Screener page + yfinance statements."""
        with (
            patch("tmmf.nodes.researcher._identity", return_value=_IDENT),
            patch(
                "tmmf.nodes.researcher.fetch_screener_page",
                return_value={"ratios": {"roce_pct": 43.8}, "pl_10y": [{"year": "2025"}]},
            ),
            patch("tmmf.nodes.researcher.get_statements", return_value={"pl": [{"year": 2025}]}),
        ):
            result = fetch_screener("NAM-INDIA")
        assert "Screener" in result
        assert "roce_pct" in result
        assert "yfinance statements" in result

    def test_screener_unavailable_degrades_gracefully(self):
        """A Screener failure does not raise — it degrades to an 'unavailable' note."""
        with (
            patch("tmmf.nodes.researcher._identity", return_value=("X", "X.NS")),
            patch("tmmf.nodes.researcher.fetch_screener_page", side_effect=ScreenerError("404")),
            patch("tmmf.nodes.researcher.get_statements", return_value={"pl": []}),
        ):
            result = fetch_screener("X")
        assert "Screener — unavailable" in result


class TestFetchYfinance:
    def test_returns_fundamentals_and_forward(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=_IDENT),
            patch("tmmf.nodes.researcher.get_fundamentals", return_value={"cmp": 1089, "pe": 45.5}),
            patch(
                "tmmf.nodes.researcher.get_forward_estimates",
                return_value={"target_mean": 1095, "num_analysts": 23},
            ),
        ):
            result = fetch_yfinance("NAM-INDIA")
        assert "Forward / Analyst Estimates" in result
        assert "num_analysts" in result

    def test_forward_unavailable_degrades_gracefully(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=("X", "X.NS")),
            patch("tmmf.nodes.researcher.get_fundamentals", return_value={"cmp": 1}),
            patch("tmmf.nodes.researcher.get_forward_estimates", side_effect=YFinanceError("empty")),
        ):
            result = fetch_yfinance("X")
        assert "Forward estimates — unavailable" in result


class TestFetchShareholding:
    def test_returns_shareholding(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=_IDENT),
            patch(
                "tmmf.nodes.researcher.get_shareholding",
                return_value={"promoter_pct": 71.93, "trend": [1, 2, 3]},
            ),
        ):
            result = fetch_shareholding("NAM-INDIA")
        assert "Shareholding" in result
        assert "promoter_pct" in result

    def test_unavailable_degrades_gracefully(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=("X", "X.NS")),
            patch("tmmf.nodes.researcher.get_shareholding", side_effect=NSEFetchError("blocked")),
        ):
            result = fetch_shareholding("X")
        assert "unavailable" in result


class TestFetchNse:
    def test_returns_governance(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=_IDENT),
            patch(
                "tmmf.nodes.researcher.get_governance",
                return_value={"announcements": [{"date": "x"}], "count": 1},
            ),
        ):
            result = fetch_nse_announcements("NAM-INDIA")
        assert "Governance" in result
        assert "announcements" in result

    def test_unavailable_degrades_gracefully(self):
        with (
            patch("tmmf.nodes.researcher._identity", return_value=("X", "X.NS")),
            patch("tmmf.nodes.researcher.get_governance", side_effect=NSEFetchError("blocked")),
        ):
            result = fetch_nse_announcements("X")
        assert "unavailable" in result


class TestFetchTijori:
    def test_fetch_tijori_uses_correct_url(self):
        with patch("tmmf.nodes.researcher.fetch_and_cache", return_value=("t", False)) as mock:
            fetch_tijori("HDFCBANK")
        mock.assert_called_once_with(
            "https://tijorifinance.com/company/HDFCBANK/",
            "HDFCBANK_tijori",
        )


class TestFetchInvertWeb:
    def test_runs_five_query_families(self):
        calls = []

        def fake_search(q, k=5):
            calls.append(q)
            return []

        with patch("tmmf.nodes.researcher.web_search.search", side_effect=fake_search):
            fetch_invert_web("BLS")
        assert len(calls) == 5
        assert any("SEBI" in q for q in calls)
        assert any("IiAS" in q for q in calls)

    def test_hits_are_rendered_with_source_urls(self):
        from tmmf.tools.web_search import Hit
        hits = [Hit("MEA cancels BLS tender", "http://example.com/a", "overcharging applicants")]
        with patch("tmmf.nodes.researcher.web_search.search", return_value=hits):
            out = fetch_invert_web("BLS")
        assert "MEA cancels BLS tender" in out
        assert "http://example.com/a" in out

    def test_no_hits_is_not_thin(self):
        from tmmf.graphs.researcher import _is_thin

        with patch("tmmf.nodes.researcher.web_search.search", return_value=[]):
            out = fetch_invert_web("BLS")
        assert not _is_thin(out)          # ≥200 chars, so it never triggers a planner retry
        assert "no result" in out.lower()

    def test_search_failure_does_not_raise(self):
        with patch("tmmf.nodes.researcher.web_search.search", side_effect=RuntimeError("ddg down")):
            out = fetch_invert_web("BLS")
        assert "unavailable" in out.lower()
        assert not out.startswith("FETCH_FAILED")


# ---------------------------------------------------------------------------
# synthesise tests
# ---------------------------------------------------------------------------

class TestSynthesise:
    def test_synthesise_returns_munger_score_in_range(self):
        response = _reply("Analysis text.\n" + _json_block(_VALID_SCORE))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            text, score = synthesise("DIXON", "Dixon Technologies", {"screener": "data"})

        assert 1 <= score.overall <= 10
        assert 1 <= score.moat <= 10
        assert text == "Analysis text.\n" + _json_block(_VALID_SCORE)

    def test_synthesise_raises_on_score_out_of_range(self):
        bad_score = {**_VALID_SCORE, "overall": 11}
        response = _reply(_json_block(bad_score))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            with pytest.raises(ValidationError):
                synthesise("DIXON", "Dixon Technologies", {"screener": "data"})

    def test_synthesise_raises_on_missing_json_block(self):
        response = _reply("No JSON here at all.")

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            with pytest.raises(ValueError, match="no JSON found"):
                synthesise("DIXON", "Dixon Technologies", {"screener": "data"})


# ---------------------------------------------------------------------------
# _apply_forensic_veto / Phase-4 forensic veto tests
# ---------------------------------------------------------------------------

class TestForensicVeto:
    def test_red_flag_caps_overall_at_4(self):
        data = {**_VALID_SCORE, "overall": 9, "forensic_red_flag": True,
                "forensic_reason": "promoter pledge 60%"}
        score = _apply_forensic_veto(data)
        assert score.overall == 4          # capped
        assert score.moat == _VALID_SCORE["moat"]   # sub-scores untouched

    def test_no_red_flag_leaves_score(self):
        data = {**_VALID_SCORE, "overall": 8, "forensic_red_flag": False}
        assert _apply_forensic_veto(data).overall == 8

    def test_missing_forensic_fields_are_tolerated(self):
        # older/blank JSON without the fields must still validate (default: no flag)
        assert _apply_forensic_veto({**_VALID_SCORE}).overall == _VALID_SCORE["overall"]

    def test_synthesise_applies_veto_end_to_end(self):
        red = {**_VALID_SCORE, "overall": 9, "forensic_red_flag": True,
               "forensic_reason": "RPT siphoning"}
        with patch("tmmf.nodes.researcher.llm.complete", return_value=_json_block(red)):
            _, score = synthesise("BLS", "BLS International", {"screener": "data"})
        assert score.overall == 4


# ---------------------------------------------------------------------------
# Playbook injection tests
# ---------------------------------------------------------------------------

class TestPlaybookInjection:
    def test_lessons_prepended_to_prompt(self, tmp_path):
        # a global playbook lesson must reach the synthesis prompt.
        # line format (from tmmf.playbook.format_entry): "- [YYYY-MM-DD] (sources) text #tags"
        (tmp_path / "global.md").write_text(
            "- [2026-07-01] (X) A cheap high-ROCE PASS is guilty until proven innocent. #india\n"
        )
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return _json_block(_VALID_SCORE)

        with patch("tmmf.nodes.researcher.llm.complete", side_effect=fake_complete):
            synthesise("AAA", "Aaa", {"screener": "d"}, playbook_root=tmp_path)
        assert "guilty until proven innocent" in captured["prompt"]

    def test_missing_playbook_does_not_crash(self, tmp_path):
        # empty/absent playbook → no lessons block, no error
        captured = {}

        def fake_complete(prompt, task="judge", system=None):
            captured["prompt"] = prompt
            return _json_block(_VALID_SCORE)

        with patch("tmmf.nodes.researcher.llm.complete", side_effect=fake_complete):
            _, score = synthesise("AAA", "Aaa", {"screener": "d"}, playbook_root=tmp_path)
        assert score.overall == _VALID_SCORE["overall"]


# ---------------------------------------------------------------------------
# Playbook root default path test (regression)
# ---------------------------------------------------------------------------

class TestPlaybookRootDefault:
    def test_default_root_points_at_real_repo_playbook(self):
        """Regression test: _PLAYBOOK_ROOT must resolve to the real repo vault/PLAYBOOK.

        Bug: _PLAYBOOK_ROOT = Path(__file__).parents[2] / "vault" / "PLAYBOOK"
        was resolving to src/vault/PLAYBOOK (nonexistent), silently breaking playbook injection.
        Fix: changed parents[2] → parents[3] to resolve to repo-root/vault/PLAYBOOK.

        This test FAILS if the constant is misconfigured.
        """
        from tmmf.nodes.researcher import _PLAYBOOK_ROOT

        # Sanity checks on the resolved path structure
        assert _PLAYBOOK_ROOT.name == "PLAYBOOK"
        assert _PLAYBOOK_ROOT.parent.name == "vault"

        # The real playbook root must exist (repo is properly cloned/set up)
        assert _PLAYBOOK_ROOT.exists(), (
            f"default playbook root does not exist: {_PLAYBOOK_ROOT}\n"
            f"If this test fails, check that _PLAYBOOK_ROOT in researcher.py "
            f"uses parents[3], not parents[2]"
        )


# ---------------------------------------------------------------------------
# generate_thesis tests
# ---------------------------------------------------------------------------

class TestGenerateThesis:
    def test_generate_thesis_returns_verdict(self):
        response = _reply(_json_block(_VALID_THESIS))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            verdict = generate_thesis("DIXON", "synthesis text")

        assert verdict.one_line.startswith("DIXON")
        assert len(verdict.kill_conditions) >= 3
        assert verdict.falsifiable is True

    def test_generate_thesis_requires_three_kill_conditions(self):
        bad = {**_VALID_THESIS, "kill_conditions": ["only one condition", "only two"]}
        response = _reply(_json_block(bad))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            with pytest.raises(ValidationError):
                generate_thesis("DIXON", "synthesis text")

    def test_generate_thesis_raises_if_falsifiable_missing(self):
        bad = {k: v for k, v in _VALID_THESIS.items() if k != "falsifiable"}
        response = _reply(_json_block(bad))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            with pytest.raises(ValidationError):
                generate_thesis("DIXON", "synthesis text")

    def test_generate_thesis_raises_on_missing_json_block(self):
        response = _reply("no json here")

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            with pytest.raises(ValueError, match="no JSON found"):
                generate_thesis("DIXON", "synthesis text")


# ---------------------------------------------------------------------------
# S2.2 — Fixture-based tests (use real saved API outputs)
# ---------------------------------------------------------------------------

class TestFixturesLoadable:
    """Fixture files exist, are valid JSON, and match expected shapes."""

    def test_evidence_fixture_has_all_sources(self):
        data = json.loads((_FIXTURE_DIR / "BLS_evidence.json").read_text())
        assert set(data.keys()) == {"screener", "tijori", "nse"}
        assert len(data["screener"]) > 100

    def test_synthesis_fixture_shape(self):
        data = json.loads((_FIXTURE_DIR / "BLS_synthesis.json").read_text())
        score = MungerScore.model_validate(data["score"])
        assert 1 <= score.overall <= 10
        assert isinstance(data["text"], str) and len(data["text"]) > 100

    def test_thesis_fixture_shape(self):
        data = json.loads((_FIXTURE_DIR / "BLS_thesis.json").read_text())
        verdict = ThesisVerdict.model_validate(data)
        assert len(verdict.kill_conditions) >= 3
        assert isinstance(verdict.falsifiable, bool)
        assert len(verdict.one_line) > 10

    def test_sparse_fixture_has_thin_data(self):
        data = json.loads((_FIXTURE_DIR / "SPARSE_evidence.json").read_text())
        assert "screener" in data
        thin = len(data.get("nse", "")) < 50 or len(data.get("tijori", "")) < 10
        assert thin, "SPARSE fixture should have thin nse or tijori data"


class TestSynthesiseWithFixture:
    """synthesise() produces valid output when fed real evidence fixture data."""

    def test_synthesise_valid_score_from_bls_fixture(self):
        evidence = json.loads((_FIXTURE_DIR / "BLS_evidence.json").read_text())
        response = _reply(_json_block(_VALID_SCORE))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            _, score = synthesise("BLS", "BLS International", evidence)

        assert isinstance(score, MungerScore)
        assert 1 <= score.overall <= 10

    def test_synthesise_sparse_evidence_does_not_crash(self):
        evidence = json.loads((_FIXTURE_DIR / "SPARSE_evidence.json").read_text())
        response = _reply(_json_block(_VALID_SCORE))

        with patch("tmmf.nodes.researcher.llm.complete", return_value=response):
            _, score = synthesise("SPARSE", "Sparse Co", evidence)

        assert score is not None
        assert 1 <= score.overall <= 10

    def test_synthesis_fixture_score_parses_correctly(self):
        """The saved BLS synthesis JSON can be round-tripped through MungerScore."""
        data = json.loads((_FIXTURE_DIR / "BLS_synthesis.json").read_text())
        score = MungerScore.model_validate(data["score"])
        assert score.model_dump() == data["score"]


# ---------------------------------------------------------------------------
# S6.1 — Annual Report Reader
# ---------------------------------------------------------------------------

class TestAnnualReportReader:

    # --- extract_ar_sections ---

    def test_extract_ar_sections_finds_mda(self):
        md = (
            "# Annual Report\n\n"
            "## Management Discussion and Analysis\n\n"
            "Revenue grew 15%.\n\n"
            "## Other Section\n\n"
            "Other content."
        )
        result = extract_ar_sections(md)
        assert "Management Discussion" in result
        assert "Revenue grew 15%" in result
        assert "Other content" not in result

    def test_extract_ar_sections_finds_auditor_report(self):
        md = (
            "## Some Section\n\nSome text.\n\n"
            "## Independent Auditor's Report\n\n"
            "We have audited the financial statements.\n\n"
            "## Next Section\n\nOther."
        )
        result = extract_ar_sections(md)
        assert "Auditor" in result
        assert "We have audited" in result
        assert "Other." not in result

    def test_extract_ar_sections_finds_directors_report(self):
        md = (
            "## Director's Report\n\n"
            "The board is pleased to present.\n\n"
            "## Other\n\nOther."
        )
        result = extract_ar_sections(md)
        assert "Director" in result
        assert "board is pleased" in result
        assert "Other." not in result

    def test_extract_ar_sections_case_insensitive(self):
        md = (
            "## MANAGEMENT DISCUSSION AND ANALYSIS\n\n"
            "Strong performance.\n\n"
            "## OTHER\n\nOther."
        )
        result = extract_ar_sections(md)
        assert "Strong performance" in result

    def test_extract_ar_sections_caps_at_max_chars(self):
        long_body = "x" * 10_000
        md = f"## Management Discussion\n\n{long_body}\n\n## Other\n\nOther."
        result = extract_ar_sections(md, max_chars_per_section=4000)
        # header "## Management Discussion\n\n" (~30 chars) + 4000 body chars
        assert len(result) < 5_000

    def test_extract_ar_sections_fallback_when_no_sections(self):
        md = "## Some Random Section\n\nContent A.\n\n## Another Section\n\nContent B."
        result = extract_ar_sections(md)
        assert "no standard sections found" in result.lower()
        assert "Content A" in result

    # --- fetch_annual_report_local ---

    def test_fetch_annual_report_local_no_dir(self, tmp_path, monkeypatch):
        """No annual-reports/TICKER/ dir → returns non-empty not-available message."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        result = fetch_annual_report_local("NOFILE")
        assert "No cached annual report" in result
        assert len(result) >= 200

    def test_fetch_annual_report_local_empty_dir(self, tmp_path, monkeypatch):
        """Dir exists but no FY*.md files → returns not-available message."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        (tmp_path / "NOFILE").mkdir()
        result = fetch_annual_report_local("NOFILE")
        assert "No cached annual report" in result
        assert len(result) >= 200

    def test_fetch_annual_report_local_reads_latest_file(self, tmp_path, monkeypatch):
        """Multiple FY*.md files → reads the latest (highest filename sort)."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "DIXON"
        ticker_dir.mkdir()
        (ticker_dir / "FY2023.md").write_text("## Management Discussion\n\nOld report.")
        (ticker_dir / "FY2025.md").write_text("## Management Discussion\n\nLatest report.")
        (ticker_dir / "FY2024.md").write_text("## Management Discussion\n\nMiddle report.")
        result = fetch_annual_report_local("DIXON")
        assert "Latest report" in result
        assert "Old report" not in result

    def test_fetch_annual_report_local_returns_extracted_sections(self, tmp_path, monkeypatch):
        """File found → result contains ticker label and extracted section content."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BLS"
        ticker_dir.mkdir()
        (ticker_dir / "FY2025.md").write_text(
            "## Management Discussion\n\nRevenue outlook is strong.\n\n"
            "## Other\n\nIgnore this."
        )
        result = fetch_annual_report_local("BLS")
        assert "Revenue outlook is strong" in result
        assert "BLS" in result

    def test_fetch_annual_report_local_not_found_is_not_thin(self, tmp_path, monkeypatch):
        """Not-found message passes _is_thin() check: ≥200 chars, no FETCH_FAILED prefix."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        result = fetch_annual_report_local("PHANTOM")
        assert not result.startswith("FETCH_FAILED")
        assert len(result) >= 200


# ---------------------------------------------------------------------------
# S6.2 — Concall transcript reader
# ---------------------------------------------------------------------------

class TestConcallReader:

    # --- extract_concall_sections ---

    def test_extract_concall_sections_finds_qa_header(self):
        md = (
            "## Opening Remarks\n\nManagement spoke.\n\n"
            "## Question and Answer Session\n\nAnalyst: What is guidance?\n"
            "Management: Revenue will grow 15%.\n\n"
            "## Disclaimer\n\nSafe harbor."
        )
        result = extract_concall_sections(md)
        assert "Question and Answer" in result
        assert "Revenue will grow" in result

    def test_extract_concall_sections_finds_guidance_header(self):
        md = (
            "## Summary\n\nQ4 results.\n\n"
            "## Guidance and Outlook\n\nNext year margin: 18-20%.\n\n"
            "## Other\n\nOther."
        )
        result = extract_concall_sections(md)
        assert "Guidance" in result
        assert "18-20%" in result
        assert "Other." not in result

    def test_extract_concall_sections_case_insensitive(self):
        md = (
            "## Q&A SESSION\n\nAnalyst asked about margins.\n\n"
            "## OTHER\n\nContent."
        )
        result = extract_concall_sections(md)
        assert "Analyst asked" in result

    def test_extract_concall_sections_caps_at_max_chars(self):
        long_body = "x" * 10_000
        md = f"## Question and Answer\n\n{long_body}\n\n## Other\n\nOther."
        result = extract_concall_sections(md, max_chars_per_section=4000)
        assert len(result) < 5_500

    def test_extract_concall_sections_fallback_when_no_headers(self):
        """No ## sections → fallback: opening + Q&A keyword block."""
        md = "Ladies and gentlemen, welcome. Management: Revenue grew 20%. Analyst: question?"
        result = extract_concall_sections(md)
        assert "Revenue grew" in result

    def test_extract_concall_sections_never_raises(self):
        """Always returns a string, even for empty or weird input."""
        assert isinstance(extract_concall_sections(""), str)
        assert isinstance(extract_concall_sections("no sections here at all"), str)

    # --- fetch_concall_local ---

    def test_fetch_concall_local_no_dir(self, tmp_path, monkeypatch):
        """No concalls/TICKER/ dir → returns ≥200-char not-available message."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        result = fetch_concall_local("NOFILE")
        assert "No cached concall transcript" in result
        assert len(result) >= 200

    def test_fetch_concall_local_empty_dir(self, tmp_path, monkeypatch):
        """Dir exists but no *.md files → not-available message."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        (tmp_path / "NOFILE").mkdir()
        result = fetch_concall_local("NOFILE")
        assert "No cached concall transcript" in result
        assert len(result) >= 200

    def test_fetch_concall_local_reads_latest_by_date(self, tmp_path, monkeypatch):
        """Multiple *.md files → reads the latest by parsed Mon-YYYY date."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BSE"
        ticker_dir.mkdir()
        (ticker_dir / "BSE-Feb-2026.md").write_text(
            "## Q&A\n\nOld concall."
        )
        (ticker_dir / "BSE-May-2026.md").write_text(
            "## Q&A\n\nLatest concall."
        )
        result = fetch_concall_local("BSE")
        assert "Latest concall" in result
        assert "Old concall" not in result

    def test_fetch_concall_local_returns_extracted_sections(self, tmp_path, monkeypatch):
        """File found → result contains ticker label and Q&A content."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BLS"
        ticker_dir.mkdir()
        (ticker_dir / "BLS-Mar-2026.md").write_text(
            "## Q&A Session\n\nAnalyst: What is guidance?\n"
            "CFO: Margins will be 15-17%.\n\n"
            "## Disclaimer\n\nSafe harbor."
        )
        result = fetch_concall_local("BLS")
        assert "BLS" in result
        assert "Margins will be" in result

    def test_fetch_concall_local_not_found_is_not_thin(self, tmp_path, monkeypatch):
        """Not-found message is ≥200 chars and does not start with FETCH_FAILED."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        result = fetch_concall_local("PHANTOM")
        assert not result.startswith("FETCH_FAILED")
        assert len(result) >= 200


# ---------------------------------------------------------------------------
# S6.3 — Summary file preference
# ---------------------------------------------------------------------------

class TestSummaryFilePreference:

    def test_fetch_annual_report_local_prefers_summary_over_raw(self, tmp_path, monkeypatch):
        """FY*-summary.md is returned instead of running regex extraction on FY*.md."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BSE"
        ticker_dir.mkdir()
        (ticker_dir / "FY2025.md").write_text(
            "## Board of Directors\n\nPhoto gallery.", encoding="utf-8"
        )
        (ticker_dir / "FY2025-summary.md").write_text(
            "**Revenue & Profit**: Revenue grew 15% driven by transaction volumes.",
            encoding="utf-8",
        )
        result = fetch_annual_report_local("BSE")
        assert "Revenue grew 15%" in result
        assert "Photo gallery" not in result
        assert "Annual Report Summary" in result

    def test_fetch_annual_report_local_prefers_drhp_summary(self, tmp_path, monkeypatch):
        """DRHP-summary.md is returned when no FY* files exist."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "TFS"
        ticker_dir.mkdir()
        (ticker_dir / "DRHP.md").write_text("Raw DRHP 2.8M chars.", encoding="utf-8")
        (ticker_dir / "DRHP-summary.md").write_text(
            "**Business Overview**: Market leader in airport QSR.", encoding="utf-8"
        )
        result = fetch_annual_report_local("TFS")
        assert "airport QSR" in result
        assert "Raw DRHP" not in result
        assert "[DRHP]" in result

    def test_fetch_annual_report_local_falls_back_to_raw_when_no_summary(
        self, tmp_path, monkeypatch
    ):
        """When only FY*.md exists (no summary), regex extraction is used."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_AR_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BSE"
        ticker_dir.mkdir()
        (ticker_dir / "FY2025.md").write_text(
            "## Management Discussion\n\nRevenue grew 15%.", encoding="utf-8"
        )
        result = fetch_annual_report_local("BSE")
        assert "Revenue grew 15%" in result
        assert "Annual Report —" in result  # raw path header (not Summary)

    def test_fetch_concall_local_prefers_summary(self, tmp_path, monkeypatch):
        """*-summary.md is returned instead of running regex on raw *.md."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BSE"
        ticker_dir.mkdir()
        (ticker_dir / "BSE-May-2026.md").write_text(
            "## Moderator:\nNext question from...", encoding="utf-8"
        )
        (ticker_dir / "BSE-May-2026-summary.md").write_text(
            "**Reported Numbers**: Revenue ₹800Cr, up 20% YoY.", encoding="utf-8"
        )
        result = fetch_concall_local("BSE")
        assert "Revenue ₹800Cr" in result
        assert "Next question from" not in result
        assert "Concall Summary" in result

    def test_fetch_concall_local_falls_back_to_raw_when_no_summary(self, tmp_path, monkeypatch):
        """When only raw *.md exists, regex extraction is used."""
        import tmmf.nodes.researcher as mod
        monkeypatch.setattr(mod, "_CONCALL_CACHE_DIR", tmp_path)
        ticker_dir = tmp_path / "BSE"
        ticker_dir.mkdir()
        (ticker_dir / "BSE-May-2026.md").write_text(
            "## Q&A Session\n\nAnalyst: margins?\nCFO: 15%.", encoding="utf-8"
        )
        result = fetch_concall_local("BSE")
        assert "CFO: 15%" in result
        assert "Concall Transcript" in result  # raw path header
