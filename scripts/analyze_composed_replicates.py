#!/usr/bin/env python3
"""Audit paired prompt-panel draws and replay one-query policies offline.

The first draw is the existing 240-slot panel. Draws two and three are the
balanced randomized-order replications saved under ``runs/composed-replications``.
All three draws are required by default. Explicit subsets are labeled interim.
Selection uses only sparse-passing outputs from the examples condition. The
exact reference is attached after all committee query distributions are frozen.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from fractions import Fraction
import json
from pathlib import Path
import sys
from typing import Any

_ROOT = Path(__file__).resolve().parents[1]
for _path in (_ROOT, _ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from scripts.composed_panel import ROOT as ORIGINAL_ROOT, ROUTES, plan as original_plan
from scripts.run_composed_replication import DEFAULT_ROOT, replication_plan
from ucode.composed_contracts import build_composed_tasks
from ucode.contract_benchmark import ANCHORS, DOMAIN, digest, load_expression, replay, verify
from ucode.provider_registry import prompt_digest, read_jsonl
from ucode.query_baselines import BASELINE_ORDER, Candidate, CandidatePanel, choose_queries


QUERY_INPUTS = tuple(value for value in DOMAIN if value not in ANCHORS)
COUNT_KEYS = (
    "planned", "recorded", "completed_responses", "missing", "interrupted",
    "receipt_failure", "service_failure", "syntax_failure", "evaluation_failure",
    "sparse_rejected", "sparse_passing", "exact", "sparse_only", "neither",
)


def _assignment_parts(request_id: str, route: str, replicate: int):
    if replicate == 1:
        prefix = ""
    else:
        prefix = f"rep{replicate:02d}-"
    if not request_id.startswith(prefix):
        raise ValueError("request ID does not match its replication")
    body = request_id[len(prefix):]
    condition, rest = body.split("-", 1)
    if condition not in {"prose", "examples"} or not rest.endswith("-" + route):
        raise ValueError("request ID does not match its route or condition")
    task_id = rest.removesuffix("-" + route)
    return condition, task_id


def _jobs_for(replicate: int, seed: int | None = None):
    """Use the actual recorded seed, or the collector's per-draw default."""
    if type(replicate) is not int or replicate not in (1, 2, 3):
        raise ValueError("replicate must be 1, 2, or 3")
    if replicate == 1:
        return original_plan(ROUTES)
    return replication_plan(replicate, seed=seed)[0]


def _load_panel(root: Path, replicate: int, jobs, sparse_tasks):
    expected_names = {request_id + ".jsonl" for request_id, _, _ in jobs}
    extra = {path.name for path in root.glob("*.jsonl")} - expected_names
    if extra:
        raise ValueError("panel contains unexpected receipt files")
    loaded = []
    for request_id, route, prompt in jobs:
        condition, task_id = _assignment_parts(request_id, route, replicate)
        sparse_task = sparse_tasks[task_id]
        path = root / (request_id + ".jsonl")
        row = {
            "request_id": request_id,
            "route": route,
            "condition": condition,
            "task_id": task_id,
            "replicate": replicate,
            "status": "missing",
            "recorded": False,
            "sparse_proved": False,
            "sparse_outputs": None,
            "record": None,
            "expression": None,
        }
        if not path.exists():
            loaded.append(row)
            continue
        if path.stat().st_size == 0:
            row["status"] = "interrupted"
            loaded.append(row)
            continue
        try:
            records = read_jsonl(path)
        except (OSError, ValueError, TypeError):
            row["status"] = "receipt_failure"
            loaded.append(row)
            continue
        if len(records) != 1:
            row["status"] = "receipt_failure"
            loaded.append(row)
            continue
        record = records[0]
        if (record.request_id, record.provider_id, record.prompt_sha256) != (
            request_id, route, prompt_digest(prompt)
        ):
            raise ValueError("receipt identity or prompt digest mismatch")
        row["recorded"] = True
        row["record"] = record
        if record.status != "completed":
            row["status"] = "service_failure"
            loaded.append(row)
            continue
        row["status"] = "completed_responses"
        try:
            expression = load_expression(record.response_text)
        except (ValueError, RecursionError):
            row["status"] = "syntax_failure"
            loaded.append(row)
            continue
        try:
            sparse_evidence = verify(sparse_task, expression)
            if not replay(sparse_task, expression, sparse_evidence):
                raise ValueError("sparse proof replay failed")
        except (ValueError, TypeError, RecursionError):
            row["status"] = "evaluation_failure"
            loaded.append(row)
            continue
        row["sparse_proved"] = sparse_evidence["status"] == "proved"
        row["sparse_outputs"] = tuple(
            sparse_evidence["outputs"][x - DOMAIN[0]] for x in QUERY_INPUTS
        )
        row["expression"] = expression
        row["status"] = "sparse_passing" if row["sparse_proved"] else "sparse_rejected"
        loaded.append(row)
    return loaded


def _freeze_query_committees(loaded):
    """Freeze one cross-route committee per task from sparse outputs only."""
    grouped = defaultdict(list)
    for row in loaded:
        if row["condition"] == "examples":
            grouped[row["task_id"]].append(row)
    frozen = []
    for task_id in sorted(grouped):
        rows = grouped[task_id]
        candidates = tuple(
            Candidate(f"r{row['replicate']}-{row['request_id']}", row["sparse_outputs"])
            for row in rows if row["sparse_proved"]
        )
        panel = CandidatePanel(QUERY_INPUTS, candidates)
        choices = choose_queries(panel, seed=0)
        frozen.append((task_id, panel, choices))
    if len(frozen) != 24:
        raise ValueError("query replay did not form one cross-route committee per task")
    return tuple(frozen)


def _score_frozen_committees(frozen, exact_tasks):
    aggregate = {
        baseline: {
            "query_spend": 0,
            "expected_wrong_response_detections": Fraction(0),
            "expected_wrong_behavior_detections": Fraction(0),
            "minimum_probability_sum": Fraction(0),
            "wrong_committees_with_minimum": 0,
        }
        for baseline in BASELINE_ORDER
    }
    totals = Counter()
    for task_id, panel, choices in frozen:
        totals["committees"] += 1
        totals["eligible_responses"] += len(panel.candidates)
        exact_id = task_id.removesuffix("-sparse") + "-exact"
        reference = dict(exact_tasks[exact_id]["obligations"])
        truth = tuple(reference[x] for x in QUERY_INPUTS)
        rows = tuple(candidate.outputs for candidate in panel.candidates)
        wrong = tuple(row for row in rows if row != truth)
        wrong_behaviors = tuple(dict.fromkeys(wrong))
        totals["wrong_responses"] += len(wrong)
        totals["wrong_behaviors"] += len(wrong_behaviors)
        totals["wrong_committees"] += int(bool(wrong))
        totals["empty_committees"] += int(not rows)
        totals["unanimous_committees"] += int(bool(rows) and len(set(rows)) == 1)
        position = {x: index for index, x in enumerate(panel.inputs)}
        for baseline in BASELINE_ORDER:
            choice = choices[baseline]
            metrics = aggregate[baseline]
            metrics["query_spend"] += choice.query_spend
            probabilities = {
                behavior: sum((probability for x, probability in choice.choice_distribution
                               if behavior[position[x]] != truth[position[x]]), Fraction(0))
                for behavior in wrong_behaviors
            }
            metrics["expected_wrong_response_detections"] += sum(
                (probabilities[row] for row in wrong), Fraction(0)
            )
            metrics["expected_wrong_behavior_detections"] += sum(
                probabilities.values(), Fraction(0)
            )
            if probabilities:
                metrics["minimum_probability_sum"] += min(probabilities.values())
                metrics["wrong_committees_with_minimum"] += 1
    results = {}
    for baseline, values in aggregate.items():
        results[baseline] = {
            "query_spend": values["query_spend"],
            "expected_wrong_response_detections": values["expected_wrong_response_detections"],
            "response_detection_rate": (
                values["expected_wrong_response_detections"] / totals["wrong_responses"]
                if totals["wrong_responses"] else None
            ),
            "expected_wrong_behavior_detections": values["expected_wrong_behavior_detections"],
            "behavior_detection_rate": (
                values["expected_wrong_behavior_detections"] / totals["wrong_behaviors"]
                if totals["wrong_behaviors"] else None
            ),
            "mean_committee_minimum_wrong_detection_probability": (
                values["minimum_probability_sum"] / values["wrong_committees_with_minimum"]
                if values["wrong_committees_with_minimum"] else None
            ),
        }
    return {"counts": dict(totals), "baselines": results}


def _increment_partition(counts: Counter, row):
    counts["planned"] += 1
    eligibility_status = row["eligibility_status"]
    counts[eligibility_status] += 1
    if eligibility_status in {
        "completed_responses", "syntax_failure", "evaluation_failure",
        "sparse_rejected", "sparse_passing",
    }:
        counts["completed_responses"] += 1
    counts["recorded"] += int(row["recorded"])
    if eligibility_status == "sparse_passing":
        counts[row["outcome"]] += 1
    elif eligibility_status == "sparse_rejected":
        counts["neither"] += 1
    record = row["record"]
    if record is not None:
        for name in ("input_tokens", "output_tokens"):
            value = getattr(record, name)
            if value is not None:
                counts[name + "_reported_receipts"] += 1
                counts[name + "_total"] += value


def _json_value(value):
    if isinstance(value, Fraction):
        return {"numerator": value.numerator, "denominator": value.denominator}
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def analyze_panel(*, original_root: Path = ORIGINAL_ROOT,
                  replication_root: Path = DEFAULT_ROOT,
                  replicates=(1, 2, 3)) -> dict[str, Any]:
    replicates = tuple(replicates)
    if (not replicates
            or any(type(rep) is not int or rep not in (1, 2, 3) for rep in replicates)
            or len(set(replicates)) != len(replicates)):
        raise ValueError("replicates must be nonempty unique choices from 1, 2, 3")
    interim = len(replicates) < 3
    tasks = build_composed_tasks()
    sparse_tasks = {task["task_id"]: task for task in tasks if task["variant"] == "sparse"}
    exact_tasks = {task["task_id"]: task for task in tasks if task["variant"] == "exact"}
    if len(sparse_tasks) != 24 or len(exact_tasks) != 24:
        raise ValueError("unexpected composed task count")
    loaded = []
    plan_digests = {}
    roots = {1: original_root, 2: replication_root / "rep02", 3: replication_root / "rep03"}
    for replicate in replicates:
        root = roots[replicate]
        if replicate == 1:
            jobs = _jobs_for(1)
        else:
            manifest_path = root / "replication-manifest.json"
            if not manifest_path.is_file():
                raise ValueError("replication manifest is missing")
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if type(manifest.get("seed")) is not int:
                raise ValueError("replication manifest must record an integer plan seed")
            jobs = _jobs_for(replicate, seed=manifest["seed"])
            if manifest.get("plan_sha256") != digest(jobs):
                raise ValueError("replication plan digest mismatch")
            if manifest.get("model_aliases_match_original_panel") is not True:
                raise ValueError("model aliases were not matched to the first panel")
        plan_digests[str(replicate)] = digest(jobs)
        loaded.extend(_load_panel(root, replicate, jobs, sparse_tasks))

    # The selection path sees only sparse-passing behavior vectors.
    frozen = _freeze_query_committees(loaded)
    # Exact labels are attached only after every policy distribution is frozen.
    for row in loaded:
        if (row["status"] not in {"sparse_passing", "sparse_rejected"}
                or row["expression"] is None):
            continue
        exact_task_id = row["task_id"].removesuffix("-sparse") + "-exact"
        exact_evidence = verify(exact_tasks[exact_task_id], row["expression"])
        if not replay(exact_tasks[exact_task_id], row["expression"], exact_evidence):
            raise ValueError("exact proof replay failed")
        exact_pass = exact_evidence["status"] == "proved"
        if exact_pass:
            row["outcome"] = "exact"
        elif row["sparse_proved"]:
            row["outcome"] = "sparse_only"
        else:
            row["outcome"] = "neither"
        row["eligibility_status"] = row["status"]
        row["status"] = row["outcome"]
    for row in loaded:
        row.setdefault("eligibility_status", row["status"])

    by_condition = defaultdict(Counter)
    by_route = defaultdict(Counter)
    by_replicate = defaultdict(Counter)
    outcomes = {}
    model_ids = defaultdict(set)
    for row in loaded:
        _increment_partition(by_condition[row["condition"]], row)
        _increment_partition(by_route[row["route"]], row)
        _increment_partition(by_replicate[row["replicate"]], row)
        if row["record"] is not None:
            model_ids[row["route"]].add(row["record"].model_id)
        outcomes[row["replicate"], row["task_id"], row["route"], row["condition"]] = row["status"]

    pair_matrix = Counter()
    for replicate in replicates:
        for task_id in sparse_tasks:
            for route in ROUTES:
                prose = outcomes[replicate, task_id, route, "prose"]
                examples = outcomes[replicate, task_id, route, "examples"]
                pair_matrix[prose, examples] += 1
    repeat_pairs = Counter()
    repeat_identical = Counter()
    for task_id in sparse_tasks:
        for route in ROUTES:
            for condition in ("prose", "examples"):
                categories = tuple(outcomes[rep, task_id, route, condition] for rep in replicates)
                repeat_pairs[condition] += len(categories) * (len(categories) - 1) // 2
                repeat_identical[condition] += sum(
                    count * (count - 1) // 2 for count in Counter(categories).values()
                )
    repeatability = {
        condition: {
            "task_route_groups": len(sparse_tasks) * len(ROUTES),
            "pairwise_category_agreement": (
                Fraction(repeat_identical[condition], repeat_pairs[condition])
                if repeat_pairs[condition] else None
            ),
            "all_repeats_same_category": sum(
                len({outcomes[rep, task_id, route, condition] for rep in replicates}) == 1
                for task_id in sparse_tasks for route in ROUTES
            ),
        }
        for condition in ("prose", "examples")
    }
    query_replay = _score_frozen_committees(frozen, exact_tasks)
    all_counts = Counter()
    for counts in by_condition.values():
        all_counts.update(counts)
    return _json_value({
        "experiment": "composed_prompt_replication_query_replay_v1",
        "replicates": tuple(replicates),
        "interim": interim,
        "planned_slots": len(loaded),
        "task_parameter_cases": len(sparse_tasks),
        "task_families": len({task["group_id"] for task in sparse_tasks.values()}),
        "routes": ROUTES,
        "plan_sha256_by_replicate": plan_digests,
        "overall": dict(all_counts),
        "by_condition": {key: dict(value) for key, value in by_condition.items()},
        "by_route": {key: dict(value) for key, value in by_route.items()},
        "by_replicate": {str(key): dict(value) for key, value in by_replicate.items()},
        "model_id_alias_counts": {key: len(value) for key, value in model_ids.items()},
        "pairwise_prompt_package_outcomes": {
            f"{left}/{right}": count for (left, right), count in sorted(pair_matrix.items())
        },
        "repeatability": repeatability,
        "examples_condition_one_query_replay": query_replay,
        "selection_boundary": "All choices were frozen from examples-condition sparse-passing outputs before exact obligations were attached.",
        "limitations": [
            f"The {len(replicates)} selected draws use the same 24 first-party task-parameter cases and five unauthenticated route aliases.",
            "Prompt packages convey different amounts of specification information, so their difference is not a wording-only treatment.",
            "References and task requirements were not independently adjudicated. Results are diagnostic and do not estimate external software effectiveness.",
            "Service, syntax, and evaluation failures remain in assigned-slot accounting and outside conditional query-detection denominators.",
            "Exact query expectations concern the recorded candidate committees and finite DSL inputs only.",
        ] + (["Interim analysis includes fewer than the three planned draws."] if interim else []),
    })


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--original", type=Path, default=ORIGINAL_ROOT)
    parser.add_argument("--replications", type=Path, default=DEFAULT_ROOT)
    parser.add_argument("--replicates", type=int, nargs="+", choices=(1, 2, 3),
                        default=(1, 2, 3),
                        help="distinct draws to analyze (default: 1 2 3), subsets are flagged interim")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = analyze_panel(original_root=args.original,
                               replication_root=args.replications,
                               replicates=tuple(args.replicates))
        serialized = json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n"
        if args.output:
            with args.output.open("x", encoding="utf-8") as handle:
                handle.write(serialized)
        else:
            print(serialized, end="")
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        parser.error("panel replay failed validation or analysis")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
