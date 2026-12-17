# Agent Team & Workflow — Design Note

## 1. Workflow diagram

```mermaid
flowchart TD
    C[Customer request:<br/>cover ticker 600519, refresh each quarter] --> O{Owner approval:<br/>new coverage / pricing}
    O -->|approved| H[Harness / Orchestrator<br/>deterministic state machine]

    subgraph TEAM[Agent team — coordinated by the harness]
        P[1. Research Director<br/>planning] --> D[2. Data Collector<br/>data pack validation]
        D --> Q[3. Quant Analyst<br/>calls deterministic calculators]
        Q --> BL[4. Bull / Bear<br/>adversarial debate from same data]
        Q --> DD[5. Due-Diligence Analyst<br/>peer anomaly scan + watchlist]
        Q --> MT[6. Management Tracker<br/>credibility scorecard + avoidance radar]
        Q --> WI[7. What-If Analyst<br/>assumption branches + diff cards]
        BL --> W[8. Writer<br/>drafts report from all artifacts]
        DD --> W
        MT --> W
        WI --> W
        W --> R[9. Reviewer<br/>rubric review + deterministic gates]
        R --> E{10. Editor-in-Chief<br/>accept or revise}
        E -->|revise, loop <= 2| W
    end

    E -->|accept| G{Deterministic<br/>quality gates}
    G -->|pass| PUB[Publish to outputs/<br/>+ versioned archive]
    G -->|fail| W
    PUB --> M[Monitoring schedule:<br/>re-run workflow on next earnings data pack]
    M -.same workflow.-> H

    OW[Owner / Founder] -. retains .-> O
    OW -. retains .-> OVR[Gate override,<br/>pricing, spec changes]
```

## 2. Design note

The **harness** (`harness/orchestrator.py`) is deterministic code. It owns the stage
state machine
`PLAN -> COLLECT -> COMPUTE -> DEBATE (bull vs bear) -> DD (due diligence) -> TRACK (management credibility) -> WHATIF (假设分支) -> DRAFT -> REVIEW -> DECIDE -> (revise loop ≤ 2) -> GATES -> PUBLISH`,
all handoffs, retries, the revision-loop counter, checkpoints, and recovery. Agents
never decide *what happens next* — they return artifacts; the harness routes them.

This separation is the core design decision: **judgment lives in the agents, control
lives in the harness, and numbers live in deterministic calculators.**

- **Agents decide:** the research plan's emphasis, data-quality assessment, which
  metrics matter for this company, the wording of the report, the bull and bear cases,
  which competitor KPIs are anomalous, the rubric score, and the accept/revise
  recommendation.
- **The harness enforces:** stage order, input/output contracts, max 2 revision loops,
  retry-once on agent failure, checkpoint after every stage, and that publication is
  impossible without passing gates.
- **Deterministic code computes:** every number that appears in the Key Metrics table
  (`harness/deterministic/finance_calc.py`) and every pass/fail quality check
  (`harness/quality_gates.py`). Agents are forbidden to invent numbers — the Writer may
  only cite values from the computed metrics object, and the gates verify this. The
  Bull and Bear may only cite the shared metrics/data pack, so their disagreement is
  about *interpretation*, not about different facts.

## 3. Roles

| # | Role | Inputs | Outputs | Tools | Skills | Knowledge sources | Permissions |
|---|------|--------|---------|-------|--------|-------------------|-------------|
| 1 | Research Director | customer request, ticker, data-pack schema | research plan (sections, focus questions, metric list) | none (reasoning only) | equity-research structuring | industry templates in prompt | read request; cannot touch data or numbers |
| 2 | Data Collector | raw data pack (`data/*.json`) | validated `DataPack` + data-quality notes | schema validator (harness) | financial-statement literacy | the data pack itself | read data; cannot modify source data |
| 3 | Quant Analyst | DataPack, plan's metric list | `Metrics` object (JSON) | `deterministic/finance_calc.py` ONLY | knows which calculator answers which question | calculator docstrings | may call calculators; **cannot compute by hand** |
| 4 | Bull (乐观派) | Metrics, data pack | bull case (thesis, key bets, evidence, attacked assumptions) | none | long-side research, scenario building | the shared Metrics + data pack | may cite only shared data; cannot invent unverifiable numbers |
| 5 | Bear (极端排雷派) | Metrics, data pack | bear case (thesis, key risks, evidence, attacked assumptions) | none | short-side research, red-flag hunting | the shared Metrics + data pack | same shared facts as the Bull; must attack Bull assumptions explicitly |
| 6 | Due-Diligence Analyst | Metrics, competitor KPI table | anomalies + watchlist (future news/indicators) | competitor-diff in harness | competitive analysis, KPI anomaly detection | competitor + company KPIs | may compare vs. peers; cannot invent competitor data |
| 7 | Management Tracker | management track record, earnings-call transcripts | credibility scorecard + avoidance radar | `trust_calc.py` | forensic accounting, tone analysis, promise-vs-actual reconciliation | track record + transcript data | may call trust calculators; cannot invent promises/transcripts |
| 8 | What-If Analyst (假设分支) | data pack `what_if` block, Metrics | `whatif_model.json` + static Diff fallback | `whatif_calc.py` | scenario/stress testing, elasticity propagation | dependency graph + baseline context | may call what-if calculators; **must not call an LLM** (0 token); cannot invent elasticities |
| 9 | Writer | plan, Metrics, debate, due-diligence, management track, what-if, quality notes | report draft (Markdown) | none | financial writing | Metrics object only for numbers | must cite computed values; renders all artifacts faithfully |
| 10 | Reviewer | draft, Metrics, rubric | scored review + defect list | `quality_gates.py` (read-only run) | critical reading, compliance | rubric in role file | cannot edit the draft; cannot pass/fail gates itself |
| 11 | Editor-in-Chief | draft, review, gate results | accept / revise-with-instructions | none | editorial judgment | review + gate output | cannot override a failed gate; only the Owner can |

## 4. Division of work, dependencies, handoffs

- 1→2: the plan fixes the data requirements; the Collector validates the pack against
  them and flags gaps (dependency: plan).
- 2→3: the Quant Analyst receives only the *validated* pack; invalid data stops the
  pipeline at the harness level with a recoverable error.
- 3→4/5: the Bull and Bear both read the *same* Metrics + data pack, in parallel. Their
  disagreement is about interpretation, not facts — this is enforced by forbidding any
  number not in the shared inputs.
- 3→6: the Due-Diligence Analyst reads the competitor KPI table (from the data pack)
  and the company's own metrics to flag outliers.
- 3→7: the Management Tracker reconciles guidance-vs-actuals and scans transcript
  tones; its credibility/conservatism scores are computed by `trust_calc.py`, never by
  hand.
- 3→8: the What-If Analyst builds the baseline context from Metrics/data and exports
  `whatif_model.json`; every Diff value is produced by `whatif_calc.py` (elasticities /
  formulas), and the interactive `whatif.html` recomputes the identical values in the
  browser (verified by an embedded fingerprint + reference rows). No LLM is called.
- 4/5/6/7/8→9: the Writer receives the plan + Metrics + debate + due-diligence +
  management-track + what-if artifacts; the contract forbids any number not in Metrics
  or quoted from the pack with units.
- 9→10: Reviewer is independent from the Writer (separate prompt, no shared context
  beyond the artifact) to avoid self-approval.
- 10→11: the Editor's revise instruction must reference Reviewer defects, keeping loops
  concrete and convergent.
- 11→gates→publish: only the harness can publish.

## 5. Deterministic code

| Module | What it computes / checks |
|---|---|
| `harness/deterministic/finance_calc.py` | YoY growth, margins, DuPont ROE decomposition, FCF, P/E-P/B-P/S, 2-stage DCF-lite; fixed rounding rules (2 dp, banker's rounding disabled) |
| `harness/deterministic/trust_calc.py` | management promise-vs-actual deviation, credibility/conservatism scores, earnings-call tone-shift & evasion radar |
| `harness/deterministic/whatif_calc.py` | what-if dependency graph, elasticity/formula propagation, red-yellow-green flags, `whatif_model.json` export, JS/Python consistency reference rows |
| `harness/quality_gates.py` | required sections present; disclaimer present; no placeholder tokens; every Key-Metrics figure matches Metrics within tolerance |
| `harness/orchestrator.py` | stage state machine, retry, loop bound, checkpoint/recovery, audit log |
| `whatif.html` / `whatif_serve.py` | self-contained interactive what-if report (sliders/switches, live Diff cards, multi-branch compare); zero external deps; `--open` launcher |

## 6. Decisions retained by the Owner (founder)

1. Approving coverage of a new ticker and the subscription price.
2. Overriding a failed quality gate (must be logged in `docs/verification_log.md`).
3. Changing the product spec: report sections, rubric, loop bound, rounding rules.
4. Approving role-prompt changes after a production incident.

Everything else is delegated to the team under harness control.
