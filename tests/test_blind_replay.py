from fractions import Fraction as F
import unittest
from unittest.mock import patch

from scripts import benchmark_controls, blind_replay as replay


def task(*rows):
    return dict(m=len(rows[0]), partitions=rows)


class BlindReplayTests(unittest.TestCase):
    def test_column_permutations_move_zero_and_preserve_both_choices(self):
        # Column 1 is visible. The first, rejected row must assign no codes.
        original = task([9, 1, 0, 5], [5, 0, 7, 0], [0, 0, 7, 3],
                        [5, 0, 4, 0], [5, 0, 4, 0])
        renamed = task([9, 1, 4, 5], [0, 0, 0, 4], [5, 0, 0, 0],
                       [0, 0, 7, 4], [0, 0, 7, 4])
        for source in (original, renamed):
            self.assertEqual(replay.opaque_rows(source, 1),
                             ((1, 1, 1), (2, 1, 2), (1, 2, 1), (1, 2, 1)))
            self.assertEqual(replay.freeze(source, 1), replay.Choices((0, 1, 2), (1,), True))

    def test_single_exact_voter_ties_every_hidden_query(self):
        source = task([0, 0, 0, 0])
        self.assertEqual(replay.freeze(source, 2), replay.Choices((0, 1, 2), (0, 1, 2), False))
        result = replay.analyze([("q", source, task([0, 9, 0, 0]))])
        self.assertEqual(result["masks"], 3)
        for field in ("uniform", "natural", "repeated"):
            self.assertEqual(result[field], F(1, 3))

    def test_no_source_or_no_wrong_target_is_ineligible(self):
        exact = task([0, 0, 0])
        result = replay.analyze([("a", task([1, 1, 1]), task([0, 1, 0])),
                                 ("b", exact, exact)])
        self.assertEqual(result["verified_source_masks"], 6)
        self.assertEqual((result["tasks"], result["masks"]), (0, 0))
        self.assertIsNone(result["repeated_gain"])

    def test_source_multiplicity_can_help_hurt_or_change_only_the_choice(self):
        # The extra [0, 2, 1] breaks a tie in favor of the first hidden test.
        source = task([0, 1, 1], [0, 1, 2], [0, 2, 1], [0, 2, 1])
        # Three distinct wrong targets survive in "help". Only two fail there.
        help_target = task([0, 7, 0], [0, 7, 0], [0, 8, 0], [0, 0, 7], [0, 0, 0])
        result = replay.analyze([("help", source, help_target),
                                 ("hurt", source, task([0, 0, 7])),
                                 ("tie", source, task([0, 7, 7]))])
        self.assertEqual((result["masks"], result["changed_choices"]), (3, 3))
        rows = result["details"]
        self.assertEqual(rows["help"]["natural"], F(1, 2))
        self.assertEqual(rows["help"]["repeated"], F(2, 3))
        self.assertEqual(rows["hurt"]["repeated_minus_natural"], -F(1, 2))
        self.assertEqual(rows["tie"]["repeated_minus_natural"], 0)
        effect = result["repeated_minus_natural"]
        self.assertEqual(effect["macro_mean"], -F(1, 9))
        self.assertEqual((effect["positive"], effect["tied"], effect["negative"]), (1, 1, 1))

    def test_each_task_has_equal_weight_despite_unequal_mask_counts(self):
        # The first task scores 0 and 1/2 on two masks. The second scores 1 once.
        result = replay.analyze([
            ("a", task([0, 1, 0], [0, 0, 0]), task([0, 0, 1])),
            ("b", task([0, 1, 1], [0, 2, 1]), task([0, 1, 0])),
        ])
        self.assertEqual(result["masks"], 3)
        self.assertEqual(result["natural"], F(5, 8))
        self.assertEqual(result["repeated"], F(5, 8))
        self.assertEqual(result["uniform"], F(1, 2))

    def test_verification_rejects_task_disagreement_even_with_same_cohort_rates(self):
        pairs = [("q", task([0, 1, 1], [0, 2, 1]), task([0, 1, 0]))]
        for field in ("uniform", "natural"):
            control = benchmark_controls.natural(pairs)
            control["nonempty"]["details"]["q"][field] = F(0)
            with patch.object(benchmark_controls, "natural", return_value=control):
                with self.assertRaisesRegex(ValueError, f"{field} differs for q"):
                    replay.analyze(pairs)

    def test_released_nonempty_cohorts(self):
        datasets = replay.run()["datasets"]
        for name, direction, tasks, masks, changed in (
            ("CodeContests", "Seed_to_DeepSeek", 117, 447, 45),
            ("CodeContests", "DeepSeek_to_Seed", 130, 492, 47),
            ("LiveCodeBench", "Seed_to_DeepSeek", 218, 1088, 164),
            ("LiveCodeBench", "DeepSeek_to_Seed", 246, 1233, 119),
        ):
            with self.subTest(dataset=name, direction=direction):
                result = datasets[name]["directions"][direction]
                self.assertEqual(result["verified_source_masks"], 8 * datasets[name]["matched"])
                self.assertEqual((result["tasks"], result["masks"], result["changed_choices"]),
                                 (tasks, masks, changed))
