"""Measure cross-model reference gains on targets with new sets of failing tests.

Run python3 -B -m scripts.new_patterns [--check] from the project root.
The two populations share every ordered model pair, mask and query distribution.
The filter changes which distinct wrong target behaviors receive weight.

On the frozen panels the paired insertion gain falls from 5.18 to 2.23
percentage points on CodeContests and from 4.45 to 1.34 on LiveCodeBench.
Both remaining gains stay positive after any single task deletion. Targets
can still share some failing positions with source voters.
"""

import argparse
from collections import Counter
from fractions import Fraction as F
from itertools import permutations
import json
from statistics import mean

from scripts import common_support, model_sweep
from scripts.placebo_study import freeze
from scripts.position_study import pct
from scripts.swap_sensitivity import summarize
from scripts.transfer_benchmarks import support


OUT = common_support.OUT.with_name("new_patterns.json")
STAGES = ("common_support", "multiple_wrong_voters", "paired")
POPULATIONS = ("all_wrong", "new_patterns")
ARMS = ("removed", "inserted", "observed", "uniform")
CONTRASTS = (("inserted", "removed"), ("observed", "removed"),
             ("inserted", "observed"), ("observed", "uniform"))


def average(rows):
    """Apply one level of equal weighting, independently of lower-level counts."""
    return {group: {arm: mean(row[group][arm] for row in rows) for arm in ARMS}
            for group in POPULATIONS}


def detect(patterns, actions):
    """Every distinct behavior and every tied maximum has equal weight."""
    return {arm: F(sum(row[j] for row in patterns for j in indices),
                   len(patterns) * len(indices)) for arm, indices in actions.items()}


def denominators(pairs):
    """Count target behaviors once per ordered model pair on this mask."""
    return dict(masks=int(bool(pairs)), source_masks=len({s for s, t in pairs}),
                ordered_pair_masks=len(pairs), wrong_target_occurrences=sum(pairs.values()))


def frame(task, visible):
    shared = common_support.frame(task, visible)
    if shared is None:
        return None

    # Deduplicate output vectors before projecting onto failure positions. Two
    # distinct behaviors can share a pattern and still count as two voters.
    patterns = {}
    for name, panel in task.items():
        wrong = {tuple(r) for r in panel["partitions"] if r[visible] == 0 and any(r)}
        patterns[name] = [support(row) for row in wrong]

    actions = {s: dict(freeze(task[s], visible), uniform=tuple(shared[s]["reward"]))
               for s, rows in patterns.items() if len(rows) >= 2}
    common = {(s, t): len(patterns[t]) for s, t in permutations(task, 2)}
    multiple = {(s, t): n for (s, t), n in common.items() if s in actions}
    paired, scores = {}, []
    new_count = 0
    for (source, target), size in multiple.items():
        targets = patterns[target]
        new = [row for row in targets if row not in patterns[source]]
        if not new:
            continue
        paired[source, target] = size
        new_count += len(new)
        choices = actions[source]
        scores.append(dict(all_wrong=detect(targets, choices), new_patterns=detect(new, choices)))

    counts = dict(common_support=denominators(common), multiple_wrong_voters=denominators(multiple),
                  paired=dict(denominators(paired), new_target_occurrences=new_count))
    return counts, average(scores) if scores else None


def effects(task_rates):
    """Omit the same whole problem on both sides of every difference."""
    results = {group: {} for group in (*POPULATIONS, "all_minus_new")}
    for left, right in CONTRASTS:
        key = left + "_minus_" + right
        gains = {group: [row[group][left] - row[group][right] for row in task_rates]
                 for group in POPULATIONS}
        paired = zip(gains["all_wrong"], gains["new_patterns"], strict=True)
        gains["all_minus_new"] = [a - b for a, b in paired]
        for group, values in gains.items():
            results[group][key] = summarize(values)
    return results


def analyze(rows):
    names = set(next(iter(rows.values()), {}))
    candidate_masks = 0
    eligibility = {stage: Counter(tasks=0, **denominators({})) for stage in STAGES}
    eligibility["paired"]["new_target_occurrences"] = 0
    details = {}
    for key, task in rows.items():
        if len(names) < 2 or task.keys() != names:
            raise ValueError("need the same models for each problem")
        width = next(iter(task.values()))["m"]
        if width < 3 or any(p["m"] != width or any(len(r) != width for r in p["partitions"])
                            for p in task.values()):
            raise ValueError("need aligned positions and at least two hidden tests")
        candidate_masks += width
        stages, masks, scores = set(), {}, []
        for i in range(width):
            result = frame(task, i)
            if result is None:
                continue
            counts, rates = result
            for stage, row in counts.items():
                if row["masks"]:
                    stages.add(stage)
                    eligibility[stage].update(row)
            if rates is not None:
                masks[str(i)] = counts["paired"]
                scores.append(rates)
        for stage in stages:
            eligibility[stage]["tasks"] += 1
        if scores:
            details[key] = dict(masks=masks, rates=average(scores))
    rates = [row["rates"] for row in details.values()]
    return dict(aligned=len(rows), candidate_masks=candidate_masks, eligibility=eligibility,
                details=details, rates=average(rates) if rates else None,
                effects=effects(rates) if rates else None)


def run():
    grouped = {}
    for dataset, source, target, pairs in model_sweep.sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate direction")
        row[target] = pairs
    if set(grouped) != set(model_sweep.src.SIZES) or any(
            set(models) != set(model_sweep.MODELS) for models in grouped.values()):
        raise ValueError("expected both benchmarks with all five models")
    datasets = {name: analyze(common_support.intersection(models))
                for name, models in grouped.items()}
    method = dict(
        support="Use the original five-model intersection of ordered eight-test prefixes. "
                "One visible answer must leave a wrong survivor in every model. "
                "Mask keys in details are zero-based visible indices.",
        eligibility="Require at least two distinct wrong behaviors in the source. "
                    "Retain an ordered pair of different models only if the target has "
                    "at least one wrong survivor with a new failure set.",
        counts="At each stage count each contributing task and each mask within a task once. "
               "Source masks count each contributing source once per mask. Ordered pair masks "
               "count each source and target direction once per mask. Occurrences count "
               "distinct wrong target behaviors within each direction and mask.",
        populations="Score all wrong target behaviors and the subset whose failing positions "
                    "differ as a set from every wrong survivor of this source. Partial overlap "
                    "is allowed. Distinct output vectors with the same failure set still count "
                    "separately.",
        queries="Freeze source Gini maxima before filtering targets. Average uniformly over "
                "ties. Removed uses distinct wrong survivors, inserted adds one exact vector, "
                "and observed uses all distinct survivors as generated. Uniform samples all "
                "hidden positions. Both target populations reuse each arm's choices.",
        weighting="Average distinct target behaviors within each ordered pair, then eligible "
                  "pairs within mask, masks within task and tasks within benchmark equally.",
        effects="Rates and differences are fractions of one. All minus new subtracts the "
                "new-pattern gain from the paired all-target gain within each task. Signs "
                "count tasks. Ranges omit one whole contributing task at a time.",
        scope="Post hoc sensitivity to target composition. This cohort narrows common support. "
              "The earlier two-model transfer study replaced a voter on direction-specific "
              "masks. This study inserts a vote and allows naturally exact source rows. "
              "A smaller gain after filtering does not establish a causal explanation.")
    return dict(method=method, datasets=datasets)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify saved JSON byte for byte")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            parser.error(f"missing or stale report at {OUT}")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)
    for name, data in report["datasets"].items():
        print(name, data["aligned"], "aligned tasks")
        for stage in STAGES:
            print(stage, dict(data["eligibility"][stage]))
        if data["rates"] is None:
            continue
        print("population removed_pct inserted_pct observed_pct uniform_pct")
        for group, rates in data["rates"].items():
            print(group, *(pct(rates[arm]) for arm in ARMS))
        print("population comparison gain_pp deletion_min_pp deletion_max_pp",
              "positive tied negative")
        for group, contrasts in data["effects"].items():
            for key, row in contrasts.items():
                bounds = row["leave_one_task_out_mean"] or {}
                print(group, key, pct(row["macro_mean"]), pct(bounds.get("min")),
                      pct(bounds.get("max")), row["positive"], row["tied"], row["negative"])
    print("Verified" if args.check else "Wrote", OUT)


if __name__ == "__main__":
    main()
