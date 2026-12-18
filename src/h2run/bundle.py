"""Export a saved run as a portable receipt bundle."""

from datetime import datetime
import json
import os
from pathlib import Path, PurePosixPath
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile
from zlib import error as CompressionError

from .collection import collection_succeeded, output_paths
from .criteria import VerificationCriteria, read_criteria
from .inputs import validate_input_digests
from .metadata import RuntimeMetadataError, decode_json_document, validate_runtime
from .metrics import MetricError, validate_metrics
from .parameters import ParameterError, validate_parameters
from .snapshot import script_sha256, stream_sha256
from .submission import SubmissionError, is_run_id, load_submission_record, run_directory, runs_directory


class BundleError(Exception):
    """A run bundle or receipt is invalid."""


def _read_receipt(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError) as error:
        raise BundleError(f"Could not read receipt {path}.") from error
    if not isinstance(value, dict) or value.get("schema_version") != 1:
        raise BundleError(f"Unsupported receipt in {path}.")
    return value


def _matches(value: object, pattern: str) -> bool:
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def _relative_path(value: object) -> bool:
    if not isinstance(value, str) or "\x00" in value:
        return False
    path = PurePosixPath(value)
    return bool(path.parts) and not path.is_absolute() and ".." not in path.parts


def _timestamp(value: object) -> datetime:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is not None:
                return parsed
    raise BundleError("A saved receipt has an invalid timestamp.")


def _latest_collection(directory: Path, submission: dict) -> dict | None:
    latest = None
    latest_time = None
    for path in sorted((directory / "collections").glob("*/collection.json")):
        receipt = _read_receipt(path)
        collected_at = _timestamp(receipt.get("collected_at"))
        if (
            receipt.get("run_id") != submission["run_id"]
            or receipt.get("slurm_job_id") != submission.get("slurm_job_id")
            or receipt.get("collection_id") != path.parent.name
        ):
            raise BundleError(f"Collection receipt does not match the saved run: {path}")
        if latest_time is None or collected_at > latest_time:
            latest = receipt
            latest_time = collected_at

    if latest is None:
        return None

    return collection_receipt(latest)


def collection_receipt(latest: dict) -> dict:
    _timestamp(latest.get("collected_at"))
    entries = latest.get("artifacts")
    state = latest.get("state")
    exit_code = latest.get("exit_code")
    if (
        not isinstance(entries, list)
        or not _matches(latest.get("collection_id"), r"[a-f0-9]{32}")
        or not _matches(state, r"[A-Z_]+(?: by [0-9]+)?")
        or (exit_code is not None and not _matches(exit_code, r"[0-9]+:[0-9]+"))
    ):
        raise BundleError("The latest collection receipt is invalid.")

    artifacts = []
    paths = set()
    for entry in entries:
        if (
            not isinstance(entry, dict)
            or not _relative_path(entry.get("path"))
            or type(entry.get("size_bytes")) is not int
            or entry["size_bytes"] < 0
            or not _matches(entry.get("sha256"), r"[a-f0-9]{64}")
        ):
            raise BundleError("The latest collection receipt has invalid artifact metadata.")
        if entry["path"] in paths:
            raise BundleError("A collection lists an artifact path more than once.")
        paths.add(entry["path"])
        artifacts.append({key: entry[key] for key in ("path", "size_bytes", "sha256")})

    metrics = validate_metrics(latest.get("metrics", {}))
    metrics_path = latest.get("metrics_path")
    if metrics_path is not None:
        if not isinstance(metrics_path, str) or metrics_path not in paths:
            raise BundleError("The metric file is missing from the collection's artifacts.")
    elif metrics:
        raise BundleError("The collection has metrics without a recorded source file.")

    collection = {
        "collection_id": latest["collection_id"],
        "collected_at": latest["collected_at"],
        "state": state,
        "exit_code": exit_code,
        "artifacts": artifacts,
        "metrics": metrics,
        "metrics_path": metrics_path,
    }
    if "runtime" in latest or "runtime_path" in latest:
        runtime_path = latest.get("runtime_path")
        if not isinstance(runtime_path, str) or runtime_path not in paths:
            raise BundleError("The runtime file is missing from the collection's artifacts.")
        collection["runtime"] = validate_runtime(latest.get("runtime"))
        collection["runtime_path"] = runtime_path
    return collection


def receipt_collection(receipt: dict) -> dict | None:
    collection = receipt.get("collection")
    if collection is None:
        return None
    if not isinstance(collection, dict):
        raise BundleError("A run receipt has an invalid collection.")
    return collection_receipt(collection)


def source_receipt(source: dict) -> dict:
    if (
        source.get("schema_version") != 1
        or not _matches(source.get("git_commit"), r"(?:[a-f0-9]{40}|[a-f0-9]{64})")
        or not _relative_path(source.get("job_script"))
        or not _matches(source.get("source_sha256"), r"[a-f0-9]{64}")
        or not _matches(source.get("job_script_sha256"), r"[a-f0-9]{64}")
    ):
        raise BundleError("The source receipt is invalid.")

    keys = ("schema_version", "git_commit", "job_script", "source_sha256", "job_script_sha256")
    return {key: source[key] for key in keys}


def read_bundle_receipt(bundle: ZipFile) -> dict:
    """Read the portable receipt shared by replay and comparison."""
    if sorted(bundle.namelist()) != ["receipt.json", "source.tar.gz"]:
        raise BundleError("Expected one receipt.json and one source.tar.gz in the bundle.")
    try:
        data = decode_json_document(bundle.read("receipt.json"))
    except (BadZipFile, ValueError, RuntimeError, CompressionError) as error:
        raise BundleError("The bundle receipt could not be read.") from error
    if not isinstance(data, dict):
        raise BundleError("The bundle receipt must be a JSON object.")
    if not _matches(data.get("run_id"), r"[0-9a-f]{32}"):
        raise BundleError("The bundle receipt has an invalid run ID.")
    source_receipt(data)
    data["parameters"] = validate_parameters(data.get("parameters", {}))
    if "input_sha256" in data:
        data["input_sha256"] = validate_input_digests(data["input_sha256"])
    return data


def _local_receipt(run_id: str) -> tuple[dict, dict]:
    submission = load_submission_record(run_id)
    directory = run_directory(run_id)
    source = _read_receipt(directory / "receipt.json")
    source = source_receipt(source)

    job_id = submission.get("slurm_job_id")
    cluster = submission.get("slurm_cluster")
    if (
        (job_id is not None and not _matches(job_id, r"[0-9]+"))
        or (cluster is not None and not _matches(cluster, r"[a-zA-Z0-9_.-]+"))
    ):
        raise BundleError("The saved Slurm job identity is invalid.")
    _timestamp(submission.get("created_at"))

    receipt = {
        "schema_version": 1,
        "run_id": run_id,
        "git_commit": source["git_commit"],
        "job_script": source["job_script"],
        "source_sha256": source["source_sha256"],
        "job_script_sha256": source["job_script_sha256"],
        "submission": {
            "created_at": submission["created_at"],
            "state": submission["state"],
            "slurm_job_id": job_id,
            "slurm_cluster": cluster,
        },
        "parameters": submission["parameters"],
        "collection": _latest_collection(directory, submission),
    }

    parent = submission.get("parent_run_id")
    if parent is not None:
        if not _matches(parent, r"[a-f0-9]{32}"):
            raise BundleError("The saved parent run ID is invalid.")
        receipt["parent_run_id"] = parent
    return receipt, submission


def validate_parameter_change(change: object, parameters: dict[str, str]) -> dict | None:
    if change is None:
        return None
    if (
        not isinstance(change, dict)
        or not is_run_id(change.get("reference_run_id"))
        or not _matches(change.get("name"), r"[A-Za-z_][A-Za-z0-9_.-]*")
        or not {"before", "after"} <= change.keys()
        or any(change[key] is not None and not isinstance(change[key], str) for key in ("before", "after"))
        or change["before"] == change["after"]
        or change["after"] != parameters.get(change["name"])
    ):
        raise BundleError("The saved replay parameter change is invalid.")
    return {key: change[key] for key in ("name", "before", "after", "reference_run_id")}


def load_run_receipt(run_id: str) -> dict:
    """Assemble a portable receipt from a locally saved run."""
    receipt, submission = _local_receipt(run_id)
    if "input_sha256" in submission:
        receipt["input_sha256"] = validate_input_digests(submission["input_sha256"])
    change = validate_parameter_change(submission.get("parameter_change"), receipt["parameters"])
    if change is not None:
        receipt["parameter_change"] = change
    return receipt


def list_runs() -> dict:
    """Summarize saved runs without opening source archives or contacting Slurm."""
    try:
        directories = sorted(runs_directory().iterdir())
    except FileNotFoundError:
        directories = []

    runs = []
    unreadable = []
    for directory in directories:
        run_id = directory.name
        if not is_run_id(run_id):
            continue
        try:
            if not (directory / "submission.json").exists():
                continue
            receipt, _ = _local_receipt(run_id)
        except (BundleError, MetricError, ParameterError, RuntimeMetadataError, SubmissionError, OSError) as error:
            unreadable.append({"run_id": run_id, "error": str(error)})
            continue

        submission = receipt["submission"]
        collection = receipt["collection"]
        runs.append({
            "run_id": run_id,
            "created_at": _timestamp(submission["created_at"]).isoformat(),
            "job_script": receipt["job_script"],
            "submission_state": submission["state"],
            "slurm_job_id": submission["slurm_job_id"],
            "parent_run_id": receipt.get("parent_run_id"),
            "collection": None if collection is None else {
                key: collection[key] for key in ("collection_id", "collected_at", "state", "exit_code")
            },
        })

    runs.sort(key=lambda run: (_timestamp(run["created_at"]), run["run_id"]), reverse=True)
    return {"schema_version": 1, "runs": runs, "unreadable_runs": unreadable}


def _check_baseline_evidence(receipt: dict, criteria: VerificationCriteria) -> None:
    collection = receipt["collection"]
    if collection is None or not collection_succeeded(collection):
        raise BundleError("Export with --criteria requires a collection from a successful job.")
    requested = (
        ("output", output_paths(criteria.outputs), {item["path"] for item in collection["artifacts"]}),
        ("metric", criteria.metrics, collection["metrics"]),
        ("input", criteria.inputs, receipt.get("input_sha256", {})),
        ("runtime", criteria.runtime, collection.get("runtime", {})),
    )
    missing = [
        f"{kind} {name!r}" for kind, names, evidence in requested
        for name in dict.fromkeys(names) if name not in evidence
    ]
    if missing:
        raise BundleError("The baseline is missing required evidence (" + ", ".join(missing) + ").")


def export_run(run_id: str, output: Path, *, criteria_path: Path | None = None) -> Path:
    """Write the verified source archive and portable receipt to a new bundle."""
    receipt = load_run_receipt(run_id)
    directory = run_directory(run_id)
    output = output.absolute()
    if output.exists() or output.is_symlink():
        raise BundleError(f"Output already exists: {output}")
    if criteria_path is not None:
        criteria = read_criteria(criteria_path)
        _check_baseline_evidence(receipt, criteria)
        receipt["verification_criteria"] = criteria.as_document()
    with TemporaryDirectory(prefix=".h2run-export-", dir=output.parent) as staging:
        staged = Path(staging) / "bundle.h2run"
        with ZipFile(staged, mode="x") as bundle:
            bundle.writestr("receipt.json", json.dumps(receipt, indent=2) + "\n")
            bundle.write(directory / "source.tar.gz", "source.tar.gz")

        with ZipFile(staged) as bundle, bundle.open("source.tar.gz") as archive:
            if stream_sha256(archive) != receipt["source_sha256"]:
                raise BundleError("The saved source archive failed SHA-256 verification.")
            archive.seek(0)
            if script_sha256(archive, receipt["job_script"]) != receipt["job_script_sha256"]:
                raise BundleError("The archived job script failed SHA-256 verification.")

        staged.chmod(0o600)
        try:
            os.link(staged, output)
        except FileExistsError as error:
            raise BundleError(f"Output already exists: {output}") from error
    return output
