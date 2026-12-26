"""Run the embedded fluid-structure benchmark or verify a saved run."""

import argparse
import math
from decimal import Decimal
from pathlib import Path

import yaml

from ledger import GENESIS, Store
from physics import (
    FluidPMC,
    StructPMC,
    conservative_linear_1d,
    consistent_linear_1d,
    integral,
    residual,
)

OPERATORS = {f.__name__: f for f in (conservative_linear_1d, consistent_linear_1d)}
PRESSURE = ("pmc_fluid.pressure_field", "pmc_struct.traction_input")
MOTION = ("pmc_struct.displacement_field", "pmc_fluid.wall_displacement")


class FloorFault(RuntimeError):
    pass


def parse_config(config):
    cfg = yaml.safe_load(config)
    sim = cfg["simulation"]
    edges = {
        (e["source"], e["target"]): OPERATORS[e["remapper"]] for e in cfg["couplings"]
    }
    if (
        len(cfg["couplings"]) != 2
        or set(edges) != {PRESSURE, MOTION}
        or sim["coupling_mode"] != "implicit"
    ):
        raise ValueError("Expected two implicit fluid-structure edges")
    nf, ns = [
        cfg["containers"][name]["mesh_nodes"] for name in ("pmc_fluid", "pmc_struct")
    ]
    limit = sim["max_sub_iterations"]
    eps = sim["convergence_tolerance"]
    keys = ("t_start", "t_end", "dt_initial", "dt_min", "adaptive_rollback_factor")
    if not all(
        type(sim[k]) in (int, float) and math.isfinite(sim[k])
        for k in (*keys, "convergence_tolerance")
    ):
        raise ValueError("Simulation parameters must be finite numbers")
    t, end, dt, floor, factor = (Decimal(str(sim[k])) for k in keys)
    if not (
        t < end
        and 0 < floor <= dt
        and 0 < factor < 1
        and eps > 0
        and all(type(v) is int and v >= 2 for v in (nf, ns))
        and type(limit) is int
        and limit > 0
    ):
        raise ValueError("Invalid time, rollback, mesh or convergence parameters")

    return edges, nf, ns, limit, eps, t, end, dt, floor, factor


def run(config, directory):
    edges, nf, ns, limit, eps, t, end, dt, floor, factor = parse_config(config)
    fluid, structure = FluidPMC(nf), StructPMC(ns)
    store = Store(directory)
    store.create()
    try:
        (store.root / "coupling.yaml").write_text(config, encoding="utf8")
        seed = (fluid.state, structure.state, edges[PRESSURE](fluid.state, ns))
        tx = store.stage(GENESIS, float(t), 0, 0, seed, 0)
        _, _, parent = store.finish(tx, 1, True)
        print("target     dt   k   residual   load error   outcome")
        while t < end:
            dt = min(dt, end - t)
            if dt < floor:
                raise FloorFault(f"Step {dt} below dt_min={floor} at t={t}")
            target = t + dt
            if float(target) <= float(t):
                raise ValueError("Time increment below numeric precision")
            for k in range(1, limit + 1):
                previous = structure.state
                wall = edges[MOTION](previous, nf)
                p = fluid.step(float(target), float(dt), wall)
                traction = edges[PRESSURE](p, ns)
                u = structure.step(float(target), float(dt), traction)
                error = residual(u, previous)
                tx = store.stage(
                    parent, float(target), float(dt), k, (p, u, traction), error
                )
                if error < eps:
                    break
            accepted = error < eps
            f, s, parent = store.finish(tx, k, accepted)
            drift = abs(integral(p) - integral(traction))
            outcome = "COMMITTED" if accepted else "ROLLED_BACK"
            print(
                f"{target:6.3f} {dt:6.3f} {k:3} {error:10.4e} {drift:12.3e}   {outcome}"
            )
            if accepted:
                t = target
            else:
                fluid.restore(store.get(f))
                structure.restore(store.get(s))
                dt *= factor
                print(f"restored t={t} ({parent[:12]})  proposed dt={dt}")
        return parent
    finally:
        store.db.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--config", type=Path, default=Path(__file__).with_name("coupling.yaml")
    )
    parser.add_argument("--out", type=Path, default=Path("runs/demo"))
    parser.add_argument(
        "--verify", action="store_true", help="Only verify the saved ledger and fields"
    )
    args = parser.parse_args()
    try:
        if not args.verify:
            run(args.config.read_text(encoding="utf8"), args.out)
        print("Verified checkpoint", Store(args.out).verify())
    except FileExistsError:
        parser.error("Output already exists. Choose a fresh --out directory.")
    except (FloorFault, ValueError, KeyError, OSError, yaml.YAMLError) as exc:
        parser.error(str(exc))
