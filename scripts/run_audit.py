#!/usr/bin/env python3
"""Portfolio auditor runner — LangGraph auditor graph.

Usage:
    # Interactive mode — pauses before Notion write for review
    PYTHONPATH=src python3 scripts/run_audit.py

    # Dry-run — prints report without writing to Notion
    PYTHONPATH=src python3 scripts/run_audit.py --dry-run

    # Auto-approve — runs straight through, no prompts (for scheduled runs)
    PYTHONPATH=src python3 scripts/run_audit.py --auto-approve

    # Override vault directory (for testing)
    PYTHONPATH=src python3 scripts/run_audit.py --vault-dir /path/to/vault
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import Any, cast

# Allow running directly without installing the package
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))

from tmmf.core import trace
from tmmf.core.console import console, print_run_summary, reset_run


def _check_required_files(vault_dir: Path) -> None:
    """Exit with a clear error if required vault files are missing."""
    fund_snapshot = vault_dir / "FUND_SNAPSHOT.md"
    kite_snapshot = vault_dir / "KITE_SNAPSHOT.md"
    missing: list[str] = []
    if not fund_snapshot.exists():
        missing.append(str(fund_snapshot))
    if not kite_snapshot.exists():
        missing.append(str(kite_snapshot))

    if missing:
        console.print("[red]ERROR: Required vault files are missing. Run the sync scripts first.[/red]")
        for f in missing:
            console.print(f"  [red]Missing: {f}[/red]")
        console.print()
        if not fund_snapshot.exists():
            console.print("  Run: [cyan]python3 scripts/build-fund-snapshot.py[/cyan]")
        if not kite_snapshot.exists():
            console.print("  Run: [cyan]'kite snapshot' in Claude Code[/cyan]")
        sys.exit(1)


def _stream_nodes(graph: Any, initial_state: dict, config: dict) -> tuple[list[tuple[str, float]], Any]:
    """Stream graph nodes, printing spinner + ✓ per node. Returns (completions, last_state)."""
    completions: list[tuple[str, float]] = []
    last_state = None

    with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
        t0 = time.monotonic()
        for event in graph.stream(initial_state, config=config, stream_mode="updates"):
            node_name = next(iter(event))
            elapsed = time.monotonic() - t0
            console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
            completions.append((node_name, elapsed))
            status.update("[cyan]Running...[/cyan]")
            t0 = time.monotonic()

    last_state = graph.get_state(config)
    return completions, last_state


def _stream_nodes_with_interrupt(graph: Any, initial_state: dict, config: dict) -> tuple[list[tuple[str, float]], Any, bool]:
    """Stream until interrupt or completion. Returns (completions, state, interrupted)."""
    completions: list[tuple[str, float]] = []
    interrupted_state = None
    interrupted = False

    with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
        t0 = time.monotonic()
        for event in graph.stream(initial_state, config=config, stream_mode="updates"):
            node_name = next(iter(event))
            elapsed = time.monotonic() - t0
            console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
            completions.append((node_name, elapsed))
            status.update("[cyan]Running...[/cyan]")
            t0 = time.monotonic()
            state = graph.get_state(config)
            if state.next and "portfolio_journal_writer" in state.next:
                interrupted_state = state
                interrupted = True
                break

    if not interrupted:
        interrupted_state = graph.get_state(config)

    return completions, interrupted_state, interrupted


def run_audit(auto_approve: bool = False, dry_run: bool = False, vault_dir: Path | None = None) -> None:
    reset_run()

    from tmmf.graphs.auditor import build_auditor_graph, make_audit_thread_id

    graph = build_auditor_graph(interrupt_before_writer=(not auto_approve and not dry_run))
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
    console.rule(f"[bold cyan]Munger Portfolio Audit[/bold cyan]")
    console.print(f"[dim]Thread: {thread_id}[/dim]")
    console.print()

    if dry_run:
        with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
            t0 = time.monotonic()
            for event in graph.stream(initial_state, config=config, stream_mode="updates"):
                node_name = next(iter(event))
                elapsed = time.monotonic() - t0
                console.print(f"  [green]✓[/green] {node_name:<25} [dim]{elapsed:.1f}s[/dim]")
                status.update("[cyan]Running...[/cyan]")
                t0 = time.monotonic()
                if node_name == "audit_judge_node":
                    break

        state = graph.get_state(config)
        values = cast(dict[str, Any], state.values)
        report: str = values.get("audit_report") or ""
        score: int = values.get("portfolio_health_score") or 0
        one_action: str = values.get("one_action") or ""
        errors: list[str] = values.get("errors") or []

        _print_report(report, score, one_action, errors)
        console.print("\n[dim][DRY RUN] Report not written to Notion.[/dim]")
        print_run_summary()
        return

    if auto_approve:
        _stream_nodes(graph, initial_state, config)
    else:
        _completions, state, interrupted = _stream_nodes_with_interrupt(graph, initial_state, config)
        if interrupted:
            _handle_interrupt(graph, config, state)
            print_run_summary()
            return

    print_run_summary()


def _print_report(report: str, score: int, one_action: str, errors: list[str]) -> None:
    from rich.panel import Panel
    console.print()
    console.rule("[bold cyan]Munger Portfolio Audit[/bold cyan]")
    if report:
        console.print(report)
    console.rule()
    score_color = "green" if score >= 7 else "yellow" if score >= 5 else "red"
    console.print(f"Portfolio Health Score: [{score_color}]{score}/10[/{score_color}]")
    if one_action:
        console.print(f"One Thing: [cyan]{one_action}[/cyan]")
    if errors:
        console.print(f"\n[yellow]⚠  Errors during run: {len(errors)}[/yellow]")
        for e in errors:
            console.print(f"  [red]- {e}[/red]")
    console.rule()


def _handle_interrupt(graph: Any, config: dict[str, Any], state: Any) -> None:
    from rich.panel import Panel
    from rich.prompt import Prompt
    from rich.table import Table

    values = cast(dict[str, Any], state.values)
    report: str = values.get("audit_report") or ""
    score: int = values.get("portfolio_health_score") or 0
    one_action: str = values.get("one_action") or ""

    score_color = "green" if score >= 7 else "yellow" if score >= 5 else "red"
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Portfolio Health Score:", f"[{score_color}]{score}/10[/{score_color}]")
    if one_action:
        grid.add_row("One Thing:", f"[cyan]{one_action}[/cyan]")
    console.print(Panel(grid, title="[bold cyan]Review Required — Notion write pending[/bold cyan]", border_style="yellow"))

    from tmmf.core.console import pause_timer, resume_timer
    pause_timer()
    answer = Prompt.ask("\nApprove and write to Notion Portfolio Journal?", choices=["approve", "reject"])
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
        console.print("[yellow]Rejected — audit ended without Notion write.[/yellow]")
        _print_report(report, score, one_action, [])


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
    ap.add_argument(
        "--vault-dir",
        default=None,
        help="Override vault directory path (default: vault/ in project root).",
    )
    args = ap.parse_args()

    vault_path = Path(args.vault_dir) if args.vault_dir else Path(__file__).parents[1] / "vault"
    _check_required_files(vault_path)

    run_audit(auto_approve=args.auto_approve, dry_run=args.dry_run, vault_dir=vault_path)
