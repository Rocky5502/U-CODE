"""Exact, truth-separated analysis of budget-matched one-query policies.

The functions in this module consume the immutable ``CandidatePanel`` and
``QueryChoice`` records from :mod:`ucode.query_baselines`. They calculate
distinct-behavior disagreement with integer counts and ``Fraction`` values.
Choices can be audited without truth, then scored against truth that is
supplied separately. A lambda frontier stores all its choices before any
truth-based evaluation.

Detection-rate denominators are wrong response instances and distinct wrong
behavior types within this panel. Repeated behavior instances contribute
repeatedly to response metrics and once to behavior metrics. These finite-panel
quantities do not estimate correctness beyond the supplied inputs and truth.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from math import lcm
from random import Random
from typing import Hashable, Mapping

from .query_baselines import CandidatePanel, QueryChoice


DEFAULT_LAMBDAS = (
    Fraction(0),
    Fraction(1, 4),
    Fraction(1, 2),
    Fraction(3, 4),
    Fraction(1),
)


@dataclass(frozen=True)
class WrongBehaviorDetection:
    """Expected and selected-input detection for one wrong behavior type."""

    outputs: tuple[Hashable, ...]
    candidate_ids: tuple[str, ...]
    mismatch_inputs: tuple[int, ...]
    expected_detection_probability: Fraction
    realized_detected: bool


@dataclass(frozen=True)
class DetectionSummary:
    """Truth-based counts and exact rates for a frozen query choice."""

    response_count: int
    distinct_behavior_count: int
    wrong_responses: int
    wrong_behaviors: int
    expected_wrong_response_detections: Fraction
    response_detection_rate: Fraction | None
    expected_wrong_behavior_detections: Fraction
    behavior_detection_rate: Fraction | None
    minimum_wrong_detection_probability: Fraction | None
    realized_wrong_response_detections: int
    realized_response_detection_rate: Fraction | None
    realized_wrong_behavior_detections: int
    realized_behavior_detection_rate: Fraction | None
    wrong_behavior_detections: tuple[WrongBehaviorDetection, ...]


@dataclass(frozen=True)
class ChoiceAnalysis:
    """Truth-free choice properties plus optional external-truth scoring.

    ``choice_distribution`` is expanded over the full, sorted panel domain.
    An omitted input in an otherwise valid distribution has mass zero.
    ``inspection_floor`` is the minimum such mass when a query is spent. For
    an empty committee with a nonempty domain it is zero, while floor
    satisfaction is undefined because the policy spends no query. It is
    ``None`` when there are no queryable inputs.
    """

    baseline: str
    inputs: tuple[int, ...]
    choice_distribution: tuple[tuple[int, Fraction], ...]
    selected_input: int | None
    query_spend: int
    exploration: Fraction
    required_inspection_floor: Fraction | None
    inspection_floor: Fraction | None
    floor_satisfied: bool | None
    expected_distinct_behavior_gini: Fraction | None
    selected_input_distinct_behavior_gini: Fraction | None
    detection: DetectionSummary | None


@dataclass(frozen=True)
class FrozenLambdaPolicy:
    """A rational exploration level and its frozen one-query choice."""

    exploration: Fraction
    choice: QueryChoice


@dataclass(frozen=True)
class FrozenLambdaFrontier:
    """Immutable candidates and all query choices, formed without truth."""

    panel: CandidatePanel
    policies: tuple[FrozenLambdaPolicy, ...]
    seed: int


def _exact_fraction(value: object, field: str) -> Fraction:
    """Accept exact rational inputs while rejecting bool and float values."""
    if isinstance(value, Fraction):
        return value
    if type(value) is int:
        return Fraction(value)
    raise ValueError(f"{field} must be an integer or fractions.Fraction")


def _validate_panel(panel: CandidatePanel) -> None:
    if not isinstance(panel, CandidatePanel):
        raise ValueError("panel must be a CandidatePanel")
    if any(type(x) is not int for x in panel.inputs):
        raise ValueError("panel inputs must be integers")
    if len(set(panel.inputs)) != len(panel.inputs):
        raise ValueError("panel inputs must be unique")
    if any(
        len(candidate.outputs) != len(panel.inputs) for candidate in panel.candidates
    ):
        raise ValueError("every candidate must define every panel input")
    if len({candidate.candidate_id for candidate in panel.candidates}) != len(
        panel.candidates
    ):
        raise ValueError("candidate identifiers must be unique")
    for candidate in panel.candidates:
        if not isinstance(candidate.outputs, tuple):
            raise ValueError("candidate outputs must be immutable tuples")
        for output in candidate.outputs:
            try:
                hash(output)
            except TypeError as exc:
                raise ValueError("candidate outputs must be hashable") from exc


def _behavior_rows(panel: CandidatePanel) -> tuple[tuple[Hashable, ...], ...]:
    """Return first-occurrence behavior types in panel order."""
    return tuple(dict.fromkeys(candidate.outputs for candidate in panel.candidates))


def distinct_behavior_gini(panel: CandidatePanel) -> dict[int, Fraction]:
    """Return exact per-input Gini disagreement over distinct behavior types.

    At input ``x`` this is the probability that two independent uniform draws
    with replacement from the distinct candidate behaviors disagree. Repeated
    candidate instances do not change the result. With zero or one behavior,
    the score is zero. Coordinates are returned in ascending input order.
    """
    _validate_panel(panel)
    inputs = tuple(sorted(panel.inputs))
    behaviors = _behavior_rows(panel)
    count = len(behaviors)
    if count <= 1:
        return {x: Fraction(0) for x in inputs}

    positions = {x: index for index, x in enumerate(panel.inputs)}
    scores: dict[int, Fraction] = {}
    for x in inputs:
        frequencies = Counter(row[positions[x]] for row in behaviors)
        scores[x] = Fraction(
            count * count - sum(n * n for n in frequencies.values()), count * count
        )
    return scores


def _validate_choice(
    panel: CandidatePanel, choice: QueryChoice
) -> tuple[tuple[int, ...], dict[int, Fraction]]:
    if not isinstance(choice, QueryChoice):
        raise ValueError("choice must be a QueryChoice")
    if not isinstance(choice.baseline, str) or not choice.baseline.strip():
        raise ValueError("choice baseline must be a nonempty string")
    if type(choice.query_spend) is not int or choice.query_spend not in (0, 1):
        raise ValueError("query_spend must be integer zero or one")

    inputs = tuple(sorted(panel.inputs))
    if not inputs or not panel.candidates:
        if choice.query_spend != 0 or choice.selected_input is not None:
            raise ValueError("empty panels cannot spend a query")
        if choice.choice_distribution != ():
            raise ValueError("empty panels must have an empty choice distribution")
        return inputs, {x: Fraction(0) for x in inputs}

    if choice.query_spend != 1:
        raise ValueError("a nonempty one-query panel must spend exactly one query")
    if (
        type(choice.selected_input) is not int
        or choice.selected_input not in panel.inputs
    ):
        raise ValueError("selected_input must be one of the panel inputs")
    if (
        not isinstance(choice.choice_distribution, tuple)
        or not choice.choice_distribution
    ):
        raise ValueError("a spent query requires a nonempty immutable distribution")

    masses = {x: Fraction(0) for x in inputs}
    observed: set[int] = set()
    for entry in choice.choice_distribution:
        if not isinstance(entry, tuple) or len(entry) != 2:
            raise ValueError("distribution entries must be (input, probability) tuples")
        x, raw_probability = entry
        if type(x) is not int or x not in masses:
            raise ValueError("distribution contains an unknown input")
        if x in observed:
            raise ValueError("distribution inputs must be unique")
        observed.add(x)
        probability = _exact_fraction(raw_probability, "probability")
        if probability < 0:
            raise ValueError("probabilities must be nonnegative")
        masses[x] = probability
    if sum(masses.values(), Fraction(0)) != 1:
        raise ValueError("distribution probabilities must sum exactly to one")
    if masses[choice.selected_input] == 0:
        raise ValueError("selected_input must have positive probability mass")
    return inputs, masses


def _validate_truth(
    panel: CandidatePanel, truth: Mapping[int, Hashable] | None
) -> tuple[Hashable, ...] | None:
    if truth is None:
        return None
    if not isinstance(truth, Mapping):
        raise ValueError("truth must be a mapping from every input to its output")
    if any(type(x) is not int for x in truth) or set(truth) != set(panel.inputs):
        raise ValueError("truth keys must exactly equal the panel inputs")
    values = tuple(truth[x] for x in panel.inputs)
    for value in values:
        try:
            hash(value)
        except TypeError as exc:
            raise ValueError("truth outputs must be hashable") from exc
    return values


def _detection_summary(
    panel: CandidatePanel,
    choice: QueryChoice,
    inputs: tuple[int, ...],
    masses: Mapping[int, Fraction],
    truth: tuple[Hashable, ...],
) -> DetectionSummary:
    positions = {x: index for index, x in enumerate(panel.inputs)}
    behavior_to_ids: dict[tuple[Hashable, ...], list[str]] = {}
    for candidate in panel.candidates:
        behavior_to_ids.setdefault(candidate.outputs, []).append(candidate.candidate_id)

    wrong_rows = tuple(
        candidate.outputs
        for candidate in panel.candidates
        if candidate.outputs != truth
    )
    wrong_behavior_rows = tuple(row for row in behavior_to_ids if row != truth)
    response_expected = sum(
        (
            masses[x]
            * sum(row[positions[x]] != truth[positions[x]] for row in wrong_rows)
            for x in inputs
        ),
        Fraction(0),
    )
    behavior_expected = sum(
        (
            masses[x]
            * sum(
                row[positions[x]] != truth[positions[x]] for row in wrong_behavior_rows
            )
            for x in inputs
        ),
        Fraction(0),
    )

    minimum_class_probability: Fraction | None = None
    wrong_behavior_detections = []
    for row in wrong_behavior_rows:
        mismatch_inputs = tuple(
            x for x in panel.inputs if row[positions[x]] != truth[positions[x]]
        )
        probability = sum((masses[x] for x in mismatch_inputs), Fraction(0))
        minimum_class_probability = (
            probability
            if minimum_class_probability is None
            else min(minimum_class_probability, probability)
        )
        wrong_behavior_detections.append(
            WrongBehaviorDetection(
                outputs=row,
                candidate_ids=tuple(behavior_to_ids[row]),
                mismatch_inputs=mismatch_inputs,
                expected_detection_probability=probability,
                realized_detected=(
                    choice.selected_input in mismatch_inputs
                    if choice.selected_input is not None
                    else False
                ),
            )
        )

    realized_response = (
        sum(
            row[positions[choice.selected_input]]
            != truth[positions[choice.selected_input]]
            for row in wrong_rows
        )
        if choice.selected_input is not None
        else 0
    )
    realized_behavior = (
        sum(
            row[positions[choice.selected_input]]
            != truth[positions[choice.selected_input]]
            for row in wrong_behavior_rows
        )
        if choice.selected_input is not None
        else 0
    )
    response_count = len(panel.candidates)
    return DetectionSummary(
        response_count=response_count,
        distinct_behavior_count=len(behavior_to_ids),
        wrong_responses=len(wrong_rows),
        wrong_behaviors=len(wrong_behavior_rows),
        expected_wrong_response_detections=response_expected,
        response_detection_rate=(
            response_expected / len(wrong_rows) if wrong_rows else None
        ),
        expected_wrong_behavior_detections=behavior_expected,
        behavior_detection_rate=(
            behavior_expected / len(wrong_behavior_rows)
            if wrong_behavior_rows
            else None
        ),
        minimum_wrong_detection_probability=minimum_class_probability,
        realized_wrong_response_detections=realized_response,
        realized_response_detection_rate=(
            Fraction(realized_response, len(wrong_rows)) if wrong_rows else None
        ),
        realized_wrong_behavior_detections=realized_behavior,
        realized_behavior_detection_rate=(
            Fraction(realized_behavior, len(wrong_behavior_rows))
            if wrong_behavior_rows
            else None
        ),
        wrong_behavior_detections=tuple(wrong_behavior_detections),
    )


def analyze_choice(
    panel: CandidatePanel,
    choice: QueryChoice,
    *,
    truth: Mapping[int, Hashable] | None = None,
    exploration: Fraction | int = Fraction(1, 2),
) -> ChoiceAnalysis:
    """Audit one frozen distribution, optionally scoring it against truth.

    ``exploration`` defines the per-input floor ``lambda / |inputs|`` whose
    satisfaction is reported. It is metadata for the supplied choice and does
    not affect the choice or its distribution. Floats are rejected so every
    probability and derived metric remains exact.
    """
    _validate_panel(panel)
    if type(exploration) is bool:
        raise ValueError("exploration must be an exact rational value in [0, 1]")
    lam = _exact_fraction(exploration, "exploration")
    if not 0 <= lam <= 1:
        raise ValueError("exploration must be in [0, 1]")
    inputs, masses = _validate_choice(panel, choice)
    truth_values = _validate_truth(panel, truth)
    distribution = tuple((x, masses[x]) for x in inputs)

    if inputs:
        inspection_floor: Fraction | None = min(masses.values())
        required_floor: Fraction | None = (
            lam / len(inputs) if choice.query_spend else None
        )
        floor_satisfied: bool | None = (
            inspection_floor >= required_floor if choice.query_spend else None
        )
    else:
        inspection_floor = None
        required_floor = None
        floor_satisfied = None

    if panel.candidates and inputs:
        gains = distinct_behavior_gini(panel)
        expected_gini: Fraction | None = sum(
            (masses[x] * gains[x] for x in inputs), Fraction(0)
        )
        selected_gini: Fraction | None = (
            gains[choice.selected_input] if choice.selected_input is not None else None
        )
    else:
        expected_gini = None
        selected_gini = None

    detection = (
        _detection_summary(panel, choice, inputs, masses, truth_values)
        if truth_values is not None
        else None
    )
    return ChoiceAnalysis(
        baseline=choice.baseline,
        inputs=inputs,
        choice_distribution=distribution,
        selected_input=choice.selected_input,
        query_spend=choice.query_spend,
        exploration=lam,
        required_inspection_floor=required_floor,
        inspection_floor=inspection_floor,
        floor_satisfied=floor_satisfied,
        expected_distinct_behavior_gini=expected_gini,
        selected_input_distinct_behavior_gini=selected_gini,
        detection=detection,
    )


def analyze_choices(
    panel: CandidatePanel,
    choices: Mapping[str, QueryChoice],
    *,
    truth: Mapping[int, Hashable] | None = None,
    exploration: Fraction | int = Fraction(1, 2),
) -> dict[str, ChoiceAnalysis]:
    """Analyze a set of named policies and require equal query budgets.

    The mapping key must equal each ``QueryChoice.baseline`` label. All
    choices must spend the same number of queries, which makes the returned
    comparison budget-matched by construction. Empty candidate committees
    have a common zero-spend budget.
    """
    _validate_panel(panel)
    if not isinstance(choices, Mapping) or not choices:
        raise ValueError("choices must be a nonempty mapping")
    if any(not isinstance(name, str) or not name for name in choices):
        raise ValueError("choice names must be nonempty strings")
    if any(not isinstance(choice, QueryChoice) for choice in choices.values()):
        raise ValueError("choices must contain QueryChoice values")
    if any(name != choice.baseline for name, choice in choices.items()):
        raise ValueError("choice mapping keys must match baseline labels")
    budgets = {choice.query_spend for choice in choices.values()}
    if len(budgets) != 1:
        raise ValueError("choices must have matched query budgets")
    return {
        name: analyze_choice(
            panel,
            choice,
            truth=truth,
            exploration=exploration,
        )
        for name, choice in choices.items()
    }


def _lambda_name(value: Fraction) -> str:
    return f"query_tradeoff_lambda_{value.numerator}_{value.denominator}"


def _sample_exact(distribution: tuple[tuple[int, Fraction], ...], rng: Random) -> int:
    denominator = lcm(*(probability.denominator for _, probability in distribution))
    integer_masses = tuple(
        probability.numerator * (denominator // probability.denominator)
        for _, probability in distribution
    )
    total = sum(integer_masses)
    draw = rng.randrange(total)
    cumulative = 0
    for (x, _), mass in zip(distribution, integer_masses, strict=True):
        cumulative += mass
        if draw < cumulative:
            return x
    raise AssertionError("exact probability draw escaped its support")


def freeze_lambda_frontier(
    panel: CandidatePanel,
    *,
    lambdas: tuple[Fraction | int, ...] = DEFAULT_LAMBDAS,
    seed: int = 0,
) -> FrozenLambdaFrontier:
    """Freeze exact gain-maximizing distributions for a rational lambda grid.

    Every active input receives a floor mass ``lambda / m``. Remaining mass
    is split equally over inputs maximizing exact distinct-behavior Gini.
    This exactly maximizes expected Gini subject to that floor. If all gains
    are zero, the maximum set is all inputs and the distribution is uniform.
    The selected input is one exact rational draw from the frozen distribution.
    No truth argument is accepted or consulted.
    """
    _validate_panel(panel)
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not isinstance(lambdas, tuple) or not lambdas:
        raise ValueError("lambdas must be a nonempty tuple of exact rationals")
    normalized = []
    for raw in lambdas:
        if type(raw) is bool:
            raise ValueError("lambda values must be exact rational values in [0, 1]")
        value = _exact_fraction(raw, "lambda")
        if not 0 <= value <= 1:
            raise ValueError("lambda values must be in [0, 1]")
        normalized.append(value)
    levels = tuple(normalized)
    if len(set(levels)) != len(levels):
        raise ValueError("lambda values must be unique")

    inputs = tuple(sorted(panel.inputs))
    scores = (
        distinct_behavior_gini(panel)
        if inputs and panel.candidates
        else {x: Fraction(0) for x in inputs}
    )
    maximum = max(scores.values(), default=Fraction(0))
    maximizers = tuple(x for x in inputs if scores[x] == maximum)
    policies = []
    for level in levels:
        if not inputs or not panel.candidates:
            choice = QueryChoice(
                baseline=_lambda_name(level),
                selected_input=None,
                query_spend=0,
                score=None,
                tied_inputs=(),
                choice_distribution=(),
            )
        else:
            base = level / len(inputs)
            residual = (1 - level) / len(maximizers)
            distribution = tuple(
                (x, base + (residual if x in maximizers else Fraction(0)))
                for x in inputs
            )
            selected = _sample_exact(distribution, Random(seed))
            choice = QueryChoice(
                baseline=_lambda_name(level),
                selected_input=selected,
                query_spend=1,
                score=maximum,
                tied_inputs=maximizers,
                choice_distribution=distribution,
            )
        policies.append(FrozenLambdaPolicy(level, choice))
    return FrozenLambdaFrontier(panel=panel, policies=tuple(policies), seed=seed)


def evaluate_lambda_frontier(
    frozen: FrozenLambdaFrontier,
    *,
    truth: Mapping[int, Hashable] | None = None,
) -> tuple[ChoiceAnalysis, ...]:
    """Evaluate already frozen lambda choices without reselecting queries."""
    if not isinstance(frozen, FrozenLambdaFrontier):
        raise ValueError("frozen must be a FrozenLambdaFrontier")
    if type(frozen.seed) is not int:
        raise ValueError("frontier seed must be an integer")
    if not isinstance(frozen.policies, tuple):
        raise ValueError("frozen frontier policies must be an immutable tuple")
    if not frozen.policies or any(
        not isinstance(policy, FrozenLambdaPolicy) for policy in frozen.policies
    ):
        raise ValueError("frozen frontier must contain FrozenLambdaPolicy values")

    levels = tuple(
        _exact_fraction(policy.exploration, "frozen lambda")
        for policy in frozen.policies
    )
    if any(not 0 <= level <= 1 for level in levels):
        raise ValueError("frozen lambda values must be in [0, 1]")
    if len(set(levels)) != len(levels):
        raise ValueError("frozen frontier must contain unique lambda levels")
    if any(
        not isinstance(policy.choice, QueryChoice)
        or policy.choice.baseline != _lambda_name(level)
        for policy, level in zip(frozen.policies, levels, strict=True)
    ):
        raise ValueError("frozen policy choices must match their lambda labels")
    return tuple(
        analyze_choice(
            frozen.panel,
            policy.choice,
            truth=truth,
            exploration=level,
        )
        for policy, level in zip(frozen.policies, levels, strict=True)
    )
