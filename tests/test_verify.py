from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from h2run.criteria import CriteriaError, read_criteria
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
    def verify(
        self, baseline, candidate, *, tolerance="0", metrics=None, outputs=None,
        input_names=(), runtime_names=(),
    ):
        with patch("h2run.verify.read_run_receipt", side_effect=[baseline, candidate]):
            return verify_runs(
                "baseline", "candidate", outputs=outputs or [],
                metrics=["accuracy"] if metrics is None else metrics,
                absolute_tolerance=Decimal(tolerance),
                input_names=input_names, runtime_names=runtime_names,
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

    def test_matching_metrics_do_not_pass_with_changed_inputs_or_runtime(self):
        baseline = _receipt("a", 0.8)
        candidate = _receipt("b", 0.8)
        for receipt, digest, version in ((baseline, "1" * 64, "3.11.8"), (candidate, "2" * 64, "3.11.9")):
            receipt["input_sha256"] = {"DATASET": digest}
            receipt["collection"].update(runtime={"python": version}, runtime_path="results.json")

        self.assertTrue(self.verify(baseline, candidate)["verified"])
        report = self.verify(baseline, candidate, input_names=["DATASET"], runtime_names=["python"])
        self.assertFalse(report["verified"])
        self.assertEqual([(check["kind"], check["status"]) for check in report["checks"]], [
            ("metric", "match"), ("input", "mismatch"), ("runtime", "mismatch"),
        ])
        self.assertEqual(report["checks"][1]["baseline"], "1" * 64)
        self.assertEqual(report["checks"][2]["candidate"], "3.11.9")

    def test_legacy_receipts_cannot_satisfy_requested_input_or_runtime_checks(self):
        report = self.verify(
            _receipt("a", 0.8), _receipt("b", 0.8),
            input_names=["DATASET"], runtime_names=["python"],
        )
        self.assertFalse(report["verified"])
        self.assertEqual([check["status"] for check in report["checks"]], ["match", "missing", "missing"])

    def test_invalid_criteria_files_cannot_silently_change_checks(self):
        invalid_documents = [
            ('{"schema_version":true,"metrics":{"accuracy":"0"}}', "schema_version 1"),
            ('{"schema_version":1,"metrics":{"accuracy":"0","accuracy":"2"}}', "duplicate JSON keys"),
            ('{"schema_version":1,"metric":{"accuracy":"0"}}', "Unknown criteria fields"),
            ('{"schema_version":1,"runtime":["python"]}', "at least one output or metric"),
            ('{"schema_version":1,"metrics":{"accuracy":"NaN"}}', "finite nonnegative decimal"),
            ('{"schema_version":1,"metrics":{"accuracy":"-0.01"}}', "finite nonnegative decimal"),
            ('{"schema_version":1,"metrics":{"accuracy":0.01}}', "decimal strings"),
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "verification.json"
            for document, message in invalid_documents:
                with self.subTest(document=document):
                    path.write_text(document)
                    with self.assertRaisesRegex(CriteriaError, message):
                        read_criteria(path)
