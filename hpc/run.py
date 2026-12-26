"""MPI execution, restart and distributed verification of the panel benchmark."""

import argparse
import json
import math
import uuid
from decimal import Decimal
from pathlib import Path

import numpy as np
from mpi4py import MPI

from physics import conservative_linear_1d
from simulate import MOTION, PRESSURE, FloorFault, parse_config

from .mesh import Mesh, Transfer, residual
from .storage import Chunks, Journal, sha


def main(comm, args):
    root = args.out
    leader = comm.rank == 0
    chunks = Chunks(root)
    info = None
    if leader:
        if args.verify or args.resume:
            info = json.loads((root / "run.json").read_text())
            if info["ranks"] != comm.size:
                raise ValueError("Reuse the original rank count")
            if sha(info["config"].encode()) != info["config_hash"]:
                raise ValueError("Configuration checksum mismatch")
        else:
            config = args.config.read_text()
            parse_config(config)
            info = {
                "run_id": uuid.uuid4().hex,
                "ranks": comm.size,
                "config": config,
                "config_hash": sha(config.encode()),
                "postgres": args.postgres,
            }
            root.mkdir(parents=True)
            chunks.path.mkdir()
            (root / "run.json").write_text(json.dumps(info, indent=2))
    info = comm.bcast(info, root=0)
    edges, nf, ns, limit, eps, t, end, dt, floor, factor = parse_config(info["config"])
    fluid, solid = Mesh(comm, nf), Mesh(comm, ns)
    sizes = (len(fluid.x), len(solid.x), len(solid.x))
    journal = Journal(root, info["run_id"], info["postgres"]) if leader else None
    if leader:
        print(f"run={info['run_id']} ranks={comm.size} nodes={nf}/{ns}", flush=True)
    if args.resume or args.verify:
        rows = journal.history() if leader else None
        audit = []
        accepted_u = None
        count = 0
        checkpoint = None
        while True:
            row = comm.bcast(next(rows, None) if leader else None, root=0)
            if row is None:
                break
            attempt, k, target, step, error, status, key = row
            if args.verify:
                p, u, traction = chunks.load(comm, key, sizes)
                if k:
                    if k == 1:
                        previous = accepted_u
                    measured = residual(comm, u, previous)
                    if not math.isclose(measured, error, rel_tol=1e-9, abs_tol=1e-12):
                        raise ValueError(
                            f"Residual mismatch at attempt {attempt}, k={k}"
                        )
                    if (measured < eps) != (status == "COMMITTED"):
                        raise ValueError(
                            f"Decision mismatch at attempt {attempt}, k={k}"
                        )
                    previous = u
                if status == "COMMITTED":
                    accepted_u = u
                if args.audit:
                    drift = abs(fluid.integral(p) - solid.integral(traction))
                    if leader:
                        audit.append(
                            {
                                "attempt": attempt,
                                "k": k,
                                "target": float(target),
                                "dt": float(step),
                                "residual": error,
                                "status": status,
                                "load_error": drift,
                            }
                        )
            if status == "COMMITTED":
                t = Decimal(target)
                checkpoint = key
                if attempt:
                    dt = Decimal(step)
            elif status == "ROLLED_BACK":
                dt = Decimal(step) * factor
            count += 1
        comm.Barrier()
        if leader:
            print(f"history rows={count} committed_time={t} complete={t == end}")
        if args.verify:
            if leader:
                journal.db.close()
                if args.audit:
                    with args.audit.open("x", encoding="utf8") as output:
                        json.dump(
                            {
                                "ranks": comm.size,
                                "nodes": [nf, ns],
                                "complete": t == end,
                                "rows": audit,
                            },
                            output,
                            indent=2,
                            allow_nan=False,
                        )
            return
        p, u, traction = chunks.load(comm, checkpoint, sizes)
        if leader:
            journal.attempt = attempt + 1
            journal.checkpoint = checkpoint
            journal.parent = journal.sql(
                """SELECT digest FROM mpi_iterations
                WHERE run_id=? AND status='COMMITTED' ORDER BY attempt DESC LIMIT 1""",
                (info["run_id"],),
            ).fetchone()[0]
            journal.db.commit()

    to_solid = Transfer(fluid, solid, edges[PRESSURE] is conservative_linear_1d)
    to_fluid = Transfer(solid, fluid, edges[MOTION] is conservative_linear_1d)
    load = 100 * np.sin(np.pi * fluid.x)
    shape = 1 - 0.15 * np.cos(2 * np.pi * solid.x)
    if not (args.resume or args.verify):
        p, u = load, np.zeros_like(solid.x)
        manifest = chunks.snapshot(comm, (p, u, to_solid(p)))
        if leader:
            journal.record(0, t, 0, 0.0, manifest)
            journal.finish(0, True)

    comm.Barrier()
    start = MPI.Wtime()
    attempts = iterations = 0
    while t < end:
        dt = min(dt, end - t)
        target = t + dt
        if dt < floor:
            raise FloorFault(f"Step {dt} below dt_min={floor} at t={t}")
        if float(target) <= float(t):
            raise ValueError("Step below numeric precision")
        gain = 12.5 if target >= Decimal("0.19") and dt > Decimal("0.06") else 0.35
        for k in range(1, limit + 1):
            previous = u
            p = load * (1 + 0.2 * float(target)) + gain * to_fluid(previous)
            traction = to_solid(p)
            u = traction / (8 / (1 + 0.5 * float(dt))) * shape
            error = residual(comm, u, previous)
            if not math.isfinite(error):
                raise ValueError("Nonfinite residual")
            manifest = chunks.snapshot(comm, (p, u, traction))
            if leader:
                journal.record(k, target, dt, error, manifest)
            if error < eps:
                break
        accepted = error < eps
        drift = abs(fluid.integral(p) - solid.integral(traction))
        checkpoint = comm.bcast(journal.finish(k, accepted) if leader else None, root=0)
        if leader:
            status = "COMMITTED" if accepted else "ROLLED_BACK"
            print(
                f"target={target} dt={dt} k={k} residual={error:.4e} load_error={drift:.3e} {status}",
                flush=True,
            )
        if accepted:
            t = target
        else:
            p, u, traction = chunks.load(comm, checkpoint, sizes)
            dt *= factor
        attempts += 1
        iterations += k
        if attempts == args.stop_after:
            break
    elapsed = comm.reduce(MPI.Wtime() - start, op=MPI.MAX, root=0)
    if leader:
        journal.db.close()
        print(
            f"committed_time={t} iterations={iterations} max_wall_s={elapsed:.6f} complete={t == end}"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--config",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "coupling.yaml",
    )
    parser.add_argument("--postgres", action="store_true")
    parser.add_argument(
        "--stop-after", type=int, help="Pause after N attempts for a restart test"
    )
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--resume", action="store_true")
    group.add_argument("--verify", action="store_true")
    parser.add_argument(
        "--audit", type=Path, help="Write verified iteration metrics to a new JSON file"
    )
    options = parser.parse_args()
    if options.audit and not options.verify:
        parser.error("--audit requires --verify")
    main(MPI.COMM_WORLD, options)
