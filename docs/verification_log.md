# Verification Log

Evidence of verification, updates, and recovery during development.
All commands were run from the repository root on Python 3.13 (Windows).

## 1. Unit tests — all pass (16/16)

```
$ python -m unittest discover -s tests
Ran 16 tests in 0.004s
OK
```

Coverage: calculator correctness (CAGR, margins, DuPont identity, FCF, multiples,
DCF monotonicity and input rejection, half-up rounding) and gate sensitivity
(tampered number, missing disclaimer, missing section, placeholder, unverifiable
metric all caught; clean report passes).

## 2. Update recorded during development — DuPont test fix

The first version of `test_dupont_factors_reproduce_roe` compared the product of
**rounded** factors against the rounded ROE and failed (36.48 vs 36.85): rounding each
factor to 2dp drifts the product. Fixed in commit
`Add unittest suite ...; fix DuPont test to check identity before rounding` by
asserting the exact identity `ROE = net_income / avg_equity` separately and allowing
0.5pt drift for the displayed-factor product. The calculators themselves were correct;
the test's tolerance was wrong.

## 3. Recovery demo A — invalid data pack, halt, resume

A data pack with `capex` deleted from 2023 was fed to the pipeline:

```
=== RUN 1 (bad data) ===
agent call: research_director (attempt 1)
checkpoint after PLAN
agent call: data_collector (attempt 1)
HALTED (recoverable): data pack invalid: 2023: missing field 'capex'     (exit code 2)
```

The run checkpointed only the successful PLAN stage. After fixing the data pack:

```
=== RUN 2 (fixed data, --resume) ===
RESUMED from checkpoint; completed stages: ['PLAN']
agent call: data_collector (attempt 1)
checkpoint after COLLECT
... (pipeline continues to PUBLISH)
```

Note the design rule verified here (commit `Strengthen recovery`): **a failed stage is
never checkpointed**, so `--resume` always re-runs the stage that failed.

## 4. Recovery demo B — quality gate catches a tampered number

The published report was altered (`P/E 22.26` → `99.99`) and re-checked against the
computed metrics from `state/checkpoint.json`:

```
GATE FAILURE: key_metrics: 'P/E' shows 99.99 but computed value is 22.26
```

A draft with a wrong number cannot pass the publish boundary: the deterministic gate
recomputes every Key Metrics figure from the data pack.

## 5. Revision-loop evidence

The standard run (`python main.py run --ticker 600519 --data data/sample_600519.json`)
shows one full revise loop before acceptance — see `state/run.log`:

1. Writer v1 → Reviewer scores `balance: 4`, recommends `revise`
   ("risks section is too thin").
2. Editor returns `revise` with concrete instructions; harness increments
   `revision_count` to 1 (bound: 2).
3. Writer v2 adds channel-inventory and sample-data risks → Reviewer all-5s →
   Editor `accept` → gates pass → publish.

## 11. Sixth iteration — BB institutional report layout (外资 BB 行研版式)

The report was upgraded from LLM-authored Markdown to **structured data + fixed-template
rendering** (commit `feat: 升级为外资 BB 行研版式 ...`):

- **New deterministic builder** `harness/deterministic/report_builder.py` produces
  `outputs/report_data.json` (meta / thesis / financial_summary with A/E markers /
  valuation football-field + WACC×g matrix / catalysts / risks / citations /
  whatif_model) plus inline SVG charts (football field, WACC×g heatmap, revenue mix,
  margin trend, PE band) — all 0-token, offline.
- **New render chain** `render_report.py` → `templates/bb_report.html.j2` +
  `assets/bb_report.css` → `report.html` → A4 `report.pdf` (Edge/Chrome headless
  `--print-to-pdf`) → degraded `report.md`.
- **Stdlib-only template engine** `harness/minitemplate.py` (Jinja2 subset) keeps the
  render path reproducible offline even when `jinja2` is not installed.
- **What-If visual unification** — `whatif.html` re-skinned to the same deep-navy BB
  style, with a linkage panel where slider changes recompute the WACC×g heatmap, target
  price, and rating (0-token local recompute).

Verification:

```
$ python -m unittest discover -s tests
Ran 55 tests in 0.0xx s
OK
```

Tests grew 39 → 55 (new `tests/test_report_builder.py`: 16 cases covering the
report_data builder and the minitemplate engine). The what-if JS/Python consistency
fingerprint is unchanged (`627cbe7d73f9a802`), and `report.pdf` (A4, print-safe) plus
`report.html` / `report.md` / `report_data.json` all regenerate cleanly.

## 10. Fifth iteration — interactive what-if branches (假设分支)

A "branch interaction: slider/switch, not free rewrite" feature was added. Design
follows the spec "Markdown 静态兜底 + 独立交互式 HTML":

1. **Single deterministic core** — `harness/deterministic/whatif_calc.py` defines the
   dependency graph (knobs → conclusion nodes), elasticities/formulas, and red/yellow/
   green thresholds, and exports `whatif_model.json` (variables, ranges, steps, defaults,
   nodes, dependencies, formulas, scenarios, thresholds, and a `fingerprint`).
2. **Self-contained interactive surface** — `whatif.html` (inline CSS/JS, no CDN, zero
   external deps) loads `whatif_model.json` and implements real sliders + scenario
   switches; dragging recomputes affected nodes in-browser, rendering Diff cards
   (结论｜原报告｜分支值｜变化与箭头), confidence, and red/yellow/green flags. It supports
   reset, preset scenarios, and multi-branch comparison.
3. **JS/Python consistency** — the HTML embeds the graph fingerprint and recomputes
   reference rows that Python precomputed (`whatif_calc.reference_rows`); on load it
   asserts equality within ε = 0.02. Verified with node: **0 consistency errors** across
   all slider endpoints (low / baseline / high) × all conclusion nodes.
4. **Markdown fallback** — report §11 renders preset-position static Diff tables
   (sliders + scenarios) plus instructions to open `whatif.html` / deploy to GitHub
   Pages.
5. **0 token increment** — no LLM is called anywhere in this feature; propagation is
   pure arithmetic in both Python and JS.
6. **One-command entry** — `python -m whatif_serve --open` serves and opens the report;
   `python -m whatif_serve --build` regenerates `whatif_model.json`.

New agent `what_if_analyst` + `WHATIF` stage in the orchestrator. Required sections
extended to §12. Tests expanded to 39 (all pass); fingerprint
`627cbe7d73f9a802` matches across pipeline and `whatif_serve --build` (single source of
truth confirmed).

## 9. Fourth iteration — management credibility tracking
A "words vs. deeds" dimension was added (commit `...`):

1. **Promise-vs-actual scorecard (历史画饼率积分卡)** — `trust_calc.credibility_score`
   reconciles 3–5 years of guidance against actuals, producing a signed deviation per
   promise, a recency-weighted **credibility score** (0–100), and a **conservatism
   score** (0–100, how much guidance understates delivery).
2. **Earnings-call avoidance radar (回避雷达)** — `trust_calc.tone_shift_scan` detects
   tone progression (bullish → neutral → cautious → evasive) on the same topic, flags
   evasive answers, and computes the growth change before vs. after the shift
   (`lead_growth_decay_pct`), so a "turned cautious then slowed down" pattern is
   surfaced as an investor warning.
3. **New agent `management_tracker`** (`agents/management_tracker.md`) + `TRACK` stage
   in the orchestrator. The report gained §10 (scorecard + radar + warning callout).

Sample output: credibility 51/100, conservatism 21/100, mean deviation −14.4%, three
channel-inventory tone shifts ending in an evasive answer. Tests expanded to 30 (all
pass).

## 8. Third iteration — debate, due-diligence, and richer overview

After the second delivery, four extensions were added (commit
`...`):

1. **Richer company overview** — the data pack gained a `business` block (industry,
   segments, product lines with margins/growth, upstream/downstream, channel mix,
   capacity) and a `competitors` block (KPI tables). The report's §3 now renders product
   lines, a segment pie chart, a supply/value-chain flowchart, channel mix, and capacity.
2. **More chart types** — in addition to bar charts, the report now uses Mermaid
   multi-series `line` charts (margin trend, product-line margin vs growth) and `pie`
   charts (segment mix, channel mix) and a `flowchart` (supply chain).
3. **Bull vs Bear debate (§8)** — two new agents (`bull`, `bear`) argue from the *same*
   metrics and data pack; their divergence is rendered as theses, key bets/risks,
   attacked assumptions, and a "divergence focus" table that surfaces what buying the
   stock is really betting on.
4. **Action-oriented due diligence (§9)** — a `due_diligence` agent compares the company
   against peers, flags KPI outliers, and converts each into a checkable future
   news/indicator (the watchlist).

The orchestrator state machine is now
`PLAN → COLLECT → COMPUTE → DEBATE → DD → DRAFT → REVIEW → DECIDE → GATES → PUBLISH`.
Required sections extended to §10; tests expanded to 21 (all pass).

## 7. Report format upgrade (second iteration)

After initial delivery, the report was upgraded to a sell-side research-house format
(commit `Enrich report to sell-side format ...`):

- **New structure:** executive summary (rating / reference price / fair value / implied
  upside / key multiples), investment thesis, then numbered sections.
- **Charts (all driven deterministically by the metrics object):**
  - Mermaid `xychart-beta` bar charts for revenue, gross margin, net margin, and FCF
    trends (per-year series from `finance_calc.margin_series` / `free_cash_flow`).
  - DuPont decomposition bars (net margin × asset turnover × equity multiplier = ROE).
  - Peer-multiple comparison bars (P/E vs. synthetic peers).
  - DCF sensitivity table across a growth × discount grid
    (`finance_calc.dcf_sensitivity`).
  - Risk matrix (likelihood / impact / mitigation).
- **New deterministic calculators:** `margin_series`, `net_margin_series`, `roe_series`,
  `dcf_sensitivity`.
- **New gates:** required sections renumbered (`## 1. Executive Summary` … `## 8.
  Monitoring Plan`); the key-metrics table parser tracks `## 2. Key Metrics`.
- Rating is now computed consistently: `Overweight` iff DCF fair value exceeds price.

Tests still pass (16/16); the enriched report regenerates cleanly
(`python main.py run --ticker 600519 --data data/sample_600519.json`).

## 6. Owner decisions exercised

- Coverage approval and product spec: fixed in `docs/company_brief.md`.
- No gate overrides were needed during this prototype run; any override would be
  logged here with justification.
