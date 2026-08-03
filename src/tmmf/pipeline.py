"""Pure join/filter for the screening pipeline — decide who proceeds past Gate 1."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def load_shortlist(cache_dir: Path) -> list[dict]:
    files = sorted(cache_dir.glob("good_stocks_*.json"))
    if not files:
        raise FileNotFoundError("no good_stocks_<date>.json — run scripts/find_good_stocks.py first")
    return json.loads(files[-1].read_text(encoding="utf-8"))


def survivors(shortlist: list[dict], verdicts: list[Any]) -> list[dict]:
    """Shortlist rows NOT flagged DESERVED by Gate 1 (traps dropped). Join by ticker."""
    dropped = {v.ticker for v in verdicts if v.verdict == "DESERVED"}
    return [row for row in shortlist if row.get("ticker") not in dropped]
