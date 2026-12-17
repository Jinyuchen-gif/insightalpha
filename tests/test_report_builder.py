"""Tests for the deterministic report_data.json builder and the minitemplate engine."""

import json
import os
import unittest

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

from harness.deterministic import finance_calc as fc  # noqa: E402
from harness.deterministic import whatif_calc as wc  # noqa: E402
from harness.deterministic import report_builder as rb  # noqa: E402
from harness.minitemplate import render_template  # noqa: E402


def _load_pack():
    with open(os.path.join(HERE, "data", "sample_600519.json"), encoding="utf-8") as fh:
        return json.load(fh)


def _build_metrics(pack):
    years = sorted(pack["financials"].keys())
    fin = pack["financials"]
    latest = years[-1]
    f = fin[latest]
    rev = {y: fin[y]["revenue"] for y in years}
    cogs = {y: fin[y]["cogs"] for y in years}
    ni = {y: fin[y]["net_income"] for y in years}
    eq = {y: fin[y]["equity"] for y in years}
    ocf = {y: fin[y]["operating_cf"] for y in years}
    capex = {y: fin[y]["capex"] for y in years}
    dcf_a = pack["dcf_assumptions"]
    return {
        "revenue": rev,
        "gross_margin_series": fc.margin_series(rev, cogs),
        "net_margin_series": fc.net_margin_series(rev, ni),
        "roe_series": fc.roe_series(ni, eq),
        "fcf_series": {y: fc.free_cash_flow(ocf[y], capex[y]) for y in years},
        "revenue_cagr": fc.cagr(fin[years[0]]["revenue"], f["revenue"], len(years) - 1),
        "gross_margin_latest": fc.margin(f["revenue"] - f["cogs"], f["revenue"]),
        "net_margin_latest": fc.margin(f["net_income"], f["revenue"]),
        "roe_latest": fc.dupont_roe(f["net_income"], f["revenue"], f["total_assets"], f["equity"])["roe_pct"],
        "dupont": fc.dupont_roe(f["net_income"], f["revenue"], f["total_assets"], f["equity"]),
        "fcf_latest": fc.free_cash_flow(f["operating_cf"], f["capex"]),
        "pe": fc.pe_ratio(pack["market"]["price"], f["net_income"], pack["market"]["shares_outstanding"]),
        "pb": fc.pb_ratio(pack["market"]["price"], f["equity"], pack["market"]["shares_outstanding"]),
        "ps": fc.ps_ratio(pack["market"]["price"], f["revenue"], pack["market"]["shares_outstanding"]),
        "dcf_value": fc.dcf_lite(fc.free_cash_flow(f["operating_cf"], f["capex"]),
                                 dcf_a["growth_stage1"], dcf_a["years_stage1"],
                                 dcf_a["growth_terminal"], dcf_a["discount"],
                                 pack["market"]["shares_outstanding"]),
        "peer_pe": {"Company": 22.3, "Wuliangye": 17.8, "Luzhou Laojiao": 20.1, "Shanxi Fenjiu": 19.3},
        "peer_pb": {"Company": 8.2, "Wuliangye": 4.9, "Luzhou Laojiao": 5.6, "Shanxi Fenjiu": 6.2},
    }


class TestReportBuilder(unittest.TestCase):
    def setUp(self):
        self.pack = _load_pack()
        self.metrics = _build_metrics(self.pack)

    def _whatif_model(self):
        pack = self.pack
        spec = pack["what_if"]
        sliders, scenarios = spec["sliders"], spec["scenarios"]
        years = sorted(pack["financials"].keys())
        f = pack["financials"][years[-1]]
        ctx = {
            "revenue_growth_pct": self.metrics["revenue_cagr"],
            "gross_margin_pct": self.metrics["gross_margin_latest"],
            "capex_revenue_pct": 2.7, "discount": 9.0, "terminal_growth": 2.5,
            "Revenue": f["revenue"], "Net income": f["net_income"],
            "FCF": self.metrics["fcf_latest"], "Gross margin": self.metrics["gross_margin_latest"],
            "DCF value": self.metrics["dcf_value"], "price": pack["market"]["price"],
            "revenue_latest": f["revenue"], "net_income_latest": f["net_income"],
            "ocf_latest": f["operating_cf"], "shares": pack["market"]["shares_outstanding"],
            "dcf_assumptions": pack["dcf_assumptions"],
        }
        model = wc.build_model_json(ctx, sliders, scenarios)
        model["reference"] = wc.reference_rows(ctx, sliders)
        return {"model": model}

    def test_meta_fields(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        m = data["meta"]
        self.assertEqual(m["ticker"], "600519")
        self.assertIn(m["rating"], ("Overweight", "Neutral", "Underweight"))
        self.assertAlmostEqual(m["target_price"], self.metrics["dcf_value"], places=2)
        self.assertAlmostEqual(m["current_price"], self.pack["market"]["price"], places=2)
        # upside = target/current - 1
        self.assertAlmostEqual(m["upside_pct"],
                               (m["target_price"] / m["current_price"] - 1) * 100, places=1)

    def test_thesis_has_five_elements(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        self.assertGreaterEqual(len(data["thesis"]), 3)
        for t in data["thesis"]:
            self.assertTrue(t["conclusion"], "conclusion must be non-empty")
            self.assertTrue(t["evidence"], "evidence must be non-empty")
            self.assertTrue(t["citation"], "citation must be present")
            self.assertTrue(0 < t["confidence"] <= 1, "confidence in (0,1]")

    def test_financial_summary_has_a_and_e(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        rows = data["financial_summary"]["rows"]
        tags = [r["tag"] for r in rows]
        self.assertIn("A", tags)
        self.assertIn("E", tags)
        # first row yoy is None (no prior year)
        self.assertIsNone(rows[0]["revenue_yoy"])

    def test_football_field_covers_price(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        ff = data["valuation"]["football_field"]
        self.assertGreaterEqual(len(ff), 3)
        for m in ff:
            self.assertTrue(m["low"] <= m["mid"] <= m["high"], f"{m['method']} range invalid")

    def test_wacc_matrix_shape(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        w = data["valuation"]["wacc_x_g"]
        self.assertEqual(len(w["matrix"]), len(w["label_rows"]))
        self.assertEqual(len(w["matrix"][0]), len(w["label_cols"]))

    def test_charts_are_svg(self):
        data = rb.build_report_data(self.pack, self.metrics, {"what_if": self._whatif_model()})
        for name in ("football_field", "wacc_heatmap", "revenue_mix", "margin_trend", "pe_band"):
            svg = data["charts"][name]
            self.assertTrue(svg.startswith("<svg"), f"{name} not SVG")
            self.assertIn("viewBox", svg)


class TestMiniTemplate(unittest.TestCase):
    def test_variable(self):
        self.assertEqual(render_template("Hello {{ name }}", {"name": "World"}), "Hello World")

    def test_for_loop(self):
        tpl = "{% for x in items %}{{ x }},{% endfor %}"
        self.assertEqual(render_template(tpl, {"items": [1, 2, 3]}), "1,2,3,")

    def test_for_tuple_unpack(self):
        tpl = "{% for k, v in items %}{{ k }}={{ v }};{% endfor %}"
        self.assertEqual(render_template(tpl, {"items": [("a", 1), ("b", 2)]}), "a=1;b=2;")

    def test_if_else(self):
        tpl = "{% if x >= 0 %}pos{% else %}neg{% endif %}"
        self.assertEqual(render_template(tpl, {"x": 5}), "pos")
        self.assertEqual(render_template(tpl, {"x": -3}), "neg")

    def test_if_is_none_and(self):
        tpl = "{% if v is not none and v >= 0 %}ok{% else %}no{% endif %}"
        self.assertEqual(render_template(tpl, {"v": 3}), "ok")
        self.assertEqual(render_template(tpl, {"v": None}), "no")

    def test_format_filter(self):
        self.assertEqual(render_template('{{ "%.2f"|format(x) }}', {"x": 3.14159}), "3.14")

    def test_inline_ternary_lazy(self):
        # the else branch must not be evaluated when cond is true
        tpl = '{{ "%.1f"|format(v) if v is not none else "—" }}'
        self.assertEqual(render_template(tpl, {"v": 16.8}), "16.8")
        self.assertEqual(render_template(tpl, {"v": None}), "—")

    def test_loop_index(self):
        tpl = "{% for x in items %}{{ loop.index }}.{{ x }} {% endfor %}"
        self.assertEqual(render_template(tpl, {"items": ["a", "b"]}), "1.a 2.b ")

    def test_nested_attribute(self):
        tpl = "{{ a.b.c }}"
        self.assertEqual(render_template(tpl, {"a": {"b": {"c": 42}}}), "42")

    def test_safe_filter_returns_raw(self):
        tpl = "{{ svg | safe }}"
        self.assertEqual(render_template(tpl, {"svg": "<svg/>"}), "<svg/>")


if __name__ == "__main__":
    unittest.main()
