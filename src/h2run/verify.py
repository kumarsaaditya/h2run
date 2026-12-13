"""Check selected recorded outcomes from two distinct runs."""

from decimal import Decimal
from fractions import Fraction

from .bundle import receipt_collection
from .collection import output_paths
from .diff import read_run_receipt


def _collection_issue(side: str, collection: dict | None) -> str | None:
    if collection is None:
        return f"The {side} run has no output collection."
    if collection["state"] != "COMPLETED" or collection["exit_code"] not in (None, "0:0"):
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


def _run_summary(receipt: dict, collection: dict | None) -> dict:
    return {
        "run_id": receipt["run_id"],
        "collection_id": collection["collection_id"] if collection else None,
        "state": collection["state"] if collection else None,
        "exit_code": collection["exit_code"] if collection else None,
    }


def verify_runs(
    baseline_reference: str, candidate_reference: str, *,
    outputs: list[str], metrics: list[str], absolute_tolerance: Decimal,
) -> dict:
    paths = output_paths(outputs)
    baseline = read_run_receipt(baseline_reference)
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
    checks = []
    for path in paths:
        expected = before_outputs.get(path)
        observed = after_outputs.get(path)
        checks.append(_result("output", path, expected, observed, expected == observed))

    before_metrics = before["metrics"] if before else {}
    after_metrics = after["metrics"] if after else {}
    # Compare the decimal values recorded in the receipt without floating-point subtraction.
    for name in dict.fromkeys(metrics):
        expected = before_metrics.get(name)
        observed = after_metrics.get(name)
        matches = (
            expected is not None and observed is not None
            and abs(Fraction(str(expected)) - Fraction(str(observed))) <= absolute_tolerance
        )
        checks.append(_result("metric", name, expected, observed, matches))

    return {
        "schema_version": 1,
        "baseline": _run_summary(baseline, before),
        "candidate": _run_summary(candidate, after),
        "absolute_tolerance": str(absolute_tolerance),
        "verified": bool(checks) and not issues and all(check["status"] == "match" for check in checks),
        "issues": issues,
        "checks": checks,
    }
