---
name: munger-company-researcher
description: |
  Charlie Munger-style deep research on any NSE/BSE-listed company. Trigger on:
  "research [company] like Munger", "Munger deep dive on [company]",
  "what does Munger think of [company]", "analyze [company] like Charlie",
  "deep dive [company]", "research [ticker]", "is [company] a good business",
  "run Munger checklist on [company]", "add [company] to research vault".
  Fetches live data from yfinance, the Screener.in public page, nsepython, Tijori,
  and MoSPI macro data. Produces a structured scorecard + full report.
  Saves to Notion Munger Research Vault (data source: 6fe882f6-f906-4c35-b3ba-bdc47801a133).
  Always trigger for any company research request, even if phrased casually.
version: "2.0"
argument-hint: 'Required: company name or NSE/BSE ticker, e.g. "HDFC Bank" or "HDFCBANK"'
scope: "hybrid"
triggers:
  - "research [company] like Munger"
  - "Munger deep dive on [company]"
  - "what does Munger think of [company]"
  - "analyze [company] like Charlie"
  - "deep dive [company]"
  - "research [ticker]"
  - "is [company] a good business"
  - "run Munger checklist on [company]"
  - "add [company] to research vault"
dependencies:
  skills:
    - macro-context-refresher  # run Claude-native in Step 1E if cache is stale or missing
  mcp:
    - "Notion MCP — read/write Munger Research Vault (6fe882f6-f906-4c35-b3ba-bdc47801a133)"
    - "Apify MCP (@apify/actors-mcp-server) — call-actor tool, actor apify~rag-web-browser"
  external:
    - "yfinance — price, valuation, 5-yr statements, forward EPS / analyst consensus / target / #analysts (via scripts/fetch_fundamentals.py)"
    - "Screener.in public page — 10-yr financials, ROCE, working-capital days, peers (best-effort), shareholding (via scripts/fetch_fundamentals.py)"
    - "nsepython — promoter/FII/DII shareholding + trend, corporate announcements/governance (via scripts/fetch_fundamentals.py)"
    - "Kite instruments dump (api.kite.trade/instruments) — ticker→identity resolver (no auth)"
    - "Tijori Finance — segment revenue, moat indicators (fetched via Apify MCP — apify~rag-web-browser)"
---

# Munger Company Researcher

A Charlie Munger-style deep research framework for Indian equities.
Grounded in *Poor Charlie's Almanack* — specifically the seven-phase
business quality checklist Munger applies before owning any business.

**Philosophy:** *"All I want to know is where I'm going to die, so I'll
never go there. Invert, always invert."*

---

## Output Contract

Before this skill is complete, all of the following must be true:

- [ ] Company name and ticker confirmed (Step 0)
- [ ] All data sources fetched or explicitly marked unavailable (Step 1)
- [ ] All 7 phases completed — or Phase 1 returned FAIL and rejection saved to Notion
- [ ] Phase 4 forensic battery run — each of the 14 questions graded 🔴/🟡/🟢/⚪ — and the Step 3 veto applied (any 🔴 caps the Munger Score ≤ 4/10 → Decision = REJECT/AVOID)
- [ ] Munger Score computed from weighted phases (Step 3)
- [ ] Scorecard and full report generated (Step 4)
- [ ] Existing vault entry checked before saving — update if found, create only if missing (Step 5)
- [ ] Graph relationships proposed: cited `DEPENDS_ON`/`EXPOSED_TO`/`OWNS_STAKE_IN` triples appended to `vault/GRAPH/agent_triples.jsonl` and printed (closed vocabulary; every line sourced; derived not invented) — or none, if no real dependency surfaced (Step 4)
- [ ] Phase 6 kill scenarios each carry a `Watch:` line (current reading + direction, or `no public number — …, unmonitored`); the Phase 6 graph edges carry the matching `watch` prop
- [ ] Notion save confirmed with page link returned to user

---

## Step 0: Identify the Company

Extract from user input:
- Company name + NSE/BSE ticker
- If ticker unknown, search Screener.in to confirm
- Confirm exchange: NSE preferred, BSE for SME/unlisted segments

---

## Step 1: Fetch All Data Sources in Parallel

Run all fetches simultaneously — do not wait for one before starting the next.

**The analyst flow uses a free, no-login source stack** — no Trendlyne, no bselib:

- **yfinance** → price, market cap, PE/PB, ROE, margins, 5-yr statements, and **forward EPS /
  analyst consensus / target price / # analysts** (the dimension Trendlyne used to own — works
  even for thin-coverage tickers).
- **Screener public page** (`screener.in/company/{SYM}/consolidated/`, no login) → 10-yr
  P&L/BS/CF, **ROCE**, working-capital days, peers (best-effort — peers table is AJAX, often
  empty), shareholding.
- **nsepython** (`corporate-share-holdings-master` + `corporate-announcements`) →
  promoter/FII/DII shareholding **+ multi-quarter trend** and corporate
  announcements/governance.
- **Kite instruments dump** (`api.kite.trade/instruments`, no auth) → ticker→identity (NSE
  symbol, BSE code, ISIN, name) via the resolver; cached in `vault/TICKER_IDENTITY.json`.

PEG is **derived** (PE ÷ 3-yr EPS growth) — no source provides it directly.

**Single entry point:** `python3 scripts/fetch_fundamentals.py TICKER [--refresh]` resolves
the ticker and pulls yfinance + Screener + NSE in one shot, writing
`fundamentals-cache/<TICKER>.json` and printing a one-line summary. Run it before research so
the token-heavy data stays out of agent context (Max-native replacement for the old Trendlyne
fetch+index subagent — no paid API, no login). Steps 1A–1D below describe the dimensions that
JSON contains; read the cached file rather than re-fetching per step.

Run all four steps in parallel.

### 1A — Financials (Screener public page + yfinance)

Read from `fundamentals-cache/<TICKER>.json` (written by `scripts/fetch_fundamentals.py`). It
combines two free, no-login sources:

**Screener public page** (`screener.in/company/{SYM}/consolidated/`, no login):
- 10-year P&L: Sales, Profit, EPS, OPM%
- Balance sheet: Debt, Equity, Reserves, CWIP
- Cash flows: CFO, FCF per year
- **ROCE**, working-capital days
- Peer comparison table (best-effort — the peers table is AJAX-loaded and is often empty)
- Shareholding pattern

**yfinance:**
- Price, market cap, PE, PB
- ROE, operating/net margins
- 5-year income statement / balance sheet / cash flow

PEG is **derived** (PE ÷ 3-yr EPS growth) — no source provides it directly. FCF yield is
computed from yfinance FCF ÷ market cap.

If `fetch_fundamentals.py` has not been run for this ticker (or `--refresh` is needed), run it
first: `python3 scripts/fetch_fundamentals.py TICKER`. Each free source is an
individually-fragile scrape; the JSON marks any dimension it could not retrieve so you can
score conservatively (see Data Fallback Rules).

### 1B — Forward Estimates + Shareholding (yfinance + nsepython)

This is the dimension Trendlyne used to own. It now comes from `fundamentals-cache/<TICKER>.json`:

**yfinance forward estimates / analyst coverage:**
- Forward EPS (next 1–2 years)
- Analyst consensus (recommendation), target price (low / mean / high), # analysts covering
- Works even for thin-coverage tickers

**nsepython shareholding (`corporate-share-holdings-master`):**
- Promoter %, FII %, DII %, public % — current
- **Multi-quarter trend** (rising/falling promoter, FII/DII accumulation or exit)

Extract:
- Forward EPS for next 1–2 years
- Analyst consensus + target price + # analysts
- Promoter / FII / DII holdings + trend

> The proprietary Trendlyne DVM / MOM / Valuation composite scores and the Trendlyne Checklist
> are **dropped** — they never fed the Munger Score and are noise for buy-and-hold. Concall
> highlights come from Step 1I (local concall transcript) instead.

### 1C — Tijori Finance

Apify MCP call:
```
actorId: apify~rag-web-browser
input:
  startUrls: [{"url": "https://tijorifinance.com/company/[TICKER]/"}]
  query: "segment revenue breakdown, moat indicators pricing power market share
          switching costs, key risks flagged, business quality indicators"
```

Extract from markdown output:
- Segment revenue breakdown
- Moat indicators: pricing power, market share, switching costs
- Key risks flagged
- Business quality indicators

### 1D — Governance (nsepython corporate-announcements)

Read from `fundamentals-cache/<TICKER>.json` — the NSE `corporate-announcements` feed
(fetched via nsepython, no login):

- SEBI actions / show-cause notices (surfaced as announcements)
- Board-meeting intimations
- Promoter pledge changes (disclosed as announcements)
- Auditor / CFO / CEO changes, related-party disclosures, concall intimations (where filed)

Extract:
- Any SEBI actions or show-cause notices
- Auditor or CFO changes
- Promoter pledge changes
- Related party transaction disclosures
- Concall intimations (get date of most recent)

> nsepython's quote endpoints are 403-blocked and not used; only the announcements +
> shareholding endpoints are. Corporate-action history (dividends, splits, buybacks) and
> bulk deals are no longer pulled per-run — they were rarely load-bearing for the Munger Score;
> use the announcements feed for material capital-action events.

### After Steps 1A–1D Complete

```
💰 Token Savings
   fetch_fundamentals.py (Steps 1A + 1B + 1D): free yfinance + Screener + NSE → one JSON,
     read from disk — no paid API, no login, no token-heavy PDF in agent context
   Apify actor runs: ~1 (Tijori only)
   Raw HTML avoided: ~8,000–15,000 tokens (Trendlyne PDF + Screener scrape both gone)
   Claude ingested:  ~2,000–4,000 tokens
```

### 1E — MoSPI Macro Context (for sector-level understanding)

1. Search Notion for the `"Macro Context Cache"` page.
2. **If found and the company's sector is covered with fresh data** (check `Fresh until` date per indicator): extract the relevant indicators directly. No MoSPI calls needed.
3. **If missing, sector not covered, or data is stale**: run the `macro-context-refresher` skill **Claude-native** (Claude calls the MoSPI MCP directly — no Gemini). After it returns, read the updated `"Macro Context Cache"` page from Notion.

All MoSPI fetching goes through `macro-context-refresher` (now Claude-native), not ad-hoc inline calls.

Skip this step entirely only for pure-play services businesses where no sector mapping exists in the refresher's indicator list.

**Market-regime cycle caution (optional overlay):** if `regime-cache/regime_data_*.json`
exists, run `python3 scripts/scout_regime.py` and read the **TILT** + this company's
sector line. Use it as *context only* — a caution flag, never a buy trigger (this stays
Munger buy-and-hold, not momentum). A **late/expensive tape** (CONSTRUCTIVE tilt + the name
already far above its own 200-DMA / near 52-wk high) tightens Phase 5 (demand a bigger margin
of safety) and sharpens the Phase 7 kill-switch; a **washed-out tape** (RISK-ON) on a quality
name is mild support for the valuation being a genuine discount (cross-check with Step 1L).

### 1F — SOIC Research Vault (Second Opinion)

Query the SOIC Research Vault in Notion for any content tagged with this company's ticker.

Use `mcp__claude_ai_Notion__notion-search` with:
- `data_source_url`: `collection://0868ae2c-f098-416f-8327-563f639a11a4`
- `query`: the ticker symbol (e.g., "NAM-INDIA", "PERSISTENT", "GRAVITA")
- `page_size`: 5
- `max_highlight_length`: 0

For each result returned, fetch the page using `mcp__claude_ai_Notion__notion-fetch` to retrieve:
- `Summary` — SOIC's full analysis of the company
- `Key Insight` — their single core thesis
- `Valuation Data` — specific numbers they highlighted (PE, ROCE, margins, targets)
- `Cautionary Examples` — risks or red flags SOIC raised
- `Video Type` — weight accordingly: `full_analysis` > `results_review` > `interview` > `clip`
- `Published At` — entries older than 12 months carry reduced weight

**If no results found:** mark as "No SOIC coverage" and continue. Do not block research.

**What to carry forward into synthesis (Phases 5–7):**
- Whether SOIC's thesis aligns or conflicts with your emerging Munger view
- Any valuation anchors SOIC used (cross-check against your Phase 5 numbers)
- Any cautionary flags SOIC raised that your data sources may have missed

**This is a second opinion, not a primary source.** If SOIC is bullish and your Munger analysis raises concerns, the Munger analysis wins. If SOIC flags something your data didn't surface, investigate it before scoring.

Token cost: ~300–800 tokens (1 search + 1–2 page fetches)

---

### 1G — Web Search for Recent News
```
Search: "[Company name] NSE latest news 2026"
Search: "[Company name] management interview 2026"
Extract: any recent material events, leadership changes, new contracts,
         regulatory developments not captured in filings
```

### 1H — Annual Report Cache (Local)

Check `annual-reports/[TICKER]/` for the latest file (generated by `fetch_annual_report.py`).

**Priority order:**
1. `FY*-summary.md` — Sonnet-generated Munger-focused research note (highest quality). Contains: Revenue & Profit drivers, Margin Trend, Capital Allocation, Balance Sheet, Key Risks, Forward Outlook, Management Tone assessment.
2. `DRHP-summary.md` — Sonnet summary of the DRHP (for new listings without annual reports). Contains: Business Overview, Risk Factors, Objects of the Issue.
3. `FY*.md` (raw) — Regex extraction of MD&A, Auditor Report, Director's Report (≤4,000 chars each). Fallback when no summary exists.
4. `DRHP.md` (raw) — Regex extraction of DRHP sections. Last-resort fallback.
- If no file found: note "No annual report cached" and continue.

> `extract_ar_sections` now also surfaces the **related-party transactions**, **managerial
> remuneration**, and **contingent-liabilities** sections — exactly where a misaligned promoter
> shows up. These feed the Phase 4 forensic battery (A1, A2, B3).

Run `python scripts/fetch_annual_report.py TICKER` before research. This downloads the PDF via Drive, converts via Docling, AND generates the Sonnet summary automatically. Both `FY*-summary.md` and `FY*.md` are written in one command.

### 1I — Concall Transcript Cache (Local)

Check `concalls/[TICKER]/` for the latest file (generated by `fetch_concall.py`).

**Priority order:**
1. `*-summary.md` — Sonnet-generated Q&A digest (highest quality). Contains: Reported Numbers, Volume & Revenue Drivers, Margin Commentary, Guidance, Key Analyst Pushback, Red Flags, One-Line Thesis Check.
2. `*.md` (raw) — Regex extraction of Q&A and guidance sections (≤4,000 chars each). Fallback when no summary exists.
- If no file found: note "No concall transcript cached" and continue — use WebSearch (Step 1G) for management-commentary colour as a fallback.

Run `python scripts/fetch_concall.py TICKER` before research. This downloads the transcript PDF from Drive, converts via Docling, AND generates the Sonnet summary automatically.

### 1J — Superinvestor Ownership (Coattail Context)

The coattail/cloning routine maintains an investor-centric view of ~25 Indian superinvestors. Use it
as a **second opinion on smart-money positioning** for this company — analogous to the SOIC step (1F),
but money-flow rather than narrative.

1. **Graph-first (if available):** if `.memory-venv/` + `.memory/` exist locally, prefer the
   connected-memory graph — run `.memory-venv/bin/python scripts/memory.py ingest` (mandatory
   same-session rebuild; a stale graph misleads) then
   `.memory-venv/bin/python scripts/memory.py ownership TICKER` for a query-shaped answer to
   "which giants hold/buy/trim this name". **Fallback:** read the local digest
   `vault/SUPERINVESTOR_PROFILES.md` (written by `find_clones.py --profiles`; refreshed quarterly
   by the cloning routine), then the **Superinvestor Profiles** Notion DB if the digest is absent.
   The graph is a projection of that same digest — same facts, never a separate source of truth.
2. Scan for this company's name/ticker across the per-giant sections and the **Cross-Giant Patterns**
   block. Extract:
   - **Which giants hold it**, and at what **conviction tier** (Top 5 / Top 10 / smaller) and book weight.
   - Whether any giant is **buying / adding** it this quarter (especially a 🆕 fresh buy), **trimming**, or
     has **exited** it.
   - Whether it appears as a **common buy** (≥2 giants buying) or **common exit** (≥2 giants leaving) — the
     strongest coattail signals.
   - The multi-quarter **trajectory** (scaling up vs winding down).

**Carry into synthesis (Phases 2, 4, 5):**
- Multiple independent giants holding/buying at high conviction = a **supportive** signal (but never a
  substitute for the Munger checklist — confluence is where to look, not whether to own).
- A giant **trimming or exiting** a name you're bullish on is a **caution flag** — investigate why before scoring.
- Note **related-giant caveats** (e.g. the Javeri entities are not independent) — don't double-count them.

**If the company is not in the digest:** note "No superinvestor coverage" and continue. Absence is itself
mild information (the tracked giants don't hold it at the >1% disclosure threshold).

Token cost: ~one local file read (or 1 Notion fetch on fallback).

### 1K — Playbook (cross-company lessons)

The per-company vault holds facts/experiences/instructions for *this* ticker. The **Playbook**
holds the cross-cutting layer the vault can't — lessons that generalise ACROSS tickers (concession-
multiple caps, sector-wide red flags, capital-allocation patterns). Load it before scoring:

    python3 scripts/playbook.py show --sector "<this company's Sector>"

Read the printed block. Carry any applicable lesson into Phases 2/3/5 as prior wisdom (e.g. a known
sector valuation cap tightens Phase 5; a recurring cash-conversion red flag sharpens Phase 3). Absence
is fine — `_No playbook lessons yet._` just means nothing has been distilled for this scope yet.

Token cost: ~one local CLI call (free, no network).

### 1L — Why Is It Cheap? (mandatory invert web check)

If the fundamentals look cheap for the quality (low PEG, high earnings yield, or a large
drawdown from the 52-week high — the India screen flags these as `needs_invert`), the market
is usually pricing in something the financials cannot show. **Do not skip this.** Run an
explicit inversion web search before scoring Phase 4/5/6:

    WebSearch: "<Company> share price fall reason 2025 2026"
    WebSearch: "<Company> SEBI OR debarment OR ban OR fraud OR complaint OR pledge"

**Two governance searches that feed the Phase 4 forensic battery** (A6 + C3) — run these every
time, not only when the name looks cheap:

    WebSearch: "<Company> IiAS OR SES proxy advisory recommendation AGAINST remuneration OR related party 2025 2026"
    WebSearch: "<promoter name> other companies OR group entities OR related party <Company>"

The proxy-advisory search feeds **C3** (an "AGAINST" verdict on remuneration/RPT/related
appointment is a 🔴); the promoter's-other-companies search feeds **A6** (a competing or
undisclosed related business that could migrate value is a 🔴). If a search returns nothing,
mark that question **⚪ — never 🟢** (Phase 4 rule: absence of evidence is not safety).

Extract: any regulatory action, government/customer ban, accounting concern, promoter
pledge/exit, or FII exodus. Carry findings into Phase 4 (management/governance, incl. A6/C3),
Phase 5 (is the discount deserved?), and Phase 6 (inversion). If a real red flag surfaces, the
cheapness is a *trust discount*, not a bargain — say so explicitly and gate the verdict on it.

> This exists because the free NSE announcements feed returns 0 — governance events never reach
> `fetch_fundamentals.py`'s JSON, so WebSearch is the only path to them. (Playbook: "a cheap
> high-ROCE PASS is guilty until proven innocent.")

---

## Step 2: Run the Seven-Phase Munger Analysis

Apply each phase strictly. Do not skip any. Mark each with a score.

---

### PHASE 1 — Circle of Competence Gate

**Question:** Can this business be understood by a rational, intelligent
person in 10 minutes?

Test:
- Explain the business model in 2 sentences
- Explain how it makes money (revenue mechanism)
- Explain how it could lose money (failure mechanism)
- Is the business model stable or does it require constant reinvention?

**Score:** PASS / CAUTION / FAIL
- PASS: Business is simple, understandable, predictable
- CAUTION: Business is understandable but has complex dependencies
- FAIL: Business requires specialized knowledge to evaluate; stop here

*If FAIL: state why, do not continue, save as "Rejected" with reason.*

---

### PHASE 2 — Business Quality & Moat

**Munger's moat test:** A great business must have a durable competitive
advantage that protects returns on capital. Identify which type:

| Moat Type | Evidence to Look For |
|---|---|
| **Toll Bridge** | Essential infrastructure; customers have no alternative |
| **Brand** | Premium pricing; customer loyalty data; advertising efficiency |
| **Network Effect** | Value increases with users; switching destroys value |
| **Switching Cost** | High cost/friction to switch; multi-year contracts |
| **Cost Advantage** | Scale, IP, process advantage that others cannot replicate |
| **Regulatory** | License, concession, government contract lock-in |

**Pricing power test:** Has the company raised prices in the last 3 years
without losing revenue market share? Check OPM% trend — if margins are
expanding despite volume growth, that is pricing power.

**ROIC vs WACC test:**
- ROCE consistently > 20% = strong moat
- ROCE 12–20% = adequate moat
- ROCE < 12% = weak or no moat

**Working capital dynamics:**
- Negative working capital days = customers pay before suppliers = float = moat signal
- Positive and growing WC days = deteriorating quality

**Score:** Strong Moat / Narrow Moat / No Moat

---

### PHASE 3 — 10-Year Financial Quality

**Munger's principle:** Great businesses show consistent, predictable
financials over long periods. Volatility is a red flag.

Check all of these from 10-year Screener data:

**Revenue quality:**
- Sales CAGR (3yr, 5yr, 10yr) — should be consistent, not erratic
- Revenue concentration — single-customer risk if >25% from one source

**Profit quality:**
- Profit CAGR vs Sales CAGR — should be equal or higher (margin expansion)
- OPM% trend — stable or improving

**Cash flow quality (most important for Munger):**
```
CFO/Operating Profit ratio — must be >70% consistently
  >100%: Exceptional — earnings understating cash generation
  70-100%: Good — profits are real
  50-70%: Acceptable — monitor
  <50%: RED FLAG — earnings may not be real cash

FCF trend — must be positive in most years
  Negative FCF in capex years is acceptable IF CFO is positive
  Negative CFO + negative FCF = serious warning
```

**Balance sheet quality:**
- Debt trajectory: is debt growing faster than EBITDA? (red flag)
- CWIP: large CWIP with no revenue = capital being deployed, monitor
- Goodwill: large goodwill from acquisitions = potential writedown risk

**Return on equity trend:**
- ROE 10yr, 5yr, 3yr, last year — should be stable or improving
- ROE driven by leverage is not quality — check D/E

**Score:** High Quality / Adequate / Concerning / Poor

---

### PHASE 4 — Management Quality (Forensic Incentive Battery)

**Munger's principle:** *"Show me the incentive and I'll show you the outcome."*
Invest in businesses so good that an idiot could run them — but a crook running a
wonderful business is uninvestable at any price. So Phase 4 is **not** freeform prose:
run the **fixed 14-question forensic battery** below on every company, grade each finding
🔴 / 🟡 / 🟢 (or ⚪ if it cannot be verified), and let the roll-up in Step 3 veto the score.

Sources are already in the flow (the `fetch_fundamentals` JSON, the AR sections from Step 1H —
now including **related-party transactions, managerial remuneration, and contingent liabilities**
— the concall from Step 1I, the shareholding/announcements) unless a row is marked `WEB` (from the
Step 1L invert searches: proxy-advisory + promoter's-other-companies).

#### A. Whose pocket does the cash flow into? (incentive alignment)

| # | Question | Source | 🔴 (veto) | 🟡 (dock) | 🟢 |
|---|---|---|---|---|---|
| A1 | Managerial remuneration growing faster than profit / egregious vs norms? | AR remuneration table | Pay rising while profit flat/falling, or >~10% of PAT to promoter-directors | Creeping ahead of profit | In line, stable |
| A2 | Related-party transactions siphoning value? | AR related-party notes | Large + rising + margin-dilutive flows to promoter entities | Present but small/stable | Negligible |
| A3 | Cash returned, or hoarded at low incremental ROIC? | AR cashflow + capital-allocation | — | Retaining at low incremental ROCE | Returns cash, or reinvests at high ROCE |
| A4 | Dilution to insiders via cheap ESOP/warrants? | AR + shareholding | Repeated cheap issuance to promoter group | Mild ESOP creep | None / fair-value |
| A5 | Promoter pledging? | `fetch_fundamentals` JSON | >30% pledged | >10% | None |
| A6 | Promoter's other companies competing for capital/attention or siphoning value? | `WEB` | Competing/undisclosed related biz that could migrate value | Distractions exist | Focused, clean |

#### B. Is the reported profit even real? (accounting quality)

| # | Question | Source | 🔴 | 🟡 | 🟢 |
|---|---|---|---|---|---|
| B1 | CFO vs reported profit — cash conversion gap? | JSON + AR cashflow | CFO persistently ≪ profit, no capex reason | One-off gap | CFO ≥ profit |
| B2 | Receivables/inventory outrunning sales? | AR balance sheet | Severe + rising + margin pressure | Working-capital bloat | Stable / negative WC |
| B3 | Contingent liabilities vs net worth? | AR contingent-liab schedule | > ~50% of net worth, or a live existential case | Material but bounded | Immaterial |
| B4 | Auditor signals? | AR auditor report + announcements | Qualification or resignation | Emphasis-of-matter | Clean, reputable auditor |
| B5 | Earnings quality — profit mostly non-operating / aggressively capitalised? | AR P&L + notes | Profit largely one-off/non-operating | Large "other income" share | Operating-driven |

#### C. Will the moat survive, and does management tell the truth? (durability & honesty)

| # | Question | Source | 🔴 | 🟡 | 🟢 |
|---|---|---|---|---|---|
| C1 | Promised vs delivered — last year's guidance vs actual? | concall + prior AR | Repeatedly overpromises, misses, reframes | One miss owned honestly | Delivers / underpromises |
| C2 | What did management deflect under analyst pushback? | concall Q&A | — | Evasive on a material issue | Direct |
| C3 | Proxy-advisory (IiAS/SES) verdict on governance resolutions? | `WEB` | "AGAINST" on remuneration/RPT/related appointment | Mixed | Clean / FOR |

**Grade every finding 🔴 / 🟡 / 🟢** against the rules above. If a question **cannot be verified**
(the web leg returned nothing, or a PDF section is missing/illegible) mark it **⚪ — never count
⚪ as 🟢** (absence of evidence is not safety). A 🔴-eligible question left ⚪ lowers confidence and
is surfaced as a research gap, not silently passed.

**Score (Phase 4 verdict = the tier tally, NOT a vague Excellent/Good):** report the count of
🔴 / 🟡 / 🟢 / ⚪ across the 14 questions. This tally feeds the Step 3 **forensic veto** — any 🔴
caps the Munger Score; 3+ 🟡 compound to an effective cap. State the single worst finding as the
candidate Kill Switch line.

---

### PHASE 5 — Valuation

> **Think step by step before answering.** Reason through the valuation metrics, compare to sector and history, and explicitly state whether price is justified by the moat before writing any output.

**Munger's principle:** It's better to buy a wonderful business at a fair
price than a fair business at a wonderful price. But price matters.

**Primary metrics:**

```
PEG Ratio (use 3yr EPS growth):
  < 0.5:  Extremely cheap for growth rate
  0.5-1.0: Cheap
  1.0-1.5: Fair
  1.5-2.0: Expensive
  > 2.0:  Overpriced for growth rate

PE vs Sector:
  < 0.7x sector: Significant discount — why?
  0.7-1.1x sector: Fair
  1.1-1.4x sector: Premium — moat must justify it
  > 1.4x sector: Significant premium — needs extraordinary quality

FCF Yield (FCF / Market Cap):
  > 5%: Excellent — buying real cash cheaply
  3-5%: Good
  1-3%: Acceptable for high-growth
  < 1%: Expensive on cash basis

Margin of Safety:
  CMP vs Intrinsic Value (from Screener)
  > 30% discount: Strong margin of safety
  10-30% discount: Adequate
  At or above IV: Limited margin of safety
```

**Munger's valuation question:** "What does the business need to do over
the next 5 years for today's price to be justified?" Write this out
explicitly. If the answer requires heroic assumptions, the price is wrong.

**Score:** Deeply Undervalued / Fair Value / Slightly Expensive / Overpriced

---

### PHASE 6 — Inversion (What Kills This Business)

> **Think step by step before answering.** For each kill scenario, reason through the business model specifics before writing. Generic risks (competition, regulation) are not acceptable — derive from actual revenue streams and cost structure.

**Munger:** *"Invert, always invert."*

Generate exactly 3 company-specific kill scenarios — not generic risks.
These must be derived from the actual business model and financials.

```
☠️ KILL SCENARIO 1: [Name]
Trigger: [Specific event that could happen]
Mechanism: [How this destroys value for this specific business]
Probability: [Low/Medium/High + reasoning]
Watch: [the single measurable early-warning variable's CURRENT reading + direction — e.g. "F&O ~45% of revenue (FY25), rising". Source it from Step 1 data first; fire ONE targeted WebSearch only if this scenario is material AND its number was not already fetched. If it genuinely cannot be measured, write "no public number — <what>, unmonitored" — never leave it blank. Do NOT invent a numeric probability.]
Early Warning Signs: [What to watch for before it happens]

☠️ KILL SCENARIO 2: ...

☠️ KILL SCENARIO 3: ...
```

---

### PHASE 7 — Falsifiable Thesis Construction

> **Think step by step before answering.** Derive the thesis directly from Phases 1–6. The kill-switch conditions must be specific, measurable, and tied to this company's actual moat drivers — not boilerplate.

Every investment position needs a one-sentence thesis and explicit
kill-switch conditions. If the thesis cannot be falsified, it is not
a thesis — it is a hope.

```
TWO-MINUTE STORY (Lynch's drill — plain words, say it out loud in under 2 minutes):
1. What it does & how it makes money: [one plain sentence a non-investor would get]
2. Why it makes money (the moat, in a phrase): [...]
3. What has to go RIGHT for the thesis: [the 1–2 things that must keep working]
4. What could go WRONG / what would kill it: [the 1–2 real risks, from Phase 6]
5. Why it's cheap enough to own now: [the valuation reason, from Phase 5]

THESIS (one sentence):
[Company] will compound at [X]% because [specific moat/growth driver].

THESIS INTACT IF: (must hold ALL of these)
1. [Metric] stays above [threshold] for 2 consecutive quarters
2. [Growth driver] continues to operate
3. [Key competitive advantage] is not disrupted

THESIS BROKEN IF: (ANY of these triggers exit)
1. [Metric] falls below [threshold] for 2 consecutive quarters
2. [Specific event] occurs
3. [Management action] that changes capital allocation quality

REVIEW DATE: [Specific date — next results + 30 days]
```

---

## Step 3: Generate Munger Score (1–10)

Score each phase and compute the weighted total:

| Phase | Weight | Max Points |
|---|---|---|
| Circle of Competence | 15% | 1.5 |
| Business Quality & Moat | 25% | 2.5 |
| 10-Year Financial Quality | 20% | 2.0 |
| Management Quality | 15% | 1.5 |
| Valuation | 15% | 1.5 |
| Inversion (risk-adjusted) | 10% | 1.0 |

**Munger Score interpretation:**
- 8.0–10: Exceptional — strong buy candidate
- 6.5–7.9: Good — buy at right valuation
- 5.0–6.4: Adequate — hold if already owned, don't add
- 3.0–4.9: Weak — avoid or exit
- < 3.0: Reject — fundamental flaw

### Forensic veto (overrides the weighted score)

The weight table above is the *baseline*. The Phase 4 forensic battery then applies a **hard
override** on top of it — a crook is uninvestable at any price, so a fraud-class finding vetoes
the score regardless of how the weights land:

- **Any 🔴** → Munger Score **capped ≤ 4/10**, Decision = **REJECT / AVOID**, and that 🔴 becomes
  the **primary Kill Switch** line in the scorecard. This is binding — a 9/10 business run by a
  siphoning promoter still caps at ≤ 4.
- **3+ 🟡** → each 🟡 docks Phase 4; three or more compound to an effective Phase-4-driven cap
  (~≤ 5.5). Note it explicitly; it is not an auto-veto.
- **All 🟢** → Phase 4 scores full; no cap — the weighted score stands.
- **⚪ Couldn't verify** on a 🔴-eligible question → recorded as unverified and surfaced as a
  **research gap**; **never counted as 🟢** (absence ≠ safety). It lowers confidence, not the cap.

Apply this veto *after* computing the weighted total, and carry the capped score + Decision into
the Step 4 scorecard.

---

## Step 4: Generate Output — Scorecard + Report

### SCORECARD (compact — shows in Notion database properties)

```
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
MUNGER RESEARCH — [COMPANY] ([TICKER])
[Date]  |  CMP: ₹[X]  |  Market Cap: ₹[X]Cr
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
MUNGER SCORE:    [X]/10
CONVICTION:      [High/Medium/Low/Pass]
MOAT:            [Type]
STATUS:          [Deep Dive/Watchlist/Own/Rejected]

KEY METRICS:
  ROCE:          [X]%
  FCF Yield:     [X]%
  PEG:           [X]
  D/E:           [X]

ONE LINE THESIS: [Sentence]
KILL SWITCH:     [Primary exit condition]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
DECISION: [STRONG BUY / BUY / HOLD / AVOID / REJECT]
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
```

### FULL REPORT (saved as Notion page content)

All 7 phases written in Munger's voice — direct, analytical, opinionated.
Each phase: data presented first, then Munger's commentary.
Total length: 800–1,500 words. Dense. No fluff.

### Propose a Playbook lesson (human-approved write)

If this research produced a lesson that generalises BEYOND this one ticker — a sector-wide pattern, a
reusable red flag, a valuation rule — propose it to the user as a ready-to-run command (do **not** run
it silently; the Playbook is the human-approved "instructions" tier, which is what keeps the memory
deterministic):

    python3 scripts/playbook.py add --scope "<global|Sector>" --sources <TICKER> \
      --tags <t1,t2> --text "<the distilled, ticker-agnostic lesson>"

Use `--tags us` / `--tags india` to mark market-specific lessons. Skip entirely if nothing generalised —
most runs won't produce a new cross-company lesson, and that's expected.

### Propose graph relationships (human-approved write)

The connected-memory graph's `co-exposure` query ("what am I secretly over-exposed to across the book")
reads **`DEPENDS_ON`** and **`EXPOSED_TO`** edges, and `indirect` reads **`OWNS_STAKE_IN`** /
**`OWNS_SUBSIDIARY`** — and those edges come **only** from `vault/GRAPH/agent_triples.jsonl`, never from
the deterministic parser. Your Phase 2 (dependencies/moat), Phase 4 (ownership) and Phase 6 (kill
scenarios) already found these relationships *in prose* — this step just serialises them so the graph
can use them. Without it, `co-exposure` only ever knows the handful of companies with hand-seeded
triples.

Append one cited JSONL line per relationship to `vault/GRAPH/agent_triples.jsonl` **and print the lines
in your reply** (the git diff on that file is the review gate before the user commits — do **not** treat
it as a silent write). Format (matches the existing seed):

    {"src": "<TICKER>", "rel": "DEPENDS_ON", "dst": "<entity>", "props": {"what": "<one-line mechanism>", "watch": "<current reading + direction, or 'no public number — <what>, unmonitored'>", "source": "<TICKER> note <YYYY-MM-DD>, Phase <N> <ref>"}}

**Closed vocabulary — emit ONLY these four rel types** (they are the only ones a graph query consumes;
anything else is a dead edge — do not write it):

| rel | when to emit | derived from |
|---|---|---|
| `DEPENDS_ON` | single-source supplier, monopsony customer, critical input/licence the business can't easily replace | Phase 2 / Phase 6 |
| `EXPOSED_TO` | a macro force, regulatory regime, or event that could de-rate or impair the thesis | Phase 6 (+ Step 1L) |
| `OWNS_STAKE_IN` / `OWNS_SUBSIDIARY` | a real equity stake / subsidiary found in the filing (add `"pct"` to props if known) | Phase 2 / AOC-1 |

**Phase 6 edges carry a `watch` prop** (the scenario's current reading + direction, mirroring the Phase 6
`Watch:` line — or `"no public number — <what>, unmonitored"`). A material kill scenario warrants an
`EXPOSED_TO` edge even when it isn't a classic dependency (a competitor gaining share, a regulator
tightening rules, a macro force are all `EXPOSED_TO` with a free-text `dst`). `watch` is optional on
non-Phase-6 edges (a plain `OWNS_STAKE_IN` needs none).

**Four hard rules (this is what keeps the graph honest — the fund's #1 requirement):**
1. **`src` = the company's ticker** (so the edge connects to its node). `dst` is free text — ingest
   creates that node, no ticker resolution needed.
2. **Every line carries a `source`** naming the note + phase, or it isn't written. No receipt, no card.
3. **Derived, never invented.** Each triple must trace to a specific Phase finding. If Phase 6 surfaced
   no real dependency (many clean compounders won't), emit nothing — that is the correct, honest result.
4. **Closed vocabulary only** (the table above). A `SUPPLIES_TO`/`COMPETES_WITH` edge nothing reads is
   dead weight; a new rel type waits until a query consumes it.

Duplicate cards on re-research are harmless (ingest dedupes at the edge level). Skip this step entirely
for a Phase-1 FAIL (rejected companies get no relationships).

---

## Step 5: Save to Notion

### Database: Munger Research Vault
**Data source ID:** `6fe882f6-f906-4c35-b3ba-bdc47801a133`

### Page Structure (unified — one page per company forever)

Every company page has exactly two sections. Never collapse or merge them.

```markdown
## Munger Analysis — [YYYY-MM-DD]

[Full 7-phase report here — replaced on every research run]

---

## Research Log

| Date | Score | Decision | CMP | Notes |
|------|-------|----------|-----|-------|
| [row per research run — append only, never replace] |
```

> **Note:** The Munger Vault page is exactly these two sections (Munger Analysis + Research
> Log). The analyst flow no longer reads or writes any Trendlyne content here.

---

### 5A — Search for Existing Page

```
notion-search: "[TICKER]" within data source 6fe882f6-f906-4c35-b3ba-bdc47801a133
```

---

### 5B — If Page NOT Found: Create New

```
notion-create-pages:
  parent: data_source_id = 6fe882f6-f906-4c35-b3ba-bdc47801a133
  properties:
    Name: "[Company Name]"
    Ticker: "[TICKER]"
    Sector: "[Sector]"
    Date Researched: [today]
    Status: [Deep Dive / Own / Watchlist / Rejected]
    Conviction: [High / Medium / Low / Pass]
    Munger Score: [number]
    Moat Type: [type]
    ROCE: [number]
    FCF Yield: [number]
    PEG: [number]
    CMP: [number]
    Market Cap: "[₹X,XXX Cr]"
    One Line Thesis: "[sentence]"
    Kill Switch: "[primary condition]"
  content: |
    ## Munger Analysis — [today]

    [Full 7-phase report]

    ---

    ## Research Log

    | Date | Score | Decision | CMP | Notes |
    |------|-------|----------|-----|-------|
    | [today] | [score]/10 | [decision] | ₹[CMP] | Initial research |
```

---

### 5C — If Page Found: Update in Place

Fetch the existing page content with `notion-fetch`. Then:

1. **Replace** the `## Munger Analysis` section with the new 7-phase report
2. **Append** one new row to the `## Research Log` table:
   `| [today] | [score]/10 | [decision] | ₹[CMP] | Re-researched |`

Use `notion-update-page` with `update_content` command (search-and-replace on the Munger Analysis section).

Update properties:
```
Date Researched: [today]
Status: [updated value]
Conviction: [updated value]
Munger Score: [updated number]
Moat Type: [updated]
ROCE: [updated]
FCF Yield: [updated]
PEG: [updated]
CMP: [updated]
Market Cap: [updated]
One Line Thesis: [updated]
Kill Switch: [updated]
```

---

Confirm: **"Research saved → Munger Research Vault → [Company Name]"**
with direct Notion link.

---

## Anti-Patterns

| ❌ Don't | ✅ Do instead |
|---|---|
| Fabricate or estimate data when a source is unavailable | Mark as "Not available" and score conservatively — see Data Fallback Rules |
| Re-fetch yfinance/Screener/NSE per phase | Run `scripts/fetch_fundamentals.py TICKER` once; read `fundamentals-cache/<TICKER>.json` |
| Reach for Trendlyne / bselib for analyst data | Trendlyne is fully retired project-wide; bselib is gone from the analyst flow — use yfinance + Screener + nsepython |
| Call MoSPI tools inline during Step 1E | Check "Macro Context Cache" in Notion first; spawn `macro-context-refresher` only if stale |
| Create a new Notion page on every research run | Search for existing ticker entry first; update in place if found |
| Score Phase 7 (Falsifiable Thesis) | Phase 7 is qualitative; it informs the report but does not feed the Munger Score |
| Continue past Phase 1 FAIL | If Circle of Competence gate fails, save rejection reason to Notion and stop |
| Use generic kill scenarios in Phase 6 | Kill scenarios must be derived from this company's actual business model and financials |
| Score a shady-promoter business on financials alone | Run the Phase 4 forensic battery; a 🔴 (RPT siphoning / pledge >30% / auditor qualification / competing promoter shell / proxy-advisory AGAINST) caps the score ≤ 4 regardless of ROCE |
| Count a couldn't-verify (⚪) forensic answer as clean | ⚪ never counts as 🟢 — absence of evidence isn't safety; surface it as a research gap |

---

## Data Fallback Rules

If a source is unavailable or returns no data:
- yfinance metric missing (thin coverage) → mark that field "Not available"; do not substitute
- Screener page empty / peers table blank (AJAX) → use yfinance statements for the financials; mark peers "Not available"
- nsepython shareholding/announcements unavailable → use WebSearch (Claude native) for recent governance/holding news
- Tijori unavailable → use WebSearch (Claude native) for moat/segment analysis
- Concall not found → note "No concall data available" and continue

Each free source is an individually-fragile scrape; source diversity + graceful degradation
is the mitigation. Never fabricate data. If a metric cannot be found after 2 attempts,
mark it as "Not available" and score conservatively.

---

## Scope (v1)

**In scope:**
- Any NSE/BSE listed company named by user
- Free, no-login fetch from yfinance + Screener public page + nsepython (+ Tijori via Apify, web search)
- MoSPI macro context where relevant
- Concall highlights from the local transcript cache
- Notion save to Munger Research Vault

**Out of scope (v2):**
- Annual report PDF deep dive (Google Drive pipeline)
- Full concall transcript analysis
- Automated screening / watchlist monitoring
- Multi-company comparison runs

---

## Smoke Test

After the skill completes, verify:

1. Open Notion → Munger Research Vault → search for the ticker
2. Confirm **exactly one** page exists for this ticker (no duplicates)
3. Confirm **Munger Score** is populated (a number 1–10)
4. Confirm **Date Researched** is today
5. Confirm all 6 scored phases have entries in the scorecard
6. If Phase 1 returned FAIL: confirm a "Rejected — [Company]" page exists with a reason, and no full research page was created
7. Phase 6: each of the 3 kill scenarios shows a `Watch:` line — the measurable ones with a number + direction, any unmeasurable one as `no public number — …, unmonitored`; and the appended `vault/GRAPH/agent_triples.jsonl` Phase 6 lines carry a `watch` prop.
8. Run the researcher on a name with a real governance red flag (e.g. **BLS** — the quashed-then-regressed MEA-tender/RPT case): the Phase 4 battery produces a 🔴 that caps the Munger Score ≤ 4/10 and sets Decision = REJECT/AVOID, with the 🔴 carried as the primary Kill Switch line.

---

## Changelog

| Version | Date | Changes |
|---|---|---|
| 2.7 | 2026-07-25 | **Phase 4 rewritten into a fixed 14-question forensic incentive battery + a Step-3 veto.** Munger's most-used model ("show me the incentive and I'll show you the outcome") was a toothless 15%-weighted freeform phase — a wonderful business run by a crook could still score 7. Phase 4 is now the fixed battery across three tiers — **A** whose pocket the cash flows into (6 Qs: remuneration, RPT, capital allocation, insider dilution, pledge, promoter's other cos), **B** is the reported profit real (5 Qs: cash conversion, working-capital, contingent liabilities, auditor signals, earnings quality), **C** durability & honesty (3 Qs: promised-vs-delivered, deflection, proxy-advisory) — each graded 🔴/🟡/🟢, or ⚪ if unverifiable (⚪ never counted as 🟢). **Step 3 forensic veto** (overrides the weighted score): any 🔴 caps the Munger Score ≤ 4/10 → Decision = REJECT/AVOID and becomes the primary Kill Switch; 3+ 🟡 → effective ~≤5.5 cap; all 🟢 → no cap. **Step 1L** gains two governance WebSearch families — proxy-advisory (IiAS/SES, feeds C3) and promoter's-other-companies (feeds A6). **Step 1H** notes `extract_ar_sections` now surfaces related-party, managerial-remuneration, and contingent-liabilities sections (feed A1/A2/B3). Makes governance a binding gate on the Munger Score. Spec: `docs/superpowers/specs/2026-07-25-incentive-forensic-gate-design.md`. Output Contract (+1), Anti-Patterns (+2), Smoke Test (+1). |
| 2.6 | 2026-07-21 | **Monitored kill scenarios.** Phase 6 gains a `Watch:` line per scenario — the single measurable early-warning variable's current reading + direction (reuse Step 1 data first; one targeted WebSearch only on a material gap; `no public number — …, unmonitored` when unmeasurable, never dropped; no fake numeric probability). Step 4's Phase 6 graph edges carry a matching `watch` prop (one new field; closed vocabulary unchanged — a competitive/macro threat is `EXPOSED_TO` with free-text `dst`). Turns the auditor's Section 5 Kill-Switch Proximity from a re-guess into a data-backed read. First honest layer of a deeper per-company model. Output Contract (+1). |
| 2.5 | 2026-07-19 | **Added "Propose graph relationships" (Step 4) — feeds the connected-memory graph.** The graph's `co-exposure` query reads `DEPENDS_ON`/`EXPOSED_TO` edges and `indirect` reads `OWNS_STAKE_IN`/`OWNS_SUBSIDIARY`, all sourced **only** from `vault/GRAPH/agent_triples.jsonl` (never the deterministic parser) — so coverage was stuck at the few hand-seeded companies. The researcher now serialises the dependencies/exposures it already found in Phases 2/4/6 into **cited** JSONL triples (append + print; git diff is the review gate), under four hard rules: `src`=ticker, every line sourced, derived-never-invented, **closed vocabulary** (only the 4 rel types a query consumes — no dead edges). Grows `co-exposure` from a handful of names to the whole researched book. Human-approved like the Playbook step; no new script/subagent; skipped on Phase-1 FAIL. Output Contract (+1). |
| 2.4 | 2026-07-18 | **Step 1J made graph-first.** When the local connected-memory graph exists (`.memory-venv/` + `.memory/`), Step 1J now prefers `scripts/memory.py ownership TICKER` (after a mandatory same-session `ingest` — a stale graph misleads) over grepping `vault/SUPERINVESTOR_PROFILES.md`; the digest (then the Notion DB) remains the fallback and the source of truth — the graph is only a projection of it. No change to what is extracted or how it feeds Phases 2/4/5. |
| 2.3 | 2026-07-11 | **Added the Two-Minute Story to Phase 7 (Lynch, book-notes backlog).** Phase 7 now opens with a plain-words "two-minute drill" — what it does · how it makes money · what must go right · what would kill it · why it's cheap now — before the one-line thesis, so every BUY carries a falsifiable story a non-investor could follow (and the auditor can later re-check). Prose-only; feeds the Step 4 report, does not change the Munger Score. |
| 2.2 | 2026-07-11 | **Added Step 1L — mandatory "Why is it cheap? (invert)" web check.** When fundamentals look cheap for the quality (low PEG / high EY / `needs_invert` drawdown flag from the India screen), an explicit inversion WebSearch (regulatory action / ban / fraud / pledge / FII exit) is required before Phases 4–6, because the NSE announcements feed returns 0 and governance events never reach the fundamentals JSON. Prompted by BLS ranking #1 under an unseen MEA tender ban. |
| 2.1 | 2026-06-27 | **Added Step 1J — Superinvestor Ownership (coattail context).** Reads `vault/SUPERINVESTOR_PROFILES.md` (or the Superinvestor Profiles Notion DB) for which tracked giants hold/buy/trim/exit this company, conviction tier, common-buy/exit signals and multi-quarter trajectory; feeds Phases 2/4/5 as a smart-money second opinion (supportive when independent giants accumulate; caution when they trim/exit; related-giant caveat noted). Mirrors the SOIC Step 1F pattern. Sourced from the investor-centric layer of the coattail-cloning routine. |
| 2.0 | 2026-06-14 | **Analyst flow de-Trendlyned / de-bselib'd — now a free, no-login stack.** Deleted Step 0.5 (Trendlyne auto-fetch subagent). Step 1 now uses **yfinance** (price + valuation + 5-yr statements + forward EPS / analyst consensus / target / #analysts), the **Screener public page** (10-yr financials, ROCE, working-capital days, peers best-effort, shareholding), and **nsepython** (shareholding trend + corporate-announcements governance), with identity via the **Kite-dump ticker resolver**. Single entry point `scripts/fetch_fundamentals.py TICKER` → `fundamentals-cache/<TICKER>.json`. PEG derived (PE ÷ 3-yr EPS growth). Step 1B rewritten (yfinance forward estimates + NSE shareholding; DB A reads + local Trendlyne PDF + Apify-Trendlyne fallback removed); Step 1A rewritten (Screener + yfinance); Step 1D rewritten (nsepython announcements). DVM/MOM/Valuation + Trendlyne Checklist **dropped** (noise; never fed the score). Token-savings block, Anti-Patterns, Data Fallback Rules, Scope updated. **Portfolio auditor unchanged** (still uses Trendlyne). |
| 1.9 | 2026-06-11 | **Added Step 0.5 — auto-fetch fresh Trendlyne context.** Before fetching, if DB A `Last Indexed` for the ticker is missing or >7 days, spawn a subagent to run `scripts/fetch_trendlyne_report.py TICKER` (headless login, no browser) and index the PDF into DB A via the `trendlyne-company-pdf-indexer` recipe. Removes reliance on a manual PDF drop; Step 1B then reads a fresh DB A row. Non-blocking and local-only (needs creds + Mac on). |
| 1.8 | 2026-06-06 | **Trendlyne separated from the Munger Vault.** Step 1B now reads from the dedicated **📊 Trendlyne Company Reports** DB (data source `7021114f-87da-46eb-8010-cd7627752781`) under Research Infrastructure — properties + body, one row per company — instead of a `## Trendlyne Report` section on the Munger page. Step 5 page template reduced to **two sections** (Munger Analysis + Research Log); the researcher no longer creates a Trendlyne section or sets Trendlyne properties. Local cache (Fallback 1) + Apify (Fallback 2) unchanged. |
| 1.7 | 2026-06-06 | Step 1B flipped to **Notion-primary**: reads the `## Trendlyne Report` section + `Trendlyne Last Indexed` property from the company's Notion page (written by `trendlyne-drive-indexer`). Local `trendlyne-cache/` is now Fallback 1 (local sessions only), Apify is Fallback 2. (Superseded by 1.8 — Trendlyne moved to its own DB.) |
| 1.6 | 2026-05-27 | Steps 1H + 1I upgraded to Sonnet-based AI summarisation. `fetch_annual_report.py` and `fetch_concall.py` now write `*-summary.md` alongside raw markdown using `summarise_annual_report()` / `summarise_concall()` in the tools layer. Researcher reads `FY*-summary.md` (or `*-summary.md`) first; falls back to regex extraction on raw markdown. Extract functions moved from `nodes/researcher.py` to `tools/annual_report.py` + `tools/concall.py`. |
| 1.5 | 2026-05-26 | Steps 1A and 1D updated to bselib-primary. bselib provides financials (`get_ratios`, `get_holdings`, `get_peers`, `get_comp_profile`, `get_historical_stats` ×3) and governance (`get_corporate_actions`, `get_news`, `get_bulk_deals`) via structured API — no Apify calls for these steps. Apify/Screener.in and Apify/NSE retained as fallbacks on BSEFetchError; NSE fallback remains the only path for SEBI notices, auditor changes, and promoter pledge. Step 1B updated: local Trendlyne PDF cache (`trendlyne-cache/companies/[TICKER].md`) is primary; Apify fallback only if no file or cache stale. Token savings block updated accordingly. |
| 1.4 | 2026-05-24 | Added Step 1I — Concall Transcript Cache reader. Reads local `concalls/TICKER/*.md` (generated by `scripts/fetch_concall.py`). Extracts Q&A + management guidance sections (≤4,000 chars each), feeds into synthesis. Graceful skip if no file; Trendlyne highlights (Step 1B) serve as implicit fallback. Wired into researcher graph as fixed parallel worker alongside annual_report step. |
| 1.3 | 2026-05-24 | Added Step 1H — Annual Report Cache reader. Reads local `annual-reports/TICKER/FY*.md`, extracts MD&A / Auditor's Report / Director's Report sections (≤4,000 chars each), feeds into synthesis. No network call; graceful skip if no file. Wired into researcher graph as a fixed parallel worker. |
| 1.2 | 2026-05-09 | Added Step 1F — SOIC Research Vault query. Queries Notion SOIC database (collection://0868ae2c-f098-416f-8327-563f639a11a4) by ticker tag. Pulls Summary, Key Insight, Valuation Data, Cautionary Examples as second opinion for synthesis. Old Step 1F (news search) renamed 1G. |
| 1.1 | 2026-05-07 | Steps 1A–1D now use Apify MCP `apify~rag-web-browser` (LLM-ready markdown). Removed implicit Gemini intermediary for URL fetches. Added explicit call-actor format + token savings block after Step 1D. Updated Data Fallback Rules. Step 1E (MoSPI) and 1F (news search) unchanged. |
| 1.0 | 2026-05-03 | Initial release: 7-phase Munger analysis, Output Contract, Anti-Patterns, duplicate-page fix (search before create), macro cache integration in Step 1E, scope/triggers/dependencies frontmatter, Smoke Test, Changelog |
