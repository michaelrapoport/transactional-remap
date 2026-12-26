"""MPI field chunks on shared storage and a single metadata writer."""

import hashlib
import json
import os
import sqlite3
import tempfile
from pathlib import Path

import numpy as np

from ledger import GENESIS


def sha(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return json.dumps(value, separators=(",", ":"), allow_nan=False).encode()


class Chunks:
    def __init__(self, root):
        self.path = Path(root) / "chunks"

    def put(self, data):
        key = sha(data)
        dest = self.path / key
        if not dest.exists():
            # Publish complete bytes even when multiple ranks write identical fields.
            with tempfile.NamedTemporaryFile(dir=self.path, delete=False) as f:
                f.write(data)
            try:
                os.link(f.name, dest)
            except FileExistsError:
                pass
            finally:
                os.unlink(f.name)
        return key

    def read(self, key):
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Invalid chunk key")
        data = (self.path / key).read_bytes()
        if sha(data) != key:
            raise ValueError("Corrupt chunk " + key)
        return data

    def snapshot(self, comm, arrays):
        keys = [self.put(a.astype("<f8", copy=False).tobytes()) for a in arrays]
        parts = comm.gather(keys, root=0)
        if comm.rank == 0:
            return self.put(encode(parts))

    def load(self, comm, manifest, sizes):
        parts = json.loads(self.read(manifest)) if comm.rank == 0 else None
        keys = comm.scatter(parts, root=0)
        arrays = []
        for key, n in zip(keys, sizes, strict=True):
            a = np.frombuffer(self.read(key), dtype="<f8")
            if len(a) != n:
                raise ValueError("Wrong partition length")
            arrays.append(a)
        return arrays


class Journal:
    """Only rank zero calls SQL. One transaction covers one complete attempt."""

    def __init__(self, root, run_id, postgres):
        self.run_id = run_id
        self.postgres = postgres
        if postgres:
            import psycopg

            self.db = psycopg.connect(os.environ["REMAP_DSN"])
            self.db.isolation_level = psycopg.IsolationLevel.SERIALIZABLE
        else:
            self.db = sqlite3.connect(root / "mpi.sqlite")
        self.db.execute("""CREATE TABLE IF NOT EXISTS mpi_iterations(
            run_id TEXT NOT NULL, attempt INTEGER NOT NULL, k INTEGER NOT NULL,
            target TEXT NOT NULL, dt TEXT NOT NULL, residual DOUBLE PRECISION NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('TENTATIVE','ROLLED_BACK','COMMITTED')),
            manifest TEXT NOT NULL, parent_hash TEXT NOT NULL, digest TEXT NOT NULL,
            PRIMARY KEY(run_id,attempt,k))""")
        self.db.commit()
        self.parent = GENESIS
        self.attempt = 0
        self.checkpoint = None

    def sql(self, query, params):
        return self.db.execute(
            query.replace("?", "%s") if self.postgres else query, params
        )

    def record(self, k, target, dt, error, manifest):
        fields = [self.run_id, self.attempt, k, str(target), str(dt), error]
        key = sha(encode([*fields, manifest, self.parent]))
        self.sql(
            "INSERT INTO mpi_iterations VALUES (?,?,?,?,?,?,'TENTATIVE',?,?,?)",
            (*fields, manifest, self.parent, key),
        )
        self.pending = (key, manifest, fields)

    def finish(self, k, accepted):
        if accepted:
            _, manifest, fields = self.pending
            key = sha(encode([*fields, manifest, self.parent, "COMMITTED"]))
            self.sql(
                "UPDATE mpi_iterations SET status='COMMITTED',digest=? WHERE run_id=? AND attempt=? AND k=?",
                (key, self.run_id, self.attempt, k),
            )
        else:
            self.sql(
                "UPDATE mpi_iterations SET status='ROLLED_BACK' WHERE run_id=? AND attempt=?",
                (self.run_id, self.attempt),
            )
        self.db.commit()
        if accepted:
            self.parent, self.checkpoint = key, manifest
        self.attempt += 1
        return self.checkpoint

    def history(self):
        rows = self.sql(
            """SELECT attempt,k,target,dt,residual,status,manifest,parent_hash,digest
          FROM mpi_iterations WHERE run_id=? ORDER BY attempt,k""",
            (self.run_id,),
        )
        parent = GENESIS
        for attempt, k, t, dt, error, status, manifest, prev, key in rows:
            expected = sha(
                encode(
                    [self.run_id, attempt, k, t, dt, error, manifest, parent]
                    + (["COMMITTED"] if status == "COMMITTED" else [])
                )
            )
            if key != expected or prev != parent:
                raise ValueError(f"Invalid chain at attempt {attempt}, iteration {k}")
            if status == "COMMITTED":
                parent = key
            yield attempt, k, t, dt, error, status, manifest
        if parent == GENESIS:
            raise ValueError("Missing seed checkpoint")
