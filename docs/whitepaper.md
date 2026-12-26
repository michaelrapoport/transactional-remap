# Adaptive time-step rollback and dual-mode mesh remapping in coupled simulations

**Michael Rapoport**

Technical whitepaper, December 2026

## Abstract

A coupled simulation can fail even when each model returns a finite answer. The fluid solver changes its pressure estimate in response to panel motion, and the panel moves again under that pressure. If those estimates fail to settle, advancing time carries an unresolved interface into the next step.

Transactional Remap tests a recovery strategy on a synthetic one-dimensional panel. The solver records each attempted update, restores both fields from the same accepted time after a failure, and retries with a smaller step. Two transfer operators let the models exchange pressure and motion on different grids.

In the reference run, a shock at the 0.20 s target left the relative displacement residual at 0.46346 after five iterations. Restoring the 0.10 s checkpoint and halving the step allowed the simulation to finish at 0.30 s. All four subsequent steps converged in three iterations each.

![Residuals by attempt, with the failed second attempt shown in orange and the acceptance threshold marked by a dotted line.](../trace.png)

Figure 1. Each point is a coupling iteration. The horizontal sequence follows execution order. The first attempt to reach 0.20 s fails, so the next target is 0.15 s.

## What recovery costs

Starting with a 0.05 s step avoided the shock and required two fewer iterations. The practical benefit here is the ability to recover an existing run when its original step proves too large. The experiment gives no evidence that adaptive recovery always saves computation.

<!-- page -->

## Coupling across unequal meshes

The benchmark places 128 fluid nodes and 80 structural nodes on the closed interval from 0 to 1 metre. Both meshes are uniform and include the endpoints. At a proposed target time, the fluid model takes the current displacement estimate as input. The structural model then responds to the updated pressure. Time remains fixed during these exchanges.

### Two fields require different transfer rules

**Pressure to traction.** Linear interpolation gives a candidate traction field on the panel. Its trapezoidal integral can differ from that of the source pressure because the grids sample different points. The conservative operator multiplies each target value by the source integral divided by the candidate integral. This preserves total signed load over the unit interval, although individual nodal values can change.

For example, the three values [0, 2, 0] have integral 1. Interpolating onto four nodes gives [0, 4/3, 4/3, 0] with integral 8/9. Multiplying by 9/8 gives [0, 1.5, 1.5, 0] and restores the integral to 1.

When the target integral has magnitude at most 1e-12, positive and negative contributions may nearly cancel. The implementation scales them separately and recombines them. If the target loses a significant component entirely in this branch, the solver stops and requests a finer mesh.

**Displacement to wall motion.** The return path uses the piecewise-linear value at each fluid node without a global multiplier. This preserves the displacement at coincident nodes. Applying the load correction here would move the prescribed wall solely because the sampling grid changed.

### The acceptance test

Let u(k) be the vector of panel displacements after iteration k. The solver evaluates the relative change over all structural nodes using the Euclidean norm.

**r(k) = ‖u(k) − u(k−1)‖₂ / (‖u(k)‖₂ + 1e-12)**

A step succeeds when r(k) falls strictly below 1e-4 within five iterations. The denominator offset keeps the expression defined at zero displacement. This residual measures agreement between successive estimates. It does not bound the error against a physical reference solution.

A failed attempt leaves the accepted time unchanged. The next step is half the rejected step, subject to a 0.0125 s minimum. Equality with the minimum is allowed. The driver also applies this check when clipping the final step to the remaining interval.

<!-- page -->

## Distributed execution and checkpoint recovery

A checkpoint answers two questions. Which time did both models accept, and which arrays produced that state? The implementation keeps the decision in a relational ledger and the arrays in files. A reader can inspect a failed attempt without treating it as a restart point.

### One attempt across many ranks

The MPI driver divides each mesh into contiguous ranges. Each rank owns part of both models. During setup it identifies the source neighbors needed by its target nodes. At each exchange, MPI Alltoallv transfers the requested values using that plan. Global reductions combine local quadrature contributions and squared norms, so every rank applies the same convergence test.

Each rank writes three little-endian float64 chunks containing pressure, displacement and transferred traction. A SHA-256 digest identifies each chunk. Rank zero gathers the digest strings in rank order and writes a manifest. Only the manifest reference, iteration metadata and checkpoint links enter the SQL journal.

### The decision boundary

| Stage | Ledger action | Consequence |
|---|---|---|
| Iterate | Insert a tentative row | No advance in accepted time |
| Converge | Commit the final candidate | Publish a new checkpoint |
| Exhaust the limit | Mark all candidates rolled back | Retain the prior checkpoint |
| Retry | Read the accepted manifest | Restore fields and reduce the step |

Rank zero uses one SQL transaction per attempt. The cluster configuration uses PostgreSQL with serializable isolation. A local run can use SQLite. After commit, rank zero broadcasts the accepted manifest key. On rollback, it distributes each rank’s original chunk references for verification and restore.

In the reference run, the failed 0.20 s attempt and the successful 0.15 s retry share the 0.10 s parent. The second attempt at 0.20 s descends from 0.15 s. Ordering the history by target time alone would obscure that sequence.

### Failure boundaries

SQL commits and file writes are separate operations. An interruption can leave unreferenced chunks. Verification checks the recorded links and referenced bytes, but a valid partial history can still end early. Operators must check the final committed time independently. Restart requires the original rank count, accessible storage and a single active writer for the run.

<!-- page -->

## Results and reproducibility

The synthetic fluid model increases displacement feedback from 0.35 to 12.5 when the proposed time reaches at least 0.19 s and the step exceeds 0.06 s. The default 0.10 s step meets both conditions on its second attempt. A 0.05 s step avoids the high gain even at the same target time.

### Three serial runs

| Initial step (s) | Minimum (s) | Iterations | Last commit (s) | Result |
|---:|---:|---:|---:|---|
| 0.10 | 0.0125 | 22 | 0.30 | One rollback |
| 0.05 | 0.0125 | 20 | 0.30 | No rollback |
| 0.10 | 0.0750 | 10 | 0.10 | Floor fault |

Counts include rejected iterations and exclude the seed. The two completed runs differed by at most 3.56e-15 in final nodal displacement in this execution. This close agreement is specific to the benchmark. Models with path-dependent material states could respond differently to the changed time grid.

The default ledger contained 23 rows. Six were committed, including the seed. Five recorded the rejection and twelve retained intermediate estimates from successful steps. The largest absolute load discrepancy at the six attempt endpoints was about 1.42e-14 in the serial run.

### Distributed checks

A three-rank run paused after the rejected attempt, resumed from the prior checkpoint and matched the serial decisions and fields within the comparison tolerances. A four-rank run on one Linux host under WSL used 131,073 fluid nodes and 81,921 structural nodes. It completed 22 iterations and verified 23 records. Its largest endpoint load discrepancy was about 4.55e-13.

These tests cover numerical agreement and restart on one host. They establish no multi-node speedup. A scaling study would need repeated runs at fixed mesh size, separate measurements of network and storage costs, and a common baseline. Three-dimensional physics and RDMA throughput remain open questions.

### Reproduce the experiments

From [the executable revision](https://github.com/michaelrapoport/transactional-remap/tree/1765eadec56ef79e2ca0bb925409b3e3dfad1944), install the [MPI dependencies](https://github.com/michaelrapoport/transactional-remap/blob/main/hpc/README.md) and run **python reproduce.py --mpi** once from the project root. Omit --mpi for a serial study. The [experiment guide](https://github.com/michaelrapoport/transactional-remap/blob/main/docs/experiments.md) explains how to replay the stored fields, inspect the expected floor fault and compare six additional starting steps. The report ranks completed runs by iteration count under a user-selected displacement limit.
