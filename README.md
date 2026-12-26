# Transactional Remap

[![Serial benchmark](https://github.com/michaelrapoport/transactional-remap/actions/workflows/benchmark.yml/badge.svg)](https://github.com/michaelrapoport/transactional-remap/actions/workflows/benchmark.yml) [![Distributed panel](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml/badge.svg)](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml)

Transactional Remap is a Python benchmark for recovering a coupled fluid–structure simulation when a time step fails. Run it in one process or distribute both meshes across MPI ranks. Both versions preserve the failed iterations so you can inspect what happened and compare the retry with the original attempt.

**Technical whitepaper by Michael Rapoport**

[Adaptive time-step rollback and dual-mode mesh remapping in coupled simulations](docs/whitepaper.md) · [Download PDF](https://raw.githubusercontent.com/michaelrapoport/transactional-remap/main/docs/whitepaper.pdf)

[Serial guide](docs/serial.md) · [MPI and Slurm guide](hpc/README.md) · [Checkpoint architecture](docs/checkpoints.md) · [Configuration](coupling.yaml)

## Reproduce the paper

[Run the complete example](docs/experiments.md) or download **whitepaper-results** from a successful [distributed workflow run](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml). Extract the archive and open `report.html` in a browser. The report works offline.

![Recorded rejection at the first 0.20 s target, with the residual history and panel displacement beside its last accepted state.](docs/replay.png)

The replay starts at the fifth rejected iteration. Move forward one record to see the panel return to the 0.10 s checkpoint and retry at 0.15 s. Switch to **Traction correction** to see where the conservative transfer changed the interpolated load.

The step comparison runs nine configurations. With a maximum final displacement difference of 0.01 relative to the 0.05 s reference, the fewest qualifying iterations were **20**. Relaxing that absolute limit to 0.1 admitted a **17-iteration** run starting at 0.06 s. The comparison measures agreement with a chosen reference. It cannot establish physical accuracy or a wall-clock speedup.

## Choose a run

| Goal | Entry point | Storage and recovery |
|---|---|---|
| Replay the paper and compare step choices | [Experiment runner](reproduce.py) | Serial by default. Add `--mpi` for the restart and large panel. |
| Reproduce the reference trace | [Serial Python](simulate.py) | SQLite and local field files. Automatic rollback within the run. |
| Check distributed results against the reference | [Local MPI](hpc/README.md#run-on-linux) | SQLite and partitioned fields. Restart across jobs with the same rank count. |
| Run a larger panel on a cluster | [Slurm](hpc/README.md#submit-on-slurm) | PostgreSQL and shared files. The example requests eight ranks on two nodes. |

## Quick start

Use Python 3.11 or newer. Clone the project and create a virtual environment.

~~~bash
git clone https://github.com/michaelrapoport/transactional-remap.git
cd transactional-remap
python -m venv .venv
~~~

Activate it with `source .venv/bin/activate` on Linux or macOS, or `.\.venv\Scripts\Activate.ps1` in PowerShell. Run commands from the repository root. Choose a new `--out` directory for each fresh run.

### Full example

For the three serial cases in the paper plus six additional step choices, run the following.

~~~bash
python -m pip install -r requirements.txt
python reproduce.py --out runs/study
~~~

Open `runs/study/report.html`. To include both distributed experiments on Linux with local MPICH, run the following from the same environment.

~~~bash
python -m pip install mpich -r hpc/requirements.txt
python reproduce.py --mpi --out runs/full
~~~

The second command launches three ranks for the restart and four for the large panel. Run it once from a normal shell. For an existing cluster MPI installation, see the [HPC guide](hpc/README.md#submit-on-slurm).

### Serial reference

~~~bash
python -m pip install -r requirements.txt
python simulate.py --out runs/demo
python simulate.py --out runs/demo --verify
python -m unittest -v
~~~

Look for one `ROLLED_BACK` line, a final commit at 0.30 s and a verified checkpoint digest. The [serial guide](docs/serial.md) explains the residuals, YAML controls and SQLite queries.

### Local MPI on Linux

For a workstation without an existing MPI installation, use the following commands in the activated environment. On a managed cluster, [use the site MPI installation](hpc/README.md#submit-on-slurm).

~~~bash
python -m pip install mpich -r hpc/requirements.txt
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/mpi
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/mpi --verify
python -m hpc.compare runs/mpi
~~~

Expect `history rows=23 committed_time=0.30 complete=True`. The final command runs a fresh serial simulation and compares pressure, displacement, traction, residuals and decisions at every iteration. Use it on small cases because it gathers full fields into one process.

## Why 0.20 seconds appears twice

The fluid model applies pressure at 128 nodes. The panel returns displacement at 80 nodes. Pressure transfer preserves the integrated load, while displacement transfer interpolates local motion without global rescaling.

![The second attempt stalls above the dotted tolerance. Four smaller steps then converge.](trace.png)

The plot follows execution order. Each dot is a coupling iteration, and the dotted line marks the residual tolerance of 1e-4.

| Target time | Step | Iterations | Final residual | Decision |
|---|---:|---:|---:|---|
| 0.10 s | 0.10 s | 5 | 6.1479e-06 | Commit the first checkpoint after initialization |
| 0.20 s | 0.10 s | 5 | 4.6346e-01 | Restore 0.10 s after the injected shock |
| 0.15 s | 0.05 s | 3 | 3.5833e-05 | Accept the smaller step |
| 0.20 s | 0.05 s | 3 | 2.1898e-05 | Reach the original target |
| 0.25 s | 0.05 s | 3 | 2.1697e-05 | Keep the reduced step |
| 0.30 s | 0.05 s | 3 | 2.1492e-05 | Finish the run |

The default run records **23 rows** including the seed. Six rows are committed checkpoints, five belong to the rejected attempt and twelve retain intermediate estimates. [Inspect the records](docs/checkpoints.md#inspect-a-run) or [pause and resume after the rejection](hpc/README.md#test-restart-after-rollback).

## Validation and scope

The [distributed tests](.github/workflows/mpi.yml) exercise PostgreSQL restart, SQLite, serial equivalence and detection of damaged field files. A separate four-rank run on one machine completed the [larger panel](hpc/panel.yaml) with 131,073 fluid nodes and 81,921 structural nodes.

This is a synthetic 1D coupling benchmark. The Slurm script is a deployment example. Multi-node scaling, RDMA performance and 3D physical accuracy remain unmeasured.
