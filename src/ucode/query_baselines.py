"""Matched, one-query baselines for finite candidate panels.

The module deliberately separates query selection from truth-based evaluation.
``choose_queries`` sees only a fixed panel of candidate behaviors. Callers then
freeze those choices before passing finite truth to ``evaluate_queries``.

Candidate rows are candidate instances, so identical behavior rows may occur
more than once. The max-Gini arm gives each distinct behavior type equal weight.
The frequency-weighted arm gives each candidate instance equal weight. Greedy
pair coverage counts candidate-instance pairs separated by a query. For one
query, pair coverage and frequency-weighted Gini induce the same ranking.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from random import Random
from typing import Hashable, Mapping


UNIFORM_RANDOM = "uniform_random"
MAX_GINI = "max_gini_disagreement"
FREQUENCY_WEIGHTED = "frequency_weighted_disagreement"
GREEDY_PAIR_COVERAGE = "greedy_pair_coverage"
FIXED_SMALLEST = "fixed_smallest_free_input"
GUARDED_FRONTIER = "guarded_frontier_lambda_0_5"
FRONTIER_LAMBDA = Fraction(1, 2)
BASELINE_ORDER = (
    UNIFORM_RANDOM,
    MAX_GINI,
    FREQUENCY_WEIGHTED,
    GREEDY_PAIR_COVERAGE,
    FIXED_SMALLEST,
    GUARDED_FRONTIER,
)


@dataclass(frozen=True)
class Candidate:
    """One candidate instance and its prediction at every panel input."""

    candidate_id: str
    outputs: tuple[Hashable, ...]

    def __post_init__(self) -> None:
        if not isinstance(self.candidate_id, str) or not self.candidate_id:
            raise ValueError("candidate_id must be a nonempty string")
        outputs = tuple(self.outputs)
        for value in outputs:
            try:
                hash(value)
            except TypeError as exc:
                raise ValueError("candidate outputs must be hashable") from exc
        object.__setattr__(self, "outputs", outputs)


@dataclass(frozen=True)
class CandidatePanel:
    """Immutable predictions over a finite set of queryable inputs.

    Inputs are integer-valued coordinates so the fixed control has a
    deterministic, order-independent meaning. Candidate IDs must be unique,
    while behavior rows may be duplicated.
    """

    inputs: tuple[int, ...]
    candidates: tuple[Candidate, ...]

    def __post_init__(self) -> None:
        inputs = tuple(self.inputs)
        candidates = tuple(self.candidates)
        if any(type(x) is not int for x in inputs):
            raise ValueError("inputs must be integers")
        if len(set(inputs)) != len(inputs):
            raise ValueError("inputs must be unique")
        if any(not isinstance(candidate, Candidate) for candidate in candidates):
            raise ValueError("candidates must contain Candidate values")
        if len({candidate.candidate_id for candidate in candidates}) != len(candidates):
            raise ValueError("candidate IDs must be unique")
        if any(len(candidate.outputs) != len(inputs) for candidate in candidates):
            raise ValueError("each candidate must predict every panel input")
        object.__setattr__(self, "inputs", inputs)
        object.__setattr__(self, "candidates", candidates)


@dataclass(frozen=True)
class QueryChoice:
    """A frozen selection-stage result, before finite truth is consulted."""

    baseline: str
    selected_input: int | None
    query_spend: int
    score: float | int | None
    tied_inputs: tuple[int, ...]
    choice_distribution: tuple[tuple[int, Fraction], ...] = ()


@dataclass(frozen=True)
class QueryResult:
    """Truth-based outcome for one previously frozen query choice."""

    baseline: str
    selected_input: int | None
    query_spend: int
    wrong_candidate_ids: tuple[str, ...]
    detected_wrong_candidate_ids: tuple[str, ...]
    undetected_wrong_candidate_ids: tuple[str, ...]

    @property
    def wrong_candidate_count(self) -> int:
        return len(self.wrong_candidate_ids)

    @property
    def detected_wrong_candidate_count(self) -> int:
        return len(self.detected_wrong_candidate_ids)

    @property
    def detection_rate(self) -> float | None:
        if not self.wrong_candidate_ids:
            return None
        return self.detected_wrong_candidate_count / self.wrong_candidate_count


def _gini(values: tuple[Hashable, ...]) -> Fraction:
    if not values:
        return Fraction(0)
    counts = Counter(values)
    n = len(values)
    return Fraction(n * n - sum(count * count for count in counts.values()), n * n)


def _best_input(
    scores: Mapping[int, Fraction | int],
) -> tuple[int | None, tuple[int, ...], Fraction | int | None]:
    if not scores:
        return None, (), None
    best_score = max(scores.values())
    ties = tuple(sorted(x for x, score in scores.items() if score == best_score))
    return ties[0], ties, best_score


def choose_queries(panel: CandidatePanel, *, seed: int = 0) -> dict[str, QueryChoice]:
    """Choose one query for each baseline using candidate predictions only.

    Every nonempty panel with at least one input spends exactly one query per
    arm. Ranking and tie detection use exact integer-count fractions. Public
    score metadata is converted to float after the choices are fixed.
    Zero-score and tied deterministic policies choose the smallest tied
    input. The guarded frontier samples from a lambda=0.5 floor over all inputs
    plus residual mass spread uniformly over max-Gini inputs. If max Gini is
    zero, it samples uniformly. An empty candidate panel or empty input set
    yields no query for all arms. Every choice exposes its frozen distribution.
    """
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    if not panel.inputs or not panel.candidates:
        return {
            name: QueryChoice(name, None, 0, None, ()) for name in BASELINE_ORDER
        }

    ordered_inputs = tuple(sorted(panel.inputs))
    positions = {x: i for i, x in enumerate(panel.inputs)}
    random_input = Random(seed).choice(ordered_inputs)
    uniform_distribution = tuple(
        (x, Fraction(1, len(ordered_inputs))) for x in ordered_inputs
    )

    # Behavior-balanced Gini treats repeated identical behaviors as one type.
    unique_rows = tuple(dict.fromkeys(candidate.outputs for candidate in panel.candidates))
    gini_scores = {
        x: _gini(tuple(row[positions[x]] for row in unique_rows))
        for x in panel.inputs
    }
    gini_input, gini_ties, gini_score = _best_input(gini_scores)
    floor = FRONTIER_LAMBDA / len(ordered_inputs)
    if gini_score is not None and gini_score > 0:
        gini_maximizers = set(gini_ties)
        residual = (1 - FRONTIER_LAMBDA) / len(gini_maximizers)
        guarded_distribution = tuple(
            (
                x,
                floor + residual
                if x in gini_maximizers
                else floor,
            )
            for x in ordered_inputs
        )
    else:
        guarded_distribution = uniform_distribution
    guarded_input = Random(seed).choices(
        ordered_inputs,
        weights=tuple(probability for _, probability in guarded_distribution),
        k=1,
    )[0]

    # Frequency-weighted disagreement treats each candidate row as one draw.
    weighted_scores = {
        x: _gini(tuple(candidate.outputs[positions[x]] for candidate in panel.candidates))
        for x in panel.inputs
    }
    weighted_input, weighted_ties, weighted_score = _best_input(weighted_scores)

    # A query covers every unordered pair of candidate instances that disagree
    # at that coordinate. Greedy one-step coverage maximizes this exact count.
    pair_scores = {}
    for x in panel.inputs:
        column = tuple(candidate.outputs[positions[x]] for candidate in panel.candidates)
        counts = Counter(column)
        candidate_count = len(column)
        pair_scores[x] = candidate_count * (candidate_count - 1) // 2 - sum(
            count * (count - 1) // 2 for count in counts.values()
        )
    pair_input, pair_ties, pair_score = _best_input(pair_scores)

    selected = {
        UNIFORM_RANDOM: (
            random_input, None, (random_input,), uniform_distribution
        ),
        MAX_GINI: (
            gini_input, gini_score, gini_ties, ((gini_input, Fraction(1)),)
        ),
        FREQUENCY_WEIGHTED: (
            weighted_input, weighted_score, weighted_ties, ((weighted_input, Fraction(1)),)
        ),
        GREEDY_PAIR_COVERAGE: (
            pair_input, pair_score, pair_ties, ((pair_input, Fraction(1)),)
        ),
        FIXED_SMALLEST: (
            ordered_inputs[0], None, (ordered_inputs[0],), ((ordered_inputs[0], Fraction(1)),)
        ),
        GUARDED_FRONTIER: (
            guarded_input, gini_score, gini_ties, guarded_distribution
        ),
    }
    return {
        name: QueryChoice(name, input_value, 1,
                          float(score) if isinstance(score, Fraction) else score,
                          ties, distribution)
        for name, (input_value, score, ties, distribution) in selected.items()
    }


def evaluate_queries(
    panel: CandidatePanel,
    choices: Mapping[str, QueryChoice],
    truth: Mapping[int, Hashable],
) -> dict[str, QueryResult]:
    """Evaluate frozen selections against finite truth after selection.

    A candidate is wrong when its complete finite behavior differs from truth.
    It is detected by the selected query when its output there differs from
    truth. Duplicate behavior rows remain distinct candidate instances and are
    counted independently.
    """
    if set(choices) != set(BASELINE_ORDER):
        raise ValueError("choices must contain exactly the six baseline arms")
    if set(truth) != set(panel.inputs):
        raise ValueError("truth must define exactly the panel inputs")
    truth_values = tuple(truth[x] for x in panel.inputs)
    for value in truth_values:
        try:
            hash(value)
        except TypeError as exc:
            raise ValueError("truth outputs must be hashable") from exc

    wrong = tuple(
        candidate.candidate_id
        for candidate in panel.candidates
        if candidate.outputs != truth_values
    )
    wrong_set = set(wrong)
    results = {}
    for baseline in BASELINE_ORDER:
        choice = choices[baseline]
        if choice.baseline != baseline:
            raise ValueError("choice baseline key does not match its record")
        if type(choice.query_spend) is not int or choice.query_spend not in (0, 1):
            raise ValueError("one-query baseline spend must be zero or one")
        if choice.query_spend == 0:
            if choice.selected_input is not None or (panel.inputs and panel.candidates):
                raise ValueError("zero-spend choice is invalid for a nonempty panel")
            detected = ()
        else:
            if choice.selected_input not in panel.inputs or not panel.candidates:
                raise ValueError("spent query must select an input from a nonempty panel")
            index = panel.inputs.index(choice.selected_input)
            detected = tuple(
                candidate.candidate_id
                for candidate in panel.candidates
                if candidate.candidate_id in wrong_set
                and candidate.outputs[index] != truth[choice.selected_input]
            )
        detected_set = set(detected)
        results[baseline] = QueryResult(
            baseline=baseline,
            selected_input=choice.selected_input,
            query_spend=choice.query_spend,
            wrong_candidate_ids=wrong,
            detected_wrong_candidate_ids=detected,
            undetected_wrong_candidate_ids=tuple(
                candidate_id for candidate_id in wrong if candidate_id not in detected_set
            ),
        )
    return results
