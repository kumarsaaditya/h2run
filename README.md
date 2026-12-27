# h2run

**A receipt for every research run.**

`h2run` is a command-line tool for reproducible research on UCLA's Hoffman2 high-performance compute cluster. Submit a Slurm job from your laptop, capture the source and settings behind its results, and hand a labmate a receipt they can replay after the original repository changes. If two runs produce different results, `h2run explain` suggests a controlled experiment to investigate why.

Give this project a ⭐ if its interesting and to support development! :)

> Local snapshots, submission previews, Hoffman2 submission, status checks, output collection, receipt export, bundle replay, offline comparison, and optional model-assisted investigation are available.

## Install

Requires Python 3.10 or later, Git, and OpenSSH. Cluster commands also require an active Hoffman2 login and access to a Slurm account.

```bash
git clone https://github.com/kumarsaaditya/h2run.git
cd h2run
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

## Connect to Hoffman2

Set up the `hoffman2` host in `~/.ssh/config` with your cluster username.

```sshconfig
Host hoffman2
    HostName hoffman2.oarc.ucla.edu
    User YOUR_HOFFMAN2_USERNAME
```

Connect with `ssh hoffman2` and run `h2 whoami` on the cluster to find your Slurm account. Run `exit` to return to your laptop. Replace `pi_example` with your account in the examples below. [UCLA connection guide](https://www.hoffman2.oarc.ucla.edu/Using-H2/Connecting/Connecting.html) · [UCLA Slurm guide](https://www.hoffman2.oarc.ucla.edu/Using-H2/Computing/Computing-Slurm.html)

### Reuse a login

Submitting or collecting a job can open multiple SSH connections. On your own Mac or Linux laptop, you can add these lines inside the existing `Host hoffman2` block in `~/.ssh/config`. Keep the socket in a private directory such as `~/.ssh` with permissions `700`.

```sshconfig
    ControlMaster auto
    ControlPath ~/.ssh/h2-%C
    ControlPersist 10m
```

Run `ssh hoffman2 true` to authenticate, then `ssh -O check hoffman2` to confirm the connection is open. Other processes running as your local user can reuse this login. [OpenSSH](https://man.openbsd.org/ssh_config#ControlMaster) closes the connection after ten idle minutes. To close it sooner, finish any active transfers and run `ssh -O exit hoffman2`. Remove the three settings to disable reuse.

[How h2run works](docs/architecture.md)

## Submit and share a run

Preview the included CPU smoke job from a clean Git checkout. The preview runs locally and prints the source commit, checksums, and Slurm command. See [Slurm's submission reference](https://slurm.schedmd.com/sbatch.html).

```bash
h2run submit examples/smoke/job.slurm --account pi_example --dry-run
```

From a clean Git checkout, submit the included CPU smoke job. `submit` prints the h2run ID and the Slurm job ID.

```bash
h2run submit examples/smoke/job.slurm --account pi_example
```

h2run verifies the archive checksum on Hoffman2 before submitting from the staged source directory. It stores the source receipt and submission state under `~/.h2run/runs/<run-id>/` on your laptop. The same path on Hoffman2 holds the staged source and the scheduler's acknowledgment. Slurm names each job `h2run-<run-id>` so you can find it by run ID.

### Record experiment parameters

Use a separate `--param NAME=VALUE` for each setting.

```bash
h2run submit examples/smoke/job.slurm --account pi_example --param SEED=42 --param TRAIN_SPLIT=v1
```

h2run writes the settings as strings in `parameters.json`, beside the staged source directory on Hoffman2. Read that file from your batch job to use the settings in your workload. For example, a Python entry point can load the seed like this.

```python
import json
import os
from pathlib import Path

path = Path(os.environ["SLURM_SUBMIT_DIR"]).parent / "parameters.json"
settings = json.loads(path.read_text())
seed = int(settings.get("SEED", "42"))
```

Use parameters for shareable configuration values. They appear in local receipts and exported bundles. Use your existing credential mechanism for secrets.

### Pin external input files

Declare small, versioned files already on Hoffman2 with a separate `--input NAME=PATH` for each absolute path. h2run reads each file on the cluster before submitting the job and records its SHA-256 checksum.

```bash
h2run submit job.slurm --account pi_example --input TRAINING=/cluster/project/training-v1.json
```

The staged run's `inputs.json` maps each name to its cluster path. Have your workload read it from the parent of `SLURM_SUBMIT_DIR`, alongside `parameters.json`. Keep those files immutable through job completion. h2run checks them during staging and the job reads them from their declared locations.

The exported receipt contains the input names and checksums. A labmate supplies their own paths to the same bytes when replaying.

```bash
h2run replay ./experiment.h2run --account pi_labmate --input TRAINING=/cluster/shared/training-v1.json
```

Replay requires a path for each original input and stops before Slurm submission if a file is missing or has a different checksum. A dry run shows the expected checksums and proposed paths offline.

## Check a run

Use `runs` to find local run IDs, newest first. It shows the saved submission state, the last collected outcome, and the parent run for a replay.

```bash
h2run runs
h2run runs --json
```

The command reads local receipts offline. If a record is unreadable, it shows the other runs and returns status 1. The JSON report includes those errors under `unreadable_runs`.

Use the h2run ID from `submit` to see whether the job is queued, running, or finished. If SSH dropped during submission, `status` checks the remote acknowledgment, queue, and accounting records for the original job ID. When the lookup is inconclusive, the run stays `SUBMISSION_UNKNOWN` so you can check again after Slurm accounting catches up. [Slurm queue reference](https://slurm.schedmd.com/squeue.html) · [Slurm accounting reference](https://slurm.schedmd.com/sacct.html)

```bash
h2run status run-a
```

If a submission ends with an unknown outcome, keep the printed run ID. Use `h2run runs` to recover the ID after a terminal interruption. Check the same ID with `status` or `wait` after reconnecting. Neither command submits a job. Running `submit` again creates a fresh run and may duplicate work. If several jobs match, verify their IDs with the scheduler before taking further action.

Use `wait` in a replay script when the next step depends on successful job completion.

```bash
h2run wait replay-id --timeout 3600
```

The default interval is 30 seconds. Use `--interval` to set a different interval in seconds. The command prints status changes and returns 0 for a successful job, 1 for a failed job or lookup error, and 124 when the optional timeout expires. You can resume waiting for the same run after a timeout or interruption. [Slurm job states](https://slurm.schedmd.com/job_state_codes.html)

## Collect job outputs

After Slurm reports a finished state, collect the files you want to keep. Replace `run-a` and `12345` with the h2run and Slurm IDs from `submit`.

```bash
h2run collect run-a --output results/smoke.json --output slurm-12345.out
```

Without `--output`, h2run retrieves Slurm's default `slurm-<job-id>.out` log. For regular files, use a separate `--output` for each file, with paths relative to the staged source directory. [Slurm output options](https://slurm.schedmd.com/sbatch.html)

`collect` prints the path to `collection.json`. The receipt records the Slurm state and exit code when available, plus the size and SHA-256 checksum of every downloaded file. The files are stored in the receipt's sibling `files/` directory. Each successful collection has its own directory beneath `~/.h2run/runs/<run-id>/collections/`.

### Collect named metrics

Use `--metrics PATH` for a JSON result file with a top-level `metrics` object of named finite numbers. The file is collected automatically. Add `--output` for any other files to keep.

```bash
h2run collect run-a --metrics results/classifier.json
```

For example, a result file may contain `{"metrics":{"accuracy":0.75,"correct":6}}`. The collection receipt records the values and their source file. Exported receipts carry the same values so a labmate can compare them offline.

### Record software versions

Have your workload write a JSON file with a `runtime` object such as `{"runtime":{"python":"3.11.8","numpy":"2.0.0"}}`. The classifier writes the Python version and implementation from inside the job. Collect the file alongside the results.

```bash
h2run collect run-a --metrics results/classifier.json --runtime results/runtime.json
```

Use version strings you can share, since they appear in exported receipts. `h2run diff` reports which versions changed. If a version and an outcome both changed, `h2run explain` can suggest retesting with the earlier version. Replays use the software available to the job on Hoffman2.

## Export a shareable receipt

Create a `.h2run` bundle from a locally saved run.

```bash
h2run export run-a --out smoke.h2run
```

Export works offline and verifies the saved source archive and job script checksums before writing the bundle. The bundle is a ZIP with two entries:

| Entry | Contents |
| --- | --- |
| `receipt.json` | Git revision, job script path, SHA-256 hashes, declared input fingerprints, Slurm job identity, collected results metadata, and optional verification criteria. |
| `source.tar.gz` | The saved source snapshot used for submission. |

Output files, raw logs, local path mappings, and the original Slurm account stay with the local run. The bundle records the selected output hashes so a labmate can compare them with a replay.

## Inspect a receipt

Use `inspect` with a saved run ID or a `.h2run` bundle. The summary shows the archived job, declared inputs, collected results, and any bundled verification criteria. Use `--json` to read the full portable receipt.

```bash
h2run inspect ./smoke.h2run
h2run inspect ./smoke.h2run --script
```

`--script` verifies the saved source and job script checksums before showing the archived script. It runs offline and displays control characters as escapes.

## Replay a shared receipt

Give a labmate the `.h2run` bundle. They can preview the archived job and rerun it under their own Slurm account.

```bash
h2run replay ./smoke.h2run --account pi_labmate --dry-run
h2run replay ./smoke.h2run --account pi_labmate
```

During a dry run, h2run verifies the source and job script checksums, then prints the original run ID, Git revision, and Slurm command. Replay uses the archived source and recorded parameters from the bundle and assigns a fresh run ID linked to the original. It can run from any directory.

Review the archived Slurm script with `h2run inspect --script` before submitting it. If the script reads external data, make those inputs available at the paths it expects on Hoffman2.

### Run the smoke handoff

From a clean checkout, submit the smoke job under your Slurm account. Collect its result and export the baseline with the included exact-output check.

```bash
baseline=$(h2run submit examples/smoke/job.slurm --account pi_example --json) &&
baseline_id=$(printf '%s\n' "$baseline" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])') &&
h2run wait "$baseline_id" --timeout 3600 &&
h2run collect "$baseline_id" --output results/smoke.json &&
mkdir -p .h2run &&
h2run export "$baseline_id" --out .h2run/smoke.h2run --criteria examples/smoke/verification.json
```

Share `.h2run/smoke.h2run` with your labmate. From the directory where they saved the bundle, they can submit under their own account and verify the result using the bundled check.

```bash
submission=$(h2run replay ./smoke.h2run --account pi_labmate --json) &&
replay_id=$(printf '%s\n' "$submission" | python3 -c 'import json, sys; print(json.load(sys.stdin)["run_id"])') &&
h2run wait "$replay_id" --timeout 3600 &&
h2run collect "$replay_id" --output results/smoke.json &&
h2run verify ./smoke.h2run "$replay_id" --json
```

`verify` reports `"verified": true` when the collected result matches the bundled checksum and size. For a pilot, record how long the replay took and which steps needed help.

Use `--json` with `submit` or `replay` to get the confirmed `run_id` and `slurm_job_id` as strings. Add `--dry-run` to preview the Slurm arguments and settings as JSON.

### Verify a replay

Collect the same results from each run, then use `verify` to check the recorded outputs offline. For the smoke job, collect `results/smoke.json` before exporting the original and again after the replay finishes. Replace `replay-id` with the new run ID.

```bash
h2run verify ./smoke.h2run replay-id --output results/smoke.json
h2run verify baseline-id replay-id --metric accuracy --atol 0.01 --json
```

Use `--output` to require the same recorded SHA-256 checksum and file size. Use `--metric` to check a named result, with exact equality by default. An optional `--atol` sets the maximum absolute difference for each selected metric. Both arguments can be saved run IDs or exported bundles.

Add `--input NAME` to require an exact match for a declared input checksum and `--runtime NAME` to require an exact match for a collected software version. At least one result check is required. Repeat any selector to check several names or paths.

```bash
h2run verify baseline-id replay-id --metric accuracy --input TRAINING --runtime python
```

Verification exits with status 0 when both jobs completed successfully and all selected checks pass. A mismatch, missing evidence, or comparison against the same run gives status 1. The JSON report includes the collection IDs, recorded values, and the tolerance as a decimal string.

### Share verification criteria

Save the checks in `verification.json`. A criteria file can give each metric its own maximum absolute difference. For a classifier replay, you might allow accuracy to differ by 0.01 while requiring the same test-set size and Python version.

```json
{
  "schema_version": 1,
  "metrics": {"accuracy": "0.01", "examples": "0"},
  "runtime": ["python"]
}
```

```bash
h2run export baseline-id --out baseline.h2run --criteria verification.json
h2run verify ./baseline.h2run replay-id --json
```

An export with criteria requires a successful baseline collection that contains all selected evidence. Share the resulting bundle with a labmate. Running `verify` without check options uses the criteria embedded in the baseline bundle. For criteria kept in a separate file, pass `--criteria verification.json` to `verify`.

Use decimal strings for tolerances, with `"0"` for an exact match. The optional `outputs`, `inputs`, and `runtime` arrays use the same paths and names as the corresponding flags. Include at least one output or metric check. The JSON report lists the applied tolerances under `metric_tolerances` when using a criteria file or bundled criteria.

### Test one parameter change

An investigation plan that recommends inspecting parameter changes can drive a controlled replay. Pass the after run ID or its bundle, and preview the change before submitting.

```bash
h2run explain run-a run-b --out experiment.json
h2run replay run-b --account pi_example --plan experiment.json --dry-run
h2run replay run-b --account pi_example --plan experiment.json
```

When a plan cites several changed parameters, add `--parameter NAME` to choose one. To use a shared plan without the earlier run saved locally, pass its bundle with `--before ./earlier.h2run`.

h2run checks both receipts against the saved comparison. It restores the selected parameter to its earlier value or removes it if it was absent, using the after run's archived source and other recorded parameters. The new receipt records the applied change and links to the after run.

### Trace a replay's lineage

`lineage` shows the selected run followed by its recorded parents. Each entry includes collected metrics when available. For a controlled replay, it also shows the parameter change and which run supplied the earlier value.

```bash
h2run lineage replay-id
h2run lineage ./replay.h2run --ancestor ./parent.h2run --json
```

Lineage runs offline. Repeat `--ancestor` to provide shared receipts from other machines. If a parent receipt is unavailable, the command shows the chain it could trace. The JSON report records the missing ID under `missing_parent_run_id`.

## Classifier regression demo

The [classifier example](examples/classifier/README.md) uses a fixed test set to show a reproducible accuracy drop. Submit both variants, generate an investigation plan, then replay with one parameter restored and compare the three results. The example also runs locally with the Python standard library.

## Compare two runs

Use local run IDs, exported bundles, or one of each.

```bash
h2run diff run-a run-b
h2run diff ./smoke.h2run run-b --json
```

The comparison runs offline and reads the saved receipts. It reports changes to the Git revision, job script, source checksums, declared inputs, named parameters, and submission state. When both receipts have a collection, it also compares the recorded Slurm state, exit code, named metrics, software versions, and artifact sizes and hashes by path. An artifact listed on only one side was collected on that side. If one receipt has no collection, h2run reports that gap separately.

`--json` emits a versioned report with before and after run IDs, collection IDs when available, and an ordered list of changed field paths and values.

## Investigate a changed result

Use `explain` with local run IDs, exported bundles, or one of each.

```bash
h2run explain run-a run-b
h2run explain ./smoke.h2run run-b --out experiment.json
```

By default, the investigator runs offline and uses rules to suggest the next check. It asks for matching results when the collections are incomplete. When an outcome changes, it checks for changes in source, declared inputs, observed software versions, and parameters. A parameter change can lead to a one-parameter replay. If only file sizes or checksums change, inspect the files first. A changing timestamp in a log can alter its checksum. If a metric changes with the same recorded configuration, repeat the later run to see whether the change recurs.

`--out` saves a versioned investigation plan with the complete comparison and evidence pointers.

### Use the hosted investigator

Choose an OpenAI model that supports Structured Outputs and replace `MODEL_ID` with its identifier. The first command prints the exact request locally. To send it, set `OPENAI_API_KEY` in your environment and run the second command. [OpenAI Structured Outputs guide](https://developers.openai.com/api/docs/guides/structured-outputs)

```bash
h2run explain run-a run-b --model MODEL_ID
h2run explain run-a run-b --model MODEL_ID --send --out experiment.json
```

The request contains eligible follow-up checks and up to 32 selected evidence references. It uses redacted receipt fields such as artifact sizes, scheduler states, and whether checksums changed. For parameter, input, and software version changes, it shows whether a value was present on each side. For metric changes, it shows presence and direction. Names and values for those fields stay out of hosted requests. Source files, raw logs, file names, run IDs, and checksum values stay local. When the receipts point to no follow-up, h2run returns the offline finding.

h2run checks that the selected follow-up is eligible and cites the required evidence fields. The saved plan records the model's rationale for review. Plans that cite a parameter change can be used for controlled replay.

If a request fails, `h2run` prints the HTTP status and a hint for recognized errors. An HTTP 429 can indicate a temporary rate limit, depleted credits or a spending limit. Check the [API error guide](https://developers.openai.com/api/docs/guides/error-codes) before retrying. The CLI never automatically retries a paid call. Omit `--model` and `--send` to continue offline.

The [investigator benchmark](benchmarks/README.md) scores the offline rules and optional model on the same synthetic cases.

## What a receipt contains

| Area | Recorded information |
| --- | --- |
| Run identity | Receipt schema version, h2run and Slurm job IDs, timestamps, and parent run ID for a replay. |
| Source and job script | Git commit, source archive checksum, job script path and checksum, and declared arguments. |
| Inputs and settings | Named parameters such as random seeds, plus SHA-256 fingerprints for declared external files. |
| Resources and runtime | Archived Slurm directives and any committed lockfile, plus workload-reported software versions when collected. |
| Results | Job state, exit status, named metrics, and checksums for declared outputs. |

For deterministic workloads, verify a replay with a named output checksum. For stochastic workloads, compare the declared metric using the experiment's chosen tolerance and seeds.

## Development

Run the test suite from the repository root.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

GitHub Actions builds and installs the wheel on Linux and macOS. The test suite includes the one-bundle smoke handoff with simulated Slurm.
