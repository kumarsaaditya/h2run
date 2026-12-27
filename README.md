# h2run

**A receipt for every research run on UCLA’s Hoffman2 cluster.**

Submit a Slurm job from your laptop, save the exact code and settings, and hand a labmate one `.h2run` file. They can inspect the archived job, replay it under their own account and verify the result after your repository has changed.

[Command guide](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md) · [Architecture diagram](https://github.com/kumarsaaditya/h2run/blob/main/docs/architecture.md) · [Classifier example](https://github.com/kumarsaaditya/h2run/tree/main/examples/classifier) · [Benchmarks](https://github.com/kumarsaaditya/h2run/tree/main/benchmarks)

[![A replay matches the baseline accuracy in h2run](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.png)](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.mp4)

[Watch the 74-second demo](https://raw.githubusercontent.com/kumarsaaditya/h2run/main/docs/demo.mp4) · [Follow the commands](https://github.com/kumarsaaditya/h2run/blob/main/examples/classifier/README.md)

## A regression on Hoffman2

A nearest-centroid classifier got two fewer predictions right after both the training split and the random seed changed. The table shows three completed Hoffman2 jobs on the same eight synthetic examples.

| Run | Training split | Seed | Correct | Accuracy |
| --- | --- | ---: | ---: | ---: |
| Baseline | `balanced-v1` | 7 | 8/8 | 100% |
| Changed | `shifted-v1` | 19 | 6/8 | 75% |
| Controlled replay | `balanced-v1` | 19 | 8/8 | 100% |

`h2run diff` identified both changed settings. The offline investigator suggested testing one change at a time. Restoring only the training split at seed 19 recovered both predictions. `h2run verify` matched the baseline accuracy, counts and Python version exactly. This result describes the included example.

## Install

Use Python 3.10 or later, Git and OpenSSH. The CLI has no third-party Python runtime dependencies. Install from a checkout to get the example jobs.

```bash
git clone https://github.com/kumarsaaditya/h2run.git
cd h2run
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
h2run --version
```

Try a local preview from the clean checkout. It prints the commit, source and script checksums, and proposed Slurm command. A dry run makes no SSH connection.

```bash
h2run submit examples/smoke/job.slurm --account pi_example --dry-run
```

## Connect to Hoffman2

For live jobs, configure your cluster username in `~/.ssh/config` on your laptop.

```sshconfig
Host hoffman2
    HostName hoffman2.oarc.ucla.edu
    User YOUR_HOFFMAN2_USERNAME
```

Connect with `ssh hoffman2`, run `h2 whoami` on Hoffman2 to find your Slurm account, then run `exit`. Run all `h2run` commands on your laptop. Replace `pi_example` with your Slurm account.

[UCLA connection guide](https://www.hoffman2.oarc.ucla.edu/Using-H2/Connecting/Connecting.html) · [Reuse an SSH login](https://github.com/kumarsaaditya/h2run/blob/main/docs/guide.md#reuse-a-login)

## Run the smoke handoff

Already have a bundle? Follow the [recipient instructions](https://github.com/kumarsaaditya/h2run/blob/main/docs/pilot.md) to inspect, replay and verify it.

The included CPU job requests one core, 512 MB and up to five minutes. Submit it once and copy the 32-character **Run ID**.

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

The bundle includes the committed source and a receipt with output checksums. Review the archived code for secrets before sharing it. A recipient with h2run installed can work from any directory. Only replay code from a trusted source.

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

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m h2run.benchmark --suite extended
```

CI builds and installs the wheel on Linux and macOS. Tests use a simulated scheduler and mocked model responses. Neither command needs a cluster account or API key.

[MIT license](https://github.com/kumarsaaditya/h2run/blob/main/LICENSE) · Independent project for Hoffman2 users.
