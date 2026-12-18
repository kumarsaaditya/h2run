"""Compare the recorded evidence for two runs without contacting Hoffman2."""

from hashlib import sha256
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .bundle import BundleError, load_run_receipt, read_bundle_receipt, receipt_collection
from .submission import is_run_id


_SOURCE_FIELDS = ("git_commit", "job_script", "job_script_sha256", "source_sha256")
_SUBMISSION_STATES = ("staging", "staging_failed", "submission_unknown", "submitted")


def read_run_receipt(reference: str | Path) -> dict:
    if is_run_id(reference):
        return load_run_receipt(reference)
    try:
        with ZipFile(Path(reference)) as bundle:
            return read_bundle_receipt(bundle)
    except FileNotFoundError as error:
        raise BundleError(f"Saved run or bundle not found: {reference}") from error
    except BadZipFile as error:
        raise BundleError(f"Could not read run bundle: {reference}") from error


def _submission_state(receipt: dict) -> str:
    submission = receipt.get("submission")
    if not isinstance(submission, dict) or submission.get("state") not in _SUBMISSION_STATES:
        raise BundleError("A run receipt has an invalid submission state.")
    return submission["state"]


def _artifacts(collection: dict) -> dict[str, dict]:
    return {
        item["path"]: {"size_bytes": item["size_bytes"], "sha256": item["sha256"]}
        for item in collection["artifacts"]
    }


def _pointer_token(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _configuration_sha256(receipt: dict) -> str:
    configuration = {field: receipt[field] for field in (*_SOURCE_FIELDS, "parameters")}
    if receipt.get("input_sha256"):
        configuration["input_sha256"] = receipt["input_sha256"]
    return sha256(json.dumps(configuration, sort_keys=True).encode("utf-8")).hexdigest()


def compare_runs(before_reference: str, after_reference: str) -> dict:
    """Return a deterministic comparison of two saved runs or bundle receipts."""
    return compare_receipts(read_run_receipt(before_reference), read_run_receipt(after_reference))


def compare_receipts(before: dict, after: dict) -> dict:
    before_collection = receipt_collection(before)
    after_collection = receipt_collection(after)
    changes = []

    def compare(path: str, old: object, new: object) -> None:
        if old != new:
            changes.append({"path": path, "before": old, "after": new})

    for field in _SOURCE_FIELDS:
        compare(f"/source/{field}", before[field], after[field])
    before_parameters = before["parameters"]
    after_parameters = after["parameters"]
    for name in sorted(before_parameters.keys() | after_parameters.keys()):
        compare(f"/parameters/{name}", before_parameters.get(name), after_parameters.get(name))
    before_inputs = before.get("input_sha256", {})
    after_inputs = after.get("input_sha256", {})
    for name in sorted(before_inputs.keys() | after_inputs.keys()):
        compare(f"/inputs/{name}", before_inputs.get(name), after_inputs.get(name))
    compare("/submission/state", _submission_state(before), _submission_state(after))

    if before_collection is not None and after_collection is not None:
        for field in ("state", "exit_code"):
            compare(f"/collection/{field}", before_collection[field], after_collection[field])
        for field in ("metrics", "runtime"):
            before_values = before_collection.get(field, {})
            after_values = after_collection.get(field, {})
            for name in sorted(before_values.keys() | after_values.keys()):
                compare(
                    f"/collection/{field}/{_pointer_token(name)}",
                    before_values.get(name), after_values.get(name),
                )
        before_files = _artifacts(before_collection)
        after_files = _artifacts(after_collection)
        runtime_paths = {before_collection.get("runtime_path"), after_collection.get("runtime_path")}
        for path in sorted(before_files.keys() | after_files.keys()):
            field = "runtime_artifacts" if path in runtime_paths else "artifacts"
            compare(f"/collection/{field}/{_pointer_token(path)}", before_files.get(path), after_files.get(path))

    return {
        "schema_version": 1,
        "before": {
            "run_id": before["run_id"],
            "configuration_sha256": _configuration_sha256(before),
            "collection_id": before_collection["collection_id"] if before_collection else None,
        },
        "after": {
            "run_id": after["run_id"],
            "configuration_sha256": _configuration_sha256(after),
            "collection_id": after_collection["collection_id"] if after_collection else None,
        },
        "changes": changes,
    }
