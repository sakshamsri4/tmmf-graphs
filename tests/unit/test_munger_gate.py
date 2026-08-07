"""Tests for tmmf.logic.munger_gate — the three-way Charlie bare-minimum gate.

Builds minimal fundamentals dicts shaped like fetch_fundamentals output.
Every check has PASS/BORDERLINE/FAIL/UNKNOWN cases; the roll-up is tested
including "missing core data never silently passes".
"""
import copy

from tmmf.logic.munger_gate import (
    PASS,
    BORDERLINE,
    FAIL,
    UNKNOWN,
    evaluate,
    check_roce,
    check_fcf,
    check_debt,
    check_promoter,
    check_governance,
    check_valuation,
)


def _clean() -> dict:
    """A fully-passing fundamentals dict."""
    return {
        "screener": {
            "ratios": {"roce_pct": 22.0, "stock_p_e": 20.0},
            "shareholding": {"promoter_pct_series": [50.0, 50.0, 50.0, 50.0, 50.1]},
            # eps quadruples over 3 yrs -> ~59% CAGR -> tiny PEG
            "pl_10y": [{"eps": 5.0}, {"eps": 8.0}, {"eps": 14.0}, {"eps": 20.0}],
            "balance_sheet": [{"borrowings": 10.0, "equity_capital": 5.0, "reserves": 95.0}],
        },
        "yfinance": {
            "fundamentals": {"pe": 20.0},
            "statements": {
                "cashflow": [
                    {"year": 2024, "free_cf": 100.0},
                    {"year": 2025, "free_cf": 120.0},
                    {"year": 2026, "free_cf": 150.0},
                ],
                "balance_sheet": [{"year": 2026, "total_debt": 10.0, "stockholders_equity": 100.0}],
            },
        },
        "nse": {"governance": {"announcements": [{"subject": "Board Meeting Intimation"}]}},
    }


# --- ROCE ------------------------------------------------------------------

def test_roce_pass_border_fail_unknown():
    assert check_roce({"screener": {"ratios": {"roce_pct": 22}}}).status == PASS
    assert check_roce({"screener": {"ratios": {"roce_pct": 12}}}).status == BORDERLINE
    assert check_roce({"screener": {"ratios": {"roce_pct": 5}}}).status == FAIL
    assert check_roce({}).status == UNKNOWN


# --- FCF --------------------------------------------------------------------

def test_fcf_pass_lumpy_negative_unknown():
    base = {"yfinance": {"statements": {"cashflow": [
        {"year": 2024, "free_cf": 10, "operating_cf": 15},
        {"year": 2025, "free_cf": 20, "operating_cf": 25},
        {"year": 2026, "free_cf": 30, "operating_cf": 35}]}}}
    assert check_fcf(base).status == PASS
    lumpy = copy.deepcopy(base)
    lumpy["yfinance"]["statements"]["cashflow"][1]["free_cf"] = -5
    assert check_fcf(lumpy).status == BORDERLINE
    # latest FCF negative AND CFO not positive -> FAIL
    neg = copy.deepcopy(base)
    neg["yfinance"]["statements"]["cashflow"][2]["free_cf"] = -1
    neg["yfinance"]["statements"]["cashflow"][2]["operating_cf"] = -1
    assert check_fcf(neg).status == FAIL
    assert check_fcf({}).status == UNKNOWN


def test_fcf_capex_year_is_borderline_when_cfo_positive():
    # Latest FCF negative but operating CF positive = capex year -> BORDERLINE,
    # not FAIL (the fund's own rule).
    f = {"yfinance": {"statements": {"cashflow": [
        {"year": 2025, "free_cf": 10, "operating_cf": 12},
        {"year": 2026, "free_cf": -50, "operating_cf": 30}]}}}
    assert check_fcf(f).status == BORDERLINE


def test_fcf_uses_latest_year_not_list_order():
    # Latest year is negative (CFO also negative) even though it appears first.
    f = {"yfinance": {"statements": {"cashflow": [
        {"year": 2026, "free_cf": -9, "operating_cf": -3}, {"year": 2025, "free_cf": 5, "operating_cf": 8}]}}}
    assert check_fcf(f).status == FAIL


# --- Debt -------------------------------------------------------------------

def test_debt_pass_border_fail_from_yfinance():
    def de(debt, eq):
        return {"yfinance": {"statements": {"balance_sheet": [
            {"year": 2026, "total_debt": debt, "stockholders_equity": eq}]}}}
    assert check_debt(de(10, 100)).status == PASS       # 0.1
    assert check_debt(de(80, 100)).status == BORDERLINE  # 0.8
    assert check_debt(de(200, 100)).status == FAIL       # 2.0
    assert check_debt({}).status == UNKNOWN


def test_debt_screener_fallback_and_negative_equity():
    f = {"screener": {"balance_sheet": [{"borrowings": 10, "equity_capital": 5, "reserves": 95}]}}
    assert check_debt(f).status == PASS  # 10/100
    bad = {"yfinance": {"statements": {"balance_sheet": [
        {"year": 2026, "total_debt": 50, "stockholders_equity": -10}]}}}
    assert check_debt(bad).status == UNKNOWN  # equity<=0 -> not computable here


# --- Promoter / pledge ------------------------------------------------------

def test_promoter_stable_border_fail_pledge_unknown():
    def sh(series):
        return {"screener": {"shareholding": {"promoter_pct_series": series}}}
    assert check_promoter(sh([50, 50, 50, 50, 50])).status == PASS
    assert check_promoter(sh([50, 50, 50, 50, 47])).status == BORDERLINE  # -3pp
    assert check_promoter(sh([50, 50, 50, 50, 40])).status == FAIL        # -10pp
    assert check_promoter({}).status == UNKNOWN


def test_promoter_pledge_disclosure_fails():
    f = {"nse": {"governance": {"announcements": [{"subject": "Encumbrance / Pledge of shares"}]}}}
    assert check_promoter(f).status == FAIL


def test_promoter_falls_back_to_nse_trend():
    f = {"nse": {"shareholding": {"trend": [
        {"promoter_pct": 40.0}, {"promoter_pct": 45.0}, {"promoter_pct": 50.0}]}}}  # newest-first
    # newest 40 vs oldest 50 -> -10pp fall
    assert check_promoter(f).status == FAIL


# --- Governance -------------------------------------------------------------

def test_governance_flags():
    def ann(subj):
        return {"nse": {"governance": {"announcements": [{"subject": subj}]}}}
    assert check_governance(ann("Resignation of Statutory Auditor")).status == FAIL
    assert check_governance(ann("Resignation of CFO")).status == FAIL
    assert check_governance(ann("Resignation of Managing Director")).status == FAIL
    assert check_governance(ann("SEBI adjudication order imposing penalty")).status == FAIL
    # Routine SEBI disclosures are NOT enforcement flags.
    assert check_governance(ann("Disclosure under SEBI Takeover Regulations")).status == PASS
    assert check_governance(ann("Disclosure under the SEBI(Prohibition of Insider Trading)")).status == PASS
    assert check_governance(ann("Reg.13-SEBI(Prohibition of Insider Trading Regulations)1992")).status == PASS
    # "MD" as a bare token must not trip the officer flag.
    assert check_governance(ann("Update on MD Pharma product launch")).status == PASS
    assert check_governance(ann("Board Meeting Intimation")).status == PASS
    assert check_governance({}).status == UNKNOWN


def test_governance_ignores_old_events_outside_window():
    # A CFO resignation from years ago must NOT disqualify a company today.
    anns = [
        {"date": "26-Jun-2026 10:00:00", "subject": "Board Meeting Intimation"},
        {"date": "13-Oct-2015 11:48:00", "subject": "Resignation of Chief Financial Officer"},
    ]
    f = {"nse": {"governance": {"announcements": anns}}}
    assert check_governance(f).status == PASS


def test_governance_flags_recent_event_within_window():
    anns = [
        {"date": "26-Jun-2026 10:00:00", "subject": "Resignation of Chief Financial Officer"},
        {"date": "01-Jan-2020 10:00:00", "subject": "Board Meeting"},
    ]
    f = {"nse": {"governance": {"announcements": anns}}}
    assert check_governance(f).status == FAIL


def test_governance_unparseable_dates_fall_back_to_all():
    # If dates can't be parsed, don't silently drop everything — scan all.
    anns = [{"date": "garbage", "subject": "Resignation of CFO"}]
    f = {"nse": {"governance": {"announcements": anns}}}
    assert check_governance(f).status == FAIL


def test_pledge_only_flags_recent():
    old_pledge = [
        {"date": "26-Jun-2026 10:00:00", "subject": "Board Meeting"},
        {"date": "10-May-2016 10:00:00", "subject": "Creation of pledge on shares"},
    ]
    f = {"screener": {"shareholding": {"promoter_pct_series": [50, 50, 50, 50, 50]}},
         "nse": {"governance": {"announcements": old_pledge}}}
    assert check_promoter(f).status == PASS  # old pledge is outside the window


# --- Valuation --------------------------------------------------------------

def test_valuation_peg_path():
    f = {"yfinance": {"fundamentals": {"pe": 20}},
         "screener": {"pl_10y": [{"eps": 5}, {"eps": 8}, {"eps": 14}, {"eps": 20}]}}
    assert check_valuation(f).status == PASS  # high growth -> low PEG


def test_valuation_pe_fallback_when_no_growth():
    # No usable EPS history -> PE-sanity fallback.
    assert check_valuation({"yfinance": {"fundamentals": {"pe": 25}}}).status == PASS
    assert check_valuation({"yfinance": {"fundamentals": {"pe": 40}}}).status == BORDERLINE
    assert check_valuation({"yfinance": {"fundamentals": {"pe": 90}}}).status == FAIL
    assert check_valuation({}).status == UNKNOWN


def test_valuation_peg_borderline():
    # PE 20 with ~13.5% CAGR -> PEG ~1.5 -> BORDERLINE.
    f = {"yfinance": {"fundamentals": {"pe": 20}},
         "screener": {"pl_10y": [{"eps": 5}, {"eps": 6}, {"eps": 7}, {"eps": 7.3}]}}
    assert check_valuation(f).status == BORDERLINE


def test_valuation_negative_eps_history_falls_back_to_pe():
    # A negative EPS in the window makes CAGR uncomputable -> PE path.
    f = {"yfinance": {"fundamentals": {"pe": 25}},
         "screener": {"pl_10y": [{"eps": -1}, {"eps": 2}, {"eps": 3}, {"eps": 5}]}}
    assert check_valuation(f).status == PASS  # PE 25 sane


def test_non_numeric_metric_is_unknown():
    # A garbled value that cannot be coerced to float -> UNKNOWN, not a crash.
    assert check_roce({"screener": {"ratios": {"roce_pct": [1, 2]}}}).status == UNKNOWN


def test_metrics_peg_none_when_pe_missing():
    f = _clean()
    del f["yfinance"]["fundamentals"]["pe"]
    del f["screener"]["ratios"]["stock_p_e"]
    assert evaluate(f).metrics["peg"] is None


def test_valuation_peg_fail_expensive():
    # PE 90, ~modest growth -> PEG > 2 -> FAIL.
    f = {"yfinance": {"fundamentals": {"pe": 90}},
         "screener": {"pl_10y": [{"eps": 10}, {"eps": 11}, {"eps": 12}, {"eps": 13}]}}
    assert check_valuation(f).status == FAIL


# --- Roll-up ----------------------------------------------------------------

def test_rollup_all_pass():
    res = evaluate(_clean())
    assert res.verdict == PASS
    assert res.reasons() == "all checks pass"
    assert res.metrics["fcf_positive"] is True
    assert res.metrics["roce"] == 22.0


def test_rollup_one_borderline():
    f = _clean()
    f["screener"]["ratios"]["roce_pct"] = 12  # borderline
    res = evaluate(f)
    assert res.verdict == BORDERLINE
    assert "roce:borderline" in res.reasons()


def test_rollup_missing_core_caps_at_borderline():
    f = _clean()
    del f["screener"]["ratios"]["roce_pct"]  # core metric missing
    res = evaluate(f)
    assert res.verdict == BORDERLINE


def test_rollup_any_fail_sinks_it():
    f = _clean()
    f["yfinance"]["statements"]["balance_sheet"][0]["total_debt"] = 500  # D/E 5.0
    assert evaluate(f).verdict == FAIL


def test_rollup_governance_fail_disqualifies_despite_good_metrics():
    f = _clean()
    f["nse"]["governance"]["announcements"] = [{"subject": "Resignation of CFO"}]
    res = evaluate(f)
    assert res.verdict == FAIL
    assert "governance:fail" in res.reasons()


def test_metrics_peg_suppressed_when_growth_is_unsustainable():
    """_clean() grows EPS at ~59% — too fast for PEG to mean anything."""
    res = evaluate(_clean())
    assert res.metrics["peg"] is None
    assert res.metrics["pe"] == 20.0


def test_metrics_peg_present_when_computable():
    f = _clean()
    f["screener"]["pl_10y"] = [{"eps": 20.0}, {"eps": 24.0}, {"eps": 28.8}, {"eps": 34.56}]  # 20% CAGR
    res = evaluate(f)
    assert res.metrics["peg"] is not None and res.metrics["peg"] > 0
    assert res.metrics["pe"] == 20.0


# --- PEG is meaningless on an unsustainable growth rate ----------------------
# BSE 2026-08-01: EPS 5.43 -> 61.31 in 3y = 124% CAGR, so PE 60.6 / 124 = 0.49
# and a stock at 60x earnings read as "screaming cheap". Slater's rule (he
# popularised PEG): never apply it above ~30% growth, because that rate always
# mean-reverts and flatters the ratio.

def _fund(eps_series, pe):
    return {
        "screener": {"pl_10y": [{"eps": e} for e in eps_series]},
        "yfinance": {"fundamentals": {"pe": pe}},
    }


class TestPegGuard:
    def test_peg_is_none_when_growth_is_unsustainable(self):
        from tmmf.logic import munger_gate as g

        assert g._peg_metric(_fund([5.43, 19.17, 32.65, 61.31], 60.6)) is None

    def test_peg_still_computed_at_a_normal_growth_rate(self):
        from tmmf.logic import munger_gate as g

        # 20 -> 34.56 over 3y = 20% CAGR, PE 30 -> PEG 1.5
        peg = g._peg_metric(_fund([20.0, 24.0, 28.8, 34.56], 30.0))
        assert peg is not None and 1.4 < peg < 1.6

    def test_valuation_check_says_why_it_skipped_peg(self):
        from tmmf.logic import munger_gate as g

        r = g.check_valuation(_fund([5.43, 19.17, 32.65, 61.31], 60.6))
        assert "124" in r.detail and "unsustainable" in r.detail.lower()
