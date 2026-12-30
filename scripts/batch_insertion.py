"""Paired batch extension of run_reference_inclusion.binary_panels.

Run with python3 -B -m scripts.batch_insertion from the repository root.
XOR every row with the truth. This preserves all pair disagreements and
turns each wrong row into its error support, with the empty reference row.

For a batch Q let S(Q) count separated wrong pairs and D(Q) count detected
wrong rows. Insertion adds exactly D(Q) pairs. For any maximizers A of S
and B of S+D, D(B)-D(A) >= S(A)-S(B) >= 0, even before averaging ties.
"""
from __future__ import annotations

from collections import defaultdict
from fractions import Fraction
from itertools import combinations
import json
from pathlib import Path


INPUTS = range(5)
BATCHES = {
    k: tuple(map(frozenset, combinations(INPUTS, k)))
    for k in range(1, len(INPUTS) + 1)
}
SUPPORTS = BATCHES[1] + BATCHES[2]
REFERENCE = frozenset()
OUTPUT = Path("dist/study/batch_insertion.json")


def _maximizers(options, scores):
    best = max(scores[q] for q in options)
    return [q for q in options if scores[q] == best]


def selections(rows):
    """Yield exact and greedy batch distributions using only the voting rows."""
    differences = [a ^ b for a, b in combinations(rows, 2)]
    scores = {
        q: sum(not q.isdisjoint(diff) for diff in differences)
        for batches in BATCHES.values() for q in batches
    }
    greedy = {frozenset(): Fraction(1)}
    for batches in BATCHES.values():
        winners = _maximizers(batches, scores)
        exact = dict.fromkeys(winners, Fraction(1, len(winners)))

        # The previous score is fixed within each prefix. Split its mass
        # over best extensions, including zero gains, and merge query orders.
        extended = defaultdict(Fraction)
        for prefix, mass in greedy.items():
            choices = [prefix | {x} for x in INPUTS if x not in prefix]
            ties = _maximizers(choices, scores)
            for q in ties:
                extended[q] += mass / len(ties)
        greedy = dict(extended)
        yield exact, greedy


def detected(q, wrong):
    """Count each wrong row once if any queried input exposes it."""
    return sum(not q.isdisjoint(row) for row in wrong)


def _rate(law, wrong):
    return sum(p * detected(q, wrong) for q, p in law.items()) / len(wrong)


def _summary(paired):
    n = len(paired)
    absent = sum(a for a, _ in paired) / n
    present = sum(b for _, b in paired) / n
    return {
        "absent": str(absent),
        "present": str(present),
        "gain": str(present - absent),
        "increases": sum(b > a for a, b in paired),
        "ties": sum(b == a for a, b in paired),
        "decreases": sum(b < a for a, b in paired),
    }


def run():
    panels = tuple(combinations(SUPPORTS, 3))
    exact = defaultdict(list)
    greedy = defaultdict(list)
    suboptimal = {k: {"absent": 0, "present": 0} for k in BATCHES}
    for wrong in panels:
        absent = selections(wrong)
        present = selections(wrong + (REFERENCE,))
        for k, (a, ga), (b, gb) in zip(BATCHES, absent, present, strict=True):
            exact[k].append((_rate(a, wrong), _rate(b, wrong)))
            greedy[k].append((_rate(ga, wrong), _rate(gb, wrong)))
            # Any positive probability outside the exact maximizers counts.
            suboptimal[k]["absent"] += bool(ga.keys() - a.keys())
            suboptimal[k]["present"] += bool(gb.keys() - b.keys())

    return {
        "experiment": "batch_insertion_v1",
        "inputs": len(INPUTS),
        "support_sizes": [1, 2],
        "wrong_per_panel": 3,
        "support_sets": len(panels),
        "truths_per_support_set": 2 ** len(INPUTS),
        "panels": len(panels) * 2 ** len(INPUTS),
        "absent": "Only the three distinct wrong rows vote.",
        "present": "The same three rows and one correct reference vote.",
        "metric": "Mean fraction of the same three wrong rows detected at least once.",
        "counts": "Paired comparisons of expected detection per support set.",
        "exact": "Uniform over k-subsets separating the most unordered voting pairs.",
        "greedy": "Uniform at each step among unused inputs separating the most new pairs.",
        "results": [
            {
                "k": k,
                "exact": _summary(exact[k]),
                "greedy": _summary(greedy[k]),
                "greedy_suboptimal_pair_coverage_sets": suboptimal[k],
            }
            for k in BATCHES
        ],
    }


if __name__ == "__main__":
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(run(), indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {OUTPUT}")
