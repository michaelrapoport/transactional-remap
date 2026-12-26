"""Compare every MPI iteration with a fresh serial reference run (small meshes)."""

import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path

import numpy as np
from numpy.testing import assert_allclose

from ledger import Store
from simulate import run

from .storage import Chunks, Journal


def compare(root):
    info = json.loads((root / "run.json").read_text())
    journal = Journal(root, info["run_id"], info["postgres"])
    chunks = Chunks(root)
    with tempfile.TemporaryDirectory() as tmp, closing(journal.db):
        run(info["config"], tmp)
        serial = Store(tmp)
        with closing(sqlite3.connect(serial.root / "ledger.sqlite")) as db:
            reference = db.execute("""SELECT sub_iter_k,sim_time,dt_used,residual_norm,status,
                fluid_blob_uri,struct_blob_uri,remap_blob_uri FROM tsl_state_records ORDER BY tx_id""")
            for row, expected in zip(journal.history(), reference, strict=True):
                _, k, t, dt, r, status, manifest = row
                if (k, float(t), float(dt), status) != (
                    expected[0],
                    expected[1],
                    expected[2],
                    expected[4],
                ):
                    raise AssertionError("Different coupling decisions")
                assert_allclose(r, expected[3], rtol=1e-9, atol=1e-12)
                parts = json.loads(chunks.read(manifest))
                for keys, uri in zip(
                    zip(*parts, strict=True), expected[5:], strict=True
                ):
                    values = np.concatenate(
                        [np.frombuffer(chunks.read(key), dtype="<f8") for key in keys]
                    )
                    assert_allclose(values, serial.get(uri), rtol=1e-10, atol=1e-11)
    print("All iterations, fields and decisions match the serial reference.")


if __name__ == "__main__":
    compare(Path(sys.argv[1]))
