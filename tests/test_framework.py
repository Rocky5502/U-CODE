import unittest
from fractions import Fraction
from unittest.mock import patch

from ucode import framework
from ucode.contract_benchmark import build_tasks
from ucode.query_baselines import GUARDED_FRONTIER, MAX_GINI, UNIFORM_RANDOM


class FrameworkTests(unittest.TestCase):
    def setUp(self):
        self.full, self.sparse = build_tasks()[:2]
        self.good = ["+", ["*", 2, "x"], 1]
        self.bad = ["+", self.good, ["max", 0, ["-", 1, ["abs", ["-", "x", 1]]]]]

    def test_single_point_error_detection(self):
        result = framework.select(self.sparse, [self.good, self.bad])
        self.assertEqual(result.rejected, 0)
        self.assertEqual(result.laws[MAX_GINI], ((1, Fraction(1)),))
        out = framework.audit(result, self.full)
        self.assertEqual(out["wrong"], 1)
        self.assertEqual(out["expected_hits"][GUARDED_FRONTIER], Fraction(15, 28))
        self.assertEqual(out["expected_hits"][UNIFORM_RANDOM], Fraction(1, 14))

    def test_unanimity_duplicates_and_empty_panel(self):
        result = framework.select(self.sparse, [self.bad, self.bad])
        self.assertEqual(result.laws[GUARDED_FRONTIER], result.laws[UNIFORM_RANDOM])
        self.assertEqual(framework.audit(result, self.full)["wrong"], 2)
        self.assertEqual(framework.select(self.sparse, [0]).laws[MAX_GINI], ())
        self.assertEqual(framework.select(self.sparse, [self.good, 0]).rejected, 1)
        self.assertFalse(framework.select(self.sparse, []).unanimous)

    def test_fail_closed(self):
        with patch.object(framework, "replay", return_value=False):
            with self.assertRaises(ValueError):
                framework.select(self.sparse, [self.good])
        with self.assertRaises(ValueError):
            framework.select(self.full, [self.good])
        result = framework.select(self.sparse, [self.good])
        with self.assertRaises(ValueError):
            framework.audit(result, build_tasks()[2])
        with self.assertRaises(TypeError):
            result.laws[MAX_GINI] = ()

    def test_holdout_has_no_influence_on_policy(self):
        result = framework.select(self.sparse, [self.good])
        changed = dict(self.full, obligations=[[x, y+int(x == 2)] for x,y in self.full["obligations"]])
        self.assertEqual(framework.audit(result, changed)["wrong"], 1)
        self.assertEqual(framework.audit(result, self.full)["wrong"], 0)
        with self.assertRaises(ValueError):
            framework.audit(result, dict(self.full, obligations=[[x, y+1] for x,y in self.full["obligations"]]))
