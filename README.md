# h2run

Source snapshots and run receipts for research on UCLA's Hoffman2 cluster.

`h2run` packages the committed source for a Slurm job and records which Git revision it came from. Share the archive and receipt so a labmate can verify the exact source and job script.

## Quickstart

Requires Python 3.10 or later and Git.

```bash
git clone https://github.com/kumarsaaditya/h2run.git
cd h2run
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
```

Create a snapshot of the included smoke job.

```bash
mkdir -p .h2run
h2run snapshot examples/smoke/job.slurm --out .h2run/smoke
cat .h2run/smoke/receipt.json
```

Run `h2run snapshot JOB_SCRIPT --out DIRECTORY` from a clean Git checkout with a committed job script. The output directory must be new and its parent must already exist.

## Snapshot output

| File | Contents |
| --- | --- |
| `source.tar.gz` | Source archive generated from the repository's `HEAD` commit. |
| `receipt.json` | Receipt schema version, Git commit, repository-relative job script path, and SHA-256 checksums for the archive and archived job script. |

## Development

Run the tests from the repository root.

```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

The example workload can also run directly with Python.

```bash
python3 examples/smoke/workload.py --output .h2run/smoke-result.json
```

## Project status

Snapshot creation runs locally. Slurm submission, replay from a receipt, and AI-assisted investigation of changed results are planned. [UCLA Hoffman2 Slurm guide](https://www.hoffman2.idre.ucla.edu/Using-H2/Computing/Computing-Slurm.html)
