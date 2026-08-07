"""Local JSONL run tracer — receipts for every LangGraph node.

Without this a graph run is a tunnel: a ticker goes in, a Munger Score comes
out, and a wrong answer gives no way to tell *which* node was wrong — bad data
from a worker, or bad reasoning in synthesis. Those need opposite fixes.

One line per event, appended to ``traces/<label>_<date>.jsonl``:

    {"kind": "run_start", "label": "research_DIXON", "langsmith": false, ...}
    {"kind": "node", "node": "planner", "ms": 1840}
    {"kind": "llm", "provider": "deepseek", "model": "deepseek-reasoner", ...}
    {"kind": "node", "node": "worker:yfinance", "ms": 900, "error": "..."}

Design rules:
  * **Never break a run.** Tracing is a passive sink — a full disk, an
    unwritable dir, or an unserialisable value degrades to a dropped line, not
    an exception in the caller's graph.
  * **Off by default in libraries.** With no ``start_run`` the writes are
    no-ops, so importing this in ``free_llm_client`` costs nothing in tests.
  * **LangSmith is opt-in.** ``langsmith_enabled()`` only reports whether the
    env var is set; nothing here sends data anywhere. Set
    ``LANGCHAIN_TRACING_V2=true`` (+ ``LANGCHAIN_API_KEY``, and
    ``pip install langsmith``) and LangGraph does its own cloud tracing —
    at the cost of your prompts leaving the machine.
"""

from __future__ import annotations

import datetime
import json
import os
import time
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import Any, Callable, Optional

_DEFAULT_ROOT = Path(__file__).resolve().parents[3] / "traces"

_run_path: Optional[Path] = None


def _append(path: Path, row: dict) -> None:
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, default=str) + "\n")


def start_run(label: str, root: Optional[Path] = None, today: Optional[str] = None) -> Path:
    """Open a trace file for this run and return its path."""
    global _run_path
    root = root if root is not None else _DEFAULT_ROOT
    today = today or datetime.date.today().isoformat()
    root.mkdir(parents=True, exist_ok=True)
    _run_path = root / f"{label}_{today}.jsonl"
    event("run_start", label=label, langsmith=langsmith_enabled())
    return _run_path


def end_run() -> None:
    """Close the current run. Safe to call when none is open."""
    global _run_path
    _run_path = None


def event(kind: str, **fields: Any) -> None:
    """Append one event. No-op with no active run; never raises."""
    if _run_path is None:
        return
    try:
        _append(_run_path, {"kind": kind, "ts": datetime.datetime.now().isoformat(timespec="seconds"), **fields})
    except Exception:  # noqa: BLE001 — a tracer must never sink the run it watches
        pass


@contextmanager
def node(name: str):
    """Time a node, recording its duration — and its error, if it raises."""
    started = time.monotonic()
    try:
        yield
    except Exception as exc:  # noqa: BLE001 — record, then re-raise untouched
        event("node", node=name, ms=round((time.monotonic() - started) * 1000), error=f"{type(exc).__name__}: {exc}")
        raise
    event("node", node=name, ms=round((time.monotonic() - started) * 1000))


def wrap(name: str, fn: Callable) -> Callable:
    """Wrap a callable so every call leaves a ``node`` receipt."""

    @wraps(fn)
    def _traced(*args: Any, **kwargs: Any) -> Any:
        with node(name):
            return fn(*args, **kwargs)

    _traced._traced_as = name  # type: ignore[attr-defined]  — lets a test prove the wiring
    return _traced


def traced(name: str) -> Callable[[Callable], Callable]:
    """Decorator form of :func:`wrap`, applied where the node is defined."""

    def decorate(fn: Callable) -> Callable:
        return wrap(name, fn)

    return decorate


def langsmith_enabled() -> bool:
    """True when LangSmith cloud tracing is switched on via the environment."""
    return any(
        os.getenv(var, "").strip().lower() in {"1", "true", "yes"}
        for var in ("LANGCHAIN_TRACING_V2", "LANGSMITH_TRACING")
    )
