from decimal import Decimal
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
        def rank(payload, *, usage):
            usage.update(input_tokens=120, cached_tokens=20, output_tokens=10, cache_write_tokens=0)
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

        with (
            patch("h2run.benchmark.ask_openai", side_effect=rank) as invoke,
            patch("h2run.benchmark.perf_counter", side_effect=range(12)),
        ):
            report = evaluate(model="fixture-model", send=True, prices=list(map(Decimal, ["8", "0.4", "40"])))
        hosted = report["openai"]
        self.assertEqual(hosted["requests_attempted"], invoke.call_count)
        self.assertEqual(invoke.call_count, 6)
        self.assertEqual(hosted["correct"], 7)
        self.assertEqual(hosted["errors"], 0)
        self.assertEqual(hosted["multiple_candidate_cases"], {"correct": 4, "total": 4})
        self.assertEqual(hosted["median_request_ms"], 1000)
        self.assertEqual(hosted["requests_with_usage"], 6)
        self.assertEqual(hosted["usage"]["input_tokens"], 720)
        self.assertEqual(Decimal(hosted["estimated_cost_usd"]), Decimal("0.007248"))
        self.assertNotIn("elapsed_ms", hosted["cases"][-1])

    def test_choices_only_limits_preview_and_both_scores_to_competing_checks(self):
        preview = evaluate(model="fixture-model", suite="extended", choices_only=True)
        self.assertEqual(preview["rules"]["total"], 40)
        self.assertEqual(len(preview["preview"]["requests"]), 40)
        with patch("h2run.benchmark.ask_openai", side_effect=ModelError("Unavailable")) as invoke:
            report = evaluate(model="fixture-model", send=True, choices_only=True)
        self.assertEqual(invoke.call_count, 4)
        self.assertEqual(report["rules"]["total"], report["openai"]["total"])
        self.assertEqual(report["openai"]["errors"], 4)
        self.assertIsNone(report["openai"]["estimated_cost_usd"])

    def test_incomplete_usage_and_cache_writes_never_produce_a_partial_bill(self):
        for writes in (0, 10):
            def rank(payload, *, usage):
                if writes or rank.count:
                    usage.update(input_tokens=80, cached_tokens=10, output_tokens=4, cache_write_tokens=writes)
                rank.count += 1
                raise ModelError("Invalid recommendation")

            rank.count = 0
            with patch("h2run.benchmark.ask_openai", side_effect=rank):
                report = evaluate(model="fixture-model", send=True, prices=[Decimal(5)] * 3)
            self.assertEqual(report["openai"]["requests_with_usage"], 6 if writes else 5)
            self.assertIsNone(report["openai"]["estimated_cost_usd"])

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
