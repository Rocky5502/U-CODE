"""Offline, group-aware evaluation for selective formal-verification policies.

The evaluator consumes policy-visible predictions separately from evaluator-only
correctness labels. It fits a monotone risk map on the training split, chooses a
release threshold on the disjoint calibration split, then reports untouched test
metrics. It does not authenticate input receipts or execute generated code.
"""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite, log, sqrt
import random
from typing import Any, Mapping, Sequence

from .calibration_planning import binomial_tail, exact_upper_bound, minimum_groups as required_groups


_ALLOWED_SPLITS = {"train", "calibration", "test"}
_DEFAULT_THRESHOLD_GRID = tuple(index / 20 for index in range(21))
_REGISTERED_RISK_CONTROLLED_ARMS = frozenset(
    {
        "ucode_calibrated_selective_verification",
        "ucode_without_specification_signal",
    }
)
_REGISTERED_DIAGNOSTIC_ONLY_ARMS = frozenset(
    {
        "single_model_unverified",
        "self_consistency",
        "cross_provider_vote",
        "uncertainty_selective_without_formal_evidence",
    }
)


def _nonempty(value: str, field: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a nonempty string")


def _probability(value: float, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(float(value)):
        raise ValueError(f"{field} must be finite")
    value = float(value)
    if not 0.0 <= value <= 1.0:
        raise ValueError(f"{field} must be in [0,1]")
    return value


def _nonnegative_number(value: Any, field: str) -> float:
    if type(value) not in (int, float) or not isfinite(float(value)) or value < 0:
        raise ValueError(f"{field} must be finite and nonnegative")
    return float(value)


@dataclass(frozen=True)
class PredictionRecord:
    """One policy's pre-label prediction and verifier-release gate."""

    assignment_id: str
    pair_id: str
    group_id: str
    task_id: str
    split: str
    policy_id: str
    provider_id: str
    model_id: str
    model_revision: str
    benchmark_id: str
    raw_risk: float
    terminal_status: str
    cost: Mapping[str, float | int]
    proof_obligations_complete: bool = False
    assumptions_verified: bool = False
    certificate_sha256: str | None = None
    certificate_replay_passed: bool | None = None
    verifier_id: str | None = None
    certificate_replay_verifier: str | None = None
    certificate_replay_receipt_sha256: str | None = None
    provider_request_id: str | None = None
    prompt_sha256: str | None = None
    candidate_sha256: str | None = None
    specification_sha256: str | None = None
    verification_receipt_sha256: str | None = None
    uncertainty_generation: float | None = None
    uncertainty_specification: float | None = None
    uncertainty_verification: float | None = None

    def __post_init__(self) -> None:
        for field in (
            "assignment_id",
            "pair_id",
            "group_id",
            "task_id",
            "policy_id",
            "provider_id",
            "model_id",
            "model_revision",
            "benchmark_id",
            "terminal_status",
        ):
            _nonempty(getattr(self, field), field)
        if self.split not in _ALLOWED_SPLITS:
            raise ValueError(f"split must be one of {sorted(_ALLOWED_SPLITS)}")
        from .provider_registry import REGISTERED_PROVIDER_IDS

        if self.provider_id not in REGISTERED_PROVIDER_IDS | {
            "local_control"
        }:
            raise ValueError("provider_id is not registered")
        _probability(self.raw_risk, "raw_risk")
        if self.terminal_status not in {
            "proved",
            "counterexample",
            "unknown",
            "timeout",
            "parse_error",
            "not_run",
            "provider_error",
        }:
            raise ValueError("terminal_status is not a recognized verifier or provider outcome")
        for field in ("proof_obligations_complete", "assumptions_verified"):
            if not isinstance(getattr(self, field), bool):
                raise ValueError(f"{field} must be bool")
        if self.certificate_replay_passed is not None and not isinstance(
            self.certificate_replay_passed, bool
        ):
            raise ValueError("certificate_replay_passed must be bool or None")
        for field in ("verifier_id", "certificate_replay_verifier", "provider_request_id"):
            value = getattr(self, field)
            if value is not None:
                _nonempty(value, field)
        for field in (
            "certificate_sha256",
            "certificate_replay_receipt_sha256",
            "prompt_sha256",
            "candidate_sha256",
            "specification_sha256",
            "verification_receipt_sha256",
        ):
            value = getattr(self, field)
            if value is not None and (
                not isinstance(value, str)
                or len(value) != 64
                or any(c not in "0123456789abcdef" for c in value)
            ):
                raise ValueError(f"{field} must be a lowercase SHA-256 digest or None")
        for field in (
            "uncertainty_generation",
            "uncertainty_specification",
            "uncertainty_verification",
        ):
            value = getattr(self, field)
            if value is not None:
                _probability(value, field)
        if not isinstance(self.cost, Mapping):
            raise ValueError("cost must be an object of nonnegative numeric values")
        for name, value in self.cost.items():
            _nonempty(name, "cost key")
            _nonnegative_number(value, f"cost.{name}")

    @property
    def release_eligible(self) -> bool:
        """Structural proof gate derived from evidence fields in this record.

        Digest and verifier names are not authenticated here. A trusted verifier
        adapter must construct this record from independently checked receipts.
        """
        return bool(
            self.terminal_status == "proved"
            and self.proof_obligations_complete
            and self.assumptions_verified
            and self.candidate_sha256
            and self.specification_sha256
            and self.verification_receipt_sha256
            and self.certificate_sha256
            and self.certificate_replay_passed is True
            and self.verifier_id
            and self.certificate_replay_verifier
            and self.certificate_replay_verifier.casefold().strip()
            != self.verifier_id.casefold().strip()
            and self.certificate_replay_receipt_sha256
        )


@dataclass(frozen=True)
class OutcomeRecord:
    """Evaluator-only end-to-end correctness label for one assigned run.

    A failed generation with no artifact is a failure. A missing or disputed
    oracle judgement is unknown. A verifier timeout alone cannot label code.
    """

    assignment_id: str
    pair_id: str
    group_id: str
    task_id: str
    split: str
    is_correct: bool | None
    oracle_source: str = "unverified"
    oracle_independently_audited: bool = False
    oracle_receipt_sha256: str | None = None
    adjudication_status: str = "adjudicated"

    def __post_init__(self) -> None:
        for field in ("assignment_id", "pair_id", "group_id", "task_id", "oracle_source"):
            _nonempty(getattr(self, field), field)
        if self.split not in _ALLOWED_SPLITS:
            raise ValueError(f"split must be one of {sorted(_ALLOWED_SPLITS)}")
        if self.adjudication_status not in {
            "adjudicated",
            "execution_failure",
            "missing_oracle",
            "disputed",
        }:
            raise ValueError("adjudication_status is not recognized")
        if self.adjudication_status == "execution_failure" and self.is_correct is not False:
            raise ValueError("execution_failure requires is_correct=False")
        if self.adjudication_status in {"adjudicated", "execution_failure"}:
            if not isinstance(self.is_correct, bool):
                raise ValueError("is_correct must be bool for a complete outcome")
        elif self.is_correct is not None:
            raise ValueError("missing or disputed outcomes must have is_correct=None")
        if not isinstance(self.oracle_independently_audited, bool):
            raise ValueError("oracle_independently_audited must be bool")
        if self.oracle_receipt_sha256 is not None and (
            not isinstance(self.oracle_receipt_sha256, str)
            or len(self.oracle_receipt_sha256) != 64
            or any(c not in "0123456789abcdef" for c in self.oracle_receipt_sha256)
        ):
            raise ValueError("oracle_receipt_sha256 must be a lowercase SHA-256 digest or None")


@dataclass(frozen=True)
class IsotonicRiskMap:
    """Piecewise-constant, nondecreasing map from raw score to error rate."""

    upper_scores: tuple[float, ...]
    failure_rates: tuple[float, ...]
    supports: tuple[int, ...]

    def __post_init__(self) -> None:
        if not self.upper_scores or not (
            len(self.upper_scores) == len(self.failure_rates) == len(self.supports)
        ):
            raise ValueError("risk-map blocks must have matching nonempty arrays")
        previous_score = -1.0
        previous_rate = -1.0
        for upper, rate, support in zip(self.upper_scores, self.failure_rates, self.supports):
            _probability(upper, "upper_score")
            _probability(rate, "failure_rate")
            if upper < previous_score or rate < previous_rate:
                raise ValueError("isotonic risk-map blocks must be monotone")
            if type(support) is not int or support < 1:
                raise ValueError("block support must be a positive integer")
            previous_score, previous_rate = upper, rate

    def predict(self, raw_score: float) -> float:
        score = _probability(raw_score, "raw_score")
        for upper, rate in zip(self.upper_scores, self.failure_rates):
            if score <= upper:
                return rate
        return self.failure_rates[-1]

    def to_json(self) -> dict[str, list[Any]]:
        return {
            "upper_scores": list(self.upper_scores),
            "failure_rates": list(self.failure_rates),
            "supports": list(self.supports),
        }


def fit_isotonic_risk(observations: Sequence[tuple[float, bool]]) -> IsotonicRiskMap:
    """Fit pool-adjacent-violators regression to ``(risk, is_correct)`` rows.

    Correctness labels are mapped to failure indicators. The fit must use only
    the training split. Exact-score ties are pooled before PAVA.
    """
    if not observations:
        raise ValueError("at least one training observation is required")
    grouped: dict[float, list[int]] = {}
    for score, is_correct in observations:
        score = _probability(score, "raw_risk")
        if not isinstance(is_correct, bool):
            raise ValueError("is_correct must be bool")
        counts = grouped.setdefault(score, [0, 0])
        counts[0] += 1
        counts[1] += int(not is_correct)

    # Each block is [upper score, count, failure count].
    blocks: list[list[float | int]] = []
    for score in sorted(grouped):
        count, failures = grouped[score]
        blocks.append([score, count, failures])
        while len(blocks) >= 2:
            left, right = blocks[-2], blocks[-1]
            left_rate = int(left[2]) / int(left[1])
            right_rate = int(right[2]) / int(right[1])
            if left_rate <= right_rate:
                break
            blocks[-2:] = [
                [
                    right[0],
                    int(left[1]) + int(right[1]),
                    int(left[2]) + int(right[2]),
                ]
            ]

    return IsotonicRiskMap(
        upper_scores=tuple(float(block[0]) for block in blocks),
        failure_rates=tuple(int(block[2]) / int(block[1]) for block in blocks),
        supports=tuple(int(block[1]) for block in blocks),
    )


@dataclass(frozen=True)
class ThresholdSelection:
    threshold: float | None
    target_group_risk: float
    confidence: float
    upper_bound: float | None
    accepted_assignments: int
    accepted_groups: int
    bad_groups: int
    candidate_thresholds: int
    method: str = "exact_binomial_bonferroni"


def _group_counts(
    scores: Sequence[float],
    release_eligible: Sequence[bool],
    is_correct: Sequence[bool],
    group_ids: Sequence[str],
    threshold: float,
) -> tuple[int, int, int]:
    accepted_indices = [
        i
        for i, (score, eligible) in enumerate(zip(scores, release_eligible))
        if eligible and score <= threshold
    ]
    group_has_accept: dict[str, bool] = {}
    group_has_error: dict[str, bool] = {}
    for index in accepted_indices:
        group = group_ids[index]
        group_has_accept[group] = True
        group_has_error[group] = group_has_error.get(group, False) or not is_correct[index]
    return (
        len(accepted_indices),
        len(group_has_accept),
        sum(group_has_error.values()),
    )


def _require_complete_labels(rows: Sequence[OutcomeRecord], split: str) -> None:
    incomplete = [row.assignment_id for row in rows if row.is_correct is None]
    if incomplete:
        raise ValueError(f"{split} labels must be complete for calibration: {incomplete[:3]}")


def _hoeffding_upper(errors: int, groups: int, delta: float) -> float:
    if groups == 0:
        return 1.0
    empirical = errors / groups
    return min(1.0, empirical + sqrt(log(1.0 / delta) / (2.0 * groups)))


def select_risk_threshold(
    calibrated_scores: Sequence[float],
    release_eligible: Sequence[bool],
    is_correct: Sequence[bool],
    group_ids: Sequence[str],
    *,
    target_group_risk: float,
    confidence: float = 0.95,
    threshold_grid: Sequence[float] = _DEFAULT_THRESHOLD_GRID,
    method: str = "exact_binomial_bonferroni",
) -> ThresholdSelection:
    """Select the highest-coverage threshold satisfying a group-risk bound.

    A group is counted as erroneous if any accepted assignment in that group is
    incorrect. Candidate thresholds depend only on calibrated scores, which
    must have been fit on a separate training split. Bonferroni correction makes
    the calibration-set bounds simultaneous over threshold candidates.

    The bound concerns the probability of any wrong accepted assignment in an
    accepted group under independent, exchangeable groups. It is not a per-task
    guarantee and does not cover distribution shift.
    """
    target_group_risk = _probability(target_group_risk, "target_group_risk")
    confidence = _probability(confidence, "confidence")
    if confidence <= 0.0 or confidence >= 1.0:
        raise ValueError("confidence must be strictly between 0 and 1")
    if method not in {"exact_binomial_bonferroni", "bonferroni_hoeffding_group_any_error"}:
        raise ValueError("unknown risk-bound method")
    lengths = {len(calibrated_scores), len(release_eligible), len(is_correct), len(group_ids)}
    if len(lengths) != 1:
        raise ValueError("threshold-selection arrays must have the same length")
    if not calibrated_scores:
        raise ValueError("threshold-selection data must be nonempty")
    scores = [_probability(value, "calibrated_score") for value in calibrated_scores]
    if any(not isinstance(value, bool) for value in release_eligible):
        raise ValueError("release_eligible values must be bool")
    if any(not isinstance(value, bool) for value in is_correct):
        raise ValueError("is_correct values must be bool")
    for value in group_ids:
        _nonempty(value, "group_id")

    thresholds = [_probability(value, "threshold_grid value") for value in threshold_grid]
    if not thresholds or len(thresholds) != len(set(thresholds)):
        raise ValueError("threshold_grid must contain unique values in [0,1]")
    if any(thresholds[index] >= thresholds[index + 1] for index in range(len(thresholds) - 1)):
        raise ValueError("threshold_grid must be strictly increasing")
    if not any(release_eligible):
        return ThresholdSelection(
            None, target_group_risk, confidence, None, 0, 0, 0, len(thresholds), method
        )

    # Fixed in advance, so the union bound remains valid after threshold choice.
    delta_per_threshold = (1.0 - confidence) / len(thresholds)
    feasible: list[tuple[int, float, int, int, float]] = []
    for threshold in thresholds:
        assignments, groups, errors = _group_counts(
            scores, release_eligible, is_correct, group_ids, threshold
        )
        if method == "exact_binomial_bonferroni":
            if groups == 0 or target_group_risk == 0.0:
                upper = 1.0
                feasible_threshold = False
            else:
                upper = exact_upper_bound(groups, errors, delta_per_threshold)
                feasible_threshold = target_group_risk == 1.0 or binomial_tail(
                    groups, errors, target_group_risk
                ) <= delta_per_threshold
        else:
            upper = _hoeffding_upper(errors, groups, delta_per_threshold)
            feasible_threshold = upper <= target_group_risk
        if assignments and feasible_threshold:
            feasible.append((assignments, threshold, groups, errors, upper))

    if not feasible:
        return ThresholdSelection(
            None, target_group_risk, confidence, None, 0, 0, 0, len(thresholds), method
        )
    assignments, threshold, groups, errors, upper = max(
        feasible, key=lambda item: (item[0], -item[1])
    )
    return ThresholdSelection(
        threshold,
        target_group_risk,
        confidence,
        upper,
        assignments,
        groups,
        errors,
        len(thresholds),
        method,
    )


def validate_evaluation_records(
    predictions: Sequence[PredictionRecord], outcomes: Sequence[OutcomeRecord]
) -> None:
    """Validate one-to-one outcome joins and lineage-group split isolation."""
    if not predictions or not outcomes:
        raise ValueError("predictions and outcomes must both be nonempty")
    prediction_by_id: dict[str, PredictionRecord] = {}
    pair_policy: set[tuple[str, str]] = set()
    pair_metadata: dict[str, tuple[str, ...]] = {}
    for prediction in predictions:
        if not isinstance(prediction, PredictionRecord):
            raise TypeError("predictions must contain PredictionRecord instances")
        if prediction.assignment_id in prediction_by_id:
            raise ValueError(f"duplicate prediction assignment_id: {prediction.assignment_id}")
        prediction_by_id[prediction.assignment_id] = prediction
        pair_policy_key = (prediction.pair_id, prediction.policy_id)
        if pair_policy_key in pair_policy:
            raise ValueError(f"duplicate pair_id/policy_id row: {pair_policy_key}")
        pair_policy.add(pair_policy_key)
        metadata = (
            prediction.group_id,
            prediction.split,
            prediction.provider_id,
            prediction.model_id,
            prediction.model_revision,
            prediction.task_id,
            prediction.benchmark_id,
        )
        if prediction.pair_id in pair_metadata and pair_metadata[prediction.pair_id] != metadata:
            raise ValueError(
                f"pair_id has inconsistent group, split, or provider: {prediction.pair_id}"
            )
        pair_metadata[prediction.pair_id] = metadata

    outcome_by_id: dict[str, OutcomeRecord] = {}
    group_splits: dict[str, str] = {}
    task_splits: dict[str, str] = {}
    task_groups: dict[str, str] = {}
    for outcome in outcomes:
        if not isinstance(outcome, OutcomeRecord):
            raise TypeError("outcomes must contain OutcomeRecord instances")
        if outcome.assignment_id in outcome_by_id:
            raise ValueError(f"duplicate outcome assignment_id: {outcome.assignment_id}")
        outcome_by_id[outcome.assignment_id] = outcome
        previous_split = group_splits.setdefault(outcome.group_id, outcome.split)
        if previous_split != outcome.split:
            raise ValueError(f"group_id appears in multiple splits: {outcome.group_id}")
        previous_task_split = task_splits.setdefault(outcome.task_id, outcome.split)
        if previous_task_split != outcome.split:
            raise ValueError(f"task_id appears in multiple splits: {outcome.task_id}")
        previous_group = task_groups.setdefault(outcome.task_id, outcome.group_id)
        if previous_group != outcome.group_id:
            raise ValueError(f"task_id maps to multiple group_ids: {outcome.task_id}")
        prediction = prediction_by_id.get(outcome.assignment_id)
        if prediction is None:
            continue
        if (prediction.pair_id, prediction.group_id, prediction.task_id, prediction.split) != (
            outcome.pair_id,
            outcome.group_id,
            outcome.task_id,
            outcome.split,
        ):
            raise ValueError(f"prediction/outcome metadata mismatch: {outcome.assignment_id}")
    if set(prediction_by_id) != set(outcome_by_id):
        raise ValueError("prediction and outcome assignment ids differ")

    # Every policy must have a record for every paired assignment in each split.
    policies_by_pair: dict[str, set[str]] = {}
    for pair_id, policy_id in pair_policy:
        policies_by_pair.setdefault(pair_id, set()).add(policy_id)
    expected_policies = set().union(*policies_by_pair.values())
    for pair_id, present in policies_by_pair.items():
        if present != expected_policies:
            raise ValueError(f"paired policy set is incomplete for pair_id: {pair_id}")


def _calibration_metrics(
    probabilities: Sequence[float], correctness: Sequence[bool], bins: int
) -> dict[str, Any]:
    if not probabilities:
        return {"brier_score": None, "log_loss": None, "ece": None, "ece_bins": []}
    eps = 1e-12
    errors = [not value for value in correctness]
    brier = sum((p - int(y)) ** 2 for p, y in zip(probabilities, errors)) / len(errors)
    log_loss = -sum(
        int(y) * log(max(eps, p)) + (1 - int(y)) * log(max(eps, 1.0 - p))
        for p, y in zip(probabilities, errors)
    ) / len(errors)
    counts = [0] * bins
    confidence_sums = [0.0] * bins
    error_sums = [0] * bins
    for probability, error in zip(probabilities, errors):
        index = min(bins - 1, int(probability * bins))
        counts[index] += 1
        confidence_sums[index] += probability
        error_sums[index] += int(error)
    ece = 0.0
    details = []
    for index, count in enumerate(counts):
        if count:
            mean_probability = confidence_sums[index] / count
            mean_error = error_sums[index] / count
            ece += count / len(errors) * abs(mean_probability - mean_error)
        else:
            mean_probability = None
            mean_error = None
        details.append(
            {
                "lower": index / bins,
                "upper": (index + 1) / bins,
                "count": count,
                "mean_predicted_risk": mean_probability,
                "observed_error_rate": mean_error,
            }
        )
    return {"brier_score": brier, "log_loss": log_loss, "ece": ece, "ece_bins": details}


def _risk_coverage_curve(
    scored: Sequence[tuple[PredictionRecord, OutcomeRecord, float]],
) -> tuple[list[dict[str, float | int]], float | None]:
    eligible = [row for row in scored if row[0].release_eligible]
    if not eligible or any(row[1].is_correct is None for row in eligible):
        return [], None
    total = len(scored)
    thresholds = sorted({row[2] for row in eligible})
    curve: list[dict[str, float | int]] = []
    previous_coverage = 0.0
    aurc = 0.0
    for threshold in thresholds:
        accepted = [row for row in eligible if row[2] <= threshold]
        if not accepted:
            continue
        errors = sum(not row[1].is_correct for row in accepted)
        coverage = len(accepted) / total
        risk = errors / len(accepted)
        aurc += (coverage - previous_coverage) * risk
        previous_coverage = coverage
        curve.append(
            {
                "threshold": threshold,
                "coverage": coverage,
                "selective_risk": risk,
                "accepted": len(accepted),
            }
        )
    return curve, aurc


def _group_bound(
    accepted: Sequence[tuple[PredictionRecord, OutcomeRecord]], confidence: float
) -> dict[str, Any]:
    accepted_by_group: dict[str, list[OutcomeRecord]] = {}
    for prediction, outcome in accepted:
        accepted_by_group.setdefault(prediction.group_id, []).append(outcome)
    groups = len(accepted_by_group)
    bad = sum(any(o.is_correct is False for o in group) for group in accepted_by_group.values())
    unresolved = sum(
        any(o.is_correct is None for o in group) and not any(o.is_correct is False for o in group)
        for group in accepted_by_group.values()
    )
    return {
        "accepted_groups": groups,
        "groups_with_any_wrong_release": bad,
        "unresolved_groups": unresolved,
        "observed_group_error_rate": bad / groups if groups and not unresolved else None,
        "group_error_range": [bad / groups, (bad + unresolved) / groups] if groups else None,
        "one_sided_exact_upper": exact_upper_bound(groups, bad, 1 - confidence)
        if groups and not unresolved else None,
        "confidence": confidence,
    }


def _test_metrics(
    rows: Sequence[tuple[PredictionRecord, OutcomeRecord, float]],
    threshold: float | None,
    bins: int,
    confidence: float,
) -> dict[str, Any]:
    labeled_rows = [row for row in rows if row[1].is_correct is not None]
    probabilities = [row[2] for row in labeled_rows]
    correctness = [bool(row[1].is_correct) for row in labeled_rows]
    calibration = _calibration_metrics(probabilities, correctness, bins)
    accepted_all = [
        (prediction, outcome)
        for prediction, outcome, score in rows
        if threshold is not None and prediction.release_eligible and score <= threshold
    ]
    accepted_pairs = [(prediction, outcome) for prediction, outcome in accepted_all if outcome.is_correct is not None]
    accepted = len(accepted_all)
    errors = sum(not outcome.is_correct for _, outcome in accepted_pairs)
    all_cost_keys = sorted({key for prediction, _, _ in rows for key in prediction.cost})
    totals = {
        key: sum(float(prediction.cost[key]) for prediction, _, _ in rows)
        if all(key in prediction.cost for prediction, _, _ in rows)
        else None
        for key in all_cost_keys
    }
    means = (
        {key: value / len(rows) if value is not None else None for key, value in totals.items()}
        if rows
        else {}
    )
    accepted_cost = {
        key: sum(float(prediction.cost[key]) for prediction, _ in accepted_pairs)
        if all(key in prediction.cost for prediction, _ in accepted_pairs)
        else None
        for key in all_cost_keys
    }
    correct_accepted = sum(bool(outcome.is_correct) for _, outcome in accepted_pairs)
    unknown_accepted = len(accepted_all) - len(accepted_pairs)
    correct_not_released = sum(row[1].is_correct is True for row in rows) - correct_accepted
    unknown_not_released = sum(row[1].is_correct is None for row in rows) - unknown_accepted
    cost_per_correct_accepted = {
        key: (value / correct_accepted if correct_accepted and not unknown_accepted and value is not None else None)
        for key, value in totals.items()
    }
    curve, aurc = _risk_coverage_curve(rows)
    return {
        "assignments": len(rows),
        "release_eligible": sum(prediction.release_eligible for prediction, _, _ in rows),
        "accepted": accepted,
        "coverage": accepted / len(rows) if rows else 0.0,
        "wrong_releases": errors,
        "correct_accepted": correct_accepted,
        "evaluated_accepted": len(accepted_pairs),
        "unlabeled_accepted": unknown_accepted,
        "decision_matrix": {
            "released": {"correct": correct_accepted, "incorrect": errors},
            "not_released": {
                "correct": correct_not_released,
                "incorrect": len(rows) - accepted - correct_not_released - unknown_not_released,
            },
            "unknown": {"released": unknown_accepted, "not_released": unknown_not_released},
        },
        "selective_risk": errors / accepted if accepted and not unknown_accepted else None,
        "selective_risk_range": [errors / accepted, (errors + unknown_accepted) / accepted]
        if accepted else None,
        "adjudication_status_counts": _counts(o.adjudication_status for _, o, _ in rows),
        "labeled_assignments": len(labeled_rows),
        "calibration": calibration,
        "calibration_among_eligible_proofs": _calibration_metrics(
            [score for p, _, score in labeled_rows if p.release_eligible],
            [o.is_correct for p, o, _ in labeled_rows if p.release_eligible],
            bins,
        ),
        "group_risk_bound": _group_bound(accepted_all, confidence),
        "risk_coverage_curve": curve,
        "aurc": aurc,
        "cost": {
            "total": totals,
            "mean_per_assignment": means,
            "accepted_assignments": accepted_cost,
            "total_cost_per_correct_accepted_task": cost_per_correct_accepted,
        },
        "terminal_status_counts": _counts(prediction.terminal_status for prediction, _, _ in rows),
    }


def _counts(values: Sequence[str] | Any) -> dict[str, int]:
    counts: dict[str, int] = {}
    for value in values:
        counts[value] = counts.get(value, 0) + 1
    return dict(sorted(counts.items()))


def evaluate_selective_policies(
    predictions: Sequence[PredictionRecord],
    outcomes: Sequence[OutcomeRecord],
    *,
    target_group_risk: float,
    confidence: float = 0.95,
    ece_bins: int = 10,
    threshold_grid: Sequence[float] = _DEFAULT_THRESHOLD_GRID,
    primary_comparator: str | None = None,
    bootstrap_replicates: int = 10000,
    bootstrap_seed: int = 2027,
    registered_policy_count: int | None = None,
    minimum_correct_retention: float = 0.90,
) -> dict[str, Any]:
    """Fit, select, and evaluate each policy without test-label leakage."""
    target_group_risk = _probability(target_group_risk, "target_group_risk")
    confidence = _probability(confidence, "confidence")
    if confidence <= 0 or confidence >= 1:
        raise ValueError("confidence must be strictly between 0 and 1")
    if type(ece_bins) is not int or ece_bins < 1:
        raise ValueError("ece_bins must be a positive integer")
    if type(bootstrap_replicates) is not int or bootstrap_replicates < 100:
        raise ValueError("bootstrap_replicates must be an integer of at least 100")
    if type(bootstrap_seed) is not int:
        raise ValueError("bootstrap_seed must be an integer")
    minimum_correct_retention = _probability(
        minimum_correct_retention, "minimum_correct_retention"
    )
    validate_evaluation_records(predictions, outcomes)
    outcome_by_id = {row.assignment_id: row for row in outcomes}
    policy_ids = sorted({row.policy_id for row in predictions})
    result_policies: dict[str, Any] = {}
    test_decisions: dict[str, dict[str, tuple[PredictionRecord, OutcomeRecord, bool]]] = {}
    # The configured confidence is family-wise across the registered policy
    # arms. Each policy's calibration bound receives an equal Bonferroni share.
    if registered_policy_count is None:
        registered_policy_count = len(policy_ids)
    if type(registered_policy_count) is not int or registered_policy_count < len(policy_ids):
        raise ValueError("registered_policy_count must cover all supplied policies")
    if not threshold_grid:
        raise ValueError("threshold_grid must be nonempty")
    # Registered protocol arms use the explicit risk-control scope. Keep the
    # generic evaluator behavior for callers using only local/custom policy
    # names, including comparisons with verify_all. A registered selective or
    # diagnostic arm limits risk control to the registered selective arms.
    registered_policy_ids = set(policy_ids) & (
        _REGISTERED_RISK_CONTROLLED_ARMS | _REGISTERED_DIAGNOSTIC_ONLY_ARMS
    )
    if registered_policy_ids:
        risk_control_policy_ids = set(policy_ids) & _REGISTERED_RISK_CONTROLLED_ARMS
    else:
        risk_control_policy_ids = set(policy_ids) - {"verify_all"}
    policy_confidence = 1.0 - (1.0 - confidence) / registered_policy_count
    minimum_groups = None
    if target_group_risk == 1:
        minimum_groups = 1
    elif target_group_risk > 0:
        minimum_groups = required_groups(
            0, target_group_risk, (1 - confidence) / (registered_policy_count * len(threshold_grid))
        )

    for policy_id in policy_ids:
        policy_rows = [row for row in predictions if row.policy_id == policy_id]
        training = [row for row in policy_rows if row.split == "train"]
        calibration = [row for row in policy_rows if row.split == "calibration"]
        test = [row for row in policy_rows if row.split == "test"]
        if not training or not calibration or not test:
            raise ValueError(f"policy {policy_id} requires train, calibration, and test rows")
        _require_complete_labels(
            [outcome_by_id[row.assignment_id] for row in training], "train"
        )
        _require_complete_labels(
            [outcome_by_id[row.assignment_id] for row in calibration], "calibration"
        )
        calibrator = fit_isotonic_risk(
            [(row.raw_risk, outcome_by_id[row.assignment_id].is_correct) for row in training]
        )
        calibrated = {row.assignment_id: calibrator.predict(row.raw_risk) for row in policy_rows}
        # Verify-all releases every replayed proof. It is an unconstrained
        # comparator and must not inherit U-CODE's selective threshold.
        if policy_id == "verify_all":
            eligible = [r for r in calibration if r.release_eligible]
            groups = {r.group_id for r in eligible}
            errors = {r.group_id for r in eligible if not outcome_by_id[r.assignment_id].is_correct}
            threshold_result = ThresholdSelection(
                1.0,
                target_group_risk,
                policy_confidence,
                None,
                len(eligible),
                len(groups),
                len(errors),
                0,
                "fixed_all_replayed_proofs_no_risk_claim",
            )
        elif policy_id in risk_control_policy_ids:
            threshold_result = select_risk_threshold(
                [calibrated[row.assignment_id] for row in calibration],
                [row.release_eligible for row in calibration],
                [outcome_by_id[row.assignment_id].is_correct for row in calibration],
                [row.group_id for row in calibration],
                target_group_risk=target_group_risk,
                confidence=policy_confidence,
                threshold_grid=threshold_grid,
            )
        else:
            threshold_result = ThresholdSelection(
                None,
                target_group_risk,
                policy_confidence,
                None,
                0,
                0,
                0,
                0,
                "diagnostic_only_no_risk_claim",
            )
        test_scored = [
            (row, outcome_by_id[row.assignment_id], calibrated[row.assignment_id]) for row in test
        ]
        test_metrics = _test_metrics(
            test_scored, threshold_result.threshold, ece_bins, policy_confidence
        )
        test_decisions[policy_id] = {
            row[0].pair_id: (
                row[0],
                row[1],
                bool(
                    threshold_result.threshold is not None
                    and row[0].release_eligible
                    and row[2] <= threshold_result.threshold
                ),
            )
            for row in test_scored
        }
        test_metrics["by_provider"] = _stratified_metrics(
            test_scored, threshold_result.threshold, ece_bins, confidence, "provider_id"
        )
        test_metrics["by_benchmark"] = _stratified_metrics(
            test_scored, threshold_result.threshold, ece_bins, confidence, "benchmark_id"
        )
        test_metrics["by_terminal_status"] = _stratified_metrics(
            test_scored, threshold_result.threshold, ece_bins, confidence, "terminal_status"
        )
        result_policies[policy_id] = {
            "calibrator": calibrator.to_json(),
            "threshold_selection": {
                "threshold": threshold_result.threshold,
                "risk_control_applied": policy_id in risk_control_policy_ids,
                "target_group_risk": threshold_result.target_group_risk,
                "confidence": threshold_result.confidence,
                "calibration_upper_bound": threshold_result.upper_bound,
                "accepted_assignments": threshold_result.accepted_assignments,
                "accepted_groups": threshold_result.accepted_groups,
                "groups_with_any_wrong_release": threshold_result.bad_groups,
                "candidate_thresholds": threshold_result.candidate_thresholds,
                "method": threshold_result.method,
                "no_release_threshold_meets_target": threshold_result.threshold is None,
            },
            "policy_adjusted_confidence": policy_confidence,
            "train_assignments": len(training),
            "calibration_assignments": len(calibration),
            "test": test_metrics,
        }

    paired_contrasts = {}
    if primary_comparator is not None:
        if primary_comparator not in test_decisions:
            raise ValueError(f"primary comparator is not present: {primary_comparator}")
        paired_contrasts = _paired_success_contrasts(
            test_decisions,
            primary_comparator,
            bootstrap_replicates=bootstrap_replicates,
            bootstrap_seed=bootstrap_seed,
        )

    primary_comparisons = {}
    if primary_comparator is not None:
        baseline = test_decisions[primary_comparator]
        for policy_id, rows in sorted(test_decisions.items()):
            if policy_id == primary_comparator:
                continue
            primary_comparisons[policy_id] = _retention_contrast(
                rows, baseline, primary_comparator, minimum_correct_retention,
                bootstrap_replicates, bootstrap_seed,
            )

    return {
        "schema_version": "1.0",
        "status": "computed_from_supplied_records",
        "interpretation": "offline evaluation only; input provenance and verifier soundness are not authenticated here",
        "oracle_audit_claims": {
            "rows_claiming_independent_audit": sum(
                row.oracle_independently_audited for row in outcomes
            ),
            "rows_with_receipt_digest": sum(
                row.oracle_receipt_sha256 is not None for row in outcomes
            ),
            "note": "caller-supplied audit fields are reported, not cryptographically verified by this evaluator",
        },
        "target_group_risk": target_group_risk,
        "confidence": confidence,
        "policy_adjusted_confidence": policy_confidence,
        "threshold_grid": list(threshold_grid),
        "ece_bins": ece_bins,
        "policy_ids": policy_ids,
        "registered_policy_count": registered_policy_count,
        "minimum_zero_error_groups": minimum_groups,
        "risk_bound_method": "exact_binomial_bonferroni",
        "primary_comparator": primary_comparator,
        "minimum_correct_retention": minimum_correct_retention,
        "primary_comparisons": primary_comparisons,
        "paired_contrasts_vs_primary": paired_contrasts,
        "bootstrap": {
            "replicates": bootstrap_replicates,
            "seed": bootstrap_seed,
            "cluster": "group_id",
        },
        "policies": result_policies,
    }


def _paired_success_contrasts(
    test_decisions: Mapping[str, Mapping[str, tuple[PredictionRecord, OutcomeRecord, bool]]],
    comparator: str,
    *,
    bootstrap_replicates: int,
    bootstrap_seed: int,
) -> dict[str, Any]:
    baseline = test_decisions[comparator]
    output: dict[str, Any] = {}
    rng = random.Random(bootstrap_seed)
    for policy_id, rows in sorted(test_decisions.items()):
        if policy_id == comparator:
            continue
        if set(rows) != set(baseline):
            raise ValueError(f"paired test rows differ for {policy_id} and {comparator}")
        if any(accepted and o.is_correct is None for arm in (rows, baseline)
               for _, o, accepted in arm.values()):
            output[policy_id] = {"comparator": comparator, "status": "missing_release_labels",
                                 "mean_difference": None, "cluster_bootstrap_95_percentile_interval": None}
            continue
        group_differences: dict[str, list[float]] = {}
        differences: list[float] = []
        for pair_id in sorted(rows):
            prediction, outcome, accepted = rows[pair_id]
            _, baseline_outcome, baseline_accepted = baseline[pair_id]
            if outcome.group_id != baseline_outcome.group_id:
                raise ValueError(f"paired rows have different groups for pair_id {pair_id}")
            difference = float(accepted and outcome.is_correct) - float(
                baseline_accepted and baseline_outcome.is_correct
            )
            differences.append(difference)
            group_differences.setdefault(prediction.group_id, []).append(difference)
        groups = sorted(group_differences)
        bootstrap_values = []
        for _ in range(bootstrap_replicates):
            sampled_groups = [rng.choice(groups) for _ in groups]
            sampled = [
                difference for group in sampled_groups for difference in group_differences[group]
            ]
            bootstrap_values.append(sum(sampled) / len(sampled))
        bootstrap_values.sort()
        low_index = int(0.025 * (bootstrap_replicates - 1))
        high_index = int(0.975 * (bootstrap_replicates - 1))
        output[policy_id] = {
            "comparator": comparator,
            "endpoint": "accepted_and_correct_per_assigned_pair",
            "paired_assignments": len(differences),
            "independent_groups": len(groups),
            "mean_difference": sum(differences) / len(differences) if differences else None,
            "cluster_bootstrap_95_percentile_interval": [
                bootstrap_values[low_index],
                bootstrap_values[high_index],
            ]
            if bootstrap_values
            else None,
            "bootstrap_replicates": bootstrap_replicates,
            "bootstrap_seed": bootstrap_seed,
        }
    return output


def _stratified_metrics(
    rows: Sequence[tuple[PredictionRecord, OutcomeRecord, float]],
    threshold: float | None,
    bins: int,
    confidence: float,
    field: str,
) -> dict[str, Any]:
    groups: dict[str, list[tuple[PredictionRecord, OutcomeRecord, float]]] = {}
    for row in rows:
        key = getattr(row[0], field)
        groups.setdefault(key, []).append(row)
    output = {}
    for key, subset in sorted(groups.items()):
        metric = _test_metrics(subset, threshold, bins, confidence)
        # Avoid recursively embedding stratification in stratification.
        metric.pop("by_provider", None)
        metric.pop("by_benchmark", None)
        output[key] = metric
    return output


def _retention_contrast(rows, baseline, comparator, minimum, replicates, seed):
    """Pair exact proof decisions. Resample whole lineages, retaining all their assignments."""
    result = {
        "comparator": comparator,
        "endpoint": "wrong_releases_prevented_at_minimum_correct_retention",
        "minimum_correct_retention": minimum,
        "meets_retention": False,
        "correct_release_retention": None,
        "wrong_releases_prevented": None,
        "excess_prevention_per_assignment": None,
    }
    clusters = {}
    for key in sorted(rows):
        p, o, take = rows[key]
        b, y, eligible = baseline[key]
        if (take and not eligible or p.release_eligible != b.release_eligible
                or p.candidate_sha256 != b.candidate_sha256
                or p.specification_sha256 != b.specification_sha256
                or p.verification_receipt_sha256 != b.verification_receipt_sha256
                or o.is_correct != y.is_correct):
            return dict(result, status="unmatched_evidence_or_decisions")
        if eligible and y.is_correct is None:
            return dict(result, status="missing_release_labels")
        counts = clusters.setdefault(p.group_id, [0] * 5)
        counts[0] += 1
        if eligible:
            counts[1 if y.is_correct else 2] += 1
            if take:
                counts[3 if y.is_correct else 4] += 1

    def evaluate(sample):
        n, correct, wrong, retained, released_wrong = map(sum, zip(*sample))
        ratio = retained / correct if correct else None
        # A score-blind policy retaining each proof with probability ratio
        # would release ratio * wrong incorrect candidates in expectation.
        return ((wrong - released_wrong) / n, ratio,
                (ratio * wrong - released_wrong) / n if correct else None)

    table = list(clusters.values())
    n, correct, wrong, retained, released_wrong = map(sum, zip(*table))
    rate, retention, excess = evaluate(table)
    rng = random.Random(seed)
    draws = [evaluate([rng.choice(table) for _ in table]) for _ in range(replicates)]
    intervals = {}
    for name, values in zip(("wrong_prevented_per_assignment", "correct_release_retention",
                             "excess_prevention_per_assignment"), zip(*draws)):
        valid = sorted(x for x in values if x is not None)
        intervals[name] = {
            "undefined_draws": replicates - len(valid),
            "interval": [valid[int(q * (replicates - 1))] for q in (0.025, 0.975)]
            if len(valid) == replicates and len(table) > 1 else None,
        }
    return dict(
        result, status="matched" if correct else "no_correct_comparator_releases",
        correct_releases_comparator=correct, correct_releases_policy=retained,
        wrong_releases_comparator=wrong, wrong_releases_policy=released_wrong,
        correct_releases_forgone=correct - retained, wrong_releases_prevented=wrong - released_wrong,
        wrong_prevented_per_assignment=rate, correct_release_retention=retention,
        excess_prevention_per_assignment=excess, paired_assignments=n,
        lineage_groups=len(table), cluster_bootstrap_95_percentile=intervals,
        meets_retention=retention is not None and retention >= minimum,
    )
