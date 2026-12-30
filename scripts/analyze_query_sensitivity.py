#!/usr/bin/env python3
"""Offline post hoc sensitivity of first-party composed query committees.

Policies are frozen from sparse-passing examples responses before exact
authored-reference answers are attached. All results are exploratory and interim.
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, replace
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
import platform
import sys

ROOT = Path(__file__).resolve().parents[1]
for directory in (ROOT, ROOT / "src"):
    if str(directory) not in sys.path:
        sys.path.insert(0, str(directory))

from scripts.analyze_composed_replicates import (
    DEFAULT_ROOT, ORIGINAL_ROOT, QUERY_INPUTS, ROUTES,
    _jobs_for, _json_value, _load_panel,
)
from ucode.composed_contracts import build_composed_tasks
from ucode.contract_benchmark import digest
from ucode.query_baselines import Candidate, CandidatePanel, QueryChoice
from ucode.query_tradeoffs import (
    DEFAULT_LAMBDAS, analyze_choice, distinct_behavior_gini, freeze_lambda_frontier,
)


UNIFORM = "uniform"
DETERMINISTIC = "max_gini_deterministic"
DETERMINISTIC_FALLBACK = "max_gini_deterministic_uniform_fallback"
RANDOMIZED_TIES = "max_gini_randomized_ties"
SELECTION_SEED = 0
STATUSES = (
    "missing", "interrupted", "receipt_failure", "service_failure",
    "syntax_failure", "evaluation_failure", "sparse_rejected", "sparse_passing",
)
CODE_PATHS = (
    "scripts/analyze_query_sensitivity.py", "scripts/analyze_composed_replicates.py",
    "scripts/run_composed_replication.py", "scripts/composed_panel.py",
    "src/ucode/query_baselines.py", "src/ucode/query_tradeoffs.py",
    "src/ucode/composed_contracts.py", "src/ucode/contract_benchmark.py",
    "src/ucode/provider_registry.py",
)


def lambda_name(level: Fraction) -> str:
    return f"lambda_{level.numerator}_{level.denominator}"


GUARDED = lambda_name(Fraction(1, 2))
ARM_NAMES = (UNIFORM, DETERMINISTIC, DETERMINISTIC_FALLBACK, RANDOMIZED_TIES) + tuple(
    lambda_name(level) for level in DEFAULT_LAMBDAS
)


@dataclass(frozen=True)
class FrozenCommittee:
    task_id: str
    authored_family: str
    panel: CandidatePanel
    policies: tuple[tuple[str, Fraction, QueryChoice], ...]
    maximum_gain: Fraction
    maximizing_inputs: tuple[int, ...]


def freeze_committee(task_id: str, authored_family: str, panel: CandidatePanel) -> FrozenCommittee:
    """Accept predictions and task identity only, with no reference answers."""
    frontier = freeze_lambda_frontier(panel, seed=SELECTION_SEED)
    gains = distinct_behavior_gini(panel)
    maximum = max(gains.values(), default=Fraction(0))
    maximizers = tuple(x for x, gain in gains.items() if gain == maximum)
    uniform = replace(frontier.policies[-1].choice, baseline=UNIFORM)
    random_ties = replace(frontier.policies[0].choice, baseline=RANDOMIZED_TIES)
    if panel.inputs and panel.candidates:
        selected = min(maximizers)
        deterministic = QueryChoice(
            DETERMINISTIC, selected, 1, None, maximizers, ((selected, Fraction(1)),),
        )
    else:
        deterministic = QueryChoice(DETERMINISTIC, None, 0, None, ())
    fallback = replace(
        uniform if maximum == 0 else deterministic,
        baseline=DETERMINISTIC_FALLBACK,
    )
    policies = (
        (UNIFORM, Fraction(1), uniform),
        (DETERMINISTIC, Fraction(0), deterministic),
        (DETERMINISTIC_FALLBACK, Fraction(0), fallback),
        (RANDOMIZED_TIES, Fraction(0), random_ties),
    ) + tuple(
        (lambda_name(policy.exploration), policy.exploration,
         replace(policy.choice, baseline=lambda_name(policy.exploration)))
        for policy in frontier.policies
    )
    return FrozenCommittee(task_id, authored_family, panel, policies, maximum, maximizers)


def _ratio(numerator: Fraction, denominator: int) -> Fraction | None:
    return numerator / denominator if denominator else None


def _difference(left: Fraction | None, right: Fraction | None) -> Fraction | None:
    return left - right if left is not None and right is not None else None


def compare_arms(summary: dict, left: str, right: str) -> dict:
    """Differences use ratios of totals under shared error denominators."""
    a, b = summary["arms"][left], summary["arms"][right]
    result = {"left_arm": left, "right_arm": right}
    for unit in ("response", "behavior"):
        total = f"expected_wrong_{unit}_detections"
        rate = f"{unit}_detection_rate"
        result[f"{unit}_expected_detection_difference"] = a[total] - b[total]
        result[f"{unit}_rate_difference"] = _difference(a[rate], b[rate])
    return result


def score_committee(frozen: FrozenCommittee, truth: dict[int, int]) -> dict:
    """Attach authored reference answers to choices that are already frozen."""
    arms = {}
    detection = None
    for name, level, choice in frozen.policies:
        analysis = analyze_choice(frozen.panel, choice, truth=truth, exploration=level)
        detection = analysis.detection
        arms[name] = {
            "query_spend": analysis.query_spend,
            "distribution": [{"input": x, "probability": mass}
                             for x, mass in analysis.choice_distribution],
            "required_inspection_floor": analysis.required_inspection_floor,
            "inspection_floor": analysis.inspection_floor,
            "floor_satisfied": analysis.floor_satisfied,
            "expected_distinct_behavior_gini": analysis.expected_distinct_behavior_gini,
            "expected_wrong_response_detections": detection.expected_wrong_response_detections,
            "response_detection_rate": detection.response_detection_rate,
            "expected_wrong_behavior_detections": detection.expected_wrong_behavior_detections,
            "behavior_detection_rate": detection.behavior_detection_rate,
            "minimum_wrong_detection_probability": detection.minimum_wrong_detection_probability,
        }
    count = len(frozen.panel.candidates)
    diversity = len({candidate.outputs for candidate in frozen.panel.candidates})
    result = {
        "task_id": frozen.task_id,
        "authored_family": frozen.authored_family,
        "eligible_responses": count,
        "distinct_behaviors": diversity,
        "wrong_responses": detection.wrong_responses,
        "wrong_behaviors": detection.wrong_behaviors,
        "behavior_stratum": "empty" if not count else "unanimous" if diversity == 1 else "diverse",
        "unanimous": bool(count) and diversity == 1,
        "gain_zero": frozen.maximum_gain == 0 if count else None,
        "maximum_distinct_behavior_gini": frozen.maximum_gain,
        "maximizing_inputs": frozen.maximizing_inputs,
        "guarded_distribution_differs_from_uniform": (
            arms[GUARDED]["distribution"] != arms[UNIFORM]["distribution"]
        ),
        "arms": arms,
    }
    result["guarded_vs_uniform"] = compare_arms(result, GUARDED, UNIFORM)
    return result


def aggregate_tasks(tasks: list[dict]) -> dict:
    nonempty = [task for task in tasks if task["eligible_responses"]]
    counts = {
        "committees": len(tasks), "nonempty_committees": len(nonempty),
        "empty_committees": len(tasks) - len(nonempty),
        "unanimous_committees": sum(task["unanimous"] for task in tasks),
        "diverse_committees": sum(task["behavior_stratum"] == "diverse" for task in tasks),
        "wrong_committees": sum(task["wrong_responses"] > 0 for task in tasks),
        "correct_only_committees": sum(task["wrong_responses"] == 0 for task in nonempty),
        "eligible_responses": sum(task["eligible_responses"] for task in tasks),
        "distinct_behaviors": sum(task["distinct_behaviors"] for task in tasks),
        "wrong_responses": sum(task["wrong_responses"] for task in tasks),
        "wrong_behaviors": sum(task["wrong_behaviors"] for task in tasks),
        "gain_zero_nonempty_committees": sum(task["gain_zero"] is True for task in tasks),
        "guarded_distributions_different_from_uniform": sum(
            task["guarded_distribution_differs_from_uniform"] for task in tasks
        ),
    }
    arms = {}
    for name in ARM_NAMES:
        values = [task["arms"][name] for task in tasks]
        active = [task["arms"][name] for task in nonempty]
        response = sum((row["expected_wrong_response_detections"] for row in values), Fraction(0))
        behavior = sum((row["expected_wrong_behavior_detections"] for row in values), Fraction(0))
        arms[name] = {
            "query_spend": sum(row["query_spend"] for row in values),
            "expected_wrong_response_detections": response,
            "response_detection_rate": _ratio(response, counts["wrong_responses"]),
            "expected_wrong_behavior_detections": behavior,
            "behavior_detection_rate": _ratio(behavior, counts["wrong_behaviors"]),
            "expected_distinct_behavior_gini_sum": sum(
                (row["expected_distinct_behavior_gini"] for row in active), Fraction(0)
            ),
            "minimum_inspection_floor_nonempty": min(
                (row["inspection_floor"] for row in active), default=None,
            ),
        }
    result = {"counts": counts, "arms": arms}
    result["guarded_vs_uniform"] = compare_arms(result, GUARDED, UNIFORM)
    result["matched_lambda_floor_cost"] = []
    for level in DEFAULT_LAMBDAS:
        name = lambda_name(level)
        cost = compare_arms(result, RANDOMIZED_TIES, name)
        cost["lambda"] = level
        cost["expected_gini_cost"] = (
            arms[RANDOMIZED_TIES]["expected_distinct_behavior_gini_sum"]
            - arms[name]["expected_distinct_behavior_gini_sum"]
        )
        result["matched_lambda_floor_cost"].append(cost)
    result["tie_effect_with_matched_fallback"] = compare_arms(result, RANDOMIZED_TIES, DETERMINISTIC_FALLBACK)
    result["uniform_fallback_effect"] = compare_arms(result, DETERMINISTIC_FALLBACK, DETERMINISTIC)
    return result


def sensitivity_summary(tasks: list[dict]) -> dict:
    overall = aggregate_tasks(tasks)
    leave_out = []
    for family in sorted({task["authored_family"] for task in tasks}):
        retained = aggregate_tasks([task for task in tasks if task["authored_family"] != family])
        leave_out.append({
            "excluded_authored_family": family,
            "excluded_task_ids": [task["task_id"] for task in tasks if task["authored_family"] == family],
            "retained_counts": retained["counts"],
            "guarded_vs_uniform": retained["guarded_vs_uniform"],
            "uniform": retained["arms"][UNIFORM],
            "guarded": retained["arms"][GUARDED],
        })
    return {
        "aggregate": overall,
        "behavior_strata": {
            stratum: aggregate_tasks([task for task in tasks if task["behavior_stratum"] == stratum])
            for stratum in ("empty", "unanimous", "diverse")
        },
        "wrong_committee_strata": {
            stratum: aggregate_tasks([task for task in tasks
                                     if task["behavior_stratum"] == stratum and task["wrong_responses"]])
            for stratum in ("unanimous", "diverse")
        },
        "leave_one_family_out": leave_out,
        "nonzero_guarded_vs_uniform_task_ids": [
            task["task_id"] for task in tasks
            if task["guarded_vs_uniform"]["response_expected_detection_difference"] != 0
            or task["guarded_vs_uniform"]["behavior_expected_detection_difference"] != 0
        ],
    }


def partition_rows(rows: list[dict]) -> dict:
    counts = Counter(row["status"] for row in rows)
    if set(counts) - set(STATUSES):
        raise ValueError("unexpected sparse-evaluation outcome")
    return {
        "planned": len(rows), "recorded": sum(row["recorded"] for row in rows),
        "completed_responses": sum(counts[status] for status in (
            "syntax_failure", "evaluation_failure", "sparse_rejected", "sparse_passing",
        )),
        **{status: counts[status] for status in STATUSES},
    }


def _inventory(root: Path, jobs) -> dict:
    expected = {request_id + ".jsonl" for request_id, _, _ in jobs}
    if {path.name for path in root.glob("*.jsonl")} - expected:
        raise ValueError("panel contains unexpected receipt files")
    entries = []
    for request_id, _, _ in jobs:
        path = root / f"{request_id}.jsonl"
        if path.is_symlink():
            raise ValueError("receipt symlinks are not accepted")
        body = path.read_bytes() if path.exists() else None
        entries.append((request_id, sha256(body).hexdigest() if body is not None else None))
    return {"sha256": digest(entries), "present_files": sum(value is not None for _, value in entries)}


def _validated_jobs(root: Path, replicate: int):
    if replicate == 1:
        return _jobs_for(1), None, None
    manifest_bytes = (root / "replication-manifest.json").read_bytes()
    manifest = json.loads(manifest_bytes)
    if not isinstance(manifest, dict) or type(manifest.get("seed")) is not int:
        raise ValueError("replication manifest must record an integer plan seed")
    jobs = _jobs_for(replicate, seed=manifest["seed"])
    if (type(manifest.get("replicate")) is not int or manifest["replicate"] != replicate
            or type(manifest.get("task_count")) is not int or manifest["task_count"] != 24
            or type(manifest.get("slots")) is not int or manifest["slots"] != len(jobs)
            or manifest.get("routes") != list(ROUTES)
            or manifest.get("plan_sha256") != digest(jobs)
            or manifest.get("model_aliases_match_original_panel") is not True):
        raise ValueError("replication manifest failed identity or plan validation")
    return jobs, manifest["seed"], sha256(manifest_bytes).hexdigest()


def _code_hashes() -> dict[str, str]:
    return {name: sha256((ROOT / name).read_bytes()).hexdigest() for name in CODE_PATHS}


def analyze_sensitivity(*, original_root: Path = ORIGINAL_ROOT,
                        replication_root: Path = DEFAULT_ROOT, replicates=(1,)) -> dict:
    replicates = tuple(replicates)
    if (any(type(rep) is not int for rep in replicates)
            or replicates not in ((1,), (1, 2))):
        raise ValueError("replicates must be 1 or 1 2 in that order")
    code_hashes = _code_hashes()
    definitions = build_composed_tasks()
    sparse_tasks = {task["task_id"]: task for task in definitions if task["variant"] == "sparse"}
    if len(sparse_tasks) != 24:
        raise ValueError("expected 24 sparse task cases")
    rows, provenance = [], {}
    for rep in replicates:
        root = Path(original_root) if rep == 1 else Path(replication_root) / "rep02"
        jobs, seed, manifest_hash = _validated_jobs(root, rep)
        before = _inventory(root, jobs)
        loaded = _load_panel(root, rep, jobs, sparse_tasks)
        if before != _inventory(root, jobs):
            raise ValueError("receipt inventory changed during analysis")
        rows.extend(loaded)
        provenance[str(rep)] = {
            "plan_seed": seed, "plan_sha256": digest(jobs),
            "manifest_sha256": manifest_hash, "receipt_inventory": before,
        }

    examples = [row for row in rows if row["condition"] == "examples"]
    # Freeze every committee before accessing exact task obligations.
    frozen = tuple(
        freeze_committee(task_id, sparse_tasks[task_id]["group_id"], CandidatePanel(
            QUERY_INPUTS,
            tuple(Candidate(f"r{row['replicate']}-{row['request_id']}", row["sparse_outputs"])
                  for row in examples if row["task_id"] == task_id and row["sparse_proved"]
                  and row["status"] == "sparse_passing"),
        ))
        for task_id in sorted(sparse_tasks)
    )
    frozen_hash = digest(_json_value([
        (committee.task_id, tuple(candidate.outputs for candidate in committee.panel.candidates),
         tuple((name, choice.choice_distribution) for name, _, choice in committee.policies))
        for committee in frozen
    ]))
    exact_tasks = {task["task_id"]: task for task in definitions if task["variant"] == "exact"}
    if len(exact_tasks) != 24:
        raise ValueError("expected 24 exact task cases")
    tasks = []
    for committee in frozen:
        exact_id = committee.task_id.removesuffix("-sparse") + "-exact"
        reference = dict(exact_tasks[exact_id]["obligations"])
        scored = score_committee(committee, {x: reference[x] for x in QUERY_INPUTS})
        scored["assigned_examples"] = partition_rows([row for row in examples if row["task_id"] == committee.task_id])
        tasks.append(scored)
    summary = sensitivity_summary(tasks)
    if code_hashes != _code_hashes():
        raise ValueError("analysis dependencies changed during the run")
    return _json_value({
        "analysis_schema_version": 1,
        "experiment": "composed_query_sensitivity_posthoc_v1",
        "posthoc": True, "exploratory": True, "first_party": True, "interim": True,
        "replicates": replicates, "planned_draws": 3, "selection_condition": "examples",
        "grouping": "Provisional authored function-family labels with no authenticated lineage guarantee.",
        "reproducibility": {
            "python": platform.python_version(), "selection_seed": SELECTION_SEED,
            "replicate_inputs": provenance, "frozen_committees_sha256": frozen_hash,
            "sparse_tasks_sha256": digest(sparse_tasks),
            "exact_obligations_sha256": digest({task_id: task["obligations"] for task_id, task in exact_tasks.items()}),
            "code_sha256": code_hashes,
        },
        "assigned_slots": {
            "overall": partition_rows(rows),
            "by_replicate": {str(rep): partition_rows([row for row in rows if row["replicate"] == rep]) for rep in replicates},
            "by_condition": {condition: partition_rows([row for row in rows if row["condition"] == condition]) for condition in ("prose", "examples")},
            "by_route": {route: partition_rows([row for row in rows if row["route"] == route]) for route in ROUTES},
        },
        "policy_definitions": {
            "uniform": "Uniform over omitted inputs for every nonempty committee.",
            "max_gini_deterministic": "Smallest exact maximizing input, including zero-gain ties.",
            "max_gini_deterministic_uniform_fallback": "Smallest exact maximizing input with uniform fallback when maximum gain is zero.",
            "max_gini_randomized_ties": "Uniform over exact max-Gini inputs, with uniform fallback at zero gain.",
            "lambda_frontier": "Exact lambda/m floor plus residual mass uniform over the exact maximizers, with common uniform zero-gain fallback.",
            "lambdas": DEFAULT_LAMBDAS,
            "gain": "Gini over distinct behaviors, with integer-count rational ranking.",
            "budget": "Every nonempty committee spends one query per arm. Empty committees abstain.",
            "floor_cost_sign": "Randomized max-Gini expected detections minus lambda-arm expected detections. Negative cost means a detection benefit.",
            "rate_aggregation": "Ratios of summed expected detections to summed wrong-response or committee-local wrong-behavior counts.",
        },
        **summary, "tasks": tasks,
        "limitations": [
            "This post hoc exploratory interim analysis reuses first-party authored task cases and saved responses.",
            "Full authored-reference answers are attached after choices freeze and were not independently adjudicated.",
            "Examples-consistent reference mismatches need not violate the information supplied in that prompt package.",
            "Family deletion is descriptive sensitivity under provisional authored grouping. No inferential confidence intervals or p-values are computed.",
            "Conditional query-detection rates exclude failed and sparse-rejected responses, whose assigned-slot counts remain reported.",
            "Behavior counts are committee-local. Identical behaviors in different tasks count separately.",
            "Exact floor optimization concerns disagreement gain and supplies no empirical detection optimality guarantee.",
        ],
    })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, default=ORIGINAL_ROOT)
    parser.add_argument("--replications", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--replicates", type=int, nargs="+", choices=(1, 2), default=(1,))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.output.exists() or args.output.is_symlink():
            raise ValueError("output already exists")
        report = analyze_sensitivity(original_root=args.original, replication_root=args.replications,
                                     replicates=tuple(args.replicates))
        payload = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(payload)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.error("query sensitivity failed input validation or no-overwrite output creation")
    print(json.dumps({"output": str(args.output), "replicates": report["replicates"],
                      "counts": report["aggregate"]["counts"], "posthoc": True, "exploratory": True}, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
