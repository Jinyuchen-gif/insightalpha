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
        try:
            metrics["revenue_cagr"] = fc.cagr(
                fin[years[0]]["revenue"], fin[latest]["revenue"], len(years) - 1)
            trace.append(f"revenue_cagr({fin[years[0]]['revenue']} -> "
                         f"{fin[latest]['revenue']}, {len(years)-1}y) = {metrics['revenue_cagr']}%")
            metrics["gross_margin_latest"] = fc.margin(f["revenue"] - f["cogs"], f["revenue"])
            metrics["net_margin_latest"] = fc.margin(f["net_income"], f["revenue"])
            dup = fc.dupont_roe(f["net_income"], f["revenue"], f["total_assets"], f["equity"])
            metrics["roe_latest"] = dup["roe_pct"]
            trace.append(f"dupont_roe: margin {dup['net_margin_pct']}% x turnover "
                         f"{dup['asset_turnover']} x multiplier {dup['equity_multiplier']} "
                         f"= {dup['roe_pct']}%")
            metrics["fcf_latest"] = fc.free_cash_flow(f["operating_cf"], f["capex"])
            metrics["pe"] = fc.pe_ratio(price, f["net_income"], shares)
            metrics["pb"] = fc.pb_ratio(price, f["equity"], shares)
            metrics["ps"] = fc.ps_ratio(price, f["revenue"], shares)
            dcf_assumptions = pack.get("dcf_assumptions", {})
            metrics["dcf_value"] = fc.dcf_lite(
                metrics["fcf_latest"],
                dcf_assumptions.get("growth_stage1", 8.0),
                dcf_assumptions.get("years_stage1", 5),
                dcf_assumptions.get("growth_terminal", 2.5),
                dcf_assumptions.get("discount", 9.0),
                shares)
            trace.append(f"dcf_lite with {dcf_assumptions} = {metrics['dcf_value']} CNY/share")
        except ValueError as e:
            unavailable.append(str(e))
        return {"metrics": metrics, "calc_trace": trace, "unavailable": unavailable}

    # -- Stage 4: draft ------------------------------------------------------ #
    def _writer(self, payload: dict) -> dict:
        pack, m = payload["data_pack"], payload["metrics"]
        revision = payload.get("revision_count", 0)
        instructions = payload.get("revision_instructions", "")
        company, ticker = pack["company"], pack["ticker"]
        years = sorted(pack["financials"].keys())
        f_latest = pack["financials"][years[-1]]

        rows = "\n".join(
            f"| {label} | {m[key]:.2f} |"
            for label, key in METRIC_ROWS.items() if key in m)

        risks_body = (
            "- **Demand concentration:** revenue depends on a narrow product line.\n"
            "- **Policy and pricing risk:** regulatory or tax changes could compress margins.\n"
            "- **Channel inventory risk:** distributor stocking cycles can distort quarterly revenue.\n"
            "- **Sample-data caveat:** figures are synthetic; conclusions are illustrative only."
        ) if revision > 0 else (
            "- **Demand concentration:** revenue depends on a narrow product line.\n"
            "- **Policy and pricing risk:** regulatory or tax changes could compress margins."
        )

        md = f"""# DeepDive Report: {company} ({ticker})

## Key Metrics

| Metric | Value |
|--------|-------|
{rows}

## Company Overview

{company} (ticker {ticker}) is covered under the InsightAlpha DeepDive program based on a
{years[0]}–{years[-1]} synthetic data pack denominated in {pack.get('currency', 'CNY millions')}.

## Business & Revenue Mix

Revenue grew from {pack['financials'][years[0]]['revenue']:.0f} to
{f_latest['revenue']:.0f} CNY millions over the window, a CAGR of {m['revenue_cagr']:.2f}%.
The mix is concentrated in the flagship product line described in the data pack.

## Financial Analysis

Latest-year gross margin is {m['gross_margin_latest']:.2f}% and net margin is
{m['net_margin_latest']:.2f}%. DuPont decomposition puts latest-year ROE at
{m['roe_latest']:.2f}%. Free cash flow in the latest year was {m['fcf_latest']:.2f} CNY
millions (operating cash flow minus capex).

## Valuation

At the reference price, the stock trades at P/E {m['pe']:.2f}, P/B {m['pb']:.2f} and
P/S {m['ps']:.2f}. A transparent two-stage DCF-lite yields {m['dcf_value']:.2f} CNY per
share; the gap to market price should be read against the growth and discount
assumptions stated in the data pack.

## Risks

{risks_body}

## Monitoring Plan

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
