"""Exact examples for insertion, including the distinction between rows and supports."""
from fractions import Fraction as F
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from scripts import insertion_certificate as study


def task(*rows):
    return dict(m=len(rows[0]), partitions=rows)


class InsertionTests(unittest.TestCase):
    def test_new_tie_creates_regret_on_original_panel(self):
        result = study.verify([(0, 0, 1), (0, 1, 1)], [(0, 1, 0)], range(3))
        self.assertEqual(result["old_maximizers"], (1,))
        self.assertEqual(result["new_maximizers"], (1, 2))
        self.assertEqual(result["regret_p"], F(1, 2))
        self.assertEqual(result["regret_q"], 0)
        self.assertEqual(result["tau"], F(1, 2))
        self.assertEqual(result["delta_w"], F(1, 4))
        self.assertEqual(result["delta_t"], -F(1, 2))
        self.assertEqual(result["member_gain"] + result["delta_t"], 0)

    def test_ternary_split_changes_both_regrets(self):
        # The second column is always wrong but its two wrong answers disagree.
        rows = [(0, 1), (0, 2), (1, 1), (2, 2)]
        result = study.verify(rows, [(1, 0)], range(2))
        self.assertEqual(result["old_maximizers"], (0,))
        self.assertEqual(result["new_maximizers"], (1,))
        self.assertEqual((result["old_max_pairs"], result["new_max_pairs"]), (5, 8))
        self.assertEqual((result["regret_p"], result["regret_q"]), (1, 1))
        self.assertEqual(result["member_gain"], 2)
        self.assertEqual(result["tau"], 1)
        self.assertEqual(result["target_losses"], (1,))

    def test_one_free_column_is_trivially_tight(self):
        result = study.verify([(1,)], [(2,)], (0,))
        self.assertEqual(result["tau"], 0)
        self.assertEqual(result["member_gain"], 0)
        self.assertEqual(study.counts(result), dict(tight=1, changed=0, tight_changed=0))

    def test_one_mask_three_losing_pairs_and_original_indices(self):
        source = task((0, 0, 0), (0, 0, 1), (0, 0, 1))
        target = task((3, 0, 0), (1, 0, 0), (1, 0, 0), (0, 0, 0), (2, 0, 0))
        report = study.observed([("q", source, target)])
        self.assertEqual(report["masks"], 1)
        self.assertEqual(report["two_target_loss_masks"], 1)
        self.assertEqual(report["two_target_loss_pairs"], 3)
        self.assertEqual(report["sharp_pair_masks"], 1)
        w = report["first_witness"]
        self.assertEqual((w["key"], w["mask"]), ("q", 1))
        self.assertEqual(w["voters"], [(0, 0, 1)])
        self.assertEqual(w["targets"], [(1, 0, 0), (2, 0, 0), (3, 0, 0)])
        self.assertEqual(w["pair"], (0, 1))
        self.assertEqual(w["old_maximizers"], (0, 2))
        self.assertEqual(w["new_maximizers"], (2,))
        self.assertEqual(w["regret_q"], F(1, 2))
        self.assertEqual(w["member_gain"], F(1, 2))
        self.assertEqual(w["pair_loss"], 1)
        self.assertEqual(w["combined_count_change"], -F(1, 2))

    def test_equal_pair_loss_and_member_count_gain_is_safe(self):
        # Each target loses 1/3. The gain is 2/9 per voter, 2/3 in total.
        source = task((0, 0, 0, 1), (0, 0, 1, 1), (0, 1, 0, 1))
        target = task((0, 1, 1, 0), (0, 2, 2, 0))
        report = study.observed([("tie", source, target)])
        self.assertEqual(report["masks"], 1)
        self.assertEqual(report["target_mean_loss_masks"], 1)
        self.assertEqual(report["two_target_loss_pairs"], 0)
        self.assertIsNone(report["first_witness"])

    def test_first_losing_pair_can_precede_first_sharp_population(self):
        source = task((0, 0, 1))
        mixed = task((0, 0, 1), (1, 0, 0), (2, 0, 0))
        sharp = task((1, 0, 0), (2, 0, 0))
        report = study.observed([("a", source, mixed), ("b", source, sharp)])
        self.assertEqual(report["sharp_pair_masks"], 2)
        self.assertEqual(report["sharp_population_masks"], 1)
        w = report["first_witness"]
        self.assertEqual((w["key"], w["pair"], w["delta_t"]), ("a", (1, 2), -F(1, 6)))
        self.assertEqual(report["first_sharp_population"]["key"], "b")

    def test_exact_only_and_duplicate_targets(self):
        source = task((0, 0, 1))
        target = task((1, 0, 0), (1, 0, 0))
        exact = task((0, 0, 0))
        report = study.observed([("a", exact, target), ("b", source, exact),
                                 ("c", source, target)])
        self.assertEqual(report["tasks"], 1)
        self.assertEqual(report["masks"], 1)
        self.assertEqual(report["two_target_eligible_masks"], 0)
        self.assertIsNone(report["first_witness"])

    def test_finite_census_deduplicates_overlapping_families(self):
        report = study.exhaustive()
        self.assertEqual([f["panels"] for f in report["families"]], [1, 7, 127, 255])
        self.assertEqual(report["family_panels"], 390)
        self.assertEqual(report["unique"], dict(panels=383, changed=214, tight=349,
                                                tight_changed=180))

    def test_check_is_read_only_and_fractions_round_trip(self):
        report = {"tau": F(1, 3)}
        with TemporaryDirectory() as directory:
            path = Path(directory) / "certificate.json"
            with self.assertRaises(ValueError):
                study.write(report, True, path)
            self.assertFalse(path.exists())
            study.write(report, False, path)
            self.assertEqual(json.loads(path.read_bytes()), {"tau": "1/3"})
            study.write(report, True, path)
            with self.assertRaises(ValueError):
                study.write({"tau": F(1, 2)}, True, path)
            self.assertEqual(json.loads(path.read_bytes()), {"tau": "1/3"})
