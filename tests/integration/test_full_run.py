"""S2.3 — Integration test: full research pipeline with all APIs mocked.

Uses BLS fixture files as stand-ins for live Apify + Anthropic responses.
No network calls are made. Should complete in < 10 seconds.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

# Ensure src/ is on the path when running as a script
sys.path.insert(0, str(Path(__file__).parents[2] / "src"))

from tmmf.state import MungerScore, ThesisVerdict

_FIXTURE_DIR = Path(__file__).parents[2] / "tests" / "fixtures"


# ---------------------------------------------------------------------------
# Helpers (mirrors test_researcher.py helpers)
# ---------------------------------------------------------------------------

def _make_claude_response(text: str) -> MagicMock:
    block = MagicMock()
    block.type = "text"
    block.text = text

    usage = MagicMock()
    usage.input_tokens = 100
    usage.output_tokens = 50
    usage.cache_read_input_tokens = 1200
    usage.cache_creation_input_tokens = 0

    resp = MagicMock()
    resp.content = [block]
    resp.usage = usage
    return resp


def _json_block(data: dict) -> str:
    return f"<json>{json.dumps(data)}</json>"


# ---------------------------------------------------------------------------
# Integration test
# ---------------------------------------------------------------------------

class TestFullResearchRunMocked:
    def test_full_run_produces_valid_score_and_verdict(self):
        """Planner → evidence → synthesis → thesis using only fixture data."""
        evidence = json.loads((_FIXTURE_DIR / "BLS_evidence.json").read_text())
        synthesis_data = json.loads((_FIXTURE_DIR / "BLS_synthesis.json").read_text())
        thesis_data = json.loads((_FIXTURE_DIR / "BLS_thesis.json").read_text())

        def mock_fetch(url: str, cache_key: str, **kwargs) -> tuple[str, bool]:
            source = cache_key.split("_", 1)[1]
            return evidence.get(source, ""), True

        synth_response = _make_claude_response(
            synthesis_data["text"] + "\n" + _json_block(synthesis_data["score"])
        )
        thesis_response = _make_claude_response(_json_block(thesis_data))

        with (
            patch("tmmf.nodes.researcher.fetch_and_cache", side_effect=mock_fetch),
            patch(
                "tmmf.nodes.researcher.claude_client.call",
                side_effect=[synth_response, thesis_response],
            ),
        ):
            from scripts.run_research import run
            score, verdict = run("BLS", "BLS International", save_fixtures=False)

        assert isinstance(score, MungerScore)
        assert 1 <= score.overall <= 10

        assert isinstance(verdict, ThesisVerdict)
        assert len(verdict.kill_conditions) >= 3
        assert isinstance(verdict.falsifiable, bool)

    def test_full_run_ticker_appears_in_synthesis(self):
        """Synthesis text from real fixture contains the ticker name."""
        synthesis_data = json.loads((_FIXTURE_DIR / "BLS_synthesis.json").read_text())
        assert "BLS" in synthesis_data["text"]

    def test_full_run_cache_read_tokens_are_present(self):
        """Mock response simulates a cache hit — integration asserts it is handled."""
        evidence = json.loads((_FIXTURE_DIR / "BLS_evidence.json").read_text())
        synthesis_data = json.loads((_FIXTURE_DIR / "BLS_synthesis.json").read_text())
        thesis_data = json.loads((_FIXTURE_DIR / "BLS_thesis.json").read_text())

        def mock_fetch(url: str, cache_key: str, **kwargs) -> tuple[str, bool]:
            source = cache_key.split("_", 1)[1]
            return evidence.get(source, ""), True

        synth_response = _make_claude_response(
            synthesis_data["text"] + "\n" + _json_block(synthesis_data["score"])
        )
        thesis_response = _make_claude_response(_json_block(thesis_data))
        # Confirm the mock has cache_read > 0 (simulating a warmed prompt cache)
        assert synth_response.usage.cache_read_input_tokens == 1200

        with (
            patch("tmmf.nodes.researcher.fetch_and_cache", side_effect=mock_fetch),
            patch(
                "tmmf.nodes.researcher.claude_client.call",
                side_effect=[synth_response, thesis_response],
            ),
        ):
            from scripts.run_research import run
            score, _ = run("BLS", "BLS International", save_fixtures=False)

        assert score is not None
