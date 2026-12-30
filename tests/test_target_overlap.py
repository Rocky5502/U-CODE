"""Synthetic panels and aggregate checks for target overlap."""
from pathlib import Path
import unittest
from unittest.mock import Mock

from scripts import target_overlap as study


class TargetOverlapTests(unittest.TestCase):
    def test_nesting_and_unit_gaps_are_both_needed(self):
        targets = [(1, 0), (2, 0)]
        # Old and new sets coincide, contract, expand, or switch completely.
        cases = [
            ([(1, 1)], (0, 0, 0, 0, 1)),
            ([(0, 1)], (1, 1, 1, 1, 1)),
            ([(0, 1), (1, 1)], (1, 1, 1, 1, 1)),
            ([(0, 1), (0, 2), (1, 1)], (1, 1, 0, 0, 0)),
            ([(0, 1), (0, 2), (1, 1), (2, 1)], (1, 1, 0, 0, 0)),
            ([(0, 1), (0, 2), (1, 1), (2, 2)], (1, 0, 1, 0, 0)),
        ]
        keys = ("changed", "nested_changed", "unit_regrets_changed", "tight_changed", "tight")
        for voters, expected in cases:
            with self.subTest(voters=voters):
                counts = study.mask_counts(voters, targets, range(2))
                self.assertEqual(tuple(counts[k] for k in keys), expected)

    def test_common_winners_can_gain_or_lose_mass(self):
        self.assertEqual(study.mass_shifts((1, 3, 4), (3, 4)), ({1}, {3, 4}))
        self.assertEqual(study.mass_shifts((3, 4), (1, 3, 4)), ({3, 4}, {1}))
        self.assertEqual(study.mass_shifts((1, 3), (3, 4)), ({1}, {4}))

    def test_nonunit_departure_can_still_reverse(self):
        # The two departures have gaps 2 and 1. Each target loses 2/3 against gain 1.
        voters = [(0, 0, 1), (0, 1, 1), (1, 1, 2)]
        counts = study.mask_counts(voters, [(1, 1, 0), (2, 1, 0)], range(3))
        self.assertEqual(counts["loss_pairs"], 1)
        self.assertEqual(counts["loss_tight_masks"], 0)
        self.assertEqual(counts["joint_failure_pairs"], 1)
        self.assertEqual(counts["joint_success_pairs"], 1)

    def test_combined_tie_is_safe_even_with_both_shared_outcomes(self):
        voters = [(0, 0, 1), (0, 1, 1), (1, 1, 2), (2, 2, 2)]
        counts = study.mask_counts(voters, [(1, 0, 0), (2, 0, 0)], range(3))
        self.assertEqual(counts["eligible_pairs"], 1)
        self.assertEqual(counts["loss_pairs"], 0)

    def test_distinct_rows_can_repeat_one_novel_pattern_pair(self):
        voters = [(0, 1, 0), (1, 1, 0)]
        # The last target repeats a voter pattern with a different wrong label.
        targets = [(1, 0, 0), (2, 0, 0), (1, 0, 1), (2, 1, 0)]
        counts = study.mask_counts(voters, targets, range(3))
        self.assertEqual((counts["eligible_pairs"], counts["loss_pairs"]), (6, 3))
        self.assertEqual((counts["strict_eligible_pairs"], counts["strict_loss_pairs"]), (2, 2))
        self.assertEqual(counts["strict_loss_pattern_pairs"], 1)
        self.assertEqual(counts["strict_loss_masks"], 1)

    def test_novelty_applies_to_the_losing_pair(self):
        voters = [(0, 1, 0), (1, 1, 0)]
        targets = [(1, 0, 0), (2, 0, 0), (0, 0, 1)]
        counts = study.mask_counts(voters, targets, range(3))
        self.assertEqual(counts["loss_masks"], 1)
        self.assertEqual(counts["strict_eligible_masks"], 1)
        self.assertEqual(counts["strict_loss_masks"], 0)

    def test_mask_deduplication_and_single_voter(self):
        source = dict(m=3, partitions=[[0, 0, 0], [0, 0, 1], [0, 0, 1]])
        target = dict(m=3, partitions=[[1, 0, 0], [1, 0, 0], [2, 0, 0], [3, 0, 0]])
        single = dict(m=3, partitions=[[1, 0, 0], [1, 0, 0], [0, 0, 0]])
        counts = study.observed([(1, source, target), (2, source, single)])
        self.assertEqual((counts["eligible_masks"], counts["loss_masks"]), (1, 1))
        self.assertEqual((counts["loss_pairs"], counts["joint_success_pairs"]), (3, 3))
        self.assertEqual(counts["two_voter_eligible_masks"], 0)
        self.assertEqual(counts["novel_eligible_masks"], 0)
        with self.assertRaises(ValueError):
            study.observed([(1, source, target)] * 2)

    def test_check_is_read_only_and_serialization_is_stable(self):
        path = Mock(spec=Path)
        path.is_file.return_value = False
        with self.assertRaises(ValueError):
            study.write({}, True, path)
        path.is_file.return_value = True
        path.read_bytes.return_value = b"{}"
        with self.assertRaises(ValueError):
            study.write({}, True, path)
        path.write_bytes.assert_not_called()
        study.write({"b": 1, "a": 2}, False, path)
        path.read_bytes.return_value = path.write_bytes.call_args.args[0]
        study.write({"a": 2, "b": 1}, True, path)
        path.write_bytes.assert_called_once()

    def test_paired_populations(self):
        totals = study.run()["totals"]
        self.assertEqual((totals["changed"], totals["tight"], totals["tight_changed"]),
                         (939, 1493, 859))
        self.assertEqual(totals["nested_unit_changed"], totals["tight_changed"])
        self.assertEqual(totals["loss_tight_masks"], 38)
        self.assertEqual((totals["joint_failure_pairs"], totals["joint_success_pairs"]), (61, 61))
        for prefix, expected in (
            ("", (1573, 38, 10245, 61)),
            ("two_voter_", (1150, 25, 8820, 43)),
            ("novel_", (564, 27, 2020, 41)),
            ("strict_", (379, 16, 1481, 26)),
        ):
            keys = ("eligible_masks", "loss_masks", "eligible_pairs", "loss_pairs")
            self.assertEqual(tuple(totals[prefix + k] for k in keys), expected)
        self.assertEqual((totals["strict_eligible_pattern_pairs"],
                          totals["strict_loss_pattern_pairs"]), (984, 21))
