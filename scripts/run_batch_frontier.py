"""Exact batch frontier and binary panel controls. All computations run offline."""
from __future__ import annotations

from argparse import ArgumentParser
from collections import Counter
from fractions import Fraction as F
from itertools import combinations
import json
from math import comb
from pathlib import Path

from ucode.query_baselines import (
    Candidate, CandidatePanel, choose_queries, FIXED_SMALLEST, UNIFORM_RANDOM,
    GREEDY_PAIR_COVERAGE, GUARDED_FRONTIER,
)

POLICIES = ("separation", "mixture", "detection")


def design(m: int, k: int, exploration: F, policy: str) -> dict[tuple[int, ...], F]:
    """First k inputs separate singleton behaviors, remaining inputs are unanimous.

    Given these two observable classes, randomize uniformly within each class.
    The unknown error coordinate is never an input to the selector.
    """
    if type(m) is not int or type(k) is not int or not 1 <= k < m:
        raise ValueError("require integer 1 <= k < m")
    exploration = F(exploration)
    if not 0 <= exploration <= 1 or policy not in POLICIES:
        raise ValueError("invalid exploration fraction or policy")
    u = m - k
    h = min(k, u)
    mean = exploration * k * u / m
    low = int(mean)
    if policy == "separation":
        weights = {low: 1 - (mean - low), low + 1: mean - low}
    elif policy == "detection":
        weights = {0: 1 - mean/h, h: mean/h}
    else:
        weights = {j: exploration * comb(u, j)*comb(k, k-j)/comb(m, k)
                   for j in range(h + 1)}
        weights[0] += 1 - exploration
    result = {}
    for j, mass in weights.items():
        if not mass:
            continue
        probability = mass / (comb(u, j) * comb(k, k-j))
        for active in combinations(range(k), k-j):
            for silent in combinations(range(k, m), j):
                result[active + silent] = probability
    return result


def compare(m: int, k: int, exploration: F) -> dict:
    """Score the frozen designs by direct projection against all possible truths."""
    designs = {key: design(m,k,exploration,key) for key in POLICIES}
    # A zero behavior and k distinct singleton deviations on the active inputs.
    behaviors = [frozenset()] + [frozenset([i]) for i in range(k)]
    result = {}
    u = m-k
    for key, law in designs.items():
        marginals = [sum((p for q,p in law.items() if i in q), F()) for i in range(m)]
        pairs = F()
        detected = {x: F() for x in range(k,m)}
        for query, prob in law.items():
            projections = [row.intersection(query) for row in behaviors]
            pairs += prob * sum(a != b for a,b in combinations(projections, 2))
            for x in detected:
                truth = frozenset([x]).intersection(query)
                detected[x] += prob * sum(row != truth for row in projections)
        loss = comb(k+1,2) - pairs
        mean = F(exploration)*k*u/m
        if (sum(law.values()) != 1 or min(marginals) < F(exploration)*k/m
                or set(detected.values()) != {k - mean + 2*loss/u}):
            raise AssertionError("direct enumeration disagrees with the frontier")
        result[key] = dict(pairs=pairs, worst_detected=min(detected.values()),
                           min_inclusion=min(marginals), max_inclusion=max(marginals))
    return result


def binary_census() -> dict:
    """Uniform over radius-1/2 supports. XOR symmetry removes 32 equivalent truths."""
    points = tuple(range(5))
    faults = [frozenset(c) for r in (1,2) for c in combinations(points,r)]
    output = {}
    for condition, count in (("present",3), ("absent",4)):
        totals = Counter()
        shared = n = 0
        for subset in combinations(faults, count):
            supports = subset if count == 4 else (*subset, frozenset())
            rows = sorted(tuple(int(x in supp) for x in points) for supp in supports)
            panel = CandidatePanel(points, tuple(Candidate(str(i), row)
                                                  for i,row in enumerate(rows)))
            choices = choose_queries(panel)
            hits = [sum(i in support for support in subset) for i in points]
            for label, arm in (("fixed", FIXED_SMALLEST), ("uniform", UNIFORM_RANDOM),
                               ("greedy", GREEDY_PAIR_COVERAGE), ("guarded", GUARDED_FRONTIER)):
                totals[label] += sum(p*hits[i] for i,p in choices[arm].choice_distribution)/count
            totals["oracle"] += F(max(hits),count)
            shared += int(max(hits) == 4)
            n += 1
        output[condition] = dict(support_sets=n, shared=shared,
                                 **{key: value/n for key,value in totals.items()})
    return output


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("dist/batch-frontier.json"))
    args = parser.parse_args()
    report = {
        "scope": "Constructed finite behavior panels only. Exact expectations as fractions.",
        "binary": binary_census(),
        "batches": [
            dict(m=m, k=k, exploration=lam, policies=compare(m,k,lam))
            for m in (5,8,14) for k in range(1,min(m,5))
            for lam in (F(0),F(1,4),F(1,2),F(3,4),F(1))
        ],
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, sort_keys=True, default=str)+"\n",
                           encoding="utf-8")
    print(json.dumps({"designs": len(report["batches"]), "binary":report["binary"],
                      "shared_14_2": compare(14,2,F(1,2))}, default=str, indent=2))


if __name__ == "__main__":
    main()
