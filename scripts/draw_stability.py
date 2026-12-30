#!/usr/bin/env python3
"""Retrospective one-query detection on the two saved examples draws and their pool."""
from __future__ import annotations

import argparse
from fractions import Fraction
import os
from pathlib import Path
import sys

if __package__:
    from . import replay_query_behavior_snapshot as replay
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import replay_query_behavior_snapshot as replay


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "runs/query-behavior-snapshots/composed-rep01-rep02-v1.json"
# Empty and malformed digests fail validation before the local file is read.
FILE_SHA256 = os.environ.get("UCODE_SNAPSHOT_SHA256", "")
OUTPUT = ROOT / "dist/study/draw_stability.json"
GROUPS = {"draw_1": (1,), "draw_2": (2,), "pooled": (1, 2)}
UNIFORM = "uniform"
TIED = "max_gini_randomized_ties"
HALF = "half_uniform"
UNITS = ("response", "behavior")


def freeze_committees(selection):
    """Rebuild each committee from examples slots alone, before attaching truth."""
    vectors = {r["candidate_id"]: tuple(r["outputs"]) for r in selection["vectors"]}
    frozen = {}
    for name, draws in GROUPS.items():
        frozen[name] = []
        for task_id in replay.TASK_IDS:
            slots = [s for s in selection["slots"] if s["condition"] == "examples"
                     and s["replicate"] in draws and s["task_id"] == task_id]
            rows = tuple(vectors[s["candidate_id"]] for s in slots
                         if s["status"] == "sparse_passing")
            choices = replay._independent_choices(rows, replay.QUERY_INPUTS, selection["selection_seed"])
            # Use the whole distinct-behavior maximizing set, including zero-gain ties.
            ties = next(c["tied_inputs"] for c in choices if c["baseline"] == "max_gini_disagreement")
            frozen[name].append((task_id, replay._slot_counts(slots), rows, ties))
    return frozen


def expected_detections(wrong, truth, ties):
    """Average the number exposed by a single input over each exact distribution."""
    exposed = {x: sum(row[i] != truth[i] for row in wrong)
               for i, x in enumerate(replay.QUERY_INPUTS)}
    uniform = Fraction(sum(exposed.values()), len(exposed))
    tied = Fraction(sum(exposed[x] for x in ties), len(ties)) if ties else Fraction(0)
    return {UNIFORM: uniform, TIED: tied, HALF: (uniform + tied) / 2}


def metrics(counts, totals):
    arms = {name: {} for name in (UNIFORM, TIED, HALF)}
    effects = {name: {} for name in (TIED, HALF)}
    for unit, values in totals.items():
        denominator = counts[f"wrong_{unit}s"]
        for name, expected in values.items():
            arms[name][f"expected_wrong_{unit}_detections"] = expected
            arms[name][f"{unit}_detection_rate"] = expected / denominator if denominator else None
            if name != UNIFORM:
                delta = expected - values[UNIFORM]
                effects[name][f"{unit}_expected_detection_difference"] = delta
                effects[name][f"{unit}_rate_difference"] = delta / denominator if denominator else None
    return {"counts": counts, "arms": arms, "effects_vs_uniform": effects}


def score_task(task_id, slot_counts, rows, ties, truth):
    wrong = tuple(row for row in rows if row != truth)
    behaviors = set(wrong)
    counts = dict(slot_counts, distinct_behaviors=len(set(rows)), exact_responses=len(rows) - len(wrong),
                  wrong_responses=len(wrong), wrong_behaviors=len(behaviors),
                  query_spend_per_arm=int(bool(rows)))
    totals = {"response": expected_detections(wrong, truth, ties),
              "behavior": expected_detections(behaviors, truth, ties)}
    return {"task_id": task_id, "maximizing_inputs": ties, **metrics(counts, totals)}


def aggregate(tasks):
    """Compute ratios of sums, preserving response multiplicity within each task."""
    counts = {key: sum(t["counts"][key] for t in tasks) for key in tasks[0]["counts"]}
    counts.update(
        committees=len(tasks),
        empty_committees=sum(t["counts"]["distinct_behaviors"] == 0 for t in tasks),
        unanimous_committees=sum(t["counts"]["distinct_behaviors"] == 1 for t in tasks),
        diverse_committees=sum(t["counts"]["distinct_behaviors"] > 1 for t in tasks),
        wrong_committees=sum(t["counts"]["wrong_responses"] > 0 for t in tasks),
    )
    totals = {
        unit: {arm: sum(t["arms"][arm][f"expected_wrong_{unit}_detections"] for t in tasks)
               for arm in (UNIFORM, TIED, HALF)}
        for unit in UNITS
    }
    return metrics(counts, totals)


def summarize(tasks):
    omissions = []
    for omitted in tasks:
        retained = aggregate([t for t in tasks if t["task_id"] != omitted["task_id"]])
        omissions.append({
            "excluded_task_id": omitted["task_id"],
            "wrong_responses": retained["counts"]["wrong_responses"],
            "wrong_behaviors": retained["counts"]["wrong_behaviors"],
            "effects_vs_uniform": retained["effects_vs_uniform"],
        })
    robustness = {}
    for arm in (TIED, HALF):
        robustness[arm] = {}
        for unit in UNITS:
            key = f"{unit}_rate_difference"
            rates = {r["excluded_task_id"]: r["effects_vs_uniform"][arm][key] for r in omissions}
            defined = [x for x in rates.values() if x is not None]
            robustness[arm][unit] = {
                "nonzero_effect_task_ids": [
                    t["task_id"] for t in tasks if t["effects_vs_uniform"][arm][key] not in (None, 0)
                ],
                "minimum_rate_difference": min(defined, default=None),
                "maximum_rate_difference": max(defined, default=None),
                "nonpositive_after_omitting": [k for k, x in rates.items() if x is not None and x <= 0],
                "undefined_after_omitting": [k for k, x in rates.items() if x is None],
            }
    return {"aggregate": aggregate(tasks), "tasks": tasks,
            "leave_one_task_out": omissions, "robustness": robustness}


def analyze(path=SNAPSHOT):
    snapshot = replay.load_snapshot(path, expected_sha256=FILE_SHA256)
    replay.validate_snapshot(snapshot)
    committees = freeze_committees(snapshot["selection"])
    truth = {r["task_id"]: tuple(r["outputs"][replay.DOMAIN.index(x)] for x in replay.QUERY_INPUTS)
             for r in snapshot["reference_labels"]["tasks"]}
    groups = {}
    for name, frozen in committees.items():
        tasks = [score_task(task_id, counts, rows, ties, truth[task_id])
                 for task_id, counts, rows, ties in frozen]
        groups[name] = {"replicates": GROUPS[name], **summarize(tasks)}
    return {
        "experiment": "draw_stability_v1",
        "retrospective": True,
        "shared_oracles": True,
        "condition": "examples",
        "snapshot_file_sha256": FILE_SHA256,
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "query_inputs": replay.QUERY_INPUTS,
        "policies": {
            UNIFORM: "Uniform over all free inputs.",
            TIED: "Uniform over all distinct-behavior Gini maximizers, including zero-gain ties.",
            HALF: "Equal mixture of uniform and randomized max-Gini.",
        },
        "method": {
            "budget": "One query per nonempty sparse-passing committee, zero otherwise.",
            "pooling": "Combine both draws per task before deduplicating behaviors and selecting inputs.",
            "rates": "Expected detections divided by wrong eligible responses or within-task behaviors.",
            "effects": "Arm minus uniform. A zero error denominator gives a null rate and rate difference.",
            "robustness": "Drop one task at a time and recompute ratios of retained totals.",
            "scope": "Descriptive only. The draws share tasks and oracles. The pool reuses both draws.",
        },
        "groups": groups,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="compare the saved report byte for byte")
    args = parser.parse_args(argv)
    try:
        data = replay.serialize(replay._json_value(analyze())).encode("utf-8")
        if args.check:
            if OUTPUT.read_bytes() != data:
                parser.error("saved draw stability report differs from recomputation")
        else:
            OUTPUT.parent.mkdir(parents=True, exist_ok=True)
            with OUTPUT.open("xb") as handle:
                handle.write(data)
    except FileExistsError:
        parser.error("report already exists, use --check to verify it")
    except (OSError, ValueError):
        parser.error("could not validate the numeric snapshot or access the report")
    print("Verified" if args.check else "Created", OUTPUT.relative_to(ROOT))


if __name__ == "__main__":
    main()
