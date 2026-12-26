CREATE TABLE tsl_state_records (
    tx_id           INTEGER PRIMARY KEY AUTOINCREMENT,
    sim_time        REAL NOT NULL,
    dt_used         REAL NOT NULL,
    sub_iter_k      INTEGER NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('TENTATIVE', 'COMMITTED', 'ROLLED_BACK')),
    fluid_blob_uri  TEXT NOT NULL,
    struct_blob_uri TEXT NOT NULL,
    remap_blob_uri  TEXT NOT NULL,
    residual_norm   REAL NOT NULL,
    prev_merkle     TEXT NOT NULL,
    merkle_digest   TEXT NOT NULL,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX idx_tsl_committed ON tsl_state_records (status, sim_time DESC);
