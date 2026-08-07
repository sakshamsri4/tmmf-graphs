from unittest.mock import patch

import pytest
from pydantic import ValidationError

from tmmf.logic.invert import InvertVerdict, classify
from tmmf.tools.web_search import Hit


class TestInvertVerdict:
    def test_bargain_requires_cited_reason(self):
        with pytest.raises(ValidationError):
            InvertVerdict(ticker="X", verdict="BARGAIN", cause="technical", reasons=[], watch="")

    def test_unclear_may_have_no_reasons(self):
        v = InvertVerdict(ticker="X", verdict="UNCLEAR", cause="none", reasons=[], watch="w")
        assert v.verdict == "UNCLEAR"


class TestClassify:
    def test_deserved_from_governance_hit(self):
        hits = [Hit("BLS banned", "http://x", "MEA cancels BLS tender over overcharging")]
        payload = ('<json>{"verdict":"DESERVED","cause":"governance",'
                   '"reasons":["MEA tender ban (source x)"],"watch":"reinstatement"}</json>')
        with patch("tmmf.logic.invert.web_search.search", return_value=hits), \
             patch("tmmf.logic.invert.llm.complete", return_value=payload):
            v = classify({"ticker": "BLS", "name": "BLS International"})
        assert v.verdict == "DESERVED"
        assert v.ticker == "BLS"          # ticker forced from the candidate, not the model
        assert v.reasons

    def test_no_hits_yields_unclear(self):
        payload = '<json>{"verdict":"UNCLEAR","cause":"none","reasons":[],"watch":""}</json>'
        with patch("tmmf.logic.invert.web_search.search", return_value=[]), \
             patch("tmmf.logic.invert.llm.complete", return_value=payload):
            v = classify({"ticker": "AAA", "name": "Aaa Ltd"})
        assert v.verdict == "UNCLEAR"

    def test_runs_full_query_battery(self):
        calls = []
        payload = '<json>{"verdict":"UNCLEAR","cause":"none","reasons":[],"watch":""}</json>'
        def fake_search(q, k=5):
            calls.append(q); return []
        with patch("tmmf.logic.invert.web_search.search", side_effect=fake_search), \
             patch("tmmf.logic.invert.llm.complete", return_value=payload):
            classify({"ticker": "AAA", "name": "Aaa Ltd"})
        assert len(calls) == 3            # price-fall, regulatory, governance
        assert any("Aaa Ltd" in q for q in calls)

    def test_rejects_array_response(self):
        payload = '<json>[1, 2, 3]</json>'
        with patch("tmmf.logic.invert.web_search.search", return_value=[]), \
             patch("tmmf.logic.invert.llm.complete", return_value=payload):
            with pytest.raises(ValueError, match="must be a JSON object"):
                classify({"ticker": "AAA", "name": "Aaa Ltd"})
