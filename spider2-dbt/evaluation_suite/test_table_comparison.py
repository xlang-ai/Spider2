import tempfile
import unittest
from pathlib import Path

import duckdb
import pandas as pd

from eval_utils import compare_pandas_table, duckdb_match


class TestNumericComparison(unittest.TestCase):
    def test_different_large_ids(self):
        for ignore_order in (True, False):
            for key in (10**9, 2**53, float(2**53)):
                with self.subTest(ignore_order=ignore_order, key=key):
                    gold = pd.DataFrame({"id": [key]})
                    pred = pd.DataFrame({"id": [int(key) + 1]})
                    self.assertEqual(compare_pandas_table(pred, gold, ignore_order=ignore_order), 0)

    def test_duckdb_preserves_integer_ids_next_to_floats(self):
        with tempfile.TemporaryDirectory() as tmp:
            gold = str(Path(tmp) / "gold.duckdb")
            pred = str(Path(tmp) / "pred.duckdb")
            for path, key in [(gold, 2**53), (pred, 2**53 + 1)]:
                with duckdb.connect(path) as db:
                    db.execute("CREATE TABLE orders AS SELECT ?::BIGINT AS id, 1.5::DOUBLE AS amount", [key])
            self.assertEqual(duckdb_match(pred, gold, ignore_orders=[True]), 0)
            self.assertEqual(duckdb_match(pred, gold, condition_cols=[[1]]), 1)

    def test_numeric_order_across_power_of_ten(self):
        gold = pd.DataFrame({"value": [9.999, 2.0, None]})
        pred = pd.DataFrame({"price": [None, 2.0, 10.0]})
        self.assertEqual(compare_pandas_table(pred, gold, ignore_order=True), 1)
        self.assertEqual(compare_pandas_table(pred, gold), 0)

    def test_absolute_tolerance_at_large_magnitudes(self):
        gold = pd.DataFrame({"value": [1e10]})
        for offset, expected in [(0.005, 1), (0.02, 0)]:
            with self.subTest(offset=offset):
                pred = pd.DataFrame({"value": [1e10 + offset]})
                self.assertEqual(compare_pandas_table(pred, gold), expected)

    def test_strings_and_numbers_stay_distinct(self):
        gold = pd.DataFrame({"value": [2, "10", None]})
        pred = pd.DataFrame({"value": ["10", None, 2.0]})
        self.assertEqual(compare_pandas_table(pred, gold, ignore_order=True), 1)
        pred["value"] = [10, None, 2]
        self.assertEqual(compare_pandas_table(pred, gold, ignore_order=True), 0)
