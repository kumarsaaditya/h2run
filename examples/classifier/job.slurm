#!/bin/bash
#SBATCH --job-name=h2run-classifier
#SBATCH --time=00:05:00
#SBATCH --ntasks=1
#SBATCH --cpus-per-task=1
#SBATCH --mem=512M

set -euo pipefail
cd "${SLURM_SUBMIT_DIR:-$(dirname "${BASH_SOURCE[0]}")}"

workload=examples/classifier/workload.py
if [[ ! -f "$workload" ]]; then
    workload=workload.py
fi
arguments=(--output results/classifier.json --runtime-output results/runtime.json)
if [[ -f ../parameters.json ]]; then
    arguments+=(--parameters ../parameters.json)
fi
python3 "$workload" "${arguments[@]}"
