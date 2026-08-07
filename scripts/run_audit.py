#!/usr/bin/env python3
"""Portfolio auditor runner — LangGraph auditor graph.

Usage:
    # Interactive mode — pauses before Notion write for review
    PYTHONPATH=src python3 scripts/run_audit.py

    # Dry-run — prints report without writing to Notion
    PYTHONPATH=src python3 scripts/run_audit.py --dry-run

    # Auto-approve — runs straight through, no prompts (for scheduled runs)
    PYTHONPATH=src python3 scripts/run_audit.py --auto-approve
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any, cast

# Allow running directly without installing the package
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from _cli import approve, console, print_run_summary, reset_run, score_colour, stream
from tmmf import trace

_VAULT = Path(__file__).parents[1] / "vault"


def _check_required_files() -> None:
    """Exit with a clear error if required vault files are missing."""
    needed = {
        _VAULT / "FUND_SNAPSHOT.md": "python3 scripts/build-fund-snapshot.py",
        _VAULT / "KITE_SNAPSHOT.md": "'kite snapshot' in Claude Code",
    }
    missing = {p: cmd for p, cmd in needed.items() if not p.exists()}
    if not missing:
        return
    console.print("[red]ERROR: Required vault files are missing. Run the sync scripts first.[/red]")
    for p in missing:
        console.print(f"  [red]Missing: {p}[/red]")
    console.print()
    for cmd in missing.values():
        console.print(f"  Run: [cyan]{cmd}[/cyan]")
    sys.exit(1)


def run_audit(auto_approve: bool = False, dry_run: bool = False) -> None:
    reset_run()

    from tmmf.graphs.auditor import build_auditor_graph, make_audit_thread_id

    # A dry run stops at the same place the HITL pause does — it just never asks.
    interrupt = not auto_approve
    graph = build_auditor_graph(interrupt_before_writer=interrupt)
    thread_id = make_audit_thread_id()
    config: dict[str, Any] = {"configurable": {"thread_id": thread_id}}

    initial_state: dict = {
        "holdings_raw": "",
        "research_summary": "",
        "macro_context": "",
        "missing_files": [],
        "bias_flags": [],
        "audit_report": "",
        "portfolio_health_score": 0,
        "one_action": "",
        "audit_retry_count": 0,
        "errors": [],
    }

    trace.start_run("audit")
    console.rule("[bold cyan]Munger Portfolio Audit[/bold cyan]")
    console.print(f"[dim]Thread: {thread_id}[/dim]")
    console.print()

    state = stream(
        graph, initial_state, config,
        stop_before="portfolio_journal_writer" if interrupt else None,
    )
    values = cast(dict[str, Any], state.values)
    report: str = values.get("audit_report") or ""
    score: int = values.get("portfolio_health_score") or 0
    one_action: str = values.get("one_action") or ""
    errors: list[str] = values.get("errors") or []

    if dry_run:
        _print_report(report, score, one_action, errors)
        console.print("\n[dim][DRY RUN] Report not written to Notion.[/dim]")
    elif interrupt and state.next and "portfolio_journal_writer" in state.next:
        rows = [("Portfolio Health Score:", f"[{score_colour(score)}]{score}/10[/]")]
        if one_action:
            rows.append(("One Thing:", f"[cyan]{one_action}[/cyan]"))
        if not approve(graph, config, "Review Required — Notion write pending", rows,
                       "Approve and write to Notion Portfolio Journal?"):
            console.print("[yellow]Rejected — audit ended without Notion write.[/yellow]")
            _print_report(report, score, one_action, [])

    print_run_summary()


def _print_report(report: str, score: int, one_action: str, errors: list[str]) -> None:
    console.print()
    console.rule("[bold cyan]Munger Portfolio Audit[/bold cyan]")
    if report:
        console.print(report)
    console.rule()
    console.print(f"Portfolio Health Score: [{score_colour(score)}]{score}/10[/]")
    if one_action:
        console.print(f"One Thing: [cyan]{one_action}[/cyan]")
    if errors:
        console.print(f"\n[yellow]⚠  Errors during run: {len(errors)}[/yellow]")
        for e in errors:
            console.print(f"  [red]- {e}[/red]")
    console.rule()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Run Munger Portfolio Audit.")
    ap.add_argument(
        "--auto-approve",
        action="store_true",
        help="Skip human-in-the-loop; write to Notion automatically.",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="Print the audit report without writing to Notion.",
    )
    args = ap.parse_args()

    _check_required_files()
    run_audit(auto_approve=args.auto_approve, dry_run=args.dry_run)
