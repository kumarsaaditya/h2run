"""Check selected recorded results and conditions from two distinct runs."""

from collections.abc import Iterable, Mapping
from decimal import Decimal
from fractions import Fraction

from .bundle import receipt_collection
from .collection import collection_succeeded, output_paths
from .criteria import CriteriaError, parse_criteria
from .diff import read_run_receipt


def _collection_issue(side: str, collection: dict | None) -> str | None:
    if collection is None:
        return f"The {side} run has no output collection."
    if not collection_succeeded(collection):
        return f"The {side} collection does not record a successful job."
    return None


def _result(kind: str, name: str, baseline: object, candidate: object, matches: bool) -> dict:
    status = "match" if matches else "mismatch"
    if baseline is None or candidate is None:
        status = "missing"
    return {
        "kind": kind, "name": name, "status": status,
        "baseline": baseline, "candidate": candidate,
    }


def _exact_checks(kind: str, names: Iterable[str], baseline: dict, candidate: dict) -> list[dict]:
    checks = []
    for name in dict.fromkeys(names):
        expected = baseline.get(name)
        observed = candidate.get(name)
        checks.append(_result(kind, name, expected, observed, expected == observed))
    return checks


def _run_summary(receipt: dict, collection: dict | None) -> dict:
    return {
        "run_id": receipt["run_id"],
        "collection_id": collection["collection_id"] if collection else None,
        "state": collection["state"] if collection else None,
        "exit_code": collection["exit_code"] if collection else None,
    }


def verify_runs(
    baseline_reference: str, candidate_reference: str, *,
    outputs: list[str], metrics: Iterable[str] = (), absolute_tolerance: Decimal = Decimal(0),
    input_names: Iterable[str] = (), runtime_names: Iterable[str] = (),
    metric_tolerances: Mapping[str, Decimal] | None = None,
    use_bundled_criteria: bool = False,
) -> dict:
    baseline = read_run_receipt(baseline_reference)
    if use_bundled_criteria:
        if "verification_criteria" not in baseline:
            raise CriteriaError("The baseline has no bundled criteria. Specify your checks or use --criteria.")
        criteria = parse_criteria(baseline["verification_criteria"])
        outputs, input_names, runtime_names = criteria.outputs, criteria.inputs, criteria.runtime
        metric_tolerances = criteria.metrics
    paths = output_paths(outputs)
    candidate = read_run_receipt(candidate_reference)
    before = receipt_collection(baseline)
    after = receipt_collection(candidate)

    issues = []
    if baseline["run_id"] == candidate["run_id"]:
        issues.append("Choose two different run IDs to verify a result.")
    for side, collection in (("baseline", before), ("candidate", after)):
        issue = _collection_issue(side, collection)
        if issue is not None:
            issues.append(issue)

    before_outputs = {item["path"]: item for item in before["artifacts"]} if before else {}
    after_outputs = {item["path"]: item for item in after["artifacts"]} if after else {}
    checks = _exact_checks("output", paths, before_outputs, after_outputs)

    before_metrics = before["metrics"] if before else {}
    after_metrics = after["metrics"] if after else {}
    thresholds = dict.fromkeys(metrics, absolute_tolerance) if metric_tolerances is None else metric_tolerances
    # Compare the decimal values recorded in the receipt without floating-point subtraction.
    for name, tolerance in thresholds.items():
        expected = before_metrics.get(name)
        observed = after_metrics.get(name)
        matches = (
            expected is not None and observed is not None
            and abs(Fraction(str(expected)) - Fraction(str(observed))) <= tolerance
        )
        checks.append(_result("metric", name, expected, observed, matches))

    checks.extend(_exact_checks(
        "input", input_names, baseline.get("input_sha256", {}), candidate.get("input_sha256", {}),
    ))
    checks.extend(_exact_checks(
        "runtime", runtime_names, (before or {}).get("runtime", {}), (after or {}).get("runtime", {}),
    ))

    if metric_tolerances is None:
        tolerance_report: dict[str, str | dict[str, str]] = {"absolute_tolerance": str(absolute_tolerance)}
    else:
        tolerance_report = {"metric_tolerances": {name: str(value) for name, value in thresholds.items()}}
    report = {
        "schema_version": 1,
        "baseline": _run_summary(baseline, before),
        "candidate": _run_summary(candidate, after),
        **tolerance_report,
        "verified": bool(checks) and not issues and all(check["status"] == "match" for check in checks),
        "issues": issues,
        "checks": checks,
    }
    if use_bundled_criteria:
        report["criteria_source"] = "baseline_bundle"
    return report
