from decimal import Decimal
import unittest
from unittest.mock import patch

from h2run.verify import verify_runs


def _receipt(identifier, accuracy, *, state="COMPLETED", exit_code="0:0"):
    return {
        "run_id": identifier * 32,
        "collection": {
            "collection_id": identifier * 32,
            "collected_at": "2026-01-01T00:00:00+00:00",
            "state": state,
            "exit_code": exit_code,
            "artifacts": [{
                "path": "results.json", "sha256": "a" * 64, "size_bytes": 32,
            }],
            "metrics": {"accuracy": accuracy},
            "metrics_path": "results.json",
        },
    }


class VerificationTests(unittest.TestCase):
    def verify(self, baseline, candidate, *, tolerance="0", metrics=None, outputs=None):
        with patch("h2run.verify.read_run_receipt", side_effect=[baseline, candidate]):
            return verify_runs(
                "baseline", "candidate", outputs=outputs or [],
                metrics=["accuracy"] if metrics is None else metrics,
                absolute_tolerance=Decimal(tolerance),
            )

    def test_metric_difference_at_tolerance_boundary(self):
        baseline = _receipt("a", 0.8)
        candidate = _receipt("b", 0.9)
        self.assertTrue(self.verify(baseline, candidate, tolerance="0.1")["verified"])
        self.assertFalse(self.verify(baseline, candidate, tolerance="0.09999999999999999999")["verified"])
        baseline["collection"]["metrics"]["accuracy"] = 2 ** 64
        candidate["collection"]["metrics"]["accuracy"] = 2 ** 64 + 1
        self.assertFalse(self.verify(baseline, candidate)["verified"])

    def test_missing_evidence_never_matches(self):
        baseline = _receipt("a", 0.8)
        candidate = {"run_id": "b" * 32, "collection": None}
        report = self.verify(baseline, candidate, outputs=["uncollected.txt"])
        self.assertFalse(report["verified"])
        self.assertIn("The candidate run has no output collection.", report["issues"])
        self.assertEqual([check["status"] for check in report["checks"]], ["missing", "missing"])
        self.assertIsNone(report["checks"][0]["baseline"])
        self.assertIsNone(report["checks"][1]["candidate"])

    def test_matching_evidence_requires_successful_distinct_runs(self):
        baseline = _receipt("a", 0.8)
        for candidate in (
            _receipt("a", 0.8),
            _receipt("b", 0.8, state="FAILED"),
            _receipt("b", 0.8, exit_code="0:9"),
        ):
            with self.subTest(candidate=candidate):
                report = self.verify(baseline, candidate)
                self.assertFalse(report["verified"])
                self.assertEqual(report["checks"][0]["status"], "match")
                self.assertEqual(len(report["issues"]), 1)
