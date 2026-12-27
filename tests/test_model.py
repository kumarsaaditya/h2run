import contextlib
from io import BytesIO, StringIO
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from h2run.cli import main
from h2run.explain import plan_investigation
from h2run.model import ModelError, ask_openai, model_request, validate_recommendation


class HostedInvestigationTests(unittest.TestCase):
    def setUp(self):
        self.comparison = {
            "schema_version": 1,
            "before": {"run_id": "private-before-run", "collection_id": "collection-a"},
            "after": {"run_id": "private-after-run", "collection_id": "collection-b"},
            "changes": [
                {"path": "/source/git_commit", "before": "private-digest-a", "after": "private-digest-b"},
                {
                    "path": "/collection/artifacts/private-results.json",
                    "before": {"sha256": "private-output-a", "size_bytes": 4},
                    "after": {"sha256": "private-output-b", "size_bytes": 8},
                },
                {"path": "/parameters/private-key", "before": "private-value-a", "after": "private-value-b"},
                {"path": "/collection/metrics/private-score", "before": 0.12345, "after": 0.23456},
                {"path": "/inputs/private-dataset", "before": "private-input-a", "after": "private-input-b"},
            ],
        }
        self.plan = plan_investigation(self.comparison)
        self.proposal = {
            "recommendation": "repeat_after_run",
            "rationale": "Check whether the changed output is reproducible.",
            "evidence_pointers": ["/comparison/changes/1"],
        }

    def response(self, proposal):
        return BytesIO(json.dumps({
            "status": "completed",
            "output": [
                {"type": "reasoning"},
                {"type": "message", "content": [{"type": "output_text", "text": json.dumps(proposal)}]},
            ],
        }).encode())

    def test_cli_preview_is_offline_and_redacts_receipt_identifiers(self):
        stdout = StringIO()
        with (
            patch("h2run.cli.compare_runs", return_value=self.comparison),
            patch("h2run.model.urlopen") as request,
            contextlib.redirect_stdout(stdout),
        ):
            self.assertEqual(main(["explain", "before", "after", "--model", "test-model"]), 0)
        request.assert_not_called()
        preview = json.loads(stdout.getvalue())
        self.assertEqual(preview, model_request(self.plan, "test-model"))
        self.assertFalse(preview["store"])
        self.assertNotIn("private-", json.dumps(preview))
        evidence = {item["pointer"]: item for item in json.loads(preview["input"])["evidence"]}
        self.assertEqual(evidence["/comparison/changes/1"], {
            "pointer": "/comparison/changes/1", "field": "/collection/artifacts",
            "before": 4, "after": 8, "sha256_changed": True,
        })
        self.assertEqual(evidence["/comparison/changes/2"], {
            "pointer": "/comparison/changes/2", "field": "/parameters",
            "before_present": True, "after_present": True,
        })
        self.assertEqual(evidence["/comparison/changes/3"], {
            "pointer": "/comparison/changes/3", "field": "/collection/metrics",
            "before_present": True, "after_present": True, "direction": "increased",
        })
        self.assertEqual(evidence["/comparison/changes/4"], {
            "pointer": "/comparison/changes/4", "field": "/inputs",
            "before_present": True, "after_present": True,
        })
        self.assertNotIn("0.12345", preview["input"])
        self.assertNotIn("0.23456", preview["input"])

    def test_runtime_recommendations_redact_versions_and_require_outcome_evidence(self):
        comparison = {
            **self.comparison,
            "changes": [
                {"path": "/collection/runtime/private-library", "before": "private-v1", "after": "private-v2"},
                {"path": "/collection/metrics/accuracy", "before": 1.0, "after": 0.75},
            ],
        }
        plan = plan_investigation(comparison)
        payload = model_request(plan, "test-model")
        self.assertNotIn("private-", json.dumps(payload))
        self.assertIn({"pointer": "/comparison/changes/0", "field": "/collection/runtime",
                       "before_present": True, "after_present": True}, json.loads(payload["input"])["evidence"])
        proposal = {
            "recommendation": "inspect_runtime_changes",
            "rationale": "Recheck the measured outcome under the earlier version.",
            "evidence_pointers": ["/comparison/changes/0"],
        }
        with self.assertRaisesRegex(ModelError, "does not support"):
            validate_recommendation(plan, "test-model", proposal)
        proposal["evidence_pointers"].append("/comparison/changes/1")
        validated = validate_recommendation(plan, "test-model", proposal)
        self.assertEqual(validated["recommendation"]["kind"], "inspect_runtime_changes")

    def test_cli_sends_once_and_saves_the_validated_recommendation(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "experiment.json"
            with (
                patch("h2run.cli.compare_runs", return_value=self.comparison),
                patch("h2run.model.urlopen", return_value=self.response(self.proposal)) as request,
                patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"}),
                contextlib.redirect_stdout(StringIO()),
            ):
                result = main([
                    "explain", "before", "after", "--model", "test-model", "--send", "--out", str(output),
                ])
            self.assertEqual(result, 0)
            plan = json.loads(output.read_text())
        request.assert_called_once()
        outbound = request.call_args.args[0]
        self.assertEqual(outbound.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(outbound.get_header("Authorization"), "Bearer test-only")
        self.assertEqual(json.loads(outbound.data), model_request(self.plan, "test-model"))
        self.assertEqual(plan["method"], "openai")
        self.assertEqual(plan["recommendation"]["kind"], "repeat_after_run")
        self.assertEqual(plan["evidence"], [
            {"pointer": "/comparison/changes/1", "field": "/collection/artifacts/private-results.json"},
        ])

    def test_ineligible_uncited_or_unsupported_model_choices_are_rejected(self):
        cases = [
            ({"recommendation": "run_shell"}, "ineligible"),
            ({"evidence_pointers": ["/comparison/changes/30"]}, "evidence"),
            ({"evidence_pointers": []}, "evidence"),
            ({"evidence_pointers": ["/comparison/changes/0"]}, "does not support"),
        ]
        for changes, message in cases:
            with self.subTest(changes=changes), self.assertRaisesRegex(ModelError, message):
                validate_recommendation(self.plan, "test-model", {**self.proposal, **changes})

    def test_cli_rejects_an_existing_output_before_sending(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "experiment.json"
            output.write_text("keep")
            with (
                patch("h2run.cli.compare_runs", return_value=self.comparison),
                patch("h2run.model.urlopen") as request,
                contextlib.redirect_stderr(StringIO()),
            ):
                result = main([
                    "explain", "before", "after", "--model", "test-model", "--send", "--out", str(output),
                ])
            self.assertEqual(result, 1)
            self.assertEqual(output.read_text(), "keep")
        request.assert_not_called()

    def test_provider_errors_give_safe_hints_without_retrying_or_saving_a_plan(self):
        cases = [
            (401, b"", "OPENAI_API_KEY"),
            (403, b"", "project's access"),
            (429, b'{"error":{"code":"credit_balance_exhausted","type":"insufficient_quota"}}', "prepaid"),
            (429, b'{"error":{"code":"project_spend_limit_exceeded"}}', "project's monthly spend"),
            (429, b'{"error":{"type":"insufficient_quota"}}', "credits and usage"),
            (429, b'{"error":{"code":"rate_limit_exceeded"}}', "at least 12 seconds"),
            (429, b'{"error":{"message":"private-key","code":[]}}', "spending limits"),
            (429, b"<html>private-key</html>", "spending limits"),
            (502, b"private-key", "HTTP 502"),
        ]
        with TemporaryDirectory() as directory:
            output = Path(directory) / "plan.json"
            for status, body, hint in cases:
                error = HTTPError("url", status, "private-key", {"Retry-After": "12"}, BytesIO(body))
                stderr = StringIO()
                with (
                    self.subTest(status=status, hint=hint),
                    patch("h2run.cli.compare_runs", return_value=self.comparison),
                    patch("h2run.model.urlopen", side_effect=error) as request,
                    patch.dict(os.environ, {"OPENAI_API_KEY": "private-key"}),
                    contextlib.redirect_stderr(stderr),
                ):
                    code = main(["explain", "a", "b", "--model", "test", "--send", "--out", str(output)])
                    self.assertEqual(code, 1)
                    self.assertIn(f"HTTP {status}", stderr.getvalue())
                    self.assertIn(hint, stderr.getvalue())
                    self.assertNotIn("private-key", stderr.getvalue())
                    request.assert_called_once()
                    self.assertFalse(output.exists())

    def test_usage_returns_only_numeric_counters_and_rejects_inconsistent_totals(self):
        for cached in (25, 200, True):
            body = json.loads(self.response(self.proposal).read())
            body["usage"] = {
                "input_tokens": 100, "output_tokens": 5, "private": "hidden",
                "input_tokens_details": {"cached_tokens": cached},
            }
            usage = {}
            with (
                patch("h2run.model.urlopen", return_value=BytesIO(json.dumps(body).encode())),
                patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"}),
            ):
                self.assertEqual(ask_openai(model_request(self.plan, "test-model"), usage=usage), self.proposal)
            self.assertEqual(usage, {
                "input_tokens": 100, "cached_tokens": 25, "cache_write_tokens": 0, "output_tokens": 5,
            } if cached == 25 else {})

    def test_provider_refusal_is_reported(self):
        raw = BytesIO(json.dumps({
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "refusal", "refusal": "Unavailable"}]}],
        }).encode())
        with (
            patch("h2run.model.urlopen", return_value=raw),
            patch.dict(os.environ, {"OPENAI_API_KEY": "test-only"}),
            self.assertRaisesRegex(ModelError, "declined"),
        ):
            ask_openai(model_request(self.plan, "test-model"))
