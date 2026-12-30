"""Matched one-query comparisons. Run with python -m scripts.vote_baselines."""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
import json
from math import prod
import os
from pathlib import Path

from scripts import replay_query_behavior_snapshot as replay
from scripts import run_reference_inclusion as inclusion


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = Path("runs/query-behavior-snapshots/composed-rep01-rep02-v1.json")
# Empty and malformed digests fail validation before the local file is read.
FILE_SHA256 = os.environ.get("UCODE_SNAPSHOT_SHA256", "")
OUTPUT = ROOT / "dist/study/vote_baselines.json"
POLICIES = ("uniform", "least_confidence", "shannon_vote_entropy", "gini")


def _costs(column):
    """At fixed n, maximizing each uncertainty is minimizing an integer cost.

    In particular H = log(n) - log(product(c**c))/n for vote counts c.
    Distinct count partitions can give exactly the same product.
    """
    counts = Counter(column).values()
    return max(counts), prod(c**c for c in counts), sum(c * c for c in counts)


def freeze_choices(rows):
    """Return positions with equal query probability under each policy."""
    voters = set(rows)
    if not voters:
        return {policy: () for policy in POLICIES}
    costs = [_costs(column) for column in zip(*voters, strict=True)]
    if not costs:
        raise ValueError("nonempty committees need at least one query input")
    choices = {"uniform": tuple(range(len(costs)))}
    for policy, values in zip(POLICIES[1:], zip(*costs), strict=True):
        best = min(values)
        choices[policy] = tuple(i for i, value in enumerate(values) if value == best)
    return choices


def _score(frozen, labels, *, distinct):
    """Pool detections over wrong rows. Compute a separate ceiling per metric."""
    totals = {policy: Fraction() for policy in POLICIES}
    wrong_count = ceiling = 0
    for key, (rows, choices) in frozen.items():
        truth = labels[key]
        scored = set(rows) if distinct else rows
        wrong = [row for row in scored if row != truth]
        if not wrong:
            continue
        wrong_count += len(wrong)
        hits = [sum(y != expected for y in column)
                for column, expected in zip(zip(*wrong), truth, strict=True)]
        ceiling += max(hits)
        for policy, ties in choices.items():
            totals[policy] += Fraction(sum(hits[i] for i in ties), len(ties))
    totals["oracle_ceiling"] = Fraction(ceiling)
    return {
        "wrong": wrong_count,
        "expected_detections": {name: str(value) for name, value in totals.items()},
        "detection_rate": {name: str(value / wrong_count) if wrong_count else None
                           for name, value in totals.items()},
    }


def summarize(frozen, labels, *, responses=False, inputs=None):
    widths = [len(set(rows)) for rows, _ in frozen.values()]
    result = {
        "committees": len(widths),
        "query_spend_per_policy": sum(width > 0 for width in widths),
        "unanimous_committees": widths.count(1),
        "max_distinct_voters": max(widths, default=0),
        "committees_with_different_ties_from_gini": {
            name: sum(law[name] != law["gini"] for _, law in frozen.values())
            for name in POLICIES if name != "gini"
        },
        "behaviors": _score(frozen, labels, distinct=True),
    }
    if responses:
        result["responses"] = _score(frozen, labels, distinct=False)
    if inputs is not None:
        result["vote_rule_disagreements"] = {
            key: {name: [inputs[i] for i in law[name]] for name in POLICIES[1:]}
            for key, (_, law) in frozen.items()
            if any(law[name] != law["gini"] for name in POLICIES[1:])
        }
    return result


def mutation_panels():
    """Match inclusion.mutation_panels, which exposes only its final scores."""
    absent, present, labels = {}, {}, {}
    positions = [inclusion.DOMAIN.index(x) for x in replay.QUERY_INPUTS]
    for intent in inclusion.run_composed_control()["intent_results"]:
        survivors = [r for r in intent["behavior_classes"] if r["passes_sparse_task"]]
        if len(survivors) == 1:
            continue
        key = intent["task_ids"]["sparse"]
        rows = tuple(tuple(r["output_vector_by_domain_order"][i] for i in positions)
                     for r in survivors)
        present[key] = rows, freeze_choices(rows)
        # Only the construction of the paired control needs the reference flag.
        reference, = (i for i, r in enumerate(survivors) if r["reference_equivalent"])
        wrong = rows[:reference] + rows[reference + 1:]
        absent[key] = wrong, freeze_choices(wrong)
        labels[key] = rows[reference]
    return {"absent": summarize(absent, labels, inputs=replay.QUERY_INPUTS),
            "present": summarize(present, labels, inputs=replay.QUERY_INPUTS)}


def hosted_panels():
    snapshot = replay.load_snapshot(ROOT / SNAPSHOT, expected_sha256=FILE_SHA256)
    replay.validate_snapshot(snapshot)
    groups = {"original-examples": {}, "pooled-examples": {}}
    for group, task, condition, _, rows in replay.committee_rows(snapshot["selection"]):
        if condition == "examples":
            groups[group][task] = rows, freeze_choices(rows)

    positions = [replay.DOMAIN.index(x) for x in replay.QUERY_INPUTS]
    labels = {task["task_id"]: tuple(task["outputs"][i] for i in positions)
              for task in snapshot["reference_labels"]["tasks"]}
    return {group: summarize(panels, labels, responses=True, inputs=replay.QUERY_INPUTS)
            for group, panels in groups.items()}


def run():
    return {
        "experiment": "vote_baselines_v1",
        "snapshot": str(SNAPSHOT),
        "snapshot_file_sha256": FILE_SHA256,
        "query_inputs": list(replay.QUERY_INPUTS),
        "method": {
            "voting": "One vote per distinct sparse-passing vector within each committee.",
            "query": "One query per nonempty committee. Uniform over all maximizers, including zero gain.",
            "scoring": "Exact expectations pooled over wrong behaviors or duplicate-preserving wrong responses.",
            "oracle_ceiling": "After selection, sum the largest hit count per committee separately for each metric.",
            "mutation": "Same wrong survivors with the reference voter absent or present once.",
            "hosted": "Retrospective examples only. Pooled includes the original draw. No reference inserted.",
        },
        "mutation": mutation_panels(),
        "hosted": hosted_panels(),
    }


if __name__ == "__main__":
    report = run()
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT}")
