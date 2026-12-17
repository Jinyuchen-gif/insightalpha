"""One-command entry to open the interactive what-if report.

Usage:
    python -m whatif_serve --open          # start a local server and open whatif.html
    python -m whatif_serve --build         # (re)generate whatif.html + whatif_model.json

The server serves the current directory; ``whatif.html`` reads ``whatif_model.json``.
Run from the project root so both files (and the data pack) are resolvable.
"""

import argparse
import json
import os
import sys
import webbrowser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))


def build():
    """Regenerate whatif_model.json (and reference rows) from the sample data pack,
    then ensure whatif.html exists. Returns the model dict."""
    sys.path.insert(0, HERE)
    from harness.deterministic import whatif_calc as wc

    data_path = os.path.join(HERE, "data", "sample_600519.json")
    with open(data_path, encoding="utf-8") as fh:
        pack = json.load(fh)
    spec = pack.get("what_if", {})
    sliders = spec.get("sliders", [])
    scenarios = spec.get("scenarios", [])

    # Build the baseline context from the data pack + recomputed metrics.
    from harness.deterministic import finance_calc as fc
    years = sorted(pack["financials"].keys())
    latest = years[-1]
    f = pack["financials"][latest]
    rev = {y: pack["financials"][y]["revenue"] for y in years}
    ni = {y: pack["financials"][y]["net_income"] for y in years}
    cogs = {y: pack["financials"][y]["cogs"] for y in years}
    eq = {y: pack["financials"][y]["equity"] for y in years}
    ocf = {y: pack["financials"][y]["operating_cf"] for y in years}
    capex = {y: pack["financials"][y]["capex"] for y in years}
    gm_series = fc.margin_series(rev, cogs)
    dup = fc.dupont_roe(f["net_income"], f["revenue"], f["total_assets"], f["equity"])
    fcf_latest = fc.free_cash_flow(f["operating_cf"], f["capex"])
    dcf_assumptions = pack.get("dcf_assumptions", {})
    dcf_value = fc.dcf_lite(
        fcf_latest,
        dcf_assumptions["growth_stage1"], dcf_assumptions["years_stage1"],
        dcf_assumptions["growth_terminal"], dcf_assumptions["discount"],
        pack["market"]["shares_outstanding"])
    revenue_cagr = fc.cagr(
        pack["financials"][years[0]]["revenue"], f["revenue"], len(years) - 1)
    gross_margin_latest = gm_series[latest]
    capex_rev_pct = f["capex"] / f["revenue"] * 100.0

    context = {
        "revenue_growth_pct": fc._r2(revenue_cagr),
        "gross_margin_pct": gross_margin_latest,
        "capex_revenue_pct": fc._r2(capex_rev_pct),
        "discount": dcf_assumptions.get("discount", 9.0),
        "terminal_growth": dcf_assumptions.get("growth_terminal", 2.5),
        "Revenue": f["revenue"],
        "Net income": f["net_income"],
        "FCF": fcf_latest,
        "Gross margin": gross_margin_latest,
        "DCF value": dcf_value,
        "price": pack["market"]["price"],
        "revenue_latest": f["revenue"],
        "net_income_latest": f["net_income"],
        "ocf_latest": f["operating_cf"],
        "shares": pack["market"]["shares_outstanding"],
        "dcf_assumptions": dcf_assumptions,
    }
    for s in sliders:
        if "baseline" in s:
            context[s["knob"]] = s["baseline"]

    model = wc.build_model_json(context, sliders, scenarios)
    # attach Python-truth reference rows for the consistency check
    model["reference"] = wc.reference_rows(context, sliders)

    out = os.path.join(HERE, "whatif_model.json")
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(model, fh, ensure_ascii=False, indent=2)
    print(f"wrote {out} (fingerprint {model['meta']['fingerprint']})")
    return model


def serve(open_browser: bool):
    os.chdir(HERE)
    port = 8765
    handler = SimpleHTTPRequestHandler
    httpd = ThreadingHTTPServer(("127.0.0.1", port), handler)
    url = f"http://127.0.0.1:{port}/whatif.html"
    print(f"Serving what-if report at {url}  (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nstopped")


def main():
    ap = argparse.ArgumentParser(description="Interactive what-if report launcher")
    ap.add_argument("--open", action="store_true", help="serve + open in browser")
    ap.add_argument("--build", action="store_true", help="regenerate model JSON only")
    args = ap.parse_args()

    model = build()
    if args.open:
        serve(open_browser=True)
    elif args.build:
        pass  # already built above


if __name__ == "__main__":
    main()
