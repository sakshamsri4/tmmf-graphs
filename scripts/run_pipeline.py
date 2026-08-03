#!/usr/bin/env python3
"""Screening pipeline: shortlist → invert-gate → deep-research survivors → ranked verdicts.

Chains the free graphs: the Gate-1 screen graph drops value traps, then each
survivor runs the (free) researcher graph up to — but NOT through — the Notion
write (interrupt_before_writer=True), so this stays a headless find+vet+score
funnel needing no NOTION_TOKEN and no paid API.
"""

from __future__ import annotations

import argparse
import datetime
import json
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from tmmf.pipeline import load_shortlist, survivors  # noqa: E402
from tmmf.graphs.screen import build_screen_graph  # noqa: E402
from tmmf.graphs.researcher import build_graph, make_thread_id  # noqa: E402
from tmmf.core import trace  # noqa: E402

_REPO = Path(__file__).parents[1]


def research_one(graph, row: dict) -> dict:
    ticker = row["ticker"]
    try:
        state = graph.invoke(
            {"ticker": ticker, "company_name": row.get("name") or ticker},
            config={"configurable": {"thread_id": make_thread_id(ticker)}},
        )
    except Exception as exc:  # noqa: BLE001 — one bad name must not sink the batch (mirrors screen.py)
        logger.warning("research failed for %s: %s", ticker, exc)
        return {"ticker": ticker, "munger_score": None, "thesis": None}
    score = state.get("munger_score")
    thesis = state.get("thesis")
    return {
        "ticker": ticker,
        "munger_score": getattr(score, "overall", None),
        "thesis": getattr(thesis, "one_line", None),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="Screening pipeline: screen → invert → research")
    ap.add_argument("--top", type=int, default=10, help="how many shortlist names to run")
    args = ap.parse_args()

    trace.start_run("pipeline")
    candidates = load_shortlist(_REPO / "portfolio-cache")[: args.top]
    verdicts = build_screen_graph().invoke({"candidates": candidates, "verdicts": []})["verdicts"]
    by_ticker = {v.ticker: v for v in verdicts}

    surv = survivors(candidates, verdicts)
    print(f"🧪 Pipeline — {len(candidates)} screened, {len(surv)} survive Gate 1, researching…\n")

    researcher = build_graph(interrupt_before_writer=True)
    rows = []
    for row in surv:
        r = research_one(researcher, row)
        v = by_ticker.get(row["ticker"])
        r["invert"] = getattr(v, "verdict", "UNCLEAR")
        rows.append(r)

    rows.sort(key=lambda r: (r["munger_score"] is None, -(r["munger_score"] or 0)))
    for r in rows:
        s = r["munger_score"]
        shown = f"{s}/10" if s is not None else "n/a"
        print(f"{shown:<6} {r['invert']:<9} {r['ticker']:<12} {r['thesis'] or ''}")

    today = datetime.date.today().isoformat()
    out = _REPO / "portfolio-cache" / f"pipeline_{today}.json"
    out.write_text(json.dumps(rows, indent=2), encoding="utf-8")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
