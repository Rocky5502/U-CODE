"""Post hoc comparison of natural Gini sources with one visible position.

Each AZR minus competitor contrast scores both sources on the same three other
models. Average within each target's distinct wrong survivors and Gini ties,
then equally over targets, eligible masks within a task, and tasks. The average
contrast gives each competitor equal weight on every mask. Frequencies use
these same weights. Each contribution is zero outside its group.
"""

import argparse
from fractions import Fraction as F
import json
from statistics import mean
from typing import NamedTuple

from scripts import benchmark_controls, common_support, model_sweep
from scripts.swap_sensitivity import summarize


OUT = common_support.OUT.with_name("source_diagnostic.json")
MODELS = model_sweep.MODELS
COMPETITORS = tuple(s for s in MODELS if s != "AZR")
TARGETS = {c: tuple(t for t in COMPETITORS if t != c) for c in COMPETITORS}
INDICATORS = ("multiple_voters", "nonuniform")
GROUPS = {(False, False): "neither", (True, False): "azr_only",
          (False, True): "competitor_only", (True, True): "both"}


class Mask(NamedTuple):
    indicators: dict[str, dict[str, bool]]
    rates: dict[str, tuple[F, F]]


def score_mask(task, visible):
    frame = common_support.frame(task, visible)
    if frame is None:
        return None

    # freeze drops the visible column. Map its tie indices back to frame positions.
    free = [j for j in range(task["AZR"]["m"]) if j != visible]
    indicators, actions = {}, {}
    for s, panel in task.items():
        voters, ties = benchmark_controls.freeze(panel, visible)
        actions[s] = tuple(free[j] for j in ties)
        indicators[s] = dict(multiple_voters=len(voters) >= 2, nonuniform=len(ties) < len(free))

    detection = {}
    for t, item in frame.items():
        detection[t] = {s: mean(item["reward"][j] for j in choices)
                        for s, choices in actions.items() if s != t}
        if mean(detection[t].values()) != item["observed"]:
            raise AssertionError("natural Gini disagrees with common support")
    rates = {c: (mean(detection[t]["AZR"] for t in targets),
                 mean(detection[t][c] for t in targets)) for c, targets in TARGETS.items()}
    return Mask(indicators, rates)


def compare(tasks, competitors):
    """Use all masks in each denominator, even for groups absent from a task."""
    groups = {key: {g: dict(mask_comparisons=0, frequency=F(), contribution_pp=F())
                    for g in GROUPS.values()} for key in INDICATORS}
    azr, other = [], []
    for masks in tasks:
        count = len(masks) * len(competitors)
        weight = F(1, len(tasks) * count)
        a_total = b_total = F()
        for mask in masks:
            for c in competitors:
                a, b = mask.rates[c]
                a_total += a
                b_total += b
                for key in INDICATORS:
                    group = GROUPS[mask.indicators["AZR"][key], mask.indicators[c][key]]
                    term = groups[key][group]
                    term["mask_comparisons"] += 1
                    term["frequency"] += weight
                    term["contribution_pp"] += 100 * weight * (a - b)
        azr.append(a_total / count)
        other.append(b_total / count)

    # Natural Gini has no cross-task fit. Deleting a task removes all its
    # masks and all its comparisons together, then reweights the remaining tasks.
    effects = summarize([100 * (a - b) for a, b in zip(azr, other, strict=True)])
    delta = effects["macro_mean"]
    for terms in groups.values():
        if (sum(t["frequency"] for t in terms.values()) != 1
                or sum(t["contribution_pp"] for t in terms.values()) != delta
                or terms["neither"]["contribution_pp"] != 0):
            raise AssertionError("invalid additive decomposition")
    return dict(azr_rate=mean(azr), competitor_rate=mean(other), azr_minus_competitor_pp=delta,
                refitted_deletion_range_pp=effects["leave_one_task_out_mean"], groups=groups)


def analyze(rows):
    tasks = []
    for task in rows.values():
        if set(task) != set(MODELS):
            raise ValueError("expected all five models")
        masks = [m for i in range(task["AZR"]["m"]) if (m := score_mask(task, i)) is not None]
        if masks:
            tasks.append(masks)
    counts = dict(aligned=len(rows), tasks=len(tasks), masks=sum(map(len, tasks)))
    if not tasks:
        return dict(**counts, source_rates={}, comparisons={}, average=None)

    def frequency(source, key):
        return mean(F(sum(m.indicators[source][key] for m in masks), len(masks))
                    for masks in tasks)

    source_rates = {s: {k: frequency(s, k) for k in INDICATORS} for s in MODELS}
    comparisons = {c: dict(targets=TARGETS[c], **compare(tasks, (c,))) for c in COMPETITORS}
    return dict(**counts, source_rates=source_rates, comparisons=comparisons,
                average=compare(tasks, COMPETITORS))


def run():
    grouped = {}
    for dataset, source, target, pairs in model_sweep.sets():
        row = grouped.setdefault(dataset, {}).setdefault(source, {})
        if target in row:
            raise ValueError("duplicate direction")
        row[target] = pairs
    if len(grouped) != 2 or any(set(rows) != set(MODELS) for rows in grouped.values()):
        raise ValueError("expected two benchmarks with all five models")
    return {name: analyze(common_support.intersection(rows)) for name, rows in grouped.items()}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved report byte for byte")
    args = parser.parse_args(argv)
    report = run()
    payload = (json.dumps(report, default=str, sort_keys=True, indent=2) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            parser.error("missing or stale source diagnostic")
    else:
        OUT.parent.mkdir(exist_ok=True, parents=True)
        OUT.write_bytes(payload)
    print("Verified" if args.check else "Wrote", OUT)


if __name__ == "__main__":
    main()
