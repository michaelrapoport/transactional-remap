# Distributed panel benchmark

[Overview](../README.md) · [Whitepaper by Michael Rapoport](../docs/whitepaper.md) · [Checkpoint architecture](../docs/checkpoints.md) · [Serial reference](../docs/serial.md)

Each MPI rank advances part of the fluid mesh and part of the structural mesh. Rank zero manages the SQL transaction. Arrays stay partitioned during computation, checkpoint and restore.

## Run on Linux

From the repository root with Python 3.11+ in a fresh environment, install the local MPICH distribution. If your cluster already provides MPI, follow the Slurm instructions below instead.

~~~bash
python -m venv .venv
source .venv/bin/activate
python -m pip install mpich -r hpc/requirements.txt
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/first
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/first --verify
python -m hpc.compare runs/first
~~~

The default [128/80 configuration](../coupling.yaml) produces 23 records including the seed. Look for one rejected 0.20 s attempt, a 0.15 s retry and a final `committed_time=0.30` with `complete=True`. The comparison command reconstructs every field and runs the serial reference, so reserve it for small cases.

### Run the complete study

After installing the dependencies, launch `python reproduce.py --mpi --out runs/full` from a single shell. The wrapper calls `mpiexec` itself and requires capacity for four ranks. It runs nine serial cases, interrupts the small MPI example at an attempt boundary, verifies the pause, resumes, compares the fields and runs the larger panel. For PostgreSQL, configure `REMAP_DSN` and add `--postgres`. The serial reference always uses SQLite.

Verification recomputes the displacement residual from the local chunks and global norms. At each first iteration the comparison starts from the last committed displacement, even after a rejection. Use this command to export a separate [audit](../docs/experiments.md#output-files) for the first example.

~~~bash
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/first --verify --audit runs/first-audit.json
~~~

### Test restart after rollback

~~~bash
mpiexec -n 4 python -m mpi4py -m hpc.run --out runs/restart --stop-after 2
mpiexec -n 4 python -m mpi4py -m hpc.run --out runs/restart --resume
mpiexec -n 4 python -m mpi4py -m hpc.run --out runs/restart --verify
~~~

The first command exits after recording the five rejected iterations. The next job reloads the 0.10 s checkpoint and recovers the proposed 0.05 s step from the rejected attempt. An interrupted job can retry an unfinished attempt after the database rolls back the disconnected writer.

Keep the original rank count, run directory and database. Only one job may write to a run at a time. The MPI Python launcher shown above aborts the job on an uncaught rank error. Relaunch after the previous job ends. If the seed never committed, use a fresh directory.

### Run the larger panel locally

Use the same Linux environment as the small example. The following commands use SQLite and four ranks. The mesh sizes deliberately leave uneven partitions.

~~~bash
mpiexec -n 4 python -m mpi4py -m hpc.run --out runs/panel --config hpc/panel.yaml
mpiexec -n 4 python -m mpi4py -m hpc.run --out runs/panel --verify
~~~

### Select PostgreSQL

With a configured libpq service named remap, the following example exercises the same backend as the Slurm job. Keep the connection available for subsequent verification, comparison and restart.

~~~bash
export REMAP_DSN='service=remap'
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/pg --postgres
mpiexec -n 3 python -m mpi4py -m hpc.run --out runs/pg --verify
python -m hpc.compare runs/pg
~~~

## Submit on Slurm

1. Load the site Python and MPI modules and activate a shared environment. Use the site's mpi4py build or compile against the loaded MPI as shown below. Avoid mixing a bundled MPICH runtime with a different launcher.
2. Choose shared POSIX storage supporting hard links and read-after-close visibility. Every rank needs the same checkout, environment and output path.
3. Supply PostgreSQL settings through the job environment. Rank zero needs a writable schema and permission to create or use the `mpi_iterations` table. The example assumes a configured libpq service named remap. Keep credentials in a site-managed password file or secret store.
4. Review the account, partition, task count and launch settings in [panel.sbatch](panel.sbatch). The script assumes `srun` can launch your MPI build across nodes. Some sites require a specific MPI plugin or their own launcher.

~~~bash
MPICC=mpicc python -m pip install --no-binary=mpi4py --no-cache-dir -r hpc/requirements.txt
export REMAP_ROOT=/shared/scratch/$USER/remap
export REMAP_DSN='service=remap'
sbatch hpc/panel.sbatch
~~~

The job requests four ranks on each of two nodes, one CPU per rank and 15 minutes. The default [panel.yaml](panel.yaml) uses 131,073 fluid and 81,921 structural nodes. Set `REMAP_CONFIG` to another YAML path before submission to change the mesh or time controls. Both meshes need at least one node per rank.

Find the run in `$REMAP_ROOT/panel-<job-id>` and logs in `panel-<job-id>.log`. To resume in a new allocation, use the original task count and directory with `srun --kill-on-bad-exit=1 python -m mpi4py -m hpc.run --out /path/to/original --resume`. The submission script always starts a fresh run.

## Communication and storage

| Phase | Mechanism |
|---|---|
| Partition | [mesh.py](mesh.py) assigns contiguous node ranges independently on each mesh. Integer bounds handle uneven divisions. |
| Exchange | Each target node needs two source neighbors. Ranks exchange requested indices once, then use typed MPI Alltoallv buffers for the requested values. |
| Reduce | Global sums provide the signed trapezoidal integral and relative L2 displacement residual. The conservative operator uses separate sign integrals when the target integral nearly cancels. |
| Save | Each rank writes little-endian float64 pressure, displacement and traction chunks. Rank zero gathers digest strings and stores an ordered manifest. |
| Decide | [storage.py](storage.py) records candidates and resolves each attempt in one SQL transaction. Rank zero broadcasts the checkpoint key after commit. |
| Recover | The leader scatters manifest entries. Each rank reads, hashes and checks the sizes of its local fields. Physical time advances only on convergence. |

`--postgres` selects PostgreSQL with serializable isolation at creation. Omit it for local SQLite. The backend is recorded in `run.json` with the run ID, rank count and YAML. The local journal is `mpi.sqlite`. PostgreSQL users should retain the corresponding rows when archiving `run.json` and `chunks/`.

~~~sql
SELECT attempt, k, target, dt, residual, status
FROM mpi_iterations
WHERE run_id = 'replace-with-run-id'
ORDER BY attempt, k;
~~~

Verification checks the ledger chain and all referenced chunks, including rejected candidates. Resume checks the chain and loads the latest committed fields. A valid partial run can pass verification. Check `complete` separately. The chain cannot detect removal of a valid suffix without an external record. SQL and the filesystem have separate failure boundaries. Interrupted writes can leave orphan chunks. Restore any missing or corrupt referenced chunk from backup.

## Measurements and limits

A four-rank MPICH run on one Linux host under WSL used the larger panel, completed 22 iterations through 0.30 s and verified all 23 records. The maximum absolute load difference at attempt endpoints was 4.55e-13. A three-rank restart on the small mesh matched every serial field within the [comparison tolerances](compare.py).

`max_wall_s` reports the slowest rank's time in the stepping loop, including field writes, communication and SQL commits. It excludes startup, partition planning, initial checkpoint, restart loading and final verification. For scaling studies, hold the mesh and storage fixed, repeat runs with fresh directories and compare identical iteration counts. Collective bookkeeping grows with rank count. Small files, metadata contention and global reductions can dominate at scale.

The models are synthetic and one-dimensional. Multi-node speedup, hardware RDMA performance and 3D accuracy remain unmeasured.

## Command reference

Invoke `python -m mpi4py -m hpc.run` through your MPI launcher. Use `--help` to inspect the installed interface.

| Option | Effect |
|---|---|
| `--out PATH` | Required. Pick a new directory for creation or the existing directory for verification and restart. |
| `--config PATH` | YAML for a new run. Defaults to the small root configuration. The Slurm example passes the larger panel explicitly. |
| `--postgres` | Select PostgreSQL at creation. The DSN comes from `REMAP_DSN`. |
| `--stop-after N` | Pause after N attempts in this invocation, including rejected attempts. The seed is excluded. Use a positive integer. |
| `--resume` | Read the recorded configuration and backend, then continue from the latest commit. |
| `--audit PATH` | With `--verify`, write a new JSON file containing per-iteration residuals, decisions and integrated load differences. |
| `--verify` | Validate the saved history and field chunks without advancing time. Mutually exclusive with `--resume`. |

## Troubleshooting

| Symptom | Next step |
|---|---|
| Every process reports a single rank or the output path already exists | Check that the launcher and mpi4py use compatible MPI libraries. For a new job, choose an unused output path. |
| Rank count mismatch | Read `ranks` in `run.json` and relaunch with that many tasks. |
| No seed checkpoint | Check the original job log for startup and database errors. Start a new run after correcting them. |
| Missing field on another node | Confirm every node sees the same shared path and supports hard links. Verify the restored backup before resuming. |
| `complete=False` after verification | Check for an intentional pause, scheduler interruption or floor fault. Resuming with the same configuration cannot resolve a deterministic floor fault. |
| Step below the floor | Start a fresh run after checking the iteration budget, minimum step and remaining interval. Editing the input YAML does not change a resumed run. |
