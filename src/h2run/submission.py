"""Stage a source snapshot and submit its job on Hoffman2."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import shlex
import subprocess
from typing import BinaryIO
from uuid import uuid4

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


class SubmissionError(Exception):
    """A remote submission step failed."""


def slurm_command(job_script: str, account: str, job_name: str) -> list[str]:
    return ["sbatch", "--parsable", f"--account={account}", f"--job-name={job_name}", f"./{job_script}"]


def _ssh(script: str, *args: str, stdin: BinaryIO | None = None) -> subprocess.CompletedProcess[str]:
    command = shlex.join(["sh", "-c", script, "h2run", *args])
    return subprocess.run(
        ["ssh", HOST, command],
        stdin=subprocess.DEVNULL if stdin is None else stdin,
        capture_output=True,
        text=True,
        errors="replace",
    )


def _ssh_error(result: subprocess.CompletedProcess[str]) -> str:
    return result.stderr.strip() or f"SSH exited with status {result.returncode}."


def _save_record(path: Path, record: dict) -> None:
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def submit_job(job_script: Path, account: str) -> tuple[str, str]:
    """Submit a committed job and return its h2run and Slurm job IDs."""
    run_id = uuid4().hex
    runs = Path.home() / ".h2run" / "runs"
    runs.mkdir(parents=True, exist_ok=True, mode=0o700)
    directory = runs / run_id
    receipt_path = create_snapshot(job_script, directory)
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))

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
    }
    _save_record(record_path, record)

    try:
        with (directory / "source.tar.gz").open("rb") as source:
            staged = _ssh(_STAGE, run_id, receipt["source_sha256"], stdin=source)
        if staged.returncode:
            raise SubmissionError(_ssh_error(staged))
    except (OSError, SubmissionError) as error:
        record["state"] = "staging_failed"
        _save_record(record_path, record)
        raise SubmissionError(f"Staging failed for run {run_id}. {error}") from error

    # Record an unresolved attempt before SSH can hand the job to Slurm.
    record["state"] = "submission_unknown"
    _save_record(record_path, record)
    command = slurm_command(receipt["job_script"], account, job_name)
    try:
        result = _ssh(_SUBMIT, run_id, *command)
    except OSError as error:
        raise SubmissionError(f"Submission outcome is unknown for run {run_id}. {error}") from error

    acknowledgments = _JOB_ACKNOWLEDGMENT.findall(result.stdout)
    if len(acknowledgments) != 1:
        detail = _ssh_error(result) if result.returncode else "Slurm job ID acknowledgment was missing or invalid."
        raise SubmissionError(f"Submission outcome is unknown for run {run_id}. {detail}")

    job_id, cluster = acknowledgments[0]
    record.update(state="submitted", slurm_job_id=job_id, slurm_cluster=cluster or None)
    try:
        _save_record(record_path, record)
    except OSError as error:
        raise SubmissionError(
            f"Run {run_id} was submitted as Slurm job {job_id}. The local record update failed. {error}"
        ) from error
    return run_id, job_id
