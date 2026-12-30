"""Frozen, source-relative analysis of functional query policies.

This module separates choice freezing from truth-based scoring. Candidate
outcomes are opaque strings, intended to be canonical JSON encodings of typed
return or exception outcomes. The module compares those strings exactly and
does not parse them, contact a model, or consult a reference while freezing.

All reported expectations use the exact rational choice distributions from
``query_baselines`` and ``query_tradeoffs``. They describe only the supplied
finite panels and truth labels. They do not imply population estimates,
confidence intervals, independent observations, or model rankings.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from fractions import Fraction
import hashlib
import json
from typing import Any

from .query_baselines import (
    FIXED_SMALLEST,
    FREQUENCY_WEIGHTED,
    GREEDY_PAIR_COVERAGE,
    MAX_GINI,
    UNIFORM_RANDOM,
    Candidate,
    CandidatePanel,
    QueryChoice,
    choose_queries,
)
from .query_tradeoffs import analyze_choice, freeze_lambda_frontier


RANDOMIZED_MAX_GINI = "randomized_max_distinct_behavior_gini"
GUARDED_HALF_UNIFORM = "guarded_half_uniform"
LAMBDA_0 = "lambda_0"
LAMBDA_1_4 = "lambda_1_4"
LAMBDA_1_2 = "lambda_1_2"
LAMBDA_3_4 = "lambda_3_4"
DIAGNOSTIC_MAX_GINI = "diagnostic_deterministic_max_gini"
DIAGNOSTIC_INSTANCE_FREQUENCY = "diagnostic_instance_frequency"
DIAGNOSTIC_PAIR_COVERAGE = "diagnostic_pair_coverage"
DIAGNOSTIC_FIXED_SMALLEST = "diagnostic_fixed_smallest"

_LAMBDA_LEVELS = (
    (LAMBDA_0, Fraction(0)),
    (LAMBDA_1_4, Fraction(1, 4)),
    (LAMBDA_1_2, Fraction(1, 2)),
    (LAMBDA_3_4, Fraction(3, 4)),
)
POLICY_ORDER = (
    UNIFORM_RANDOM,
    RANDOMIZED_MAX_GINI,
    GUARDED_HALF_UNIFORM,
    LAMBDA_0,
    LAMBDA_1_4,
    LAMBDA_1_2,
    LAMBDA_3_4,
    DIAGNOSTIC_MAX_GINI,
    DIAGNOSTIC_INSTANCE_FREQUENCY,
    DIAGNOSTIC_PAIR_COVERAGE,
    DIAGNOSTIC_FIXED_SMALLEST,
)


@dataclass(frozen=True)
class FrozenTaskPanel:
    """Canonical immutable panel and all frozen policy choices for one task."""

    task: str
    panel: CandidatePanel
    choices: tuple[tuple[str, QueryChoice], ...]


@dataclass(frozen=True)
class FrozenFunctionalQueryStudy:
    """Truth-free study state, safe to snapshot before obtaining answers."""

    panels: tuple[FrozenTaskPanel, ...]
    seed: int
    policies: tuple[str, ...] = POLICY_ORDER


def _canonical_panel(panel: CandidatePanel, task: str) -> CandidatePanel:
    if not isinstance(panel, CandidatePanel):
        raise ValueError(f"panel for task {task!r} must be a CandidatePanel")
    inputs = tuple(sorted(panel.inputs))
    input_positions = {value: index for index, value in enumerate(panel.inputs)}
    candidates = []
    for candidate in sorted(panel.candidates, key=lambda item: item.candidate_id):
        if any(not isinstance(outcome, str) for outcome in candidate.outputs):
            raise ValueError(
                f"candidate outcomes for task {task!r} must be opaque strings"
            )
        candidates.append(
            Candidate(
                candidate.candidate_id,
                tuple(candidate.outputs[input_positions[x]] for x in inputs),
            )
        )
    return CandidatePanel(inputs, tuple(candidates))


def _with_baseline(choice: QueryChoice, name: str) -> QueryChoice:
    return replace(choice, baseline=name)


def freeze_study(
    panels: Mapping[str, CandidatePanel], *, seed: int = 20271227
) -> FrozenFunctionalQueryStudy:
    """Freeze matched query policies from candidate panels alone.

    Every panel with at least one candidate and one queryable input spends one
    query in every policy. Panels missing either component spend zero. The
    randomized max-Gini policy distributes uniformly over exact distinct-
    behavior Gini maximizers, with a uniform fallback when all gains are zero.
    Guarded and sensitivity policies use a uniform floor plus remaining mass
    shared over those maximizers. Four deterministic comparison arms are
    copied from :func:`ucode.query_baselines.choose_queries`.

    This selection-stage API intentionally accepts no truth or reference
    argument. Outcome strings are treated as opaque and are only compared
    during a later call to :func:`score_study`.
    """
    if not isinstance(panels, Mapping):
        raise ValueError("panels must map task labels to CandidatePanel values")
    if type(seed) is not int:
        raise ValueError("seed must be an integer")
    for task in panels:
        if not isinstance(task, str) or not task.strip():
            raise ValueError("task labels must be nonempty strings")

    frozen_panels: list[FrozenTaskPanel] = []
    for task in sorted(panels):
        panel = _canonical_panel(panels[task], task)
        diagnostics = choose_queries(panel, seed=seed)
        frontier = freeze_lambda_frontier(
            panel,
            lambdas=tuple(level for _, level in _LAMBDA_LEVELS),
            seed=seed,
        )
        frontier_by_level = {
            policy.exploration: policy.choice for policy in frontier.policies
        }

        choices: dict[str, QueryChoice] = {
            UNIFORM_RANDOM: _with_baseline(
                diagnostics[UNIFORM_RANDOM], UNIFORM_RANDOM
            ),
            RANDOMIZED_MAX_GINI: _with_baseline(
                frontier_by_level[Fraction(0)], RANDOMIZED_MAX_GINI
            ),
            GUARDED_HALF_UNIFORM: _with_baseline(
                frontier_by_level[Fraction(1, 2)], GUARDED_HALF_UNIFORM
            ),
            LAMBDA_0: _with_baseline(frontier_by_level[Fraction(0)], LAMBDA_0),
            LAMBDA_1_4: _with_baseline(
                frontier_by_level[Fraction(1, 4)], LAMBDA_1_4
            ),
            LAMBDA_1_2: _with_baseline(
                frontier_by_level[Fraction(1, 2)], LAMBDA_1_2
            ),
            LAMBDA_3_4: _with_baseline(
                frontier_by_level[Fraction(3, 4)], LAMBDA_3_4
            ),
            DIAGNOSTIC_MAX_GINI: _with_baseline(
                diagnostics[MAX_GINI], DIAGNOSTIC_MAX_GINI
            ),
            DIAGNOSTIC_INSTANCE_FREQUENCY: _with_baseline(
                diagnostics[FREQUENCY_WEIGHTED], DIAGNOSTIC_INSTANCE_FREQUENCY
            ),
            DIAGNOSTIC_PAIR_COVERAGE: _with_baseline(
                diagnostics[GREEDY_PAIR_COVERAGE], DIAGNOSTIC_PAIR_COVERAGE
            ),
            DIAGNOSTIC_FIXED_SMALLEST: _with_baseline(
                diagnostics[FIXED_SMALLEST], DIAGNOSTIC_FIXED_SMALLEST
            ),
        }
        frozen_panels.append(
            FrozenTaskPanel(
                task=task,
                panel=panel,
                choices=tuple((name, choices[name]) for name in POLICY_ORDER),
            )
        )
    return FrozenFunctionalQueryStudy(tuple(frozen_panels), seed)


def _fraction_json(value: Fraction | None) -> dict[str, int] | None:
    if value is None:
        return None
    return {"numerator": value.numerator, "denominator": value.denominator}


def _snapshot_payload(frozen: FrozenFunctionalQueryStudy) -> dict[str, Any]:
    if not isinstance(frozen, FrozenFunctionalQueryStudy):
        raise ValueError("frozen must be a FrozenFunctionalQueryStudy")
    panels = []
    for task_panel in frozen.panels:
        panel = task_panel.panel
        panel_choices = []
        for policy, choice in task_panel.choices:
            panel_choices.append(
                {
                    "policy": policy,
                    "selected_input": choice.selected_input,
                    "query_spend": choice.query_spend,
                    "tied_inputs": list(choice.tied_inputs),
                    "probability_mass": [
                        {
                            "input": x,
                            "probability": _fraction_json(probability),
                        }
                        for x, probability in choice.choice_distribution
                    ],
                }
            )
        panels.append(
            {
                "task": task_panel.task,
                "inputs": list(panel.inputs),
                "candidates": [
                    {
                        "candidate_id": candidate.candidate_id,
                        "outcomes": list(candidate.outputs),
                    }
                    for candidate in panel.candidates
                ],
                "choices": panel_choices,
            }
        )
    return {
        "schema": "ucode.functional-query-study.v1",
        "seed": frozen.seed,
        "policies": list(frozen.policies),
        "panels": panels,
    }


def frozen_snapshot(frozen: FrozenFunctionalQueryStudy) -> dict[str, Any]:
    """Return a deterministic JSON-compatible frozen panel and choice record.

    The SHA-256 digest covers the canonical UTF-8 JSON representation of all
    fields except the digest itself. Rational masses are represented by
    numerator and denominator integer fields.
    """
    payload = _snapshot_payload(frozen)
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return {**payload, "digest": hashlib.sha256(canonical).hexdigest()}


def _validate_truth(
    frozen: FrozenFunctionalQueryStudy,
    truth_by_task: Mapping[str, Mapping[int, str]],
) -> dict[str, dict[int, str]]:
    if not isinstance(frozen, FrozenFunctionalQueryStudy):
        raise ValueError("frozen must be a FrozenFunctionalQueryStudy")
    if not isinstance(truth_by_task, Mapping):
        raise ValueError("truth_by_task must map every task to input outcomes")
    expected_tasks = {item.task for item in frozen.panels}
    supplied_tasks = set(truth_by_task)
    missing = expected_tasks - supplied_tasks
    extra = supplied_tasks - expected_tasks
    if missing or extra:
        raise ValueError(
            f"truth task labels must exactly match frozen tasks; "
            f"missing={sorted(missing, key=repr)!r}, "
            f"extra={sorted(extra, key=repr)!r}"
        )
    normalized: dict[str, dict[int, str]] = {}
    for task_panel in frozen.panels:
        task = task_panel.task
        truth = truth_by_task[task]
        if not isinstance(truth, Mapping):
            raise ValueError(f"truth for task {task!r} must be an input mapping")
        expected_inputs = set(task_panel.panel.inputs)
        supplied_inputs = set(truth)
        missing_inputs = expected_inputs - supplied_inputs
        extra_inputs = supplied_inputs - expected_inputs
        if missing_inputs or extra_inputs:
            raise ValueError(
                f"truth input labels for task {task!r} must exactly match its "
                f"panel; missing={sorted(missing_inputs, key=repr)!r}, "
                f"extra={sorted(extra_inputs, key=repr)!r}"
            )
        for x, outcome in truth.items():
            if type(x) is not int:
                raise ValueError(f"truth input labels for task {task!r} must be integers")
            if not isinstance(outcome, str):
                raise ValueError(f"truth outcomes for task {task!r} must be strings")
        normalized[task] = {x: truth[x] for x in task_panel.panel.inputs}
    return normalized


def _metric_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    wrong_responses = sum(row["wrong_responses"] for row in rows)
    wrong_behaviors = sum(row["wrong_behaviors"] for row in rows)
    response_expected = sum(
        (row["expected_wrong_response_detections"] for row in rows), Fraction(0)
    )
    behavior_expected = sum(
        (row["expected_wrong_behavior_detections"] for row in rows), Fraction(0)
    )
    response_rates = [
        row["response_detection_rate"]
        for row in rows
        if row["response_detection_rate"] is not None
    ]
    behavior_rates = [
        row["behavior_detection_rate"]
        for row in rows
        if row["behavior_detection_rate"] is not None
    ]
    return {
        "task_count": len(rows),
        "tasks_with_wrong_responses": len(response_rates),
        "tasks_with_wrong_behaviors": len(behavior_rates),
        "wrong_responses": wrong_responses,
        "expected_wrong_response_detections": _fraction_json(response_expected),
        "pooled_response_detection_rate": _fraction_json(
            response_expected / wrong_responses if wrong_responses else None
        ),
        "task_macro_response_detection_rate": _fraction_json(
            sum(response_rates, Fraction(0)) / len(response_rates)
            if response_rates
            else None
        ),
        "wrong_behaviors": wrong_behaviors,
        "expected_wrong_behavior_detections": _fraction_json(behavior_expected),
        "pooled_behavior_detection_rate": _fraction_json(
            behavior_expected / wrong_behaviors if wrong_behaviors else None
        ),
        "task_macro_behavior_detection_rate": _fraction_json(
            sum(behavior_rates, Fraction(0)) / len(behavior_rates)
            if behavior_rates
            else None
        ),
    }


def _task_difference(row: dict[str, Any], uniform: dict[str, Any]) -> dict[str, Any]:
    response_rate = row["response_detection_rate"]
    uniform_response_rate = uniform["response_detection_rate"]
    behavior_rate = row["behavior_detection_rate"]
    uniform_behavior_rate = uniform["behavior_detection_rate"]
    return {
        "expected_wrong_response_detections": _fraction_json(
            row["expected_wrong_response_detections"]
            - uniform["expected_wrong_response_detections"]
        ),
        "response_detection_rate": _fraction_json(
            response_rate - uniform_response_rate
            if response_rate is not None and uniform_response_rate is not None
            else None
        ),
        "expected_wrong_behavior_detections": _fraction_json(
            row["expected_wrong_behavior_detections"]
            - uniform["expected_wrong_behavior_detections"]
        ),
        "behavior_detection_rate": _fraction_json(
            behavior_rate - uniform_behavior_rate
            if behavior_rate is not None and uniform_behavior_rate is not None
            else None
        ),
    }


def score_study(
    frozen: FrozenFunctionalQueryStudy,
    truth_by_task: Mapping[str, Mapping[int, str]],
) -> dict[str, Any]:
    """Score already-frozen policies against separately supplied task truth.

    Expected response detection counts every wrong candidate instance.
    Expected behavior detection counts each distinct wrong output row once
    within a task. Rates are exact ``Fraction`` values encoded as JSON-safe
    numerator/denominator objects. Task-macro rates average only tasks with at
    least one wrong response or behavior, respectively. Differences are
    descriptive and are measured against ``uniform_random`` within task.
    """
    truth = _validate_truth(frozen, truth_by_task)
    raw_by_policy: dict[str, list[dict[str, Any]]] = {
        policy: [] for policy in frozen.policies
    }
    task_records: list[dict[str, Any]] = []
    counts = {
        "tasks": len(frozen.panels),
        "committees": 0,
        "queryable_committees": 0,
        "candidate_instances": 0,
        "distinct_behavior_types": 0,
        "empty_tasks": 0,
        "empty_candidate_committees": 0,
        "empty_input_domains": 0,
        "unanimous_committees": 0,
        "diverse_committees": 0,
        "correct_only_committees": 0,
        "committees_with_wrong_candidates": 0,
        "wrong_candidate_instances": 0,
        "wrong_behavior_types": 0,
    }

    for task_panel in frozen.panels:
        panel = task_panel.panel
        candidate_count = len(panel.candidates)
        behavior_count = len({candidate.outputs for candidate in panel.candidates})
        is_empty = not panel.inputs or not panel.candidates
        if candidate_count:
            counts["committees"] += 1
        if candidate_count and panel.inputs:
            counts["queryable_committees"] += 1
        counts["candidate_instances"] += candidate_count
        counts["distinct_behavior_types"] += behavior_count
        counts["empty_tasks"] += int(is_empty)
        counts["empty_candidate_committees"] += int(not candidate_count)
        counts["empty_input_domains"] += int(not panel.inputs)
        if candidate_count and panel.inputs:
            if behavior_count == 1:
                counts["unanimous_committees"] += 1
            else:
                counts["diverse_committees"] += 1

        task_metrics: dict[str, dict[str, Any]] = {}
        for policy, choice in task_panel.choices:
            analysis = analyze_choice(panel, choice, truth=truth[task_panel.task])
            detection = analysis.detection
            if detection is None:  # truth was supplied, so this is an invariant.
                raise AssertionError("truth-based analysis did not return detection")
            metrics = {
                "query_spend": analysis.query_spend,
                "selected_input": analysis.selected_input,
                "wrong_responses": detection.wrong_responses,
                "expected_wrong_response_detections": (
                    detection.expected_wrong_response_detections
                ),
                "response_detection_rate": detection.response_detection_rate,
                "wrong_behaviors": detection.wrong_behaviors,
                "expected_wrong_behavior_detections": (
                    detection.expected_wrong_behavior_detections
                ),
                "behavior_detection_rate": detection.behavior_detection_rate,
            }
            raw_by_policy[policy].append(metrics)
            task_metrics[policy] = metrics

        reference = task_metrics[UNIFORM_RANDOM]
        uniform_counts = reference["wrong_responses"]
        uniform_behaviors = reference["wrong_behaviors"]
        task_wrong_responses = uniform_counts
        task_wrong_behaviors = uniform_behaviors
        correct_only = bool(candidate_count and panel.inputs and not task_wrong_responses)
        if correct_only:
            counts["correct_only_committees"] += 1
        counts["wrong_candidate_instances"] += task_wrong_responses
        counts["wrong_behavior_types"] += task_wrong_behaviors
        if task_wrong_responses:
            counts["committees_with_wrong_candidates"] += 1

        public_policies = {}
        for policy in frozen.policies:
            metrics = task_metrics[policy]
            public_policies[policy] = {
                "query_spend": metrics["query_spend"],
                "selected_input": metrics["selected_input"],
                "wrong_responses": metrics["wrong_responses"],
                "expected_wrong_response_detections": _fraction_json(
                    metrics["expected_wrong_response_detections"]
                ),
                "response_detection_rate": _fraction_json(
                    metrics["response_detection_rate"]
                ),
                "wrong_behaviors": metrics["wrong_behaviors"],
                "expected_wrong_behavior_detections": _fraction_json(
                    metrics["expected_wrong_behavior_detections"]
                ),
                "behavior_detection_rate": _fraction_json(
                    metrics["behavior_detection_rate"]
                ),
                "difference_vs_uniform": _task_difference(metrics, reference),
            }
        task_records.append(
            {
                "task": task_panel.task,
                "counts": {
                    "candidate_instances": candidate_count,
                    "distinct_behaviors": behavior_count,
                    "empty": is_empty,
                    "empty_reasons": [
                        reason
                        for reason, condition in (
                            ("no_candidates", not candidate_count),
                            ("no_inputs", not panel.inputs),
                        )
                        if condition
                    ],
                    "committee_structure": (
                        "empty"
                        if is_empty
                        else "unanimous"
                        if behavior_count == 1
                        else "diverse"
                    ),
                    "wrong_responses": task_wrong_responses,
                    "wrong_behaviors": task_wrong_behaviors,
                    "correct_only": correct_only,
                },
                "policies": public_policies,
            }
        )

    summaries: dict[str, Any] = {}
    for policy in frozen.policies:
        rows = raw_by_policy[policy]
        strata = {}
        for stratum in ("unanimous", "diverse"):
            selected_tasks = {
                record["task"]
                for record in task_records
                if record["counts"]["committee_structure"] == stratum
            }
            selected_rows = [
                row
                for task_panel, row in zip(frozen.panels, rows, strict=True)
                if task_panel.task in selected_tasks
            ]
            strata[stratum] = _metric_summary(selected_rows)
        leave_one_out = []
        for index, task_panel in enumerate(frozen.panels):
            remaining = rows[:index] + rows[index + 1 :]
            leave_one_out.append(
                {
                    "omitted_task": task_panel.task,
                    "metrics": _metric_summary(remaining),
                }
            )
        summaries[policy] = {
            "overall": _metric_summary(rows),
            "strata": strata,
            "leave_one_task_out": leave_one_out,
        }

    return {
        "schema": "ucode.functional-query-score.v1",
        "source_relative": True,
        "outcome_semantics": (
            "Opaque canonical JSON outcome strings are compared by exact string equality."
        ),
        "expectation_semantics": (
            "Expected detections integrate the frozen rational choice masses; "
            "selected_input records the seeded realization."
        ),
        "interpretation_limits": [
            "Finite-panel descriptive quantities only",
            "No population or confidence-interval claims",
            "No independence claims",
            "No model-ranking claims",
        ],
        "count_definitions": {
            "committees": (
                "Tasks with at least one candidate instance, including tasks "
                "with no input domain"
            ),
            "queryable_committees": "Tasks with at least one candidate and at least one input",
            "empty_tasks": "Tasks with no candidates or no input domain",
            "distinct_behavior_types": (
                "Sum of per-task distinct full candidate outcome tuples"
            ),
            "unanimous_committees": "Queryable committees with exactly one distinct full behavior",
            "diverse_committees": "Queryable committees with more than one distinct full behavior",
            "correct_only_committees": (
                "Queryable committees whose every candidate matches supplied "
                "task truth"
            ),
            "wrong_behavior_types": (
                "Sum of per-task distinct full behaviors that differ from supplied truth"
            ),
        },
        "counts": counts,
        "policies": summaries,
        "per_task": task_records,
    }
