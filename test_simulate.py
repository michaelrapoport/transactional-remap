import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import yaml

from ledger import Store
from physics import (
    FluidPMC,
    StructPMC,
    conservative_linear_1d,
    consistent_linear_1d,
    integral,
)
from simulate import FloorFault, run


class Mapping(unittest.TestCase):
    def test_displacement(self):
        self.assertEqual(consistent_linear_1d([1, 3, 2], 5), [1, 2, 3, 2.5, 2])

    def test_traction(self):
        p = [1, 6, 4, 1]
        self.assertNotAlmostEqual(integral(p), integral(consistent_linear_1d(p, 5)))
        self.assertAlmostEqual(integral(p), integral(conservative_linear_1d(p, 5)))

    def test_zero_net_target(self):
        p = [1, 3, 0, -2, -1]
        result = conservative_linear_1d(p, 3)
        for sign in (1, -1):

            def part(a, sign=sign):
                return integral([max(0, sign * v) for v in a])

            self.assertAlmostEqual(part(p), part(result))

    def test_unresolved_peak(self):
        with self.assertRaises(ValueError):
            conservative_linear_1d([0, 1, 0], 2)


class Benchmark(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name) / "result"
        self.cfg = yaml.safe_load(Path(__file__).with_name("coupling.yaml").read_text())
        self.store = Store(self.out)

    def execute(self, **kwargs):
        self.cfg["simulation"].update(kwargs)
        with redirect_stdout(io.StringIO()):
            return run(yaml.safe_dump(self.cfg), self.out)

    def rows(self, query):
        with closing(sqlite3.connect(self.out / "ledger.sqlite")) as db, db:
            return db.execute(query).fetchall()

    def test_trace_and_restore(self):
        self.cfg["couplings"].reverse()
        with (
            patch.object(
                FluidPMC, "restore", autospec=True, side_effect=FluidPMC.restore
            ) as fluid,
            patch.object(
                StructPMC, "restore", autospec=True, side_effect=StructPMC.restore
            ) as structure,
        ):
            self.assertEqual(self.execute(), self.store.verify())
        commits = self.rows("""SELECT sim_time, sub_iter_k,residual_norm,fluid_blob_uri,struct_blob_uri
              FROM tsl_state_records WHERE status='COMMITTED' ORDER BY tx_id""")
        self.assertEqual(
            [(t, k) for t, k, *_ in commits],
            [(0, 0), (0.1, 5), (0.15, 3), (0.2, 3), (0.25, 3), (0.3, 3)],
        )
        self.assertEqual(
            [f"{r[2]:.4e}" for r in commits[1:]],
            ["6.1479e-06", "3.5833e-05", "2.1898e-05", "2.1697e-05", "2.1492e-05"],
        )
        for mock, uri in zip((fluid, structure), commits[1][3:]):
            mock.assert_called_once()
            self.assertEqual(mock.call_args.args[1], self.store.get(uri))
        rejected = self.rows(
            "SELECT sim_time,residual_norm FROM tsl_state_records WHERE status='ROLLED_BACK' ORDER BY tx_id"
        )
        self.assertEqual([t for t, _ in rejected], [0.2] * 5)
        self.assertEqual(f"{rejected[-1][1]:.4e}", "4.6346e-01")
        for p, q in self.rows(
            "SELECT fluid_blob_uri,remap_blob_uri FROM tsl_state_records"
        ):
            self.assertAlmostEqual(
                integral(self.store.get(p)), integral(self.store.get(q)), places=10
            )

    def test_floor(self):
        with self.assertRaises(FloorFault):
            self.execute(max_sub_iterations=1)
        self.assertEqual(
            self.rows(
                "SELECT dt_used FROM tsl_state_records WHERE status='ROLLED_BACK' ORDER BY tx_id"
            ),
            [(0.1,), (0.05,), (0.025,), (0.0125,)],
        )
        self.store.verify()

    def test_horizon(self):
        self.execute(t_end=0.14)
        self.assertEqual(
            self.rows("SELECT max(sim_time) FROM tsl_state_records"), [(0.14,)]
        )

    def test_invalid_factor(self):
        with self.assertRaises(ValueError):
            self.execute(adaptive_rollback_factor=1)

    def test_modified_blob(self):
        self.execute()
        next(self.store.blobs.iterdir()).write_bytes(b"oops")
        with self.assertRaisesRegex(ValueError, "Corrupt field"):
            self.store.verify()

    def test_modified_link(self):
        self.execute()
        self.rows("UPDATE tsl_state_records SET prev_merkle='bad' WHERE tx_id=3")
        with self.assertRaisesRegex(ValueError, "Broken chain"):
            self.store.verify()
