"""Look up and wait for Hoffman2 jobs."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from subprocess import TimeoutExpired
from time import monotonic, sleep

from .submission import (
    SubmissionError,
    load_submission_record,
    read_job_id,
    run_directory,
    run_ssh,
    save_submission_record,
    ssh_error,
)


_FINISHED_STATES = {
    "BOOT_FAIL", "CANCELLED", "COMPLETED", "DEADLINE", "FAILED",
    "NODE_FAIL", "OUT_OF_MEMORY", "TIMEOUT",
}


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

    @property
    def finished(self) -> bool:
        return self.state.split(maxsplit=1)[0] in _FINISHED_STATES


class WaitTimeout(SubmissionError):
    """The wait deadline passed before a final status was observed."""


def job_succeeded(state: str, exit_code: str | None) -> bool:
    return state == "COMPLETED" and exit_code in (None, "0:0")


@dataclass(frozen=True)
class SchedulerJob:
    state: str
    cluster: str | None
    exit_code: str | None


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


def job_status(run_id: str, *, timeout: float | None = None) -> JobStatus:
    """Return the scheduler status for a locally recorded run."""
    record = load_submission_record(run_id)
    path = run_directory(run_id) / "submission.json"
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
    result = run_ssh(_STATUS, run_id, start, job_id or "", timeout=timeout)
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

        current = load_submission_record(run_id)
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


def wait_for_job(
    run_id: str, *, interval: float, timeout: float | None = None,
    on_change: Callable[[JobStatus], None] | None = None,
) -> JobStatus:
    """Poll the recorded run until it reaches a final state or the wait expires."""
    deadline = None if timeout is None else monotonic() + timeout
    previous = None
    while True:
        remaining = None if deadline is None else deadline - monotonic()
        if remaining is not None and remaining <= 0:
            break
        try:
            status = job_status(run_id, timeout=remaining)
        except TimeoutExpired:
            break
        if status != previous and on_change is not None:
            on_change(status)
        if status.finished or status.state == "STAGING_FAILED":
            return status
        previous = status
        delay = interval if deadline is None else min(interval, max(0, deadline - monotonic()))
        sleep(delay)
    raise WaitTimeout(f"Timed out waiting for run {run_id}.")
