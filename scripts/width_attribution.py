"""Attribute Gini gains to source committee width on the five-model shared masks.

Run python3 -B -m scripts.width_attribution [--check] from the project root.
Rates, mass and shares are fractions of one. Differences ending in _pp are
percentage points. The oracle fits evaluation labels and learned holds out the
scored problem. Both position rules fit each target and visible index separately.
"""

import argparse
from collections import Counter, defaultdict
from fractions import Fraction as F
from itertools import permutations
import json
from statistics import mean

from scripts import common_support, model_sweep
from scripts.placebo_study import freeze
from scripts.position_study import maximum
from scripts.transfer_benchmarks import survivors


OUT = common_support.OUT.with_name("width_attribution.json")
MODELS = model_sweep.MODELS
ARMS = ("observed", "removed", "inserted")
GAINS = ("observed", "inserted")
BASELINES = ("oracle", "learned")
WIDTHS = ("1", "2", "3+")
DESIGN = dict(
    visible=1,
    support="Every model has a wrong survivor on each retained mask.",
    scoring="Average over Gini ties on the same distinct wrong targets in all three arms.",
    weighting="Equal problems, equal masks within a problem, equal ordered pairs of different models.",
    width="Distinct wrong source vectors surviving the visible answer, excluding exact vectors.",
    counts="Each source mask has one width. A problem or mask can occur in several widths.",
    mass="Sum of the original weights of the source masks in this group.",
    contribution_pp="Overall gain in percentage points with zero change outside this width.",
    share_of_gain="Signed contribution divided by overall gain, undefined for zero total gain.",
    oracle="Best in-sample position for each target and visible index, fit on evaluation labels.",
    learned="Same position rule trained without the scored problem, averaging over all ties.",
    leave_one_model_out="Exclude both roles and reweight the 12 directions on the original masks.",
)


def shared_masks(rows):
    """Establish eligibility once, before removing a model from either role."""
    tasks = {}
    for q, task in rows.items():
        if set(task) != set(MODELS):
            raise ValueError("expected all five models")
        n = task[MODELS[0]]["m"]
        if any(p["m"] != n or any(len(r) != n for r in p["partitions"]) for p in task.values()):
            raise ValueError("inconsistent positions")
        masks = {i: frame for i in range(n) if (frame := common_support.frame(task, i))}
        if masks:
            tasks[q] = masks
    return tasks


def position_rates(tasks, target):
    """The other models affect eligibility only, so each target needs one fit."""
    totals = defaultdict(Counter)
    for masks in tasks.values():
        for i, frame in masks.items():
            for j, reward in frame[target]["reward"].items():
                totals[i][j] += reward / len(masks)

    oracle = sum(max(col.values()) for col in totals.values())
    learned = F()
    for masks in tasks.values():
        for i, frame in masks.items():
            rewards = frame[target]["reward"]
            # This problem contributes once to this visible index. If it was
            # the only one, all hidden positions tie after subtraction.
            train = {j: totals[i][j] - x / len(masks) for j, x in rewards.items()}
            learned += mean(rewards[j] for j in maximum(train)) / len(masks)
    return dict(oracle=oracle / len(tasks), learned=learned / len(tasks))


def score_source(panel, visible, source, frame):
    """Use the same target rewards for all three source interventions."""
    actions = freeze(panel, visible)
    for target, item in frame.items():
        if source != target:
            rewards = item["reward"]
            yield target, {a: mean(rewards[j] for j in actions[a]) for a in ARMS}


def score_sources(rows, tasks):
    """Keep ordered pair rates for omissions and use all masks for each gain."""
    pairs = defaultdict(Counter)
    groups = {w: dict(tasks=0, masks=0, source_masks=0, mass=F(),
                      contribution_pp={a + "_minus_removed": F() for a in GAINS})
              for w in WIDTHS}
    for q, masks in tasks.items():
        task_widths = set()
        weight = F(1, len(tasks) * len(masks))
        source_weight = weight / len(MODELS)
        pair_weight = source_weight / (len(MODELS) - 1)
        for i, frame in masks.items():
            mask_widths = set()
            for source, panel in rows[q].items():
                size = len(survivors(panel, i))
                width = str(size) if size < 3 else "3+"
                mask_widths.add(width)
                group = groups[width]
                group["source_masks"] += 1
                group["mass"] += source_weight

                for target, scores in score_source(panel, i, source, frame):
                    for arm, score in scores.items():
                        pairs[source, target][arm] += weight * score
                    for arm in GAINS:
                        delta = scores[arm] - scores["removed"]
                        group["contribution_pp"][arm + "_minus_removed"] += 100 * pair_weight * delta
            for width in mask_widths:
                groups[width]["masks"] += 1
            task_widths.update(mask_widths)
        for width in task_widths:
            groups[width]["tasks"] += 1
    return pairs, groups


def compare(models, pairs, positions):
    """Average over remaining ordered pairs and their equally weighted targets."""
    directions = list(permutations(models, 2))
    rates = {a: mean(pairs[p][a] for p in directions) for a in ARMS}
    rates.update({b: mean(positions[t][b] for t in models) for b in BASELINES})
    effects = {a + "_minus_" + b: 100 * (rates[a] - rates[b])
               for a in ARMS for b in BASELINES}
    effects.update({a + "_minus_removed": 100 * (rates[a] - rates["removed"]) for a in GAINS})
    return dict(directions=len(directions), rates=rates, effects_pp=effects)


def analyze(rows):
    tasks = shared_masks(rows)
    masks = sum(map(len, tasks.values()))
    counts = dict(design=DESIGN, aligned=len(rows), tasks=len(tasks), masks=masks,
                  source_masks=masks * len(MODELS))
    if not tasks:
        return dict(**counts, rates=None, effects_pp=None, by_width={}, leave_one_model_out={})

    pairs, groups = score_sources(rows, tasks)
    positions = {t: position_rates(tasks, t) for t in MODELS}
    full = compare(MODELS, pairs, positions)
    if (sum(g["mass"] for g in groups.values()) != 1 or
            sum(g["source_masks"] for g in groups.values()) != counts["source_masks"]):
        raise AssertionError("width groups do not partition the source masks")
    for group in groups.values():
        group["share_of_gain"] = {}
        for key, value in group["contribution_pp"].items():
            total = full["effects_pp"][key]
            group["share_of_gain"][key] = value / total if total else None
    for arm in GAINS:
        key = arm + "_minus_removed"
        if sum(g["contribution_pp"][key] for g in groups.values()) != full["effects_pp"][key]:
            raise AssertionError("width contributions do not reproduce the overall gain")

    omissions = {m: compare([s for s in MODELS if s != m], pairs, positions) for m in MODELS}
    return dict(**counts, **full, by_width=groups, leave_one_model_out=omissions)


def run():
    grouped = {}
    for dataset, source, target, pairs in model_sweep.sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate direction")
        row[target] = pairs
    if set(grouped) != set(model_sweep.src.SIZES) or any(
            set(models) != set(MODELS) for models in grouped.values()):
        raise ValueError("expected both benchmarks with all five models")
    return {name: analyze(common_support.intersection(models)) for name, models in grouped.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the JSON byte for byte")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            parser.error("missing or stale width attribution report")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)
    print("Verified" if args.check else "Wrote", OUT)


if __name__ == "__main__":
    main()
