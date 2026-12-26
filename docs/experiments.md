# Reproduce the whitepaper and compare time steps

[Project](../README.md) · [Whitepaper by Michael Rapoport](whitepaper.md) · [Serial model](serial.md) · [MPI operations](../hpc/README.md)

The [experiment runner](../reproduce.py) executes the three cases in the paper, six extra starting steps and, optionally, two distributed tests. It reads saved fields back from storage to check what happened. Each run creates an offline report, a CSV for analysis and JSON for automated comparisons.

## Run it

Start in a fresh checkout with an activated Python 3.11+ environment. Use the bundled YAML files unchanged for this experiment. For custom physics or meshes, use the individual drivers.

~~~bash
python -m pip install -r requirements.txt
python reproduce.py --out runs/study
~~~

Open `runs/study/report.html` in a browser. No server is needed. To run the complete example on a Linux workstation with four available MPI ranks, use the following commands.

~~~bash
python -m pip install mpich -r hpc/requirements.txt
python reproduce.py --mpi --out runs/full
~~~

The wrapper starts MPI jobs itself. Run it once, outside `mpiexec`. On systems with a site MPI installation, use the [cluster environment instructions](../hpc/README.md#submit-on-slurm) in place of the bundled MPICH package. Add `--postgres` with `REMAP_DSN` configured to exercise PostgreSQL for the distributed runs. The serial cases always use SQLite.

Every invocation needs a fresh output directory. On failure, inspect the partial run directories and logs. Correct the cause and select a different output path. To resume one MPI run independently, follow the [restart guide](../hpc/README.md#test-restart-after-rollback).

## Read the evidence

1. **Inspect the failed step.** The report opens on the last rejected estimate at 0.20 s. The panel displacement diverges from its accepted parent. Move forward one record. The next target is 0.15 s, and the parent still comes from 0.10 s.
2. **Separate convergence from conservation.** Change the field view to **Pressure and traction** and then **Traction correction**. The correction plot subtracts the raw interpolant from the stored traction at each structural node. Compare the absolute integrated load errors below the plots. A conserved load can accompany a failed displacement iteration.
3. **Inspect the floor.** Select the floor case. The proposed 0.05 s retry is below 0.075 s, so the driver stops. The last accepted state is at 0.10 s. This is the expected result, and the run is excluded from selection.
4. **Compare step choices.** Change the allowed absolute displacement difference to 0.1. The selected initial step changes from 0.05 s to 0.06 s. Selecting a row loads its full trajectory. The budget filters measurements already in the report and leaves the output files unchanged.

### Reference checks

| Case | Initial step (s) | Floor (s) | Iterations | Rejected attempts | Last commit (s) |
|---|---:|---:|---:|---:|---:|
| Adaptive | 0.10 | 0.0125 | 22 | 1 | 0.30 |
| Small step | 0.05 | 0.0125 | 20 | 0 | 0.30 |
| Floor fault | 0.10 | 0.075 | 10 | 1 | 0.10 |

The runner checks these outcomes, reloads all serial checkpoints and reconstructs the displacement residual. It also checks the paper’s three-to-four-node transfer. The triangular source [0, 2, 0] has integral 1. Interpolation alone gives 8/9, and conservative rescaling returns 1.

The MPI option pauses the three-rank job after the rejection, verifies 11 rows, resumes and compares every field with a fresh serial solution. The four-rank case uses 131,073 pressure nodes and 81,921 displacement nodes. Both completed jobs must verify 23 rows, one rejection and a maximum absolute load discrepancy at or below 1e-10.

### How selection works

For each complete run, calculate the largest absolute difference across the 80 final displacement nodes compared with the 0.05 s run. A candidate qualifies only if that difference fits the budget and its maximum absolute pressure-to-traction integral discrepancy across **all records**, including rejected estimates, is at most 1e-10. The paper’s reported endpoint discrepancy uses only the last iteration of each attempt.

The runner minimizes coupling iterations including rejected work. It breaks ties by smaller displacement difference, then smaller initial step. The default budget of 0.01 is an example choice. Set it before running with `--budget 0.1` to change the selection saved in JSON. The budget does not change the convergence tolerance inside the solver.

| Additional initial step (s) | Iterations | Rollbacks | Maximum difference, rounded |
|---:|---:|---:|---:|
| 0.025 | 38 | 0 | 0.21154 |
| 0.0375 | 26 | 0 | 0.10580 |
| 0.06 | 17 | 0 | 0.08469 |
| 0.075 | 25 | 1 | 0.10580 |
| 0.12 | 19 | 1 | 0.08469 |
| 0.15 | 28 | 2 | 0.10580 |

**Why can a smaller step disagree more?** This example uses a structural stiffness of 8 / (1 + 0.5 dt). Changing the time step changes the model response itself. Two paths that end on the same step size can agree at the final time while behaving differently earlier. The selection is useful for comparing this panel’s numerical behavior. It does not estimate physical error, guarantee agreement along the full trajectory or optimize elapsed time.

## Output files

| Path under the chosen output directory | Contents |
|---|---|
| `report.html` | Self-contained serial replay and step selector, plus MPI summaries when requested |
| `cases.csv` | One row per serial case. The incomplete case has no final displacement difference. |
| `summary.json` | Measured results, selection budget, winning case, transfer example and optional MPI results |
| `adaptive/`, `small/`, `floor/`, `step-*/` | Configuration, ledger and field blobs for each case, with adjacent log files |
| `restart/` and `panel/` | MPI manifests, partition files and backend configuration |
| `pause.json`, `restart.json`, `panel.json` | Distributed audit snapshots with rank count, mesh sizes, completion flag and per-iteration metrics |

Download the **whitepaper-results** artifact from a successful [distributed workflow](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml) to explore a hosted run. The archive includes the report, CSV and top-level JSON files. A restart also needs the underlying journal and field chunks, which remain outside that archive.
