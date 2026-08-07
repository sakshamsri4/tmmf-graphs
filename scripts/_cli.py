"""Shared rich console + per-run token/cost accumulator for all TMMF scripts."""
from __future__ import annotations

import logging
import os
import time

from rich.console import Console
from rich.panel import Panel
from rich.table import Table

logging.basicConfig(
    level=logging.DEBUG if os.getenv("TMMF_DEBUG") else logging.WARNING,
    format="%(levelname)s %(name)s: %(message)s",
)

console = Console()

# API pricing per million tokens — source: https://www.anthropic.com/pricing
# Model identified by checking if "haiku", "sonnet", or "opus" appears in model string.
_USD_TO_INR = 100.0

_PRICING: dict[str, dict[str, float]] = {
    "haiku":  {"input": 0.80,  "output":  4.00, "cache_read": 0.08, "cache_write":  1.00},
    "sonnet": {"input": 3.00,  "output": 15.00, "cache_read": 0.30, "cache_write":  3.75},
    "opus":   {"input": 15.00, "output": 75.00, "cache_read": 1.50, "cache_write": 18.75},
}
_DEFAULT_PRICING = _PRICING["sonnet"]


def _get_pricing(model: str) -> dict[str, float]:
    m = model.lower()
    for key in ("haiku", "sonnet", "opus"):
        if key in m:
            return _PRICING[key]
    return _DEFAULT_PRICING


def _call_cost(
    pricing: dict[str, float],
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> tuple[float, float]:
    """Return (total_cost_inr, cache_savings_inr)."""
    per = {k: v / 1_000_000 * _USD_TO_INR for k, v in pricing.items()}
    cost = (
        input_tokens * per["input"]
        + output_tokens * per["output"]
        + cache_write_tokens * per["cache_write"]
        + cache_read_tokens * per["cache_read"]
    )
    savings = cache_read_tokens * (per["input"] - per["cache_read"])
    return cost, savings

_total_cost: float = 0.0
_total_cache_savings: float = 0.0
_run_start: float = time.monotonic()
_paused_duration: float = 0.0
_pause_start: float | None = None


def reset_run() -> None:
    """Reset accumulators and run timer. Call once at the top of each script."""
    global _total_cost, _total_cache_savings, _run_start, _paused_duration, _pause_start
    _total_cost = 0.0
    _total_cache_savings = 0.0
    _paused_duration = 0.0
    _pause_start = None
    _run_start = time.monotonic()


def pause_timer() -> None:
    """Pause the run timer (call before blocking on user input)."""
    global _pause_start
    _pause_start = time.monotonic()


def resume_timer() -> None:
    """Resume the run timer (call after user input returns)."""
    global _paused_duration, _pause_start
    if _pause_start is not None:
        _paused_duration += time.monotonic() - _pause_start
        _pause_start = None


def _elapsed_seconds() -> float:
    """Return wall-clock seconds since reset_run(), excluding any paused intervals.

    If pause_timer() was called but resume_timer() has not yet been called,
    the current in-flight pause is also excluded.
    """
    in_flight = (time.monotonic() - _pause_start) if _pause_start is not None else 0.0
    return time.monotonic() - _run_start - _paused_duration - in_flight


def print_token_summary(
    model: str,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
) -> None:
    """Print a cost block after a Claude API call and accumulate totals."""
    global _total_cost, _total_cache_savings

    pricing = _get_pricing(model)
    cost, savings = _call_cost(
        pricing, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens
    )
    _total_cost += cost
    _total_cache_savings += savings

    token_str = f"{input_tokens:,} in / {output_tokens:,} out"
    if cache_read_tokens:
        token_str += f" / [yellow]{cache_read_tokens:,} cached[/yellow]"
    if cache_write_tokens:
        token_str += f" / [dim]{cache_write_tokens:,} cache↑[/dim]"

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Model:", f"[cyan]{model}[/cyan]")
    grid.add_row("Tokens:", token_str)
    grid.add_row("Cost:", f"[yellow]₹{cost:.2f}[/yellow]")
    console.print(grid)


def print_run_summary() -> None:
    """Print total time / cost / cache savings panel at end of a run."""
    elapsed = _elapsed_seconds()

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    grid.add_row("Total time:", f"{elapsed:.0f}s")
    grid.add_row("Total cost:", f"[yellow]₹{_total_cost:.2f}[/yellow]")
    grid.add_row("Cache savings:", f"[green]₹{_total_cache_savings:.2f}[/green]")
    console.print(Panel(grid, title="[bold cyan]Run Summary[/bold cyan]", border_style="cyan"))


# ---------------------------------------------------------------------------
# Shared graph-stream + HITL prompt for the run_*.py scripts
# ---------------------------------------------------------------------------

def stream(graph, initial_state, config: dict, stop_before: str | None = None):
    """Stream a graph, printing ✓ + elapsed per node. Returns the final state.

    ``stop_before``: break out once the graph is parked before that node — the
    HITL pause. ``initial_state=None`` resumes an interrupted graph.
    """
    with console.status("[cyan]Running...[/cyan]", spinner="dots") as status:
        t0 = time.monotonic()
        for event in graph.stream(initial_state, config=config, stream_mode="updates"):
            node_name = next(iter(event))
            console.print(
                f"  [green]✓[/green] {node_name:<25} [dim]{time.monotonic() - t0:.1f}s[/dim]"
            )
            status.update("[cyan]Running...[/cyan]")
            t0 = time.monotonic()
            if stop_before:
                state = graph.get_state(config)
                if state.next and stop_before in state.next:
                    return state
    return graph.get_state(config)


def approve(graph, config: dict, title: str, rows: list[tuple[str, str]], question: str) -> bool:
    """Show the review panel, ask, and write on approval. True if approved."""
    from rich.panel import Panel
    from rich.prompt import Prompt

    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="dim")
    grid.add_column()
    for label, value in rows:
        grid.add_row(label, value)
    console.print(Panel(grid, title=f"[bold cyan]{title}[/bold cyan]", border_style="yellow"))

    pause_timer()
    answer = Prompt.ask(f"\n{question}", choices=["approve", "reject"])
    resume_timer()
    if answer != "approve":
        return False
    console.print()
    stream(graph, None, config)
    return True


def score_colour(score: int) -> str:
    return "green" if score >= 7 else "yellow" if score >= 5 else "red"
