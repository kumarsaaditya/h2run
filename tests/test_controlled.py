import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from h2run.bundle import BundleError
from h2run.controlled import ReplayPlan, apply_replay_plan
from h2run.diff import compare_receipts
from h2run.explain import plan_investigation


class ControlledReplayTests(unittest.TestCase):
    def receipt(self, run_id, collection_id, parameters, exit_code):
        return {
            "run_id": run_id,
            "git_commit": "a" * 40,
            "source_sha256": "b" * 64,
            "job_script_sha256": "c" * 64,
            "job_script": "job.slurm",
            "parameters": parameters,
            "submission": {"state": "submitted"},
            "collection": {
                "collection_id": collection_id, "collected_at": "2026-12-12T10:30:00+00:00",
                "state": "COMPLETED", "exit_code": exit_code, "artifacts": [],
            },
        }

    def test_legacy_plan_restores_absence_without_touching_other_parameters(self):
        before = self.receipt("1" * 32, "a" * 32, {"FIXED": ""}, "0:0")
        after = self.receipt("2" * 32, "b" * 32, {"FIXED": "", "EXTRA": "true"}, "1:0")
        comparison = compare_receipts(before, after)
        for side in ("before", "after"):
            del comparison[side]["configuration_sha256"]
        plan = plan_investigation(comparison)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "experiment.json"
            path.write_text(json.dumps(plan))
            with patch("h2run.controlled.read_run_receipt", return_value=before):
                parameters, change = apply_replay_plan(ReplayPlan(path, before="before.h2run"), after)
            self.assertEqual(parameters, {"FIXED": ""})
            self.assertEqual(change, {
                "name": "EXTRA", "before": "true", "after": None, "reference_run_id": before["run_id"],
            })

    def test_changed_configuration_or_uncited_parameters_are_rejected(self):
        before = self.receipt("1" * 32, "a" * 32, {"SEED": "42"}, "0:0")
        after = self.receipt("2" * 32, "b" * 32, {"SEED": "43"}, "1:0")
        plan = plan_investigation(compare_receipts(before, after))
        changed_before = {**before, "parameters": {"SEED": "42", "LATE": "value"}}
        changed_after = {**after, "parameters": {"SEED": "43", "LATE": "value"}}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "experiment.json"
            path.write_text(json.dumps(plan))
            with (
                patch("h2run.controlled.read_run_receipt", return_value=changed_before),
                self.assertRaisesRegex(BundleError, "receipts changed"),
            ):
                apply_replay_plan(ReplayPlan(path, before="before.h2run"), changed_after)

            plan["evidence"] = [item for item in plan["evidence"] if not item["field"].startswith("/parameters/")]
            path.write_text(json.dumps(plan))
            with (
                patch("h2run.controlled.read_run_receipt", return_value=before),
                self.assertRaisesRegex(BundleError, "does not cite"),
            ):
                apply_replay_plan(ReplayPlan(path, before="before.h2run"), after)
