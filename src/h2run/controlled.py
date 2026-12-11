"""Apply one evidenced parameter reversal from a saved investigation."""

from dataclasses import dataclass
import json
from pathlib import Path

from .bundle import BundleError
from .diff import compare_receipts, read_run_receipt
from .explain import plan_investigation
from .submission import is_run_id, run_directory


@dataclass(frozen=True)
class ReplayPlan:
    path: Path
    before: str | None = None
    parameter: str | None = None


def apply_replay_plan(options: ReplayPlan, after: dict) -> tuple[dict[str, str], dict]:
    """Check the plan against both receipts and reverse one cited change."""
    try:
        plan = json.loads(options.path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise BundleError("The investigation plan must be valid JSON.") from error
    if not isinstance(plan, dict) or plan.get("schema_version") != 1:
        raise BundleError("Unsupported investigation plan.")

    recommendation = plan.get("recommendation")
    if not isinstance(recommendation, dict) or recommendation.get("kind") != "inspect_parameter_changes":
        raise BundleError("Use an investigation plan that recommends inspecting parameter changes.")
    if recommendation.get("run_id") != after["run_id"]:
        raise BundleError("Replay must use the after run referenced by the plan.")

    comparison = plan.get("comparison")
    if not isinstance(comparison, dict) or not isinstance(comparison.get("before"), dict):
        raise BundleError("The investigation plan is missing its comparison.")
    before_id = comparison["before"].get("run_id")
    if not is_run_id(before_id):
        raise BundleError("The investigation plan has an invalid earlier run ID.")
    if options.before is None and not (run_directory(before_id) / "submission.json").is_file():
        raise BundleError("Pass --before with the earlier run's .h2run bundle.")
    before = read_run_receipt(options.before if options.before is not None else before_id)
    if before["run_id"] != before_id:
        raise BundleError("The earlier receipt does not match the plan's before run.")

    current = compare_receipts(before, after)
    expected = current
    # Older advisory plans used the same comparison format without fingerprints.
    if all(
        isinstance(comparison.get(side), dict) and "configuration_sha256" not in comparison[side]
        for side in ("before", "after")
    ):
        expected = {
            **current,
            **{
                side: {key: value for key, value in current[side].items() if key != "configuration_sha256"}
                for side in ("before", "after")
            },
        }
    if comparison != expected:
        raise BundleError("The receipts changed since the plan was written. Run h2run explain again.")

    active = plan_investigation(current)["recommendation"]
    if active is None or active["kind"] != "inspect_parameter_changes":
        raise BundleError("The receipts do not support a one-parameter replay.")

    evidence = plan.get("evidence")
    if not isinstance(evidence, list) or any(not isinstance(item, dict) for item in evidence):
        raise BundleError("The investigation plan has invalid evidence references.")
    candidates = []
    for index, change in enumerate(current["changes"]):
        field = change["path"]
        if field.startswith("/parameters/") and {
            "pointer": f"/comparison/changes/{index}", "field": field,
        } in evidence:
            candidates.append(field.removeprefix("/parameters/"))
    if not candidates:
        raise BundleError("The plan does not cite any changed parameters.")

    name = options.parameter
    if name is None:
        if len(candidates) != 1:
            names = ", ".join(candidates)
            raise BundleError(f"Choose one cited parameter with --parameter: {names}")
        name = candidates[0]
    if name not in candidates:
        raise BundleError(f"The plan does not cite a change to parameter {name!r}.")

    parameters = dict(after["parameters"])
    earlier = before["parameters"].get(name)
    previous = parameters.get(name)
    if earlier is None:
        del parameters[name]
    else:
        parameters[name] = earlier
    return parameters, {"name": name, "before": previous, "after": earlier, "reference_run_id": before_id}
