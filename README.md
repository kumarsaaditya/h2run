# h2run

[![PyPI version](https://img.shields.io/pypi/v/h2run.svg)](https://pypi.org/project/h2run/)
[![CI on main](https://github.com/kumarsaaditya/h2run/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/kumarsaaditya/h2run/actions/workflows/ci.yml)
[![MIT license](https://img.shields.io/github/license/kumarsaaditya/h2run.svg)](https://github.com/kumarsaaditya/h2run/blob/main/LICENSE)

**A receipt for every research run on UCLA’s Hoffman2 cluster.**

Submit a Slurm job from your laptop and share a single `.h2run` file. A labmate can inspect the archived code and settings, replay the job under their own account and verify the result even after the repository changes.

[Command guide](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md) · [Architecture diagram](https://github.com/kumarsaaditya/h2run/blob/main/docs/architecture.md) · [Classifier example](https://github.com/kumarsaaditya/h2run/tree/main/examples/classifier) · [Benchmarks](https://github.com/kumarsaaditya/h2run/tree/main/benchmarks)

## Install

Install [h2run from PyPI](https://pypi.org/project/h2run/) on your laptop with Python 3.10 or later. The CLI has no third-party Python runtime dependencies.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install h2run
h2run --version
```

Already have a `.h2run` file? [Inspect, replay and verify the shared run](https://github.com/kumarsaaditya/h2run/blob/main/docs/pilot.md) without cloning the repository.

To see how h2run investigates differences between runs, try `python -m h2run.benchmark`. It evaluates seven synthetic cases offline without a cluster account or API key.

## A regression on Hoffman2

A nearest-centroid classifier dropped from 100% to 75% accuracy on eight synthetic examples. Both the training split and the random seed had changed. A third run on Hoffman2 tested what happened when we restored only the split.

| Run | Training split | Seed | Correct | Accuracy |
| --- | --- | ---: | ---: | ---: |
| Baseline | `balanced-v1` | 7 | 8/8 | 100% |
| Changed | `shifted-v1` | 19 | 6/8 | 75% |
| Controlled replay | `balanced-v1` | 19 | 8/8 | 100% |

`h2run diff` identified both changes. `h2run explain` suggested testing one at a time. Restoring the original split at seed 19 recovered both predictions, and `h2run verify` confirmed that accuracy, counts and Python version matched the baseline.

[![A replay matches the baseline accuracy in h2run](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.png)](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.mp4)

[Watch the 74-second demo](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.mp4) · [Follow the commands](https://github.com/kumarsaaditya/h2run/blob/main/examples/classifier/README.md)

## Preview a job locally

The example jobs live in the Git repository. With your virtual environment active, clone the repository and preview the smoke job.

```bash
git clone https://github.com/kumarsaaditya/h2run.git
cd h2run
h2run submit examples/smoke/job.slurm --account pi_example --dry-run
```

The dry run prints the Git commit, source and script checksums, and proposed Slurm command. It makes no SSH connection.

## Connect to Hoffman2

For live jobs, you need OpenSSH and a Hoffman2 account. Configure your cluster username in `~/.ssh/config` on your laptop.

```sshconfig
Host hoffman2
    HostName hoffman2.oarc.ucla.edu
    User YOUR_HOFFMAN2_USERNAME
```

Connect with `ssh hoffman2`, run `h2 whoami` on Hoffman2 to find your Slurm account, then run `exit`. Run all `h2run` commands on your laptop. Replace `pi_example` with your Slurm account.

[UCLA connection guide](https://www.hoffman2.oarc.ucla.edu/Using-H2/Connecting/Connecting.html) · [Reuse an SSH login](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md#reuse-a-login)

## Run the smoke handoff

### Submit and export

From the clean checkout, submit the smoke job once and copy the 32-character **Run ID**. The job requests one CPU core, 512 MB and up to five minutes.

```bash
h2run submit examples/smoke/job.slurm --account pi_example
```

Replace `RUN_ID` with that ID. If SSH drops during submission, check `h2run runs` and `h2run status RUN_ID` before submitting anything else.

```bash
h2run wait RUN_ID --timeout 3600 &&
h2run collect RUN_ID --output results/smoke.json &&
mkdir -p .h2run &&
h2run export RUN_ID --out .h2run/smoke.h2run --criteria examples/smoke/verification.json
```

The bundle includes the committed source and a receipt with output checksums. Review the archived code for secrets before sharing `.h2run/smoke.h2run`. For jobs with [external inputs](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md#pin-external-input-files), share those files separately.

### Replay and verify

Run these commands from the directory containing `smoke.h2run`. For the export above, run `cd .h2run` first. Only replay code from a trusted source.

```bash
h2run inspect ./smoke.h2run --script
h2run replay ./smoke.h2run --account pi_example --dry-run
```

After review, submit the replay once.

```bash
h2run replay ./smoke.h2run --account pi_example
```

Use the new run ID in place of `REPLAY_ID`.

```bash
h2run wait REPLAY_ID --timeout 3600 &&
h2run collect REPLAY_ID --output results/smoke.json &&
h2run verify ./smoke.h2run REPLAY_ID
```

A passing check means both jobs completed successfully and the bytes recorded for `results/smoke.json` match in size and SHA-256. For stochastic workloads, [define tolerances for named metrics](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md#share-verification-criteria).

## Investigate a difference

```bash
h2run diff BEFORE_ID AFTER_ID
h2run explain BEFORE_ID AFTER_ID
h2run lineage REPLAY_ID
```

These commands work offline. Optionally, `explain --model MODEL_ID` previews a redacted request. Adding `--send` makes a paid OpenAI API call to rank the candidate checks. Review the [request contents](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md#use-the-hosted-investigator) before enabling it.

## Development

Run the tests and extended benchmark from the repository root.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m h2run.benchmark --suite extended
```

CI builds and installs the wheel on Linux and macOS. Tests use a simulated scheduler and mocked model responses. Neither command needs a cluster account or API key.

[MIT license](https://github.com/kumarsaaditya/h2run/blob/main/LICENSE) · Independent project for Hoffman2 users.
