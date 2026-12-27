# How h2run reproduces a run

A run has two identifiers. The laptop creates a run ID before it contacts the cluster. Slurm assigns its job ID after accepting a submission. The run ID connects the source snapshot, remote job, collection and any later replays.

```mermaid
flowchart TB
    subgraph laptop["Researcher's laptop"]
        git["Committed Git revision"] -->|snapshot| receipt["Local run receipt"]
        receipt -->|export| bundle[".h2run bundle"]
    end
    subgraph cluster["Hoffman2"]
        stage["Staged source and inputs"] -->|validate and submit| slurm["Slurm job"]
        slurm --> outputs["Output files and runtime report"]
    end
    receipt -->|SSH upload| stage
    slurm -->|job ID and status| receipt
    outputs -->|collect selected files| receipt
    subgraph recipient["Recipient's laptop"]
        review["Inspect script and source"] --> replay["New run linked to parent"]
        replay -->|collect| result["Replay receipt"]
        result --> verify{"Verification checks"}
    end
    bundle -->|share| review
    bundle -->|baseline and criteria| verify
    replay -->|SSH under recipient account| stage
    outputs -->|selected results| result
```

## Recover a job after a disconnect

1. The client creates a receipt in `~/.h2run/runs/<run-id>/`. It stages the archive and checks its digest over SSH.
2. Before requesting `sbatch`, the client saves `submission_unknown`. The remote script creates a submission marker, submits the named job and writes its acknowledgment through an atomic rename.
3. On reconnect, `status` and `wait` look for the acknowledgment. If it is absent, they query both `squeue` and `sacct` for the exact job name. Only a single matching job ID across two successful lookups resolves the uncertainty.
4. A missing, incomplete or ambiguous lookup leaves the run unresolved. These commands never resubmit. An explicit second `submit` creates a new ID and may duplicate the workload.

## What crosses each boundary

| Destination | Sent | Stays behind |
| --- | --- | --- |
| Hoffman2 | Archived committed source, job settings, input paths and submission arguments | Untracked files and local run history |
| Recipient | Archived source, portable receipt, selected result metadata and optional criteria | Local account mapping, collected files and cluster input paths maintained by h2run |
| Optional hosted investigator | Redacted observations and candidate checks, only with `--send` | Source, logs, field names for metrics and parameters, their raw values and run IDs |

The archive includes the entire committed snapshot. A credential or a cluster path embedded in the code can still travel with it. Review the source and use a trusted bundle before running it. Checksums detect changes relative to the receipt. They do not authenticate the author.

## Limits of verification

A replay runs the archived program in the recipient's environment. Input fingerprints cover declared files at staging time. Runtime reports cover only the versions the workload records. A successful verification requires two completed runs and passes only the selected checks. It cannot establish that every dependency, hardware setting or external data source was identical.
