import json
import tempfile
import unittest
from pathlib import Path

from reproduce import check_path, choose, inspect_serial, reproduce


class Whitepaper(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.out = Path(tmp.name) / "experiments"
        cls.report = reproduce(cls.out)

    def test_expected_cases(self):
        cases = self.report["cases"]
        self.assertEqual(len(cases), 9)
        self.assertEqual([c["iterations"] for c in cases[:3]], [22, 20, 10])
        self.assertTrue(cases[2]["floor_fault"])
        self.assertIsNone(cases[2]["difference"])
        self.assertEqual(
            json.loads((self.out / "summary.json").read_text()), self.report
        )
        self.assertNotIn(
            "__RUN_DATA__", (self.out / "report.html").read_text(encoding="utf8")
        )

    def test_selection(self):
        cases = self.report["cases"]
        self.assertEqual(choose(cases, 0.01)["case"], "small")
        self.assertEqual(choose(cases, 0.1)["case"], "step-0.06")
        bad = {**cases[1], "iterations": 1, "max_load_error": 0.02}
        self.assertEqual(choose([bad, *cases], 0.01)["iterations"], 20)
        with self.assertRaises(ValueError):
            choose([bad], 0.01)

    def test_branch_and_transfer(self):
        rows = inspect_serial(self.out / "adaptive")
        self.assertLess(rows[10]["load_error"], rows[10]["raw_error"])
        self.assertTrue(check_path(rows, 0.1, 0.0125))
        for index, change in [
            (11, {"target": 0.25}),
            (6, {"status": "TENTATIVE"}),
            (2, {"k": 4}),
        ]:
            altered = rows.copy()
            altered[index] = {**rows[index], **change}
            with self.assertRaises(ValueError):
                check_path(altered, 0.1, 0.0125)
