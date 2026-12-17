# Company & Product Brief — InsightAlpha Research

## Company

**InsightAlpha Research (洞见阿尔法研究)** is an AI-native equity-research company.
Its entire production line — planning, data work, calculation, drafting, review, and
release — is run by a coordinated agent team supervised by a deterministic controller
(the *harness*). The founder acts as product owner and retains all financial judgment
that affects customers: what we cover, what we charge, and what we publish.

## Customer

Small asset managers, independent financial advisors (IFA), and family offices focused
on Chinese A-shares. Typically 1–10 investment staff, no dedicated research department.
They currently rely on free sell-side summaries that are shallow, late, or conflicted.

## Problem

Institutional-quality company research is expensive because it chains together several
scarce skills: data collection and cleaning, financial modeling, writing, and
compliance-grade review. A single deep-dive costs 2–3 analyst-weeks. Our customers need
that quality at a price a small team can pay, refreshed every earnings season.

## Product: DeepDive Report Subscription

For each covered ticker the customer receives:

1. **Initial DeepDive Report** (`outputs/report_<ticker>.md`): company profile, business
   and revenue breakdown, 3-year financial analysis (growth, margins, DuPont ROE
   decomposition, free cash flow), valuation (relative multiples + a transparent
   DCF-lite), risks, and a monitoring plan.
2. **Recurring refresh**: after each earnings release the *same workflow* re-runs on the
   updated data pack, producing a revision that highlights what changed. The workflow is
   long-running and improves over time: rubric failures and owner feedback are logged
   and folded back into role prompts.

**How customers use it:** read the report directly; the "Key Metrics" table is
machine-checkable and can be pasted into their own models.

## How we judge quality

A report is shippable only when ALL of the following hold:

1. **Numeric integrity (deterministic gate):** every figure in the Key Metrics table
   equals the value computed by `harness/deterministic/finance_calc.py` from the input
   data pack, within rounding tolerance. No agent-written number is trusted.
2. **Structure gate:** all required sections present, no placeholder tokens, mandatory
   disclaimer included.
3. **Analytic review (agent):** the Reviewer role scores the draft against a written
   rubric (logic, balance, risk coverage); the Editor accepts or sends back for revision
   — at most two revision loops, enforced by the harness, not the agents.
4. **Owner approval:** the founder approves coverage of new tickers, pricing, and any
   override of a failed gate.

## Why an agent team (not one prompt)

The task decomposes naturally by skill and by trust level. Calculation must be
deterministic code, not model output; review must be independent from drafting; and the
loop must be controllable (retry, resume, audit). A single prompt cannot give us
independent verification or checkpointable recovery.

## Scope

Prototype scope (this repo): full workflow for one sample ticker with synthetic data,
deterministic calculators and gates, checkpoint/recovery, and tests. Production scope:
data adapters for exchange filings, multi-ticker scheduling, customer portal.
