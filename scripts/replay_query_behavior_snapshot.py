#!/usr/bin/env python3
"""Validate and replay a bounded numeric snapshot using only the standard library.

This file can be copied into an empty directory and run with Python 3.10+.
It imports no project code and reads only the explicitly supplied snapshot.
Internal digests detect inconsistency. An externally recorded file SHA256 is
needed to authenticate a particular published snapshot against replacement.
"""
from __future__ import annotations

import argparse
from collections import Counter
from fractions import Fraction
from hashlib import sha256
import json
from pathlib import Path
from random import Random


SCHEMA = "query_behavior_snapshot_v1"
MAX_BYTES = 2_000_000
MAX_ABS_OUTPUT = 1 << 192
MAX_NODES = 100_000
DOMAIN = tuple(range(-8, 9))
ANCHORS = (-8, 0, 8)
QUERY_INPUTS = tuple(x for x in DOMAIN if x not in ANCHORS)
TASK_IDS = tuple(f"t{i:02d}" for i in range(1, 25))
CONDITIONS = ("prose", "examples")
BASELINES = (
    "uniform_random", "max_gini_disagreement", "frequency_weighted_disagreement",
    "greedy_pair_coverage", "fixed_smallest_free_input", "guarded_frontier_lambda_0_5",
)
STATUSES = ("service_failure", "syntax_failure", "evaluation_failure",
            "sparse_rejected", "sparse_passing")
HASHED_SECTIONS = ("provenance", "selection", "frozen_choices", "reference_labels", "accounting")
SOURCE_KEYS = (
    "strict_analyzer", "replicate_analyzer", "original_replay", "selector",
    "task_builder", "finite_verifier", "receipt_schema", "original_plan",
    "replicate_plan", "exporter", "offline_replay",
)
COUNT_KEYS = (
    "planned", "recorded", "completed_responses", "missing", "interrupted",
    "receipt_failure", *STATUSES, "exact", "sparse_only", "neither",
)
RECEIPT_KEYS = (
    "planned", "recorded", "completed_responses", "missing", "incomplete",
    "service_failure", "syntax_failure", "evaluation_failure", "exact", "sparse_only", "neither",
)


def _require(condition):
    if not condition:
        raise ValueError("snapshot failed bounded schema or consistency validation")


def _keys(value, expected):
    _require(type(value) is dict and set(value) == set(expected))


def _integer(value, low, high):
    _require(type(value) is int and low <= value <= high)
    return value


def _list(value, size):
    _require(type(value) is list and len(value) == size)


def _sha(value):
    _require(type(value) is str and len(value) == 64
             and all(c in "0123456789abcdef" for c in value))


def _bounded_tree(value):
    remaining = MAX_NODES

    def walk(item, depth):
        nonlocal remaining
        remaining -= 1
        _require(remaining >= 0 and depth <= 16)
        if type(item) is dict:
            _require(len(item) <= 480)
            for key, child in item.items():
                _require(type(key) is str and len(key) <= 96)
                walk(child, depth + 1)
        elif type(item) is list:
            _require(len(item) <= 480)
            for child in item:
                walk(child, depth + 1)
        elif type(item) is str:
            _require(len(item) <= 96)
        elif type(item) is int:
            _integer(item, -MAX_ABS_OUTPUT, MAX_ABS_OUTPUT)
        else:
            _require(item is None or type(item) is bool)
    walk(value, 0)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                             allow_nan=False).encode("utf-8")).hexdigest()


def serialize(value):
    _bounded_tree(value)
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        _require(key not in result)
        result[key] = value
    return result


def _parse_integer(text):
    _require(len(text.lstrip("-")) <= 60)
    return _integer(int(text), -MAX_ABS_OUTPUT, MAX_ABS_OUTPUT)


def _reject_number(text):
    raise ValueError("snapshot numbers must be bounded integers")


def loads_snapshot(text):
    _require(type(text) is str and len(text.encode("utf-8")) <= MAX_BYTES)
    try:
        value = json.loads(text, object_pairs_hook=_unique_object,
                           parse_int=_parse_integer, parse_float=_reject_number,
                           parse_constant=_reject_number)
        _bounded_tree(value)
    except (RecursionError, OverflowError) as error:
        raise ValueError("snapshot exceeds finite parsing bounds") from error
    return value


def load_snapshot(path, *, expected_sha256=None):
    if expected_sha256 is not None:
        _sha(expected_sha256)
    with Path(path).open("rb") as handle:
        payload = handle.read(MAX_BYTES + 1)
    _require(len(payload) <= MAX_BYTES)
    if expected_sha256 is not None:
        _require(sha256(payload).hexdigest() == expected_sha256)
    return loads_snapshot(payload.decode("utf-8"))


def _fraction_json(value):
    return {"numerator": value.numerator, "denominator": value.denominator}


def _json_value(value):
    if isinstance(value, Fraction):
        return _fraction_json(value)
    if isinstance(value, dict):
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json_value(item) for item in value]
    return value


def _read_probability(value):
    _keys(value, ("numerator", "denominator"))
    numerator = _integer(value["numerator"], 1, 392)
    denominator = _integer(value["denominator"], 1, 392)
    fraction = Fraction(numerator, denominator)
    _require(fraction <= 1 and _fraction_json(fraction) == value)
    return fraction


def _validate_selection(selection):
    _keys(selection, ("domain_inputs", "anchor_inputs", "query_inputs", "replicates",
                      "task_ids", "conditions", "assigned_slots_per_committee",
                      "baseline_order", "selection_seed", "slots", "vectors"))
    for name, expected in (("domain_inputs", DOMAIN), ("anchor_inputs", ANCHORS),
                           ("query_inputs", QUERY_INPUTS), ("replicates", (1, 2))):
        _list(selection[name], len(expected))
        _require(all(type(x) is int for x in selection[name]))
        _require(tuple(selection[name]) == expected)
    _require(selection["task_ids"] == list(TASK_IDS))
    _require(selection["conditions"] == list(CONDITIONS))
    _require(selection["baseline_order"] == list(BASELINES))
    _integer(selection["assigned_slots_per_committee"], 5, 5)
    _integer(selection["selection_seed"], 0, 0)
    _list(selection["slots"], 480)
    expected_slots = [
        (replicate, task_id, condition, slot)
        for replicate in (1, 2) for task_id in TASK_IDS
        for condition in CONDITIONS for slot in range(1, 6)
    ]
    eligible_ids = []
    for row, (replicate, task_id, condition, slot) in zip(selection["slots"], expected_slots):
        _keys(row, ("candidate_id", "task_id", "task_condition_id", "condition",
                    "replicate", "slot", "status"))
        _integer(row["replicate"], 1, 2)
        _integer(row["slot"], 1, 5)
        _require((row["replicate"], row["task_id"], row["condition"], row["slot"])
                 == (replicate, task_id, condition, slot))
        _require(row["task_condition_id"] == f"{task_id}-{condition}")
        _require(row["candidate_id"] == f"r{replicate:02d}-{task_id}-{condition}-s{slot:02d}")
        _require(row["status"] in STATUSES)
        if row["status"] == "sparse_passing":
            eligible_ids.append(row["candidate_id"])
    _list(selection["vectors"], len(eligible_ids))
    for row, candidate_id in zip(selection["vectors"], eligible_ids):
        _keys(row, ("candidate_id", "outputs"))
        _require(row["candidate_id"] == candidate_id)
        _list(row["outputs"], len(QUERY_INPUTS))
        for output in row["outputs"]:
            _integer(output, -MAX_ABS_OUTPUT, MAX_ABS_OUTPUT)


def _choice(baseline, selected, ties, distribution, spend=1):
    return {
        "baseline": baseline, "selected_input": selected, "query_spend": spend,
        "tied_inputs": list(ties), "choice_distribution": [
            {"input": x, "probability": _fraction_json(p)} for x, p in distribution],
    }


def _independent_choices(rows, inputs, seed):
    """Independently implement the six documented finite selection policies."""
    if not rows:
        return [_choice(arm, None, (), (), 0) for arm in BASELINES]
    distinct = tuple(dict.fromkeys(rows))

    def gini(values):
        counts = Counter(values)
        n = len(values)
        return Fraction(n * n - sum(v * v for v in counts.values()), n * n)

    balanced = {x: gini(tuple(row[i] for row in distinct)) for i, x in enumerate(inputs)}
    weighted = {x: gini(tuple(row[i] for row in rows)) for i, x in enumerate(inputs)}
    pairs = {
        x: sum(rows[a][i] != rows[b][i] for a in range(len(rows)) for b in range(a))
        for i, x in enumerate(inputs)
    }

    def ties(scores):
        best = max(scores.values())
        return tuple(x for x in inputs if scores[x] == best)

    balanced_ties, weighted_ties, pair_ties = ties(balanced), ties(weighted), ties(pairs)
    uniform = tuple((x, Fraction(1, len(inputs))) for x in inputs)
    guarded = tuple(
        (x, Fraction(1, 2 * len(inputs)) + (
            Fraction(1, 2 * len(balanced_ties)) if x in balanced_ties else 0))
        for x in inputs
    ) if max(balanced.values()) else uniform
    random_input = Random(seed).choice(inputs)
    guarded_input = Random(seed).choices(inputs, weights=[p for _, p in guarded], k=1)[0]
    return [
        _choice(BASELINES[0], random_input, (random_input,), uniform),
        _choice(BASELINES[1], balanced_ties[0], balanced_ties, ((balanced_ties[0], Fraction(1)),)),
        _choice(BASELINES[2], weighted_ties[0], weighted_ties, ((weighted_ties[0], Fraction(1)),)),
        _choice(BASELINES[3], pair_ties[0], pair_ties, ((pair_ties[0], Fraction(1)),)),
        _choice(BASELINES[4], inputs[0], (inputs[0],), ((inputs[0], Fraction(1)),)),
        _choice(BASELINES[5], guarded_input, balanced_ties, guarded),
    ]


def committee_rows(selection):
    vectors = {row["candidate_id"]: tuple(row["outputs"]) for row in selection["vectors"]}
    for group, condition, replicates in (
        ("original-prose", "prose", (1,)),
        ("original-examples", "examples", (1,)),
        ("pooled-examples", "examples", (1, 2)),
    ):
        for task_id in TASK_IDS:
            slots = [row for row in selection["slots"] if row["task_id"] == task_id
                     and row["condition"] == condition and row["replicate"] in replicates]
            rows = tuple(vectors[row["candidate_id"]] for row in slots
                         if row["status"] == "sparse_passing")
            yield group, task_id, condition, slots, rows


def freeze_choices(selection):
    """Pure selection stage. Its only argument contains no exact references."""
    return [
        {"group_id": group, "task_condition_id": f"{task_id}-{condition}",
         "choices": _independent_choices(rows, QUERY_INPUTS, selection["selection_seed"])}
        for group, task_id, condition, _, rows in committee_rows(selection)
    ]


def _validate_choices(frozen):
    _list(frozen, 72)
    for committee in frozen:
        _keys(committee, ("group_id", "task_condition_id", "choices"))
        _list(committee["choices"], len(BASELINES))
        for choice, arm in zip(committee["choices"], BASELINES):
            _keys(choice, ("baseline", "selected_input", "query_spend", "tied_inputs",
                           "choice_distribution"))
            _require(choice["baseline"] == arm)
            spend = _integer(choice["query_spend"], 0, 1)
            selected = choice["selected_input"]
            if spend:
                _integer(selected, min(QUERY_INPUTS), max(QUERY_INPUTS))
                _require(selected in QUERY_INPUTS)
            else:
                _require(selected is None)
            ties = choice["tied_inputs"]
            _require(type(ties) is list and len(ties) <= len(QUERY_INPUTS))
            _require(all(type(x) is int and x in QUERY_INPUTS for x in ties))
            _require(ties == sorted(set(ties)))
            distribution = choice["choice_distribution"]
            _require(type(distribution) is list and len(distribution) <= len(QUERY_INPUTS))
            inputs, mass = [], Fraction(0)
            for row in distribution:
                _keys(row, ("input", "probability"))
                x = row["input"]
                _require(type(x) is int and x in QUERY_INPUTS)
                inputs.append(x)
                mass += _read_probability(row["probability"])
            _require(inputs == sorted(set(inputs)) and mass == spend)
            _require((spend and selected in inputs) or (not spend and not ties))


def _validate_references(selection, references):
    _keys(references, ("domain_inputs", "tasks", "slot_outcomes"))
    _list(references["domain_inputs"], len(DOMAIN))
    _require(all(type(x) is int for x in references["domain_inputs"]))
    _require(tuple(references["domain_inputs"]) == DOMAIN)
    _list(references["tasks"], len(TASK_IDS))
    truth = {}
    for row, task_id in zip(references["tasks"], TASK_IDS):
        _keys(row, ("task_id", "outputs"))
        _require(row["task_id"] == task_id)
        _list(row["outputs"], len(DOMAIN))
        for value in row["outputs"]:
            _integer(value, -MAX_ABS_OUTPUT, MAX_ABS_OUTPUT)
        truth[task_id] = tuple(row["outputs"][DOMAIN.index(x)] for x in QUERY_INPUTS)
    evaluated = [row for row in selection["slots"]
                 if row["status"] in ("sparse_passing", "sparse_rejected")]
    _list(references["slot_outcomes"], len(evaluated))
    vectors = {row["candidate_id"]: tuple(row["outputs"]) for row in selection["vectors"]}
    for outcome, slot in zip(references["slot_outcomes"], evaluated):
        _keys(outcome, ("candidate_id", "outcome"))
        _require(outcome["candidate_id"] == slot["candidate_id"])
        expected = "neither" if slot["status"] == "sparse_rejected" else (
            "exact" if vectors[slot["candidate_id"]] == truth[slot["task_id"]] else "sparse_only")
        _require(outcome["outcome"] == expected)


def derive_accounting(selection, references):
    outcomes = {row["candidate_id"]: row["outcome"] for row in references["slot_outcomes"]}

    def count(rows):
        result = dict.fromkeys(COUNT_KEYS, 0)
        for row in rows:
            result["planned"] += 1
            result["recorded"] += 1
            result[row["status"]] += 1
            result["completed_responses"] += row["status"] != "service_failure"
            if row["candidate_id"] in outcomes:
                result[outcomes[row["candidate_id"]]] += 1
        return result

    slots = selection["slots"]
    return {
        "overall": count(slots),
        "by_condition": {condition: count([r for r in slots if r["condition"] == condition])
                         for condition in CONDITIONS},
        "by_replicate": {str(rep): count([r for r in slots if r["replicate"] == rep])
                         for rep in (1, 2)},
        "by_replicate_condition": {
            str(rep): {condition: count([r for r in slots if r["replicate"] == rep
                                        and r["condition"] == condition])
                       for condition in CONDITIONS} for rep in (1, 2)},
    }


def validate_snapshot(snapshot):
    _bounded_tree(snapshot)
    _keys(snapshot, ("schema", *HASHED_SECTIONS,
                     *(section + "_sha256" for section in HASHED_SECTIONS), "snapshot_sha256"))
    _require(snapshot["schema"] == SCHEMA)
    for section in HASHED_SECTIONS:
        _sha(snapshot[section + "_sha256"])
        _require(digest(snapshot[section]) == snapshot[section + "_sha256"])
    _sha(snapshot["snapshot_sha256"])
    _require(snapshot["snapshot_sha256"] == digest(
        {key: value for key, value in snapshot.items() if key != "snapshot_sha256"}))
    provenance = snapshot["provenance"]
    _keys(provenance, ("retrospective", "shared_oracles", "source_sha256",
                       "plan_sha256_by_replicate", "receipts_sha256_by_replicate"))
    _require(provenance["retrospective"] is True and provenance["shared_oracles"] is True)
    _keys(provenance["source_sha256"], SOURCE_KEYS)
    for name in ("plan_sha256_by_replicate", "receipts_sha256_by_replicate"):
        _keys(provenance[name], ("1", "2"))
    for hashes in (provenance["source_sha256"], provenance["plan_sha256_by_replicate"],
                   provenance["receipts_sha256_by_replicate"]):
        for value in hashes.values():
            _sha(value)
    selection = snapshot["selection"]
    _validate_selection(selection)
    _validate_choices(snapshot["frozen_choices"])
    # Selection reconstruction is completed before reference labels are read.
    _require(snapshot["frozen_choices"] == freeze_choices(selection))
    _validate_references(selection, snapshot["reference_labels"])
    expected = derive_accounting(selection, snapshot["reference_labels"])
    # Canonical JSON equality also distinguishes booleans from integer counts.
    _require(digest(expected) == digest(snapshot["accounting"]))


def _rate(value, denominator):
    return value / denominator if denominator else None


def _slot_counts(slots):
    counts = Counter(row["status"] for row in slots)
    return {
        "assigned_slots": len(slots), "recorded_slots": len(slots),
        "completed_responses": len(slots) - counts["service_failure"],
        "service_failure": counts["service_failure"], "syntax_failure": counts["syntax_failure"],
        "parseable_responses": sum(counts[s] for s in (
            "evaluation_failure", "sparse_rejected", "sparse_passing")),
        "evaluation_failure": counts["evaluation_failure"],
        "sparse_rejected": counts["sparse_rejected"],
        "sparse_passing_responses": counts["sparse_passing"],
    }


def _score_task(task_id, slots, rows, truth, choices):
    wrong = tuple(row for row in rows if row != truth)
    wrong_behaviors = tuple(dict.fromkeys(wrong))
    counts = _slot_counts(slots)
    counts.update(distinct_behaviors=len(set(rows)), wrong_responses=len(wrong),
                  wrong_behaviors=len(wrong_behaviors))
    positions = {x: i for i, x in enumerate(QUERY_INPUTS)}
    metrics = {}
    for choice in choices:
        probabilities = {}
        for behavior in wrong_behaviors:
            probabilities[behavior] = sum((
                _read_probability(item["probability"])
                for item in choice["choice_distribution"]
                if behavior[positions[item["input"]]] != truth[positions[item["input"]]]
            ), Fraction(0))
        response = sum((probabilities[row] for row in wrong), Fraction(0))
        behavior = sum(probabilities.values(), Fraction(0))
        metrics[choice["baseline"]] = {
            key: choice[key] for key in ("selected_input", "query_spend", "tied_inputs",
                                         "choice_distribution")}
        metrics[choice["baseline"]].update(
            expected_wrong_response_detections=response,
            response_detection_rate=_rate(response, len(wrong)),
            expected_wrong_behavior_detections=behavior,
            behavior_detection_rate=_rate(behavior, len(wrong_behaviors)),
            minimum_wrong_detection_probability=min(probabilities.values(), default=None),
        )
    return {"task_id": task_id, "counts": counts, "baselines": metrics}


def _aggregate(tasks):
    counts = {key: sum(task["counts"][key] for task in tasks) for key in tasks[0]["counts"]}
    counts.update(
        committees=len(tasks),
        nonempty_committees=sum(task["counts"]["sparse_passing_responses"] > 0 for task in tasks),
        empty_committees=sum(task["counts"]["sparse_passing_responses"] == 0 for task in tasks),
        unanimous_committees=sum(task["counts"]["distinct_behaviors"] == 1 for task in tasks),
        wrong_committees=sum(task["counts"]["wrong_responses"] > 0 for task in tasks),
    )
    metrics = {}
    for arm in BASELINES:
        values = [task["baselines"][arm] for task in tasks]
        response = sum((v["expected_wrong_response_detections"] for v in values), Fraction(0))
        behavior = sum((v["expected_wrong_behavior_detections"] for v in values), Fraction(0))
        metrics[arm] = {
            "query_spend": sum(v["query_spend"] for v in values),
            "expected_wrong_response_detections": response,
            "response_detection_rate": _rate(response, counts["wrong_responses"]),
            "expected_wrong_behavior_detections": behavior,
            "behavior_detection_rate": _rate(behavior, counts["wrong_behaviors"]),
        }
        for source, destination in (
            ("response_detection_rate", "task_macro_response_detection_rate"),
            ("behavior_detection_rate", "task_macro_behavior_detection_rate"),
            ("minimum_wrong_detection_probability", "mean_committee_minimum_wrong_detection_probability"),
        ):
            defined = [v[source] for v in values if v[source] is not None]
            metrics[arm][destination] = _rate(sum(defined, Fraction(0)), len(defined))
    return {"counts": counts, "baselines": metrics, "tasks": tasks}


def _receipt_counts(counts):
    return {key: counts[key] if key != "incomplete" else 0 for key in RECEIPT_KEYS}


def score_validated_snapshot(snapshot):
    """Score frozen choices. Call validate_snapshot first for untrusted input."""
    truth = {
        row["task_id"]: tuple(row["outputs"][DOMAIN.index(x)] for x in QUERY_INPUTS)
        for row in snapshot["reference_labels"]["tasks"]
    }
    groups = {name: [] for name in ("original-prose", "original-examples", "pooled-examples")}
    for committee, (group, task_id, _, slots, rows) in zip(
            snapshot["frozen_choices"], committee_rows(snapshot["selection"])):
        groups[group].append(_score_task(task_id, slots, rows, truth[task_id], committee["choices"]))
    by_condition = {}
    for condition in CONDITIONS:
        result = _aggregate(groups["original-" + condition])
        result["receipt_counts"] = _receipt_counts(
            snapshot["accounting"]["by_replicate_condition"]["1"][condition])
        by_condition[condition] = result
    pooled = _aggregate(groups["pooled-examples"])
    pooled_counts = {key: pooled["counts"][key] for key in (
        "committees", "wrong_responses", "wrong_behaviors", "wrong_committees",
        "empty_committees", "unanimous_committees")}
    pooled_counts["eligible_responses"] = pooled["counts"]["sparse_passing_responses"]
    pooled_metrics = {
        arm: {key: value for key, value in values.items() if not key.startswith("task_macro_")}
        for arm, values in pooled["baselines"].items()
    }
    return _json_value({
        "experiment": "query_behavior_snapshot_replay_v1",
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "retrospective": True, "shared_oracles": True,
        "provenance": snapshot["provenance"],
        "original": {
            "receipt_counts": _receipt_counts(snapshot["accounting"]["by_replicate"]["1"]),
            "by_condition": by_condition,
        },
        "pooled": {
            "replicates": [1, 2], "interim": True,
            "examples_condition_one_query_replay": {"counts": pooled_counts, "baselines": pooled_metrics},
        },
        "accounting": snapshot["accounting"],
    })


def replay_snapshot(snapshot):
    validate_snapshot(snapshot)
    return score_validated_snapshot(snapshot)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--expected-sha256", help="externally recorded SHA256 of snapshot file bytes")
    parser.add_argument("--output", type=Path, help="new JSON file, with stdout used when omitted")
    args = parser.parse_args(argv)
    try:
        snapshot = load_snapshot(args.snapshot, expected_sha256=args.expected_sha256)
        serialized = serialize(replay_snapshot(snapshot))
        if args.output is None:
            print(serialized, end="")
        else:
            with args.output.open("x", encoding="utf-8") as destination:
                destination.write(serialized)
    except (OSError, UnicodeError, ValueError, TypeError, KeyError, IndexError,
            RecursionError, OverflowError):
        parser.error("numeric snapshot replay failed validation or could not create a new output")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
