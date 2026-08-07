from unittest.mock import patch

from tmmf.graphs.screen import build_screen_graph
from tmmf.logic.invert import InvertVerdict


def _verdict(cand):
    return InvertVerdict(ticker=cand["ticker"], verdict="UNCLEAR",
                         cause="none", reasons=[], watch="")


class TestScreenGraph:
    def test_one_verdict_per_candidate(self):
        cands = [{"ticker": "AAA", "name": "Aaa"}, {"ticker": "BBB", "name": "Bbb"}]
        with patch("tmmf.graphs.screen.classify", side_effect=_verdict):
            out = build_screen_graph().invoke({"candidates": cands, "verdicts": []})
        assert sorted(v.ticker for v in out["verdicts"]) == ["AAA", "BBB"]

    def test_classify_failure_degrades_to_unclear(self):
        cands = [{"ticker": "AAA", "name": "Aaa"}]
        with patch("tmmf.graphs.screen.classify", side_effect=RuntimeError("boom")):
            out = build_screen_graph().invoke({"candidates": cands, "verdicts": []})
        v = out["verdicts"][0]
        assert v.ticker == "AAA" and v.verdict == "UNCLEAR" and v.cause == "error"
