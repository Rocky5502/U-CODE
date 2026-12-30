"""Replay cross-model queries with a uniformly chosen different source problem.

Match the dataset, width, visible index and ordered model pair. Average exactly
over donors and tied choices, then equally over masks within each problem and
problems within each dataset. Every comparison uses the same eligible masks.
"""

import argparse
from collections import defaultdict
from dataclasses import dataclass
from functools import cache
import json
from statistics import mean

from scripts import common_support
from scripts.position_study import maximum
from scripts.voter_swap import split


OUT = common_support.OUT.with_name("placebo_study.json")
ARMS = ("removed", "inserted", "observed")


def freeze(panel, visible):
    """Fix source choices before scoring. Split counts twice the disagreeing pairs."""
    zero = (0,) * panel["m"]
    survivors = {tuple(r) for r in panel["partitions"] if r[visible] == 0}
    wrong = survivors - {zero}

    def vote(rows):
        return maximum({j: x for j, x in enumerate(split(rows)) if j != visible})

    removed, inserted = vote(wrong), vote(wrong | {zero})
    return dict(removed=removed, inserted=inserted,
                observed=inserted if zero in survivors else removed)


def pools(rows):
    """Partition the all-model intersection by width and single visible index."""
    groups = defaultdict(dict)
    names = set(next(iter(rows.values()), {}))
    for key, task in rows.items():
        if len(names) < 2 or task.keys() != names:
            raise ValueError("need a consistent set of different models")
        width = next(iter(task.values()))["m"]
        if any(p["m"] != width or any(len(r) != width for r in p["partitions"])
               for p in task.values()):
            raise ValueError("inconsistent positions within a problem")
        for i in range(width):
            group = groups[width, i]
            targets = common_support.frame(task, i)
            if targets is not None:
                choices = {s: freeze(p, i) for s, p in task.items()}
                group[key] = choices, targets
    return groups


@dataclass
class Mask:
    same: dict
    donors: dict
    totals: dict

    def rates(self, omitted):
        """Refit the uniform donor distribution after removing a whole problem."""
        n = len(self.donors) - int(omitted in self.donors)
        if not n:
            return None
        drop = self.donors.get(omitted, {})
        placebo = {"placebo_" + a: (self.totals[a] - drop.get(a, 0)) / n for a in ARMS}
        return self.same | placebo


def score(key, group):
    """Use only this recipient's fixed rewards for every donor in its pool."""
    own, targets = group[key]

    @cache
    def rate(source, chosen):
        return mean(t["reward"][j] for model, t in targets.items()
                    if model != source for j in chosen)

    def evaluate(actions):
        return {a: mean(rate(s, choices[a]) for s, choices in actions.items()) for a in ARMS}

    # Check the independent split calculation against the original pairwise vote.
    same = evaluate(own)
    if any(x != mean(t[a] for t in targets.values()) for a, x in same.items()):
        raise AssertionError("same-problem rates differ from common support")
    fixed = {"same_problem_" + a: x for a, x in same.items()}
    fixed["uniform"] = mean(t["uniform"] for t in targets.values())
    donors = {d: evaluate(choices) for d, (choices, _) in group.items() if d != key}
    totals = {a: sum(row[a] for row in donors.values()) for a in ARMS}
    return Mask(fixed, donors, totals)


def task_rates(tasks, omitted=None):
    """Reweight surviving masks, including when a two-problem pool loses a donor."""
    details = {}
    for key, masks in tasks.items():
        if key == omitted:
            continue
        kept = [r for mask in masks if (r := mask.rates(omitted)) is not None]
        if kept:
            details[key] = dict(masks=len(kept), **average(kept))
    return details


def average(rows):
    return {k: mean(row[k] for row in rows) for k in next(iter(rows)) if k != "masks"}


def contrasts(rates):
    effects = {}
    for prefix in ("same_problem_", "placebo_"):
        effects[prefix + "inserted_minus_removed"] = (
            rates[prefix + "inserted"] - rates[prefix + "removed"])
        for arm in ARMS:
            effects[prefix + arm + "_minus_uniform"] = rates[prefix + arm] - rates["uniform"]
    for arm in ARMS:
        effects["same_minus_placebo_" + arm] = rates["same_problem_" + arm] - rates["placebo_" + arm]
    effects["same_minus_placebo_insertion_gain"] = (
        effects["same_problem_inserted_minus_removed"] - effects["placebo_inserted_minus_removed"])
    return effects


def analyze(rows):
    groups = pools(rows)
    support, tasks = [], defaultdict(list)
    for (width, i), group in sorted(groups.items()):
        n = len(group)
        support.append(dict(width=width, visible=i, eligible=n, donors_per_problem=max(0, n-1),
                            insufficient=n < 2))
        if n >= 2:
            for key in group:
                tasks[key].append(score(key, group))

    details = task_rates(tasks)
    rates = average(details.values()) if details else None
    effects = {}
    if details:
        deltas = [contrasts(r) for r in details.values()]
        for name, value in contrasts(rates).items():
            values = [d[name] for d in deltas]
            effects[name] = dict(mean=value, positive=sum(v > 0 for v in values),
                                 tied=values.count(0), negative=sum(v < 0 for v in values))

    refits = []
    for key in tasks:
        reduced = task_rates(tasks, key)
        if reduced:
            refits.append(contrasts(average(reduced.values())))
    ranges = {}
    for name in effects:
        values = [r[name] for r in refits]
        ranges[name] = [min(values), max(values)] if values else None
    design = dict(
        models=sorted(next(iter(rows.values()), {})),
        pairs="All ordered pairs of different models with equal weight",
        eligibility="Every model has at least one wrong survivor at the visible index",
        same_problem="Use the source model's query on the recipient problem",
        placebo="Uniform over other eligible problems in this dataset at the same width "
                "and visible index, preserving source and target models",
        arms="Use distinct surviving source vectors with the exact vector removed, "
             "inserted once, or as observed",
        choices="Uniform over maximum disagreement ties on hidden indices",
        uniform="Uniform over all hidden indices",
        weighting="Equal masks within problem, then equal problems",
        units="Exact fractions of distinct wrong target survivors detected",
        refitted_ranges="Delete one problem as recipient and donor, then rematch all arms "
                        "and take the minimum and maximum over supported deletions",
    )
    return dict(design=design, aligned=len(rows),
                common_tasks=len({k for g in groups.values() for k in g}),
                common_masks=sum(map(len, groups.values())), support=support,
                tasks=len(tasks), masks=sum(map(len, tasks.values())), rates=rates,
                effects=effects, details=details, refitted_ranges=ranges,
                deletions_without_support=len(tasks) - len(refits))


def run():
    from scripts.model_sweep import sets

    grouped = {}
    for dataset, source, target, pairs in sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate pair")
        row[target] = pairs
    if len(grouped) != 2 or any(len(d) != 5 for d in grouped.values()):
        raise ValueError("expected two datasets and five models")
    return {name: analyze(common_support.intersection(d)) for name, d in grouped.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the JSON byte for byte")
    args = parser.parse_args(argv)
    data = run()
    payload = (json.dumps(data, sort_keys=True, indent=2, default=str) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            raise SystemExit(f"Missing or stale placebo report at {OUT}")
    else:
        OUT.parent.mkdir(exist_ok=True, parents=True)
        OUT.write_bytes(payload)
    for name, report in data.items():
        print(name, report["tasks"], "tasks", report["masks"], "masks")
        for group in report["support"]:
            if group["insufficient"]:
                print("Fewer than two eligible problems", group)
        if report["rates"]:
            print("rates_pct", {k: round(float(x)*100, 4) for k, x in report["rates"].items()})
            print("effect mean_pp positive tied negative refitted_deletion_pp")
            for key, effect in report["effects"].items():
                bounds = report["refitted_ranges"][key]
                print(key, round(float(effect["mean"])*100, 4), effect["positive"],
                      effect["tied"], effect["negative"],
                      [round(float(x)*100, 4) for x in bounds] if bounds else None)


if __name__ == "__main__":
    main()
