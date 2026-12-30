"""Reference insertion for one query, optimal batches and greedy extensions.

Run python3 -B -m scripts.score_counterexamples for exact synthetic examples.
All rates score the same r distinct wrong rows. An option x is an input or a
batch from a fixed feasible family. For a batch, group voters by their JOINT
answer tuple, retaining multiplicities. Let t(x) count wrong rows in the
reference bucket (possibly zero). Detection is 1 - t(x)/r.

Shannon entropy. At fixed panel size n, maximizing H = log n - C/n
minimizes C = sum h(c) over bucket counts c, with h(c) = c log c, h(0) = 0.
Insertion adds d(t) = h(t+1) - h(t), strictly increasing by strict convexity.
For any old optimum a and new optimum b, optimality gives

    d(t(a)) - d(t(b)) >= C(b) - C(a) >= 0.

Thus t(b) <= t(a) even for unrelated tie choices. At least one inequality is
strict if a leaves or b enters the maximizing set. Under uniform ties the
mean detection therefore increases strictly iff the set changes. This proof
works for any separable cost with strictly increasing first differences.

Least confidence. Minimize the largest count M. Insertion adds 1 exactly
when t = M, including tied modes. Let m be the old minimum M.

* If any winners have t < m, exactly those survive. Removed winners have
  t = m, so any removal strictly improves the uniform mean detection.
* Otherwise all winners have t = m and remain winners. Only options with
  M = m+1 and t <= m can join. The mean improves strictly iff some entrant
  has t < m. Equal detection despite entry requires an entrant with m
  reference votes and m+1 votes for another answer, hence r >= 2m+1 >= 3.

The sets are nested. A fixed priority order also cannot hurt, and two
unique winners cannot differ. Independently choosing different common
winners can hurt. The examples below distinguish these statements.

Greedy batches. Fix a step budget. From a common prefix, maximizing
marginal gain ranks the joint extensions exactly as above. Choose a
common winner whenever possible. For least confidence this always works,
so unique choices coincide inductively. For entropy, the first forced
divergence requires a strict cost reversal. To lose detection, the new
extension must have t > 0, since detected rows stay detected. The partition
check below rules this out for r <= 6, regardless of budget or alphabet.
Seven rows and two steps suffice for a loss with every winner unique.
"""
from __future__ import annotations

from collections import Counter
from fractions import Fraction
import json
from math import prod


def entropy_cost(counts):
    """exp(C), an exact integer. An empty reference bucket contributes 1."""
    return prod(c**c for c in counts)


def _partitions(total, smallest=1):
    if total == 0:
        yield ()
    for first in range(smallest, total + 1):
        for rest in _partitions(total - first, first):
            yield (first, *rest)


def reversal_counts(r):
    """Exhaust all possible joint histograms, ignoring row compatibility.

    Mark the reference bucket and partition the other votes up to relabeling.
    A zero count of eligible pairs thus excludes every realizable panel.
    """
    profiles = []
    for t in range(r + 1):
        for rest in _partitions(r - t):
            base = entropy_cost(rest)
            profiles.append((base * t**t, base * (t + 1)**(t + 1), t))
    reversals = [t for a, inserted_a, _ in profiles for b, inserted_b, t in profiles
                 if a < b and inserted_a > inserted_b]
    return {"wrong": r, "profiles": len(profiles), "strict_reversals": len(reversals),
            "reversals_leaving_survivors": sum(t > 0 for t in reversals)}


def _extension_costs(voters, prefix, cost):
    costs = {}
    for i in range(len(voters[0])):
        if i not in prefix:
            counts = Counter(tuple(row[j] for j in (*prefix, i)) for row in voters)
            costs[i] = cost(counts.values())
    return costs


def _selection(voters, wrong, truth, cost, steps):
    prefix = ()
    trace = []
    for step in range(steps):
        costs = _extension_costs(voters, prefix, cost)
        best = min(costs.values())
        winners = [i for i in costs if costs[i] == best]
        trace.append({"costs": costs, "winners": winners})
        if step + 1 < steps:
            if len(winners) != 1:
                raise ValueError("greedy prefix must have a unique winner at each step")
            prefix += (winners[0],)
    hits = [sum(any(row[j] != truth[j] for j in (*prefix, i)) for row in wrong)
            for i in winners]
    return {"trace": trace, "hits": hits,
            "detection": str(Fraction(sum(hits), len(winners) * len(wrong)))}


def compare(wrong, truth, cost, steps=1):
    """Use zero-based input indices. Allow uniform ties at the final step."""
    if (not wrong or len(set(wrong)) != len(wrong) or truth in wrong
            or any(len(row) != len(truth) for row in wrong)
            or not 1 <= steps <= len(truth)):
        raise ValueError("require distinct wrong rows on one domain and a feasible budget")
    return {
        "wrong": wrong, "truth": truth,
        "absent": _selection(wrong, wrong, truth, cost, steps),
        "present": _selection((*wrong, truth), wrong, truth, cost, steps),
    }


def run():
    return {
        "shannon_strict_gain": compare(("01", "02", "11", "22"), "00", entropy_cost),
        "least_confidence_equal_despite_entry": compare(("01", "10", "21"), "00", max),
        "least_confidence_common_ties": compare(("10", "11", "21"), "00", max),
        "greedy_shannon_loss": compare(
            ("0010", "0110", "0120", "0121", "1000", "2200", "3200"),
            "0000", entropy_cost, steps=2,
        ),
        "shannon_histograms": [reversal_counts(r) for r in range(1, 8)],
    }


if __name__ == "__main__":
    print(json.dumps(run(), indent=2))
