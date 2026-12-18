"""Stage a source snapshot and submit its job on Hoffman2."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import subprocess
from tempfile import NamedTemporaryFile
from typing import BinaryIO
from uuid import uuid4

from .parameters import validate_parameters
from .snapshot import create_snapshot


HOST = "hoffman2"

_STAGE = """\
set -eu
umask 077
run_dir="$HOME/.h2run/runs/$1"
mkdir -p "$HOME/.h2run/runs"
mkdir "$run_dir"
cd "$run_dir"
cat > source.tar.gz
printf '%s  source.tar.gz\n' "$2" | sha256sum -c -
printf '%s\n' "$3" > parameters.json
printf '%s\n' "$4" > inputs.json
shift 4
while [ "$#" -gt 0 ]; do
    if [ ! -f "$2" ] || ! digest=$(sha256sum < "$2"); then
        printf 'Cannot read input %s as a regular file.\n' "$1" >&2
        exit 1
    fi
    digest=${digest%% *}
    if [ -n "$3" ] && [ "$digest" != "$3" ]; then
        printf 'SHA-256 mismatch for input %s.\n' "$1" >&2
        exit 1
    fi
    printf 'H2RUN_INPUT_SHA256=%s:%s\n' "$1" "$digest"
    shift 3
done
mkdir source
tar -xzf source.tar.gz -C source
"""

_SUBMIT = """\
set -eu
umask 077
run_dir="$HOME/.h2run/runs/$1"
shift
cd "$run_dir/source"
mkdir "$run_dir/submission-attempt"
job_id=$("$@")
printf '%s\n' "$job_id" > "$run_dir/job-id.tmp"
mv "$run_dir/job-id.tmp" "$run_dir/job-id"
printf 'H2RUN_JOB_ID=%s\n' "$job_id"
"""

_JOB_ACKNOWLEDGMENT = re.compile(r"^H2RUN_JOB_ID=([0-9]+)(?:;([a-zA-Z0-9_.-]+))?$", re.MULTILINE)
_INPUT_ACKNOWLEDGMENT = re.compile(
    r"^H2RUN_INPUT_SHA256=([A-Za-z_][A-Za-z0-9_.-]*):([0-9a-f]{64})$", re.MULTILINE,
)


class SubmissionError(Exception):
    """A remote submission step failed."""


def slurm_command(job_script: str, account: str, job_name: str) -> list[str]:
    return ["sbatch", "--parsable", f"--account={account}", f"--job-name={job_name}", f"./{job_script}"]


def ssh_command(script: str, *args: str) -> list[str]:
    return ["ssh", HOST, shlex.join(["sh", "-c", script, "h2run", *args])]


def run_ssh(
    script: str, *args: str, stdin: BinaryIO | None = None, timeout: float | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ssh_command(script, *args),
        stdin=subprocess.DEVNULL if stdin is None else stdin,
        capture_output=True,
        text=True,
        errors="replace",
        timeout=timeout,
    )


def ssh_error(result: subprocess.CompletedProcess[str]) -> str:
    return result.stderr.strip() or f"SSH exited with status {result.returncode}."


def runs_directory() -> Path:
    return Path.home() / ".h2run" / "runs"


def run_directory(run_id: str) -> Path:
    return runs_directory() / run_id


def is_run_id(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None


def load_submission_record(run_id: str) -> dict:
    if not is_run_id(run_id):
        raise SubmissionError("Use the 32-character run ID printed by h2run submit.")

    path = run_directory(run_id) / "submission.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as error:
        raise SubmissionError(f"Unknown run ID {run_id}.") from error
    except ValueError as error:
        raise SubmissionError(f"Invalid submission record for run {run_id}.") from error

    if (
        not isinstance(record, dict)
        or record.get("schema_version") != 1
        or record.get("run_id") != run_id
        or record.get("slurm_job_name") != f"h2run-{run_id}"
        or record.get("state") not in ("staging", "staging_failed", "submission_unknown", "submitted")
    ):
        raise SubmissionError(f"Invalid submission record for run {run_id}.")
    record["parameters"] = validate_parameters(record.get("parameters", {}))
    return record


def read_job_id(output: str) -> tuple[str, str | None] | None:
    acknowledgments = _JOB_ACKNOWLEDGMENT.findall(output)
    if len(acknowledgments) == 1:
        job_id, cluster = acknowledgments[0]
        return job_id, cluster or None
    return None


def save_submission_record(path: Path, record: dict) -> None:
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.close()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def allocate_run_directory() -> Path:
    directory = run_directory(uuid4().hex)
    directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    return directory


def submit_job(
    job_script: Path, account: str, *, parameters: dict[str, str] | None = None,
    input_paths: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Submit a committed job and return its h2run and Slurm job IDs."""
    directory = allocate_run_directory()
    create_snapshot(job_script, directory)
    return submit_snapshot(directory, account, parameters=parameters, input_paths=input_paths)


def submit_snapshot(
    directory: Path, account: str, *, parent_run_id: str | None = None,
    parameters: dict[str, str] | None = None, parameter_change: dict | None = None,
    input_paths: dict[str, str] | None = None, expected_inputs: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Stage a prepared snapshot and submit its job."""
    parameters = validate_parameters(parameters) if parameters is not None else {}
    input_paths = input_paths or {}
    expected_inputs = expected_inputs or {}
    run_id = directory.name
    receipt = json.loads((directory / "receipt.json").read_text(encoding="utf-8"))

    job_name = f"h2run-{run_id}"
    record_path = directory / "submission.json"
    record = {
        "schema_version": 1,
        "run_id": run_id,
        "host": HOST,
        "account": account,
        "slurm_job_name": job_name,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "state": "staging",
        "parameters": parameters,
    }
    if parent_run_id is not None:
        record["parent_run_id"] = parent_run_id
    if parameter_change is not None:
        record["parameter_change"] = parameter_change
    if input_paths:
        record["input_sha256"] = None
    save_submission_record(record_path, record)

    try:
        input_arguments = [
            value
            for name, path in sorted(input_paths.items())
            for value in (name, path, expected_inputs.get(name, ""))
        ]
        with (directory / "source.tar.gz").open("rb") as source:
            staged = run_ssh(
                _STAGE, run_id, receipt["source_sha256"],
                json.dumps(parameters, sort_keys=True), json.dumps(input_paths, sort_keys=True),
                *input_arguments, stdin=source,
            )
        if staged.returncode:
            raise SubmissionError(ssh_error(staged))
        acknowledged_inputs = _INPUT_ACKNOWLEDGMENT.findall(staged.stdout)
        digests = dict(acknowledged_inputs)
        if len(acknowledged_inputs) != len(input_paths) or digests.keys() != input_paths.keys():
            raise SubmissionError("The cluster did not return the checksums for the declared inputs.")
        if expected_inputs and digests != expected_inputs:
            raise SubmissionError("The cluster returned input checksums that differ from the receipt.")
        if digests:
            record["input_sha256"] = digests
    except (OSError, SubmissionError) as error:
        record["state"] = "staging_failed"
        save_submission_record(record_path, record)
        raise SubmissionError(f"Staging failed for run {run_id}. {error}") from error

    # Record an unresolved attempt before SSH can hand the job to Slurm.
    record["state"] = "submission_unknown"
    save_submission_record(record_path, record)
    command = slurm_command(receipt["job_script"], account, job_name)
    try:
        result = run_ssh(_SUBMIT, run_id, *command)
    except OSError as error:
        raise SubmissionError(f"Submission outcome is unknown for run {run_id}. {error}") from error

    acknowledgment = read_job_id(result.stdout)
    if acknowledgment is None:
        detail = ssh_error(result) if result.returncode else "Slurm job ID acknowledgment was missing or invalid."
        raise SubmissionError(f"Submission outcome is unknown for run {run_id}. {detail}")

    job_id, cluster = acknowledgment
    record.update(state="submitted", slurm_job_id=job_id, slurm_cluster=cluster)
    try:
        save_submission_record(record_path, record)
    except OSError as error:
        raise SubmissionError(
            f"Run {run_id} was submitted as Slurm job {job_id}. The local record update failed. {error}"
        ) from error
    return run_id, job_id
