"""Independent projection checks for the paired binary batch census."""
from fractions import Fraction as F
from itertools import combinations, product
import unittest

from scripts import batch_insertion as study


class BatchInsertionTests(unittest.TestCase):
    def test_every_maximizer_against_projected_rows(self):
        truth = (1, 0, 1, 1, 0)
        rows = [row for row in product((0, 1), repeat=5)
                if sum(a != b for a, b in zip(row, truth)) in (1, 2)]
        supports = {row: frozenset(i for i in range(5) if row[i] != truth[i])
                    for row in rows}
        self.assertCountEqual(study.SUPPORTS, supports.values())
        for triple in combinations(rows, 3):
            wrong = tuple(supports[row] for row in triple)
            absent = study.selections(wrong)
            present = study.selections(wrong + (study.REFERENCE,))
            for k, before, after in zip(range(1, 6), absent, present, strict=True):
                hits, scores = {}, {}
                for inputs in combinations(range(5), k):
                    q = frozenset(inputs)
                    projected = [tuple(row[i] for i in inputs) for row in (*triple, truth)]
                    hits[q] = sum(row != projected[-1] for row in projected[:-1])
                    scores[q] = sum(a != b for a, b in combinations(projected[:-1], 2))
                    self.assertEqual(study.detected(q, wrong), hits[q])
                for (exact, greedy), inserted in ((before, False), (after, True)):
                    pairs = {q: score + inserted * hits[q] for q, score in scores.items()}
                    best = max(pairs.values())
                    ties = [q for q in pairs if pairs[q] == best]
                    self.assertEqual(exact, dict.fromkeys(ties, F(1, len(ties))))
                    self.assertTrue(greedy.keys() <= exact.keys())
                    self.assertEqual(sum(greedy.values()), 1)
                    self.assertGreater(min(greedy.values()), 0)
                self.assertLessEqual(max(hits[q] for q in before[0]),
                                     min(hits[q] for q in after[0]))

    def test_greedy_can_skip_tied_optima(self):
        wrong = tuple(map(frozenset, [(0,), (1,), (0, 2)]))
        exact, greedy = list(study.selections(wrong + (study.REFERENCE,)))[1]
        q01, q02, q12 = map(frozenset, [(0, 1), (0, 2), (1, 2)])
        self.assertEqual(exact, {q01: F(1, 3), q02: F(1, 3), q12: F(1, 3)})
        self.assertEqual(greedy, {q01: F(1, 2), q02: F(1, 2)})
        self.assertEqual(study._rate(exact, wrong), F(7, 9))
        self.assertEqual(study._rate(greedy, wrong), F(5, 6))

    def test_zero_gain_extensions_merge_all_orders(self):
        laws = study.selections((frozenset({0}), study.REFERENCE))
        for k, (exact, greedy) in enumerate(laws, 1):
            self.assertEqual(greedy, exact)
            self.assertTrue(all(0 in q and len(q) == k for q in greedy))
            self.assertEqual(sum(greedy.values()), 1)

    def test_paired_census(self):
        report = study.run()
        self.assertEqual(report["support_sets"], 455)
        self.assertEqual(report["panels"], 14560)
        expected = [
            # The first row reproduces run_reference_inclusion.binary_panels.
            ("601/1365", "167/273", "601/1365", "167/273", 380),
            ("5/7", "3422/4095", "5/7", "79/91", 380),
            ("46663/57330", "1", "3467/4095", "1", 435),
            ("1262/1365", "1", "551/585", "1", 325),
            ("1", "1", "1", "1", 0),
        ]
        for k, (row, values) in enumerate(zip(report["results"], expected, strict=True), 1):
            self.assertEqual(row["k"], k)
            self.assertEqual(row["greedy_suboptimal_pair_coverage_sets"],
                             {"absent": 0, "present": 0})
            a, b, ga, gb, increases = values
            for policy, absent, present in (("exact", a, b), ("greedy", ga, gb)):
                self.assertEqual(row[policy], {
                    "absent": absent, "present": present, "gain": str(F(present) - F(absent)),
                    "increases": increases, "ties": 455 - increases, "decreases": 0,
                })
