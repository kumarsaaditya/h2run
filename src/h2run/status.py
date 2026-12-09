"""Look up a Hoffman2 job and reconcile lost submission acknowledgments."""

from dataclasses import dataclass
from datetime import datetime, timedelta
import json
from pathlib import Path
import re

from .submission import (
    SubmissionError,
    read_job_id,
    run_directory,
    run_ssh,
    save_submission_record,
    ssh_error,
)


_STATUS = """\
set -eu
job_file="$HOME/.h2run/runs/$1/job-id"
start=$2
known_id=$3
owner=$(id -un)
if [ -f "$job_file" ]; then
    acknowledgment=$(cat "$job_file")
    printf 'H2RUN_JOB_ID=%s\n' "$acknowledgment"
    if [ -z "$known_id" ]; then
        candidate=${acknowledgment%%;*}
        case "$candidate" in
            ''|*[!0-9]*) ;;
            *) known_id=$candidate ;;
        esac
    fi
fi
if rows=$(squeue --local --noheader --user="$owner" --format='%i|%j|%T'); then
    printf 'H2RUN_OK_QUEUE\n'
    printf '%s\n' "$rows" | sed 's/^/H2RUN_QUEUE|/'
fi
set --
if [ -n "$known_id" ]; then
    set -- "--jobs=$known_id"
fi
if rows=$(TZ=UTC sacct --local --noheader --parsable2 --allocations --user="$owner" \
    --starttime="$start" --format='JobID,JobName%80,State%40,Cluster,ExitCode' "$@"); then
    printf 'H2RUN_OK_ACCT\n'
    printf '%s\n' "$rows" | sed 's/^/H2RUN_ACCT|/'
fi
"""


@dataclass(frozen=True)
class JobStatus:
    job_id: str | None
    state: str
    detail: str = ""
    exit_code: str | None = None


@dataclass(frozen=True)
class SchedulerJob:
    state: str
    cluster: str | None
    exit_code: str | None


def _load_record(path: Path, run_id: str) -> dict:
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
    return record


def _jobs(lines: list[str], prefix: str, job_name: str) -> dict[str, SchedulerJob]:
    jobs = {}
    for line in lines:
        if not line.startswith(prefix):
            continue
        fields = [field.strip() for field in line.removeprefix(prefix).split("|")]
        if len(fields) not in (3, 4, 5):
            continue
        job_id, name, state = fields[:3]
        if name == job_name and re.fullmatch(r"[0-9]+", job_id) and state:
            cluster = (fields[3] or None) if len(fields) >= 4 else None
            exit_code = fields[4] if len(fields) == 5 and re.fullmatch(r"[0-9]+:[0-9]+", fields[4]) else None
            jobs[job_id] = SchedulerJob(state, cluster, exit_code)
    return jobs


def job_status(run_id: str) -> JobStatus:
    """Return the scheduler status for a locally recorded run."""
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise SubmissionError("Use the 32-character run ID printed by h2run submit.")

    path = run_directory(run_id) / "submission.json"
    record = _load_record(path, run_id)
    state = record["state"]
    if state in ("staging", "staging_failed"):
        return JobStatus(None, state.upper())

    job_id = record.get("slurm_job_id")
    if state == "submitted" and (not isinstance(job_id, str) or not re.fullmatch(r"[0-9]+", job_id)):
        raise SubmissionError(f"Invalid Slurm job ID in the record for run {run_id}.")

    try:
        created = datetime.fromisoformat(record["created_at"])
    except (KeyError, TypeError, ValueError) as error:
        raise SubmissionError(f"Invalid timestamp in the record for run {run_id}.") from error

    # Include the previous day so clock skew cannot hide a recent submission.
    start = (created - timedelta(days=1)).date().isoformat()
    job_name = record["slurm_job_name"]
    result = run_ssh(_STATUS, run_id, start, job_id or "")
    if result.returncode:
        raise SubmissionError(f"Status lookup failed for run {run_id}. {ssh_error(result)}")

    lines = result.stdout.splitlines()
    queue = _jobs(lines, "H2RUN_QUEUE|", job_name)
    accounting = _jobs(lines, "H2RUN_ACCT|", job_name)
    complete = "H2RUN_OK_QUEUE" in lines and "H2RUN_OK_ACCT" in lines

    if state == "submission_unknown":
        acknowledgment = read_job_id(result.stdout)
        if acknowledgment is not None:
            job_id, cluster = acknowledgment
        elif not complete:
            return JobStatus(None, "SUBMISSION_UNKNOWN", "Scheduler lookup was incomplete.")
        else:
            matches = queue.keys() | accounting.keys()
            if len(matches) != 1:
                detail = "Multiple matching Slurm jobs." if matches else "No matching Slurm job yet."
                return JobStatus(None, "SUBMISSION_UNKNOWN", detail)
            job_id = next(iter(matches))
            cluster = accounting[job_id].cluster if job_id in accounting else None

        current = _load_record(path, run_id)
        if current["state"] == "submission_unknown":
            current.update(state="submitted", slurm_job_id=job_id, slurm_cluster=cluster)
            save_submission_record(path, current)
        else:
            job_id = current.get("slurm_job_id") or job_id

    recorded = accounting.get(job_id)
    job = queue.get(job_id) or recorded
    if job:
        exit_code = recorded.exit_code if recorded and recorded.state == job.state else None
        return JobStatus(job_id, job.state, exit_code=exit_code)
    detail = "Slurm has no status for this job yet." if complete else "Scheduler lookup was incomplete."
    return JobStatus(job_id, "UNKNOWN", detail)
