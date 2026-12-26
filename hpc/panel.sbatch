#!/bin/bash
#SBATCH --job-name=panel
#SBATCH --nodes=2
#SBATCH --ntasks-per-node=4
#SBATCH --cpus-per-task=1
#SBATCH --time=00:15:00
#SBATCH --output=panel-%j.log
set -euo pipefail
cd "$SLURM_SUBMIT_DIR"
: "${REMAP_DSN:?Set the PostgreSQL connection via the job environment}"
: "${REMAP_ROOT:?Set a shared POSIX output directory}"
export OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1
out="$REMAP_ROOT/panel-$SLURM_JOB_ID"
srun --kill-on-bad-exit=1 python -m mpi4py -m hpc.run --postgres --out "$out" --config "${REMAP_CONFIG:-hpc/panel.yaml}"
srun --kill-on-bad-exit=1 python -m mpi4py -m hpc.run --out "$out" --verify
