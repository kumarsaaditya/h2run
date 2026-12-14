# Investigate a classifier regression

This example trains a nearest-centroid classifier on synthetic data and measures accuracy on one fixed test set. The second run changes both its training split and seed. A controlled replay restores just the training split to test whether that change accounts for the drop in this fixture.

| Run | Training split | Seed | Expected accuracy |
| --- | --- | --- | --- |
| Baseline | `balanced-v1` | 7 | 8 of 8 |
| Changed | `shifted-v1` | 19 | 6 of 8 |
| Controlled replay | `balanced-v1` | 19 | 8 of 8 |

## Run on Hoffman2

From a clean checkout with [Hoffman2 access configured](../../README.md#connect-to-hoffman2), submit both variants. Replace `pi_example` with your account.

```bash
h2run submit examples/classifier/job.slurm --account pi_example --param TRAIN_SPLIT=balanced-v1 --param SEED=7
h2run submit examples/classifier/job.slurm --account pi_example --param TRAIN_SPLIT=shifted-v1 --param SEED=19
```

Use the returned h2run IDs in place of `run-a` and `run-b`. Check that both jobs finished, then collect each result and its observed Python version before saving an investigation plan.

```bash
h2run status run-a
h2run status run-b
h2run collect run-a --metrics results/classifier.json --runtime results/runtime.json
h2run collect run-b --metrics results/classifier.json --runtime results/runtime.json
mkdir -p .h2run
h2run explain run-a run-b --out .h2run/classifier-plan.json
```

Preview a replay that restores `TRAIN_SPLIT` and keeps the later run's seed. After checking the preview, submit it.

```bash
h2run replay run-b --account pi_example --plan .h2run/classifier-plan.json --parameter TRAIN_SPLIT --dry-run
h2run replay run-b --account pi_example --plan .h2run/classifier-plan.json --parameter TRAIN_SPLIT
```

After the replay finishes, collect its results and software versions. Use `h2run diff run-a run-b` to see the accuracy drop. Verify the replay's accuracy and Python version against the baseline, replacing `replay-id` with the new run ID.

```bash
h2run collect replay-id --metrics results/classifier.json --runtime results/runtime.json
h2run verify run-a replay-id --metric accuracy --runtime python
```

## Run the workload locally

The workload uses only the Python standard library. From the repository root, these commands reproduce the three scores without a Slurm account.

```bash
mkdir -p .h2run/classifier
printf '%s\n' '{"TRAIN_SPLIT":"balanced-v1","SEED":"7"}' > .h2run/classifier/baseline-params.json
printf '%s\n' '{"TRAIN_SPLIT":"shifted-v1","SEED":"19"}' > .h2run/classifier/changed-params.json
printf '%s\n' '{"TRAIN_SPLIT":"balanced-v1","SEED":"19"}' > .h2run/classifier/replay-params.json
python3 examples/classifier/workload.py --parameters .h2run/classifier/baseline-params.json --output .h2run/classifier/baseline.json
python3 examples/classifier/workload.py --parameters .h2run/classifier/changed-params.json --output .h2run/classifier/changed.json
python3 examples/classifier/workload.py --parameters .h2run/classifier/replay-params.json --output .h2run/classifier/replay.json
```
