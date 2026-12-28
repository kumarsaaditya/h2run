# Reproduce a Hoffman2 result

Can you reproduce one small result using the shared `smoke.h2run` bundle? The job requests one CPU, 512 MB and at most five minutes of compute time. Queue time varies. Use your own authorized Slurm account. You need neither the sender's repository nor their cluster login.

Please note how much hands-on time you spend, how long the queue takes and the first step where you need help. If you stop, the step and error are useful feedback. Keep passwords, account names, keys and sensitive research data private.

## 1. Prepare your laptop

Use Python 3.10 or later, Git, OpenSSH and a working `ssh hoffman2` login. [Set up the SSH alias](https://github.com/kumarsaaditya/h2run#connect-to-hoffman2) if needed. Run `h2 whoami` on the cluster to find your account, then `exit` to return to your laptop.

From the directory containing `smoke.h2run`, install the pilot version from [PyPI](https://pypi.org/project/h2run/0.1.0/) in a virtual environment.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install h2run==0.1.0
h2run --version
```

## 2. Review the experiment offline

Replace `YOUR_ACCOUNT` with your Slurm account. These commands do not submit a job.

```bash
ACCOUNT="YOUR_ACCOUNT"
h2run inspect ./smoke.h2run
h2run inspect ./smoke.h2run --script
h2run replay ./smoke.h2run --account "$ACCOUNT" --dry-run
```

The included smoke script launches `examples/smoke/workload.py` and writes `results/smoke.json`. To review that program without running it, use the following command. A bundle contains executable code. Only run it if you trust its source.

```bash
unzip -p ./smoke.h2run source.tar.gz | tar -xzOf - examples/smoke/workload.py
```

## 3. Submit once and verify

Only the next command requests new cluster work.

```bash
h2run replay ./smoke.h2run --account "$ACCOUNT"
```

Copy the 32-character run ID into the following block. If SSH drops, run `h2run runs` and `h2run status YOUR_RUN_ID` to find the job before trying to submit again.

```bash
REPLAY_ID="YOUR_RUN_ID"
h2run wait "$REPLAY_ID" --timeout 3600 &&
h2run collect "$REPLAY_ID" --output results/smoke.json &&
h2run verify ./smoke.h2run "$REPLAY_ID"
```

A timeout stops local polling. Resume with the same run ID. A successful verification prints `Verification passed.` Both the size and checksum of the result must match the baseline.

## 4. Report the outcome

Please share the CLI version, whether verification passed, whether you needed help and one thing you would improve. Report hands-on minutes separately from time spent waiting for Slurm. If you already use a manual process, mention how long a comparable handoff normally takes.
