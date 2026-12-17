"""Deterministic what-if (假设分支) calculators — the single source of truth.

This module is the ONE deterministic computation core for the what-if feature. It has
three responsibilities:

1. Define the dependency graph (knobs -> conclusion nodes) and the propagation
   formulas/elasticities.
2. Export that graph as ``whatif_model.json`` so the self-contained interactive
   ``whatif.html`` can recompute the SAME results in-browser with zero external deps.
3. Provide a consistency check that verifies the JS-side formulas match the Python
   results (the HTML embeds a fingerprint of this graph; see ``fingerprint()``).

Design (mirrors the "branch interaction: slider/switch, not free rewrite" spec):
- A *node* is a named quantity (e.g. "Revenue", "Gross margin").
- A *knob* is a user-tunable input (slider value or scenario switch).
- An *edge* maps a knob change to a node delta via an elasticity or a formula id.
- Applying a knob returns, for every affected node: baseline, branch value, signed
  delta, a red/yellow/green direction flag, and a confidence level.

No LLM is called anywhere in this feature (0 token increment). All arithmetic is pure
and reproducible; percentages are in percent (%), money in CNY millions, per-share in
CNY, rounded half-up to 2 decimals.
"""

import json

from harness.deterministic.finance_calc import _r2

# Direction flags for red/yellow/green marking.
FLAG_BULLISH = "green"
FLAG_NEUTRAL = "yellow"
FLAG_BEARISH = "red"

# Thresholds (in absolute delta percentage) for the red/yellow/green marking.
# Included in the exported model so the HTML uses the identical thresholds.
DIRECTION_THRESHOLD = 1.0   # |effective delta| > 1.0pp => green or red, else yellow


def _signed_delta(baseline: float, branch: float) -> float:
    """(branch - baseline) / baseline as a percentage, signed."""
    if baseline == 0:
        return 0.0
    return _r2((branch - baseline) / baseline * 100.0)


def _direction(delta_pct: float, is_cost: bool = False) -> str:
    """Map a signed delta to a directional flag using the exported thresholds.

    Every conclusion node (Revenue, Net income, FCF, Gross margin, DCF value) is a
    positive indicator: an increase is green, a decrease is red. The ``is_cost`` flag is
    retained for future knob-level semantics but does not invert the node-level delta
    (the delta already carries the direction of the *conclusion*, not the knob).
    """
    if delta_pct > DIRECTION_THRESHOLD:
        return FLAG_BULLISH
    if delta_pct < -DIRECTION_THRESHOLD:
        return FLAG_BEARISH
    return FLAG_NEUTRAL


def _confidence(node: str, is_cost: bool) -> float:
    """Deterministic confidence (0-1) per conclusion node.

    High-confidence for first-order nodes (identity / direct formula), medium for
    elasticity-based second-order nodes. Exported so the HTML can show the same bar.
    """
    if node in ("Gross margin", "DCF value"):
        return 0.95
    if node == "FCF":
        return 0.85
    return 0.70  # elasticity-based (Revenue, Net income)


def dcf_lite(fcf, growth_stage1, years_stage1, growth_terminal, discount, shares):
    """Re-export for formula definitions; delegates to finance_calc.dcf_lite."""
    from harness.deterministic.finance_calc import dcf_lite as _dcf
    return _dcf(fcf, growth_stage1, years_stage1, growth_terminal, discount, shares)


# --------------------------------------------------------------------------- #
# Formula registry — each formula has an id so the exported JSON can name it and
# the HTML can implement the identical arithmetic.
# --------------------------------------------------------------------------- #

def _f_gross_margin(base, knob_value, ctx):
    """Gross margin = knob value (identity)."""
    return knob_value


def _f_net_income_gm(base, knob_value, ctx):
    """Net income shifts by the change in gross profit, holding opex fixed."""
    rev = ctx["revenue_latest"]
    gm_base = ctx["gross_margin_pct"]
    return ctx["net_income_latest"] + rev * (knob_value - gm_base) / 100.0


def _f_fcf_capex(base, knob_value, ctx):
    """FCF = operating cash flow - capex, where capex = revenue * capex_pct%."""
    capex = ctx["revenue_latest"] * knob_value / 100.0
    return ctx["ocf_latest"] - capex


def _f_dcf_discount(base, knob_value, ctx):
    a = ctx["dcf_assumptions"]
    return dcf_lite(ctx["FCF"], a["growth_stage1"], a["years_stage1"],
                    a["growth_terminal"], knob_value, ctx["shares"])


def _f_dcf_terminal(base, knob_value, ctx):
    a = ctx["dcf_assumptions"]
    return dcf_lite(ctx["FCF"], a["growth_stage1"], a["years_stage1"],
                    knob_value, a["discount"], ctx["shares"])


# Node specs: node -> list of (knob, kind, is_cost).
#   kind == "elasticity"  => node_pct_change = elasticity * knob_pct_change
#   kind == "formula:<id>" => node = formula(knob_value, context)
NODE_SPECS = {
    "Revenue": [("revenue_growth_pct", "elasticity:1.0", False)],
    "Net income": [("revenue_growth_pct", "elasticity:0.9", False),
                   ("gross_margin_pct", "formula:net_income_gm", False)],
    "FCF": [("revenue_growth_pct", "elasticity:1.1", False),
            ("capex_revenue_pct", "formula:fcf_capex", True)],
    "Gross margin": [("gross_margin_pct", "formula:gross_margin", False)],
    "DCF value": [("discount", "formula:dcf_discount", True),
                  ("terminal_growth", "formula:dcf_terminal", False)],
}

# Formula implementations, keyed by id (for Python-side computation).
FORMULAS = {
    "gross_margin": _f_gross_margin,
    "net_income_gm": _f_net_income_gm,
    "fcf_capex": _f_fcf_capex,
    "dcf_discount": _f_dcf_discount,
    "dcf_terminal": _f_dcf_terminal,
}


def _apply_edge(node, kind, is_cost, knob_base, knob_value, context):
    """Evaluate a single edge, returning (branch_value, is_elasticity)."""
    base = context.get(node)
    if base is None:
        return None
    if kind.startswith("elasticity:"):
        elasticity = float(kind.split(":", 1)[1])
        if knob_base == 0:
            branch = base
        else:
            pct_knob = (knob_value - knob_base) / knob_base * 100.0
            branch = base * (1.0 + elasticity * pct_knob / 100.0)
    else:  # formula:<id>
        fid = kind.split(":", 1)[1]
        branch = FORMULAS[fid](base, knob_value, context)
    return _r2(branch)


def apply_knob(knob: str, new_value: float, context: dict) -> list:
    """Return the affected-node Diff rows for one knob change (baseline -> new)."""
    rows = []
    knob_base = context.get(knob, new_value)
    for node, specs in NODE_SPECS.items():
        for (k, kind, is_cost) in specs:
            if k != knob:
                continue
            branch = _apply_edge(node, kind, is_cost, knob_base, new_value, context)
            if branch is None:
                continue
            base = context[node]
            delta = _signed_delta(base, branch)
            rows.append({
                "node": node,
                "baseline": _r2(base),
                "branch": branch,
                "delta_pct": delta,
                "flag": _direction(delta, is_cost),
                "confidence": _confidence(node, is_cost),
            })
    return rows


# --------------------------------------------------------------------------- #
# Model export (whatif_model.json)
# --------------------------------------------------------------------------- #

def build_model_json(context: dict, sliders: list, scenarios: list) -> dict:
    """Assemble the full serializable model that the HTML consumes.

    context : baseline values keyed by node/knob names.
    sliders : [{knob,label,unit,low,high,step,baseline}]
    scenarios: [{name,description,knobs:{knob:value}}]
    """
    return {
        "meta": {
            "fingerprint": fingerprint(),
            "direction_threshold": DIRECTION_THRESHOLD,
            "rounding": "half-up to 2 decimals",
            "note": "No LLM calls; all propagation is local and deterministic.",
        },
        "context": context,
        "nodes": [
            {
                "node": node,
                "baseline": _r2(context[node]),
                "edges": [
                    {"knob": k, "kind": kind, "is_cost": is_cost}
                    for (k, kind, is_cost) in specs
                ],
            }
            for node, specs in NODE_SPECS.items() if node in context
        ],
        "knobs": [
            {"knob": s["knob"], "label": s["label"], "unit": s.get("unit", ""),
             "low": s["low"], "high": s["high"], "step": s["step"],
             "baseline": s.get("baseline", context.get(s["knob"], 0.0))}
            for s in sliders
        ],
        "scenarios": scenarios,
    }


def fingerprint() -> str:
    """A stable hash of the graph so the HTML can assert it matches Python.

    The HTML embeds the same fingerprint and, on load, recomputes a few sample values
    and compares them to the Python-generated reference values in the JSON — a
    consistency check that guards against JS/Python drift.
    """
    import hashlib
    payload = json.dumps(NODE_SPECS, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def export_model_json(context: dict, sliders: list, scenarios: list, path: str) -> dict:
    """Write whatif_model.json and return the dict."""
    model = build_model_json(context, sliders, scenarios)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(model, fh, ensure_ascii=False, indent=2)
    return model


# --------------------------------------------------------------------------- #
# Consistency check: recompute reference rows that the HTML must reproduce.
# --------------------------------------------------------------------------- #

def reference_rows(context: dict, sliders: list) -> dict:
    """Compute the reference Diff rows (Python truth) for each slider at a few
    sample positions. The HTML recomputes these and asserts equality within a tiny
    epsilon, guaranteeing JS/Python consistency without a network round-trip."""
    ref = {}
    for s in sliders:
        knob = s["knob"]
        low, high = s["low"], s["high"]
        samples = [low, s["baseline"], high]
        ref[knob] = {
            str(v): apply_knob(knob, v, context) for v in samples
        }
    return ref
