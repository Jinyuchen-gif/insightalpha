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

    def _writer(self, payload: dict) -> dict:
        pack, m = payload["data_pack"], payload["metrics"]
        revision = payload.get("revision_count", 0)
        instructions = payload.get("revision_instructions", "")
        company, ticker = pack["company"], pack["ticker"]
        years = sorted(pack["financials"].keys())
        f_latest = pack["financials"][years[-1]]
        cur = pack.get("currency", "CNY millions")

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

{company} (ticker {ticker}) is covered under the InsightAlpha DeepDive program based on a
{years[0]}–{years[-1]} synthetic data pack denominated in {cur}. The company operates a
concentrated flagship product line whose economics support industry-leading margins
(gross margin {m['gross_margin_latest']:.2f}% in {years[-1]}).

## 4. Business & Revenue Mix

Revenue grew from {rev[years[0]]:,.0f} to {rev[years[-1]]:,.0f} {cur}
(CAGR {m['revenue_cagr']:.2f}%). The mix is concentrated in the flagship line.

### 4.1 Revenue trend

{self._mermaid_bar(rev, 'Revenue by year', 'CNY mn')}

{self._sparkline(rev)}

## 5. Financial Analysis

Latest-year gross margin is {m['gross_margin_latest']:.2f}% and net margin is
{m['net_margin_latest']:.2f}%. DuPont decomposition puts latest-year ROE at
{m['roe_latest']:.2f}%. Free cash flow was {m['fcf_latest']:,.0f} {cur}.

### 5.1 Profitability trend

{self._mermaid_bar(gm, 'Gross margin by year', '%')}

{self._sparkline(gm)}

{self._mermaid_bar(nm, 'Net margin by year', '%')}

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

## 8. Monitoring Plan

Re-run this workflow after each earnings release: refresh the data pack, recompute all
metrics deterministically, and flag any metric that moves more than 2 percentage points
versus this baseline.

{DISCLAIMER}
"""
        note = f"revision {revision} addressing: {instructions}" if revision else "initial draft"
        return {"draft": md, "writer_note": note}

    # -- Stage 5: review ------------------------------------------------------ #
    def _reviewer(self, payload: dict) -> dict:
        draft = payload["draft"]
        defects = []
        if "Channel inventory risk" not in draft:
            defects.append("risks section is too thin: add channel-inventory and sample-data caveats")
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
