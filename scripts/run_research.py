#!/usr/bin/env python3
"""Munger research runner — supports legacy functional mode and LangGraph graph mode.

Usage:
    # LangGraph mode (default) — company name looked up from vault/TICKER_MAP.json
    PYTHONPATH=src python3 scripts/run_research.py TICKER

    # LangGraph mode — company name provided explicitly
    PYTHONPATH=src python3 scripts/run_research.py TICKER "Company Name"

    # LangGraph mode — auto-approve, runs straight through (for scheduled runs)
    PYTHONPATH=src python3 scripts/run_research.py TICKER --auto-approve

    # Legacy functional mode (Sprint 1/2 pipeline, no graph)
    PYTHONPATH=src python3 scripts/run_research.py TICKER --legacy
    PYTHONPATH=src python3 scripts/run_research.py TICKER --legacy --save-fixtures
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from tmmf.core.console import console, print_run_summary, reset_run
from tmmf.core import trace
from tmmf.nodes.researcher import (
    fetch_nse_announcements,
    fetch_screener,
    fetch_shareholding,
    fetch_tijori,
    fetch_yfinance,
    generate_thesis,
    synthesise,
)
from tmmf.state import MungerScore, ThesisVerdict


# ---------------------------------------------------------------------------
# Legacy functional pipeline (S1.4 — unchanged logic)
# ---------------------------------------------------------------------------

def run(
    ticker: str,
    company_name: str,
    save_fixtures: bool = False,
) -> tuple[MungerScore, ThesisVerdict]:
    reset_run()
    fixture_dir = Path(__file__).parents[1] / "tests" / "fixtures"

    console.rule(f"[bold cyan]Munger Research — {ticker}[/bold cyan]")
    console.print()

    # ── Phase 2: Evidence gathering ──────────────────────────────────────────
    console.print("[cyan]Fetching evidence...[/cyan]")
    fetchers = {
        "screener":     lambda: fetch_screener(ticker),
        "yfinance":     lambda: fetch_yfinance(ticker),
        "shareholding": lambda: fetch_shareholding(ticker),
        "tijori":       lambda: fetch_tijori(ticker),
        "nse":          lambda: fetch_nse_announcements(ticker),
    }
    evidence: dict[str, str] = {}
    with console.status("[cyan]Fetching data sources...[/cyan]", spinner="dots") as status:
        for source, fn in fetchers.items():
            status.update(f"[cyan]Fetching {source}...[/cyan]")
            t0 = time.monotonic()
            try:
                evidence[source] = fn()
                elapsed = time.monotonic() - t0
                console.print(f"  [green]✓[/green] {source:<12} [dim]{elapsed:.1f}s[/dim]")
            except Exception as exc:
                elapsed = time.monotonic() - t0
                console.print(f"  [red]✗[/red] {source:<12} [dim]{elapsed:.1f}s[/dim]  [red]{exc}[/red]")
                evidence[source] = f"FETCH_FAILED: {exc}"

    if save_fixtures:
        fixture_dir.mkdir(exist_ok=True)
        path = fixture_dir / f"{ticker}_evidence.json"
        path.write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"  [dim]saved {path.name}[/dim]")

    # ── Phase 3: Synthesis ───────────────────────────────────────────────────
    console.print()
    with console.status("[cyan]Synthesising (extended thinking)...[/cyan]", spinner="dots"):
        t0 = time.monotonic()
        text, score = synthesise(ticker, company_name, evidence)
        elapsed = time.monotonic() - t0
    console.print(f"  [green]✓[/green] {'synthesis':<25} [dim]{elapsed:.1f}s[/dim]")

    if save_fixtures:
        path = fixture_dir / f"{ticker}_synthesis.json"
        path.write_text(
            json.dumps({"text": text, "score": score.model_dump()}, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        console.print(f"  [dim]saved {path.name}[/dim]")

    # ── Phase 4: Thesis ──────────────────────────────────────────────────────
    console.print()
    with console.status("[cyan]Generating thesis (extended thinking)...[/cyan]", spinner="dots"):
        t0 = time.monotonic()
        verdict = generate_thesis(ticker, text)
        elapsed = time.monotonic() - t0
    console.print(f"  [green]✓[/green] {'thesis':<25} [dim]{elapsed:.1f}s[/dim]")

    if save_fixtures:
        path = fixture_dir / f"{ticker}_thesis.json"
        path.write_text(json.dumps(verdict.model_dump(), indent=2, ensure_ascii=False), encoding="utf-8")
        console.print(f"  [dim]saved {path.name}[/dim]")

    # ── Summary ──────────────────────────────────────────────────────────────
    from rich.table import Table
    console.print()
    console.rule("[bold cyan]Result[/bold cyan]")
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Munger Score:", f"[bold]{score}[/bold]")
    grid.add_row("Thesis:", f"[cyan]{verdict.one_line}[/cyan]")
    grid.add_row("Kill Switch:", verdict.kill_conditions[0])
    console.print(grid)
    console.rule()

    print_run_summary()
    return score, verdict


# ---------------------------------------------------------------------------
# LangGraph pipeline (S3)
# ---------------------------------------------------------------------------

def run_graph(
    ticker: str,
    company_name: str,
    auto_approve: bool = False,
    refresh: bool = False,
) -> None:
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

    if auto_approve:
        with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
            t0 = time.monotonic()
            for event in graph.stream(initial_state, config=config, stream_mode="updates"):
                node_name = next(iter(event))
                elapsed = time.monotonic() - t0
                console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
                status.update("[cyan]Running...[/cyan]")
                t0 = time.monotonic()
    else:
        interrupted_state = None
        with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
            t0 = time.monotonic()
            for event in graph.stream(initial_state, config=config, stream_mode="updates"):
                node_name = next(iter(event))
                elapsed = time.monotonic() - t0
                console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
                status.update("[cyan]Running...[/cyan]")
                t0 = time.monotonic()
                state = graph.get_state(config)
                if state.next and "notion_writer" in state.next:
                    interrupted_state = state
                    break

        if interrupted_state:
            _handle_interrupt(graph, config, interrupted_state)

    print_run_summary()


def _handle_interrupt(graph, config: dict, state) -> None:
    from rich.panel import Panel
    from rich.prompt import Prompt
    from rich.table import Table

    score = state.values.get("munger_score")
    thesis = state.values.get("thesis")

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    if score:
        score_color = "green" if score.overall >= 7 else "yellow" if score.overall >= 5 else "red"
        grid.add_row("Munger Score:", f"[{score_color}]{score.overall}/10[/{score_color}]")
    if thesis:
        grid.add_row("Thesis:", f"[cyan]{thesis.one_line}[/cyan]")
        grid.add_row("Falsifiable:", str(thesis.falsifiable))
        grid.add_row("Kill switch:", thesis.kill_conditions[0])
    console.print(Panel(grid, title="[bold cyan]Review Required — Notion write pending[/bold cyan]", border_style="yellow"))

    from tmmf.core.console import pause_timer, resume_timer
    pause_timer()
    answer = Prompt.ask("\nApprove and write to Notion?", choices=["approve", "reject"])
    resume_timer()
    if answer == "approve":
        console.print()
        with console.status("[cyan]Writing to Notion...[/cyan]", spinner="dots") as status:
            t0 = time.monotonic()
            for event in graph.stream(None, config=config, stream_mode="updates"):
                node_name = next(iter(event))
                elapsed = time.monotonic() - t0
                console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
                status.update("[cyan]Running...[/cyan]")
                t0 = time.monotonic()
    else:
        console.print("[yellow]Rejected — graph ended without Notion write.[/yellow]")


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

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
        help="Skip human-in-the-loop interrupt; write to Notion automatically (graph mode only).",
    )
    ap.add_argument(
        "--legacy",
        action="store_true",
        help="Use the Sprint 1/2 functional pipeline instead of the LangGraph graph.",
    )
    ap.add_argument(
        "--save-fixtures",
        action="store_true",
        help="(Legacy mode only) Save each phase output as JSON to tests/fixtures/.",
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

    if args.legacy:
        run(args.ticker, company_name, args.save_fixtures)
    else:
        run_graph(args.ticker, company_name, auto_approve=args.auto_approve, refresh=args.refresh)
