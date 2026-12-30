#!/usr/bin/env python3
"""Replay frozen one-query policies against the recorded composed panel offline.

Run ``python -m scripts.replay_composed_queries`` from the repository root.
JSON goes to stdout unless ``--output PATH`` supplies a new destination file.
No receipt is changed and no provider adapter or network service is used.
Exact quantities are JSON objects with integer ``numerator`` and
``denominator`` fields.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
import json
from pathlib import Path
import sys
from typing import Any, Mapping

# Support both module execution and direct script execution without installation.
_ROOT = Path(__file__).resolve().parents[1]
for _path in (_ROOT, _ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts import analyze_composed_panel as panel_analysis
from scripts.composed_panel import ROOT as DEFAULT_RECEIPTS, ROUTES, plan
from ucode.composed_contracts import build_composed_tasks
from ucode.contract_benchmark import ANCHORS, DOMAIN, digest, load_expression, replay, verify
from ucode.provider_registry import prompt_digest
from ucode.query_baselines import (
    BASELINE_ORDER,
    FRONTIER_LAMBDA,
    Candidate,
    CandidatePanel,
    QueryChoice,
    choose_queries,
)


QUERY_INPUTS = tuple(x for x in DOMAIN if x not in ANCHORS)
SEED = 0
_RECEIPT_COUNT_KEYS = (
    "planned", "recorded", "completed_responses", "missing", "incomplete",
    "service_failure", "syntax_failure", "evaluation_failure", "exact", "sparse_only", "neither",
)


@dataclass(frozen=True)
class _FrozenCommittee:
    task_id: str
    condition: str
    panel: CandidatePanel
    counts: tuple[tuple[str, int], ...]
    choices: tuple[QueryChoice, ...]


def _freeze_committees(root, jobs, sparse_tasks):
    """Use sparse contracts and candidate outputs only, keeping every slot row.

    The caller has already run the strict analyzer. No exact task or analyzer
    outcome is an input to this selection stage. All 48 choices are frozen
    before the caller attaches any exact obligations for scoring.
    """
    counts = {
        (condition, task_id): dict.fromkeys((
            "assigned_slots", "recorded_slots", "completed_responses", "service_failure",
            "syntax_failure", "parseable_responses", "evaluation_failure",
            "sparse_rejected", "sparse_passing_responses",
        ), 0)
        for condition in panel_analysis.CONDITIONS for task_id in sorted(sparse_tasks)
    }
    candidates: dict[tuple[str, str], list[Candidate]] = {key: [] for key in counts}
    receipt_payloads = []
    model_ids = {}
    positions = tuple(DOMAIN.index(x) for x in QUERY_INPUTS)
    for request_id, route, prompt in jobs:
        condition, rest = request_id.split("-", 1)
        task_id = rest.removesuffix("-" + route)
        key = condition, task_id
        bucket = counts[key]
        bucket["assigned_slots"] += 1
        receipt_pair = panel_analysis._read_receipt(root / (request_id + ".jsonl"))
        if receipt_pair is None:
            raise ValueError("validated receipt became incomplete")
        record, payload = receipt_pair
        # Recheck identities on the records actually used to form the panels.
        if (record.request_id, record.provider_id, record.prompt_sha256) != (
            request_id, route, prompt_digest(prompt)
        ) or model_ids.setdefault(route, record.model_id) != record.model_id:
            raise ValueError("receipt does not match the validated panel")
        receipt_payloads.append((request_id, payload))
        bucket["recorded_slots"] += 1
        if record.status == "failed":
            bucket["service_failure"] += 1
            continue
        bucket["completed_responses"] += 1
        try:
            expression = load_expression(record.response_text)
        except (ValueError, RecursionError):
            bucket["syntax_failure"] += 1
            continue
        bucket["parseable_responses"] += 1
        try:
            evidence = verify(sparse_tasks[task_id], expression)
            if not replay(sparse_tasks[task_id], expression, evidence):
                raise ValueError("sparse replay failed")
            outputs = tuple(evidence["outputs"][i] for i in positions)
        except Exception:
            bucket["evaluation_failure"] += 1
            continue
        if evidence["status"] != "proved":
            bucket["sparse_rejected"] += 1
            continue
        bucket["sparse_passing_responses"] += 1
        candidates[key].append(Candidate(f"slot-{bucket['assigned_slots']}", outputs))

    frozen = []
    for (condition, task_id), bucket in counts.items():
        panel = CandidatePanel(QUERY_INPUTS, tuple(candidates[condition, task_id]))
        choices = choose_queries(panel, seed=SEED)
        frozen.append(_FrozenCommittee(
            task_id, condition, panel, tuple(bucket.items()),
            tuple(choices[arm] for arm in BASELINE_ORDER),
        ))
    return tuple(frozen), digest(receipt_payloads)


def _rate(numerator: Fraction, denominator: int) -> Fraction | None:
    return numerator / denominator if denominator else None


def _score_committee(committee: _FrozenCommittee, exact_task: Mapping[str, Any]):
    """Attach the corresponding exact finite reference to already frozen choices."""
    obligations = exact_task["obligations"]
    if tuple(x for x, _ in obligations) != DOMAIN:
        raise ValueError("exact reference must cover the ordered finite domain")
    reference = dict(obligations)
    truth = tuple(reference[x] for x in committee.panel.inputs)
    rows = tuple(candidate.outputs for candidate in committee.panel.candidates)
    wrong = tuple(row for row in rows if row != truth)
    wrong_behaviors = tuple(dict.fromkeys(wrong))
    counts = dict(committee.counts)
    counts.update(
        distinct_behaviors=len(set(rows)),
        wrong_responses=len(wrong),
        wrong_behaviors=len(wrong_behaviors),
    )
    positions = {x: i for i, x in enumerate(committee.panel.inputs)}
    baselines = {}
    for choice in committee.choices:
        # Fractions from choose_queries are retained throughout scoring. The
        # sampled selected_input is disclosed but never used as an expectation.
        probabilities = {
            row: sum((
                probability for x, probability in choice.choice_distribution
                if row[positions[x]] != truth[positions[x]]
            ), Fraction(0))
            for row in wrong_behaviors
        }
        response_detections = sum((probabilities[row] for row in wrong), Fraction(0))
        behavior_detections = sum(probabilities.values(), Fraction(0))
        baselines[choice.baseline] = {
            "selected_input": choice.selected_input,
            "query_spend": choice.query_spend,
            "tied_inputs": choice.tied_inputs,
            "choice_distribution": tuple(
                {"input": x, "probability": probability}
                for x, probability in choice.choice_distribution
            ),
            "expected_wrong_response_detections": response_detections,
            "response_detection_rate": _rate(response_detections, len(wrong)),
            "expected_wrong_behavior_detections": behavior_detections,
            "behavior_detection_rate": _rate(behavior_detections, len(wrong_behaviors)),
            "minimum_wrong_detection_probability": min(probabilities.values(), default=None),
        }
    return {"task_id": committee.task_id, "counts": counts, "baselines": baselines}


def _aggregate(tasks):
    counts = {key: sum(task["counts"][key] for task in tasks) for key in tasks[0]["counts"]}
    counts.update(
        committees=len(tasks),
        nonempty_committees=sum(task["counts"]["sparse_passing_responses"] > 0 for task in tasks),
        empty_committees=sum(task["counts"]["sparse_passing_responses"] == 0 for task in tasks),
        unanimous_committees=sum(task["counts"]["distinct_behaviors"] == 1 for task in tasks),
        wrong_committees=sum(task["counts"]["wrong_responses"] > 0 for task in tasks),
    )
    baselines = {}
    for arm in BASELINE_ORDER:
        metrics = [task["baselines"][arm] for task in tasks]
        responses = sum((item["expected_wrong_response_detections"] for item in metrics), Fraction(0))
        behaviors = sum((item["expected_wrong_behavior_detections"] for item in metrics), Fraction(0))
        result = {
            "query_spend": sum(item["query_spend"] for item in metrics),
            "expected_wrong_response_detections": responses,
            "response_detection_rate": _rate(responses, counts["wrong_responses"]),
            "expected_wrong_behavior_detections": behaviors,
            "behavior_detection_rate": _rate(behaviors, counts["wrong_behaviors"]),
        }
        for source, destination in (
            ("response_detection_rate", "task_macro_response_detection_rate"),
            ("behavior_detection_rate", "task_macro_behavior_detection_rate"),
            ("minimum_wrong_detection_probability", "mean_committee_minimum_wrong_detection_probability"),
        ):
            values = [item[source] for item in metrics if item[source] is not None]
            result[destination] = _rate(sum(values, Fraction(0)), len(values))
        baselines[arm] = result
    return {"counts": counts, "baselines": baselines, "tasks": tasks}


def _json_value(value):
    if isinstance(value, Fraction):
        return {"numerator": value.numerator, "denominator": value.denominator}
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def replay_queries(receipts_dir: str | Path = DEFAULT_RECEIPTS) -> dict[str, Any]:
    """Validate the complete panel, freeze every committee, then score offline.

    The strict analyzer itself consults exact tasks for its existing audit.
    Its truth-dependent outcomes never enter query selection. Only sanitized
    counts, query inputs, probabilities, and digests leave this function.
    """
    validation = panel_analysis.analyze(receipts_dir, partial=False)
    jobs = plan(ROUTES)
    tasks = build_composed_tasks()
    sparse_tasks = {task["task_id"]: task for task in tasks if task["variant"] == "sparse"}
    if len(sparse_tasks) != 24 or len(QUERY_INPUTS) != 14 or digest(jobs) != validation["plan_sha256"]:
        raise ValueError("unexpected composed query replay plan")
    committees, receipts_sha256 = _freeze_committees(Path(receipts_dir), jobs, sparse_tasks)

    # Reference attachment begins only after every choose_queries call returns.
    exact_tasks = {task["task_id"]: task for task in tasks if task["variant"] == "exact"}
    by_condition = {}
    for condition in panel_analysis.CONDITIONS:
        scored = [
            _score_committee(committee, exact_tasks[committee.task_id.removesuffix("-sparse") + "-exact"])
            for committee in committees if committee.condition == condition
        ]
        aggregate = _aggregate(scored)
        aggregate["receipt_counts"] = {
            key: validation["by_condition"][condition][key] for key in _RECEIPT_COUNT_KEYS
        }
        by_condition[condition] = aggregate

    input_plan = {
        "domain_inputs": DOMAIN,
        "anchor_inputs": ANCHORS,
        "query_inputs": QUERY_INPUTS,
        "sparse_task_ids": sorted(sparse_tasks),
        "conditions": panel_analysis.CONDITIONS,
        "assigned_slots_per_committee": len(ROUTES),
        "baseline_order": BASELINE_ORDER,
        "selection_seed": SEED,
        "guarded_frontier_lambda": _json_value(FRONTIER_LAMBDA),
        "reference_source": "corresponding exact task obligations from build_composed_tasks",
        "reference_obligations_sha256": digest([
            (task_id, exact_tasks[task_id]["obligations"]) for task_id in sorted(exact_tasks)
        ]),
    }
    return _json_value({
        "experiment": "composed_query_replay_v1",
        "validation_mode": validation["mode"],
        "plan_sha256": validation["plan_sha256"],
        "receipts_sha256": receipts_sha256,
        "input_plan_sha256": digest(input_plan),
        "input_plan": input_plan,
        "receipt_counts": {key: validation["slots"][key] for key in _RECEIPT_COUNT_KEYS},
        "semantics": {
            "committee": "One sparse task and one condition, including empty committees.",
            "selection": "Existing choose_queries on all eligible response instances, with behavior-balanced MAX_GINI.",
            "budget": "Every nonempty committee spends one query per arm, including unanimous committees. Empty committees spend zero.",
            "ties": "Deterministic arms choose the smallest tied input. Guarded frontier uses uniform sampling when gain is zero.",
            "expectations": "Exact Fraction sums over frozen choice_distribution. Selected inputs are seeded samples for stochastic arms.",
            "wrong": "An eligible response differs from the first-party exact finite reference at any of the 14 non-anchor inputs.",
            "response_denominator": "All wrong sparse-passing response instances, retaining duplicate behaviors.",
            "behavior_denominator": "Wrong distinct behaviors deduplicated within each task-condition only, then summed across committees.",
            "task_macro": "Mean per-committee detection rate over wrong committees only, with equal committee weight.",
            "minimum_probability": "Mean across wrong committees of each committee's minimum wrong-response detection probability.",
            "undefined": "Rates and minimum probabilities are null when there are no wrong responses. Expected counts remain zero.",
            "count_partition": "Assigned slots equal service failure plus syntax failure plus evaluation failure plus sparse rejected plus sparse passing responses.",
            "receipt_counts": "Strict analyzer audit counts are reused. Per-task eligibility counts come from sparse verification and replay.",
        },
        "limitations": [
            "Bounded offline replay of an already recorded panel with at most five response instances per committee and one additional query per arm.",
            "Wrong and detected refer only to agreement with a first-party finite reference on this DSL domain. They do not establish real-world correctness.",
            "Task builders, finite references, and replay interpreters share a trust domain. Strict validation consults exact references before the separate reference-independent selection stage.",
            "Eligibility conditions on completed, parseable, sparse-passing responses. Service, syntax, evaluation failures, and sparse rejections are excluded from detection denominators and retained in counts.",
            "Shared unanimous errors can survive a query. Distributional expectations describe a hypothetical single query without any new model request.",
            "This descriptive replay supports no causal claims, provider rankings, or generalization beyond the recorded tasks and finite input plan.",
        ],
        "by_condition": by_condition,
    })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--receipts", type=Path, default=DEFAULT_RECEIPTS)
    parser.add_argument("--output", type=Path, help="write JSON to a new destination file instead of stdout")
    args = parser.parse_args(argv)
    try:
        report = replay_queries(args.receipts)
        serialized = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output is None:
            print(serialized, end="")
        else:
            # Output is a new artifact. Never replace an existing file, including
            # an input receipt or a symlink pointing at one.
            with args.output.open("x", encoding="utf-8") as destination:
                destination.write(serialized)
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        parser.error("offline replay failed validation or could not write a new output file")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
