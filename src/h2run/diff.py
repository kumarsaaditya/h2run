"""Compare the recorded evidence for two runs without contacting Hoffman2."""

from hashlib import sha256
import json
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from .bundle import BundleError, collection_receipt, load_run_receipt, read_bundle_receipt
from .submission import is_run_id


_SOURCE_FIELDS = ("git_commit", "job_script", "job_script_sha256", "source_sha256")
_SUBMISSION_STATES = ("staging", "staging_failed", "submission_unknown", "submitted")


def read_run_receipt(reference: str) -> dict:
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


def _collection(receipt: dict) -> dict | None:
    collection = receipt.get("collection")
    if collection is None:
        return None
    if not isinstance(collection, dict):
        raise BundleError("A run receipt has an invalid collection.")
    return collection_receipt(collection)


def _artifacts(collection: dict) -> dict[str, dict]:
    artifacts = {
        item["path"]: {"size_bytes": item["size_bytes"], "sha256": item["sha256"]}
        for item in collection["artifacts"]
    }
    if len(artifacts) != len(collection["artifacts"]):
        raise BundleError("A collection lists an artifact path more than once.")
    return artifacts


def _pointer_token(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _configuration_sha256(receipt: dict) -> str:
    configuration = {field: receipt[field] for field in (*_SOURCE_FIELDS, "parameters")}
    return sha256(json.dumps(configuration, sort_keys=True).encode("utf-8")).hexdigest()


def compare_runs(before_reference: str, after_reference: str) -> dict:
    """Return a deterministic comparison of two saved runs or bundle receipts."""
    return compare_receipts(read_run_receipt(before_reference), read_run_receipt(after_reference))


def compare_receipts(before: dict, after: dict) -> dict:
    before_collection = _collection(before)
    after_collection = _collection(after)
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
    compare("/submission/state", _submission_state(before), _submission_state(after))

    if before_collection is not None and after_collection is not None:
        for field in ("state", "exit_code"):
            compare(f"/collection/{field}", before_collection[field], after_collection[field])
        before_metrics = before_collection["metrics"]
        after_metrics = after_collection["metrics"]
        for name in sorted(before_metrics.keys() | after_metrics.keys()):
            compare(
                f"/collection/metrics/{_pointer_token(name)}",
                before_metrics.get(name), after_metrics.get(name),
            )
        before_files = _artifacts(before_collection)
        after_files = _artifacts(after_collection)
        for path in sorted(before_files.keys() | after_files.keys()):
            compare(f"/collection/artifacts/{_pointer_token(path)}", before_files.get(path), after_files.get(path))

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
