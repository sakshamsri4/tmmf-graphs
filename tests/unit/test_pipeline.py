import json
from types import SimpleNamespace

import pytest

from tmmf import pipeline


def _v(ticker, verdict):
    return SimpleNamespace(ticker=ticker, verdict=verdict)


class TestLoadShortlist:
    def test_reads_newest(self, tmp_path):
        (tmp_path / "good_stocks_2026-07-01.json").write_text(json.dumps([{"ticker": "OLD"}]))
        (tmp_path / "good_stocks_2026-07-26.json").write_text(json.dumps([{"ticker": "NEW"}]))
        assert pipeline.load_shortlist(tmp_path) == [{"ticker": "NEW"}]

    def test_raises_when_none(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            pipeline.load_shortlist(tmp_path)


class TestSurvivors:
    def test_drops_deserved_keeps_others(self):
        shortlist = [{"ticker": "AAA"}, {"ticker": "BBB"}, {"ticker": "CCC"}]
        verdicts = [_v("AAA", "DESERVED"), _v("BBB", "BARGAIN"), _v("CCC", "UNCLEAR")]
        out = pipeline.survivors(shortlist, verdicts)
        assert [r["ticker"] for r in out] == ["BBB", "CCC"]

    def test_row_without_verdict_survives(self):
        # a row never screened (no matching verdict) is not a trap → kept
        shortlist = [{"ticker": "AAA"}, {"ticker": "ZZZ"}]
        verdicts = [_v("AAA", "DESERVED")]
        assert [r["ticker"] for r in pipeline.survivors(shortlist, verdicts)] == ["ZZZ"]
