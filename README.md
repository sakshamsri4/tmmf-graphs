# tmmf-graphs

LangGraph pipelines for Munger-style equity research on Indian listed companies.
Free data sources (yfinance, Screener public pages, NSE), free LLM providers, no paid API required.

## Graphs

| Graph | Entry point | What it does |
|---|---|---|
| **Researcher** | `scripts/run_research.py TICKER "Name"` | planner → parallel free-stack fetchers → data-quality judge → Phase-1 circle-of-competence gate → four parallel graders (moat / financials / forensic / valuation) → compose → thesis judge → Notion write. `MemorySaver` checkpointing, optional HITL pause before the write. |
| **Auditor** | `scripts/run_audit.py` | 3 parallel file readers → merge → synthesis → judge → Portfolio Journal write. Reads `vault/FUND_SNAPSHOT.md`. |
| **Screen** | `scripts/run_screen.py` | shortlist → one `Send` per candidate → per-name value-trap check (web + free LLM) → `DESERVED / BARGAIN / UNCLEAR`. No checkpointer. |
| **Pipeline** | `scripts/run_pipeline.py` | chains screen → researcher (writer interrupted) into one ranked artifact. Headless, no Notion token needed. |

## Setup

```bash
pip install -r requirements.txt
cp .env.example .env      # add at least one free LLM provider key
PYTHONPATH=src python3 scripts/run_research.py TICKER "Company Name"
```

## Layout

```
src/tmmf/graphs/   one file per graph: nodes → edges → compile
src/tmmf/logic/    the reasoning the nodes delegate to (graders, invert gate, writers)
src/tmmf/tools/    data-source clients (yfinance, Screener, NSE, Notion, web, PDF)
src/tmmf/state.py  typed graph state + Pydantic verdicts
src/tmmf/{llm,trace,checkpoint}.py   the three leaf seams
scripts/_cli.py    shared rich console, graph-stream printer, approve prompt
```

`traces/<label>_<date>.jsonl` gets one JSON line per graph node and per LLM call —
always on, local-only, zero config. LangSmith is the separate opt-in cloud layer
(`LANGSMITH_TRACING=true`).

## Tests

```bash
pip install -r requirements-dev.txt
python3 -m pytest -q
```

The whole suite runs offline — every external call is mocked at the boundary.
