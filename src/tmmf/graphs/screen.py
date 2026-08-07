"""Gate 1 graph — fan out the shortlist to the invert-gate, collect verdicts.

    START → [route_candidates] → invert_gate_node (one Send per candidate) → END

No checkpointer (a screen pass is cheap and re-runnable — YAGNI). Fan-out runs
the per-name web+LLM checks concurrently; the free client's own retry absorbs
the occasional 429 from a single-key setup.
"""

from __future__ import annotations

import operator
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from tmmf import trace
from tmmf.logic.invert import InvertVerdict, classify


class ScreenState(TypedDict):
    candidates: list[dict]
    verdicts: Annotated[list[InvertVerdict], operator.add]


class _InvertGateInput(TypedDict):
    candidate: dict


def route_candidates(state: ScreenState) -> list[Send]:
    return [Send("invert_gate_node", {"candidate": c}) for c in state["candidates"]]


@trace.traced("invert_gate")
def invert_gate_node(state: _InvertGateInput) -> dict:
    candidate: dict = state["candidate"]
    try:
        verdict = classify(candidate)
    except Exception as exc:  # noqa: BLE001 — one bad name must not sink the batch
        verdict = InvertVerdict(
            ticker=str(candidate.get("ticker") or "?"),
            verdict="UNCLEAR",
            cause="error",
            reasons=[f"classify failed: {exc}"],
            watch="",
        )
    return {"verdicts": [verdict]}


def build_screen_graph():
    g = StateGraph(ScreenState)
    g.add_node("invert_gate_node", invert_gate_node)
    g.add_conditional_edges(START, route_candidates, ["invert_gate_node"])
    g.add_edge("invert_gate_node", END)
    return g.compile()
