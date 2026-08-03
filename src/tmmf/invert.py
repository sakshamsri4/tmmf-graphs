"""Gate 1 — value-trap filter. One candidate → one InvertVerdict.

A cheap high-quality screen PASS is guilty until proven innocent: the
deterministic screen is blind to a SEBI ban or a lost tender. This runs a fixed
web battery (the reliability is the fixed queries) and lets the free LLM classify
the cause. Hard rule (enforced by the model): no cited reason → UNCLEAR, never
BARGAIN. Read-only — writes nothing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, model_validator

from tmmf.core import llm
from tmmf.tools import web_search

# Fixed battery — the three families that catch traps (mirrors why-is-it-cheap Step 1).
_QUERIES = [
    "{name} share price fall reason {yr}",
    "{name} SEBI OR ban OR debarment OR fraud OR probe OR lawsuit {yr}",
    "{name} promoter pledge OR stake sale OR auditor resign OR CFO exit {yr}",
]


class InvertVerdict(BaseModel):
    ticker: str
    verdict: Literal["DESERVED", "BARGAIN", "UNCLEAR"]
    cause: str            # governance / business / cyclical / technical / none
    reasons: list[str]    # cited findings ("<claim> (source)"); empty only for UNCLEAR
    watch: str

    @model_validator(mode="after")
    def _bargain_needs_cited_reason(self) -> InvertVerdict:
        if self.verdict == "BARGAIN" and not self.reasons:
            raise ValueError("BARGAIN requires a cited reason — use UNCLEAR")
        return self


def _gather(name: str, year: int, k: int = 4) -> list[web_search.Hit]:
    yr = f"{year - 1} {year}"
    hits: list[web_search.Hit] = []
    for q in _QUERIES:
        hits += web_search.search(q.format(name=name, yr=yr), k=k)
    return hits


def classify(candidate: dict, year: int = 2026) -> InvertVerdict:
    ticker = str(candidate.get("ticker") or candidate.get("name") or "?")
    name = str(candidate.get("name") or ticker)
    hits = _gather(name, year)
    hit_block = "\n".join(f"- {h.title}: {h.snippet} ({h.url})" for h in hits) or "(no results)"

    prompt = (
        f"Investigate why {name} (ticker {ticker}) might be cheap. Web findings:\n\n"
        f"{hit_block}\n\n"
        "Classify the CAUSE into one bucket: governance (SEBI/fraud/pledge/auditor exit), "
        "business (lost client, margin collapse, downgrade), cyclical (commodity/sector peak), "
        "technical (broad market/sector sell-off, no company-specific bad news), or none.\n"
        "Then give a VERDICT: DESERVED (a real, current governance/business problem), "
        "BARGAIN (a positive, cited technical/sector reason with no company-specific bad news), "
        "or UNCLEAR (no reason found).\n"
        "HARD RULE: if no company-specific reason is found, the verdict is UNCLEAR — NEVER "
        "BARGAIN. A BARGAIN requires a positive cited reason, not the mere absence of bad news.\n"
        "Cite every reason with its source. Output ONLY a JSON object inside <json></json> tags "
        'with fields: "verdict", "cause", "reasons" (array of cited strings), "watch" (one line).'
    )
    response = llm.complete(prompt, task="summarize")
    data = llm.extract_json(response)
    # extract_json returns Union[dict, list]; our prompt guarantees a dict
    if not isinstance(data, dict):
        raise ValueError("LLM response must be a JSON object, not an array")
    data["ticker"] = ticker  # authoritative from the candidate, not the model
    return InvertVerdict.model_validate(data)
