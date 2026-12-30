from hashlib import sha256
import unittest

from ucode.formal_verification import (
    CandidateSignals,
    DecisionAction,
    VerificationEvidence,
    VerifierStatus,
    decide_release,
    disagreement_rate,
    estimate_uncertainty,
)


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def evidence(status: VerifierStatus, **kwargs) -> VerificationEvidence:
    return VerificationEvidence(
        status=status,
        verifier="mock-verifier",
        verifier_version="1",
        property_id="p1",
        candidate_sha256=digest("candidate"),
        specification_sha256=digest("specification"),
        **kwargs,
    )


class FormalVerificationTests(unittest.TestCase):
    def test_complete_proof_is_the_only_accept_path(self):
        record = evidence(
            VerifierStatus.PROVED,
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest("certificate"),
            certificate_replay_passed=True,
            certificate_replay_verifier="independent-checker",
            certificate_replay_receipt_sha256=digest("replay-receipt"),
        )
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0, prior_failure_risk=0.0), record)
        decision = decide_release(record, estimate, calibrated_risk=0.05, threshold=0.2)
        self.assertEqual(decision.action, DecisionAction.ACCEPT)
        self.assertTrue(decision.accepted)
        self.assertEqual(decision.risk_score, 0.05)
        self.assertEqual(decision.uncalibrated_score, estimate.overall)

    def test_proof_without_certificate_and_replay_abstains_or_repairs(self):
        record = evidence(
            VerifierStatus.PROVED,
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest("certificate"),
        )
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0), record)
        decision = decide_release(record, estimate, remaining_budget=0.0)
        self.assertEqual(decision.action, DecisionAction.ABSTAIN)
        self.assertTrue("certificate" in decision.reason or "replay" in decision.reason)

    def test_counterexample_is_never_accepted(self):
        record = evidence(
            VerifierStatus.COUNTEREXAMPLE,
            counterexample_sha256=digest("counterexample"),
            counterexample_replay_passed=True,
        )
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0), record)
        decision = decide_release(record, estimate, remaining_budget=2.0, repair_cost=1.0)
        self.assertEqual(decision.action, DecisionAction.REPAIR)
        self.assertFalse(decision.accepted)

    def test_timeout_abstains_when_no_repair_budget_remains(self):
        record = evidence(VerifierStatus.TIMEOUT)
        estimate = estimate_uncertainty(CandidateSignals(0.2, 0.1), record)
        decision = decide_release(record, estimate)
        self.assertEqual(decision.action, DecisionAction.ABSTAIN)

    def test_disagreement_rate_is_modal_disagreement(self):
        self.assertAlmostEqual(disagreement_rate(["a", "a", "b", "c"]), 0.5)
        with self.assertRaises(ValueError):
            disagreement_rate([])

    def test_uncalibrated_score_cannot_authorize_release(self):
        record = evidence(
            VerifierStatus.PROVED,
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest("certificate"),
            certificate_replay_passed=True,
            certificate_replay_verifier="independent-checker",
            certificate_replay_receipt_sha256=digest("replay-receipt"),
        )
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0), record)
        decision = decide_release(record, estimate, threshold=1.0)
        self.assertEqual(decision.action, DecisionAction.ABSTAIN)
        self.assertIn("calibrated", decision.reason)

    def test_high_calibrated_risk_blocks_a_complete_proof(self):
        record = evidence(
            VerifierStatus.PROVED,
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest("certificate"),
            certificate_replay_passed=True,
            certificate_replay_verifier="independent-checker",
            certificate_replay_receipt_sha256=digest("replay-receipt"),
        )
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0), record)
        decision = decide_release(record, estimate, calibrated_risk=0.9, threshold=0.2)
        self.assertEqual(decision.action, DecisionAction.ABSTAIN)
        self.assertEqual(decision.risk_score, 0.9)

    def test_same_verifier_identity_does_not_claim_independent_replay(self):
        record = evidence(
            VerifierStatus.PROVED,
            bound_complete=True,
            assumptions_verified=True,
            certificate_sha256=digest("certificate"),
            certificate_replay_passed=True,
            certificate_replay_verifier="mock-verifier",
            certificate_replay_receipt_sha256=digest("replay-receipt"),
        )
        self.assertFalse(record.record_structurally_complete)
        estimate = estimate_uncertainty(CandidateSignals(0.0, 0.0), record)
        decision = decide_release(record, estimate, calibrated_risk=0.0)
        self.assertFalse(decision.accepted)


if __name__ == "__main__":
    unittest.main()
