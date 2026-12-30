"""Independent exact finite checks for frozen one-query policy tradeoffs."""
from dataclasses import FrozenInstanceError, replace
from fractions import Fraction
from itertools import combinations_with_replacement, product
from types import MappingProxyType
import unittest
from unittest.mock import patch

from ucode import query_baselines as baseline_module
from ucode import query_tradeoffs as tradeoff_module
from ucode.query_baselines import (
    BASELINE_ORDER,
    GUARDED_FRONTIER,
    UNIFORM_RANDOM,
    Candidate,
    CandidatePanel,
    QueryChoice,
    choose_queries,
)
from ucode.query_tradeoffs import (
    DEFAULT_LAMBDAS,
    FrozenLambdaFrontier,
    FrozenLambdaPolicy,
    analyze_choice,
    analyze_choices,
    distinct_behavior_gini,
    evaluate_lambda_frontier,
    freeze_lambda_frontier,
)


def make_panel(inputs, rows):
    return CandidatePanel(
        tuple(inputs),
        tuple(Candidate(f"c{index}", tuple(row)) for index, row in enumerate(rows)),
    )


def make_choice(distribution, selected_input, *, query_spend=1):
    return QueryChoice(
        baseline="external_policy",
        selected_input=selected_input,
        query_spend=query_spend,
        score=None,
        tied_inputs=(),
        choice_distribution=tuple(distribution),
    )


def pair_enumeration_gini(panel):
    """Use ordered pairs, independently of a histogram implementation."""
    rows = tuple(set(candidate.outputs for candidate in panel.candidates))
    if not rows:
        return {x: Fraction(0) for x in sorted(panel.inputs)}
    return {
        x: Fraction(
            sum(left[column] != right[column] for left in rows for right in rows),
            len(rows) ** 2,
        )
        for column, x in sorted(enumerate(panel.inputs), key=lambda item: item[1])
    }


class ExactGiniTests(unittest.TestCase):
    def test_exact_gini_uses_distinct_behavior_types_and_sorted_coordinates(self):
        panel = make_panel((9, -4, 2), ((0, 0, 0), (1, 0, 0), (1, 1, 0)))
        self.assertEqual(
            distinct_behavior_gini(panel),
            {-4: Fraction(4, 9), 2: Fraction(0), 9: Fraction(4, 9)},
        )
        self.assertTrue(
            all(
                type(value) is Fraction
                for value in distinct_behavior_gini(panel).values()
            )
        )

    def test_duplicate_rows_do_not_change_distinct_behavior_gini_or_frontier(self):
        rows = ((0, 0), (0, 1), (1, 0))
        original = make_panel((-4, 2), rows)
        duplicated = make_panel((-4, 2), rows + ((0, 1),) * 9)
        self.assertEqual(
            distinct_behavior_gini(original), distinct_behavior_gini(duplicated)
        )
        first = freeze_lambda_frontier(original, seed=2027)
        second = freeze_lambda_frontier(duplicated, seed=2027)
        self.assertEqual(first.policies, second.policies)

    def test_mathematical_ties_are_preserved_despite_float_summation_order(self):
        # Histograms (1,1,1,3) and (1,3,1,1) have exactly equal Gini.
        rows = ((0, 0), (1, 1), (2, 1), (3, 1), (3, 2), (3, 3))
        panel = make_panel((9, -5), rows)
        self.assertEqual(
            distinct_behavior_gini(panel), {-5: Fraction(2, 3), 9: Fraction(2, 3)}
        )
        frozen = freeze_lambda_frontier(panel)
        for policy in frozen.policies:
            self.assertEqual(policy.choice.tied_inputs, (-5, 9))
            self.assertEqual(
                policy.choice.choice_distribution,
                ((-5, Fraction(1, 2)), (9, Fraction(1, 2))),
            )

    def test_existing_float_scores_and_score_metadata_are_never_used(self):
        panel = make_panel((0, 1), ((0, 0), (1, 0)))
        choice = make_choice(((0, Fraction(1, 3)), (1, Fraction(2, 3))), 1)
        with patch.object(
            baseline_module, "_gini",
            side_effect=AssertionError("float score consulted"),
        ):
            frozen = freeze_lambda_frontier(panel)
            result = analyze_choice(panel, replace(choice, score=float("nan")))
            self.assertEqual(len(frozen.policies), 5)
            self.assertEqual(result.expected_distinct_behavior_gini, Fraction(1, 6))

    def test_empty_and_unanimous_input_gains_have_explicit_zero_convention(self):
        for rows in ((), ((3, 3),), ((3, 3), (3, 3))):
            self.assertEqual(
                distinct_behavior_gini(make_panel((7, -2), rows)),
                {-2: Fraction(0), 7: Fraction(0)},
            )
        self.assertEqual(distinct_behavior_gini(make_panel((), ((),))), {})

    def test_coordinate_permutation_preserves_gains_and_frozen_choices(self):
        left = make_panel((4, -1, 7), ((0, 0, 0), (1, 0, 0), (1, 1, 0)))
        right = make_panel((7, 4, -1), ((0, 0, 0), (0, 1, 0), (0, 1, 1)))
        self.assertEqual(distinct_behavior_gini(left), distinct_behavior_gini(right))
        self.assertEqual(
            freeze_lambda_frontier(left).policies,
            freeze_lambda_frontier(right).policies,
        )


class ChoiceAnalysisTests(unittest.TestCase):
    def setUp(self):
        self.panel = make_panel((0, 1, 2), ((0, 0, 0), (1, 0, 0), (1, 0, 0), (0, 1, 0)))
        self.choice = make_choice(
            ((0, Fraction(1, 3)), (1, Fraction(1, 6)), (2, Fraction(1, 2))), 2
        )
        self.truth = {0: 0, 1: 0, 2: 0}

    def test_truth_free_floor_and_gain_use_the_whole_distribution(self):
        result = analyze_choice(self.panel, self.choice)
        self.assertEqual(result.inspection_floor, Fraction(1, 6))
        self.assertEqual(result.required_inspection_floor, Fraction(1, 6))
        self.assertTrue(result.floor_satisfied)
        self.assertEqual(result.expected_distinct_behavior_gini, Fraction(2, 9))
        self.assertEqual(result.selected_input_distinct_behavior_gini, Fraction(0))
        self.assertIsNone(result.detection)

    def test_expected_and_realized_detection_have_distinct_fields_and_units(self):
        result = analyze_choice(self.panel, self.choice, truth=self.truth)
        detection = result.detection
        self.assertEqual(detection.response_count, 4)
        self.assertEqual(detection.distinct_behavior_count, 3)
        self.assertEqual(detection.wrong_responses, 3)
        self.assertEqual(detection.wrong_behaviors, 2)
        self.assertEqual(detection.expected_wrong_response_detections, Fraction(5, 6))
        self.assertEqual(detection.response_detection_rate, Fraction(5, 18))
        self.assertEqual(detection.expected_wrong_behavior_detections, Fraction(1, 2))
        self.assertEqual(detection.behavior_detection_rate, Fraction(1, 4))
        self.assertEqual(detection.minimum_wrong_detection_probability, Fraction(1, 6))
        self.assertEqual(detection.realized_wrong_response_detections, 0)
        self.assertEqual(detection.realized_wrong_behavior_detections, 0)
        self.assertEqual(detection.realized_response_detection_rate, Fraction(0))
        self.assertEqual(detection.realized_behavior_detection_rate, Fraction(0))
        classes = {row.outputs: row for row in detection.wrong_behavior_detections}
        self.assertEqual(classes[(1, 0, 0)].candidate_ids, ("c1", "c2"))
        self.assertEqual(classes[(1, 0, 0)].mismatch_inputs, (0,))
        self.assertEqual(
            classes[(1, 0, 0)].expected_detection_probability, Fraction(1, 3)
        )
        self.assertFalse(classes[(1, 0, 0)].realized_detected)
        self.assertEqual(
            classes[(0, 1, 0)].expected_detection_probability, Fraction(1, 6)
        )

    def test_changing_selected_input_changes_only_realized_metrics(self):
        first = analyze_choice(self.panel, self.choice, truth=self.truth)
        second = analyze_choice(
            self.panel, replace(self.choice, selected_input=0), truth=self.truth
        )
        self.assertEqual(first.choice_distribution, second.choice_distribution)
        self.assertEqual(first.inspection_floor, second.inspection_floor)
        self.assertEqual(
            first.expected_distinct_behavior_gini,
            second.expected_distinct_behavior_gini,
        )
        self.assertEqual(
            first.detection.expected_wrong_response_detections,
            second.detection.expected_wrong_response_detections,
        )
        self.assertEqual(second.detection.realized_wrong_response_detections, 2)
        self.assertEqual(second.detection.realized_wrong_behavior_detections, 1)
        self.assertEqual(
            second.detection.realized_response_detection_rate, Fraction(2, 3)
        )
        self.assertEqual(
            second.detection.realized_behavior_detection_rate, Fraction(1, 2)
        )

    def test_unspecified_support_coordinates_count_as_zero_inspection_mass(self):
        choice = make_choice(((0, 1),), 0)
        result = analyze_choice(self.panel, choice, truth=self.truth)
        self.assertEqual(
            result.choice_distribution,
            ((0, Fraction(1)), (1, Fraction(0)), (2, Fraction(0))),
        )
        self.assertEqual(result.inspection_floor, Fraction(0))
        self.assertFalse(result.floor_satisfied)
        self.assertEqual(
            result.detection.minimum_wrong_detection_probability, Fraction(0)
        )
        self.assertEqual(
            result.detection.expected_wrong_response_detections, Fraction(2)
        )

    def test_requested_floor_zero_and_full_uniform_floor(self):
        deterministic = make_choice(((0, 1),), 0)
        self.assertTrue(
            analyze_choice(self.panel, deterministic, exploration=0).floor_satisfied
        )
        self.assertFalse(
            analyze_choice(self.panel, self.choice, exploration=1).floor_satisfied
        )
        uniform = make_choice(tuple((x, Fraction(1, 3)) for x in self.panel.inputs), 1)
        self.assertTrue(
            analyze_choice(self.panel, uniform, exploration=1).floor_satisfied
        )

    def test_existing_six_arms_have_matched_budgets_and_separate_floor_flags(self):
        panel = make_panel((0, 1, 2), ((0, 0, 0), (1, 0, 0)))
        choices = choose_queries(panel, seed=4)
        results = {
            arm: analyze_choice(panel, choice) for arm, choice in choices.items()
        }
        self.assertEqual(tuple(results), BASELINE_ORDER)
        self.assertTrue(all(result.query_spend == 1 for result in results.values()))
        self.assertTrue(results[UNIFORM_RANDOM].floor_satisfied)
        self.assertTrue(results[GUARDED_FRONTIER].floor_satisfied)
        for arm in set(BASELINE_ORDER) - {UNIFORM_RANDOM, GUARDED_FRONTIER}:
            self.assertFalse(results[arm].floor_satisfied)

    def test_analyze_choices_requires_matched_budgets_and_returns_exact_arm_map(self):
        panel = make_panel((0, 1, 2), ((0, 0, 0), (1, 0, 0)))
        choices = choose_queries(panel, seed=4)
        results = analyze_choices(panel, choices, truth={0: 0, 1: 0, 2: 0})
        self.assertEqual(tuple(results), BASELINE_ORDER)
        self.assertTrue(all(row.query_spend == 1 for row in results.values()))
        self.assertTrue(all(row.detection is not None for row in results.values()))
        unmatched = dict(choices)
        unmatched[BASELINE_ORDER[0]] = replace(
            unmatched[BASELINE_ORDER[0]],
            baseline=BASELINE_ORDER[0],
            selected_input=None,
            query_spend=0,
            choice_distribution=(),
        )
        with self.assertRaisesRegex(ValueError, "matched query budgets"):
            analyze_choices(panel, unmatched)
        with self.assertRaises(ValueError):
            analyze_choices(panel, {"wrong": choices[BASELINE_ORDER[0]]})

    def test_correct_panel_has_zero_expected_counts_and_undefined_detection_rates(self):
        panel = make_panel((4, 8), ((2, 5), (2, 5)))
        choice = make_choice(((4, Fraction(1, 2)), (8, Fraction(1, 2))), 4)
        result = analyze_choice(panel, choice, truth={4: 2, 8: 5})
        self.assertEqual(result.expected_distinct_behavior_gini, Fraction(0))
        self.assertEqual(result.detection.wrong_responses, 0)
        self.assertEqual(result.detection.wrong_behaviors, 0)
        self.assertEqual(
            result.detection.expected_wrong_response_detections, Fraction(0)
        )
        self.assertEqual(
            result.detection.expected_wrong_behavior_detections, Fraction(0)
        )
        self.assertIsNone(result.detection.response_detection_rate)
        self.assertIsNone(result.detection.behavior_detection_rate)
        self.assertIsNone(result.detection.minimum_wrong_detection_probability)
        self.assertIsNone(result.detection.realized_response_detection_rate)
        self.assertIsNone(result.detection.realized_behavior_detection_rate)
        self.assertEqual(result.detection.wrong_behavior_detections, ())

    def test_unanimous_shared_error_has_zero_gini_but_positive_detection_probability(
        self,
    ):
        panel = make_panel((0, 1, 2, 3), ((0, 0, 0, 0),) * 3)
        frozen = freeze_lambda_frontier(panel)
        for result in evaluate_lambda_frontier(frozen, truth={0: 0, 1: 0, 2: 0, 3: 1}):
            self.assertEqual(result.query_spend, 1)
            self.assertEqual(result.expected_distinct_behavior_gini, Fraction(0))
            self.assertEqual(result.inspection_floor, Fraction(1, 4))
            self.assertTrue(result.floor_satisfied)
            self.assertEqual(
                result.detection.expected_wrong_response_detections, Fraction(3, 4)
            )
            self.assertEqual(
                result.detection.expected_wrong_behavior_detections, Fraction(1, 4)
            )
            self.assertEqual(
                result.detection.minimum_wrong_detection_probability, Fraction(1, 4)
            )

    def test_empty_panels_have_zero_spend_and_no_claimed_floor_or_gini_expectation(
        self,
    ):
        panels = (make_panel((1, 3), ()), make_panel((), ((),)), make_panel((), ()))
        for panel in panels:
            with self.subTest(panel=panel):
                for choice in choose_queries(panel).values():
                    result = analyze_choice(
                        panel, choice, truth={x: 0 for x in panel.inputs}
                    )
                    self.assertEqual(result.query_spend, 0)
                    self.assertEqual(
                        result.inspection_floor, Fraction(0) if panel.inputs else None
                    )
                    self.assertIsNone(result.required_inspection_floor)
                    self.assertIsNone(result.floor_satisfied)
                    self.assertIsNone(result.expected_distinct_behavior_gini)
                    self.assertIsNone(result.selected_input_distinct_behavior_gini)
                    self.assertEqual(result.detection.wrong_responses, 0)
                    self.assertEqual(
                        result.detection.expected_wrong_response_detections, Fraction(0)
                    )
                    self.assertIsNone(result.detection.response_detection_rate)
                frozen = freeze_lambda_frontier(panel)
                self.assertEqual(len(frozen.policies), 5)
                self.assertTrue(
                    all(policy.choice.query_spend == 0 for policy in frozen.policies)
                )

    def test_single_input_has_unit_floor_and_all_wrong_responses_are_detected(self):
        panel = make_panel((5,), (("a",), ("b",), ("b",)))
        for choice in choose_queries(panel).values():
            result = analyze_choice(panel, choice, exploration=1, truth={5: "a"})
            self.assertEqual(result.inspection_floor, Fraction(1))
            self.assertTrue(result.floor_satisfied)
            self.assertEqual(result.detection.response_detection_rate, Fraction(1))
            self.assertEqual(result.detection.behavior_detection_rate, Fraction(1))
            self.assertEqual(
                result.detection.minimum_wrong_detection_probability, Fraction(1)
            )

    def test_truth_can_be_absent_from_panel_and_have_noninteger_hashable_values(self):
        panel = make_panel((1, 2), (("a", "x"), ("b", "x")))
        choice = make_choice(((1, Fraction(1, 4)), (2, Fraction(3, 4))), 2)
        result = analyze_choice(
            panel, choice, truth=MappingProxyType({1: "c", 2: ("new",)})
        )
        self.assertEqual(result.detection.wrong_responses, 2)
        self.assertEqual(result.detection.wrong_behaviors, 2)
        self.assertEqual(
            result.detection.expected_wrong_response_detections, Fraction(2)
        )
        self.assertEqual(
            result.detection.minimum_wrong_detection_probability, Fraction(1)
        )

    def test_exact_arithmetic_survives_extremely_small_probability(self):
        tiny = Fraction(1, 10**80 + 7)
        panel = make_panel((0, 1), ((1, 0),))
        result = analyze_choice(
            panel,
            make_choice(((0, tiny), (1, 1 - tiny)), 1),
            truth={0: 0, 1: 0},
            exploration=0,
        )
        self.assertEqual(result.inspection_floor, tiny)
        self.assertEqual(result.detection.expected_wrong_response_detections, tiny)
        self.assertEqual(result.detection.minimum_wrong_detection_probability, tiny)

    def test_behavior_denominators_are_local_to_each_analysis(self):
        panel = make_panel((0, 1), ((0, 0), (1, 0), (1, 0)))
        choice = make_choice(((0, Fraction(1, 2)), (1, Fraction(1, 2))), 1)
        first = analyze_choice(panel, choice, truth={0: 0, 1: 0}).detection
        second = analyze_choice(panel, choice, truth={0: 0, 1: 0}).detection
        self.assertEqual(first.wrong_behaviors + second.wrong_behaviors, 2)
        self.assertEqual(first.wrong_responses + second.wrong_responses, 4)

    def test_rejects_malformed_or_unmatched_choices(self):
        invalid = (
            replace(self.choice, baseline=""),
            replace(self.choice, query_spend=True),
            replace(self.choice, query_spend=2),
            replace(
                self.choice, query_spend=0, selected_input=None, choice_distribution=()
            ),
            replace(self.choice, selected_input=None),
            replace(self.choice, selected_input=True),
            replace(self.choice, selected_input=9),
            replace(self.choice, choice_distribution=()),
            replace(self.choice, choice_distribution=((0, Fraction(1, 2)),)),
            replace(
                self.choice,
                choice_distribution=((0, Fraction(3, 2)), (1, Fraction(-1, 2))),
            ),
            replace(
                self.choice,
                choice_distribution=((0, Fraction(1, 2)), (0, Fraction(1, 2))),
            ),
            replace(self.choice, choice_distribution=((9, Fraction(1)),)),
            replace(self.choice, choice_distribution=((0, 1.0),)),
            replace(self.choice, choice_distribution=((0, True),)),
            replace(self.choice, choice_distribution=((False, Fraction(1)),)),
            replace(
                self.choice, choice_distribution=((0, Fraction(1)),), selected_input=2
            ),
            replace(self.choice, choice_distribution=((0,),)),
            replace(self.choice, choice_distribution=None),
        )
        for choice in invalid:
            with self.subTest(choice=choice), self.assertRaises(ValueError):
                analyze_choice(self.panel, choice)
        with self.assertRaises(ValueError):
            analyze_choice(self.panel, object())
        empty = make_panel((0,), ())
        for choice in (
            make_choice(((0, 1),), 0),
            make_choice(((0, 0),), None, query_spend=0),
        ):
            with self.assertRaises(ValueError):
                analyze_choice(empty, choice)

    def test_rejects_incomplete_truth_and_nonexact_exploration(self):
        for truth in (
            {0: 0},
            {0: 0, 1: 0, 2: 0, 3: 0},
            {0: [], 1: 0, 2: 0},
            (),
            {False: 0, 1: 0, 2: 0},
        ):
            with self.subTest(truth=truth), self.assertRaises(ValueError):
                analyze_choice(self.panel, self.choice, truth=truth)
        for exploration in (True, 0.5, "1/2", None, Fraction(-1, 4), Fraction(5, 4)):
            with self.subTest(exploration=exploration), self.assertRaises(ValueError):
                analyze_choice(self.panel, self.choice, exploration=exploration)


class LambdaFrontierTests(unittest.TestCase):
    def setUp(self):
        self.panel = make_panel((-2, 5, 8), ((0, 0, 0), (1, 0, 0)))

    def test_default_grid_is_frozen_in_requested_order(self):
        self.assertEqual(
            DEFAULT_LAMBDAS,
            (Fraction(0), Fraction(1, 4), Fraction(1, 2), Fraction(3, 4), Fraction(1)),
        )
        frozen = freeze_lambda_frontier(self.panel)
        self.assertEqual(frozen.panel, self.panel)
        self.assertEqual(
            tuple(policy.exploration for policy in frozen.policies), DEFAULT_LAMBDAS
        )
        self.assertEqual(len({policy.choice.baseline for policy in frozen.policies}), 5)
        results = evaluate_lambda_frontier(frozen)
        self.assertTrue(all(result.detection is None for result in results))
        for policy, result in zip(frozen.policies, results):
            value = policy.exploration
            masses = dict(policy.choice.choice_distribution)
            self.assertEqual(masses[-2], 1 - value + value / 3)
            self.assertEqual(masses[5], value / 3)
            self.assertEqual(masses[8], value / 3)
            self.assertEqual(result.inspection_floor, value / 3)
            self.assertEqual(result.required_inspection_floor, value / 3)
            self.assertTrue(result.floor_satisfied)
            self.assertEqual(
                result.expected_distinct_behavior_gini, Fraction(1, 2) - value / 3
            )
            self.assertEqual(result.query_spend, 1)

    def test_custom_rational_grid_and_exact_tie_mass(self):
        panel = make_panel((-2, 5, 8), ((0, 0, 0), (1, 1, 0)))
        frozen = freeze_lambda_frontier(panel, lambdas=(Fraction(1, 2), Fraction(2, 7)))
        self.assertEqual(
            frozen.policies[0].choice.choice_distribution,
            ((-2, Fraction(5, 12)), (5, Fraction(5, 12)), (8, Fraction(1, 6))),
        )
        self.assertEqual(
            frozen.policies[1].choice.choice_distribution,
            ((-2, Fraction(19, 42)), (5, Fraction(19, 42)), (8, Fraction(2, 21))),
        )

    def test_frontier_and_panel_are_immutable_and_evaluation_never_reselects(self):
        frozen = freeze_lambda_frontier(self.panel, seed=2027)
        snapshot = frozen.policies
        with self.assertRaises(FrozenInstanceError):
            frozen.panel = make_panel((), ())
        with self.assertRaises(FrozenInstanceError):
            frozen.policies[0].exploration = Fraction(1)
        with self.assertRaises(FrozenInstanceError):
            frozen.policies[0].choice.selected_input = 8
        with patch.object(
            tradeoff_module, "freeze_lambda_frontier",
            side_effect=AssertionError("reselection"),
        ):
            first = evaluate_lambda_frontier(frozen, truth={-2: 0, 5: 0, 8: 0})
            second = evaluate_lambda_frontier(frozen, truth={-2: 1, 5: 1, 8: 1})
        self.assertEqual(frozen.policies, snapshot)
        self.assertEqual(
            tuple(item.choice_distribution for item in first),
            tuple(item.choice_distribution for item in second),
        )
        self.assertNotEqual(
            first[-1].detection.expected_wrong_response_detections,
            second[-1].detection.expected_wrong_response_detections,
        )

    def test_freezing_has_no_truth_parameter_and_sampling_uses_no_float_weights(self):
        with self.assertRaises(TypeError):
            freeze_lambda_frontier(self.panel, truth={-2: 0, 5: 0, 8: 0})
        with patch(
            "random.Random.choices", side_effect=AssertionError("float sampling")
        ), patch.object(
            baseline_module, "choose_queries",
            side_effect=AssertionError("old float ranking"),
        ):
            first = freeze_lambda_frontier(self.panel, seed=13)
            second = freeze_lambda_frontier(self.panel, seed=13)
        self.assertEqual(first, second)
        for policy in first.policies:
            self.assertGreater(
                dict(policy.choice.choice_distribution)[policy.choice.selected_input], 0
            )

    def test_empty_and_unanimous_panels_have_no_selective_abstention(self):
        unanimous = make_panel((8, -2, 5), ((4, 4, 4), (4, 4, 4)))
        for policy in freeze_lambda_frontier(unanimous).policies:
            self.assertEqual(policy.choice.query_spend, 1)
            self.assertEqual(
                policy.choice.choice_distribution,
                ((-2, Fraction(1, 3)), (5, Fraction(1, 3)), (8, Fraction(1, 3))),
            )
        for policy in freeze_lambda_frontier(make_panel((8, -2, 5), ())).policies:
            self.assertEqual(policy.choice.query_spend, 0)
            self.assertEqual(policy.choice.choice_distribution, ())
            self.assertIsNone(policy.choice.selected_input)

    def test_invalid_grids_and_seeds_fail_before_returning_a_frontier(self):
        for lambdas in (
            (),
            (Fraction(1, 2), Fraction(2, 4)),
            (0.5,),
            (True,),
            (-1,),
            (2,),
            None,
        ):
            with self.subTest(lambdas=lambdas), self.assertRaises(ValueError):
                freeze_lambda_frontier(self.panel, lambdas=lambdas)
        for seed in (True, 1.0, "3"):
            with self.subTest(seed=seed), self.assertRaises(ValueError):
                freeze_lambda_frontier(self.panel, seed=seed)

    def test_evaluation_rejects_malformed_manually_constructed_frontiers(self):
        valid_policy = freeze_lambda_frontier(
            self.panel, lambdas=(Fraction(0),)
        ).policies[0]
        malformed = (
            FrozenLambdaFrontier(self.panel, (object(),), seed=0),
            FrozenLambdaFrontier(
                self.panel,
                (FrozenLambdaPolicy([], valid_policy.choice),),
                seed=0,
            ),
            FrozenLambdaFrontier(
                self.panel,
                (FrozenLambdaPolicy(Fraction(2), valid_policy.choice),),
                seed=0,
            ),
            FrozenLambdaFrontier(
                self.panel,
                (FrozenLambdaPolicy(Fraction(1), valid_policy.choice),),
                seed=0,
            ),
            FrozenLambdaFrontier(
                self.panel,
                (FrozenLambdaPolicy(Fraction(0), object()),),
                seed=0,
            ),
        )
        for frontier in malformed:
            with self.subTest(frontier=frontier), self.assertRaises(ValueError):
                evaluate_lambda_frontier(frontier)

    def test_exhaustive_small_panels_match_pair_oracle_and_detection_enumeration(self):
        panel_count = 0
        result_count = 0
        for width in range(1, 4):
            inputs = tuple(range(-1, width - 1))
            universe = tuple(product((0, 1), repeat=width))
            for size in range(4):
                for rows in combinations_with_replacement(universe, size):
                    panel_count += 1
                    panel = make_panel(inputs, rows)
                    scores = pair_enumeration_gini(panel)
                    self.assertEqual(distinct_behavior_gini(panel), scores)
                    frozen = freeze_lambda_frontier(panel, seed=7)
                    for values in universe:
                        truth = dict(zip(inputs, values))
                        results = evaluate_lambda_frontier(frozen, truth=truth)
                        wrong = tuple(row for row in rows if row != values)
                        wrong_classes = set(wrong)
                        for policy, result in zip(frozen.policies, results):
                            result_count += 1
                            self.assertEqual(result.query_spend, int(bool(size)))
                            self.assertEqual(
                                result.detection.wrong_responses, len(wrong)
                            )
                            self.assertEqual(
                                result.detection.wrong_behaviors, len(wrong_classes)
                            )
                            masses = dict(result.choice_distribution)
                            if size:
                                self.assertEqual(sum(masses.values()), Fraction(1))
                                self.assertGreaterEqual(
                                    min(masses.values()), policy.exploration / width
                                )
                                self.assertTrue(result.floor_satisfied)
                                expected_gain = sum(
                                    (masses[x] * scores[x] for x in inputs), Fraction(0)
                                )
                                self.assertEqual(
                                    result.expected_distinct_behavior_gini,
                                    expected_gain,
                                )
                                # Vertices of the probability simplex after subtracting the floor.
                                vertex_gains = tuple(
                                    sum(
                                        (
                                            policy.exploration * scores[x] / width
                                            for x in inputs
                                        ),
                                        Fraction(0),
                                    )
                                    + (1 - policy.exploration) * scores[vertex]
                                    for vertex in inputs
                                )
                                self.assertEqual(expected_gain, max(vertex_gains))
                                expected_responses = sum(
                                    (
                                        masses[x]
                                        * sum(
                                            row[index] != values[index] for row in rows
                                        )
                                        for index, x in enumerate(inputs)
                                    ),
                                    Fraction(0),
                                )
                                expected_behaviors = sum(
                                    (
                                        masses[x]
                                        * sum(
                                            row[index] != values[index]
                                            for row in set(rows)
                                        )
                                        for index, x in enumerate(inputs)
                                    ),
                                    Fraction(0),
                                )
                            else:
                                expected_responses = expected_behaviors = Fraction(0)
                            self.assertEqual(
                                result.detection.expected_wrong_response_detections,
                                expected_responses,
                            )
                            self.assertEqual(
                                result.detection.expected_wrong_behavior_detections,
                                expected_behaviors,
                            )
                            self.assertEqual(
                                result.detection.response_detection_rate,
                                expected_responses / len(wrong) if wrong else None,
                            )
                            self.assertEqual(
                                result.detection.behavior_detection_rate,
                                expected_behaviors / len(wrong_classes)
                                if wrong_classes
                                else None,
                            )
                            probabilities = [
                                sum(
                                    (
                                        masses[x]
                                        for index, x in enumerate(inputs)
                                        if row[index] != values[index]
                                    ),
                                    Fraction(0),
                                )
                                for row in wrong_classes
                            ]
                            self.assertEqual(
                                result.detection.minimum_wrong_detection_probability,
                                min(probabilities, default=None),
                            )
                            if size:
                                selected_column = inputs.index(result.selected_input)
                                self.assertEqual(
                                    result.detection.realized_wrong_response_detections,
                                    sum(
                                        row[selected_column] != values[selected_column]
                                        for row in rows
                                    ),
                                )
                                self.assertEqual(
                                    result.detection.realized_wrong_behavior_detections,
                                    sum(
                                        row[selected_column] != values[selected_column]
                                        for row in set(rows)
                                    ),
                                )
        self.assertEqual(panel_count, 210)
        self.assertEqual(result_count, 7400)


if __name__ == "__main__":
    unittest.main()
