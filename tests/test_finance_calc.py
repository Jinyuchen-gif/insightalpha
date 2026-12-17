"""Tests for the deterministic calculators — the numbers customers see.

Stdlib unittest (also runnable under pytest).
"""

import unittest

from harness.deterministic import finance_calc as fc


class TestFinanceCalc(unittest.TestCase):
    def test_cagr_basic(self):
        self.assertAlmostEqual(fc.cagr(100.0, 121.0, 2), 10.0, places=2)

    def test_cagr_rejects_nonpositive(self):
        with self.assertRaises(ValueError):
            fc.cagr(0.0, 100.0, 2)
        with self.assertRaises(ValueError):
            fc.cagr(100.0, 120.0, 0)

    def test_margin(self):
        self.assertEqual(fc.margin(25.0, 100.0), 25.0)
        with self.assertRaises(ValueError):
            fc.margin(1.0, 0.0)

    def test_dupont_factors_reproduce_roe(self):
        d = fc.dupont_roe(net_income=86228, revenue=174144,
                          avg_assets=298000, avg_equity=234000)
        # exact identity: ROE must equal net_income / avg_equity
        self.assertAlmostEqual(d["roe_pct"], fc._r2(86228 / 234000 * 100.0), places=2)
        # product of displayed (rounded) factors reproduces ROE within rounding drift
        product = (d["net_margin_pct"] / 100.0) * d["asset_turnover"] * d["equity_multiplier"]
        self.assertAlmostEqual(product * 100.0, d["roe_pct"], delta=0.5)

    def test_free_cash_flow(self):
        self.assertEqual(fc.free_cash_flow(78000, 4700), 73300.0)

    def test_multiples(self):
        # price 1528, NI 86228mn, equity 234000mn, revenue 174144mn, shares 1256.2mn
        self.assertAlmostEqual(fc.pe_ratio(1528.0, 86228, 1256.2), 22.26, delta=0.01)
        self.assertAlmostEqual(fc.pb_ratio(1528.0, 234000, 1256.2), 8.20, delta=0.01)
        self.assertAlmostEqual(fc.ps_ratio(1528.0, 174144, 1256.2), 11.02, delta=0.01)

    def test_multiples_reject_negative_earnings(self):
        with self.assertRaises(ValueError):
            fc.pe_ratio(100.0, -5.0, 10.0)

    def test_dcf_lite_monotonic_in_growth(self):
        low = fc.dcf_lite(73300, 5.0, 5, 2.5, 9.0, 1256.2)
        high = fc.dcf_lite(73300, 8.0, 5, 2.5, 9.0, 1256.2)
        self.assertGreater(high, low)
        self.assertGreater(low, 0)

    def test_dcf_lite_rejects_terminal_growth_above_discount(self):
        with self.assertRaises(ValueError):
            fc.dcf_lite(73300, 8.0, 5, 10.0, 9.0, 1256.2)

    def test_rounding_is_half_up(self):
        # 2.675 must round to 2.68 (half-up), not 2.67 (banker's/float artifact)
        self.assertEqual(fc._r2(2.675), 2.68)


if __name__ == "__main__":
    unittest.main()
