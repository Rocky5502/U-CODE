"""Independent checks of one-query probe and voter sensitivity."""
from fractions import Fraction as F
from itertools import combinations
from math import comb
import unittest

from scripts import panel_sensitivity as study


def direct_hits(voters, probes, wrong, truth):
    """Count pairs directly, then score the tied choices on all wrong rows."""
    splits = {x: sum(a[x] != b[x] for a, b in combinations(voters, 2)) for x in probes}
    best = max(splits.values())
    ties = [x for x in probes if splits[x] == best]
    return F(sum(row[x] != truth[x] for row in wrong for x in ties), len(ties))


class PanelSensitivityTests(unittest.TestCase):
    def test_both_sweeps_against_explicit_subsets_and_pair_counts(self):
        truth = (0, 0, 0, 0, 0)
        wrong = ((1, 0, 2, 0, 0), (1, 1, 1, 0, 0), (1, 1, 0, 2, 0), (1, 0, 0, 0, 0))
        result = study.summarize([(wrong, truth)])
        probes = tuple(range(len(truth)))
        for suffix, extra in [("without_reference", ()), ("with_reference", (truth,))]:
            key = f"gini_{suffix}_exact"
            for k, row in enumerate(result["probe_sweep"], 1):
                hits = sum(direct_hits(wrong + extra, subset, wrong, truth)
                           for subset in combinations(probes, k))
                self.assertEqual(row["available_probes"], k)
                self.assertEqual(F(row[key]), hits / comb(len(probes), k) / len(wrong))
            for k, row in enumerate(result["candidate_sweep"], 1):
                hits = sum(direct_hits(subset + extra, probes, wrong, truth)
                           for subset in combinations(wrong, k))
                self.assertEqual(row["wrong_candidate_cap"], k)
                self.assertEqual(F(row[key]), hits / comb(len(wrong), k) / len(wrong))

    def test_pool_weights_and_caps_keep_all_wrong_rows(self):
        small = (((1, 0),), (0, 0))
        large = (((1, 0), (1, 1), (2, 1)), (0, 0))
        result = study.summarize([small, large])
        self.assertEqual(result["panels"], 2)
        self.assertEqual(result["wrong_behaviors"], 4)
        self.assertEqual(result["candidate_subsets_enumerated"], 8)
        rows = result["candidate_sweep"]
        self.assertEqual([r["wrong_voters_total"] for r in rows], [2, 3, 4])
        self.assertEqual([r["panels_reaching_cap"] for r in rows], [2, 1, 1])
        self.assertTrue(all(r["uniform_exact"] == "3/4" for r in rows))
        self.assertEqual(rows[0]["gini_without_reference_exact"], "3/4")
        self.assertEqual(rows[0]["gini_with_reference_exact"], "11/12")
        self.assertEqual(rows[-1]["gini_without_reference_exact"], "3/4")
        self.assertEqual(rows[-1]["gini_with_reference_exact"], "1")

    def test_unavailable_errors_and_zero_disagreement(self):
        result = study.summarize([(((1, 0, 0),), (0, 0, 0))])
        probes = result["probe_sweep"]
        self.assertEqual([r["gini_without_reference_exact"] for r in probes], ["1/3"] * 3)
        self.assertEqual([r["gini_with_reference_exact"] for r in probes], ["1/3", "2/3", "1"])
        self.assertEqual([r["uniform_exact"] for r in probes], ["1/3"] * 3)

    def test_full_mutation_population_reproduces_reference_inclusion(self):
        panels = list(study.mutation_panels())
        self.assertEqual(len(panels), 21)
        self.assertEqual(sum(len(wrong) for wrong, _ in panels), 159)
        self.assertEqual(len(study.PROBES), 14)
        absent, present, uniform = F(), F(), F()
        for wrong, truth in panels:
            errors = [sum(row[x] != y for row in wrong) for x, y in enumerate(truth)]
            uniform += F(sum(errors), len(errors))
            absent += study._probe_curve(wrong, errors)[-1]
            present += study._probe_curve(wrong + (truth,), errors)[-1]
        self.assertEqual(uniform / 159, F(37, 106))
        self.assertEqual(absent / 159, F(1976, 3339))
        self.assertEqual(present / 159, F(107, 159))

    def test_invalid_panels(self):
        for panels in [[], [((), (0,))], [(((0,),), (0,))], [(((1,), (1,)), (0,))],
                       [(((1, 0),), (0,))], [(((1,),), (0,)), (((0, 1),), (0, 0))]]:
            with self.subTest(panels=panels), self.assertRaises(ValueError):
                study.summarize(panels)
