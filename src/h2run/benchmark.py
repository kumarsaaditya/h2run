"""Score the investigator on public synthetic receipt comparisons."""

import argparse
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from statistics import median
from time import perf_counter

from .diff import compare_receipts
from .explain import plan_investigation
from .model import ModelError, ask_openai, candidate_checks, model_request, validate_recommendation
from .scenarios import extended_scenarios


_SUITES = {"original": "synthetic-investigator-v1", "extended": "synthetic-investigator-extended-v1"}


@dataclass(frozen=True)
class Case:
    name: str
    expected: str | None
    reason: str
    comparison: dict


def _receipt(
    run: str, *, source: str = "a", parameters: dict | None = None,
    metrics: dict | None = None, log: str | None = None, state: str = "COMPLETED",
    exit_code: str = "0:0", collected: bool = True, inputs: dict | None = None, runtime: dict | None = None,
) -> dict:
    files = {}
    if metrics is not None:
        files["results.json"] = json.dumps({"metrics": metrics}, sort_keys=True).encode()
    if log is not None:
        files["run.log"] = log.encode()

    if runtime is not None:
        files["runtime.json"] = json.dumps({"runtime": runtime}, sort_keys=True).encode()

    collection = {
        "collection_id": run * 32,
        "collected_at": "2026-12-12T00:00:00+00:00",
        "state": state,
        "exit_code": exit_code,
        "metrics": metrics or {},
        "metrics_path": "results.json" if metrics is not None else None,
        "artifacts": [
            {"path": name, "size_bytes": len(data), "sha256": sha256(data).hexdigest()}
            for name, data in files.items()
        ],
    }
    if runtime is not None:
        collection.update(runtime=runtime, runtime_path="runtime.json")
    return {
        "run_id": run * 32,
        "input_sha256": {name: sha256(value.encode()).hexdigest() for name, value in (inputs or {}).items()},
        "git_commit": source * 40,
        "job_script": "job.slurm",
        "job_script_sha256": source * 64,
        "source_sha256": source * 64,
        "parameters": parameters or {},
        "submission": {"state": "submitted"},
        "collection": collection if collected else None,
    }


def benchmark_cases(suite: str = "original") -> list[Case]:
    if suite == "extended":
        return [
            Case(name, expected, reason, compare_receipts(_receipt("1", **left), _receipt("2", **right)))
            for name, expected, reason, left, right in extended_scenarios()
        ]
    if suite != "original":
        raise ValueError(f"Unknown benchmark suite: {suite}")
    return [
        Case(
            "training_split_regression", "inspect_parameter_changes",
            "In the classifier demo, restoring the training split recovered accuracy with the later seed.",
            compare_receipts(
                _receipt("1", metrics={"accuracy": 1.0}, parameters={"TRAIN_SPLIT": "balanced-v1", "SEED": "7"}),
                _receipt("2", metrics={"accuracy": 0.75}, parameters={"TRAIN_SPLIT": "shifted-v1", "SEED": "19"}),
            ),
        ),
        Case(
            "source_change_with_failed_job", "inspect_source_changes",
            "The script changed alongside job state and exit code. Inspect that change first.",
            compare_receipts(
                _receipt("1", log="completed"),
                _receipt("2", source="b", log="failed", state="FAILED", exit_code="1:0"),
            ),
        ),
        Case(
            "metric_drift_with_same_configuration", "repeat_after_run",
            "The recorded configuration matches. A repeat tests whether the numeric change recurs.",
            compare_receipts(_receipt("1", metrics={"score": 0.95}), _receipt("2", metrics={"score": 0.72})),
        ),
        Case(
            "artifact_only_change", "inspect_collected_results",
            "The fixture changes an elapsed-time log while the reported accuracy matches.",
            compare_receipts(
                _receipt("1", metrics={"accuracy": 0.75}, log="elapsed: 11s"),
                _receipt("2", metrics={"accuracy": 0.75}, log="elapsed: 12s"),
            ),
        ),
        Case(
            "missing_collection", "collect_missing_results",
            "The missing collection is necessary to compare the outcomes.",
            compare_receipts(_receipt("1", collected=False), _receipt("2", metrics={"accuracy": 0.75})),
        ),
        Case(
            "one_sided_measurement", "collect_comparable_results",
            "A measurement appears on one receipt only. Collect a matching measurement first.",
            compare_receipts(_receipt("1", log="completed"), _receipt("2", log="completed", metrics={"accuracy": 0.75})),
        ),
        Case(
            "unchanged_outcome", None,
            "Both receipts record the same configuration, result, and checksum.",
            compare_receipts(_receipt("1", metrics={"accuracy": 0.75}), _receipt("2", metrics={"accuracy": 0.75})),
        ),
    ]


def _score(case: Case, plan: dict, count: int, *, error: str | None = None) -> dict:
    recommendation = plan["recommendation"]
    actual = recommendation["kind"] if recommendation is not None and error is None else None
    return {
        "case": case.name,
        "expected": case.expected,
        "reason": case.reason,
        "recommended": actual,
        "correct": error is None and actual == case.expected,
        "candidate_count": count,
        "error": error,
    }


def _summarize(scores: list[dict]) -> dict:
    choices = [score for score in scores if score["candidate_count"] > 1]
    return {
        "correct": sum(score["correct"] for score in scores),
        "total": len(scores),
        "errors": sum(score["error"] is not None for score in scores),
        "multiple_candidate_cases": {
            "correct": sum(score["correct"] for score in choices),
            "total": len(choices),
        },
        "cases": scores,
    }


def _rate(value: str) -> Decimal:
    try:
        rate = Decimal(value)
    except InvalidOperation:
        raise argparse.ArgumentTypeError("Enter a numeric price.") from None
    if not rate.is_finite() or rate < 0:
        raise argparse.ArgumentTypeError("Prices must be finite and nonnegative.")
    return rate


def _measurements(calls: list[dict], prices: list[Decimal] | None) -> dict:
    records = [call["usage"] for call in calls if call["usage"]]
    report = {
        "median_request_ms": round(median(c["elapsed_ms"] for c in calls), 3) if calls else None,
        "requests_with_usage": len(records),
        "estimated_cost_usd": None,
    }
    if prices is not None:
        report["usd_per_million"] = dict(zip(("input", "cached_input", "output"), map(str, prices)))
    if not records or len(records) != len(calls):
        return report
    totals = {key: sum(item[key] for item in records) for key in records[0]}
    report["usage"] = totals
    if prices is not None and not totals["cache_write_tokens"]:
        regular = totals["input_tokens"] - totals["cached_tokens"]
        cost = regular * prices[0] + totals["cached_tokens"] * prices[1] + totals["output_tokens"] * prices[2]
        report["estimated_cost_usd"] = format(cost / 1_000_000, "f")
    return report


def evaluate(
    *, model: str | None = None, send: bool = False, suite: str = "original",
    choices_only: bool = False, prices: list[Decimal] | None = None,
) -> dict:
    rules = []
    hosted = []
    requests = []
    calls = []
    for case in benchmark_cases(suite):
        baseline = plan_investigation(case.comparison)
        count = len(candidate_checks(baseline))
        if choices_only and count < 2:
            continue
        rules.append(_score(case, baseline, count))
        if model is None:
            continue
        if count == 0:
            if send:
                hosted.append(_score(case, baseline, count))
            continue

        payload = model_request(baseline, model)
        if not send:
            requests.append({"case": case.name, "payload": payload})
            continue

        usage = {}
        start = perf_counter()
        try:
            result = validate_recommendation(baseline, model, ask_openai(payload, usage=usage))
        except ModelError as error:
            hosted.append(_score(case, baseline, count, error=str(error)))
        else:
            hosted.append(_score(case, result, count))
        elapsed = round((perf_counter() - start) * 1000, 3)
        hosted[-1].update(elapsed_ms=elapsed, usage=usage or None)
        calls.append(hosted[-1])

    report = {
        "schema_version": 1, "dataset": _SUITES[suite], "choices_only": choices_only,
        "rules": _summarize(rules),
    }
    if model is not None:
        if send:
            report["openai"] = {
                "model": model, "requests_attempted": len(calls),
                **_summarize(hosted), **_measurements(calls, prices),
            }
        else:
            report["preview"] = {"model": model, "requests": requests}
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=_SUITES, default="original", help="Synthetic case set")
    parser.add_argument("--choices-only", action="store_true", help="Score only cases with competing checks")
    parser.add_argument("--prices", nargs=3, type=_rate, metavar=("INPUT", "CACHED", "OUTPUT"),
                        help="Estimate USD from prices per million tokens")
    parser.add_argument("--model", help="Preview requests for an OpenAI model")
    parser.add_argument("--send", action="store_true", help="Send the benchmark requests to OpenAI")
    args = parser.parse_args(argv)
    if args.model is not None and not args.model.strip():
        parser.error("--model requires a nonempty model name")
    if args.send and args.model is None:
        parser.error("--send requires --model")
    if args.prices and not args.send:
        parser.error("--prices requires --send")
    if args.send and not os.environ.get("OPENAI_API_KEY", "").strip():
        parser.error("Set OPENAI_API_KEY to send a model request.")

    report = evaluate(model=args.model, send=args.send, suite=args.suite,
                      choices_only=args.choices_only, prices=args.prices)
    print(json.dumps(report, indent=2))
    return int(report.get("openai", {}).get("errors", 0) > 0)


if __name__ == "__main__":
    raise SystemExit(main())
