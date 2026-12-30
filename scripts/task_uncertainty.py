"""Resample matched tasks for two paired cross-model ballot effects.

Run python3 -B -m scripts.task_uncertainty [--check] from the project root.
For another benchmark, pass analyze() one mapping of task IDs to matched
observed, removed and inserted detection rates, already averaged within task.
"""

import argparse
from fractions import Fraction
import json
from math import lcm
from random import Random
from statistics import quantiles

from scripts import common_support, model_sweep


OUT = common_support.OUT.with_name("task_uncertainty.json")
SEED = 2027
REPLICATES = 20_000
ARMS = ("observed", "inserted")
EFFECTS = tuple(arm + "_minus_removed" for arm in ARMS)


def _bootstrap(pairs, seed, replicates):
    """Draw both effects together, using integer sums to keep all means exact."""
    n = len(pairs)
    scale = lcm(*(x.denominator for pair in pairs for x in pair))
    population = [(int(a * scale), int(b * scale)) for a, b in pairs]
    rng = Random(seed)
    observed, inserted = [], []
    for _ in range(replicates):
        a = b = 0
        for _ in range(n):
            x, y = rng.choice(population)
            a += x
            b += y
        observed.append(Fraction(a, scale * n))
        inserted.append(Fraction(b, scale * n))
    return observed, inserted


def _distribution(values):
    """Five-number summary and the central 95% using exact type 7 quantiles."""
    if len(values) == 1:
        return dict.fromkeys(("min", "q1", "median", "q3", "max"), values[0]), None
    # Fortieths give 2.5%, 25%, 50%, 75% and 97.5% without rounding ranks.
    cuts = quantiles(values, n=40, method="inclusive")
    summary = dict(min=min(values), q1=cuts[9], median=cuts[19], q3=cuts[29], max=max(values))
    return summary, [cuts[0], cuts[-1]]


def _summarize(values, draws):
    n, total = len(values), sum(values)
    distribution, _ = _distribution(values)
    deletion = bootstrap = interval = None
    if n > 1:
        deletion = [(total - x) / (n - 1) for x in (max(values), min(values))]
        bootstrap, interval = _distribution(draws)
    return dict(mean_pp=total / n, positive=sum(x > 0 for x in values),
                tied=values.count(0), negative=sum(x < 0 for x in values),
                task_distribution_pp=distribution, delete_one_range_pp=deletion,
                bootstrap_distribution_pp=bootstrap, bootstrap_95_pp=interval)


def analyze(details, *, seed=SEED, replicates=REPLICATES):
    """Analyze one dataset of distinct tasks with equally weighted paired rates.

    Each row must contain all three rates on [0, 1] for identical masks and
    directions. Accept exact fractions or their JSON strings. Extra fields,
    including any fitted position scores, play no role in resampling.
    """
    if type(replicates) is not int or replicates < 2:
        raise ValueError("need at least two bootstrap replicates")
    pairs = {}
    for task in sorted(details):
        row = details[task]
        if not all(key in row for key in (*ARMS, "removed")):
            raise ValueError("each task needs all three matched ballot rates")
        removed = Fraction(row["removed"])
        rates = [Fraction(row[arm]) for arm in ARMS]
        if not all(0 <= rate <= 1 for rate in (removed, *rates)):
            raise ValueError("ballot rates must lie in [0, 1]")
        pairs[task] = tuple(100 * (rate - removed) for rate in rates)

    if not pairs:
        return dict(tasks=0, effects={}, task_effects_pp={})
    n = len(pairs)
    draws = _bootstrap(pairs.values(), seed, replicates) if n > 1 else (None, None)
    effects = {key: _summarize(values, samples)
               for key, values, samples in zip(EFFECTS, zip(*pairs.values()), draws, strict=True)}
    return dict(tasks=n, effects=effects, task_effects_pp={
        task: dict(zip(EFFECTS, pair, strict=True)) for task, pair in pairs.items()})


def run():
    datasets = {}
    for name, support in common_support.run().items():
        result = analyze(support["details"])
        if result["tasks"] != support["tasks"]:
            raise ValueError(f"distinct task count differs from common support for {name}")
        datasets[name] = dict(aligned=support["aligned"], masks=support["masks"], **result)
    method = dict(
        models=list(model_sweep.MODELS), visible=1, seed=SEED, replicates=REPLICATES,
        support="Use the same masks with a wrong survivor in every model. Average the "
                "20 ordered cross-model directions and eligible masks within each task, "
                "then weight distinct tasks equally within each dataset.",
        effects="Percentage points of wrong-target detection. Removed drops the exact "
                "source vote, observed uses the original ballot and inserted adds one "
                "exact vote to removed. Positive means higher detection than removed.",
        resampling="Restart Python Random with the seed per dataset. Each replicate draws "
                   "n tasks with replacement by choice from n sorted task IDs, using the "
                   "same draws for both mean differences. No position rule is refitted.",
        quantiles="Type 7 linear interpolation at zero-based rank (size - 1) * p. "
                  "bootstrap_95_pp gives the 2.5th and 97.5th percentiles of the means.",
        diagnostics="Signs count tasks before rounding. Delete-one endpoints are the "
                    "smallest and largest means after omitting one entire task. Bootstrap "
                    "and deletion are undefined for fewer than two tasks.",
        interpretation="Intervals describe sensitivity to reweighting the selected problems "
                       "with these five models fixed. They exclude uncertainty from model "
                       "choice, generation runs and task selection. They give no coverage "
                       "guarantee for other problems or models.")
    return dict(method=method, datasets=datasets)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the saved report byte for byte")
    args = parser.parse_args(argv)
    payload = (json.dumps(run(), sort_keys=True, indent=2, default=float) + "\n").encode()
    if args.check:
        if not OUT.is_file() or OUT.read_bytes() != payload:
            parser.error("missing or stale task uncertainty report")
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)
    print("Verified" if args.check else "Wrote", OUT)


if __name__ == "__main__":
    main()
