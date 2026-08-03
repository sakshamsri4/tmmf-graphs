"""PlanStep must normalise the planner's source label to a fetchable key.

Live bug found 2026-08-01 by the per-source fetch receipts: the free planner
model returns human labels ("Screener.in", "NSE Corporate Announcements",
"Tijori Finance") instead of the enum values the prompt asks for. worker_node
looks the label up in fetch_map, misses, and silently records an empty string.

Consequence: the BSE run scored 7/10 with NO Screener financials, NO governance
announcements and NO Tijori — three of seven sources — and the only visible
symptom was a worker that returned in 0ms. Normalising at parse time fixes every
caller at once.
"""

import pytest

from tmmf.state import PlanStep


def _step(source):
    return PlanStep(source=source, url="u", cache_key="c", rationale="r")


class TestSourceNormalisation:
    @pytest.mark.parametrize("label,expected", [
        ("Screener.in", "screener"),
        ("screener.in (consolidated)", "screener"),
        ("NSE Corporate Announcements", "nse"),
        ("nsepython (Corporate Announcements)", "nse"),
        ("Tijori Finance", "tijori"),
        ("tijorifinance.com", "tijori"),
    ])
    def test_prose_labels_map_to_the_fetchable_key(self, label, expected):
        assert _step(label).source == expected

    @pytest.mark.parametrize("canonical", [
        "screener", "nse", "tijori", "yfinance", "shareholding", "annual_report", "concall",
    ])
    def test_canonical_values_pass_through_unchanged(self, canonical):
        assert _step(canonical).source == canonical

    def test_shareholding_wins_over_nse_when_both_words_appear(self):
        """'NSE shareholding' is the shareholding fetcher, not the announcements one."""
        assert _step("NSE shareholding pattern").source == "shareholding"

    def test_annual_report_label_with_a_space(self):
        assert _step("Annual Report FY2025").source == "annual_report"

    def test_an_unrecognised_source_is_left_alone(self):
        """Don't guess — an unknown source must stay visible as unknown."""
        assert _step("Bloomberg Terminal").source == "Bloomberg Terminal"
