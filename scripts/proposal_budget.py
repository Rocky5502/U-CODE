"""Replay held-out Gini selection at a fixed budget of sixteen source attempts.

Run python3 -B -m scripts.proposal_budget [--check] from the project root.
All probabilities and percentage-point differences are exact fractions.
"""

import argparse
from collections import Counter, defaultdict
from fractions import Fraction as F
from functools import lru_cache
from itertools import combinations
import json
from math import comb
from operator import add
from statistics import mean
from typing import NamedTuple

from scripts import model_sweep
from scripts.blind_replay import maximizers, opaque_rows
from scripts.order_sensitivity import signs
from scripts.transfer_benchmarks import survivors


OUT = model_sweep.OUT.with_name("proposal_budget.json")
MODELS = model_sweep.MODELS
ATTEMPTS, DRAW, SOURCES = 16, 4, 4
SUBSETS = comb(ATTEMPTS, DRAW)
JOINT = SUBSETS ** SOURCES
SCALE = 72
DESIGN = dict(
    primary="One query and sixteen source attempts in each arm. Target panels stay fixed.",
    consensus="Draw four of sixteen slots uniformly without replacement in each of four "
              "independent sources. Average within-source Gini, including zero vectors.",
    random_source="Choose one of the four sources uniformly and use all sixteen attempts.",
    slots="Failed, rejected and visibly inconsistent slots consume budget. Duplicate slots "
          "are sampled separately. Only distinct visible survivors vote.",
    votes="Recode each hidden column by first occurrence within source before computing Gini.",
    ties="Uniform among all maximizers per draw, including all hidden inputs at zero.",
    eligibility="For each visible position on an aligned eight-position prefix, require "
                "a wrong survivor only in the held-out target.",
    weighting="Mean over distinct wrong target survivors, eligible masks within problem, "
              "problems within target, then all five targets within benchmark.",
    signs="Compare exact paired means within each target problem and within each target.",
    deletion="Remove one aligned problem across all targets and recompute target weights.",
    attempts_per_panel=ATTEMPTS, consensus_sources=SOURCES, draws_per_source=DRAW,
    source_subsets=SUBSETS, joint_subsets=JOINT, gini_scale=SCALE,
)


class Source(NamedTuple):
    scores: Counter
    full_ties: tuple[int, ...]


@lru_cache(maxsize=None)
def subset_count(blank, sizes):
    """Count draws containing every listed row type and no other survivor.

    Inclusion-exclusion on the required types allows any number of blank
    slots. Blanks include both rejected slots and rows failing the visible test.
    """
    return sum((-1) ** (len(sizes) - k) * comb(blank + sum(group), DRAW)
               for k in range(len(sizes) + 1) for group in combinations(sizes, k))


def relative_gini(rows, width):
    """Return 72 times Gini relative to column zero, an additive offset."""
    n = len(rows)
    if n < 2:
        return (0,) * width
    # Gini = 2 * disagreeing unordered pairs / n^2. The factors are 36, 16, 9.
    factor = 2 * SCALE // (n * n)
    values = [factor * sum(a != b for a, b in combinations(col, 2))
              for col in zip(*rows, strict=True)]
    return tuple(x - values[0] for x in values)


def source(panel, visible):
    """The first-occurrence codes preserve equality on every possible subset."""
    model_sweep.validate_matrix(panel, panel["m"])
    width = panel["m"] - 1
    counts = Counter(opaque_rows(panel, visible))
    blank = ATTEMPTS - counts.total()
    scores = Counter()
    for k in range(min(DRAW, len(counts)) + 1):
        for rows in combinations(counts, k):
            weight = subset_count(blank, tuple(sorted(counts[r] for r in rows)))
            if weight:
                scores[relative_gini(rows, width)] += weight
    if scores.total() != SUBSETS or min(scores.values()) <= 0:
        raise ArithmeticError("source subset count mismatch")
    return Source(scores, maximizers(counts) or tuple(range(width)))


def convolve(a, b):
    """Adding the four centered vectors preserves the maximizers of their mean."""
    result = Counter()
    for x, nx in a.items():
        for y, ny in b.items():
            result[tuple(map(add, x, y))] += nx * ny
    if result.total() != SUBSETS ** 2:
        raise ArithmeticError("pair subset count mismatch")
    return result


def comparison_tables(left, right, width):
    """Bit k represents the kth score vector y in the right distribution.

    For a left vector x, column i beats or ties j when x[i] - x[j] >=
    y[j] - y[i]. Store both weak comparisons, so equality keeps both.
    """
    everything = (1 << len(right)) - 1
    for i, j in combinations(range(width), 2):
        equal = defaultdict(int)
        for k, y in enumerate(right):
            equal[y[j] - y[i]] |= 1 << k
        table = {}
        below = 0
        for gap in sorted(equal.keys() | {x[i] - x[j] for x in left}):
            table[gap] = (below | equal[gap], everything ^ below)
            below |= equal[gap]
        yield i, j, table


def joint_ties(left, right, width):
    """Count the exact maximizing sets without storing the four-way product."""
    result = Counter()
    if len(left) * len(right) <= 512:
        for x, nx in left.items():
            for y, ny in right.items():
                scores = tuple(map(add, x, y))
                best = max(scores)
                result[tuple(j for j, v in enumerate(scores) if v == best)] += nx * ny
        return result

    # Group many right outcomes at once. Each bit plane encodes one binary
    # digit of their multiplicities, allowing an exact weighted popcount.
    planes = [0] * max(right.values()).bit_length()
    for k, weight in enumerate(right.values()):
        while weight:
            bit = weight.bit_length() - 1
            planes[bit] |= 1 << k
            weight -= 1 << bit
    tables = list(comparison_tables(left, right, width))
    everything = (1 << len(right)) - 1
    for x, nx in left.items():
        winners = [everything] * width
        for i, j, table in tables:
            keep_i, keep_j = table[x[i] - x[j]]
            winners[i] &= keep_i
            winners[j] &= keep_j

        # Partition right outcomes by their complete set of tied maximizers.
        groups = {(): everything}
        for j, winning in enumerate(winners):
            if winning:
                split = {}
                for ties, group in groups.items():
                    both = group & winning
                    if both:
                        split[ties + (j,)] = both
                    if group != both:
                        split[ties] = group ^ both
                groups = split
        for ties, group in groups.items():
            ny = sum((group & plane).bit_count() << b for b, plane in enumerate(planes))
            result[ties] += nx * ny
    return result


def freeze(sources):
    """Freeze both policies as counts over tied sets before scoring any target."""
    if len(sources) != SOURCES:
        raise ValueError("expected four sources")
    # Pair the largest support with the smallest to limit intermediate sizes.
    a, b, c, d = sorted((s.scores for s in sources), key=len)
    left, right = sorted((convolve(a, d), convolve(b, c)), key=len)
    consensus = joint_ties(left, right, len(next(iter(left))))
    single = Counter(s.full_ties for s in sources)
    if consensus.total() != JOINT or () in consensus or single.total() != SOURCES:
        raise ArithmeticError("joint subset count mismatch")
    return consensus, single


class Rates(NamedTuple):
    consensus: F
    random_source: F

    @property
    def gain(self):
        return 100 * (self.consensus - self.random_source)


def score(choices, wrong):
    hits = [sum(x != 0 for x in col) for col in zip(*wrong, strict=True)]

    def rate(counts):
        total = sum(F(weight * sum(hits[j] for j in ties), len(ties))
                    for ties, weight in counts.items())
        return total / (len(wrong) * counts.total())

    return Rates(*map(rate, choices))


def average(rows):
    return Rates(mean(r.consensus for r in rows), mean(r.random_source for r in rows))


def compare(rows):
    rates = average(rows)
    return dict(rates=rates._asdict(),
                differences_pp=dict(consensus_minus_random_source=rates.gain))


def deletion_range(by_target, problems):
    """Drop the same problem in every target, preserving the five-target estimand."""
    totals = {t: sum(r.gain for r in rows.values()) for t, rows in by_target.items()}
    gains = []
    for q in problems:
        remaining = []
        for t, rows in by_target.items():
            n = len(rows) - (q in rows)
            if n:
                remaining.append((totals[t] - (rows[q].gain if q in rows else 0)) / n)
        if len(remaining) == len(MODELS):
            gains.append(mean(remaining))
    return dict(min=min(gains, default=None), max=max(gains, default=None), defined=len(gains))


def analyze(models):
    if set(models) != set(MODELS):
        raise ValueError("expected all five models")
    keys = sorted(set.intersection(*(set(rows) for rows in models.values())))
    problems = [key[0] for key in keys]
    if len(set(problems)) != len(keys):
        raise ValueError("duplicate aligned problem")
    by_target = {t: {} for t in MODELS}
    masks, wrong_counts = Counter(), Counter()
    for key in keys:
        panels = {t: models[t][key] for t in MODELS}
        if any(p["m"] != 8 for p in panels.values()):
            raise ValueError("expected eight-position prefixes")
        task = defaultdict(list)
        for visible in range(8):
            sources = {t: source(p, visible) for t, p in panels.items()}
            choices = {t: freeze([sources[s] for s in MODELS if s != t]) for t in MODELS}
            for t in MODELS:
                wrong = survivors(panels[t], visible)
                if wrong:
                    task[t].append(score(choices[t], wrong))
                    masks[t] += 1
                    wrong_counts[t] += len(wrong)
        for t, rows in task.items():
            by_target[t][key[0]] = average(rows)

    targets = {}
    for t, rows in by_target.items():
        summary = compare(rows.values()) if rows else dict(rates=None, differences_pp=None)
        paired = signs([r.gain for r in rows.values()])
        targets[t] = dict(tasks=len(rows), masks=masks[t], wrong_survivors=wrong_counts[t],
                          paired_problems=dict(random_source=paired), **summary)
    macro = None
    if all(by_target.values()):
        target_means = [average(rows.values()) for rows in by_target.values()]
        macro = compare(target_means)
        macro["paired_targets"] = dict(random_source=signs([r.gain for r in target_means]))
        macro["paired_target_problems"] = dict(random_source=signs(
            [r.gain for rows in by_target.values() for r in rows.values()]))
    deletion = dict(consensus_minus_random_source=deletion_range(by_target, problems))
    return dict(aligned=len(keys), primary=dict(targets=targets, macro=macro,
                                                leave_one_problem_out_pp=deletion))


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
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(payload)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="verify the JSON byte for byte")
    args = parser.parse_args(argv)
    try:
        write(run(), args.check)
    except (ArithmeticError, KeyError, OSError, ValueError) as error:
        parser.error(str(error))
    print("Verified" if args.check else "Wrote", OUT.name)


if __name__ == "__main__":
    main()
