import unittest

import pandas as pd

from evaluate import compare_pandas_table


class TestColumnAssignment(unittest.TestCase):
    def test_repeated_gold_column_needs_distinct_predictions(self):
        gold = pd.DataFrame([[1, 1], [2, 2]])
        pred = pd.DataFrame([[1, 7], [2, 8]])
        self.assertEqual(compare_pandas_table(pred, gold), 0)
        self.assertEqual(compare_pandas_table(pred, gold, condition_cols=[0]), 1)
        self.assertEqual(compare_pandas_table(gold, gold), 1)

    def test_overlapping_tolerances_can_require_reassignment(self):
        # Only the first prediction can satisfy the second gold column.
        gold = pd.DataFrame([[0.009, 0.0]])
        pred = pd.DataFrame([[0.0, 0.018]])
        self.assertEqual(compare_pandas_table(pred, gold), 1)
        self.assertEqual(compare_pandas_table(pred.iloc[:, :1], gold), 0)

    def test_unordered_rows_and_extra_columns(self):
        gold = pd.DataFrame([[1, 4], [2, 3]])
        pred = pd.DataFrame([[3, 2, 10], [4, 1, 20]])
        self.assertEqual(compare_pandas_table(pred, gold, ignore_order=True), 1)
        self.assertEqual(compare_pandas_table(pred, gold), 0)
