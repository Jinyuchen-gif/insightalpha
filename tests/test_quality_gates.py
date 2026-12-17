"""Tests for the deterministic quality gates.

Stdlib unittest (also runnable under pytest).
"""

import json
import os
import unittest

from harness.llm_client import MockLLMClient
from harness.quality_gates import DISCLAIMER, run_gates

DATA = os.path.join(os.path.dirname(__file__), "..", "data", "sample_600519.json")


def _good_report():
    """Build a report through the mock team so the fixture mirrors production."""
    client = MockLLMClient()
    with open(DATA, encoding="utf-8") as fh:
        pack = json.load(fh)
    metrics = client.complete("quant_analyst", {"data_pack": pack})["metrics"]
    draft = client.complete("writer", {
        "data_pack": pack, "metrics": metrics, "revision_count": 1})["draft"]
    return draft, metrics


class TestQualityGates(unittest.TestCase):
    def test_good_report_passes_all_gates(self):
        draft, metrics = _good_report()
        self.assertEqual(run_gates(draft, metrics), [])

    def test_gate_catches_tampered_number(self):
        draft, metrics = _good_report()
        # tamper only the Key Metrics table row for P/E
        tampered = draft.replace(f"| P/E | {metrics['pe']:.2f} |",
                                 f"| P/E | 99.99 |", 1)
        failures = run_gates(tampered, metrics)
        self.assertTrue(any("key_metrics" in f and "P/E" in f for f in failures))

    def test_gate_catches_missing_disclaimer(self):
        draft, metrics = _good_report()
        failures = run_gates(draft.replace(DISCLAIMER, ""), metrics)
        self.assertTrue(any("disclaimer" in f for f in failures))

    def test_gate_catches_missing_section(self):
        draft, metrics = _good_report()
        failures = run_gates(draft.replace("## 7. Risks", "## 7. Riskz"), metrics)
        self.assertTrue(any("missing section" in f for f in failures))

    def test_gate_catches_placeholder(self):
        draft, metrics = _good_report()
        failures = run_gates(draft + "\nTODO: fill in peer comparison\n", metrics)
        self.assertTrue(any("placeholders" in f for f in failures))

    def test_gate_catches_unverifiable_metric(self):
        draft, metrics = _good_report()
        del metrics["pe"]
        failures = run_gates(draft, metrics)
        self.assertTrue(any("unavailable" in f for f in failures))


if __name__ == "__main__":
    unittest.main()
