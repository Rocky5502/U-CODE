"""Replay one-query selection with each target model held out in turn.

Run python3 -B -m scripts.heldout_model [--check] from the project root.
All rates and percentage-point differences are exact rational numbers.
"""

import argparse
from collections import Counter
from fractions import Fraction as F
import json
from statistics import mean
from typing import NamedTuple

from scripts import model_sweep
from scripts.blind_replay import opaque_rows
from scripts.order_sensitivity import fit as fit_position, signs
from scripts.position_study import maximum
from scripts.transfer_benchmarks import survivors


OUT = model_sweep.OUT.with_name("heldout_model.json")
MODELS = model_sweep.MODELS
BASELINES = ("random_source", "uniform", "position")
METHODS = ("consensus", *BASELINES)
DESIGN = dict(
    study="Post hoc replay of retained CoSPlay run-0 outputs on aligned eight-position prefixes.",
    cost="One query per arm. Consensus uses four source panels and random_source uses one.",
    visible=1,
    consensus="Mean of four within-source Gini scores. Empty sources contribute zero.",
    random_source="Choose a source uniformly, then maximize its Gini.",
    votes="Distinct visible survivors, recoded by first occurrence per source and hidden column.",
    ties="Uniform over all maximizers, including all hidden inputs at zero disagreement.",
    primary="Require a wrong survivor only in the held-out target.",
    shared="Restrict the same decisions to masks with a wrong survivor in all five models.",
    position="Fit the best hidden index per target and visible index on the evaluation labels.",
    weighting="Average over distinct wrong survivors, then masks within problem, problems "
              "within target, and the five targets within each benchmark.",
    deletion="Drop the same problem from all targets and recompute each target denominator.",
)


class Choices(NamedTuple):
    """Each index refers to the hidden vector after removing the visible column."""

    consensus: tuple[int, ...]
    random_source: tuple[tuple[int, ...], ...]


class Mask(NamedTuple):
    rewards: dict[int, F]
    wrong_survivors: int
    consensus: F
    random_source: F


def source_gini(panel, visible):
    """An exact row votes like any other. Only the visible answer is identified."""
    rows = set(opaque_rows(panel, visible))
    n = len(rows)
    if n < 2:
        return {j: F() for j in range(panel["m"] - 1)}
    return {j: 1 - F(sum(k * k for k in Counter(column).values()), n * n)
            for j, column in enumerate(zip(*rows, strict=True))}


def freeze(sources, visible):
    scores = [source_gini(panel, visible) for panel in sources]
    if len(scores) != 4:
        raise ValueError("expected four sources")
    pooled = {j: mean(s[j] for s in scores) for j in scores[0]}
    return Choices(maximum(pooled), tuple(map(maximum, scores)))


def score(choices, wrong):
    rewards = {j: F(sum(x != 0 for x in col), len(wrong))
               for j, col in enumerate(zip(*wrong, strict=True))}

    def detection(ties):
        return mean(rewards[j] for j in ties)

    return Mask(rewards, len(wrong), detection(choices.consensus),
                mean(detection(ties) for ties in choices.random_source))


def score_mask(panels, visible):
    """Freeze each four-source decision before consulting any target rewards."""
    choices = {t: freeze((panels[s] for s in MODELS if s != t), visible) for t in MODELS}
    scored = {}
    for t in MODELS:
        wrong = survivors(panels[t], visible)
        if wrong:
            scored[t] = score(choices[t], wrong)
    return scored


def problem_rates(tasks):
    """Fit position separately for each target and scope, with unit problem weight."""
    rewards = {q: {i: mask.rewards for i, mask in masks.items()} for q, masks in tasks.items()}
    rates = fit_position(rewards)
    for q, masks in tasks.items():
        rates[q].update(consensus=mean(m.consensus for m in masks.values()),
                        random_source=mean(m.random_source for m in masks.values()))
    return rates


def compare(rows):
    """All methods share the same denominator at each level of averaging."""
    rates = {k: mean(r[k] for r in rows) for k in METHODS}
    differences = {"consensus_minus_" + k: 100 * (rates["consensus"] - rates[k])
                   for k in BASELINES}
    return dict(rates=rates, differences_pp=differences)


def deletions(by_target, problems, baseline):
    """Delete a problem once across all targets, including those where it was absent."""
    deltas = {t: {q: 100 * (r["consensus"] - r[baseline]) for q, r in rows.items()}
              for t, rows in by_target.items()}
    totals = {t: sum(values.values()) for t, values in deltas.items()}
    results = {}
    for q in problems:
        remaining = []
        for t, values in deltas.items():
            n = len(values) - (q in values)
            if n:
                remaining.append((totals[t] - values.get(q, 0)) / n)
        # Losing a target makes the five-target average undefined.
        results[q] = mean(remaining) if len(remaining) == len(MODELS) else None
    valid = [value for value in results.values() if value is not None]
    return dict(min=min(valid, default=None), max=max(valid, default=None),
                defined=len(valid), by_problem=results)


def summarize(tasks, problems):
    targets, by_target = {}, {}
    for t, groups in tasks.items():
        rates = problem_rates(groups)
        by_target[t] = rates
        counts = dict(tasks=len(groups), masks=sum(map(len, groups.values())),
                      wrong_survivors=sum(m.wrong_survivors for g in groups.values()
                                          for m in g.values()))
        paired = {k: signs([r["consensus"] - r[k] for r in rates.values()]) for k in BASELINES}
        summary = compare(rates.values()) if rates else dict(rates=None, differences_pp=None)
        targets[t] = dict(**counts, **summary, paired_problems=paired)

    macro = None
    if all(by_target.values()):
        macro = compare([target["rates"] for target in targets.values()])
    sensitivity = {"consensus_minus_" + k: deletions(by_target, problems, k)
                   for k in ("random_source", "uniform")}
    return dict(targets=targets, macro=macro, leave_one_problem_out_pp=sensitivity)


def analyze(models):
    if set(models) != set(MODELS):
        raise ValueError("expected all five models")
    # Match the question, full test multiset and ordered prefix together.
    keys = set.intersection(*(set(panel) for panel in models.values()))
    problems = sorted(key[0] for key in keys)
    if len(set(problems)) != len(keys):
        raise ValueError("duplicate aligned problem")
    primary = {t: {} for t in MODELS}
    shared = {t: {} for t in MODELS}
    for key in sorted(keys):
        panels = {t: models[t][key] for t in MODELS}
        if any(p["m"] != 8 for p in panels.values()):
            raise ValueError("expected eight-position prefixes")
        for visible in range(8):
            scored = score_mask(panels, visible)
            for t, mask in scored.items():
                primary[t].setdefault(key[0], {})[visible] = mask
                if len(scored) == len(MODELS):
                    shared[t].setdefault(key[0], {})[visible] = mask
    return dict(aligned=len(keys), primary=summarize(primary, problems),
                shared=summarize(shared, problems))


def run():
    panels, _ = model_sweep.load()
    return dict(design=DESIGN, datasets={name: analyze(panels[name])
                                        for name in ("CodeContests", "LiveCodeBench")})


def write(report, check=False):
    payload = (json.dumps(report, sort_keys=True, indent=2, default=str) + "\n").encode()
    if check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            raise ValueError(f"missing or stale report {OUT.name}")
    else:
        OUT.write_bytes(payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the JSON byte for byte")
    args = parser.parse_args(argv)
    try:
        write(run(), args.check)
    except (OSError, ValueError, KeyError) as error:
        parser.error(str(error))
    print("Verified" if args.check else "Wrote", OUT.name)


if __name__ == "__main__":
    main()
