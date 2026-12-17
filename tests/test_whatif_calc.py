"""Tests for the what-if (假设分支) deterministic calculators."""

import unittest

from harness.deterministic import whatif_calc as wc
from harness.deterministic import finance_calc as fc


# Minimal baseline context mirroring the sample data pack's latest year.
def _context():
    return {
        "revenue_growth_pct": 16.84,
        "gross_margin_pct": 92.08,
        "capex_revenue_pct": 2.7,
        "discount": 9.0,
        "terminal_growth": 2.5,
        "Revenue": 174144.0,
        "Net income": 86228.0,
        "FCF": 73300.0,
        "Gross margin": 92.08,
        "DCF value": 1162.52,
        "revenue_latest": 174144.0,
        "net_income_latest": 86228.0,
        "ocf_latest": 78000.0,
        "shares": 1256.2,
        "dcf_assumptions": {"growth_stage1": 8.0, "years_stage1": 5,
                            "growth_terminal": 2.5, "discount": 9.0},
    }


class TestWhatIfKnobs(unittest.TestCase):
    def test_revenue_growth_elasticity(self):
        # elasticity 1.0: knob +48.5% -> revenue +48.5%
        ctx = _context()
        rows = wc.apply_knob("revenue_growth_pct", 25.0, ctx)
        rev = next(r for r in rows if r["node"] == "Revenue")
        self.assertAlmostEqual(rev["delta_pct"], 48.46, delta=0.1)
        self.assertEqual(rev["flag"], wc.FLAG_BULLISH)

    def test_gross_margin_identity(self):
        ctx = _context()
        rows = wc.apply_knob("gross_margin_pct", 96.0, ctx)
        gm = next(r for r in rows if r["node"] == "Gross margin")
        self.assertAlmostEqual(gm["branch"], 96.0, delta=0.01)
        self.assertEqual(gm["confidence"], 0.95)

    def test_capex_reduces_fcf_and_is_red(self):
        ctx = _context()
        rows = wc.apply_knob("capex_revenue_pct", 10.0, ctx)
        fcf = next(r for r in rows if r["node"] == "FCF")
        # capex = 174144 * 10% = 17414.4; FCF = 78000 - 17414.4
        self.assertAlmostEqual(fcf["branch"], 60585.6, delta=0.1)
        self.assertEqual(fcf["flag"], wc.FLAG_BEARISH)

    def test_discount_lowers_dcf_and_is_red(self):
        ctx = _context()
        rows = wc.apply_knob("discount", 12.0, ctx)
        dcf = next(r for r in rows if r["node"] == "DCF value")
        self.assertLess(dcf["branch"], dcf["baseline"])
        self.assertEqual(dcf["flag"], wc.FLAG_BEARISH)

    def test_terminal_growth_raises_dcf_and_is_green(self):
        ctx = _context()
        rows = wc.apply_knob("terminal_growth", 4.0, ctx)
        dcf = next(r for r in rows if r["node"] == "DCF value")
        self.assertGreater(dcf["branch"], dcf["baseline"])
        self.assertEqual(dcf["flag"], wc.FLAG_BULLISH)


class TestWhatIfModelExport(unittest.TestCase):
    def test_model_json_roundtrip(self):
        ctx = _context()
        sliders = [
            {"knob": "revenue_growth_pct", "label": "营收增速", "unit": "%",
             "low": 5.0, "high": 25.0, "step": 0.5, "baseline": 16.84},
        ]
        scenarios = [{"name": "竞品降价", "description": "x",
                      "knobs": {"gross_margin_pct": 88.0}}]
        model = wc.build_model_json(ctx, sliders, scenarios)
        self.assertIn("fingerprint", model["meta"])
        self.assertEqual(model["nodes"][0]["node"], "Revenue")
        self.assertTrue(model["scenarios"])
        # knobs carry range/step/baseline for the HTML sliders
        self.assertEqual(model["knobs"][0]["low"], 5.0)

    def test_reference_rows_cover_slider_endpoints(self):
        ctx = _context()
        sliders = [
            {"knob": "revenue_growth_pct", "label": "营收增速", "unit": "%",
             "low": 5.0, "high": 25.0, "step": 0.5, "baseline": 16.84},
        ]
        ref = wc.reference_rows(ctx, sliders)
        self.assertIn("revenue_growth_pct", ref)
        # reference samples low / baseline / high
        self.assertIn("5.0", ref["revenue_growth_pct"])
        self.assertIn("25.0", ref["revenue_growth_pct"])

    def test_fingerprint_is_stable(self):
        self.assertEqual(wc.fingerprint(), wc.fingerprint())
        self.assertEqual(len(wc.fingerprint()), 16)


class TestConsistency(unittest.TestCase):
    def test_dcf_formula_matches_finance_calc(self):
        ctx = _context()
        # discount knob at 12% should equal finance_calc.dcf_lite at discount 12
        expected = fc.dcf_lite(ctx["FCF"], 8.0, 5, 2.5, 12.0, ctx["shares"])
        rows = wc.apply_knob("discount", 12.0, ctx)
        dcf = next(r for r in rows if r["node"] == "DCF value")
        self.assertAlmostEqual(dcf["branch"], expected, delta=0.01)


if __name__ == "__main__":
    unittest.main()
