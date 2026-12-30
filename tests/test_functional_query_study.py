"""Synthetic-only contract tests for source-relative functional query analysis."""
from dataclasses import FrozenInstanceError
from fractions import Fraction
import inspect
import json
import unittest
from unittest.mock import patch

from ucode.query_baselines import Candidate, CandidatePanel
from ucode import functional_query_study as study_module
from ucode.functional_query_study import (
    DIAGNOSTIC_FIXED_SMALLEST,
    DIAGNOSTIC_INSTANCE_FREQUENCY,
    DIAGNOSTIC_MAX_GINI,
    DIAGNOSTIC_PAIR_COVERAGE,
    GUARDED_HALF_UNIFORM,
    LAMBDA_0,
    LAMBDA_1_4,
    LAMBDA_1_2,
    LAMBDA_3_4,
    POLICY_ORDER,
    RANDOMIZED_MAX_GINI,
    UNIFORM_RANDOM,
    freeze_study,
    frozen_snapshot,
    score_study,
)


def outcome(value):
    """Produce a small canonical JSON string representing a typed outcome."""
    return json.dumps(
        {"type": "return", "value": value}, sort_keys=True, separators=(",", ":")
    )


def panel(inputs, rows, ids=None):
    if ids is None:
        ids = tuple(f"candidate-{index}" for index in range(len(rows)))
    return CandidatePanel(
        tuple(inputs),
        tuple(Candidate(candidate_id, tuple(row)) for candidate_id, row in zip(ids, rows)),
    )


def q(num, den=1):
    return {"numerator": num, "denominator": den}


class FreezeContractTests(unittest.TestCase):
    def test_freeze_has_no_truth_or_reference_parameter_and_calls_no_scorer(self):
        parameters = tuple(inspect.signature(freeze_study).parameters)
        self.assertEqual(parameters, ("panels", "seed"))
        source = panel((2, 1), ((outcome(0), outcome(0)), (outcome(1), outcome(0))))
        with patch.object(
            study_module, "analyze_choice", side_effect=AssertionError("truth used")
        ):
            frozen = freeze_study({"task": source})
        self.assertEqual(frozen.panels[0].panel.inputs, (1, 2))
        with self.assertRaises(FrozenInstanceError):
            frozen.seed = 3

    def test_all_policies_are_budget_matched_on_nonempty_and_empty_panels(self):
        cases = {
            "active": panel((0, 1), ((outcome(0), outcome(1)),)),
            "no-candidates": CandidatePanel((0, 1), ()),
            "no-inputs": CandidatePanel((), (Candidate("c", ()),)),
            "fully-empty": CandidatePanel((), ()),
        }
        frozen = freeze_study(cases)
        for task in frozen.panels:
            with self.subTest(task=task.task):
                expected_spend = int(bool(task.panel.inputs and task.panel.candidates))
                self.assertEqual(tuple(name for name, _ in task.choices), POLICY_ORDER)
                self.assertTrue(
                    all(choice.query_spend == expected_spend for _, choice in task.choices)
                )
                if not expected_spend:
                    self.assertTrue(
                        all(choice.choice_distribution == () for _, choice in task.choices)
                    )

    def test_snapshot_is_json_compatible_and_digest_is_canonical(self):
        first = freeze_study(
            {
                "z": panel((8, -1), ((outcome(0), outcome(1)),), ("b",)),
                "a": panel((2,), ((outcome(3),),), ("a",)),
            },
            seed=43,
        )
        second = freeze_study(
            {
                "a": panel((2,), ((outcome(3),),), ("a",)),
                "z": panel((-1, 8), ((outcome(1), outcome(0)),), ("b",)),
            },
            seed=43,
        )
        snap_a = frozen_snapshot(first)
        snap_b = frozen_snapshot(second)
        self.assertEqual(snap_a, snap_b)
        self.assertEqual(json.loads(json.dumps(snap_a)), snap_a)
        self.assertEqual(len(snap_a["digest"]), 64)
        self.assertEqual(tuple(p["task"] for p in snap_a["panels"]), ("a", "z"))
        mass = snap_a["panels"][1]["choices"][0]["probability_mass"]
        self.assertEqual(sum(Fraction(**item["probability"]) for item in mass), 1)

    def test_randomized_and_guarded_policies_and_baseline_diagnostics_are_present(self):
        frozen = freeze_study(
            {
                "task": panel(
                    (0, 1, 2),
                    (
                        (outcome(0), outcome(0), outcome(0)),
                        (outcome(1), outcome(0), outcome(0)),
                        (outcome(0), outcome(1), outcome(0)),
                    ),
                )
            }
        )
        choices = dict(frozen.panels[0].choices)
        self.assertEqual(
            choices[RANDOMIZED_MAX_GINI].choice_distribution,
            ((0, Fraction(1, 2)), (1, Fraction(1, 2)), (2, Fraction(0))),
        )
        self.assertEqual(
            choices[GUARDED_HALF_UNIFORM].choice_distribution,
            ((0, Fraction(5, 12)), (1, Fraction(5, 12)), (2, Fraction(1, 6))),
        )
        for name in (
            DIAGNOSTIC_MAX_GINI,
            DIAGNOSTIC_INSTANCE_FREQUENCY,
            DIAGNOSTIC_PAIR_COVERAGE,
            DIAGNOSTIC_FIXED_SMALLEST,
        ):
            self.assertEqual(choices[name].query_spend, 1)
            self.assertEqual(len(choices[name].choice_distribution), 1)


class ExactScoringTests(unittest.TestCase):
    def test_tied_maxima_isolate_lambda_and_expected_detection_is_linear_mixture(self):
        frozen = freeze_study(
            {
                "tie": panel(
                    (0, 1, 2),
                    (
                        (outcome(0), outcome(0), outcome(0)),
                        (outcome(1), outcome(0), outcome(0)),
                        (outcome(0), outcome(1), outcome(0)),
                    ),
                )
            },
            seed=7,
        )
        truth = {"tie": {0: outcome(0), 1: outcome(0), 2: outcome(1)}}
        scored = score_study(frozen, truth)
        max_gini_rate = Fraction(1, 3)
        uniform_rate = Fraction(5, 9)
        expected_rate_by_lambda = {
            LAMBDA_0: Fraction(1, 3),
            LAMBDA_1_4: Fraction(7, 18),
            LAMBDA_1_2: Fraction(4, 9),
            LAMBDA_3_4: Fraction(1, 2),
        }
        for policy, rate in expected_rate_by_lambda.items():
            with self.subTest(policy=policy):
                choice = dict(frozen.panels[0].choices)[policy]
                self.assertEqual(choice.tied_inputs, (0, 1))
                level = {
                    LAMBDA_0: Fraction(0),
                    LAMBDA_1_4: Fraction(1, 4),
                    LAMBDA_1_2: Fraction(1, 2),
                    LAMBDA_3_4: Fraction(3, 4),
                }[policy]
                self.assertEqual(dict(choice.choice_distribution)[2], level / 3)
                result = scored["per_task"][0]["policies"][policy]
                exact_rate = q(rate.numerator, rate.denominator)
                self.assertEqual(result["response_detection_rate"], exact_rate)
                self.assertEqual(result["behavior_detection_rate"], exact_rate)
                # lambda policy is lambda * uniform + (1-lambda) * max-Gini.
                self.assertEqual(
                    rate, level * uniform_rate + (1 - level) * max_gini_rate
                )

    def test_duplicate_instances_change_response_weight_but_not_behavior_count(self):
        frozen = freeze_study(
            {
                "duplicates": panel(
                    (0, 1),
                    (
                        (outcome("bad"), outcome("ok")),
                        (outcome("bad"), outcome("ok")),
                        (outcome("ok"), outcome("ok")),
                    ),
                )
            }
        )
        scored = score_study(
            frozen,
            {"duplicates": {0: outcome("ok"), 1: outcome("ok")}},
        )
        random_task = scored["per_task"][0]["policies"][UNIFORM_RANDOM]
        self.assertEqual(random_task["wrong_responses"], 2)
        self.assertEqual(random_task["wrong_behaviors"], 1)
        self.assertEqual(random_task["expected_wrong_response_detections"], q(1))
        self.assertEqual(random_task["expected_wrong_behavior_detections"], q(1, 2))
        self.assertEqual(random_task["response_detection_rate"], q(1, 2))
        self.assertEqual(random_task["behavior_detection_rate"], q(1, 2))

    def test_shared_unanimous_wrong_behavior_is_counted_per_response_and_type(self):
        frozen = freeze_study(
            {"shared": panel((0, 1), ((outcome(0), outcome(0)),) * 4)}
        )
        scored = score_study(
            frozen, {"shared": {0: outcome(0), 1: outcome(1)}}
        )
        summary = scored["policies"][UNIFORM_RANDOM]["overall"]
        self.assertEqual(scored["counts"]["unanimous_committees"], 1)
        self.assertEqual(scored["counts"]["wrong_candidate_instances"], 4)
        self.assertEqual(scored["counts"]["wrong_behavior_types"], 1)
        self.assertEqual(summary["expected_wrong_response_detections"], q(2))
        self.assertEqual(summary["expected_wrong_behavior_detections"], q(1, 2))
        self.assertEqual(summary["pooled_response_detection_rate"], q(1, 2))
        self.assertEqual(summary["pooled_behavior_detection_rate"], q(1, 2))
        self.assertEqual(summary["task_macro_response_detection_rate"], q(1, 2))
        self.assertEqual(summary["task_macro_behavior_detection_rate"], q(1, 2))

    def test_empty_correct_only_and_diverse_counts_and_empty_budgets(self):
        frozen = freeze_study(
            {
                "empty-candidates": CandidatePanel((0,), ()),
                "empty-domain": CandidatePanel((), (Candidate("e", ()),)),
                "correct": panel((0, 1), ((outcome(1), outcome(1)),)),
                "diverse": panel(
                    (0, 1),
                    ((outcome(0), outcome(0)), (outcome(1), outcome(0))),
                ),
            }
        )
        scored = score_study(
            frozen,
            {
                "empty-candidates": {0: outcome(0)},
                "empty-domain": {},
                "correct": {0: outcome(1), 1: outcome(1)},
                "diverse": {0: outcome(0), 1: outcome(0)},
            },
        )
        counts = scored["counts"]
        self.assertEqual(counts["tasks"], 4)
        self.assertEqual(counts["committees"], 3)
        self.assertEqual(counts["queryable_committees"], 2)
        self.assertEqual(counts["empty_tasks"], 2)
        self.assertEqual(counts["empty_candidate_committees"], 1)
        self.assertEqual(counts["empty_input_domains"], 1)
        self.assertEqual(counts["unanimous_committees"], 1)
        self.assertEqual(counts["diverse_committees"], 1)
        self.assertEqual(counts["correct_only_committees"], 1)
        self.assertEqual(
            [
                p["query_spend"]
                for p in next(
                    row for row in scored["per_task"]
                    if row["task"] == "empty-candidates"
                )["policies"].values()
            ],
            [0] * len(POLICY_ORDER),
        )
        self.assertEqual(
            scored["policies"][UNIFORM_RANDOM]["overall"][
                "task_macro_response_detection_rate"
            ],
            q(1, 2),
        )

    def test_missing_extra_task_and_input_labels_are_rejected(self):
        frozen = freeze_study({"only": panel((1, 2), ((outcome(0), outcome(1)),))})
        with self.assertRaisesRegex(ValueError, "missing=.*only"):
            score_study(frozen, {})
        with self.assertRaisesRegex(ValueError, "extra=.*other"):
            score_study(frozen, {"only": {1: outcome(0), 2: outcome(1)}, "other": {}})
        with self.assertRaisesRegex(ValueError, "input labels"):
            score_study(frozen, {"only": {1: outcome(0)}})
        with self.assertRaisesRegex(ValueError, "input labels"):
            score_study(
                frozen,
                {"only": {1: outcome(0), 2: outcome(1), 3: outcome(2)}},
            )

    def test_expected_scores_are_invariant_to_candidate_input_and_task_order(self):
        rows_a = (
            (outcome(0), outcome(0), outcome(1)),
            (outcome(1), outcome(0), outcome(0)),
            (outcome(1), outcome(1), outcome(0)),
            (outcome(1), outcome(1), outcome(0)),
        )
        ids = ("a", "b", "c", "d")
        first_panels = {
            "alpha": panel((9, -2, 4), rows_a, ids),
            "beta": panel((3, 5), ((outcome(2), outcome(3)),)),
        }
        # Reverse rows and columns together while retaining candidate IDs.
        perm = (2, 0, 1)
        rows_b = tuple(tuple(row[i] for i in perm) for row in reversed(rows_a))
        second_panels = {
            "beta": panel((5, 3), ((outcome(3), outcome(2)),)),
            "alpha": panel((4, 9, -2), rows_b, tuple(reversed(ids))),
        }
        first = freeze_study(first_panels, seed=999)
        second = freeze_study(second_panels, seed=999)
        self.assertEqual(frozen_snapshot(first), frozen_snapshot(second))
        first_truth = {
            "alpha": {-2: outcome(0), 4: outcome(0), 9: outcome(0)},
            "beta": {3: outcome(2), 5: outcome(3)},
        }
        second_truth = {
            "beta": {5: outcome(3), 3: outcome(2)},
            "alpha": {9: outcome(0), -2: outcome(0), 4: outcome(0)},
        }
        result_a = score_study(first, first_truth)
        result_b = score_study(second, second_truth)
        self.assertEqual(result_a, result_b)

    def test_strata_leave_one_out_and_per_task_differences_are_exact(self):
        frozen = freeze_study(
            {
                "u": panel((0, 1), ((outcome(0), outcome(0)),)),
                "d": panel(
                    (0, 1),
                    ((outcome(0), outcome(0)), (outcome(1), outcome(0))),
                ),
            }
        )
        truth = {
            "u": {0: outcome(0), 1: outcome(1)},
            "d": {0: outcome(0), 1: outcome(1)},
        }
        result = score_study(frozen, truth)
        random = result["policies"][UNIFORM_RANDOM]
        self.assertEqual(random["strata"]["unanimous"]["task_count"], 1)
        self.assertEqual(random["strata"]["diverse"]["task_count"], 1)
        self.assertEqual(len(random["leave_one_task_out"]), 2)
        self.assertEqual(
            random["leave_one_task_out"][0]["metrics"]["task_count"], 1
        )
        self.assertEqual(
            result["per_task"][0]["policies"][UNIFORM_RANDOM][
                "difference_vs_uniform"
            ]["response_detection_rate"],
            q(0),
        )
        self.assertIn("source_relative", result)
        self.assertNotIn("confidence_interval", json.dumps(result).lower())


if __name__ == "__main__":
    unittest.main()
