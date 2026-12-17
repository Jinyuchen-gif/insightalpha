"""Tests for the management-credibility calculators (trust_calc).

Stdlib unittest.
"""

import json
import os
import unittest

from harness.deterministic import trust_calc as tc
from harness.llm_client import MockLLMClient

DATA = os.path.join(os.path.dirname(__file__), "..", "data", "sample_600519.json")


def _track_payload():
    with open(DATA, encoding="utf-8") as fh:
        pack = json.load(fh)
    return pack["management_track_record"], pack["earnings_calls"]


class TestDeviation(unittest.TestCase):
    def test_miss_is_negative(self):
        self.assertLess(tc.deviation_pct(15.0, 11.9), 0)

    def test_beat_is_positive(self):
        self.assertGreater(tc.deviation_pct(15.0, 18.0), 0)

    def test_rejects_nonpositive_guidance(self):
        with self.assertRaises(ValueError):
            tc.deviation_pct(0.0, 10.0)


class TestCredibility(unittest.TestCase):
    def test_credibility_between_0_and_100(self):
        track, _ = _track_payload()
        s = tc.credibility_score(track["promises"])
        self.assertTrue(0 <= s["credibility_score"] <= 100)
        self.assertTrue(0 <= s["conservatism_score"] <= 100)

    def test_over_promising_lowers_credibility(self):
        track, _ = _track_payload()
        base = tc.credibility_score(track["promises"])["credibility_score"]
        # make all promises aggressive misses
        worse = [dict(p, actual_pct=p["guidance_pct"] * 0.5) for p in track["promises"]]
        worse_score = tc.credibility_score(worse)["credibility_score"]
        self.assertLess(worse_score, base)

    def test_conservative_delivery_raises_conservatism(self):
        track, _ = _track_payload()
        base = tc.credibility_score(track["promises"])["conservatism_score"]
        # under-promise / over-deliver
        conservative = [dict(p, actual_pct=p["guidance_pct"] * 1.3)
                        for p in track["promises"]]
        cons_score = tc.credibility_score(conservative)["conservatism_score"]
        self.assertGreater(cons_score, base)


class TestToneShift(unittest.TestCase):
    def test_detects_bullish_to_evasive(self):
        _, calls = _track_payload()
        radar = tc.tone_shift_scan(calls["transcripts"])
        tones = [s["to_tone"] for s in radar["shifts"]]
        self.assertIn("evasive", tones)
        self.assertTrue(radar["evasion_flags"])

    def test_no_shift_when_tone_constant(self):
        constant = [
            {"topic": "X", "tone": "bullish", "period": "A", "actual_growth_pct": 10},
            {"topic": "X", "tone": "bullish", "period": "B", "actual_growth_pct": 12},
        ]
        radar = tc.tone_shift_scan(constant)
        self.assertEqual(radar["shifts"], [])


class TestManagementTrackerAgent(unittest.TestCase):
    def test_produces_scorecard_and_radar(self):
        client = MockLLMClient()
        track, calls = _track_payload()
        out = client.complete("management_tracker", {
            "track_record": track, "earnings_calls": calls})
        self.assertIn("credibility_score", out["scorecard"])
        self.assertIn("shifts", out["avoidance_radar"])
        self.assertIn("warning", out)


if __name__ == "__main__":
    unittest.main()
