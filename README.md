# h2run

h2run gives each Hoffman2 job a receipt. The goal is to let a labmate see exactly what ran and replay it from the same source and inputs.

The starter CLI creates a local source snapshot from a clean Git commit. It packages the committed files and records the job script and archive checksums in a versioned JSON receipt. The snapshot runs entirely on your laptop.

## Install for development

Use Python 3.10 or later and Git.

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
h2run --help
```

You can also run the CLI without installing it while working in this checkout.

```bash
PYTHONPATH=src python3 -m h2run --help
```

## Create a snapshot

After committing the project files, run this from the repository root.

```bash
mkdir -p .h2run
h2run snapshot examples/smoke/job.slurm --out .h2run/smoke
```

The output directory must be new. It contains `source.tar.gz` and `receipt.json`. Jobs and source come from `HEAD`. Uncommitted changes must be committed before snapshotting.

The self-contained example runs without Slurm as well.

```bash
python3 examples/smoke/workload.py --output .h2run/smoke-result.json
```

## Tests

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

Cluster submission, collection, replay, and the AI investigator are later milestones. See the [Hoffman2 Slurm guide](https://www.hoffman2.idre.ucla.edu/Using-H2/Computing/Computing-Slurm.html) for cluster usage.
