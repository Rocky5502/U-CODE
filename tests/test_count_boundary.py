"""Independent checks of the insertion counts and their populations."""
from collections import defaultdict
from fractions import Fraction as F
from itertools import combinations, permutations, product
import json
from pathlib import Path
from statistics import mean
from tempfile import TemporaryDirectory
import unittest

from scripts import count_boundary as study


def direct_counts(wrong, truth):
    """Enumerate every ordered pair and score each population from scratch."""
    changes = defaultdict(list)
    for h, j in permutations(wrong, 2):
        common = tuple(v for v in wrong if v != h and v != j)
        voters = common + (j,)
        populations = dict(common_count=common, voter_count=voters, held_out=(h,),
                           matched_count=common + (h,), protected_count=wrong)
        for sign, rows in ((-1, voters), (1, voters + (truth,))):
            scores = [sum(a != b for a, b in combinations(column, 2))
                      for column in zip(*rows, strict=True)]
            for name, population in populations.items():
                detection = mean(F(sum(v[i] != truth[i] for v in population))
                                 for i, score in enumerate(scores) if score == max(scores))
                changes[name].append(sign * detection)
    return {k: 2 * mean(values) for k, values in changes.items()}


class CountBoundaryTests(unittest.TestCase):
    def test_extremal_loss_set_against_exhaustive_outside_rows(self):
        truth = (0, 0, 0)
        for voters in combinations(list(product(range(3),repeat=3))[1:], 2):
            z = study.insertion(voters, truth)
            def loss(row):
                return study.hits(row,truth,z['old']) - study.hits(row,truth,z['new'])
            self.assertEqual(z['tv'],max(loss(row) for row in product((0,1),repeat=3)))
            if z['capacity'] is None:
                self.assertEqual(z['old'],z['new'])
                continue
            score = z['voter_gain']
            for j in range(z['capacity']+1):
                witness = tuple(3+j if i in z['loss_set'] else 0 for i in range(3))
                score -= loss(witness)
                self.assertEqual(score < 0,j == z['capacity'])

    def test_six_ordered_pairs(self):
        result = study.matched_mask(("01", "10", "11"), "00")
        self.assertEqual(result["ordered_pairs"], 6)
        self.assertEqual(result["changes"], dict(
            voter_rate=F(1, 6), common_rate=F(1, 6), voter_count=F(1, 3),
            common_count=F(1, 6), held_out=F(-1, 3),
            protected_count=0, matched_count=F(-1, 6)))

    def test_enumerate_ordered_pairs_binary_and_multivalued(self):
        rows = tuple(product(range(2), repeat=3))
        panels = [(w, rows[0]) for r in range(3, 8) for w in combinations(rows[1:], r)]
        panels.append((("012", "100", "101", "002", "200"), "102"))
        for wrong, truth in panels:
            result = study.matched_mask(wrong, truth)["changes"]
            for key, value in direct_counts(wrong, truth).items():
                self.assertEqual(result[key], value)
            self.assertEqual(result["common_rate"], result["voter_rate"])
            self.assertGreaterEqual(result["protected_count"], 0)

    def test_every_priority_pair_is_attainable(self):
        choices = [x for n in range(1, 5) for x in combinations(range(4), n)]
        for old, new in product(choices, repeat=2):
            pairs = [(min(old, key=p.index), min(new, key=p.index))
                     for p in permutations(range(4))]
            self.assertEqual(set(study.shared_choices(old, new)), set(pairs))
            self.assertEqual(F(sum(a != b for a, b in pairs), len(pairs)),
                             1 - F(len(set(old) & set(new)), len(set(old) | set(new))))

    def test_equal_size_protects_in_expectation_but_a_priority_can_lose(self):
        voters = ((0, 0, 1), (0, 1, 1), (1, 1, 2), (2, 2, 2))
        targets = ((1, 0, 0), (2, 0, 0))
        result = study.pair_effect(voters, targets, range(3))
        self.assertEqual((result["old"], result["new"]), ((0, 1), (1, 2)))
        self.assertEqual((result["u"], result["v"]), (F(1, 2), F(1, 2)))
        self.assertEqual(result["switch"], F(2, 3))
        self.assertEqual(result["voter_gain"], 1)
        self.assertEqual(result["losses"], [F(1, 2), F(1, 2)])
        self.assertFalse(result["losing"])
        self.assertTrue(result["priority_loss"])
        # The order 0,1,2 takes 0 then 1, losing both targets for one voter.
        self.assertEqual(sum((v[1] != 0) - (v[0] != 0) for v in voters + targets), -1)

    def test_disjoint_maximizers_and_two_full_losses(self):
        voters = ((0, 1), (0, 2), (1, 1), (2, 2))
        r = study.pair_effect(voters, ((1, 0), (2, 0)), range(2))
        self.assertEqual((r["old"], r["new"]), ((0,), (1,)))
        self.assertEqual((r["u"], r["v"], r["tv"], r["voter_gain"]), (1, 1, 1, 2))
        self.assertEqual(r["losses"], [1, 1])
        self.assertFalse(r["priority_loss"])
        self.assertFalse(r["losing"])

    def test_sharpness_and_voter_multiplicity(self):
        examples = study.examples()
        sharp = examples["two_targets"]
        self.assertEqual(sharp["voter_gain"], sharp["tv"])
        self.assertEqual(sharp["combined_change"], F(-1, 2))
        weighted = examples["repeated_voter"]
        self.assertEqual(weighted["combined_change"], 0)
        self.assertEqual(weighted["distinct_combined_change"], F(-1, 2))

    def test_least_confidence_loses_one_target_without_losing_voters(self):
        r = study.least_confidence()
        self.assertEqual(r["old"]["largest_buckets"], (2, 3, 3))
        self.assertEqual(r["new"]["largest_buckets"], (3, 3, 4))
        self.assertEqual((r["old"]["choices"], r["new"]["choices"]), ((0,), (0, 1)))
        self.assertEqual((r["old"]["voters"], r["new"]["voters"]), (3, 3))
        self.assertEqual(r["combined_change"], F(-1, 2))

    def test_distinct_targets_with_identical_error_positions(self):
        source = dict(m=3, partitions=[[0, 0, 1], [0, 0, 1], [0, 0, 0]])
        target = dict(m=3, partitions=[[1, 0, 0], [1, 0, 0], [2, 0, 0], [3, 0, 0]])
        r = study.observed([("x", source, target)])
        self.assertEqual(r["counts"]["loss_masks"], 1)
        self.assertEqual(r["counts"]["loss_pairs"], 3)
        self.assertEqual(r["reversals"][0]["visible"], 1)
        self.assertEqual(r["reversals"][0]["combined_change"], F(-1, 2))
        with self.assertRaises(ValueError):
            study.observed([("x", source, target)] * 2)

    def test_threshold_and_task_weighting(self):
        losing = ("01", "10", "11")
        tied = ("11", "12", "21", "22")
        report = study.matched([("a", losing, "00"), ("a", tied, "00"),
                                ("b", tied, "00"), ("c", losing[:2], "00")])
        all_rows = report["all"]
        self.assertEqual((all_rows["tasks"], all_rows["masks"], all_rows["ordered_pairs"]),
                         (2, 3, 30))
        self.assertEqual(all_rows["mean_changes"]["matched_count"], F(-1, 24))
        self.assertEqual(report["wider"]["matched_loss_masks"], 0)
        self.assertEqual(report["wider"]["masks"], 2)
        for bad in (("01", "01", "11"), ("00", "01", "11"), ("1", "01", "11")):
            with self.assertRaises(ValueError):
                study.matched_mask(bad, "00")

    def test_check_rejects_stale_or_missing_report_without_writing(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "boundary.json"
            r = dict(gain=F(-1, 6))
            with self.assertRaises(ValueError):
                study.write(r, True, path)
            self.assertFalse(path.exists())
            study.write(r, False, path)
            study.write(r, True, path)
            with self.assertRaises(ValueError):
                study.write({}, True, path)
            self.assertEqual(json.loads(path.read_bytes()), {"gain": "-1/6"})

    def test_reduced_cohorts(self):
        report = study.run()
        expected = {"CodeContests_Seed": (20, 149), "CodeContests_DeepSeek": (11, 140),
                    "LiveCodeBench_Seed": (25, 430), "LiveCodeBench_DeepSeek": (19, 365),
                    "Codeforces": (1, 52), "HumanEval_expressions": (73, 2241)}
        for name, counts in expected.items():
            cohort = report["matched"][name]["all"]
            self.assertEqual((cohort["matched_loss_masks"], cohort["masks"]), counts)
            self.assertEqual(cohort["protected_loss_masks"], 0)
        directional = report["directional"]
        totals = directional["totals"]
        self.assertEqual((totals["masks"], totals["eligible_masks"]), (2564, 1573))
        self.assertEqual((totals["loss_masks"], totals["loss_pairs"]), (38, 61))
        self.assertEqual((totals["loss_shrank"], totals["loss_expanded"]), (27, 11))
        self.assertEqual(totals["loss_gain_equals_tv"], 38)
        self.assertEqual(totals["loss_gain_equals_u_plus_v"], 38)
        self.assertEqual(totals["loss_nested"], 38)
        self.assertEqual(totals["priority_loss_masks"], 114)
        for group in directional["groups"].values():
            self.assertEqual(len(group["reversals"]), group["counts"]["loss_masks"])
            for row in group["reversals"]:
                self.assertLess(row["combined_change"], 0)
