"""Follow the parent run IDs recorded by replay."""

from pathlib import Path

from .bundle import BundleError, receipt_collection, validate_parameter_change
from .diff import read_run_receipt
from .submission import is_run_id, run_directory


def run_lineage(reference: str, ancestors: list[Path]) -> dict:
    """Report the selected run followed by its available parents."""
    receipt = read_run_receipt(reference)
    provided = {receipt["run_id"]: receipt}
    for path in ancestors:
        ancestor = read_run_receipt(path)
        run_id = ancestor["run_id"]
        if run_id in provided:
            raise BundleError(f"Multiple lineage receipts specify run {run_id}.")
        provided[run_id] = ancestor

    rows = []
    visited = set()
    missing = None
    while True:
        run_id = receipt["run_id"]
        visited.add(run_id)
        parent = receipt.get("parent_run_id")
        if parent is not None and not is_run_id(parent):
            raise BundleError(f"Run {run_id} has an invalid parent run ID.")
        collection = receipt_collection(receipt)
        change = validate_parameter_change(receipt.get("parameter_change"), receipt["parameters"])
        rows.append({
            "run_id": run_id,
            "parent_run_id": parent,
            "git_commit": receipt["git_commit"],
            "job_script": receipt["job_script"],
            "parameter_change": change,
            "collection": None if collection is None else {
                key: collection[key] for key in ("collection_id", "state", "metrics")
            },
        })

        if parent is None:
            break
        if parent in visited:
            raise BundleError(f"Replay lineage contains a cycle at run {parent}.")
        if parent in provided:
            receipt = provided[parent]
        elif (run_directory(parent) / "submission.json").exists():
            receipt = read_run_receipt(parent)
        else:
            missing = parent
            break

    return {"schema_version": 1, "runs": rows, "missing_parent_run_id": missing}
