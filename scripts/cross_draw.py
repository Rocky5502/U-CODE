#!/usr/bin/env python3
"""Offline one-query generalization from each examples draw to the other."""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
import sys

if __package__:
    from . import draw_stability as study
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import draw_stability as study


replay = study.replay
OUTPUT = study.ROOT / "dist/study/cross_draw.json"
DIRECTIONS = ((1, 2), (2, 1))
SCOPES = ("all", "disjoint")
ARMS = ("uniform", "natural", "guarded", "absent", "reference_added")
COMPARISONS = [(arm, "uniform") for arm in ARMS[1:]] + [("reference_added", "absent")]
# The snapshot exporter assigns IDs in sorted sparse-task order. The composed
# builder has parameters 2 and 3 for every family, hence consecutive pairs.
FAMILIES = tuple(replay.TASK_IDS[i:i + 2] for i in range(0, len(replay.TASK_IDS), 2))


def examples_draw(selection, replicate):
    slots = [s for s in selection["slots"]
             if s["replicate"] == replicate and s["condition"] == "examples"]
    eligible = {s["candidate_id"]: s["task_id"] for s in slots if s["status"] == "sparse_passing"}
    rows = {task: [] for task in replay.TASK_IDS}
    for vector in selection["vectors"]:
        task = eligible.get(vector["candidate_id"])
        if task is not None:
            rows[task].append(tuple(vector["outputs"]))
    return replay._slot_counts(slots), rows


def maximizers(vectors):
    """Use the entire distinct-behavior Gini tie set, never a sampled choice."""
    choices = replay._independent_choices(tuple(sorted(vectors)), replay.QUERY_INPUTS, seed=0)
    return tuple(next(c["tied_inputs"] for c in choices if c["baseline"] == "max_gini_disagreement"))


@dataclass(frozen=True)
class Vote:
    behaviors: frozenset
    responses: int
    ties: tuple


def freeze_vote(rows):
    """The blind selector sees only one task's voting draw."""
    distinct = frozenset(rows)
    return Vote(distinct, len(rows), maximizers(distinct))


def freeze_controls(vote, truth):
    """Both oracle controls require at least one actual wrong voter."""
    wrong = vote.behaviors - {truth}
    if not wrong:
        return (), ()
    return maximizers(wrong), maximizers(wrong | {truth})


def score_unit(wrong, truth, vote, controls):
    absent, added = controls
    natural = study.expected_detections(wrong, truth, vote.ties)
    uniform = natural[study.UNIFORM]
    hits = {
        "uniform": uniform if vote.ties else Fraction(),
        "natural": natural[study.TIED],
        "guarded": natural[study.HALF] if vote.ties else Fraction(),
        "absent": study.expected_detections(wrong, truth, absent)[study.TIED],
        "reference_added": study.expected_detections(wrong, truth, added)[study.TIED],
    }
    return {"wrong": len(wrong), "expected_detections": hits,
            "uniform_without_abstention": uniform}


def score_task(task_id, vote, controls, targets, truth):
    wrong = tuple(row for row in targets if row != truth)
    unseen = tuple(row for row in wrong if row not in vote.behaviors)
    task = {
        "task_id": task_id,
        "voter_responses": vote.responses,
        "voter_behaviors": len(vote.behaviors),
        "reference_in_voters": truth in vote.behaviors,
        "maximizing_inputs": {"natural": vote.ties, "absent": controls[0],
                              "reference_added": controls[1]},
        "target_responses": len(targets),
        "exact_target_responses": len(targets) - len(wrong),
        "overlapping_wrong_responses": len(wrong) - len(unseen),
        "overlapping_wrong_behaviors": len(set(wrong)) - len(set(unseen)),
    }
    for scope, rows in (("all", wrong), ("disjoint", unseen)):
        task[scope] = {
            "response": score_unit(rows, truth, vote, controls),
            "behavior": score_unit(set(rows), truth, vote, controls),
        }
    return task


def queried(task, arm):
    key = "natural" if arm in ("uniform", "guarded") else arm
    return bool(task["maximizing_inputs"][key])


def rate(hits, count):
    return hits / count if count else None


def aggregate(tasks, scope, unit, *, details=True):
    rows = [task[scope][unit] for task in tasks]
    wrong = sum(r["wrong"] for r in rows)
    hits = {arm: sum((r["expected_detections"][arm] for r in rows), Fraction()) for arm in ARMS}
    queried_wrong = {arm: sum(t[scope][unit]["wrong"] for t in tasks if queried(t, arm))
                     for arm in ARMS}
    result = {
        "wrong": wrong,
        "tasks_with_wrong_targets": sum(r["wrong"] > 0 for r in rows),
        "queried_tasks_with_wrong_targets": {
            arm: sum(t[scope][unit]["wrong"] > 0 for t in tasks if queried(t, arm)) for arm in ARMS
        },
        "detection_rate": {arm: rate(hits[arm], wrong) for arm in ARMS},
        "rate_difference": {f"{a}_minus_{b}": rate(hits[a] - hits[b], wrong)
                            for a, b in COMPARISONS},
        "queried_wrong": queried_wrong,
        "queried_detection_rate": {arm: rate(hits[arm], queried_wrong[arm]) for arm in ARMS},
    }
    if not details:
        return result
    result["expected_detections"] = hits
    result["uniform_rate_without_abstention"] = rate(
        sum((r["uniform_without_abstention"] for r in rows), Fraction()), wrong)
    result["task_comparisons"] = {}
    for a, b in COMPARISONS:
        differences = {}
        for task in tasks:
            row = task[scope][unit]
            if row["wrong"] and queried(task, a) and queried(task, b):
                values = row["expected_detections"]
                differences[task["task_id"]] = values[a] - values[b]
        result["task_comparisons"][f"{a}_minus_{b}"] = {
            "wins": sum(d > 0 for d in differences.values()),
            "ties": sum(d == 0 for d in differences.values()),
            "losses": sum(d < 0 for d in differences.values()),
            "abstentions_with_wrong_targets": result["tasks_with_wrong_targets"] - len(differences),
            "nonzero_task_ids": [k for k, d in differences.items() if d],
        }
    return result


def summarize(tasks):
    def totals(retained, details):
        return {scope: {unit: aggregate(retained, scope, unit, details=details)
                        for unit in study.UNITS} for scope in SCOPES}

    omissions = []
    for pair in FAMILIES:
        retained = [t for t in tasks if t["task_id"] not in pair]
        omissions.append({"excluded_task_ids": pair, "retained_tasks": len(retained),
                          **totals(retained, False)})
    abstentions = {arm: [t["task_id"] for t in tasks if not queried(t, arm)] for arm in ARMS}
    counts = {
        "tasks": len(tasks),
        "empty_voter_tasks": sum(t["voter_behaviors"] == 0 for t in tasks),
        "unanimous_voter_tasks": sum(t["voter_behaviors"] == 1 for t in tasks),
        "diverse_voter_tasks": sum(t["voter_behaviors"] > 1 for t in tasks),
        "tasks_with_reference_voter": sum(t["reference_in_voters"] for t in tasks),
        "tasks_without_targets": sum(t["target_responses"] == 0 for t in tasks),
        "overlapping_wrong_responses": sum(t["overlapping_wrong_responses"] for t in tasks),
        "overlapping_wrong_behaviors": sum(t["overlapping_wrong_behaviors"] for t in tasks),
        "query_spend": {arm: len(tasks) - len(ids) for arm, ids in abstentions.items()},
        "abstentions": {arm: len(ids) for arm, ids in abstentions.items()},
        "abstained_task_ids": abstentions,
    }
    return {"counts": counts, **totals(tasks, True), "leave_one_family_out": omissions,
            "tasks": tasks}


def analyze(path=study.SNAPSHOT):
    snapshot = replay.load_snapshot(path, expected_sha256=study.FILE_SHA256)
    replay.validate_snapshot(snapshot)
    draws = {}
    counts = {}
    votes = {}
    for draw in (1, 2):
        counts[str(draw)], draws[draw] = examples_draw(snapshot["selection"], draw)
        votes[draw] = {task: freeze_vote(rows) for task, rows in draws[draw].items()}

    # Both blind selections are fixed before attaching any reference to the study.
    positions = [replay.DOMAIN.index(x) for x in replay.QUERY_INPUTS]
    truth = {r["task_id"]: tuple(r["outputs"][i] for i in positions)
             for r in snapshot["reference_labels"]["tasks"]}
    controls = {
        draw: {k: freeze_controls(vote, truth[k]) for k, vote in panels.items()}
        for draw, panels in votes.items()
    }
    directions = {}
    for source, target in DIRECTIONS:
        tasks = [score_task(k, votes[source][k], controls[source][k], draws[target][k], truth[k])
                 for k in replay.TASK_IDS]
        directions[f"{source}_to_{target}"] = {
            "voting_draw": source, "scoring_draw": target, **summarize(tasks)}
    return {
        "experiment": "cross_draw_v1",
        "condition": "examples",
        "retrospective": True,
        "shared_oracles": True,
        "snapshot_file_sha256": study.FILE_SHA256,
        "snapshot_sha256": snapshot["snapshot_sha256"],
        "query_inputs": replay.QUERY_INPUTS,
        "slots_by_draw": counts,
        "policies": {
            "uniform": "Uniform over free inputs with the natural arm's query budget.",
            "natural": "Uniform over Gini maximizers from distinct sparse-passing voting behaviors.",
            "guarded": "Equal mixture of natural and uniform.",
            "absent": "Oracle control. Remove every reference-equivalent vote before max Gini.",
            "reference_added": "Oracle control. Add the reference once to the absent panel.",
        },
        "method": {
            "selection": "Freeze natural choices per draw before attaching labels. Score the other draw only.",
            "ties": "All Gini arms randomize uniformly over every maximizer, including zero-gain ties.",
            "budget": "One query per nonempty panel. Empty voters abstain in every arm.",
            "controls": "Both oracle controls abstain without wrong voters. Neither sees scored rows.",
            "targets": "Wrong sparse passers in the scoring draw. Count responses or distinct vectors per task.",
            "disjoint": "Remove all scored copies of any vector in the original same-task voting draw.",
            "rates": "Divide summed expected detections by total wrong targets. Abstentions detect zero.",
            "uniform_without_abstention": "Additional uniform benchmark querying even when voters are empty.",
            "queried": "Queried rates exclude each arm's abstentions. Empty denominators give null.",
            "task_comparisons": "Count wins, ties and losses only with wrong targets and both arms querying.",
            "families": "Omit both parameter tasks per authored family using sorted snapshot ID pairs.",
            "scope": "Descriptive only. The directions share tasks and references and reuse the two draws.",
        },
        "directions": directions,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved report byte for byte")
    args = parser.parse_args(argv)
    try:
        data = replay.serialize(replay._json_value(analyze())).encode("utf-8")
        if args.check:
            if OUTPUT.read_bytes() != data:
                parser.error("saved cross-draw report differs from recomputation")
        else:
            OUTPUT.parent.mkdir(parents=True, exist_ok=True)
            with OUTPUT.open("xb") as handle:
                handle.write(data)
    except FileExistsError:
        parser.error("report already exists, use --check to verify it")
    except (OSError, ValueError) as error:
        parser.error(str(error))
    print("Verified" if args.check else "Created", OUTPUT.relative_to(study.ROOT))


if __name__ == "__main__":
    main()
