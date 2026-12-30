"""Exhaustive finite checks for matched one-query candidate-panel baselines."""
from collections import Counter
from fractions import Fraction
from itertools import combinations_with_replacement, product
import unittest

from ucode.query_baselines import (
    BASELINE_ORDER,
    FIXED_SMALLEST,
    FREQUENCY_WEIGHTED,
    GREEDY_PAIR_COVERAGE,
    GUARDED_FRONTIER,
    MAX_GINI,
    UNIFORM_RANDOM,
    Candidate,
    CandidatePanel,
    choose_queries,
    evaluate_queries,
)


def panel_for(inputs, rows):
    return CandidatePanel(
        tuple(inputs),
        tuple(Candidate(f"c{index}", tuple(row)) for index, row in enumerate(rows)),
    )


def gini(values):
    if not values:
        return 0.0
    counts = Counter(values)
    return 1 - sum((count / len(values)) ** 2 for count in counts.values())


class QueryBaselineTests(unittest.TestCase):
    def test_unanimous_wrong_panel_spends_query_but_cannot_find_shared_error(self):
        panel = panel_for(
            (-3, 4, 9, 12), ((0, 0, 0, 0), (0, 0, 0, 0), (0, 0, 0, 0))
        )
        choices = choose_queries(panel, seed=1)
        # Every deterministic disagreement tie is resolved by the smallest input.
        self.assertEqual(choices[MAX_GINI].selected_input, -3)
        self.assertEqual(choices[FREQUENCY_WEIGHTED].selected_input, -3)
        self.assertEqual(choices[GREEDY_PAIR_COVERAGE].selected_input, -3)
        self.assertEqual(choices[FIXED_SMALLEST].selected_input, -3)
        self.assertEqual(choices[MAX_GINI].score, 0)
        self.assertEqual(choices[GREEDY_PAIR_COVERAGE].score, 0)
        self.assertTrue(all(choice.query_spend == 1 for choice in choices.values()))

        # A shared error at an input none of the sampled arms selected remains
        # invisible to every arm despite each candidate being wrong in-domain.
        selected = {choice.selected_input for choice in choices.values()}
        hidden_error = next(x for x in panel.inputs if x not in selected)
        truth = {x: int(x == hidden_error) for x in panel.inputs}
        outcomes = evaluate_queries(panel, choices, truth)
        for result in outcomes.values():
            self.assertEqual(result.wrong_candidate_count, 3)
            self.assertEqual(result.detected_wrong_candidate_count, 0)
            self.assertEqual(len(result.undetected_wrong_candidate_ids), 3)

        # If the one selected value differs, every duplicate instance is detected.
        outcomes = evaluate_queries(panel, choices, {x: 1 for x in panel.inputs})
        for result in outcomes.values():
            self.assertEqual(result.detected_wrong_candidate_count, 3)
            self.assertEqual(result.detection_rate, 1)

    def test_duplicate_rows_separate_behavior_balanced_and_frequency_weighted(self):
        # Three behavior types have tied balanced Gini scores. Duplicating 01
        # changes the instance-weighted optimum while leaving type-balanced Gini.
        panel = panel_for((-4, 2), ((0, 0), (0, 1), (0, 1), (1, 0)))
        choices = choose_queries(panel)
        self.assertEqual(choices[MAX_GINI].selected_input, -4)
        self.assertEqual(choices[MAX_GINI].tied_inputs, (-4, 2))
        self.assertEqual(choices[FREQUENCY_WEIGHTED].selected_input, 2)
        self.assertEqual(choices[GREEDY_PAIR_COVERAGE].selected_input, 2)
        self.assertAlmostEqual(choices[MAX_GINI].score, 4 / 9)
        self.assertAlmostEqual(choices[FREQUENCY_WEIGHTED].score, 0.5)
        self.assertEqual(choices[GREEDY_PAIR_COVERAGE].score, 4)

    def test_guarded_frontier_has_exact_half_floor_distribution(self):
        panel = panel_for((-2, 5, 8), ((0, 0, 0), (1, 1, 0)))
        choice = choose_queries(panel, seed=11)[GUARDED_FRONTIER]
        self.assertEqual(
            choice.choice_distribution,
            ((-2, Fraction(5, 12)), (5, Fraction(5, 12)), (8, Fraction(1, 6))),
        )
        self.assertEqual(choice.tied_inputs, (-2, 5))
        self.assertEqual(choice.score, 0.5)
        self.assertIn(choice.selected_input, (-2, 5, 8))
        self.assertEqual(choice.query_spend, 1)

    def test_guarded_frontier_sampling_is_reproducible_for_a_fixed_seed(self):
        panel = panel_for(
            (-5, 0, 3, 10),
            ((0, 0, 0, 0), (1, 0, 0, 0), (1, 0, 0, 0)),
        )
        first = choose_queries(panel, seed=2027)[GUARDED_FRONTIER]
        second = choose_queries(panel, seed=2027)[GUARDED_FRONTIER]
        self.assertEqual(first, second)
        self.assertEqual(
            first.choice_distribution,
            ((-5, Fraction(5, 8)), (0, Fraction(1, 8)), (3, Fraction(1, 8)), (10, Fraction(1, 8))),
        )

    def test_guarded_frontier_uses_uniform_fallback_for_unanimous_panel(self):
        panel = panel_for((7, -4, 2, 9), ((3, 3, 3, 3), (3, 3, 3, 3)))
        choice = choose_queries(panel, seed=31)[GUARDED_FRONTIER]
        self.assertEqual(
            choice.choice_distribution,
            tuple((x, Fraction(1, 4)) for x in (-4, 2, 7, 9)),
        )
        self.assertEqual(choice.tied_inputs, (-4, 2, 7, 9))
        self.assertEqual(choice.score, 0)

    def test_tie_breaking_and_input_order_invariance(self):
        rows = ((0, 0, 0), (1, 1, 1))
        first = panel_for((8, -2, 5), rows)
        permuted = panel_for((5, 8, -2), tuple(tuple(row[i] for i in (2, 0, 1)) for row in rows))
        choices = choose_queries(first, seed=91)
        permuted_choices = choose_queries(permuted, seed=91)
        for baseline in BASELINE_ORDER:
            self.assertEqual(choices[baseline].selected_input, -2)
            self.assertEqual(
                choices[baseline].selected_input,
                permuted_choices[baseline].selected_input,
            )
        self.assertEqual(choices[UNIFORM_RANDOM], permuted_choices[UNIFORM_RANDOM])

    def test_empty_panel_and_empty_input_domain_spend_nothing(self):
        cases = (
            CandidatePanel((1, 3), ()),
            CandidatePanel((), (Candidate("only", ()),)),
            CandidatePanel((), ()),
        )
        for panel in cases:
            with self.subTest(panel=panel):
                choices = choose_queries(panel, seed=3)
                self.assertEqual(tuple(choices), BASELINE_ORDER)
                self.assertTrue(all(choice.selected_input is None for choice in choices.values()))
                self.assertTrue(all(choice.query_spend == 0 for choice in choices.values()))
                truth = {x: 0 for x in panel.inputs}
                results = evaluate_queries(panel, choices, truth)
                self.assertTrue(all(result.query_spend == 0 for result in results.values()))
                self.assertTrue(all(result.wrong_candidate_count == 0 for result in results.values()))

    def test_candidate_permutation_does_not_change_selection_or_detection_sets(self):
        rows = ((0, 0, 1), (0, 1, 0), (1, 0, 1), (1, 0, 1))
        inputs = (-1, 2, 7)
        candidates = tuple(Candidate(f"stable-{index}", row) for index, row in enumerate(rows))
        panel_a = CandidatePanel(inputs, candidates)
        panel_b = CandidatePanel(inputs, tuple(reversed(candidates)))
        choices_a = choose_queries(panel_a, seed=12)
        choices_b = choose_queries(panel_b, seed=12)
        truth = {-1: 0, 2: 0, 7: 0}
        result_a = evaluate_queries(panel_a, choices_a, truth)
        result_b = evaluate_queries(panel_b, choices_b, truth)
        for baseline in BASELINE_ORDER:
            self.assertEqual(choices_a[baseline].selected_input, choices_b[baseline].selected_input)
            self.assertEqual(
                set(result_a[baseline].wrong_candidate_ids),
                set(result_b[baseline].wrong_candidate_ids),
            )
            self.assertEqual(
                set(result_a[baseline].detected_wrong_candidate_ids),
                set(result_b[baseline].detected_wrong_candidate_ids),
            )

    def test_output_bijection_preserves_disagreement_choices(self):
        rows = (("red", "red", "blue"), ("blue", "red", "red"), ("red", "blue", "red"))
        translated = tuple(
            tuple({"red": 40, "blue": -8}[value] for value in row) for row in rows
        )
        left = choose_queries(panel_for((1, 3, 6), rows), seed=2)
        right = choose_queries(panel_for((1, 3, 6), translated), seed=2)
        for baseline in BASELINE_ORDER:
            self.assertEqual(left[baseline].selected_input, right[baseline].selected_input)

    def test_three_value_gini_ties_use_exact_counts(self):
        # Both columns have class counts 1, 1, 3. Floating summation used to
        # break the tie according to the order in which classes were seen.
        rows = ((0, 0, 0), (1, 1, 0), (2, 1, 0), (2, 1, 1), (2, 2, 0))
        choices = choose_queries(panel_for((3, -2, 9), rows), seed=7)
        for baseline in (MAX_GINI, FREQUENCY_WEIGHTED, GREEDY_PAIR_COVERAGE):
            self.assertEqual(choices[baseline].tied_inputs, (-2, 3))
            self.assertEqual(choices[baseline].selected_input, -2)
        self.assertEqual(choices[GUARDED_FRONTIER].tied_inputs, (-2, 3))
        self.assertEqual(choices[GUARDED_FRONTIER].choice_distribution,
                         ((-2, Fraction(5, 12)), (3, Fraction(5, 12)),
                          (9, Fraction(1, 6))))

    def test_multivalue_candidate_permutations_preserve_all_query_laws(self):
        rows = ((0, 0, 0), (1, 1, 0), (2, 1, 0), (2, 1, 1), (2, 2, 0))
        candidates = tuple(Candidate(f"stable-{i}", row) for i, row in enumerate(rows))
        expected = choose_queries(CandidatePanel((0, 1, 2), candidates), seed=9)
        from itertools import permutations
        for ordering in permutations(candidates):
            self.assertEqual(choose_queries(CandidatePanel((0, 1, 2), ordering), seed=9), expected)

    def test_truth_changes_outcomes_only_after_choices_are_frozen(self):
        panel = panel_for((0, 1, 2), ((0, 0, 0), (1, 1, 1), (1, 0, 1)))
        choices = choose_queries(panel, seed=19)
        first = evaluate_queries(panel, choices, {0: 0, 1: 0, 2: 0})
        second = evaluate_queries(panel, choices, {0: 1, 1: 1, 2: 1})
        self.assertEqual(choices, choose_queries(panel, seed=19))
        self.assertEqual(
            {arm: choices[arm].selected_input for arm in BASELINE_ORDER},
            {arm: first[arm].selected_input for arm in BASELINE_ORDER},
        )
        self.assertEqual(
            {arm: choices[arm].selected_input for arm in BASELINE_ORDER},
            {arm: second[arm].selected_input for arm in BASELINE_ORDER},
        )
        self.assertNotEqual(
            {arm: first[arm].detected_wrong_candidate_count for arm in BASELINE_ORDER},
            {arm: second[arm].detected_wrong_candidate_count for arm in BASELINE_ORDER},
        )

    def test_exhaustive_small_panels_match_scores_and_truth_based_detection(self):
        checked_panels = 0
        for width in range(1, 5):
            inputs = tuple(range(-1, width - 1))
            behavior_universe = tuple(product((0, 1), repeat=width))
            for candidate_count in range(4):
                for rows in combinations_with_replacement(behavior_universe, candidate_count):
                    panel = panel_for(inputs, rows)
                    choices = choose_queries(panel, seed=7)
                    checked_panels += 1

                    if candidate_count:
                        type_rows = tuple(dict.fromkeys(rows))
                        expected_type_scores = {
                            x: gini(tuple(row[column] for row in type_rows))
                            for column, x in enumerate(inputs)
                        }
                        expected_frequency_scores = {
                            x: gini(tuple(row[column] for row in rows))
                            for column, x in enumerate(inputs)
                        }
                        max_type = max(expected_type_scores.values())
                        max_frequency = max(expected_frequency_scores.values())
                        type_ties = tuple(x for x in sorted(inputs) if expected_type_scores[x] == max_type)
                        frequency_ties = tuple(
                            x for x in sorted(inputs) if expected_frequency_scores[x] == max_frequency
                        )
                        self.assertEqual(choices[MAX_GINI].tied_inputs, type_ties)
                        self.assertAlmostEqual(choices[MAX_GINI].score, max_type)
                        self.assertEqual(choices[FREQUENCY_WEIGHTED].tied_inputs, frequency_ties)
                        self.assertAlmostEqual(choices[FREQUENCY_WEIGHTED].score, max_frequency)
                        guarded = choices[GUARDED_FRONTIER]
                        guarded_probabilities = dict(guarded.choice_distribution)
                        self.assertEqual(tuple(guarded_probabilities), tuple(sorted(inputs)))
                        self.assertEqual(sum(guarded_probabilities.values()), Fraction(1))
                        self.assertTrue(
                            all(p >= Fraction(1, 2 * width) for p in guarded_probabilities.values())
                        )
                        if max_type > 0:
                            expected_guarded = {
                                x: Fraction(1, 2 * width)
                                + (Fraction(1, 2 * len(type_ties)) if x in type_ties else 0)
                                for x in sorted(inputs)
                            }
                        else:
                            expected_guarded = {x: Fraction(1, width) for x in sorted(inputs)}
                        for x in sorted(inputs):
                            self.assertAlmostEqual(
                                guarded_probabilities[x], expected_guarded[x]
                            )
                        self.assertIn(guarded.selected_input, guarded_probabilities)
                        self.assertEqual(
                            choices[GREEDY_PAIR_COVERAGE].selected_input,
                            choices[FREQUENCY_WEIGHTED].selected_input,
                        )
                        selected_column = inputs.index(choices[GREEDY_PAIR_COVERAGE].selected_input)
                        expected_pair_score = sum(
                            rows[i][selected_column] != rows[j][selected_column]
                            for i in range(candidate_count)
                            for j in range(i + 1, candidate_count)
                        )
                        self.assertEqual(choices[GREEDY_PAIR_COVERAGE].score, expected_pair_score)
                    else:
                        self.assertTrue(all(choice.query_spend == 0 for choice in choices.values()))

                    for truth_values in product((0, 1), repeat=width):
                        truth = dict(zip(inputs, truth_values))
                        results = evaluate_queries(panel, choices, truth)
                        wrong_ids = {
                            f"c{index}"
                            for index, row in enumerate(rows)
                            if tuple(row) != tuple(truth_values)
                        }
                        for baseline in BASELINE_ORDER:
                            choice = choices[baseline]
                            result = results[baseline]
                            self.assertEqual(result.query_spend, int(bool(candidate_count)))
                            self.assertEqual(set(result.wrong_candidate_ids), wrong_ids)
                            if choice.selected_input is None:
                                detected_ids = set()
                            else:
                                column = inputs.index(choice.selected_input)
                                detected_ids = {
                                    f"c{index}"
                                    for index, row in enumerate(rows)
                                    if tuple(row) != tuple(truth_values)
                                    and row[column] != truth_values[column]
                                }
                            self.assertEqual(set(result.detected_wrong_candidate_ids), detected_ids)
                            self.assertEqual(
                                set(result.undetected_wrong_candidate_ids), wrong_ids - detected_ids
                            )
                            self.assertEqual(result.detected_wrong_candidate_count, len(detected_ids))
        self.assertGreater(checked_panels, 1000)

    def test_invalid_panel_shapes_and_truth_are_rejected(self):
        with self.assertRaises(ValueError):
            CandidatePanel((1, 1), ())
        with self.assertRaises(ValueError):
            CandidatePanel((1,), (Candidate("a", (0,)), Candidate("a", (1,))))
        with self.assertRaises(ValueError):
            CandidatePanel((1, 2), (Candidate("a", (0,)),))
        panel = panel_for((1, 2), ((0, 1),))
        choices = choose_queries(panel)
        with self.assertRaises(ValueError):
            evaluate_queries(panel, choices, {1: 0})
        with self.assertRaises(ValueError):
            choose_queries(panel, seed=True)


if __name__ == "__main__":
    unittest.main()
