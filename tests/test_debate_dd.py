"""Tests for the debate (bull/bear) and due-diligence agents.

Stdlib unittest.
"""

import json
import os
import unittest

from harness.llm_client import MockLLMClient

DATA = os.path.join(os.path.dirname(__file__), "..", "data", "sample_600519.json")


def _fixtures():
    client = MockLLMClient()
    with open(DATA, encoding="utf-8") as fh:
        pack = json.load(fh)
    metrics = client.complete("quant_analyst", {"data_pack": pack})["metrics"]
    return client, pack, metrics


class TestDebate(unittest.TestCase):
    def test_bull_and_bear_share_same_metrics(self):
        client, pack, metrics = _fixtures()
        bull = client.complete("bull", {"data_pack": pack, "metrics": metrics})
        bear = client.complete("bear", {"data_pack": pack, "metrics": metrics})
        # both must cite the shared metrics (gross margin 92.08 for bull;
        # bear cites the DCF-implied upside or P/E)
        self.assertIn("92.08", bull["thesis"])
        bear_text = json.dumps(bear)
        self.assertTrue("92.08" in bear_text or "22.26" in bear_text
                        or "-23.9" in bear_text)
        self.assertTrue(bull["key_bets"])
        self.assertTrue(bear["key_risks"])

    def test_bear_attacks_bull_assumptions(self):
        client, pack, metrics = _fixtures()
        bull = client.complete("bull", {"data_pack": pack, "metrics": metrics})
        bear = client.complete("bear", {"data_pack": pack, "metrics": metrics})
        # bear's attacked_assumptions must reference bull's claims (pricing/direct)
        joined = " ".join(bear["attacked_assumptions"]).lower()
        self.assertTrue("pricing" in joined or "direct" in joined)


class TestDueDiligence(unittest.TestCase):
    def test_flags_inventory_outlier(self):
        client, pack, metrics = _fixtures()
        dd = client.complete("due_diligence", {
            "competitors": pack["competitors"], "metrics": metrics, "data_pack": pack})
        anomalies = dd["anomalies"]
        self.assertTrue(any(a["kpi"] == "inventory_days" and a["flag"] == "high"
                            for a in anomalies))

    def test_watchlist_is_actionable(self):
        client, pack, metrics = _fixtures()
        dd = client.complete("due_diligence", {
            "competitors": pack["competitors"], "metrics": metrics, "data_pack": pack})
        for w in dd["watchlist"]:
            self.assertTrue(w["trigger"])
            self.assertTrue(w["direction"].startswith(("bearish", "bullish")))
            self.assertTrue(w["source_type"])

    def test_anomalies_match_watchlist_count(self):
        client, pack, metrics = _fixtures()
        dd = client.complete("due_diligence", {
            "competitors": pack["competitors"], "metrics": metrics, "data_pack": pack})
        self.assertEqual(len(dd["anomalies"]), len(dd["watchlist"]))


if __name__ == "__main__":
    unittest.main()
