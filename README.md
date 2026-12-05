# h2run

**A receipt for every research run.**

`h2run` is a command-line tool for reproducible research on UCLA's Hoffman2 high-performance compute cluster. Submit a Slurm job from your laptop, capture the source and settings behind its results, and hand a labmate a receipt they can replay after the original repository changes. If two runs produce different results, `h2run explain` suggests a controlled experiment to investigate why.

> This README describes the target release and its planned command-line interface.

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

Connect with `ssh hoffman2` and run `h2 whoami` on the cluster to find your Slurm account. Use that account in the examples below. [UCLA connection guide](https://www.hoffman2.idre.ucla.edu/Using-H2/Connecting/Connecting.html) · [UCLA Slurm guide](https://www.hoffman2.idre.ucla.edu/Using-H2/Computing/Computing-Slurm.html)

## Submit and share a run

Preview the included CPU smoke job from a clean Git checkout. The preview runs locally and prints the source commit, checksums, and Slurm command. See [Slurm's submission reference](https://slurm.schedmd.com/sbatch.html).

```bash
h2run submit examples/smoke/job.slurm --account pi_example --dry-run
```

From a clean Git checkout, submit the included CPU smoke job. Use the h2run ID printed by `submit` in place of `run-a`. Once Slurm reports that the job completed, collect the result and export its receipt.

```bash
h2run submit examples/smoke/job.slurm --account pi_example
h2run status run-a
h2run collect run-a
h2run export run-a --out smoke.h2run
```

Each submission stages the committed source and job script in its own run directory. The receipt connects that snapshot with the Slurm job ID, declared inputs and resource requests, and collected results. If the SSH session drops during submission, `h2run status` checks for the original job. An ambiguous attempt remains marked `submission unknown` until it can be reconciled.

## Replay a shared receipt

Give a labmate the `.h2run` bundle. They can preview the archived job and rerun it under their own Slurm account.

```bash
h2run replay ./smoke.h2run --account pi_labmate --dry-run
h2run replay ./smoke.h2run --account pi_labmate
```

Replay verifies the archived source and declared inputs, then creates a fresh run linked to the original. External data stays in shared storage. If the receiving researcher needs to supply a different path, h2run checks the mapped input against the saved digest or dataset version. For the smoke job, compare the computation checksum in `results/smoke.json` across runs.

## Investigate a changed result

Compare two collected runs with `diff`. It works offline and shows changes to the recorded code, inputs, settings, runtime, and results. Use the optional AI investigator to turn those differences into a proposed experiment.

```bash
h2run diff run-a run-b
h2run explain run-a run-b --out experiment.json
h2run replay run-b --plan experiment.json --dry-run
```

For example, two classifier runs use the same held-out test set, but the second scores lower after the training split and a dependency change. The investigator links to both recorded changes and proposes restoring the original training split while keeping the newer dependency. h2run verifies the evidence references and checks that the proposed plan changes only that variable. After reviewing the plan, submit the rerun yourself and use its result to test the hypothesis.

SSH credentials stay with OpenSSH. Export bundles contain the receipt and the approved source snapshot. If you use a hosted model, `explain` previews the selected receipt fields and log excerpts before sending them.

## What a receipt contains

| Area | Recorded information |
| --- | --- |
| Run identity | Receipt schema version, h2run and Slurm job IDs, timestamps, and parent run ID for a replay. |
| Source and job script | Git commit, source archive checksum, job script path and checksum, and declared arguments. |
| Inputs and settings | Input names and checksums or dataset versions, configuration values, and random seed when declared. |
| Resources and runtime | Requested CPU, memory, wall time, and accelerators, plus the dependency lock and observed runtime versions when available. |
| Results | Job state, exit status, named metrics, and checksums for declared outputs. |

For deterministic workloads, verify a replay with a named output checksum. For stochastic workloads, compare the declared metric using the experiment's chosen tolerance and seeds.

## Development

Run the test suite from the repository root.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
