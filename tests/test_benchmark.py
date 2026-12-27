import json
import unittest
from unittest.mock import patch

from h2run.benchmark import benchmark_cases, evaluate
from h2run.model import ModelError


class InvestigatorBenchmarkTests(unittest.TestCase):
    def test_extended_suite_has_distinct_comparisons_and_previews_only_eligible_cases(self):
        cases = benchmark_cases("extended")
        names = {case.name for case in cases}
        self.assertEqual(len(names), 55)
        self.assertFalse(names.intersection(case.name for case in benchmark_cases()))
        self.assertEqual(len({json.dumps(c.comparison, sort_keys=True) for c in cases}), 55)
        with patch("h2run.benchmark.ask_openai") as invoke:
            preview = evaluate(suite="extended", model="fixture-model")
        invoke.assert_not_called()
        self.assertEqual(preview["dataset"], "synthetic-investigator-extended-v1")
        self.assertEqual(preview["rules"]["total"], 55)
        requests = preview["preview"]["requests"]
        self.assertEqual({item["case"] for item in requests}, {c.name for c in cases if c.expected})
        expected = {case.name: case.expected for case in cases}
        for item in requests:
            data = json.loads(item["payload"]["input"])
            self.assertIn(expected[item["case"]], data["candidates"])
            self.assertEqual(set(data), {"finding", "candidates", "evidence"})
            self.assertNotIn(item["case"], item["payload"]["input"])

    def test_baseline_and_preview_run_offline_and_keep_labels_out_of_requests(self):
        with patch("h2run.benchmark.ask_openai") as invoke:
            baseline = evaluate()
            preview = evaluate(model="fixture-model")
        invoke.assert_not_called()
        self.assertEqual(baseline["dataset"], "synthetic-investigator-v1")
        self.assertEqual(baseline["rules"], preview["rules"])
        self.assertEqual(baseline["rules"]["total"], 7)
        self.assertEqual(baseline["rules"]["correct"], 7)
        self.assertEqual(baseline["rules"]["multiple_candidate_cases"]["total"], 4)
        self.assertEqual(len(preview["preview"]["requests"]), 6)
        requests = {item["case"]: item["payload"] for item in preview["preview"]["requests"]}
        self.assertNotIn("unchanged_outcome", requests)
        for case in ("metric_drift_with_same_configuration", "artifact_only_change"):
            self.assertEqual(set(json.loads(requests[case]["input"])["candidates"]), {
                "repeat_after_run", "inspect_collected_results",
            })
        for payload in requests.values():
            self.assertEqual(set(json.loads(payload["input"])), {"finding", "candidates", "evidence"})

    def test_hosted_evaluation_scores_valid_alternative_checks(self):
        def rank(payload):
            request = json.loads(payload["input"])
            candidates = request["candidates"]
            evidence = request["evidence"]
            kind = next(iter(candidates))
            if "inspect_collected_results" in candidates and all(
                item["field"] == "/collection/artifacts" for item in evidence
            ):
                kind = "inspect_collected_results"
            return {
                "recommendation": kind,
                "rationale": "Use the recorded evidence to choose the first check.",
                "evidence_pointers": [item["pointer"] for item in evidence],
            }

        with patch("h2run.benchmark.ask_openai", side_effect=rank) as invoke:
            report = evaluate(model="fixture-model", send=True)
        hosted = report["openai"]
        self.assertEqual(hosted["requests_attempted"], invoke.call_count)
        self.assertEqual(invoke.call_count, 6)
        self.assertEqual(hosted["correct"], 7)
        self.assertEqual(hosted["errors"], 0)
        self.assertEqual(hosted["multiple_candidate_cases"], {"correct": 4, "total": 4})

    def test_failed_model_calls_are_scored_separately_from_abstention(self):
        with patch("h2run.benchmark.ask_openai", side_effect=ModelError("Unavailable")):
            report = evaluate(model="fixture-model", send=True)
        hosted = report["openai"]
        self.assertEqual(hosted["requests_attempted"], 6)
        self.assertEqual(hosted["errors"], 6)
        self.assertEqual(hosted["correct"], 1)
        unchanged = hosted["cases"][-1]
        self.assertEqual(unchanged["case"], "unchanged_outcome")
        self.assertTrue(unchanged["correct"])
        self.assertIsNone(unchanged["error"])
