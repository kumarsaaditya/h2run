#!/bin/bash
#SBATCH --job-name=h2run-smoke
#SBATCH --time=00:05:00
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=512M

set -euo pipefail
cd "${SLURM_SUBMIT_DIR:-$(dirname "${BASH_SOURCE[0]}")}"

# Support submission from the staged repository root or the example directory.
workload=examples/smoke/workload.py
if [[ ! -f "$workload" ]]; then
    workload=workload.py
fi
python3 "$workload" --output results/smoke.json
