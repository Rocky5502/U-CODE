"""Paired reference-inclusion controls. No model or benchmark execution."""
from fractions import Fraction as F
from itertools import combinations, product
import json
from pathlib import Path
import unittest

from scripts import run_reference_inclusion as study


class ReferenceInclusionTests(unittest.TestCase):
    def test_replacement_can_lower_detection_at_constant_width(self):
        scores = study.compare(((0, 1, 1), (1, 0, 1), (1, 1, 0), (1, 1, 1)), (0, 0, 0))
        self.assertEqual(scores.absent, F(3, 4))
        self.assertEqual(scores.present, F(3, 4))
        self.assertEqual(scores.replacement, F(2, 3))

    def test_figure_data_reproduces_both_controls(self):
        root = Path(__file__).resolve().parents[1]
        data = root / "data" / "formal_verification" / "reference_inclusion.json"
        self.assertTrue(data.is_file())
        self.assertEqual(json.loads(data.read_text()), study.run())

    def test_shared_error_outranks_split_only_after_insertion(self):
        scores = study.compare(((1, 0), (1, 1)), (0, 0))
        self.assertEqual(scores.uniform, F(3, 4))
        self.assertEqual(scores.absent, F(1, 2))
        self.assertEqual(scores.present, F(3, 4))
        self.assertEqual(scores.guarded_absent, F(5, 8))
        self.assertEqual(scores.guarded_present, F(3, 4))
        self.assertEqual(scores.replacement, F(1))
        self.assertEqual(scores.shared_inputs, 1)

    def test_single_wrong_behavior_and_uniform_fallback(self):
        scores = study.compare(((0, 1, 0),), (0, 0, 0))
        self.assertEqual(scores.absent, F(1, 3))
        self.assertEqual(scores.present, 1)
        self.assertIsNone(scores.replacement)

    def test_invalid_denominators_rejected(self):
        for panel in [(), ((0, 0),), ((1, 0), (1, 0)), ((1,),)]:
            with self.subTest(panel=panel), self.assertRaises(ValueError):
                study.compare(panel, (0, 0))

    def test_exact_counts_against_pair_enumeration(self):
        def rate(voters, scored):
            split = [sum(a[x] != b[x] for a, b in combinations(voters, 2))
                     for x in range(3)]
            ties = [x for x in range(3) if split[x] == max(split)]
            return F(sum(row[x] != 0 for row in scored for x in ties),
                     len(ties) * len(scored))

        truth = (0, 0, 0)
        rows = tuple(product(range(3), repeat=3))[1:]
        for wrong in combinations(rows, 3):
            outcome = study.compare(wrong, truth)
            self.assertEqual(outcome.absent, rate(wrong, wrong))
            self.assertEqual(outcome.present, rate(wrong + (truth,), wrong))
            self.assertGreaterEqual(outcome.present, outcome.absent)
            self.assertEqual(outcome.guarded_present - outcome.guarded_absent,
                             (outcome.present - outcome.absent) / 2)
            expected = sum(rate(pair + (truth,), pair)
                           for pair in combinations(wrong, 2)) / 3
            self.assertEqual(outcome.replacement, expected)

    def test_summary_weights_wrong_behaviors_and_excludes_singletons_from_swap(self):
        small = study.compare(((1, 0),), (0, 0))
        large = study.compare(((1, 0), (1, 1)), (0, 0))
        report = study.summarize([small, large])
        self.assertEqual(report["wrong"], 3)
        self.assertEqual(report["uniform"], "2/3")
        self.assertEqual(report["present"], "5/6")
        self.assertEqual(report["replacement_control"]["panels"], 1)
        self.assertEqual(report["replacement_control"]["with_reference"], "1")
        self.assertEqual(report["replacement_control"]["without_reference"], "1/2")
