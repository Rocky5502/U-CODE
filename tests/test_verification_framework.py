"""Tests for the bounded public verification-framework facade."""

from dataclasses import FrozenInstanceError
from fractions import Fraction
import unittest

from ucode.contract_benchmark import build_tasks, replay, verify
from ucode.query_baselines import (
    GUARDED_FRONTIER,
    Candidate,
    CandidatePanel,
    choose_queries,
    evaluate_queries,
)
from ucode.verification_framework import (
    EvidencePlan,
    FrameworkConfig,
    ReleaseDecision,
    decide_release,
    plan_evidence,
)


def make_panel(inputs=(-2, 5, 8)):
    return CandidatePanel(
        tuple(inputs),
        (
            Candidate("candidate-a", (0, 0, 0)),
            Candidate("candidate-b", (1, 1, 0)),
        ),
    )


class VerificationFrameworkTests(unittest.TestCase):
    def test_public_records_are_immutable(self):
        config = FrameworkConfig()
        self.assertIsInstance(config, FrameworkConfig)
        with self.assertRaises(FrozenInstanceError):
            config.query_budget = 0

        plan = plan_evidence(make_panel(), ("candidate-a",), config)
        self.assertIsInstance(plan, EvidencePlan)
        with self.assertRaises(FrozenInstanceError):
            plan.query_spend = 0

        decision = decide_release(True, True, True, config)
        self.assertIsInstance(decision, ReleaseDecision)
        with self.assertRaises(FrozenInstanceError):
            decision.release = False

    def test_empty_panel_abstains_without_spending(self):
        panel = CandidatePanel((), ())

        plan = plan_evidence(panel, (), FrameworkConfig())

        self.assertTrue(plan.abstained)
        self.assertEqual(plan.action, "abstain")
        self.assertEqual(plan.query_spend, 0)
        self.assertIsNone(plan.selected_input)
        self.assertEqual(plan.reason_code, "empty_panel")

    def test_no_proved_candidates_abstains_without_query(self):
        plan = plan_evidence(make_panel(), (), FrameworkConfig())

        self.assertTrue(plan.abstained)
        self.assertEqual(plan.query_spend, 0)
        self.assertIsNone(plan.query_choice)
        self.assertEqual(plan.reason_code, "no_proved_candidates")

    def test_one_query_uses_configured_guarded_frontier_distribution(self):
        config = FrameworkConfig(
            query_budget=1,
            baseline=GUARDED_FRONTIER,
            seed=11,
        )
        panel = make_panel()

        plan = plan_evidence(panel, ("candidate-a", "candidate-b"), config)
        expected = choose_queries(panel, seed=11)[GUARDED_FRONTIER]

        self.assertFalse(plan.abstained)
        self.assertEqual(plan.action, "query")
        self.assertEqual(plan.query_spend, 1)
        self.assertEqual(plan.selected_input, expected.selected_input)
        self.assertEqual(plan.query_distribution, expected.choice_distribution)
        self.assertEqual(
            plan.query_distribution,
            ((-2, Fraction(5, 12)), (5, Fraction(5, 12)), (8, Fraction(1, 6))),
        )
        self.assertEqual(plan.proven_candidate_ids, ("candidate-a", "candidate-b"))

    def test_query_budget_is_enforced(self):
        plan = plan_evidence(
            make_panel(),
            ("candidate-a",),
            FrameworkConfig(query_budget=0),
        )

        self.assertTrue(plan.abstained)
        self.assertEqual(plan.query_spend, 0)
        self.assertEqual(plan.reason_code, "query_budget_exhausted")

    def test_hidden_truth_changes_after_planning_do_not_change_plan(self):
        panel = make_panel()
        config = FrameworkConfig(seed=19, baseline=GUARDED_FRONTIER)
        before = plan_evidence(panel, ("candidate-a", "candidate-b"), config)

        choices = choose_queries(panel, seed=config.seed)
        first_truth = {-2: 0, 5: 0, 8: 0}
        second_truth = {-2: 1, 5: 1, 8: 1}
        first_results = evaluate_queries(panel, choices, first_truth)
        second_results = evaluate_queries(panel, choices, second_truth)

        self.assertNotEqual(first_results, second_results)
        self.assertEqual(
            before,
            plan_evidence(panel, ("candidate-a", "candidate-b"), config),
        )
        self.assertEqual(before.selected_input, choices[GUARDED_FRONTIER].selected_input)

    def test_unproved_panel_rows_do_not_influence_planning(self):
        proven_panel = make_panel()
        panel_with_unproved_candidate = CandidatePanel(
            proven_panel.inputs,
            proven_panel.candidates
            + (Candidate("candidate-unproved", (9, 8, 7)),),
        )
        config = FrameworkConfig(seed=11, baseline=GUARDED_FRONTIER)

        planned = plan_evidence(
            proven_panel,
            ("candidate-a", "candidate-b"),
            config,
        )
        with_unproved = plan_evidence(
            panel_with_unproved_candidate,
            ("candidate-a", "candidate-b"),
            config,
        )

        self.assertEqual(planned, with_unproved)

    def test_release_gate_failures_abstain_with_structured_reasons(self):
        config = FrameworkConfig()
        cases = (
            ((False, True, True), "contract_not_proved"),
            ((True, False, True), "replay_failed"),
            ((True, True, False), "calibration_not_allowed"),
        )
        for gates, reason_code in cases:
            with self.subTest(gates=gates):
                decision = decide_release(*gates, config)
                self.assertFalse(decision.release)
                self.assertTrue(decision.abstained)
                self.assertEqual(decision.action, "abstain")
                self.assertEqual(decision.reason_code, reason_code)
                self.assertTrue(decision.reason)

    def test_release_requires_all_gates(self):
        decision = decide_release(True, True, True, FrameworkConfig())

        self.assertTrue(decision.release)
        self.assertFalse(decision.abstained)
        self.assertEqual(decision.action, "release")
        self.assertEqual(decision.reason_code, "release_gates_passed")

    def test_existing_contract_verifier_and_replayer_feed_release_gates(self):
        task = build_tasks()[0]
        expression = ["+", ["*", 2, "x"], 1]
        receipt = verify(task, expression)
        replay_passed = replay(task, expression, receipt)

        decision = decide_release(
            receipt["status"] == "proved",
            replay_passed,
            True,
            FrameworkConfig(),
        )

        self.assertTrue(replay_passed)
        self.assertTrue(decision.release)


if __name__ == "__main__":
    unittest.main()
