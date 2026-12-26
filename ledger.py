"""Single-writer checkpoint ledger and immutable binary fields."""

import hashlib
import math
import sqlite3
import struct
from pathlib import Path

GENESIS = "0" * 64


def digest(parent, t, fields):
    payload = "|".join([parent, float(t).hex(), *fields])
    return hashlib.sha256(payload.encode()).hexdigest()


class Store:
    def __init__(self, directory):
        self.root = Path(directory)
        self.blobs = self.root / "blobs"

    def create(self):
        self.blobs.mkdir(parents=True)
        self.db = sqlite3.connect(self.root / "ledger.sqlite")
        self.db.executescript(Path(__file__).with_name("schema.sql").read_text())

    def put(self, values):
        data = struct.pack(f"<{len(values)}d", *values)
        key = hashlib.sha256(data).hexdigest()
        try:
            with (self.blobs / key).open("xb") as f:
                f.write(data)
        except FileExistsError:
            if (self.blobs / key).read_bytes() != data:
                raise ValueError("Conflicting blob")
        return "sha256://" + key

    def get(self, uri):
        key = uri.removeprefix("sha256://")
        if len(key) != 64 or any(c not in "0123456789abcdef" for c in key):
            raise ValueError("Invalid field key")
        data = (self.blobs / key).read_bytes()
        if "sha256://" + hashlib.sha256(data).hexdigest() != uri:
            raise ValueError("Corrupt field " + uri)
        return list(struct.unpack(f"<{len(data) // 8}d", data))

    def stage(self, parent, t, dt, k, arrays, error):
        if not math.isfinite(error):
            raise ValueError("Nonfinite residual")
        fields = tuple(self.put(a) for a in arrays)
        row = self.db.execute(
            """INSERT INTO tsl_state_records
          (sim_time,dt_used,sub_iter_k,status,fluid_blob_uri,struct_blob_uri,
           remap_blob_uri,residual_norm,prev_merkle,merkle_digest)
          VALUES (?,?,?,'TENTATIVE',?,?,?,?,?,?)""",
            (t, dt, k, *fields, error, parent, digest(parent, t, fields)),
        )
        return row.lastrowid

    def finish(self, last, count, accepted):
        if accepted:
            self.db.execute(
                "UPDATE tsl_state_records SET status='COMMITTED' WHERE tx_id=?", (last,)
            )
        else:
            self.db.execute(
                """UPDATE tsl_state_records SET status='ROLLED_BACK'
                WHERE tx_id BETWEEN ? AND ? AND status='TENTATIVE'""",
                (last - count + 1, last),
            )
        checkpoint = self.db.execute("""SELECT fluid_blob_uri,struct_blob_uri,merkle_digest
          FROM tsl_state_records WHERE status='COMMITTED' ORDER BY tx_id DESC LIMIT 1""").fetchone()
        self.db.commit()
        return checkpoint

    def verify(self):
        db = sqlite3.connect(
            (self.root / "ledger.sqlite").resolve().as_uri() + "?mode=ro", uri=True
        )
        parent = GENESIS
        try:
            for (
                row
            ) in db.execute("""SELECT tx_id,sim_time,status,prev_merkle,merkle_digest,
                fluid_blob_uri,struct_blob_uri,remap_blob_uri FROM tsl_state_records ORDER BY tx_id"""):
                tx, t, status, prev, key, *fields = row
                if prev != parent or digest(prev, t, fields) != key:
                    raise ValueError(f"Broken chain at transaction {tx}")
                for uri in fields:
                    self.get(uri)
                if status == "COMMITTED":
                    parent = key
            if parent == GENESIS:
                raise ValueError("Missing seed")
            return parent
        finally:
            db.close()
