# Agent Team & Workflow — Design Note

## 1. Workflow diagram

```mermaid
flowchart TD
    C[Customer request:<br/>cover ticker 600519, refresh each quarter] --> O{Owner approval:<br/>new coverage / pricing}
    O -->|approved| H[Harness / Orchestrator<br/>deterministic state machine]

    subgraph TEAM[Agent team — coordinated by the harness]
        P[1. Research Director<br/>planning] --> D[2. Data Collector<br/>data pack validation]
        D --> Q[3. Quant Analyst<br/>calls deterministic calculators]
        Q --> W[4. Writer<br/>drafts report from computed metrics]
        W --> R[5. Reviewer<br/>rubric review + deterministic quality gates]
        R --> E{6. Editor-in-Chief<br/>accept or revise}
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
`PLAN -> COLLECT -> COMPUTE -> DRAFT -> REVIEW -> DECIDE -> (revise loop ≤ 2) -> GATES -> PUBLISH`,
all handoffs, retries, the revision-loop counter, checkpoints, and recovery. Agents
never decide *what happens next* — they return artifacts; the harness routes them.

This separation is the core design decision: **judgment lives in the agents, control
lives in the harness, and numbers live in deterministic calculators.**

- **Agents decide:** the research plan's emphasis, data-quality assessment, which
  metrics matter for this company, the wording of the report, the rubric score, and the
  accept/revise recommendation.
- **The harness enforces:** stage order, input/output contracts, max 2 revision loops,
  retry-once on agent failure, checkpoint after every stage, and that publication is
  impossible without passing gates.
- **Deterministic code computes:** every number that appears in the Key Metrics table
  (`harness/deterministic/finance_calc.py`) and every pass/fail quality check
  (`harness/quality_gates.py`). Agents are forbidden to invent numbers — the Writer may
  only cite values from the computed metrics object, and the gates verify this.

## 3. Roles

| # | Role | Inputs | Outputs | Tools | Skills | Knowledge sources | Permissions |
|---|------|--------|---------|-------|--------|-------------------|-------------|
| 1 | Research Director | customer request, ticker, data-pack schema | research plan (sections, focus questions, metric list) | none (reasoning only) | equity-research structuring | industry templates in prompt | read request; cannot touch data or numbers |
| 2 | Data Collector | raw data pack (`data/*.json`) | validated `DataPack` + data-quality notes | schema validator (harness) | financial-statement literacy | the data pack itself | read data; cannot modify source data |
| 3 | Quant Analyst | DataPack, plan's metric list | `Metrics` object (JSON) | `deterministic/finance_calc.py` ONLY | knows which calculator answers which question | calculator docstrings | may call calculators; **cannot compute by hand** |
| 4 | Writer | plan, Metrics, data-quality notes | report draft (Markdown) | none | financial writing | Metrics object only for numbers | must cite computed values; no new numbers |
| 5 | Reviewer | draft, Metrics, rubric | scored review + defect list | `quality_gates.py` (read-only run) | critical reading, compliance | rubric in role file | cannot edit the draft; cannot pass/fail gates itself |
| 6 | Editor-in-Chief | draft, review, gate results | accept / revise-with-instructions | none | editorial judgment | review + gate output | cannot override a failed gate; only the Owner can |

## 4. Division of work, dependencies, handoffs

- 1→2: the plan fixes the data requirements; the Collector validates the pack against
  them and flags gaps (dependency: plan).
- 2→3: the Quant Analyst receives only the *validated* pack; invalid data stops the
  pipeline at the harness level with a recoverable error.
- 3→4: the Writer receives the plan + Metrics; the contract forbids any number that is
  not in Metrics or quoted from the pack with units.
- 4→5: Reviewer is independent from the Writer (separate prompt, no shared context
  beyond the artifact) to avoid self-approval.
- 5→6: the Editor's revise instruction must reference Reviewer defects, keeping loops
  concrete and convergent.
- 6→gates→publish: only the harness can publish.

## 5. Deterministic code

| Module | What it computes / checks |
|---|---|
| `harness/deterministic/finance_calc.py` | YoY growth, margins, DuPont ROE decomposition, FCF, P/E-P/B-P/S, 2-stage DCF-lite; fixed rounding rules (2 dp, banker's rounding disabled) |
| `harness/quality_gates.py` | required sections present; disclaimer present; no placeholder tokens; every Key-Metrics figure matches Metrics within tolerance |
| `harness/orchestrator.py` | stage state machine, retry, loop bound, checkpoint/recovery, audit log |

## 6. Decisions retained by the Owner (founder)

1. Approving coverage of a new ticker and the subscription price.
2. Overriding a failed quality gate (must be logged in `docs/verification_log.md`).
3. Changing the product spec: report sections, rubric, loop bound, rounding rules.
4. Approving role-prompt changes after a production incident.

Everything else is delegated to the team under harness control.
