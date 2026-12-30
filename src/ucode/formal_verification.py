"""Soundness-aware records and decisions for LLM-assisted verification.

This module is an offline framework layer. It does not execute generated code,
call a model, authenticate verifier records, or claim that a probability is
calibrated. LLM outputs are proposals. A candidate can pass this decision layer
only when a caller supplies a structurally complete verifier receipt and a
separately calibrated risk estimate. Provenance and verifier soundness remain
responsibilities of the surrounding trusted runner.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from hashlib import sha256
from math import isfinite
import re
from typing import Iterable, Sequence


_SHA256 = re.compile(r"^[0-9a-f]{64}$")


class VerifierStatus(str, Enum):
    """Terminal status returned by a formal or bounded verifier."""

    PROVED = "proved"
    COUNTEREXAMPLE = "counterexample"
    UNKNOWN = "unknown"
    TIMEOUT = "timeout"
    PARSE_ERROR = "parse_error"
    NOT_RUN = "not_run"


class DecisionAction(str, Enum):
    """Action selected after combining risk and verifier evidence."""

    ACCEPT = "accept"
    REPAIR = "repair"
    ABSTAIN = "abstain"


def sha256_text(value: str) -> str:
    """Return the lowercase SHA-256 digest of UTF-8 text."""
    if not isinstance(value, str):
        raise TypeError("value must be a string")
    return sha256(value.encode("utf-8")).hexdigest()


def _digest_or_none(value: str | None, field: str) -> None:
    if value is not None and (not isinstance(value, str) or not _SHA256.fullmatch(value)):
        raise ValueError(f"{field} must be a lowercase SHA-256 digest or None")


def _unit_interval(value: float, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(float(value)):
        raise ValueError(f"{field} must be finite")
    value = float(value)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{field} must be in [0,1]")
    return value


def _nonnegative(value: float, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(float(value)):
        raise ValueError(f"{field} must be finite and nonnegative")
    value = float(value)
    if value < 0.0:
        raise ValueError(f"{field} must be nonnegative")
    return value


@dataclass(frozen=True)
class VerificationEvidence:
    """Verifier output attached to one code/specification pair.

    The record deliberately distinguishes a proof result from the conditions
    required to treat it as release evidence. A status of ``proved`` alone is
    insufficient when bounds, assumptions, or certificate replay are missing.
    """

    status: VerifierStatus
    verifier: str
    verifier_version: str
    property_id: str
    candidate_sha256: str
    specification_sha256: str
    bound_complete: bool = False
    assumptions_verified: bool = False
    certificate_sha256: str | None = None
    certificate_replay_passed: bool | None = None
    certificate_replay_verifier: str | None = None
    certificate_replay_receipt_sha256: str | None = None
    counterexample_sha256: str | None = None
    counterexample_replay_passed: bool | None = None
    raw_output_sha256: str | None = None
    elapsed_seconds: float = 0.0
    solver_seconds: float = 0.0

    def __post_init__(self) -> None:
        if not isinstance(self.status, VerifierStatus):
            raise TypeError("status must be a VerifierStatus")
        for field in ("verifier", "verifier_version", "property_id"):
            if not isinstance(getattr(self, field), str) or not getattr(self, field).strip():
                raise ValueError(f"{field} must be nonempty")
        for field in ("candidate_sha256", "specification_sha256"):
            if not _SHA256.fullmatch(getattr(self, field)):
                raise ValueError(f"{field} must be a lowercase SHA-256 digest")
        _digest_or_none(self.certificate_sha256, "certificate_sha256")
        _digest_or_none(self.certificate_replay_receipt_sha256, "certificate_replay_receipt_sha256")
        _digest_or_none(self.counterexample_sha256, "counterexample_sha256")
        _digest_or_none(self.raw_output_sha256, "raw_output_sha256")
        for field in ("bound_complete", "assumptions_verified"):
            if not isinstance(getattr(self, field), bool):
                raise ValueError(f"{field} must be bool")
        if self.certificate_replay_passed is not None and not isinstance(
            self.certificate_replay_passed, bool
        ):
            raise ValueError("certificate_replay_passed must be bool or None")
        if self.certificate_replay_verifier is not None and (
            not isinstance(self.certificate_replay_verifier, str)
            or not self.certificate_replay_verifier.strip()
        ):
            raise ValueError("certificate_replay_verifier must be nonempty or None")
        _nonnegative(self.elapsed_seconds, "elapsed_seconds")
        _nonnegative(self.solver_seconds, "solver_seconds")
        if self.counterexample_replay_passed is not None and not isinstance(
            self.counterexample_replay_passed, bool
        ):
            raise ValueError("counterexample_replay_passed must be bool or None")
        if self.status is VerifierStatus.PROVED and self.counterexample_sha256 is not None:
            raise ValueError("proved evidence cannot also contain a counterexample")
        if self.status is VerifierStatus.COUNTEREXAMPLE and self.certificate_sha256 is not None:
            raise ValueError("counterexample evidence cannot also contain a proof certificate")

    @property
    def record_structurally_complete(self) -> bool:
        """Whether required evidence fields are present in this untrusted record.

        This is a schema-level check. It does not authenticate who produced the
        record, independently execute a certificate checker, or establish that
        the formal property matches user intent.
        """
        if self.status is VerifierStatus.PROVED:
            return bool(
                self.bound_complete
                and self.assumptions_verified
                and self.certificate_sha256
                and self.certificate_replay_passed is True
                and self.certificate_replay_verifier
                and self.certificate_replay_verifier.casefold().strip()
                != self.verifier.casefold().strip()
                and self.certificate_replay_receipt_sha256
            )
        if self.status is VerifierStatus.COUNTEREXAMPLE:
            return bool(self.counterexample_sha256 and self.counterexample_replay_passed is True)
        return False

    @property
    def evidence_uncertainty(self) -> float:
        """Transparent uncertainty prior from verifier status and completeness.

        This is an engineering signal, not a calibrated probability. Calibration
        must happen on a train/calibration split with independent labels.
        """
        if self.status is VerifierStatus.PROVED:
            return 0.0 if self.record_structurally_complete else 0.35
        if self.status is VerifierStatus.COUNTEREXAMPLE:
            return 1.0 if self.record_structurally_complete else 0.85
        if self.status is VerifierStatus.TIMEOUT:
            return 0.85
        if self.status is VerifierStatus.UNKNOWN:
            return 0.75
        if self.status is VerifierStatus.PARSE_ERROR:
            return 0.95
        return 0.80


@dataclass(frozen=True)
class CandidateSignals:
    """Pre-outcome signals available before the held-out correctness label."""

    generation_disagreement: float
    specification_ambiguity: float
    public_test_failure_rate: float = 0.0
    static_warning_rate: float = 0.0
    prior_failure_risk: float = 0.5

    def __post_init__(self) -> None:
        for field in (
            "generation_disagreement",
            "specification_ambiguity",
            "public_test_failure_rate",
            "static_warning_rate",
            "prior_failure_risk",
        ):
            _unit_interval(getattr(self, field), field)


@dataclass(frozen=True)
class UncertaintyEstimate:
    """Uncalibrated component scores and their transparent aggregation."""

    generation: float
    specification: float
    verification: float
    overall: float
    method: str = "weighted_mean_precalibration"

    def __post_init__(self) -> None:
        for field in ("generation", "specification", "verification", "overall"):
            _unit_interval(getattr(self, field), field)
        if not isinstance(self.method, str) or not self.method.strip():
            raise ValueError("method must be nonempty")

    @property
    def estimated_acceptance_probability(self) -> float:
        """A score for ranking candidates before calibration, not a guarantee."""
        return 1.0 - self.overall


def estimate_uncertainty(
    signals: CandidateSignals,
    evidence: VerificationEvidence | None = None,
    weights: Sequence[float] = (0.40, 0.35, 0.25),
) -> UncertaintyEstimate:
    """Combine generation, specification, and verifier signals.

    The weights are explicit configuration. They must be learned or calibrated
    on training/calibration data before being interpreted as probabilities.
    """
    if len(weights) != 3 or any(type(w) not in (int, float) for w in weights):
        raise ValueError("weights must contain three finite nonnegative numbers")
    weights = tuple(_nonnegative(w, "weight") for w in weights)
    total = sum(weights)
    if total <= 0:
        raise ValueError("weights must have positive sum")
    normalized = tuple(w / total for w in weights)
    verification = evidence.evidence_uncertainty if evidence is not None else 0.5
    generation = max(signals.generation_disagreement, signals.prior_failure_risk)
    specification = max(
        signals.specification_ambiguity,
        signals.public_test_failure_rate,
        signals.static_warning_rate,
    )
    overall = sum(
        weight * value
        for weight, value in zip(normalized, (generation, specification, verification))
    )
    return UncertaintyEstimate(generation, specification, verification, overall)


@dataclass(frozen=True)
class VerificationDecision:
    """Decision and audit reason produced by the release policy."""

    action: DecisionAction
    reason: str
    risk_score: float
    uncalibrated_score: float
    threshold: float
    evidence_record_complete: bool

    @property
    def accepted(self) -> bool:
        return self.action is DecisionAction.ACCEPT


def decide_release(
    evidence: VerificationEvidence,
    estimate: UncertaintyEstimate,
    calibrated_risk: float | None = None,
    threshold: float = 0.20,
    remaining_budget: float = 0.0,
    repair_cost: float = 1.0,
) -> VerificationDecision:
    """Apply a fail-closed accept, repair, or abstain policy.

    Acceptance requires a complete proof receipt, a separately replayed
    certificate receipt, and a calibrated end-to-end risk estimate. The
    ``estimate`` argument preserves the component signals for audit context but
    is never itself treated as a probability. This function does not authenticate
    receipt provenance or execute repair, testing, or verification.
    """
    if not isinstance(evidence, VerificationEvidence):
        raise TypeError("evidence must be VerificationEvidence")
    if not isinstance(estimate, UncertaintyEstimate):
        raise TypeError("estimate must be UncertaintyEstimate")
    threshold = _unit_interval(threshold, "threshold")
    remaining_budget = _nonnegative(remaining_budget, "remaining_budget")
    repair_cost = _nonnegative(repair_cost, "repair_cost")
    can_repair = remaining_budget >= repair_cost
    risk = 1.0 if calibrated_risk is None else _unit_interval(calibrated_risk, "calibrated_risk")

    if evidence.status is VerifierStatus.PROVED and not evidence.record_structurally_complete:
        return VerificationDecision(
            DecisionAction.REPAIR if can_repair else DecisionAction.ABSTAIN,
            "proof receipt lacks complete bounds, checked assumptions, certificate, or independent replay receipt",
            risk,
            estimate.overall,
            threshold,
            False,
        )
    if evidence.status is VerifierStatus.PROVED and calibrated_risk is None:
        return VerificationDecision(
            DecisionAction.REPAIR if can_repair else DecisionAction.ABSTAIN,
            "a separately calibrated end-to-end risk estimate is required for release",
            risk,
            estimate.overall,
            threshold,
            True,
        )
    if evidence.status is VerifierStatus.PROVED and risk <= threshold:
        return VerificationDecision(
            DecisionAction.ACCEPT,
            "complete proof receipt and calibrated risk meet the release threshold",
            risk,
            estimate.overall,
            threshold,
            True,
        )
    if evidence.status is VerifierStatus.COUNTEREXAMPLE:
        reason = (
            "replayed counterexample requires repair before release"
            if evidence.record_structurally_complete
            else "counterexample status lacks a complete replay receipt"
        )
    elif evidence.status in {
        VerifierStatus.UNKNOWN,
        VerifierStatus.TIMEOUT,
        VerifierStatus.NOT_RUN,
    }:
        reason = "verification is incomplete and cannot establish release evidence"
    elif evidence.status is VerifierStatus.PARSE_ERROR:
        reason = "candidate or specification did not parse"
    else:
        reason = "calibrated end-to-end risk exceeds the release threshold"
    return VerificationDecision(
        DecisionAction.REPAIR if can_repair else DecisionAction.ABSTAIN,
        reason,
        risk,
        estimate.overall,
        threshold,
        evidence.record_structurally_complete,
    )


def disagreement_rate(predictions: Iterable[str]) -> float:
    """Return one minus the modal vote share for independent proposals."""
    values = list(predictions)
    if not values:
        raise ValueError("at least one prediction is required")
    counts: dict[str, int] = {}
    for value in values:
        if not isinstance(value, str) or not value:
            raise ValueError("predictions must be nonempty strings")
        counts[value] = counts.get(value, 0) + 1
    return 1.0 - max(counts.values()) / len(values)
