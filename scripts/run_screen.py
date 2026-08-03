#!/usr/bin/env python3
"""Screening invert-gate runner: shortlist → per-name value-trap filter → verdicts.

Reads the newest portfolio-cache/good_stocks_<date>.json (written by
find_good_stocks.py), runs the Gate-1 graph, prints one line per name, and
writes portfolio-cache/screen_verdicts_<today>.json. Free — no paid API.
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from tmmf.graphs.screen import build_screen_graph  # noqa: E402
from tmmf.core import trace  # noqa: E402

_REPO = Path(__file__).parents[1]


def latest_shortlist(cache_dir: Path) -> list[dict]:
    files = sorted(cache_dir.glob("good_stocks_*.json"))
    if not files:
        raise SystemExit("no good_stocks_<date>.json — run scripts/find_good_stocks.py --date <today> first")
    return json.loads(files[-1].read_text(encoding="utf-8"))


def main() -> None:
    ap = argparse.ArgumentParser(description="Screening invert-gate (value-trap filter)")
    ap.add_argument("--top", type=int, default=10, help="how many shortlist names to gate")
    args = ap.parse_args()

    trace.start_run("screen")
    candidates = latest_shortlist(_REPO / "portfolio-cache")[: args.top]
    result = build_screen_graph().invoke({"candidates": candidates, "verdicts": []})
    verdicts = result["verdicts"]

    print(f"🔎 Invert-gate — {len(verdicts)} names\n")
    for v in sorted(verdicts, key=lambda x: x.verdict):
        reason = v.reasons[0] if v.reasons else ""
        print(f"{v.verdict:<9} {v.ticker:<12} {v.cause:<12} {reason}")

    today = datetime.date.today().isoformat()
    out = _REPO / "portfolio-cache" / f"screen_verdicts_{today}.json"
    out.write_text(json.dumps([v.model_dump() for v in verdicts], indent=2), encoding="utf-8")
    print(f"\nwrote {out}")


if __name__ == "__main__":
    main()
