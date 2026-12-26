# Transactional Remap

[![Benchmark](https://github.com/michaelrapoport/transactional-remap/actions/workflows/benchmark.yml/badge.svg)](https://github.com/michaelrapoport/transactional-remap/actions/workflows/benchmark.yml)

[![Distributed panel](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml/badge.svg)](https://github.com/michaelrapoport/transactional-remap/actions/workflows/mpi.yml)

**[Distributed HPC guide](hpc/README.md)** · [Slurm job](hpc/panel.sbatch) · [Large mesh](hpc/panel.yaml)

Choose the serial reference below for a first run or the MPI version for partitioned computation, shared checkpoints, PostgreSQL and restart across jobs.

What happens when a fluid solver and a flexible panel stop agreeing halfway through a simulation? This executable 1D example injects a stiffness shock, restores both models from the same checkpoint, and completes the run with a smaller time step.

**Watch the two attempts at 0.20 s.** The first exhausts five iterations. After rollback to 0.10 s, the solver takes a half step to 0.15 s. It reaches 0.20 s again in three iterations and keeps the smaller step through 0.30 s.

![Six attempts in execution order. The second stays above the dotted convergence threshold. All four subsequent attempts cross below it.](trace.png)

Each dot is a recorded coupling iteration. The horizontal axis follows execution order, so the target time moves backward after the rejected attempt. The dotted line marks the tolerance of 0.0001.

## Run the serial reference

Use Python 3.11 or newer with SQLite support. PyYAML is the only third-party runtime dependency. The models run in one process with local files. No credentials, environment variables, database server or external solvers are required.

~~~bash
git clone https://github.com/michaelrapoport/transactional-remap.git
cd transactional-remap
python -m venv .venv
~~~

Activate the environment with `source .venv/bin/activate` on macOS or Linux, or `.\.venv\Scripts\Activate.ps1` in PowerShell. Then run these commands from the project root.

~~~bash
python -m pip install -r requirements.txt
python simulate.py
python simulate.py --verify
python -m unittest -v
~~~

The first run creates `runs/demo/`. Verification reads the stored results without rerunning the simulation. Use a fresh path for each experiment, for example `python simulate.py --out runs/second`.

## Measured benchmark

The default configuration couples 128 pressure nodes to 80 displacement nodes on a unit interval. The table shows the last iteration of each attempted step, excluding the seed at time zero.

| Target (s) | Step (s) | Iterations | Relative residual | Result |
|---:|---:|---:|---:|---|
| 0.10 | 0.10 | 5 | 6.1479e-06 | Committed |
| 0.20 | 0.10 | 5 | 4.6346e-01 | Rolled back |
| 0.15 | 0.05 | 3 | 3.5833e-05 | Committed |
| 0.20 | 0.05 | 3 | 2.1898e-05 | Committed |
| 0.25 | 0.05 | 3 | 2.1697e-05 | Committed |
| 0.30 | 0.05 | 3 | 2.1492e-05 | Committed |

The largest absolute difference between the pressure and traction integrals at these six endpoints was about 1.42 × 10⁻¹⁴ in a local run. Floating-point details can vary by platform. A small transfer error measures load preservation. The residual separately measures agreement between successive displacement estimates.

## Coupling algorithm

[simulate.py](simulate.py) loads [coupling.yaml](coupling.yaml) and resolves operators by source and target, independently of YAML list order. [physics.py](physics.py) implements both model interfaces and the two transfer operators.

1. Start from the last committed structural displacement. Interpolate it onto the fluid grid.
2. Compute pressure from a sinusoidal load plus displacement feedback. At target times ≥ 0.19 s with a step > 0.06 s, the feedback gain jumps from 0.35 to 12.5.
3. Transfer pressure to structural traction. Update displacement using a spatial compliance profile and stiffness of `8 / (1 + 0.5 dt)`.
4. Store pressure, displacement and traction. Record the relative residual `||u_new − u_old||₂ / (||u_new||₂ + 1e-12)`.
5. Commit the final iteration if the residual is strictly below tolerance. Otherwise iterate up to the configured limit.
6. On exhaustion, mark the entire attempt as rolled back in one SQLite transaction. Restore both models from the previous committed fields, reduce the step and retry from the same time.

### Why use two remappers?

| Direction | Operator | Invariant |
|---|---|---|
| Fluid → structure | `conservative_linear_1d` | Rescale interpolated nodal values to preserve the trapezoidal signed load integral. |
| Structure → fluid | `consistent_linear_1d` | Evaluate the piecewise-linear displacement at each target node. Shared nodes retain their values without global scaling. |

When the target integral has magnitude at most 1e-12, the conservative operator rescales positive and negative components separately. If the target grid completely misses a significant component in this branch, the run stops with a refinement error. Global integral conservation alone cannot guarantee local accuracy.

## Experiment with recovery

Copy `coupling.yaml` to `experiment.yaml`, change one setting, then run the copy.

~~~bash
python simulate.py --config experiment.yaml --out runs/experiment
python simulate.py --verify --out runs/experiment
~~~

| Setting under `simulation` | Default | Experiment |
|---|---:|---|
| `t_start`, `t_end` | 0.0, 0.30 | Change the horizon. The last step is clipped to the remaining interval. |
| `dt_initial` | 0.10 | Set to 0.05 to avoid the shock. |
| `dt_min` | 0.0125 | Set to 0.075 to reject the proposed 0.05 retry. |
| `adaptive_rollback_factor` | 0.5 | Choose a multiplier strictly between zero and one. |
| `max_sub_iterations` | 5 | Set to 1 to force repeated failures down to the floor. |
| `convergence_tolerance` | 1.0e-4 | Reduce to demand closer agreement. |

Only implicit coupling is supported. Each model needs at least two nodes. The step can shrink and stays reduced after recovery. The floor also applies to a clipped final interval. A step exactly at the floor is allowed.

## Inspect the two storage tiers

[ledger.py](ledger.py) creates the [SQLite schema](schema.sql) and stores an exact configuration snapshot alongside each run.

- **Control plane** — `ledger.sqlite` records target time, step, iteration, residual, status, three field references and checkpoint links in `tsl_state_records`. Only the final iteration of a successful attempt becomes `COMMITTED`. Earlier estimates remain `TENTATIVE` for inspection. Every iteration of a failed attempt becomes `ROLLED_BACK`.
- **Data plane** — `blobs/` stores little-endian float64 arrays by SHA-256 digest. Identical arrays share one file. Rejected fields remain available for diagnosis.

Run this query in a SQLite client against `runs/demo/ledger.sqlite` to compare the two attempts at 0.20 s.

~~~sql
SELECT tx_id, dt_used, sub_iter_k, residual_norm, status,
       substr(prev_merkle, 1, 12) AS parent
FROM tsl_state_records
WHERE sim_time = 0.20
ORDER BY tx_id;
~~~

The first five rows reference the 0.10 s checkpoint. The next three reference the newly committed 0.15 s checkpoint.

The verifier recomputes every field digest and checks each row against its preceding committed checkpoint. The chain uses the previous digest, hexadecimal floating-point time and three field URIs separated by pipes. The seed contains the actual remapped traction. These encoding choices affect digest prefixes. The chain does not authenticate every metadata column or detect deletion of a valid suffix. Verification can pass for a cleanly halted partial run. Check the last committed time for completion.

## Testing and operation

[test_simulate.py](test_simulate.py) exercises the numerical trace, both restore calls, horizon clipping, floor exhaustion, invalid configuration, mesh transfer and corrupted data. [GitHub Actions](.github/workflows/benchmark.yml) runs the tests and CLI on Python 3.11 and 3.13. To regenerate the chart from a default run, install Matplotlib and run `python plot.py`.

For batch use, install the same dependencies on the worker and provide one writable output directory per run. Archive the database, configuration and blobs together after the process exits.

| Symptom | What to check |
|---|---|
| Output already exists | Use another `--out` path. Existing runs are preserved. |
| Step below minimum | Inspect the last committed time and rejected rows. Check the remaining horizon and the iteration budget. |
| Missing or corrupt field | Restore the complete run from a trusted copy or rerun in a new directory. |
| Target mesh lost a signed component | Increase the receiving mesh resolution. |

The serial reference uses synthetic, in-process models. SQLite makes the ledger transition atomic. File writes and solver restores are separate operations, so an interrupted process can leave unreferenced files. The MPI version supports explicit job restart. Both versions use synthetic 1D physics, and neither implements a distributed transaction across files and SQL.
