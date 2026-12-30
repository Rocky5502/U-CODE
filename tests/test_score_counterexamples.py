"""Independent checks of the insertion proofs on small synthetic panels."""
from fractions import Fraction
from itertools import combinations, combinations_with_replacement, product
from math import prod
import unittest

from scripts import score_counterexamples as study
from scripts.vote_baselines import freeze_choices


class ScoreInsertionTests(unittest.TestCase):
    def test_all_two_input_ternary_panels(self):
        truth = (0, 0)
        rows = [row for row in product(range(3), repeat=2) if row != truth]
        for r in range(1, len(rows) + 1):
            for wrong in combinations(rows, r):
                absent = freeze_choices(wrong)
                present = freeze_choices((*wrong, truth))
                hits = [sum(row[i] != truth[i] for row in wrong) for i in range(2)]
                for name, cost in (("shannon_vote_entropy", study.entropy_cost),
                                   ("least_confidence", max)):
                    result = study.compare(wrong, truth, cost)
                    a, b = absent[name], present[name]
                    for condition, choices in (("absent", a), ("present", b)):
                        scored = result[condition]
                        self.assertEqual(scored["trace"][0]["winners"], list(choices))
                        rate = Fraction(sum(hits[i] for i in choices), len(choices) * r)
                        self.assertEqual(Fraction(scored["detection"]), rate)
                    old = Fraction(result["absent"]["detection"])
                    new = Fraction(result["present"]["detection"])
                    self.assertGreaterEqual(new, old)
                    if name == "shannon_vote_entropy":
                        self.assertEqual(new > old, a != b)
                        self.assertLessEqual(max(hits[i] for i in a), min(hits[i] for i in b))
                    else:
                        self.assertTrue(set(a) <= set(b) or set(b) <= set(a))
                        for priority in (min, max):
                            self.assertLessEqual(hits[priority(a)], hits[priority(b)])
                        if a != b and old == new:
                            self.assertGreaterEqual(r, 3)
                            self.assertTrue(set(a) < set(b))

    def test_strict_entropy_gain_and_least_confidence_boundaries(self):
        report = study.run()
        gain = report["shannon_strict_gain"]
        self.assertEqual(gain["absent"]["trace"][0]["winners"], [0])
        self.assertEqual(gain["present"]["trace"][0]["winners"], [1])
        self.assertEqual(gain["absent"]["detection"], "1/2")
        self.assertEqual(gain["present"]["detection"], "1")

        entry = report["least_confidence_equal_despite_entry"]
        self.assertEqual(entry["absent"]["trace"][0]["winners"], [0])
        self.assertEqual(entry["present"]["trace"][0]["winners"], [0, 1])
        for condition in ("absent", "present"):
            self.assertEqual(entry[condition]["detection"], "2/3")
            # Switching between persistent ties can turn 3 hits into 2.
            tied = report["least_confidence_common_ties"][condition]
            self.assertEqual(tied["hits"], [3, 2])
            self.assertEqual(tied["detection"], "5/6")

    def test_greedy_entropy_unique_at_every_step(self):
        example = study.run()["greedy_shannon_loss"]
        wrong, truth = example["wrong"], example["truth"]
        for condition, path, rate in (("absent", (0, 2), "1"), ("present", (1, 2), "6/7")):
            voters = wrong if condition == "absent" else (*wrong, truth)
            result = example[condition]
            self.assertEqual(result["detection"], rate)
            for step, winner in enumerate(path):
                remaining = [i for i in range(len(truth)) if i not in path[:step]]
                # Keep a separate answer tuple per extension. Full rows are
                # still distinct, so freeze_choices retains every voter.
                rows = [tuple(tuple(row[j] for j in (*path[:step], i)) for i in remaining)
                        for row in voters]
                choices = freeze_choices(rows)["shannon_vote_entropy"]
                self.assertEqual([remaining[i] for i in choices], [winner])
                self.assertEqual(result["trace"][step]["winners"], [winner])
            missed = [row for row in wrong if all(row[i] == truth[i] for i in path)]
            self.assertEqual(missed, [] if condition == "absent" else ["1000"])

    def test_optimal_pairs_on_the_same_greedy_example(self):
        example = study.run()["greedy_shannon_loss"]
        pairs = tuple(combinations(range(4), 2))

        def project(row):
            return tuple((row[i], row[j]) for i, j in pairs)

        wrong = tuple(map(project, example["wrong"]))
        truth = project(example["truth"])
        for cost, before, after in ((study.entropy_cost, "13/14", "1"),
                                    (max, "6/7", "13/14")):
            result = study.compare(wrong, truth, cost)
            self.assertEqual(result["absent"]["detection"], before)
            self.assertEqual(result["present"]["detection"], after)

    def test_minimality_by_independent_vote_multisets(self):
        # Label 0 denotes the true answer. At most r other labels are needed.
        for r in range(1, 8):
            profiles = set()
            for votes in combinations_with_replacement(range(r + 1), r):
                rest = tuple(sorted(votes.count(v) for v in set(votes) - {0}))
                inserted = (*votes, 0)
                profiles.add((prod(votes.count(v) for v in votes),
                              prod(inserted.count(v) for v in inserted),
                              votes.count(0), rest))
            reversals = [b for a, b in product(profiles, repeat=2)
                         if a[0] < b[0] and a[1] > b[1]]
            survivors = sum(b[2] > 0 for b in reversals)
            self.assertEqual(study.reversal_counts(r), {
                "wrong": r, "profiles": len(profiles), "strict_reversals": len(reversals),
                "reversals_leaving_survivors": survivors,
            })
            self.assertEqual(bool(reversals), r >= 4)
            self.assertEqual(survivors, 4 if r == 7 else 0)

    def test_invalid_panels_and_budget(self):
        for wrong in ((), ("01", "01"), ("00",), ("1",)):
            with self.assertRaises(ValueError):
                study.compare(wrong, "00", max)
        for steps in (0, 3):
            with self.assertRaises(ValueError):
                study.compare(("01",), "00", max, steps)
        with self.assertRaisesRegex(ValueError, "unique winner"):
            study.compare(("01", "10"), "00", max, steps=2)
