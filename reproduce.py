"""Reproduce the whitepaper and explore the cost of changing the initial step."""

import argparse
import contextlib
import csv
import json
import math
import os
import shutil
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import yaml

from ledger import Store
from physics import conservative_linear_1d, consistent_linear_1d, integral, residual
from simulate import FloorFault, run

ROOT = Path(__file__).resolve().parent
LOAD_LIMIT = 1e-10


def require(condition, message):
    if not condition:
        raise ValueError(message)


def inspect_serial(directory):
    """Replay field deltas, always branching from the accepted state on k=1."""
    store = Store(directory)
    store.verify()
    rows = []
    attempt = 0
    accepted = previous = []
    with contextlib.closing(sqlite3.connect(directory / "ledger.sqlite")) as db:
        records = db.execute("""SELECT sim_time,dt_used,sub_iter_k,status,residual_norm,
            fluid_blob_uri,struct_blob_uri,remap_blob_uri FROM tsl_state_records ORDER BY tx_id""")
        for t, dt, k, status, error, *keys in records:
            p, u, q = map(store.get, keys)
            require(
                all(math.isfinite(x) for a in (p, u, q) for x in a), "Nonfinite field"
            )
            if k == 1:
                attempt += 1
                previous = accepted
            if k:
                require(
                    math.isclose(error, residual(u, previous), abs_tol=1e-12),
                    "Residual mismatch",
                )
                require((error < 1e-4) == (status == "COMMITTED"), "Invalid decision")
            if status == "COMMITTED":
                accepted = u
            previous = u
            raw = consistent_linear_1d(p, len(q))
            rows.append(
                {
                    "attempt": attempt,
                    "k": k,
                    "target": t,
                    "dt": dt,
                    "status": status,
                    "residual": error,
                    "load_error": abs(integral(p) - integral(q)),
                    "uncorrected": raw,
                    "raw_error": abs(integral(p) - integral(raw)),
                    "pressure": p,
                    "traction": q,
                    "displacement": u,
                }
            )
    return rows


def check_path(rows, initial, floor):
    """Validate the paper's step policy independently of solver log messages."""
    seed = rows[0]
    require(
        (seed["attempt"], seed["k"], seed["target"], seed["status"])
        == (0, 0, 0, "COMMITTED"),
        "Invalid seed",
    )
    t = Decimal(0)
    dt = Decimal(str(initial))
    end = Decimal("0.3")
    minimum = Decimal(str(floor))
    attempt = 1
    k = 1
    pending = []
    for row in rows[1:]:
        dt = min(dt, end - t)
        require(
            dt >= minimum and (row["attempt"], row["k"]) == (attempt, k),
            "Invalid step sequence",
        )
        require(
            (row["target"], row["dt"]) == (float(t + dt), float(dt)),
            "Invalid retry time",
        )
        pending.append(row["status"])
        if row["residual"] < 1e-4:
            require(
                pending == ["TENTATIVE"] * (k - 1) + ["COMMITTED"], "Invalid commit"
            )
            t += dt
        elif k == 5:
            require(pending == ["ROLLED_BACK"] * 5, "Invalid rollback")
            dt /= 2
        else:
            k += 1
            continue
        k = 1
        attempt += 1
        pending = []
    require(not pending, "Partial attempt")
    return t == end or min(dt, end - t) < minimum


def summarize(name, rows, fault):
    last = next(r for r in reversed(rows) if r["status"] == "COMMITTED")
    return {
        "case": name,
        "initial": rows[1]["dt"],
        "iterations": len(rows) - 1,
        "last_commit": last["target"],
        "floor_fault": fault,
        "rollbacks": len({r["attempt"] for r in rows if r["status"] == "ROLLED_BACK"}),
        "max_load_error": max(r["load_error"] for r in rows),
        "complete": not fault and last["target"] == 0.30,
    }


def experiment(root, name, **settings):
    cfg = yaml.safe_load((ROOT / "coupling.yaml").read_text())
    cfg["simulation"].update(settings)
    directory = root / name
    fault = False
    with (root / f"{name}.log").open("w") as log, contextlib.redirect_stdout(log):
        try:
            run(yaml.safe_dump(cfg), directory)
        except FloorFault as exc:
            print(exc)
            fault = True
    rows = inspect_serial(directory)
    sim = cfg["simulation"]
    require(check_path(rows, sim["dt_initial"], sim["dt_min"]), "Unexpected early stop")
    return summarize(name, rows, fault), rows


def choose(cases, budget):
    require(math.isfinite(budget) and budget >= 0, "Invalid displacement budget")
    valid = [
        c
        for c in cases
        if c["complete"]
        and c["max_load_error"] <= LOAD_LIMIT
        and c["difference"] <= budget
    ]
    require(valid, "No qualifying case")
    return min(valid, key=lambda c: (c["iterations"], c["difference"], c["initial"]))


def distributed(root, postgres):
    launcher = shutil.which("mpiexec")
    require(launcher, "Install MPI and make mpiexec available on PATH")
    if postgres:
        require(os.environ.get("REMAP_DSN"), "Set REMAP_DSN for PostgreSQL")
    results = {}
    for name, ranks in (("restart", 3), ("panel", 4)):
        directory = root / name

        def launch(*options, directory=directory, ranks=ranks):
            subprocess.run(
                [
                    launcher,
                    "-n",
                    str(ranks),
                    sys.executable,
                    "-m",
                    "mpi4py",
                    "-m",
                    "hpc.run",
                    "--out",
                    str(directory),
                    *options,
                ],
                cwd=ROOT,
                check=True,
                stdin=subprocess.DEVNULL,
                env={**os.environ, "OPENBLAS_NUM_THREADS": "1", "OMP_NUM_THREADS": "1"},
            )

        backend = ["--postgres"] if postgres else []
        if name == "restart":
            launch(*backend, "--stop-after", "2")
            partial = root / "pause.json"
            launch("--verify", "--audit", str(partial))
            paused = json.loads(partial.read_text())
            require(
                not paused["complete"]
                and len(paused["rows"]) == 11
                and all(r["status"] == "ROLLED_BACK" for r in paused["rows"][-5:]),
                "Wrong pause",
            )
            launch("--resume")
            subprocess.run(
                [sys.executable, "-m", "hpc.compare", str(directory)],
                cwd=ROOT,
                check=True,
            )
        else:
            launch(*backend, "--config", "hpc/panel.yaml")
        audit = root / f"{name}.json"
        launch("--verify", "--audit", str(audit))
        data = json.loads(audit.read_text())
        rows = data["rows"]
        require(check_path(rows, 0.1, 0.0125), "Incomplete MPI trajectory")
        summary = summarize(name, rows, False)
        require(
            data["complete"]
            and summary["complete"]
            and len(rows) == 23
            and summary["rollbacks"] == 1
            and summary["max_load_error"] <= LOAD_LIMIT,
            f"Unexpected distributed result for {name}",
        )
        results[name] = {
            **summary,
            "ranks": ranks,
            "nodes": data["nodes"],
            "database": "PostgreSQL" if postgres else "SQLite",
        }
    return results


def reproduce(root, mpi=False, postgres=False, budget=0.01):
    root = Path(root).resolve()
    root.mkdir(parents=True)
    cases = []
    traces = {}
    for name, settings, expected in [
        ("adaptive", {}, (22, 1, 0.3, False)),
        ("small", {"dt_initial": 0.05}, (20, 0, 0.3, False)),
        ("floor", {"dt_min": 0.075}, (10, 1, 0.1, True)),
        *[
            (f"step-{dt}", {"dt_initial": dt}, None)
            for dt in (0.025, 0.0375, 0.06, 0.075, 0.12, 0.15)
        ],
    ]:
        case, rows = experiment(root, name, **settings)
        case["minimum"] = settings.get("dt_min", 0.0125)
        if expected:
            actual = tuple(
                case[k]
                for k in ("iterations", "rollbacks", "last_commit", "floor_fault")
            )
            require(actual == expected, f"{name} expected {expected}, got {actual}")
            require(case["max_load_error"] <= LOAD_LIMIT, f"{name} failed conservation")
        cases.append(case)
        traces[name] = rows
    reference = traces["small"][-1]["displacement"]
    for case in cases:
        final = next(
            r for r in reversed(traces[case["case"]]) if r["status"] == "COMMITTED"
        )
        case["difference"] = (
            max(
                abs(x - y)
                for x, y in zip(reference, final["displacement"], strict=True)
            )
            if case["complete"]
            else None
        )
    require(
        cases[0]["difference"] < 1e-10, "Adaptive and small-step solutions disagree"
    )
    source = [0, 2, 0]
    raw = consistent_linear_1d(source, 4)
    corrected = conservative_linear_1d(source, 4)
    require(
        math.isclose(integral(raw), 8 / 9) and math.isclose(integral(corrected), 1),
        "Remap mismatch",
    )
    best = choose(cases, budget)
    summary = {
        "cases": cases,
        "budget": budget,
        "selected": best["case"],
        "load_limit": LOAD_LIMIT,
        "remapping": {"source": source, "interpolated": raw, "conservative": corrected},
        "mpi": distributed(root, postgres) if mpi else {},
    }
    (root / "summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False), encoding="utf8"
    )
    with (root / "cases.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=cases[0].keys())
        writer.writeheader()
        writer.writerows(cases)
    html = (ROOT / "docs/report-template.html").read_text(encoding="utf8")
    payload = json.dumps(
        {**summary, "traces": traces}, allow_nan=False, separators=(",", ":")
    )
    (root / "report.html").write_text(
        html.replace("__RUN_DATA__", payload), encoding="utf8"
    )
    print(
        f"Selected dt={best['initial']} s at displacement budget {budget} ({best['iterations']} iterations)"
    )
    print(root / "report.html")
    return summary


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("runs/paper-example"))
    parser.add_argument(
        "--mpi",
        action="store_true",
        help="Also run the three- and four-rank experiments",
    )
    parser.add_argument(
        "--postgres", action="store_true", help="Use REMAP_DSN for MPI journals"
    )
    parser.add_argument(
        "--budget",
        type=float,
        default=0.01,
        help="Maximum absolute final displacement difference",
    )
    args = parser.parse_args()
    if args.postgres and not args.mpi:
        parser.error("--postgres requires --mpi")
    if not math.isfinite(args.budget) or args.budget < 0:
        parser.error("--budget must be finite and nonnegative")
    if args.out.exists():
        parser.error("Choose a fresh --out directory")
    reproduce(args.out, args.mpi, args.postgres, args.budget)
