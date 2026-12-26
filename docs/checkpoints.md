# Checkpoints, rollback and restart

[Overview](../README.md) · [Full example](experiments.md) · [Serial guide](serial.md) · [MPI operations](../hpc/README.md)

A checkpoint ties the fluid pressure, structural displacement and transferred traction to one accepted simulation time. Both drivers record failed attempts. The MPI driver also reconstructs the next step when a new job resumes a run.

## What gets committed

```mermaid
flowchart TD
    A[Start from a committed checkpoint] --> B[Exchange displacement and pressure]
    B --> C[Save fields and stage a candidate row]
    C --> D{Residual below tolerance?}
    D -->|Yes| E[Commit the final candidate]
    E --> F{Reached end time?}
    F -->|No| A
    F -->|Yes| G[Complete]
    D -->|No| H{Iterations left?}
    H -->|Yes| B
    H -->|No| I[Mark the entire attempt rolled back]
    I --> J[Restore accepted fields and shrink the step]
    J --> K{Step at least dt_min?}
    K -->|Yes| A
    K -->|No| L[Stop with a floor fault]
```

Each SQL transaction covers one attempt. An accepted attempt leaves its intermediate estimates marked `TENTATIVE` and promotes only the final row to `COMMITTED`. A rejected attempt marks every row `ROLLED_BACK`. A stored tentative row is historical data. Its presence alone does not indicate an unfinished job.

The ledger links each candidate to the preceding committed checkpoint. At a rejection, the parent stays unchanged. In the default run the 0.20 s failure and the 0.15 s retry share the 0.10 s parent. The later 0.20 s success links to the new 0.15 s checkpoint.

## Files to retain

| Artifact | Serial | MPI |
|---|---|---|
| Run configuration | `coupling.yaml` in the output directory | `run.json` with YAML, configuration digest, rank count, backend and run ID |
| Control plane | `ledger.sqlite` → `tsl_state_records` | `mpi.sqlite` or PostgreSQL → `mpi_iterations` |
| Data plane | `blobs/` with one file per unique field | `chunks/` with partition files and ordered JSON manifests |
| Checkpoint reference | Three SHA-256 URIs per row | One manifest digest per row |

Each MPI rank writes its own three little-endian float64 arrays. Rank zero gathers only their keys, orders the entries by rank and stores the manifest. During recovery, rank zero scatters those entries back to the same partition layout. Each rank checks its field hashes and lengths. The [serial ledger](../ledger.py) and [MPI journal](../hpc/storage.py) encode checkpoints differently. Compare numerical values across drivers, since digest strings will differ.

## Inspect a run

For the [quick start](../README.md#quick-start), use the following query against `runs/demo/ledger.sqlite`.

```sql
SELECT status, COUNT(*) AS rows_seen
FROM tsl_state_records
GROUP BY status
ORDER BY status;
```

For `runs/mpi/mpi.sqlite` or PostgreSQL, substitute the run ID printed at startup or recorded in `run.json`.

```sql
SELECT attempt, target, dt, COUNT(*) AS iterations,
       SUM(CASE WHEN status = 'COMMITTED' THEN 1 ELSE 0 END) AS commits,
       SUM(CASE WHEN status = 'ROLLED_BACK' THEN 1 ELSE 0 END) AS rejected
FROM mpi_iterations
WHERE run_id = 'replace-with-run-id'
GROUP BY attempt, target, dt
ORDER BY attempt;
```

The seed is attempt 0. In the default case, attempt 2 has five rejected rows and attempt 3 has three iterations with one commit. Order by attempt because target time can repeat and the MPI journal stores decimal times as text.

## Choose the right check

| Question | Action |
|---|---|
| Are the stored fields intact? | Run the corresponding driver with `--verify`. It checks the chain and reads all referenced data, including rejected fields. |
| Did the job finish? | Check `complete=True` for MPI. For serial runs compare the latest committed `sim_time` with the saved `t_end`. A valid partial history can pass verification. |
| Does the distributed solution match the serial model? | Run `python -m hpc.compare runs/mpi` on a small completed run. It checks decisions exactly and uses relative and absolute tolerances for fields and residuals. |
| Can a stopped job continue? | For MPI, use [the original run directory and rank count](../hpc/README.md#test-restart-after-rollback). The serial driver only retries within a running process. |

Archive the directory and its database together after writers exit. For PostgreSQL, retain the rows for the run ID as well as the output directory. Restoring the folder alone leaves the SQL history behind.

SQL commit and file publication are separate operations. A process failure can leave unreferenced files. Preserve a backup before investigating corruption. The checks cannot establish provenance, detect every metadata change or prove a valid suffix was never removed.
