from __future__ import annotations

import unittest
from dataclasses import replace
from math import log
from unittest.mock import patch

from ucode import selective_evaluation
from ucode.selective_evaluation import (
    OutcomeRecord,
    PredictionRecord,
    evaluate_selective_policies,
    fit_isotonic_risk,
    select_risk_threshold,
    validate_evaluation_records,
)


class IsotonicRiskTests(unittest.TestCase):
    def test_pava_returns_monotone_failure_probabilities(self):
        model = fit_isotonic_risk([(0.1, True), (0.2, False), (0.3, True), (0.4, False)])
        values = [model.predict(score) for score in (0.0, 0.1, 0.2, 0.3, 0.4, 1.0)]
        self.assertEqual(values, sorted(values))
        self.assertTrue(all(0.0 <= value <= 1.0 for value in values))

    def test_empty_training_data_is_rejected(self):
        with self.assertRaises(ValueError):
            fit_isotonic_risk([])


class ThresholdSelectionTests(unittest.TestCase):
    def test_registered_zero_error_boundary_counts_groups_not_rows(self):
        for groups, feasible in ((75, False), (76, True)):
            names = [str(index) for index in range(groups)] * 2
            selection = select_risk_threshold(
                [0.0] * len(names), [True] * len(names), [True] * len(names), names,
                target_group_risk=0.10, confidence=1 - 0.05 / 7,
            )
            self.assertEqual(selection.threshold is not None, feasible)

    def test_threshold_requires_release_gate_and_group_risk_bound(self):
        scores = [0.05, 0.08, 0.12, 0.15]
        eligible = [True, True, False, True]
        correct = [True, True, False, False]
        groups = ["g1", "g2", "g3", "g4"]
        result = select_risk_threshold(
            scores,
            eligible,
            correct,
            groups,
            target_group_risk=1.0,
            confidence=0.80,
        )
        self.assertIsNotNone(result.threshold)
        self.assertEqual(result.accepted_assignments, 3)
        self.assertEqual(result.accepted_groups, 3)
        self.assertEqual(result.candidate_thresholds, 21)
        self.assertLessEqual(result.upper_bound, 1.0)

    def test_no_threshold_is_returned_when_risk_target_is_unattainable(self):
        result = select_risk_threshold(
            [0.1, 0.2],
            [True, True],
            [False, False],
            ["g1", "g2"],
            target_group_risk=0.01,
            confidence=0.95,
        )
        self.assertIsNone(result.threshold)
        self.assertEqual(result.accepted_assignments, 0)


class EvaluationTests(unittest.TestCase):
    def setUp(self):
        self.predictions = []
        self.outcomes = []
        for split, offset in (("train", 0), ("calibration", 10), ("test", 20)):
            for i in range(4):
                pair_id = f"{split}-pair-{i}"
                assignment_id = f"{pair_id}-p1"
                score = (i + 1) / 5
                correct = i < 3
                self.predictions.append(
                    PredictionRecord(
                        assignment_id=assignment_id,
                        pair_id=pair_id,
                        group_id=f"{split}-group-{i}",
                        task_id=f"{split}-task-{i}",
                        split=split,
                        policy_id="p1",
                        provider_id="openai",
                        model_id="smoke-model",
                        model_revision="toy-v1",
                        benchmark_id="toy",
                        raw_risk=score,
                        terminal_status="proved" if i != 3 else "timeout",
                        candidate_sha256="1" * 64,
                        specification_sha256="2" * 64,
                        verification_receipt_sha256="3" * 64,
                        cost={"tokens": 10 + i, "verifier_calls": 1, "wall_seconds": 0.2},
                        proof_obligations_complete=i != 3,
                        assumptions_verified=i != 3,
                        certificate_sha256=(f"{i + 1:064x}" if i != 3 else None),
                        certificate_replay_passed=True if i != 3 else None,
                        verifier_id="primary-verifier" if i != 3 else None,
                        certificate_replay_verifier="independent-checker" if i != 3 else None,
                        certificate_replay_receipt_sha256=(f"{i + 11:064x}" if i != 3 else None),
                    )
                )
                self.outcomes.append(
                    OutcomeRecord(
                        assignment_id=assignment_id,
                        pair_id=pair_id,
                        group_id=f"{split}-group-{i}",
                        task_id=f"{split}-task-{i}",
                        split=split,
                        is_correct=correct,
                        oracle_source="toy-fixture",
                    )
                )

    def test_evaluation_reports_metrics_and_reproducibility_metadata(self):
        result = evaluate_selective_policies(
            self.predictions,
            self.outcomes,
            target_group_risk=1.0,
            confidence=0.80,
            ece_bins=4,
        )
        policy = result["policies"]["p1"]
        self.assertEqual(result["status"], "computed_from_supplied_records")
        self.assertEqual(policy["test"]["assignments"], 4)
        self.assertIn("brier_score", policy["test"]["calibration"])
        self.assertIn("selective_risk", policy["test"])
        self.assertIn("total", policy["test"]["cost"])
        self.assertIn("risk_coverage_curve", policy["test"])
        self.assertIn("threshold_selection", policy)
        self.assertIn("total_cost_per_correct_accepted_task", policy["test"]["cost"])
        self.assertTrue(policy["threshold_selection"]["risk_control_applied"])
        self.assertEqual(result["bootstrap"]["replicates"], 10000)

    def test_group_leakage_across_splits_is_rejected(self):
        broken = list(self.outcomes)
        broken[0] = replace(broken[0], group_id="shared-group")
        broken[4] = replace(broken[4], group_id="shared-group")
        changed_predictions = list(self.predictions)
        changed_predictions[0] = replace(changed_predictions[0], group_id="shared-group")
        changed_predictions[4] = replace(changed_predictions[4], group_id="shared-group")
        with self.assertRaisesRegex(ValueError, "group_id appears in multiple splits"):
            validate_evaluation_records(changed_predictions, broken)

    def test_decision_matrix_and_scores_match_hand_calculation(self):
        predictions = [
            replace(row, raw_risk=0.5, terminal_status="timeout" if index % 4 == 2 else row.terminal_status)
            for index, row in enumerate(self.predictions)
        ]
        outcomes = [replace(row, is_correct=index % 4 in (0, 2)) for index, row in enumerate(self.outcomes)]
        result = evaluate_selective_policies(predictions, outcomes, target_group_risk=1.0)
        metrics = result["policies"]["p1"]["test"]
        self.assertEqual(metrics["decision_matrix"], {
            "released": {"correct": 1, "incorrect": 1},
            "not_released": {"correct": 1, "incorrect": 1},
            "unknown": {"released": 0, "not_released": 0},
        })
        self.assertAlmostEqual(metrics["calibration"]["brier_score"], 0.25)
        self.assertAlmostEqual(metrics["calibration"]["log_loss"], log(2))
        self.assertAlmostEqual(metrics["calibration"]["ece"], 0.0)
        self.assertAlmostEqual(metrics["coverage"], 0.5)
        self.assertAlmostEqual(metrics["selective_risk"], 0.5)
        self.assertAlmostEqual(metrics["aurc"], 0.25)
        self.assertEqual(metrics["cost"]["total_cost_per_correct_accepted_task"]["tokens"], 46)

    def test_paired_cluster_bootstrap_is_reported_against_primary_comparator(self):
        predictions = list(self.predictions)
        outcomes = list(self.outcomes)
        for prediction in self.predictions:
            paired_id = prediction.assignment_id + "-verify-all"
            predictions.append(
                replace(
                    prediction,
                    assignment_id=paired_id,
                    policy_id="verify_all",
                    terminal_status="proved",
                    proof_obligations_complete=True,
                    assumptions_verified=True,
                    certificate_sha256=f"{len(predictions) + 1:064x}",
                    certificate_replay_passed=True,
                    verifier_id="primary-verifier",
                    certificate_replay_verifier="independent-checker",
                    certificate_replay_receipt_sha256=f"{len(predictions) + 11:064x}",
                )
            )
            outcome = next(
                row for row in self.outcomes if row.assignment_id == prediction.assignment_id
            )
            outcomes.append(replace(outcome, assignment_id=paired_id))
        result = evaluate_selective_policies(
            predictions,
            outcomes,
            target_group_risk=1.0,
            confidence=0.80,
            ece_bins=4,
            primary_comparator="verify_all",
            bootstrap_replicates=100,
        )
        contrast = result["paired_contrasts_vs_primary"]["p1"]
        self.assertEqual(contrast["paired_assignments"], 4)
        self.assertEqual(contrast["independent_groups"], 4)
        self.assertEqual(contrast["bootstrap_replicates"], 100)
        self.assertEqual(len(contrast["cluster_bootstrap_95_percentile_interval"]), 2)

    def _matched_rows(self):
        preds, outs = list(self.predictions), list(self.outcomes)
        for p, o in zip(self.predictions, self.outcomes):
            preds.append(replace(p, assignment_id=p.assignment_id+"-all", policy_id="verify_all"))
            outs.append(replace(o, assignment_id=o.assignment_id+"-all"))
        return preds, outs

    def test_missing_labels_are_never_silent_failures(self):
        preds, outs = self._matched_rows()
        outs = [replace(o, is_correct=None, adjudication_status="disputed")
                if o.pair_id == "test-pair-0" else o for o in outs]
        result = evaluate_selective_policies(preds, outs, target_group_risk=1,
                                             primary_comparator="verify_all", bootstrap_replicates=100)
        test = result["policies"]["p1"]["test"]
        self.assertEqual(test["accepted"], 3)
        self.assertEqual(test["selective_risk_range"], [0, 1/3])
        self.assertIsNone(test["selective_risk"])
        self.assertIsNone(test["aurc"])
        self.assertEqual(test["group_risk_bound"]["unresolved_groups"], 1)
        self.assertEqual(test["calibration_among_eligible_proofs"]["brier_score"], 0)
        self.assertIsNone(test["cost"]["total_cost_per_correct_accepted_task"]["tokens"])
        self.assertEqual(result["primary_comparisons"]["p1"]["status"], "missing_release_labels")
        self.assertIsNone(result["paired_contrasts_vs_primary"]["p1"]["mean_difference"])
        for idx in (0, 4):
            changed = list(outs)
            changed[idx] = replace(outs[idx], is_correct=None, adjudication_status="missing_oracle")
            with self.assertRaisesRegex(ValueError, "labels must be complete"):
                evaluate_selective_policies(preds, changed, target_group_risk=1)

    def test_primary_retention_and_blind_thinning_control(self):
        preds, outs = self._matched_rows()
        # High risk eligible proof is incorrect for both policies. The threshold
        # is selected using only the separate calibration split.
        preds = [replace(p, raw_risk=1) if p.pair_id.endswith("2") else p for p in preds]
        outs = [replace(o, is_correct=False) if o.pair_id.endswith("2") else o for o in outs]
        def evaluate():
            return evaluate_selective_policies(preds, outs, target_group_risk=.9, confidence=.95,
                threshold_grid=(0, 1), primary_comparator="verify_all", bootstrap_replicates=100)
        result = evaluate()["primary_comparisons"]["p1"]
        self.assertTrue(result["meets_retention"])
        self.assertEqual(result["wrong_releases_prevented"], 1)
        self.assertEqual(result["excess_prevention_per_assignment"], .25)
        outs = [replace(o, is_correct=True) if o.pair_id=="test-pair-2" else o for o in outs]
        revised = evaluate()["primary_comparisons"]["p1"]
        self.assertFalse(revised["meets_retention"])
        self.assertAlmostEqual(revised["correct_release_retention"], 2/3)
        preds[8] = replace(preds[8], candidate_sha256="f"*64)
        self.assertEqual(evaluate()["primary_comparisons"]["p1"]["status"], "unmatched_evidence_or_decisions")

    def test_task_id_overlap_across_splits_is_rejected(self):
        outcomes = list(self.outcomes)
        outcomes[4] = replace(outcomes[4], task_id=outcomes[0].task_id)
        predictions = list(self.predictions)
        predictions[4] = replace(predictions[4], task_id=outcomes[0].task_id)
        with self.assertRaisesRegex(ValueError, "task_id appears in multiple splits"):
            validate_evaluation_records(predictions, outcomes)

    def test_task_id_cannot_map_to_multiple_lineage_groups(self):
        for split in ("train", "calibration", "test"):
            with self.subTest(split=split):
                outcomes = list(self.outcomes)
                predictions = list(self.predictions)
                first, second = [
                    index for index, row in enumerate(outcomes) if row.split == split
                ][:2]
                task_id = outcomes[first].task_id
                outcomes[second] = replace(outcomes[second], task_id=task_id)
                predictions[second] = replace(predictions[second], task_id=task_id)
                with self.assertRaisesRegex(ValueError, "task_id maps to multiple group_ids"):
                    validate_evaluation_records(predictions, outcomes)

    def test_repeated_task_assignments_share_one_lineage_group(self):
        predictions, outcomes = self._matched_rows()
        for first, second in ((0, 1), (4, 5), (8, 9), (12, 13), (16, 17), (20, 21)):
            metadata = dict(task_id=outcomes[first].task_id, group_id=outcomes[first].group_id)
            outcomes[second] = replace(outcomes[second], **metadata)
            predictions[second] = replace(predictions[second], **metadata)
        validate_evaluation_records(predictions, outcomes)

    def test_registered_risk_scope_only_selects_the_two_eligible_arms(self):
        eligible_arms = (
            "ucode_calibrated_selective_verification",
            "ucode_without_specification_signal",
        )
        diagnostic_arms = (
            "single_model_unverified",
            "self_consistency",
            "cross_provider_vote",
            "uncertainty_selective_without_formal_evidence",
        )
        policy_ids = (*eligible_arms, *diagnostic_arms, "verify_all")
        predictions = []
        outcomes = []
        for policy_id in policy_ids:
            suffix = f"-{policy_id}"
            predictions.extend(
                replace(row, assignment_id=row.assignment_id + suffix, policy_id=policy_id)
                for row in self.predictions
            )
            outcomes.extend(
                replace(row, assignment_id=row.assignment_id + suffix)
                for row in self.outcomes
            )

        with patch.object(
            selective_evaluation,
            "select_risk_threshold",
            wraps=selective_evaluation.select_risk_threshold,
        ) as selector:
            result = evaluate_selective_policies(
                predictions,
                outcomes,
                target_group_risk=1.0,
                confidence=0.80,
                registered_policy_count=7,
            )
        self.assertEqual(selector.call_count, len(eligible_arms))
        self.assertEqual(result["registered_policy_count"], 7)
        self.assertAlmostEqual(result["policy_adjusted_confidence"], 1 - 0.20 / 7)
        for policy_id in eligible_arms:
            selection = result["policies"][policy_id]["threshold_selection"]
            self.assertTrue(selection["risk_control_applied"])
            self.assertIsNotNone(selection["threshold"])

        for policy_id in diagnostic_arms:
            with self.subTest(policy=policy_id):
                policy = result["policies"][policy_id]
                diagnostic = policy["threshold_selection"]
                self.assertFalse(diagnostic["risk_control_applied"])
                self.assertIsNone(diagnostic["threshold"])
                self.assertIsNone(diagnostic["calibration_upper_bound"])
                self.assertEqual(diagnostic["candidate_thresholds"], 0)
                self.assertEqual(diagnostic["accepted_assignments"], 0)
                self.assertTrue(diagnostic["no_release_threshold_meets_target"])
                self.assertEqual(diagnostic["method"], "diagnostic_only_no_risk_claim")
                self.assertEqual(policy["test"]["accepted"], 0)
                self.assertIsNone(policy["test"]["group_risk_bound"]["one_sided_exact_upper"])

        comparator = result["policies"]["verify_all"]
        self.assertFalse(comparator["threshold_selection"]["risk_control_applied"])
        self.assertEqual(comparator["threshold_selection"]["threshold"], 1.0)
        self.assertEqual(comparator["test"]["accepted"], 3)

    def test_custom_arm_mixed_with_registered_arms_has_no_risk_claim(self):
        custom_id = "custom_selective_arm"
        eligible_ids = (
            "ucode_calibrated_selective_verification",
            "ucode_without_specification_signal",
        )
        diagnostic_ids = (
            "single_model_unverified",
            "self_consistency",
            "cross_provider_vote",
            "uncertainty_selective_without_formal_evidence",
        )
        registered_cases = tuple((policy_id,) for policy_id in (*eligible_ids, *diagnostic_ids))
        for registered_ids in (*registered_cases, (*eligible_ids, *diagnostic_ids)):
            with self.subTest(registered_arms=registered_ids):
                predictions = []
                outcomes = []
                for policy_id in (custom_id, *registered_ids):
                    suffix = f"-{policy_id}"
                    predictions.extend(
                        replace(row, assignment_id=row.assignment_id + suffix, policy_id=policy_id)
                        for row in self.predictions
                    )
                    outcomes.extend(
                        replace(row, assignment_id=row.assignment_id + suffix)
                        for row in self.outcomes
                    )
                result = evaluate_selective_policies(
                    predictions,
                    outcomes,
                    target_group_risk=1.0,
                    registered_policy_count=7,
                )
                custom = result["policies"][custom_id]
                selection = custom["threshold_selection"]
                self.assertFalse(selection["risk_control_applied"])
                self.assertIsNone(selection["threshold"])
                self.assertIsNone(selection["calibration_upper_bound"])
                self.assertEqual(selection["candidate_thresholds"], 0)
                self.assertEqual(selection["method"], "diagnostic_only_no_risk_claim")
                self.assertEqual(custom["test"]["accepted"], 0)
                for policy_id in registered_ids:
                    registered = result["policies"][policy_id]["threshold_selection"]
                    self.assertEqual(registered["risk_control_applied"], policy_id in eligible_ids)

    def test_custom_arm_alone_keeps_generic_thresholding(self):
        custom_id = "custom_selective_arm"
        predictions = [
            replace(row, policy_id=custom_id) for row in self.predictions
        ]
        result = evaluate_selective_policies(
            predictions,
            self.outcomes,
            target_group_risk=1.0,
        )
        selection = result["policies"][custom_id]["threshold_selection"]
        self.assertTrue(selection["risk_control_applied"])
        self.assertIsNotNone(selection["threshold"])
        self.assertEqual(selection["method"], "exact_binomial_bonferroni")

    def test_threshold_grid_must_be_fixed_and_strictly_increasing(self):
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            select_risk_threshold(
                [0.1],
                [True],
                [True],
                ["g1"],
                target_group_risk=1.0,
                confidence=0.5,
                threshold_grid=[0.5, 0.2],
            )

    def test_outcome_and_prediction_ids_must_match(self):
        with self.assertRaisesRegex(ValueError, "assignment ids differ"):
            validate_evaluation_records(self.predictions, self.outcomes[:-1])


if __name__ == "__main__":
    unittest.main()
