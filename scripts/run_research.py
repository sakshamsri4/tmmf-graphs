#!/usr/bin/env python3
"""Munger research runner — LangGraph researcher graph.

Usage:
    # Company name looked up from vault/TICKER_MAP.json
    PYTHONPATH=src python3 scripts/run_research.py TICKER

    # Company name provided explicitly
    PYTHONPATH=src python3 scripts/run_research.py TICKER "Company Name"

    # Auto-approve — runs straight through, no prompts (for scheduled runs)
    PYTHONPATH=src python3 scripts/run_research.py TICKER --auto-approve
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from _cli import approve, console, print_run_summary, reset_run, score_colour, stream
from tmmf import trace


def run_graph(ticker: str, company_name: str, auto_approve: bool = False, refresh: bool = False) -> None:
    reset_run()

    from tmmf.tools.apify import set_force_refresh
    if refresh:
        set_force_refresh(True)
        console.print("[yellow]--refresh: bypassing Apify cache for this run[/yellow]")

    from tmmf.graphs.researcher import build_graph, make_thread_id

    graph = build_graph(interrupt_before_writer=not auto_approve)
    thread_id = make_thread_id(ticker)
    config = {"configurable": {"thread_id": thread_id}}

    initial_state = {
        "ticker": ticker,
        "company_name": company_name,
        "evidence": {},
        "retry_count": 0,
        "synthesis_retry_count": 0,
        "errors": [],
    }

    trace.start_run(f"research_{ticker}")
    console.rule(f"[bold cyan]Munger Research — {ticker}[/bold cyan]")
    console.print(f"[dim]Thread: {thread_id}[/dim]")
    console.print()

    state = stream(graph, initial_state, config, stop_before=None if auto_approve else "notion_writer")
    if not auto_approve and state.next and "notion_writer" in state.next:
        score = state.values.get("munger_score")
        thesis = state.values.get("thesis")
        rows = []
        if score:
            rows.append(("Munger Score:", f"[{score_colour(score.overall)}]{score.overall}/10[/]"))
        if thesis:
            rows += [
                ("Thesis:", f"[cyan]{thesis.one_line}[/cyan]"),
                ("Falsifiable:", str(thesis.falsifiable)),
                ("Kill switch:", thesis.kill_conditions[0]),
            ]
        if not approve(graph, config, "Review Required — Notion write pending", rows,
                       "Approve and write to Notion?"):
            console.print("[yellow]Rejected — graph ended without Notion write.[/yellow]")

    print_run_summary()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run Munger research pipeline for a ticker.")
    ap.add_argument("ticker", help="NSE ticker symbol, e.g. BLS")
    ap.add_argument(
        "company_name",
        nargs="?",
        default=None,
        help='Full company name (optional — looked up from vault/TICKER_MAP.json if omitted)',
    )
    ap.add_argument(
        "--auto-approve",
        action="store_true",
        help="Skip human-in-the-loop interrupt; write to Notion automatically.",
    )
    ap.add_argument(
        "--refresh",
        action="store_true",
        help="Bypass Apify cache and re-fetch all data sources fresh.",
    )
    args = ap.parse_args()

    company_name = args.company_name
    if company_name is None:
        ticker_map_path = Path(__file__).parents[1] / "vault" / "TICKER_MAP.json"
        try:
            ticker_map = json.loads(ticker_map_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            ticker_map = {}
        if args.ticker not in ticker_map:
            print(f"Error: {args.ticker} not in TICKER_MAP.json — add it first")
            sys.exit(1)
        company_name = ticker_map[args.ticker]

    run_graph(args.ticker, company_name, auto_approve=args.auto_approve, refresh=args.refresh)
