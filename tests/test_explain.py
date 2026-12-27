import unittest

from h2run.explain import plan_investigation


class InvestigationTests(unittest.TestCase):
    def report(self, *changes, before="a" * 32, after="b" * 32):
        return {
            "schema_version": 1,
            "before": {"run_id": "c" * 32, "collection_id": before},
            "after": {"run_id": "d" * 32, "collection_id": after},
            "changes": [
                {"path": path, "before": old, "after": new} for path, old, new in changes
            ],
        }

    def test_investigation_references_source_and_outcome_evidence(self):
        report = self.report(
            ("/source/job_script_sha256", "old", "new"),
            ("/collection/exit_code", "0:0", "1:0"),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "inspect_source_changes")
        self.assertEqual(plan["comparison"], report)
        self.assertEqual(
            plan["evidence"],
            [
                {"pointer": "/comparison/changes/0", "field": "/source/job_script_sha256"},
                {"pointer": "/comparison/changes/1", "field": "/collection/exit_code"},
            ],
        )

    def test_only_changed_artifacts_prompt_inspection_before_a_rerun(self):
        report = self.report(
            ("/collection/artifacts/results~1data.bin", {"sha256": "a"}, {"sha256": "b"}),
            ("/collection/artifacts/run.log", {"size_bytes": 4}, {"size_bytes": 8}),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "inspect_collected_results")
        self.assertEqual([item["field"] for item in plan["evidence"]], [
            "/collection/artifacts/results~1data.bin", "/collection/artifacts/run.log",
        ])

    def test_changed_metric_still_prompts_repeat_when_result_file_changes(self):
        report = self.report(
            ("/collection/metrics/score", 0.95, 0.72),
            ("/collection/artifacts/results.json", {"sha256": "a"}, {"sha256": "b"}),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "repeat_after_run")
        self.assertEqual(plan["recommendation"]["run_id"], report["after"]["run_id"])
        self.assertEqual(plan["evidence"][0]["pointer"], "/comparison/changes/0")

    def test_investigation_isolates_a_recorded_parameter_change(self):
        report = self.report(
            ("/parameters/SEED", "42", "43"),
            ("/collection/exit_code", "0:0", "1:0"),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "inspect_parameter_changes")
        self.assertEqual(plan["recommendation"]["run_id"], report["after"]["run_id"])
        self.assertEqual(
            {item["pointer"] for item in plan["evidence"]},
            {"/comparison/changes/0", "/comparison/changes/1"},
        )

    def test_failed_job_prompts_inspection_but_a_recovery_does_not_report_failure(self):
        for before, after, expected in (
            ("COMPLETED", "TIMEOUT", "inspect_collected_results"),
            ("TIMEOUT", "COMPLETED", "repeat_after_run"),
        ):
            report = self.report(("/collection/state", before, after))
            self.assertEqual(plan_investigation(report)["recommendation"]["kind"], expected)

    def test_mismatched_measurements_take_precedence_over_their_file_checksum(self):
        report = self.report(
            ("/collection/metrics/score", 1, None),
            ("/collection/metrics/accuracy", None, 1),
            ("/collection/artifacts/results.json", {"sha256": "a"}, {"sha256": "b"}),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "collect_comparable_results")
        self.assertEqual(plan["evidence"][0]["field"], "/collection/metrics/score")

    def test_changed_input_takes_precedence_over_parameter_replay(self):
        report = self.report(
            ("/parameters/SEED", "42", "43"),
            ("/inputs/TRAINING", "a" * 64, "b" * 64),
            ("/collection/metrics/accuracy", 1.0, 0.75),
        )
        plan = plan_investigation(report)
        self.assertEqual(plan["recommendation"]["kind"], "inspect_input_changes")
        self.assertEqual(plan["evidence"][1]["field"], "/inputs/TRAINING")

    def test_investigation_treats_unrecorded_values_as_evidence_gaps(self):
        cases = [
            (self.report(before=None), "collect_missing_results", "/comparison/before/collection_id"),
            (
                self.report(("/collection/artifacts/results.json", None, {"sha256": "b"})),
                "collect_comparable_results", "/comparison/changes/0",
            ),
            (
                self.report(("/collection/exit_code", None, "1:0")),
                "collect_comparable_results", "/comparison/changes/0",
            ),
        ]
        for report, kind, pointer in cases:
            with self.subTest(pointer=pointer, kind=kind):
                plan = plan_investigation(report)
                self.assertEqual(plan["recommendation"]["kind"], kind)
                self.assertEqual(plan["evidence"][0]["pointer"], pointer)

    def test_source_changes_alone_leave_the_follow_up_unspecified(self):
        report = self.report(("/source/git_commit", "old", "new"))
        plan = plan_investigation(report)
        self.assertIsNone(plan["recommendation"])
        self.assertIn("comparable recorded outcomes show no changes", plan["finding"])
