"""LLM client abstraction for the agent team.

Default is MockLLMClient: deterministic, offline, template-driven stand-ins for each
role so the full pipeline is reproducible without API keys. Set INSIGHTALPHA_API_KEY
and INSIGHTALPHA_BASE_URL to switch to an OpenAI-compatible endpoint.

Interface: complete(role: str, payload: dict) -> dict
Each role's contract is documented in agents/<role>.md.
"""

import json
import os
import urllib.request

from harness.deterministic import finance_calc as fc
from harness.deterministic import trust_calc as tc
from harness.quality_gates import DISCLAIMER, METRIC_ROWS


class LLMError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Mock (deterministic) agents
# --------------------------------------------------------------------------- #

class MockLLMClient:
    """Deterministic stand-ins. Same input -> same output, no network."""

    def complete(self, role: str, payload: dict) -> dict:
        handler = getattr(self, f"_{role}", None)
        if handler is None:
            raise LLMError(f"unknown role: {role}")
        return handler(payload)

    # -- Stage 1: plan ------------------------------------------------------- #
    def _research_director(self, payload: dict) -> dict:
        return {
            "sections": ["Company Overview", "Business & Revenue Mix",
                         "Financial Analysis", "Valuation", "Risks", "Monitoring Plan"],
            "focus_questions": [
                "Is revenue growth accelerating or decelerating?",
                "Is profitability (margins, ROE) stable across the 3-year window?",
                "Does free cash flow cover the valuation implied by multiples?",
            ],
            "metrics": list(dict.fromkeys(METRIC_ROWS.values())),
        }

    # -- Stage 2: validate data pack ----------------------------------------- #
    def _data_collector(self, payload: dict) -> dict:
        pack = payload["data_pack"]
        issues = []
        required = ["revenue", "cogs", "net_income", "total_assets", "equity",
                    "operating_cf", "capex", "shares_outstanding", "price"]
        years = sorted(pack.get("financials", {}).keys())
        if len(years) < 3:
            issues.append(f"need 3 years of financials, got {len(years)}")
        for y in years:
            fin = pack["financials"][y]
            for field in required[:-2]:  # per-year financial fields only
                if field not in fin:
                    issues.append(f"{y}: missing field '{field}'")
            if "revenue" in fin and "net_income" in fin and fin["net_income"] > fin["revenue"]:
                issues.append(f"{y}: net income exceeds revenue (inconsistent)")
            if "total_assets" in fin and "equity" in fin and fin["equity"] > fin["total_assets"]:
                issues.append(f"{y}: equity exceeds total assets (inconsistent)")
        for field in required[-2:]:
            if field not in pack.get("market", {}):
                issues.append(f"market: missing field '{field}'")
        notes = "All required fields present and internally consistent." if not issues \
            else f"{len(issues)} issue(s) found."
        return {"valid": not issues, "issues": issues, "notes": notes}

    # -- Stage 3: deterministic calculation ---------------------------------- #
    def _quant_analyst(self, payload: dict) -> dict:
        """The agent's 'tool calls' are executed here — deterministically."""
        pack = payload["data_pack"]
        years = sorted(pack["financials"].keys())
        fin = pack["financials"]
        market = pack["market"]
        latest = years[-1]
        f = fin[latest]
        shares = market["shares_outstanding"]
        price = market["price"]

        metrics, trace, unavailable = {}, [], []

        # per-year series for charts
        rev = {y: fin[y]["revenue"] for y in years}
        cogs = {y: fin[y]["cogs"] for y in years}
        ni = {y: fin[y]["net_income"] for y in years}
        eq = {y: fin[y]["equity"] for y in years}
        ocf = {y: fin[y]["operating_cf"] for y in years}
        capex = {y: fin[y]["capex"] for y in years}
        metrics["revenue"] = rev
        metrics["gross_margin_series"] = fc.margin_series(rev, cogs)
        metrics["net_margin_series"] = fc.net_margin_series(rev, ni)
        metrics["roe_series"] = fc.roe_series(ni, eq)
        metrics["fcf_series"] = {y: fc.free_cash_flow(ocf[y], capex[y]) for y in years}
        trace.append(f"series computed for {years}")

        try:
            metrics["revenue_cagr"] = fc.cagr(
                fin[years[0]]["revenue"], fin[latest]["revenue"], len(years) - 1)
            trace.append(f"revenue_cagr({fin[years[0]]['revenue']} -> "
                         f"{fin[latest]['revenue']}, {len(years)-1}y) = {metrics['revenue_cagr']}%")
            metrics["gross_margin_latest"] = fc.margin(f["revenue"] - f["cogs"], f["revenue"])
            metrics["net_margin_latest"] = fc.margin(f["net_income"], f["revenue"])
            dup = fc.dupont_roe(f["net_income"], f["revenue"], f["total_assets"], f["equity"])
            metrics["roe_latest"] = dup["roe_pct"]
            # keep the three DuPont components for the decomposition chart
            metrics["dupont"] = dup
            trace.append(f"dupont_roe: margin {dup['net_margin_pct']}% x turnover "
                         f"{dup['asset_turnover']} x multiplier {dup['equity_multiplier']} "
                         f"= {dup['roe_pct']}%")
            metrics["fcf_latest"] = fc.free_cash_flow(f["operating_cf"], f["capex"])
            metrics["pe"] = fc.pe_ratio(price, f["net_income"], shares)
            metrics["pb"] = fc.pb_ratio(price, f["equity"], shares)
            metrics["ps"] = fc.ps_ratio(price, f["revenue"], shares)
            dcf_assumptions = pack.get("dcf_assumptions", {})
            g1 = dcf_assumptions.get("growth_stage1", 8.0)
            y1 = dcf_assumptions.get("years_stage1", 5)
            gt = dcf_assumptions.get("growth_terminal", 2.5)
            dr = dcf_assumptions.get("discount", 9.0)
            metrics["dcf_value"] = fc.dcf_lite(metrics["fcf_latest"], g1, y1, gt, dr, shares)
            metrics["dcf_assumptions"] = {"growth_stage1": g1, "years_stage1": y1,
                                          "growth_terminal": gt, "discount": dr}
            # sensitivity grid: growth ±2pp, discount ±1.5pp around base
            metrics["dcf_sensitivity"] = fc.dcf_sensitivity(
                metrics["fcf_latest"], shares, y1,
                [g1 - 2, g1, g1 + 2], [dr - 1.5, dr, dr + 1.5], gt)
            trace.append(f"dcf_lite with {dcf_assumptions} = {metrics['dcf_value']} CNY/share")
            # peer comparison (synthetic reference multiples)
            peers = pack.get("peers", {})
            metrics["peer_pe"] = {"Company": metrics["pe"],
                                  **{k: v for k, v in peers.get("pe", {}).items()}}
            metrics["peer_pb"] = {"Company": metrics["pb"],
                                  **{k: v for k, v in peers.get("pb", {}).items()}}
        except ValueError as e:
            unavailable.append(str(e))
        return {"metrics": metrics, "calc_trace": trace, "unavailable": unavailable}

    # -- Stage 4: draft ------------------------------------------------------ #
    # Chart helpers (pure, render deterministic markdown/ASCII charts).
    @staticmethod
    def _bar(values: dict, unit: str = "") -> str:
        """Horizontal ASCII bar chart. values: {label: float}."""
        if not values:
            return ""
        vmax = max(values.values())
        lines = []
        for label, v in values.items():
            bar = "█" * max(1, round(v / vmax * 30))
            lines.append(f"| {label:<18} | {bar:<30} | {v:.2f}{unit} |")
        header = "| Label | | Value |\n|-------|-|-------|"
        return header + "\n" + "\n".join(lines)

    @staticmethod
    def _sparkline(series: dict) -> str:
        """Trend sparkline from a {year: value} series; absolute-height bars."""
        if not series:
            return ""
        vmax = max(series.values()) or 1.0
        cells = []
        for y in sorted(series):
            v = series[y]
            h = max(1, round(v / vmax * 12))
            cells.append(f"{y} {'█' * h} {v:,.0f}")
        return "  ".join(cells)

    @staticmethod
    def _mermaid_bar(series: dict, title: str, ylabel: str, pct: bool = False) -> str:
        """Mermaid xychart-beta vertical bar chart from {label: value}."""
        labels = ", ".join(f'"{k}"' for k in series)
        return (
            f"```mermaid\nxychart-beta\n"
            f"    title \"{title}\"\n"
            f"    x-axis [{labels}]\n"
            f"    y-axis \"{ylabel}\" 0 --> {max(series.values()) * 1.2:.0f}\n"
            f"    bar [{', '.join(f'{v:.1f}' for v in series.values())}]\n```"
        )

    @staticmethod
    def _mermaid_line(multi_series: dict, title: str, ylabel: str) -> str:
        """Mermaid xychart-beta multi-line chart. multi_series: {name: {x: y}}."""
        x_keys = sorted(next(iter(multi_series.values())))
        labels = ", ".join(f'"{k}"' for k in x_keys)
        ymax = max(max(s.values()) for s in multi_series.values())
        lines = []
        for name, series in multi_series.items():
            vals = ", ".join(f"{series[k]:.1f}" for k in x_keys)
            lines.append(f"    line \"{name}\" [{vals}]")
        return (
            f"```mermaid\nxychart-beta\n"
            f"    title \"{title}\"\n"
            f"    x-axis [{labels}]\n"
            f"    y-axis \"{ylabel}\" 0 --> {ymax * 1.2:.0f}\n"
            + "\n".join(lines) + "\n```"
        )

    @staticmethod
    def _mermaid_pie(slices: dict, title: str) -> str:
        """Mermaid pie chart for composition (revenue mix, channel mix)."""
        data = "\n    ".join(f'"{k}" : {v}' for k, v in slices.items())
        return f"```mermaid\npie showData\n    title {title}\n    {data}\n```"

    @staticmethod
    def _mermaid_flow(nodes: list, edges: list, title: str) -> str:
        """Mermaid flowchart for supply/value chain."""
        body = "\n    ".join(nodes + edges)
        return f"```mermaid\nflowchart LR\n    {body}\n```"

    def _writer(self, payload: dict) -> dict:
        pack, m = payload["data_pack"], payload["metrics"]
        revision = payload.get("revision_count", 0)
        instructions = payload.get("revision_instructions", "")
        debate = payload.get("debate", {})
        dd = payload.get("due_diligence", {})
        track = payload.get("management_track", {})
        company, ticker = pack["company"], pack["ticker"]
        years = sorted(pack["financials"].keys())
        f_latest = pack["financials"][years[-1]]
        cur = pack.get("currency", "CNY millions")
        biz = pack.get("business", {})
        comp = pack.get("competitors", {})

        rev = m["revenue"]
        gm, nm, roe, fcf = (m["gross_margin_series"], m["net_margin_series"],
                            m["roe_series"], m["fcf_series"])
        dup = m["dupont"]
        dcf_a = m["dcf_assumptions"]
        base = m["dcf_value"]
        sens = m["dcf_sensitivity"]

        # --- sensitivity table (deterministic) ---
        gs = [dcf_a["growth_stage1"] - 2, dcf_a["growth_stage1"], dcf_a["growth_stage1"] + 2]
        ds = [dcf_a["discount"] - 1.5, dcf_a["discount"], dcf_a["discount"] + 1.5]
        sens_rows = ["| Growth \\\\ Discount | " + " | ".join(f"{d:.1f}%" for d in ds) + " |",
                     "|---|" + "---|" * len(ds)]
        for g in gs:
            cells = " | ".join(f"{sens[f'g{g:.0f}_d{d:.0f}']:.2f}" for d in ds)
            sens_rows.append(f"| {g:.1f}% | {cells} |")
        sens_table = "\n".join(sens_rows)

        # --- key metrics table (fixed header required by gates) ---
        rows = "\n".join(
            f"| {label} | {m[key]:.2f} |"
            for label, key in METRIC_ROWS.items() if key in m)

        # --- peer multiples ---
        peer_pe = m["peer_pe"]; peer_pb = m["peer_pb"]

        # --- risk matrix ---
        risks = [
            ("Demand concentration", "High", "Medium",
             "Revenue depends on a narrow product line; mitigate via channel mix."),
            ("Policy & pricing risk", "Medium", "High",
             "Regulatory or tax changes could compress margins."),
            ("Channel inventory risk", "Medium", "Medium",
             "Distributor stocking cycles can distort quarterly revenue."),
            ("Sample-data caveat", "High", "High",
             "Figures are synthetic; conclusions illustrative only."),
        ]
        risk_rows = "\n".join(
            f"| {r} | {l} | {i} | {mit} |" for r, l, i, mit in risks)

        # --- revisions handling ---
        revision_note = ""
        if revision > 0:
            revision_note = f"\n> **Revision {revision}** — addressing: {instructions}\n"

        # --- DCF assumption "model inputs" table ---
        model_rows = (
            f"| Revenue ({years[-1]}) | {rev[years[-1]]:,.0f} {cur} |\n"
            f"| Net income ({years[-1]}) | {f_latest['net_income']:,.0f} {cur} |\n"
            f"| FCF ({years[-1]}) | {m['fcf_latest']:,.0f} {cur} |\n"
            f"| Stage-1 growth | {dcf_a['growth_stage1']:.1f}% |\n"
            f"| Stage-1 years | {dcf_a['years_stage1']} |\n"
            f"| Terminal growth | {dcf_a['growth_terminal']:.1f}% |\n"
            f"| Discount rate | {dcf_a['discount']:.1f}% |\n"
            f"| Shares outstanding | {pack['market']['shares_outstanding']:,.1f} mn |"
        )

        # --- upside / rating ---
        upside = (m['dcf_value'] / pack['market']['price'] - 1) * 100
        rating = "Overweight" if upside > 0 else "Underweight"

        # === Company Overview content (rich) ===
        segments = biz.get("segments", {})
        seg_pie = self._mermaid_pie(
            {k: v * 100 for k, v in segments.items()}, "Revenue mix by segment")
        product_lines = biz.get("product_lines", [])
        pl_rows = "\n".join(
            f"| {p['name']} | {p['tier']} | {p['gross_margin_pct']:.1f}% | {p['growth_pct']:.1f}% |"
            for p in product_lines)
        upstream = "\n".join(f"- {u}" for u in biz.get("upstream", []))
        downstream = "\n".join(f"- {d}" for d in biz.get("downstream", []))
        channel_mix = biz.get("channel_mix", {})
        channel_pie = self._mermaid_pie(
            {k: v * 100 for k, v in channel_mix.items()}, "Channel mix")
        cap = biz.get("capacity", {})

        # supply-chain flow chart
        supply_flow = self._mermaid_flow(
            ["Upstream[Upstream: sorghum & aging]",
             "Core[Core production: base liquor]",
             "Blend[Blending & bottling]",
             "Direct[Direct: i-Moutai / stores]",
             "Wholesale[Wholesale distributors]",
             "Retail[Retail & duty-free]"],
            ["Upstream --> Core", "Core --> Blend",
             "Blend --> Direct", "Blend --> Wholesale", "Blend --> Retail"],
            "Value / supply chain")

        # product-line margin + growth comparison (multi-series line)
        pl_margin = {p['name']: p['gross_margin_pct'] for p in product_lines}
        pl_growth = {p['name']: p['growth_pct'] for p in product_lines}

        # === Bull vs Bear debate content ===
        bull, bear = debate.get("bull", {}), debate.get("bear", {})
        bull_bets = "\n".join(
            f"- **{b['variable']}** — {b['claim']} *(implied by {b['implied_by']})*"
            for b in bull.get("key_bets", []))
        bear_risks = "\n".join(
            f"- **{r['variable']}** — {r['claim']} *(implied by {r['implied_by']})*"
            for r in bear.get("key_risks", []))
        bull_attack = "\n".join(f"- {a}" for a in bull.get("attacked_assumptions", []))
        bear_attack = "\n".join(f"- {a}" for a in bear.get("attacked_assumptions", []))

        # divergence focus: variables both sides bet on
        divergence = [
            ("Premium pricing power", "Pricing hikes stick; supply is origin-limited",
             "Policy/anti-extravagance caps pricing; margin peak"),
            ("Channel mix shift", "Direct channel de-risks inventory",
             "Wholesale still 41%; de-stocking hits 1–2 quarters"),
            ("Terminal growth", "Mid-teens growth durable",
             "DCF fair value below price at 2.5% terminal growth"),
        ]
        div_rows = "\n".join(
            f"| {v} | {b} | {be} |" for v, b, be in divergence)

        # === Due-diligence anomalies + watchlist ===
        anomalies = dd.get("anomalies", [])
        watchlist = dd.get("watchlist", [])
        anom_rows = "\n".join(
            f"| {a['kpi']} | {a['company']} | {a['peer_median']} | {a['flag'].upper()} | "
            f"{a['why_it_matters']} |" for a in anomalies)
        watch_rows = "\n".join(
            f"| {w['trigger']} | {w['what_to_watch']} | {w['direction']} | {w['source_type']} |"
            for w in watchlist)

        # competitor comparison table
        comp_rows = "\n".join(
            f"| {k} | {v.get('revenue_growth_pct','')}% | {v.get('net_margin_pct','')}% | "
            f"{v.get('inventory_days','')} | {v.get('channel_inventory_months','')} |"
            for k, v in comp.items() if isinstance(v, dict))

        # === Management credibility (scorecard + avoidance radar) ===
        scorecard = track.get("scorecard", {})
        radar = track.get("avoidance_radar", {})
        track_warning = track.get("warning", "")

        # scorecard details table
        sc_details = scorecard.get("details", [])
        sc_rows = "\n".join(
            f"| {d['year']} | {d['item']} | {d['guidance']:.1f}% | {d['actual']:.1f}% | "
            f"{d['deviation_pct']:+.1f}% | {d['source']} |" for d in sc_details)

        # tone-shift / evasion rows
        shifts = radar.get("shifts", [])
        shift_rows = "\n".join(
            f"| {s['topic']} | {s['from_tone']} → {s['to_tone']} | {s['period']} |"
            for s in shifts)
        evasion = radar.get("evasion_flags", [])
        evasion_rows = "\n".join(
            f"| {e['period']} | {e['topic']} | *\"{e['phrase']}\"* |" for e in evasion)

        # credibility gauge (ASCII)
        cred = scorecard.get("credibility_score", 0.0)
        cons = scorecard.get("conservatism_score", 0.0)
        cred_bar = "█" * max(1, round(cred / 100 * 30))
        cons_bar = "█" * max(1, round(cons / 100 * 30))

        track_warning_block = (
            f"\n\n> ⚠️ **预警：** {track_warning}" if track_warning else "")
        md = f"""# {company} ({ticker}) — Equity Research Report

> **InsightAlpha Research** · DeepDive Coverage · {pack['market']['price_date']}
{revision_note}
---

## 1. Executive Summary

| | |
|---|---|
| **Rating** | **{rating}** (synthetic, for illustration) |
| **Reference price** | {pack['market']['price']:,.2f} CNY |
| **DCF-lite fair value** | {m['dcf_value']:.2f} CNY/share |
| **Implied upside** | {upside:.1f}% |
| **P/E (TTM)** | {m['pe']:.2f}x |
| **Revenue CAGR ({years[0]}–{years[-1]})** | {m['revenue_cagr']:.2f}% |
| **Latest ROE** | {m['roe_latest']:.2f}% |

**Investment thesis.** Revenue compounded at {m['revenue_cagr']:.2f}% over the window while
latest-year ROE reached {m['roe_latest']:.2f}%, driven by a {dup['net_margin_pct']:.2f}%
net margin and an equity multiplier of {dup['equity_multiplier']:.2f}x. Free cash flow of
{m['fcf_latest']:,.0f} {cur} funds a self-financing growth model. Our DCF-lite fair value
of {m['dcf_value']:.2f} CNY/share sits {upside:.1f}%
vs. the reference price; the gap is driven by the growth and discount assumptions in §6.

## 2. Key Metrics

| Metric | Value |
|--------|-------|
{rows}

## 3. Company Overview

{company} (ticker {ticker}) operates in the **{biz.get('industry', 'n/a')}** industry, covered
here from a {years[0]}–{years[-1]} synthetic data pack denominated in {cur}.

### 3.1 Industry & positioning

The company competes in premium spirits, where origin-constrained supply and multi-year
aging cycles create a structural barrier to entry. Its flagship line anchors the
ultra-premium tier, supporting an industry-leading gross margin of
{m['gross_margin_latest']:.2f}% in {years[-1]}.

### 3.2 Product lines

| Product line | Tier | Gross margin | Growth |
|---|---|---|---|
{pl_rows}

### 3.3 Revenue mix by segment

{seg_pie}

### 3.4 Supply chain & value chain

{supply_flow}

**Upstream:**
{upstream}

**Downstream:**
{downstream}

### 3.5 Channel mix

{channel_pie}

### 3.6 Capacity & inventory

| Capacity metric | Value |
|---|---|
| Base liquor output | {cap.get('base_liquor_output_ton', 'n/a'):,} tonnes |
| Aged base-liquor inventory | {cap.get('aged_base_liquor_inventory_ton', 'n/a'):,} tonnes |
| Utilization | {cap.get('utilization_pct', 'n/a')}% |

## 4. Business & Revenue Mix

Revenue grew from {rev[years[0]]:,.0f} to {rev[years[-1]]:,.0f} {cur}
(CAGR {m['revenue_cagr']:.2f}%). The mix is concentrated in the flagship line.

### 4.1 Revenue trend

{self._mermaid_bar(rev, 'Revenue by year', 'CNY mn')}

{self._sparkline(rev)}

### 4.2 Product-line margin vs growth

{self._mermaid_line({"Gross margin %": pl_margin, "Growth %": pl_growth},
                    "Product-line margin vs growth", "%")}

## 5. Financial Analysis

Latest-year gross margin is {m['gross_margin_latest']:.2f}% and net margin is
{m['net_margin_latest']:.2f}%. DuPont decomposition puts latest-year ROE at
{m['roe_latest']:.2f}%. Free cash flow was {m['fcf_latest']:,.0f} {cur}.

### 5.1 Profitability trend

{self._mermaid_line({"Gross margin %": gm, "Net margin %": nm},
                    "Margin trend", "%")}

### 5.2 DuPont decomposition of ROE ({years[-1]})

Net margin {dup['net_margin_pct']:.2f}% × asset turnover {dup['asset_turnover']:.2f}x
× equity multiplier {dup['equity_multiplier']:.2f}x = **ROE {m['roe_latest']:.2f}%**.

{self._bar({"Net margin (%)": dup['net_margin_pct'],
            "Asset turnover (x)": dup['asset_turnover'],
            "Equity multiplier (x)": dup['equity_multiplier']})}

| Component | Value |
|---|---|
| Net margin | {dup['net_margin_pct']:.2f}% |
| Asset turnover | {dup['asset_turnover']:.2f}x |
| Equity multiplier | {dup['equity_multiplier']:.2f}x |
| **ROE** | **{m['roe_latest']:.2f}%** |

### 5.3 Free cash flow trend

{self._mermaid_bar(fcf, 'Free cash flow by year', 'CNY mn')}

## 6. Valuation

At the reference price the stock trades at P/E {m['pe']:.2f}, P/B {m['pb']:.2f} and
P/S {m['ps']:.2f}. A transparent two-stage DCF-lite yields {m['dcf_value']:.2f} CNY/share.

### 6.1 Peer multiples

{self._bar(peer_pe, 'x')}

*P/E comparison — reference multiples are synthetic.*

### 6.2 DCF-lite model inputs

| Input | Value |
|---|---|
{model_rows}

### 6.3 DCF sensitivity (fair value per share, CNY)

{sens_table}

## 7. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
{risk_rows}

## 8. Bull vs Bear Debate

Two adversarial analysts — a **Bull (乐观派)** and a **Bear (极端排雷派)** — argued from
the *same* financials and metrics. Their divergence reveals what buying this stock is
really betting on.

### 8.1 Bull thesis

{bull.get('thesis', '')}

**What the bull is betting on:**
{bull_bets}

### 8.2 Bear thesis

{bear.get('thesis', '')}

**What the bear is warning about:**
{bear_risks}

### 8.3 Where they attack each other

**Bull attacks bear assumptions:**
{bull_attack}

**Bear attacks bull assumptions:**
{bear_attack}

### 8.4 Divergence focus — the core variables

| Core variable | Bull's bet | Bear's bet |
|---|---|---|
{div_rows}

> **What you are really betting on:** each row above is a priced-in assumption. If you
> buy, you are long the bull's column; the bear's column is your downside scenario.

## 9. Action-Oriented Due Diligence

The DD analyst compared the company against competitors and flagged outliers, then
converted each into a checkable future signal.

### 9.1 Competitive anomaly scan

| KPI | Company | Peer median | Flag | Why it matters |
|---|---|---|---|---|
{anom_rows}

### 9.2 Competitor comparison

| Company | Rev growth % | Net margin % | Inventory days | Channel inv. months |
|---|---|---|---|---|
{comp_rows}

### 9.3 Watchlist — news & indicators to monitor

| Trigger | What to watch | Direction | Source |
|---|---|---|---|
{watch_rows}

## 10. Management Credibility — Words vs. Deeds

The Management Tracker agent reconciled 3–5 years of guidance against actuals, and
scanned earnings-call transcripts for tone shifts and evasion.{track_warning_block}

### 10.1 Promise-vs-actual scorecard (历史画饼率积分卡)

**Credibility score: {cred:.0f}/100** &nbsp;|&nbsp; **Conservatism score: {cons:.0f}/100**
&nbsp;|&nbsp; Mean deviation: {scorecard.get('mean_deviation_pct', 0.0):+.1f}%

Credibility: `{cred_bar}` {cred:.0f}/100

Conservatism: `{cons_bar}` {cons:.0f}/100

| Year | Promise | Guidance | Actual | Deviation | Source |
|---|---|---|---|---|---|
{sc_rows}

*Deviation = (actual − guidance)/guidance. Negative = over-promised; positive = under-promised (conservative).*

### 10.2 Earnings-call avoidance radar (回避雷达)

Tone progression toward caution/evasion on the same topic is a leading signal.

**Tone shifts detected:**

| Topic | Tone change | Period |
|---|---|---|
{shift_rows}

**Evasive answers:**

| Period | Topic | Quote |
|---|---|---|
{evasion_rows}

**Growth after the shift:** {radar.get('lead_growth_decay_pct', 0.0):+.1f}pp vs. before
(a negative number means growth decelerated after management went cautious).

## 11. Monitoring Plan

Re-run this workflow after each earnings release: refresh the data pack, recompute all
metrics deterministically, and flag any metric that moves more than 2 percentage points
versus this baseline. The §9 watchlist is your pre-emptive checklist between refreshes;
the §10 radar flags management-tone changes that historically precede volatility.

{DISCLAIMER}
"""
        note = f"revision {revision} addressing: {instructions}" if revision else "initial draft"
        return {"draft": md, "writer_note": note}

    # -- Stage 5: bull vs bear debate ---------------------------------------- #
    def _bull(self, payload: dict) -> dict:
        m, pack = payload["metrics"], payload["data_pack"]
        biz = pack.get("business", {})
        return {
            "thesis": (
                "The company owns scarce, origin-constrained supply and premium pricing "
                "power. Gross margin of {gm:.2f}% and ROE of {roe:.2f}% are structurally "
                "defensible, and FCF of {fcf:,.0f} {cur} funds growth without dilution. "
                "The apparent valuation premium is the market pricing persistence."
            ).format(gm=m["gross_margin_latest"], roe=m["roe_latest"],
                     fcf=m["fcf_latest"], cur=pack.get("currency", "CNY mn")),
            "key_bets": [
                {"variable": "Premium pricing power",
                 "claim": "List-price hikes stick because supply is origin-limited.",
                 "implied_by": f"gross margin {m['gross_margin_latest']:.2f}%"},
                {"variable": "Revenue growth durability",
                 "claim": "Mid-teens growth is sustainable via direct-channel mix shift.",
                 "implied_by": f"revenue CAGR {m['revenue_cagr']:.2f}%"},
                {"variable": "Channel control",
                 "claim": "Direct channel (i-Moutai) reduces wholesaler inventory risk.",
                 "implied_by": f"direct mix {biz.get('channel_mix', {}).get('Direct', 0.44)*100:.0f}%"},
            ],
            "evidence": [
                f"3-year revenue from {pack['financials']['2022']['revenue']:,.0f} to "
                f"{pack['financials']['2024']['revenue']:,.0f} {pack['currency']}",
                f"FCF margin stable near {m['fcf_latest']/m['revenue']['2024']*100:.0f}%",
            ],
            "attacked_assumptions": [
                "Bear's 'channel inventory crash' ignores the direct-channel shift.",
                "Bear's 'aging lockup is a drag' ignores that aged inventory is the moat.",
            ],
        }

    def _bear(self, payload: dict) -> dict:
        m, pack = payload["metrics"], payload["data_pack"]
        biz = pack.get("business", {})
        comp = pack.get("competitors", {}).get("Company", {})
        return {
            "thesis": (
                "The valuation embeds a perfection assumption. Inventory days of "
                "{inv} dwarf peers, wholesale still makes up {ws:.0f}% of mix (channel "
                "inventory risk), and if wholesalers de-stock, direct channel cannot "
                "absorb the shortfall fast enough."
            ).format(inv=comp.get("inventory_days", 400),
                     ws=biz.get("channel_mix", {}).get("Wholesale", 0.41) * 100),
            "key_risks": [
                {"variable": "Channel inventory",
                 "claim": "Wholesale mix of 41% means de-stocking can distort 1–2 quarters.",
                 "implied_by": f"wholesale mix {biz.get('channel_mix', {}).get('Wholesale', 0.41)*100:.0f}%"},
                {"variable": "Aging-cycle lockup",
                 "claim": f"Inventory days ~{comp.get('inventory_days', 400)} is working capital tied up in base liquor.",
                 "implied_by": f"inventory_days {comp.get('inventory_days', 400)}"},
                {"variable": "Terminal growth",
                 "claim": "DCF fair value is below price on 2.5% terminal growth.",
                 "implied_by": f"implied upside {(m['dcf_value']/pack['market']['price']-1)*100:.1f}%"},
            ],
            "evidence": [
                f"DCF fair value {m['dcf_value']:.2f} vs price {pack['market']['price']:,.2f}",
                f"P/E {m['pe']:.2f}x is above the peer P/E median",
            ],
            "attacked_assumptions": [
                "Bull's 'pricing power is infinite' ignores policy/anti-extravagance risk.",
                "Bull's 'direct channel solves everything' ignores wholesale still 41%.",
            ],
        }

    def _due_diligence(self, payload: dict) -> dict:
        """Compare company KPIs against competitors; produce anomalies + watchlist."""
        comp = payload["competitors"]
        company = comp.get("Company", {})
        peers = {k: v for k, v in comp.items() if k != "Company"}
        anomalies = []
        watchlist = []

        def median(vals):
            s = sorted(vals)
            n = len(s)
            return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2

        kpi_specs = [
            ("inventory_days", "days", "high",
             "Inventory days far above peers — aging cycle is both moat and working-capital drag.",
             "Quarterly inventory / channel-stock disclosure",
             "bearish if inventory days keep rising while revenue growth slows",
             "interim & annual report, distributor surveys"),
            ("net_margin_pct", "%", "high",
             "Net margin materially above peers — justified by pricing power, or at risk from cost inflation?",
             "Raw-material (sorghum) cost and list-price changes",
             "bearish if margin narrows while price hikes stall",
             "earnings call, industry price indices"),
            ("channel_inventory_months", "months", "low",
             "Channel inventory below peers — clean, but leaves no buffer if demand surprises.",
             "Wholesaler de-stocking / restocking signals",
             "bearish if months-of-supply jumps above ~2.5",
             "distributor checks, i-Moutai app GMV"),
            ("receivables_days", "days", "low",
             "Receivables days much lower than peers — high bargaining power or aggressive channel terms?",
             "Change in receivables vs. revenue growth",
             "bearish if receivables days spike (channel stress)",
             "balance sheet, quarterly filings"),
            ("capex_revenue_pct", "%", "low",
             "Low capex intensity — asset-light, but is capacity expansion being under-invested?",
             "Capacity expansion announcements (base liquor output)",
             "bearish if growth stalls for lack of new capacity",
             "annual report capex guidance, project filings"),
        ]
        for kpi, unit, default_flag, why, trigger, direction, src in kpi_specs:
            cval = company.get(kpi)
            pvals = [peers[p].get(kpi) for p in peers if kpi in peers[p]]
            if cval is None or not pvals:
                continue
            med = median(pvals)
            flag = "high" if cval > med * 1.15 else ("low" if cval < med * 0.85 else "inline")
            if flag != "inline":
                anomalies.append({"kpi": kpi, "company": cval, "peer_median": round(med, 1),
                                  "unit": unit, "flag": flag, "why_it_matters": why})
                watchlist.append({"trigger": trigger, "what_to_watch": why,
                                  "direction": direction, "source_type": src})

        return {"anomalies": anomalies, "watchlist": watchlist}

    def _management_tracker(self, payload: dict) -> dict:
        """Score management credibility + detect tone-shift / evasion signals."""
        promises = payload.get("track_record", {}).get("promises", [])
        transcripts = payload.get("earnings_calls", {}).get("transcripts", [])

        scorecard = tc.credibility_score(promises) if promises else {
            "credibility_score": 50.0, "conservatism_score": 50.0,
            "mean_deviation_pct": 0.0, "details": []}
        radar = tc.tone_shift_scan(transcripts) if transcripts else {
            "shifts": [], "evasion_flags": [], "lead_growth_decay_pct": 0.0,
            "first_shift_period": None}

        # compose an actionable warning sentence (deterministic)
        warning = ""
        if radar.get("evasion_flags") and radar.get("lead_growth_decay_pct", 0) < 0:
            warning = (
                "Management turned evasive on channel inventory while growth decelerated "
                f"by {abs(radar['lead_growth_decay_pct']):.1f}pp after the shift — treat "
                "the next channel-stock disclosure as a key de-risking signal.")
        elif radar.get("shifts"):
            warning = (
                "A tone shift toward caution was detected but has not yet been followed "
                "by a confirmed growth slowdown; monitor the next quarter.")

        return {"scorecard": scorecard, "avoidance_radar": radar, "warning": warning}

    # -- Stage 5: review ------------------------------------------------------ #
    def _reviewer(self, payload: dict) -> dict:
        draft = payload["draft"]
        defects = []
        if "Channel inventory risk" not in draft:
            defects.append("risks section is too thin: add channel-inventory and sample-data caveats")
        if "Divergence focus" not in draft:
            defects.append("missing bull/bear divergence-focus table")
        if "Watchlist" not in draft:
            defects.append("missing action-oriented due-diligence watchlist")
        if "Promise-vs-actual scorecard" not in draft:
            defects.append("missing management credibility scorecard")
        if "avoidance radar" not in draft:
            defects.append("missing earnings-call avoidance radar")
        scores = {"numeric_fidelity": 5, "analytic_logic": 5,
                  "balance": 4 if defects else 5, "clarity": 5}
        return {"scores": scores, "defects": defects,
                "recommendation": "revise" if defects else "accept"}

    # -- Stage 6: editorial decision ------------------------------------------ #
    def _editor_in_chief(self, payload: dict) -> dict:
        if payload.get("gate_failures"):
            return {"action": "revise",
                    "instructions": "Fix failing gates: " + "; ".join(payload["gate_failures"])}
        review = payload["review"]
        if review["recommendation"] == "revise":
            return {"action": "revise",
                    "instructions": "Address reviewer defects: " + "; ".join(review["defects"])}
        return {"action": "accept", "instructions": ""}


# --------------------------------------------------------------------------- #
# OpenAI-compatible client (optional; keys from environment only)
# --------------------------------------------------------------------------- #

class OpenAICompatibleClient:
    def __init__(self):
        self.api_key = os.environ.get("INSIGHTALPHA_API_KEY")
        self.base_url = os.environ.get("INSIGHTALPHA_BASE_URL", "https://api.openai.com/v1")
        self.model = os.environ.get("INSIGHTALPHA_MODEL", "gpt-4o-mini")
        if not self.api_key:
            raise LLMError("INSIGHTALPHA_API_KEY not set; use mock mode")

    def complete(self, role: str, payload: dict) -> dict:
        prompt_path = os.path.join(os.path.dirname(__file__), "..", "agents", f"{role}.md")
        with open(prompt_path, encoding="utf-8") as fh:
            system = fh.read()
        body = json.dumps({
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=body,
            headers={"Authorization": f"Bearer {self.api_key}",
                     "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return json.loads(data["choices"][0]["message"]["content"])


def get_client():
    """Return the real client if configured, else the deterministic mock."""
    if os.environ.get("INSIGHTALPHA_API_KEY"):
        return OpenAICompatibleClient()
    return MockLLMClient()
